"""Widen memberships.status column to VARCHAR(32) for disabled/removed lifecycle states (PR-M2-05B).

Revision ID: q9e0f1a2b3c4
Revises: o8d9e0f1a2b3
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "q9e0f1a2b3c4"
down_revision = "o8d9e0f1a2b3"
branch_labels = None
depends_on = None

MEMBERSHIP_STATUS_OLD_LENGTH = 7
MEMBERSHIP_STATUS_NEW_LENGTH = 32


def _table_exists(bind: sa.Connection, table_name: str) -> bool:
    return table_name in set(sa.inspect(bind).get_table_names())


def _column_length(bind: sa.Connection, table_name: str, column_name: str) -> int | None:
    if not _table_exists(bind, table_name):
        return None
    for col in sa.inspect(bind).get_columns(table_name):
        if col["name"] == column_name:
            return getattr(col.get("type"), "length", None)
    return None


def upgrade() -> None:
    bind = op.get_bind()
    if not _table_exists(bind, "memberships"):
        return
    current_length = _column_length(bind, "memberships", "status")
    if bind.dialect.name == "sqlite":
        if current_length is None or current_length < MEMBERSHIP_STATUS_NEW_LENGTH:
            with op.batch_alter_table("memberships") as batch_op:
                batch_op.alter_column(
                    "status",
                    existing_type=sa.String(length=current_length or MEMBERSHIP_STATUS_OLD_LENGTH),
                    type_=sa.String(length=MEMBERSHIP_STATUS_NEW_LENGTH),
                    existing_nullable=False,
                    nullable=False,
                )
    elif current_length is None or current_length < MEMBERSHIP_STATUS_NEW_LENGTH:
        op.alter_column(
            "memberships",
            "status",
            existing_type=sa.String(length=current_length or MEMBERSHIP_STATUS_OLD_LENGTH),
            type_=sa.String(length=MEMBERSHIP_STATUS_NEW_LENGTH),
            existing_nullable=False,
            nullable=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    if not _table_exists(bind, "memberships"):
        return
    unsafe_count = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM memberships "
            "WHERE LOWER(status) IN ('disabled', 'removed') "
            "OR LENGTH(status) > :max_len"
        ),
        {"max_len": MEMBERSHIP_STATUS_OLD_LENGTH},
    ).scalar_one()
    if int(unsafe_count or 0) > 0:
        raise RuntimeError(
            "Cannot downgrade q9e0f1a2b3c4: memberships contains disabled/removed or >7-char status values."
        )
    current_length = _column_length(bind, "memberships", "status")
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("memberships") as batch_op:
            batch_op.alter_column(
                "status",
                existing_type=sa.String(length=current_length or MEMBERSHIP_STATUS_NEW_LENGTH),
                type_=sa.String(length=MEMBERSHIP_STATUS_OLD_LENGTH),
                existing_nullable=False,
                nullable=False,
            )
    elif bind.dialect.name == "mysql":
        # Atomically validate legacy enum whitelist under MySQL's table metadata lock
        # while narrowing back to VARCHAR(7), eliminating any TOCTOU window for 7-char 'REMOVED'.
        op.execute(
            sa.text(
                f"ALTER TABLE memberships "
                f"ADD CONSTRAINT ck_q9e0f1a2b3c4_legacy_status CHECK (UPPER(status) IN ('ACTIVE', 'INVITED')), "
                f"MODIFY COLUMN status VARCHAR({MEMBERSHIP_STATUS_OLD_LENGTH}) NOT NULL"
            )
        )
        op.execute(sa.text("ALTER TABLE memberships DROP CHECK ck_q9e0f1a2b3c4_legacy_status"))
    elif current_length is None or current_length > MEMBERSHIP_STATUS_OLD_LENGTH:
        op.alter_column(
            "memberships",
            "status",
            existing_type=sa.String(length=current_length or MEMBERSHIP_STATUS_NEW_LENGTH),
            type_=sa.String(length=MEMBERSHIP_STATUS_OLD_LENGTH),
            existing_nullable=False,
            nullable=False,
        )
