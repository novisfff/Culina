"""add membership ai_auto_execution_enabled toggle column

Revision ID: t2b3c4d5e6f7
Revises: s1a2b3c4d5e6
Create Date: 2026-12-07 12:25:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "t2b3c4d5e6f7"
down_revision = "s1a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "memberships" not in set(inspector.get_table_names()):
        return
    columns = {col["name"] for col in inspector.get_columns("memberships")}
    if "ai_auto_execution_enabled" not in columns:
        op.add_column(
            "memberships",
            sa.Column(
                "ai_auto_execution_enabled",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "memberships" not in set(inspector.get_table_names()):
        return
    columns = {col["name"] for col in inspector.get_columns("memberships")}
    if "ai_auto_execution_enabled" in columns:
        op.drop_column("memberships", "ai_auto_execution_enabled")
