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

    def __init__(self, *, use_auto_package: bool = False, on_after_meal_plan_staged=None, day_offset: int = 1) -> None:
        self.use_auto_package = use_auto_package
        self.on_after_meal_plan_staged = on_after_meal_plan_staged
        self.day_offset = day_offset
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
        base_day = date.today() + timedelta(days=self.day_offset)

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
                        "schemaVersion": "meal_plan_operation.v1",
                        "operations": [
                            {"operationId": f"op-mp-{idx}", "action": "create", "payload": item}
                            for idx, item in enumerate(items)
                        ],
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
                        "schemaVersion": "meal_plan_operation.v1",
                        "operations": [
                            {"operationId": f"op-mp-upd-{idx}", "action": "create", "payload": item}
                            for idx, item in enumerate(updated_items)
                        ],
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
                        "schemaVersion": "shopping_list_operation.v1",
                        "operations": [
                            {
                                "operationId": "op-shop-stage-1",
                                "action": "create",
                                "payload": {
                                    "ingredientId": "ingredient-tomato",
                                    "title": "番茄",
                                    "quantity": 4 if self.seen_steer else 3,
                                    "unit": "个",
                                    "reason": "五天晚餐缺料（周三两人份已加量）" if self.seen_steer else "五天晚餐缺料",
                                },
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
        meal_ops = bundle["items"][0]["payload"]["operations"]
        self.assertEqual(len(meal_ops), 5)
        self.assertIn("周三改为两人份", meal_ops[2]["payload"]["reason"])
        # Verify shopping quantity reflects updated 2-person Wednesday!
        shop_ops = bundle["items"][1]["payload"]["operations"]
        self.assertEqual(float(shop_ops[0]["payload"]["quantity"]), 4.0)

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
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-mp-conflict-1",
                            "action": "create",
                            "payload": {
                                "date": (date.today() + timedelta(days=2)).isoformat(),
                                "mealType": "dinner",
                                "title": "番茄小炒",
                                "foodId": "food-tomato",
                                "recipeId": None,
                                "reason": "冲突回滚测试",
                                "usedInventory": [],
                                "missingIngredients": [],
                            },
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
        self.assertEqual(detail["changesetId"], changeset_id)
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

    def test_file_backed_session_commits_flushed_staging_changeset_and_submit(self) -> None:
        """Regression for P0: non-StaticPool sessions must commit db.flush()-only tool mutations."""
        import tempfile
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from sqlalchemy.orm import sessionmaker
        from app.api.ai import router as ai_router
        from app.core.deps import get_current_auth
        from app.core.enums import FoodType, IngredientExpiryMode, MembershipStatus, UserRole
        from app.db.base import Base
        from app.db.session import get_db
        from app.models.domain import Family, Food, Ingredient, Membership, User

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "h2_02_file.db"
            engine = create_engine(
                f"sqlite:///{db_path}",
                connect_args={"check_same_thread": False},
                future=True,
            )
            Base.metadata.create_all(engine)
            SessionFactory = sessionmaker(
                bind=engine,
                autoflush=False,
                autocommit=False,
                expire_on_commit=False,
                future=True,
            )
            try:
                with SessionFactory() as seed_db:
                    family = Family(id="fam-file-1", name="文件库家庭", motto="", location="")
                    user = User(id="user-file-1", username="file-owner", display_name="文件库测试", avatar_seed="", is_active=True)
                    membership = Membership(
                        id="mem-file-1",
                        family_id=family.id,
                        user_id=user.id,
                        role=UserRole.OWNER,
                        status=MembershipStatus.ACTIVE,
                    )
                    tomato_ing = Ingredient(
                        id="ingredient-tomato",
                        family_id=family.id,
                        name="番茄",
                        category="蔬菜",
                        default_unit="个",
                        unit_conversions=[],
                        default_storage="冷藏",
                        default_expiry_mode=IngredientExpiryMode.NONE,
                        notes="",
                    )
                    food_tomato = Food(
                        id="food-tomato",
                        family_id=family.id,
                        name="番茄小炒",
                        type=FoodType.SELF_MADE,
                        category="家常菜",
                        created_by=user.id,
                        updated_by=user.id,
                    )
                    seed_db.add_all([family, user, membership, tomato_ing, food_tomato])
                    seed_db.commit()

                file_app = FastAPI()
                file_app.include_router(ai_router)
                def _override_db():
                    with SessionFactory() as session:
                        yield session
                file_app.dependency_overrides[get_db] = _override_db
                file_app.dependency_overrides[get_current_auth] = lambda: (user, membership)

                provider = _ScriptedCompositeChangesetProvider(use_auto_package=False)
                with patch_ai_workspace_provider(provider):
                    with TestClient(file_app) as file_client:
                        resp = file_client.post(
                            "/api/ai/chat",
                            json={
                                "message": "帮我排五天晚餐并列待买清单",
                                "client_run_id": "agent_run-h2-02-file-backed",
                            },
                            headers=CHANGESET_HEADERS,
                        )
                self.assertEqual(resp.status_code, 200, resp.text)
                payload = resp.json()
                self.assertEqual(len(payload["included"]["approvals"]), 1)

                # Verify in a BRAND NEW session against the file DB that changeset, drafts & approval persisted!
                with SessionFactory() as verify_db:
                    cs_rows = list(verify_db.scalars(select(AIRunChangeset).where(AIRunChangeset.run_id == "agent_run-h2-02-file-backed")))
                    draft_rows = list(verify_db.scalars(select(AITaskDraft).where(AITaskDraft.source_run_id == "agent_run-h2-02-file-backed")))
                    ap_rows = list(verify_db.scalars(select(AIApprovalRequest).where(AIApprovalRequest.run_id == "agent_run-h2-02-file-backed")))
                    self.assertEqual(len(cs_rows), 1)
                    self.assertEqual(cs_rows[0].status, "pending_approval")
                    self.assertEqual(len(draft_rows), 2)
                    self.assertEqual(len(ap_rows), 1)
                    self.assertEqual(ap_rows[0].changeset_id, cs_rows[0].id)
            finally:
                engine.dispose()

    def test_non_streaming_changeset_approval_completes_run_and_allows_followup_chat(self) -> None:
        """Regression for P1: non-streaming changeset approval must complete the run (not leave it running)."""
        from app.models.domain import AIConversation, AIRunTapeEntry

        provider = _ScriptedCompositeChangesetProvider(use_auto_package=False)
        with patch_ai_workspace_provider(provider):
            resp = self.client.post(
                "/api/ai/chat",
                json={
                    "message": "帮我排五天晚餐并列待买清单",
                    "client_run_id": "agent_run-h2-02-nonstream-complete",
                },
                headers=CHANGESET_HEADERS,
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        conv_id = data["conversation_id"]
        run_id = data["run"]["id"]
        approval = data["included"]["approvals"][0]

        commit_resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{approval['id']}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": approval["changeset_version"],
                "values": approval["initial_values"],
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(commit_resp.status_code, 200, commit_resp.text)

        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            conv = db.get(AIConversation, conv_id)
            assert run is not None and conv is not None
            self.assertEqual(run.status, "completed")
            self.assertEqual(conv.last_run_status, "completed")
            outcome_entries = list(
                db.scalars(
                    select(AIRunTapeEntry).where(
                        AIRunTapeEntry.run_id == run_id,
                        AIRunTapeEntry.entry_type == "approval_outcome",
                    )
                )
            )
            self.assertTrue(outcome_entries)
            self.assertEqual(outcome_entries[-1].content_json.get("changesetId"), approval["changeset_id"])
            self.assertIn("meal_plan", outcome_entries[-1].content_json.get("draftTypes", []))
            self.assertIn("shopping_list", outcome_entries[-1].content_json.get("draftTypes", []))

        # Follow-up chat in the SAME conversation must NOT be rejected with 409!
        class _QuickReplyProvider(BaseChatProvider, SingleTurnModelProvider):
            model_name = "quick-followup"
            def __init__(self) -> None:
                self.single_turn = self
            @property
            def capabilities(self) -> ModelCapabilities:
                return ModelCapabilities(
                    protocol="openai_chat",
                    supports_vision=False,
                    supports_prompt_cache=False,
                    supports_temperature=True,
                    supports_strict_tools=False,
                    reasoning_mode="none",
                    max_context_tokens=64000,
                    max_output_tokens=1024,
                )
            def generate(self, *, system: str, user: str) -> ChatProviderResult:
                return ChatProviderResult(text="好的，已经记住啦。", status="completed", model=self.model_name)
            def stream_generate(self, *, system: str, user: str):
                yield "好的，已经记住啦。"
            def stream_turn(self, request: SingleTurnRequest):
                del request
                yield ModelStreamEvent(kind="text_delta", text_delta="好的，已经记住啦。")
                yield ModelStreamEvent(
                    kind="turn_completed",
                    result=SingleTurnResult(text="好的，已经记住啦。", tool_calls=[], reported_model=self.model_name),
                )

        with patch_ai_workspace_provider(_QuickReplyProvider()):
            followup_resp = self.client.post(
                "/api/ai/chat",
                json={
                    "conversation_id": conv_id,
                    "message": "谢谢",
                    "client_run_id": "agent_run-h2-02-followup-ok",
                },
                headers=CHANGESET_HEADERS,
            )
        self.assertEqual(followup_resp.status_code, 200, followup_resp.text)

    def test_revoked_conversation_sharing_blocks_changeset_commit_and_revert(self) -> None:
        """Regression for Codex P0: revoking conversation sharing blocks non-owner commit & revert."""
        from app.core.deps import get_current_auth
        from app.core.enums import AIConversationVisibility, MembershipStatus, UserRole
        from app.models.domain import AIConversation, Membership, User

        provider = _ScriptedCompositeChangesetProvider(use_auto_package=False)
        with patch_ai_workspace_provider(provider):
            resp = self.client.post(
                "/api/ai/chat",
                json={
                    "message": "帮我排五天晚餐并列待买清单",
                    "client_run_id": "agent_run-h2-02-auth-revoke",
                },
                headers=CHANGESET_HEADERS,
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        conv_id = data["conversation_id"]
        approval = data["included"]["approvals"][0]
        changeset_id = approval["changeset_id"]

        # Add a second family member (not the conversation owner) and revoke sharing (PRIVATE).
        with self.SessionLocal() as db:
            other_user = User(
                id="user-member-2",
                username="member-2",
                display_name="家庭成员B",
                avatar_seed="",
                is_active=True,
            )
            other_membership = Membership(
                id="mem-member-2",
                family_id=self.family.id,
                user_id=other_user.id,
                role=UserRole.OWNER,
                status=MembershipStatus.ACTIVE,
            )
            db.add_all([other_user, other_membership])
            conv = db.get(AIConversation, conv_id)
            assert conv is not None
            conv.visibility = AIConversationVisibility.PRIVATE
            db.commit()

        prev_auth = self.client.app.dependency_overrides[get_current_auth]
        try:
            # Non-owner cannot commit changeset in a PRIVATE conversation.
            self.client.app.dependency_overrides[get_current_auth] = lambda: (other_user, other_membership)
            blocked_commit = self.client.post(
                f"/api/ai/conversations/{conv_id}/approvals/{approval['id']}/decision",
                json={
                    "decision": "approved",
                    "draft_version": 1,
                    "changeset_version": approval["changeset_version"],
                    "values": approval["initial_values"],
                },
                headers=CHANGESET_HEADERS,
            )
            self.assertEqual(blocked_commit.status_code, 404, blocked_commit.text)

            # Owner commits cleanly.
            self.client.app.dependency_overrides[get_current_auth] = prev_auth
            owner_commit = self.client.post(
                f"/api/ai/conversations/{conv_id}/approvals/{approval['id']}/decision",
                json={
                    "decision": "approved",
                    "draft_version": 1,
                    "changeset_version": approval["changeset_version"],
                    "values": approval["initial_values"],
                },
                headers=CHANGESET_HEADERS,
            )
            self.assertEqual(owner_commit.status_code, 200, owner_commit.text)

            # Even as family OWNER, another member cannot revert a changeset inside a PRIVATE conversation!
            self.client.app.dependency_overrides[get_current_auth] = lambda: (other_user, other_membership)
            blocked_revert = self.client.post(
                f"/api/ai/changesets/{changeset_id}/revert",
                json={"clientRequestId": "rev-blocked-private-1"},
            )
            self.assertEqual(blocked_revert.status_code, 404, blocked_revert.text)
        finally:
            self.client.app.dependency_overrides[get_current_auth] = prev_auth

    def test_stale_row_version_conflict_apply_latest_state_and_resubmit_succeeds(self) -> None:
        """Regression for P1: 409 conflict carries canonical currentValue + allows apply-latest resubmit."""
        with self.SessionLocal() as db:
            target = ShoppingListItem(
                id="shop-apply-latest-1",
                family_id=self.family.id,
                ingredient_id="ingredient-tomato",
                title="番茄",
                quantity=2,
                unit="个",
                done=False,
                row_version=1,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(target)
            db.commit()

        class _UpdateShoppingProvider(BaseChatProvider, SingleTurnModelProvider):
            model_name = "scripted-apply-latest"
            def __init__(self) -> None:
                self.turn = 0
                self.single_turn = self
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
            def generate(self, *, system: str, user: str) -> ChatProviderResult:
                return ChatProviderResult(text="已处理。", status="completed", model=self.model_name)
            def stream_generate(self, *, system: str, user: str):
                yield "已处理。"
            def stream_turn(self, request: SingleTurnRequest):
                del request
                self.turn += 1
                base_day = date.today() + timedelta(days=2)
                if self.turn == 1:
                    tc_inject = SingleTurnToolCall(
                        id="call_al_inject",
                        name="skill.inject",
                        model_name="skill__inject",
                        args={"skills": ["meal_plan", "shopping_list"], "reason": "排晚餐并修改待买数量"},
                    )
                    yield ModelStreamEvent(
                        kind="turn_completed",
                        result=SingleTurnResult(text="", tool_calls=[tc_inject], reported_model=self.model_name),
                    )
                    return
                if self.turn == 2:
                    tc1 = SingleTurnToolCall(
                        id="call_al_plan",
                        name="meal_plan.create_draft",
                        model_name="meal_plan__create_draft",
                        args={
                            "stageInChangeset": True,
                            "draft": {
                                "draftType": "meal_plan",
                                "schemaVersion": "meal_plan_operation.v1",
                                "operations": [
                                    {
                                        "operationId": "op-al-plan-1",
                                        "action": "create",
                                        "payload": {
                                            "date": base_day.isoformat(),
                                            "mealType": "dinner",
                                            "foodId": "food-tomato",
                                            "title": "番茄小炒",
                                        },
                                    }
                                ],
                            },
                        },
                    )
                    yield ModelStreamEvent(
                        kind="turn_completed",
                        result=SingleTurnResult(text="", tool_calls=[tc1], reported_model=self.model_name),
                    )
                    return
                if self.turn == 3:
                    tc2 = SingleTurnToolCall(
                        id="call_al_shop",
                        name="shopping.create_draft",
                        model_name="shopping__create_draft",
                        args={
                            "stageInChangeset": True,
                            "draft": {
                                "draftType": "shopping_list",
                                "schemaVersion": "shopping_list_operation.v1",
                                "operations": [
                                    {
                                        "operationId": "op-shop-al-1",
                                        "action": "update",
                                        "targetId": "shop-apply-latest-1",
                                        "expectedRowVersion": 1,
                                        "payload": {
                                            "title": "番茄",
                                            "quantity": 6,
                                            "unit": "个",
                                        },
                                    }
                                ],
                            },
                        },
                    )
                    yield ModelStreamEvent(
                        kind="turn_completed",
                        result=SingleTurnResult(text="", tool_calls=[tc2], reported_model=self.model_name),
                    )
                    return
                tc3 = SingleTurnToolCall(
                    id="call_al_submit",
                    name="changeset.submit",
                    model_name="changeset__submit",
                    args={"title": "计划并调整待买数量", "summary": "请确认"},
                )
                yield ModelStreamEvent(
                    kind="turn_completed",
                    result=SingleTurnResult(text="", tool_calls=[tc3], reported_model=self.model_name),
                )

        with patch_ai_workspace_provider(_UpdateShoppingProvider()):
            chat_resp = self.client.post(
                "/api/ai/chat",
                json={"message": "安排晚餐并修改番茄待买数量", "client_run_id": "agent_run-h2-02-apply-latest"},
                headers=CHANGESET_HEADERS,
            )
        self.assertEqual(chat_resp.status_code, 200, chat_resp.text)
        data = chat_resp.json()
        approval = data["included"]["approvals"][0]

        # Simulate concurrent family edit bumping row_version 1 -> 2.
        with self.SessionLocal() as db:
            row = db.get(ShoppingListItem, "shop-apply-latest-1")
            assert row is not None
            row.quantity = 4
            row.row_version = 2
            db.commit()

        # First commit fails with 409 + canonical currentValue + camelCase metadata!
        conflict_resp = self.client.post(
            f"/api/ai/conversations/{data['conversation_id']}/approvals/{approval['id']}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": approval["changeset_version"],
                "values": approval["initial_values"],
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(conflict_resp.status_code, 409, conflict_resp.text)
        detail = conflict_resp.json()["detail"]
        self.assertEqual(detail["code"], "changeset_commit_conflict")
        self.assertEqual(detail["changesetId"], approval["changeset_id"])
        self.assertEqual(detail["changesetVersion"], approval["changeset_version"])
        self.assertNotIn("changeset_id", detail)
        self.assertNotIn("changeset_version", detail)
        conflict_item = detail["conflicts"][0]
        self.assertEqual(conflict_item["code"], "stale_row_version")
        self.assertEqual(conflict_item["currentRowVersion"], 2)
        current_val = conflict_item["currentValue"]
        self.assertEqual(current_val["id"], "shop-apply-latest-1")
        self.assertEqual(current_val["row_version"], 2)
        self.assertIn("label", current_val)
        self.assertIn("summary", current_val)
        self.assertIsInstance(current_val["payload"], dict)

        # Apply latest state (like frontend「应用最新状态」button) while preserving user quantity=8!
        import copy
        patched_values = copy.deepcopy(approval["initial_values"])
        for entry in patched_values["changeset"]["items"]:
            if entry["draftType"] == "shopping_list":
                entry["payload"]["operations"][0]["expectedRowVersion"] = current_val["row_version"]
                entry["payload"]["operations"][0]["before"] = current_val["payload"]
                entry["payload"]["operations"][0]["payload"]["quantity"] = 8

        resubmit_resp = self.client.post(
            f"/api/ai/conversations/{data['conversation_id']}/approvals/{approval['id']}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": approval["changeset_version"],
                "values": patched_values,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(resubmit_resp.status_code, 200, resubmit_resp.text)
        with self.SessionLocal() as db:
            self.assertEqual(db.query(FoodPlanItem).count(), 1)
            updated_shop = db.get(ShoppingListItem, "shop-apply-latest-1")
            assert updated_shop is not None
            self.assertEqual(float(updated_shop.quantity), 8.0)

    def test_changeset_update_item_rejects_shopping_set_done_true(self) -> None:
        """Regression for Codex P1: catalog-bound shopping set_done(done=True) cannot bypass intake via changeset.update_item."""
        from app.models.domain import AIConversation, Ingredient

        with self.SessionLocal() as db:
            milk_ing = Ingredient(
                id="ing-set-done-1",
                family_id=self.family.id,
                name="牛奶",
                category="乳制品",
                default_unit="盒",
                default_storage="冷藏",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            shop_item = ShoppingListItem(
                id="shop-set-done-1",
                family_id=self.family.id,
                ingredient_id=milk_ing.id,
                title="牛奶",
                quantity=1,
                unit="盒",
                done=False,
                row_version=1,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            free_item = ShoppingListItem(
                id="shop-set-done-free-1",
                family_id=self.family.id,
                title="保鲜膜",
                quantity=1,
                unit="卷",
                done=False,
                row_version=1,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            conv = AIConversation(
                id="conv-set-done-1",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                prompt="",
                response="",
                title="采购校验",
                created_by=self.user.id,
            )
            run = AIAgentRun(
                id="run-set-done-1",
                family_id=self.family.id,
                conversation_id=conv.id,
                agent_key="workspace_assistant",
                feature_key="ai_chat",
                intent="shopping_list",
                status="running",
                model="test",
                created_by=self.user.id,
            )
            db.add_all([milk_ing, shop_item, free_item, conv, run])
            db.flush()
            staged = StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv.id,
                run_id=run.id,
                message_id=None,
                draft_type="shopping_list",
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {"operationId": "op-stage-milk-1", "action": "create", "payload": {"title": "牛奶", "quantity": 1, "unit": "盒"}}
                    ],
                },
            )
            update_res = StagingChangesetService.update_staged_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                run_id=run.id,
                item_draft_id=staged["itemDraftId"],
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-done-1",
                            "action": "set_done",
                            "targetId": "shop-set-done-1",
                            "expectedRowVersion": 1,
                            "payload": {"done": True},
                        }
                    ],
                },
            )
            self.assertEqual(update_res["dryRunStatus"], "error")
            updated_draft = db.get(AITaskDraft, staged["itemDraftId"])
            assert updated_draft is not None
            self.assertEqual(updated_draft.dry_run_status, "error")
            self.assertTrue(
                any(d.get("code") == "shopping_completion_requires_inventory_intake" for d in update_res["diagnostics"])
            )
            free_update_res = StagingChangesetService.update_staged_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                run_id=run.id,
                item_draft_id=staged["itemDraftId"],
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-done-free-1",
                            "action": "set_done",
                            "targetId": "shop-set-done-free-1",
                            "expectedRowVersion": 1,
                            "payload": {"done": True},
                        }
                    ],
                },
            )
            self.assertEqual(free_update_res["dryRunStatus"], "valid")

    def test_crash_recovery_on_staged_draft_does_not_raise_approval_required(self) -> None:
        """Regression for Codex P1: recovering a staged draft must NOT trigger ApprovalRequired."""
        from app.ai.harness.tape import find_existing_side_effect_receipt
        from app.models.domain import AIConversation

        with self.SessionLocal() as db:
            conv = AIConversation(
                id="conv-crash-stage-1",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                prompt="",
                response="",
                title="崩溃恢复",
                created_by=self.user.id,
            )
            run = AIAgentRun(
                id="run-crash-stage-1",
                family_id=self.family.id,
                conversation_id=conv.id,
                agent_key="workspace_assistant",
                feature_key="ai_chat",
                intent="meal_planning",
                status="running",
                model="test",
                created_by=self.user.id,
            )
            db.add_all([conv, run])
            db.flush()
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv.id,
                run_id=run.id,
                message_id=None,
                draft_type="meal_plan",
                payload={
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-crash-plan-1",
                            "action": "create",
                            "payload": {
                                "date": (date.today() + timedelta(days=1)).isoformat(),
                                "mealType": "dinner",
                                "foodId": "food-tomato",
                                "title": "番茄小炒",
                            },
                        }
                    ],
                },
                source_tool_call_id="call_staged_crash_1",
            )
            db.commit()

            receipt = find_existing_side_effect_receipt(
                db,
                family_id=self.family.id,
                run_id=run.id,
                tool_call_id="call_staged_crash_1",
            )
            assert receipt is not None
            self.assertTrue(receipt.get("staged"))
            self.assertEqual(receipt.get("recoveredFrom"), "ai_task_draft")
            from app.services.ai_contracts.status import is_draft_pending
            should_trigger_approval = (
                receipt.get("recoveredFrom") == "ai_task_draft"
                and is_draft_pending(receipt.get("status"))
                and not receipt.get("staged")
            )
            self.assertFalse(should_trigger_approval)

    def test_changeset_revert_cross_changeset_request_id_reuse_rejected_and_replay_returns_result_card(self) -> None:
        """Regression for Codex P1/P2: replay returns reverted result_card; cross-changeset ID reuse returns 409."""
        # Create and commit changeset #1 (days +1..+5).
        with patch_ai_workspace_provider(_ScriptedCompositeChangesetProvider(use_auto_package=False, day_offset=1)):
            r1 = self.client.post(
                "/api/ai/chat",
                json={"message": "帮我排五天晚餐并列待买清单", "client_run_id": "agent_run-h2-02-rev-id-1"},
                headers=CHANGESET_HEADERS,
            )
        d1 = r1.json()
        ap1 = d1["included"]["approvals"][0]
        c1 = self.client.post(
            f"/api/ai/conversations/{d1['conversation_id']}/approvals/{ap1['id']}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": ap1["changeset_version"],
                "values": ap1["initial_values"],
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(c1.status_code, 200, c1.text)

        # Create and commit changeset #2 on non-overlapping dates (days +10..+14).
        with patch_ai_workspace_provider(_ScriptedCompositeChangesetProvider(use_auto_package=False, day_offset=10)):
            r2 = self.client.post(
                "/api/ai/chat",
                json={"message": "帮我排五天晚餐并列待买清单", "client_run_id": "agent_run-h2-02-rev-id-2"},
                headers=CHANGESET_HEADERS,
            )
        d2 = r2.json()
        ap2 = d2["included"]["approvals"][0]
        c2 = self.client.post(
            f"/api/ai/conversations/{d2['conversation_id']}/approvals/{ap2['id']}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": ap2["changeset_version"],
                "values": ap2["initial_values"],
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(c2.status_code, 200, c2.text)

        shared_req_id = "shared-revert-id-global-1"
        # Revert changeset #2 first (so shopping item merge rollback order is clean!).
        rev2 = self.client.post(
            f"/api/ai/changesets/{ap2['changeset_id']}/revert",
            json={"clientRequestId": shared_req_id},
        )
        self.assertEqual(rev2.status_code, 200, rev2.text)
        self.assertFalse(rev2.json()["replayed"])
        self.assertIsNotNone(rev2.json()["result_card"])
        self.assertEqual(rev2.json()["result_card"]["data"]["result_status"], "reverted")

        # Same-changeset replay MUST return replayed=True AND non-null reverted result_card!
        rev2_replay = self.client.post(
            f"/api/ai/changesets/{ap2['changeset_id']}/revert",
            json={"clientRequestId": shared_req_id},
        )
        self.assertEqual(rev2_replay.status_code, 200, rev2_replay.text)
        self.assertTrue(rev2_replay.json()["replayed"])
        self.assertIsNotNone(rev2_replay.json()["result_card"])
        self.assertEqual(rev2_replay.json()["result_card"]["data"]["result_status"], "reverted")

        # Reusing the SAME clientRequestId against changeset #1 MUST fail with 409 revert_request_id_reused!
        rev1_reused = self.client.post(
            f"/api/ai/changesets/{ap1['changeset_id']}/revert",
            json={"clientRequestId": shared_req_id},
        )
        self.assertEqual(rev1_reused.status_code, 409, rev1_reused.text)
        self.assertEqual(rev1_reused.json()["detail"]["code"], "revert_request_id_reused")

    def test_legacy_client_projection_filters_changeset_timeline_events_and_staged_drafts(self) -> None:
        """Regression for P2: legacy clients without changeset_bundle.v1 don't leak raw timeline_events or drafts."""
        from app.services.ai_client_projection import project_ai_chat_response
        from app.services.ai_contracts.draft_contracts import DraftContractCapabilities

        legacy_caps = DraftContractCapabilities(values=frozenset())
        raw_chat_payload = {
            "conversation_id": "conv-1",
            "message": {"id": "m-1", "parts": []},
            "timeline_events": [
                {
                    "sequence": 1,
                    "event_type": "message_part_upsert",
                    "payload": {
                        "part": {
                            "id": "ap-part-1",
                            "type": "approval_request",
                            "approval": {"id": "ap-1", "changeset_id": "cs-1"},
                        }
                    },
                }
            ],
            "included": {
                "drafts": [{"id": "d-1", "changeset_id": "cs-1", "payload": {"secret": True}}],
                "approvals": [{"id": "ap-1", "changeset_id": "cs-1"}],
                "result_cards": [],
            },
            "events": [],
        }
        projected = project_ai_chat_response(raw_chat_payload, legacy_caps)
        self.assertEqual(projected["included"]["drafts"], [])
        self.assertEqual(projected["included"]["approvals"], [])
        projected_part = projected["timeline_events"][0]["payload"]["part"]
        self.assertEqual(projected_part["type"], "error_recovery")
        self.assertIn("组合方案单", projected_part["text"])

        # Legacy client must NOT get a clickable single-op revert button on a changeset result card.
        raw_card = {
            "id": "operation-result:cs-1",
            "type": "operation_result",
            "title": "组合方案执行结果",
            "data": {
                "changeset_id": "cs-1",
                "operation_id": "op-1",
                "revert_availability": "available",
                "revertible_until": "2099-01-01T00:00:00Z",
            },
        }
        projected_with_card = project_ai_chat_response(
            {
                "conversation_id": "conv-1",
                "message": {
                    "id": "m-1",
                    "parts": [{"id": "p-1", "type": "result_card", "card": raw_card}],
                },
                "included": {"drafts": [], "approvals": [], "result_cards": [raw_card]},
                "events": [],
            },
            legacy_caps,
        )
        self.assertEqual(
            projected_with_card["message"]["parts"][0]["card"]["data"]["revert_availability"],
            "unsupported",
        )
        self.assertIsNone(
            projected_with_card["message"]["parts"][0]["card"]["data"]["revertible_until"]
        )
        self.assertEqual(
            projected_with_card["included"]["result_cards"][0]["data"]["revert_availability"],
            "unsupported",
        )

    def test_finalize_run_cancellation_cancels_pending_changeset_approval_without_type_error(self) -> None:
        """Regression for R2 P1 #1: finalize_run_cancellation syncs cancelled changeset approval part cleanly."""
        from app.services.ai_operations.run_cancellation import finalize_run_cancellation

        provider = _ScriptedCompositeChangesetProvider(use_auto_package=False)
        with patch_ai_workspace_provider(provider):
            resp = self.client.post(
                "/api/ai/chat",
                json={
                    "message": "帮我排五天晚餐并列待买清单",
                    "client_run_id": "agent_run-h2-02-r2-cancel-finalize",
                },
                headers=CHANGESET_HEADERS,
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        run_id = data["run"]["id"]
        approval_id = data["included"]["approvals"][0]["id"]
        changeset_id = data["included"]["approvals"][0]["changeset_id"]

        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            assert run is not None
            run.status = "running"
            db.flush()
            finalize_run_cancellation(db, run=run)
            db.commit()

            cs = db.get(AIRunChangeset, changeset_id)
            ap = db.get(AIApprovalRequest, approval_id)
            assert cs is not None and ap is not None
            self.assertEqual(cs.status, "cancelled")
            self.assertEqual(ap.status, "cancelled")
            msg = db.get(AIMessage, ap.message_id) if ap.message_id else None
            assert msg is not None
            approval_parts = [
                p for p in (msg.parts or [])
                if isinstance(p, dict) and p.get("type") == "approval_request"
            ]
            self.assertTrue(approval_parts)
            self.assertEqual(approval_parts[0]["approval"]["status"], "cancelled")

    def test_single_operation_revert_blocks_changeset_child_operation(self) -> None:
        """Regression for R2 P1 #2: single-op revert endpoint MUST reject child operations of a Changeset."""
        with patch_ai_workspace_provider(_ScriptedCompositeChangesetProvider(use_auto_package=False)):
            resp = self.client.post(
                "/api/ai/chat",
                json={
                    "message": "帮我排五天晚餐并列待买清单",
                    "client_run_id": "agent_run-h2-02-r2-single-op-block",
                },
                headers=CHANGESET_HEADERS,
            )
        self.assertEqual(resp.status_code, 200, resp.text)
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
        child_op_id = commit_resp.json()["operation"]["id"]

        blocked_resp = self.client.post(
            f"/api/ai/operations/{child_op_id}/revert",
            json={"client_request_id": "single-child-revert-blocked-1"},
        )
        self.assertEqual(blocked_resp.status_code, 409, blocked_resp.text)
        self.assertEqual(blocked_resp.json()["detail"]["code"], "operation_not_revertible")
        self.assertIn("组合方案", blocked_resp.json()["detail"]["message"])
        # Business rows remain untouched!
        with self.SessionLocal() as db:
            self.assertEqual(db.query(FoodPlanItem).count(), 5)
            self.assertEqual(db.query(ShoppingListItem).count(), 1)

    def test_run_recovery_reconstructs_approval_interrupt_checkpoint_for_pending_changeset(self) -> None:
        """Regression for R2 P1 #4: crashing after changeset.submit commit before checkpoint still recovers."""
        from app.services.ai_operations.run_recovery import _project_recovery

        with patch_ai_workspace_provider(_ScriptedCompositeChangesetProvider(use_auto_package=False)):
            resp = self.client.post(
                "/api/ai/chat",
                json={
                    "message": "帮我排五天晚餐并列待买清单",
                    "client_run_id": "agent_run-h2-02-r2-recovery-ckpt",
                },
                headers=CHANGESET_HEADERS,
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        run_id = data["run"]["id"]
        approval = data["included"]["approvals"][0]

        # Simulate crash between changeset.submit commit and workspace_runner checkpoint write.
        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            assert run is not None
            run.status = "running"
            run.execution_state = {}
            db.flush()
            _project_recovery(db, run, provider_started=True)
            db.commit()

            recovered = db.get(AIAgentRun, run_id)
            assert recovered is not None
            self.assertEqual(recovered.status, "waiting_approval")
            self.assertEqual((recovered.execution_state or {}).get("nextNode"), "approval_interrupt")
            wf_state = (recovered.execution_state or {}).get("workflowState") or {}
            self.assertEqual(wf_state.get("run_id"), run_id)
            self.assertEqual(wf_state.get("pending_approval_id"), approval["id"])

    def test_permanent_changeset_revert_conflict_persists_blocked_state_across_reload(self) -> None:
        """Regression for R2 P2 #8: permanent revert conflict persists revert_blocked_code & blocked result card."""
        with patch_ai_workspace_provider(_ScriptedCompositeChangesetProvider(use_auto_package=False)):
            resp = self.client.post(
                "/api/ai/chat",
                json={
                    "message": "帮我排五天晚餐并列待买清单",
                    "client_run_id": "agent_run-h2-02-r2-perm-block",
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

        # Mutate one of the created FoodPlanItems so meal_plan revert hits revert_target_changed.
        with self.SessionLocal() as db:
            plan_item = db.scalar(select(FoodPlanItem).limit(1))
            assert plan_item is not None
            plan_item.row_version = int(plan_item.row_version) + 1
            db.commit()

        revert_resp = self.client.post(
            f"/api/ai/changesets/{approval['changeset_id']}/revert",
            json={"clientRequestId": "rev-perm-block-1"},
        )
        self.assertEqual(revert_resp.status_code, 409, revert_resp.text)
        conflict_detail = revert_resp.json()["detail"]
        self.assertEqual(conflict_detail["code"], "revert_target_changed")
        self.assertEqual(conflict_detail["replayed"], False)
        self.assertEqual(conflict_detail["projection"]["revert_availability"], "blocked")
        self.assertEqual(conflict_detail["projection"]["revert_blocked_code"], "revert_target_changed")
        self.assertEqual(conflict_detail["result_card"]["data"]["revert_availability"], "blocked")
        self.assertEqual(conflict_detail["result_card"]["data"]["revert_blocked_code"], "revert_target_changed")
        self.assertEqual(conflict_detail["server_now"], conflict_detail["projection"]["server_now"])
        self.assertEqual(
            conflict_detail["result_card"]["data"]["server_now"],
            conflict_detail["projection"]["server_now"],
        )
        self.assertEqual(
            conflict_detail["result_card"]["data"]["revertible_until"],
            conflict_detail["projection"]["revertible_until"],
        )
        self.assertEqual(conflict_detail["cache_scopes"], conflict_detail["projection"]["cache_scopes"])

        # Verify permanent block metadata persisted on ops AND combined result card!
        with self.SessionLocal() as db:
            cs = db.get(AIRunChangeset, approval["changeset_id"])
            assert cs is not None
            self.assertEqual(cs.status, "committed")
            ops = list(db.scalars(select(AIOperation).where(AIOperation.approval_request_id == approval["id"])))
            self.assertTrue(ops)
            self.assertTrue(all(op.revert_blocked_code == "revert_target_changed" for op in ops))
            self.assertTrue(all(op.revert_blocked_at is not None for op in ops))
            self.assertTrue(all(bool(op.revert_request_id) for op in ops))
            msg = db.get(AIMessage, cs.message_id) if cs.message_id else None
            assert msg is not None
            result_parts = [
                p for p in (msg.parts or [])
                if isinstance(p, dict) and p.get("type") == "result_card"
            ]
            self.assertTrue(result_parts)
            self.assertEqual(result_parts[-1]["card"]["data"]["revert_availability"], "blocked")
            self.assertEqual(result_parts[-1]["card"]["data"]["revert_blocked_code"], "revert_target_changed")

        # Same clientRequestId replays the exact permanent conflict with replayed=True.
        replay_resp = self.client.post(
            f"/api/ai/changesets/{approval['changeset_id']}/revert",
            json={"clientRequestId": "rev-perm-block-1"},
        )
        self.assertEqual(replay_resp.status_code, 409, replay_resp.text)
        replay_detail = replay_resp.json()["detail"]
        self.assertEqual(replay_detail["code"], "revert_target_changed")
        self.assertEqual(replay_detail["replayed"], True)
        self.assertEqual(replay_detail["result_card"]["data"]["revert_availability"], "blocked")

        # A brand-new clientRequestId against an already-blocked changeset gets operation_not_revertible.
        other_resp = self.client.post(
            f"/api/ai/changesets/{approval['changeset_id']}/revert",
            json={"clientRequestId": "rev-perm-block-other"},
        )
        self.assertEqual(other_resp.status_code, 409, other_resp.text)
        self.assertEqual(other_resp.json()["detail"]["code"], "operation_not_revertible")

    def test_non_streaming_changeset_rejection_completes_run_and_strict_selected_boolean_validation(self) -> None:
        """Regression for R2 P2 #4 & #5: non-string selected boolean + non-stream reject completes run."""
        import copy

        with patch_ai_workspace_provider(_ScriptedCompositeChangesetProvider(use_auto_package=False)):
            resp = self.client.post(
                "/api/ai/chat",
                json={
                    "message": "帮我排五天晚餐并列待买清单",
                    "client_run_id": "agent_run-h2-02-r2-reject-strict",
                },
                headers=CHANGESET_HEADERS,
            )
        data = resp.json()
        approval = data["included"]["approvals"][0]
        conv_id = data["conversation_id"]
        run_id = data["run"]["id"]

        # Malformed string "false" for selected must be rejected (NOT coerced to True!).
        bad_values = copy.deepcopy(approval["initial_values"])
        bad_values["changeset"]["items"][0]["selected"] = "false"
        bad_resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{approval['id']}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": approval["changeset_version"],
                "values": bad_values,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(bad_resp.status_code, 409, bad_resp.text)

        # Non-streaming rejection records fast decision & waits for stream continuation (`running`).
        reject_resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{approval['id']}/decision",
            json={
                "decision": "rejected",
                "draft_version": 1,
                "changeset_version": approval["changeset_version"],
                "values": {},
                "comment": "换个菜单",
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(reject_resp.status_code, 200, reject_resp.text)
        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            cs = db.get(AIRunChangeset, approval["changeset_id"])
            assert run is not None and cs is not None
            self.assertEqual(run.status, "running")
            self.assertEqual(cs.status, "rejected")

    def test_stage_shopping_update_without_expected_row_version_auto_binds_and_submit_defers_on_steer(self) -> None:
        """Regression for R2 P2: proposal phase auto-binds row_version & changeset.submit defers on queued steer."""
        from app.ai.tools.base import ToolContext
        from app.ai.tools.catalog.changeset import changeset_submit
        from app.models.domain import AIConversation

        with self.SessionLocal() as db:
            shop_item = ShoppingListItem(
                id="shop-autobind-1",
                family_id=self.family.id,
                title="青菜",
                quantity=2,
                unit="把",
                done=False,
                row_version=3,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            conv = AIConversation(
                id="conv-autobind-1",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                prompt="",
                response="",
                title="自动绑定测试",
                created_by=self.user.id,
            )
            run = AIAgentRun(
                id="run-autobind-1",
                family_id=self.family.id,
                conversation_id=conv.id,
                agent_key="workspace_assistant",
                feature_key="ai_chat",
                intent="shopping_list",
                status="running",
                model="test",
                created_by=self.user.id,
            )
            db.add_all([shop_item, conv, run])
            db.flush()
            shop_item.row_version = 3
            db.flush()

            staged = StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv.id,
                run_id=run.id,
                message_id=None,
                draft_type="shopping_list",
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-auto-1",
                            "action": "update",
                            "targetId": "shop-autobind-1",
                            "payload": {"title": "青菜", "quantity": 4, "unit": "把"},
                        }
                    ],
                },
            )
            self.assertEqual(staged["dryRunStatus"], "valid")
            draft_row = db.get(AITaskDraft, staged["itemDraftId"])
            assert draft_row is not None
            self.assertEqual(draft_row.payload["operations"][0]["expectedRowVersion"], 3)

            # Enqueue a mid-run steer and verify changeset.submit defers cleanly instead of dropping it!
            enqueue_run_steer(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                run_id=run.id,
                content="把青菜改成 5 把",
                client_message_id="steer-defer-1",
            )
            submit_out = changeset_submit(
                ToolContext(
                    db=db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conv.id,
                    run_id=run.id,
                ),
                {"title": "测试提交"},
            )
            self.assertFalse(submit_out["submitted"])
            self.assertEqual(submit_out["reason"], "pending_steer")

    def test_dry_run_meal_plan_duplicate_slot_emits_localized_warning(self) -> None:
        from app.core.enums import MealType
        from app.models.domain import Food
        from app.services.ai_operations.staging_changeset import run_draft_dry_run

        target_day = date.today() + timedelta(days=2)
        with self.SessionLocal() as db:
            food = db.scalar(select(Food).where(Food.family_id == self.family.id))
            assert food is not None
            existing = FoodPlanItem(
                id="plan-dup-slot-1",
                family_id=self.family.id,
                plan_date=target_day,
                meal_type=MealType.DINNER,
                food_id=food.id,
                status="planned",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(existing)
            db.flush()
            existing.note = "updated"
            db.flush()

            report = run_draft_dry_run(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-dup-slot",
                draft_type="meal_plan",
                payload={
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-dup-1",
                            "action": "create",
                            "payload": {
                                "date": target_day.isoformat(),
                                "mealType": "dinner",
                                "foodId": food.id,
                                "title": food.name,
                            },
                        }
                    ],
                },
            )
            self.assertEqual(report.status, "warning")
            self.assertEqual(len(report.diagnostics), 1)
            diag = report.diagnostics[0]
            self.assertEqual(diag["code"], "duplicate_meal_plan_slot")
            self.assertEqual(diag["severity"], "warning")
            self.assertIn("晚餐", diag["message"])
            self.assertEqual(diag["targetId"], existing.id)
            self.assertEqual(diag["currentRowVersion"], 2)
            self.assertEqual(diag["currentValue"]["row_version"], 2)

    def test_dry_run_batch_preloads_without_n_plus_one_queries(self) -> None:
        from sqlalchemy import event
        from app.models.domain import Food, Ingredient
        from app.services.ai_operations.changeset_dry_run import (
            _dry_run_meal_plan,
            _dry_run_shopping_list,
        )

        with self.SessionLocal() as db:
            food = db.scalar(select(Food).where(Food.family_id == self.family.id))
            ingredient = db.scalar(select(Ingredient).where(Ingredient.family_id == self.family.id))
            assert food is not None and ingredient is not None

            base_day = date.today() + timedelta(days=3)
            meal_ops = [
                {
                    "operationId": f"op-mp-{i}",
                    "action": "create",
                    "payload": {
                        "date": (base_day + timedelta(days=i)).isoformat(),
                        "mealType": "dinner",
                        "foodId": food.id,
                        "title": food.name,
                    },
                }
                for i in range(12)
            ]
            shop_ops = [
                {
                    "operationId": f"op-shop-{i}",
                    "action": "create",
                    "payload": {
                        "ingredientId": ingredient.id,
                        "title": ingredient.name,
                        "quantity": 1 + i,
                        "unit": "个",
                    },
                }
                for i in range(12)
            ]

            bind = db.get_bind()
            queries: list[str] = []

            def _count_sql(_conn, _cursor, statement, *_args):
                if statement.lstrip().upper().startswith("SELECT"):
                    queries.append(statement)

            event.listen(bind, "before_cursor_execute", _count_sql)
            try:
                mp_diags = _dry_run_meal_plan(
                    db,
                    family_id=self.family.id,
                    payload={"operations": meal_ops},
                    locked=False,
                )
                mp_query_count = len(queries)
                queries.clear()
                shop_diags = _dry_run_shopping_list(
                    db,
                    family_id=self.family.id,
                    payload={"operations": shop_ops},
                    locked=False,
                )
                shop_query_count = len(queries)
            finally:
                event.remove(bind, "before_cursor_execute", _count_sql)

            self.assertEqual(mp_diags, [])
            self.assertEqual(shop_diags, [])
            # 12 operations must stay O(1) batched (<= 3 SELECTs each), never 24+ N+1 queries
            self.assertLessEqual(mp_query_count, 3)
            self.assertLessEqual(shop_query_count, 3)

    def test_locked_dry_run_uses_primary_index_without_cross_index_or_for_update(self) -> None:
        import typing
        from sqlalchemy.dialects import mysql
        from app.models.domain import Food, Ingredient
        from app.services.ai_operations.changeset_dry_run import (
            _dry_run_meal_plan,
            _dry_run_shopping_list,
        )
        from app.services.ai_operations.commit_coordinator import DraftCommitCoordinator

        # Verify commit_coordinator type hints resolve cleanly (e.g. `now: datetime`).
        hints = typing.get_type_hints(DraftCommitCoordinator.retry_pending_locked)
        self.assertIn("now", hints)

        with self.SessionLocal() as db:
            food = db.scalar(select(Food).where(Food.family_id == self.family.id))
            ingredient = db.scalar(select(Ingredient).where(Ingredient.family_id == self.family.id))
            assert food is not None and ingredient is not None
            shop_row = ShoppingListItem(
                id="shop-lock-check-1",
                family_id=self.family.id,
                ingredient_id=ingredient.id,
                title=ingredient.name,
                quantity=2,
                unit="个",
                done=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(shop_row)
            db.flush()

            compiled_for_update: list[str] = []
            mysql_dialect = mysql.dialect()
            orig_scalars = db.scalars

            def _capture_scalars(stmt, *args, **kwargs):
                sql = str(stmt.compile(dialect=mysql_dialect))
                if "FOR UPDATE" in sql.upper():
                    compiled_for_update.append(sql)
                return orig_scalars(stmt, *args, **kwargs)

            with patch.object(db, "scalars", side_effect=_capture_scalars):
                _dry_run_shopping_list(
                    db,
                    family_id=self.family.id,
                    payload={
                        "operations": [
                            {
                                "operationId": "op-s-1",
                                "action": "update",
                                "targetId": shop_row.id,
                                "expectedRowVersion": int(shop_row.row_version),
                                "payload": {"title": ingredient.name, "quantity": 3, "unit": "个"},
                            },
                            {
                                "operationId": "op-s-2",
                                "action": "create",
                                "payload": {
                                    "ingredientId": ingredient.id,
                                    "title": ingredient.name,
                                    "quantity": 1,
                                    "unit": "个",
                                },
                            },
                            {
                                "operationId": "op-s-3",
                                "action": "create",
                                "payload": {
                                    "foodId": food.id,
                                    "title": food.name,
                                    "quantity": 1,
                                    "unit": "份",
                                },
                            },
                        ]
                    },
                    locked=True,
                )
                _dry_run_meal_plan(
                    db,
                    family_id=self.family.id,
                    payload={
                        "operations": [
                            {
                                "operationId": "op-m-1",
                                "action": "create",
                                "payload": {
                                    "date": (date.today() + timedelta(days=4)).isoformat(),
                                    "mealType": "dinner",
                                    "foodId": food.id,
                                    "title": food.name,
                                },
                            },
                            {
                                "operationId": "op-m-2",
                                "action": "delete",
                                "targetId": "missing-plan-id",
                            },
                        ]
                    },
                    locked=True,
                )

            self.assertGreaterEqual(len(compiled_for_update), 4)
            for sql in compiled_for_update:
                upper = sql.upper()
                self.assertIn("FORCE INDEX (PRIMARY)", upper, sql)
                self.assertNotIn(" OR ", upper, sql)

    def test_deferred_meal_log_strips_ui_projection_fields_and_backfills_ref_stock_quantity(self) -> None:
        """Regression for TC-28: UI-edited deferred meal_log strips blank foodType/projections & backfills stockQuantity/stockUnit."""
        import copy
        from app.services.ai_operations.changeset_dry_run import run_draft_dry_run

        food_producer_payload = {
            "draftType": "food_profile",
            "schemaVersion": "food_profile_operation.v1",
            "action": "create",
            "payload": {
                "name": "测试即食鸡胸肉",
                "type": "readyMade",
                "category": "肉类",
                "defaultUnit": "盒",
                "defaultStorage": "refrigerated",
            },
        }
        # Exact shape produced when AiMealLogDraftView edited a staged deferred meal_log before PR 1 fix.
        meal_log_payload = {
            "draftType": "meal_log",
            "schemaVersion": "meal_log_operation.v1",
            "action": "create",
            "payload": {
                "date": date.today().isoformat(),
                "mealType": "lunch",
                "syncToPlan": True,
                "foods": [
                    {
                        "foodId": "$ref:food_chicken",
                        "food_id": "$ref:food_chicken",
                        "name": "",
                        "foodType": "",
                        "servings": 1,
                        "note": "",
                        "deductStock": True,
                        "stockQuantity": None,
                        "stockUnit": "",
                        "stockCurrentQuantity": "",
                        "stockAfterQuantity": "",
                    }
                ],
                "participantUserIds": [self.user.id],
                "notes": "",
                "mood": "",
                "mediaIds": [],
            },
        }

        with self.SessionLocal() as db:
            result = run_draft_dry_run(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-tc28-dryrun",
                draft_type="meal_log",
                payload=meal_log_payload,
                phase="approval",
                allow_deferred_refs=True,
                deferred_producers={"food_chicken": "food_profile"},
                deferred_producer_payloads={"food_chicken": food_producer_payload},
            )
            self.assertEqual(result.status, "valid", result.diagnostics)
            norm_food = result.normalized_payload["payload"]["foods"][0]
            self.assertNotIn("foodType", norm_food)
            self.assertNotIn("food_id", norm_food)
            self.assertNotIn("stockCurrentQuantity", norm_food)
            self.assertNotIn("stockAfterQuantity", norm_food)
            self.assertEqual(norm_food["stockQuantity"], "1")
            self.assertEqual(norm_food["stockUnit"], "盒")

            # Upstream selfMade food MUST still be rejected when deductStock=True.
            non_ready_producer = copy.deepcopy(food_producer_payload)
            non_ready_producer["payload"]["type"] = "selfMade"
            bad_result = run_draft_dry_run(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-tc28-dryrun",
                draft_type="meal_log",
                payload=meal_log_payload,
                phase="approval",
                allow_deferred_refs=True,
                deferred_producers={"food_chicken": "food_profile"},
                deferred_producer_payloads={"food_chicken": non_ready_producer},
            )
            self.assertEqual(bad_result.status, "error")
            self.assertTrue(any(d.get("code") == "food_stock_not_managed" for d in bad_result.diagnostics))

    def test_deferred_meal_log_preserves_concrete_occ_conversion_baselines(self) -> None:
        """Concrete food with non-empty stockDefaultUnit/stockConversionRatio keeps OCC baselines in deferred dry-run."""
        from decimal import Decimal
        from app.models.domain import Food
        from app.services.ai_operations.changeset_dry_run import run_draft_dry_run

        with self.SessionLocal() as db:
            ready_food = Food(
                id="food-ready-occ-1",
                family_id=self.family.id,
                name="测试速食水饺",
                type="instant",
                category="主食",
                default_unit="袋",
                unit_conversions=[{"unit": "袋", "ratio_to_default": 1}],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(ready_food)
            db.flush()

            payload = {
                "draftType": "meal_log",
                "schemaVersion": "meal_log_operation.v1",
                "action": "create",
                "payload": {
                    "date": date.today().isoformat(),
                    "mealType": "dinner",
                    "planItemId": "$ref:plan_dinner",
                    "syncToPlan": False,
                    "foods": [
                        {
                            "foodId": ready_food.id,
                            "name": ready_food.name,
                            "foodType": "instant",
                            "servings": 1,
                            "note": "",
                            "deductStock": True,
                            "stockQuantity": 1,
                            "stockUnit": "袋",
                            "stockDefaultUnit": "袋",
                            "stockConversionRatio": "1",
                            "stockCurrentQuantity": "",
                            "stockAfterQuantity": "",
                        }
                    ],
                    "participantUserIds": [self.user.id],
                    "notes": "",
                    "mood": "",
                    "mediaIds": [],
                },
            }
            result = run_draft_dry_run(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-occ-baseline",
                draft_type="meal_log",
                payload=payload,
                phase="approval",
                allow_deferred_refs=True,
                deferred_producers={"plan_dinner": "meal_plan"},
                deferred_producer_payloads={"plan_dinner": {"draftType": "meal_plan", "operations": [{"action": "create"}]}},
                upstream_food_intakes={ready_food.id: [(Decimal("2"), "袋")]},
            )
            self.assertEqual(result.status, "valid", result.diagnostics)
            norm_food = result.normalized_payload["payload"]["foods"][0]
            self.assertEqual(norm_food["stockDefaultUnit"], "袋")
            self.assertEqual(norm_food["stockConversionRatio"], "1")
            self.assertEqual(norm_food["stockQuantity"], "1")

            # Also verify blank name & stockUnit are hydrated from foods_by_id in deferred dry-run.
            blank_payload = {
                "draftType": "meal_log",
                "schemaVersion": "meal_log_operation.v1",
                "action": "create",
                "payload": {
                    "date": date.today().isoformat(),
                    "mealType": "dinner",
                    "planItemId": "$ref:plan_dinner",
                    "syncToPlan": False,
                    "foods": [
                        {
                            "foodId": ready_food.id,
                            "name": "",
                            "servings": 1,
                            "note": "",
                            "deductStock": True,
                            "stockQuantity": 1,
                            "stockUnit": "",
                        }
                    ],
                    "participantUserIds": [self.user.id],
                    "notes": "",
                    "mood": "",
                    "mediaIds": [],
                },
            }
            hydrated = run_draft_dry_run(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-occ-baseline",
                draft_type="meal_log",
                payload=blank_payload,
                phase="approval",
                allow_deferred_refs=True,
                deferred_producers={"plan_dinner": "meal_plan"},
                deferred_producer_payloads={"plan_dinner": {"draftType": "meal_plan", "operations": [{"action": "create"}]}},
                upstream_food_intakes={ready_food.id: [(Decimal("2"), "袋")]},
            )
            self.assertEqual(hydrated.status, "valid", hydrated.diagnostics)
            hydrated_food = hydrated.normalized_payload["payload"]["foods"][0]
            self.assertEqual(hydrated_food["name"], "测试速食水饺")
            self.assertEqual(hydrated_food["stockUnit"], "袋")
