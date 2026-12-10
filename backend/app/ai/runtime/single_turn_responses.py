"""OpenAI Responses API single-turn provider."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime
import json
from typing import Any

from app.ai.runtime.execution_guard import check_dispatch_guard
from app.ai.runtime.family_transport import closing_provider_stream
from app.ai.runtime.messages import (
    dump_value,
    field_value,
    responses_system_message,
    responses_text_message,
)
from app.ai.runtime.prompt_cache import canonical_json, prompt_cache_api_params
from app.ai.runtime.single_turn_base import (
    ModelStreamEvent,
    ProviderProtocol,
    SingleTurnModelProvider,
    SingleTurnRequest,
    SingleTurnResult,
    SingleTurnToolCall,
    _content_to_plain_text,
    _effective_temperature,
    _is_active_reasoning_effort,
    _is_openai_reasoning_model,
    _normalize_responses_user_content,
    _normalized_reasoning_effort,
    filter_reasoning_items_for_protocol,
)
from app.ai.runtime.tooling import (
    build_model_tool_parameters,
    dedupe_responses_tool_calls,
    model_tool_name,
    parse_tool_arguments,
    responses_tool_definition_to_model_tool,
)
from app.core.enums import ModelUsageProviderOutcome
from app.core.utils import utcnow
from app.services.ai_contracts.drafts import strip_strict_mode_nulls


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
        effective_stream: bool,
        effective_temperature: float | None,
        effective_effort: str | None,
        reasoning_active: bool,
        include_encrypted: bool,
    ) -> dict[str, Any]:
        output_cap = self._resolve_output_cap(request.max_output_tokens)
        payload: dict[str, Any] = {
            "model": self.model_name,
            "input": request_input,
            "store": False,
        }
        if output_cap is not None:
            payload["max_output_tokens"] = output_cap
        if effective_stream:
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

    def _collect_completed_output_items(
        self,
        completed_response: Any,
        *,
        raw_reasoning_items: list[dict[str, Any]],
        reasoning_index_by_key: dict[str, int],
        completed_calls: list[dict[str, Any]],
    ) -> None:
        output_items = field_value(completed_response, "output")
        if not isinstance(output_items, list):
            return
        for item in output_items:
            reasoning = self._responses_reasoning_item(item)
            if reasoning is not None:
                self._merge_reasoning_item(raw_reasoning_items, reasoning_index_by_key, reasoning)
            call = self._responses_function_call_from_item(item)
            if call is not None:
                completed_calls.append(call)

    def _consume_non_streaming_response(
        self,
        upstream: Any,
        *,
        streamed_text_chunks: list[str],
        reasoning_chunks: list[str],
        raw_reasoning_items: list[dict[str, Any]],
        reasoning_index_by_key: dict[str, int],
        completed_calls: list[dict[str, Any]],
        record_incomplete_usage: Callable[[Any], None],
        set_completed_response: Callable[[Any], None],
    ) -> Iterator[ModelStreamEvent]:
        set_completed_response(upstream)
        resp_status = str(field_value(upstream, "status") or "").strip().lower()
        if resp_status == "incomplete":
            record_incomplete_usage(upstream)
            raise RuntimeError(self._responses_event_error(upstream))
        if resp_status == "failed":
            raise RuntimeError(self._responses_event_error(upstream))
        self._collect_completed_output_items(
            upstream,
            raw_reasoning_items=raw_reasoning_items,
            reasoning_index_by_key=reasoning_index_by_key,
            completed_calls=completed_calls,
        )
        summary_text = self._responses_reasoning_summary_text(raw_reasoning_items)
        if summary_text:
            reasoning_chunks.append(summary_text)
            yield ModelStreamEvent(kind="reasoning_delta", text=summary_text)
        non_stream_text = self._responses_output_text(upstream)
        if non_stream_text:
            streamed_text_chunks.append(non_stream_text)
            yield ModelStreamEvent(kind="text_delta", text=non_stream_text)

    def _consume_responses_stream(
        self,
        upstream: Any,
        *,
        name_map: Mapping[str, str],
        streamed_text_chunks: list[str],
        reasoning_chunks: list[str],
        raw_reasoning_items: list[dict[str, Any]],
        reasoning_index_by_key: dict[str, int],
        raw_tool_calls: list[dict[str, Any]],
        completed_calls: list[dict[str, Any]],
        record_incomplete_usage: Callable[[Any], None],
        set_completed_response: Callable[[Any], None],
    ) -> Iterator[ModelStreamEvent]:
        previewed_calls: set[str] = set()
        completed_response: Any | None = None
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
                    set_completed_response(completed_response)
                elif event_type == "response.incomplete":
                    incomplete_response = field_value(event, "response") or event
                    completed_response = incomplete_response
                    set_completed_response(incomplete_response)
                    record_incomplete_usage(incomplete_response)
                    raise RuntimeError(self._responses_event_error(event))
                elif event_type == "response.failed":
                    completed_response = field_value(event, "response") or event
                    set_completed_response(completed_response)
                    raise RuntimeError(self._responses_event_error(event))
        if completed_response is None:
            raise RuntimeError("provider_responses_completion_missing")
        self._collect_completed_output_items(
            completed_response,
            raw_reasoning_items=raw_reasoning_items,
            reasoning_index_by_key=reasoning_index_by_key,
            completed_calls=completed_calls,
        )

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
        effective_stream = bool(request.stream and self.capabilities.supports_streaming)
        trace_mode = request.trace_mode or ("responses_stream" if effective_stream else "responses")
        extra_trace: dict[str, Any] = {}
        if effective_effort is not None:
            extra_trace["reasoningEffort"] = effective_effort
        if include_encrypted and reasoning_active:
            extra_trace["includeEncryptedReasoning"] = True
        trace_options = self._build_trace_options(
            request=request,
            trace_mode=trace_mode,
            effective_reasoning_mode=effective_reasoning_mode,
            effective_strict=effective_strict,
            strict_schemas_by_name=strict_schemas_by_name,
            effective_temperature=effective_temp,
            extra=extra_trace,
        )

        trace_recorder = request.trace_recorder
        exchange = self._start_trace_exchange(
            request=request,
            trace_mode=trace_mode,
            request_messages=request_input,
            request_tools=model_tools,
            request_options=trace_options,
        )
        payload = self._build_payload(
            request_input=request_input,
            model_tools=model_tools,
            request=request,
            effective_stream=effective_stream,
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
        dispatched_at: datetime = utcnow()
        completed = False

        def _set_completed_response(value: Any) -> None:
            nonlocal completed_response
            completed_response = value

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
            if not effective_stream:
                yield from self._consume_non_streaming_response(
                    upstream,
                    streamed_text_chunks=streamed_text_chunks,
                    reasoning_chunks=reasoning_chunks,
                    raw_reasoning_items=raw_reasoning_items,
                    reasoning_index_by_key=reasoning_index_by_key,
                    completed_calls=completed_calls,
                    record_incomplete_usage=_record_incomplete_usage,
                    set_completed_response=_set_completed_response,
                )
            else:
                yield from self._consume_responses_stream(
                    upstream,
                    name_map=name_map,
                    streamed_text_chunks=streamed_text_chunks,
                    reasoning_chunks=reasoning_chunks,
                    raw_reasoning_items=raw_reasoning_items,
                    reasoning_index_by_key=reasoning_index_by_key,
                    raw_tool_calls=raw_tool_calls,
                    completed_calls=completed_calls,
                    record_incomplete_usage=_record_incomplete_usage,
                    set_completed_response=_set_completed_response,
                )
        except BaseException as exc:
            self._fail_trace_exchange(
                exchange,
                exc,
                is_stream=effective_stream,
                completed=completed,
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
        self._finish_trace_exchange(
            exchange=exchange,
            trace_recorder=trace_recorder,
            result=result,
            response_message=completed_response or {},
            usage_source=completed_response,
            coerce_empty_usage_to_none=False,
            response_tool_calls=deduped_calls,
            stream_chunks=streamed_text_chunks,
        )
        completed = True
        yield ModelStreamEvent(kind="turn_completed", result=result)
