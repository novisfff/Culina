from __future__ import annotations

from typing import Callable

from sqlalchemy.orm import Session

from app.ai.runtime.openai_chat import OpenAICompatibleChatProvider
from app.ai.runtime.single_turn import DashScopeChatSingleTurnProvider
from app.services.family_model_settings.transport import ProviderTransport
from app.services.family_model_settings.types import (
    DispatchCredential,
    ResolvedCapabilityBinding,
)


DASHSCOPE_COMPATIBLE_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"


class DashScopeChatProvider(OpenAICompatibleChatProvider):
    """DashScope chat provider unified onto `ProviderTransport` + `DashScopeChatSingleTurnProvider`.

    Requests flow exclusively through `DeferredBindingTransport` / `ProviderTransport`
    so DNS/IP pinning, TLS verification, proxy routing, live stream cancellation,
    response-size caps, and ephemeral credential resolution are always enforced.
    """

    single_turn_cls = DashScopeChatSingleTurnProvider

    def __init__(
        self,
        *,
        binding: ResolvedCapabilityBinding,
        transport: ProviderTransport | None = None,
        resolve_dispatch_credential: Callable[
            [ResolvedCapabilityBinding, str | None], DispatchCredential
        ]
        | None = None,
        usage_session_factory: Callable[[], Session] | None = None,
        fallback_model: str = "",
        fallback_max_output_tokens: int = 0,
        fallback_provider: OpenAICompatibleChatProvider | None = None,
    ) -> None:
        super().__init__(
            binding=binding,
            transport=transport,
            resolve_dispatch_credential=resolve_dispatch_credential,
            usage_session_factory=usage_session_factory,
            fallback_model=fallback_model,
            fallback_max_output_tokens=fallback_max_output_tokens,
            fallback_provider=fallback_provider,
        )
