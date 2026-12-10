from __future__ import annotations

import base64
from dataclasses import replace
from decimal import Decimal
import json
from types import SimpleNamespace
from typing import Any

from app.ai.images.generation import (
    ImageProviderDependencies,
    OpenAIImageGenerationProvider,
)
from app.ai.runtime.dashscope_chat import DashScopeChatProvider
from app.ai.runtime.factory import FamilyChatProviderSelection
from app.ai.runtime.openai_chat import OpenAICompatibleChatProvider
from app.ai.runtime.openai_responses import OpenAIResponsesChatProvider
from app.ai.runtime.single_turn_base import SingleTurnRequest
from app.core.enums import (
    ImageGenerationMode,
    MediaEntityType,
    ModelUsageAttributionKind,
    ModelUsageMeter,
    ModelUsageMeterRole,
    ModelUsageOperationSource,
    ModelUsagePricingStatus,
)
from app.models.family_model_settings import FamilyModelSettings
from app.models.model_usage import ModelUsageEvent
from app.services.ai_audio.config import resolved_audio_provider_config
from app.services.ai_audio.dashscope_audio import DashScopeAudioProvider
from app.services.ai_audio.openai_audio import OpenAIAudioProvider
from app.services.ai_audio.providers import AudioProviderDependencies
from app.services.ai_audio.schemas import SpeechRequest, TranscriptionRequest
from app.services.ai_contracts.image_requests import ImageGenerationRequest
from app.services.family_model_settings.transport import ProviderResponse
from app.services.family_model_settings.types import (
    DispatchCredential,
    ResolvedCapabilityBinding,
    ResolvedProviderEndpoint,
    ResolvedSearchProfile,
)
from app.services.model_usage.simple_recorder import (
    build_simple_usage_record_for_binding,
    record_simple_usage,
    simple_meter,
)
from app.services.model_usage.types import UsageAttribution
from app.services.search.embeddings import FamilyOpenAICompatibleEmbeddingClient
from app.services.search.rerank import OpenAICompatibleRerankClient
from tests.ai_audio.test_cosyvoice_protocol import CosyVoiceSocket
from tests.family_model_settings._support import FamilyModelApiContext, family_model_api  # noqa: F401
from tests.family_model_settings.test_validation import _save_draft


def _endpoint(url: str = "https://provider.example/v1") -> ResolvedProviderEndpoint:
    return ResolvedProviderEndpoint(
        normalized_url=url,
        scheme="https",
        host="provider.example",
        port=443,
        base_path="/v1",
        resolved_addresses=("93.184.216.34",),
        private_target=False,
    )


def _binding(
    *,
    capability: str = "llm",
    variant_key: str = "primary",
    adapter_kind: str = "openai_compatible_http",
    model: str = "test-model",
    billing_scheme_key: str = "llm-split-v1",
    options: dict[str, object] | None = None,
    url: str = "https://provider.example/v1",
) -> ResolvedCapabilityBinding:
    return ResolvedCapabilityBinding(
        family_id="family-a",
        config_revision_id="rev-1",
        provider_profile_id="prof-1",
        provider_profile_version_id="pver-1",
        adapter_kind=adapter_kind,  # type: ignore[arg-type]
        auth_mode="api_key",
        endpoint=_endpoint(url),
        websocket_endpoint=None,
        requested_model=model,
        billing_model=model,
        capability=capability,  # type: ignore[arg-type]
        variant_key=variant_key,
        billing_scheme_key=billing_scheme_key,
        options=dict(options or {}),
    )


def _cred_resolver(api_key: str = "sk-test"):
    def _resolve(binding: Any, secret_version_id: str | None = None) -> DispatchCredential:
        return DispatchCredential(
            family_id=binding.family_id,
            provider_profile_id=binding.provider_profile_id,
            secret_version_id=secret_version_id,
            api_key=api_key,
        )

    return _resolve


class _RecordingTransport:
    def __init__(self, response: ProviderResponse) -> None:
        self._response = response
        self.calls: list[dict[str, Any]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        json: object | None = None,
        body: bytes | None = None,
    ) -> ProviderResponse:
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "json": json,
                "body": body,
            }
        )
        return self._response


def test_fast_tier_falls_back_to_primary_when_vision_required() -> None:
    primary = SimpleNamespace(model_name="gemini-pro", supports_vision=True)
    fast_no_vision = SimpleNamespace(model_name="qwen-turbo", supports_vision=False)
    fast_with_vision = SimpleNamespace(model_name="qwen-vl-fast", supports_vision=True)

    sel_no_vision = FamilyChatProviderSelection(
        config_revision_id="rev-1",
        primary=primary,  # type: ignore[arg-type]
        fast=fast_no_vision,  # type: ignore[arg-type]
    )
    assert sel_no_vision.provider_for_tier("fast", requires_vision=False) is fast_no_vision
    assert sel_no_vision.provider_for_tier("fast", requires_vision=True) is primary

    sel_with_vision = FamilyChatProviderSelection(
        config_revision_id="rev-1",
        primary=primary,  # type: ignore[arg-type]
        fast=fast_with_vision,  # type: ignore[arg-type]
    )
    assert sel_with_vision.provider_for_tier("fast", requires_vision=True) is fast_with_vision


def test_dashscope_chat_omits_openai_prompt_cache_keys_while_openai_keeps_them() -> None:
    chat_body = json.dumps(
        {
            "id": "chat-1",
            "model": "qwen-plus",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
        }
    ).encode("utf-8")
    ds_transport = _RecordingTransport(
        ProviderResponse(200, {"content-type": "application/json"}, chat_body)
    )
    ds_provider = DashScopeChatProvider(
        binding=_binding(
            adapter_kind="dashscope",
            model="qwen-plus",
            url="https://dashscope.aliyuncs.com/api/v1",
            options={"prompt_cache_enabled": True, "max_output_tokens": 256},
        ),
        transport=ds_transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_cred_resolver(),
    )
    ds_provider.generate(system="sys", user="hello")
    assert "prompt_cache_key" not in ds_transport.calls[0]["json"]
    assert "prompt_cache_retention" not in ds_transport.calls[0]["json"]

    oa_transport = _RecordingTransport(
        ProviderResponse(200, {"content-type": "application/json"}, chat_body)
    )
    oa_provider = OpenAICompatibleChatProvider(
        binding=_binding(
            adapter_kind="openai_compatible_http",
            model="gpt-4o",
            options={"prompt_cache_enabled": True, "max_output_tokens": 256},
        ),
        transport=oa_transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_cred_resolver(),
    )
    oa_provider.generate(system="sys", user="hello")
    assert "prompt_cache_key" in oa_transport.calls[0]["json"]
    assert oa_transport.calls[0]["json"]["prompt_cache_retention"] == "24h"


def test_llm_blank_max_output_tokens_and_non_streaming_toggle_on_chat_and_responses() -> None:
    chat_body = json.dumps(
        {
            "id": "chat-ns",
            "model": "custom-chat",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "你好"}}],
        }
    ).encode("utf-8")
    chat_transport = _RecordingTransport(
        ProviderResponse(200, {"content-type": "application/json"}, chat_body)
    )
    chat_provider = OpenAICompatibleChatProvider(
        binding=_binding(
            model="custom-chat",
            options={
                "context_window_tokens": 262144,
                "max_input_tokens": 128000,
                "supports_streaming": False,
            },
        ),
        transport=chat_transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_cred_resolver(),
    )
    assert chat_provider.capabilities.max_context_tokens == 262144
    assert chat_provider.capabilities.max_input_tokens == 128000
    assert chat_provider.capabilities.effective_input_budget_tokens == 128000
    assert chat_provider.capabilities.max_output_tokens is None
    assert chat_provider.capabilities.supports_streaming is False

    chat_result = chat_provider.complete_turn(
        SingleTurnRequest(messages=[{"role": "user", "content": "hi"}], stream=True)
    )
    assert chat_result.text == "你好"
    chat_payload = chat_transport.calls[0]["json"]
    assert "max_tokens" not in chat_payload
    assert "max_completion_tokens" not in chat_payload
    assert "stream" not in chat_payload

    resp_body = json.dumps(
        {
            "id": "resp-ns",
            "model": "gpt-4.1",
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "完成"}],
                }
            ],
        }
    ).encode("utf-8")
    resp_transport = _RecordingTransport(
        ProviderResponse(200, {"content-type": "application/json"}, resp_body)
    )
    resp_provider = OpenAIResponsesChatProvider(
        binding=_binding(
            model="gpt-4.1",
            options={"runtime_protocol": "responses", "supports_streaming": False},
        ),
        transport=resp_transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_cred_resolver(),
    )
    resp_result = resp_provider.complete_turn(
        SingleTurnRequest(messages=[{"role": "user", "content": "hi"}], stream=True)
    )
    assert resp_result.text == "完成"
    resp_payload = resp_transport.calls[0]["json"]
    assert "max_output_tokens" not in resp_payload
    assert "stream" not in resp_payload


def test_openai_image_api_style_switches_legacy_and_gpt_image() -> None:
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode("ascii")
    ok_resp = ProviderResponse(
        200,
        {"content-type": "application/json"},
        json.dumps({"data": [{"b64_json": png_b64}]}).encode("utf-8"),
    )
    legacy_transport = _RecordingTransport(ok_resp)
    legacy_provider = OpenAIImageGenerationProvider(
        _binding(
            capability="image_generation",
            variant_key="text",
            model="dall-e-3",
            billing_scheme_key="image-count-v1",
            options={"openai_image_api_style": "auto"},
        ),
        ImageProviderDependencies(
            transport=legacy_transport,  # type: ignore[arg-type]
            resolve_dispatch_credential=_cred_resolver(),
        ),
    )
    legacy_provider.generate_from_text(
        ImageGenerationRequest(
            entity_type=MediaEntityType.RECIPE,
            mode=ImageGenerationMode.TEXT,
            title="番茄炒蛋",
        )
    )
    assert legacy_transport.calls[0]["json"]["response_format"] == "b64_json"
    assert "output_format" not in legacy_transport.calls[0]["json"]

    modern_transport = _RecordingTransport(ok_resp)
    modern_provider = OpenAIImageGenerationProvider(
        _binding(
            capability="image_generation",
            variant_key="text",
            model="gpt-image-1",
            billing_scheme_key="image-count-v1",
            options={"openai_image_api_style": "auto"},
        ),
        ImageProviderDependencies(
            transport=modern_transport,  # type: ignore[arg-type]
            resolve_dispatch_credential=_cred_resolver(),
        ),
    )
    modern_provider.generate_from_text(
        ImageGenerationRequest(
            entity_type=MediaEntityType.RECIPE,
            mode=ImageGenerationMode.TEXT,
            title="番茄炒蛋",
        )
    )
    assert modern_transport.calls[0]["json"]["output_format"] == "png"
    assert "response_format" not in modern_transport.calls[0]["json"]


def test_openai_stt_hotwords_and_tts_speed_and_cosyvoice_rate(monkeypatch) -> None:
    stt_transport = _RecordingTransport(
        ProviderResponse(200, {"content-type": "application/json"}, b'{"text":"\xe8\x99\xab\xe8\x8d\x89\xe8\x8a\xb1"}')
    )
    monkeypatch.setattr("app.services.ai_audio.openai_audio.record_simple_usage", lambda *a, **k: None)
    monkeypatch.setattr("app.services.ai_audio.dashscope_audio.record_simple_usage", lambda *a, **k: None)

    stt_provider = OpenAIAudioProvider(
        resolved_audio_provider_config(
            _binding(
                capability="stt",
                variant_key="default",
                model="whisper-1",
                billing_scheme_key="stt-seconds-v1",
                options={"language_hint": "zh", "hotwords": ["虫草花", "蚝油"]},
            )
        ),
        dependencies=AudioProviderDependencies(stt_transport, _cred_resolver()),  # type: ignore[arg-type]
    )
    stt_provider.transcribe(
        TranscriptionRequest(
            audio_bytes=b"RIFFdata",
            content_type="audio/wav",
            filename="clip.wav",
            measured_duration_seconds=Decimal("2.0"),
            surface="main_ai",
            family_id="family-a",
            user_id="user-a",
            operation_id="stt-op-1",
        )
    )
    body_bytes = stt_transport.calls[0]["body"]
    assert b'name="prompt"' in body_bytes
    assert "虫草花、蚝油".encode("utf-8") in body_bytes

    tts_transport = _RecordingTransport(
        ProviderResponse(200, {"content-type": "audio/ogg"}, b"opus-bytes")
    )
    tts_provider = OpenAIAudioProvider(
        resolved_audio_provider_config(
            _binding(
                capability="tts",
                variant_key="default",
                model="gpt-4o-mini-tts",
                billing_scheme_key="tts-characters-v1",
                options={"voice": "alloy", "speed": 1.3, "output_format": "opus"},
            )
        ),
        dependencies=AudioProviderDependencies(tts_transport, _cred_resolver()),  # type: ignore[arg-type]
    )
    tts_provider.synthesize(
        SpeechRequest(
            text="加一勺蚝油",
            surface="recipe_cook_page",
            family_id="family-a",
            user_id="user-a",
            operation_id="tts-op-1",
        )
    )
    assert tts_transport.calls[0]["json"]["speed"] == 1.3
    assert tts_transport.calls[0]["json"]["response_format"] == "opus"

    socket = CosyVoiceSocket()
    ds_transport = SimpleNamespace(
        settings=SimpleNamespace(media_max_bytes=1024 * 1024),
        connect_websocket=lambda url, headers: socket,
    )
    ds_tts = DashScopeAudioProvider(
        resolved_audio_provider_config(
            _binding(
                capability="tts",
                variant_key="default",
                adapter_kind="dashscope",
                model="cosyvoice-v3-plus",
                billing_scheme_key="tts-characters-v1",
                url="https://dashscope.aliyuncs.com/api/v1",
                options={"voice": "longanyang", "speed": 1.25, "output_format": "mp3"},
            )
        ),
        dependencies=AudioProviderDependencies(ds_transport, _cred_resolver()),  # type: ignore[arg-type]
    )
    ds_tts.synthesize(
        SpeechRequest(
            text="大火收汁",
            surface="recipe_cook_page",
            family_id="family-a",
            user_id="user-a",
            operation_id="tts-op-2",
        )
    )
    run_task_msg = socket.sent[0]
    assert run_task_msg["payload"]["parameters"]["rate"] == 1.25


def test_embedding_text_type_and_send_dimensions_and_rerank_endpoint(monkeypatch) -> None:
    monkeypatch.setattr("app.services.search.embeddings.record_simple_usage", lambda *a, **k: "ev-1")
    ds_emb_transport = _RecordingTransport(
        ProviderResponse(
            200,
            {"content-type": "application/json"},
            json.dumps({"output": {"embeddings": [{"text_index": 0, "embedding": [0.1, 0.2]}]}}).encode("utf-8"),
        )
    )
    profile = ResolvedSearchProfile(
        family_id="family-a",
        search_profile_id="sp-1",
        provider_profile_id="prof-1",
        provider_profile_version_id="pver-1",
        adapter_kind="dashscope",
        auth_mode="api_key",
        endpoint=_endpoint("https://dashscope.aliyuncs.com/api/v1"),
        embedding_model="text-embedding-v4",
        dimensions=2,
        distance="Cosine",
        document_builder_version="v1",
        qdrant_collection="col-1",
        send_dimensions=False,
    )
    client = FamilyOpenAICompatibleEmbeddingClient(
        binding=profile,
        transport=ds_emb_transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_cred_resolver(),
    )
    attr = UsageAttribution(
        family_id="family-a",
        attribution_kind=ModelUsageAttributionKind.USER,
        actor_user_id="user-a",
        operation_source=ModelUsageOperationSource.INTERACTIVE,
        logical_operation_id="search-1",
    )
    client.embed_text("番茄炒蛋", attribution=attr, attempt_key="a-doc", text_type="document")
    client.embed_text("番茄", attribution=attr, attempt_key="a-qry", text_type="query")
    assert ds_emb_transport.calls[0]["json"]["parameters"] == {"text_type": "document"}
    assert ds_emb_transport.calls[1]["json"]["parameters"] == {"text_type": "query"}

    rr_transport = _RecordingTransport(
        ProviderResponse(
            200,
            {"content-type": "application/json"},
            b'{"results":[{"index":0,"relevance_score":0.88}]}',
        )
    )
    rr_client = OpenAICompatibleRerankClient(
        binding=_binding(
            capability="rerank",
            variant_key="search",
            model="bge-reranker",
            billing_scheme_key="rerank-request-v1",
            options={"top_n": 5, "rerank_endpoint_path": "/reranks"},
        ),
        transport=rr_transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_cred_resolver(),
    )
    rr_client.rerank(query="鸡翅", documents=["可乐鸡翅"], top_n=1)
    assert rr_transport.calls[0]["url"] == "https://provider.example/v1/reranks"


def test_cached_input_fallback_vs_zero_free_and_shared_fx_and_rerank_requests(
    family_model_api: FamilyModelApiContext,
) -> None:
    profile = family_model_api.create_profile(idempotency_key="route-a-pricing-prof-1")
    profile_id = str(profile["id"])

    # 1. Save LLM with USD pricing, shared fx_rates, blank cached_input_tokens (omitted),
    # plus Rerank priced per 1000 requests (rerank-request-v1).
    saved = _save_draft(
        family_model_api,
        {
            "fx_rates": {"USD": "7.25"},
            "bindings": [
                {
                    "capability": "llm",
                    "variant_key": "primary",
                    "enabled": True,
                    "provider_profile_id": profile_id,
                    "requested_model": "gemini-3-flash-preview",
                    "context_window_tokens": 1048576,
                    "max_output_tokens": None,
                    "supports_vision": True,
                },
                {
                    "capability": "rerank",
                    "variant_key": "search",
                    "enabled": True,
                    "provider_profile_id": profile_id,
                    "requested_model": "bge-reranker-v2",
                    "billing_scheme_key": "rerank-request-v1",
                    "top_n": 10,
                    "rerank_endpoint_path": "/reranks",
                },
            ],
            "price_rates": [
                {
                    "capability": "llm",
                    "variant_key": "primary",
                    "meter": "uncached_input_tokens",
                    "unit_quantity": "1000000",
                    "unit_price": "1.00",
                    "source_currency": "USD",
                },
                {
                    "capability": "llm",
                    "variant_key": "primary",
                    "meter": "output_tokens",
                    "unit_quantity": "1000000",
                    "unit_price": "2.00",
                    "source_currency": "USD",
                },
                {
                    "capability": "rerank",
                    "variant_key": "search",
                    "meter": "rerank_requests",
                    "unit_quantity": "1000",
                    "unit_price": "5.00",
                    "source_currency": "CNY",
                },
            ],
            "change_note": "路线A计价验收",
        },
        idempotency_key="route-a-pricing-save-1",
    )
    assert saved["validation_status"] == "valid"

    # Verify GET /draft preserves shared fx_rates, blank max_output_tokens, and does not corrupt USD fx_to_cny to 1
    draft_resp = family_model_api.client.get("/api/family/model-settings/draft")
    assert draft_resp.status_code == 200
    draft_payload = draft_resp.json()["payload"]
    assert Decimal(draft_payload["fx_rates"]["USD"]) == Decimal("7.25")
    draft_llm = next(b for b in draft_payload["bindings"] if b["capability"] == "llm")
    assert draft_llm.get("max_output_tokens") is None
    draft_uncached = next(r for r in draft_payload["price_rates"] if r["meter"] == "uncached_input_tokens")
    assert draft_uncached.get("fx_to_cny") in (None, "7.25")

    # Verify GET /prices returns shared fx_rates & nullable cached rate
    prices_resp = family_model_api.client.get("/api/family/model-settings/prices")
    assert prices_resp.status_code == 200
    prices_body = prices_resp.json()
    assert Decimal(prices_body["fx_rates"]["USD"]) == Decimal("7.25")
    by_meter = {(r["capability"], r["meter"]): r for r in prices_body["current_rates"]}
    assert by_meter[("llm", "cached_input_tokens")].get("unit_price") is None
    assert Decimal(by_meter[("llm", "uncached_input_tokens")]["unit_price_cny"]) == Decimal("7.25")
    assert Decimal(by_meter[("rerank", "rerank_requests")]["unit_price_cny"]) == Decimal("5")

    # Verify SimpleUsageRecorder prices cached tokens at uncached input rate (7.25 CNY/1M)
    with family_model_api.session_factory() as db:
        settings = db.get(FamilyModelSettings, "family-a")
        assert settings is not None and settings.active_config_revision_id and settings.active_price_version_id
        llm_binding = replace(
            _binding(
                capability="llm",
                variant_key="primary",
                model="gemini-3-flash-preview",
            ),
            config_revision_id=settings.active_config_revision_id,
            provider_profile_id=profile_id,
        )
        attr = UsageAttribution(
            family_id="family-a",
            attribution_kind=ModelUsageAttributionKind.USER,
            actor_user_id="owner-a",
            operation_source=ModelUsageOperationSource.INTERACTIVE,
            logical_operation_id="op-fallback-1",
        )
        event_id = record_simple_usage(
            build_simple_usage_record_for_binding(
                binding=llm_binding,
                attribution=attr,
                meters=(
                    simple_meter(ModelUsageMeter.UNCACHED_INPUT_TOKENS, 500_000),
                    simple_meter(ModelUsageMeter.CACHED_INPUT_TOKENS, 500_000),
                    simple_meter(ModelUsageMeter.OUTPUT_TOKENS, 100_000),
                ),
                price_version_id=settings.active_price_version_id,
            ),
            session_factory=family_model_api.session_factory,
        )
        event = db.get(ModelUsageEvent, event_id)
        assert event is not None
        assert event.pricing_status is ModelUsagePricingStatus.PRICED
        # 500k uncached * 7.25/1M + 500k cached * 7.25/1M (fallback!) + 100k out * 14.50/1M = 8.70 CNY
        assert event.cost_cny == Decimal("8.700000000000")

        # Verify rerank-request-v1 bills 1 request at 5.00 CNY / 1000 = 0.005 CNY
        rr_binding = replace(
            llm_binding,
            capability="rerank",
            variant_key="search",
            requested_model="bge-reranker-v2",
            billing_model="bge-reranker-v2",
            billing_scheme_key="rerank-request-v1",
        )
        rr_event_id = record_simple_usage(
            build_simple_usage_record_for_binding(
                binding=rr_binding,
                attribution=attr,
                meters=(
                    simple_meter(
                        ModelUsageMeter.RERANK_REQUESTS,
                        1,
                        role=ModelUsageMeterRole.BILLABLE,
                    ),
                    simple_meter(
                        ModelUsageMeter.INPUT_TOKENS,
                        320,
                        role=ModelUsageMeterRole.INFORMATIONAL,
                    ),
                ),
                price_version_id=settings.active_price_version_id,
            ),
            session_factory=family_model_api.session_factory,
        )
        rr_event = db.get(ModelUsageEvent, rr_event_id)
        assert rr_event is not None
        assert rr_event.pricing_status is ModelUsagePricingStatus.PRICED
        assert rr_event.cost_cny == Decimal("0.005000000000")

    # 2. Now explicitly set cached_input_tokens = 0 (FREE) and verify cached cost is 0.
    _save_draft(
        family_model_api,
        {
            "fx_rates": {"USD": "7.25"},
            "bindings": [
                {
                    "capability": "llm",
                    "variant_key": "primary",
                    "enabled": True,
                    "provider_profile_id": profile_id,
                    "requested_model": "gemini-3-flash-preview",
                    "context_window_tokens": 1048576,
                    "max_output_tokens": None,
                    "supports_vision": True,
                }
            ],
            "price_rates": [
                {
                    "capability": "llm",
                    "variant_key": "primary",
                    "meter": "uncached_input_tokens",
                    "unit_quantity": "1000000",
                    "unit_price": "1.00",
                    "source_currency": "USD",
                },
                {
                    "capability": "llm",
                    "variant_key": "primary",
                    "meter": "cached_input_tokens",
                    "unit_quantity": "1000000",
                    "unit_price": "0",
                    "source_currency": "USD",
                },
                {
                    "capability": "llm",
                    "variant_key": "primary",
                    "meter": "output_tokens",
                    "unit_quantity": "1000000",
                    "unit_price": "2.00",
                    "source_currency": "USD",
                },
            ],
            "change_note": "缓存显式免费",
        },
        base_draft_version_number=saved["draft_version_number"],
        idempotency_key="route-a-pricing-save-2",
    )
    with family_model_api.session_factory() as db:
        settings = db.get(FamilyModelSettings, "family-a")
        assert settings is not None and settings.active_config_revision_id and settings.active_price_version_id
        free_event_id = record_simple_usage(
            build_simple_usage_record_for_binding(
                binding=replace(
                    _binding(model="gemini-3-flash-preview"),
                    config_revision_id=settings.active_config_revision_id,
                    provider_profile_id=profile_id,
                ),
                attribution=UsageAttribution(
                    family_id="family-a",
                    attribution_kind=ModelUsageAttributionKind.USER,
                    actor_user_id="owner-a",
                    operation_source=ModelUsageOperationSource.INTERACTIVE,
                    logical_operation_id="op-free-cache-1",
                ),
                meters=(
                    simple_meter(ModelUsageMeter.UNCACHED_INPUT_TOKENS, 500_000),
                    simple_meter(ModelUsageMeter.CACHED_INPUT_TOKENS, 500_000),
                    simple_meter(ModelUsageMeter.OUTPUT_TOKENS, 100_000),
                ),
                price_version_id=settings.active_price_version_id,
            ),
            session_factory=family_model_api.session_factory,
        )
        free_event = db.get(ModelUsageEvent, free_event_id)
        assert free_event is not None
        # 500k * 7.25/1M + 500k * 0 + 100k * 14.50/1M = 5.075 CNY
        assert free_event.cost_cny == Decimal("5.075000000000")
