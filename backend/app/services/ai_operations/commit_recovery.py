"""Database failure classification, rollback relocking, and recovery for Draft commits.

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.utils import utcnow
from app.models.domain import AIAgentRun, AIApprovalRequest, AIOperation, AITaskDraft
from app.repos.ai_operations import acquire_draft_operation
from app.repos.meal_log_record_operations import (
    IDEMPOTENCY_KEY_REUSED_CODE,
    RECORD_OPERATION_REVERTED_CODE,
)
from app.services.ai_auto_execution.policy_types import DraftCommitRequest, DraftCommitResult
from app.services.ai_contracts.errors import (
    AIConflictError,
    AutoExecutionBlockRequired,
    DOMAIN_VALIDATION_ERROR_CODE,
    extract_safe_validation_error,
    is_safe_validation_display_message,
    sanitize_safe_validation_message,
)
from app.services.ai_contracts.occ import is_database_lock_conflict
from app.services.ai_contracts.status import DRAFT_EXECUTION_FAILED, DRAFT_PENDING_RETRY, is_operation_completed
from app.services.ai_operations.commit_projection import (
    apply_operation_request_audit,
    derive_draft_operation_idempotency_key,
    derive_draft_payload_hash,
    empty_receipt,
    persist_commit_result,
    replay_commit_result,
)
from app.services.ai_operations.registry import draft_operation_registry
from app.services.ai_operations.run_blocking import (
    auto_execution_blocked_record,
    persist_run_auto_execution_blocked_after_rollback,
)
from app.services.ai_operations.run_cancellation import lock_run_for_transition

logger = logging.getLogger(__name__)

TRANSIENT_DATABASE_ERROR_CODE = "draft_commit_transient_database_error"
DOMAIN_CONFLICT_ERROR_CODE = "draft_commit_domain_conflict"
DOMAIN_FAILURE_ERROR_CODE = "draft_commit_domain_failed"
DATABASE_FAILURE_ERROR_CODE = "draft_commit_database_error"
DATABASE_FAILURE_ERROR_MESSAGE = "数据库写入失败，请稍后重试"
DOMAIN_CONFLICT_ERROR_MESSAGE = "目标状态已变化，请刷新后重新生成草稿"
DOMAIN_FAILURE_ERROR_MESSAGE = "操作未能完成，请稍后重新生成草稿"
MAX_MANUAL_COMMIT_RETRIES = 2
RETRYABLE_COMMIT_ERROR_CODES = frozenset(
    {
        TRANSIENT_DATABASE_ERROR_CODE,
        DATABASE_FAILURE_ERROR_CODE,
        DOMAIN_FAILURE_ERROR_CODE,
    }
)
NON_DEGRADABLE_CONFLICT_CODES = frozenset(
    {
        IDEMPOTENCY_KEY_REUSED_CODE,
        RECORD_OPERATION_REVERTED_CODE,
    }
)
NON_RETRYABLE_COMMIT_ERROR_CODES = frozenset(
    {
        DOMAIN_VALIDATION_ERROR_CODE,
        DOMAIN_CONFLICT_ERROR_CODE,
        *NON_DEGRADABLE_CONFLICT_CODES,
    }
)
NON_DEGRADABLE_CONFLICT_RECOVERY_HINT = "请重新生成新的草稿后再提交"
TRANSIENT_DATABASE_ERROR_MESSAGE = "数据库暂时不可用，请重试原草稿"
DATABASE_CONNECTION_FAILURE_CODES = {2006, 2013, 2055}
DATABASE_CONNECTION_FAILURE_MARKERS = (
    "server has gone away",
    "lost connection",
    "connection reset",
    "connection refused",
    "connection is closed",
)
OUTER_TRANSACTION_ABORT_CODES = {1305}
OUTER_TRANSACTION_ABORT_MARKERS = ("savepoint",)


def _matches_error_codes_or_markers(
    value: object,
    *,
    codes: set[int],
    markers: tuple[str, ...],
) -> bool:
    if type(value) is int:
        return value in codes
    if isinstance(value, str):
        normalized = value.lower()
        return any(marker in normalized for marker in markers)
    if isinstance(value, BaseException):
        return any(_matches_error_codes_or_markers(arg, codes=codes, markers=markers) for arg in value.args)
    if isinstance(value, tuple | list):
        return any(_matches_error_codes_or_markers(item, codes=codes, markers=markers) for item in value)
    return False


def _database_error_may_have_aborted_outer_transaction(error: OperationalError | None) -> bool:
    """Return True when an OperationalError chain indicates MySQL/InnoDB may have
    rolled back the outer transaction (for example 1213 deadlock, 1305 missing
    savepoint, or connection invalidation) even if SQLAlchemy's root
    SessionTransaction still reports `is_active == True`.
    """
    if error is None:
        return False
    if bool(getattr(error, "connection_invalidated", False)):
        return True
    seen: set[int] = set()
    stack: list[BaseException] = [error]
    while stack:
        current = stack.pop()
        marker = id(current)
        if marker in seen:
            continue
        seen.add(marker)
        orig = getattr(current, "orig", None)
        for candidate in (current, orig):
            if candidate is not None and _matches_error_codes_or_markers(
                candidate,
                codes=OUTER_TRANSACTION_ABORT_CODES,
                markers=OUTER_TRANSACTION_ABORT_MARKERS,
            ):
                return True
        for linked in (orig, current.__cause__, current.__context__):
            if isinstance(linked, BaseException) and id(linked) not in seen:
                stack.append(linked)
    return False


def _is_retryable_database_failure(error: OperationalError) -> bool:
    if is_database_lock_conflict(error) or bool(getattr(error, "connection_invalidated", False)):
        return True

    return any(
        _matches_error_codes_or_markers(
            candidate,
            codes=DATABASE_CONNECTION_FAILURE_CODES,
            markers=DATABASE_CONNECTION_FAILURE_MARKERS,
        )
        for candidate in (error, getattr(error, "orig", None))
    )


class PolicyCommitDegradedError(Exception):
    """Signals a recoverable conflict or validation failure during initial policy_auto commit.

    Propagating out of `commit_locked`'s savepoint rolls back both business writes
    and the pending `AIOperation` row so `route_draft` can degrade the draft into
    an editable `AIApprovalRequest` without leaving a failed operation blocking
    subsequent manual approval.
    """

    def __init__(
        self,
        *,
        error_code: str,
        safe_error_message: str,
        degrade_reason_code: str,
        recovery_hint: str | None = None,
    ) -> None:
        self.error_code = error_code
        self.safe_error_message = safe_error_message
        self.degrade_reason_code = degrade_reason_code
        self.recovery_hint = recovery_hint
        super().__init__(safe_error_message)


def is_retryable_commit_error_code(error_code: str | None) -> bool:
    return str(error_code or "").strip() in RETRYABLE_COMMIT_ERROR_CODES


def count_manual_retry_approvals(
    db: Session,
    *,
    family_id: str,
    draft_id: str,
    draft_version: int,
) -> int:
    count = db.scalar(
        select(func.count())
        .select_from(AIApprovalRequest)
        .where(
            AIApprovalRequest.family_id == family_id,
            AIApprovalRequest.draft_id == draft_id,
            AIApprovalRequest.draft_version == draft_version,
            AIApprovalRequest.approval_type.like("%.retry"),
        )
    )
    return int(count or 0)


def can_offer_manual_commit_retry(
    db: Session,
    *,
    family_id: str,
    draft_id: str,
    draft_version: int,
    error_code: str | None,
) -> bool:
    if not is_retryable_commit_error_code(error_code):
        return False
    return (
        count_manual_retry_approvals(
            db,
            family_id=family_id,
            draft_id=draft_id,
            draft_version=draft_version,
        )
        < MAX_MANUAL_COMMIT_RETRIES
    )


def safe_failure_message(error_code: str | None) -> str:
    if error_code in {DATABASE_FAILURE_ERROR_CODE, TRANSIENT_DATABASE_ERROR_CODE}:
        return (
            TRANSIENT_DATABASE_ERROR_MESSAGE
            if error_code == TRANSIENT_DATABASE_ERROR_CODE
            else DATABASE_FAILURE_ERROR_MESSAGE
        )
    if error_code == DOMAIN_CONFLICT_ERROR_CODE:
        return DOMAIN_CONFLICT_ERROR_MESSAGE
    return DOMAIN_FAILURE_ERROR_MESSAGE


def relock_after_full_rollback(
    db: Session,
    *,
    request: DraftCommitRequest,
) -> tuple[AIAgentRun | None, AITaskDraft]:
    run = (
        lock_run_for_transition(db, family_id=request.family_id, run_id=request.run_id)
        if request.run_id
        else None
    )
    if request.approval_request_id:
        approval = db.scalar(
            select(AIApprovalRequest)
            .where(
                AIApprovalRequest.id == request.approval_request_id,
                AIApprovalRequest.family_id == request.family_id,
            )
            .with_for_update()
        )
        if approval is None:
            raise AIConflictError("确认请求已不存在")
        if (
            approval.conversation_id != request.conversation_id
            or approval.draft_id != request.draft_id
            or approval.draft_version != request.draft_version
        ):
            raise AIConflictError("确认请求与草稿已变化")
        if approval.status != "pending":
            raise AIConflictError("确认请求已处理，不能覆盖既有决定")
    draft = db.scalar(
        select(AITaskDraft)
        .where(
            AITaskDraft.id == request.draft_id,
            AITaskDraft.family_id == request.family_id,
        )
        .with_for_update()
    )
    if draft is None or draft.version != request.draft_version:
        raise AIConflictError("草稿版本已变化，不能恢复失败状态")
    return run, draft


def recover_retryable_database_failure(
    db: Session,
    *,
    request: DraftCommitRequest,
    locked_run: AIAgentRun | None,
    locked_draft: AITaskDraft,
    error: OperationalError,
    validate_operation_identity: Callable[..., None],
    persist_blocked_fn: Callable[..., bool] = persist_run_auto_execution_blocked_after_rollback,
) -> DraftCommitResult:
    transaction = db.get_transaction()
    needs_full_rollback = (
        (transaction is not None and not transaction.is_active)
        or _database_error_may_have_aborted_outer_transaction(error)
    )
    if needs_full_rollback:
        db.rollback()
        try:
            locked_run, locked_draft = relock_after_full_rollback(db, request=request)
        except AIConflictError:
            if request.execution_mode != "policy_auto":
                raise
            # For `policy_auto`, `_create_draft()` may have been rolled back
            # along with the outer transaction on MySQL 1213/1305. Persist
            # the durable run-level auto-execution block on an independent
            # fence so the run cannot silently retry auto-execution.
            blocker_persisted = persist_blocked_fn(
                db,
                family_id=request.family_id,
                run_id=request.run_id,
                terminalize=False,
            )
            blocked = auto_execution_blocked_record()
            if not blocker_persisted:
                raise AutoExecutionBlockRequired(
                    error_code=blocked["errorCode"],
                    message=blocked["message"],
                    recovery_hint=blocked["recoveryHint"],
                ) from None
            raise AIConflictError("数据库并发冲突导致自动执行事务回滚，请刷新后重试") from None
        if locked_run is not None and request.execution_mode == "policy_auto":
            locked_run.auto_execution_attempted = True
    config = draft_operation_registry.approval_config_for_payload(
        locked_draft.draft_type,
        request.committed_payload,
    )
    operation_key = derive_draft_operation_idempotency_key(
        request.draft_id,
        request.draft_version,
    )
    with db.begin_nested():
        operation, _created = acquire_draft_operation(
            db,
            request=request,
            idempotency_key=operation_key,
            operation_type=config["operation_type"],
            business_entity_type=config["business_entity_type"],
        )
        validate_operation_identity(
            operation,
            request_payload=request.committed_payload,
            request_mode=request.execution_mode,
            operation_type=config["operation_type"],
            family_id=request.family_id,
            draft_id=request.draft_id,
            run_id=request.run_id,
        )
        if is_operation_completed(operation.status):
            return replay_commit_result(db, operation=operation, draft=locked_draft)
        apply_operation_request_audit(operation, request=request)
        operation.status = "failed"
        operation.error_code = TRANSIENT_DATABASE_ERROR_CODE
        logger.warning(
            "AI draft commit will require retry family_id=%s draft_id=%s mode=%s",
            request.family_id,
            request.draft_id,
            request.execution_mode,
            exc_info=error,
        )
        operation.error_message = TRANSIENT_DATABASE_ERROR_MESSAGE
        operation.failed_at = utcnow()
        operation.completed_at = None
        can_retry = (
            can_offer_manual_commit_retry(
                db,
                family_id=request.family_id,
                draft_id=locked_draft.id,
                draft_version=locked_draft.version,
                error_code=TRANSIENT_DATABASE_ERROR_CODE,
            )
            if request.execution_mode == "manual_approval"
            else True
        )
        operation.result_json = {"failure": {"can_retry_original": can_retry}}
        operation.business_entity_ids = []
        locked_draft.status = DRAFT_PENDING_RETRY if can_retry else DRAFT_EXECUTION_FAILED
        locked_draft.payload = dict(request.committed_payload)
        locked_draft.payload_hash = derive_draft_payload_hash(request.committed_payload)
        locked_draft.updated_by = request.actor_user_id
        if locked_run is not None and request.execution_mode == "policy_auto":
            locked_run.auto_operation_id = operation.id
        db.flush()
        return persist_commit_result(
            db,
            request=request,
            operation=operation,
            draft=locked_draft,
            receipt=empty_receipt(),
        )


def recover_terminal_database_failure(
    db: Session,
    *,
    request: DraftCommitRequest,
    locked_run: AIAgentRun | None,
    locked_draft: AITaskDraft,
    validate_operation_identity: Callable[..., None],
    persist_failed_execution: Callable[..., DraftCommitResult],
    error: OperationalError | None = None,
    persist_blocked_fn: Callable[..., bool] = persist_run_auto_execution_blocked_after_rollback,
) -> DraftCommitResult:
    try:
        transaction = db.get_transaction()
        if (
            (transaction is not None and not transaction.is_active)
            or _database_error_may_have_aborted_outer_transaction(error)
        ):
            db.rollback()
            locked_run, locked_draft = relock_after_full_rollback(db, request=request)
            if locked_run is not None and request.execution_mode == "policy_auto":
                locked_run.auto_execution_attempted = True
        config = draft_operation_registry.approval_config_for_payload(
            locked_draft.draft_type,
            request.committed_payload,
        )
        operation_key = derive_draft_operation_idempotency_key(
            request.draft_id,
            request.draft_version,
        )
        with db.begin_nested():
            operation, _created = acquire_draft_operation(
                db,
                request=request,
                idempotency_key=operation_key,
                operation_type=config["operation_type"],
                business_entity_type=config["business_entity_type"],
            )
            validate_operation_identity(
                operation,
                request_payload=request.committed_payload,
                request_mode=request.execution_mode,
                operation_type=config["operation_type"],
                family_id=request.family_id,
                draft_id=request.draft_id,
                run_id=request.run_id,
            )
            if is_operation_completed(operation.status):
                return replay_commit_result(db, operation=operation, draft=locked_draft)
            apply_operation_request_audit(operation, request=request)
            if locked_run is not None:
                locked_run.auto_operation_id = operation.id
            return persist_failed_execution(
                db,
                request=request,
                operation=operation,
                draft=locked_draft,
                receipt=None,
                error_code=DATABASE_FAILURE_ERROR_CODE,
                error_message=DATABASE_FAILURE_ERROR_MESSAGE,
            )
    except Exception:
        logger.exception(
            "AI policy draft terminal database failure could not be persisted family_id=%s draft_id=%s",
            request.family_id,
            request.draft_id,
        )
        blocker_persisted = persist_blocked_fn(
            db,
            family_id=request.family_id,
            run_id=request.run_id,
            terminalize=False,
        )
        blocked = auto_execution_blocked_record()
        if not blocker_persisted:
            raise AutoExecutionBlockRequired(
                error_code=blocked["errorCode"],
                message=blocked["message"],
                recovery_hint=blocked["recoveryHint"],
            ) from None
        # The independent fence has already persisted the structured
        # block. Preserve the historical conflict signal for direct
        # callers; the runtime failure persister recognizes the durable
        # block and performs the read-only model explanation phase.
        raise AIConflictError("数据库写入失败，自动执行结果无法安全保存") from None
