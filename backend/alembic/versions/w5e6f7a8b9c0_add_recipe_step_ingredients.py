"""add recipe_steps step_ingredients json column

Revision ID: w5e6f7a8b9c0
Revises: v4d5e6f7a8b9
Create Date: 2026-12-09 15:52:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "w5e6f7a8b9c0"
down_revision = "v4d5e6f7a8b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "recipe_steps" not in set(inspector.get_table_names()):
        return
    columns_by_name = {col["name"]: col for col in inspector.get_columns("recipe_steps")}
    existing_col = columns_by_name.get("step_ingredients")
    if existing_col is not None and existing_col.get("nullable") is False:
        return
    if existing_col is None:
        op.add_column("recipe_steps", sa.Column("step_ingredients", sa.JSON(), nullable=True))
    op.execute("UPDATE recipe_steps SET step_ingredients = '[]' WHERE step_ingredients IS NULL")
    with op.batch_alter_table("recipe_steps") as batch_op:
        batch_op.alter_column(
            "step_ingredients",
            nullable=False,
            existing_type=sa.JSON(),
            existing_nullable=True,
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "recipe_steps" not in set(inspector.get_table_names()):
        return
    columns = {col["name"] for col in inspector.get_columns("recipe_steps")}
    if "step_ingredients" in columns:
        op.drop_column("recipe_steps", "step_ingredients")
