"""Add ai_run_tape_entries table and AIAgentRun execution_state/next_tape_seq (PR-H1-05).

Revision ID: k4f5a6b7c8d9
Revises: j3e4f5a6b7c8
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql


revision = "k4f5a6b7c8d9"
down_revision = "j3e4f5a6b7c8"
branch_labels = None
depends_on = None


def _datetime6() -> sa.types.TypeEngine:
    return sa.DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=6), "mysql")


def _table_exists(bind: sa.Connection, table_name: str) -> bool:
    return table_name in set(sa.inspect(bind).get_table_names())


def _table_columns(bind: sa.Connection, table_name: str) -> set[str]:
    if not _table_exists(bind, table_name):
        return set()
    return {column["name"] for column in sa.inspect(bind).get_columns(table_name)}


def _table_indexes(bind: sa.Connection, table_name: str) -> set[str]:
    if not _table_exists(bind, table_name):
        return set()
    return {index["name"] for index in sa.inspect(bind).get_indexes(table_name) if index.get("name")}


def upgrade() -> None:
    bind = op.get_bind()
    is_mysql = bind.dialect.name in {"mysql", "mariadb"}

    run_columns = _table_columns(bind, "ai_agent_runs")
    if "execution_state" not in run_columns:
        op.add_column(
            "ai_agent_runs",
            sa.Column("execution_state", sa.JSON(), nullable=True),
        )
        if is_mysql:
            op.execute(
                "UPDATE ai_agent_runs SET execution_state = JSON_OBJECT() WHERE execution_state IS NULL"
            )
            op.alter_column(
                "ai_agent_runs",
                "execution_state",
                existing_type=sa.JSON(),
                nullable=False,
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
                )

    if "next_tape_seq" not in run_columns:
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
            sa.Column("tool_call_id", sa.String(128), nullable=True),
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
        )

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
        tape_indexes = _table_indexes(bind, "ai_run_tape_entries")
        if "ix_ai_run_tape_entries_conversation_created" in tape_indexes:
            op.drop_index("ix_ai_run_tape_entries_conversation_created", table_name="ai_run_tape_entries")
        if "ix_ai_run_tape_entries_family_run_step" in tape_indexes:
            op.drop_index("ix_ai_run_tape_entries_family_run_step", table_name="ai_run_tape_entries")
        op.drop_table("ai_run_tape_entries")

    run_columns = _table_columns(bind, "ai_agent_runs")
    is_mysql = bind.dialect.name in {"mysql", "mariadb"}
    if is_mysql:
        if "next_tape_seq" in run_columns:
            op.drop_column("ai_agent_runs", "next_tape_seq")
        if "execution_state" in run_columns:
            op.drop_column("ai_agent_runs", "execution_state")
    else:
        with op.batch_alter_table("ai_agent_runs") as batch_op:
            if "next_tape_seq" in run_columns:
                batch_op.drop_column("next_tape_seq")
            if "execution_state" in run_columns:
                batch_op.drop_column("execution_state")
