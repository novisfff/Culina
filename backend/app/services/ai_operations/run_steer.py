"""Mid-run steering message queue (`ai_run_steer_messages`, Spec §3.3 & §6.4).

Strictly belongs to `services/ai_operations/` with zero imports from `app.ai.*`
and strictly follows the global lock order (§3.6: Run -> Conversation).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.utils import create_id, utcnow
from app.models.domain import AIAgentRun, AIMessage, AIRunSteerMessage
from app.services.ai_contracts.access import require_ai_conversation_access
from app.services.ai_contracts.errors import AIConflictError
from app.services.ai_contracts.run_status import RUNNING
from app.services.ai_operations.run_cancellation import cancellation_wins
from app.services.ai_timeline import AITimelineService
from app.services.serializers import serialize_ai_run


def serialize_ai_run_steer_message(steer: AIRunSteerMessage) -> dict[str, Any]:
    return {
        "id": steer.id,
        "run_id": steer.run_id,
        "conversation_id": steer.conversation_id,
        "user_id": steer.user_id,
        "client_message_id": steer.client_message_id,
        "content": steer.content,
        "status": steer.status,
        "consumed_at_step": steer.consumed_at_step,
        "consumed_tape_seq": steer.consumed_tape_seq,
        "timeline_message_id": steer.timeline_message_id,
        "created_at": steer.created_at,
    }


def _replay_response(
    *,
    existing: AIRunSteerMessage,
    run: AIAgentRun,
    requested_run_id: str,
    user_id: str,
    normalized_content: str,
) -> dict[str, Any]:
    if existing.run_id != requested_run_id:
        raise AIConflictError("client_message_id 已被其他运行任务使用")
    if existing.user_id != user_id or str(existing.content or "").strip() != normalized_content:
        raise AIConflictError("client_message_id 已被不同内容的补充指令占用")
    if existing.status == "consumed":
        outcome = "already_consumed"
    elif existing.status == "dropped":
        outcome = "already_dropped"
    else:
        outcome = "already_queued"
    return {
        "outcome": outcome,
        "steer": serialize_ai_run_steer_message(existing),
        "run": serialize_ai_run(run),
        "http_status": 200,
    }


def enqueue_run_steer(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    run_id: str,
    content: str,
    client_message_id: str,
) -> dict[str, Any]:
    """Queue one idempotent mid-run steer instruction for a currently running AI run.

    Lock order (§3.6): `AIAgentRun` FOR UPDATE -> `AIConversation` FOR UPDATE.
    """
    normalized_content = str(content or "").strip()
    normalized_client_msg_id = str(client_message_id or "").strip()
    if not normalized_content:
        raise ValueError("补充指令内容不能为空")
    if not normalized_client_msg_id:
        raise ValueError("client_message_id 不能为空")

    # 1. Lock AIAgentRun first (Run -> Conversation lock order).
    run = db.scalar(
        select(AIAgentRun)
        .where(
            AIAgentRun.id == run_id,
            AIAgentRun.family_id == family_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if run is None:
        raise LookupError("运行任务不存在")
    if not run.conversation_id:
        raise LookupError("运行任务不存在")

    # 2. Enforce conversation visibility & contribute permission via locking current read.
    require_ai_conversation_access(
        db,
        family_id=family_id,
        user_id=user_id,
        conversation_id=run.conversation_id,
        capability="contribute",
        for_update=True,
    )

    # 3. Non-locking idempotent replay probe on `(family_id, client_message_id)`.
    #    Avoid `.with_for_update()` on a unique-key miss before INSERT because
    #    MySQL 8 InnoDB takes a gap lock that deadlocks concurrent steers on
    #    different runs/conversations (Error 1213). Write races are resolved by
    #    the unique constraint + `except IntegrityError:` below.
    existing = db.scalar(
        select(AIRunSteerMessage).where(
            AIRunSteerMessage.family_id == family_id,
            AIRunSteerMessage.client_message_id == normalized_client_msg_id,
        )
    )
    if existing is not None:
        return _replay_response(
            existing=existing,
            run=run,
            requested_run_id=run_id,
            user_id=user_id,
            normalized_content=normalized_content,
        )

    # 4. Only actively running, non-cancelling, non-closing runs accept new steers.
    steer_closed = bool((run.execution_state or {}).get("steerClosed"))
    if run.status != RUNNING or steer_closed or cancellation_wins(db, run=run, lock_request=True):
        # Never inserts on this rejection branch: perform a locking current read
        # so a stale REPEATABLE READ snapshot cannot mask an already-committed
        # idempotent steer with `run_not_steerable`.
        existing_locked = db.scalar(
            select(AIRunSteerMessage)
            .where(
                AIRunSteerMessage.family_id == family_id,
                AIRunSteerMessage.client_message_id == normalized_client_msg_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if existing_locked is not None:
            return _replay_response(
                existing=existing_locked,
                run=run,
                requested_run_id=run_id,
                user_id=user_id,
                normalized_content=normalized_content,
            )
        return {
            "outcome": "run_not_steerable",
            "run_status": run.status,
            "run": serialize_ai_run(run),
            "http_status": 409,
        }

    # Ensure `client_message_id` does not collide with an unrelated chat message
    # (non-locking pre-check; DB unique constraint enforces concurrency).
    existing_msg = db.scalar(
        select(AIMessage).where(
            AIMessage.family_id == family_id,
            AIMessage.client_message_id == normalized_client_msg_id,
        )
    )
    if existing_msg is not None:
        raise AIConflictError("client_message_id 已被其他消息使用")

    timeline = AITimelineService(db)
    try:
        with db.begin_nested():
            mutation = timeline.create_message(
                family_id=family_id,
                conversation_id=run.conversation_id,
                role="user",
                content=normalized_content,
                content_type="parts",
                parts=[{"id": create_id("part"), "type": "text", "text": normalized_content}],
                run_id=run.id,
                status="completed",
                metadata={"steer": True, "steerRunId": run.id},
                client_message_id=normalized_client_msg_id,
                created_by=user_id,
            )
            steer = AIRunSteerMessage(
                id=create_id("steer"),
                family_id=family_id,
                run_id=run.id,
                conversation_id=run.conversation_id,
                user_id=user_id,
                client_message_id=normalized_client_msg_id,
                content=normalized_content,
                status="queued",
                timeline_message_id=mutation.message.id if mutation.message is not None else None,
                created_at=utcnow(),
            )
            db.add(steer)
            db.flush()
    except IntegrityError:
        concurrent = db.scalar(
            select(AIRunSteerMessage)
            .where(
                AIRunSteerMessage.family_id == family_id,
                AIRunSteerMessage.client_message_id == normalized_client_msg_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if concurrent is not None:
            return _replay_response(
                existing=concurrent,
                run=run,
                requested_run_id=run_id,
                user_id=user_id,
                normalized_content=normalized_content,
            )
        raise AIConflictError("client_message_id 已被占用") from None

    return {
        "outcome": "queued",
        "steer": serialize_ai_run_steer_message(steer),
        "run": serialize_ai_run(run),
        "http_status": 202,
    }


def list_queued_steers_for_update(
    db: Session,
    *,
    family_id: str,
    run_id: str,
) -> list[AIRunSteerMessage]:
    """Lock and return all queued steer messages for an already-locked run in FIFO order."""
    return list(
        db.scalars(
            select(AIRunSteerMessage)
            .where(
                AIRunSteerMessage.family_id == family_id,
                AIRunSteerMessage.run_id == run_id,
                AIRunSteerMessage.status == "queued",
            )
            .order_by(AIRunSteerMessage.created_at.asc(), AIRunSteerMessage.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )


def has_queued_steers(
    db: Session,
    *,
    family_id: str,
    run_id: str,
) -> bool:
    row_id = db.scalar(
        select(AIRunSteerMessage.id)
        .where(
            AIRunSteerMessage.family_id == family_id,
            AIRunSteerMessage.run_id == run_id,
            AIRunSteerMessage.status == "queued",
        )
        .limit(1)
    )
    return row_id is not None


def drop_unconsumed_steers_for_run(
    db: Session,
    *,
    family_id: str,
    run_id: str,
) -> int:
    """Mark any leftover `queued` steer messages as `dropped` when a run reaches a terminal state."""
    res = db.execute(
        update(AIRunSteerMessage)
        .where(
            AIRunSteerMessage.family_id == family_id,
            AIRunSteerMessage.run_id == run_id,
            AIRunSteerMessage.status == "queued",
        )
        .values(status="dropped")
    )
    return int(res.rowcount or 0)
