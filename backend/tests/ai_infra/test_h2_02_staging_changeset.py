"""PR-H2-02 comprehensive tests: Composite Staging Changeset (`plan_and_shopping`).

Covers:
1. Migration `q9e0f1a2b3c4` upgrade/downgrade round-trip & exclusive approval target CHECK constraint.
2. Full AgentLoopEngine flow: 5-day meal_plan -> mid-run steer ("周三改成两人份") ->
   changeset.update_item -> shopping_list -> changeset.submit -> single unified approval & atomic commit.
3. Spec §4.1 AutoPackageCheck when model stops without calling `changeset.submit`.
4. Locked second Dry-Run + TOCTOU conflict -> HTTP 409 `changeset_commit_conflict` with
   `currentValue`/`recoveryHint`, ZERO business rows written, approval stays `pending` editable,
   unchecking conflicted item commits cleanly.
5. Runtime savepoint atomic rollback when second item conflicts mid-execution.
6. Duplicate-click idempotency (`approval_id + changeset_id + changeset_version`) & tampered replay rejection.
7. 1-hour reverse-order atomic bundle revert (`POST /api/ai/changesets/{id}/revert`) + idempotent replay + expiry.
8. Stale client fail-closed contract gating (`X-Culina-AI-Draft-Contracts: changeset_bundle.v1`).
9. Run cancellation cleanly cancelling `pending_approval` changeset & child drafts.
"""

from __future__ import annotations

from datetime import date, timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any
from unittest.mock import patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.runtime.provider import BaseChatProvider, ChatProviderResult
from app.ai.runtime.single_turn import (
    ModelCapabilities,
    ModelStreamEvent,
    SingleTurnModelProvider,
    SingleTurnRequest,
    SingleTurnResult,
    SingleTurnToolCall,
)
from app.core.utils import utcnow
from app.models.domain import (
    AIAgentRun,
    AIApprovalRequest,
    AIMessage,
    AIOperation,
    AIRunChangeset,
    AITaskDraft,
    FoodPlanItem,
    ShoppingListItem,
)
from app.services.ai_operations.run_steer import enqueue_run_steer
from app.services.ai_operations.staging_changeset import StagingChangesetService

from ._support import AIAgentInfraTestCase, patch_ai_workspace_provider

CHANGESET_HEADERS = {"X-Culina-AI-Draft-Contracts": "recipe_cook_operation.v2,changeset_bundle.v1"}
BACKEND_DIR = Path(__file__).resolve().parents[2]


class _ScriptedCompositeChangesetProvider(BaseChatProvider, SingleTurnModelProvider):
    """Drives AgentLoopEngine through 5-day meal plan -> mid-run steer -> update_item -> shopping -> submit."""

    model_name = "scripted-h2-02-model"

    def __init__(self, *, use_auto_package: bool = False, on_after_meal_plan_staged=None) -> None:
        self.use_auto_package = use_auto_package
        self.on_after_meal_plan_staged = on_after_meal_plan_staged
        self.turn_count = 0
        self.seen_steer = False
        self.staged_meal_plan_draft_id: str | None = None
        self.single_turn = self

    def generate(self, *, system: str, user: str) -> ChatProviderResult:
        del system, user
        return ChatProviderResult(text="已处理。", status="completed", model=self.model_name)

    def stream_generate(self, *, system: str, user: str):
        del system, user
        yield "已完成组合方案处理。"

    @property
    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(
            protocol="openai_chat",
            supports_vision=False,
            supports_prompt_cache=False,
            supports_temperature=True,
            supports_strict_tools=False,
            reasoning_mode="none",
            max_context_tokens=128000,
            max_output_tokens=2048,
        )

    def stream_turn(self, request: SingleTurnRequest):
        self.turn_count += 1
        base_day = date.today() + timedelta(days=1)

        # Detect any mid-run steer injected into messages by AgentLoopEngine.
        for msg in request.messages:
            if msg.get("role") == "user" and "周三改成两人份" in str(msg.get("content") or ""):
                self.seen_steer = True
            if msg.get("role") == "tool" and msg.get("name") == "meal_plan.create_draft":
                content = msg.get("content")
                if isinstance(content, str) and "itemDraftId" in content:
                    import json

                    try:
                        parsed = json.loads(content)
                        if parsed.get("itemDraftId"):
                            self.staged_meal_plan_draft_id = str(parsed["itemDraftId"])
                    except Exception:
                        pass

        if self.turn_count == 1:
            tc = SingleTurnToolCall(
                id="call-inject-composite",
                name="skill.inject",
                model_name="skill__inject",
                args={"skills": ["meal_plan", "shopping_list"], "reason": "排五天晚餐并汇总缺料待买"},
            )
            yield ModelStreamEvent(
                kind="turn_completed",
                result=SingleTurnResult(text="", tool_calls=[tc], reported_model=self.model_name),
            )
            return

        if self.turn_count == 2:
            items = [
                {
                    "date": (base_day + timedelta(days=offset)).isoformat(),
                    "mealType": "dinner",
                    "title": "番茄小炒",
                    "foodId": "food-tomato",
                    "recipeId": None,
                    "reason": f"第 {offset + 1} 天晚餐",
                    "usedInventory": ["番茄"] if offset == 0 else [],
                    "missingIngredients": ["番茄"] if offset >= 1 else [],
                }
                for offset in range(5)
            ]
            tc = SingleTurnToolCall(
                id="call-stage-meal-plan",
                name="meal_plan.create_draft",
                model_name="meal_plan__create_draft",
                args={
                    "draft": {
                        "draftType": "meal_plan",
                        "schemaVersion": "meal_plan.v1",
                        "items": items,
                        "source": {"days": 5, "mealTypes": ["dinner"]},
                    }
                },
            )
            yield ModelStreamEvent(
                kind="turn_completed",
                result=SingleTurnResult(text="", tool_calls=[tc], reported_model=self.model_name),
            )
            return

        if self.turn_count == 3 and self.on_after_meal_plan_staged is not None:
            self.on_after_meal_plan_staged()

        if self.turn_count == 3 and self.seen_steer:
            updated_items = [
                {
                    "date": (base_day + timedelta(days=offset)).isoformat(),
                    "mealType": "dinner",
                    "title": "番茄小炒",
                    "foodId": "food-tomato",
                    "recipeId": None,
                    "reason": "周三改为两人份" if offset == 2 else f"第 {offset + 1} 天晚餐",
                    "usedInventory": ["番茄"] if offset == 0 else [],
                    "missingIngredients": ["番茄"] if offset >= 1 else [],
                }
                for offset in range(5)
            ]
            tc = SingleTurnToolCall(
                id="call-update-wednesday",
                name="changeset.update_item",
                model_name="changeset__update_item",
                args={
                    "itemDraftId": self.staged_meal_plan_draft_id or "",
                    "draftType": "meal_plan",
                    "payload": {
                        "draftType": "meal_plan",
                        "schemaVersion": "meal_plan.v1",
                        "items": updated_items,
                        "source": {"days": 5, "mealTypes": ["dinner"]},
                    },
                },
            )
            yield ModelStreamEvent(
                kind="turn_completed",
                result=SingleTurnResult(text="", tool_calls=[tc], reported_model=self.model_name),
            )
            return

        if (self.turn_count == 4 and self.seen_steer) or (self.turn_count == 3 and not self.seen_steer):
            tc = SingleTurnToolCall(
                id="call-stage-shopping",
                name="shopping.create_draft",
                model_name="shopping__create_draft",
                args={
                    "draft": {
                        "draftType": "shopping_list",
                        "schemaVersion": "shopping_list.v1",
                        "items": [
                            {
                                "ingredientId": "ingredient-tomato",
                                "title": "番茄",
                                "quantity": 4 if self.seen_steer else 3,
                                "unit": "个",
                                "reason": "五天晚餐缺料（周三两人份已加量）" if self.seen_steer else "五天晚餐缺料",
                            }
                        ],
                    }
                },
            )
            yield ModelStreamEvent(
                kind="turn_completed",
                result=SingleTurnResult(text="", tool_calls=[tc], reported_model=self.model_name),
            )
            return

        if not self.use_auto_package and self.turn_count <= 5:
            tc = SingleTurnToolCall(
                id="call-submit-changeset",
                name="changeset.submit",
                model_name="changeset__submit",
                args={"title": "下周五天晚餐与缺料待买方案"},
            )
            yield ModelStreamEvent(
                kind="turn_completed",
                result=SingleTurnResult(text="", tool_calls=[tc], reported_model=self.model_name),
            )
            return

        final_text = "已整理好五天晚餐计划与缺料待买方案单，请核对后一次确认。"
        yield ModelStreamEvent(kind="text_delta", text=final_text)
        yield ModelStreamEvent(
            kind="turn_completed",
            result=SingleTurnResult(text=final_text, tool_calls=[], reported_model=self.model_name),
        )


def test_migration_q9e0f1a2b3c4_round_trip_and_exclusive_check(tmp_path: Path) -> None:
    migration_path = (
        BACKEND_DIR / "alembic/versions/q9e0f1a2b3c4_add_ai_run_changesets_and_staging_columns.py"
    )
    spec = spec_from_file_location("h2_02_migration", migration_path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)

    db_file = tmp_path / "h2_02_mig.db"
    engine = create_engine(f"sqlite:///{db_file}")
    try:
        # Create pre-q9e0f1a2b3c4 minimal parent & target tables on SQLite.
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE families (id VARCHAR(64) PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE ai_conversations (id VARCHAR(64) PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE ai_agent_runs (id VARCHAR(64) PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE ai_messages (id VARCHAR(64) PRIMARY KEY)"))
            conn.execute(
                text(
                    "CREATE TABLE ai_task_drafts ("
                    "id VARCHAR(64) PRIMARY KEY, "
                    "family_id VARCHAR(64) NOT NULL, "
                    "conversation_id VARCHAR(64) NOT NULL, "
                    "source_run_id VARCHAR(64), "
                    "draft_type VARCHAR(40) NOT NULL, "
                    "status VARCHAR(32) NOT NULL"
                    ")"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE ai_approval_requests ("
                    "id VARCHAR(64) PRIMARY KEY, "
                    "family_id VARCHAR(64) NOT NULL, "
                    "conversation_id VARCHAR(64) NOT NULL, "
                    "draft_id VARCHAR(64) NOT NULL, "
                    "draft_version INTEGER NOT NULL, "
                    "draft_schema_version VARCHAR(32) NOT NULL, "
                    "approval_type VARCHAR(40) NOT NULL, "
                    "status VARCHAR(32) NOT NULL, "
                    "request_payload TEXT NOT NULL, "
                    "field_schema TEXT NOT NULL, "
                    "initial_values TEXT NOT NULL, "
                    "submitted_values TEXT NOT NULL, "
                    "created_at DATETIME NOT NULL"
                    ")"
                )
            )
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                module.upgrade()

        insp = inspect(engine)
        assert "ai_run_changesets" in insp.get_table_names()
        cs_cols = {c["name"] for c in insp.get_columns("ai_run_changesets")}
        assert {
            "id",
            "family_id",
            "conversation_id",
            "run_id",
            "approval_request_id",
            "bundle_kind",
            "status",
            "version",
            "idempotency_key",
            "updated_by",
        } <= cs_cols

        draft_cols = {c["name"] for c in insp.get_columns("ai_task_drafts")}
        assert {
            "changeset_id",
            "changeset_seq",
            "source_tool_call_id",
            "temp_ref_key",
            "depends_on_refs",
            "dry_run_status",
            "dry_run_diagnostics",
            "selected_for_commit",
        } <= draft_cols

        approval_cols = {c["name"]: c for c in insp.get_columns("ai_approval_requests")}
        assert approval_cols["draft_id"]["nullable"] is True
        assert "changeset_id" in approval_cols
        assert "changeset_version" in approval_cols

        # Exclusive target CHECK constraint rejects rows with BOTH draft_id and changeset_id NULL.
        with engine.begin() as conn:
            conn.execute(text("PRAGMA foreign_keys=OFF"))
            try:
                conn.execute(
                    text(
                        "INSERT INTO ai_approval_requests "
                        "(id, family_id, conversation_id, draft_id, changeset_id, approval_type, status, "
                        "request_payload, field_schema, initial_values, submitted_values, created_at) "
                        "VALUES ('a-bad-both-null', 'f1', 'c1', NULL, NULL, 'x', 'pending', '{}', '[]', '{}', '{}', '2026-12-03 00:00:00')"
                    )
                )
                raise AssertionError("expected CHECK constraint failure for both NULL")
            except IntegrityError:
                pass

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                module.downgrade()

        insp2 = inspect(engine)
        assert "ai_run_changesets" not in insp2.get_table_names()
        assert "changeset_id" not in {c["name"] for c in insp2.get_columns("ai_task_drafts")}
        assert "changeset_id" not in {c["name"] for c in insp2.get_columns("ai_approval_requests")}

        # Re-upgrade cleanly.
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                module.upgrade()
        assert "ai_run_changesets" in inspect(engine).get_table_names()
    finally:
        engine.dispose()


class H202StagingChangesetTestCase(AIAgentInfraTestCase):
    def test_end_to_end_five_day_plan_mid_run_steer_update_shopping_commit_idempotency_and_revert(self) -> None:
        run_id = "agent_run-h2-02-e2e-steer"
        steered_once = {"done": False}

        def inject_mid_run_steer() -> None:
            if steered_once["done"]:
                return
            steered_once["done"] = True
            with self.SessionLocal() as steer_db:
                res = enqueue_run_steer(
                    steer_db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    run_id=run_id,
                    content="把周三改成两人份",
                    client_message_id="steer-wed-2p",
                )
                steer_db.commit()
                self.assertEqual(res["outcome"], "queued")

        provider = _ScriptedCompositeChangesetProvider(
            use_auto_package=False,
            on_after_meal_plan_staged=None,
        )
        # Hook steer enqueue right after step 2 finishes (in Tx C / before step 3) by wrapping stage_draft_item.
        orig_stage = StagingChangesetService.stage_draft_item

        def stage_and_enqueue_steer(db: Session, **kwargs: Any) -> dict[str, Any]:
            result = orig_stage(db, **kwargs)
            if kwargs.get("draft_type") == "meal_plan" and not steered_once["done"]:
                steered_once["done"] = True
                # Commit current draft before queuing steer in separate session (matches live user steer).
                db.commit()
                with self.SessionLocal() as steer_db:
                    enqueue_run_steer(
                        steer_db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        run_id=run_id,
                        content="把周三改成两人份",
                        client_message_id="steer-wed-2p",
                    )
                    steer_db.commit()
            return result

        with (
            patch_ai_workspace_provider(provider),
            patch.object(StagingChangesetService, "stage_draft_item", side_effect=stage_and_enqueue_steer),
        ):
            resp = self.client.post(
                "/api/ai/chat",
                json={
                    "message": "帮我排下周一到周五的晚餐，汇总缺料放进待买清单",
                    "client_run_id": run_id,
                },
                headers=CHANGESET_HEADERS,
            )

        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["run"]["status"], "waiting_approval")
        self.assertTrue(provider.seen_steer, "mid-run steer should have been consumed before shopping stage")
        self.assertEqual(len(data["included"]["approvals"]), 1)
        approval = data["included"]["approvals"][0]
        self.assertEqual(approval["approval_type"], "changeset.plan_and_shopping")
        self.assertIsNone(approval["draft_id"])
        self.assertTrue(approval["changeset_id"])
        bundle = approval["initial_values"]["changeset"]
        self.assertEqual(bundle["schemaVersion"], "changeset_bundle.v1")
        self.assertEqual([item["draftType"] for item in bundle["items"]], ["meal_plan", "shopping_list"])
        # Verify Wednesday was updated by `changeset.update_item` after mid-run steer!
        meal_items = bundle["items"][0]["payload"]["items"]
        self.assertEqual(len(meal_items), 5)
        self.assertIn("周三改为两人份", meal_items[2]["reason"])
        # Verify shopping quantity reflects updated 2-person Wednesday!
        shop_items = bundle["items"][1]["payload"]["items"]
        self.assertEqual(float(shop_items[0]["quantity"]), 4.0)

        # 1. Confirm execution in ONE click.
        decision_payload = {
            "decision": "approved",
            "draft_version": 1,
            "changeset_version": approval["changeset_version"],
            "values": approval["initial_values"],
        }
        commit_resp = self.client.post(
            f"/api/ai/conversations/{data['conversation_id']}/approvals/{approval['id']}/decision",
            json=decision_payload,
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(commit_resp.status_code, 200, commit_resp.text)
        commit_body = commit_resp.json()
        self.assertEqual(commit_body["approval"]["status"], "approved")
        self.assertEqual(commit_body["changeset"]["status"], "committed")
        self.assertEqual(len(commit_body["operations"]), 2)
        self.assertEqual(commit_body["result_part"]["card"]["data"]["changesetId"], approval["changeset_id"])
        self.assertEqual(len(commit_body["result_part"]["card"]["data"]["childOperations"]), 2)
        self.assertEqual(commit_body["result_part"]["card"]["data"]["revert_availability"], "available")

        with self.SessionLocal() as db:
            self.assertEqual(db.query(FoodPlanItem).count(), 5)
            self.assertEqual(db.query(ShoppingListItem).count(), 1)

        # 2. Duplicate-click idempotency: submitting exact same approval twice does NOT duplicate rows!
        dup_resp = self.client.post(
            f"/api/ai/conversations/{data['conversation_id']}/approvals/{approval['id']}/decision",
            json=decision_payload,
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(dup_resp.status_code, 200, dup_resp.text)
        self.assertEqual(
            [op["id"] for op in dup_resp.json()["operations"]],
            [op["id"] for op in commit_body["operations"]],
        )
        with self.SessionLocal() as db:
            self.assertEqual(db.query(FoodPlanItem).count(), 5)
            self.assertEqual(db.query(ShoppingListItem).count(), 1)

        # Tampered replay after commit must fail with 409.
        tampered_values = {
            "changeset": {
                **approval["initial_values"]["changeset"],
                "items": [
                    {**approval["initial_values"]["changeset"]["items"][0], "selected": False},
                    approval["initial_values"]["changeset"]["items"][1],
                ],
            }
        }
        tampered_resp = self.client.post(
            f"/api/ai/conversations/{data['conversation_id']}/approvals/{approval['id']}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": approval["changeset_version"],
                "values": tampered_values,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(tampered_resp.status_code, 409)

        # 3. 1-hour bundle revert (`POST /api/ai/changesets/{id}/revert`) reverts BOTH operations atomically!
        changeset_id = approval["changeset_id"]
        revert_resp = self.client.post(
            f"/api/ai/changesets/{changeset_id}/revert",
            json={"clientRequestId": "revert-bundle-req-1"},
        )
        self.assertEqual(revert_resp.status_code, 200, revert_resp.text)
        revert_body = revert_resp.json()
        self.assertEqual(revert_body["status"], "reverted")
        self.assertFalse(revert_body["replayed"])
        self.assertEqual(len(revert_body["reverted_operation_ids"]), 2)
        self.assertEqual(revert_body["result_card"]["data"]["result_status"], "reverted")

        with self.SessionLocal() as db:
            self.assertEqual(db.query(FoodPlanItem).count(), 0)
            self.assertEqual(db.query(ShoppingListItem).count(), 0)
            cs = db.get(AIRunChangeset, changeset_id)
            assert cs is not None
            self.assertEqual(cs.status, "reverted")

        # Idempotent revert replay returns replayed=True.
        revert_replay = self.client.post(
            f"/api/ai/changesets/{changeset_id}/revert",
            json={"clientRequestId": "revert-bundle-req-1"},
        )
        self.assertEqual(revert_replay.status_code, 200, revert_replay.text)
        self.assertTrue(revert_replay.json()["replayed"])

    def test_auto_package_check_packages_unsubmitted_staging_changeset(self) -> None:
        provider = _ScriptedCompositeChangesetProvider(use_auto_package=True)
        with patch_ai_workspace_provider(provider):
            resp = self.client.post(
                "/api/ai/chat",
                json={
                    "message": "帮我排五天晚餐并列待买清单",
                    "client_run_id": "agent_run-h2-02-autopackage",
                },
                headers=CHANGESET_HEADERS,
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["run"]["status"], "waiting_approval")
        self.assertEqual(len(data["included"]["approvals"]), 1)
        approval = data["included"]["approvals"][0]
        self.assertEqual(approval["approval_type"], "changeset.plan_and_shopping")
        self.assertEqual(len(approval["initial_values"]["changeset"]["items"]), 2)

    def test_toctou_version_conflict_rolls_back_atomically_and_allows_unchecking_conflicted_item(self) -> None:
        # Seed an existing ShoppingListItem at row_version=1.
        with self.SessionLocal() as db:
            existing_shop = ShoppingListItem(
                id="shop-conflict-target",
                family_id=self.family.id,
                ingredient_id="ingredient-tomato",
                title="番茄",
                quantity=2,
                unit="个",
                done=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(existing_shop)
            db.commit()
            initial_rv = int(existing_shop.row_version)

        # Build a pending changeset with: (1) valid meal_plan create, (2) shopping_list update expecting initial_rv.
        with self.SessionLocal() as db:
            conv_resp = self.client.post(
                "/api/ai/chat",
                json={"message": "先开个会话"},
                headers=CHANGESET_HEADERS,
            )
            self.assertEqual(conv_resp.status_code, 200)
            conv_id = conv_resp.json()["conversation_id"]

            run_id = "agent_run-h2-02-toctou"
            msg_id = "ai_message-h2-02-toctou"
            db.add(
                AIAgentRun(
                    id=run_id,
                    family_id=self.family.id,
                    conversation_id=conv_id,
                    agent_key="workspace_orchestrator",
                    feature_key="ai_workspace_chat",
                    intent="multi_skill",
                    input_summary="冲突回滚测试",
                    output_summary="",
                    status="running",
                    created_by=self.user.id,
                )
            )
            db.add(
                AIMessage(
                    id=msg_id,
                    family_id=self.family.id,
                    conversation_id=conv_id,
                    run_id=run_id,
                    role="assistant",
                    content="",
                    content_type="text",
                    parts=[],
                    status="streaming",
                    timeline_position=99,
                    created_by=self.user.id,
                )
            )
            db.flush()

            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=msg_id,
                draft_type="meal_plan",
                payload={
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan.v1",
                    "items": [
                        {
                            "date": (date.today() + timedelta(days=2)).isoformat(),
                            "mealType": "dinner",
                            "title": "番茄小炒",
                            "foodId": "food-tomato",
                            "recipeId": None,
                            "reason": "冲突回滚测试",
                            "usedInventory": [],
                            "missingIngredients": [],
                        }
                    ],
                    "source": {"days": 1, "mealTypes": ["dinner"]},
                },
                source_tool_call_id="call-mp-1",
                tool_name="meal_plan.create_draft",
            )
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=msg_id,
                draft_type="shopping_list",
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-shop-upd-1",
                            "action": "update",
                            "targetId": "shop-conflict-target",
                            "expectedRowVersion": initial_rv,
                            "before": {"title": "番茄", "quantity": "2", "unit": "个"},
                            "payload": {
                                "title": "番茄",
                                "ingredient_id": "ingredient-tomato",
                                "quantity_mode": "track_quantity",
                                "quantity": "5",
                                "unit": "个",
                                "reason": "多买点",
                            },
                        }
                    ],
                },
                source_tool_call_id="call-shop-1",
                tool_name="shopping.create_draft",
            )
            changeset, approval, _ = StagingChangesetService.submit_changeset_for_approval(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=msg_id,
            )
            changeset_id = changeset.id
            changeset_version = int(changeset.version)
            approval_id = approval.id
            initial_values = dict(approval.initial_values)
            db.commit()

            # Simulate another family member mutating the shopping item BEFORE user clicks confirm!
            target = db.get(ShoppingListItem, "shop-conflict-target")
            assert target is not None
            target.quantity = 9
            db.commit()
            bumped_rv = int(target.row_version)
            self.assertGreater(bumped_rv, initial_rv)

        # User clicks confirm -> HTTP 409 changeset_commit_conflict, ZERO FoodPlanItem rows created!
        conflict_resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{approval_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": changeset_version,
                "values": initial_values,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(conflict_resp.status_code, 409, conflict_resp.text)
        detail = conflict_resp.json()["detail"]
        self.assertEqual(detail["code"], "changeset_commit_conflict")
        self.assertEqual(detail["changeset_id"], changeset_id)
        self.assertEqual(len(detail["conflicts"]), 1)
        conflict = detail["conflicts"][0]
        self.assertEqual(conflict["code"], "stale_row_version")
        self.assertEqual(conflict["expectedRowVersion"], initial_rv)
        self.assertEqual(conflict["currentRowVersion"], bumped_rv)
        self.assertIsNotNone(conflict["currentValue"])
        self.assertTrue(conflict["recoveryHint"])

        with self.SessionLocal() as db:
            # ZERO business writes leaked!
            self.assertEqual(db.query(FoodPlanItem).count(), 0)
            # Approval & changeset stay pending/editable!
            self.assertEqual(db.get(AIApprovalRequest, approval_id).status, "pending")  # type: ignore[union-attr]
            self.assertEqual(db.get(AIRunChangeset, changeset_id).status, "pending_approval")  # type: ignore[union-attr]

        # Recovery action: uncheck conflicted shopping item, keep meal_plan checked, submit cleanly!
        recovered_values = {
            "changeset": {
                **initial_values["changeset"],
                "items": [
                    initial_values["changeset"]["items"][0],
                    {**initial_values["changeset"]["items"][1], "selected": False},
                ],
            }
        }
        ok_resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{approval_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": changeset_version,
                "values": recovered_values,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(ok_resp.status_code, 200, ok_resp.text)
        with self.SessionLocal() as db:
            self.assertEqual(db.query(FoodPlanItem).count(), 1)
            # Unchecked shopping item was NOT modified (still 9 from other family member).
            self.assertEqual(float(db.get(ShoppingListItem, "shop-conflict-target").quantity), 9.0)  # type: ignore[union-attr]

    def test_stale_client_without_changeset_bundle_v1_header_fails_closed(self) -> None:
        provider = _ScriptedCompositeChangesetProvider(use_auto_package=False)
        with patch_ai_workspace_provider(provider):
            resp = self.client.post(
                "/api/ai/chat",
                json={
                    "message": "帮我排五天晚餐并列待买清单",
                    "client_run_id": "agent_run-h2-02-stale-client",
                },
                # Intentionally omit X-Culina-AI-Draft-Contracts!
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["included"]["approvals"], [])
        error_parts = [p for p in data["message"]["parts"] if p.get("type") == "error_recovery"]
        self.assertEqual(len(error_parts), 1)
        self.assertIn("组合方案单", error_parts[0]["text"])

        pending_resp = self.client.get(f"/api/ai/conversations/{data['conversation_id']}/approvals/pending")
        self.assertEqual(pending_resp.status_code, 409)
        self.assertEqual(pending_resp.json()["detail"]["code"], "client_contract_upgrade_required")

    def test_cancel_waiting_changeset_run_cancels_changeset_approval_and_child_drafts(self) -> None:
        provider = _ScriptedCompositeChangesetProvider(use_auto_package=False)
        with patch_ai_workspace_provider(provider):
            resp = self.client.post(
                "/api/ai/chat",
                json={
                    "message": "帮我排五天晚餐并列待买清单",
                    "client_run_id": "agent_run-h2-02-cancel",
                },
                headers=CHANGESET_HEADERS,
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        approval = data["included"]["approvals"][0]
        changeset_id = approval["changeset_id"]

        cancel_resp = self.client.post(f"/api/ai/runs/{data['run']['id']}/cancel")
        self.assertEqual(cancel_resp.status_code, 200, cancel_resp.text)
        self.assertEqual(cancel_resp.json()["run"]["status"], "cancelled")

        with self.SessionLocal() as db:
            cs = db.get(AIRunChangeset, changeset_id)
            ap = db.get(AIApprovalRequest, approval["id"])
            drafts = list(db.scalars(select(AITaskDraft).where(AITaskDraft.changeset_id == changeset_id)))
            assert cs is not None and ap is not None
            self.assertEqual(cs.status, "cancelled")
            self.assertEqual(ap.status, "cancelled")
            self.assertTrue(drafts)
            self.assertTrue(all(d.status == "cancelled" for d in drafts))

    def test_revert_changeset_rejects_after_one_hour_window(self) -> None:
        provider = _ScriptedCompositeChangesetProvider(use_auto_package=False)
        with patch_ai_workspace_provider(provider):
            resp = self.client.post(
                "/api/ai/chat",
                json={
                    "message": "帮我排五天晚餐并列待买清单",
                    "client_run_id": "agent_run-h2-02-revert-expired",
                },
                headers=CHANGESET_HEADERS,
            )
        data = resp.json()
        approval = data["included"]["approvals"][0]
        commit_resp = self.client.post(
            f"/api/ai/conversations/{data['conversation_id']}/approvals/{approval['id']}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": approval["changeset_version"],
                "values": approval["initial_values"],
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(commit_resp.status_code, 200, commit_resp.text)

        # Age all child operations past 1 hour window.
        with self.SessionLocal() as db:
            ops = list(
                db.scalars(select(AIOperation).where(AIOperation.approval_request_id == approval["id"]))
            )
            expired_at = utcnow() - timedelta(minutes=5)
            for op in ops:
                op.revertible_until = expired_at
            db.commit()

        revert_resp = self.client.post(
            f"/api/ai/changesets/{approval['changeset_id']}/revert",
            json={"clientRequestId": "revert-expired-1"},
        )
        self.assertEqual(revert_resp.status_code, 409)
        self.assertEqual(revert_resp.json()["detail"]["code"], "revert_expired")
