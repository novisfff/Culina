from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import json
from unittest.mock import patch

from sqlalchemy import event, select, text
from sqlalchemy.exc import OperationalError

from app.ai.harness.tape import append_tape_entries, append_tape_entry
from app.ai.skills.registry import build_workspace_skill_registry
from app.ai.tools.registry import build_workspace_tool_registry
from app.core.enums import (
    AIConversationVisibility,
    FoodType,
    IngredientQuantityTrackingMode,
    InventoryStatus,
    InventoryTargetType,
    MealType,
    MediaSource,
    UserRole,
)
from app.core.utils import utcnow
from app.models.domain import (
    AIAgentRun,
    AIApprovalRequest,
    AIConversation,
    AIMessage,
    AIOperation,
    AIRunChangeset,
    AIRunLLMExchange,
    AIRunTapeEntry,
    AITaskDraft,
    Food,
    FoodPlanItem,
    Ingredient,
    InventoryItem,
    MediaAsset,
)
from app.services.ai_auto_execution.policy_registry import AutoExecutionPolicyRegistry
from app.services.ai_auto_execution.policies.shopping_safe_write import ShoppingSafeWritePolicy
from app.services.ai_auto_execution.policy_types import (
    AutoExecutionPolicyContext,
    EffectiveAuthorization,
    IntentEvidenceValidation,
)
from app.services.ai_client_projection import project_ai_chat_response
from app.services.ai_contracts.draft_contracts import DraftContractCapabilities
from app.services.ai_contracts.draft_validation import normalize_inventory_operation_draft
from app.services.ai_contracts.errors import AIConflictError
from app.services.ai_contracts.occ import is_database_lock_conflict
from app.services.ai_operations.artifacts import operation_result_entity_type
from app.services.ai_operations.changeset_commit import apply_changeset_approval_decision, revert_changeset
from app.services.ai_revert.errors import AIRevertError
from app.services.ai_operations.commit_coordinator import DraftCommitCoordinator, derive_draft_payload_hash
from app.services.ai_operations.draft_specs.profiles import _preview_ingredient_profile
from app.services.ai_operations.experience import record_recommendation_selection_for_card
from app.services.ai_quality import _build_token_usage_metrics
from app.services.ai_revert.coordinator import AIRevertCoordinator
from app.services.ai_revert.recent import _standalone_title_and_summary
from app.services.ai_timeline import AITimelineService
from app.services.ai_auto_execution.policy_types import DraftCommitRequest

from ._support import AIAgentInfraTestCase


class _FakeMySQLDeadlockError(Exception):
    def __init__(self, code: int = 1213, message: str = "Deadlock found when trying to get lock") -> None:
        self.args = (code, message)
        super().__init__(message)


class PR2BackendConcurrencyHydrationPerfTestCase(AIAgentInfraTestCase):
    def _create_conversation(self, db, *, conv_id: str) -> AIConversation:
        conv = AIConversation(
            id=conv_id,
            family_id=self.family.id,
            owner_user_id=self.user.id,
            visibility=AIConversationVisibility.PRIVATE,
            prompt="",
            response="",
            context={},
            title="PR2 测试会话",
            summary="",
            status="active",
        )
        db.add(conv)
        db.flush()
        return conv

    def _create_run(self, db, *, run_id: str, conv_id: str, status: str = "completed") -> AIAgentRun:
        run = AIAgentRun(
            id=run_id,
            family_id=self.family.id,
            conversation_id=conv_id,
            agent_key="workspace_orchestrator",
            feature_key="ai_workspace_chat",
            input_summary="",
            context_summary={},
            output_summary="",
            status=status,
            model="test-model",
            input={},
            output={},
            tool_calls=[],
            created_by=self.user.id,
        )
        db.add(run)
        db.flush()
        return run

    def test_timeline_update_part_refreshes_stale_identity_map_and_preserves_concurrent_selection(self) -> None:
        with self.SessionLocal() as db:
            conv = self._create_conversation(db, conv_id="conv-pr2-rec")
            run = self._create_run(db, run_id="run-pr2-rec", conv_id=conv.id)
            food1 = Food(
                id="food-pr2-1",
                family_id=self.family.id,
                name="番茄炒蛋",
                type=FoodType.SELF_MADE.value,
                category="家常菜",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            food2 = Food(
                id="food-pr2-2",
                family_id=self.family.id,
                name="清炒西蓝花",
                type=FoodType.SELF_MADE.value,
                category="家常菜",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            plan1 = FoodPlanItem(
                id="plan-pr2-1",
                family_id=self.family.id,
                food_id=food1.id,
                plan_date=date(2026, 12, 8),
                meal_type=MealType.LUNCH,
                status="planned",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            plan2 = FoodPlanItem(
                id="plan-pr2-2",
                family_id=self.family.id,
                food_id=food2.id,
                plan_date=date(2026, 12, 8),
                meal_type=MealType.DINNER,
                status="planned",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([food1, food2, plan1, plan2])
            db.flush()

            timeline = AITimelineService(db)
            created = timeline.create_message(
                family_id=self.family.id,
                conversation_id=conv.id,
                role="assistant",
                content="",
                parts=[
                    {
                        "id": "part-rec-1",
                        "type": "result_card",
                        "card": {
                            "id": "card-rec-1",
                            "type": "today_recommendation",
                            "title": "今日吃什么",
                            "data": {
                                "recommendations": [
                                    {"entityId": "ent-1", "foodId": food1.id, "name": food1.name},
                                    {"entityId": "ent-2", "foodId": food2.id, "name": food2.name},
                                ]
                            },
                        },
                    }
                ],
                run_id=run.id,
                status="completed",
                created_by=self.user.id,
            )
            assert created.message is not None
            message_id = created.message.id
            db.commit()

            # Load stale message & conversation into this session's identity map.
            _ = db.get(AIMessage, message_id)
            _ = db.get(AIConversation, conv.id)

            # Simulate a concurrent writer committing selection 1 in another session.
            with self.SessionLocal() as other_db:
                record_recommendation_selection_for_card(
                    other_db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    message_id=message_id,
                    part_id="part-rec-1",
                    card_id="card-rec-1",
                    entity_id="ent-1",
                    food_plan_item_id=plan1.id,
                )
                other_db.commit()

            # Now record selection 2 on the session that held stale ORM instances,
            # while also verifying lock acquisition order (Run -> Conversation -> Message -> FoodPlanItem).
            executed_sql: list[str] = []

            def _capture_sql(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
                executed_sql.append(statement)

            event.listen(db.get_bind(), "before_cursor_execute", _capture_sql)
            try:
                updated_msg = record_recommendation_selection_for_card(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    message_id=message_id,
                    part_id="part-rec-1",
                    card_id="card-rec-1",
                    entity_id="ent-2",
                    food_plan_item_id=plan2.id,
                )
                db.commit()
            finally:
                event.remove(db.get_bind(), "before_cursor_execute", _capture_sql)

            recs = updated_msg.parts[0]["card"]["data"]["recommendations"]
            self.assertEqual(recs[0]["planSelection"]["foodPlanItemId"], plan1.id)
            self.assertEqual(recs[1]["planSelection"]["foodPlanItemId"], plan2.id)
            # Conversation timeline_version must have advanced past the concurrent writer (not overwritten).
            refreshed_conv = db.scalar(
                select(AIConversation)
                .where(AIConversation.id == conv.id)
                .execution_options(populate_existing=True)
            )
            assert refreshed_conv is not None
            self.assertGreaterEqual(int(refreshed_conv.timeline_version), 5)

            # Verify FoodPlanItem query happened AFTER ai_agent_runs / ai_conversations / ai_messages locks.
            first_run_idx = next(i for i, sql in enumerate(executed_sql) if "FROM ai_agent_runs" in sql)
            first_conv_idx = next(i for i, sql in enumerate(executed_sql) if "FROM ai_conversations" in sql)
            first_plan_idx = next(i for i, sql in enumerate(executed_sql) if "FROM food_plan_items" in sql)
            self.assertLess(first_run_idx, first_conv_idx)
            self.assertLess(first_conv_idx, first_plan_idx)

    def test_timeline_lock_preserves_unflushed_dirty_columns_while_refreshing_stale_version(self) -> None:
        with self.SessionLocal() as db:
            conv = self._create_conversation(db, conv_id="conv-pr2-dirty")
            run = self._create_run(db, run_id="run-pr2-dirty", conv_id=conv.id, status="waiting_approval")
            timeline = AITimelineService(db)
            created = timeline.create_message(
                family_id=self.family.id,
                conversation_id=conv.id,
                role="assistant",
                content="初稿",
                parts=[{"id": "p-dirty-1", "type": "text", "text": "初稿"}],
                run_id=run.id,
                status="waiting_approval",
                created_by=self.user.id,
            )
            assert created.message is not None
            msg_id = created.message.id
            conv.last_run_status = "waiting_approval"
            db.commit()

            # Load clean stale conversation in this session.
            local_conv = db.get(AIConversation, conv.id)
            assert local_conv is not None
            self.assertEqual(int(local_conv.timeline_version), 1)

            # Another session appends a part, bumping timeline_version to 2.
            with self.SessionLocal() as other_db:
                AITimelineService(other_db).append_part(
                    family_id=self.family.id,
                    conversation_id=conv.id,
                    message_id=msg_id,
                    run_id=run.id,
                    part={"id": "p-dirty-2", "type": "text", "text": "补充"},
                    created_by=self.user.id,
                )
                other_db.commit()

            # Local session sets unflushed last_run_status WITHOUT flushing before calling timeline.
            local_conv.last_run_status = "completed"
            mutation = timeline.update_message_status(
                family_id=self.family.id,
                conversation_id=conv.id,
                message_id=msg_id,
                run_id=run.id,
                status="completed",
                created_by=self.user.id,
            )
            db.commit()
            self.assertEqual(mutation.sequence, 3)
            self.assertEqual(local_conv.last_run_status, "completed")
            self.assertEqual(int(local_conv.timeline_version), 3)

    def test_revert_coordinator_standalone_lock_order_and_changeset_child_skips_message_lock(self) -> None:
        with self.SessionLocal() as db:
            conv = self._create_conversation(db, conv_id="conv-pr2-revert")
            run = self._create_run(db, run_id="run-pr2-revert", conv_id=conv.id)
            food = Food(
                id="food-pr2-rev",
                family_id=self.family.id,
                name="红烧肉",
                type=FoodType.SELF_MADE.value,
                category="硬菜",
                favorite=True,
                row_version=2,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(food)
            msg = AIMessage(
                id="msg-pr2-rev",
                family_id=self.family.id,
                conversation_id=conv.id,
                run_id=run.id,
                role="assistant",
                content="",
                parts=[],
                created_by=self.user.id,
            )
            draft = AITaskDraft(
                id="draft-pr2-rev",
                family_id=self.family.id,
                conversation_id=conv.id,
                message_id=msg.id,
                source_run_id=run.id,
                draft_type="food_profile",
                schema_version="food_profile_operation.v1",
                status="executed",
                execution_route="policy_auto",
                payload={"action": "set_favorite", "targetId": food.id, "payload": {"favorite": True}},
                payload_hash="hash-pr2-rev",
                idempotency_key="idem-pr2-rev",
                version=1,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            op = AIOperation(
                id="op-pr2-rev",
                family_id=self.family.id,
                draft_id=draft.id,
                run_id=run.id,
                operation_type="food.set_favorite",
                status="completed",
                execution_mode="policy_auto",
                actor_user_id=self.user.id,
                authorization_source="catalog_default",
                authorization_snapshot_json={"source": "catalog_default"},
                committed_payload_json=draft.payload,
                result_json={"cache_scopes": ["food", "ai_conversation"]},
                idempotency_key="op-idem-pr2-rev",
                revert_adapter_key="food.favorite.v1",
                revert_context_json={
                    "schema_version": 1,
                    "food_id": food.id,
                    "before_favorite": False,
                    "after_favorite": True,
                    "after_row_version": 2,
                },
                revertible_until=utcnow() + timedelta(minutes=30),
                completed_at=utcnow(),
            )
            db.add_all([msg, draft, op])
            db.commit()

            # 1) Standalone revert must touch ai_agent_runs -> ai_conversations -> ai_task_drafts -> ai_operations.
            sql_log: list[str] = []

            def _log_sql(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
                sql_log.append(statement)

            event.listen(db.get_bind(), "before_cursor_execute", _log_sql)
            try:
                AIRevertCoordinator.revert(
                    db,
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    actor_role=UserRole.OWNER,
                    operation_id=op.id,
                    client_request_id="req-pr2-standalone",
                    now=utcnow(),
                    persist_message_result=False,
                    allow_changeset_child=False,
                )
                db.commit()
            finally:
                event.remove(db.get_bind(), "before_cursor_execute", _log_sql)

            run_lock_idx = next(i for i, s in enumerate(sql_log) if "SELECT ai_agent_runs.id" in s)
            conv_lock_idx = next(i for i, s in enumerate(sql_log) if "SELECT ai_conversations.id" in s)
            draft_lock_idx = next(
                i
                for i, s in enumerate(sql_log)
                if "FROM ai_task_drafts" in s and "ai_task_drafts.payload_hash" in s
            )
            self.assertLess(run_lock_idx, conv_lock_idx)
            self.assertLess(conv_lock_idx, draft_lock_idx)
            # When persist_message_result=False, find_message_operation_result_card must NOT load full AIMessage rows.
            self.assertFalse(
                any("SELECT ai_messages.id," in s for s in sql_log),
                f"Unexpected AIMessage row lock when persist_message_result=False: {sql_log}",
            )

            # 2) _existing_public_entities must also skip AIMessage when persist_message_result=False.
            entities = AIRevertCoordinator._existing_public_entities(
                db,
                operation=op,
                draft=draft,
                persist_message_result=False,
            )
            self.assertEqual(entities, ())

    def test_changeset_commit_propagates_lock_conflict_operational_error_to_409_and_keeps_pending(self) -> None:
        with self.SessionLocal() as db:
            conv = self._create_conversation(db, conv_id="conv-pr2-cs")
            run = self._create_run(db, run_id="run-pr2-cs", conv_id=conv.id, status="waiting_approval")
            food = Food(
                id="food-pr2-cs",
                family_id=self.family.id,
                name="宫保鸡丁",
                type=FoodType.SELF_MADE.value,
                category="家常菜",
                favorite=False,
                row_version=1,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(food)
            db.flush()

            changeset = AIRunChangeset(
                id="cs-pr2-lock",
                family_id=self.family.id,
                conversation_id=conv.id,
                run_id=run.id,
                status="pending_approval",
                version=1,
                summary="测试组合方案",
                idempotency_key="cs-idem-pr2-lock",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            draft_payload = {
                "draftType": "food_profile",
                "schemaVersion": "food_profile_operation.v1",
                "action": "set_favorite",
                "targetId": food.id,
                "expectedRowVersion": 1,
                "payload": {"favorite": True},
            }
            draft = AITaskDraft(
                id="draft-pr2-cs",
                family_id=self.family.id,
                conversation_id=conv.id,
                source_run_id=run.id,
                changeset_id=changeset.id,
                changeset_seq=1,
                draft_type="food_profile",
                schema_version="food_profile_operation.v1",
                status="pending_confirmation",
                payload=draft_payload,
                payload_hash=derive_draft_payload_hash(draft_payload),
                idempotency_key="idem-pr2-cs",
                version=1,
                selected_for_commit=True,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            approval = AIApprovalRequest(
                id="apr-pr2-cs",
                family_id=self.family.id,
                conversation_id=conv.id,
                run_id=run.id,
                draft_id=None,
                changeset_id=changeset.id,
                changeset_version=1,
                approval_type="changeset.commit",
                status="pending",
                request_payload={
                    "title": "确认组合方案",
                    "instruction": "确认后提交",
                    "approve_label": "确认",
                    "reject_label": "取消",
                },
                field_schema=[],
                initial_values={
                    "changeset": {
                        "changesetId": changeset.id,
                        "version": 1,
                        "items": [
                            {
                                "draftId": draft.id,
                                "selected": True,
                                "payload": draft.payload,
                            }
                        ],
                    }
                },
                submitted_values={},
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            changeset.approval_request_id = approval.id
            db.add_all([changeset, draft, approval])
            db.commit()

            deadlock_exc = OperationalError("UPDATE foods ...", {}, _FakeMySQLDeadlockError(1213))

            # 1) End-to-end changeset commit: lock conflict inside Step 7 rolls back and returns AIConflictError (409),
            # keeping approval/changeset pending for retry.
            with patch.object(DraftCommitCoordinator, "_commit_inside_savepoint", side_effect=deadlock_exc):
                with self.assertRaises(AIConflictError) as ctx:
                    apply_changeset_approval_decision(
                        db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        conversation_id=conv.id,
                        approval_id=approval.id,
                        decision="approved",
                        changeset_version=1,
                        values=approval.initial_values,
                        resolve_user_id=lambda _cid: self.user.id,
                        comment=None,
                    )
            self.assertIn("并发修改冲突", str(ctx.exception))
            refreshed_approval = db.scalar(
                select(AIApprovalRequest)
                .where(AIApprovalRequest.id == approval.id)
                .execution_options(populate_existing=True)
            )
            refreshed_changeset = db.scalar(
                select(AIRunChangeset)
                .where(AIRunChangeset.id == changeset.id)
                .execution_options(populate_existing=True)
            )
            assert refreshed_approval is not None and refreshed_changeset is not None
            self.assertEqual(refreshed_approval.status, "pending")
            self.assertEqual(refreshed_changeset.status, "pending_approval")

            # 2) Direct check: DraftCommitCoordinator.commit_locked(..., persist_message_result=False)
            # must re-raise OperationalError directly without entering _recover_retryable_database_failure.
            request = DraftCommitRequest(
                family_id=self.family.id,
                actor_user_id=self.user.id,
                conversation_id=conv.id,
                run_id=run.id,
                draft_id=draft.id,
                draft_version=1,
                committed_payload=draft.payload,
                execution_mode="manual_approval",
                authorization_source="approval_request",
                authorization_snapshot={"approval_request_id": approval.id, "draft_version": 1},
                approval_request_id=approval.id,
                policy_key=None,
                policy_version=None,
                policy_reason_codes=(),
                committed_at=utcnow(),
            )
            with (
                patch.object(DraftCommitCoordinator, "_validate_locked_request", return_value=None),
                patch.object(DraftCommitCoordinator, "_commit_inside_savepoint", side_effect=deadlock_exc),
                patch.object(DraftCommitCoordinator, "_recover_retryable_database_failure") as mock_recover,
            ):
                with self.assertRaises(OperationalError):
                    DraftCommitCoordinator.commit_locked(
                        db,
                        request=request,
                        locked_run=run,
                        locked_draft=draft,
                        persist_message_result=False,
                    )
                mock_recover.assert_not_called()

            # 3) Simulate real MySQL 1213 inside nested savepoints where savepoint cleanup
            # raises 1305 ("SAVEPOINT does not exist") and buries 1213 in __context__.
            def _make_1305_on_savepoint_rollback(_connection, name: str) -> None:
                raise OperationalError(
                    f"ROLLBACK TO SAVEPOINT {name}",
                    {},
                    _FakeMySQLDeadlockError(1305, f"SAVEPOINT {name} does not exist"),
                )

            standalone_1305 = OperationalError(
                "ROLLBACK TO SAVEPOINT sa_savepoint_1",
                {},
                _FakeMySQLDeadlockError(1305, "SAVEPOINT sa_savepoint_1 does not exist"),
            )
            self.assertFalse(is_database_lock_conflict(standalone_1305))

            chained_1305 = OperationalError(
                "ROLLBACK TO SAVEPOINT sa_savepoint_1",
                {},
                _FakeMySQLDeadlockError(1305, "SAVEPOINT sa_savepoint_1 does not exist"),
            )
            chained_1305.__context__ = deadlock_exc
            self.assertTrue(is_database_lock_conflict(chained_1305))

            dialect = db.get_bind().dialect
            with (
                patch.object(DraftCommitCoordinator, "_commit_inside_savepoint", side_effect=deadlock_exc),
                patch.object(dialect, "do_rollback_to_savepoint", side_effect=_make_1305_on_savepoint_rollback),
            ):
                with self.assertRaises(AIConflictError) as ctx_1305:
                    apply_changeset_approval_decision(
                        db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        conversation_id=conv.id,
                        approval_id=approval.id,
                        decision="approved",
                        changeset_version=1,
                        values=approval.initial_values,
                        resolve_user_id=lambda _cid: self.user.id,
                        comment=None,
                    )
            self.assertIn("并发修改冲突", str(ctx_1305.exception))
            # Session must still be usable after clean rollback and rows remain pending.
            after_1305_approval = db.scalar(
                select(AIApprovalRequest)
                .where(AIApprovalRequest.id == approval.id)
                .execution_options(populate_existing=True)
            )
            assert after_1305_approval is not None
            self.assertEqual(after_1305_approval.status, "pending")

            # 4) Same 1213 -> 1305 savepoint chain inside revert_changeset must execute SQL
            # inside nested savepoints so do_rollback_to_savepoint ACTUALLY fires (raising 1305
            # wrapping 1213), roll back cleanly, and raise 409 revert_lock_conflict.
            cs_rev = AIRunChangeset(
                id="cs-pr2-rev-lock",
                family_id=self.family.id,
                conversation_id=conv.id,
                run_id=run.id,
                status="committed",
                version=1,
                summary="测试撤销死锁",
                idempotency_key="cs-idem-pr2-rev-lock",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            draft_rev = AITaskDraft(
                id="draft-pr2-rev-lock",
                family_id=self.family.id,
                conversation_id=conv.id,
                source_run_id=run.id,
                changeset_id=cs_rev.id,
                changeset_seq=1,
                draft_type="food_profile",
                schema_version="food_profile_operation.v1",
                status="executed",
                payload=draft_payload,
                payload_hash=derive_draft_payload_hash(draft_payload),
                idempotency_key="idem-pr2-rev-lock",
                version=1,
                selected_for_commit=True,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            op_rev = AIOperation(
                id="op-pr2-rev-lock",
                family_id=self.family.id,
                draft_id=draft_rev.id,
                run_id=run.id,
                operation_type="food.set_favorite",
                status="completed",
                execution_mode="manual_approval",
                actor_user_id=self.user.id,
                authorization_source="approval_request",
                authorization_snapshot_json={"source": "approval_request"},
                committed_payload_json=draft_payload,
                result_json={"cache_scopes": ["food", "ai_conversation"]},
                idempotency_key="op-idem-pr2-rev-lock",
                revert_adapter_key="food.favorite.v1",
                revert_context_json={
                    "schema_version": 1,
                    "food_id": food.id,
                    "before_favorite": False,
                    "after_favorite": True,
                    "after_row_version": 1,
                },
                revertible_until=utcnow() + timedelta(minutes=30),
                completed_at=utcnow(),
            )
            db.add_all([cs_rev, draft_rev, op_rev])
            db.commit()

            food_fav_adapter = AIRevertCoordinator.registry.require("food.favorite.v1")

            def _adapter_sql_then_deadlock(revert_ctx):
                # Touch the DB inside nested savepoints so SQLAlchemy materializes
                # savepoints and triggers do_rollback_to_savepoint on unwind.
                revert_ctx.db.execute(text("SELECT 1"))
                raise deadlock_exc

            with (
                patch.object(food_fav_adapter, "revert", side_effect=_adapter_sql_then_deadlock),
                patch.object(
                    dialect,
                    "do_rollback_to_savepoint",
                    side_effect=_make_1305_on_savepoint_rollback,
                ) as mock_rev_sp_rollback,
            ):
                with self.assertRaises(AIRevertError) as rev_ctx:
                    revert_changeset(
                        db,
                        family_id=self.family.id,
                        actor_user_id=self.user.id,
                        actor_role=UserRole.OWNER,
                        changeset_id=cs_rev.id,
                        client_request_id="req-cs-rev-1305",
                        now=utcnow(),
                    )
            self.assertGreaterEqual(mock_rev_sp_rollback.call_count, 1)
            self.assertIsInstance(rev_ctx.exception.__cause__, OperationalError)
            self.assertIn("SAVEPOINT", str(rev_ctx.exception.__cause__))
            self.assertTrue(is_database_lock_conflict(rev_ctx.exception.__cause__))
            self.assertEqual(rev_ctx.exception.code, "revert_lock_conflict")
            self.assertEqual(rev_ctx.exception.status_code, 409)
            self.assertFalse(rev_ctx.exception.permanent_block)
            refreshed_cs_rev = db.scalar(
                select(AIRunChangeset)
                .where(AIRunChangeset.id == cs_rev.id)
                .execution_options(populate_existing=True)
            )
            assert refreshed_cs_rev is not None
            self.assertEqual(refreshed_cs_rev.status, "committed")

    def test_single_draft_commit_1213_to_1305_forces_full_rollback_and_relock(self) -> None:
        with self.SessionLocal() as db:
            conv = self._create_conversation(db, conv_id="conv-pr2-single-1305")
            run = self._create_run(db, run_id="run-pr2-single-1305", conv_id=conv.id, status="waiting_approval")
            food = Food(
                id="food-pr2-single-1305",
                family_id=self.family.id,
                name="麻婆豆腐",
                type=FoodType.SELF_MADE.value,
                category="家常菜",
                favorite=False,
                row_version=1,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(food)
            db.flush()

            draft_payload = {
                "draftType": "food_profile",
                "schemaVersion": "food_profile_operation.v1",
                "action": "set_favorite",
                "targetId": food.id,
                "expectedRowVersion": 1,
                "payload": {"favorite": True},
            }
            draft = AITaskDraft(
                id="draft-pr2-single-1305",
                family_id=self.family.id,
                conversation_id=conv.id,
                source_run_id=run.id,
                draft_type="food_profile",
                schema_version="food_profile_operation.v1",
                status="pending_confirmation",
                payload=draft_payload,
                payload_hash=derive_draft_payload_hash(draft_payload),
                idempotency_key="idem-pr2-single-1305",
                version=1,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            approval = AIApprovalRequest(
                id="apr-pr2-single-1305",
                family_id=self.family.id,
                conversation_id=conv.id,
                run_id=run.id,
                draft_id=draft.id,
                draft_version=1,
                draft_schema_version="food_profile_operation.v1",
                approval_type="food.set_favorite",
                status="pending",
                request_payload={"title": "确认收藏", "instruction": "确认收藏"},
                field_schema=[],
                initial_values={"draft": draft_payload},
                submitted_values={},
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([draft, approval])
            db.commit()

            deadlock_exc = OperationalError("UPDATE foods ...", {}, _FakeMySQLDeadlockError(1213))

            def _make_1305(_connection, name: str) -> None:
                raise OperationalError(
                    f"ROLLBACK TO SAVEPOINT {name}",
                    {},
                    _FakeMySQLDeadlockError(1305, f"SAVEPOINT {name} does not exist"),
                )

            # 1) manual_approval: MySQL 1213 -> 1305 leaves SQLAlchemy root transaction.is_active == True,
            # while a concurrent session rejects the approval. Recovery MUST force db.rollback() +
            # _relock_after_full_rollback() and fail with AIConflictError instead of overwriting the rejected draft.
            def _deadlock_after_concurrent_reject(*_args, **_kwargs):
                db.execute(text("SELECT 1"))
                with self.SessionLocal() as other_db:
                    other_apr = other_db.get(AIApprovalRequest, approval.id)
                    other_draft = other_db.get(AITaskDraft, draft.id)
                    assert other_apr is not None and other_draft is not None
                    other_apr.status = "rejected"
                    other_apr.decision = "rejected"
                    other_draft.status = "rejected"
                    other_db.commit()
                raise deadlock_exc

            manual_req = DraftCommitRequest(
                family_id=self.family.id,
                actor_user_id=self.user.id,
                conversation_id=conv.id,
                run_id=run.id,
                draft_id=draft.id,
                draft_version=1,
                committed_payload=draft_payload,
                execution_mode="manual_approval",
                authorization_source="approval_request",
                authorization_snapshot={"approval_request_id": approval.id, "draft_version": 1},
                approval_request_id=approval.id,
                policy_key=None,
                policy_version=None,
                policy_reason_codes=(),
                committed_at=utcnow(),
            )
            # Simulate approval_decisions.py marking approval approved in the uncommitted
            # outer transaction before invoking commit_locked.
            approval.status = "approved"
            approval.decision = "approved"
            approval.updated_by = self.user.id
            db.flush()

            dialect = db.get_bind().dialect
            with (
                patch.object(DraftCommitCoordinator, "_commit_inside_savepoint", side_effect=_deadlock_after_concurrent_reject),
                patch.object(dialect, "do_rollback_to_savepoint", side_effect=_make_1305) as mock_manual_sp,
            ):
                with self.assertRaisesRegex(AIConflictError, "已处理"):
                    DraftCommitCoordinator.commit_locked(
                        db,
                        request=manual_req,
                        locked_run=run,
                        locked_draft=draft,
                    )
            self.assertGreaterEqual(mock_manual_sp.call_count, 1)
            refreshed_draft = db.scalar(
                select(AITaskDraft).where(AITaskDraft.id == draft.id).execution_options(populate_existing=True)
            )
            assert refreshed_draft is not None
            self.assertEqual(refreshed_draft.status, "rejected")

            # 2) policy_auto: uncommitted draft created inside outer txn vanishes when MySQL 1213 rolls back.
            # Recovery MUST force db.rollback(), persist durable run-level auto_execution block, and raise AIConflictError.
            policy_run = self._create_run(db, run_id="run-pr2-policy-1305", conv_id=conv.id, status="running")
            db.commit()

            policy_draft = AITaskDraft(
                id="draft-pr2-policy-uncommitted",
                family_id=self.family.id,
                conversation_id=conv.id,
                source_run_id=policy_run.id,
                draft_type="food_profile",
                schema_version="food_profile_operation.v1",
                status="pending_confirmation",
                execution_route="policy_auto",
                payload=draft_payload,
                payload_hash=derive_draft_payload_hash(draft_payload),
                idempotency_key="idem-pr2-policy-uncommitted",
                version=1,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            policy_run.auto_execution_attempted = True
            db.add(policy_draft)
            db.flush()  # Intentionally uncommitted, matching routing.py:216!

            policy_req = DraftCommitRequest(
                family_id=self.family.id,
                actor_user_id=self.user.id,
                conversation_id=conv.id,
                run_id=policy_run.id,
                draft_id=policy_draft.id,
                draft_version=1,
                committed_payload=draft_payload,
                execution_mode="policy_auto",
                authorization_source="catalog_default",
                authorization_snapshot={"source": "catalog_default"},
                approval_request_id=None,
                policy_key="food.favorite.v1",
                policy_version="1",
                policy_reason_codes=(),
                committed_at=utcnow(),
            )

            def _policy_sql_then_deadlock(*_args, **_kwargs):
                db.execute(text("SELECT 1"))
                raise deadlock_exc

            with (
                patch.object(DraftCommitCoordinator, "_commit_inside_savepoint", side_effect=_policy_sql_then_deadlock),
                patch.object(dialect, "do_rollback_to_savepoint", side_effect=_make_1305) as mock_policy_sp,
                patch(
                    "app.services.ai_operations.commit_coordinator.persist_run_auto_execution_blocked_after_rollback",
                    return_value=True,
                ) as mock_persist_block,
            ):
                with self.assertRaises(AIConflictError):
                    DraftCommitCoordinator.commit_locked(
                        db,
                        request=policy_req,
                        locked_run=policy_run,
                        locked_draft=policy_draft,
                    )
            self.assertGreaterEqual(mock_policy_sp.call_count, 1)
            mock_persist_block.assert_called_once()
            self.assertIsNone(
                db.scalar(
                    select(AITaskDraft)
                    .where(AITaskDraft.id == policy_draft.id)
                    .execution_options(populate_existing=True)
                )
            )

    def test_ingredient_dispose_unit_conversion_and_precision_validation(self) -> None:
        with self.SessionLocal() as db:
            ingredient = Ingredient(
                id="ing-pr2-disp",
                family_id=self.family.id,
                name="牛肉",
                category="肉类",
                default_unit="kg",
                default_storage="冷藏",
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                unit_conversions=[{"unit": "g", "ratio_to_default": 0.001}],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            batch = InventoryItem(
                id="inv-pr2-disp",
                family_id=self.family.id,
                target_type=InventoryTargetType.INGREDIENT.value,
                ingredient_id=ingredient.id,
                quantity=Decimal("1.00"),
                consumed_quantity=Decimal("0.00"),
                unit="kg",
                status=InventoryStatus.FRESH,
                purchase_date=date(2026, 12, 1),
                storage_location="冷藏",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([ingredient, batch])
            db.commit()

            # 1) Incompatible unit must raise ValueError (not unhandled UnitConversionError).
            with self.assertRaises(ValueError):
                normalize_inventory_operation_draft(
                    db,
                    family_id=self.family.id,
                    payload={
                        "operations": [
                            {
                                "action": "dispose",
                                "targetType": "ingredient",
                                "ingredientId": ingredient.id,
                                "inventoryItemId": batch.id,
                                "quantity": 1,
                                "unit": "瓶",
                                "reason": "过期",
                            }
                        ]
                    },
                )

            # 2) Sub-0.01 precision underflow (1g -> 0.001kg -> quantized 0.00) must raise ValueError.
            with self.assertRaises(ValueError) as ctx:
                normalize_inventory_operation_draft(
                    db,
                    family_id=self.family.id,
                    payload={
                        "operations": [
                            {
                                "action": "dispose",
                                "targetType": "ingredient",
                                "ingredientId": ingredient.id,
                                "inventoryItemId": batch.id,
                                "quantity": 1,
                                "unit": "g",
                                "reason": "变质",
                            }
                        ]
                    },
                )
            self.assertIn("最小计量精度", str(ctx.exception))

    def test_timeline_messages_events_and_stream_hydrate_server_now_and_media_access(self) -> None:
        with self.SessionLocal() as db:
            conv = self._create_conversation(db, conv_id="conv-pr2-hydrate")
            run = self._create_run(db, run_id="run-pr2-hydrate", conv_id=conv.id)
            asset = MediaAsset(
                id="media-pr2-1",
                family_id=self.family.id,
                entity_type="food",
                entity_id="food-pr2-media",
                name="dish.jpg",
                url="/api/media/stale-url",
                file_path="families/f/dish.jpg",
                source=MediaSource.UPLOAD,
                alt="dish",
                size_bytes=1234,
                created_by=self.user.id,
            )
            db.add(asset)
            db.flush()

            timeline = AITimelineService(db)
            created = timeline.create_message(
                family_id=self.family.id,
                conversation_id=conv.id,
                role="assistant",
                content="",
                parts=[],
                run_id=run.id,
                status="running",
                created_by=self.user.id,
            )
            assert created.message is not None
            timeline.append_part(
                family_id=self.family.id,
                conversation_id=conv.id,
                message_id=created.message.id,
                run_id=run.id,
                part={
                    "id": "part-res-1",
                    "type": "result_card",
                    "card": {
                        "id": "card-res-1",
                        "type": "operation_result",
                        "title": "已更新食物",
                        "data": {
                            "draft_id": "draft-hydrate-1",
                            "operation_id": "op-hydrate-1",
                            "actionSummary": "已收藏食物",
                            "entityCount": 1,
                            "entityCountLabel": "1 个食物",
                            "workspaceLabel": "食物库",
                            "workspaceHint": "可前往食物库查看",
                            "revert_availability": "available",
                            "revertible_until": (utcnow() + timedelta(minutes=30)).isoformat(),
                            "server_now": "2020-01-01T00:00:00+00:00",
                            "image": {"id": asset.id, "media_reference": True, "url": "/media/stale.jpg"},
                        },
                    },
                },
                created_by=self.user.id,
            )
            timeline.terminal(
                family_id=self.family.id,
                conversation_id=conv.id,
                message_id=created.message.id,
                run_id=run.id,
                status="completed",
                created_by=self.user.id,
            )
            db.commit()

        # 1) GET /messages hydrates server_now & media without extra snapshot query
        res_messages = self.client.get(f"/api/ai/conversations/{conv.id}/messages")
        self.assertEqual(res_messages.status_code, 200)
        msg_payload = res_messages.json()
        self.assertEqual(msg_payload["snapshot_sequence"], 3)
        msg_card_data = msg_payload["messages"][0]["parts"][0]["card"]["data"]
        self.assertNotEqual(msg_card_data["server_now"], "2020-01-01T00:00:00+00:00")
        self.assertIn(asset.id, msg_card_data["image"]["url"])
        self.assertIn("ticket=", msg_card_data["image"]["url"])

        # 2) GET /events hydrates server_now & media
        res_events = self.client.get(f"/api/ai/conversations/{conv.id}/events?after_sequence=0")
        self.assertEqual(res_events.status_code, 200)
        events_payload = res_events.json()["events"]
        part_event = next(e for e in events_payload if e["event_type"] == "part.appended")
        event_card_data = part_event["payload"]["part"]["card"]["data"]
        self.assertNotEqual(event_card_data["server_now"], "2020-01-01T00:00:00+00:00")
        self.assertIn("ticket=", event_card_data["image"]["url"])

        # 3) GET /events/stream?follow=false hydrates server_now & media inside short_db
        res_stream = self.client.get(f"/api/ai/conversations/{conv.id}/events/stream?after_sequence=0&follow=false")
        self.assertEqual(res_stream.status_code, 200)
        streamed_events = []
        for block in res_stream.text.split("\n\n"):
            for line in block.splitlines():
                if line.startswith("data: "):
                    streamed_events.append(json.loads(line[6:]))
        stream_part_event = next(e for e in streamed_events if e["event_type"] == "part.appended")
        stream_card_data = stream_part_event["payload"]["part"]["card"]["data"]
        self.assertNotEqual(stream_card_data["server_now"], "2020-01-01T00:00:00+00:00")
        self.assertIn("ticket=", stream_card_data["image"]["url"])

    def test_recent_revert_titles_ingredient_preview_and_entity_type(self) -> None:
        now = utcnow()
        base_op = AIOperation(
            id="op-title-1",
            family_id=self.family.id,
            draft_id="d-1",
            operation_type="food.set_favorite",
            status="completed",
            execution_mode="policy_auto",
            actor_user_id=self.user.id,
            authorization_source="catalog_default",
            authorization_snapshot_json={},
            committed_payload_json={},
            result_json={},
            idempotency_key="k-1",
            revert_adapter_key="food.favorite.v1",
            revert_context_json={"schema_version": 1},
            completed_at=now,
        )
        fav_draft = AITaskDraft(
            id="d-1",
            family_id=self.family.id,
            conversation_id="c-1",
            draft_type="food_profile",
            schema_version="food_profile_operation.v1",
            payload={"action": "set_favorite", "before": {"name": "糖醋排骨"}, "payload": {"favorite": True}},
            payload_hash="h1",
            idempotency_key="dk1",
        )
        title, subtitle = _standalone_title_and_summary(base_op, fav_draft)
        self.assertEqual(title, "收藏「糖醋排骨」")
        self.assertEqual(subtitle, "自动执行")

        cook_op = AIOperation(
            id="op-title-2",
            family_id=self.family.id,
            draft_id="d-2",
            operation_type="recipe.cook",
            status="completed",
            execution_mode="manual_approval",
            actor_user_id=self.user.id,
            authorization_source="approval_request",
            authorization_snapshot_json={},
            committed_payload_json={},
            result_json={},
            idempotency_key="k-2",
            revert_adapter_key="recipe_cook.v1",
            revert_context_json={"schema_version": 1},
            completed_at=now,
        )
        cook_draft = AITaskDraft(
            id="d-2",
            family_id=self.family.id,
            conversation_id="c-1",
            draft_type="recipe_cook",
            schema_version="recipe_cook_operation.v2",
            payload={"title": "酸菜鱼"},
            payload_hash="h2",
            idempotency_key="dk2",
        )
        cook_title, _ = _standalone_title_and_summary(cook_op, cook_draft)
        self.assertEqual(cook_title, "完成做菜：酸菜鱼")

        meal_op = AIOperation(
            id="op-title-3",
            family_id=self.family.id,
            draft_id="d-3",
            operation_type="meal_log.create",
            status="completed",
            execution_mode="policy_auto",
            actor_user_id=self.user.id,
            authorization_source="catalog_default",
            authorization_snapshot_json={},
            committed_payload_json={},
            result_json={},
            idempotency_key="k-3",
            revert_adapter_key="meal_log.simple_create.v1",
            revert_context_json={"schema_version": 1},
            completed_at=now,
        )
        meal_draft = AITaskDraft(
            id="d-3",
            family_id=self.family.id,
            conversation_id="c-1",
            draft_type="meal_log",
            schema_version="meal_log_operation.v1",
            payload={"action": "create", "payload": {"foods": [{"name": "葱油拌面"}, {"name": "煎蛋"}]}},
            payload_hash="h3",
            idempotency_key="dk3",
        )
        meal_title, _ = _standalone_title_and_summary(meal_op, meal_draft)
        self.assertEqual(meal_title, "记录餐食：葱油拌面、煎蛋")

        self.assertEqual(
            _preview_ingredient_profile(
                {
                    "draftType": "ingredient_profile",
                    "schemaVersion": "ingredient_profile_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-transition-preview",
                            "action": "transition_tracking_mode",
                            "before": {"name": "生抽"},
                            "payload": {"target_mode": "presence_only"},
                        }
                    ],
                }
            ),
            "切换管理方式 · 生抽",
        )
        self.assertEqual(
            operation_result_entity_type(draft_type="ingredient_profile", business_entity_type="Ingredient"),
            "ingredient",
        )

    def test_registry_caching_isolates_mutations(self) -> None:
        reg1 = build_workspace_tool_registry()
        original_count = len(reg1.list())
        reg1._tools["__injected_test_tool__"] = reg1.list()[0]
        reg2 = build_workspace_tool_registry()
        self.assertEqual(len(reg2.list()), original_count)
        self.assertNotIn("__injected_test_tool__", reg2._tools)

        sreg1 = build_workspace_skill_registry()
        skill_count = len(sreg1.list())
        sreg1._skills["__injected_test_skill__"] = sreg1.list()[0]
        sreg2 = build_workspace_skill_registry()
        self.assertEqual(len(sreg2.list()), skill_count)
        self.assertNotIn("__injected_test_skill__", sreg2._skills)

    def test_append_tape_entries_deduplicates_in_batch_and_existing_db_rows(self) -> None:
        with self.SessionLocal() as db:
            conv = self._create_conversation(db, conv_id="conv-pr2-tape")
            run = self._create_run(db, run_id="run-pr2-tape", conv_id=conv.id, status="running")
            first = append_tape_entry(
                db,
                family_id=self.family.id,
                run_id=run.id,
                conversation_id=conv.id,
                step_index=1,
                entry_type="tool_result",
                role="tool",
                tool_call_id="call-existing",
                tool_name="inventory.read",
                content_json={"output": {"ok": True}},
            )
            db.commit()

            persisted = append_tape_entries(
                db,
                family_id=self.family.id,
                run_id=run.id,
                conversation_id=conv.id,
                step_index=1,
                entries=[
                    {
                        "entry_type": "tool_result",
                        "role": "tool",
                        "tool_call_id": "call-existing",
                        "tool_name": "inventory.read",
                        "content_json": {"output": {"ok": "duplicate-db"}},
                    },
                    {
                        "entry_type": "tool_result",
                        "role": "tool",
                        "tool_call_id": "call-new-1",
                        "tool_name": "food.read",
                        "content_json": {"output": {"n": 1}},
                    },
                    {
                        "entry_type": "tool_result",
                        "role": "tool",
                        "tool_call_id": "call-new-1",
                        "tool_name": "food.read",
                        "content_json": {"output": {"n": 2}},
                    },
                    {
                        "entry_type": "tool_result",
                        "role": "tool",
                        "tool_call_id": "call-new-2",
                        "tool_name": "recipe.read",
                        "content_json": {"output": {"n": 3}},
                    },
                ],
            )
            db.commit()

            self.assertEqual(len(persisted), 4)
            self.assertEqual(persisted[0].id, first.id)
            self.assertEqual(persisted[1].id, persisted[2].id)
            self.assertEqual([persisted[0].seq, persisted[1].seq, persisted[3].seq], [1, 2, 3])
            rows = list(
                db.scalars(
                    select(AIRunTapeEntry)
                    .where(AIRunTapeEntry.run_id == run.id)
                    .order_by(AIRunTapeEntry.seq.asc())
                )
            )
            self.assertEqual(len(rows), 3)
            self.assertEqual(int(run.next_tape_seq), 3)

    def test_policy_registry_shares_preloaded_targets_in_evaluate_draft_but_never_under_recheck_lock(self) -> None:
        with self.SessionLocal() as db:
            policy = ShoppingSafeWritePolicy()
            registry = AutoExecutionPolicyRegistry([policy])
            payload = {
                "draftType": "shopping_list",
                "schemaVersion": "shopping_list_operation.v1",
                "operations": [
                    {
                        "action": "create",
                        "payload": {"name": "厨房纸", "quantity": 2, "unit": "卷"},
                    }
                ],
            }
            from app.services.ai_auto_execution.policies import shopping_safe_write as ssw_mod

            original_load = ssw_mod._load_server_targets
            with patch.object(
                ssw_mod,
                "_load_server_targets",
                wraps=original_load,
            ) as mock_load:
                registry.evaluate_draft(
                    db=db,
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    draft_type="shopping_list",
                    payload=payload,
                    evidence_input=None,
                    current_message="买两卷厨房纸",
                    trusted_resolution_sources={},
                    authorization=EffectiveAuthorization(
                        enabled=True,
                        source="catalog_default",
                        snapshot={},
                        reason_codes=(),
                    ),
                    auto_execution_attempted=True,
                    has_continuation=False,
                    registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
                )
                # _load_server_targets should only have been invoked ONCE (inside preload_targets), not twice!
                self.assertEqual(mock_load.call_count, 1)

            # Under recheck_no_change_under_lock, any preloaded_targets on context MUST be discarded.
            sentinel_targets = policy.preload_targets(db=db, family_id=self.family.id, payload=payload)
            ctx = AutoExecutionPolicyContext(
                db=db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                draft_type="shopping_list",
                payload=payload,
                evidence=IntentEvidenceValidation(
                    clarity="clear",
                    normalized_evidence={},
                    verified_fields=frozenset(),
                    verified_values={},
                    reason_codes=(),
                ),
                authorization=EffectiveAuthorization(
                    enabled=True,
                    source="catalog_default",
                    snapshot={},
                    reason_codes=(),
                ),
                auto_execution_attempted=True,
                has_continuation=False,
                registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
                preloaded_targets=sentinel_targets,
            )
            seen_preloaded: list[object] = []
            original_eval = policy.evaluate

            def _inspect_eval(eval_ctx: AutoExecutionPolicyContext):
                seen_preloaded.append(eval_ctx.preloaded_targets)
                return original_eval(eval_ctx)

            with (
                patch.object(policy, "lock_no_change_targets", return_value=True),
                patch.object(policy, "evaluate", side_effect=_inspect_eval),
            ):
                registry.recheck_no_change_under_lock(
                    context=ctx,
                    expected_policy_key=policy.key,
                    expected_policy_version=policy.version,
                )
            self.assertEqual(seen_preloaded, [None])

    def test_client_projection_does_not_mutate_input_and_isolates_returned_copy(self) -> None:
        raw = {
            "message": {
                "id": "m1",
                "parts": [
                    {
                        "id": "p1",
                        "type": "draft",
                        "draft": {
                            "id": "d1",
                            "schema_version": "recipe_cook_operation.v2",
                            "payload": {"recipeId": "r1"},
                        },
                    }
                ],
                "metadata": {"artifacts": [{"type": "x", "schemaVersion": "recipe_cook_operation.v2"}]},
            },
            "included": {
                "drafts": [
                    {
                        "id": "d1",
                        "schema_version": "recipe_cook_operation.v2",
                        "payload": {"recipeId": "r1"},
                    }
                ],
                "approvals": [],
            },
        }
        projected = project_ai_chat_response(
            raw,
            DraftContractCapabilities(values=frozenset()),
        )
        # Original input must be completely untouched.
        self.assertEqual(raw["message"]["parts"][0]["type"], "draft")
        self.assertEqual(raw["message"]["parts"][0]["draft"]["payload"], {"recipeId": "r1"})
        self.assertEqual(len(raw["message"]["metadata"]["artifacts"]), 1)
        # Projected output filters v2 for legacy viewer.
        self.assertEqual(projected["message"]["parts"][0]["type"], "error_recovery")
        self.assertEqual(projected["message"]["metadata"]["artifacts"], [])
        self.assertEqual(projected["included"]["drafts"], [])

    def test_token_usage_sql_aggregation_handles_windows_and_fallbacks(self) -> None:
        with self.SessionLocal() as db:
            conv = self._create_conversation(db, conv_id="conv-pr2-tokens")
            run = self._create_run(db, run_id="run-pr2-tokens", conv_id=conv.id)
            now = utcnow()
            db.add_all(
                [
                    # Inside 24h: total_tokens=0 falls back to input+output
                    AIRunLLMExchange(
                        id="ex-pr2-1",
                        family_id=self.family.id,
                        run_id=run.id,
                        conversation_id=conv.id,
                        trace_id="t1",
                        provider_round=1,
                        attempt_index=1,
                        mode="chat",
                        model="m1",
                        input_tokens=100,
                        output_tokens=50,
                        total_tokens=0,
                        cached_tokens=20,
                        estimated_cost_usd=0.0125,
                        status="completed",
                        started_at=now - timedelta(hours=2),
                    ),
                    # Inside 7d (outside 24h)
                    AIRunLLMExchange(
                        id="ex-pr2-2",
                        family_id=self.family.id,
                        run_id=run.id,
                        conversation_id=conv.id,
                        trace_id="t2",
                        provider_round=1,
                        attempt_index=1,
                        mode="chat",
                        model="m1",
                        input_tokens=200,
                        output_tokens=100,
                        total_tokens=350,
                        cached_tokens=-5,
                        estimated_cost_usd=-1.0,
                        status="completed",
                        started_at=now - timedelta(days=3),
                    ),
                    # Inside 30d (outside 7d)
                    AIRunLLMExchange(
                        id="ex-pr2-3",
                        family_id=self.family.id,
                        run_id=run.id,
                        conversation_id=conv.id,
                        trace_id="t3",
                        provider_round=1,
                        attempt_index=1,
                        mode="chat",
                        model="m1",
                        input_tokens=400,
                        output_tokens=100,
                        total_tokens=500,
                        cached_tokens=10,
                        estimated_cost_usd=0.05,
                        status="completed",
                        started_at=now - timedelta(days=15),
                    ),
                ]
            )
            db.commit()

            metrics = _build_token_usage_metrics(db, family_id=self.family.id, user_id=self.user.id)
            windows = metrics["windows"]
            self.assertEqual(windows["24h"]["exchangeCount"], 1)
            self.assertEqual(windows["24h"]["totalTokens"], 150)
            self.assertEqual(windows["24h"]["cachedTokens"], 20)
            self.assertAlmostEqual(windows["24h"]["estimatedCostUsd"], 0.0125, places=6)

            self.assertEqual(windows["7d"]["exchangeCount"], 2)
            self.assertEqual(windows["7d"]["totalTokens"], 500)
            self.assertEqual(windows["7d"]["cachedTokens"], 20)
            self.assertAlmostEqual(windows["7d"]["estimatedCostUsd"], 0.0125, places=6)

            self.assertEqual(windows["30d"]["exchangeCount"], 3)
            self.assertEqual(windows["30d"]["totalTokens"], 1000)
            self.assertEqual(windows["30d"]["cachedTokens"], 30)
            self.assertAlmostEqual(windows["30d"]["estimatedCostUsd"], 0.0625, places=6)
