"""widen ai_messages.content and ai_conversations prompt/response to MEDIUMTEXT on MySQL

Revision ID: x6f7a8b9c0d1
Revises: w5e6f7a8b9c0
Create Date: 2026-12-09 20:10:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql


revision = "x6f7a8b9c0d1"
down_revision = "w5e6f7a8b9c0"
branch_labels = None
depends_on = None


_COLUMN_TARGETS = (
    ("ai_conversations", "prompt"),
    ("ai_conversations", "response"),
    ("ai_messages", "content"),
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    for table_name, column_name in _COLUMN_TARGETS:
        if table_name not in existing_tables:
            continue
        columns = {col["name"]: col for col in inspector.get_columns(table_name)}
        if column_name not in columns:
            continue
        op.alter_column(
            table_name,
            column_name,
            existing_type=mysql.TEXT(),
            type_=mysql.MEDIUMTEXT(),
            existing_nullable=False,
            nullable=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    for table_name, column_name in _COLUMN_TARGETS:
        if table_name not in existing_tables:
            continue
        columns = {col["name"]: col for col in inspector.get_columns(table_name)}
        if column_name not in columns:
            continue
        op.alter_column(
            table_name,
            column_name,
            existing_type=mysql.MEDIUMTEXT(),
            type_=mysql.TEXT(),
            existing_nullable=False,
            nullable=False,
        )
