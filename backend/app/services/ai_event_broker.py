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
        self._latest_sequence: dict[tuple[str, str], int] = {}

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
        key = (family_id, conversation_id)
        with self._lock:
            if sequence is not None:
                prev = self._latest_sequence.get(key, 0)
                if sequence > prev:
                    self._latest_sequence[key] = int(sequence)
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


_PENDING_KEY = "_ai_broker_pending_events"
_HOOKED_KEY = "_ai_broker_hooks_installed"


def _on_session_after_commit(session: Session) -> None:
    pending: list[tuple[str, str, int]] = session.info.pop(_PENDING_KEY, [])
    if not pending:
        return
    latest_by_key: dict[tuple[str, str], int] = {}
    for family_id, conversation_id, seq in pending:
        key = (family_id, conversation_id)
        if seq > latest_by_key.get(key, 0):
            latest_by_key[key] = seq
    broker = get_conversation_event_broker()
    for (family_id, conversation_id), seq in latest_by_key.items():
        broker.publish(family_id=family_id, conversation_id=conversation_id, sequence=seq)


def _on_session_after_rollback(session: Session) -> None:
    session.info.pop(_PENDING_KEY, None)


def schedule_broker_publish_on_commit(
    db: Session,
    *,
    family_id: str,
    conversation_id: str,
    sequence: int,
) -> None:
    """Queue a broker wakeup to fire ONLY AFTER `db` commits (never on rollback)."""
    if not db.info.get(_HOOKED_KEY):
        event.listen(db, "after_commit", _on_session_after_commit)
        event.listen(db, "after_rollback", _on_session_after_rollback)
        db.info[_HOOKED_KEY] = True
    pending: list[tuple[str, str, int]] = db.info.setdefault(_PENDING_KEY, [])
    pending.append((family_id, conversation_id, int(sequence)))
