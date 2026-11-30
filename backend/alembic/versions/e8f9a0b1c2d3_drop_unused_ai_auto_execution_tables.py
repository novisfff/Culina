"""Drop unused ai_auto_execution_preferences and ai_family_auto_execution_policies tables.

Revision ID: e8f9a0b1c2d3
Revises: d6e7f8a9b0c1
"""

from alembic import op
import sqlalchemy as sa


revision = "e8f9a0b1c2d3"
down_revision = "d6e7f8a9b0c1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing = set(inspector.get_table_names())
    if "ai_family_auto_execution_policies" in existing:
        op.drop_table("ai_family_auto_execution_policies")
    if "ai_auto_execution_preferences" in existing:
        op.drop_table("ai_auto_execution_preferences")


def downgrade() -> None:
    op.create_table(
        "ai_auto_execution_preferences",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("family_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("action_key", sa.String(length=80), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("row_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("consent_notice_version", sa.String(length=80), nullable=True),
        sa.Column("consented_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=True),
        sa.Column("updated_by", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["family_id"], ["families.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "family_id", "user_id", "action_key", name="uq_ai_auto_execution_preference_actor_action"
        ),
    )
    op.create_index("ix_ai_auto_execution_preferences_family_id", "ai_auto_execution_preferences", ["family_id"])
    op.create_index("ix_ai_auto_execution_preferences_user_id", "ai_auto_execution_preferences", ["user_id"])
    op.create_index("ix_ai_auto_execution_preferences_action_key", "ai_auto_execution_preferences", ["action_key"])
    op.create_index(
        "ix_ai_auto_execution_preference_family_action",
        "ai_auto_execution_preferences",
        ["family_id", "action_key"],
    )

    op.create_table(
        "ai_family_auto_execution_policies",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("family_id", sa.String(length=64), nullable=False),
        sa.Column("action_key", sa.String(length=80), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("row_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("consent_notice_version", sa.String(length=80), nullable=True),
        sa.Column("consented_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consented_by", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=True),
        sa.Column("updated_by", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["family_id"], ["families.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["consented_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("family_id", "action_key", name="uq_ai_family_auto_execution_policy_action"),
    )
    op.create_index("ix_ai_family_auto_execution_policies_family_id", "ai_family_auto_execution_policies", ["family_id"])
    op.create_index("ix_ai_family_auto_execution_policies_action_key", "ai_family_auto_execution_policies", ["action_key"])
    op.create_index(
        "ix_ai_family_auto_execution_policy_family_action",
        "ai_family_auto_execution_policies",
        ["family_id", "action_key"],
    )
