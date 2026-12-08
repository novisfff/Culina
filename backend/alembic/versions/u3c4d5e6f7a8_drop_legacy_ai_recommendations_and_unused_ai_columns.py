"""drop legacy ai_recommendations table and unused AI columns

Revision ID: u3c4d5e6f7a8
Revises: t2b3c4d5e6f7
Create Date: 2026-12-08 13:20:00.000000
"""

from __future__ import annotations

import re

from alembic import op
import sqlalchemy as sa


revision = "u3c4d5e6f7a8"
down_revision = "t2b3c4d5e6f7"
branch_labels = None
depends_on = None

LEGACY_AIMODE_VALUES = ("FOOD_QA", "INVENTORY_QA", "RECOMMENDATION", "RECIPE_DRAFT")
_MODE_COLUMN_RE = re.compile(r"\bmode\b", re.IGNORECASE)


def _table_exists(bind: sa.Connection, table_name: str) -> bool:
    return table_name in set(sa.inspect(bind).get_table_names())


def _table_columns(bind: sa.Connection, table_name: str) -> set[str]:
    if not _table_exists(bind, table_name):
        return set()
    return {col["name"] for col in sa.inspect(bind).get_columns(table_name)}


def _table_indexes(bind: sa.Connection, table_name: str) -> set[str]:
    if not _table_exists(bind, table_name):
        return set()
    return {
        str(idx["name"])
        for idx in sa.inspect(bind).get_indexes(table_name)
        if idx.get("name")
    }


def _mode_check_constraint_names(bind: sa.Connection) -> list[str]:
    if not _table_exists(bind, "ai_conversations"):
        return []
    names: list[str] = []
    for ck in sa.inspect(bind).get_check_constraints("ai_conversations"):
        name = ck.get("name")
        sqltext = str(ck.get("sqltext") or "")
        if not name:
            continue
        if str(name) == "aimode" or _MODE_COLUMN_RE.search(sqltext):
            names.append(str(name))
    return names


def _sqlite_end_tx(bind: sa.Connection, *, caller_opened_tx: bool, commit: bool) -> None:
    if not caller_opened_tx:
        if bind.in_transaction():
            if commit:
                bind.commit()
            else:
                bind.rollback()
        return
    try:
        dbapi_conn = bind.connection.dbapi_connection
    except Exception:  # noqa: BLE001
        dbapi_conn = None
    if dbapi_conn is not None and getattr(dbapi_conn, "in_transaction", False):
        if commit:
            dbapi_conn.commit()
        else:
            dbapi_conn.rollback()


def _drop_ai_conversations_mode(bind: sa.Connection) -> None:
    if "mode" not in _table_columns(bind, "ai_conversations"):
        return

    check_names = _mode_check_constraint_names(bind)

    if bind.dialect.name == "sqlite":
        caller_opened_tx = bind.in_transaction()
        fk_was_on = int(bind.exec_driver_sql("PRAGMA foreign_keys").scalar() or 0)
        if fk_was_on == 1:
            _sqlite_end_tx(bind, caller_opened_tx=caller_opened_tx, commit=True)
            bind.exec_driver_sql("PRAGMA foreign_keys = OFF")
            fk_now = int(bind.exec_driver_sql("PRAGMA foreign_keys").scalar() or 0)
            if fk_now != 0:
                raise RuntimeError(
                    "Aborting SQLite upgrade u3c4d5e6f7a8: PRAGMA foreign_keys remained ON "
                    "before rebuilding ai_conversations to drop mode."
                )

        rebuilt = False
        try:
            with op.batch_alter_table("ai_conversations", recreate="always") as batch_op:
                for ck_name in check_names:
                    batch_op.drop_constraint(ck_name, type_="check")
                batch_op.drop_column("mode")
            rebuilt = True
        finally:
            if fk_was_on == 1:
                _sqlite_end_tx(bind, caller_opened_tx=caller_opened_tx, commit=rebuilt)
                bind.exec_driver_sql("PRAGMA foreign_keys = ON")
                fk_restored = int(bind.exec_driver_sql("PRAGMA foreign_keys").scalar() or 0)
                if fk_restored != 1 and rebuilt:
                    raise RuntimeError(
                        "SQLite upgrade u3c4d5e6f7a8 failed to restore PRAGMA foreign_keys = ON "
                        "after ai_conversations rebuild."
                    )

        fk_violations = bind.exec_driver_sql("PRAGMA foreign_key_check").all()
        if fk_violations:
            raise RuntimeError(
                f"SQLite foreign_key_check failed after ai_conversations rebuild: {fk_violations[:5]}"
            )
        return

    if bind.dialect.name == "mysql":
        for ck_name in check_names:
            escaped = ck_name.replace("`", "``")
            op.execute(sa.text(f"ALTER TABLE ai_conversations DROP CHECK `{escaped}`"))
        op.drop_column("ai_conversations", "mode")
        return

    for ck_name in check_names:
        op.drop_constraint(ck_name, "ai_conversations", type_="check")
    op.drop_column("ai_conversations", "mode")


def upgrade() -> None:
    bind = op.get_bind()

    # 1. Drop legacy ai_recommendations table directly (do not pre-drop its FK index on MySQL).
    if _table_exists(bind, "ai_recommendations"):
        op.drop_table("ai_recommendations")

    # 2. Drop unused ai_run_events timeline correlation indexes and columns.
    if _table_exists(bind, "ai_run_events"):
        indexes = _table_indexes(bind, "ai_run_events")
        for idx_name in ("ix_ai_run_events_timeline_event_id", "ix_ai_run_events_timeline_sequence"):
            if idx_name in indexes:
                op.drop_index(idx_name, table_name="ai_run_events")
        columns = _table_columns(bind, "ai_run_events")
        for col_name in ("timeline_event_id", "timeline_sequence"):
            if col_name in columns:
                op.drop_column("ai_run_events", col_name)

    # 3. Drop unused ai_task_drafts columns.
    if _table_exists(bind, "ai_task_drafts"):
        columns = _table_columns(bind, "ai_task_drafts")
        for col_name in ("policy_evaluated_at", "expires_at"):
            if col_name in columns:
                op.drop_column("ai_task_drafts", col_name)

    # 4. Drop unused ai_approval_requests.expires_at column.
    if _table_exists(bind, "ai_approval_requests"):
        columns = _table_columns(bind, "ai_approval_requests")
        if "expires_at" in columns:
            op.drop_column("ai_approval_requests", "expires_at")

    # 5. Drop ai_conversations.mode (clearing MySQL 8 CHECK constraint / SQLite table rebuild safely).
    _drop_ai_conversations_mode(bind)


def downgrade() -> None:
    bind = op.get_bind()

    # 1. Restore ai_conversations.mode with temporary server default, then strip default on non-SQLite.
    if _table_exists(bind, "ai_conversations") and "mode" not in _table_columns(bind, "ai_conversations"):
        mode_type = sa.Enum(*LEGACY_AIMODE_VALUES, name="aimode", native_enum=False)
        op.add_column(
            "ai_conversations",
            sa.Column("mode", mode_type, nullable=False, server_default="RECOMMENDATION"),
        )
        if bind.dialect.name != "sqlite":
            op.alter_column(
                "ai_conversations",
                "mode",
                existing_type=mode_type,
                existing_nullable=False,
                server_default=None,
            )
            if bind.dialect.name == "mysql" and not _mode_check_constraint_names(bind):
                op.create_check_constraint(
                    "aimode",
                    "ai_conversations",
                    "mode IN ('FOOD_QA', 'INVENTORY_QA', 'RECOMMENDATION', 'RECIPE_DRAFT')",
                )

    # 2. Restore ai_approval_requests.expires_at.
    if _table_exists(bind, "ai_approval_requests") and "expires_at" not in _table_columns(bind, "ai_approval_requests"):
        op.add_column(
            "ai_approval_requests",
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        )

    # 3. Restore ai_task_drafts.policy_evaluated_at and expires_at.
    if _table_exists(bind, "ai_task_drafts"):
        columns = _table_columns(bind, "ai_task_drafts")
        if "policy_evaluated_at" not in columns:
            op.add_column(
                "ai_task_drafts",
                sa.Column("policy_evaluated_at", sa.DateTime(timezone=True), nullable=True),
            )
        if "expires_at" not in columns:
            op.add_column(
                "ai_task_drafts",
                sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
            )

    # 4. Restore ai_run_events.timeline_event_id and timeline_sequence + indexes.
    if _table_exists(bind, "ai_run_events"):
        columns = _table_columns(bind, "ai_run_events")
        if "timeline_event_id" not in columns:
            op.add_column(
                "ai_run_events",
                sa.Column("timeline_event_id", sa.String(length=64), nullable=True),
            )
        if "timeline_sequence" not in columns:
            op.add_column(
                "ai_run_events",
                sa.Column("timeline_sequence", sa.BigInteger(), nullable=True),
            )
        indexes = _table_indexes(bind, "ai_run_events")
        if "ix_ai_run_events_timeline_event_id" not in indexes:
            op.create_index(
                "ix_ai_run_events_timeline_event_id",
                "ai_run_events",
                ["timeline_event_id"],
                unique=False,
            )
        if "ix_ai_run_events_timeline_sequence" not in indexes:
            op.create_index(
                "ix_ai_run_events_timeline_sequence",
                "ai_run_events",
                ["timeline_sequence"],
                unique=False,
            )

    # 5. Restore legacy ai_recommendations table + family_id index.
    if not _table_exists(bind, "ai_recommendations"):
        op.create_table(
            "ai_recommendations",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("family_id", sa.String(length=64), nullable=False),
            sa.Column("title", sa.String(length=120), nullable=False),
            sa.Column("detail", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["family_id"], ["families.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_ai_recommendations_family_id",
            "ai_recommendations",
            ["family_id"],
            unique=False,
        )
