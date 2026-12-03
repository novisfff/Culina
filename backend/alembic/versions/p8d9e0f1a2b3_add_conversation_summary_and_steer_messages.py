"""add conversation compacted summary column and ai_run_steer_messages table (PR-H2-01)

Revision ID: p8d9e0f1a2b3
Revises: n7c8d9e0f1a2
Create Date: 2026-12-03 11:50:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql


revision = "p8d9e0f1a2b3"
down_revision = "n7c8d9e0f1a2"
branch_labels = None
depends_on = None


def _ensure_index(inspector: sa.Inspector, table_name: str, index_name: str, columns: list[str]) -> None:
    existing = {idx.get("name") for idx in inspector.get_indexes(table_name)}
    if index_name not in existing:
        op.create_index(index_name, table_name, columns, unique=False)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "ai_conversations" in tables:
        conv_cols = {col["name"] for col in inspector.get_columns("ai_conversations")}
        if "compacted_summary_json" not in conv_cols:
            op.add_column(
                "ai_conversations",
                sa.Column("compacted_summary_json", sa.JSON(), nullable=True),
            )

    if "ai_run_steer_messages" not in tables:
        op.create_table(
            "ai_run_steer_messages",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("family_id", sa.String(length=64), nullable=False),
            sa.Column("run_id", sa.String(length=64), nullable=False),
            sa.Column("conversation_id", sa.String(length=64), nullable=False),
            sa.Column("user_id", sa.String(length=64), nullable=False),
            sa.Column("client_message_id", sa.String(length=120), nullable=False),
            sa.Column("content", sa.Text(), nullable=False),
            sa.Column("status", sa.String(length=24), nullable=False, server_default="queued"),
            sa.Column("consumed_at_step", sa.Integer(), nullable=True),
            sa.Column("consumed_tape_seq", sa.BigInteger(), nullable=True),
            sa.Column("timeline_message_id", sa.String(length=64), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=6), "mysql"),
                nullable=False,
            ),
            sa.ForeignKeyConstraint(["family_id"], ["families.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["run_id"], ["ai_agent_runs.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["conversation_id"], ["ai_conversations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["timeline_message_id"], ["ai_messages.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "family_id",
                "client_message_id",
                name="uq_ai_run_steer_messages_family_client_msg",
            ),
        )

    inspector = sa.inspect(bind)
    if "ai_run_steer_messages" in set(inspector.get_table_names()):
        _ensure_index(
            inspector,
            "ai_run_steer_messages",
            "ix_ai_run_steer_messages_run_status_created",
            ["run_id", "status", "created_at"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "ai_messages" in tables:
        msg_cols = {col["name"] for col in inspector.get_columns("ai_messages")}
        if "parts" in msg_cols:
            messages_table = sa.table(
                "ai_messages",
                sa.column("id", sa.String(length=64)),
                sa.column("parts", sa.JSON()),
            )
            rows = bind.execute(
                sa.select(messages_table.c.id, messages_table.c.parts).where(
                    messages_table.c.parts.is_not(None)
                )
            ).fetchall()
            for row_id, raw_parts in rows:
                if not isinstance(raw_parts, list):
                    continue
                filtered = [
                    part
                    for part in raw_parts
                    if not (isinstance(part, dict) and part.get("type") == "plan_progress")
                ]
                if len(filtered) != len(raw_parts):
                    bind.execute(
                        messages_table.update()
                        .where(messages_table.c.id == row_id)
                        .values(parts=filtered)
                    )

    if "ai_run_steer_messages" in tables:
        op.drop_table("ai_run_steer_messages")

    inspector = sa.inspect(bind)
    if "ai_conversations" in set(inspector.get_table_names()):
        conv_cols = {col["name"] for col in inspector.get_columns("ai_conversations")}
        if "compacted_summary_json" in conv_cols:
            op.drop_column("ai_conversations", "compacted_summary_json")
