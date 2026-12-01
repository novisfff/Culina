from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.enums import (
    ModelUsageAttributionKind,
    ModelUsageMeter,
    ModelUsageOperationSource,
)
from app.models.domain import Family, User
from app.models.model_usage import ModelUsageEvent, ModelUsageEventMeter
from app.services.family_model_settings.errors import FamilyModelSecretUnavailable
from app.services.family_model_settings.transport import ProviderResponse
from app.services.family_model_settings.types import (
    DispatchCredential,
    ResolvedCapabilityBinding,
    ResolvedProviderEndpoint,
)
from app.services.model_usage.errors import ModelUsageContractError
from app.services.model_usage.types import UsageAttribution
from app.services.search.rerank import (
    OpenAICompatibleRerankClient,
    RerankUnavailableError,
    _parse_rerank_response,
)


def _attribution(family_id: str = "family-rerank") -> UsageAttribution:
    return UsageAttribution(
        family_id=family_id,
        attribution_kind=ModelUsageAttributionKind.USER,
        actor_user_id="user-rerank",
        operation_source=ModelUsageOperationSource.INTERACTIVE,
        logical_operation_id="search-rerank-1",
    )


def _family_rerank_binding() -> ResolvedCapabilityBinding:
    return ResolvedCapabilityBinding(
        family_id="family-rerank",
        config_revision_id="family-rerank-revision-a",
        provider_profile_id="family-rerank-profile-a",
        provider_profile_version_id="family-rerank-profile-version-a",
        adapter_kind="openai_compatible_http",
        auth_mode="api_key",
        endpoint=ResolvedProviderEndpoint(
            normalized_url="https://rerank.provider.example/v1",
            scheme="https",
            host="rerank.provider.example",
            port=443,
            base_path="/v1",
            resolved_addresses=("93.184.216.34",),
            private_target=False,
        ),
        websocket_endpoint=None,
        requested_model="family-rerank-model",
        billing_model="family-rerank-model",
        capability="rerank",
        variant_key="search",
        billing_scheme_key="rerank-token-v1",
        options={"top_n": 20},
    )


def _seed_rerank_family(model_usage_db: Session) -> sessionmaker[Session]:
    model_usage_db.add_all(
        [
            Family(id="family-rerank", name="重排家庭", motto="", location=""),
            User(
                id="user-rerank",
                username="user-rerank",
                display_name="重排成员",
                avatar_seed="重",
                is_active=True,
            ),
        ]
    )
    model_usage_db.commit()
    return sessionmaker(bind=model_usage_db.get_bind(), expire_on_commit=False)


def test_family_rerank_uses_provider_transport_and_records_simple_usage(
    model_usage_db: Session,
) -> None:
    factory = _seed_rerank_family(model_usage_db)
    binding = _family_rerank_binding()
    timeline: list[str] = []

    class Transport:
        def request(
            self,
            method: str,
            url: str,
            *,
            headers: dict[str, str],
            json: object | None = None,
        ) -> ProviderResponse:
            assert method == "POST"
            assert url == "https://rerank.provider.example/v1/rerank"
            assert headers["Authorization"] == "Bearer family-rerank-rotated-key"
            assert isinstance(json, dict) and json["model"] == binding.requested_model
            timeline.append("transport")
            return ProviderResponse(
                status_code=200,
                headers={"x-request-id": "family-rerank-provider-request"},
                content=b'{"results":[{"index":0,"relevance_score":0.91}],"usage":{"total_tokens":13}}',
            )

    def resolve_credential(
        resolved: ResolvedCapabilityBinding,
        secret_version_id: str | None = None,
    ) -> DispatchCredential:
        assert resolved is binding
        timeline.append("decrypt")
        return DispatchCredential(
            family_id=binding.family_id,
            provider_profile_id=binding.provider_profile_id,
            secret_version_id=secret_version_id,
            api_key="family-rerank-rotated-key",
        )

    client = OpenAICompatibleRerankClient(
        binding=binding,
        transport=Transport(),  # type: ignore[arg-type]
        resolve_dispatch_credential=resolve_credential,
        session_factory=factory,
    )

    result = client.rerank(
        query="鸡肉",
        documents=["三黄鸡"],
        top_n=1,
        attribution=_attribution(),
        attempt_key="family-search-rerank:1",
    )

    assert [(item.index, item.relevance_score) for item in result] == [(0, 0.91)]
    assert timeline == ["decrypt", "transport"]
    event = model_usage_db.scalar(select(ModelUsageEvent))
    assert event is not None
    assert event.attempt_key == "family-search-rerank:1"
    meter = model_usage_db.scalar(
        select(ModelUsageEventMeter).where(ModelUsageEventMeter.event_id == event.id)
    )
    assert meter is not None
    assert meter.meter is ModelUsageMeter.INPUT_TOKENS
    assert meter.quantity == Decimal("13")
    assert "鸡肉" not in repr(event)

    with pytest.raises(ModelUsageContractError, match="family_rerank_transport_required"):
        OpenAICompatibleRerankClient(
            binding=binding,
            transport=httpx.MockTransport(lambda request: httpx.Response(200, request=request)),
            resolve_dispatch_credential=resolve_credential,
        )


def test_family_rerank_missing_secret_never_sends() -> None:
    binding = _family_rerank_binding()

    class Transport:
        calls = 0

        def request(self, *args: object, **kwargs: object) -> ProviderResponse:
            del args, kwargs
            self.calls += 1
            raise AssertionError("a missing secret must prevent the Provider request")

    transport = Transport()

    def missing_credential(
        _binding: ResolvedCapabilityBinding,
        _secret_version_id: str | None = None,
    ) -> DispatchCredential:
        raise FamilyModelSecretUnavailable()

    client = OpenAICompatibleRerankClient(
        binding=binding,
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=missing_credential,
    )

    with pytest.raises(RerankUnavailableError) as exc_info:
        client.rerank(
            query="鸡肉",
            documents=["三黄鸡"],
            top_n=1,
            attribution=_attribution(),
            attempt_key="family-search-rerank:missing-secret",
        )

    assert exc_info.value.code == "family_model_secret_unavailable"
    assert transport.calls == 0


def test_rerank_client_parses_results() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/compatible-api/v1/reranks"
        payload = request.read()
        assert b'"model":"reranker"' in payload
        assert "你是中文厨房搜索结果重排器".encode() in payload
        assert request.headers["authorization"] == "Bearer test-key"
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": 1, "relevance_score": 0.92},
                    {"index": 0, "relevance_score": 0.44},
                ]
            },
        )

    client = OpenAICompatibleRerankClient(
        provider="dashscope",
        api_base="https://dashscope.aliyuncs.com/compatible-api/v1",
        api_key="test-key",
        model="reranker",
        timeout_seconds=10,
        instruct=(
            "你是中文厨房搜索结果重排器。目标是找出与查询词最直接匹配的食材、食物或菜谱。"
            "短查询优先按字面匹配排序。"
        ),
        transport=httpx.MockTransport(handler),
    )

    results = client.rerank(query="鸡肉", documents=["鸡蛋", "三黄鸡"], top_n=2)
    assert [(item.index, item.relevance_score) for item in results] == [(1, 0.92), (0, 0.44)]


def test_rerank_client_raises_on_http_error() -> None:
    client = OpenAICompatibleRerankClient(
        provider="dashscope",
        api_base="https://rerank.example/v1",
        api_key="test-key",
        model="reranker",
        timeout_seconds=10,
        transport=httpx.MockTransport(lambda request: httpx.Response(400, request=request)),
    )
    with pytest.raises(RerankUnavailableError):
        client.rerank(query="鸡肉", documents=["鸡蛋", "三黄鸡"], top_n=2)


def test_rerank_client_raises_on_missing_results() -> None:
    client = OpenAICompatibleRerankClient(
        provider="dashscope",
        api_base="https://rerank.example/v1",
        api_key="test-key",
        model="reranker",
        timeout_seconds=10,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})),
    )
    with pytest.raises(RerankUnavailableError, match="missing results"):
        client.rerank(query="鸡肉", documents=["鸡蛋", "三黄鸡"], top_n=2)


def test_rerank_client_raises_on_invalid_index() -> None:
    client = OpenAICompatibleRerankClient(
        provider="dashscope",
        api_base="https://rerank.example/v1",
        api_key="test-key",
        model="reranker",
        timeout_seconds=10,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"results": [{"index": 2, "relevance_score": 0.9}]})
        ),
    )
    with pytest.raises(RerankUnavailableError, match="out of range"):
        client.rerank(query="鸡肉", documents=["鸡蛋", "三黄鸡"], top_n=2)


def test_rerank_client_empty_input_makes_no_usage_event(
    model_usage_db: Session,
) -> None:
    factory = _seed_rerank_family(model_usage_db)
    client = OpenAICompatibleRerankClient(
        provider="dashscope",
        api_base="https://rerank.example/v1",
        api_key="test-key",
        model="rerank-test",
        timeout_seconds=10,
        session_factory=factory,
    )
    assert client.rerank(
        query="鸡肉",
        documents=[],
        top_n=2,
        attribution=_attribution(),
        attempt_key="search-empty:rerank",
    ) == []
    assert model_usage_db.scalar(select(ModelUsageEvent)) is None


def test_family_dashscope_rerank_uses_native_envelope_and_nested_results() -> None:
    binding = replace(_family_rerank_binding(), adapter_kind="dashscope")
    calls = []
    response = ProviderResponse(
        200,
        {},
        b'{"output":{"results":[{"index":0,"relevance_score":0.9}]},"usage":{"total_tokens":12}}',
    )
    transport = SimpleNamespace(
        request=lambda *args, **kwargs: calls.append((args, kwargs)) or response
    )
    client = OpenAICompatibleRerankClient(
        binding=binding,
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=lambda *args: SimpleNamespace(api_key="fake"),  # type: ignore[arg-type]
    )
    received = client._post_rerank(query="query", documents=["doc"], top_n=1)
    assert calls[0][0][1].endswith("/services/rerank/text-rerank/text-rerank")
    assert calls[0][1]["json"] == {
        "model": binding.requested_model,
        "input": {"query": "query", "documents": ["doc"]},
        "parameters": {"top_n": 1, "return_documents": False},
    }
    assert _parse_rerank_response(received, document_count=1)[0].relevance_score == 0.9
    assert client.candidate_limit == 20
