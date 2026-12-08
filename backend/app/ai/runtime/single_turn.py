"""Single-turn LLM provider facade.

Implementations live in:
- `app.ai.runtime.single_turn_base`: dataclasses, capability inference, reasoning filters, shared trace/usage base
- `app.ai.runtime.single_turn_chat`: OpenAI Chat Completions & DashScope providers
- `app.ai.runtime.single_turn_responses`: OpenAI Responses API provider
"""

from __future__ import annotations

from app.ai.runtime.single_turn_base import (
    ModelCapabilities,
    ModelStreamEvent,
    ProviderProtocol,
    ReasoningMode,
    SingleTurnModelProvider,
    SingleTurnRequest,
    SingleTurnResult,
    SingleTurnToolCall,
    StreamEventKind,
    _THINK_CLOSE_TAG,
    _THINK_OPEN_TAG,
    _ThinkTagStreamSplitter,
    _content_to_plain_text,
    _effective_temperature,
    _is_active_reasoning_effort,
    _is_chat_reasoning_content_model,
    _is_openai_reasoning_model,
    _normalize_chat_content,
    _normalize_responses_user_content,
    _normalized_model_basename,
    _normalized_reasoning_effort,
    _positive_int,
    _split_think_tags,
    _supports_strict_tools_by_default,
    canonical_messages_from_prompt,
    filter_reasoning_items_for_protocol,
    infer_model_capabilities,
)
from app.ai.runtime.single_turn_chat import (
    DashScopeChatSingleTurnProvider,
    OpenAIChatSingleTurnProvider,
)
from app.ai.runtime.single_turn_responses import OpenAIResponsesSingleTurnProvider

__all__ = [
    "DashScopeChatSingleTurnProvider",
    "ModelCapabilities",
    "ModelStreamEvent",
    "OpenAIChatSingleTurnProvider",
    "OpenAIResponsesSingleTurnProvider",
    "ProviderProtocol",
    "ReasoningMode",
    "SingleTurnModelProvider",
    "SingleTurnRequest",
    "SingleTurnResult",
    "SingleTurnToolCall",
    "StreamEventKind",
    "_THINK_CLOSE_TAG",
    "_THINK_OPEN_TAG",
    "_ThinkTagStreamSplitter",
    "_content_to_plain_text",
    "_effective_temperature",
    "_is_active_reasoning_effort",
    "_is_chat_reasoning_content_model",
    "_is_openai_reasoning_model",
    "_normalize_chat_content",
    "_normalize_responses_user_content",
    "_normalized_model_basename",
    "_normalized_reasoning_effort",
    "_positive_int",
    "_split_think_tags",
    "_supports_strict_tools_by_default",
    "canonical_messages_from_prompt",
    "filter_reasoning_items_for_protocol",
    "infer_model_capabilities",
]
