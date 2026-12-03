from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from time import monotonic
from typing import Literal

from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.services.ai_contracts.access import require_ai_run_access
from app.services.ai_contracts.human_input import cancelled_human_input_request_parts
from app.services.ai_contracts.resume_claims import clear_stream_resume_claim
from app.services.ai_contracts.run_status import (
    ACTIVE_RUN_STATUSES,
    CANCELLED,
    CANCELLING,
    TERMINAL_RUN_STATUSES,
    WAITING_APPROVAL,
    WAITING_INPUT,
)
from app.core.utils import create_id, utcnow
from app.models.domain import (
    AIAgentRun,
    AIApprovalRequest,
    AIConversation,
    AIMessage,
    AIRunCancelRequest,
    AIRunEvent,
    AITaskDraft,
)
from app.services.ai_operations.status import DRAFT_CANCELLED, is_draft_pending
from app.services.ai_timeline import AITimelineService
from app.services.serializers import serialize_ai_run, serialize_ai_run_cancel_request, serialize_ai_run_event


RunCancellationOutcome = Literal[
    "cancel_requested",
    "cancelled",
    "already_cancelled",
    "run_not_cancellable",
]

_CANCEL_SIGNAL_TTL_SECONDS = 300.0
_CANCEL_SIGNAL_MAX_ENTRIES = 4096
_cancel_signal_lock = Lock()
_cancel_signals: dict[str, float] = {}


def signal_run_cancellation(run_id: str, *, ttl_seconds: float = _CANCEL_SIGNAL_TTL_SECONDS) -> None:
    """Broadcast an in-process hint after a cancel request commits to DB.

    Streaming loops still verify against the database; this hint only bypasses
    the DB polling throttle immediately so single-process cancellations take
    effect with zero polling delay.
    """
    normalized = str(run_id or "").strip()
    if not normalized:
        return
    now = monotonic()
    expires_at = now + max(1.0, float(ttl_seconds))
    with _cancel_signal_lock:
        if len(_cancel_signals) >= _CANCEL_SIGNAL_MAX_ENTRIES:
            expired = [key for key, deadline in _cancel_signals.items() if deadline <= now]
            for key in expired:
                _cancel_signals.pop(key, None)
            if len(_cancel_signals) >= _CANCEL_SIGNAL_MAX_ENTRIES:
                oldest = next(iter(_cancel_signals))
                _cancel_signals.pop(oldest, None)
        _cancel_signals[normalized] = expires_at


def is_run_cancellation_signaled(run_id: str) -> bool:
    normalized = str(run_id or "").strip()
    if not normalized:
        return False
    now = monotonic()
    with _cancel_signal_lock:
        expires_at = _cancel_signals.get(normalized)
        if expires_at is None:
            return False
        if expires_at <= now:
            _cancel_signals.pop(normalized, None)
            return False
        return True


def clear_run_cancellation_signal(run_id: str) -> None:
    normalized = str(run_id or "").strip()
    if not normalized:
        return
    with _cancel_signal_lock:
        _cancel_signals.pop(normalized, None)


def _schedule_cancel_signal_on_commit(db: Session, run_id: str) -> None:
    pending = db.info.setdefault("_pending_cancel_signals", set())
    pending.add(run_id)
    if db.info.get("_pending_cancel_signal_hooks_installed"):
        return

    def _on_after_commit(session: Session) -> None:
        run_ids = session.info.pop("_pending_cancel_signals", None)
        if run_ids:
            for item in run_ids:
                signal_run_cancellation(item)

    def _on_after_rollback(session: Session) -> None:
        session.info.pop("_pending_cancel_signals", None)

    event.listen(db, "after_commit", _on_after_commit)
    event.listen(db, "after_rollback", _on_after_rollback)
    db.info["_pending_cancel_signal_hooks_installed"] = True


@dataclass(frozen=True)
class RunCancellationResult:
    outcome: RunCancellationOutcome
    request: AIRunCancelRequest
    run: AIAgentRun | None
    events: list[AIRunEvent]
    http_status: int


def _cancel_request(
    db: Session,
    *,
    family_id: str,
    run_id: str,
    for_update: bool = False,
) -> AIRunCancelRequest | None:
    query = select(AIRunCancelRequest).where(
        AIRunCancelRequest.family_id == family_id,
        AIRunCancelRequest.run_id == run_id,
    )
    if for_update:
        query = query.with_for_update()
    return db.scalar(query)


def _run_events(db: Session, *, family_id: str, run_id: str) -> list[AIRunEvent]:
    return list(
        db.scalars(
            select(AIRunEvent)
            .where(AIRunEvent.family_id == family_id, AIRunEvent.run_id == run_id)
            .order_by(AIRunEvent.created_at.asc(), AIRunEvent.id.asc())
        )
    )


def record_run_cancellation_request(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    run_id: str,
) -> AIRunCancelRequest:
    run = db.get(AIAgentRun, run_id)
    if run is not None:
        if run.family_id != family_id:
            raise LookupError("运行任务不存在")
        require_ai_run_access(
            db,
            family_id=family_id,
            user_id=user_id,
            run_id=run_id,
            capability="contribute",
        )
    existing = _cancel_request(db, family_id=family_id, run_id=run_id)
    if existing is not None:
        if existing.status in {"requested", "applied"}:
            _schedule_cancel_signal_on_commit(db, run_id)
        return existing
    request = AIRunCancelRequest(
        id=create_id("run_cancel"),
        family_id=family_id,
        run_id=run_id,
        requested_by=user_id,
        status="requested",
        outcome_code="cancel_requested",
    )
    try:
        with db.begin_nested():
            db.add(request)
            db.flush()
        _schedule_cancel_signal_on_commit(db, run_id)
        return request
    except IntegrityError:
        existing = _cancel_request(db, family_id=family_id, run_id=run_id)
        if existing is None:
            raise
        if existing.status in {"requested", "applied"}:
            _schedule_cancel_signal_on_commit(db, run_id)
        return existing


def apply_run_cancellation_request(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    run_id: str,
) -> RunCancellationResult:
    run = db.scalar(
        select(AIAgentRun)
        .where(AIAgentRun.id == run_id, AIAgentRun.family_id == family_id)
        .with_for_update()
    )
    request = _cancel_request(db, family_id=family_id, run_id=run_id, for_update=True)
    if request is None:
        raise LookupError("取消请求不存在")
    if run is None:
        if request.requested_by != user_id:
            raise LookupError("运行任务不存在")
        return RunCancellationResult("cancel_requested", request, None, [], 202)
    require_ai_run_access(
        db,
        family_id=family_id,
        user_id=user_id,
        run_id=run_id,
        capability="contribute",
    )
    events = _run_events(db, family_id=family_id, run_id=run_id)
    if run.status == CANCELLED:
        request.status = "applied"
        request.outcome_code = "already_cancelled"
        request.resolved_at = request.resolved_at or utcnow()
        return RunCancellationResult("already_cancelled", request, run, events, 200)
    if run.status in TERMINAL_RUN_STATUSES:
        request.status = "rejected"
        request.outcome_code = "run_not_cancellable"
        request.resolved_at = request.resolved_at or utcnow()
        return RunCancellationResult("run_not_cancellable", request, run, events, 409)
    if run.status not in ACTIVE_RUN_STATUSES:
        request.status = "rejected"
        request.outcome_code = "run_not_cancellable"
        request.resolved_at = request.resolved_at or utcnow()
        return RunCancellationResult("run_not_cancellable", request, run, events, 409)
    if run.status in {WAITING_APPROVAL, WAITING_INPUT}:
        events = _finalize_waiting_run_cancellation(
            db,
            run=run,
            request=request,
            requested_by=user_id,
        )
        return RunCancellationResult("cancelled", request, run, events, 200)
    if run.status != CANCELLING:
        run.status = CANCELLING
    return RunCancellationResult("cancel_requested", request, run, events, 202)


def get_run_cancellation_result(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    run_id: str,
) -> RunCancellationResult:
    request = _cancel_request(db, family_id=family_id, run_id=run_id)
    if request is None:
        raise LookupError("取消请求不存在")
    run = db.scalar(select(AIAgentRun).where(AIAgentRun.id == run_id, AIAgentRun.family_id == family_id))
    if run is None and request.requested_by != user_id:
        raise LookupError("取消请求不存在")
    if run is not None:
        require_ai_run_access(
            db,
            family_id=family_id,
            user_id=user_id,
            run_id=run_id,
            capability="view",
        )
    events = _run_events(db, family_id=family_id, run_id=run_id)
    if run is not None and run.status == CANCELLED:
        outcome: RunCancellationOutcome = (
            "already_cancelled" if request.outcome_code == "already_cancelled" else "cancelled"
        )
        return RunCancellationResult(outcome, request, run, events, 200)
    if request.status == "rejected":
        return RunCancellationResult("run_not_cancellable", request, run, events, 409)
    return RunCancellationResult("cancel_requested", request, run, events, 202)


def is_run_cancellation_requested(db: Session, *, family_id: str, run_id: str) -> bool:
    return bool(
        db.scalar(
            select(AIRunCancelRequest.id).where(
                AIRunCancelRequest.family_id == family_id,
                AIRunCancelRequest.run_id == run_id,
                AIRunCancelRequest.status.in_({"requested", "applied"}),
            )
        )
    )


def consume_precreated_run_cancellation(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    run_id: str,
) -> bool:
    request = _cancel_request(db, family_id=family_id, run_id=run_id, for_update=True)
    if request is None:
        return False
    if request.requested_by != user_id:
        db.delete(request)
        db.flush()
        return False
    return request.status in {"requested", "applied"}


def lock_run_for_transition(
    db: Session,
    *,
    family_id: str,
    run_id: str,
) -> AIAgentRun:
    if any(isinstance(obj, AIAgentRun) and obj.id == run_id for obj in db.dirty):
        db.flush()
    run = db.scalar(
        select(AIAgentRun)
        .where(AIAgentRun.id == run_id, AIAgentRun.family_id == family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if run is None:
        raise LookupError("运行任务不存在")
    return run


def cancellation_wins(
    db: Session,
    *,
    run: AIAgentRun,
    lock_request: bool = True,
) -> bool:
    if run.status in {CANCELLING, CANCELLED}:
        return True
    request = _cancel_request(
        db,
        family_id=run.family_id,
        run_id=run.id,
        for_update=lock_request,
    )
    return request is not None and request.status in {"requested", "applied"}


def _canonical_assistant_message(
    db: Session,
    *,
    run: AIAgentRun,
) -> AIMessage | None:
    """Resolve the one assistant snapshot owned by a run.

    ``AIAgentRun.message_id`` points to the user message for historical rows,
    so cancellation/failure code must not use it as an assistant lookup.  The
    canonical protocol guarantees one assistant message per
    ``(family, conversation, run)``; querying that exact scope makes legacy
    rows recoverable while refusing to silently pick one of multiple
    messages.  In particular, no timestamp or insertion-order heuristic is
    allowed here.
    """

    if not run.conversation_id:
        return None
    candidates = list(
        db.scalars(
            select(AIMessage)
            .where(
                AIMessage.family_id == run.family_id,
                AIMessage.conversation_id == run.conversation_id,
                AIMessage.run_id == run.id,
                AIMessage.role == "assistant",
            )
            .order_by(AIMessage.timeline_position.asc(), AIMessage.id.asc())
            .with_for_update()
        )
    )
    if len(candidates) > 1:
        raise LookupError("运行关联了多个 canonical 助手消息")
    return candidates[0] if candidates else None


def finalize_run_cancellation(db: Session, *, run: AIAgentRun) -> None:
    run.status = CANCELLED
    run.error = None
    clear_stream_resume_claim(run)
    execution_state = dict(run.execution_state or {})
    execution_state.pop("workflowState", None)
    execution_state.pop("nextNode", None)
    run.execution_state = execution_state
    request = _cancel_request(
        db,
        family_id=run.family_id,
        run_id=run.id,
        for_update=True,
    )
    if request is not None:
        request.status = "applied"
        request.outcome_code = "cancelled"
        request.resolved_at = request.resolved_at or utcnow()
    timeline = AITimelineService(db)
    message = _canonical_assistant_message(db, run=run)
    if message is not None and run.conversation_id and not timeline.has_terminal(
        conversation_id=run.conversation_id,
        message_id=message.id,
    ):
        metadata = dict(message.message_metadata or {})
        metadata.pop("liveStreaming", None)
        metadata.pop("livePartIds", None)
        metadata.pop("liveTextPartIds", None)
        if not str(message.content or "").strip() and not any(
            isinstance(part, dict) and part.get("type") == "text" and str(part.get("text") or "").strip()
            for part in (message.parts or [])
        ):
            timeline.append_part(
                family_id=run.family_id,
                conversation_id=run.conversation_id,
                message_id=message.id,
                run_id=run.id,
                part={
                    "id": f"cancelled-text:{run.id}",
                    "type": "text",
                    "text": "已中止这次处理。",
                },
                created_by=request.requested_by if request is not None else run.created_by,
            )
        timeline.terminal(
            family_id=run.family_id,
            conversation_id=run.conversation_id,
            message_id=message.id,
            run_id=run.id,
            status=CANCELLED,
            content=message.content or "已中止这次处理。",
            metadata=metadata,
            created_by=request.requested_by if request is not None else run.created_by,
        )
    events = list(
        db.scalars(
            select(AIRunEvent)
            .where(
                AIRunEvent.family_id == run.family_id,
                AIRunEvent.run_id == run.id,
            )
            .order_by(AIRunEvent.id.asc())
            .with_for_update()
        )
    )
    for event in events:
        if event.status in {"pending", "running", "waiting"}:
            event.status = CANCELLED
    if not any(event.internal_code == "user_cancel" for event in events):
        db.add(
            AIRunEvent(
                id=create_id("ai_run_event"),
                family_id=run.family_id,
                conversation_id=run.conversation_id,
                run_id=run.id,
                type="cancel",
                internal_code="user_cancel",
                user_message="已取消这次任务",
                status=CANCELLED,
                payload={
                    "requestedBy": request.requested_by if request is not None else run.created_by,
                },
            )
        )
    if run.conversation_id:
        conversation = db.scalar(
            select(AIConversation)
            .where(
                AIConversation.id == run.conversation_id,
                AIConversation.family_id == run.family_id,
            )
            .with_for_update()
        )
        if conversation is not None:
            conversation.last_run_status = CANCELLED
            conversation.last_message_at = utcnow()
            context = dict(conversation.context or {})
            context.pop("activeRunId", None)
            conversation.context = context
    from app.models.domain import AIRunChangeset
    from app.services.ai_operations.run_steer import drop_unconsumed_steers_for_run

    active_changesets = list(
        db.scalars(
            select(AIRunChangeset)
            .where(
                AIRunChangeset.family_id == run.family_id,
                AIRunChangeset.run_id == run.id,
                AIRunChangeset.status.in_({"staging", "pending_approval"}),
            )
            .order_by(AIRunChangeset.id.asc())
            .with_for_update()
        )
    )
    if active_changesets:
        cs_ids = [cs.id for cs in active_changesets]
        for cs in active_changesets:
            cs.status = CANCELLED
            cs.updated_by = request.requested_by if request is not None else run.created_by
        cs_approvals = list(
            db.scalars(
                select(AIApprovalRequest)
                .where(
                    AIApprovalRequest.family_id == run.family_id,
                    AIApprovalRequest.changeset_id.in_(cs_ids),
                    AIApprovalRequest.status == "pending",
                )
                .order_by(AIApprovalRequest.id.asc())
                .with_for_update()
            )
        )
        cs_drafts = list(
            db.scalars(
                select(AITaskDraft)
                .where(
                    AITaskDraft.family_id == run.family_id,
                    AITaskDraft.changeset_id.in_(cs_ids),
                )
                .order_by(AITaskDraft.id.asc())
                .with_for_update()
            )
        )
        for cs_approval in cs_approvals:
            cs_approval.status = CANCELLED
            cs_approval.resolved_at = utcnow()
            cs_approval.updated_by = request.requested_by if request is not None else run.created_by
        for cs_draft in cs_drafts:
            if is_draft_pending(cs_draft.status):
                cs_draft.status = DRAFT_CANCELLED
                cs_draft.updated_by = request.requested_by if request is not None else run.created_by
        if cs_approvals:
            from fastapi.encoders import jsonable_encoder
            from app.services.serializers import serialize_ai_approval_request

            timeline = AITimelineService(db)
            actor_id = request.requested_by if request is not None else run.created_by
            for cs_approval in cs_approvals:
                if not cs_approval.message_id:
                    continue
                message = db.scalar(
                    select(AIMessage).where(
                        AIMessage.id == cs_approval.message_id,
                        AIMessage.family_id == run.family_id,
                    )
                )
                if message is None:
                    continue
                part_id = next(
                    (
                        str(part.get("id") or "")
                        for part in (message.parts or [])
                        if isinstance(part, dict)
                        and part.get("type") == "approval_request"
                        and isinstance(part.get("approval"), dict)
                        and str(part["approval"].get("id") or "") == cs_approval.id
                    ),
                    f"approval-part-{cs_approval.id}",
                )
                timeline.upsert_part(
                    family_id=message.family_id,
                    conversation_id=message.conversation_id,
                    message_id=message.id,
                    run_id=message.run_id,
                    part={
                        "id": part_id,
                        "type": "approval_request",
                        "approval": jsonable_encoder(serialize_ai_approval_request(cs_approval)),
                    },
                    created_by=actor_id,
                    allow_after_terminal=True,
                )

    drop_unconsumed_steers_for_run(db, family_id=run.family_id, run_id=run.id)


def _finalize_waiting_run_cancellation(
    db: Session,
    *,
    run: AIAgentRun,
    request: AIRunCancelRequest,
    requested_by: str,
) -> list[AIRunEvent]:
    from fastapi.encoders import jsonable_encoder
    from app.models.domain import AIRunChangeset
    from app.services.ai_operations.messages import sync_message_approval_parts
    from app.services.serializers import serialize_ai_approval_request

    cancelled_at = utcnow()
    timeline = AITimelineService(db)
    # Lock Conversation -> Changeset -> Approval -> Drafts per Spec §3.6 global lock order.
    if run.conversation_id:
        db.scalar(
            select(AIConversation)
            .where(
                AIConversation.id == run.conversation_id,
                AIConversation.family_id == run.family_id,
            )
            .with_for_update()
        )
    changesets = list(
        db.scalars(
            select(AIRunChangeset)
            .where(
                AIRunChangeset.family_id == run.family_id,
                AIRunChangeset.run_id == run.id,
                AIRunChangeset.status.in_({"staging", "pending_approval"}),
            )
            .order_by(AIRunChangeset.id.asc())
            .with_for_update()
        )
    )
    approvals = list(
        db.scalars(
            select(AIApprovalRequest)
            .where(
                AIApprovalRequest.family_id == run.family_id,
                AIApprovalRequest.run_id == run.id,
                AIApprovalRequest.status == "pending",
            )
            .order_by(AIApprovalRequest.id.asc())
            .with_for_update()
        )
    )
    changeset_ids = sorted({cs.id for cs in changesets} | {a.changeset_id for a in approvals if a.changeset_id})
    draft_ids = sorted({approval.draft_id for approval in approvals if approval.draft_id})
    drafts = (
        list(
            db.scalars(
                select(AITaskDraft)
                .where(
                    AITaskDraft.family_id == run.family_id,
                    (
                        AITaskDraft.id.in_(draft_ids)
                        if draft_ids and not changeset_ids
                        else (
                            AITaskDraft.changeset_id.in_(changeset_ids)
                            if changeset_ids and not draft_ids
                            else (AITaskDraft.id.in_(draft_ids) | AITaskDraft.changeset_id.in_(changeset_ids))
                        )
                    ),
                )
                .order_by(AITaskDraft.id.asc())
                .with_for_update()
            )
        )
        if (draft_ids or changeset_ids)
        else []
    )
    drafts_by_id = {draft.id: draft for draft in drafts}
    for cs in changesets:
        cs.status = CANCELLED
        cs.updated_by = requested_by
    for draft in drafts:
        if draft.changeset_id in changeset_ids and is_draft_pending(draft.status):
            draft.status = DRAFT_CANCELLED
            draft.updated_at = cancelled_at
            draft.updated_by = requested_by
    message = _canonical_assistant_message(db, run=run)
    messages = [message] if message is not None else []
    for approval in approvals:
        approval.status = CANCELLED
        approval.decision = None
        approval.comment = "用户取消了这次任务"
        approval.resolved_at = approval.resolved_at or cancelled_at
        approval.updated_by = requested_by
        draft = drafts_by_id.get(approval.draft_id) if approval.draft_id else None
        if draft is not None and is_draft_pending(draft.status):
            draft.status = DRAFT_CANCELLED
            draft.updated_at = cancelled_at
            draft.updated_by = requested_by
        if draft is not None:
            sync_message_approval_parts(db, draft=draft, approval=approval)
        elif approval.changeset_id and message is not None:
            part_id = next(
                (
                    str(part.get("id") or "")
                    for part in (message.parts or [])
                    if isinstance(part, dict)
                    and part.get("type") == "approval_request"
                    and isinstance(part.get("approval"), dict)
                    and str(part["approval"].get("id") or "") == approval.id
                ),
                f"approval-part-{approval.id}",
            )
            timeline.upsert_part(
                family_id=message.family_id,
                conversation_id=message.conversation_id,
                message_id=message.id,
                run_id=message.run_id,
                part={
                    "id": part_id,
                    "type": "approval_request",
                    "approval": jsonable_encoder(serialize_ai_approval_request(approval)),
                },
                created_by=requested_by,
                allow_after_terminal=True,
            )

    pending_input = (
        run.context_summary.get("pendingHumanInput")
        if isinstance(run.context_summary, dict)
        and isinstance(run.context_summary.get("pendingHumanInput"), dict)
        else {}
    )
    request_id = str(pending_input.get("id") or "")
    if not request_id:
        request_id = next(
            (
                str((part.get("request") or {}).get("id") or "")
                for message in messages
                for part in (message.parts or [])
                if isinstance(part, dict)
                and part.get("type") == "human_input_request"
                and str((part.get("request") or {}).get("id") or "")
            ),
            "",
        )
    for message in messages:
        if request_id:
            next_parts = cancelled_human_input_request_parts(
                message.parts,
                request_id=request_id,
                cancelled_at=cancelled_at.isoformat(),
            )
            current_by_id = {
                str(part.get("id") or ""): part
                for part in (message.parts or [])
                if isinstance(part, dict) and str(part.get("id") or "")
            }
            for part in next_parts:
                part_id = str(part.get("id") or "") if isinstance(part, dict) else ""
                if part_id and part_id in current_by_id and part != current_by_id[part_id]:
                    timeline.replace_part(
                        family_id=run.family_id,
                        conversation_id=run.conversation_id,
                        message_id=message.id,
                        run_id=run.id,
                        part_id=part_id,
                        part=part,
                        created_by=requested_by,
                    )
        if not str(message.content or "").strip() and not any(
            isinstance(part, dict) and part.get("type") == "text" and str(part.get("text") or "").strip()
            for part in (message.parts or [])
        ):
            timeline.append_part(
                family_id=run.family_id,
                conversation_id=run.conversation_id,
                message_id=message.id,
                run_id=run.id,
                part={"id": create_id("ai_part"), "type": "text", "text": "已中止这次处理。"},
                created_by=requested_by,
            )
        timeline.terminal(
            family_id=run.family_id,
            conversation_id=run.conversation_id,
            message_id=message.id,
            run_id=run.id,
            status=CANCELLED,
            content=message.content or "已中止这次处理。",
            created_by=requested_by,
        )

    context_summary = dict(run.context_summary or {})
    context_summary.pop("pendingHumanInput", None)
    run.context_summary = context_summary

    finalize_run_cancellation(db, run=run)
    request.status = "applied"
    request.outcome_code = "cancelled"
    request.resolved_at = request.resolved_at or cancelled_at
    if run.conversation_id:
        conversation = db.scalar(
            select(AIConversation)
            .where(
                AIConversation.id == run.conversation_id,
                AIConversation.family_id == run.family_id,
            )
            .with_for_update()
        )
        if conversation is not None:
            conversation_context = dict(conversation.context or {})
            task_state = dict(conversation_context.get("taskState") or {})
            task_state.pop("pendingHumanInput", None)
            if request_id:
                task_state["lastHumanInputCancellation"] = {
                    "requestId": request_id,
                    "cancelledAt": cancelled_at.isoformat(),
                    "requestedBy": requested_by,
                }
            conversation_context["taskState"] = task_state
            conversation_context.pop("activeRunId", None)
            conversation.context = conversation_context
    db.flush()
    return _run_events(db, family_id=run.family_id, run_id=run.id)


def serialize_run_cancellation_result(result: RunCancellationResult) -> dict:
    return {
        "outcome": result.outcome,
        "request": serialize_ai_run_cancel_request(result.request),
        "run": serialize_ai_run(result.run) if result.run is not None else None,
        "events": [serialize_ai_run_event(event) for event in result.events],
    }
