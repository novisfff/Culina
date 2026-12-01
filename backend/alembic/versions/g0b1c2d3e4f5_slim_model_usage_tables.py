"""Slim model_usage subsystem to 5 tables for simple/off accounting modes.

Revision ID: g0b1c2d3e4f5
Revises: f9a0b1c2d3e4
Create Date: 2026-12-01 17:00:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "g0b1c2d3e4f5"
down_revision = "f9a0b1c2d3e4"
branch_labels = None
depends_on = None


_DROPPED_EVENT_COLUMNS = (
    "reservation_id",
    "policy_version_id",
    "dispatch_policy_version_id",
    "fail_open_proof_id",
)

# Child-first FK order so MySQL InnoDB drops every table cleanly without disabling FK checks.
_DROPPED_TABLES = (
    "model_usage_adjustments",
    "model_usage_adjustment_groups",
    "model_usage_measurement_incident_attempts",
    "model_usage_measurement_incidents",
    "model_usage_reservation_meters",
    "model_usage_alert_receipts",
    "model_usage_alerts",
    "model_usage_capability_limits",
    "model_usage_family_policies",
    "model_usage_reservations",
    "model_usage_policy_versions",
    "model_usage_monthly_rollups",
    "model_usage_period_counters",
    "model_usage_realtime_watermarks",
)


def _drop_obsolete_event_columns(bind: sa.Connection) -> None:
    inspector = sa.inspect(bind)
    if "model_usage_events" not in set(inspector.get_table_names()):
        return
    existing_columns = {col["name"] for col in inspector.get_columns("model_usage_events")}
    target_columns = [col for col in _DROPPED_EVENT_COLUMNS if col in existing_columns]
    if not target_columns:
        return
    target_set = set(target_columns)

    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("model_usage_events") as batch_op:
            for col in target_columns:
                batch_op.drop_column(col)
        return

    # MySQL / InnoDB: drop all foreign keys, unique constraints, and indexes
    # referencing the removed columns before dropping the columns themselves.
    for fk in inspector.get_foreign_keys("model_usage_events"):
        fk_name = fk.get("name")
        constrained = set(fk.get("constrained_columns") or ())
        if fk_name and (constrained & target_set):
            op.drop_constraint(fk_name, "model_usage_events", type_="foreignkey")

    dropped_indexes: set[str] = set()
    for uc in inspector.get_unique_constraints("model_usage_events"):
        uc_name = uc.get("name")
        cols = set(uc.get("column_names") or ())
        if uc_name and (cols & target_set):
            op.drop_constraint(uc_name, "model_usage_events", type_="unique")
            dropped_indexes.add(uc_name)

    for idx in inspector.get_indexes("model_usage_events"):
        idx_name = idx.get("name")
        cols = set(idx.get("column_names") or ())
        if idx_name and idx_name not in dropped_indexes and (cols & target_set):
            op.drop_index(idx_name, table_name="model_usage_events")

    for col in target_columns:
        op.drop_column("model_usage_events", col)


def _unblock_legacy_budget_blocked_search_jobs(bind: sa.Connection) -> None:
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    if "search_index_jobs" in existing_tables:
        job_columns = {col["name"] for col in inspector.get_columns("search_index_jobs")}
        assignments = [
            "status = 'queued'",
            "vector_status = 'pending'",
            "error = NULL",
            "error_code = NULL",
            "locked_at = NULL",
            "started_at = NULL",
            "completed_at = NULL",
        ]
        if "budget_blocked_period_start" in job_columns:
            assignments.append("budget_blocked_period_start = NULL")
        if "budget_blocked_policy_version_id" in job_columns:
            assignments.append("budget_blocked_policy_version_id = NULL")
        bind.execute(
            sa.text(
                f"UPDATE search_index_jobs SET {', '.join(assignments)} "
                "WHERE status = 'budget_blocked'"
            )
        )
    if "family_search_profile_documents" in existing_tables:
        bind.execute(
            sa.text(
                "UPDATE family_search_profile_documents "
                "SET status = 'pending', error_code = NULL "
                "WHERE status = 'budget_blocked'"
            )
        )


def upgrade() -> None:
    bind = op.get_bind()
    _unblock_legacy_budget_blocked_search_jobs(bind)
    _drop_obsolete_event_columns(bind)

    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    for table_name in _DROPPED_TABLES:
        if table_name in existing_tables:
            op.drop_table(table_name)


def downgrade() -> None:
    raise NotImplementedError(
        "Downgrading past g0b1c2d3e4f5 is unsupported; restore from pre-migration backup."
    )
