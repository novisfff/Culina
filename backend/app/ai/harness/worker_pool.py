"""Bounded background worker pool for AI runs (Spec §4.4).

Replaces unbounded raw `Thread(daemon=True)` creation in the runner so worker
concurrency matches the lightweight deployment DB connection pool budget and
drains cleanly inside FastAPI `lifespan`.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
import logging
from threading import Lock
from typing import Any, TypeVar

from app.core.config import get_settings

logger = logging.getLogger(__name__)
_T = TypeVar("_T")


class AIRunWorkerPool:
    def __init__(self, *, max_workers: int | None = None, max_queued: int | None = None) -> None:
        resolved = max(1, int(max_workers if max_workers is not None else get_settings().ai_worker_max_concurrency))
        self.max_workers = resolved
        self.max_queued = resolved * 2 if max_queued is None else max(0, int(max_queued))
        self.max_pending = self.max_workers + self.max_queued
        self._lock = Lock()
        self._executor: ThreadPoolExecutor | None = ThreadPoolExecutor(
            max_workers=resolved,
            thread_name_prefix="ai-run-worker",
        )
        self._active_count = 0
        self._stopped = False

    @property
    def active_count(self) -> int:
        with self._lock:
            return self._active_count

    @property
    def is_stopped(self) -> bool:
        with self._lock:
            return self._stopped

    def submit(self, fn: Callable[..., _T], *args: Any, **kwargs: Any) -> Future[_T]:
        with self._lock:
            if self._stopped or self._executor is None:
                raise RuntimeError("ai_run_worker_pool_stopped")
            if self._active_count >= self.max_pending:
                raise RuntimeError("ai_run_worker_pool_saturated")
            self._active_count += 1
            executor = self._executor

        released = False

        def _release_slot() -> None:
            nonlocal released
            with self._lock:
                if released:
                    return
                released = True
                self._active_count = max(0, self._active_count - 1)

        def _wrapped() -> _T:
            try:
                return fn(*args, **kwargs)
            finally:
                _release_slot()

        try:
            future = executor.submit(_wrapped)
        except Exception:
            _release_slot()
            raise
        # Ensure cancelled queued futures (via `shutdown(cancel_futures=True)`)
        # still release their admission slot even when `_wrapped` never executes.
        future.add_done_callback(lambda _f: _release_slot())
        return future

    def shutdown(self, *, wait: bool = True, cancel_futures: bool = False) -> None:
        with self._lock:
            self._stopped = True
            executor = self._executor
            self._executor = None
        if executor is not None:
            executor.shutdown(wait=wait, cancel_futures=cancel_futures)
            logger.info("AI run worker pool stopped max_workers=%s", self.max_workers)


_POOL_LOCK = Lock()
_WORKER_POOL: AIRunWorkerPool | None = None
_SHUTTING_DOWN = False


def start_ai_run_worker_pool(*, max_workers: int | None = None) -> AIRunWorkerPool:
    global _WORKER_POOL, _SHUTTING_DOWN
    with _POOL_LOCK:
        _SHUTTING_DOWN = False
        if _WORKER_POOL is None or _WORKER_POOL.is_stopped:
            _WORKER_POOL = AIRunWorkerPool(max_workers=max_workers)
            logger.info("AI run worker pool started max_workers=%s", _WORKER_POOL.max_workers)
        return _WORKER_POOL


def get_ai_run_worker_pool() -> AIRunWorkerPool:
    global _WORKER_POOL
    with _POOL_LOCK:
        if _SHUTTING_DOWN:
            raise RuntimeError("ai_run_worker_pool_shutting_down")
        if _WORKER_POOL is None or _WORKER_POOL.is_stopped:
            _WORKER_POOL = AIRunWorkerPool()
            logger.info("AI run worker pool started max_workers=%s", _WORKER_POOL.max_workers)
        return _WORKER_POOL


def shutdown_ai_run_worker_pool(*, wait: bool = True, cancel_futures: bool = True) -> None:
    global _WORKER_POOL, _SHUTTING_DOWN
    with _POOL_LOCK:
        _SHUTTING_DOWN = True
        pool = _WORKER_POOL
        _WORKER_POOL = None
    try:
        if pool is not None:
            pool.shutdown(wait=wait, cancel_futures=cancel_futures)
    finally:
        with _POOL_LOCK:
            _SHUTTING_DOWN = False
