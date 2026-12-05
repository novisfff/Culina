from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.ai_contracts.errors import AIConflictError, AIExecutionCancelled
from app.core.utils import create_id, utcnow
from app.models.domain import AIAgentRun, AIApprovalRequest, AIMessage, AIOperation, AITaskDraft
from app.services.ai_auto_execution.intent_evidence import intent_evidence_validation_record
from app.services.ai_auto_execution.policy_registry import (
    AutoExecutionPolicyRegistry,
    auto_execution_policy_registry,
)
from app.services.ai_auto_execution.policy_types import (
    AIOperationResultProjection,
    AutoExecutionPolicyContext,
    DraftCommitRequest,
    DraftRouteStatus,
    DraftRouteOutcome,
    EffectiveAuthorization,
    TrustedResolutionSource,
)
from app.services.ai_auto_execution.settings import resolve_effective_authorization
from app.services.ai_operations.commit_coordinator import (
    DraftCommitCoordinator,
    PolicyCommitDegradedError,
    derive_draft_payload_hash,
)
from app.services.ai_operations.drafts import draft_preview_summary
from app.services.ai_operations.messages import persist_message_artifacts
from app.services.ai_operations.recovery import build_failure_summary
from app.services.ai_operations.result_projection import (
    build_operation_result_card,
    operation_result_artifacts,
    project_ai_operation_result,
    upsert_message_operation_result,
)
from app.services.ai_operations.status import (
    DRAFT_NO_CHANGE,
    DRAFT_PENDING_CONFIRMATION,
    is_draft_terminal,
    is_operation_completed,
)
from app.services.ai_operations.registry import draft_operation_registry
from app.services.ai_operations.run_cancellation import (
    cancellation_wins,
    finalize_run_cancellation,
    lock_run_for_transition,
)


AuthorizationResolver = Callable[..., EffectiveAuthorization]


@dataclass(frozen=True, slots=True)
class DraftRouteRequest:
    family_id: str
    actor_user_id: str
    conversation_id: str
    message_id: str
    run_id: str
    draft_type: str
    payload: dict[str, Any]
    intent_evidence_input: dict[str, Any] | None
    schema_version: str
    tool_name: str
    skill_approval_policy: str
    current_message: str
    trusted_resolution_sources: dict[str, TrustedResolutionSource]
    continuation: dict[str, Any]
    source_tool_call_id: str | None = None


def route_draft(
    db: Session,
    request: DraftRouteRequest,
    *,
    policy_registry: AutoExecutionPolicyRegistry = auto_execution_policy_registry,
    authorization_resolver: AuthorizationResolver = resolve_effective_authorization,
    registered_revert_adapters: frozenset[str] = frozenset(),
    coordinator: type[DraftCommitCoordinator] = DraftCommitCoordinator,
) -> DraftRouteOutcome:
    """Persist and route one normalized draft under the run's single-attempt gate."""
    _validate_request_shape(request)
    run = lock_run_for_transition(
        db,
        family_id=request.family_id,
        run_id=request.run_id,
    )
    _validate_run_owner(run, request=request)
    _validate_message(db, request=request)
    _raise_if_cancelled(db, run=run)

    draft, idempotency_key = _resolve_existing_draft_and_key(db, request=request)
    if draft is not None:
        replay = _replay_existing_route(db, draft=draft, coordinator=coordinator)
        if replay is not None:
            return replay

    policy = policy_registry.resolve_policy(
        draft_type=request.draft_type,
        payload=request.payload,
    )
    policy_key = policy.key if policy is not None else ""
    policy_version = policy.version if policy is not None else ""
    if request.skill_approval_policy == "draft_then_policy" and policy is not None:
        final_authorization = authorization_resolver(
            db,
            family_id=request.family_id,
            actor_user_id=request.actor_user_id,
            action_key=policy_key,
            policy_version=policy_version,
            for_update=True,
        )
    else:
        final_authorization = _disabled_authorization(
            policy_version=policy_version,
            reason_code=(
                "skill_requires_confirmation"
                if request.skill_approval_policy != "draft_then_policy"
                else "action_not_allowed"
            ),
        )
    final_evidence, final_decision = policy_registry.evaluate_draft(
        db=db,
        family_id=request.family_id,
        actor_user_id=request.actor_user_id,
        draft_type=request.draft_type,
        payload=request.payload,
        evidence_input=request.intent_evidence_input,
        current_message=request.current_message,
        trusted_resolution_sources=request.trusted_resolution_sources,
        authorization=final_authorization,
        auto_execution_attempted=bool(run.auto_execution_attempted),
        has_continuation=bool(request.continuation),
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=registered_revert_adapters,
    )
    if request.skill_approval_policy != "draft_then_policy" and "skill_requires_confirmation" not in final_decision.reason_codes:
        final_decision = _manual_decision_with_reason(final_decision, "skill_requires_confirmation")

    evidence_record = intent_evidence_validation_record(final_evidence)
    if draft is None:
        draft = _create_draft(
            db,
            request=request,
            evidence_record=evidence_record,
            idempotency_key=idempotency_key,
        )
    else:
        draft.intent_clarity = str(evidence_record.get("clarity") or "inferred")
        draft.intent_evidence_json = dict(evidence_record)
        draft.updated_by = request.actor_user_id

    if (
        request.skill_approval_policy != "draft_then_policy"
        or final_decision.route == "manual_confirmation"
        or final_authorization.source is None
    ):
        return _route_manual(db, request=request, draft=draft, decision=final_decision)

    if final_decision.route == "no_change":
        final_evidence, final_decision = _recheck_no_change_under_target_lock(
            db,
            request=request,
            policy_registry=policy_registry,
            authorization=final_authorization,
            decision=final_decision,
            evidence=final_evidence,
            registered_revert_adapters=registered_revert_adapters,
        )
        draft.intent_clarity = final_evidence.clarity
        draft.intent_evidence_json = intent_evidence_validation_record(final_evidence)
        if final_decision.route != "no_change":
            return _route_manual(db, request=request, draft=draft, decision=final_decision)

    run.auto_execution_attempted = True
    draft.policy_key = final_decision.policy_key
    draft.policy_version = final_decision.policy_version
    draft.policy_reason_codes = list(final_decision.reason_codes)
    draft.policy_evaluated_at = utcnow()
    draft.updated_by = request.actor_user_id
    if final_decision.route == "no_change":
        draft.execution_route = "policy_no_change"
        draft.status = DRAFT_NO_CHANGE
        db.flush()
        projection, result_part, artifact = _persist_no_change_result(
            db,
            request=request,
            draft=draft,
        )
        outcome = DraftRouteOutcome(
            status="no_change",
            draft_id=draft.id,
            approval_id=None,
            operation_id=None,
            published_part_ids=((str(result_part.get("id")),) if result_part.get("id") else ()),
            projection=projection,
        )
        _store_route_outcome(draft, outcome)
        persist_message_artifacts(db, message_id=draft.message_id, artifacts=[artifact])
        db.flush()
        return outcome

    draft.execution_route = "policy_auto"
    # Keep the persisted state canonical even while the coordinator is about
    # to perform the policy-authorized write.  A failure or concurrent gate
    # change can then be represented by the canonical terminal/retry status.
    draft.status = DRAFT_PENDING_CONFIRMATION
    db.flush()
    try:
        commit = coordinator.commit_locked(
            db,
            request=DraftCommitRequest(
                family_id=request.family_id,
                actor_user_id=request.actor_user_id,
                conversation_id=request.conversation_id,
                run_id=request.run_id,
                draft_id=draft.id,
                draft_version=draft.version,
                committed_payload=dict(request.payload),
                execution_mode="policy_auto",
                authorization_source=final_authorization.source,
                authorization_snapshot=dict(final_authorization.snapshot),
                approval_request_id=None,
                policy_key=final_decision.policy_key,
                policy_version=final_decision.policy_version,
                policy_reason_codes=tuple(final_decision.reason_codes),
                committed_at=utcnow(),
            ),
            locked_run=run,
            locked_draft=draft,
            degrade_recoverable_conflicts=True,
        )
    except PolicyCommitDegradedError as degraded:
        run.auto_operation_id = None
        failure_summary = build_failure_summary(
            db,
            family_id=request.family_id,
            draft_type=draft.draft_type,
            payload=dict(draft.payload),
            error_message=degraded.safe_error_message,
            error_code=degraded.error_code,
            recovery_hint=degraded.recovery_hint,
        )
        degraded_decision = _manual_decision_with_reason(
            final_decision,
            degraded.degrade_reason_code,
        )
        return _route_manual(
            db,
            request=request,
            draft=draft,
            decision=degraded_decision,
            failure_summary=failure_summary,
        )
    status = "auto_executed" if commit.projection.result_status == "completed" else "execution_failed"
    result_part = commit.result_part
    if status == "execution_failed":
        operation = db.get(AIOperation, commit.operation_id)
        if (
            operation is None
            or operation.family_id != request.family_id
            or operation.draft_id != draft.id
            or operation.run_id != request.run_id
        ):
            raise AIConflictError("自动执行失败结果已丢失")
        result_part = _persist_execution_failure_result(
            db,
            draft=draft,
            operation=operation,
            projection=commit.projection,
        )
    outcome = DraftRouteOutcome(
        status=status,
        draft_id=draft.id,
        approval_id=None,
        operation_id=commit.operation_id,
        published_part_ids=((str(result_part.get("id")),) if result_part.get("id") else ()),
        projection=commit.projection,
    )
    _store_route_outcome(draft, outcome)
    db.flush()
    return outcome


def _validate_request_shape(request: DraftRouteRequest) -> None:
    if not request.actor_user_id.strip() or not request.message_id.strip():
        raise AIConflictError("草稿路由缺少执行人或消息")
    if request.skill_approval_policy not in {"draft_then_confirm", "draft_then_policy"}:
        raise AIConflictError("草稿 Skill 的确认策略无效")
    if not draft_operation_registry.supports(request.draft_type):
        raise ValueError("暂不支持的草稿类型")
    if "intentEvidence" in request.payload:
        raise AIConflictError("正式草稿载荷不能包含意图证据")


def _validate_run_owner(run: AIAgentRun, *, request: DraftRouteRequest) -> None:
    if (
        run.family_id != request.family_id
        or run.conversation_id != request.conversation_id
        or run.created_by != request.actor_user_id
    ):
        raise AIConflictError("运行、会话、消息或执行人已变化")


def _validate_message(db: Session, *, request: DraftRouteRequest) -> None:
    message = db.get(AIMessage, request.message_id)
    if (
        message is None
        or message.family_id != request.family_id
        or message.conversation_id != request.conversation_id
        or message.run_id != request.run_id
        or message.role != "assistant"
    ):
        raise AIConflictError("草稿结果消息已变化")


def _raise_if_cancelled(db: Session, *, run: AIAgentRun) -> None:
    if cancellation_wins(db, run=run):
        finalize_run_cancellation(db, run=run)
        raise AIExecutionCancelled("AI run was cancelled")


def _disabled_authorization(*, policy_version: str, reason_code: str) -> EffectiveAuthorization:
    return EffectiveAuthorization(
        enabled=False,
        source=None,
        snapshot={"policy_version": policy_version},
        reason_codes=(reason_code,),
    )


def _manual_decision_with_reason(decision: Any, reason_code: str) -> Any:
    from app.services.ai_auto_execution.policy_types import AutoExecutionDecision

    return AutoExecutionDecision(
        route="manual_confirmation",
        policy_key=decision.policy_key,
        policy_version=decision.policy_version,
        reason_codes=tuple(dict.fromkeys((*decision.reason_codes, reason_code))),
        authorization_source=decision.authorization_source,
        authorization_snapshot=dict(decision.authorization_snapshot),
    )


def _recheck_no_change_under_target_lock(
    db: Session,
    *,
    request: DraftRouteRequest,
    policy_registry: AutoExecutionPolicyRegistry,
    authorization: EffectiveAuthorization,
    decision: Any,
    evidence: Any,
    registered_revert_adapters: frozenset[str],
) -> tuple[Any, Any]:
    context = AutoExecutionPolicyContext(
        db=db,
        family_id=request.family_id,
        actor_user_id=request.actor_user_id,
        draft_type=request.draft_type,
        payload=request.payload,
        evidence=evidence,
        authorization=authorization,
        auto_execution_attempted=False,
        has_continuation=bool(request.continuation),
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=registered_revert_adapters,
    )
    locked_decision = policy_registry.recheck_no_change_under_lock(
        context=context,
        expected_policy_key=decision.policy_key,
        expected_policy_version=decision.policy_version,
    )
    return evidence, locked_decision


_MAX_FALLBACK_IDEMPOTENCY_ATTEMPTS = 100


def _draft_idempotency_key(request: DraftRouteRequest, *, attempt: int = 0) -> str:
    call_id = str(request.source_tool_call_id or "").strip()
    if call_id:
        raw = f"{request.run_id}\0{request.tool_name}\0{request.draft_type}\0{call_id}"
    elif attempt <= 0:
        raw = f"{request.run_id}\0{request.tool_name}\0{request.draft_type}"
    else:
        raw = f"{request.run_id}\0{request.message_id}\0{request.tool_name}\0{request.draft_type}\0attempt:{attempt}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"draft-route:{digest}"


def _draft_matches_request(
    draft: AITaskDraft,
    *,
    request: DraftRouteRequest,
    payload_hash: str,
) -> bool:
    return (
        draft.family_id == request.family_id
        and draft.conversation_id == request.conversation_id
        and draft.source_run_id == request.run_id
        and draft.message_id == request.message_id
        and draft.draft_type == request.draft_type
        and draft.schema_version == request.schema_version
        and draft.payload_hash == payload_hash
        and derive_draft_payload_hash(draft.payload) == payload_hash
    )


def _resolve_existing_draft_and_key(
    db: Session,
    *,
    request: DraftRouteRequest,
) -> tuple[AITaskDraft | None, str]:
    payload_hash = derive_draft_payload_hash(request.payload)
    call_id = str(request.source_tool_call_id or "").strip()
    if call_id:
        key = _draft_idempotency_key(request)
        draft = db.scalar(
            select(AITaskDraft)
            .where(AITaskDraft.idempotency_key == key)
            .with_for_update()
        )
        if draft is None:
            return None, key
        if not _draft_matches_request(draft, request=request, payload_hash=payload_hash):
            raise AIConflictError("同一草稿版本的载荷或归属已变化")
        return draft, key

    for attempt in range(_MAX_FALLBACK_IDEMPOTENCY_ATTEMPTS):
        key = _draft_idempotency_key(request, attempt=attempt)
        draft = db.scalar(
            select(AITaskDraft)
            .where(AITaskDraft.idempotency_key == key)
            .with_for_update()
        )
        if draft is None:
            return None, key
        if _draft_matches_request(draft, request=request, payload_hash=payload_hash):
            return draft, key
        if (
            is_draft_terminal(draft.status)
            and draft.family_id == request.family_id
            and draft.conversation_id == request.conversation_id
            and draft.source_run_id == request.run_id
        ):
            continue
        raise AIConflictError("同一草稿版本的载荷或归属已变化")
    raise AIConflictError("同一运行内同类草稿重试次数过多")


def _load_existing_draft(
    db: Session,
    *,
    request: DraftRouteRequest,
) -> AITaskDraft | None:
    draft, _ = _resolve_existing_draft_and_key(db, request=request)
    return draft


def _create_draft(
    db: Session,
    *,
    request: DraftRouteRequest,
    evidence_record: dict[str, Any],
    idempotency_key: str | None = None,
) -> AITaskDraft:
    key = idempotency_key or _draft_idempotency_key(request)
    payload_hash = derive_draft_payload_hash(request.payload)
    source_tool_call_id = str(request.source_tool_call_id or "").strip() or None
    draft = AITaskDraft(
        id=create_id("ai_draft"),
        family_id=request.family_id,
        conversation_id=request.conversation_id,
        source_run_id=request.run_id,
        source_tool_call_id=source_tool_call_id,
        message_id=request.message_id,
        draft_type=request.draft_type,
        payload=dict(request.payload),
        preview_summary=draft_preview_summary(request.draft_type, request.payload),
        status=DRAFT_PENDING_CONFIRMATION,
        version=1,
        schema_version=request.schema_version,
        validation_errors=[],
        ai_metadata={
            "toolName": request.tool_name,
            **({"sourceToolCallId": source_tool_call_id} if source_tool_call_id else {}),
            **({"continuation": dict(request.continuation)} if request.continuation else {}),
        },
        intent_clarity=str(evidence_record.get("clarity") or "inferred"),
        intent_evidence_json=dict(evidence_record),
        payload_hash=payload_hash,
        execution_route="manual_confirmation",
        idempotency_key=key,
        created_by=request.actor_user_id,
        updated_by=request.actor_user_id,
    )
    db.add(draft)
    db.flush()
    return draft


def _route_manual(
    db: Session,
    *,
    request: DraftRouteRequest,
    draft: AITaskDraft,
    decision: Any,
    failure_summary: dict[str, Any] | None = None,
) -> DraftRouteOutcome:
    draft.status = DRAFT_PENDING_CONFIRMATION
    draft.execution_route = "manual_confirmation"
    draft.policy_key = decision.policy_key
    draft.policy_version = decision.policy_version
    draft.policy_reason_codes = list(decision.reason_codes)
    draft.policy_evaluated_at = utcnow()
    draft.updated_by = request.actor_user_id
    approval = _ensure_approval(db, request=request, draft=draft, failure_summary=failure_summary)
    outcome = DraftRouteOutcome(
        status="waiting_approval",
        draft_id=draft.id,
        approval_id=approval.id,
        operation_id=None,
        published_part_ids=(),
        projection=None,
    )
    _store_route_outcome(draft, outcome)
    db.flush()
    return outcome


def _ensure_approval(
    db: Session,
    *,
    request: DraftRouteRequest,
    draft: AITaskDraft,
    failure_summary: dict[str, Any] | None = None,
) -> AIApprovalRequest:
    existing = db.scalar(
        select(AIApprovalRequest)
        .where(
            AIApprovalRequest.family_id == request.family_id,
            AIApprovalRequest.draft_id == draft.id,
            AIApprovalRequest.draft_version == draft.version,
        )
        .order_by(AIApprovalRequest.created_at.asc(), AIApprovalRequest.id.asc())
        .with_for_update()
    )
    if existing is not None:
        return existing
    config = draft_operation_registry.approval_config_for_payload(draft.draft_type, draft.payload)
    request_payload: dict[str, Any] = {
        "title": config["title"],
        "instruction": config["instruction"],
        "approveLabel": config["approve_label"],
        "rejectLabel": config["reject_label"],
        "requireRejectComment": False,
    }
    if failure_summary is not None:
        request_payload["failureSummary"] = failure_summary
    approval = AIApprovalRequest(
        id=create_id("ai_approval"),
        family_id=request.family_id,
        conversation_id=request.conversation_id,
        message_id=request.message_id,
        run_id=request.run_id,
        draft_id=draft.id,
        draft_version=draft.version,
        draft_schema_version=draft.schema_version,
        approval_type=config["approval_type"],
        status="pending",
        request_payload=request_payload,
        field_schema=[
            {
                "name": config["value_key"],
                "label": "草稿内容",
                "type": "object",
                "widget": config["widget"],
                "required": True,
            }
        ],
        initial_values={config["value_key"]: dict(draft.payload)},
        submitted_values={},
        created_by=request.actor_user_id,
        updated_by=request.actor_user_id,
    )
    db.add(approval)
    db.flush()
    return approval


def _persist_no_change_result(
    db: Session,
    *,
    request: DraftRouteRequest,
    draft: AITaskDraft,
) -> tuple[AIOperationResultProjection, dict[str, Any], dict[str, Any]]:
    now = utcnow()
    projection = project_ai_operation_result(
        draft=draft,
        operation=None,
        entities=(),
        cache_scopes=("ai_conversation",),
        server_now=now,
    )
    card = build_operation_result_card(
        projection,
        title="当前状态已满足",
        workspace_label=draft_operation_registry.workspace_label(draft.draft_type),
        workspace_hint="当前数据没有变化",
    )
    artifact = operation_result_artifacts(projection, card=card)[0]
    result_part = upsert_message_operation_result(
        db,
        message_id=request.message_id,
        projection=projection,
        card=card,
        artifacts=(artifact,),
    )
    return projection, result_part, artifact


def _persist_execution_failure_result(
    db: Session,
    *,
    draft: AITaskDraft,
    operation: AIOperation,
    projection: AIOperationResultProjection,
) -> dict[str, Any]:
    recovery_hint = "请检查当前状态后重新生成草稿"
    error_code = str(operation.error_code or "draft_commit_domain_failed")
    card = build_operation_result_card(
        projection,
        title="自动执行未完成",
        workspace_label=draft_operation_registry.workspace_label(draft.draft_type),
        workspace_hint=recovery_hint,
        error_code=error_code,
        recovery_hint=recovery_hint,
    )
    result_artifacts = operation_result_artifacts(projection, card=card)
    result_part = upsert_message_operation_result(
        db,
        message_id=draft.message_id,
        projection=projection,
        card=card,
        artifacts=result_artifacts,
    )
    return result_part


def _replay_existing_route(
    db: Session,
    *,
    draft: AITaskDraft,
    coordinator: type[DraftCommitCoordinator],
) -> DraftRouteOutcome | None:
    metadata = draft.ai_metadata if isinstance(draft.ai_metadata, dict) else {}
    stored = metadata.get("routeOutcome") if isinstance(metadata.get("routeOutcome"), dict) else None
    if stored is None:
        return None
    status = str(stored.get("status") or "")
    operation_id = str(stored.get("operationId") or "") or None
    projection = None
    published_part_ids = tuple(str(value) for value in stored.get("publishedPartIds") or () if str(value))
    if status in {"auto_executed", "execution_failed"} and operation_id:
        operation = db.get(AIOperation, operation_id)
        if operation is None or operation.draft_id != draft.id:
            raise AIConflictError("自动执行结果已丢失")
        commit = (
            coordinator._replay_result(db, operation=operation, draft=draft)
            if is_operation_completed(operation.status)
            else coordinator._failed_result(db, operation=operation, draft=draft)
        )
        projection = commit.projection
        result_part = commit.result_part
        if status == "execution_failed":
            result_part = _persist_execution_failure_result(
                db,
                draft=draft,
                operation=operation,
                projection=commit.projection,
            )
        if result_part.get("id"):
            published_part_ids = (str(result_part["id"]),)
    elif status == "no_change":
        projection, part, artifact = _persist_no_change_result(
            db,
            request=DraftRouteRequest(
                family_id=draft.family_id,
                actor_user_id=str(draft.updated_by or draft.created_by or ""),
                conversation_id=draft.conversation_id,
                message_id=str(draft.message_id or ""),
                run_id=str(draft.source_run_id or ""),
                draft_type=draft.draft_type,
                payload=dict(draft.payload),
                intent_evidence_input=None,
                schema_version=draft.schema_version,
                tool_name=str(metadata.get("toolName") or ""),
                skill_approval_policy="draft_then_policy",
                current_message="",
                trusted_resolution_sources={},
                continuation={},
            ),
            draft=draft,
        )
        persist_message_artifacts(db, message_id=draft.message_id, artifacts=[artifact])
        if part.get("id"):
            published_part_ids = (str(part["id"]),)
    if status not in {"waiting_approval", "auto_executed", "no_change", "execution_failed"}:
        raise AIConflictError("草稿路由结果无效")
    return DraftRouteOutcome(
        status=cast(DraftRouteStatus, status),
        draft_id=draft.id,
        approval_id=(str(stored.get("approvalId")) if stored.get("approvalId") else None),
        operation_id=operation_id,
        published_part_ids=published_part_ids,
        projection=projection,
    )


def _store_route_outcome(draft: AITaskDraft, outcome: DraftRouteOutcome) -> None:
    metadata = dict(draft.ai_metadata or {})
    metadata["routeOutcome"] = {
        "status": outcome.status,
        "draftId": outcome.draft_id,
        "approvalId": outcome.approval_id,
        "operationId": outcome.operation_id,
        "publishedPartIds": list(outcome.published_part_ids),
    }
    draft.ai_metadata = metadata
