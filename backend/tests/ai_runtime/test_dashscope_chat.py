from __future__ import annotations

from contextlib import contextmanager
import json
from typing import Any

from app.ai.runtime.dashscope_chat import DashScopeChatProvider
from app.ai.runtime.types import ProviderImageInput, ProviderUserInput
from app.services.family_model_settings.streaming import ProviderStreamResponse
from app.services.family_model_settings.transport import ProviderResponse
from app.services.family_model_settings.types import (
    DispatchCredential,
    ResolvedCapabilityBinding,
    ResolvedProviderEndpoint,
)


def _binding(
    *,
    supports_vision: bool = False,
    url: str = "https://dashscope.aliyuncs.com/api/v1",
) -> ResolvedCapabilityBinding:
    return ResolvedCapabilityBinding(
        family_id="family-ds",
        config_revision_id="rev-ds",
        provider_profile_id="prof-ds",
        provider_profile_version_id="pver-ds",
        adapter_kind="dashscope",
        auth_mode="api_key",
        endpoint=ResolvedProviderEndpoint(
            normalized_url=url,
            scheme="https",
            host="dashscope.aliyuncs.com",
            port=443,
            base_path="/api/v1" if url.endswith("/api/v1") else "/compatible-mode/v1",
            resolved_addresses=("93.184.216.34",),
            private_target=False,
        ),
        websocket_endpoint=None,
        requested_model="qwen-plus",
        billing_model="qwen-plus",
        capability="llm",
        variant_key="primary",
        billing_scheme_key="llm-split-v1",
        options={"supports_vision": supports_vision, "max_output_tokens": 128},
    )


def _credential(api_key: str = "sk-dashscope-test"):
    def _resolve(binding: ResolvedCapabilityBinding, secret_version: str | None) -> DispatchCredential:
        return DispatchCredential(
            family_id=binding.family_id,
            provider_profile_id=binding.provider_profile_id,
            secret_version_id=secret_version,
            api_key=api_key,
        )

    return _resolve


class _RecordingTransport:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload
        self.calls: list[dict[str, Any]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        json: object | None = None,
    ) -> ProviderResponse:
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "json": json})
        return ProviderResponse(
            status_code=200,
            headers={"content-type": "application/json"},
            content=__import__("json").dumps(self._payload, ensure_ascii=False).encode("utf-8"),
        )

    @contextmanager
    def stream_request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        json: object | None = None,
    ):
        response = self.request(method, url, headers=headers, json=json)
        yield ProviderStreamResponse(
            status_code=response.status_code,
            headers=response.headers,
            chunks=iter([response.content]),
            max_bytes=1024 * 1024,
            abort=lambda: None,
        )


def test_dashscope_generation_response_is_normalized_over_provider_transport() -> None:
    transport = _RecordingTransport(
        {
            "id": "req-1",
            "model": "qwen-plus",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "你好"}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2},
        }
    )
    provider = DashScopeChatProvider(
        binding=_binding(),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential("sk-ds-1"),
    )

    result = provider.generate(system="你是助手", user="介绍一下自己")

    assert result.text == "你好"
    assert len(transport.calls) == 1
    call = transport.calls[0]
    assert call["url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer sk-ds-1"
    assert call["json"]["model"] == "qwen-plus"
    assert call["json"]["messages"][-1]["content"] == "介绍一下自己"


def test_dashscope_multimodal_uses_same_provider_transport_compatible_path() -> None:
    transport = _RecordingTransport(
        {
            "id": "req-2",
            "model": "qwen-plus",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "图"}}],
        }
    )
    provider = DashScopeChatProvider(
        binding=_binding(supports_vision=True),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_credential("sk-ds-vision"),
    )

    result = provider.generate(
        system="识别图片",
        user=ProviderUserInput(
            text="这是什么？",
            images=[ProviderImageInput(media_id="m1", content_type="image/png", payload=b"png")],
        ),
    )

    assert result.text == "图"
    assert len(transport.calls) == 1
    call = transport.calls[0]
    assert call["url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer sk-ds-vision"
    messages = call["json"]["messages"]
    assert isinstance(messages, list)
    assert any(
        part.get("type") == "image_url"
        and part.get("image_url", {}).get("url", "").startswith("data:image/png;base64,")
        for part in messages[-1]["content"]
        if isinstance(part, dict)
    )


def test_dashscope_resolves_one_dispatch_key_without_retaining_secret() -> None:
    seen_secrets: list[str | None] = []
    transport = _RecordingTransport(
        {
            "id": "req-3",
            "model": "qwen-plus",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
        }
    )

    def resolve_once(binding: ResolvedCapabilityBinding, secret_version: str | None) -> DispatchCredential:
        seen_secrets.append(secret_version)
        return DispatchCredential(
            family_id=binding.family_id,
            provider_profile_id=binding.provider_profile_id,
            secret_version_id=secret_version,
            api_key="sk-one-key",
        )

    provider = DashScopeChatProvider(
        binding=_binding(url="https://dashscope.aliyuncs.com/compatible-mode/v1"),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=resolve_once,
    )
    result = provider.generate(system="", user="hi")
    assert result.text == "ok"
    assert seen_secrets == [None]
    assert transport.calls[0]["headers"]["Authorization"] == "Bearer sk-one-key"
    assert transport.calls[0]["url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    assert "sk-one-key" not in repr(provider.__dict__)
