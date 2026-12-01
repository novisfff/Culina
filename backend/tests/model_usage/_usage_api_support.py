from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.deps import get_current_auth
from app.core.enums import (
    MembershipStatus,
    ModelUsageCapability,
    ModelUsageExecutionCertainty,
    ModelUsageMeasurementStatus,
    ModelUsageMeter,
    ModelUsageMeterRole,
    ModelUsagePricingStatus,
    ModelUsageProviderOutcome,
    ModelUsageQuantitySource,
    UserRole,
)
from app.core.utils import utcnow
from app.db.session import get_db
from app.main import app
from app.models.domain import Base, Family, Membership, User
from app.models.model_usage import (
    ModelUsageEvent,
    ModelUsageEventMeter,
    ModelUsageSubject,
)
from app.services.model_usage.periods import shanghai_billing_period
from app.services.model_usage.subjects import ensure_user_subject, unlink_user_subjects


NOW = utcnow()
CURRENT_PERIOD = shanghai_billing_period(NOW)


@dataclass(frozen=True, slots=True)
class UsageApiContext:
    client: TestClient
    SessionLocal: sessionmaker[Session]
    use_auth: Callable[[str, str], None]
    family_a_id: str
    family_b_id: str
    owner_a_id: str
    owner_a_membership_id: str
    member_a_id: str
    member_a_membership_id: str
    member_no_subject_id: str
    member_no_subject_membership_id: str
    owner_b_id: str
    owner_b_membership_id: str
    deleted_subject_label: str
    secret_subject_key: str
    period: str
    previous_period: str


def _user(user_id: str, display_name: str) -> User:
    return User(
        id=user_id,
        username=user_id,
        display_name=display_name,
        avatar_seed=display_name,
        is_active=True,
    )


def _membership(
    membership_id: str,
    family_id: str,
    user_id: str,
    role: UserRole,
) -> Membership:
    return Membership(
        id=membership_id,
        family_id=family_id,
        user_id=user_id,
        role=role,
        status=MembershipStatus.ACTIVE,
    )


def _seed_event(
    db: Session,
    *,
    event_id: str,
    family_id: str,
    subject: ModelUsageSubject,
    capability: ModelUsageCapability,
    provider: str,
    requested_model: str,
    billing_model: str,
    pricing_status: ModelUsagePricingStatus,
    cost_cny: Decimal | None,
    completed_at: datetime,
    provider_request_id: str | None = None,
    measurement_status: ModelUsageMeasurementStatus = ModelUsageMeasurementStatus.EXACT,
    meters: tuple[tuple[ModelUsageMeter, Decimal, ModelUsageMeterRole, Decimal | None], ...] = (),
) -> ModelUsageEvent:
    period = shanghai_billing_period(completed_at)
    event = ModelUsageEvent(
        id=event_id,
        recovery_source="simple",
        attempt_key=f"attempt-{event_id}",
        fingerprint=f"fp-{event_id}",
        client_attempt_id=f"mua-{event_id}",
        family_id=family_id,
        subject_id=subject.id,
        subject_key=subject.subject_key,
        capability=capability,
        provider=provider,
        requested_model=requested_model,
        reported_model=billing_model,
        billing_model=billing_model,
        variant_key="primary",
        billing_scheme_key="simple",
        pricing_status=pricing_status,
        period_start=period.start_at,
        period_end=period.end_at,
        provider_outcome=ModelUsageProviderOutcome.SUCCEEDED,
        execution_certainty=ModelUsageExecutionCertainty.CONFIRMED_EXECUTED,
        measurement_status=measurement_status,
        cost_cny=cost_cny,
        provider_request_id=provider_request_id,
        dispatched_at=completed_at,
        completed_at=completed_at,
    )
    db.add(event)
    db.flush()
    for meter, quantity, role, meter_cost in meters:
        db.add(
            ModelUsageEventMeter(
                id=f"meter-{event_id}-{meter.value}",
                event_id=event.id,
                meter_key=meter.value,
                meter=meter,
                meter_role=role,
                quantity=quantity,
                quantity_source=ModelUsageQuantitySource.PROVIDER,
                cost_cny=meter_cost,
            )
        )
    db.flush()
    return event


@pytest.fixture()
def usage_api() -> Iterator[UsageApiContext]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    now = utcnow()
    current_period = shanghai_billing_period(now)
    previous_instant = current_period.start_at - timedelta(days=5)
    previous_period = shanghai_billing_period(previous_instant)

    with SessionLocal() as db:
        db.add_all(
            [
                Family(id="family-a", name="甲家庭", motto="", location=""),
                Family(id="family-b", name="乙家庭", motto="", location=""),
                _user("owner-a", "户主甲"),
                _user("member-a", "成员甲"),
                _user("member-fresh", "新成员"),
                _user("deleted-a", "已注销成员"),
                _user("owner-b", "户主乙"),
                _membership("m-owner-a", "family-a", "owner-a", UserRole.OWNER),
                _membership("m-member-a", "family-a", "member-a", UserRole.MEMBER),
                _membership(
                    "m-member-fresh", "family-a", "member-fresh", UserRole.MEMBER
                ),
                _membership("m-owner-b", "family-b", "owner-b", UserRole.OWNER),
            ]
        )
        db.flush()

        owner_a_subject = ensure_user_subject(db, family_id="family-a", user_id="owner-a")
        member_a_subject = ensure_user_subject(db, family_id="family-a", user_id="member-a")
        deleted_subject = ensure_user_subject(db, family_id="family-a", user_id="deleted-a")
        owner_b_subject = ensure_user_subject(db, family_id="family-b", user_id="owner-b")

        # Current month events in family-a
        _seed_event(
            db,
            event_id="evt-owner-llm",
            family_id="family-a",
            subject=owner_a_subject,
            capability=ModelUsageCapability.LLM,
            provider="profile-openai-a",
            requested_model="gpt-4o",
            billing_model="gpt-4o",
            pricing_status=ModelUsagePricingStatus.PRICED,
            cost_cny=Decimal("1.250000000000"),
            completed_at=now - timedelta(minutes=10),
            provider_request_id="req-owner-secret-1",
            meters=(
                (
                    ModelUsageMeter.INPUT_TOKENS,
                    Decimal("1000"),
                    ModelUsageMeterRole.INFORMATIONAL,
                    None,
                ),
                (
                    ModelUsageMeter.OUTPUT_TOKENS,
                    Decimal("250"),
                    ModelUsageMeterRole.BILLABLE,
                    Decimal("1.250000000000"),
                ),
            ),
        )
        _seed_event(
            db,
            event_id="evt-member-llm",
            family_id="family-a",
            subject=member_a_subject,
            capability=ModelUsageCapability.LLM,
            provider="profile-dashscope-a",
            requested_model="qwen-max",
            billing_model="qwen-max",
            pricing_status=ModelUsagePricingStatus.PRICED,
            cost_cny=Decimal("0.750000000000"),
            completed_at=now - timedelta(minutes=5),
            provider_request_id="req-member-secret-2",
            meters=(
                (
                    ModelUsageMeter.INPUT_TOKENS,
                    Decimal("600"),
                    ModelUsageMeterRole.INFORMATIONAL,
                    None,
                ),
                (
                    ModelUsageMeter.OUTPUT_TOKENS,
                    Decimal("150"),
                    ModelUsageMeterRole.BILLABLE,
                    Decimal("0.750000000000"),
                ),
            ),
        )
        _seed_event(
            db,
            event_id="evt-deleted-image",
            family_id="family-a",
            subject=deleted_subject,
            capability=ModelUsageCapability.IMAGE_GENERATION,
            provider="profile-openai-a",
            requested_model="gpt-image-1",
            billing_model="gpt-image-1",
            pricing_status=ModelUsagePricingStatus.UNPRICED,
            cost_cny=None,
            completed_at=now - timedelta(minutes=2),
            provider_request_id="req-deleted-secret-3",
            measurement_status=ModelUsageMeasurementStatus.ESTIMATED,
            meters=(
                (
                    ModelUsageMeter.GENERATED_IMAGES,
                    Decimal("1"),
                    ModelUsageMeterRole.BILLABLE,
                    None,
                ),
            ),
        )

        # Previous month historical event in family-a (queried directly from raw events)
        _seed_event(
            db,
            event_id="evt-prev-month",
            family_id="family-a",
            subject=owner_a_subject,
            capability=ModelUsageCapability.EMBEDDING,
            provider="profile-openai-a",
            requested_model="text-embedding-3-small",
            billing_model="text-embedding-3-small",
            pricing_status=ModelUsagePricingStatus.PRICED,
            cost_cny=Decimal("0.300000000000"),
            completed_at=previous_instant,
            provider_request_id="req-prev-month-4",
            meters=(
                (
                    ModelUsageMeter.EMBEDDING_TOKENS,
                    Decimal("2000"),
                    ModelUsageMeterRole.BILLABLE,
                    Decimal("0.300000000000"),
                ),
            ),
        )

        # Family B isolated event
        _seed_event(
            db,
            event_id="evt-family-b",
            family_id="family-b",
            subject=owner_b_subject,
            capability=ModelUsageCapability.LLM,
            provider="profile-secret-b",
            requested_model="secret-b-model",
            billing_model="secret-b-model",
            pricing_status=ModelUsagePricingStatus.PRICED,
            cost_cny=Decimal("99.000000000000"),
            completed_at=now - timedelta(minutes=1),
            provider_request_id="req-family-b-secret",
            meters=(
                (
                    ModelUsageMeter.OUTPUT_TOKENS,
                    Decimal("9999"),
                    ModelUsageMeterRole.BILLABLE,
                    Decimal("99.000000000000"),
                ),
            ),
        )

        unlinked = unlink_user_subjects(db, user_id="deleted-a")
        deleted_label = unlinked[0].anonymized_label or "已删除成员 1"
        secret_subject_key = member_a_subject.subject_key
        db.commit()

    current_auth: dict[str, str] = {
        "user_id": "owner-a",
        "membership_id": "m-owner-a",
    }

    def override_get_db() -> Iterator[Session]:
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def override_get_current_auth(
        db: Session = Depends(override_get_db),
    ) -> tuple[User, Membership]:
        user = db.get(User, current_auth["user_id"])
        membership = db.get(Membership, current_auth["membership_id"])
        assert user is not None and membership is not None
        return user, membership

    def use_auth(user_id: str, membership_id: str) -> None:
        current_auth["user_id"] = user_id
        current_auth["membership_id"] = membership_id

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_auth] = override_get_current_auth
    client = TestClient(app)
    try:
        yield UsageApiContext(
            client=client,
            SessionLocal=SessionLocal,
            use_auth=use_auth,
            family_a_id="family-a",
            family_b_id="family-b",
            owner_a_id="owner-a",
            owner_a_membership_id="m-owner-a",
            member_a_id="member-a",
            member_a_membership_id="m-member-a",
            member_no_subject_id="member-fresh",
            member_no_subject_membership_id="m-member-fresh",
            owner_b_id="owner-b",
            owner_b_membership_id="m-owner-b",
            deleted_subject_label=deleted_label,
            secret_subject_key=secret_subject_key,
            period=current_period.local_month,
            previous_period=previous_period.local_month,
        )
    finally:
        client.close()
        app.dependency_overrides.clear()
        engine.dispose()
