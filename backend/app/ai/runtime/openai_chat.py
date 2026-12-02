from __future__ import annotations

from collections.abc import Iterator
import logging
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.ai.errors import AIExecutionCancelled
from app.ai.runtime.family_transport import closing_provider_stream
from app.ai.runtime.messages import openai_chat_content, openai_chat_messages
from app.ai.runtime.prompt_cache import prompt_cache_api_params, prompt_cache_request_options
from app.ai.runtime.single_turn import (
    ModelCapabilities,
    ModelStreamEvent,
    OpenAIChatSingleTurnProvider,
    SingleTurnModelProvider,
    SingleTurnRequest,
    SingleTurnResult,
)
from app.ai.runtime.tool_loop import run_single_turn_tool_loop
from app.ai.runtime.tooling import chat_tool_definition_to_model_tool, model_tool_name
from app.ai.runtime.types import (
    AssistantMessageHandler,
    BaseChatProvider,
    ChatProviderResult,
    ProviderUserContent,
    ToolCallHandler,
    ToolPreviewHandler,
    ToolProvider,
)
from app.ai.tools.base import ToolDefinition
from app.services.ai_operations.execution_lease import ExecutionLeaseLost
from app.services.family_model_settings.transport import ProviderTransport
from app.services.family_model_settings.types import (
    DispatchCredential,
    ResolvedCapabilityBinding,
)
from app.services.model_usage.errors import ModelUsageError
from app.services.model_usage.simple_recorder import record_simple_usage
from app.services.model_usage.types import UsageAttribution

logger = logging.getLogger(__name__)


def _record_chat_usage(record: Any, **kwargs: Any) -> str | None:
    return record_simple_usage(record, **kwargs)


class OpenAICompatibleChatProvider(BaseChatProvider):
    """Thin `BaseChatProvider` facade backed by stateless `OpenAIChatSingleTurnProvider`."""

    single_turn_cls: type[OpenAIChatSingleTurnProvider] = OpenAIChatSingleTurnProvider

    def __init__(
        self,
        *,
        binding: ResolvedCapabilityBinding | None = None,
        transport: ProviderTransport | None = None,
        resolve_dispatch_credential: Callable[
            [ResolvedCapabilityBinding, str | None], DispatchCredential
        ]
        | None = None,
        model_name: str | None = None,
        supports_vision: bool | None = None,
        prompt_cache_enabled: bool | None = None,
        max_output_tokens: int | None = None,
        usage_session_factory: Callable[[], Session] | None = None,
        fallback_model: str = "",
        fallback_max_output_tokens: int = 0,
        fallback_provider: OpenAICompatibleChatProvider | None = None,
    ) -> None:
        if isinstance(fallback_max_output_tokens, bool) or fallback_max_output_tokens < 0:
            raise ValueError("max_output_tokens must be positive")
        self.single_turn: SingleTurnModelProvider = self.single_turn_cls(
            binding=binding,
            transport=transport,
            resolve_dispatch_credential=resolve_dispatch_credential,
            model_name=model_name,
            supports_vision=supports_vision,
            prompt_cache_enabled=prompt_cache_enabled,
            max_output_tokens=max_output_tokens,
            usage_session_factory=usage_session_factory,
            usage_recorder=_record_chat_usage,
        )
        self.binding = self.single_turn.binding
        self.capabilities: ModelCapabilities = self.single_turn.capabilities
        self.model_name = self.single_turn.model_name
        self.supports_vision = self.single_turn.supports_vision
        self.prompt_cache_enabled = self.single_turn.prompt_cache_enabled
        self.max_output_tokens = self.single_turn.max_output_tokens
        self.usage_session_factory = usage_session_factory
        self.fallback_model = fallback_model.strip()
        self.fallback_max_output_tokens = fallback_max_output_tokens
        self.fallback_provider = fallback_provider
        self._deferred_transport = self.single_turn._deferred_transport

    def stream_turn(self, request: SingleTurnRequest) -> Iterator[ModelStreamEvent]:
        return self.single_turn.stream_turn(request)

    def complete_turn(self, request: SingleTurnRequest) -> SingleTurnResult:
        return self.single_turn.complete_turn(request)

    def _human_content(self, user: ProviderUserContent) -> str | list[dict[str, Any]]:
        return openai_chat_content(user, supports_vision=self.supports_vision)

    def _request_openai_messages(self, system: str, user: ProviderUserContent) -> list[dict[str, Any]]:
        return openai_chat_messages(system, user, supports_vision=self.supports_vision)

    def _chat_completions_cache_request_options(
        self,
        system: str,
        user: ProviderUserContent,
        model_tools: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return prompt_cache_request_options(
            model_name=self.model_name,
            prompt_cache_enabled=bool(getattr(self, "prompt_cache_enabled", True)),
            provider_protocol=self.single_turn.trace_protocol_name,
            system=system,
            user=user,
            model_tools=model_tools,
        )

    def _prompt_cache_api_params(self, request_options: dict[str, Any]) -> dict[str, Any]:
        return prompt_cache_api_params(request_options)

    def _tool_definition_to_model_tool(
        self,
        definition: ToolDefinition,
        *,
        strict: bool = False,
    ) -> dict[str, Any]:
        return chat_tool_definition_to_model_tool(definition, strict=strict)

    def _model_tool_name(self, name: str) -> str:
        return model_tool_name(name)

    def generate(
        self,
        *,
        system: str,
        user: ProviderUserContent,
        trace_recorder: Any | None = None,
        trace_request_options: dict[str, Any] | None = None,
        usage_attribution: UsageAttribution | None = None,
    ) -> ChatProviderResult:
        messages = self._request_openai_messages(system, user)
        cache_options = self._chat_completions_cache_request_options(system, user, [])
        try:
            result: SingleTurnResult = self.single_turn.complete_turn(
                SingleTurnRequest(
                    messages=messages,
                    tools=[],
                    temperature=0.5,
                    stream=False,
                    prompt_cache_options=cache_options,
                    trace_recorder=trace_recorder,
                    trace_mode="generate",
                    trace_round=1,
                    trace_attempt=1,
                    trace_request_options=dict(trace_request_options or {}),
                    usage_attribution=usage_attribution,
                )
            )
        except ModelUsageError as exc:
            return ChatProviderResult(
                text=None,
                status="failed",
                model=self.model_name,
                error=exc.code,
            )
        except (AIExecutionCancelled, ExecutionLeaseLost):
            raise
        except Exception as exc:  # pragma: no cover - network/provider failure
            logger.warning("AI provider generate failed model=%s error=%s", self.model_name, exc, exc_info=True)
            return ChatProviderResult(
                text=None,
                status="fallback",
                model=self.model_name,
                error=str(exc),
            )
        text = result.text.strip()
        if text:
            return ChatProviderResult(
                text=text,
                status="completed",
                model=self.model_name,
            )
        logger.warning("AI provider returned empty response model=%s", self.model_name)
        return ChatProviderResult(
            text=None,
            status="fallback",
            model=self.model_name,
            error="empty model response",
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
        usage_attribution: UsageAttribution | None = None,
    ) -> ChatProviderResult:
        events = run_single_turn_tool_loop(
            self.single_turn,
            system=system,
            user=user,
            tools=tools,
            tool_handler=tool_handler,
            message_handler=message_handler,
            tool_preview_handler=tool_preview_handler,
            max_rounds=max_rounds,
            trace_recorder=trace_recorder,
            usage_attribution=usage_attribution,
            temperature=0.0,
        )
        with closing_provider_stream(events):
            while True:
                try:
                    next(events)
                except StopIteration as completed:
                    return completed.value

    def stream_generate(
        self,
        *,
        system: str,
        user: ProviderUserContent,
        trace_recorder: Any | None = None,
        usage_attribution: UsageAttribution | None = None,
    ) -> Iterator[str]:
        messages = self._request_openai_messages(system, user)
        cache_options = self._chat_completions_cache_request_options(system, user, [])
        stream = self.single_turn.stream_turn(
            SingleTurnRequest(
                messages=messages,
                tools=[],
                temperature=0.5,
                stream=True,
                prompt_cache_options=cache_options,
                trace_recorder=trace_recorder,
                trace_mode="stream_generate",
                trace_round=1,
                trace_attempt=1,
                usage_attribution=usage_attribution,
            )
        )
        with closing_provider_stream(stream):
            for event in stream:
                if event.kind == "text_delta" and event.text:
                    try:
                        yield event.text
                    except ExecutionLeaseLost as lease_exc:
                        throw_fn = getattr(stream, "throw", None)
                        if callable(throw_fn):
                            try:
                                throw_fn(lease_exc)
                            except ExecutionLeaseLost:
                                pass
                        raise
