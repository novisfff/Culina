"""Execution lifetime belongs to the worker, never to the SSE subscriber."""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
import logging
from threading import Event, Lock, Thread
from time import monotonic

from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.config import get_settings
from app.models.domain import AIAgentRun, AIRunExecutionLease
from app.services.ai_contracts.resume_claims import current_stream_resume_claim
from app.services.ai_contracts.run_status import WAITING_APPROVAL, WAITING_INPUT
from app.services.ai_operations.execution_lease import (
    ExecutionFence,
    ExecutionLease,
    ExecutionLeaseLost,
    claim_execution,
    is_lock_contention,
    release_execution,
    renew_execution,
    shared_sqlite_lock,
)

logger = logging.getLogger(__name__)


@dataclass
class _HeartbeatEntry:
    lease: ExecutionLease
    bind: object
    interval_seconds: float
    lease_seconds: float
    next_due: float
    last_renewed_at: float


class RunHeartbeatManager:
    """Process-wide single daemon thread renewing all active AI run leases.

    Replaces one OS thread per active stream with a single scheduler that groups
    due leases by Engine/bind and reuses one short-lived Session per tick.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._wakeup = Event()
        self._entries: dict[tuple[str, str], _HeartbeatEntry] = {}
        self._thread: Thread | None = None

    def register(
        self,
        *,
        lease: ExecutionLease,
        bind: object,
        interval_seconds: float | None = None,
        lease_seconds: float | None = None,
    ) -> None:
        settings = get_settings()
        interval = max(1.0, float(interval_seconds if interval_seconds is not None else settings.ai_run_heartbeat_seconds))
        ttl = max(1.0, float(lease_seconds if lease_seconds is not None else settings.ai_run_lease_seconds))
        now = monotonic()
        key = (lease.family_id, lease.run_id)
        entry = _HeartbeatEntry(
            lease=lease,
            bind=bind,
            interval_seconds=interval,
            lease_seconds=ttl,
            next_due=now + interval,
            last_renewed_at=now,
        )
        with self._lock:
            self._entries[key] = entry
            if self._thread is None or not self._thread.is_alive():
                self._thread = Thread(
                    target=self._loop,
                    name="ai-run-heartbeat-manager",
                    daemon=True,
                )
                self._thread.start()
        self._wakeup.set()

    def unregister(self, lease: ExecutionLease) -> None:
        key = (lease.family_id, lease.run_id)
        with self._lock:
            current = self._entries.get(key)
            if current is not None and current.lease == lease:
                self._entries.pop(key, None)

    def _unregister_if_expired(self, entry: _HeartbeatEntry) -> None:
        if (monotonic() - entry.last_renewed_at) >= entry.lease_seconds:
            self.unregister(entry.lease)

    def active_count(self) -> int:
        with self._lock:
            return len(self._entries)

    def _next_wait_seconds(self) -> float:
        with self._lock:
            if not self._entries:
                return 5.0
            now = monotonic()
            soonest = min(entry.next_due - now for entry in self._entries.values())
            return max(0.05, min(soonest, 5.0))

    def _collect_due(self) -> list[_HeartbeatEntry]:
        now = monotonic()
        due: list[_HeartbeatEntry] = []
        with self._lock:
            for entry in self._entries.values():
                if entry.next_due <= now:
                    entry.next_due = now + entry.interval_seconds
                    due.append(entry)
        return due

    def _renew_due_entries(self, due: list[_HeartbeatEntry]) -> None:
        by_bind: dict[int, tuple[object, list[_HeartbeatEntry]]] = {}
        for entry in due:
            bind_key = id(entry.bind)
            if bind_key not in by_bind:
                by_bind[bind_key] = (entry.bind, [])
            by_bind[bind_key][1].append(entry)

        for bind, entries in by_bind.values():
            try:
                with Session(bind=bind, expire_on_commit=False) as db:
                    for entry in entries:
                        try:
                            renewed = renew_execution(db, entry.lease)
                            if renewed:
                                db.commit()
                                entry.last_renewed_at = monotonic()
                            else:
                                db.rollback()
                                self.unregister(entry.lease)
                        except OperationalError as exc:
                            db.rollback()
                            self._unregister_if_expired(entry)
                            if not is_lock_contention(exc):
                                logger.warning("AI Run heartbeat unavailable run_id=%s", entry.lease.run_id)
                        except Exception:
                            db.rollback()
                            self._unregister_if_expired(entry)
                            logger.exception("AI Run heartbeat failed run_id=%s", entry.lease.run_id)
            except Exception:
                for entry in entries:
                    self._unregister_if_expired(entry)
                logger.exception("AI Run heartbeat session failed count=%s", len(entries))

    def _loop(self) -> None:
        while True:
            wait_seconds = self._next_wait_seconds()
            self._wakeup.wait(wait_seconds)
            self._wakeup.clear()
            due = self._collect_due()
            if due:
                self._renew_due_entries(due)


_process_heartbeat_manager = RunHeartbeatManager()


def get_run_heartbeat_manager() -> RunHeartbeatManager:
    return _process_heartbeat_manager


class RunExecutionScope:
    def __init__(self, db: Session, *, family_id: str, run_id: str, resume_token: str | None = None):
        self.db = db
        self.family_id, self.run_id, self.resume_token = family_id, run_id, resume_token
        self.lease: ExecutionLease | None = None
        self.fence: ExecutionFence | None = None
        self._heartbeat_registered = False
        self._release_lease_on_failure = False

    def mark_safe_failure_lease_release(self) -> None:
        self._release_lease_on_failure = True

    def _can_safely_release_after_failure(self) -> bool:
        if self.lease is None:
            return False
        lease_row = self.db.scalar(
            select(AIRunExecutionLease)
            .where(
                AIRunExecutionLease.run_id == self.lease.run_id,
                AIRunExecutionLease.family_id == self.lease.family_id,
                AIRunExecutionLease.worker_id == self.lease.worker_id,
                AIRunExecutionLease.fencing_token == self.lease.fencing_token,
            )
            .execution_options(populate_existing=True)
        )
        if lease_row is None or lease_row.provider_started:
            return False
        run_row = self.db.scalar(
            select(AIAgentRun)
            .where(
                AIAgentRun.id == self.run_id,
                AIAgentRun.family_id == self.family_id,
            )
            .execution_options(populate_existing=True)
        )
        if run_row is None or run_row.status not in {WAITING_APPROVAL, WAITING_INPUT}:
            return False
        return current_stream_resume_claim(run_row) is None

    def start(self) -> None:
        try:
            with shared_sqlite_lock(self.db) or nullcontext():
                self.lease = claim_execution(self.db, family_id=self.family_id, run_id=self.run_id, resume_token=self.resume_token)
                self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        self.fence = ExecutionFence(self.db, self.lease)
        self.fence.install()
        # In-memory SQLite fixtures share ONE physical connection across Sessions.
        # Never let a background heartbeat commit another Session's transaction.
        bind = self.db.get_bind()
        if not (bind.dialect.name == "sqlite" and isinstance(bind.pool, StaticPool)):
            _process_heartbeat_manager.register(lease=self.lease, bind=bind)
            self._heartbeat_registered = True

    def before_dispatch(self) -> None:
        if self.fence is None or self.lease is None:
            raise ExecutionLeaseLost("执行者未领取任务")
        # Called only at provider boundaries, never within a domain commit.
        # Finish the preceding trace/tool phase before waiting on the network.
        self.fence.check(force=True)
        self.db.execute(update(AIRunExecutionLease).where(
            AIRunExecutionLease.run_id == self.run_id,
            AIRunExecutionLease.family_id == self.family_id,
            AIRunExecutionLease.worker_id == self.lease.worker_id,
            AIRunExecutionLease.fencing_token == self.lease.fencing_token,
        ).values(provider_started=True))
        self.db.commit()

    def close(self, *, failed: bool = False, release_lease: bool = False) -> None:
        if self._heartbeat_registered and self.lease is not None:
            _process_heartbeat_manager.unregister(self.lease)
            self._heartbeat_registered = False
        try:
            if not failed and self.fence is not None:
                self.db.commit()
            else:
                self.db.rollback()
        except BaseException:
            self.db.rollback()
            raise
        finally:
            if self.fence is not None:
                self.fence.remove()
        # On failure keep ownership until expiry unless a pre-commit client/validation
        # rejection explicitly requested release AND DB re-verification confirms
        # provider never started, run stayed waiting, and _streamResumeClaim is cleared.
        if self.lease is not None:
            if not failed:
                with shared_sqlite_lock(self.db) or nullcontext():
                    release_execution(self.db, self.lease)
                    self.db.commit()
            elif release_lease or self._release_lease_on_failure:
                with shared_sqlite_lock(self.db) or nullcontext():
                    if self._can_safely_release_after_failure():
                        release_execution(self.db, self.lease)
                        self.db.commit()
                    else:
                        self.db.rollback()
