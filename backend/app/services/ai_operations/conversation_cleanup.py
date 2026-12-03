from __future__ import annotations

from typing import Any

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from app.models.domain import (
    AIAgentRun,
    AIApprovalRequest,
    AIConversation,
    AIMessage,
    AIOperation,
    AIRunChangeset,
    AIRunEvent,
    AIRunLLMExchange,
    AIRunSteerMessage,
    AIRunTapeEntry,
    AIRunTraceSpan,
    AITaskDraft,
    AIUserApproval,
    FamilyMemory,
    MediaAsset,
)


def _retained_run_context(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    run_metrics = value.get("runMetrics")
    return {"runMetrics": dict(run_metrics)} if isinstance(run_metrics, dict) else {}


def purge_ai_conversation_user_data(
    db: Session,
    *,
    family_id: str,
    conversation_id: str,
    expected_run_id: str | None = None,
) -> bool:
    """Delete conversation content while retaining scrubbed operational run audits."""
    conversation = db.scalar(
        select(AIConversation).where(
            AIConversation.id == conversation_id,
            AIConversation.family_id == family_id,
        )
    )
    if conversation is None:
        return False

    runs = list(
        db.scalars(
            select(AIAgentRun).where(
                AIAgentRun.conversation_id == conversation_id,
                AIAgentRun.family_id == family_id,
            )
        )
    )
    if expected_run_id is not None and all(run.id != expected_run_id for run in runs):
        return False

    run_ids = [run.id for run in runs]
    message_ids = list(
        db.scalars(
            select(AIMessage.id).where(
                AIMessage.conversation_id == conversation_id,
                AIMessage.family_id == family_id,
            )
        )
    )
    approval_ids = list(
        db.scalars(
            select(AIApprovalRequest.id).where(
                AIApprovalRequest.conversation_id == conversation_id,
                AIApprovalRequest.family_id == family_id,
            )
        )
    )
    draft_ids = list(
        db.scalars(
            select(AITaskDraft.id).where(
                AITaskDraft.conversation_id == conversation_id,
                AITaskDraft.family_id == family_id,
            )
        )
    )

    if approval_ids:
        db.execute(
            update(AIRunChangeset)
            .where(
                AIRunChangeset.conversation_id == conversation_id,
                AIRunChangeset.family_id == family_id,
            )
            .values(approval_request_id=None)
        )
        db.execute(
            delete(AIOperation).where(
                AIOperation.approval_request_id.in_(approval_ids),
                AIOperation.family_id == family_id,
            )
        )
        db.execute(
            delete(AIUserApproval).where(
                AIUserApproval.approval_request_id.in_(approval_ids),
                AIUserApproval.family_id == family_id,
            )
        )
        db.execute(
            delete(AIApprovalRequest).where(
                AIApprovalRequest.id.in_(approval_ids),
                AIApprovalRequest.family_id == family_id,
            )
        )
    if draft_ids:
        db.execute(
            delete(AITaskDraft).where(
                AITaskDraft.id.in_(draft_ids),
                AITaskDraft.family_id == family_id,
            )
        )
    changeset_scope = AIRunChangeset.conversation_id == conversation_id
    if run_ids:
        changeset_scope = or_(changeset_scope, AIRunChangeset.run_id.in_(run_ids))
    db.execute(
        delete(AIRunChangeset).where(
            AIRunChangeset.family_id == family_id,
            changeset_scope,
        )
    )

    event_scope = AIRunEvent.conversation_id == conversation_id
    if run_ids:
        event_scope = or_(event_scope, AIRunEvent.run_id.in_(run_ids))
    db.execute(
        delete(AIRunEvent).where(
            AIRunEvent.family_id == family_id,
            event_scope,
        )
    )
    steer_scope = AIRunSteerMessage.conversation_id == conversation_id
    if run_ids:
        steer_scope = or_(steer_scope, AIRunSteerMessage.run_id.in_(run_ids))
    db.execute(
        delete(AIRunSteerMessage).where(
            AIRunSteerMessage.family_id == family_id,
            steer_scope,
        )
    )
    tape_scope = AIRunTapeEntry.conversation_id == conversation_id
    if run_ids:
        tape_scope = or_(tape_scope, AIRunTapeEntry.run_id.in_(run_ids))
    db.execute(
        delete(AIRunTapeEntry).where(
            AIRunTapeEntry.family_id == family_id,
            tape_scope,
        )
    )
    conversation.compacted_summary_json = None
    # Detach source_conversation_id on user-approved memories without deleting them
    # (explicitly executed so SQLite matches MySQL ON DELETE SET NULL semantics).
    db.execute(
        update(FamilyMemory)
        .where(
            FamilyMemory.family_id == family_id,
            FamilyMemory.source_conversation_id == conversation_id,
        )
        .values(source_conversation_id=None)
    )
    # Delete AIMessage rows BEFORE detaching ai_message MediaAssets so the lock
    # order (AIMessage -> MediaAsset) matches MediaGarbageCollector's re-attach
    # path and guarantees no asset can be re-attached to a just-deleted message.
    db.execute(
        delete(AIMessage).where(
            AIMessage.conversation_id == conversation_id,
            AIMessage.family_id == family_id,
        )
    )
    if message_ids:
        from app.core.utils import utcnow

        db.execute(
            update(MediaAsset)
            .where(
                MediaAsset.family_id == family_id,
                MediaAsset.entity_type == "ai_message",
                MediaAsset.entity_id.in_(message_ids),
            )
            .values(entity_type=None, entity_id=None, detached_at=utcnow())
        )

    for run in runs:
        run.conversation_id = None
        run.message_id = None
        run.input_summary = ""
        run.context_summary = _retained_run_context(run.context_summary)
        run.output_summary = ""
        run.input = {}
        run.output = {}
        run.tool_calls = []
        run.execution_state = {}
        run.next_tape_seq = 0
        run.error = None

    if run_ids:
        db.execute(
            update(AIRunTraceSpan)
            .where(
                AIRunTraceSpan.family_id == family_id,
                AIRunTraceSpan.run_id.in_(run_ids),
            )
            .values(
                conversation_id=None,
                input_summary={},
                output_summary={},
                error_message=None,
                exception_type=None,
                payload={},
            )
        )
        db.execute(
            update(AIRunLLMExchange)
            .where(
                AIRunLLMExchange.family_id == family_id,
                AIRunLLMExchange.run_id.in_(run_ids),
            )
            .values(
                conversation_id=None,
                request_messages=[],
                request_tools=[],
                request_options={},
                request_original_digest="",
                request_digest="",
                response_message={},
                response_text=None,
                response_tool_calls=[],
                stream_chunks=[],
                response_original_digest="",
                response_digest="",
                error_message=None,
            )
        )

    db.delete(conversation)
    return True
