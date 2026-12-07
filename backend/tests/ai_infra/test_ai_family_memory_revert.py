from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.core.enums import AIConversationVisibility, AiMode, MembershipStatus, UserRole
from app.core.utils import utcnow
from app.models.domain import (
    AIAgentRun,
    AIConversation,
    AIMessage,
    AIOperation,
    AITaskDraft,
    ActivityLog,
    FamilyMemory,
    Membership,
    User,
)
from app.services.ai_auto_execution.catalog import AUTO_EXECUTION_CATALOG
from app.services.ai_auto_execution.policy_registry import auto_execution_policy_registry
from app.services.ai_operations.family_memories import execute_family_memory_draft_receipt
from app.services.ai_operations.registry_types import DraftExecuteContext
from app.services.ai_revert.coordinator import AIRevertCoordinator
from app.services.ai_revert.errors import AIRevertError
from app.services.family_memories import HouseholdMemoryService

from ._support import AIAgentInfraTestCase


class AIFamilyMemoryRevertTestCase(AIAgentInfraTestCase):
    def _create_member(self, db, *, user_id: str, display_name: str) -> User:
        user = User(
            id=user_id,
            username=f"{user_id}_u",
            display_name=display_name,
            email=f"{user_id}@example.com",
        )
        db.add(user)
        db.add(
            Membership(
                family_id=self.family.id,
                user_id=user.id,
                role=UserRole.MEMBER,
                status=MembershipStatus.ACTIVE,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
        )
        db.flush()
        return user

    def _commit_memory_operation(
        self,
        db,
        *,
        suffix: str,
        actor_user_id: str,
        payload: dict,
        visibility: AIConversationVisibility = AIConversationVisibility.PRIVATE,
    ) -> str:
        now = utcnow()
        conv = AIConversation(
            id=f"conv-mem-{suffix}",
            family_id=self.family.id,
            mode=AiMode.FOOD_QA,
            prompt="",
            response="",
            title=f"记忆测试 {suffix}",
            owner_user_id=actor_user_id,
            visibility=visibility,
            created_by=actor_user_id,
        )
        run = AIAgentRun(
            id=f"run-mem-{suffix}",
            family_id=self.family.id,
            conversation_id=conv.id,
            agent_key="assistant",
            feature_key="chat",
            status="completed",
            created_by=actor_user_id,
        )
        msg = AIMessage(
            id=f"msg-mem-{suffix}",
            family_id=self.family.id,
            conversation_id=conv.id,
            run_id=run.id,
            role="assistant",
            content="",
            parts=[],
            created_by=actor_user_id,
        )
        draft = AITaskDraft(
            id=f"draft-mem-{suffix}",
            family_id=self.family.id,
            conversation_id=conv.id,
            message_id=msg.id,
            source_run_id=run.id,
            draft_type="family_memory",
            schema_version="family_memory.v1",
            status="executed",
            execution_route="manual_confirmation",
            payload=payload,
            payload_hash=f"hash-{suffix}",
            idempotency_key=f"draft-mem-key-{suffix}",
            version=1,
            created_by=actor_user_id,
            updated_by=actor_user_id,
        )
        db.add_all([conv, run, msg, draft])
        db.flush()
        receipt = execute_family_memory_draft_receipt(
            DraftExecuteContext(
                db=db,
                draft_type="family_memory",
                family_id=self.family.id,
                user_id=actor_user_id,
                payload=payload,
                operation_idempotency_key=f"op-mem-key-{suffix}",
                conversation_id=conv.id,
                committed_at=now,
                revertible_until=now + timedelta(hours=1),
            )
        )
        op = AIOperation(
            id=f"op-mem-{suffix}",
            family_id=self.family.id,
            draft_id=draft.id,
            run_id=run.id,
            operation_type="family_memory",
            status="completed",
            execution_mode="manual_approval",
            actor_user_id=actor_user_id,
            authorization_source="approval_request",
            authorization_snapshot_json={"source": "approval_request"},
            committed_payload_json=payload,
            result_json={
                "entity": receipt.business_entity,
                "cache_scopes": list(receipt.cache_scopes),
            },
            idempotency_key=f"op-mem-key-{suffix}",
            revert_adapter_key=receipt.revert_adapter_key,
            revert_context_json=receipt.revert_context,
            revertible_until=now + timedelta(hours=1),
            completed_at=now,
        )
        db.add(op)
        db.flush()
        return op.id

    def test_family_memory_is_never_in_auto_execution_catalog(self) -> None:
        self.assertNotIn("family_memory", AUTO_EXECUTION_CATALOG)
        self.assertIsNone(
            auto_execution_policy_registry.resolve_policy(
                draft_type="family_memory",
                payload={
                    "draftType": "family_memory",
                    "schemaVersion": "family_memory.v1",
                    "action": "create",
                    "scope": "family",
                    "category": "preference",
                    "content": "喜欢清淡",
                },
            )
        )

    def test_create_revert_restores_superseded_family_memory(self) -> None:
        with self.SessionLocal() as db:
            prior = HouseholdMemoryService.create_memory(
                db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                scope="family",
                category="appliance",
                content="家里只有旧烤箱",
                normalized_key="appliance:oven",
            )
            prior_id = prior.id
            op_id = self._commit_memory_operation(
                db,
                suffix="create-sup",
                actor_user_id=self.user.id,
                visibility=AIConversationVisibility.FAMILY,
                payload={
                    "draftType": "family_memory",
                    "schemaVersion": "family_memory.v1",
                    "action": "create",
                    "scope": "family",
                    "category": "appliance",
                    "normalizedKey": "appliance:oven",
                    "content": "家里换成了空气炸锅",
                },
            )
            db.commit()

            # Prior should be superseded, new active
            db.expire_all()
            prior_mid = db.get(FamilyMemory, prior_id)
            assert prior_mid is not None
            self.assertEqual(prior_mid.status, "superseded")

            res = AIRevertCoordinator.revert(
                db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                actor_role=UserRole.OWNER,
                operation_id=op_id,
                client_request_id="req-mem-create-sup",
                now=utcnow() + timedelta(minutes=5),
            )
            db.commit()
            self.assertEqual(res.projection.result_status, "reverted")
            self.assertEqual(tuple(res.cache_scopes), ("family_memories", "ai_conversation"))

            db.expire_all()
            prior_after = db.get(FamilyMemory, prior_id)
            assert prior_after is not None
            self.assertEqual(prior_after.status, "active")
            active_rows = list(
                db.scalars(
                    select(FamilyMemory).where(
                        FamilyMemory.family_id == self.family.id,
                        FamilyMemory.status == "active",
                    )
                )
            )
            self.assertEqual([row.id for row in active_rows], [prior_id])

    def test_private_member_memory_rejects_owner_403_and_anonymizes_for_subject(self) -> None:
        secret_text = "秘密私人口味：讨厌胡萝卜2026"
        with self.SessionLocal() as db:
            member = self._create_member(db, user_id="user-mem-priv", display_name="成员小王")
            member_id = member.id
            op_id = self._commit_memory_operation(
                db,
                suffix="private-create",
                actor_user_id=member_id,
                visibility=AIConversationVisibility.PRIVATE,
                payload={
                    "draftType": "family_memory",
                    "schemaVersion": "family_memory.v1",
                    "action": "create",
                    "scope": "member",
                    "category": "preference",
                    "content": secret_text,
                },
            )
            db.commit()

        # Family Owner MUST get 403 revert_forbidden (not permanent block!)
        with self.SessionLocal() as db:
            with self.assertRaises(AIRevertError) as ctx:
                AIRevertCoordinator.revert(
                    db,
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    actor_role=UserRole.OWNER,
                    operation_id=op_id,
                    client_request_id="req-owner-priv-403",
                    now=utcnow() + timedelta(minutes=5),
                )
            self.assertEqual(ctx.exception.status_code, 403)
            self.assertEqual(ctx.exception.code, "revert_forbidden")
            self.assertFalse(ctx.exception.permanent_block)
            db.rollback()

        # Subject member CAN still revert cleanly with anonymized label & ZERO private ActivityLog leak
        with self.SessionLocal() as db:
            res = AIRevertCoordinator.revert(
                db,
                family_id=self.family.id,
                actor_user_id=member_id,
                actor_role=UserRole.MEMBER,
                operation_id=op_id,
                client_request_id="req-member-priv-ok",
                now=utcnow() + timedelta(minutes=6),
            )
            db.commit()
            self.assertEqual(res.projection.result_status, "reverted")
            self.assertEqual(res.projection.entities, ())
            self.assertNotIn(secret_text, str(res.result_card))
            reverted_op = db.get(AIOperation, op_id)
            assert reverted_op is not None
            self.assertNotIn(secret_text, str(reverted_op.revert_result_json))
            all_logs = list(db.scalars(select(ActivityLog).where(ActivityLog.family_id == self.family.id)))
            for log in all_logs:
                self.assertNotIn(secret_text, log.summary)
                self.assertNotEqual(log.entity_type, "family_memory")

    def test_update_and_delete_revert_restore_state_and_detect_concurrent_edit(self) -> None:
        with self.SessionLocal() as db:
            mem = HouseholdMemoryService.create_memory(
                db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                scope="family",
                category="routine",
                content="周末通常在家吃午饭",
            )
            mem_id = mem.id
            op_upd = self._commit_memory_operation(
                db,
                suffix="upd",
                actor_user_id=self.user.id,
                visibility=AIConversationVisibility.FAMILY,
                payload={
                    "draftType": "family_memory",
                    "schemaVersion": "family_memory.v1",
                    "action": "update",
                    "targetId": mem_id,
                    "scope": "family",
                    "category": "routine",
                    "content": "周末通常外出吃午饭",
                    "expectedRowVersion": 1,
                },
            )
            db.commit()

            # Revert update restores original content
            res_upd = AIRevertCoordinator.revert(
                db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                actor_role=UserRole.OWNER,
                operation_id=op_upd,
                client_request_id="req-mem-upd-revert",
                now=utcnow() + timedelta(minutes=5),
            )
            db.commit()
            self.assertEqual(res_upd.projection.result_status, "reverted")
            db.expire_all()
            mem_after_upd = db.get(FamilyMemory, mem_id)
            assert mem_after_upd is not None
            self.assertEqual(mem_after_upd.content, "周末通常在家吃午饭")

            # Delete then revert restores active status
            op_del = self._commit_memory_operation(
                db,
                suffix="del",
                actor_user_id=self.user.id,
                visibility=AIConversationVisibility.FAMILY,
                payload={
                    "draftType": "family_memory",
                    "schemaVersion": "family_memory.v1",
                    "action": "delete",
                    "targetId": mem_id,
                    "scope": "family",
                    "category": "routine",
                    "content": mem_after_upd.content,
                    "expectedRowVersion": int(mem_after_upd.row_version),
                },
            )
            db.commit()
            res_del = AIRevertCoordinator.revert(
                db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                actor_role=UserRole.OWNER,
                operation_id=op_del,
                client_request_id="req-mem-del-revert",
                now=utcnow() + timedelta(minutes=6),
            )
            db.commit()
            self.assertEqual(res_del.projection.result_status, "reverted")
            db.expire_all()
            mem_after_del = db.get(FamilyMemory, mem_id)
            assert mem_after_del is not None
            self.assertEqual(mem_after_del.status, "active")

            # Concurrent modification blocks revert permanently with revert_target_changed
            op_upd2 = self._commit_memory_operation(
                db,
                suffix="upd-conflict",
                actor_user_id=self.user.id,
                visibility=AIConversationVisibility.FAMILY,
                payload={
                    "draftType": "family_memory",
                    "schemaVersion": "family_memory.v1",
                    "action": "update",
                    "targetId": mem_id,
                    "scope": "family",
                    "category": "routine",
                    "content": "工作日晚上做饭",
                    "expectedRowVersion": int(mem_after_del.row_version),
                },
            )
            # Manual edit bumps row_version
            HouseholdMemoryService.update_memory(
                db,
                family_id=self.family.id,
                memory_id=mem_id,
                actor_user_id=self.user.id,
                actor_role=UserRole.OWNER,
                content="工作日晚上吃简餐",
            )
            db.commit()

            with self.assertRaises(AIRevertError) as ctx:
                AIRevertCoordinator.revert(
                    db,
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    actor_role=UserRole.OWNER,
                    operation_id=op_upd2,
                    client_request_id="req-mem-conflict",
                    now=utcnow() + timedelta(minutes=7),
                )
            self.assertEqual(ctx.exception.code, "revert_target_changed")
            self.assertTrue(ctx.exception.permanent_block)

    def test_owner_always_receives_403_for_expired_or_reverted_member_private_memory(self) -> None:
        with self.SessionLocal() as db:
            member = User(
                id="user-mem-priv-state",
                username="mem_priv_state",
                display_name="成员小陈",
                email="memprivstate@example.com",
            )
            db.add(member)
            db.add(
                Membership(
                    family_id=self.family.id,
                    user_id=member.id,
                    role=UserRole.MEMBER,
                    status=MembershipStatus.ACTIVE,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
            )
            db.flush()
            member_id = member.id

            op_id = self._commit_memory_operation(
                db,
                suffix="priv-state",
                actor_user_id=member_id,
                visibility=AIConversationVisibility.PRIVATE,
                payload={
                    "draftType": "family_memory",
                    "schemaVersion": "family_memory.v1",
                    "action": "create",
                    "scope": "member",
                    "category": "preference",
                    "content": "绝密口味记录",
                },
            )
            db.commit()

        # Owner on EXPIRED member private memory MUST get 403 revert_forbidden (NOT 409 revert_expired)
        with self.SessionLocal() as db:
            with self.assertRaises(AIRevertError) as ctx_exp:
                AIRevertCoordinator.revert(
                    db,
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    actor_role=UserRole.OWNER,
                    operation_id=op_id,
                    client_request_id="req-owner-expired-priv",
                    now=utcnow() + timedelta(hours=2),
                )
            self.assertEqual(ctx_exp.exception.status_code, 403)
            self.assertEqual(ctx_exp.exception.code, "revert_forbidden")
            db.rollback()

        # Member reverts cleanly with client_request_id="req-member-reverted-priv"
        with self.SessionLocal() as db:
            res = AIRevertCoordinator.revert(
                db,
                family_id=self.family.id,
                actor_user_id=member_id,
                actor_role=UserRole.MEMBER,
                operation_id=op_id,
                client_request_id="req-member-reverted-priv",
                now=utcnow() + timedelta(minutes=5),
            )
            db.commit()
            self.assertEqual(res.projection.result_status, "reverted")

        # Owner on ALREADY-REVERTED member private memory (even replaying same client_request_id) MUST get 403
        with self.SessionLocal() as db:
            with self.assertRaises(AIRevertError) as ctx_rep:
                AIRevertCoordinator.revert(
                    db,
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    actor_role=UserRole.OWNER,
                    operation_id=op_id,
                    client_request_id="req-member-reverted-priv",
                    now=utcnow() + timedelta(minutes=6),
                )
            self.assertEqual(ctx_rep.exception.status_code, 403)
            self.assertEqual(ctx_rep.exception.code, "revert_forbidden")
            db.rollback()

    def test_for_update_populate_existing_detects_concurrent_memory_bump_with_cached_session_row(self) -> None:
        from app.services.family_memories import FamilyMemoryConflictError

        with self.SessionLocal() as db:
            mem = HouseholdMemoryService.create_memory(
                db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                scope="family",
                category="routine",
                content="初版记忆",
            )
            db.commit()
            mem_id = mem.id

        with self.SessionLocal() as db_stale:
            # Load row into session identity map BEFORE concurrent write happens
            cached = db_stale.get(FamilyMemory, mem_id)
            assert cached is not None
            self.assertEqual(cached.row_version, 1)

            # Separate session bumps row_version to 2
            with self.SessionLocal() as db_other:
                HouseholdMemoryService.update_memory(
                    db_other,
                    family_id=self.family.id,
                    memory_id=mem_id,
                    actor_user_id=self.user.id,
                    actor_role=UserRole.OWNER,
                    content="并发更新后的记忆",
                )
                db_other.commit()

            # Stale session MUST refresh via populate_existing=True and reject expected_row_version=1
            with self.assertRaises(FamilyMemoryConflictError):
                HouseholdMemoryService.update_memory(
                    db_stale,
                    family_id=self.family.id,
                    memory_id=mem_id,
                    actor_user_id=self.user.id,
                    actor_role=UserRole.OWNER,
                    content="试图覆盖并发修改",
                    expected_row_version=1,
                )
            db_stale.rollback()
