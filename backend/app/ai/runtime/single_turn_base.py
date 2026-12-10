"""Shared single-turn LLM provider data types, capability inference, and trace/usage base."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.ai.runtime.execution_guard import check_dispatch_guard
from app.ai.runtime.family_transport import (
    DeferredBindingTransport,
    binding_endpoint_url,
    closing_provider_stream,
)
from app.ai.runtime.messages import openai_chat_messages
from app.ai.runtime.prompt_cache import (
    canonical_json,
    create_stream_with_unsupported_param_fallback,
)
from app.ai.runtime.types import ProviderUserContent
from app.ai.tools.base import ToolDefinition
from app.core.enums import ModelUsageProviderOutcome
from app.core.utils import utcnow
from app.db.session import SessionLocal
from app.services.ai_contracts.errors import AIExecutionCancelled
from app.services.ai_operations.execution_lease import ExecutionLeaseLost
from app.services.family_model_settings.transport import ProviderTransport
from app.services.family_model_settings.types import (
    DispatchCredential,
    ResolvedCapabilityBinding,
)
from app.services.model_usage.errors import ModelUsageContractError, ModelUsageError
from app.services.model_usage.simple_recorder import (
    build_llm_usage_meters,
    build_simple_usage_record_for_binding,
    estimate_llm_output_tokens,
    record_simple_usage,
)
from app.services.model_usage.types import UsageAttribution

ProviderProtocol = Literal[
    "openai_chat",
    "openai_responses",
    "dashscope_chat",
    "anthropic_messages",
    "gemini_native",
]

ReasoningMode = Literal[
    "none",
    "openai_reasoning_effort",
    "chat_reasoning_content",
    "anthropic_thinking",
    "gemini_thought_signature",
]

StreamEventKind = Literal[
    "reasoning_delta",
    "text_delta",
    "tool_call_preview",
    "turn_completed",
]

_VALID_REASONING_MODES = frozenset(
    {
        "none",
        "openai_reasoning_effort",
        "chat_reasoning_content",
        "anthropic_thinking",
        "gemini_thought_signature",
    }
)

_DEFAULT_MAX_CONTEXT_TOKENS = 128_000
_DEFAULT_MAX_OUTPUT_TOKENS = 1024
_THINK_OPEN_TAG = "<think>"
_THINK_CLOSE_TAG = "</think>"


@dataclass(frozen=True, slots=True)
class ModelCapabilities:
    protocol: ProviderProtocol
    supports_vision: bool
    supports_prompt_cache: bool
    supports_temperature: bool
    supports_strict_tools: bool
    reasoning_mode: ReasoningMode
    max_context_tokens: int
    max_output_tokens: int | None
    max_input_tokens: int | None = None
    supports_streaming: bool = True

    @property
    def effective_input_budget_tokens(self) -> int:
        if self.max_input_tokens is not None and self.max_input_tokens > 0:
            return min(self.max_input_tokens, self.max_context_tokens)
        return self.max_context_tokens


@dataclass(frozen=True, slots=True)
class SingleTurnToolCall:
    id: str
    name: str
    model_name: str
    args: dict[str, Any]
    raw: dict[str, Any] | None = None
    synthetic_id: bool = False
    # Value-free parse failure of the top-level arguments (args is then {}).
    args_error: str | None = None
    # Lossless top-level repairs applied while parsing (e.g. code fence, double encoding).
    args_repairs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SingleTurnResult:
    text: str
    reasoning_text: str = ""
    reasoning_items: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: list[SingleTurnToolCall] = field(default_factory=list)
    chunks: list[str] = field(default_factory=list)
    token_usage: dict[str, Any] | None = None
    reported_model: str | None = None
    provider_request_id: str | None = None
    protocol: ProviderProtocol = "openai_chat"
    raw_response: Any | None = None


@dataclass(frozen=True, slots=True)
class ModelStreamEvent:
    kind: StreamEventKind
    text: str = ""
    tool_index: str | None = None
    tool_call_id: str | None = None
    tool_name: str | None = None
    arguments_delta: str = ""
    result: SingleTurnResult | None = None


@dataclass(slots=True)
class SingleTurnRequest:
    messages: list[dict[str, Any]]
    tools: list[ToolDefinition] = field(default_factory=list)
    temperature: float | None = None
    max_output_tokens: int | None = None
    strict_tools: bool = False
    stream: bool = True
    prompt_cache_options: dict[str, Any] = field(default_factory=dict)
    trace_recorder: Any | None = None
    trace_mode: str = "stream"
    trace_round: int = 1
    trace_attempt: int = 1
    trace_request_options: dict[str, Any] = field(default_factory=dict)
    usage_attribution: UsageAttribution | None = None
    enable_thinking: bool | None = None
    reasoning_effort: str | None = None
    reasoning_summary: str | None = None
    send_explicit_none_effort: bool = False
    include_encrypted_reasoning: bool | None = None


def _positive_int(value: Any, *, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value if value > 0 else default


def _normalized_reasoning_effort(value: Any, *, allow_explicit_none: bool = False) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    lowered = cleaned.lower()
    if lowered == "none" and not allow_explicit_none:
        return None
    return cleaned


def _is_active_reasoning_effort(value: str | None) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    return value.strip().lower() not in {"none", "no_think"}


def _normalized_model_basename(model_name: str) -> str:
    cleaned = model_name.strip().lower()
    return cleaned.rsplit("/", 1)[-1] if "/" in cleaned else cleaned


def _is_openai_reasoning_model(model_name: str) -> bool:
    base = _normalized_model_basename(model_name)
    return base in {"o1", "o3", "o4", "gpt-5", "gpt-6"} or base.startswith(
        (
            "o1-",
            "o1.",
            "o3-",
            "o3.",
            "o4-",
            "o4.",
            "gpt-5-",
            "gpt-5.",
            "gpt-6-",
            "gpt-6.",
            "codex-",
        )
    )


class _ThinkTagStreamSplitter:
    """Incremental parser that separates inline `<think>...</think>` blocks from text deltas."""

    def __init__(self) -> None:
        self._in_think = False
        self._pending = ""
        self._saw_think = False

    @property
    def saw_think(self) -> bool:
        return self._saw_think

    def feed(self, chunk: str) -> list[tuple[Literal["reasoning", "text"], str]]:
        if not chunk:
            return []
        self._pending += chunk
        out: list[tuple[Literal["reasoning", "text"], str]] = []
        while self._pending:
            tag = _THINK_CLOSE_TAG if self._in_think else _THINK_OPEN_TAG
            idx = self._pending.find(tag)
            if idx != -1:
                before = self._pending[:idx]
                if before:
                    out.append(("reasoning" if self._in_think else "text", before))
                self._pending = self._pending[idx + len(tag) :]
                if not self._in_think:
                    self._saw_think = True
                self._in_think = not self._in_think
                continue
            # Hold back any suffix that could be a partial prefix of `tag`.
            keep = 0
            max_check = min(len(self._pending), len(tag) - 1)
            for size in range(max_check, 0, -1):
                if tag.startswith(self._pending[-size:]):
                    keep = size
                    break
            emit_len = len(self._pending) - keep
            if emit_len > 0:
                piece = self._pending[:emit_len]
                self._pending = self._pending[emit_len:]
                out.append(("reasoning" if self._in_think else "text", piece))
            break
        return out

    def finish(self) -> list[tuple[Literal["reasoning", "text"], str]]:
        if not self._pending:
            return []
        remainder = self._pending
        self._pending = ""
        return [("reasoning" if self._in_think else "text", remainder)]


def _split_think_tags(text: str) -> tuple[str, str]:
    if not text or _THINK_OPEN_TAG not in text:
        return "", text
    splitter = _ThinkTagStreamSplitter()
    events = splitter.feed(text) + splitter.finish()
    reasoning = "".join(piece for kind, piece in events if kind == "reasoning")
    visible = "".join(piece for kind, piece in events if kind == "text")
    return reasoning, visible.lstrip("\r\n") if reasoning else visible


def _is_chat_reasoning_content_model(model_name: str, options: Mapping[str, Any]) -> bool:
    if bool(options.get("enable_thinking")):
        return True
    base = _normalized_model_basename(model_name)
    return (
        base in {"deepseek-reasoner", "qwq", "qwq-plus"}
        or base.startswith(("deepseek-reasoner", "deepseek-r1", "qwq-"))
        or "-thinking" in base
    )


def _supports_strict_tools_by_default(protocol: ProviderProtocol, model_name: str) -> bool:
    if protocol == "openai_responses":
        return True
    if protocol != "openai_chat":
        return False
    base = _normalized_model_basename(model_name)
    return base in {"gpt-4o", "gpt-4.1", "gpt-5", "o1", "o3", "o4"} or base.startswith(
        ("gpt-4o-", "gpt-4o.", "gpt-4.1-", "gpt-4.1.", "gpt-5-", "gpt-5.", "o1-", "o3-", "o4-")
    )


def infer_model_capabilities(
    *,
    protocol: ProviderProtocol,
    model_name: str,
    options: Mapping[str, Any] | None = None,
    supports_vision: bool | None = None,
    prompt_cache_enabled: bool | None = None,
    max_output_tokens: int | None = None,
) -> ModelCapabilities:
    opts = dict(options or {})

    resolved_vision = (
        bool(supports_vision)
        if supports_vision is not None
        else bool(opts.get("supports_vision", False))
    )
    if prompt_cache_enabled is not None:
        resolved_prompt_cache = bool(prompt_cache_enabled)
    elif "supports_prompt_cache" in opts:
        resolved_prompt_cache = bool(opts["supports_prompt_cache"])
    elif "prompt_cache_enabled" in opts:
        resolved_prompt_cache = bool(opts["prompt_cache_enabled"])
    else:
        resolved_prompt_cache = True

    explicit_reasoning_mode = opts.get("reasoning_mode")
    if isinstance(explicit_reasoning_mode, str) and explicit_reasoning_mode in _VALID_REASONING_MODES:
        resolved_reasoning_mode: ReasoningMode = explicit_reasoning_mode  # type: ignore[assignment]
    elif protocol == "openai_responses" and (
        _is_openai_reasoning_model(model_name) or _normalized_reasoning_effort(opts.get("reasoning_effort")) is not None
    ):
        resolved_reasoning_mode = "openai_reasoning_effort"
    elif protocol in {"openai_chat", "dashscope_chat"} and _is_chat_reasoning_content_model(model_name, opts):
        resolved_reasoning_mode = "chat_reasoning_content"
    else:
        resolved_reasoning_mode = "none"

    if "supports_temperature" in opts and isinstance(opts["supports_temperature"], bool):
        resolved_supports_temperature = opts["supports_temperature"]
    elif resolved_reasoning_mode != "none" or _is_openai_reasoning_model(model_name):
        resolved_supports_temperature = False
    else:
        resolved_supports_temperature = True

    if "supports_strict_tools" in opts and isinstance(opts["supports_strict_tools"], bool):
        resolved_strict_tools = opts["supports_strict_tools"]
    else:
        resolved_strict_tools = _supports_strict_tools_by_default(protocol, model_name)

    resolved_max_context = _positive_int(
        opts.get("context_window_tokens") or opts.get("max_context_tokens"),
        default=_DEFAULT_MAX_CONTEXT_TOKENS,
    )
    raw_max_input = opts.get("max_input_tokens")
    resolved_max_input = (
        raw_max_input
        if isinstance(raw_max_input, int) and not isinstance(raw_max_input, bool) and raw_max_input > 0
        else None
    )
    if "supports_streaming" in opts and isinstance(opts["supports_streaming"], bool):
        resolved_supports_streaming = opts["supports_streaming"]
    else:
        resolved_supports_streaming = True

    if max_output_tokens is not None:
        resolved_max_output: int | None = _positive_int(
            max_output_tokens,
            default=_DEFAULT_MAX_OUTPUT_TOKENS,
        )
    elif "max_output_tokens" in opts:
        raw_opt_output = opts.get("max_output_tokens")
        resolved_max_output = (
            raw_opt_output
            if isinstance(raw_opt_output, int)
            and not isinstance(raw_opt_output, bool)
            and raw_opt_output > 0
            else None
        )
    else:
        resolved_max_output = _DEFAULT_MAX_OUTPUT_TOKENS

    return ModelCapabilities(
        protocol=protocol,
        supports_vision=resolved_vision,
        supports_prompt_cache=resolved_prompt_cache,
        supports_temperature=resolved_supports_temperature,
        supports_strict_tools=resolved_strict_tools,
        reasoning_mode=resolved_reasoning_mode,
        max_context_tokens=resolved_max_context,
        max_output_tokens=resolved_max_output,
        max_input_tokens=resolved_max_input,
        supports_streaming=resolved_supports_streaming,
    )


def filter_reasoning_items_for_protocol(
    items: Sequence[Mapping[str, Any]] | None,
    *,
    target_protocol: ProviderProtocol,
) -> list[dict[str, Any]]:
    """Return only replay-safe reasoning items belonging to `target_protocol`, stripping foreign/cross-protocol items."""
    if not items:
        return []
    expected_kind = (
        "responses_reasoning"
        if target_protocol == "openai_responses"
        else ("chat_reasoning_content" if target_protocol in {"openai_chat", "dashscope_chat"} else "")
    )
    if not expected_kind:
        return []
    kept: list[dict[str, Any]] = []
    for entry in items:
        if not isinstance(entry, Mapping):
            continue
        if entry.get("protocol") != target_protocol or entry.get("kind") != expected_kind:
            continue
        payload = entry.get("item")
        if not isinstance(payload, Mapping):
            continue
        if expected_kind == "responses_reasoning":
            # OpenAI Responses is always called with `store=False`; replaying a
            # reasoning item without `encrypted_content` causes a 400 error.
            encrypted = payload.get("encrypted_content")
            if payload.get("type") != "reasoning" or not isinstance(encrypted, str) or not encrypted.strip():
                continue
            kept.append(dict(payload))
        elif expected_kind == "chat_reasoning_content":
            text = payload.get("reasoning_content")
            if isinstance(text, str) and text:
                kept.append({"reasoning_content": text})
    return kept


def canonical_messages_from_prompt(
    system: str,
    user: ProviderUserContent,
    *,
    supports_vision: bool,
) -> list[dict[str, Any]]:
    return openai_chat_messages(system, user, supports_vision=supports_vision)


def _content_to_plain_text(content: Any) -> str:
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, Mapping) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "".join(parts)
    if isinstance(content, str):
        return content
    return str(content or "")


def _normalize_chat_content(content: Any) -> str | list[dict[str, Any]]:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return str(content or "")
    normalized: list[dict[str, Any]] = []
    for part in content:
        if not isinstance(part, Mapping):
            continue
        part_type = part.get("type")
        if part_type in {"text", "input_text", "output_text"}:
            normalized.append({"type": "text", "text": str(part.get("text") or "")})
        elif part_type == "image_url":
            image_url = part.get("image_url")
            if isinstance(image_url, Mapping):
                normalized.append({"type": "image_url", "image_url": dict(image_url)})
            elif isinstance(image_url, str):
                normalized.append({"type": "image_url", "image_url": {"url": image_url}})
        elif part_type == "input_image":
            image_url = part.get("image_url")
            if isinstance(image_url, str) and image_url:
                normalized.append({"type": "image_url", "image_url": {"url": image_url}})
        else:
            normalized.append(dict(part))
    return normalized


def _normalize_responses_user_content(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "input_text", "text": content}]
    if not isinstance(content, list):
        return [{"type": "input_text", "text": str(content or "")}]
    parts: list[dict[str, Any]] = []
    for part in content:
        if not isinstance(part, Mapping):
            continue
        part_type = part.get("type")
        if part_type in {"text", "input_text"}:
            parts.append({"type": "input_text", "text": str(part.get("text") or "")})
        elif part_type == "input_image":
            image_part: dict[str, Any] = {
                "type": "input_image",
                "image_url": str(part.get("image_url") or ""),
                "detail": str(part.get("detail") or "auto"),
            }
            parts.append(image_part)
        elif part_type == "image_url":
            image_url_field = part.get("image_url")
            url = (
                str(image_url_field.get("url") or "")
                if isinstance(image_url_field, Mapping)
                else str(image_url_field or "")
            )
            if url:
                parts.append({"type": "input_image", "image_url": url, "detail": "auto"})
    return parts or [{"type": "input_text", "text": ""}]


def _effective_temperature(
    capabilities: ModelCapabilities,
    requested: float | None,
    *,
    reasoning_active: bool | None = None,
) -> float | None:
    if requested is None:
        return None
    if reasoning_active is True:
        return None
    if reasoning_active is False:
        return requested
    if not capabilities.supports_temperature or capabilities.reasoning_mode != "none":
        return None
    return requested


class SingleTurnModelProvider:
    """Stateless single-step LLM provider executing at most ONE upstream call per invocation."""

    protocol: ProviderProtocol = "openai_chat"
    trace_protocol_name: str = "chat_completions"

    def __init__(
        self,
        *,
        binding: ResolvedCapabilityBinding | None = None,
        transport: ProviderTransport | None = None,
        resolve_dispatch_credential: Callable[[ResolvedCapabilityBinding, str | None], DispatchCredential] | None = None,
        model_name: str | None = None,
        supports_vision: bool | None = None,
        prompt_cache_enabled: bool | None = None,
        max_output_tokens: int | None = None,
        usage_session_factory: Callable[[], Session] | None = None,
        endpoint_url_builder: Callable[[ResolvedCapabilityBinding, str], str] = binding_endpoint_url,
        usage_recorder: Callable[..., str | None] | None = None,
    ) -> None:
        options = binding.options if binding is not None else {}
        resolved_model_name = binding.requested_model if binding is not None else (model_name or "")
        if not resolved_model_name:
            raise ValueError("family_model_llm_model_required")
        configured_output_cap = options.get("max_output_tokens") if binding is not None else None
        raw_output_cap: int | None
        if max_output_tokens is not None:
            raw_output_cap = max_output_tokens
        elif binding is not None:
            raw_output_cap = configured_output_cap
        else:
            raw_output_cap = _DEFAULT_MAX_OUTPUT_TOKENS
        if raw_output_cap is not None and (
            isinstance(raw_output_cap, bool)
            or not isinstance(raw_output_cap, int)
            or raw_output_cap <= 0
        ):
            raise ValueError("max_output_tokens must be positive")
        if binding is not None and (transport is None or resolve_dispatch_credential is None):
            raise ValueError("family_model_llm_transport_required")

        self.binding = binding
        self.model_name = resolved_model_name
        capability_options = dict(options)
        if binding is not None and "max_output_tokens" not in capability_options:
            capability_options["max_output_tokens"] = None
        self.capabilities = infer_model_capabilities(
            protocol=self.protocol,
            model_name=resolved_model_name,
            options=capability_options,
            supports_vision=supports_vision,
            prompt_cache_enabled=prompt_cache_enabled,
            max_output_tokens=raw_output_cap,
        )
        self.supports_vision = self.capabilities.supports_vision
        self.prompt_cache_enabled = self.capabilities.supports_prompt_cache
        self.max_output_tokens = self.capabilities.max_output_tokens
        self.usage_session_factory = usage_session_factory
        self._usage_recorder = usage_recorder
        self._deferred_transport = (
            DeferredBindingTransport(
                binding=binding,
                transport=transport,
                resolve_credential=resolve_dispatch_credential,
                endpoint_url_builder=endpoint_url_builder,
            )
            if binding is not None and transport is not None and resolve_dispatch_credential is not None
            else None
        )

    def _resolve_output_cap(self, override: int | None) -> int | None:
        configured = self.max_output_tokens
        if configured is not None:
            configured = int(configured)
            if configured <= 0:
                raise ModelUsageContractError("llm_output_cap_required")
        if override is None:
            return configured
        requested = int(override)
        if requested <= 0:
            raise ModelUsageContractError("llm_output_cap_required")
        if configured is None:
            return requested
        return min(requested, configured)

    def effective_strict_tools(self, strict_tools: bool) -> bool:
        if not self.capabilities.supports_strict_tools:
            return False
        binding_opt = bool(self.binding.options.get("strict_tools", False)) if self.binding is not None else False
        return bool(strict_tools or binding_opt)

    def _build_trace_options(
        self,
        *,
        request: SingleTurnRequest,
        trace_mode: str,
        effective_reasoning_mode: str,
        effective_strict: bool,
        strict_schemas_by_name: Mapping[str, Any],
        effective_temperature: float | None,
        extra: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        trace_options: dict[str, Any] = {
            "model": self.model_name,
            "mode": trace_mode,
            "supportsVision": self.capabilities.supports_vision,
            "maxOutputTokens": self._resolve_output_cap(request.max_output_tokens),
            "reasoningMode": effective_reasoning_mode,
            "supportsTemperature": self.capabilities.supports_temperature,
            "supportsStrictTools": self.capabilities.supports_strict_tools,
            "strictTools": effective_strict,
            "strictToolCount": len(strict_schemas_by_name),
            "nonStrictToolNames": [tool.name for tool in request.tools if tool.name not in strict_schemas_by_name],
            "toolCount": len(request.tools),
            **request.prompt_cache_options,
        }
        if effective_temperature is not None:
            trace_options["temperature"] = effective_temperature
        if extra:
            trace_options.update(extra)
        if request.trace_request_options:
            trace_options.update(request.trace_request_options)
        return trace_options

    def _start_trace_exchange(
        self,
        *,
        request: SingleTurnRequest,
        trace_mode: str,
        request_messages: list[dict[str, Any]],
        request_tools: list[dict[str, Any]],
        request_options: dict[str, Any],
    ) -> Any | None:
        trace_recorder = request.trace_recorder
        if trace_recorder is None:
            return None
        return trace_recorder.start_exchange(
            span_id=None,
            provider_round=request.trace_round,
            attempt_index=request.trace_attempt,
            mode=trace_mode,
            model=self.model_name,
            request_messages=request_messages,
            request_tools=request_tools,
            request_options=request_options,
        )

    @staticmethod
    def _fail_trace_exchange(
        exchange: Any | None,
        exc: BaseException,
        *,
        is_stream: bool,
        completed: bool,
        response_message: Any,
    ) -> None:
        if exchange is None or isinstance(exc, ExecutionLeaseLost):
            return
        if isinstance(exc, AIExecutionCancelled):
            exchange.fail(
                error_code="run_cancelled",
                error_message=str(exc) or "cancelled",
                response_message=response_message,
            )
        elif isinstance(exc, GeneratorExit):
            if not completed:
                exchange.fail(
                    error_code="stream_aborted",
                    error_message="stream closed before completion",
                    response_message=response_message,
                )
        elif isinstance(exc, ModelUsageError):
            exchange.fail(
                error_code=exc.code,
                error_message=str(exc),
                response_message=response_message,
            )
        elif isinstance(exc, Exception):
            exchange.fail(
                error_code="provider_stream_failed" if is_stream else "provider_unavailable",
                error_message=str(exc),
                response_message=response_message,
            )

    @staticmethod
    def _finish_trace_exchange(
        *,
        exchange: Any | None,
        trace_recorder: Any | None,
        result: SingleTurnResult,
        response_message: Any,
        usage_source: Any | None,
        coerce_empty_usage_to_none: bool = False,
        response_tool_calls: list[dict[str, Any]] | None = None,
        stream_chunks: list[str] | None = None,
    ) -> None:
        if exchange is None:
            return
        token_usage = (
            trace_recorder.extract_token_usage(usage_source)
            if trace_recorder is not None
            and hasattr(trace_recorder, "extract_token_usage")
            and usage_source is not None
            else None
        )
        if coerce_empty_usage_to_none:
            token_usage = token_usage or None
        has_output = bool(result.text.strip() or result.tool_calls)
        finish_kwargs: dict[str, Any] = {
            "response_message": response_message,
            "response_text": result.text.strip() or None,
            "token_usage": token_usage,
            "status": "completed" if has_output else "failed",
            "error_code": None if has_output else "provider_empty_response",
            "error_message": None if has_output else "empty model response",
        }
        if response_tool_calls is not None:
            finish_kwargs["response_tool_calls"] = response_tool_calls
        if stream_chunks is not None:
            finish_kwargs["stream_chunks"] = trace_recorder.stream_chunks_payload(stream_chunks)
        exchange.finish(**finish_kwargs)

    def _dispatch_request(
        self,
        *,
        suffix: str,
        payload: dict[str, Any],
        guard_checked_for_first_attempt: bool = False,
    ) -> Any:
        if self._deferred_transport is None:
            if not guard_checked_for_first_attempt:
                check_dispatch_guard()
            raise ModelUsageContractError("family_model_llm_runtime_binding_required")
        deferred = self._deferred_transport
        attempt_index = 0

        def _send(**req: Any) -> Any:
            nonlocal attempt_index
            if attempt_index > 0 or not guard_checked_for_first_attempt:
                check_dispatch_guard()
            attempt_index += 1
            return deferred.request_json(
                suffix=suffix,
                payload=req,
                stream=bool(req.get("stream")),
            )

        return create_stream_with_unsupported_param_fallback(_send, payload)

    def _record_usage(
        self,
        *,
        usage_attribution: UsageAttribution | None,
        wire_messages: list[dict[str, Any]],
        raw_usage: Any | None,
        result: SingleTurnResult,
        dispatched_at: datetime,
        provider_outcome: ModelUsageProviderOutcome = ModelUsageProviderOutcome.SUCCEEDED,
    ) -> None:
        if usage_attribution is None or self.binding is None:
            return
        estimated_input = max(1, (len(canonical_json(wire_messages)) + 3) // 4)
        combined_text = result.text
        if result.reasoning_text:
            combined_text = f"{combined_text}\n{result.reasoning_text}" if combined_text else result.reasoning_text
        serialized_calls = [
            {
                "id": call.id,
                "name": call.model_name,
                "args": call.args,
                **({"_raw": call.raw} if call.raw is not None else {}),
            }
            for call in result.tool_calls
        ]
        estimated_output = estimate_llm_output_tokens(combined_text, serialized_calls)
        meters, measurement_status, estimation_reason = build_llm_usage_meters(
            raw_usage,
            estimated_input_tokens=estimated_input,
            estimated_output_tokens=estimated_output,
        )
        record = build_simple_usage_record_for_binding(
            binding=self.binding,
            attribution=usage_attribution,
            meters=meters,
            provider_outcome=provider_outcome,
            measurement_status=measurement_status,
            reported_model=result.reported_model,
            provider_request_id=result.provider_request_id,
            dispatched_at=dispatched_at,
            completed_at=utcnow(),
            estimation_reason=estimation_reason,
        )
        recorder = self._usage_recorder or record_simple_usage
        recorder(
            record,
            session_factory=self.usage_session_factory or SessionLocal,
        )

    def stream_turn(self, request: SingleTurnRequest) -> Iterator[ModelStreamEvent]:  # pragma: no cover - abstract
        del request
        raise NotImplementedError

    def complete_turn(self, request: SingleTurnRequest) -> SingleTurnResult:
        stream = self.stream_turn(request)
        final_result: SingleTurnResult | None = None
        with closing_provider_stream(stream):
            for event in stream:
                if event.kind == "turn_completed" and event.result is not None:
                    final_result = event.result
        if final_result is None:
            raise RuntimeError("provider_turn_completion_missing")
        return final_result
