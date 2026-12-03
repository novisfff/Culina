"""Optional OpenTelemetry GenAI Semantic Conventions exporter & span serializer (PR-H2-03).

Maps Culina `AIRunTraceSpan` and `AIRunLLMExchange` records to OpenTelemetry GenAI
Semantic Conventions (`gen_ai.operation.name`, `gen_ai.usage.*`, `gen_ai.tool.*`,
`error.type`) with:
- Strict fail-open isolation (telemetry export NEVER fails or delays an AI run).
- Strict privacy-by-default (`capture_content=False` omits raw user prompts,
  assistant responses, tool argument bodies, undeclared argument keys, and free-form
  error text).
- Optional lazy integration with `opentelemetry` SDK + OTLP exporter when installed
  and configured via `ai_otel_enabled` / `ai_otel_exporter_endpoint`.
"""

from __future__ import annotations

import atexit
import hashlib
import logging
import re
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from threading import Lock
from typing import Any

from app.ai.observability.redaction import redact_for_trace
from app.core.config import get_settings

logger = logging.getLogger(__name__)

OTEL_GENAI_SCHEMA_URL = "https://opentelemetry.io/schemas/1.29.0"

_OPERATION_NAME_BY_SPAN_TYPE: dict[str, str] = {
    "run": "invoke_agent",
    "orchestrator_round": "invoke_agent",
    "llm_call": "chat",
    "llm_exchange": "chat",
    "tool_call": "execute_tool",
}

_SAFE_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,47}$")
_SAFE_ERROR_CODE_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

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

_OTLP_PROVIDERS_LOCK = Lock()
_OTLP_PROVIDERS: dict[tuple[str, str], Any] = {}


def _shutdown_otlp_providers() -> None:
    with _OTLP_PROVIDERS_LOCK:
        providers = list(_OTLP_PROVIDERS.values())
        _OTLP_PROVIDERS.clear()
    for provider in providers:
        try:
            shutdown = getattr(provider, "shutdown", None)
            if callable(shutdown):
                shutdown()
        except Exception:
            pass


atexit.register(_shutdown_otlp_providers)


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


def _to_unix_ns(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return int(dt.timestamp() * 1_000_000_000)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            dt = parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
            return int(dt.timestamp() * 1_000_000_000)
        except ValueError:
            return None
    return None


def _first_str(*values: Any) -> str | None:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _sanitize_error_code(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = value.strip()
    if _SAFE_ERROR_CODE_RE.match(cleaned):
        return cleaned
    return None


def _sanitize_key_list(raw_keys: Any, *, capture_content: bool) -> list[str]:
    if not isinstance(raw_keys, list):
        return []
    result: list[str] = []
    for key in raw_keys[:32]:
        text = str(key or "").strip()
        if not text:
            continue
        if not capture_content and not _SAFE_IDENTIFIER_RE.match(text):
            continue
        result.append(text)
    return result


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


def _apply_usage_attributes(attrs: dict[str, Any], usage: Mapping[str, Any]) -> None:
    if not usage:
        return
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
    raw_error_code = _first_str(_attr(span, "error_code", "errorCode"))
    raw_exception_type = _first_str(_attr(span, "exception_type", "exceptionType"))
    safe_error_code = _sanitize_error_code(raw_error_code)
    safe_exception_type = _sanitize_error_code(raw_exception_type)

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

    _apply_usage_attributes(attrs, _extract_usage_dict(out_map, pay_map))

    finish_reason = _first_str(
        out_map.get("finishReason"),
        out_map.get("finish_reason"),
        pay_map.get("finishReason"),
    )
    if finish_reason:
        attrs["gen_ai.response.finish_reasons"] = [finish_reason]

    if status == "failed" or raw_error_code or raw_exception_type:
        attrs["error.type"] = safe_exception_type or safe_error_code or "error"
        if safe_error_code:
            attrs["culina.error.code"] = safe_error_code

    # Emit only sanitized structural key lists (never undeclared free-form keys when capture_content=False).
    raw_input_keys = in_map.get("inputKeys") if isinstance(in_map.get("inputKeys"), list) else pay_map.get("inputKeys")
    safe_input_keys = _sanitize_key_list(raw_input_keys, capture_content=capture_content)
    if safe_input_keys:
        attrs["culina.input_keys"] = safe_input_keys
    raw_output_keys = out_map.get("outputKeys") if isinstance(out_map.get("outputKeys"), list) else pay_map.get("outputKeys")
    safe_output_keys = _sanitize_key_list(raw_output_keys, capture_content=capture_content)
    if safe_output_keys:
        attrs["culina.output_keys"] = safe_output_keys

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
    safe_error_code = _sanitize_error_code(_first_str(_attr(span, "error_code", "errorCode")))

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
            **({"description": safe_error_code} if otel_status_code == "ERROR" and safe_error_code else {}),
        },
        "resource": {
            "service.name": resolved_service,
            "telemetry.schema_url": OTEL_GENAI_SCHEMA_URL,
        },
        "attributes": attributes,
    }


def serialize_otel_genai_exchange(
    exchange: Any,
    *,
    service_name: str | None = None,
    capture_content: bool = False,
) -> dict[str, Any]:
    """Serialize a Culina `AIRunLLMExchange` into a real OTel GenAI `chat` (`CLIENT`) span."""
    resolved_service = (service_name or getattr(get_settings(), "ai_otel_service_name", "culina-ai") or "culina-ai").strip()
    exchange_id = str(_attr(exchange, "id") or "").strip()
    trace_id = str(_attr(exchange, "trace_id", "traceId") or "")
    parent_span_id = _first_str(_attr(exchange, "span_id", "spanId"))
    run_id = _first_str(_attr(exchange, "run_id", "runId"))
    conversation_id = _first_str(_attr(exchange, "conversation_id", "conversationId"))
    provider_round = _int_or_none(_attr(exchange, "provider_round", "providerRound"))
    attempt_index = _int_or_none(_attr(exchange, "attempt_index", "attemptIndex"))
    mode = _first_str(_attr(exchange, "mode"))
    model = _first_str(_attr(exchange, "model"))
    status = str(_attr(exchange, "status") or "completed").strip()
    safe_error_code = _sanitize_error_code(_first_str(_attr(exchange, "error_code", "errorCode")))
    otel_status_code = "ERROR" if status == "failed" else "OK"

    attrs: dict[str, Any] = {
        "gen_ai.operation.name": "chat",
        "gen_ai.system": _first_str(
            (_attr(exchange, "request_options", "requestOptions") or {}).get("provider")
            if isinstance(_attr(exchange, "request_options", "requestOptions"), Mapping)
            else None,
            "openai",
        ),
        "culina.span.type": "llm_exchange",
    }
    if run_id:
        attrs["culina.run.id"] = run_id
    if conversation_id:
        attrs["gen_ai.conversation.id"] = conversation_id
    if model:
        attrs["gen_ai.request.model"] = model
        attrs["gen_ai.response.model"] = model
    if provider_round is not None:
        attrs["culina.llm.provider_round"] = provider_round
    if attempt_index is not None:
        attrs["culina.llm.attempt_index"] = attempt_index
    if mode:
        attrs["culina.llm.mode"] = mode

    raw_usage = _attr(exchange, "token_usage", "tokenUsage")
    usage_map: dict[str, Any] = dict(raw_usage) if isinstance(raw_usage, Mapping) else {}
    for field_name, usage_key in (
        ("input_tokens", "inputTokens"),
        ("output_tokens", "outputTokens"),
        ("cached_tokens", "cachedTokens"),
    ):
        val = _int_or_none(_attr(exchange, field_name))
        if val is not None and usage_key not in usage_map:
            usage_map[usage_key] = val
    _apply_usage_attributes(attrs, usage_map)

    resp_msg = _attr(exchange, "response_message", "responseMessage")
    if isinstance(resp_msg, Mapping):
        finish_reason = _first_str(resp_msg.get("finish_reason"), resp_msg.get("finishReason"))
        if finish_reason:
            attrs["gen_ai.response.finish_reasons"] = [finish_reason]

    if status == "failed" or safe_error_code:
        attrs["error.type"] = safe_error_code or "error"
        if safe_error_code:
            attrs["culina.error.code"] = safe_error_code

    if capture_content:
        captured: dict[str, Any] = {}
        req_msgs = _attr(exchange, "request_messages", "requestMessages")
        resp_text = _attr(exchange, "response_text", "responseText")
        if req_msgs:
            captured["requestMessages"] = redact_for_trace(
                req_msgs,
                payload_mode="redacted",
                max_bytes=4096,
                capture_image_bytes=False,
            )
        if resp_text:
            captured["responseText"] = redact_for_trace(
                resp_text,
                payload_mode="redacted",
                max_bytes=4096,
                capture_image_bytes=False,
            )
        if captured:
            attrs["culina.captured_content"] = captured

    otel_name = f"chat {model}".strip() if model else "chat"
    return {
        "traceId": trace_id,
        "spanId": f"llm_exchange:{exchange_id}" if exchange_id else "llm_exchange",
        "parentSpanId": parent_span_id,
        "name": otel_name,
        "kind": "CLIENT",
        "startTime": _iso_utc(_attr(exchange, "started_at", "startedAt")),
        "endTime": _iso_utc(_attr(exchange, "ended_at", "endedAt")),
        "durationMs": int(_attr(exchange, "duration_ms", "durationMs") or 0),
        "status": {
            "code": otel_status_code,
            **({"description": safe_error_code} if otel_status_code == "ERROR" and safe_error_code else {}),
        },
        "resource": {
            "service.name": resolved_service,
            "telemetry.schema_url": OTEL_GENAI_SCHEMA_URL,
        },
        "attributes": attrs,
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


def serialize_otel_genai_trace(
    spans: Iterable[Any],
    *,
    exchanges: Iterable[Any] = (),
    service_name: str | None = None,
    capture_content: bool = False,
) -> list[dict[str, Any]]:
    """Serialize both `AIRunTraceSpan` and `AIRunLLMExchange` records into one sorted OTel GenAI span list."""
    records = [
        serialize_otel_genai_span(span, service_name=service_name, capture_content=capture_content)
        for span in spans
    ]
    records.extend(
        serialize_otel_genai_exchange(exchange, service_name=service_name, capture_content=capture_content)
        for exchange in exchanges
    )
    records.sort(key=lambda r: (str(r.get("startTime") or ""), str(r.get("spanId") or "")))
    return records


def _deterministic_int_id(raw: str, *, num_bytes: int) -> int:
    digest = hashlib.sha256(raw.encode("utf-8")).digest()[:num_bytes]
    value = int.from_bytes(digest, "big")
    return value or 1


class OtelGenAIExporter:
    """Fail-open optional OpenTelemetry GenAI span exporter.

    Dispatches finished Culina trace spans and LLM exchanges to an optional custom `sink`
    callable and/or optional `opentelemetry` SDK tracer (with automatic OTLP exporter wiring
    when `ai_otel_exporter_endpoint` is configured and `opentelemetry-exporter-otlp` is installed).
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
        self._lock = Lock()
        self._sdk_tracer: Any | None = None
        self._sdk_initialized = False

    def _build_otlp_tracer_provider(self) -> Any | None:
        if not self.endpoint:
            return None
        cache_key = (self.service_name, self.endpoint)
        with _OTLP_PROVIDERS_LOCK:
            existing = _OTLP_PROVIDERS.get(cache_key)
            if existing is not None:
                return existing
            try:
                from opentelemetry.sdk.resources import Resource  # type: ignore[import-not-found]
                from opentelemetry.sdk.trace import TracerProvider  # type: ignore[import-not-found]
                from opentelemetry.sdk.trace.export import BatchSpanProcessor  # type: ignore[import-not-found]
            except Exception:
                return None

            exporter: Any | None = None
            prefer_http = self.endpoint.startswith(("http://", "https://"))
            if prefer_http:
                try:
                    from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # type: ignore[import-not-found]
                        OTLPSpanExporter as HttpOTLPSpanExporter,
                    )

                    exporter = HttpOTLPSpanExporter(endpoint=self.endpoint)
                except Exception:
                    try:
                        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (  # type: ignore[import-not-found]
                            OTLPSpanExporter as GrpcOTLPSpanExporter,
                        )

                        exporter = GrpcOTLPSpanExporter(endpoint=self.endpoint)
                    except Exception:
                        exporter = None
            else:
                try:
                    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (  # type: ignore[import-not-found]
                        OTLPSpanExporter as GrpcOTLPSpanExporter,
                    )

                    exporter = GrpcOTLPSpanExporter(endpoint=self.endpoint)
                except Exception:
                    try:
                        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # type: ignore[import-not-found]
                            OTLPSpanExporter as HttpOTLPSpanExporter,
                        )

                        exporter = HttpOTLPSpanExporter(endpoint=self.endpoint)
                    except Exception:
                        exporter = None
            if exporter is None:
                logger.warning(
                    "OTel endpoint configured (%s) but opentelemetry OTLP exporter package is unavailable; falling back to global tracer",
                    self.endpoint,
                )
                return None

            provider = TracerProvider(
                resource=Resource.create({"service.name": self.service_name})
            )
            provider.add_span_processor(BatchSpanProcessor(exporter))
            _OTLP_PROVIDERS[cache_key] = provider
            return provider

    def _resolve_sdk_tracer(self) -> Any | None:
        if self._sdk_initialized:
            return self._sdk_tracer
        with self._lock:
            if self._sdk_initialized:
                return self._sdk_tracer
            self._sdk_initialized = True
            try:
                provider = self._build_otlp_tracer_provider()
                if provider is not None:
                    self._sdk_tracer = provider.get_tracer(
                        self.service_name,
                        schema_url=OTEL_GENAI_SCHEMA_URL,
                    )
                    return self._sdk_tracer
            except Exception:
                logger.warning("OTel OTLP provider initialization failed (fail-open)", exc_info=True)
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

    def _emit_to_sdk(self, sdk_tracer: Any, record: dict[str, Any]) -> None:
        flat_attrs = {
            k: v
            for k, v in record["attributes"].items()
            if isinstance(v, (str, int, float, bool))
            or (isinstance(v, list) and all(isinstance(item, (str, int, float, bool)) for item in v))
        }
        start_ns = _to_unix_ns(record.get("startTime"))
        end_ns = _to_unix_ns(record.get("endTime"))
        parent_context = None
        span_kind = None
        error_status = None
        try:
            from opentelemetry import trace as otel_trace  # type: ignore[import-not-found]
            from opentelemetry.trace import (  # type: ignore[import-not-found]
                NonRecordingSpan,
                SpanContext,
                SpanKind,
                Status,
                StatusCode,
                TraceFlags,
            )

            span_kind = SpanKind.CLIENT if record.get("kind") == "CLIENT" else SpanKind.INTERNAL
            trace_id_str = str(record.get("traceId") or "")
            parent_id_str = str(record.get("parentSpanId") or "")
            if trace_id_str and parent_id_str:
                parent_sc = SpanContext(
                    trace_id=_deterministic_int_id(trace_id_str, num_bytes=16),
                    span_id=_deterministic_int_id(parent_id_str, num_bytes=8),
                    is_remote=True,
                    trace_flags=TraceFlags(TraceFlags.SAMPLED),
                )
                parent_context = otel_trace.set_span_in_context(NonRecordingSpan(parent_sc))
            status_block = record.get("status") if isinstance(record.get("status"), Mapping) else {}
            if status_block.get("code") == "ERROR":
                error_status = Status(StatusCode.ERROR, str(status_block.get("description") or ""))
        except Exception:
            pass

        start_span_fn = getattr(sdk_tracer, "start_span", None)
        if callable(start_span_fn):
            kwargs: dict[str, Any] = {"attributes": flat_attrs}
            if parent_context is not None:
                kwargs["context"] = parent_context
            if span_kind is not None:
                kwargs["kind"] = span_kind
            if start_ns is not None:
                kwargs["start_time"] = start_ns
            sdk_span = start_span_fn(record["name"], **kwargs)
            try:
                if error_status is not None and hasattr(sdk_span, "set_status"):
                    sdk_span.set_status(error_status)
            finally:
                if hasattr(sdk_span, "end"):
                    if end_ns is not None:
                        sdk_span.end(end_time=end_ns)
                    else:
                        sdk_span.end()
            return

        with sdk_tracer.start_as_current_span(record["name"], attributes=flat_attrs) as sdk_span:
            if error_status is not None and hasattr(sdk_span, "set_status"):
                sdk_span.set_status(error_status)

    def _dispatch_record(self, record: dict[str, Any]) -> dict[str, Any]:
        if self._sink is not None:
            self._sink(record)
        if self.enabled:
            sdk_tracer = self._resolve_sdk_tracer()
            if sdk_tracer is not None:
                self._emit_to_sdk(sdk_tracer, record)
        return record

    def export_span(self, span: Any) -> dict[str, Any] | None:
        if not self.enabled and self._sink is None:
            return None
        try:
            record = serialize_otel_genai_span(
                span,
                service_name=self.service_name,
                capture_content=self.capture_content,
            )
            return self._dispatch_record(record)
        except Exception:
            logger.warning(
                "OTel GenAI span export failed (fail-open) span_id=%s",
                _attr(span, "span_id", "spanId"),
                exc_info=True,
            )
            return None

    def export_exchange(self, exchange: Any) -> dict[str, Any] | None:
        if not self.enabled and self._sink is None:
            return None
        try:
            record = serialize_otel_genai_exchange(
                exchange,
                service_name=self.service_name,
                capture_content=self.capture_content,
            )
            return self._dispatch_record(record)
        except Exception:
            logger.warning(
                "OTel GenAI exchange export failed (fail-open) exchange_id=%s",
                _attr(exchange, "id"),
                exc_info=True,
            )
            return None
