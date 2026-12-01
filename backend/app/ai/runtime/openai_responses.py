from __future__ import annotations

from app.ai.runtime.execution_guard import check_dispatch_guard

from datetime import datetime
import json
import logging
from collections.abc import Generator, Iterator, Mapping, Sequence
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.ai.errors import (
    AIExecutionCancelled,
    ApprovalRequired,
    AutoExecutionBlockRequired,
    HumanInputRequired,
    ToolBudgetHardStop,
)
from app.ai.runtime.messages import dump_value, field_value, responses_input, responses_system_message, responses_text_message
from app.ai.runtime.family_transport import DeferredBindingTransport, closing_provider_stream
from app.ai.runtime.prompt_cache import (
    canonical_json,
    create_stream_with_unsupported_param_fallback,
    prompt_cache_api_params,
    prompt_cache_request_options,
)
from app.ai.runtime.tool_loop import (
    MAX_ROUNDS_FINALIZATION_PROMPT,
    max_rounds_finalization_round,
    max_rounds_finalization_trace_options,
)
from app.ai.runtime.tooling import (
    dedupe_responses_tool_calls,
    invoke_tool_handler,
    json_object,
    model_tool_name,
    responses_tool_definition_to_model_tool,
    tool_error_message,
)
from app.ai.tools.base import ToolDefinition
from app.ai.runtime.types import (
    AssistantMessageHandler,
    BaseChatProvider,
    ChatProviderResult,
    ProviderUserContent,
    ToolCallHandler,
    ToolPreviewHandler,
    ToolProvider,
    attach_provider_control_flow_metadata,
)
from app.core.utils import utcnow
from app.db.session import SessionLocal
from app.services.model_usage.errors import ModelUsageContractError, ModelUsageError
from app.services.model_usage.simple_recorder import (
    build_llm_usage_meters,
    build_simple_usage_record_for_binding,
    estimate_llm_output_tokens,
    record_simple_usage,
)
from app.services.model_usage.types import UsageAttribution
from app.services.family_model_settings.transport import ProviderTransport
from app.services.family_model_settings.types import (
    DispatchCredential,
    ResolvedCapabilityBinding,
)

logger = logging.getLogger(__name__)


class OpenAIResponsesChatProvider(BaseChatProvider):
    def __init__(
        self,
        *,
        binding: ResolvedCapabilityBinding | None = None,
        transport: ProviderTransport | None = None,
        resolve_dispatch_credential: Callable[
            [ResolvedCapabilityBinding, str | None], DispatchCredential
        ]
        | None = None,
        # Retained only for fake-client test compatibility while the old suite
        # is migrated.  They do not create or retain an SDK client/key.
        api_base: str | None = None,
        api_key: str | None = None,
        model_name: str | None = None,
        timeout_seconds: float | None = None,
        supports_vision: bool | None = None,
        prompt_cache_enabled: bool | None = None,
        max_output_tokens: int | None = None,
        usage_session_factory: Callable[[], Session] | None = None,
        fallback_model: str = "",
        fallback_max_output_tokens: int = 0,
        fallback_provider: OpenAIResponsesChatProvider | None = None,
    ) -> None:
        del api_base, api_key, timeout_seconds
        options = binding.options if binding is not None else {}
        resolved_model_name = binding.requested_model if binding is not None else (model_name or "")
        resolved_supports_vision = (
            bool(options.get("supports_vision", False))
            if binding is not None and supports_vision is None
            else bool(supports_vision)
        )
        resolved_prompt_cache_enabled = (
            bool(options.get("prompt_cache_enabled", True))
            if binding is not None and prompt_cache_enabled is None
            else (True if prompt_cache_enabled is None else prompt_cache_enabled)
        )
        configured_output_cap = options.get("max_output_tokens") if binding is not None else None
        resolved_output_cap = (
            configured_output_cap
            if max_output_tokens is None and isinstance(configured_output_cap, int)
            else (max_output_tokens if max_output_tokens is not None else 1024)
        )
        if not resolved_model_name:
            raise ValueError("family_model_llm_model_required")
        if isinstance(resolved_output_cap, bool) or not isinstance(resolved_output_cap, int):
            raise ValueError("max_output_tokens must be positive")
        if resolved_output_cap <= 0 or fallback_max_output_tokens < 0:
            raise ValueError("max_output_tokens must be positive")
        if binding is not None and (transport is None or resolve_dispatch_credential is None):
            raise ValueError("family_model_llm_transport_required")
        self.binding = binding
        self.model_name = resolved_model_name
        self.supports_vision = resolved_supports_vision
        self.prompt_cache_enabled = resolved_prompt_cache_enabled
        self.max_output_tokens = resolved_output_cap
        self.usage_session_factory = usage_session_factory
        self.fallback_model = fallback_model.strip()
        self.fallback_max_output_tokens = fallback_max_output_tokens
        self.fallback_provider = fallback_provider
        self._deferred_transport = (
            DeferredBindingTransport(
                binding=binding,
                transport=transport,
                resolve_credential=resolve_dispatch_credential,
            )
            if binding is not None and transport is not None and resolve_dispatch_credential is not None
            else None
        )
        self.client: Any | None = None

    def _dispatch_responses_request(self, request: dict[str, Any]) -> Any:
        check_dispatch_guard()
        deferred_transport = getattr(self, "_deferred_transport", None)
        if deferred_transport is not None:
            return deferred_transport.request_json(
                suffix="responses",
                payload=request,
                stream=bool(request.get("stream")),
            )
        client = getattr(self, "client", None)
        create = getattr(getattr(client, "responses", None), "create", None)
        if not callable(create):
            raise ModelUsageContractError("family_model_llm_runtime_binding_required")
        return create(**request)

    def generate(
        self,
        *,
        system: str,
        user: ProviderUserContent,
        trace_recorder: Any | None = None,
        trace_request_options: dict[str, Any] | None = None,
        usage_attribution: UsageAttribution | None = None,
    ) -> ChatProviderResult:
        return self.generate_with_tools(
            system=system,
            user=user,
            tools=lambda: [],
            tool_handler=lambda _name, _payload, _event_id=None: {},
            trace_recorder=trace_recorder,
            trace_request_options=trace_request_options,
            max_rounds=1,
            usage_attribution=usage_attribution,
        )

    def generate_with_tools(
        self,
        *,
        system: str,
        user: ProviderUserContent,
        tools: ToolProvider,
        tool_handler: ToolCallHandler,
        message_handler: AssistantMessageHandler | None = None,
        tool_preview_handler: ToolPreviewHandler | None = None,
        max_rounds: int = 8,
        trace_recorder: Any | None = None,
        trace_request_options: dict[str, Any] | None = None,
        usage_attribution: UsageAttribution | None = None,
    ) -> ChatProviderResult:
        events = self._generate_with_tools_events(
            system=system, user=user, tools=tools, tool_handler=tool_handler,
            message_handler=message_handler, tool_preview_handler=tool_preview_handler,
            max_rounds=max_rounds, trace_recorder=trace_recorder,
            trace_request_options=trace_request_options, usage_attribution=usage_attribution,
        )
        with closing_provider_stream(events):
            while True:
                try:
                    next(events)
                except StopIteration as completed:
                    return completed.value

    def _generate_with_tools_events(
        self,
        *,
        system: str,
        user: ProviderUserContent,
        tools: ToolProvider,
        tool_handler: ToolCallHandler,
        message_handler: AssistantMessageHandler | None = None,
        tool_preview_handler: ToolPreviewHandler | None = None,
        max_rounds: int = 8,
        trace_recorder: Any | None = None,
        trace_request_options: dict[str, Any] | None = None,
        usage_attribution: UsageAttribution | None = None,
    ) -> Generator[str, None, ChatProviderResult]:
        input_items = self._responses_input(user)
        requested_calls: list[dict[str, Any]] = []
        text_parts: list[str] = []
        selected_model = self.model_name
        fallback_used = False
        fallback_reason_code: str | None = None

        for _round in range(max(1, max_rounds)):
            finalization_round = max_rounds_finalization_round(
                round_index=_round,
                max_rounds=max_rounds,
                requested_tool_call_count=len(requested_calls),
            )
            current_tools = [] if finalization_round else tools()
            name_map = {self._model_tool_name(tool.name): tool.name for tool in current_tools}
            model_tools = sorted(
                [self._tool_definition_to_model_tool(tool) for tool in current_tools],
                key=lambda tool: str(tool.get("name") or ""),
            )
            finalization_input = (
                [self._responses_text_message("user", MAX_ROUNDS_FINALIZATION_PROMPT)]
                if finalization_round
                else []
            )
            request_input = [self._responses_system_message(system), *input_items, *finalization_input]
            request_options = {
                "model": self.model_name,
                "mode": "responses_stream",
                "roundIndex": _round + 1,
                "maxRounds": max_rounds,
                **max_rounds_finalization_trace_options(finalization_round),
                "toolCount": len(current_tools),
                "supportsVision": self.supports_vision,
                "temperature": 0,
                "maxOutputTokens": self._output_cap(),
                "streamOptions": {"includeUsage": True},
                **self._responses_cache_request_options(system, user, model_tools),
            }
            if trace_request_options:
                request_options.update(trace_request_options)
            exchange = (
                trace_recorder.start_exchange(
                    span_id=None,
                    provider_round=_round + 1,
                    attempt_index=1,
                    mode="responses_stream",
                    model=self.model_name,
                    request_messages=request_input,
                    request_tools=model_tools,
                    request_options=request_options,
                )
                if trace_recorder is not None
                else None
            )
            completed_response: Any | None = None
            response_tool_calls: list[dict[str, Any]] = []
            streamed_text_this_round: list[str] = []
            dispatched_at = utcnow()
            try:
                request = self._responses_stream_request(request_input, temperature=0)
                cache_params = self._prompt_cache_api_params(request_options)
                request.update(cache_params)
                if model_tools:
                    request["tools"] = model_tools
                stream = self._send_responses_request(request=request)
                with closing_provider_stream(stream):
                    for event in stream:
                        event_type = self._event_type(event)
                        if event_type == "response.output_text.delta":
                            delta = str(self._field_value(event, "delta") or "")
                            if delta:
                                streamed_text_this_round.append(delta)
                                text_parts.append(delta)
                                if message_handler is not None:
                                    message_handler(delta)
                                yield delta
                        elif event_type == "response.output_item.done":
                            call = self._responses_function_call_from_item(self._field_value(event, "item"))
                            if call is not None:
                                response_tool_calls.append(call)
                        elif event_type == "response.function_call_arguments.done":
                            call = self._responses_function_call_from_item(event)
                            if call is not None:
                                response_tool_calls.append(call)
                        elif event_type == "response.completed":
                            completed_response = self._field_value(event, "response") or event
                        elif event_type in {"response.failed", "response.incomplete"}:
                            raise RuntimeError(self._responses_event_error(event))
                if completed_response is None:
                    # A stream ending without the provider's terminal event
                    # is not evidence that the remote execution completed.
                    raise RuntimeError("provider_responses_completion_missing")
            except (
                GeneratorExit,
                AIExecutionCancelled,
                ApprovalRequired,
                HumanInputRequired,
                ToolBudgetHardStop,
            ) as exc:
                if isinstance(exc, (ApprovalRequired, HumanInputRequired, ToolBudgetHardStop)):
                    attach_provider_control_flow_metadata(
                        exc,
                        model=selected_model,
                        fallback_used=fallback_used,
                        fallback_reason_code=fallback_reason_code,
                    )
                raise
            except ModelUsageError as exc:
                if exchange is not None:
                    exchange.fail(error_code=exc.code, error_message=str(exc), response_message=completed_response)
                return ChatProviderResult(
                    text=None,
                    status="failed",
                    model=selected_model,
                    error=exc.code,
                    tool_calls=requested_calls,
                    fallback_used=fallback_used,
                    fallback_reason_code=fallback_reason_code,
                )
            except Exception as exc:  # pragma: no cover - network/provider failure
                if exchange is not None:
                    exchange.fail(error_code="provider_stream_failed", error_message=str(exc), response_message=completed_response)
                logger.warning(
                    "AI responses provider invoke failed model=%s round=%s tool_count=%s requested_calls=%s error=%s",
                    self.model_name,
                    _round + 1,
                    len(current_tools),
                    len(requested_calls),
                    exc,
                    exc_info=True,
                )
                return ChatProviderResult(
                    text=None,
                    status="failed",
                    model=selected_model,
                    error=str(exc),
                    tool_calls=requested_calls,
                    fallback_used=fallback_used,
                    fallback_reason_code=fallback_reason_code,
                )

            response_text = "".join(streamed_text_this_round).strip() or None
            response_tool_calls = self._dedupe_responses_tool_calls(
                response_tool_calls + self._responses_function_calls_from_response(completed_response)
            )
            self._record_simple_responses_usage(
                usage_attribution=usage_attribution,
                request_input=request_input,
                completed_response=completed_response,
                output_text=response_text or "",
                tool_calls=response_tool_calls,
                dispatched_at=dispatched_at,
            )
            if exchange is not None:
                token_usage = (
                    trace_recorder.extract_token_usage(completed_response)
                    if trace_recorder is not None and completed_response is not None
                    else None
                )
                exchange.finish(
                    response_message=completed_response or {},
                    response_text=response_text,
                    response_tool_calls=response_tool_calls,
                    stream_chunks=trace_recorder.stream_chunks_payload(streamed_text_this_round),
                    token_usage=token_usage,
                    status="failed" if not response_text and not response_tool_calls else "completed",
                    error_code="provider_empty_response" if not response_text and not response_tool_calls else None,
                    error_message="empty model response" if not response_text and not response_tool_calls else None,
                )
            if not response_text and not response_tool_calls:
                return ChatProviderResult(
                    text=None,
                    status="failed",
                    model=selected_model,
                    error="empty model response",
                    tool_calls=requested_calls,
                    fallback_used=fallback_used,
                    fallback_reason_code=fallback_reason_code,
                )
            if not response_tool_calls:
                return ChatProviderResult(
                    text="".join(text_parts).strip() or None,
                    status="completed",
                    model=selected_model,
                    tool_calls=requested_calls,
                    fallback_used=fallback_used,
                    fallback_reason_code=fallback_reason_code,
                )
            if finalization_round:
                break

            for index, call in enumerate(response_tool_calls):
                model_name = str(call.get("name") or "")
                name = name_map.get(model_name, model_name)
                args = call.get("args") if isinstance(call.get("args"), dict) else {}
                call_id = str(call.get("id") or f"call_{len(requested_calls) + 1}")
                preview_key = str(index)
                progress_event_id = None
                if tool_preview_handler is not None:
                    progress_event_id = tool_preview_handler(name, preview_key, "running")
                requested_calls.append({"id": call_id, "name": name, "args": args})
                try:
                    output = self._invoke_tool_handler(tool_handler, name, args, progress_event_id, call_id)
                except (AIExecutionCancelled, AutoExecutionBlockRequired):
                    raise
                except (ApprovalRequired, HumanInputRequired, ToolBudgetHardStop) as exc:
                    attach_provider_control_flow_metadata(
                        exc,
                        model=selected_model,
                        fallback_used=fallback_used,
                        fallback_reason_code=fallback_reason_code,
                    )
                    raise
                except Exception as exc:
                    logger.warning(
                        "AI responses provider tool handler returned recoverable error model=%s call_id=%s tool=%s error=%s",
                        self.model_name,
                        call_id,
                        name,
                        exc,
                        exc_info=True,
                    )
                    output = self._tool_error_message(name, exc)
                    if tool_preview_handler is not None and progress_event_id is None:
                        tool_preview_handler(name, preview_key, "failed")
                input_items.append(self._responses_function_call_input_item(call, call_id=call_id, model_name=model_name, args=args))
                input_items.append(
                    {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": json.dumps(output, ensure_ascii=False, default=str),
                    }
                )

        logger.warning(
            "AI responses provider tool-call exceeded max rounds model=%s max_rounds=%s requested_calls=%s",
            self.model_name,
            max_rounds,
            len(requested_calls),
        )
        return ChatProviderResult(
            text=None,
            status="failed",
            model=selected_model,
            error=f"tool conversation exceeded max_rounds={max_rounds}",
            tool_calls=requested_calls,
            fallback_used=fallback_used,
            fallback_reason_code=fallback_reason_code,
        )

    def stream_generate(
        self,
        *,
        system: str,
        user: ProviderUserContent,
        trace_recorder: Any | None = None,
        usage_attribution: UsageAttribution | None = None,
    ) -> Iterator[str]:
        emitted = False
        events = self._generate_with_tools_events(
            system=system, user=user, tools=lambda: [],
            tool_handler=lambda _name, _payload, _event_id=None: {},
            trace_recorder=trace_recorder, max_rounds=1, usage_attribution=usage_attribution,
        )
        with closing_provider_stream(events):
            while True:
                try:
                    delta = next(events)
                except StopIteration as completed:
                    result = completed.value
                    break
                emitted = True
                yield delta
        if result.status == "failed" and getattr(self, "_deferred_transport", None) is not None:
            raise RuntimeError(result.error or "provider_stream_failed")
        if not emitted and result.text:
            yield result.text

    def _prompt_cache_request_options(
        self,
        *,
        provider_protocol: str,
        system: str,
        user: ProviderUserContent,
        model_tools: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return prompt_cache_request_options(
            model_name=self.model_name,
            prompt_cache_enabled=bool(getattr(self, "prompt_cache_enabled", True)),
            provider_protocol=provider_protocol,
            system=system,
            user=user,
            model_tools=model_tools,
        )

    def _output_cap(self) -> int:
        cap = int(getattr(self, "max_output_tokens", 1024))
        if cap <= 0:
            raise ModelUsageContractError("llm_output_cap_required")
        return cap

    def _fallback_target(self) -> tuple[str, int] | None:
        fallback_model = str(getattr(self, "fallback_model", "")).strip()
        if not fallback_model or fallback_model == self.model_name:
            return None
        configured_cap = int(getattr(self, "fallback_max_output_tokens", 0) or 0)
        return fallback_model, configured_cap if configured_cap > 0 else self._output_cap()

    def _send_responses_request(self, *, request: dict[str, Any]) -> Any:
        return create_stream_with_unsupported_param_fallback(
            lambda **payload: self._dispatch_responses_request(payload),
            request,
        )

    def _record_simple_responses_usage(
        self,
        *,
        usage_attribution: UsageAttribution | None,
        request_input: list[dict[str, Any]],
        completed_response: Any | None,
        output_text: str,
        tool_calls: Sequence[Mapping[str, Any]] = (),
        dispatched_at: datetime,
    ) -> None:
        binding = getattr(self, "binding", None)
        if usage_attribution is None or binding is None:
            return
        raw_usage = (
            self._field_value(completed_response, "usage")
            if completed_response is not None
            else None
        )
        estimated_input = max(1, (len(canonical_json(request_input)) + 3) // 4)
        estimated_output = estimate_llm_output_tokens(output_text, tool_calls)
        meters, measurement_status, estimation_reason = build_llm_usage_meters(
            raw_usage,
            estimated_input_tokens=estimated_input,
            estimated_output_tokens=estimated_output,
        )
        reported_model = (
            str(self._field_value(completed_response, "model"))
            if completed_response is not None and self._field_value(completed_response, "model")
            else None
        )
        provider_request_id = (
            str(self._field_value(completed_response, "id"))
            if completed_response is not None and self._field_value(completed_response, "id")
            else None
        )
        record_simple_usage(
            build_simple_usage_record_for_binding(
                binding=binding,
                attribution=usage_attribution,
                meters=meters,
                measurement_status=measurement_status,
                reported_model=reported_model,
                provider_request_id=provider_request_id,
                dispatched_at=dispatched_at,
                completed_at=utcnow(),
                estimation_reason=estimation_reason,
            ),
            session_factory=getattr(self, "usage_session_factory", None) or SessionLocal,
        )

    def _responses_stream_request(
        self,
        request_input: list[dict[str, Any]],
        *,
        temperature: float,
        selected_model: str | None = None,
        output_cap: int | None = None,
    ) -> dict[str, Any]:
        return {
            "model": selected_model or self.model_name,
            "input": request_input,
            "stream": True,
            "stream_options": {"include_usage": True},
            "temperature": temperature,
            "max_output_tokens": output_cap or self._output_cap(),
            "store": False,
        }

    def _prompt_cache_api_params(self, request_options: dict[str, Any]) -> dict[str, Any]:
        return prompt_cache_api_params(request_options)

    def _invoke_tool_handler(
        self,
        tool_handler: ToolCallHandler,
        name: str,
        args: dict[str, Any],
        progress_event_id: str | None,
        tool_call_id: str | None = None,
    ) -> dict[str, Any]:
        return invoke_tool_handler(tool_handler, name, args, progress_event_id, tool_call_id)

    def _tool_error_message(self, name: str, exc: Exception) -> dict[str, Any]:
        return tool_error_message(name, exc)

    def _json_object(self, text: str) -> dict[str, Any] | None:
        return json_object(text)

    def _model_tool_name(self, name: str) -> str:
        return model_tool_name(name)

    def _responses_input(self, user: ProviderUserContent) -> list[dict[str, Any]]:
        return responses_input(user, supports_vision=self.supports_vision)

    def _responses_system_message(self, system: str) -> dict[str, Any]:
        return responses_system_message(system)

    def _responses_text_message(self, role: str, text: str) -> dict[str, Any]:
        return responses_text_message(role, text)

    def _responses_cache_request_options(
        self,
        system: str,
        user: ProviderUserContent,
        model_tools: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return self._prompt_cache_request_options(
            provider_protocol="responses",
            system=system,
            user=user,
            model_tools=model_tools,
        )

    def _tool_definition_to_model_tool(self, definition: ToolDefinition) -> dict[str, Any]:
        return responses_tool_definition_to_model_tool(definition)

    def _responses_function_call_from_item(self, item: Any) -> dict[str, Any] | None:
        payload = self._dump(item)
        if not isinstance(payload, dict) or payload.get("type") != "function_call":
            return None
        args = payload.get("arguments")
        parsed_args = self._json_object(args) if isinstance(args, str) else args
        return {
            "id": payload.get("call_id") or payload.get("id") or payload.get("item_id"),
            "name": payload.get("name"),
            "args": parsed_args if isinstance(parsed_args, dict) else {},
            "_raw": payload,
        }

    def _responses_function_calls_from_response(self, response: Any) -> list[dict[str, Any]]:
        output = self._field_value(response, "output") if response is not None else None
        if not isinstance(output, list):
            return []
        return [
            call
            for item in output
            if (call := self._responses_function_call_from_item(item)) is not None
        ]

    def _dedupe_responses_tool_calls(self, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return dedupe_responses_tool_calls(calls)

    def _create_responses_stream(self, request: dict[str, Any]) -> Any:
        return create_stream_with_unsupported_param_fallback(
            lambda **payload: self._dispatch_responses_request(payload),
            request,
        )

    def _responses_function_call_input_item(
        self,
        call: dict[str, Any],
        *,
        call_id: str,
        model_name: str,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        raw = call.get("_raw")
        if isinstance(raw, dict):
            item = dict(raw)
            item["call_id"] = call_id
            item["name"] = model_name
            item["arguments"] = json.dumps(args, ensure_ascii=False, default=str)
            item.setdefault("type", "function_call")
            item.setdefault("status", "completed")
            return item
        return {
            "type": "function_call",
            "call_id": call_id,
            "name": model_name,
            "arguments": json.dumps(args, ensure_ascii=False, default=str),
            "status": "completed",
        }

    def _event_type(self, event: Any) -> str:
        return str(self._field_value(event, "type") or "")

    def _responses_event_error(self, event: Any) -> str:
        payload = self._dump(event)
        if isinstance(payload, dict):
            error = payload.get("error") or payload.get("incomplete_details") or payload
            return json.dumps(error, ensure_ascii=False, sort_keys=True, default=str)
        return str(event)

    def _field_value(self, value: Any, key: str) -> Any:
        return field_value(value, key)

    def _dump(self, value: Any) -> Any:
        return dump_value(value)
