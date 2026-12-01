"""Drop unused inventory_deduction_suggestions table.

Revision ID: h1c2d3e4f5a6
Revises: g0b1c2d3e4f5
"""

from alembic import op
import sqlalchemy as sa


revision = "h1c2d3e4f5a6"
down_revision = "g0b1c2d3e4f5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing = set(inspector.get_table_names())
    if "inventory_deduction_suggestions" in existing:
        op.drop_table("inventory_deduction_suggestions")


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing = set(inspector.get_table_names())
    if "inventory_deduction_suggestions" not in existing:
        op.create_table(
            "inventory_deduction_suggestions",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("meal_log_id", sa.String(length=64), nullable=False),
            sa.Column("ingredient_name", sa.String(length=120), nullable=False),
            sa.Column("suggested_amount", sa.Numeric(precision=10, scale=2), nullable=False),
            sa.Column("unit", sa.String(length=32), nullable=False),
            sa.Column("based_on_food_name", sa.String(length=120), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["meal_log_id"], ["meal_logs.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            op.f("ix_inventory_deduction_suggestions_meal_log_id"),
            "inventory_deduction_suggestions",
            ["meal_log_id"],
            unique=False,
        )
