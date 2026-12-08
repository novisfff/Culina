"""Process-shared bounded read-only concurrency pool & deterministic tool dispatcher (Spec §6.1)."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import logging
from threading import BoundedSemaphore, Lock
from time import perf_counter
from typing import Any

from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.services.ai_contracts.errors import (
    AIExecutionCancelled,
    ApprovalRequired,
    AutoExecutionBlockRequired,
    HumanInputRequired,
    ToolBudgetHardStop,
)
from app.ai.runtime.tooling import invoke_tool_handler, tool_error_message
from app.ai.tools.base import ToolDefinition
from app.core.config import get_settings
from app.services.ai_operations.execution_lease import ExecutionLeaseLost

logger = logging.getLogger(__name__)

_GLOBAL_SEMAPHORE_LOCK = Lock()
_GLOBAL_SEMAPHORE_LIMIT: int | None = None
_GLOBAL_READ_SEMAPHORE: BoundedSemaphore | None = None


def get_global_read_tool_semaphore(limit: int | None = None) -> BoundedSemaphore:
    """Return the process-wide bounded semaphore protecting DB connection headroom.

    When an explicit test override `limit` is passed that differs from the
    configured process-wide limit, returns a dedicated semaphore for that caller
    without replacing or weakening the shared global semaphore.
    """
    global _GLOBAL_SEMAPHORE_LIMIT, _GLOBAL_READ_SEMAPHORE
    configured_limit = max(1, int(get_settings().ai_read_tool_global_max_concurrency))
    if limit is not None and max(1, int(limit)) != configured_limit:
        return BoundedSemaphore(max(1, int(limit)))
    with _GLOBAL_SEMAPHORE_LOCK:
        if _GLOBAL_READ_SEMAPHORE is None or _GLOBAL_SEMAPHORE_LIMIT != configured_limit:
            _GLOBAL_READ_SEMAPHORE = BoundedSemaphore(configured_limit)
            _GLOBAL_SEMAPHORE_LIMIT = configured_limit
        return _GLOBAL_READ_SEMAPHORE


def is_sqlite_static_pool(bind_or_session: Any) -> bool:
    """Detect in-memory SQLite `StaticPool` where parallel sessions share one connection."""
    bind = bind_or_session.get_bind() if isinstance(bind_or_session, Session) else bind_or_session
    dialect_name = getattr(getattr(bind, "dialect", None), "name", None)
    pool = getattr(bind, "pool", None)
    return dialect_name == "sqlite" and isinstance(pool, StaticPool)


@dataclass(frozen=True, slots=True)
class ToolDispatchItem:
    call_id: str
    name: str
    model_name: str
    args: dict[str, Any]
    definition: ToolDefinition | None = None
    progress_event_id: str | None = None
    raw: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ToolDispatchResult:
    call_id: str
    name: str
    model_name: str
    args: dict[str, Any]
    output: dict[str, Any]
    status: str = "completed"
    error_code: str | None = None
    duration_ms: int = 0
    is_offloadable: bool = False


@dataclass(frozen=True, slots=True)
class ToolBatchOutcome:
    """Outcome of dispatching a batch of tool calls without losing completed prefix results."""

    results: list[ToolDispatchResult]
    interrupt: BaseException | None = None
    interrupt_item: ToolDispatchItem | None = None


class BoundedToolDispatcher:
    """Dispatches `parallel_safe` read calls concurrently under global+per-run caps,
    automatically degrading to serial on SQLite `StaticPool` and preserving exact
    original model `tool_call_id` order.
    """

    def __init__(
        self,
        *,
        serial_handler: Callable[..., dict[str, Any]],
        parallel_read_handler: Callable[[ToolDispatchItem], dict[str, Any]] | None = None,
        on_parallel_chunk_done: Callable[[list[ToolDispatchResult]], None] | None = None,
        db_bind: Any | None = None,
        global_max_concurrency: int | None = None,
        per_run_max_concurrency: int | None = None,
    ) -> None:
        settings = get_settings()
        self.serial_handler = serial_handler
        self.parallel_read_handler = parallel_read_handler
        self._on_parallel_chunk_done = on_parallel_chunk_done
        self.db_bind = db_bind
        self.global_max_concurrency = max(
            1,
            int(
                global_max_concurrency
                if global_max_concurrency is not None
                else settings.ai_read_tool_global_max_concurrency
            ),
        )
        self.per_run_max_concurrency = max(
            1,
            min(
                self.global_max_concurrency,
                int(
                    per_run_max_concurrency
                    if per_run_max_concurrency is not None
                    else settings.ai_read_tool_per_run_max_concurrency
                ),
            ),
        )
        self._semaphore = get_global_read_tool_semaphore(self.global_max_concurrency)

    def _can_parallelize(self, item: ToolDispatchItem) -> bool:
        if self.parallel_read_handler is None:
            return False
        if self.db_bind is not None and is_sqlite_static_pool(self.db_bind):
            return False
        if item.definition is None:
            return False
        return (
            item.definition.side_effect == "read"
            and item.definition.concurrency_mode == "parallel_safe"
        )

    def dispatch_batch(self, items: list[ToolDispatchItem]) -> list[ToolDispatchResult]:
        outcome = self.dispatch_batch_with_outcome(items)
        if outcome.interrupt is not None:
            raise outcome.interrupt
        return outcome.results

    def dispatch_batch_with_outcome(self, items: list[ToolDispatchItem]) -> ToolBatchOutcome:
        if not items:
            return ToolBatchOutcome(results=[])
        results: list[ToolDispatchResult] = []
        parallel_chunk: list[ToolDispatchItem] = []

        def _flush_parallel() -> ToolBatchOutcome | None:
            if not parallel_chunk:
                return None
            chunk = list(parallel_chunk)
            parallel_chunk.clear()
            if len(chunk) == 1:
                try:
                    single_res = self._run_single_parallel_read(chunk[0])
                    results.append(single_res)
                    if self._on_parallel_chunk_done is not None:
                        self._on_parallel_chunk_done([single_res])
                except (ApprovalRequired, HumanInputRequired, ToolBudgetHardStop) as exc:
                    return ToolBatchOutcome(results=results, interrupt=exc, interrupt_item=chunk[0])
                return None
            chunk_outcome = self._run_parallel_chunk(chunk)
            results.extend(chunk_outcome.results)
            if chunk_outcome.results and self._on_parallel_chunk_done is not None:
                self._on_parallel_chunk_done(chunk_outcome.results)
            if chunk_outcome.interrupt is not None:
                return ToolBatchOutcome(
                    results=results,
                    interrupt=chunk_outcome.interrupt,
                    interrupt_item=chunk_outcome.interrupt_item,
                )
            return None

        for item in items:
            if self._can_parallelize(item):
                parallel_chunk.append(item)
            else:
                interrupted = _flush_parallel()
                if interrupted is not None:
                    return interrupted
                try:
                    results.append(self._run_serial(item))
                except (ApprovalRequired, HumanInputRequired, ToolBudgetHardStop) as exc:
                    return ToolBatchOutcome(results=results, interrupt=exc, interrupt_item=item)
        interrupted = _flush_parallel()
        if interrupted is not None:
            return interrupted
        return ToolBatchOutcome(results=results)

    def _run_single_parallel_read(self, item: ToolDispatchItem) -> ToolDispatchResult:
        """Execute a single `parallel_safe` read call under the process-wide read semaphore."""
        assert self.parallel_read_handler is not None
        started = perf_counter()
        with self._semaphore:
            try:
                output = self.parallel_read_handler(item)
                return self._build_result(item, output, started)
            except (AIExecutionCancelled, ExecutionLeaseLost, ToolBudgetHardStop):
                raise
            except Exception as exc:
                logger.warning(
                    "BoundedToolDispatcher single parallel read failed call_id=%s tool=%s error=%s",
                    item.call_id,
                    item.name,
                    exc,
                    exc_info=True,
                )
                return self._build_result(item, tool_error_message(item.name, exc), started, failed=True)

    def _run_serial(self, item: ToolDispatchItem) -> ToolDispatchResult:
        started = perf_counter()
        try:
            output = invoke_tool_handler(
                self.serial_handler,
                item.name,
                item.args,
                item.progress_event_id,
                item.call_id,
            )
            return self._build_result(item, output, started)
        except (
            AIExecutionCancelled,
            ApprovalRequired,
            AutoExecutionBlockRequired,
            ExecutionLeaseLost,
            HumanInputRequired,
            ToolBudgetHardStop,
        ):
            raise
        except Exception as exc:
            logger.warning(
                "BoundedToolDispatcher serial tool failed call_id=%s tool=%s error=%s",
                item.call_id,
                item.name,
                exc,
                exc_info=True,
            )
            return self._build_result(item, tool_error_message(item.name, exc), started, failed=True)

    def _run_parallel_chunk(self, chunk: list[ToolDispatchItem]) -> ToolBatchOutcome:
        assert self.parallel_read_handler is not None
        handler = self.parallel_read_handler
        worker_count = min(self.per_run_max_concurrency, self.global_max_concurrency, len(chunk))

        def _execute_one(item: ToolDispatchItem) -> ToolDispatchResult:
            started = perf_counter()
            with self._semaphore:
                try:
                    output = handler(item)
                    return self._build_result(item, output, started)
                except (AIExecutionCancelled, ExecutionLeaseLost, ToolBudgetHardStop):
                    raise
                except Exception as exc:
                    logger.warning(
                        "BoundedToolDispatcher parallel read failed call_id=%s tool=%s error=%s",
                        item.call_id,
                        item.name,
                        exc,
                        exc_info=True,
                    )
                    return self._build_result(item, tool_error_message(item.name, exc), started, failed=True)

        # Preserve exact model `tool_call_id` order regardless of completion order.
        # On interrupt, cancel unstarted futures and still record any sibling
        # future that already completed normally instead of mislabeling it skipped.
        ordered_results: list[ToolDispatchResult] = []
        interrupt_exc: BaseException | None = None
        interrupt_item: ToolDispatchItem | None = None
        with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="ai-read-tool") as executor:
            pairs = [(item, executor.submit(_execute_one, item)) for item in chunk]
            for idx, (item, future) in enumerate(pairs):
                if interrupt_exc is not None and future.cancelled():
                    continue
                try:
                    result = future.result()
                except (AIExecutionCancelled, ExecutionLeaseLost):
                    for _rem_item, rem_future in pairs[idx + 1 :]:
                        rem_future.cancel()
                    raise
                except (ApprovalRequired, HumanInputRequired, ToolBudgetHardStop) as exc:
                    if interrupt_exc is None:
                        interrupt_exc = exc
                        interrupt_item = item
                        for _rem_item, rem_future in pairs[idx + 1 :]:
                            rem_future.cancel()
                    continue
                except Exception:
                    if future.cancelled():
                        continue
                    raise
                ordered_results.append(result)
        return ToolBatchOutcome(
            results=ordered_results,
            interrupt=interrupt_exc,
            interrupt_item=interrupt_item,
        )

    @staticmethod
    def _build_result(
        item: ToolDispatchItem,
        output: dict[str, Any],
        started: float,
        *,
        failed: bool = False,
    ) -> ToolDispatchResult:
        duration_ms = int((perf_counter() - started) * 1000)
        is_failed = failed or (isinstance(output, dict) and output.get("status") == "failed")
        error_code = (
            str(output.get("code") or "") or None
            if isinstance(output, dict) and (is_failed or "error" in output)
            else None
        )
        is_read = item.definition is not None and item.definition.side_effect == "read"
        has_error = isinstance(output, dict) and bool(output.get("error"))
        return ToolDispatchResult(
            call_id=item.call_id,
            name=item.name,
            model_name=item.model_name,
            args=item.args,
            output=output if isinstance(output, dict) else {"value": output},
            status="failed" if is_failed else "completed",
            error_code=error_code,
            duration_ms=duration_ms,
            is_offloadable=bool(
                is_read
                and not is_failed
                and not has_error
                and item.name != "workspace.read_tape_entry"
            ),
        )
