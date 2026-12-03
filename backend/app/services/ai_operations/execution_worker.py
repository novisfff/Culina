from __future__ import annotations

import logging
from threading import Event, Thread
from time import monotonic

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.services.ai_operations.observability_retention import prune_expired_ai_observability
from app.services.ai_operations.run_recovery import recover_expired_runs

logger = logging.getLogger(__name__)
_PRUNE_INTERVAL_SECONDS = 3600.0


class RunRecoveryWorker:
    def __init__(self, *, session_factory=SessionLocal, prune_interval_seconds: float = _PRUNE_INTERVAL_SECONDS):
        self._session_factory = session_factory
        self._prune_interval_seconds = max(1.0, float(prune_interval_seconds))
        self._last_prune_monotonic: float | None = None
        self._stop = Event()
        self._thread: Thread | None = None

    def run_once(self) -> int:
        with self._session_factory() as db:
            recovered = recover_expired_runs(db)
        now_mono = monotonic()
        if (
            self._last_prune_monotonic is None
            or (now_mono - self._last_prune_monotonic) >= self._prune_interval_seconds
        ):
            self._last_prune_monotonic = now_mono
            try:
                with self._session_factory() as prune_db:
                    prune_expired_ai_observability(prune_db)
            except Exception:
                logger.exception("AI observability retention pruning failed")
        return recovered

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:
                logger.exception("AI Run recovery scan failed")
            self._stop.wait(get_settings().ai_run_recovery_interval_seconds)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = Thread(target=self._loop, name="ai-run-recovery", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
