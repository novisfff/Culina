from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.workflows.conversation_summary import validated_conversation_summary
from app.models.domain import AIApprovalRequest, AIConversation, AIMessage, AITaskDraft
from app.services.ai_contracts.status import (
    DRAFT_PENDING_CONFIRMATION,
    DRAFT_PENDING_RETRY,
    draft_status_values,
    normalize_draft_status,
)

DEFAULT_RECENT_VERBATIM_WINDOW = 16


def _message_attachment_summaries(message: AIMessage) -> list[dict[str, Any]]:
    attachments: list[dict[str, Any]] = []
    for part in message.parts or []:
        if not isinstance(part, dict) or part.get("type") != "image":
            continue
        image = part.get("image")
        if not isinstance(image, dict):
            continue
        media_id = str(image.get("media_id") or "").strip()
        if not media_id:
            continue
        attachments.append(
            {
                "type": "image",
                "mediaId": media_id,
                "alt": str(image.get("alt") or ""),
            }
        )
    return attachments


def build_orchestrator_conversation(
    db: Session,
    *,
    family_id: str,
    conversation_id: str,
    quick_task: str | None = None,
    pending_user_message: str | None = None,
    recent_window: int = DEFAULT_RECENT_VERBATIM_WINDOW,
    compacted_through_position: int | None = None,
    exclude_steer_run_id: str | None = None,
) -> list[dict[str, Any]]:
    """Load the active verbatim window after the compacted summary boundary plus all pending drafts/approvals."""
    if compacted_through_position is None:
        conversation = db.scalar(
            select(AIConversation).where(
                AIConversation.id == conversation_id,
                AIConversation.family_id == family_id,
            )
        )
        summary = validated_conversation_summary(conversation)
        cutoff_position = int(summary["lastCompactedTimelinePosition"]) if summary else 0
    else:
        cutoff_position = max(0, int(compacted_through_position))

    window_size = max(1, int(recent_window))
    effective_limit = max(window_size, 80) if cutoff_position > 0 else window_size
    query = select(AIMessage).where(
        AIMessage.family_id == family_id,
        AIMessage.conversation_id == conversation_id,
    )
    if cutoff_position > 0:
        query = query.where(AIMessage.timeline_position > cutoff_position)

    # Load uncompacted tail bounded by `effective_limit` AFTER excluding current-run
    # steer rows so in-flight steers never evict real prior history from the window.
    fetch_limit = effective_limit + 20 if exclude_steer_run_id else effective_limit
    raw_recent = list(
        db.scalars(
            query.order_by(
                AIMessage.timeline_position.desc(),
                AIMessage.id.desc(),
            ).limit(fetch_limit)
        )
    )
    if exclude_steer_run_id:
        recent = [
            msg
            for msg in raw_recent
            if not (
                bool((msg.message_metadata or {}).get("steer"))
                and str((msg.message_metadata or {}).get("steerRunId") or "") == exclude_steer_run_id
            )
        ][:effective_limit]
    else:
        recent = raw_recent
    pending_draft_statuses = (
        *draft_status_values(DRAFT_PENDING_CONFIRMATION),
        *draft_status_values(DRAFT_PENDING_RETRY),
    )
    pending_drafts = list(
        db.scalars(
            select(AITaskDraft).where(
                AITaskDraft.family_id == family_id,
                AITaskDraft.conversation_id == conversation_id,
                AITaskDraft.status.in_(pending_draft_statuses),
            )
        )
    )
    pending_approval_msg_ids = {
        str(mid)
        for mid in db.scalars(
            select(AIApprovalRequest.message_id).where(
                AIApprovalRequest.family_id == family_id,
                AIApprovalRequest.conversation_id == conversation_id,
                AIApprovalRequest.message_id.is_not(None),
                AIApprovalRequest.status == "pending",
            )
        )
        if mid
    }
    message_ids = {message.id for message in recent}
    required_message_ids = (
        {draft.message_id for draft in pending_drafts if draft.message_id}
        | pending_approval_msg_ids
    ) - message_ids
    if required_message_ids:
        recent.extend(
            db.scalars(
                select(AIMessage).where(
                    AIMessage.family_id == family_id,
                    AIMessage.conversation_id == conversation_id,
                    AIMessage.id.in_(required_message_ids),
                )
            )
        )
    all_message_ids = {message.id for message in recent}
    drafts = list(
        db.scalars(
            select(AITaskDraft).where(
                AITaskDraft.family_id == family_id,
                AITaskDraft.conversation_id == conversation_id,
                AITaskDraft.message_id.in_(all_message_ids),
            )
        )
    ) if all_message_ids else []
    drafts_by_message: dict[str, list[AITaskDraft]] = {}
    for draft in drafts:
        if draft.message_id:
            drafts_by_message.setdefault(draft.message_id, []).append(draft)

    ordered_messages = sorted(
        recent,
        key=lambda item: (
            (int(item.timeline_position) if int(item.timeline_position or 0) > 0 else 0),
            item.id,
        ),
    )
    if exclude_steer_run_id:
        ordered_messages = [
            msg
            for msg in ordered_messages
            if not (
                bool((msg.message_metadata or {}).get("steer"))
                and str((msg.message_metadata or {}).get("steerRunId") or "") == exclude_steer_run_id
            )
        ]
    latest_message = ordered_messages[-1] if ordered_messages else None

    timeline: list[dict[str, Any]] = []
    for message in ordered_messages:
        metadata = dict(message.message_metadata or {})
        if quick_task and message.role == "user" and message is latest_message:
            metadata["quickTask"] = quick_task
        persisted_artifacts = [artifact for artifact in metadata.get("artifacts") or [] if isinstance(artifact, dict)]
        timeline.append(
            {
                "id": message.id,
                "role": message.role,
                "content": message.content,
                "attachments": _message_attachment_summaries(message),
                "metadata": metadata,
                "artifacts": [
                    *[
                        {
                            "id": draft.id,
                            "type": draft.draft_type,
                            "version": draft.version,
                            "status": normalize_draft_status(draft.status),
                            "payload": draft.payload,
                        }
                        for draft in sorted(drafts_by_message.get(message.id, []), key=lambda item: item.created_at)
                    ],
                    *persisted_artifacts,
                ],
            }
        )
    if pending_user_message:
        timeline.append(
            {
                "id": "pending-user-message",
                "role": "user",
                "content": pending_user_message,
                "metadata": {"quickTask": quick_task},
                "artifacts": [],
            }
        )
    return timeline
