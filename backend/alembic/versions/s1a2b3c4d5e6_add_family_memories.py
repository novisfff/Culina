"""add family_memories audience-isolated soft-fact memory table (PR-H3-01)

Revision ID: s1a2b3c4d5e6
Revises: r0f1a2b3c4d5
Create Date: 2026-12-03 22:16:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql


revision = "s1a2b3c4d5e6"
down_revision = "r0f1a2b3c4d5"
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

    if "family_memories" not in tables:
        op.create_table(
            "family_memories",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("family_id", sa.String(length=64), nullable=False),
            sa.Column("scope", sa.String(length=24), nullable=False),
            sa.Column("subject_user_id", sa.String(length=64), nullable=True),
            sa.Column("category", sa.String(length=32), nullable=False),
            sa.Column("normalized_key", sa.String(length=120), nullable=False),
            sa.Column("content", sa.String(length=500), nullable=False),
            sa.Column("confidence", sa.Float(), nullable=False, server_default="1.0"),
            sa.Column("source_type", sa.String(length=24), nullable=False, server_default="manual_ui"),
            sa.Column("source_conversation_id", sa.String(length=64), nullable=True),
            sa.Column("source_visibility", sa.String(length=24), nullable=True),
            sa.Column("status", sa.String(length=24), nullable=False, server_default="active"),
            sa.Column(
                "expires_at",
                sa.DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=6), "mysql"),
                nullable=True,
            ),
            sa.Column("row_version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=6), "mysql"),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=6), "mysql"),
                nullable=False,
            ),
            sa.Column("created_by", sa.String(length=64), nullable=True),
            sa.Column("updated_by", sa.String(length=64), nullable=True),
            sa.CheckConstraint(
                "(scope = 'family' AND subject_user_id IS NULL) "
                "OR (scope = 'member' AND subject_user_id IS NOT NULL)",
                name="ck_family_memories_scope_subject",
            ),
            sa.CheckConstraint("scope IN ('family', 'member')", name="ck_family_memories_scope_valid"),
            sa.CheckConstraint(
                "category IN ('preference', 'appliance', 'routine', 'temporary_constraint', 'recipe_note')",
                name="ck_family_memories_category_valid",
            ),
            sa.CheckConstraint(
                "status IN ('active', 'superseded', 'expired', 'deleted')",
                name="ck_family_memories_status_valid",
            ),
            sa.ForeignKeyConstraint(["family_id"], ["families.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["subject_user_id"], ["users.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["source_conversation_id"], ["ai_conversations.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )

    inspector = sa.inspect(bind)
    if "family_memories" in set(inspector.get_table_names()):
        _ensure_index(inspector, "family_memories", "ix_family_memories_family_id", ["family_id"])
        _ensure_index(inspector, "family_memories", "ix_family_memories_subject_user_id", ["subject_user_id"])
        _ensure_index(
            inspector,
            "family_memories",
            "ix_family_memories_source_conversation_id",
            ["source_conversation_id"],
        )
        _ensure_index(
            inspector,
            "family_memories",
            "ix_family_memories_family_scope_status_expires",
            ["family_id", "scope", "status", "expires_at"],
        )
        _ensure_index(
            inspector,
            "family_memories",
            "ix_family_memories_family_subject_status",
            ["family_id", "subject_user_id", "status"],
        )
        _ensure_index(
            inspector,
            "family_memories",
            "ix_family_memories_family_key_status",
            ["family_id", "normalized_key", "status"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "family_memories" in set(inspector.get_table_names()):
        op.drop_table("family_memories")
