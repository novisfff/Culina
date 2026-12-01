from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import (
    FamilyModelPricePurpose,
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
)
from app.models.domain import Family, User
from app.models.family_model_settings import FamilyModelSettings
from app.models.model_usage import (
    ModelUsageEvent,
    ModelUsageEventMeter,
    ModelUsagePriceRate,
    ModelUsagePriceVersion,
)
from app.services.model_usage.simple_recorder import (
    SimpleUsageRecord,
    build_llm_usage_meters,
    get_model_usage_mode,
    is_model_usage_enabled,
    normalize_llm_token_usage,
    record_simple_usage,
)
from app.services.model_usage.types import UsageAttribution, UsageMeterQuantity


NOW = datetime(2026, 11, 15, 10, 0, tzinfo=timezone.utc)


def _seed_family_and_price(db: Session) -> tuple[Family, User, ModelUsagePriceVersion]:
    family = Family(id="family-simple", name="简单家庭", motto="", location="")
    user = User(
        id="user-simple",
        username="user-simple",
        display_name="简单成员",
        avatar_seed="简",
        is_active=True,
    )
    db.add_all([family, user])
    db.flush()

    price_version = ModelUsagePriceVersion(
        id="pv-simple-1",
        family_id=family.id,
        config_revision_id="rev-simple-1",
        purpose=FamilyModelPricePurpose.ACTIVE,
        version_number=1,
        status="published",
        effective_from=NOW,
        reviewed_at=NOW,
        source_ref="family-managed-model-settings",
        change_note="测试单价",
        operator="user-simple",
        manifest_checksum="a" * 64,
        model_aliases_json={},
        fx_rates_json={"CNY": "1"},
    )
    db.add(price_version)
    db.flush()

    db.add_all(
        [
            ModelUsagePriceRate(
                id="rate-uncached",
                price_version_id=price_version.id,
                provider="profile-openai",
                billing_model="gpt-4o",
                capability=ModelUsageCapability.LLM,
                variant_key="primary",
                billing_scheme_key="openai_chat",
                meter=ModelUsageMeter.UNCACHED_INPUT_TOKENS,
                meter_role=ModelUsageMeterRole.BILLABLE,
                unit_quantity=Decimal("1000"),
                unit_price=Decimal("0.010000000000"),
                source_currency="CNY",
                fx_to_cny=Decimal("1"),
                unit_price_cny=Decimal("0.010000000000"),
                reported_model_aliases=[],
            ),
            ModelUsagePriceRate(
                id="rate-cached",
                price_version_id=price_version.id,
                provider="profile-openai",
                billing_model="gpt-4o",
                capability=ModelUsageCapability.LLM,
                variant_key="primary",
                billing_scheme_key="openai_chat",
                meter=ModelUsageMeter.CACHED_INPUT_TOKENS,
                meter_role=ModelUsageMeterRole.BILLABLE,
                unit_quantity=Decimal("1000"),
                unit_price=Decimal("0.005000000000"),
                source_currency="CNY",
                fx_to_cny=Decimal("1"),
                unit_price_cny=Decimal("0.005000000000"),
                reported_model_aliases=[],
            ),
            ModelUsagePriceRate(
                id="rate-output",
                price_version_id=price_version.id,
                provider="profile-openai",
                billing_model="gpt-4o",
                capability=ModelUsageCapability.LLM,
                variant_key="primary",
                billing_scheme_key="openai_chat",
                meter=ModelUsageMeter.OUTPUT_TOKENS,
                meter_role=ModelUsageMeterRole.BILLABLE,
                unit_quantity=Decimal("1000"),
                unit_price=Decimal("0.020000000000"),
                source_currency="CNY",
                fx_to_cny=Decimal("1"),
                unit_price_cny=Decimal("0.020000000000"),
                reported_model_aliases=[],
            ),
        ]
    )
    db.add(
        FamilyModelSettings(
            family_id=family.id,
            active_config_revision_id="rev-simple-1",
            active_price_version_id=price_version.id,
            version_number=1,
        )
    )
    db.flush()
    return family, user, price_version


def test_simple_mode_persists_priced_event_and_meters(
    model_usage_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.model_usage.simple_recorder.get_settings",
        lambda: SimpleNamespace(model_usage_mode="simple"),
    )
    family, user, price_version = _seed_family_and_price(model_usage_db)

    meters, measurement_status, _ = build_llm_usage_meters(
        {
            "prompt_tokens": 1000,
            "completion_tokens": 500,
            "prompt_tokens_details": {"cached_tokens": 200},
        },
        estimated_input_tokens=1,
        estimated_output_tokens=1,
    )
    assert measurement_status is ModelUsageMeasurementStatus.EXACT
    event_id = record_simple_usage(
        SimpleUsageRecord(
            attribution=UsageAttribution(
                family_id=family.id,
                attribution_kind=ModelUsageAttributionKind.USER,
                actor_user_id=user.id,
                operation_source=ModelUsageOperationSource.INTERACTIVE,
                logical_operation_id="op-simple-1",
            ),
            capability=ModelUsageCapability.LLM,
            provider="profile-openai",
            requested_model="gpt-4o",
            reported_model="gpt-4o-2026-08",
            billing_model="gpt-4o",
            variant_key="primary",
            billing_scheme_key="openai_chat",
            config_revision_id="rev-simple-1",
            price_version_id=price_version.id,
            meters=meters,
            attempt_key="attempt-simple-priced",
            dispatched_at=NOW,
            completed_at=NOW,
        ),
        db=model_usage_db,
    )
    assert event_id is not None

    event = model_usage_db.get(ModelUsageEvent, event_id)
    assert event is not None
    assert event.recovery_source == "simple"
    assert event.pricing_status is ModelUsagePricingStatus.PRICED
    assert event.provider_outcome is ModelUsageProviderOutcome.SUCCEEDED
    assert event.execution_certainty is ModelUsageExecutionCertainty.CONFIRMED_EXECUTED
    assert event.measurement_status is ModelUsageMeasurementStatus.EXACT
    # 800 * 0.01/1000 + 200 * 0.005/1000 + 500 * 0.02/1000 = 0.008 + 0.001 + 0.010 = 0.019
    assert event.cost_cny == Decimal("0.019000000000")

    event_meters = list(
        model_usage_db.scalars(
            select(ModelUsageEventMeter).where(ModelUsageEventMeter.event_id == event_id)
        )
    )
    assert len(event_meters) == 5
    by_meter = {row.meter: row for row in event_meters}
    assert by_meter[ModelUsageMeter.UNCACHED_INPUT_TOKENS].quantity == Decimal("800.000000")
    assert by_meter[ModelUsageMeter.CACHED_INPUT_TOKENS].quantity == Decimal("200.000000")
    assert by_meter[ModelUsageMeter.OUTPUT_TOKENS].quantity == Decimal("500.000000")
    assert by_meter[ModelUsageMeter.TOTAL_TOKENS].quantity == Decimal("1500.000000")


def test_simple_mode_falls_back_to_unpriced_when_rates_missing(
    model_usage_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.model_usage.simple_recorder.get_settings",
        lambda: SimpleNamespace(model_usage_mode="simple"),
    )
    family, user, _ = _seed_family_and_price(model_usage_db)

    event_id = record_simple_usage(
        SimpleUsageRecord(
            attribution=UsageAttribution(
                family_id=family.id,
                attribution_kind=ModelUsageAttributionKind.USER,
                actor_user_id=user.id,
                operation_source=ModelUsageOperationSource.INTERACTIVE,
                logical_operation_id="op-unpriced",
            ),
            capability=ModelUsageCapability.IMAGE_GENERATION,
            provider="profile-unknown",
            requested_model="unknown-image-model",
            meters=(
                UsageMeterQuantity(
                    meter=ModelUsageMeter.GENERATED_IMAGES,
                    quantity=Decimal("1"),
                    meter_role=ModelUsageMeterRole.BILLABLE,
                    quantity_source=ModelUsageQuantitySource.SERVER_MEASURED,
                ),
            ),
            attempt_key="attempt-unpriced",
            completed_at=NOW,
        ),
        db=model_usage_db,
    )
    assert event_id is not None
    event = model_usage_db.get(ModelUsageEvent, event_id)
    assert event is not None
    assert event.pricing_status is ModelUsagePricingStatus.UNPRICED
    assert event.cost_cny is None


def test_off_mode_skips_all_database_writes(
    model_usage_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.model_usage.simple_recorder.get_settings",
        lambda: SimpleNamespace(model_usage_mode="off"),
    )
    assert get_model_usage_mode() == "off"
    assert is_model_usage_enabled() is False

    family, user, _ = _seed_family_and_price(model_usage_db)
    event_id = record_simple_usage(
        SimpleUsageRecord(
            attribution=UsageAttribution(
                family_id=family.id,
                attribution_kind=ModelUsageAttributionKind.USER,
                actor_user_id=user.id,
                operation_source=ModelUsageOperationSource.INTERACTIVE,
                logical_operation_id="op-off",
            ),
            capability=ModelUsageCapability.LLM,
            provider="profile-openai",
            requested_model="gpt-4o",
            attempt_key="attempt-off",
            completed_at=NOW,
        ),
        db=model_usage_db,
    )
    assert event_id is None
    assert model_usage_db.query(ModelUsageEvent).count() == 0


def test_duplicate_attempt_key_skips_without_poisoning_caller_session(
    model_usage_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.model_usage.simple_recorder.get_settings",
        lambda: SimpleNamespace(model_usage_mode="simple"),
    )
    family, user, price_version = _seed_family_and_price(model_usage_db)
    record = SimpleUsageRecord(
        attribution=UsageAttribution(
            family_id=family.id,
            attribution_kind=ModelUsageAttributionKind.USER,
            actor_user_id=user.id,
            operation_source=ModelUsageOperationSource.INTERACTIVE,
            logical_operation_id="op-dup",
        ),
        capability=ModelUsageCapability.LLM,
        provider="profile-openai",
        requested_model="gpt-4o",
        variant_key="primary",
        config_revision_id="rev-simple-1",
        price_version_id=price_version.id,
        meters=build_llm_usage_meters(
            {"prompt_tokens": 100, "completion_tokens": 50},
            estimated_input_tokens=1,
            estimated_output_tokens=1,
        )[0],
        attempt_key="attempt-dup-1",
        completed_at=NOW,
    )

    first = record_simple_usage(record, db=model_usage_db)
    second = record_simple_usage(record, db=model_usage_db)

    assert first is not None
    assert second is None
    assert model_usage_db.query(ModelUsageEvent).count() == 1


def test_best_effort_swallows_db_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.model_usage.simple_recorder.get_settings",
        lambda: SimpleNamespace(model_usage_mode="simple"),
    )

    def broken_factory():
        raise RuntimeError("db temporarily unreachable")

    result = record_simple_usage(
        SimpleUsageRecord(
            attribution=UsageAttribution(
                family_id="family-a",
                attribution_kind=ModelUsageAttributionKind.SYSTEM,
                actor_user_id=None,
                operation_source=ModelUsageOperationSource.BACKGROUND_INDEX,
                logical_operation_id="op-fail",
            ),
            capability=ModelUsageCapability.EMBEDDING,
            provider="profile-a",
            requested_model="embed-1",
            completed_at=NOW,
        ),
        session_factory=broken_factory,
    )
    assert result is None


def test_normalize_llm_token_usage_handles_chat_and_responses_shapes() -> None:
    chat = normalize_llm_token_usage(
        {
            "prompt_tokens": 1200,
            "completion_tokens": 300,
            "prompt_tokens_details": {"cached_tokens": 400},
        }
    )
    assert chat is not None
    chat_map = {m.meter: m.quantity for m in chat}
    assert chat_map[ModelUsageMeter.INPUT_TOKENS] == Decimal("1200.000000")
    assert chat_map[ModelUsageMeter.UNCACHED_INPUT_TOKENS] == Decimal("800.000000")
    assert chat_map[ModelUsageMeter.CACHED_INPUT_TOKENS] == Decimal("400.000000")
    assert chat_map[ModelUsageMeter.OUTPUT_TOKENS] == Decimal("300.000000")
    assert chat_map[ModelUsageMeter.TOTAL_TOKENS] == Decimal("1500.000000")

    responses = normalize_llm_token_usage(
        {
            "input_tokens": 900,
            "output_tokens": 150,
            "input_tokens_details": {"cached_tokens": 200},
        }
    )
    assert responses is not None
    resp_map = {m.meter: m.quantity for m in responses}
    assert resp_map[ModelUsageMeter.UNCACHED_INPUT_TOKENS] == Decimal("700.000000")
    assert resp_map[ModelUsageMeter.CACHED_INPUT_TOKENS] == Decimal("200.000000")
    assert resp_map[ModelUsageMeter.OUTPUT_TOKENS] == Decimal("150.000000")

    est_meters, status, reason = build_llm_usage_meters(
        None,
        estimated_input_tokens=50,
        estimated_output_tokens=20,
    )
    assert status is ModelUsageMeasurementStatus.ESTIMATED
    assert reason == "provider_usage_missing"
    est_map = {m.meter: m.quantity for m in est_meters}
    assert est_map[ModelUsageMeter.UNCACHED_INPUT_TOKENS] == Decimal("50.000000")
    assert est_map[ModelUsageMeter.OUTPUT_TOKENS] == Decimal("20.000000")
