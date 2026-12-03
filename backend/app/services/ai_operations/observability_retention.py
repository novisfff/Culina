"""Periodic bounded-batch retention pruning for AI traces, LLM exchanges & terminal tape entries (Spec §9.1)."""

from __future__ import annotations

from datetime import timedelta
import logging

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.utils import utcnow
from app.models.domain import AIAgentRun, AIRunLLMExchange, AIRunSteerMessage, AIRunTapeEntry, AIRunTraceSpan
from app.services.ai_contracts.run_status import TERMINAL_RUN_STATUSES

logger = logging.getLogger(__name__)


def prune_expired_ai_observability(
    db: Session,
    *,
    trace_retention_days: int | None = None,
    tape_retention_days: int | None = None,
    batch_size: int = 500,
) -> dict[str, int]:
    """Delete expired trace spans, LLM exchanges, and terminal-run tape entries in bounded batches.

    Strictly skips tape entries belonging to active or waiting runs (`status not in TERMINAL_RUN_STATUSES`)
    so in-flight or waiting_approval/waiting_input runs never lose execution history.
    """
    settings = get_settings()
    resolved_trace_days = int(
        trace_retention_days if trace_retention_days is not None else settings.ai_trace_retention_days
    )
    resolved_tape_days = int(
        tape_retention_days if tape_retention_days is not None else settings.ai_tape_retention_days
    )
    resolved_batch = max(1, int(batch_size))
    now = utcnow()

    deleted_spans = 0
    deleted_exchanges = 0
    # Respect `AI_TRACE_RETENTION_DAYS <= 0` as disabled (matching trace_retention.py).
    if resolved_trace_days > 0:
        trace_cutoff = now - timedelta(days=resolved_trace_days)
        span_ids = list(
            db.scalars(
                select(AIRunTraceSpan.id)
                .where(AIRunTraceSpan.started_at < trace_cutoff)
                .order_by(AIRunTraceSpan.started_at.asc(), AIRunTraceSpan.id.asc())
                .limit(resolved_batch)
            )
        )
        if span_ids:
            res = db.execute(delete(AIRunTraceSpan).where(AIRunTraceSpan.id.in_(span_ids)))
            deleted_spans = int(res.rowcount or 0)

        exchange_ids = list(
            db.scalars(
                select(AIRunLLMExchange.id)
                .where(AIRunLLMExchange.started_at < trace_cutoff)
                .order_by(AIRunLLMExchange.started_at.asc(), AIRunLLMExchange.id.asc())
                .limit(resolved_batch)
            )
        )
        if exchange_ids:
            res = db.execute(delete(AIRunLLMExchange).where(AIRunLLMExchange.id.in_(exchange_ids)))
            deleted_exchanges = int(res.rowcount or 0)

    deleted_tape = 0
    deleted_steers = 0
    # Respect `AI_TAPE_RETENTION_DAYS <= 0` as disabled independently of traces.
    if resolved_tape_days > 0:
        tape_cutoff = now - timedelta(days=resolved_tape_days)
        tape_ids = list(
            db.scalars(
                select(AIRunTapeEntry.id)
                .join(AIAgentRun, AIRunTapeEntry.run_id == AIAgentRun.id)
                .where(
                    AIRunTapeEntry.created_at < tape_cutoff,
                    AIAgentRun.status.in_(tuple(TERMINAL_RUN_STATUSES)),
                )
                .order_by(AIRunTapeEntry.created_at.asc(), AIRunTapeEntry.id.asc())
                .limit(resolved_batch)
            )
        )
        if tape_ids:
            res = db.execute(delete(AIRunTapeEntry).where(AIRunTapeEntry.id.in_(tape_ids)))
            deleted_tape = int(res.rowcount or 0)

        steer_ids = list(
            db.scalars(
                select(AIRunSteerMessage.id)
                .join(AIAgentRun, AIRunSteerMessage.run_id == AIAgentRun.id)
                .where(
                    AIRunSteerMessage.created_at < tape_cutoff,
                    AIAgentRun.status.in_(tuple(TERMINAL_RUN_STATUSES)),
                )
                .order_by(AIRunSteerMessage.created_at.asc(), AIRunSteerMessage.id.asc())
                .limit(resolved_batch)
            )
        )
        if steer_ids:
            res = db.execute(delete(AIRunSteerMessage).where(AIRunSteerMessage.id.in_(steer_ids)))
            deleted_steers = int(res.rowcount or 0)

    if deleted_spans or deleted_exchanges or deleted_tape or deleted_steers:
        db.commit()
        logger.info(
            "AI observability pruning completed spans=%s exchanges=%s tape_entries=%s steer_messages=%s",
            deleted_spans,
            deleted_exchanges,
            deleted_tape,
            deleted_steers,
        )
    return {
        "trace_spans": deleted_spans,
        "llm_exchanges": deleted_exchanges,
        "tape_entries": deleted_tape,
        "steer_messages": deleted_steers,
    }
