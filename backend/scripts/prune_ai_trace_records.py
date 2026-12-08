from __future__ import annotations

import argparse
import sys
from pathlib import Path
from datetime import timedelta

from sqlalchemy import func, select

sys.path.append(str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings
from app.core.utils import utcnow
from app.db.session import SessionLocal
from app.models.domain import AIRunLLMExchange, AIRunTraceSpan
from app.services.ai_operations.observability_retention import prune_expired_ai_observability


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Prune expired AI agent trace spans and LLM exchanges.")
    parser.add_argument("--retention-days", type=int, default=0, help="Override AI_TRACE_RETENTION_DAYS for this run.")
    parser.add_argument("--batch-size", type=int, default=500, help="Maximum rows deleted per batch (must be >= 1).")
    parser.add_argument("--dry-run", action="store_true", help="Only print the records that would be pruned.")
    args = parser.parse_args(argv)
    if args.batch_size <= 0:
        parser.error("--batch-size must be a positive integer")
    return args


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    settings = get_settings()
    retention_days = args.retention_days if args.retention_days > 0 else settings.ai_trace_retention_days

    with SessionLocal() as db:
        if retention_days <= 0:
            result = {"trace_spans": 0, "llm_exchanges": 0}
        elif args.dry_run:
            cutoff = utcnow() - timedelta(days=retention_days)
            trace_spans = db.scalar(select(func.count()).select_from(AIRunTraceSpan).where(AIRunTraceSpan.started_at < cutoff)) or 0
            llm_exchanges = db.scalar(select(func.count()).select_from(AIRunLLMExchange).where(AIRunLLMExchange.started_at < cutoff)) or 0
            result = {"trace_spans": int(trace_spans), "llm_exchanges": int(llm_exchanges)}
            db.rollback()
        else:
            total_spans = 0
            total_exchanges = 0
            while True:
                batch = prune_expired_ai_observability(
                    db,
                    trace_retention_days=retention_days,
                    tape_retention_days=0,
                    batch_size=args.batch_size,
                )
                total_spans += batch["trace_spans"]
                total_exchanges += batch["llm_exchanges"]
                if batch["trace_spans"] < args.batch_size and batch["llm_exchanges"] < args.batch_size:
                    break
            result = {"trace_spans": total_spans, "llm_exchanges": total_exchanges}

    print(
        " ".join(
            [
                f"retention_days={retention_days}",
                f"trace_spans={result['trace_spans']}",
                f"llm_exchanges={result['llm_exchanges']}",
                f"dry_run={str(args.dry_run).lower()}",
            ]
        )
    )


if __name__ == "__main__":
    main()
