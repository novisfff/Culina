"""add recipe_steps step_images json column

Revision ID: y7a8b9c0d1e2
Revises: x6f7a8b9c0d1
Create Date: 2026-12-14 13:50:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "y7a8b9c0d1e2"
down_revision = "x6f7a8b9c0d1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "recipe_steps" not in set(inspector.get_table_names()):
        return
    columns_by_name = {col["name"]: col for col in inspector.get_columns("recipe_steps")}
    existing_col = columns_by_name.get("step_images")
    if existing_col is not None and existing_col.get("nullable") is False:
        return
    if existing_col is None:
        op.add_column("recipe_steps", sa.Column("step_images", sa.JSON(), nullable=True))
    op.execute("UPDATE recipe_steps SET step_images = '[]' WHERE step_images IS NULL")
    with op.batch_alter_table("recipe_steps") as batch_op:
        batch_op.alter_column(
            "step_images",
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
    if "step_images" in columns:
        op.drop_column("recipe_steps", "step_images")
