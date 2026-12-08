from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from time import perf_counter
from typing import Any, Literal

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.orm import Session

from app.services.ai_contracts.errors import AIExecutionCancelled, ApprovalRequired, HumanInputRequired, ToolExecutionError
from app.ai.observability import error_codes


ToolSideEffect = Literal["read", "draft", "write", "control"]
ToolConcurrencyMode = Literal["parallel_safe", "serial_stateful"]
ToolHandler = Callable[["ToolContext", dict[str, Any]], dict[str, Any]]


@dataclass(slots=True)
class ToolContext:
    db: Session
    family_id: str
    user_id: str
    conversation_id: str
    run_id: str
    current_message_attachments: list[dict[str, Any]] = field(default_factory=list)
    generation_contracts: frozenset[str] = field(default_factory=frozenset)
    tool_results: list[ToolResult] = field(default_factory=list)
    stream_writer: Callable[[dict[str, Any]], None] | None = None
    cancel_check: Callable[[], bool] | None = None
    tracer: Any | None = None
    trace_parent_span_id: str | None = None
    trace_round_index: int | None = None


@dataclass(slots=True)
class ToolDefinition:
    name: str
    display_name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    permission: str
    side_effect: ToolSideEffect
    handler: ToolHandler
    requires_confirmation: bool = False
    requires_followup: bool = False
    terminal_output: bool = False
    followup_hint: str = ""
    output_types: list[str] = field(default_factory=list)
    draft_types: list[str] = field(default_factory=list)
    concurrency_mode: ToolConcurrencyMode = "serial_stateful"
    expose_continuation: bool = False
    continuation_state_schemas: tuple[str, ...] = ()
    allow_strict_mode: bool = True


@dataclass(slots=True)
class ToolResult:
    name: str
    input: dict[str, Any]
    permission: str
    side_effect: ToolSideEffect
    output: dict[str, Any] = field(default_factory=dict)
    status: str = "completed"
    duration_ms: int = 0
    error: str | None = None
    error_code: str | None = None
    error_details: dict[str, Any] | None = None

    def to_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "name": self.name,
            "input": self.input,
            "permission": self.permission,
            "side_effect": self.side_effect,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "output_summary": self._summarize(self.output),
        }
        if self.error:
            record["error"] = self.error
        if self.error_code:
            record["error_code"] = self.error_code
        return record

    def _summarize(self, value: dict[str, Any]) -> dict[str, Any]:
        summary: dict[str, Any] = {}
        for key, item in value.items():
            if isinstance(item, list):
                summary[key] = {"count": len(item)}
            elif isinstance(item, dict):
                summary[key] = {nested_key: nested_value for nested_key, nested_value in item.items() if not isinstance(nested_value, list | dict)}
            else:
                summary[key] = item
        return summary


def _format_handler_exception(exc: Exception) -> tuple[str, str | None, dict[str, Any] | None]:
    if isinstance(exc, ToolExecutionError):
        details = exc.details if isinstance(exc.details, dict) else None
        return str(exc), (str(exc.code or "") or None), details
    if isinstance(exc, PydanticValidationError):
        issues: list[dict[str, Any]] = []
        summary_parts: list[str] = []
        for err in exc.errors(include_url=False)[:5]:
            loc = ".".join(str(part) for part in err.get("loc", ())) or "(root)"
            err_type = str(err.get("type") or "validation_error")
            msg = str(err.get("msg") or "invalid value")
            issues.append({"path": loc, "code": err_type, "message": msg})
            summary_parts.append(f"{loc}: {msg}")
        message = (
            f"输入参数校验失败：{'；'.join(summary_parts)}"
            if summary_parts
            else "输入参数校验失败"
        )
        return (
            message,
            error_codes.TOOL_INPUT_VALIDATION_FAILED,
            {
                "issues": issues,
                "hint": "请根据 issues 中的字段路径和说明修正输入参数后重试。",
            },
        )
    error_code = str(getattr(exc, "code", "") or "") or None
    details: dict[str, Any] | None = None
    raw_details = getattr(exc, "details", None)
    if isinstance(raw_details, dict):
        details = raw_details
    elif isinstance(raw_details, list) and raw_details:
        details = {"issues": raw_details[:10]}
    elif hasattr(exc, "items") and isinstance(getattr(exc, "items"), list):
        items = getattr(exc, "items")
        if items:
            details = {
                "issues": items[:10],
                "hint": "请对照 issues 中每项的 reason 补齐真实 ingredient_id、合法单位或有效数量后重试。",
            }
    return str(exc), error_code, details


def timed_call(definition: ToolDefinition, context: ToolContext, payload: dict[str, Any]) -> ToolResult:
    started_at = perf_counter()
    try:
        output = definition.handler(context, payload)
        return ToolResult(
            name=definition.name,
            input=payload,
            permission=definition.permission,
            side_effect=definition.side_effect,
            output=output,
            status="completed",
            duration_ms=int((perf_counter() - started_at) * 1000),
        )
    except (AIExecutionCancelled, ApprovalRequired, HumanInputRequired):
        raise
    except Exception as exc:
        error_message, error_code, error_details = _format_handler_exception(exc)
        return ToolResult(
            name=definition.name,
            input=payload,
            permission=definition.permission,
            side_effect=definition.side_effect,
            status="failed",
            duration_ms=int((perf_counter() - started_at) * 1000),
            error=error_message,
            error_code=error_code,
            error_details=error_details,
        )
