"""Widen memberships.status column to VARCHAR(32) for disabled/removed lifecycle states (PR-M2-05B).

Revision ID: r0f1a2b3c4d5
Revises: q9e0f1a2b3c4
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "r0f1a2b3c4d5"
down_revision = "q9e0f1a2b3c4"
branch_labels = None
depends_on = None

MEMBERSHIP_STATUS_OLD_LENGTH = 7
MEMBERSHIP_STATUS_NEW_LENGTH = 32
LEGACY_STATUS_CHECK_NAME = "ck_r0f1a2b3c4d5_legacy_status"


def _table_exists(bind: sa.Connection, table_name: str) -> bool:
    return table_name in set(sa.inspect(bind).get_table_names())


def _column_length(bind: sa.Connection, table_name: str, column_name: str) -> int | None:
    if not _table_exists(bind, table_name):
        return None
    for col in sa.inspect(bind).get_columns(table_name):
        if col["name"] == column_name:
            return getattr(col.get("type"), "length", None)
    return None


def _mysql_check_exists(bind: sa.Connection, table_name: str, constraint_name: str) -> bool:
    count = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS "
            "WHERE TABLE_SCHEMA = DATABASE() "
            "AND TABLE_NAME = :table_name "
            "AND CONSTRAINT_NAME = :constraint_name"
        ),
        {"table_name": table_name, "constraint_name": constraint_name},
    ).scalar_one()
    return int(count or 0) > 0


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
    elif bind.dialect.name == "mysql":
        has_legacy_check = _mysql_check_exists(bind, "memberships", LEGACY_STATUS_CHECK_NAME)
        clauses: list[str] = []
        if has_legacy_check:
            clauses.append(f"DROP CHECK {LEGACY_STATUS_CHECK_NAME}")
        if current_length is None or current_length < MEMBERSHIP_STATUS_NEW_LENGTH:
            clauses.append(f"MODIFY COLUMN status VARCHAR({MEMBERSHIP_STATUS_NEW_LENGTH}) NOT NULL")
        if clauses:
            op.execute(sa.text(f"ALTER TABLE memberships {', '.join(clauses)}"))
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
            "Cannot downgrade r0f1a2b3c4d5: memberships contains disabled/removed or >7-char status values."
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
        # Atomically enforce the legacy enum whitelist while narrowing back to VARCHAR(7),
        # and KEEP the check constraint in place so rolling new-version writers cannot insert
        # 7-char 'REMOVED' after downgrade; upgrade() removes it idempotently on re-upgrade.
        has_legacy_check = _mysql_check_exists(bind, "memberships", LEGACY_STATUS_CHECK_NAME)
        clauses: list[str] = []
        if not has_legacy_check:
            clauses.append(
                f"ADD CONSTRAINT {LEGACY_STATUS_CHECK_NAME} "
                "CHECK (UPPER(status) IN ('ACTIVE', 'INVITED'))"
            )
        if current_length is None or current_length > MEMBERSHIP_STATUS_OLD_LENGTH:
            clauses.append(f"MODIFY COLUMN status VARCHAR({MEMBERSHIP_STATUS_OLD_LENGTH}) NOT NULL")
        if clauses:
            op.execute(sa.text(f"ALTER TABLE memberships {', '.join(clauses)}"))
    elif current_length is None or current_length > MEMBERSHIP_STATUS_OLD_LENGTH:
        op.alter_column(
            "memberships",
            "status",
            existing_type=sa.String(length=current_length or MEMBERSHIP_STATUS_NEW_LENGTH),
            type_=sa.String(length=MEMBERSHIP_STATUS_OLD_LENGTH),
            existing_nullable=False,
            nullable=False,
        )
