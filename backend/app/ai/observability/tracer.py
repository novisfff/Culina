from __future__ import annotations

import logging
from threading import Lock
from time import perf_counter
from typing import Any

from sqlalchemy.orm import Session

from app.ai.observability import error_codes
from app.ai.observability.redaction import redact_for_trace
from app.core.config import get_settings
from app.core.utils import create_id, utcnow
from app.models.domain import AIRunTraceSpan
from app.services.ai_operations.execution_lease import ExecutionLeaseLost, inherited_execution_fence

logger = logging.getLogger(__name__)

# High-frequency non-critical spans that can be buffered and flushed in batches
# while inside an enclosing critical span (e.g. `run` or `orchestrator_round`)
# or when `buffered=True` is explicitly enabled.
BUFFERED_NON_CRITICAL_SPAN_TYPES = frozenset(
    {
        "tool_call",
        "skill_injection",
        "progress",
        "tool_preview",
        "context_assembly",
    }
)

CRITICAL_FLUSH_SPAN_TYPES = frozenset(
    {
        "run",
        "orchestrator_round",
        "approval",
        "auto_execution",
        "error",
    }
)


class TraceSpanContext:
    def __init__(
        self,
        tracer: "AIRunTracer",
        span: AIRunTraceSpan | None,
        *,
        started_perf: float,
        buffered: bool = False,
        is_critical: bool = False,
    ) -> None:
        self.tracer = tracer
        self.span = span
        self.started_perf = started_perf
        self._buffered = buffered
        self._is_critical = is_critical
        self._finished = False

    @property
    def span_id(self) -> str | None:
        return self.span.span_id if self.span is not None else None

    def set_output_summary(self, output_summary: dict[str, Any]) -> None:
        if self.span is None:
            return
        self.tracer._safe_update(self.span, buffered=self._buffered, output_summary=output_summary)

    def set_payload(self, payload: dict[str, Any]) -> None:
        if self.span is None:
            return
        self.tracer._safe_update(self.span, buffered=self._buffered, payload=payload)

    def finish(
        self,
        *,
        status: str | None = "completed",
        output_summary: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        exception_type: str | None = None,
    ) -> None:
        if self.span is None:
            return
        if self._finished:
            return
        self._finished = True
        ended_at = utcnow()
        update: dict[str, Any] = {
            "status": self.tracer._terminal_status(status),
            "ended_at": ended_at,
            "duration_ms": int((perf_counter() - self.started_perf) * 1000),
            "error_code": error_code,
            "error_message": error_message,
            "exception_type": exception_type,
        }
        if output_summary is not None:
            update["output_summary"] = output_summary
        if self._buffered:
            self.tracer._finish_buffered_span(self.span, **update)
        else:
            self.tracer._safe_update(self.span, buffered=False, **update)
            self.tracer._emit_otel_span(self.span)
            if self._is_critical:
                self.tracer._on_critical_span_finished()

    def __enter__(self) -> "TraceSpanContext":
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, _tb: Any) -> bool:
        if exc is None:
            self.finish()
            return False
        error_code = self.tracer.error_code_for_exception(exc)
        self.finish(
            status="failed",
            error_code=error_code,
            error_message=str(exc),
            exception_type=exc_type.__name__ if exc_type is not None else type(exc).__name__,
        )
        return False


class AIRunTracer:
    def __init__(
        self,
        *,
        db: Session,
        family_id: str,
        run_id: str,
        conversation_id: str | None,
        user_id: str | None = None,
        trace_id: str | None = None,
        durable_writes: bool = False,
        batch_size: int | None = None,
        buffered: bool | None = None,
        otel_exporter: Any | None = None,
    ) -> None:
        settings = get_settings()
        self.enabled = bool(getattr(settings, "ai_trace_enabled", True))
        self.db = db
        self.family_id = family_id
        self.run_id = run_id
        self.conversation_id = conversation_id
        self.user_id = user_id
        self.trace_id = trace_id or create_id("ai_trace")
        del durable_writes
        self.durable_writes = True
        self.payload_mode = str(getattr(settings, "ai_trace_payload_mode", "redacted") or "redacted")
        self.capture_image_bytes = bool(getattr(settings, "ai_trace_capture_image_bytes", False))
        self.max_request_bytes = int(getattr(settings, "ai_trace_max_request_bytes", 1024 * 1024) or 1024 * 1024)
        self.max_response_bytes = int(getattr(settings, "ai_trace_max_response_bytes", 1024 * 1024) or 1024 * 1024)
        self.batch_size = max(
            1,
            int(batch_size if batch_size is not None else getattr(settings, "ai_trace_batch_size", 8) or 8),
        )
        self._explicit_buffered = buffered
        self._otel_exporter = otel_exporter
        self._otel_enabled_at_init = bool(getattr(settings, "ai_otel_enabled", False))
        self._otel_lock = Lock()
        self._flush_lock = Lock()
        self._buffer_lock = Lock()
        self._ready_buffered_spans: list[AIRunTraceSpan] = []
        self._active_critical_depth = 0
        self.durable_commit_count = 0

    def _should_buffer(self, span_type: str) -> bool:
        if self.batch_size <= 1:
            return False
        if span_type not in BUFFERED_NON_CRITICAL_SPAN_TYPES:
            return False
        if self._explicit_buffered is not None:
            return bool(self._explicit_buffered)
        return self._active_critical_depth > 0

    def start_span(
        self,
        span_type: str,
        name: str,
        *,
        parent_span_id: str | None = None,
        round_index: int | None = None,
        attempt_index: int | None = None,
        input_summary: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> TraceSpanContext:
        started_perf = perf_counter()
        if not self.enabled:
            return TraceSpanContext(self, None, started_perf=started_perf)
        is_critical = span_type in CRITICAL_FLUSH_SPAN_TYPES
        buffered = self._should_buffer(span_type)
        try:
            span_id = create_id("ai_span")
            span = AIRunTraceSpan(
                id=span_id,
                family_id=self.family_id,
                run_id=self.run_id,
                conversation_id=self.conversation_id,
                trace_id=self.trace_id,
                span_id=span_id,
                parent_span_id=parent_span_id,
                span_type=span_type,
                name=name[:120],
                status="running",
                round_index=round_index,
                attempt_index=attempt_index,
                started_at=utcnow(),
                input_summary=self._clean_payload(input_summary or {}, max_bytes=self.max_request_bytes),
                output_summary={},
                payload=self._clean_payload(payload or {}, max_bytes=self.max_request_bytes),
                created_by=self.user_id,
            )
            if not buffered:
                self._commit_durable_span(span)
                if is_critical:
                    with self._buffer_lock:
                        self._active_critical_depth += 1
        except Exception:
            logger.exception(
                "AI trace span start failed run_id=%s trace_id=%s span_type=%s name=%s",
                self.run_id,
                self.trace_id,
                span_type,
                name,
            )
            return TraceSpanContext(self, None, started_perf=started_perf)
        return TraceSpanContext(
            self,
            span,
            started_perf=started_perf,
            buffered=buffered,
            is_critical=is_critical,
        )

    def record_event(
        self,
        span_type: str,
        name: str,
        *,
        status: str | None = "completed",
        parent_span_id: str | None = None,
        round_index: int | None = None,
        attempt_index: int | None = None,
        payload: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        with self.start_span(
            span_type,
            name,
            parent_span_id=parent_span_id,
            round_index=round_index,
            attempt_index=attempt_index,
            payload=payload,
        ) as span:
            span.finish(status=status, error_code=error_code, error_message=error_message)

    def flush(self) -> int:
        """Flush all buffered non-critical spans in one short fenced durable transaction.

        Serialized with `_flush_lock` (lock order: `_flush_lock -> _buffer_lock`)
        so concurrent callers never attach the same ORM objects to two sessions.
        Only removes spans from the in-memory buffer AFTER the durable commit
        succeeds so transient DB failures can retry on subsequent flushes.
        """
        with self._flush_lock:
            with self._buffer_lock:
                if not self._ready_buffered_spans:
                    return 0
                batch = list(self._ready_buffered_spans)
            try:
                self._commit_durable_span_batch(batch)
            except ExecutionLeaseLost:
                # Drop stale buffered spans belonging to a lost lease; do not retry.
                with self._buffer_lock:
                    flushed_ids = {id(span) for span in batch}
                    self._ready_buffered_spans = [
                        span for span in self._ready_buffered_spans if id(span) not in flushed_ids
                    ]
                logger.warning(
                    "AI trace batch flush aborted by ExecutionLeaseLost run_id=%s trace_id=%s batch_size=%s",
                    self.run_id,
                    self.trace_id,
                    len(batch),
                )
                return 0
            except Exception:
                logger.exception(
                    "AI trace batch flush failed run_id=%s trace_id=%s batch_size=%s",
                    self.run_id,
                    self.trace_id,
                    len(batch),
                )
                return 0
            with self._buffer_lock:
                flushed_ids = {id(span) for span in batch}
                self._ready_buffered_spans = [
                    span for span in self._ready_buffered_spans if id(span) not in flushed_ids
                ]
            return len(batch)

    def _emit_otel_span(self, span: AIRunTraceSpan) -> None:
        try:
            exporter = self._otel_exporter
            if exporter is None:
                if not self._otel_enabled_at_init and not bool(getattr(get_settings(), "ai_otel_enabled", False)):
                    return
                with self._otel_lock:
                    exporter = self._otel_exporter
                    if exporter is None:
                        from app.ai.observability.otel import OtelGenAIExporter

                        exporter = OtelGenAIExporter()
                        self._otel_exporter = exporter
            exporter.export_span(span)
        except Exception:
            logger.warning(
                "AI tracer OTel emission failed (fail-open) run_id=%s span_id=%s",
                self.run_id,
                getattr(span, "span_id", None),
                exc_info=True,
            )

    def _finish_buffered_span(self, span: AIRunTraceSpan, **values: Any) -> None:
        self._safe_update(span, buffered=True, **values)
        self._emit_otel_span(span)
        should_flush = False
        with self._buffer_lock:
            self._ready_buffered_spans.append(span)
            if len(self._ready_buffered_spans) >= self.batch_size:
                should_flush = True
        if should_flush:
            self.flush()

    def _on_critical_span_finished(self) -> None:
        with self._buffer_lock:
            self._active_critical_depth = max(0, self._active_critical_depth - 1)
        self.flush()

    def child(self, *, run_id: str | None = None, conversation_id: str | None = None) -> "AIRunTracer":
        return AIRunTracer(
            db=self.db,
            family_id=self.family_id,
            run_id=run_id or self.run_id,
            conversation_id=conversation_id if conversation_id is not None else self.conversation_id,
            user_id=self.user_id,
            trace_id=self.trace_id,
            durable_writes=self.durable_writes,
            batch_size=self.batch_size,
            buffered=self._explicit_buffered,
            otel_exporter=self._otel_exporter,
        )

    def error_code_for_exception(self, exc: BaseException) -> str:
        if exc.__class__.__name__ == "AIExecutionCancelled":
            return error_codes.CANCELLED
        return error_codes.UNEXPECTED_ERROR

    def _clean_payload(self, value: Any, *, max_bytes: int) -> Any:
        return redact_for_trace(
            value,
            payload_mode=self.payload_mode,
            max_bytes=max_bytes,
            capture_image_bytes=self.capture_image_bytes,
        )

    def _terminal_status(self, status: str | None) -> str:
        normalized = str(status or "").strip()
        return normalized or "completed"

    def _safe_update(self, span: AIRunTraceSpan, *, buffered: bool = False, **values: Any) -> None:
        try:
            cleaned_values: dict[str, Any] = {}
            for key, value in values.items():
                if key in {"input_summary", "payload"}:
                    value = self._clean_payload(value, max_bytes=self.max_request_bytes)
                elif key == "output_summary":
                    value = self._clean_payload(value, max_bytes=self.max_response_bytes)
                cleaned_values[key] = value
                setattr(span, key, value)
            if cleaned_values and not buffered:
                self._commit_durable_update(span.id, cleaned_values)
        except Exception:
            logger.exception(
                "AI trace span update failed run_id=%s trace_id=%s span_id=%s",
                self.run_id,
                self.trace_id,
                getattr(span, "span_id", None),
            )

    def _new_durable_session(self) -> Session:
        return Session(
            bind=self.db.get_bind(),
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            future=True,
        )

    def _verify_or_fence_durable_session(self, durable_db: Session):
        """Prevent MySQL InnoDB self-deadlock when the source session already locks the lease row.

        When the same worker thread's outer session (`self.db`) holds an active
        InnoDB X-lock on `ai_run_execution_leases(run_id)`, opening a second
        connection (`durable_db`) and running `SELECT ... FOR UPDATE` on the
        same row deadlocks against `self.db` until `innodb_lock_wait_timeout`.
        Instead, verify ownership on `self.db` (reusing its X-lock) both before
        writing AND via a `before_commit` hook on `durable_db` so slow writes
        crossing lease expiry still fail closed without re-locking on a second
        connection. Outside an outer lock, install full `inherited_execution_fence`.
        """
        from contextlib import contextmanager
        from sqlalchemy import event

        source_fence = self.db.info.get("ai_execution_fence")
        if source_fence is not None and getattr(source_fence, "holds_active_tx_lock", False):
            @contextmanager
            def _outer_fence_guard():
                source_fence.check(force=False)

                def _recheck_before_commit(_session: Session) -> None:
                    source_fence.check(force=False)

                event.listen(durable_db, "before_commit", _recheck_before_commit)
                try:
                    yield
                finally:
                    event.remove(durable_db, "before_commit", _recheck_before_commit)

            return _outer_fence_guard()
        return inherited_execution_fence(self.db, durable_db)

    def _commit_durable_span(self, span: AIRunTraceSpan) -> None:
        self._commit_durable_span_batch([span])

    def _commit_durable_span_batch(self, spans: list[AIRunTraceSpan]) -> None:
        if not spans:
            return
        durable_db = self._new_durable_session()
        try:
            with self._verify_or_fence_durable_session(durable_db):
                durable_db.add_all(spans)
                durable_db.commit()
                self.durable_commit_count += 1
        except ExecutionLeaseLost:
            durable_db.rollback()
            raise
        except Exception:
            durable_db.rollback()
            raise
        finally:
            durable_db.close()

    def _commit_durable_update(self, span_id: str, values: dict[str, Any]) -> None:
        durable_db = self._new_durable_session()
        try:
            with self._verify_or_fence_durable_session(durable_db):
                durable_span = durable_db.get(AIRunTraceSpan, span_id)
                if durable_span is None:
                    return
                for key, value in values.items():
                    setattr(durable_span, key, value)
                durable_db.commit()
                self.durable_commit_count += 1
        except ExecutionLeaseLost:
            durable_db.rollback()
            raise
        except Exception:
            durable_db.rollback()
            raise
        finally:
            durable_db.close()
