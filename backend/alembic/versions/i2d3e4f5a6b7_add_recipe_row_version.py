"""Add row_version column to recipes table for integer OCC.

Revision ID: i2d3e4f5a6b7
Revises: h1c2d3e4f5a6
"""

from alembic import op
import sqlalchemy as sa


revision = "i2d3e4f5a6b7"
down_revision = "h1c2d3e4f5a6"
branch_labels = None
depends_on = None


def _table_columns(table_name: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if table_name not in set(inspector.get_table_names()):
        return set()
    return {column["name"] for column in inspector.get_columns(table_name)}


def upgrade() -> None:
    if "row_version" not in _table_columns("recipes"):
        op.add_column(
            "recipes",
            sa.Column("row_version", sa.Integer(), nullable=False, server_default="1"),
        )


def downgrade() -> None:
    if "row_version" in _table_columns("recipes"):
        op.drop_column("recipes", "row_version")
