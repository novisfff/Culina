from __future__ import annotations

from sqlalchemy import Numeric, Table, UniqueConstraint

from app.db.base import Base


EXPECTED_TABLES = {
    "model_usage_price_versions",
    "model_usage_price_rates",
    "model_usage_subjects",
    "model_usage_events",
    "model_usage_event_meters",
}

DROPPED_TABLES = {
    "model_usage_family_policies",
    "model_usage_policy_versions",
    "model_usage_capability_limits",
    "model_usage_period_counters",
    "model_usage_reservations",
    "model_usage_reservation_meters",
    "model_usage_adjustment_groups",
    "model_usage_adjustments",
    "model_usage_monthly_rollups",
    "model_usage_alerts",
    "model_usage_alert_receipts",
    "model_usage_measurement_incidents",
    "model_usage_measurement_incident_attempts",
    "model_usage_realtime_watermarks",
}


def unique_columns(table: Table, name: str) -> set[str]:
    constraint = next(
        item
        for item in table.constraints
        if isinstance(item, UniqueConstraint) and item.name == name
    )
    return {column.name for column in constraint.columns}


def assert_numeric(column_name: str, table_name: str, precision: int, scale: int) -> None:
    column_type = Base.metadata.tables[table_name].c[column_name].type
    assert isinstance(column_type, Numeric)
    assert column_type.precision == precision
    assert column_type.scale == scale


def test_model_usage_metadata_has_only_slim_tables() -> None:
    tables = set(Base.metadata.tables)
    assert EXPECTED_TABLES <= tables
    assert DROPPED_TABLES.isdisjoint(tables)


def test_event_claims_use_non_nullable_unique_dimensions() -> None:
    events = Base.metadata.tables["model_usage_events"]

    assert unique_columns(events, "uq_model_usage_event_attempt") == {
        "family_id",
        "attempt_key",
    }
    assert not events.c["family_id"].nullable
    assert not events.c["attempt_key"].nullable
    for dropped_col in (
        "reservation_id",
        "policy_version_id",
        "dispatch_policy_version_id",
        "fail_open_proof_id",
    ):
        assert dropped_col not in events.c


def test_subject_identity_constraints_are_explicit() -> None:
    subjects = Base.metadata.tables["model_usage_subjects"]

    assert unique_columns(subjects, "uq_model_usage_subject_user") == {
        "family_id",
        "user_id",
    }
    assert unique_columns(subjects, "uq_model_usage_subject_dimension") == {
        "family_id",
        "dimension_key",
    }
    assert unique_columns(subjects, "uq_model_usage_subject_anonymized_label") == {
        "family_id",
        "anonymized_label",
    }

    user_fk = next(
        fk for fk in subjects.c.user_id.foreign_keys if fk.target_fullname == "users.id"
    )
    assert user_fk.ondelete == "SET NULL"


def test_model_usage_decimal_columns_use_ledger_precision() -> None:
    for table_name, column_name in (
        ("model_usage_price_rates", "unit_price"),
        ("model_usage_price_rates", "fx_to_cny"),
        ("model_usage_price_rates", "unit_price_cny"),
        ("model_usage_events", "cost_cny"),
        ("model_usage_event_meters", "cost_cny"),
    ):
        assert_numeric(column_name, table_name, 30, 12)

    for table_name, column_name in (
        ("model_usage_price_rates", "unit_quantity"),
        ("model_usage_event_meters", "quantity"),
    ):
        assert_numeric(column_name, table_name, 30, 6)
