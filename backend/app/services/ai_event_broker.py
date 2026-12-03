"""In-process async `ConversationEventBroker` for zero-DB-connection Live-Tail SSE (Spec §4.4).

Lives under `app.services` with zero imports from `app.ai` so service-layer
unidirectional boundaries stay strictly enforced. Notifications are attached to
the SQLAlchemy Session's `after_commit` hook so subscribers NEVER wake up on
uncommitted or rolled-back timeline writes.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session


@dataclass(frozen=True, slots=True)
class _Subscriber:
    loop: asyncio.AbstractEventLoop
    wakeup: asyncio.Event


class ConversationEventBroker:
    """Thread-safe in-process pub/sub keyed by `(family_id, conversation_id)`."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._subscribers: dict[tuple[str, str], set[_Subscriber]] = {}

    @contextmanager
    def subscribe(
        self,
        *,
        family_id: str,
        conversation_id: str,
    ) -> Iterator[asyncio.Event]:
        loop = asyncio.get_running_loop()
        wakeup = asyncio.Event()
        sub = _Subscriber(loop=loop, wakeup=wakeup)
        key = (family_id, conversation_id)
        with self._lock:
            self._subscribers.setdefault(key, set()).add(sub)
        try:
            yield wakeup
        finally:
            with self._lock:
                bucket = self._subscribers.get(key)
                if bucket is not None:
                    bucket.discard(sub)
                    if not bucket:
                        self._subscribers.pop(key, None)

    def publish(
        self,
        *,
        family_id: str,
        conversation_id: str,
        sequence: int | None = None,
    ) -> int:
        """Wake all active async subscribers for `(family_id, conversation_id)`."""
        _ = sequence
        key = (family_id, conversation_id)
        with self._lock:
            targets = list(self._subscribers.get(key, ()))

        notified = 0
        for sub in targets:
            try:
                if not sub.loop.is_closed():
                    sub.loop.call_soon_threadsafe(sub.wakeup.set)
                    notified += 1
            except RuntimeError:
                # Loop closed concurrently during shutdown; subscriber cleanup removes it.
                continue
        return notified

    def subscriber_count(self, *, family_id: str, conversation_id: str) -> int:
        with self._lock:
            return len(self._subscribers.get((family_id, conversation_id), ()))


_BROKER = ConversationEventBroker()


def get_conversation_event_broker() -> ConversationEventBroker:
    return _BROKER


_PENDING_BY_TX_KEY = "_ai_broker_pending_events_by_tx"
_HOOKED_KEY = "_ai_broker_hooks_installed"


def _on_session_after_commit(session: Session) -> None:
    pending_by_tx: dict[int, list[tuple[str, str, int]]] | None = session.info.get(_PENDING_BY_TX_KEY)
    if not pending_by_tx:
        return
    nested = session.get_nested_transaction()
    if nested is not None:
        # SAVEPOINT commit: promote pending events to parent transaction, do NOT publish yet.
        promoted = pending_by_tx.pop(id(nested), [])
        if promoted:
            parent_key = id(nested.parent) if nested.parent is not None else 0
            pending_by_tx.setdefault(parent_key, []).extend(promoted)
        return

    # Outermost root transaction commit: publish only this root tx's committed events.
    root_tx = session.get_transaction()
    all_pending: list[tuple[str, str, int]] = []
    if root_tx is not None:
        all_pending.extend(pending_by_tx.pop(id(root_tx), []))
    all_pending.extend(pending_by_tx.pop(0, []))
    pending_by_tx.clear()
    session.info.pop(_PENDING_BY_TX_KEY, None)
    if not all_pending:
        return

    latest_by_key: dict[tuple[str, str], int] = {}
    for family_id, conversation_id, seq in all_pending:
        key = (family_id, conversation_id)
        if seq > latest_by_key.get(key, 0):
            latest_by_key[key] = seq
    broker = get_conversation_event_broker()
    for (family_id, conversation_id), seq in latest_by_key.items():
        broker.publish(family_id=family_id, conversation_id=conversation_id, sequence=seq)


def _on_session_after_rollback(session: Session) -> None:
    pending_by_tx: dict[int, list[tuple[str, str, int]]] | None = session.info.get(_PENDING_BY_TX_KEY)
    if not pending_by_tx:
        return
    nested = session.get_nested_transaction()
    if nested is not None:
        # SAVEPOINT rollback: discard ONLY that savepoint's queued events.
        pending_by_tx.pop(id(nested), None)
        return
    # Outermost root rollback: discard everything.
    pending_by_tx.clear()
    session.info.pop(_PENDING_BY_TX_KEY, None)


def _on_session_after_transaction_end(session: Session, transaction: Any) -> None:
    pending_by_tx: dict[int, list[tuple[str, str, int]]] | None = session.info.get(_PENDING_BY_TX_KEY)
    if not pending_by_tx:
        return
    pending_by_tx.pop(id(transaction), None)
    if getattr(transaction, "parent", None) is None:
        # Ensure closing or resetting a Session never leaks uncommitted events
        # into a subsequent unrelated transaction on the same Session instance.
        pending_by_tx.clear()
        session.info.pop(_PENDING_BY_TX_KEY, None)


def schedule_broker_publish_on_commit(
    db: Session,
    *,
    family_id: str,
    conversation_id: str,
    sequence: int,
) -> None:
    """Queue a broker wakeup to fire ONLY AFTER the outermost root transaction commits."""
    if not db.info.get(_HOOKED_KEY):
        event.listen(db, "after_commit", _on_session_after_commit)
        event.listen(db, "after_rollback", _on_session_after_rollback)
        event.listen(db, "after_transaction_end", _on_session_after_transaction_end)
        db.info[_HOOKED_KEY] = True
    tx = db.get_nested_transaction() or db.get_transaction()
    tx_key = id(tx) if tx is not None else 0
    pending_by_tx: dict[int, list[tuple[str, str, int]]] = db.info.setdefault(_PENDING_BY_TX_KEY, {})
    pending_by_tx.setdefault(tx_key, []).append((family_id, conversation_id, int(sequence)))
