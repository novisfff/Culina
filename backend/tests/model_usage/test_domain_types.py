from __future__ import annotations

from dataclasses import fields
from decimal import Decimal

import pytest

from app.core.enums import (
    ModelUsageAttributionKind,
    ModelUsageCapability,
    ModelUsageExecutionCertainty,
    ModelUsageMeasurementStatus,
    ModelUsageMeter,
    ModelUsageMeterRole,
    ModelUsageOperationSource,
    ModelUsagePricingStatus,
    ModelUsageProviderOutcome,
    ModelUsageQuantitySource,
    ModelUsageSubjectKind,
)
from app.services.model_usage.errors import ModelUsageContractError, ModelUsageError
from app.services.model_usage.types import (
    CapabilityMeterContract,
    UsageAttribution,
    UsageContext,
    UsageEstimate,
    UsageMeterQuantity,
    capability_meter_contract,
)


def test_capabilities_and_meters_are_closed_sets() -> None:
    assert {item.value for item in ModelUsageCapability} == {
        "llm",
        "embedding",
        "rerank",
        "stt",
        "tts",
        "realtime_audio",
        "image_generation",
    }
    assert {item.value for item in ModelUsageMeter} == {
        "input_tokens",
        "uncached_input_tokens",
        "cached_input_tokens",
        "output_tokens",
        "total_tokens",
        "embedding_tokens",
        "rerank_requests",
        "rerank_documents",
        "audio_input_seconds",
        "audio_output_seconds",
        "audio_input_tokens",
        "audio_output_tokens",
        "tts_characters",
        "tts_tokens",
        "generated_images",
        "request_units",
    }
    assert {item.value for item in ModelUsageMeterRole} == {"billable", "informational"}


def test_operation_sources_are_stable() -> None:
    assert {item.value for item in ModelUsageOperationSource} == {
        "interactive",
        "background_index",
        "image_job",
    }


@pytest.mark.parametrize(
    ("enum_type", "expected"),
    (
        (ModelUsagePricingStatus, {"priced", "unpriced"}),
        (
            ModelUsageProviderOutcome,
            {"succeeded", "failed_billed", "not_billed", "unknown"},
        ),
        (
            ModelUsageExecutionCertainty,
            {"confirmed_executed", "confirmed_not_executed", "unknown"},
        ),
        (ModelUsageMeasurementStatus, {"exact", "estimated"}),
        (ModelUsageAttributionKind, {"user", "system"}),
        (ModelUsageSubjectKind, {"user", "system"}),
        (
            ModelUsageQuantitySource,
            {"provider", "server_measured", "estimated"},
        ),
    ),
)
def test_controlled_domain_enums_are_closed_sets(
    enum_type: type, expected: set[str]
) -> None:
    assert {item.value for item in enum_type} == expected


def test_meter_registry_is_capability_scoped() -> None:
    llm_total = capability_meter_contract(
        ModelUsageCapability.LLM,
        ModelUsageMeter.TOTAL_TOKENS,
    )

    assert llm_total.capability is ModelUsageCapability.LLM
    assert "meter_role" not in llm_total.__dataclass_fields__
    with pytest.raises(KeyError):
        capability_meter_contract(
            ModelUsageCapability.EMBEDDING,
            ModelUsageMeter.TOTAL_TOKENS,
        )


def test_usage_attribution_validates_user_and_system_identity() -> None:
    user = UsageAttribution(
        family_id="family-a",
        attribution_kind=ModelUsageAttributionKind.USER,
        actor_user_id="user-a",
        operation_source=ModelUsageOperationSource.INTERACTIVE,
        logical_operation_id="run-a",
    )
    assert user.actor_user_id == "user-a"

    with pytest.raises(ValueError, match="requires actor_user_id"):
        UsageAttribution(
            family_id="family-a",
            attribution_kind=ModelUsageAttributionKind.USER,
            actor_user_id=None,
            operation_source=ModelUsageOperationSource.INTERACTIVE,
            logical_operation_id="run-a",
        )

    with pytest.raises(ValueError, match="cannot carry actor_user_id"):
        UsageAttribution(
            family_id="family-a",
            attribution_kind=ModelUsageAttributionKind.SYSTEM,
            actor_user_id="user-a",
            operation_source=ModelUsageOperationSource.BACKGROUND_INDEX,
            logical_operation_id="job-a",
        )


def test_usage_contracts_have_no_business_content_fields() -> None:
    forbidden = {
        "prompt",
        "response",
        "query",
        "text",
        "document",
        "media_url",
        "user_id",
    }
    contracts = (
        CapabilityMeterContract,
        UsageAttribution,
        UsageContext,
        UsageMeterQuantity,
        UsageEstimate,
    )

    for contract in contracts:
        assert forbidden.isdisjoint(field.name for field in fields(contract))


def test_usage_estimate_sums_matching_meter() -> None:
    estimate = UsageEstimate(
        meters=(
            UsageMeterQuantity(
                meter=ModelUsageMeter.TOTAL_TOKENS,
                quantity=Decimal("2"),
                meter_role=ModelUsageMeterRole.INFORMATIONAL,
                quantity_source=ModelUsageQuantitySource.ESTIMATED,
            ),
            UsageMeterQuantity(
                meter=ModelUsageMeter.TOTAL_TOKENS,
                quantity=Decimal("3"),
                meter_role=ModelUsageMeterRole.INFORMATIONAL,
                quantity_source=ModelUsageQuantitySource.ESTIMATED,
            ),
        )
    )

    assert estimate.quantity(ModelUsageMeter.TOTAL_TOKENS) == Decimal("5")
    assert estimate.quantity(ModelUsageMeter.INPUT_TOKENS) == Decimal("0")


def test_model_usage_errors_expose_stable_codes() -> None:
    error = ModelUsageContractError("family_model_price_incomplete")

    assert isinstance(error, ModelUsageError)
    assert error.code == "family_model_price_incomplete"
    assert str(error) == "family_model_price_incomplete"


def test_model_usage_error_requires_a_stable_code() -> None:
    with pytest.raises(ValueError, match="stable code"):
        ModelUsageError()
