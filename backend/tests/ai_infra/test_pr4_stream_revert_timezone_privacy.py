"""PR 4 regression tests: UTC timestamps, local-time model context deep-copy, steer parts, recent revertible titles, and audience-isolated revertedOperations."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import select

from app.ai.skills.base import SkillContext
from app.ai.skills.registry import build_workspace_skill_registry
from app.ai.workflows.orchestrator.context_assembler import ContextAssembler
from app.ai.workflows.orchestrator.skill_injection import SkillInjectionManager
from app.ai.workflows.runner_support.orchestrator_context import OrchestratorContextBuilder
from app.ai.workflows.time_localization import (
    format_family_local_timestamp,
    localize_model_context_timestamps,
)
from app.core.enums import AIConversationVisibility, MembershipStatus, UserRole
from app.core.utils import utcnow
from app.models.domain import (
    AIAgentRun,
    AIConversation,
    AIMessage,
    AIOperation,
    AITaskDraft,
    Membership,
    User,
)
from app.services.ai_operations.run_steer import enqueue_run_steer
from app.services.ai_revert.recent import _standalone_title_and_summary
from app.services.ai_timeline import AITimelineService

from ._support import AIAgentInfraTestCase


class PR4StreamRevertTimezonePrivacyTestCase(AIAgentInfraTestCase):
    def _create_member(self, db, *, user_id: str, display_name: str) -> tuple[User, Membership]:
        user = User(
            id=user_id,
            username=f"{user_id}_u",
            display_name=display_name,
            email=f"{user_id}@example.com",
        )
        db.add(user)
        membership = Membership(
            family_id=self.family.id,
            user_id=user.id,
            role=UserRole.MEMBER,
            status=MembershipStatus.ACTIVE,
            created_by=self.user.id,
            updated_by=self.user.id,
        )
        db.add(membership)
        db.flush()
        return user, membership

    def test_timeline_message_snapshot_emits_explicit_utc_offset_for_naive_datetime(self):
        with self.SessionLocal() as db:
            conv = AIConversation(
                id="conv-pr4-utc",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                visibility=AIConversationVisibility.PRIVATE,
                prompt="测试时区",
                response="",
                created_by=self.user.id,
            )
            db.add(conv)
            naive_utc = datetime(2026, 8, 24, 4, 15, 30)  # naive UTC stored by SQLite/MySQL
            msg = AIMessage(
                id="msg-pr4-utc",
                family_id=self.family.id,
                conversation_id=conv.id,
                role="user",
                content="测试",
                content_type="parts",
                parts=[{"id": "part-1", "type": "text", "text": "测试"}],
                created_at=naive_utc,
                created_by=self.user.id,
            )
            db.add(msg)
            db.flush()

            snapshot = AITimelineService._message_snapshot(msg)
            self.assertIsNotNone(snapshot["created_at"])
            self.assertTrue(
                str(snapshot["created_at"]).endswith("+00:00")
                or str(snapshot["created_at"]).endswith("Z"),
                f"Expected explicit UTC offset on created_at, got {snapshot['created_at']!r}",
            )
            self.assertEqual(snapshot["created_at"], "2026-08-24T04:15:30+00:00")

    def test_localize_model_context_timestamps_deep_copies_without_mutating_rest_payload(self):
        rest_card_payload = {
            "id": "card-1",
            "type": "operation_result",
            "data": {
                "operation_id": "op-1",
                "revertible_until": "2026-08-24T04:30:00+00:00",
                "nested": [
                    {"revertibleUntil": "2026-08-24T11:45:00Z"},
                ],
            },
        }
        localized = localize_model_context_timestamps(rest_card_payload)

        # Model copy carries human-readable Asia/Shanghai local time.
        self.assertEqual(localized["data"]["revertible_until"], "2026-08-24 12:30 (Asia/Shanghai)")
        self.assertEqual(localized["data"]["nested"][0]["revertibleUntil"], "2026-08-24 19:45 (Asia/Shanghai)")

        # Original REST/card payload stays untouched in UTC ISO format.
        self.assertEqual(rest_card_payload["data"]["revertible_until"], "2026-08-24T04:30:00+00:00")
        self.assertEqual(rest_card_payload["data"]["nested"][0]["revertibleUntil"], "2026-08-24T11:45:00Z")
        self.assertIsNot(localized, rest_card_payload)
        self.assertIsNot(localized["data"], rest_card_payload["data"])

        # Direct helper handles naive UTC datetimes too.
        self.assertEqual(
            format_family_local_timestamp(datetime(2026, 8, 24, 4, 30, 0)),
            "2026-08-24 12:30 (Asia/Shanghai)",
        )

    def test_run_steer_creates_user_message_with_parts_and_text_part(self):
        with self.SessionLocal() as db:
            conv = AIConversation(
                id="conv-pr4-steer",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                visibility=AIConversationVisibility.PRIVATE,
                prompt="帮我安排晚餐",
                response="",
                created_by=self.user.id,
            )
            db.add(conv)
            run = AIAgentRun(
                id="run-pr4-steer",
                family_id=self.family.id,
                conversation_id=conv.id,
                agent_key="assistant",
                feature_key="chat",
                status="running",
                created_by=self.user.id,
            )
            db.add(run)
            db.flush()

            enqueue_run_steer(
                db,
                family_id=self.family.id,
                run_id=run.id,
                user_id=self.user.id,
                content="把周三改成清淡一点",
                client_message_id="client-steer-pr4-1",
            )
            db.flush()

            user_msg = db.scalar(
                select(AIMessage).where(
                    AIMessage.family_id == self.family.id,
                    AIMessage.client_message_id == "client-steer-pr4-1",
                )
            )
            self.assertIsNotNone(user_msg)
            self.assertEqual(user_msg.content_type, "parts")
            self.assertEqual(user_msg.content, "把周三改成清淡一点")
            self.assertIsInstance(user_msg.parts, list)
            self.assertEqual(len(user_msg.parts), 1)
            self.assertEqual(user_msg.parts[0]["type"], "text")
            self.assertEqual(user_msg.parts[0]["text"], "把周三改成清淡一点")
            self.assertTrue(str(user_msg.parts[0]["id"]).startswith("part-"))

    def test_recent_revertible_titles_for_inventory_and_meal_rating(self):
        now = utcnow()
        # 1. inventory_intake with payload["items"]
        op_intake = AIOperation(
            id="op-title-intake",
            family_id=self.family.id,
            actor_user_id=self.user.id,
            draft_id="draft-title-intake",
            run_id="run-title-intake",
            operation_type="inventory_intake",
            status="completed",
            execution_mode="manual_approval",
            authorization_source="manual_approval",
            authorization_snapshot_json={},
            committed_payload_json={},
            result_json={},
            idempotency_key="idem-title-intake",
            revert_adapter_key="inventory.operation_ref.v1",
            revert_context_json={"inventory_operation_id": "inv-op-1"},
            revertible_until=now + timedelta(hours=1),
        )
        draft_intake = AITaskDraft(
            id="draft-title-intake",
            family_id=self.family.id,
            conversation_id="conv-titles",
            draft_type="inventory_intake",
            payload={"items": [{"name": "鸡蛋"}, {"name": "纯牛奶"}]},
            created_by=self.user.id,
        )
        title, _ = _standalone_title_and_summary(op_intake, draft_intake)
        self.assertEqual(title, "加入库存：鸡蛋、纯牛奶")

        # 2. inventory_operation consume with payload["operations"]
        op_consume = AIOperation(
            id="op-title-consume",
            family_id=self.family.id,
            actor_user_id=self.user.id,
            draft_id="draft-title-consume",
            run_id="run-title-consume",
            operation_type="inventory_operation",
            status="completed",
            execution_mode="manual_approval",
            authorization_source="manual_approval",
            authorization_snapshot_json={},
            committed_payload_json={},
            result_json={},
            idempotency_key="idem-title-consume",
            revert_adapter_key="inventory.operation_ref.v1",
            revert_context_json={"inventory_operation_id": "inv-op-2"},
            revertible_until=now + timedelta(hours=1),
        )
        draft_consume = AITaskDraft(
            id="draft-title-consume",
            family_id=self.family.id,
            conversation_id="conv-titles",
            draft_type="inventory_operation",
            payload={"operations": [{"action": "consume", "targetName": "鸡胸肉"}]},
            created_by=self.user.id,
        )
        title, _ = _standalone_title_and_summary(op_consume, draft_consume)
        self.assertEqual(title, "消耗库存：鸡胸肉")

        # 3. inventory_operation dispose with payload["operations"]
        draft_dispose = AITaskDraft(
            id="draft-title-dispose",
            family_id=self.family.id,
            conversation_id="conv-titles",
            draft_type="inventory_operation",
            payload={"operations": [{"action": "dispose", "targetName": "生菜"}]},
            created_by=self.user.id,
        )
        title, _ = _standalone_title_and_summary(op_consume, draft_dispose)
        self.assertEqual(title, "丢弃库存：生菜")

        # 4. meal_log.rating.v1
        op_rating = AIOperation(
            id="op-title-rating",
            family_id=self.family.id,
            actor_user_id=self.user.id,
            draft_id="draft-title-rating",
            run_id="run-title-rating",
            operation_type="meal_log",
            status="completed",
            execution_mode="policy_auto",
            authorization_source="catalog_default",
            authorization_snapshot_json={},
            committed_payload_json={},
            result_json={},
            idempotency_key="idem-title-rating",
            revert_adapter_key="meal_log.rating.v1",
            revert_context_json={"meal_log_id": "meal-1"},
            revertible_until=now + timedelta(hours=1),
        )
        draft_rating = AITaskDraft(
            id="draft-title-rating",
            family_id=self.family.id,
            conversation_id="conv-titles",
            draft_type="meal_log",
            payload={
                "before": {"foods": [{"id": "entry-1", "foodName": "番茄炒蛋"}]},
                "payload": {"foodEntryRatings": [{"id": "entry-1", "rating": 5}]},
            },
            created_by=self.user.id,
        )
        title, _ = _standalone_title_and_summary(op_rating, draft_rating)
        self.assertEqual(title, "评价餐食：番茄炒蛋（5 分）")

    def test_reverted_operations_audience_isolation_blocks_private_memory_in_public_chat(self):
        with self.SessionLocal() as db:
            other_user, _ = self._create_member(db, user_id="user-pr4-other", display_name="家人乙")
            reverted_at = datetime(2026, 8, 24, 5, 0, 0, tzinfo=UTC)

            def _seed_reverted(conv_id: str, suffix: str, *, draft_type: str, payload: dict, adapter_key: str, revert_ctx: dict):
                run = AIAgentRun(
                    id=f"run-rev-{suffix}",
                    family_id=self.family.id,
                    conversation_id=conv_id,
                    agent_key="assistant",
                    feature_key="chat",
                    status="completed",
                    created_by=self.user.id,
                )
                msg = AIMessage(
                    id=f"msg-rev-{suffix}",
                    family_id=self.family.id,
                    conversation_id=conv_id,
                    run_id=run.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                draft = AITaskDraft(
                    id=f"draft-rev-{suffix}",
                    family_id=self.family.id,
                    conversation_id=conv_id,
                    message_id=msg.id,
                    source_run_id=run.id,
                    draft_type=draft_type,
                    payload=payload,
                    payload_hash=f"hash-rev-{suffix}",
                    idempotency_key=f"draft-idem-rev-{suffix}",
                    created_by=self.user.id,
                )
                op = AIOperation(
                    id=f"op-rev-{suffix}",
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    draft_id=draft.id,
                    run_id=run.id,
                    operation_type=draft_type,
                    status="reverted",
                    execution_mode="manual_approval",
                    authorization_source="manual_approval",
                    authorization_snapshot_json={},
                    committed_payload_json=payload,
                    result_json={},
                    idempotency_key=f"idem-rev-{suffix}",
                    revert_adapter_key=adapter_key,
                    revert_context_json=revert_ctx,
                    reverted_at=reverted_at,
                )
                db.add_all([run, msg, draft, op])
                db.flush()
                return op

            # Public family conversation containing a reverted meal_plan AND a reverted scope='member' private memory.
            public_conv = AIConversation(
                id="conv-pr4-public",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                visibility=AIConversationVisibility.FAMILY,
                prompt="公开会话",
                response="",
                created_by=self.user.id,
            )
            db.add(public_conv)
            db.flush()

            _seed_reverted(
                public_conv.id,
                "pub-plan",
                draft_type="meal_plan",
                payload={"operations": [{"action": "create", "payload": {"foodName": "清蒸鲈鱼"}}]},
                adapter_key="meal_plan.simple_create.v1",
                revert_ctx={"created_plan_item_ids": ["plan-1"]},
            )
            _seed_reverted(
                public_conv.id,
                "pub-priv-mem",
                draft_type="family_memory",
                payload={"action": "create", "payload": {"scope": "member", "subjectUserId": self.user.id, "content": "绝密体检忌口"}},
                adapter_key="family_memory.v1",
                revert_ctx={
                    "action": "create",
                    "memory_id": "mem-priv-1",
                    "scope": "member",
                    "subject_user_id": self.user.id,
                },
            )
            _seed_reverted(
                public_conv.id,
                "pub-fam-mem",
                draft_type="family_memory",
                payload={"action": "create", "payload": {"scope": "family", "content": "全家喜欢少盐"}},
                adapter_key="family_memory.v1",
                revert_ctx={
                    "action": "create",
                    "memory_id": "mem-fam-1",
                    "scope": "family",
                    "subject_user_id": None,
                },
            )

            builder = OrchestratorContextBuilder(SimpleNamespace(db=db))
            public_reverted = builder._load_reverted_operations(
                family_id=self.family.id,
                conversation_id=public_conv.id,
                audience_scope="family",
                subject_user_id=None,
            )
            public_ids = {item["operationId"] for item in public_reverted}
            self.assertIn("op-rev-pub-plan", public_ids)
            self.assertIn("op-rev-pub-fam-mem", public_ids)
            # Private member memory revert MUST NOT appear in public family chat!
            self.assertNotIn("op-rev-pub-priv-mem", public_ids)
            self.assertNotIn("绝密体检忌口", str(public_reverted))

            # Private conversation owned by self.user: own private memory revert is included but masked as "个人记忆";
            # another member's private memory revert is excluded.
            private_conv = AIConversation(
                id="conv-pr4-private",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                visibility=AIConversationVisibility.PRIVATE,
                prompt="私密会话",
                response="",
                created_by=self.user.id,
            )
            db.add(private_conv)
            db.flush()

            _seed_reverted(
                private_conv.id,
                "own-priv-mem",
                draft_type="family_memory",
                payload={"action": "create", "payload": {"scope": "member", "subjectUserId": self.user.id, "content": "本人私密忌口原文"}},
                adapter_key="family_memory.v1",
                revert_ctx={
                    "action": "create",
                    "memory_id": "mem-own-1",
                    "scope": "member",
                    "subject_user_id": self.user.id,
                },
            )
            _seed_reverted(
                private_conv.id,
                "other-priv-mem",
                draft_type="family_memory",
                payload={"action": "create", "payload": {"scope": "member", "subjectUserId": other_user.id, "content": "他人私密忌口原文"}},
                adapter_key="family_memory.v1",
                revert_ctx={
                    "action": "create",
                    "memory_id": "mem-other-1",
                    "scope": "member",
                    "subject_user_id": other_user.id,
                },
            )

            private_reverted = builder._load_reverted_operations(
                family_id=self.family.id,
                conversation_id=private_conv.id,
                audience_scope="private",
                subject_user_id=self.user.id,
            )
            private_by_id = {item["operationId"]: item for item in private_reverted}
            self.assertIn("op-rev-own-priv-mem", private_by_id)
            self.assertNotIn("op-rev-other-priv-mem", private_by_id)
            # Raw private memory text must be masked as "个人记忆"
            self.assertEqual(private_by_id["op-rev-own-priv-mem"]["summary"], "个人记忆")
            self.assertNotIn("本人私密忌口原文", str(private_reverted))
            self.assertEqual(private_by_id["op-rev-own-priv-mem"]["revertedAt"], "2026-08-24 13:00 (Asia/Shanghai)")

            # ContextAssembler propagates revertedOperations when non-empty.
            assembler = ContextAssembler(SkillInjectionManager(build_workspace_skill_registry()))
            skill_ctx = SkillContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=private_conv.id,
                run_id="run-ctx-1",
                conversation=[],
                current_message="刚才撤销的记忆还算数吗？",
                tool_executor=SimpleNamespace(),
                audience_scope="private",
                reverted_operations=private_reverted,
            )
            runtime_ctx = assembler.runtime_context(skill_ctx, [], [])
            self.assertEqual(runtime_ctx["revertedOperations"], private_reverted)
