from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
import json
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.services.ai_contracts.errors import AIExecutionCancelled
from app.ai.runtime.execution_guard import check_dispatch_guard
from app.ai.runtime.family_transport import (
    DeferredBindingTransport,
    binding_endpoint_url,
    closing_provider_stream,
    dashscope_compatible_endpoint_url,
)
from app.ai.runtime.messages import (
    dump_value,
    field_value,
    openai_chat_messages,
    responses_system_message,
    responses_text_message,
)
from app.ai.runtime.prompt_cache import (
    canonical_json,
    create_stream_with_unsupported_param_fallback,
    prompt_cache_api_params,
)
from app.ai.runtime.tooling import (
    build_model_tool_parameters,
    chat_tool_definition_to_model_tool,
    dedupe_responses_tool_calls,
    model_tool_name,
    parse_tool_arguments,
    responses_tool_definition_to_model_tool,
)
from app.ai.runtime.types import ProviderUserContent
from app.ai.tools.base import ToolDefinition
from app.core.enums import ModelUsageProviderOutcome
from app.core.utils import utcnow
from app.db.session import SessionLocal
from app.services.ai_contracts.drafts import strip_strict_mode_nulls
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


@dataclass(frozen=True, slots=True)
class ModelCapabilities:
    protocol: ProviderProtocol
    supports_vision: bool
    supports_prompt_cache: bool
    supports_temperature: bool
    supports_strict_tools: bool
    reasoning_mode: ReasoningMode
    max_context_tokens: int
    max_output_tokens: int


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


_THINK_OPEN_TAG = "<think>"
_THINK_CLOSE_TAG = "</think>"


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
        opts.get("max_context_tokens"),
        default=_DEFAULT_MAX_CONTEXT_TOKENS,
    )
    resolved_max_output = _positive_int(
        max_output_tokens if max_output_tokens is not None else opts.get("max_output_tokens"),
        default=_DEFAULT_MAX_OUTPUT_TOKENS,
    )

    return ModelCapabilities(
        protocol=protocol,
        supports_vision=resolved_vision,
        supports_prompt_cache=resolved_prompt_cache,
        supports_temperature=resolved_supports_temperature,
        supports_strict_tools=resolved_strict_tools,
        reasoning_mode=resolved_reasoning_mode,
        max_context_tokens=resolved_max_context,
        max_output_tokens=resolved_max_output,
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
        raw_output_cap = (
            configured_output_cap
            if max_output_tokens is None and configured_output_cap is not None
            else (max_output_tokens if max_output_tokens is not None else _DEFAULT_MAX_OUTPUT_TOKENS)
        )
        if isinstance(raw_output_cap, bool) or not isinstance(raw_output_cap, int) or raw_output_cap <= 0:
            raise ValueError("max_output_tokens must be positive")
        if binding is not None and (transport is None or resolve_dispatch_credential is None):
            raise ValueError("family_model_llm_transport_required")

        self.binding = binding
        self.model_name = resolved_model_name
        self.capabilities = infer_model_capabilities(
            protocol=self.protocol,
            model_name=resolved_model_name,
            options=options,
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

    def _resolve_output_cap(self, override: int | None) -> int:
        configured = int(self.max_output_tokens)
        if configured <= 0:
            raise ModelUsageContractError("llm_output_cap_required")
        if override is None:
            return configured
        requested = int(override)
        if requested <= 0:
            raise ModelUsageContractError("llm_output_cap_required")
        return min(requested, configured)

    def effective_strict_tools(self, strict_tools: bool) -> bool:
        if not self.capabilities.supports_strict_tools:
            return False
        binding_opt = bool(self.binding.options.get("strict_tools", False)) if self.binding is not None else False
        return bool(strict_tools or binding_opt)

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


class OpenAIChatSingleTurnProvider(SingleTurnModelProvider):
    protocol: ProviderProtocol = "openai_chat"
    trace_protocol_name: str = "chat_completions"

    def _sanitize_chat_tool_call(self, call: Mapping[str, Any]) -> dict[str, Any] | None:
        fn = call.get("function") if isinstance(call.get("function"), Mapping) else {}
        wire_name = str(fn.get("name") or call.get("name") or "")
        if not wire_name:
            return None
        raw_arguments = fn.get("arguments")
        if raw_arguments is None:
            raw_arguments = call.get("arguments")
        if raw_arguments is None:
            arguments = json.dumps(call.get("args") or {}, ensure_ascii=False, default=str)
        elif isinstance(raw_arguments, str):
            arguments = raw_arguments
        else:
            arguments = json.dumps(raw_arguments, ensure_ascii=False, default=str)
        return {
            "id": str(call.get("id") or call.get("call_id") or ""),
            "type": "function",
            "function": {
                "name": wire_name,
                "arguments": arguments,
            },
        }

    def _to_chat_messages(self, messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        wire: list[dict[str, Any]] = []
        for message in messages:
            role = str(message.get("role") or "user")
            if role in {"system", "user"}:
                wire.append(
                    {
                        "role": role,
                        "content": _normalize_chat_content(message.get("content", "")),
                    }
                )
            elif role == "assistant":
                item: dict[str, Any] = {
                    "role": "assistant",
                    "content": _content_to_plain_text(message.get("content", "")),
                }
                reasoning_entries = filter_reasoning_items_for_protocol(
                    message.get("reasoning_items") if isinstance(message.get("reasoning_items"), Sequence) else None,
                    target_protocol=self.capabilities.protocol,
                )
                reasoning_text = "".join(
                    str(entry.get("reasoning_content") or "") for entry in reasoning_entries
                )
                if reasoning_text:
                    item["reasoning_content"] = reasoning_text
                raw_calls = message.get("tool_calls")
                if isinstance(raw_calls, list) and raw_calls:
                    sanitized_calls = [
                        sanitized
                        for call in raw_calls
                        if isinstance(call, Mapping)
                        and (sanitized := self._sanitize_chat_tool_call(call)) is not None
                    ]
                    if sanitized_calls:
                        item["tool_calls"] = sanitized_calls
                wire.append(item)
            elif role == "tool":
                wire.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(message.get("tool_call_id") or ""),
                        "content": _content_to_plain_text(message.get("content", "")),
                    }
                )
        return wire

    def _effective_enable_thinking(self, request: SingleTurnRequest) -> bool | None:
        if request.enable_thinking is not None:
            return bool(request.enable_thinking)
        if self.binding is not None and isinstance(self.binding.options.get("enable_thinking"), bool):
            return self.binding.options["enable_thinking"]
        return None

    def _effective_chat_reasoning_effort(self, request: SingleTurnRequest) -> str | None:
        if request.reasoning_effort is not None:
            return _normalized_reasoning_effort(
                request.reasoning_effort,
                allow_explicit_none=request.send_explicit_none_effort,
            )
        if self.binding is not None:
            return _normalized_reasoning_effort(self.binding.options.get("reasoning_effort"))
        return None

    def _build_payload(
        self,
        *,
        wire_messages: list[dict[str, Any]],
        model_tools: list[dict[str, Any]],
        request: SingleTurnRequest,
        effective_temperature: float | None,
        effective_enable_thinking: bool | None,
        effective_reasoning_effort: str | None,
    ) -> dict[str, Any]:
        output_cap = self._resolve_output_cap(request.max_output_tokens)
        token_cap_key = (
            "max_completion_tokens"
            if _is_openai_reasoning_model(self.model_name)
            else "max_tokens"
        )
        payload: dict[str, Any] = {
            "model": self.model_name,
            "messages": wire_messages,
            token_cap_key: output_cap,
        }
        if self.capabilities.supports_prompt_cache and request.prompt_cache_options:
            payload.update(prompt_cache_api_params(request.prompt_cache_options))
        if effective_temperature is not None:
            payload["temperature"] = effective_temperature
        if effective_enable_thinking is not None:
            payload["enable_thinking"] = effective_enable_thinking
        if effective_reasoning_effort is not None:
            payload["reasoning_effort"] = effective_reasoning_effort
        if request.stream:
            payload["stream"] = True
            payload["stream_options"] = {"include_usage": True}
        if model_tools:
            payload["tools"] = model_tools
        return payload

    def _assistant_trace_message(self, result: SingleTurnResult) -> dict[str, Any]:
        message: dict[str, Any] = {
            "role": "assistant",
            "content": result.text or "",
        }
        if result.reasoning_text:
            message["reasoning_content"] = result.reasoning_text
        if result.tool_calls:
            message["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.model_name,
                        "arguments": json.dumps(call.args, ensure_ascii=False, default=str),
                    },
                }
                for call in result.tool_calls
            ]
        return message

    def _build_tool_calls_from_chunks(
        self,
        tool_chunks: dict[str, dict[str, str]],
        name_map: Mapping[str, str],
    ) -> list[SingleTurnToolCall]:
        calls: list[SingleTurnToolCall] = []
        for idx_pos, index in enumerate(
            sorted(tool_chunks, key=lambda value: (0, int(value)) if value.isdigit() else (1, value)),
            start=1,
        ):
            item = tool_chunks[index]
            parsed = parse_tool_arguments(item["args"])
            wire_name = item["name"]
            raw_id = item["id"].strip()
            calls.append(
                SingleTurnToolCall(
                    id=raw_id or f"tool_call_{idx_pos}",
                    name=name_map.get(wire_name, wire_name),
                    model_name=wire_name,
                    args=parsed.args,
                    synthetic_id=not bool(raw_id),
                    args_error=parsed.error,
                    args_repairs=parsed.repairs,
                )
            )
        return calls

    def stream_turn(self, request: SingleTurnRequest) -> Iterator[ModelStreamEvent]:
        # Check execution lease BEFORE writing any durable trace exchange row.
        check_dispatch_guard()
        wire_messages = self._to_chat_messages(request.messages)
        effective_strict = self.effective_strict_tools(request.strict_tools)
        name_map = {model_tool_name(tool.name): tool.name for tool in request.tools}
        tool_pairs = [
            (tool, chat_tool_definition_to_model_tool(tool, strict=effective_strict))
            for tool in request.tools
        ]
        model_tools = [model_tool for _, model_tool in tool_pairs]
        strict_schemas_by_name = {
            tool.name: build_model_tool_parameters(tool)[1]
            for tool, model_tool in tool_pairs
            if isinstance(model_tool.get("function"), dict) and model_tool["function"].get("strict") is True
        }
        effective_enable_thinking = self._effective_enable_thinking(request)
        effective_reasoning_effort = self._effective_chat_reasoning_effort(request)
        is_openai_reasoning = _is_openai_reasoning_model(self.model_name)
        explicit_supports_temp = (
            self.binding.options.get("supports_temperature")
            if self.binding is not None and isinstance(self.binding.options.get("supports_temperature"), bool)
            else None
        )
        effort_active = _is_active_reasoning_effort(effective_reasoning_effort)
        effort_explicitly_off = (
            isinstance(effective_reasoning_effort, str)
            and effective_reasoning_effort.strip().lower() in {"none", "no_think"}
        )
        if (
            effective_enable_thinking is True
            or effort_active
            or (is_openai_reasoning and not effort_explicitly_off)
        ):
            reasoning_active: bool | None = True
            effective_reasoning_mode = (
                "chat_reasoning_content"
                if effective_enable_thinking is True
                else ("openai_reasoning_effort" if effort_active else self.capabilities.reasoning_mode)
            )
        elif (
            (effective_enable_thinking is False or effort_explicitly_off)
            and explicit_supports_temp is not False
            and not _is_chat_reasoning_content_model(self.model_name, {})
        ):
            reasoning_active = False
            effective_reasoning_mode = "none"
        else:
            reasoning_active = None
            effective_reasoning_mode = self.capabilities.reasoning_mode
        effective_temp = _effective_temperature(
            self.capabilities,
            request.temperature,
            reasoning_active=reasoning_active,
        )
        trace_options: dict[str, Any] = {
            "model": self.model_name,
            "mode": request.trace_mode,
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
        if effective_temp is not None:
            trace_options["temperature"] = effective_temp
        if effective_enable_thinking is not None:
            trace_options["enableThinking"] = effective_enable_thinking
        if effective_reasoning_effort is not None:
            trace_options["reasoningEffort"] = effective_reasoning_effort
        if request.stream:
            trace_options["streamOptions"] = {"includeUsage": True}
        if request.trace_request_options:
            trace_options.update(request.trace_request_options)

        trace_recorder = request.trace_recorder
        exchange = (
            trace_recorder.start_exchange(
                span_id=None,
                provider_round=request.trace_round,
                attempt_index=request.trace_attempt,
                mode=request.trace_mode,
                model=self.model_name,
                request_messages=wire_messages,
                request_tools=model_tools,
                request_options=trace_options,
            )
            if trace_recorder is not None
            else None
        )
        payload = self._build_payload(
            wire_messages=wire_messages,
            model_tools=model_tools,
            request=request,
            effective_temperature=effective_temp,
            effective_enable_thinking=effective_enable_thinking,
            effective_reasoning_effort=effective_reasoning_effort,
        )
        dispatched_at = utcnow()
        completed = False
        try:
            upstream = self._dispatch_request(
                suffix="chat/completions",
                payload=payload,
                guard_checked_for_first_attempt=True,
            )
            if not request.stream:
                result = self._parse_non_streaming_response(upstream, name_map=name_map)
                if result.reasoning_text:
                    yield ModelStreamEvent(kind="reasoning_delta", text=result.reasoning_text)
                if result.text:
                    yield ModelStreamEvent(kind="text_delta", text=result.text)
            else:
                result = yield from self._consume_chat_stream(upstream, name_map=name_map)
        except ExecutionLeaseLost:
            # An evicted worker must stop immediately without mutating durable trace rows.
            raise
        except AIExecutionCancelled as exc:
            if exchange is not None:
                exchange.fail(error_code="run_cancelled", error_message=str(exc) or "cancelled", response_message={})
            raise
        except GeneratorExit:
            if not completed and exchange is not None:
                exchange.fail(
                    error_code="stream_aborted",
                    error_message="stream closed before completion",
                    response_message={},
                )
            raise
        except ModelUsageError as exc:
            if exchange is not None:
                exchange.fail(error_code=exc.code, error_message=str(exc), response_message={})
            raise
        except Exception as exc:
            if exchange is not None:
                error_code = "provider_stream_failed" if request.stream else "provider_unavailable"
                exchange.fail(error_code=error_code, error_message=str(exc), response_message={})
            raise

        if strict_schemas_by_name and result.tool_calls:
            cleaned_calls = [
                replace(call, args=strip_strict_mode_nulls(call.args, schema))
                if (schema := strict_schemas_by_name.get(call.name)) is not None and isinstance(call.args, dict)
                else call
                for call in result.tool_calls
            ]
            result = replace(result, tool_calls=cleaned_calls)

        self._record_usage(
            usage_attribution=request.usage_attribution,
            wire_messages=wire_messages,
            raw_usage=result.token_usage,
            result=result,
            dispatched_at=dispatched_at,
        )
        if exchange is not None:
            token_usage = (
                trace_recorder.extract_token_usage({"usage": result.token_usage})
                if trace_recorder is not None
                and hasattr(trace_recorder, "extract_token_usage")
                and result.token_usage is not None
                else None
            )
            has_output = bool(result.text.strip() or result.tool_calls)
            finish_kwargs: dict[str, Any] = {
                "response_message": self._assistant_trace_message(result),
                "response_text": result.text.strip() or None,
                "token_usage": token_usage or None,
                "status": "completed" if has_output else "failed",
                "error_code": None if has_output else "provider_empty_response",
                "error_message": None if has_output else "empty model response",
            }
            if request.stream:
                finish_kwargs["response_tool_calls"] = [
                    {"id": call.id, "name": call.model_name, "args": call.args}
                    for call in result.tool_calls
                ]
                finish_kwargs["stream_chunks"] = trace_recorder.stream_chunks_payload(result.chunks)
            exchange.finish(**finish_kwargs)
        completed = True
        yield ModelStreamEvent(kind="turn_completed", result=result)

    def _parse_non_streaming_response(
        self,
        response: Any,
        *,
        name_map: Mapping[str, str],
    ) -> SingleTurnResult:
        choices = field_value(response, "choices")
        message: Any = {}
        if isinstance(choices, list) and choices:
            raw_message = field_value(choices[0], "message")
            message = dump_value(raw_message) if raw_message is not None else {}
        text = _content_to_plain_text(field_value(message, "content"))
        reasoning = str(
            field_value(message, "reasoning_content")
            or field_value(message, "reasoning")
            or ""
        )
        if not reasoning and _THINK_OPEN_TAG in text:
            reasoning, text = _split_think_tags(text)
        raw_calls = field_value(message, "tool_calls")
        parsed_calls: list[SingleTurnToolCall] = []
        if isinstance(raw_calls, list):
            for idx, item in enumerate(raw_calls, start=1):
                item_dict = dump_value(item)
                if not isinstance(item_dict, Mapping):
                    continue
                fn = item_dict.get("function") if isinstance(item_dict.get("function"), Mapping) else {}
                wire_name = str(fn.get("name") or "")
                parsed = parse_tool_arguments(fn.get("arguments"))
                raw_id = str(item_dict.get("id") or "").strip()
                parsed_calls.append(
                    SingleTurnToolCall(
                        id=raw_id or f"tool_call_{idx}",
                        name=name_map.get(wire_name, wire_name),
                        model_name=wire_name,
                        args=parsed.args,
                        synthetic_id=not bool(raw_id),
                        args_error=parsed.error,
                        args_repairs=parsed.repairs,
                    )
                )
        reasoning_items = (
            [
                {
                    "protocol": self.capabilities.protocol,
                    "kind": "chat_reasoning_content",
                    "item": {"reasoning_content": reasoning},
                }
            ]
            if reasoning
            else []
        )
        raw_usage = field_value(response, "usage")
        usage_dict = dump_value(raw_usage) if raw_usage is not None else None
        return SingleTurnResult(
            text=text,
            reasoning_text=reasoning,
            reasoning_items=reasoning_items,
            tool_calls=parsed_calls,
            chunks=[text] if text else [],
            token_usage=usage_dict if isinstance(usage_dict, dict) else None,
            reported_model=str(field_value(response, "model")) if field_value(response, "model") else None,
            provider_request_id=str(field_value(response, "id")) if field_value(response, "id") else None,
            protocol=self.capabilities.protocol,
            raw_response=response,
        )

    def _consume_chat_stream(
        self,
        stream: Any,
        *,
        name_map: Mapping[str, str],
    ) -> Iterator[ModelStreamEvent]:
        chunks: list[str] = []
        reasoning_chunks: list[str] = []
        tool_chunks: dict[str, dict[str, str]] = {}
        previewed_indices: set[str] = set()
        token_usage: dict[str, Any] | None = None
        reported_model: str | None = None
        provider_request_id: str | None = None
        saw_explicit_reasoning_field = False
        think_splitter = _ThinkTagStreamSplitter()

        with closing_provider_stream(stream):
            for raw_chunk in stream:
                chunk = raw_chunk.model_dump() if hasattr(raw_chunk, "model_dump") else raw_chunk
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("model"):
                    reported_model = str(chunk["model"])
                if chunk.get("id"):
                    provider_request_id = str(chunk["id"])
                usage = chunk.get("usage")
                if isinstance(usage, dict):
                    token_usage = usage
                choices = chunk.get("choices") if isinstance(chunk.get("choices"), list) else []
                for choice in choices:
                    if not isinstance(choice, dict):
                        continue
                    delta = choice.get("delta")
                    if not isinstance(delta, dict):
                        continue
                    reasoning_piece = delta.get("reasoning_content")
                    if not isinstance(reasoning_piece, str) or not reasoning_piece:
                        reasoning_piece = delta.get("reasoning")
                    if isinstance(reasoning_piece, str) and reasoning_piece:
                        if not saw_explicit_reasoning_field:
                            for kind, piece in think_splitter.finish():
                                if kind == "reasoning":
                                    reasoning_chunks.append(piece)
                                    yield ModelStreamEvent(kind="reasoning_delta", text=piece)
                                else:
                                    if think_splitter.saw_think and not chunks:
                                        piece = piece.lstrip("\r\n")
                                        if not piece:
                                            continue
                                    chunks.append(piece)
                                    yield ModelStreamEvent(kind="text_delta", text=piece)
                        saw_explicit_reasoning_field = True
                        reasoning_chunks.append(reasoning_piece)
                        yield ModelStreamEvent(kind="reasoning_delta", text=reasoning_piece)
                    content = delta.get("content")
                    if isinstance(content, str) and content:
                        if saw_explicit_reasoning_field:
                            chunks.append(content)
                            yield ModelStreamEvent(kind="text_delta", text=content)
                        else:
                            for kind, piece in think_splitter.feed(content):
                                if kind == "reasoning":
                                    reasoning_chunks.append(piece)
                                    yield ModelStreamEvent(kind="reasoning_delta", text=piece)
                                else:
                                    # Trim leading newlines immediately after </think> before first visible text.
                                    if think_splitter.saw_think and not chunks:
                                        piece = piece.lstrip("\r\n")
                                        if not piece:
                                            continue
                                    chunks.append(piece)
                                    yield ModelStreamEvent(kind="text_delta", text=piece)
                    for item in delta.get("tool_calls") if isinstance(delta.get("tool_calls"), list) else []:
                        if not isinstance(item, dict):
                            continue
                        index = str(item.get("index") if item.get("index") is not None else len(tool_chunks))
                        current = tool_chunks.setdefault(index, {"id": "", "name": "", "args": ""})
                        if item.get("id"):
                            current["id"] += str(item["id"])
                        function = item.get("function") if isinstance(item.get("function"), dict) else {}
                        if function.get("name"):
                            current["name"] += str(function["name"])
                        arg_delta = str(function.get("arguments") or "")
                        if arg_delta:
                            current["args"] += arg_delta
                        if current["name"] and index not in previewed_indices:
                            if not saw_explicit_reasoning_field:
                                for kind, piece in think_splitter.finish():
                                    if kind == "reasoning":
                                        reasoning_chunks.append(piece)
                                        yield ModelStreamEvent(kind="reasoning_delta", text=piece)
                                    else:
                                        if think_splitter.saw_think and not chunks:
                                            piece = piece.lstrip("\r\n")
                                            if not piece:
                                                continue
                                        chunks.append(piece)
                                        yield ModelStreamEvent(kind="text_delta", text=piece)
                            previewed_indices.add(index)
                            yield ModelStreamEvent(
                                kind="tool_call_preview",
                                tool_index=index,
                                tool_call_id=current["id"] or None,
                                tool_name=name_map.get(current["name"], current["name"]),
                                arguments_delta=arg_delta,
                            )

        if not saw_explicit_reasoning_field:
            for kind, piece in think_splitter.finish():
                if kind == "reasoning":
                    reasoning_chunks.append(piece)
                    yield ModelStreamEvent(kind="reasoning_delta", text=piece)
                else:
                    if think_splitter.saw_think and not chunks:
                        piece = piece.lstrip("\r\n")
                        if not piece:
                            continue
                    chunks.append(piece)
                    yield ModelStreamEvent(kind="text_delta", text=piece)

        reasoning_text = "".join(reasoning_chunks)
        reasoning_items = (
            [
                {
                    "protocol": self.capabilities.protocol,
                    "kind": "chat_reasoning_content",
                    "item": {"reasoning_content": reasoning_text},
                }
            ]
            if reasoning_text
            else []
        )
        return SingleTurnResult(
            text="".join(chunks),
            reasoning_text=reasoning_text,
            reasoning_items=reasoning_items,
            tool_calls=self._build_tool_calls_from_chunks(tool_chunks, name_map),
            chunks=chunks,
            token_usage=token_usage,
            reported_model=reported_model,
            provider_request_id=provider_request_id,
            protocol=self.capabilities.protocol,
        )


class DashScopeChatSingleTurnProvider(OpenAIChatSingleTurnProvider):
    protocol: ProviderProtocol = "dashscope_chat"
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
        usage_recorder: Callable[..., str | None] | None = None,
    ) -> None:
        super().__init__(
            binding=binding,
            transport=transport,
            resolve_dispatch_credential=resolve_dispatch_credential,
            model_name=model_name,
            supports_vision=supports_vision,
            prompt_cache_enabled=prompt_cache_enabled,
            max_output_tokens=max_output_tokens,
            usage_session_factory=usage_session_factory,
            endpoint_url_builder=dashscope_compatible_endpoint_url,
            usage_recorder=usage_recorder,
        )


class OpenAIResponsesSingleTurnProvider(SingleTurnModelProvider):
    protocol: ProviderProtocol = "openai_responses"
    trace_protocol_name: str = "responses"

    def _to_responses_input(self, messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for message in messages:
            role = str(message.get("role") or "user")
            if role == "system":
                items.append(responses_system_message(_content_to_plain_text(message.get("content", ""))))
            elif role == "user":
                content = message.get("content", "")
                if isinstance(content, str):
                    items.append(responses_text_message("user", content))
                else:
                    items.append(
                        {
                            "type": "message",
                            "role": "user",
                            "content": _normalize_responses_user_content(content),
                        }
                    )
            elif role == "assistant":
                same_protocol_reasoning = filter_reasoning_items_for_protocol(
                    message.get("reasoning_items") if isinstance(message.get("reasoning_items"), Sequence) else None,
                    target_protocol="openai_responses",
                )
                items.extend(same_protocol_reasoning)
                text = _content_to_plain_text(message.get("content", ""))
                if text:
                    items.append(
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": text}],
                        }
                    )
                raw_calls = message.get("tool_calls")
                if isinstance(raw_calls, list):
                    for call in raw_calls:
                        if not isinstance(call, Mapping):
                            continue
                        items.append(self._responses_function_call_input_item(call))
            elif role == "tool":
                items.append(
                    {
                        "type": "function_call_output",
                        "call_id": str(message.get("tool_call_id") or ""),
                        "output": _content_to_plain_text(message.get("content", "")),
                    }
                )
        return items

    def _responses_function_call_input_item(self, call: Mapping[str, Any]) -> dict[str, Any]:
        raw = call.get("_raw")
        call_id = str(call.get("call_id") or call.get("id") or "")
        fn = call.get("function") if isinstance(call.get("function"), Mapping) else {}
        wire_name = str(call.get("name") or fn.get("name") or "")
        arguments = call.get("arguments")
        if arguments is None and "arguments" in fn:
            arguments = fn.get("arguments")
        if arguments is None:
            arguments = json.dumps(call.get("args") or {}, ensure_ascii=False, default=str)
        elif not isinstance(arguments, str):
            arguments = json.dumps(arguments, ensure_ascii=False, default=str)
        if isinstance(raw, Mapping):
            item = dict(raw)
            item["call_id"] = call_id
            item["name"] = wire_name
            item["arguments"] = arguments
            item.setdefault("type", "function_call")
            item.setdefault("status", "completed")
            return item
        return {
            "type": "function_call",
            "call_id": call_id,
            "name": wire_name,
            "arguments": arguments,
            "status": "completed",
        }

    def _responses_function_call_from_item(self, item: Any) -> dict[str, Any] | None:
        payload = dump_value(item)
        if not isinstance(payload, dict) or payload.get("type") != "function_call":
            return None
        args = payload.get("arguments")
        parsed = parse_tool_arguments(args)
        call: dict[str, Any] = {
            "id": payload.get("call_id") or payload.get("id") or payload.get("item_id"),
            "name": payload.get("name"),
            "args": parsed.args,
            "_raw": payload,
        }
        if parsed.error:
            call["argsError"] = parsed.error
        if parsed.repairs:
            call["argsRepairs"] = list(parsed.repairs)
        return call

    def _responses_reasoning_item(self, item: Any) -> dict[str, Any] | None:
        payload = dump_value(item)
        if not isinstance(payload, dict) or payload.get("type") != "reasoning":
            return None
        return dict(payload)

    def _responses_output_text(self, response: Any) -> str:
        direct_text = field_value(response, "output_text")
        if isinstance(direct_text, str) and direct_text:
            return direct_text
        output = field_value(response, "output")
        if not isinstance(output, list):
            return ""
        parts: list[str] = []
        for item in output:
            payload = dump_value(item)
            if not isinstance(payload, Mapping) or payload.get("type") != "message":
                continue
            for block in payload.get("content") if isinstance(payload.get("content"), list) else []:
                if isinstance(block, Mapping) and block.get("type") in {"output_text", "text"}:
                    text = block.get("text")
                    if isinstance(text, str) and text:
                        parts.append(text)
        return "".join(parts)

    def _responses_reasoning_summary_text(self, reasoning_items: Sequence[Mapping[str, Any]]) -> str:
        parts: list[str] = []
        for item in reasoning_items:
            summary = item.get("summary")
            if isinstance(summary, list):
                for entry in summary:
                    if isinstance(entry, Mapping) and isinstance(entry.get("text"), str):
                        parts.append(entry["text"])
        return "".join(parts)

    def _merge_reasoning_item(
        self,
        collected: list[dict[str, Any]],
        index_by_key: dict[str, int],
        raw_item: dict[str, Any],
    ) -> None:
        item_id = raw_item.get("id")
        key = f"id:{item_id}" if isinstance(item_id, str) and item_id else f"json:{canonical_json(raw_item)}"
        if key in index_by_key:
            collected[index_by_key[key]] = raw_item
        else:
            index_by_key[key] = len(collected)
            collected.append(raw_item)

    def _responses_event_error(self, event: Any) -> str:
        payload = dump_value(event)
        if not isinstance(payload, dict):
            return "provider_responses_failed"
        nested_response = payload.get("response") if isinstance(payload.get("response"), Mapping) else {}
        raw_error = payload.get("error") or nested_response.get("error")
        raw_incomplete = payload.get("incomplete_details") or nested_response.get("incomplete_details")
        safe: dict[str, Any] = {}
        event_type = payload.get("type")
        if isinstance(event_type, str) and event_type:
            safe["type"] = event_type
        status = payload.get("status") or nested_response.get("status")
        if isinstance(status, str) and status:
            safe["status"] = status
        if isinstance(raw_error, Mapping):
            err_summary: dict[str, Any] = {}
            for key in ("code", "type", "param", "message"):
                val = raw_error.get(key)
                if isinstance(val, str) and val:
                    err_summary[key] = val[:240]
            if err_summary:
                safe["error"] = err_summary
        elif isinstance(raw_error, str) and raw_error:
            safe["error"] = raw_error[:240]
        if isinstance(raw_incomplete, Mapping):
            reason = raw_incomplete.get("reason")
            if isinstance(reason, str) and reason:
                safe["incomplete_details"] = {"reason": reason}
        if not safe:
            return "provider_responses_failed"
        return json.dumps(safe, ensure_ascii=False, sort_keys=True)

    def _effective_reasoning_config(
        self,
        request: SingleTurnRequest,
    ) -> tuple[str | None, bool, bool]:
        binding_options = self.binding.options if self.binding is not None else {}
        explicit_none = (
            isinstance(request.reasoning_effort, str)
            and request.reasoning_effort.strip().lower() in {"none", "no_think"}
        )
        if request.reasoning_effort is not None:
            effort = _normalized_reasoning_effort(
                request.reasoning_effort,
                allow_explicit_none=request.send_explicit_none_effort,
            )
        else:
            effort = _normalized_reasoning_effort(binding_options.get("reasoning_effort"))
        if _is_active_reasoning_effort(effort):
            reasoning_active = True
        elif explicit_none and (
            request.send_explicit_none_effort or not _is_openai_reasoning_model(self.model_name)
        ):
            reasoning_active = False
        else:
            reasoning_active = self.capabilities.reasoning_mode == "openai_reasoning_effort"
        if request.include_encrypted_reasoning is not None:
            include_encrypted = bool(request.include_encrypted_reasoning)
        elif "include_encrypted_reasoning" in binding_options:
            include_encrypted = bool(binding_options["include_encrypted_reasoning"])
        else:
            # With `store=False`, OpenAI Responses requires requesting encrypted
            # reasoning items so subsequent turns can roundtrip them safely.
            include_encrypted = reasoning_active
        return effort, reasoning_active, include_encrypted

    def _build_payload(
        self,
        *,
        request_input: list[dict[str, Any]],
        model_tools: list[dict[str, Any]],
        request: SingleTurnRequest,
        effective_temperature: float | None,
        effective_effort: str | None,
        reasoning_active: bool,
        include_encrypted: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model_name,
            "input": request_input,
            "max_output_tokens": self._resolve_output_cap(request.max_output_tokens),
            "store": False,
        }
        if request.stream:
            payload["stream"] = True
        if effective_temperature is not None:
            payload["temperature"] = effective_temperature
        if self.capabilities.supports_prompt_cache and request.prompt_cache_options:
            payload.update(prompt_cache_api_params(request.prompt_cache_options))
        if model_tools:
            payload["tools"] = model_tools
        if effective_effort:
            reasoning_payload: dict[str, Any] = {"effort": effective_effort}
            if reasoning_active and request.reasoning_summary:
                reasoning_payload["summary"] = request.reasoning_summary
            payload["reasoning"] = reasoning_payload
        if include_encrypted and reasoning_active:
            payload["include"] = ["reasoning.encrypted_content"]
        return payload

    def stream_turn(self, request: SingleTurnRequest) -> Iterator[ModelStreamEvent]:
        # Check execution lease BEFORE writing any durable trace exchange row.
        check_dispatch_guard()
        request_input = self._to_responses_input(request.messages)
        effective_strict = self.effective_strict_tools(request.strict_tools)
        name_map = {model_tool_name(tool.name): tool.name for tool in request.tools}
        tool_pairs = [
            (tool, responses_tool_definition_to_model_tool(tool, strict=effective_strict))
            for tool in request.tools
        ]
        strict_schemas_by_name = {
            tool.name: build_model_tool_parameters(tool)[1]
            for tool, model_tool in tool_pairs
            if model_tool.get("strict") is True
        }
        model_tools = sorted(
            [model_tool for _, model_tool in tool_pairs],
            key=lambda item: str(item.get("name") or ""),
        )
        effective_effort, reasoning_active, include_encrypted = self._effective_reasoning_config(request)
        effective_temp = _effective_temperature(
            self.capabilities,
            request.temperature,
            reasoning_active=True if reasoning_active else None,
        )
        effective_reasoning_mode = (
            "openai_reasoning_effort"
            if reasoning_active
            else "none"
        )
        trace_mode = request.trace_mode or ("responses_stream" if request.stream else "responses")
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
        if effective_temp is not None:
            trace_options["temperature"] = effective_temp
        if effective_effort is not None:
            trace_options["reasoningEffort"] = effective_effort
        if include_encrypted and reasoning_active:
            trace_options["includeEncryptedReasoning"] = True
        if request.trace_request_options:
            trace_options.update(request.trace_request_options)

        trace_recorder = request.trace_recorder
        exchange = (
            trace_recorder.start_exchange(
                span_id=None,
                provider_round=request.trace_round,
                attempt_index=request.trace_attempt,
                mode=trace_mode,
                model=self.model_name,
                request_messages=request_input,
                request_tools=model_tools,
                request_options=trace_options,
            )
            if trace_recorder is not None
            else None
        )
        payload = self._build_payload(
            request_input=request_input,
            model_tools=model_tools,
            request=request,
            effective_temperature=effective_temp,
            effective_effort=effective_effort,
            reasoning_active=reasoning_active,
            include_encrypted=include_encrypted,
        )
        completed_response: Any | None = None
        streamed_text_chunks: list[str] = []
        reasoning_chunks: list[str] = []
        raw_reasoning_items: list[dict[str, Any]] = []
        reasoning_index_by_key: dict[str, int] = {}
        raw_tool_calls: list[dict[str, Any]] = []
        completed_calls: list[dict[str, Any]] = []
        previewed_calls: set[str] = set()
        dispatched_at = utcnow()
        completed = False

        def _record_incomplete_usage(incomplete_response: Any) -> None:
            incomplete_usage = field_value(incomplete_response, "usage")
            if incomplete_usage is None:
                return
            dumped_usage = dump_value(incomplete_usage)
            partial_result = SingleTurnResult(
                text="".join(streamed_text_chunks),
                reasoning_text="".join(reasoning_chunks),
                token_usage=dumped_usage if isinstance(dumped_usage, dict) else None,
                reported_model=(
                    str(field_value(incomplete_response, "model"))
                    if field_value(incomplete_response, "model")
                    else None
                ),
                provider_request_id=(
                    str(field_value(incomplete_response, "id"))
                    if field_value(incomplete_response, "id")
                    else None
                ),
                protocol="openai_responses",
                raw_response=incomplete_response,
            )
            self._record_usage(
                usage_attribution=request.usage_attribution,
                wire_messages=request_input,
                raw_usage=incomplete_usage,
                result=partial_result,
                dispatched_at=dispatched_at,
                provider_outcome=ModelUsageProviderOutcome.FAILED_BILLED,
            )

        try:
            upstream = self._dispatch_request(
                suffix="responses",
                payload=payload,
                guard_checked_for_first_attempt=True,
            )
            if not request.stream:
                completed_response = upstream
                resp_status = str(field_value(completed_response, "status") or "").strip().lower()
                if resp_status == "incomplete":
                    _record_incomplete_usage(completed_response)
                    raise RuntimeError(self._responses_event_error(completed_response))
                if resp_status == "failed":
                    raise RuntimeError(self._responses_event_error(completed_response))
                output_items = field_value(completed_response, "output")
                if isinstance(output_items, list):
                    for item in output_items:
                        reasoning = self._responses_reasoning_item(item)
                        if reasoning is not None:
                            self._merge_reasoning_item(raw_reasoning_items, reasoning_index_by_key, reasoning)
                        call = self._responses_function_call_from_item(item)
                        if call is not None:
                            completed_calls.append(call)
                summary_text = self._responses_reasoning_summary_text(raw_reasoning_items)
                if summary_text:
                    reasoning_chunks.append(summary_text)
                    yield ModelStreamEvent(kind="reasoning_delta", text=summary_text)
                non_stream_text = self._responses_output_text(completed_response)
                if non_stream_text:
                    streamed_text_chunks.append(non_stream_text)
                    yield ModelStreamEvent(kind="text_delta", text=non_stream_text)
            else:
                with closing_provider_stream(upstream):
                    for event in upstream:
                        event_type = str(field_value(event, "type") or "")
                        if event_type == "response.output_text.delta":
                            delta = str(field_value(event, "delta") or "")
                            if delta:
                                streamed_text_chunks.append(delta)
                                yield ModelStreamEvent(kind="text_delta", text=delta)
                        elif event_type in {
                            "response.reasoning_summary_text.delta",
                            "response.reasoning_text.delta",
                        }:
                            delta = str(field_value(event, "delta") or "")
                            if delta:
                                reasoning_chunks.append(delta)
                                yield ModelStreamEvent(kind="reasoning_delta", text=delta)
                        elif event_type == "response.output_item.added":
                            item_dict = dump_value(field_value(event, "item"))
                            if isinstance(item_dict, Mapping) and item_dict.get("type") == "function_call":
                                wire_name = str(item_dict.get("name") or "")
                                call_id = str(item_dict.get("call_id") or item_dict.get("id") or "")
                                preview_key = call_id or wire_name
                                if wire_name and preview_key not in previewed_calls:
                                    previewed_calls.add(preview_key)
                                    yield ModelStreamEvent(
                                        kind="tool_call_preview",
                                        tool_call_id=call_id or None,
                                        tool_name=name_map.get(wire_name, wire_name),
                                    )
                        elif event_type == "response.output_item.done":
                            item = field_value(event, "item")
                            reasoning = self._responses_reasoning_item(item)
                            if reasoning is not None:
                                self._merge_reasoning_item(raw_reasoning_items, reasoning_index_by_key, reasoning)
                            call = self._responses_function_call_from_item(item)
                            if call is not None:
                                raw_tool_calls.append(call)
                                wire_name = str(call.get("name") or "")
                                call_id = str(call.get("id") or "")
                                preview_key = call_id or wire_name
                                if wire_name and preview_key not in previewed_calls:
                                    previewed_calls.add(preview_key)
                                    yield ModelStreamEvent(
                                        kind="tool_call_preview",
                                        tool_call_id=call_id or None,
                                        tool_name=name_map.get(wire_name, wire_name),
                                    )
                        elif event_type == "response.function_call_arguments.done":
                            call = self._responses_function_call_from_item(event)
                            if call is not None:
                                raw_tool_calls.append(call)
                        elif event_type == "response.completed":
                            completed_response = field_value(event, "response") or event
                        elif event_type == "response.incomplete":
                            incomplete_response = field_value(event, "response") or event
                            completed_response = incomplete_response
                            _record_incomplete_usage(incomplete_response)
                            raise RuntimeError(self._responses_event_error(event))
                        elif event_type == "response.failed":
                            completed_response = field_value(event, "response") or event
                            raise RuntimeError(self._responses_event_error(event))
                if completed_response is None:
                    raise RuntimeError("provider_responses_completion_missing")
                output_items = field_value(completed_response, "output")
                if isinstance(output_items, list):
                    for item in output_items:
                        reasoning = self._responses_reasoning_item(item)
                        if reasoning is not None:
                            self._merge_reasoning_item(raw_reasoning_items, reasoning_index_by_key, reasoning)
                        call = self._responses_function_call_from_item(item)
                        if call is not None:
                            completed_calls.append(call)
        except ExecutionLeaseLost:
            # An evicted worker must stop immediately without mutating durable trace rows.
            raise
        except AIExecutionCancelled as exc:
            if exchange is not None:
                exchange.fail(
                    error_code="run_cancelled",
                    error_message=str(exc) or "cancelled",
                    response_message=completed_response,
                )
            raise
        except GeneratorExit:
            if not completed and exchange is not None:
                exchange.fail(
                    error_code="stream_aborted",
                    error_message="stream closed before completion",
                    response_message=completed_response,
                )
            raise
        except ModelUsageError as exc:
            if exchange is not None:
                exchange.fail(error_code=exc.code, error_message=str(exc), response_message=completed_response)
            raise
        except Exception as exc:
            if exchange is not None:
                exchange.fail(
                    error_code="provider_stream_failed" if request.stream else "provider_unavailable",
                    error_message=str(exc),
                    response_message=completed_response,
                )
            raise

        deduped_calls = dedupe_responses_tool_calls(raw_tool_calls + completed_calls)
        structured_calls = [
            SingleTurnToolCall(
                id=str(call.get("id") or f"call_{idx}"),
                name=resolved_name,
                model_name=str(call.get("name") or ""),
                args=(
                    strip_strict_mode_nulls(raw_args, strict_schemas_by_name[resolved_name])
                    if resolved_name in strict_schemas_by_name
                    else raw_args
                ),
                raw=call.get("_raw") if isinstance(call.get("_raw"), dict) else None,
                synthetic_id=not bool(call.get("id")),
                args_error=str(call.get("argsError")) if call.get("argsError") else None,
                args_repairs=tuple(str(item) for item in call.get("argsRepairs") or ()),
            )
            for idx, call in enumerate(deduped_calls, start=1)
            for resolved_name in (name_map.get(str(call.get("name") or ""), str(call.get("name") or "")),)
            for raw_args in (call.get("args") if isinstance(call.get("args"), dict) else {},)
        ]
        reasoning_envelopes = [
            {
                "protocol": "openai_responses",
                "kind": "responses_reasoning",
                "item": raw_item,
            }
            for raw_item in raw_reasoning_items
        ]
        raw_usage = field_value(completed_response, "usage")
        usage_dict = dump_value(raw_usage) if raw_usage is not None else None
        result = SingleTurnResult(
            text="".join(streamed_text_chunks),
            reasoning_text="".join(reasoning_chunks),
            reasoning_items=reasoning_envelopes,
            tool_calls=structured_calls,
            chunks=streamed_text_chunks,
            token_usage=usage_dict if isinstance(usage_dict, dict) else None,
            reported_model=(
                str(field_value(completed_response, "model"))
                if field_value(completed_response, "model")
                else None
            ),
            provider_request_id=(
                str(field_value(completed_response, "id"))
                if field_value(completed_response, "id")
                else None
            ),
            protocol="openai_responses",
            raw_response=completed_response,
        )
        self._record_usage(
            usage_attribution=request.usage_attribution,
            wire_messages=request_input,
            raw_usage=raw_usage,
            result=result,
            dispatched_at=dispatched_at,
        )
        if exchange is not None:
            token_usage = (
                trace_recorder.extract_token_usage(completed_response)
                if trace_recorder is not None
                and hasattr(trace_recorder, "extract_token_usage")
                and completed_response is not None
                else None
            )
            has_output = bool(result.text.strip() or result.tool_calls)
            exchange.finish(
                response_message=completed_response or {},
                response_text=result.text.strip() or None,
                response_tool_calls=deduped_calls,
                stream_chunks=trace_recorder.stream_chunks_payload(streamed_text_chunks),
                token_usage=token_usage,
                status="completed" if has_output else "failed",
                error_code=None if has_output else "provider_empty_response",
                error_message=None if has_output else "empty model response",
            )
        completed = True
        yield ModelStreamEvent(kind="turn_completed", result=result)
