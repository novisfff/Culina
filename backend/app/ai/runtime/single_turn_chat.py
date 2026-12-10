"""OpenAI Chat Completions & DashScope compatible single-turn providers."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
import json
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.ai.runtime.execution_guard import check_dispatch_guard
from app.ai.runtime.family_transport import (
    closing_provider_stream,
    dashscope_compatible_endpoint_url,
)
from app.ai.runtime.messages import dump_value, field_value
from app.ai.runtime.prompt_cache import prompt_cache_api_params
from app.ai.runtime.single_turn_base import (
    ModelStreamEvent,
    ProviderProtocol,
    SingleTurnModelProvider,
    SingleTurnRequest,
    SingleTurnResult,
    SingleTurnToolCall,
    _THINK_OPEN_TAG,
    _ThinkTagStreamSplitter,
    _content_to_plain_text,
    _effective_temperature,
    _is_active_reasoning_effort,
    _is_chat_reasoning_content_model,
    _is_openai_reasoning_model,
    _normalize_chat_content,
    _normalized_reasoning_effort,
    _split_think_tags,
    filter_reasoning_items_for_protocol,
)
from app.ai.runtime.tooling import (
    build_model_tool_parameters,
    chat_tool_definition_to_model_tool,
    model_tool_name,
    parse_tool_arguments,
)
from app.core.utils import utcnow
from app.services.ai_contracts.drafts import strip_strict_mode_nulls
from app.services.family_model_settings.transport import ProviderTransport
from app.services.family_model_settings.types import (
    DispatchCredential,
    ResolvedCapabilityBinding,
)


def _emit_think_pieces(
    pieces: Sequence[tuple[Literal["reasoning", "text"], str]],
    *,
    think_splitter: _ThinkTagStreamSplitter,
    reasoning_chunks: list[str],
    chunks: list[str],
) -> Iterator[ModelStreamEvent]:
    for kind, piece in pieces:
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
        effective_stream: bool,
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
        }
        if output_cap is not None:
            payload[token_cap_key] = output_cap
        # DashScope compatible-mode uses implicit server-side prefix caching and
        # does not accept OpenAI-only prompt_cache_key / prompt_cache_retention.
        if (
            self.capabilities.supports_prompt_cache
            and self.protocol != "dashscope_chat"
            and request.prompt_cache_options
        ):
            payload.update(prompt_cache_api_params(request.prompt_cache_options))
        if effective_temperature is not None:
            payload["temperature"] = effective_temperature
        if effective_enable_thinking is not None:
            payload["enable_thinking"] = effective_enable_thinking
        if effective_reasoning_effort is not None:
            payload["reasoning_effort"] = effective_reasoning_effort
        if effective_stream:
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
        effective_stream = bool(request.stream and self.capabilities.supports_streaming)
        extra_trace: dict[str, Any] = {}
        if effective_enable_thinking is not None:
            extra_trace["enableThinking"] = effective_enable_thinking
        if effective_reasoning_effort is not None:
            extra_trace["reasoningEffort"] = effective_reasoning_effort
        if effective_stream:
            extra_trace["streamOptions"] = {"includeUsage": True}
        trace_options = self._build_trace_options(
            request=request,
            trace_mode=request.trace_mode,
            effective_reasoning_mode=effective_reasoning_mode,
            effective_strict=effective_strict,
            strict_schemas_by_name=strict_schemas_by_name,
            effective_temperature=effective_temp,
            extra=extra_trace,
        )

        trace_recorder = request.trace_recorder
        exchange = self._start_trace_exchange(
            request=request,
            trace_mode=request.trace_mode,
            request_messages=wire_messages,
            request_tools=model_tools,
            request_options=trace_options,
        )
        payload = self._build_payload(
            wire_messages=wire_messages,
            model_tools=model_tools,
            request=request,
            effective_stream=effective_stream,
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
            if not effective_stream:
                result = self._parse_non_streaming_response(upstream, name_map=name_map)
                if result.reasoning_text:
                    yield ModelStreamEvent(kind="reasoning_delta", text=result.reasoning_text)
                if result.text:
                    yield ModelStreamEvent(kind="text_delta", text=result.text)
            else:
                result = yield from self._consume_chat_stream(upstream, name_map=name_map)
        except BaseException as exc:
            self._fail_trace_exchange(
                exchange,
                exc,
                is_stream=effective_stream,
                completed=completed,
                response_message={},
            )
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
        self._finish_trace_exchange(
            exchange=exchange,
            trace_recorder=trace_recorder,
            result=result,
            response_message=self._assistant_trace_message(result),
            usage_source={"usage": result.token_usage} if result.token_usage is not None else None,
            coerce_empty_usage_to_none=True,
            response_tool_calls=(
                [{"id": call.id, "name": call.model_name, "args": call.args} for call in result.tool_calls]
                if effective_stream
                else None
            ),
            stream_chunks=result.chunks if effective_stream else None,
        )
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
                        delta = choice.get("message")
                    if not isinstance(delta, dict):
                        continue
                    reasoning_piece = delta.get("reasoning_content")
                    if not isinstance(reasoning_piece, str) or not reasoning_piece:
                        reasoning_piece = delta.get("reasoning")
                    if isinstance(reasoning_piece, str) and reasoning_piece:
                        if not saw_explicit_reasoning_field:
                            yield from _emit_think_pieces(
                                think_splitter.finish(),
                                think_splitter=think_splitter,
                                reasoning_chunks=reasoning_chunks,
                                chunks=chunks,
                            )
                        saw_explicit_reasoning_field = True
                        reasoning_chunks.append(reasoning_piece)
                        yield ModelStreamEvent(kind="reasoning_delta", text=reasoning_piece)
                    content = delta.get("content")
                    if isinstance(content, str) and content:
                        if saw_explicit_reasoning_field:
                            chunks.append(content)
                            yield ModelStreamEvent(kind="text_delta", text=content)
                        else:
                            yield from _emit_think_pieces(
                                think_splitter.feed(content),
                                think_splitter=think_splitter,
                                reasoning_chunks=reasoning_chunks,
                                chunks=chunks,
                            )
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
                                yield from _emit_think_pieces(
                                    think_splitter.finish(),
                                    think_splitter=think_splitter,
                                    reasoning_chunks=reasoning_chunks,
                                    chunks=chunks,
                                )
                            previewed_indices.add(index)
                            yield ModelStreamEvent(
                                kind="tool_call_preview",
                                tool_index=index,
                                tool_call_id=current["id"] or None,
                                tool_name=name_map.get(current["name"], current["name"]),
                                arguments_delta=arg_delta,
                            )

        if not saw_explicit_reasoning_field:
            yield from _emit_think_pieces(
                think_splitter.finish(),
                think_splitter=think_splitter,
                reasoning_chunks=reasoning_chunks,
                chunks=chunks,
            )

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
