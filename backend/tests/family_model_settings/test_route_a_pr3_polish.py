from __future__ import annotations

import json
import pytest

from app.schemas.family_model_settings import ProviderProfileCreateRequest
from app.services.family_model_settings.adapter_registry import (
    DASHSCOPE_API_BASE_URL,
    DASHSCOPE_INTL_API_BASE_URL,
    DASHSCOPE_INTL_WEBSOCKET_BASE_URL,
    DASHSCOPE_WEBSOCKET_BASE_URL,
    adapter_definition,
    derive_dashscope_websocket_url,
)
from app.services.family_model_settings.capability_tests import (
    CapabilityTestCommand,
    CapabilityTestDependencies,
    run_family_capability_test,
)
from app.services.family_model_settings.transport import ProviderResponse
from tests.family_model_settings._support import (
    SECRET_MARKER,
    FamilyModelApiContext,
    family_model_api,
)


def test_dashscope_region_presets_and_ws_derivation() -> None:
    beijing = ProviderProfileCreateRequest.model_validate(
        {
            "display_name": "百炼北京",
            "adapter_kind": "dashscope",
            "dashscope_region": "cn-beijing",
            "api_key": "sk-test-bj",
            "idempotency_key": "ds-region-bj-1",
        }
    )
    assert beijing.api_base_url == DASHSCOPE_API_BASE_URL
    assert beijing.websocket_base_url == DASHSCOPE_WEBSOCKET_BASE_URL

    singapore = ProviderProfileCreateRequest.model_validate(
        {
            "display_name": "百炼新加坡",
            "adapter_kind": "dashscope",
            "dashscope_region": "intl-singapore",
            "api_key": "sk-test-sg",
            "idempotency_key": "ds-region-sg-1",
        }
    )
    assert singapore.api_base_url == DASHSCOPE_INTL_API_BASE_URL
    assert singapore.websocket_base_url == DASHSCOPE_INTL_WEBSOCKET_BASE_URL

    custom = ProviderProfileCreateRequest.model_validate(
        {
            "display_name": "百炼自定义网关",
            "adapter_kind": "dashscope",
            "dashscope_region": "custom",
            "api_base_url": "https://gateway.example.com/dashscope/api/v1",
            "api_key": "sk-test-custom",
            "idempotency_key": "ds-region-custom-1",
        }
    )
    assert custom.api_base_url == "https://gateway.example.com/dashscope/api/v1"
    assert custom.websocket_base_url == "wss://gateway.example.com/dashscope/api-ws/v1"

    with pytest.raises(ValueError, match="family_model_api_base_url_required"):
        ProviderProfileCreateRequest.model_validate(
            {
                "display_name": "缺少地址",
                "adapter_kind": "dashscope",
                "dashscope_region": "custom",
                "api_key": "sk-test-missing",
                "idempotency_key": "ds-region-custom-2",
            }
        )

    assert derive_dashscope_websocket_url("https://dashscope-intl.aliyuncs.com/compatible-mode/v1") == (
        "wss://dashscope-intl.aliyuncs.com/api-ws/v1"
    )
    ds_def = adapter_definition("dashscope")
    assert "dashscope-intl.aliyuncs.com" in ds_def.declared_media_hosts
    assert "dashscope-result-sg.oss-ap-southeast-1.aliyuncs.com" in ds_def.declared_media_hosts


def test_dashscope_singapore_profile_api_and_llm_probe_preserves_intl_origin(
    family_model_api: FamilyModelApiContext,
) -> None:
    create_resp = family_model_api.client.post(
        "/api/family/model-settings/provider-profiles",
        json={
            "display_name": "百炼国际新加坡",
            "adapter_kind": "dashscope",
            "dashscope_region": "intl-singapore",
            "api_key": SECRET_MARKER,
            "idempotency_key": "ds-intl-create-1",
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    profile = create_resp.json()
    assert profile["api_base_url"] == DASHSCOPE_INTL_API_BASE_URL
    assert profile["websocket_base_url"] == DASHSCOPE_INTL_WEBSOCKET_BASE_URL

    draft_resp = family_model_api.client.put(
        "/api/family/model-settings/draft",
        json={
            "base_draft_version_number": 0,
            "idempotency_key": "ds-intl-draft-1",
            "bindings": [
                {
                    "capability": "llm",
                    "variant_key": "primary",
                    "enabled": True,
                    "provider_profile_id": profile["id"],
                    "requested_model": "qwen3-max",
                    "billing_scheme_key": "llm-split-v1",
                    "max_output_tokens": 32768,
                    "supports_vision": False,
                    "prompt_cache_enabled": True,
                }
            ],
            "price_rates": [],
        },
    )
    assert draft_resp.status_code == 200, draft_resp.text
    draft_version = draft_resp.json()["draft_version_number"]

    captured_urls: list[str] = []

    class _CaptureTransport:
        def request(self, method: str, url: str, **kwargs):
            captured_urls.append(url)
            return ProviderResponse(
                status_code=200,
                content=json.dumps(
                    {
                        "choices": [
                            {
                                "message": {
                                    "tool_calls": [
                                        {
                                            "function": {
                                                "name": "capability_check",
                                                "arguments": '{"ok": true}',
                                            }
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                ).encode("utf-8"),
                headers={"content-type": "application/json"},
            )

    with family_model_api.session_factory() as db:
        result = run_family_capability_test(
            db,
            CapabilityTestCommand(
                family_id=family_model_api.auth_state.family_id,
                actor_user_id=family_model_api.auth_state.user_id,
                capability="llm",
                variant_key="primary",
                confirm_billable=True,
                base_draft_version_number=draft_version,
                idempotency_key="ds-intl-llm-probe-1",
            ),
            dependencies=CapabilityTestDependencies(
                cipher=family_model_api.cipher,
                network_policy=family_model_api.policy,
                transport=_CaptureTransport(),  # type: ignore[arg-type]
                session_factory=family_model_api.session_factory,
            ),
        )
        db.commit()

    assert result.status == "succeeded"
    assert captured_urls == ["https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions"]


def test_embedding_probe_auto_detects_actual_dimensions_on_mismatch_and_unsaved_draft(
    family_model_api: FamilyModelApiContext,
) -> None:
    profile = family_model_api.create_profile(
        display_name="向量服务",
        adapter_kind="openai_compatible_http",
        api_base_url="https://embed.example.com/v1",
    )

    class _FixedDimEmbeddingTransport:
        def __init__(self, actual_dim: int) -> None:
            self.actual_dim = actual_dim
            self.last_json: dict[str, object] | None = None

        def request(self, method: str, url: str, **kwargs):
            self.last_json = kwargs.get("json")
            return ProviderResponse(
                status_code=200,
                content=json.dumps(
                    {
                        "data": [{"embedding": [0.1] * self.actual_dim}],
                        "usage": {"prompt_tokens": 4},
                    }
                ).encode("utf-8"),
                headers={"content-type": "application/json"},
            )

    transport = _FixedDimEmbeddingTransport(actual_dim=1024)
    # Works even against an empty brand-new draft (version 0) using candidate overrides!
    with family_model_api.session_factory() as db:
        mismatch = run_family_capability_test(
            db,
            CapabilityTestCommand(
                family_id=family_model_api.auth_state.family_id,
                actor_user_id=family_model_api.auth_state.user_id,
                capability="embedding",
                variant_key="search",
                confirm_billable=True,
                base_draft_version_number=0,
                provider_profile_id=profile["id"],
                requested_model="bge-m3",
                dimensions=1536,
                send_dimensions=False,
                idempotency_key="emb-dim-mismatch-1",
            ),
            dependencies=CapabilityTestDependencies(
                cipher=family_model_api.cipher,
                network_policy=family_model_api.policy,
                transport=transport,  # type: ignore[arg-type]
                session_factory=family_model_api.session_factory,
            ),
        )
        db.commit()

    assert transport.last_json is not None
    assert "dimensions" not in transport.last_json
    assert mismatch.status == "failed"
    assert mismatch.detected_embedding_dimensions == 1024
    assert "1024" in mismatch.detail

    # Idempotent replay keeps detected_embedding_dimensions
    with family_model_api.session_factory() as db:
        replay = run_family_capability_test(
            db,
            CapabilityTestCommand(
                family_id=family_model_api.auth_state.family_id,
                actor_user_id=family_model_api.auth_state.user_id,
                capability="embedding",
                variant_key="search",
                confirm_billable=True,
                base_draft_version_number=0,
                provider_profile_id=profile["id"],
                requested_model="bge-m3",
                dimensions=1536,
                send_dimensions=False,
                idempotency_key="emb-dim-mismatch-1",
            ),
            dependencies=CapabilityTestDependencies(
                cipher=family_model_api.cipher,
                network_policy=family_model_api.policy,
                transport=transport,  # type: ignore[arg-type]
                session_factory=family_model_api.session_factory,
            ),
        )
    assert replay.detected_embedding_dimensions == 1024

    # Re-probing via HTTP API with adopted dimension 1024 succeeds and exposes detected_embedding_dimensions
    family_model_api.transport.responses.append(
        ProviderResponse(
            status_code=200,
            headers={"content-type": "application/json"},
            content=json.dumps(
                {
                    "data": [{"embedding": [0.1] * 1024}],
                    "usage": {"prompt_tokens": 4},
                }
            ).encode("utf-8"),
        )
    )
    api_resp = family_model_api.client.post(
        "/api/family/model-settings/capabilities/embedding/test",
        json={
            "variant_key": "search",
            "confirm_billable": True,
            "base_draft_version_number": 0,
            "provider_profile_id": profile["id"],
            "requested_model": "bge-m3",
            "dimensions": 1024,
            "send_dimensions": False,
            "idempotency_key": "emb-dim-match-api-2",
        },
    )
    assert api_resp.status_code == 200, api_resp.text
    api_body = api_resp.json()
    assert api_body["status"] == "succeeded"
    assert api_body["detected_embedding_dimensions"] == 1024
