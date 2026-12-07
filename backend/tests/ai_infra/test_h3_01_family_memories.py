"""PR-H3-01 tests: family_memories migration, audience isolation, REST API, AI skill/draft commit, and zero cross-member leakage."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
from typing import Any

from alembic.config import Config as AlembicConfig
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.ai.runtime.single_turn import (
    ModelStreamEvent,
    SingleTurnModelProvider,
    SingleTurnRequest,
    SingleTurnResult,
    SingleTurnToolCall,
)
from app.ai.runtime.tooling import chat_tool_definition_to_model_tool
from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.family_memory import execute_family_memory_read
from app.ai.tools.catalog.kitchen import kitchen_read_planning_snapshot
from app.ai.tools.registry import build_workspace_tool_registry
from app.core.enums import AIConversationVisibility, AiMode
from app.models.domain import (
    ActivityLog,
    AIConversation,
    FamilyMemory,
)
from app.services.ai_operations.conversation_cleanup import purge_ai_conversation_user_data
from app.services.family_memories import HouseholdMemoryService

from ._support import AIAgentInfraTestCase, patch_ai_workspace_provider


class _ScriptedSingleTurn(SingleTurnModelProvider):
    def __init__(self, turns: list[list[ModelStreamEvent]]) -> None:
        super().__init__(model_name="h3-01-memory-model")
        self._turns = turns
        self.calls: list[SingleTurnRequest] = []

    def stream_turn(self, request: SingleTurnRequest) -> Iterator[ModelStreamEvent]:
        idx = len(self.calls)
        self.calls.append(request)
        if idx >= len(self._turns):
            yield ModelStreamEvent(kind="text_delta", text="已按您的家庭情况整理。")
            yield ModelStreamEvent(
                kind="turn_completed",
                result=SingleTurnResult(text="已按您的家庭情况整理。", reported_model=self.model_name),
            )
            return
        yield from self._turns[idx]


def _tool_turn(*calls: tuple[str, str, dict[str, Any]], text_prefix: str = "") -> list[ModelStreamEvent]:
    events: list[ModelStreamEvent] = []
    if text_prefix:
        events.append(ModelStreamEvent(kind="text_delta", text=text_prefix))
    events.append(
        ModelStreamEvent(
            kind="turn_completed",
            result=SingleTurnResult(
                text=text_prefix,
                tool_calls=[
                    SingleTurnToolCall(id=cid, name=name, model_name=name.replace(".", "__"), args=args)
                    for cid, name, args in calls
                ],
                reported_model="h3-01-memory-model",
            ),
        )
    )
    return events


def _text_turn(text: str) -> list[ModelStreamEvent]:
    return [
        ModelStreamEvent(kind="text_delta", text=text),
        ModelStreamEvent(
            kind="turn_completed",
            result=SingleTurnResult(text=text, reported_model="h3-01-memory-model"),
        ),
    ]


class PRH301FamilyMemoriesTestCase(AIAgentInfraTestCase):
    def test_migration_s1a2b3c4d5e6_roundtrip_constraints_and_single_alembic_head(self) -> None:
        backend_dir = Path(__file__).resolve().parents[2]
        alembic_cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
        alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
        script = ScriptDirectory.from_config(alembic_cfg)
        self.assertEqual(len(script.get_heads()), 1)
        self.assertIsNotNone(script.get_revision("s1a2b3c4d5e6"))

        migration_path = backend_dir / "alembic/versions/s1a2b3c4d5e6_add_family_memories.py"
        spec = spec_from_file_location("h3_01_migration", migration_path)
        assert spec is not None and spec.loader is not None
        module = module_from_spec(spec)
        spec.loader.exec_module(module)

        engine = create_engine("sqlite://")
        try:
            with engine.begin() as conn:
                conn.execute(text("CREATE TABLE families (id VARCHAR(64) PRIMARY KEY)"))
                conn.execute(text("CREATE TABLE users (id VARCHAR(64) PRIMARY KEY)"))
                conn.execute(text("CREATE TABLE ai_conversations (id VARCHAR(64) PRIMARY KEY)"))
                conn.execute(text("INSERT INTO families (id) VALUES ('f1')"))
                conn.execute(text("INSERT INTO users (id) VALUES ('u1')"))
                conn.execute(text("INSERT INTO ai_conversations (id) VALUES ('c1')"))

                module.op = Operations(MigrationContext.configure(conn))
                module.upgrade()

                insp = inspect(conn)
                self.assertIn("family_memories", insp.get_table_names())
                cols = {c["name"] for c in insp.get_columns("family_memories")}
                self.assertTrue(
                    {
                        "id",
                        "family_id",
                        "scope",
                        "subject_user_id",
                        "category",
                        "normalized_key",
                        "content",
                        "confidence",
                        "source_type",
                        "source_conversation_id",
                        "source_visibility",
                        "status",
                        "expires_at",
                        "row_version",
                        "created_at",
                        "updated_at",
                        "created_by",
                        "updated_by",
                    }.issubset(cols)
                )
                idx_names = {idx["name"] for idx in insp.get_indexes("family_memories")}
                self.assertTrue(
                    {
                        "ix_family_memories_family_scope_status_expires",
                        "ix_family_memories_family_subject_status",
                        "ix_family_memories_family_key_status",
                    }.issubset(idx_names)
                )

                # Valid family row (subject_user_id IS NULL)
                conn.execute(
                    text(
                        "INSERT INTO family_memories "
                        "(id, family_id, scope, subject_user_id, category, normalized_key, content, "
                        "confidence, source_type, status, row_version, created_at, updated_at) "
                        "VALUES ('m1', 'f1', 'family', NULL, 'appliance', 'appliance:air_fryer', "
                        "'只有空气炸锅', 1.0, 'manual_ui', 'active', 1, '2026-12-03 00:00:00', '2026-12-03 00:00:00')"
                    )
                )
                # Invalid: scope='family' with non-null subject_user_id
                with self.assertRaises(IntegrityError):
                    conn.execute(
                        text(
                            "INSERT INTO family_memories "
                            "(id, family_id, scope, subject_user_id, category, normalized_key, content, "
                            "confidence, source_type, status, row_version, created_at, updated_at) "
                            "VALUES ('m2', 'f1', 'family', 'u1', 'appliance', 'appliance:bad', "
                            "'bad', 1.0, 'manual_ui', 'active', 1, '2026-12-03 00:00:00', '2026-12-03 00:00:00')"
                        )
                    )
                # Invalid: scope='member' with NULL subject_user_id
                with self.assertRaises(IntegrityError):
                    conn.execute(
                        text(
                            "INSERT INTO family_memories "
                            "(id, family_id, scope, subject_user_id, category, normalized_key, content, "
                            "confidence, source_type, status, row_version, created_at, updated_at) "
                            "VALUES ('m3', 'f1', 'member', NULL, 'preference', 'preference:bad', "
                            "'bad', 1.0, 'manual_ui', 'active', 1, '2026-12-03 00:00:00', '2026-12-03 00:00:00')"
                        )
                    )

                module.downgrade()
                self.assertNotIn("family_memories", inspect(conn).get_table_names())
        finally:
            engine.dispose()

    def test_rest_api_crud_privacy_permissions_hard_constraint_guard_and_activity_log(self) -> None:
        member_a, mem_a_ship = self.create_family_member(user_id="user-member-a")
        member_b, mem_b_ship = self.create_family_member(user_id="user-member-b")

        self.authenticate_as(member_a.id, mem_a_ship.id)

        # Hard dietary constraint rejected with 400
        hard_resp = self.client.post(
            "/api/family/memories",
            json={"scope": "family", "category": "preference", "content": "宝宝对花生严重过敏"},
        )
        self.assertEqual(hard_resp.status_code, 400, hard_resp.text)
        self.assertEqual(hard_resp.json()["detail"]["code"], "family_memory_hard_constraint_disallowed")

        # Member A creates a private memory + a family-shared memory
        priv_resp = self.client.post(
            "/api/family/memories",
            json={
                "scope": "member",
                "category": "temporary_constraint",
                "content": "我这周减脂，晚餐尽量少油少碳水",
                "expires_at": (datetime.now(UTC) + timedelta(days=5)).isoformat(),
            },
        )
        self.assertEqual(priv_resp.status_code, 201, priv_resp.text)
        priv_mem = priv_resp.json()
        self.assertEqual(priv_mem["scope"], "member")
        self.assertEqual(priv_mem["subject_user_id"], "user-member-a")

        shared_resp = self.client.post(
            "/api/family/memories",
            json={
                "scope": "family",
                "category": "appliance",
                "normalized_key": "air_fryer",
                "content": "家里没有烤箱，只有空气炸锅和电磁炉",
            },
        )
        self.assertEqual(shared_resp.status_code, 201, shared_resp.text)
        shared_mem = shared_resp.json()
        self.assertEqual(shared_mem["scope"], "family")
        self.assertIsNone(shared_mem["subject_user_id"])
        self.assertEqual(shared_mem["normalized_key"], "appliance:air_fryer")

        # Creating a second family memory with same normalized_key supersedes prior active row
        shared_v2 = self.client.post(
            "/api/family/memories",
            json={
                "scope": "family",
                "category": "appliance",
                "normalized_key": "appliance:air_fryer",
                "content": "家里新买了蒸汽烤箱，也有空气炸锅",
            },
        )
        self.assertEqual(shared_v2.status_code, 201, shared_v2.text)
        shared_v2_data = shared_v2.json()
        self.assertNotEqual(shared_v2_data["id"], shared_mem["id"])

        with self.SessionLocal() as db:
            old_row = db.get(FamilyMemory, shared_mem["id"])
            assert old_row is not None
            self.assertEqual(old_row.status, "superseded")
            # ActivityLog MUST NEVER contain Member A's private memory text!
            logs = list(db.scalars(select(ActivityLog).where(ActivityLog.family_id == self.family.id)))
            self.assertFalse(any("减脂" in (log.summary or "") for log in logs))
            self.assertTrue(any("家庭共享记忆" in (log.summary or "") for log in logs))

        # Owner & Member B CANNOT see or mutate Member A's private memory!
        self.authenticate_as(self.user.id, self.membership.id)
        owner_list = self.client.get("/api/family/memories")
        self.assertEqual(owner_list.status_code, 200)
        owner_ids = {item["id"] for item in owner_list.json()["items"]}
        self.assertIn(shared_v2_data["id"], owner_ids)
        self.assertNotIn(priv_mem["id"], owner_ids)

        owner_patch_priv = self.client.patch(
            f"/api/family/memories/{priv_mem['id']}",
            json={"content": "企图篡改他人私有记忆"},
        )
        self.assertEqual(owner_patch_priv.status_code, 404)

        self.authenticate_as(member_b.id, mem_b_ship.id)
        member_b_delete_priv = self.client.delete(
            f"/api/family/memories/{priv_mem['id']}",
        )
        self.assertEqual(member_b_delete_priv.status_code, 404)

        # Member B cannot convert Member A's shared memory to member-private (403)
        hijack_resp = self.client.patch(
            f"/api/family/memories/{shared_v2_data['id']}",
            json={"scope": "member", "expected_row_version": shared_v2_data["row_version"]},
        )
        self.assertEqual(hijack_resp.status_code, 403)

        # Stale row_version returns 409 Conflict
        self.authenticate_as(member_a.id, mem_a_ship.id)
        stale_resp = self.client.patch(
            f"/api/family/memories/{shared_v2_data['id']}",
            json={"content": "版本过旧更新", "expected_row_version": 999},
        )
        self.assertEqual(stale_resp.status_code, 409)

        # Member A can share own private memory -> family
        promote_resp = self.client.patch(
            f"/api/family/memories/{priv_mem['id']}",
            json={"scope": "family", "expected_row_version": priv_mem["row_version"]},
        )
        self.assertEqual(promote_resp.status_code, 200, promote_resp.text)
        promoted = promote_resp.json()
        self.assertEqual(promoted["scope"], "family")
        self.assertIsNone(promoted["subject_user_id"])
        self.assertEqual(promoted["row_version"], 2)

        # Soft-delete works and excludes from active list
        del_resp = self.client.delete(
            f"/api/family/memories/{promoted['id']}?expected_row_version={promoted['row_version']}",
        )
        self.assertEqual(del_resp.status_code, 200)
        after_list = self.client.get("/api/family/memories")
        self.assertNotIn(promoted["id"], {item["id"] for item in after_list.json()["items"]})
        self.authenticate_as(self.user.id, self.membership.id)

    def test_cross_member_audience_isolation_in_context_snapshot_and_memory_tool(self) -> None:
        secret_text = "秘密准备妈妈的生日惊喜海绵蛋糕"
        shared_text = "家里没有烤箱只有空气炸锅"
        expired_text = "上周出差不在家吃饭"

        with self.SessionLocal() as db:
            HouseholdMemoryService.create_memory(
                db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                scope="member",
                category="temporary_constraint",
                content=secret_text,
                source_type="manual_ui",
            )
            HouseholdMemoryService.create_memory(
                db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                scope="family",
                category="appliance",
                content=shared_text,
                source_type="manual_ui",
            )
            # Insert an already-expired memory directly to verify expiry filtering.
            expired_row = FamilyMemory(
                id="family_memory-expired-1",
                family_id=self.family.id,
                scope="family",
                subject_user_id=None,
                category="temporary_constraint",
                normalized_key="temporary_constraint:expired_trip",
                content=expired_text,
                source_type="manual_ui",
                status="active",
                expires_at=datetime.now(UTC) - timedelta(hours=2),
                row_version=1,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(expired_row)

            private_conv = AIConversation(
                id="conv-h3-private",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                visibility=AIConversationVisibility.PRIVATE,
                mode=AiMode.RECOMMENDATION,
                prompt="私密会话",
                response="",
                created_by=self.user.id,
            )
            public_conv = AIConversation(
                id="conv-h3-public",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                visibility=AIConversationVisibility.FAMILY,
                mode=AiMode.RECOMMENDATION,
                prompt="公开家庭会话",
                response="",
                created_by=self.user.id,
            )
            db.add_all([private_conv, public_conv])
            db.commit()

            # 1. Tool-level check: private conversation gets shared + owner's private (excluding expired)
            priv_ctx = ToolContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=private_conv.id,
                run_id="run-priv-check",
            )
            priv_mem_out = execute_family_memory_read(priv_ctx, {})
            self.assertEqual(priv_mem_out["audienceScope"], "private")
            priv_contents = {item["content"] for item in priv_mem_out["items"]}
            self.assertEqual(priv_contents, {secret_text, shared_text})

            priv_snap = kitchen_read_planning_snapshot(priv_ctx, {})
            self.assertEqual(priv_snap["audienceScope"], "private")
            self.assertEqual({item["content"] for item in priv_snap["familyMemories"]}, {secret_text, shared_text})

            # 2. Tool-level check: PUBLIC family conversation (even asked by Member A!) gets ONLY shared!
            pub_ctx = ToolContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=public_conv.id,
                run_id="run-pub-check",
            )
            pub_mem_out = execute_family_memory_read(pub_ctx, {})
            self.assertEqual(pub_mem_out["audienceScope"], "family")
            pub_contents = {item["content"] for item in pub_mem_out["items"]}
            self.assertEqual(pub_contents, {shared_text})
            self.assertNotIn(secret_text, pub_contents)

            pub_snap = kitchen_read_planning_snapshot(pub_ctx, {})
            self.assertEqual(pub_snap["audienceScope"], "family")
            self.assertEqual({item["content"] for item in pub_snap["familyMemories"]}, {shared_text})

        # 3. End-to-end /api/ai/chat runtimeContext check:
        #    (a) Private chat injects shared + owner's private memory (never in static system prompt!)
        priv_provider = _ScriptedSingleTurn([_text_turn("今晚可以用空气炸锅做蒜香鸡翅。")])
        with patch_ai_workspace_provider(priv_provider):
            r1 = self.client.post(
                "/api/ai/chat",
                json={"conversation_id": "conv-h3-private", "message": "今晚吃什么"},
            )
            self.assertEqual(r1.status_code, 200, r1.text)
        priv_system_blob = "\n".join(
            str(m.get("content") or "") for m in priv_provider.calls[0].messages if m.get("role") == "system"
        )
        self.assertNotIn(secret_text, priv_system_blob)
        self.assertNotIn(shared_text, priv_system_blob)
        priv_user_blob = json.dumps(
            [m for m in priv_provider.calls[0].messages if m.get("role") != "system"],
            ensure_ascii=False,
        )
        self.assertIn(shared_text, priv_user_blob)
        self.assertIn(secret_text, priv_user_blob)
        self.assertNotIn(expired_text, priv_user_blob)

        #    (b) Public family chat injects ONLY shared memory — ZERO private memory leakage!
        pub_provider = _ScriptedSingleTurn([_text_turn("公开家庭方案：今晚吃空气炸锅烤时蔬。")])
        with patch_ai_workspace_provider(pub_provider):
            r2 = self.client.post(
                "/api/ai/chat",
                json={"conversation_id": "conv-h3-public", "message": "帮全家排今晚晚餐"},
            )
            self.assertEqual(r2.status_code, 200, r2.text)
        pub_user_blob = json.dumps(pub_provider.calls[0].messages, ensure_ascii=False)
        self.assertIn(shared_text, pub_user_blob)
        self.assertNotIn(secret_text, pub_user_blob)
        self.assertNotIn(expired_text, pub_user_blob)

    def test_explicit_chat_family_memory_draft_approval_commit_and_cleanup(self) -> None:
        from app.ai.runtime.tooling import is_strict_tool_schema_compatible
        from app.services.ai_contracts.drafts import (
            FamilyMemoryDraftModel,
            export_draft_json_schema,
            to_strict_json_schema,
        )

        registry = build_workspace_tool_registry()
        read_tool = registry.get("family_memory.read")
        self.assertTrue(chat_tool_definition_to_model_tool(read_tool, strict=True)["function"].get("strict"))
        strict_draft_schema = to_strict_json_schema(export_draft_json_schema(FamilyMemoryDraftModel))
        self.assertTrue(is_strict_tool_schema_compatible(strict_draft_schema))

        provider = _ScriptedSingleTurn(
            [
                _tool_turn(("call_inj_mem", "skill.inject", {"skills": ["family_memory"]})),
                _tool_turn(
                    (
                        "call_draft_mem",
                        "family_memory.create_draft",
                        {
                            "draft": {
                                "draftType": "family_memory",
                                "schemaVersion": "family_memory.v1",
                                "action": "create",
                                "scope": "member",
                                "category": "appliance",
                                "content": "我家没有烤箱，只有空气炸锅",
                            }
                        },
                    ),
                    text_prefix="我准备帮您记下厨房设备条件，您可以在下方确认卡选择仅自己可见或共享给全家。",
                ),
            ]
        )
        with patch_ai_workspace_provider(provider):
            chat_resp = self.client.post(
                "/api/ai/chat",
                json={"message": "记住我家没有烤箱，只有空气炸锅"},
            )
            self.assertEqual(chat_resp.status_code, 200, chat_resp.text)
            chat_data = chat_resp.json()

        self.assertEqual(chat_data["run"]["status"], "waiting_approval")
        conv_id = chat_data["conversation_id"]
        approval_parts = [p for p in chat_data["message"]["parts"] if p.get("type") == "approval_request"]
        self.assertEqual(len(approval_parts), 1)
        approval = approval_parts[0]["approval"]
        self.assertEqual(approval["approval_type"], "family_memory.create")

        # User explicitly switches scope to 'family' on the approval card and approves
        draft_val = dict(approval["initial_values"]["draft"])
        draft_val["scope"] = "family"
        decision_resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{approval['id']}/decision",
            json={
                "decision": "approved",
                "draft_version": approval["draft_version"],
                "values": {"draft": draft_val},
            },
        )
        self.assertEqual(decision_resp.status_code, 200, decision_resp.text)
        decision_data = decision_resp.json()
        self.assertIn("family_memories", decision_data["cache_scopes"])

        # Memory is persisted with explicit_user source and linked conversation
        with self.SessionLocal() as db:
            saved = db.scalar(
                select(FamilyMemory).where(
                    FamilyMemory.family_id == self.family.id,
                    FamilyMemory.content == "我家没有烤箱，只有空气炸锅",
                )
            )
            assert saved is not None
            self.assertEqual(saved.scope, "family")
            self.assertIsNone(saved.subject_user_id)
            self.assertEqual(saved.source_type, "explicit_user")
            self.assertEqual(saved.source_conversation_id, conv_id)
            saved_id = saved.id

            # Purging the source conversation keeps the approved memory and detaches source_conversation_id
            purge_ai_conversation_user_data(db, family_id=self.family.id, conversation_id=conv_id)
            db.commit()
            retained = db.get(FamilyMemory, saved_id)
            assert retained is not None
            self.assertEqual(retained.status, "active")
            self.assertIsNone(retained.source_conversation_id)

    def test_private_memory_draft_blocked_if_conversation_later_becomes_public(self) -> None:
        # 1. Member A creates a private memory
        r_priv = self.client.post(
            "/api/family/memories",
            json={"scope": "member", "category": "preference", "content": "旧私密偏好"},
        )
        self.assertEqual(r_priv.status_code, 201, r_priv.text)
        mem = r_priv.json()

        # 2. In a PRIVATE conversation owned by Member A, AI proposes an update draft for that private memory
        provider = _ScriptedSingleTurn(
            [
                _tool_turn(("call_inj_priv", "skill.inject", {"skills": ["family_memory"]})),
                _tool_turn(
                    (
                        "call_draft_upd",
                        "family_memory.create_draft",
                        {
                            "draft": {
                                "draftType": "family_memory",
                                "schemaVersion": "family_memory.v1",
                                "action": "update",
                                "targetId": mem["id"],
                                "expectedRowVersion": mem["row_version"],
                                "scope": "member",
                                "category": "preference",
                                "content": "草案内容",
                            }
                        },
                    ),
                    text_prefix="请确认是否更新这条个人记忆。",
                ),
            ]
        )
        with patch_ai_workspace_provider(provider):
            chat_resp = self.client.post("/api/ai/chat", json={"message": "帮我改下那条个人记忆"})
            self.assertEqual(chat_resp.status_code, 200, chat_resp.text)
            chat_data = chat_resp.json()
        conv_id = chat_data["conversation_id"]
        approval = [p for p in chat_data["message"]["parts"] if p.get("type") == "approval_request"][0]["approval"]

        # 3. Member A updates the private memory with newer sensitive text, THEN makes the chat public
        secret_updated = "高度私密新内容-绝不可出现在公开会话"
        r_upd = self.client.patch(
            f"/api/family/memories/{mem['id']}",
            json={"content": secret_updated, "expected_row_version": mem["row_version"]},
        )
        self.assertEqual(r_upd.status_code, 200, r_upd.text)

        with self.SessionLocal() as db:
            conv = db.get(AIConversation, conv_id)
            assert conv is not None
            conv.visibility = AIConversationVisibility.FAMILY
            db.commit()

        # 4. Member B attempts to approve the stale private-memory draft in the now-public chat
        #    (omitting `content` so schema validation succeeds and normalization would otherwise
        #    hydrate the latest private `target.content` from DB)
        member_b, mem_b_ship = self.create_family_member(user_id="user-member-b-leak-check")
        self.authenticate_as(member_b.id, mem_b_ship.id)
        draft_val = dict(approval["initial_values"]["draft"])
        draft_val.pop("content", None)
        res_b = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{approval['id']}/decision",
            json={
                "decision": "approved",
                "draft_version": approval["draft_version"],
                "values": {"draft": draft_val},
            },
        )
        self.assertIn(res_b.status_code, (400, 403, 409), res_b.text)
        self.assertIn("公开家庭会话中不能操作成员私有记忆", res_b.text)
        self.assertNotIn(secret_updated, res_b.text)
        # Ensure public conversation persisted messages & approvals never echo the updated private memory
        msgs_b = self.client.get(f"/api/ai/conversations/{conv_id}/messages")
        self.assertEqual(msgs_b.status_code, 200, msgs_b.text)
        self.assertNotIn(secret_updated, msgs_b.text)

    def test_create_draft_edited_category_and_content_derives_clean_normalized_key(self) -> None:
        # Existing memory with the initial proposed content
        r_existing = self.client.post(
            "/api/family/memories",
            json={"scope": "family", "category": "appliance", "content": "家里没有烤箱"},
        )
        self.assertEqual(r_existing.status_code, 201, r_existing.text)
        existing_id = r_existing.json()["id"]

        provider = _ScriptedSingleTurn(
            [
                _tool_turn(("call_inj_key", "skill.inject", {"skills": ["family_memory"]})),
                _tool_turn(
                    (
                        "call_draft_key",
                        "family_memory.create_draft",
                        {
                            "draft": {
                                "draftType": "family_memory",
                                "schemaVersion": "family_memory.v1",
                                "action": "create",
                                "scope": "family",
                                "category": "appliance",
                                "content": "家里没有烤箱",
                            }
                        },
                    ),
                    text_prefix="请确认是否记住。",
                ),
            ]
        )
        with patch_ai_workspace_provider(provider):
            chat_resp = self.client.post("/api/ai/chat", json={"message": "记住家里没有烤箱"})
            self.assertEqual(chat_resp.status_code, 200, chat_resp.text)
            chat_data = chat_resp.json()
        conv_id = chat_data["conversation_id"]
        approval = [p for p in chat_data["message"]["parts"] if p.get("type") == "approval_request"][0]["approval"]
        draft_val = dict(approval["initial_values"]["draft"])
        # Proposal must not bake an auto-derived normalizedKey when none was explicitly passed
        self.assertNotIn("normalizedKey", draft_val)

        # User changes category and content on the approval card before approving
        draft_val["category"] = "routine"
        draft_val["content"] = "工作日晚上做饭不超过 30 分钟"
        decision_resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{approval['id']}/decision",
            json={
                "decision": "approved",
                "draft_version": approval["draft_version"],
                "values": {"draft": draft_val},
            },
        )
        self.assertEqual(decision_resp.status_code, 200, decision_resp.text)

        with self.SessionLocal() as db:
            existing_row = db.get(FamilyMemory, existing_id)
            assert existing_row is not None
            # Original memory MUST remain active (not superseded by edited draft)
            self.assertEqual(existing_row.status, "active")

            created_row = db.scalar(
                select(FamilyMemory).where(
                    FamilyMemory.family_id == self.family.id,
                    FamilyMemory.content == "工作日晚上做饭不超过 30 分钟",
                )
            )
            assert created_row is not None
            self.assertTrue(created_row.normalized_key.startswith("routine:"))
            self.assertFalse(created_row.normalized_key.startswith("routine:appliance:"))
            self.assertNotEqual(created_row.normalized_key, existing_row.normalized_key)
