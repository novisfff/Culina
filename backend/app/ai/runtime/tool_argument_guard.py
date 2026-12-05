"""Per-run, per-tool circuit breaker for repeated argument-class failures.

The breaker state is a plain JSON-serializable dict so the durable
`AgentLoopEngine` can persist it in `AIAgentRun.execution_state` (surviving
crash recovery and approval resumes), while the legacy in-process tool loop can
keep an in-memory instance with identical semantics.

Semantics:
- Only argument-class failures count (schema validation, unparseable JSON,
  rejected entity references). Transport/provider/handler failures never count.
- Failures are counted per call and must be consecutive for the same tool; any
  successful call of that tool resets its counter.
- A consumed user steer resets every counter (the user may have supplied the
  missing information).
- When a tool reaches `TOOL_ARGUMENT_FAILURE_THRESHOLD` consecutive failures the
  circuit opens: the tripping result tells the model to stop, and later calls
  to the same tool in this run are intercepted without executing.
"""

from __future__ import annotations

from typing import Any

from app.ai.observability import error_codes

TOOL_ARGUMENT_FAILURE_THRESHOLD = 3
EXECUTION_STATE_KEY = "toolArgumentGuard"

ARGUMENT_FAILURE_CODES = frozenset(
    {
        error_codes.TOOL_INPUT_VALIDATION_FAILED,
        error_codes.TOOL_ARGUMENTS_INVALID_JSON,
        error_codes.SCRIPT_INPUT_VALIDATION_FAILED,
        "invalid_tool_payload",
        "recipe_unresolved_ingredients",
        "invalid_continuation",
        "invalid_continuation_state",
        "unknown_continuation_source_skill",
        "unknown_continuation_reason",
        "continuation_target_mismatch",
        "continuation_resume_skill_mismatch",
        "continuation_draft_type_mismatch",
        "continuation_state_schema_mismatch",
        "continuation_skill_not_allowed",
        "cross_family_reference",
        "family_scope_violation",
        "invalid_entity_id",
        "resource_not_found",
        "unknown_entity_id",
        "unknown_media",
    }
)

CIRCUIT_OPEN_INSTRUCTION = (
    "This tool has failed argument validation {threshold} times in a row and is disabled for the rest of this run. "
    "Do not call it again. Reply to the user in natural language using the information you already have "
    "(call human.request_input only if you truly need the user to clarify)."
)


def is_argument_failure(error_code: str | None) -> bool:
    return bool(error_code) and str(error_code) in ARGUMENT_FAILURE_CODES


class ToolArgumentCircuitBreaker:
    def __init__(
        self,
        state: dict[str, Any] | None = None,
        *,
        threshold: int = TOOL_ARGUMENT_FAILURE_THRESHOLD,
    ) -> None:
        self.threshold = max(1, int(threshold))
        raw = state if isinstance(state, dict) else {}
        streaks = raw.get("streaks") if isinstance(raw.get("streaks"), dict) else {}
        self._streaks: dict[str, int] = {
            str(name): max(0, int(count))
            for name, count in streaks.items()
            if isinstance(count, (int, float)) and not isinstance(count, bool)
        }
        open_tools = raw.get("openTools") if isinstance(raw.get("openTools"), list) else []
        self._open: list[str] = [str(name) for name in open_tools if str(name)]

    @classmethod
    def from_execution_state(cls, execution_state: dict[str, Any] | None) -> "ToolArgumentCircuitBreaker":
        state = execution_state.get(EXECUTION_STATE_KEY) if isinstance(execution_state, dict) else None
        return cls(state if isinstance(state, dict) else None)

    def to_state(self) -> dict[str, Any]:
        return {
            "threshold": self.threshold,
            "streaks": {name: count for name, count in sorted(self._streaks.items()) if count > 0},
            "openTools": list(self._open),
        }

    def is_open(self, tool_name: str) -> bool:
        return tool_name in self._open

    def attempts(self, tool_name: str) -> int:
        return self._streaks.get(tool_name, 0)

    def record(self, tool_name: str, *, error_code: str | None, failed: bool) -> bool:
        """Record one executed call. Returns True when this call opens the circuit."""
        if not tool_name or self.is_open(tool_name):
            return False
        if failed and is_argument_failure(error_code):
            count = self._streaks.get(tool_name, 0) + 1
            self._streaks[tool_name] = count
            if count >= self.threshold:
                self._open.append(tool_name)
                return True
            return False
        if not failed:
            self._streaks.pop(tool_name, None)
        return False

    def reset_streaks(self) -> None:
        """Clear consecutive-failure counters (e.g. after a user steer); open circuits stay open."""
        self._streaks = {name: count for name, count in self._streaks.items() if name in self._open}

    def annotate_failure(self, tool_name: str, output: dict[str, Any], *, opened: bool) -> dict[str, Any]:
        """Return a copy of a failed tool output enriched with attempt/circuit metadata."""
        annotated = dict(output)
        annotated["attempt"] = min(self.attempts(tool_name), self.threshold)
        annotated["maxAttempts"] = self.threshold
        if opened:
            annotated["circuitOpen"] = True
            annotated["recoverable"] = False
            annotated["instruction"] = CIRCUIT_OPEN_INSTRUCTION.format(threshold=self.threshold)
        return annotated

    def circuit_open_output(self, tool_name: str) -> dict[str, Any]:
        return {
            "status": "failed",
            "code": error_codes.TOOL_CIRCUIT_OPEN,
            "tool": tool_name,
            "error": f"{tool_name} is disabled for this run after {self.threshold} consecutive argument failures",
            "circuitOpen": True,
            "recoverable": False,
            "instruction": CIRCUIT_OPEN_INSTRUCTION.format(threshold=self.threshold),
        }


def _looks_like_eof_truncation(parse_error: str) -> bool:
    lowered = parse_error.lower()
    if "unterminated" in lowered or "expecting value" in lowered:
        return True
    marker = " of "
    if "(char " in lowered and marker in lowered:
        try:
            tail = lowered.split("(char ", 1)[1].split(")", 1)[0]
            pos_str, total_str = tail.split(marker, 1)
            pos = int(pos_str.strip())
            total = int(total_str.strip())
            if total > 0 and pos >= total - 2:
                return True
        except ValueError:
            return False
    return False


def invalid_arguments_output(tool_name: str, parse_error: str) -> dict[str, Any]:
    hint = (
        "Send the tool arguments as one complete JSON object, e.g. {\"field\": [...]}. "
        "Do not wrap it in quotes or markdown, and do not append extra objects after it."
    )
    if _looks_like_eof_truncation(parse_error):
        hint = (
            "The JSON arguments appear truncated before closing (likely hit output token limit). "
            "Keep descriptions/notes concise, omit optional empty fields, or split large batches into fewer items."
        )
    return {
        "status": "failed",
        "code": error_codes.TOOL_ARGUMENTS_INVALID_JSON,
        "tool": tool_name,
        "error": f"{tool_name} arguments are not a valid JSON object: {parse_error}",
        "hint": hint,
        "recoverable": True,
    }
