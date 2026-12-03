"""Optional OpenTelemetry GenAI Semantic Conventions exporter & span serializer (PR-H2-03).

Maps Culina `AIRunTraceSpan` records to OpenTelemetry GenAI Semantic Conventions
(`gen_ai.operation.name`, `gen_ai.usage.*`, `gen_ai.tool.*`, `error.type`) with:
- Strict fail-open isolation (telemetry export NEVER fails or delays an AI run).
- Strict privacy-by-default (`capture_content=False` omits raw user prompts,
  assistant responses, and tool argument bodies).
- Optional lazy integration with `opentelemetry` SDK when installed and enabled.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from app.ai.observability.redaction import redact_for_trace
from app.core.config import get_settings

logger = logging.getLogger(__name__)

OTEL_GENAI_SCHEMA_URL = "https://opentelemetry.io/schemas/1.29.0"

_OPERATION_NAME_BY_SPAN_TYPE: dict[str, str] = {
    "run": "invoke_agent",
    "orchestrator_round": "chat",
    "llm_call": "chat",
    "llm_exchange": "chat",
    "tool_call": "execute_tool",
}

_CONTENT_SENSITIVE_KEYS = frozenset(
    {
        "prompt",
        "prompts",
        "message",
        "messages",
        "content",
        "text",
        "responseText",
        "response_text",
        "promptText",
        "prompt_text",
        "userMessage",
        "user_message",
        "assistantText",
        "assistant_text",
        "arguments",
        "toolArguments",
        "input",
        "output",
        "rawResponse",
        "raw_response",
    }
)


def _attr(obj: Any, attr: str, fallback_key: str | None = None) -> Any:
    if isinstance(obj, Mapping):
        if attr in obj:
            return obj[attr]
        if fallback_key and fallback_key in obj:
            return obj[fallback_key]
        return None
    return getattr(obj, attr, None)


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _iso_utc(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return dt.isoformat()
    return str(value)


def _first_str(*values: Any) -> str | None:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _extract_usage_dict(*sources: Any) -> Mapping[str, Any]:
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        for nested_key in ("tokenUsage", "token_usage", "usage"):
            nested = source.get(nested_key)
            if isinstance(nested, Mapping):
                return nested
    for source in sources:
        if isinstance(source, Mapping) and any(
            k in source
            for k in (
                "inputTokens",
                "promptTokens",
                "input_tokens",
                "prompt_tokens",
                "outputTokens",
                "completionTokens",
                "output_tokens",
                "completion_tokens",
                "cachedTokens",
                "cacheReadInputTokens",
                "cache_read_input_tokens",
            )
        ):
            return source
    return {}


def otel_genai_operation_name(span_type: str) -> str:
    normalized = str(span_type or "").strip()
    if normalized in _OPERATION_NAME_BY_SPAN_TYPE:
        return _OPERATION_NAME_BY_SPAN_TYPE[normalized]
    return f"culina.{normalized or 'span'}"


def build_otel_genai_span_attributes(
    span: Any,
    *,
    capture_content: bool = False,
) -> dict[str, Any]:
    """Build sanitized OpenTelemetry GenAI semantic attributes for a Culina trace span."""
    span_type = str(_attr(span, "span_type", "spanType") or "").strip()
    name = str(_attr(span, "name") or "").strip()
    status = str(_attr(span, "status") or "completed").strip()
    run_id = _first_str(_attr(span, "run_id", "runId"))
    conversation_id = _first_str(_attr(span, "conversation_id", "conversationId"))
    round_index = _int_or_none(_attr(span, "round_index", "roundIndex"))
    attempt_index = _int_or_none(_attr(span, "attempt_index", "attemptIndex"))
    error_code = _first_str(_attr(span, "error_code", "errorCode"))
    exception_type = _first_str(_attr(span, "exception_type", "exceptionType"))

    input_summary = _attr(span, "input_summary", "inputSummary")
    output_summary = _attr(span, "output_summary", "outputSummary")
    payload = _attr(span, "payload")
    in_map = input_summary if isinstance(input_summary, Mapping) else {}
    out_map = output_summary if isinstance(output_summary, Mapping) else {}
    pay_map = payload if isinstance(payload, Mapping) else {}

    op_name = otel_genai_operation_name(span_type)
    attrs: dict[str, Any] = {
        "gen_ai.operation.name": op_name,
        "gen_ai.system": _first_str(
            pay_map.get("provider"),
            pay_map.get("system"),
            out_map.get("provider"),
            "culina",
        ),
        "culina.span.type": span_type,
    }
    if run_id:
        attrs["culina.run.id"] = run_id
    if conversation_id:
        attrs["gen_ai.conversation.id"] = conversation_id
    if round_index is not None:
        attrs["culina.span.round_index"] = round_index
    if attempt_index is not None:
        attrs["culina.span.attempt_index"] = attempt_index

    if op_name == "invoke_agent":
        attrs["gen_ai.agent.name"] = name or "culina_orchestrator"
    elif op_name == "execute_tool":
        attrs["gen_ai.tool.name"] = name
        attrs["gen_ai.tool.type"] = "function"
        tool_call_id = _first_str(
            pay_map.get("toolCallId"),
            pay_map.get("tool_call_id"),
            in_map.get("toolCallId"),
            in_map.get("tool_call_id"),
        )
        if tool_call_id:
            attrs["gen_ai.tool.call.id"] = tool_call_id
        side_effect = _first_str(in_map.get("sideEffect"), pay_map.get("sideEffect"))
        if side_effect:
            attrs["culina.tool.side_effect"] = side_effect
        if isinstance(pay_map.get("parallel"), bool):
            attrs["culina.tool.parallel"] = pay_map["parallel"]

    request_model = _first_str(
        in_map.get("model"),
        in_map.get("requestModel"),
        pay_map.get("model"),
        pay_map.get("requestModel"),
        out_map.get("model"),
    )
    response_model = _first_str(
        out_map.get("responseModel"),
        out_map.get("model"),
        pay_map.get("responseModel"),
        request_model,
    )
    if request_model:
        attrs["gen_ai.request.model"] = request_model
    if response_model:
        attrs["gen_ai.response.model"] = response_model

    usage = _extract_usage_dict(out_map, pay_map)
    if usage:
        input_tokens = _int_or_none(
            usage.get("inputTokens")
            if "inputTokens" in usage
            else usage.get("promptTokens")
            if "promptTokens" in usage
            else usage.get("input_tokens")
            if "input_tokens" in usage
            else usage.get("prompt_tokens")
        )
        output_tokens = _int_or_none(
            usage.get("outputTokens")
            if "outputTokens" in usage
            else usage.get("completionTokens")
            if "completionTokens" in usage
            else usage.get("output_tokens")
            if "output_tokens" in usage
            else usage.get("completion_tokens")
        )
        cache_read_tokens = _int_or_none(
            usage.get("cacheReadInputTokens")
            if "cacheReadInputTokens" in usage
            else usage.get("cachedTokens")
            if "cachedTokens" in usage
            else usage.get("cache_read_input_tokens")
            if "cache_read_input_tokens" in usage
            else usage.get("cached_tokens")
        )
        cache_create_tokens = _int_or_none(
            usage.get("cacheCreationInputTokens")
            if "cacheCreationInputTokens" in usage
            else usage.get("cache_creation_input_tokens")
        )
        if input_tokens is not None:
            attrs["gen_ai.usage.input_tokens"] = input_tokens
        if output_tokens is not None:
            attrs["gen_ai.usage.output_tokens"] = output_tokens
        if cache_read_tokens is not None:
            attrs["gen_ai.usage.cache_read_input_tokens"] = cache_read_tokens
        if cache_create_tokens is not None:
            attrs["gen_ai.usage.cache_creation_input_tokens"] = cache_create_tokens

    finish_reason = _first_str(
        out_map.get("finishReason"),
        out_map.get("finish_reason"),
        pay_map.get("finishReason"),
    )
    if finish_reason:
        attrs["gen_ai.response.finish_reasons"] = [finish_reason]

    if status == "failed" or error_code or exception_type:
        attrs["error.type"] = exception_type or error_code or "error"
        if error_code:
            attrs["culina.error.code"] = error_code

    # Emit safe structural key lists (never raw values unless capture_content=True).
    input_keys = in_map.get("inputKeys") if isinstance(in_map.get("inputKeys"), list) else pay_map.get("inputKeys")
    if isinstance(input_keys, list):
        attrs["culina.input_keys"] = [str(k) for k in input_keys[:32]]
    output_keys = out_map.get("outputKeys") if isinstance(out_map.get("outputKeys"), list) else pay_map.get("outputKeys")
    if isinstance(output_keys, list):
        attrs["culina.output_keys"] = [str(k) for k in output_keys[:32]]

    if capture_content:
        safe_content: dict[str, Any] = {}
        for label, mapping in (("input", in_map), ("output", out_map), ("payload", pay_map)):
            extracted = {
                k: v for k, v in mapping.items() if k in _CONTENT_SENSITIVE_KEYS and v not in (None, "", [], {})
            }
            if extracted:
                safe_content[label] = redact_for_trace(
                    extracted,
                    payload_mode="redacted",
                    max_bytes=4096,
                    capture_image_bytes=False,
                )
        if safe_content:
            attrs["culina.captured_content"] = safe_content

    return attrs


def serialize_otel_genai_span(
    span: Any,
    *,
    service_name: str | None = None,
    capture_content: bool = False,
) -> dict[str, Any]:
    """Serialize a Culina `AIRunTraceSpan` into an OTel GenAI span record."""
    resolved_service = (service_name or getattr(get_settings(), "ai_otel_service_name", "culina-ai") or "culina-ai").strip()
    span_type = str(_attr(span, "span_type", "spanType") or "").strip()
    name = str(_attr(span, "name") or "").strip()
    status = str(_attr(span, "status") or "completed").strip()
    op_name = otel_genai_operation_name(span_type)
    otel_span_name = f"{op_name} {name}".strip() if name and op_name != name else (op_name or name)
    otel_status_code = "ERROR" if status == "failed" else "OK"
    error_code = _first_str(_attr(span, "error_code", "errorCode"))

    attributes = build_otel_genai_span_attributes(span, capture_content=capture_content)
    return {
        "traceId": str(_attr(span, "trace_id", "traceId") or ""),
        "spanId": str(_attr(span, "span_id", "spanId") or ""),
        "parentSpanId": _first_str(_attr(span, "parent_span_id", "parentSpanId")),
        "name": otel_span_name,
        "kind": "CLIENT" if op_name == "chat" else "INTERNAL",
        "startTime": _iso_utc(_attr(span, "started_at", "startedAt")),
        "endTime": _iso_utc(_attr(span, "ended_at", "endedAt")),
        "durationMs": int(_attr(span, "duration_ms", "durationMs") or 0),
        "status": {
            "code": otel_status_code,
            **({"description": error_code} if otel_status_code == "ERROR" and error_code else {}),
        },
        "resource": {
            "service.name": resolved_service,
            "telemetry.schema_url": OTEL_GENAI_SCHEMA_URL,
        },
        "attributes": attributes,
    }


def serialize_otel_genai_spans(
    spans: Iterable[Any],
    *,
    service_name: str | None = None,
    capture_content: bool = False,
) -> list[dict[str, Any]]:
    return [
        serialize_otel_genai_span(
            span,
            service_name=service_name,
            capture_content=capture_content,
        )
        for span in spans
    ]


class OtelGenAIExporter:
    """Fail-open optional OpenTelemetry GenAI span exporter.

    Dispatches finished Culina trace spans to an optional custom `sink` callable
    and/or optional `opentelemetry` SDK tracer when installed and configured.
    Any export exception is caught and logged so it NEVER impacts AI execution.
    """

    def __init__(
        self,
        *,
        enabled: bool | None = None,
        service_name: str | None = None,
        endpoint: str | None = None,
        capture_content: bool | None = None,
        sink: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        settings = get_settings()
        self.enabled = bool(getattr(settings, "ai_otel_enabled", False) if enabled is None else enabled)
        self.service_name = str(
            service_name if service_name is not None else getattr(settings, "ai_otel_service_name", "culina-ai")
        ).strip() or "culina-ai"
        self.endpoint = str(
            endpoint if endpoint is not None else getattr(settings, "ai_otel_exporter_endpoint", "")
        ).strip()
        self.capture_content = bool(
            getattr(settings, "ai_otel_capture_content", False) if capture_content is None else capture_content
        )
        self._sink = sink
        self._sdk_tracer: Any | None = None
        self._sdk_initialized = False

    def _resolve_sdk_tracer(self) -> Any | None:
        if self._sdk_initialized:
            return self._sdk_tracer
        self._sdk_initialized = True
        try:
            from opentelemetry import trace as otel_trace  # type: ignore[import-not-found]
        except Exception:
            self._sdk_tracer = None
            return None
        try:
            self._sdk_tracer = otel_trace.get_tracer(self.service_name, schema_url=OTEL_GENAI_SCHEMA_URL)
        except Exception:
            self._sdk_tracer = None
        return self._sdk_tracer

    def export_span(self, span: Any) -> dict[str, Any] | None:
        if not self.enabled and self._sink is None:
            return None
        try:
            record = serialize_otel_genai_span(
                span,
                service_name=self.service_name,
                capture_content=self.capture_content,
            )
            if self._sink is not None:
                self._sink(record)
            if self.enabled:
                sdk_tracer = self._resolve_sdk_tracer()
                if sdk_tracer is not None:
                    flat_attrs = {
                        k: v
                        for k, v in record["attributes"].items()
                        if isinstance(v, (str, int, float, bool))
                        or (isinstance(v, list) and all(isinstance(item, (str, int, float, bool)) for item in v))
                    }
                    with sdk_tracer.start_as_current_span(record["name"], attributes=flat_attrs):
                        pass
            return record
        except Exception:
            logger.warning(
                "OTel GenAI span export failed (fail-open) span_id=%s",
                _attr(span, "span_id", "spanId"),
                exc_info=True,
            )
            return None
