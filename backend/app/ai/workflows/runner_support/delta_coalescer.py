from __future__ import annotations

from collections.abc import Callable
from time import perf_counter
from typing import Any


DEFAULT_DELTA_FLUSH_INTERVAL_SECONDS = 0.15
DEFAULT_DELTA_MAX_BUFFERED_CHARS = 64


class TextDeltaCoalescer:
    """Coalesce rapid token-level message_delta chunks before DB commit & SSE emit.

    Preserves the canonical commit-before-SSE timeline invariant:
    - The first non-empty delta for each (message_id, part_id) flushes immediately
      so TTFT is unaffected.
    - Subsequent deltas accumulate in memory and flush once the time window,
      character threshold, or paragraph break is reached.
    - Any non-delta event, part switch, draft publish, node completion, or idle
      stream tick acts as a strict order barrier that flushes pending text first.
    """

    def __init__(
        self,
        *,
        persist_and_emit: Callable[[dict[str, Any]], None],
        flush_interval_seconds: float = DEFAULT_DELTA_FLUSH_INTERVAL_SECONDS,
        max_buffered_chars: int = DEFAULT_DELTA_MAX_BUFFERED_CHARS,
        clock: Callable[[], float] = perf_counter,
    ) -> None:
        self._persist_and_emit = persist_and_emit
        self._flush_interval_seconds = max(0.0, float(flush_interval_seconds))
        self._max_buffered_chars = max(1, int(max_buffered_chars))
        self._clock = clock
        self._seen_part_keys: set[tuple[str, str]] = set()
        self._pending_key: tuple[str, str] | None = None
        self._pending_template: dict[str, Any] | None = None
        self._pending_chunks: list[str] = []
        self._pending_chars = 0
        self._last_flush_at = 0.0

    @property
    def has_pending(self) -> bool:
        return bool(self._pending_chunks)

    def push(self, data: dict[str, Any]) -> None:
        delta = str(data.get("delta") or "")
        if not delta:
            self._persist_and_emit(data)
            return
        key = (str(data.get("message_id") or ""), str(data.get("part_id") or ""))
        if self._pending_key is not None and self._pending_key != key:
            self.flush()
        if key not in self._seen_part_keys:
            self._seen_part_keys.add(key)
            self._last_flush_at = self._clock()
            self._persist_and_emit(data)
            return
        self._pending_key = key
        self._pending_template = data
        self._pending_chunks.append(delta)
        self._pending_chars += len(delta)
        now = self._clock()
        if (
            self._pending_chars >= self._max_buffered_chars
            or "\n\n" in delta
            or (now - self._last_flush_at) >= self._flush_interval_seconds
        ):
            self.flush()

    def flush(self) -> bool:
        if not self._pending_chunks or self._pending_template is None:
            return False
        combined = "".join(self._pending_chunks)
        payload = {**self._pending_template, "delta": combined}
        self._pending_key = None
        self._pending_template = None
        self._pending_chunks.clear()
        self._pending_chars = 0
        self._last_flush_at = self._clock()
        self._persist_and_emit(payload)
        return True

    def flush_if_due(self) -> bool:
        if not self._pending_chunks:
            return False
        if (self._clock() - self._last_flush_at) >= self._flush_interval_seconds:
            return self.flush()
        return False

    def discard(self) -> None:
        self._pending_key = None
        self._pending_template = None
        self._pending_chunks.clear()
        self._pending_chars = 0
