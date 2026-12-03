from __future__ import annotations

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.models.domain import AIGraphCheckpoint, AIGraphWrite
from app.services.ai_contracts.locks import SHARED_SQLITE_WRITE_LOCK


def delete_graph_checkpoints_for_thread(db: Session, thread_id: str) -> None:
    """Delete legacy LangGraph checkpoint rows for one thread_id (removed in PR-H1-06)."""

    is_sqlite = db.get_bind().dialect.name == "sqlite"
    lock = SHARED_SQLITE_WRITE_LOCK if is_sqlite else None
    if lock is not None:
        lock.acquire()
    try:
        with db.no_autoflush:
            db.execute(delete(AIGraphWrite).where(AIGraphWrite.thread_id == thread_id))
            db.execute(delete(AIGraphCheckpoint).where(AIGraphCheckpoint.thread_id == thread_id))
    finally:
        if lock is not None:
            lock.release()
