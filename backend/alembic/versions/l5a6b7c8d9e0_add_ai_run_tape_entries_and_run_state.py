"""Add ai_run_tape_entries table and AIAgentRun execution_state/next_tape_seq (PR-H1-05).

Revision ID: l5a6b7c8d9e0
Revises: k4f5a6b7c8d9
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql


revision = "l5a6b7c8d9e0"
down_revision = "k4f5a6b7c8d9"
branch_labels = None
depends_on = None


def _datetime6() -> sa.types.TypeEngine:
    return sa.DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=6), "mysql")


def _tool_call_id_type() -> sa.types.TypeEngine:
    # Opaque provider tool_call_id values can differ only by letter case
    # (e.g. `call_A` vs `call_a`); use binary collation on MySQL so
    # `UNIQUE(run_id, tool_call_id)` is case-sensitive under utf8mb4_unicode_ci.
    return sa.String(128).with_variant(mysql.VARCHAR(128, collation="utf8mb4_bin"), "mysql")


def _table_exists(bind: sa.Connection, table_name: str) -> bool:
    return table_name in set(sa.inspect(bind).get_table_names())


def _table_columns_by_name(bind: sa.Connection, table_name: str) -> dict[str, dict]:
    if not _table_exists(bind, table_name):
        return {}
    return {column["name"]: column for column in sa.inspect(bind).get_columns(table_name)}


def _table_indexes(bind: sa.Connection, table_name: str) -> set[str]:
    if not _table_exists(bind, table_name):
        return set()
    return {index["name"] for index in sa.inspect(bind).get_indexes(table_name) if index.get("name")}


def upgrade() -> None:
    bind = op.get_bind()
    is_mysql = bind.dialect.name in {"mysql", "mariadb"}

    run_cols = _table_columns_by_name(bind, "ai_agent_runs")
    if "execution_state" not in run_cols:
        op.add_column(
            "ai_agent_runs",
            sa.Column("execution_state", sa.JSON(), nullable=True),
        )
        run_cols = _table_columns_by_name(bind, "ai_agent_runs")

    # Always resume backfill & NOT NULL tightening if a prior migration run was
    # interrupted after adding the nullable column.
    if run_cols.get("execution_state", {}).get("nullable", True):
        if is_mysql:
            op.execute(
                "UPDATE ai_agent_runs SET execution_state = JSON_OBJECT() WHERE execution_state IS NULL"
            )
            op.alter_column(
                "ai_agent_runs",
                "execution_state",
                existing_type=sa.JSON(),
                nullable=False,
                server_default=sa.text("(JSON_OBJECT())"),
            )
        else:
            op.execute(
                "UPDATE ai_agent_runs SET execution_state = '{}' WHERE execution_state IS NULL"
            )
            with op.batch_alter_table("ai_agent_runs") as batch_op:
                batch_op.alter_column(
                    "execution_state",
                    existing_type=sa.JSON(),
                    nullable=False,
                    server_default=sa.text("'{}'"),
                )

    if "next_tape_seq" not in run_cols:
        op.add_column(
            "ai_agent_runs",
            sa.Column("next_tape_seq", sa.BigInteger(), nullable=False, server_default="0"),
        )

    if not _table_exists(bind, "ai_run_tape_entries"):
        op.create_table(
            "ai_run_tape_entries",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column(
                "family_id",
                sa.String(64),
                sa.ForeignKey("families.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "run_id",
                sa.String(64),
                sa.ForeignKey("ai_agent_runs.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "conversation_id",
                sa.String(64),
                sa.ForeignKey("ai_conversations.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column("seq", sa.BigInteger(), nullable=False),
            sa.Column("step_index", sa.Integer(), nullable=False),
            sa.Column("entry_type", sa.String(40), nullable=False),
            sa.Column("role", sa.String(24), nullable=False),
            sa.Column("tool_call_id", _tool_call_id_type(), nullable=True),
            sa.Column("tool_name", sa.String(120), nullable=True),
            sa.Column("content_json", sa.JSON(), nullable=False),
            sa.Column("summary_text", sa.String(500), nullable=True),
            sa.Column("token_estimate", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("is_offloadable", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_at", _datetime6(), nullable=False),
            sa.UniqueConstraint("run_id", "seq", name="uq_ai_run_tape_entries_run_seq"),
            sa.UniqueConstraint(
                "run_id",
                "tool_call_id",
                name="uq_ai_run_tape_entries_run_tool_call_id",
            ),
            sa.Index("ix_ai_run_tape_entries_family_run_step", "family_id", "run_id", "step_index"),
            sa.Index("ix_ai_run_tape_entries_conversation_created", "conversation_id", "created_at"),
        )
    else:
        tape_indexes = _table_indexes(bind, "ai_run_tape_entries")
        if "ix_ai_run_tape_entries_family_run_step" not in tape_indexes:
            op.create_index(
                "ix_ai_run_tape_entries_family_run_step",
                "ai_run_tape_entries",
                ["family_id", "run_id", "step_index"],
            )
        if "ix_ai_run_tape_entries_conversation_created" not in tape_indexes:
            op.create_index(
                "ix_ai_run_tape_entries_conversation_created",
                "ai_run_tape_entries",
                ["conversation_id", "created_at"],
            )


def downgrade() -> None:
    bind = op.get_bind()
    if _table_exists(bind, "ai_run_tape_entries"):
        # Drop table directly so MySQL 8.0 InnoDB never raises ERROR 1553 when
        # a composite index backs a foreign key constraint.
        op.drop_table("ai_run_tape_entries")

    run_cols = _table_columns_by_name(bind, "ai_agent_runs")
    is_mysql = bind.dialect.name in {"mysql", "mariadb"}
    if is_mysql:
        if "next_tape_seq" in run_cols:
            op.drop_column("ai_agent_runs", "next_tape_seq")
        if "execution_state" in run_cols:
            op.drop_column("ai_agent_runs", "execution_state")
    else:
        with op.batch_alter_table("ai_agent_runs") as batch_op:
            if "next_tape_seq" in run_cols:
                batch_op.drop_column("next_tape_seq")
            if "execution_state" in run_cols:
                batch_op.drop_column("execution_state")
