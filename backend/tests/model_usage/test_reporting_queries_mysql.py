from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session, sessionmaker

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
)
from app.models.model_usage import ModelUsageEvent, ModelUsageEventMeter
from app.services.model_usage.periods import shanghai_billing_period
from app.services.model_usage.queries import (
    get_family_usage_breakdown,
    get_family_usage_overview,
    get_personal_usage_breakdown,
    get_personal_usage_overview,
)
from app.services.model_usage.subjects import ensure_user_subject
from tests.model_usage.test_migration_mysql import (
    MySqlAlembicDatabase,
    require_model_usage_mysql_url,
)


pytestmark = [pytest.mark.mysql, pytest.mark.mysql_reporting]


@pytest.fixture()
def mysql_reporting_session() -> Iterator[Session]:
    database = MySqlAlembicDatabase.from_test_url(require_model_usage_mysql_url())
    database.recreate()
    try:
        database.upgrade("head")
        database.seed_existing_families()
        engine = database.engine
        try:
            SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
            with SessionLocal() as db:
                yield db
        finally:
            engine.dispose()
    finally:
        database.dispose()


def _insert_event(
    db: Session,
    *,
    event_id: str,
    family_id: str,
    user_id: str,
    capability: ModelUsageCapability,
    provider: str,
    model: str,
    pricing_status: ModelUsagePricingStatus,
    cost_cny: Decimal | None,
    completed_at: datetime,
    meter: ModelUsageMeter,
    quantity: Decimal,
) -> None:
    subject = ensure_user_subject(db, family_id=family_id, user_id=user_id)
    period = shanghai_billing_period(completed_at)
    event = ModelUsageEvent(
        id=event_id,
        recovery_source="simple",
        attempt_key=f"mysql-reporting-{event_id}",
        fingerprint=f"fp-{event_id}",
        client_attempt_id=f"mua-{event_id}",
        family_id=family_id,
        subject_id=subject.id,
        subject_key=subject.subject_key,
        capability=capability,
        provider=provider,
        requested_model=model,
        reported_model=model,
        billing_model=model,
        variant_key="primary",
        billing_scheme_key="simple",
        pricing_status=pricing_status,
        period_start=period.start_at,
        period_end=period.end_at,
        provider_outcome=ModelUsageProviderOutcome.SUCCEEDED,
        execution_certainty=ModelUsageExecutionCertainty.CONFIRMED_EXECUTED,
        measurement_status=ModelUsageMeasurementStatus.EXACT,
        cost_cny=cost_cny,
        dispatched_at=completed_at,
        completed_at=completed_at,
    )
    db.add(event)
    db.flush()
    db.add(
        ModelUsageEventMeter(
            id=f"meter-{event_id}",
            event_id=event.id,
            meter_key=meter.value,
            meter=meter,
            meter_role=ModelUsageMeterRole.BILLABLE,
            quantity=quantity,
            quantity_source=ModelUsageQuantitySource.PROVIDER,
            cost_cny=cost_cny,
        )
    )
    db.flush()


def test_mysql_raw_event_reporting_overview_and_breakdowns(
    mysql_reporting_session: Session,
) -> None:
    db = mysql_reporting_session
    now = datetime(2026, 11, 15, 10, 0, tzinfo=timezone.utc)
    previous = datetime(2026, 10, 20, 8, 0, tzinfo=timezone.utc)

    _insert_event(
        db,
        event_id="mysql-evt-1",
        family_id="family-a",
        user_id="user-a",
        capability=ModelUsageCapability.LLM,
        provider="profile-a",
        model="gpt-4o",
        pricing_status=ModelUsagePricingStatus.PRICED,
        cost_cny=Decimal("1.500000000000"),
        completed_at=now - timedelta(hours=1),
        meter=ModelUsageMeter.OUTPUT_TOKENS,
        quantity=Decimal("300"),
    )
    _insert_event(
        db,
        event_id="mysql-evt-2",
        family_id="family-a",
        user_id="user-b",
        capability=ModelUsageCapability.IMAGE_GENERATION,
        provider="profile-a",
        model="gpt-image-1",
        pricing_status=ModelUsagePricingStatus.UNPRICED,
        cost_cny=None,
        completed_at=now - timedelta(minutes=30),
        meter=ModelUsageMeter.GENERATED_IMAGES,
        quantity=Decimal("1"),
    )
    _insert_event(
        db,
        event_id="mysql-evt-prev",
        family_id="family-a",
        user_id="user-a",
        capability=ModelUsageCapability.EMBEDDING,
        provider="profile-a",
        model="text-embedding-3-small",
        pricing_status=ModelUsagePricingStatus.PRICED,
        cost_cny=Decimal("0.200000000000"),
        completed_at=previous,
        meter=ModelUsageMeter.EMBEDDING_TOKENS,
        quantity=Decimal("1000"),
    )
    _insert_event(
        db,
        event_id="mysql-evt-other-family",
        family_id="family-b",
        user_id="user-c",
        capability=ModelUsageCapability.LLM,
        provider="profile-b",
        model="secret-b",
        pricing_status=ModelUsagePricingStatus.PRICED,
        cost_cny=Decimal("50.000000000000"),
        completed_at=now - timedelta(minutes=5),
        meter=ModelUsageMeter.OUTPUT_TOKENS,
        quantity=Decimal("9999"),
    )
    db.commit()

    overview = get_family_usage_overview(
        db,
        family_id="family-a",
        period="2026-11",
        now=now,
    )
    assert overview.source == "raw"
    assert overview.aggregate.request_count == 2
    assert overview.aggregate.known_priced_cost_cny == Decimal("1.500000000000")
    assert overview.aggregate.pricing_complete is False
    assert overview.aggregate.unpriced_event_count == 1
    assert overview.aggregate.meter_totals[ModelUsageMeter.OUTPUT_TOKENS] == Decimal("300.000000")

    prev_overview = get_family_usage_overview(
        db,
        family_id="family-a",
        period="2026-10",
        now=now,
    )
    assert prev_overview.aggregate.request_count == 1
    assert prev_overview.aggregate.total_cost_cny == Decimal("0.200000000000")

    me_overview = get_personal_usage_overview(
        db,
        family_id="family-a",
        user_id="user-b",
        period="2026-11",
        now=now,
    )
    assert me_overview.aggregate.request_count == 1
    assert me_overview.aggregate.meter_totals[ModelUsageMeter.GENERATED_IMAGES] == Decimal("1.000000")

    cap_breakdown = get_family_usage_breakdown(
        db,
        family_id="family-a",
        period="2026-11",
        group_by="capability",
        now=now,
    )
    assert {item.capability for item in cap_breakdown.items} == {
        ModelUsageCapability.LLM,
        ModelUsageCapability.IMAGE_GENERATION,
    }

    me_breakdown = get_personal_usage_breakdown(
        db,
        family_id="family-a",
        user_id="user-a",
        period="2026-11",
        group_by="daily_capability_cost",
        now=now,
    )
    assert len(me_breakdown.items) == 1
    assert me_breakdown.items[0].local_day is not None
    assert me_breakdown.items[0].local_day.isoformat() == "2026-11-15"
