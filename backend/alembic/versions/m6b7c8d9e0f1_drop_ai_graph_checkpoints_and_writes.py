"""drop ai graph checkpoints and writes tables after LangGraph removal

Revision ID: m6b7c8d9e0f1
Revises: l5a6b7c8d9e0
Create Date: 2026-12-03 09:40:00.000000
"""

from __future__ import annotations

from datetime import datetime, timezone
import json

from alembic import op
import sqlalchemy as sa


revision = "m6b7c8d9e0f1"
down_revision = "l5a6b7c8d9e0"
branch_labels = None
depends_on = None


def _has_native_workflow_state(raw_state: object) -> bool:
    if isinstance(raw_state, dict):
        return isinstance(raw_state.get("workflowState"), dict)
    if isinstance(raw_state, (str, bytes, bytearray)):
        try:
            parsed = json.loads(raw_state)
        except Exception:
            return False
        return isinstance(parsed, dict) and isinstance(parsed.get("workflowState"), dict)
    return False


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "ai_agent_runs" in tables:
        run_cols = {column["name"] for column in inspector.get_columns("ai_agent_runs")}
        if "execution_state" in run_cols and "status" in run_cols:
            rows = bind.execute(
                sa.text(
                    "SELECT id, execution_state FROM ai_agent_runs "
                    "WHERE status IN ('waiting_approval', 'waiting_input')"
                )
            ).fetchall()
            legacy_ids = [
                str(row[0])
                for row in rows
                if not _has_native_workflow_state(row[1])
            ]
            if legacy_ids:
                now = datetime.now(timezone.utc)
                runs_table = sa.table(
                    "ai_agent_runs",
                    sa.column("id", sa.String),
                    sa.column("status", sa.String),
                    sa.column("error", sa.Text),
                    sa.column("updated_at", sa.DateTime(timezone=True)),
                )
                values: dict[str, object] = {
                    "status": "failed",
                    "error": "引擎已升级，请重新发起",
                }
                if "updated_at" in run_cols:
                    values["updated_at"] = now
                bind.execute(
                    sa.update(runs_table)
                    .where(runs_table.c.id.in_(legacy_ids))
                    .values(**values)
                )

    if "ai_graph_writes" in tables:
        op.drop_table("ai_graph_writes")
    if "ai_graph_checkpoints" in tables:
        op.drop_table("ai_graph_checkpoints")


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "ai_graph_checkpoints" not in tables:
        op.create_table(
            "ai_graph_checkpoints",
            sa.Column("id", sa.String(length=191), nullable=False),
            sa.Column("thread_id", sa.String(length=191), nullable=False),
            sa.Column("checkpoint_ns", sa.String(length=191), nullable=False, server_default=""),
            sa.Column("checkpoint_id", sa.String(length=191), nullable=False),
            sa.Column("parent_checkpoint_id", sa.String(length=191), nullable=True),
            sa.Column("checkpoint_type", sa.String(length=64), nullable=False),
            sa.Column("checkpoint_blob", sa.LargeBinary(length=(2**32) - 1), nullable=False),
            sa.Column("metadata_type", sa.String(length=64), nullable=False),
            sa.Column("metadata_blob", sa.LargeBinary(length=(2**32) - 1), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("thread_id", "checkpoint_ns", "checkpoint_id", name="uq_ai_graph_checkpoint"),
        )
        op.create_index(op.f("ix_ai_graph_checkpoints_thread_id"), "ai_graph_checkpoints", ["thread_id"], unique=False)
        op.create_index(op.f("ix_ai_graph_checkpoints_checkpoint_ns"), "ai_graph_checkpoints", ["checkpoint_ns"], unique=False)
        op.create_index(op.f("ix_ai_graph_checkpoints_checkpoint_id"), "ai_graph_checkpoints", ["checkpoint_id"], unique=False)

    if "ai_graph_writes" not in tables:
        op.create_table(
            "ai_graph_writes",
            sa.Column("id", sa.String(length=191), nullable=False),
            sa.Column("thread_id", sa.String(length=191), nullable=False),
            sa.Column("checkpoint_ns", sa.String(length=191), nullable=False, server_default=""),
            sa.Column("checkpoint_id", sa.String(length=191), nullable=False),
            sa.Column("task_id", sa.String(length=191), nullable=False),
            sa.Column("task_path", sa.String(length=255), nullable=False, server_default=""),
            sa.Column("write_idx", sa.Integer(), nullable=False),
            sa.Column("channel", sa.String(length=191), nullable=False),
            sa.Column("value_type", sa.String(length=64), nullable=False),
            sa.Column("value_blob", sa.LargeBinary(length=(2**32) - 1), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "thread_id",
                "checkpoint_ns",
                "checkpoint_id",
                "task_id",
                "write_idx",
                name="uq_ai_graph_write",
            ),
        )
        op.create_index(op.f("ix_ai_graph_writes_thread_id"), "ai_graph_writes", ["thread_id"], unique=False)
        op.create_index(op.f("ix_ai_graph_writes_checkpoint_ns"), "ai_graph_writes", ["checkpoint_ns"], unique=False)
        op.create_index(op.f("ix_ai_graph_writes_checkpoint_id"), "ai_graph_writes", ["checkpoint_id"], unique=False)
