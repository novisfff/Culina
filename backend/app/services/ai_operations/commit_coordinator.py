from __future__ import annotations

import logging
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.enums import ActivityAction
from app.core.utils import utcnow
from app.models.domain import (
    AIAgentRun,
    AIApprovalRequest,
    AIOperation,
    AITaskDraft,
)
from app.repos.ai_operations import (
    acquire_draft_operation,
    claim_failed_operation_for_retry,
    operation_for_draft_for_update,
)
from app.repos.meal_log_record_operations import (
    IDEMPOTENCY_KEY_REUSED_CODE,
    RECORD_OPERATION_REVERTED_CODE,
    MealRecordIdempotencyError,
)
from app.services.activity import log_activity
from app.services.ai_auto_execution.policies._common import active_actor
from app.services.ai_auto_execution.policy_registry import auto_execution_policy_registry
from app.services.ai_auto_execution.policy_types import (
    AutoExecutionPolicyContext,
    ConcurrencyStrategy,
    DraftCommitRequest,
    DraftCommitResult,
    DraftExecutionReceipt,
    IntentEvidenceValidation,
)
from app.services.ai_auto_execution.settings import resolve_effective_authorization
from app.services.ai_contracts.errors import AIConflictError, AutoExecutionBlockRequired
from app.services.ai_contracts.occ import (
    extract_supplied_row_version,
    is_database_lock_conflict,
)
from app.services.ai_contracts.status import (
    DRAFT_EXECUTION_FAILED,
    DRAFT_EXECUTED,
    DRAFT_PENDING_RETRY,
    is_operation_completed,
    normalize_draft_status,
)
from app.services.ai_operations.commit_projection import (
    apply_operation_request_audit as _apply_operation_request_audit,
    derive_draft_operation_idempotency_key,
    derive_draft_payload_hash,
    empty_receipt as _empty_receipt,
    failed_commit_result,
    payload_contains_recipe_cook as _payload_contains_recipe_cook,
    persist_commit_result,
    receipt_from_operation,
    receipt_to_json,
    replay_commit_result,
)
from app.services.ai_operations.commit_recovery import (
    DATABASE_CONNECTION_FAILURE_CODES,
    DATABASE_CONNECTION_FAILURE_MARKERS,
    DATABASE_FAILURE_ERROR_CODE,
    DATABASE_FAILURE_ERROR_MESSAGE,
    DOMAIN_CONFLICT_ERROR_CODE,
    DOMAIN_CONFLICT_ERROR_MESSAGE,
    DOMAIN_FAILURE_ERROR_CODE,
    DOMAIN_FAILURE_ERROR_MESSAGE,
    DOMAIN_VALIDATION_ERROR_CODE,
    MAX_MANUAL_COMMIT_RETRIES,
    NON_DEGRADABLE_CONFLICT_CODES,
    NON_DEGRADABLE_CONFLICT_RECOVERY_HINT,
    OUTER_TRANSACTION_ABORT_CODES,
    OUTER_TRANSACTION_ABORT_MARKERS,
    PolicyCommitDegradedError,
    TRANSIENT_DATABASE_ERROR_CODE,
    TRANSIENT_DATABASE_ERROR_MESSAGE,
    _database_error_may_have_aborted_outer_transaction,
    _is_retryable_database_failure,
    _matches_error_codes_or_markers,
    can_offer_manual_commit_retry,
    extract_safe_validation_error,
    recover_retryable_database_failure,
    recover_terminal_database_failure,
    relock_after_full_rollback,
    safe_failure_message,
)
from app.services.ai_operations.recovery import build_failure_summary
from app.services.ai_operations.executor import execute_ai_operation_draft
from app.services.ai_operations.highlights import classify_approval_highlight
from app.services.ai_operations.registry import draft_operation_registry
from app.services.ai_operations.registry_types import DraftPostExecuteContext
from app.services.ai_operations.run_blocking import (
    auto_execution_blocked_record,
    persist_run_auto_execution_blocked_after_rollback,
)
from app.services.ai_operations.run_cancellation import (
    cancellation_wins,
    lock_run_for_transition,
)
from app.services.food_plan_locking import FoodPlanConflict
from app.services.inventory_versions import InventoryConflictError
from app.services.meal_log_versions import MealLogConflictError
from app.services.recipe_versions import RecipeConflictError
from app.services.revert_window import DOMAIN_REVERT_WINDOW


logger = logging.getLogger(__name__)
REVERT_WINDOW = DOMAIN_REVERT_WINDOW


class DraftCommitCoordinator:
    @classmethod
    def commit_locked(
        cls,
        db: Session,
        *,
        request: DraftCommitRequest,
        locked_run: AIAgentRun | None,
        locked_draft: AITaskDraft,
        degrade_recoverable_conflicts: bool = False,
        persist_message_result: bool = True,
    ) -> DraftCommitResult:
        cls._validate_locked_request(
            db,
            request=request,
            locked_run=locked_run,
            locked_draft=locked_draft,
        )
        try:
            with db.begin_nested():
                return cls._commit_inside_savepoint(
                    db,
                    request=request,
                    locked_run=locked_run,
                    locked_draft=locked_draft,
                    retry_operation_id=None,
                    degrade_recoverable_conflicts=degrade_recoverable_conflicts,
                    persist_message_result=persist_message_result,
                )
        except OperationalError as error:
            if not persist_message_result:
                # Changeset child commits run inside an outer savepoint owned by
                # `changeset_commit.py`.  Never run inner recovery on a potentially
                # transaction-aborted connection (for example MySQL 1213 deadlock);
                # propagate directly so the outer changeset handler rolls back cleanly.
                raise
            if _is_retryable_database_failure(error):
                return cls._recover_retryable_database_failure(
                    db,
                    request=request,
                    locked_run=locked_run,
                    locked_draft=locked_draft,
                    error=error,
                )
            if request.execution_mode != "policy_auto":
                raise
            logger.exception(
                "AI policy draft commit terminal database failure family_id=%s draft_id=%s",
                request.family_id,
                request.draft_id,
            )
            return cls._recover_terminal_database_failure(
                db,
                request=request,
                locked_run=locked_run,
                locked_draft=locked_draft,
                error=error,
            )

    @classmethod
    def retry_pending_locked(
        cls,
        db: Session,
        *,
        family_id: str,
        actor_user_id: str,
        locked_run: AIAgentRun,
        locked_draft: AITaskDraft,
        expected_payload_hash: str,
        now: datetime,
    ) -> DraftCommitResult:
        if locked_run.family_id != family_id or locked_draft.family_id != family_id:
            raise AIConflictError("重试对象不属于当前家庭")
        if locked_draft.source_run_id != locked_run.id:
            raise AIConflictError("重试草稿关联的运行已变化")
        if locked_draft.execution_route != "policy_auto":
            raise AIConflictError("人工确认草稿必须通过原重试确认处理")
        if normalize_draft_status(locked_draft.status) != DRAFT_PENDING_RETRY:
            raise AIConflictError("草稿不处于可重试状态")
        if db.scalar(
            select(AIApprovalRequest.id).where(
                AIApprovalRequest.family_id == family_id,
                AIApprovalRequest.draft_id == locked_draft.id,
                AIApprovalRequest.approval_type.like("%.retry"),
            )
        ) is not None:
            raise AIConflictError("人工确认草稿必须通过原重试确认处理")
        if expected_payload_hash != locked_draft.payload_hash:
            raise AIConflictError("草稿载荷已变化，不能重试原操作")
        if derive_draft_payload_hash(locked_draft.payload) != locked_draft.payload_hash:
            raise AIConflictError("草稿载荷摘要不匹配，不能执行")
        if locked_run.created_by != actor_user_id:
            raise AIConflictError("只能由原执行人重试自动操作")
        if not active_actor(db, family_id=family_id, actor_user_id=actor_user_id):
            raise AIConflictError("当前用户已不是有效家庭成员")
        if not locked_run.auto_execution_attempted:
            raise AIConflictError("该运行没有可恢复的自动执行尝试")
        if cancellation_wins(db, run=locked_run, lock_request=False):
            raise AIConflictError("运行任务已取消，不能重试自动操作")

        operation_key = derive_draft_operation_idempotency_key(
            locked_draft.id,
            locked_draft.version,
        )
        operation_snapshot = db.scalar(
            select(AIOperation).where(
                AIOperation.family_id == family_id,
                AIOperation.draft_id == locked_draft.id,
                AIOperation.idempotency_key == operation_key,
            )
        )
        if operation_snapshot is None:
            any_operation = db.scalar(
                select(AIOperation.id).where(
                    AIOperation.family_id == family_id,
                    AIOperation.draft_id == locked_draft.id,
                )
            )
            if any_operation is not None:
                raise AIConflictError("草稿版本已变化，不能重试原操作")
            raise AIConflictError("没有可恢复的自动执行操作")
        cls._validate_operation_identity(
            operation_snapshot,
            request_payload=locked_draft.payload,
            request_mode="policy_auto",
            operation_type=operation_snapshot.operation_type,
            family_id=family_id,
            draft_id=locked_draft.id,
            run_id=locked_run.id,
        )
        if is_operation_completed(operation_snapshot.status):
            return cls._replay_result(db, operation=operation_snapshot, draft=locked_draft)

        # Lock Operation BEFORE Membership to match AIRevertCoordinator's global
        # lock order (AIAgentRun -> AITaskDraft -> AIOperation -> Membership -> Domain).
        db.expire(operation_snapshot)
        operation = operation_for_draft_for_update(
            db,
            family_id=family_id,
            draft_id=locked_draft.id,
            idempotency_key=operation_key,
        )
        if operation is None:
            raise AIConflictError("没有可恢复的自动执行操作")
        cls._validate_operation_identity(
            operation,
            request_payload=locked_draft.payload,
            request_mode="policy_auto",
            operation_type=operation.operation_type,
            family_id=family_id,
            draft_id=locked_draft.id,
            run_id=locked_run.id,
        )
        if is_operation_completed(operation.status):
            return cls._replay_result(db, operation=operation, draft=locked_draft)
        if operation.status != "failed" or operation.error_code != TRANSIENT_DATABASE_ERROR_CODE:
            raise AIConflictError("只有临时数据库失败可以重试原草稿")
        if locked_run.auto_operation_id not in {None, operation.id}:
            raise AIConflictError("运行已关联其他自动执行操作")
        if operation.actor_user_id != actor_user_id:
            raise AIConflictError("自动执行操作的原执行人已变化")

        policy_key = str(operation.policy_key or locked_draft.policy_key or "")
        policy_version = str(operation.policy_version or locked_draft.policy_version or "")
        authorization = resolve_effective_authorization(
            db,
            family_id=family_id,
            actor_user_id=actor_user_id,
            action_key=policy_key,
            policy_version=policy_version,
            for_update=True,
        )
        if not authorization.enabled:
            raise AIConflictError("自动执行授权已变化，不能重试原操作")
        cls._recheck_policy_target(
            db,
            draft=locked_draft,
            actor_user_id=actor_user_id,
            authorization=authorization,
        )
        if (
            authorization.source != operation.authorization_source
            or dict(authorization.snapshot) != dict(operation.authorization_snapshot_json or {})
        ):
            raise AIConflictError("自动执行授权已变化，不能重试原操作")

        request = DraftCommitRequest(
            family_id=family_id,
            actor_user_id=actor_user_id,
            conversation_id=locked_draft.conversation_id,
            run_id=locked_run.id,
            draft_id=locked_draft.id,
            draft_version=locked_draft.version,
            committed_payload=dict(operation.committed_payload_json or {}),
            execution_mode="policy_auto",
            authorization_source=operation.authorization_source,  # type: ignore[arg-type]
            authorization_snapshot=dict(operation.authorization_snapshot_json or {}),
            approval_request_id=None,
            policy_key=operation.policy_key,
            policy_version=operation.policy_version,
            policy_reason_codes=tuple(operation.policy_reason_codes or ()),
            committed_at=now,
        )
        try:
            with db.begin_nested():
                return cls._commit_inside_savepoint(
                    db,
                    request=request,
                    locked_run=locked_run,
                    locked_draft=locked_draft,
                    retry_operation_id=operation.id,
                )
        except OperationalError as exc:
            if db.get_bind().dialect.name == "sqlite" and "database is locked" in str(exc).lower():
                return cls._replay_after_sqlite_recovery_lock(
                    db,
                    family_id=family_id,
                    run_id=locked_run.id,
                    draft_id=locked_draft.id,
                    operation_key=operation_key,
                )
            if _is_retryable_database_failure(exc):
                return cls._recover_retryable_database_failure(
                    db,
                    request=request,
                    locked_run=locked_run,
                    locked_draft=locked_draft,
                    error=exc,
                )
            logger.exception(
                "AI policy draft retry terminal database failure family_id=%s draft_id=%s",
                request.family_id,
                request.draft_id,
            )
            return cls._recover_terminal_database_failure(
                db,
                request=request,
                locked_run=locked_run,
                locked_draft=locked_draft,
                error=exc,
            )

    @classmethod
    def _replay_after_sqlite_recovery_lock(
        cls,
        db: Session,
        *,
        family_id: str,
        run_id: str,
        draft_id: str,
        operation_key: str,
    ) -> DraftCommitResult:
        """Emulate the production FOR UPDATE wait on SQLite test/dev databases."""
        db.rollback()
        db.execute(text("BEGIN IMMEDIATE"))
        run = lock_run_for_transition(db, family_id=family_id, run_id=run_id)
        draft = db.scalar(
            select(AITaskDraft)
            .where(AITaskDraft.id == draft_id, AITaskDraft.family_id == family_id)
            .with_for_update()
        )
        operation = operation_for_draft_for_update(
            db,
            family_id=family_id,
            draft_id=draft_id,
            idempotency_key=operation_key,
        )
        if draft is None or operation is None or draft.source_run_id != run.id:
            raise AIConflictError("并发恢复后草稿或操作已变化")
        if is_operation_completed(operation.status):
            return cls._replay_result(db, operation=operation, draft=draft)
        raise AIConflictError("该草稿操作正在由另一请求恢复")

    @classmethod
    def _validate_locked_request(
        cls,
        db: Session,
        *,
        request: DraftCommitRequest,
        locked_run: AIAgentRun | None,
        locked_draft: AITaskDraft,
    ) -> None:
        del cls
        if not request.actor_user_id.strip():
            raise AIConflictError("草稿提交缺少有效执行人")
        if locked_draft.id != request.draft_id:
            raise AIConflictError("锁定草稿与提交请求不一致")
        if locked_draft.family_id != request.family_id:
            raise AIConflictError("草稿不属于当前家庭")
        if locked_draft.conversation_id != request.conversation_id:
            raise AIConflictError("草稿所属会话已变化")
        if locked_draft.version != request.draft_version:
            raise AIConflictError("草稿版本已变化，不能执行")
        if derive_draft_payload_hash(locked_draft.payload) != locked_draft.payload_hash:
            raise AIConflictError("草稿载荷摘要不匹配，不能执行")
        if request.run_id is None:
            if locked_run is not None or locked_draft.source_run_id is not None:
                raise AIConflictError("草稿关联的运行状态已变化")
        elif (
            locked_run is None
            or locked_run.id != request.run_id
            or locked_run.family_id != request.family_id
            or locked_draft.source_run_id != locked_run.id
        ):
            raise AIConflictError("草稿关联的运行状态已变化")
        if request.execution_mode == "manual_approval":
            if request.authorization_source != "approval_request" or not request.approval_request_id:
                raise AIConflictError("人工提交缺少真实确认依据")
            approval = db.get(AIApprovalRequest, request.approval_request_id)
            if approval is None:
                raise AIConflictError("人工确认事实与提交请求不一致")
            is_changeset_approval = approval.changeset_id is not None
            if is_changeset_approval:
                target_matches = (
                    approval.draft_id is None
                    and locked_draft.changeset_id == approval.changeset_id
                    and bool(locked_draft.selected_for_commit)
                    and request.authorization_snapshot.get("changeset_id") == approval.changeset_id
                    and request.authorization_snapshot.get("changeset_version") == approval.changeset_version
                )
            else:
                target_matches = (
                    approval.draft_id == locked_draft.id
                    and approval.draft_version == locked_draft.version
                )
            if (
                approval.family_id != request.family_id
                or approval.conversation_id != request.conversation_id
                or not target_matches
                or approval.status != "approved"
                or approval.decision != "approved"
                or approval.updated_by != request.actor_user_id
            ):
                raise AIConflictError("人工确认事实与提交请求不一致")
        else:
            if request.approval_request_id is not None or locked_draft.execution_route != "policy_auto":
                raise AIConflictError("自动提交不能关联人工确认")
            if locked_run is None or locked_run.created_by != request.actor_user_id:
                raise AIConflictError("自动提交执行人和原运行不一致")
            if not locked_run.auto_execution_attempted:
                raise AIConflictError("该运行尚未通过单次自动执行门禁")
            if derive_draft_payload_hash(request.committed_payload) != locked_draft.payload_hash:
                raise AIConflictError("自动提交载荷与锁定草稿不一致")
        if not draft_operation_registry.supports(locked_draft.draft_type):
            raise ValueError("暂不支持的草稿类型")

    @classmethod
    def _commit_inside_savepoint(
        cls,
        db: Session,
        *,
        request: DraftCommitRequest,
        locked_run: AIAgentRun | None,
        locked_draft: AITaskDraft,
        retry_operation_id: str | None,
        degrade_recoverable_conflicts: bool = False,
        persist_message_result: bool = True,
    ) -> DraftCommitResult:
        config = draft_operation_registry.approval_config_for_payload(
            locked_draft.draft_type,
            request.committed_payload,
        )
        operation_key = derive_draft_operation_idempotency_key(
            request.draft_id,
            request.draft_version,
        )
        operation, created = acquire_draft_operation(
            db,
            request=request,
            idempotency_key=operation_key,
            operation_type=config["operation_type"],
            business_entity_type=config["business_entity_type"],
        )
        cls._validate_operation_identity(
            operation,
            request_payload=request.committed_payload,
            request_mode=request.execution_mode,
            operation_type=config["operation_type"],
            family_id=request.family_id,
            draft_id=request.draft_id,
            run_id=request.run_id,
        )
        if is_operation_completed(operation.status):
            return cls._replay_result(
                db,
                operation=operation,
                draft=locked_draft,
                persist_message_result=persist_message_result,
            )
        if not created and operation.status == "failed":
            retry_allowed = retry_operation_id == operation.id
            if request.execution_mode == "manual_approval" and request.approval_request_id:
                approval = db.get(AIApprovalRequest, request.approval_request_id)
                retry_allowed = bool(
                    approval is not None
                    and approval.approval_type.endswith(".retry")
                )
            if not retry_allowed:
                return cls._failed_result(
                    db,
                    operation=operation,
                    draft=locked_draft,
                    persist_message_result=persist_message_result,
                )
            expected_code = TRANSIENT_DATABASE_ERROR_CODE if request.execution_mode == "policy_auto" else None
            claimed = claim_failed_operation_for_retry(
                db,
                operation_id=operation.id,
                expected_error_code=expected_code,
            )
            if not claimed:
                db.expire(operation)
                db.refresh(operation)
                if is_operation_completed(operation.status):
                    return cls._replay_result(
                        db,
                        operation=operation,
                        draft=locked_draft,
                        persist_message_result=persist_message_result,
                    )
                raise AIConflictError("该草稿操作正在由另一请求恢复")
        elif not created and operation.status not in {"pending"}:
            raise AIConflictError("该草稿操作正在执行")

        _apply_operation_request_audit(operation, request=request)
        operation.status = "pending"
        if locked_run is not None and request.execution_mode == "policy_auto":
            locked_run.auto_operation_id = operation.id
        return cls._execute_and_persist(
            db,
            request=request,
            operation=operation,
            draft=locked_draft,
            locked_run=locked_run,
            is_retry=retry_operation_id is not None,
            degrade_recoverable_conflicts=degrade_recoverable_conflicts,
            persist_message_result=persist_message_result,
        )

    @classmethod
    def _execute_and_persist(
        cls,
        db: Session,
        *,
        request: DraftCommitRequest,
        operation: AIOperation,
        draft: AITaskDraft,
        locked_run: AIAgentRun | None,
        is_retry: bool = False,
        degrade_recoverable_conflicts: bool = False,
        persist_message_result: bool = True,
    ) -> DraftCommitResult:
        receipt: DraftExecutionReceipt | None = None
        recipe_cook_effect = _payload_contains_recipe_cook(
            draft.draft_type,
            request.committed_payload,
        )
        revertible_until = request.committed_at + REVERT_WINDOW
        concurrency_strategy: ConcurrencyStrategy = (
            "entity_version"
            if is_retry
            else auto_execution_policy_registry.concurrency_strategy(
                policy_key=(
                    request.policy_key
                    if request.execution_mode == "policy_auto"
                    and request.policy_key == draft.policy_key
                    and request.policy_version == draft.policy_version
                    else None
                ),
                policy_version=(
                    request.policy_version
                    if request.execution_mode == "policy_auto"
                    and request.policy_key == draft.policy_key
                    and request.policy_version == draft.policy_version
                    else None
                ),
                draft_type=draft.draft_type,
                payload=request.committed_payload,
            )
        )
        try:
            with db.begin_nested():
                receipt = execute_ai_operation_draft(
                    db,
                    family_id=request.family_id,
                    user_id=request.actor_user_id,
                    draft_type=draft.draft_type,
                    payload=request.committed_payload,
                    operation_idempotency_key=operation.idempotency_key,
                    concurrency_strategy=concurrency_strategy,
                    conversation_id=request.conversation_id,
                    committed_at=request.committed_at,
                    revertible_until=revertible_until,
                    changeset_id=(
                        str(request.authorization_snapshot.get("changeset_id") or "").strip() or None
                        if isinstance(request.authorization_snapshot, dict)
                        else None
                    ),
                )
                if (draft.ai_metadata or {}).get("continuation") and receipt.revert_adapter_key:
                    receipt = replace(
                        receipt,
                        revert_adapter_key=None,
                        revert_context=None,
                    )
                if not recipe_cook_effect:
                    cls._run_post_execute(
                        db,
                        request=request,
                        operation=operation,
                        draft=draft,
                        receipt=receipt,
                        persist_message_result=persist_message_result,
                    )
                db.flush()
            if recipe_cook_effect:
                cls._run_post_execute(
                    db,
                    request=request,
                    operation=operation,
                    draft=draft,
                    receipt=receipt,
                    persist_message_result=persist_message_result,
                )
                db.flush()

            operation.status = "completed"
            operation.result_json = cls._receipt_to_json(receipt)
            operation.business_entity_ids = list(receipt.entity_ids)
            operation.error_code = None
            operation.error_message = None
            operation.failed_at = None
            operation.completed_at = utcnow()
            operation.revert_adapter_key = receipt.revert_adapter_key
            operation.revert_context_json = (
                dict(receipt.revert_context) if receipt.revert_context is not None else None
            )
            operation.revertible_until = revertible_until if receipt.revert_adapter_key else None
            # Both manual approval and policy authorization produce the same
            # canonical Draft outcome.  Approval provenance lives on the
            # Approval/Operation rows, not in a legacy ``confirmed`` spelling.
            draft.status = DRAFT_EXECUTED
            draft.payload = dict(request.committed_payload)
            draft.payload_hash = derive_draft_payload_hash(request.committed_payload)
            draft.updated_by = request.actor_user_id
            db.flush()
            return cls._persist_result(
                db,
                request=request,
                operation=operation,
                draft=draft,
                receipt=receipt,
                persist_message_result=persist_message_result,
            )
        except OperationalError:
            raise
        except DBAPIError:
            if request.execution_mode == "manual_approval" and locked_run is not None:
                if cancellation_wins(db, run=locked_run):
                    raise
            logger.exception(
                "AI draft commit database failure family_id=%s draft_id=%s operation_id=%s mode=%s",
                request.family_id,
                request.draft_id,
                operation.id,
                request.execution_mode,
            )
            return cls._persist_failed_execution(
                db,
                request=request,
                operation=operation,
                draft=draft,
                receipt=receipt,
                error_code=DATABASE_FAILURE_ERROR_CODE,
                error_message=DATABASE_FAILURE_ERROR_MESSAGE,
                persist_message_result=persist_message_result,
            )
        except SQLAlchemyError:
            if request.execution_mode == "manual_approval" and locked_run is not None:
                if cancellation_wins(db, run=locked_run):
                    raise
            logger.exception(
                "AI draft commit SQLAlchemy failure family_id=%s draft_id=%s operation_id=%s mode=%s",
                request.family_id,
                request.draft_id,
                operation.id,
                request.execution_mode,
            )
            return cls._persist_failed_execution(
                db,
                request=request,
                operation=operation,
                draft=draft,
                receipt=receipt,
                error_code=DATABASE_FAILURE_ERROR_CODE,
                error_message=DATABASE_FAILURE_ERROR_MESSAGE,
                persist_message_result=persist_message_result,
            )
        except (
            AIConflictError,
            MealLogConflictError,
            InventoryConflictError,
            RecipeConflictError,
            FoodPlanConflict,
            MealRecordIdempotencyError,
        ) as exc:
            if request.execution_mode == "manual_approval" and locked_run is not None:
                if cancellation_wins(db, run=locked_run):
                    raise
            logger.exception(
                "AI draft commit conflicted family_id=%s draft_id=%s operation_id=%s mode=%s",
                request.family_id,
                request.draft_id,
                operation.id,
                request.execution_mode,
            )
            exc_code = str(getattr(exc, "code", "") or "").strip()
            error_code = (
                exc_code
                if (isinstance(exc, AIConflictError) and exc_code)
                or exc_code in NON_DEGRADABLE_CONFLICT_CODES
                else DOMAIN_CONFLICT_ERROR_CODE
            )
            recovery_hint = (
                exc.recovery_hint
                if isinstance(exc, AIConflictError)
                else (
                    NON_DEGRADABLE_CONFLICT_RECOVERY_HINT
                    if error_code in NON_DEGRADABLE_CONFLICT_CODES
                    else None
                )
            )
            if (
                degrade_recoverable_conflicts
                and request.execution_mode == "policy_auto"
                and not is_retry
                and error_code not in NON_DEGRADABLE_CONFLICT_CODES
            ):
                raise PolicyCommitDegradedError(
                    error_code=error_code,
                    safe_error_message=DOMAIN_CONFLICT_ERROR_MESSAGE,
                    degrade_reason_code="policy_commit_conflict_degraded",
                    recovery_hint=recovery_hint,
                ) from exc
            return cls._persist_failed_execution(
                db,
                request=request,
                operation=operation,
                draft=draft,
                receipt=receipt,
                error_code=error_code,
                error_message=DOMAIN_CONFLICT_ERROR_MESSAGE,
                recovery_hint=recovery_hint,
                persist_message_result=persist_message_result,
            )
        except ValueError as exc:
            if request.execution_mode == "manual_approval" and locked_run is not None:
                if cancellation_wins(db, run=locked_run):
                    raise
            logger.exception(
                "AI draft commit validation failed family_id=%s draft_id=%s operation_id=%s mode=%s",
                request.family_id,
                request.draft_id,
                operation.id,
                request.execution_mode,
            )
            exc_code = str(getattr(exc, "code", "") or "").strip()
            if exc_code in NON_DEGRADABLE_CONFLICT_CODES:
                return cls._persist_failed_execution(
                    db,
                    request=request,
                    operation=operation,
                    draft=draft,
                    receipt=receipt,
                    error_code=exc_code,
                    error_message=DOMAIN_CONFLICT_ERROR_MESSAGE,
                    recovery_hint=NON_DEGRADABLE_CONFLICT_RECOVERY_HINT,
                    persist_message_result=persist_message_result,
                )
            safe_message, safe_field_errors = extract_safe_validation_error(exc)
            if (
                degrade_recoverable_conflicts
                and request.execution_mode == "policy_auto"
                and not is_retry
            ):
                raise PolicyCommitDegradedError(
                    error_code=DOMAIN_VALIDATION_ERROR_CODE,
                    safe_error_message=safe_message,
                    degrade_reason_code="policy_commit_validation_degraded",
                ) from exc
            return cls._persist_failed_execution(
                db,
                request=request,
                operation=operation,
                draft=draft,
                receipt=receipt,
                error_code=DOMAIN_VALIDATION_ERROR_CODE,
                error_message=safe_message,
                field_errors=safe_field_errors,
                persist_message_result=persist_message_result,
            )
        except Exception:
            if request.execution_mode == "manual_approval" and locked_run is not None:
                if cancellation_wins(db, run=locked_run):
                    raise
            logger.exception(
                "AI draft commit failed family_id=%s draft_id=%s operation_id=%s mode=%s",
                request.family_id,
                request.draft_id,
                operation.id,
                request.execution_mode,
            )
            return cls._persist_failed_execution(
                db,
                request=request,
                operation=operation,
                draft=draft,
                receipt=receipt,
                error_code=DOMAIN_FAILURE_ERROR_CODE,
                error_message=DOMAIN_FAILURE_ERROR_MESSAGE,
                persist_message_result=persist_message_result,
            )

    @classmethod
    def _persist_failed_execution(
        cls,
        db: Session,
        *,
        request: DraftCommitRequest,
        operation: AIOperation,
        draft: AITaskDraft,
        receipt: DraftExecutionReceipt | None,
        error_code: str,
        error_message: str,
        recovery_hint: str | None = None,
        field_errors: list[dict[str, str]] | None = None,
        persist_message_result: bool = True,
    ) -> DraftCommitResult:
        can_retry_manual = (
            request.execution_mode == "manual_approval"
            and can_offer_manual_commit_retry(
                db,
                family_id=request.family_id,
                draft_id=draft.id,
                draft_version=draft.version,
                error_code=error_code,
            )
        )
        failure_summary = build_failure_summary(
            db,
            family_id=request.family_id,
            draft_type=draft.draft_type,
            payload=dict(request.committed_payload),
            error_message=error_message,
            error_code=error_code,
            recovery_hint=recovery_hint,
            field_errors=field_errors,
        )
        failure_payload: dict[str, Any] = {
            "can_retry_original": bool(can_retry_manual),
            "failure_summary": failure_summary,
        }
        if recovery_hint is not None:
            failure_payload["recovery_hint"] = recovery_hint
        if field_errors:
            failure_payload["field_errors"] = list(field_errors)
        operation.status = "failed"
        operation.result_json = {"failure": failure_payload}
        operation.business_entity_ids = []
        operation.error_code = error_code
        operation.error_message = error_message
        operation.failed_at = utcnow()
        operation.completed_at = None
        operation.revert_adapter_key = None
        operation.revert_context_json = None
        operation.revertible_until = None
        draft.status = DRAFT_PENDING_RETRY if can_retry_manual else DRAFT_EXECUTION_FAILED
        draft.payload = dict(request.committed_payload)
        draft.payload_hash = derive_draft_payload_hash(request.committed_payload)
        draft.updated_by = request.actor_user_id
        db.flush()
        return cls._persist_result(
            db,
            request=request,
            operation=operation,
            draft=draft,
            receipt=receipt or _empty_receipt(),
            persist_message_result=persist_message_result,
        )

    @classmethod
    def _run_post_execute(
        cls,
        db: Session,
        *,
        request: DraftCommitRequest,
        operation: AIOperation,
        draft: AITaskDraft,
        receipt: DraftExecutionReceipt,
        persist_message_result: bool = True,
    ) -> None:
        del cls
        draft_operation_registry.after_success(
            DraftPostExecuteContext(
                db=db,
                draft_type=draft.draft_type,
                family_id=request.family_id,
                user_id=request.actor_user_id,
                message_id=draft.message_id,
                business_entity=receipt.business_entity,
                persist_message_result=persist_message_result,
            )
        )
        highlight = classify_approval_highlight(
            draft_operation_registry,
            draft_type=draft.draft_type,
            submitted_payload=request.committed_payload,
            business_entity=receipt.business_entity,
        )
        if highlight is not None:
            log_activity(
                db,
                family_id=request.family_id,
                actor_id=request.actor_user_id,
                action=ActivityAction.UPDATE,
                entity_type="AIOperation",
                entity_id=operation.id,
                summary="AI 草稿业务操作执行成功",
                highlight=highlight,
            )

    @classmethod
    def _recover_retryable_database_failure(
        cls,
        db: Session,
        *,
        request: DraftCommitRequest,
        locked_run: AIAgentRun | None,
        locked_draft: AITaskDraft,
        error: OperationalError,
    ) -> DraftCommitResult:
        return recover_retryable_database_failure(
            db,
            request=request,
            locked_run=locked_run,
            locked_draft=locked_draft,
            error=error,
            validate_operation_identity=cls._validate_operation_identity,
            persist_blocked_fn=persist_run_auto_execution_blocked_after_rollback,
        )

    @classmethod
    def _recover_terminal_database_failure(
        cls,
        db: Session,
        *,
        request: DraftCommitRequest,
        locked_run: AIAgentRun | None,
        locked_draft: AITaskDraft,
        error: OperationalError | None = None,
    ) -> DraftCommitResult:
        return recover_terminal_database_failure(
            db,
            request=request,
            locked_run=locked_run,
            locked_draft=locked_draft,
            error=error,
            validate_operation_identity=cls._validate_operation_identity,
            persist_failed_execution=cls._persist_failed_execution,
            persist_blocked_fn=persist_run_auto_execution_blocked_after_rollback,
        )

    @classmethod
    def _relock_after_full_rollback(
        cls,
        db: Session,
        *,
        request: DraftCommitRequest,
    ) -> tuple[AIAgentRun | None, AITaskDraft]:
        del cls
        return relock_after_full_rollback(db, request=request)

    @classmethod
    def _validate_operation_identity(
        cls,
        operation: AIOperation,
        *,
        request_payload: dict[str, Any],
        request_mode: str,
        operation_type: str,
        family_id: str,
        draft_id: str,
        run_id: str | None,
    ) -> None:
        del cls
        if operation.family_id != family_id or operation.draft_id != draft_id:
            raise AIConflictError("幂等操作不属于当前草稿")
        if operation.run_id != run_id:
            raise AIConflictError("幂等操作关联的运行已变化")
        if operation.operation_type != operation_type or operation.execution_mode != request_mode:
            raise AIConflictError("同一草稿版本不能切换执行语义")
        committed_payload = operation.committed_payload_json
        if not isinstance(committed_payload, dict):
            raise AIConflictError("幂等操作缺少已提交载荷")
        if derive_draft_payload_hash(committed_payload) != derive_draft_payload_hash(request_payload):
            raise AIConflictError("同一草稿版本不能提交不同载荷")

    @classmethod
    def _recheck_policy_target(
        cls,
        db: Session,
        *,
        draft: AITaskDraft,
        actor_user_id: str,
        authorization: Any,
    ) -> None:
        policy = auto_execution_policy_registry.resolve_policy(
            draft_type=draft.draft_type,
            payload=draft.payload,
        )
        if policy is None or policy.key != draft.policy_key or policy.version != draft.policy_version:
            raise AIConflictError("自动执行策略已变化，不能重试原操作")
        if not cls._retry_target_versions_match(db, draft):
            raise AIConflictError("自动执行目标或版本已变化，不能重试原操作")
        evidence_record = draft.intent_evidence_json if isinstance(draft.intent_evidence_json, dict) else {}
        evidence = IntentEvidenceValidation(
            clarity=draft.intent_clarity or "inferred",  # type: ignore[arg-type]
            normalized_evidence=dict(evidence_record.get("normalized_evidence") or {}),
            verified_fields=frozenset(evidence_record.get("verified_fields") or ()),
            verified_values=dict(evidence_record.get("verified_values") or {}),
            reason_codes=tuple(evidence_record.get("reason_codes") or ()),
        )
        evaluation = policy.evaluate(
            AutoExecutionPolicyContext(
                db=db,
                family_id=draft.family_id,
                actor_user_id=actor_user_id,
                draft_type=draft.draft_type,
                payload=draft.payload,
                evidence=evidence,
                authorization=authorization,
                auto_execution_attempted=False,
                has_continuation=bool((draft.ai_metadata or {}).get("continuation")),
                registered_revert_adapters=frozenset({policy.revert_adapter_key}),
            )
        )
        if not evaluation.allowed or evaluation.all_targets_satisfied:
            raise AIConflictError("自动执行目标或版本已变化，不能重试原操作")

    @staticmethod
    def _retry_target_versions_match(db: Session, draft: AITaskDraft) -> bool:
        """Keep retry OCC strict even when an initial low-risk write is a patch."""
        from app.models.domain import Food, FoodPlanItem, Ingredient, MealLog, Recipe, ShoppingListItem

        payload = draft.payload if isinstance(draft.payload, dict) else {}
        model_by_type = {
            "food_profile": Food,
            "ingredient_profile": Ingredient,
            "recipe": Recipe,
            "meal_log": MealLog,
            "meal_plan": FoodPlanItem,
            "shopping_list": ShoppingListItem,
        }
        model = model_by_type.get(draft.draft_type)
        if model is None:
            return True

        def extract_expected_version(mapping: dict[str, Any]) -> Any:
            try:
                return extract_supplied_row_version(
                    mapping, "expectedRowVersion", "expected_row_version"
                )
            except ValueError:
                return None

        def target_matches(target_id: Any, expected: Any) -> bool:
            if (
                not target_id
                or isinstance(expected, bool)
                or not isinstance(expected, int)
                or expected < 1
            ):
                return False
            target = db.scalar(
                select(model)
                .where(model.family_id == draft.family_id, model.id == str(target_id))
                .execution_options(populate_existing=True)
            )
            current_version = getattr(target, "row_version", None) if target is not None else None
            return current_version is not None and int(current_version) == expected

        target_id = payload.get("targetId") or payload.get("target_id")
        if target_id:
            return target_matches(target_id, extract_expected_version(payload))

        operations = payload.get("operations")
        if not isinstance(operations, list):
            return True
        for operation in operations:
            if not isinstance(operation, dict):
                return False
            # Inserts have no pre-existing target and therefore no OCC
            # baseline to re-check; existing-row mutations do.
            if str(operation.get("action") or "") == "create":
                continue
            operation_target_id = operation.get("targetId") or operation.get("target_id")
            expected = extract_expected_version(operation)
            if not target_matches(operation_target_id, expected):
                return False
        return True

    @classmethod
    def _receipt_to_json(cls, receipt: DraftExecutionReceipt) -> dict[str, Any]:
        del cls
        return receipt_to_json(receipt)

    @classmethod
    def _receipt_from_operation(cls, operation: AIOperation) -> DraftExecutionReceipt:
        del cls
        return receipt_from_operation(operation)

    @classmethod
    def _replay_result(
        cls,
        db: Session,
        *,
        operation: AIOperation,
        draft: AITaskDraft,
        persist_message_result: bool = True,
    ) -> DraftCommitResult:
        del cls
        return replay_commit_result(
            db,
            operation=operation,
            draft=draft,
            persist_message_result=persist_message_result,
        )

    @classmethod
    def _failed_result(
        cls,
        db: Session,
        *,
        operation: AIOperation,
        draft: AITaskDraft,
        persist_message_result: bool = True,
    ) -> DraftCommitResult:
        del cls
        return failed_commit_result(
            db,
            operation=operation,
            draft=draft,
            persist_message_result=persist_message_result,
        )

    @classmethod
    def _persist_result(
        cls,
        db: Session,
        *,
        request: DraftCommitRequest,
        operation: AIOperation,
        draft: AITaskDraft,
        receipt: DraftExecutionReceipt,
        persist_message_result: bool = True,
    ) -> DraftCommitResult:
        del cls
        return persist_commit_result(
            db,
            request=request,
            operation=operation,
            draft=draft,
            receipt=receipt,
            persist_message_result=persist_message_result,
        )

    @classmethod
    def _safe_failure_message(cls, error_code: str | None) -> str:
        del cls
        return safe_failure_message(error_code)
