from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum as SqlEnum,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import (
    FamilyModelPricePurpose,
    ModelUsageCapability,
    ModelUsageExecutionCertainty,
    ModelUsageMeasurementStatus,
    ModelUsageMeter,
    ModelUsageMeterRole,
    ModelUsagePricingStatus,
    ModelUsageProviderOutcome,
    ModelUsageQuantitySource,
    ModelUsageSubjectKind,
)
from app.core.utils import create_id, utcnow
from app.models.domain import Base


MONEY = Numeric(30, 12)
QUANTITY = Numeric(30, 6)


def _enum_type(enum_class: type) -> SqlEnum:
    return SqlEnum(
        enum_class,
        native_enum=False,
        values_callable=lambda items: [item.value for item in items],
    )


class ModelUsagePriceVersion(Base):
    __tablename__ = "model_usage_price_versions"
    __table_args__ = (
        UniqueConstraint("version_number", name="uq_model_usage_price_version_number"),
        Index("ix_model_usage_price_version_status_effective", "status", "effective_from"),
    )

    id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=lambda: create_id("usage-price")
    )
    family_id: Mapped[str | None] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), nullable=True
    )
    config_revision_id: Mapped[str | None] = mapped_column(
        ForeignKey("family_model_config_revisions.id", ondelete="RESTRICT"), nullable=True
    )
    search_profile_id: Mapped[str | None] = mapped_column(
        ForeignKey("family_search_profiles.id", ondelete="RESTRICT"), nullable=True
    )
    base_price_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("model_usage_price_versions.id", ondelete="RESTRICT"), nullable=True
    )
    purpose: Mapped[FamilyModelPricePurpose] = mapped_column(
        _enum_type(FamilyModelPricePurpose),
        nullable=False,
        default=FamilyModelPricePurpose.LEGACY_GLOBAL,
    )
    published_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reviewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    change_note: Mapped[str] = mapped_column(Text, nullable=False)
    operator: Mapped[str] = mapped_column(String(120), nullable=False)
    change_ticket: Mapped[str | None] = mapped_column(String(160), nullable=True)
    manifest_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    model_aliases_json: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False)
    fx_rates_json: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class ModelUsagePriceRate(Base):
    __tablename__ = "model_usage_price_rates"
    __table_args__ = (
        UniqueConstraint(
            "price_version_id",
            "provider",
            "billing_model",
            "capability",
            "variant_key",
            "billing_scheme_key",
            "meter",
            name="uq_model_usage_price_rate_identity",
        ),
        Index(
            "ix_model_usage_price_rate_lookup",
            "price_version_id",
            "provider",
            "billing_model",
            "capability",
            "variant_key",
        ),
        CheckConstraint("unit_quantity > 0", name="ck_model_usage_price_rate_unit_quantity"),
    )

    id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=lambda: create_id("usage-rate")
    )
    price_version_id: Mapped[str] = mapped_column(
        ForeignKey("model_usage_price_versions.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    billing_model: Mapped[str] = mapped_column(String(160), nullable=False)
    capability: Mapped[ModelUsageCapability] = mapped_column(
        _enum_type(ModelUsageCapability), nullable=False
    )
    variant_key: Mapped[str] = mapped_column(String(255), nullable=False)
    billing_scheme_key: Mapped[str] = mapped_column(String(160), nullable=False)
    meter: Mapped[ModelUsageMeter] = mapped_column(
        _enum_type(ModelUsageMeter), nullable=False
    )
    meter_role: Mapped[ModelUsageMeterRole] = mapped_column(
        _enum_type(ModelUsageMeterRole), nullable=False
    )
    unit_quantity: Mapped[Decimal] = mapped_column(QUANTITY, nullable=False)
    unit_price: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    source_currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    fx_to_cny: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    unit_price_cny: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    reported_model_aliases: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class ModelUsageSubject(Base):
    __tablename__ = "model_usage_subjects"
    __table_args__ = (
        UniqueConstraint("subject_key", name="uq_model_usage_subject_key"),
        UniqueConstraint("family_id", "user_id", name="uq_model_usage_subject_user"),
        UniqueConstraint(
            "family_id", "dimension_key", name="uq_model_usage_subject_dimension"
        ),
        UniqueConstraint(
            "family_id",
            "anonymized_label",
            name="uq_model_usage_subject_anonymized_label",
        ),
        Index("ix_model_usage_subject_family_kind", "family_id", "subject_kind"),
    )

    id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=lambda: create_id("usage-subject")
    )
    subject_key: Mapped[str] = mapped_column(String(64), nullable=False)
    family_id: Mapped[str] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    subject_kind: Mapped[ModelUsageSubjectKind] = mapped_column(
        _enum_type(ModelUsageSubjectKind), nullable=False
    )
    dimension_key: Mapped[str] = mapped_column(String(160), nullable=False)
    anonymized_label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    unlinked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ModelUsageEvent(Base):
    __tablename__ = "model_usage_events"
    __table_args__ = (
        UniqueConstraint("family_id", "attempt_key", name="uq_model_usage_event_attempt"),
        Index("ix_model_usage_event_family_period", "family_id", "period_start"),
        Index("ix_model_usage_event_completed", "completed_at"),
    )

    id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=lambda: create_id("usage-event")
    )
    recovery_source: Mapped[str] = mapped_column(String(32), nullable=False)
    attempt_key: Mapped[str] = mapped_column(String(255), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    client_attempt_id: Mapped[str] = mapped_column(String(160), nullable=False)
    family_id: Mapped[str] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), nullable=False
    )
    subject_id: Mapped[str] = mapped_column(
        ForeignKey("model_usage_subjects.id", ondelete="RESTRICT"), nullable=False
    )
    subject_key: Mapped[str] = mapped_column(String(64), nullable=False)
    capability: Mapped[ModelUsageCapability] = mapped_column(
        _enum_type(ModelUsageCapability), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    requested_model: Mapped[str] = mapped_column(String(160), nullable=False)
    reported_model: Mapped[str | None] = mapped_column(String(160), nullable=True)
    billing_model: Mapped[str] = mapped_column(String(160), nullable=False)
    variant_key: Mapped[str] = mapped_column(String(255), nullable=False)
    billing_scheme_key: Mapped[str] = mapped_column(String(160), nullable=False)
    pricing_status: Mapped[ModelUsagePricingStatus] = mapped_column(
        _enum_type(ModelUsagePricingStatus), nullable=False
    )
    config_revision_id: Mapped[str | None] = mapped_column(
        ForeignKey("family_model_config_revisions.id", ondelete="RESTRICT"), nullable=True
    )
    provider_profile_id: Mapped[str | None] = mapped_column(
        ForeignKey("family_model_provider_profiles.id", ondelete="RESTRICT"), nullable=True
    )
    provider_profile_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("family_model_provider_profile_versions.id", ondelete="RESTRICT"), nullable=True
    )
    search_profile_id: Mapped[str | None] = mapped_column(
        ForeignKey("family_search_profiles.id", ondelete="RESTRICT"), nullable=True
    )
    price_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("model_usage_price_versions.id", ondelete="RESTRICT"), nullable=True
    )
    price_snapshot_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    provider_outcome: Mapped[ModelUsageProviderOutcome] = mapped_column(
        _enum_type(ModelUsageProviderOutcome), nullable=False
    )
    execution_certainty: Mapped[ModelUsageExecutionCertainty] = mapped_column(
        _enum_type(ModelUsageExecutionCertainty), nullable=False
    )
    measurement_status: Mapped[ModelUsageMeasurementStatus] = mapped_column(
        _enum_type(ModelUsageMeasurementStatus), nullable=False
    )
    provider_reported_source_cost: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True
    )
    provider_reported_source_currency: Mapped[str | None] = mapped_column(
        String(8), nullable=True
    )
    cost_cny: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    provider_request_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    dispatched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    estimation_reason: Mapped[str | None] = mapped_column(String(160), nullable=True)
    stable_error_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class ModelUsageEventMeter(Base):
    __tablename__ = "model_usage_event_meters"
    __table_args__ = (
        UniqueConstraint("event_id", "meter_key", name="uq_model_usage_event_meter_key"),
    )

    id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=lambda: create_id("usage-event-meter")
    )
    event_id: Mapped[str] = mapped_column(
        ForeignKey("model_usage_events.id", ondelete="CASCADE"), nullable=False
    )
    meter_key: Mapped[str] = mapped_column(String(160), nullable=False)
    meter: Mapped[ModelUsageMeter] = mapped_column(
        _enum_type(ModelUsageMeter), nullable=False
    )
    meter_role: Mapped[ModelUsageMeterRole] = mapped_column(
        _enum_type(ModelUsageMeterRole), nullable=False
    )
    quantity: Mapped[Decimal] = mapped_column(QUANTITY, nullable=False)
    quantity_source: Mapped[ModelUsageQuantitySource] = mapped_column(
        _enum_type(ModelUsageQuantitySource), nullable=False
    )
    unit_quantity: Mapped[Decimal | None] = mapped_column(QUANTITY, nullable=True)
    source_unit_price: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    source_currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    fx_to_cny: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    unit_price_cny: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    cost_cny: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
