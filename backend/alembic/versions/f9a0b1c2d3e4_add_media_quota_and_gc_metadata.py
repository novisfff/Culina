"""Add size_bytes, detached_at, and GC/quota indexes to media_assets.

Revision ID: f9a0b1c2d3e4
Revises: e8f9a0b1c2d3
"""

from alembic import op
import sqlalchemy as sa


revision = "f9a0b1c2d3e4"
down_revision = "e8f9a0b1c2d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {col["name"] for col in inspector.get_columns("media_assets")}
    indexes = {idx["name"] for idx in inspector.get_indexes("media_assets")}

    if "size_bytes" not in columns:
        op.add_column(
            "media_assets",
            sa.Column("size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        )
    if "detached_at" not in columns:
        op.add_column(
            "media_assets",
            sa.Column("detached_at", sa.DateTime(timezone=True), nullable=True),
        )

    if "ix_media_assets_family_file_path" not in indexes:
        op.create_index(
            "ix_media_assets_family_file_path",
            "media_assets",
            ["family_id", "file_path"],
        )
    if "ix_media_assets_orphan_gc" not in indexes:
        op.create_index(
            "ix_media_assets_orphan_gc",
            "media_assets",
            ["entity_type", "detached_at", "created_at"],
        )
    if "ix_media_assets_family_size" not in indexes:
        op.create_index(
            "ix_media_assets_family_size",
            "media_assets",
            ["family_id", "size_bytes"],
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {col["name"] for col in inspector.get_columns("media_assets")}
    indexes = {idx["name"] for idx in inspector.get_indexes("media_assets")}

    if "ix_media_assets_family_size" in indexes:
        op.drop_index("ix_media_assets_family_size", table_name="media_assets")
    if "ix_media_assets_orphan_gc" in indexes:
        op.drop_index("ix_media_assets_orphan_gc", table_name="media_assets")
    if "ix_media_assets_family_file_path" in indexes:
        op.drop_index("ix_media_assets_family_file_path", table_name="media_assets")

    if "detached_at" in columns:
        op.drop_column("media_assets", "detached_at")
    if "size_bytes" in columns:
        op.drop_column("media_assets", "size_bytes")
