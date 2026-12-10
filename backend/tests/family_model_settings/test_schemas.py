from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.family_model_settings import (
    FamilyModelConfigDraftPayload,
    ProviderProfileCreateRequest,
    ProviderProfileOut,
    ProviderProfilePatchRequest,
    RotateProviderProfileSecretOut,
)


def test_provider_request_forbids_server_owned_and_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        ProviderProfileCreateRequest.model_validate(
            {
                "family_id": "other-family",
                "display_name": "家用模型",
                "adapter_kind": "openai_compatible_http",
                "auth_mode": "api_key",
                "api_base_url": "https://example.com/v1",
                "api_key": "secret",
                "arbitrary_option": True,
                "idempotency_key": "profile-create-1",
            }
        )


def test_dashscope_provider_only_requires_api_key_and_uses_official_endpoints() -> None:
    payload = ProviderProfileCreateRequest.model_validate(
        {
            "display_name": "通义千问",
            "adapter_kind": "dashscope",
            "api_key": "sk-test",
            "idempotency_key": "dashscope-create-1",
        }
    )
    assert payload.api_base_url == "https://dashscope.aliyuncs.com/api/v1"
    assert payload.websocket_base_url == "wss://dashscope.aliyuncs.com/api-ws/v1"
    assert payload.auth_mode == "api_key"


def test_provider_response_has_no_encrypted_or_plain_secret_fields() -> None:
    assert {
        "api_key",
        "new_api_key",
        "nonce",
        "ciphertext",
        "auth_tag",
        "secret_fingerprint",
    }.isdisjoint(ProviderProfileOut.model_fields)


def test_secret_rotation_response_exposes_configuration_state_not_a_secret_fingerprint() -> None:
    assert {
        "api_key",
        "new_api_key",
        "nonce",
        "ciphertext",
        "auth_tag",
        "secret_fingerprint",
        "fingerprint_label",
    }.isdisjoint(RotateProviderProfileSecretOut.model_fields)


def test_provider_patch_cannot_change_credential_scope() -> None:
    assert {
        "adapter_kind",
        "auth_mode",
        "api_base_url",
        "websocket_base_url",
        "workspace_id",
        "region",
        "project_id",
        "api_key",
    }.isdisjoint(ProviderProfilePatchRequest.model_fields)
    with pytest.raises(ValidationError):
        ProviderProfilePatchRequest.model_validate(
            {
                "base_profile_version_number": 1,
                "idempotency_key": "profile-patch-1",
                "api_base_url": "https://another.example/v1",
            }
        )


def test_draft_uses_a_closed_discriminated_binding_union() -> None:
    payload = FamilyModelConfigDraftPayload.model_validate(
        {
            "bindings": [
                {
                    "capability": "llm",
                    "variant_key": "primary",
                    "enabled": True,
                    "provider_profile_id": "profile-1",
                    "requested_model": "family-chat",
                    "max_output_tokens": 2048,
                },
                {
                    "capability": "embedding",
                    "variant_key": "search",
                    "enabled": True,
                    "provider_profile_id": "profile-1",
                    "requested_model": "family-embedding",
                    "dimensions": 1024,
                },
            ]
        }
    )

    assert [binding.capability for binding in payload.bindings] == ["llm", "embedding"]
    with pytest.raises(ValidationError):
        FamilyModelConfigDraftPayload.model_validate(
            {
                "bindings": [
                    {
                        "capability": "llm",
                        "variant_key": "primary",
                        "enabled": True,
                        "provider_profile_id": "profile-1",
                        "requested_model": "family-chat",
                        "max_output_tokens": 2048,
                        "unknown_option": "blocked",
                    }
                ]
            }
        )


def test_draft_rejects_duplicate_capability_variant_identities() -> None:
    with pytest.raises(ValidationError):
        FamilyModelConfigDraftPayload.model_validate(
            {
                "bindings": [
                    {
                        "capability": "llm",
                        "variant_key": "primary",
                        "enabled": False,
                        "max_output_tokens": 1024,
                    },
                    {
                        "capability": "llm",
                        "variant_key": "primary",
                        "enabled": False,
                        "max_output_tokens": 2048,
                    },
                ]
            }
        )


@pytest.mark.parametrize('budget', [32768, 40960, 65536, 131072, 393216, 524288, None])
def test_llm_output_budget_supports_large_outputs_and_blank_default(budget):
    payload = FamilyModelConfigDraftPayload.model_validate({'bindings': [{
        'capability': 'llm', 'variant_key': 'primary', 'enabled': False, 'max_output_tokens': budget,
    }]})
    assert payload.bindings[0].max_output_tokens == budget


def test_llm_output_budget_rejects_values_beyond_application_limit():
    with pytest.raises(ValidationError):
        FamilyModelConfigDraftPayload.model_validate({'bindings': [{
            'capability': 'llm', 'variant_key': 'primary', 'enabled': False, 'max_output_tokens': 524289,
        }]})


def test_llm_context_window_and_max_input_validation():
    payload = FamilyModelConfigDraftPayload.model_validate({'bindings': [{
        'capability': 'llm',
        'variant_key': 'primary',
        'enabled': False,
        'context_window_tokens': 1048576,
        'max_input_tokens': 128000,
        'max_output_tokens': 32768,
        'supports_streaming': False,
    }]})
    binding = payload.bindings[0]
    assert binding.context_window_tokens == 1048576
    assert binding.max_input_tokens == 128000
    assert binding.supports_streaming is False

    with pytest.raises(ValidationError):
        FamilyModelConfigDraftPayload.model_validate({'bindings': [{
            'capability': 'llm',
            'variant_key': 'primary',
            'enabled': False,
            'context_window_tokens': 32768,
            'max_input_tokens': 65536,
        }]})


def test_legacy_dead_fields_stripped_while_unknown_fields_still_forbidden():
    payload = FamilyModelConfigDraftPayload.model_validate({
        'bindings': [
            {
                'capability': 'image_generation',
                'variant_key': 'text',
                'enabled': False,
                'image_size': '1024x1024',
                'response_format': 'b64_json',
                'openai_image_api_style': 'legacy_openai',
            },
            {
                'capability': 'rerank',
                'variant_key': 'search',
                'enabled': False,
                'instruction': 'legacy unused',
                'billing_scheme_key': 'rerank-request-v1',
                'rerank_endpoint_path': '/reranks',
            },
        ]
    })
    dumped_image = payload.bindings[0].model_dump(mode='json')
    assert 'image_size' not in dumped_image
    assert 'response_format' not in dumped_image
    assert dumped_image['openai_image_api_style'] == 'legacy_openai'

    dumped_rerank = payload.bindings[1].model_dump(mode='json')
    assert 'instruction' not in dumped_rerank
    assert dumped_rerank['billing_scheme_key'] == 'rerank-request-v1'
    assert dumped_rerank['rerank_endpoint_path'] == '/reranks'

    with pytest.raises(ValidationError):
        FamilyModelConfigDraftPayload.model_validate({'bindings': [{
            'capability': 'image_generation',
            'variant_key': 'text',
            'enabled': False,
            'totally_unknown': True,
        }]})


def test_price_rate_allows_null_cached_input_only_for_llm():
    payload = FamilyModelConfigDraftPayload.model_validate({
        'fx_rates': {'usd': '7.25'},
        'price_rates': [
            {
                'capability': 'llm',
                'variant_key': 'primary',
                'meter': 'cached_input_tokens',
                'unit_quantity': '1000000',
                'unit_price': None,
                'source_currency': 'usd',
            }
        ],
    })
    assert payload.fx_rates == {'USD': __import__('decimal').Decimal('7.25')}
    assert payload.price_rates[0].unit_price is None
    assert payload.price_rates[0].fx_to_cny is None

    with pytest.raises(ValidationError):
        FamilyModelConfigDraftPayload.model_validate({
            'price_rates': [
                {
                    'capability': 'llm',
                    'variant_key': 'primary',
                    'meter': 'output_tokens',
                    'unit_quantity': '1000000',
                    'unit_price': None,
                    'source_currency': 'CNY',
                }
            ]
        })


def test_llm_binding_schema_accepts_fast_variant_and_rejects_unknown():
    payload = FamilyModelConfigDraftPayload.model_validate({'bindings': [{
        'capability': 'llm',
        'variant_key': 'fast',
        'enabled': True,
        'provider_profile_id': 'profile-fast',
        'requested_model': 'qwen-turbo',
        'max_output_tokens': 8192,
        'runtime_protocol': 'chat_completions',
    }]})
    assert payload.bindings[0].variant_key == 'fast'
    assert payload.bindings[0].requested_model == 'qwen-turbo'

    with pytest.raises(ValidationError):
        FamilyModelConfigDraftPayload.model_validate({'bindings': [{
            'capability': 'llm',
            'variant_key': 'turbo',
            'enabled': False,
            'max_output_tokens': 1024,
        }]})
