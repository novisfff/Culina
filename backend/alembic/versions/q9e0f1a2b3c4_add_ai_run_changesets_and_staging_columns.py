"""add ai_run_changesets and expand ai_task_drafts / ai_approval_requests for composite staging (PR-H2-02)

Revision ID: q9e0f1a2b3c4
Revises: p8d9e0f1a2b3
Create Date: 2026-12-03 13:35:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql


revision = "q9e0f1a2b3c4"
down_revision = "p8d9e0f1a2b3"
branch_labels = None
depends_on = None


def _ensure_index(inspector: sa.Inspector, table_name: str, index_name: str, columns: list[str]) -> None:
    existing = {idx.get("name") for idx in inspector.get_indexes(table_name)}
    if index_name not in existing:
        op.create_index(index_name, table_name, columns, unique=False)


def _has_fk(inspector: sa.Inspector, table_name: str, column_name: str, referred_table: str) -> bool:
    for fk in inspector.get_foreign_keys(table_name):
        if fk.get("referred_table") == referred_table and fk.get("constrained_columns") == [column_name]:
            return True
    return False


def _has_check(inspector: sa.Inspector, table_name: str, check_name: str) -> bool:
    try:
        checks = inspector.get_check_constraints(table_name)
    except NotImplementedError:
        return False
    return any(item.get("name") == check_name for item in checks)


def upgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    # 1. Create `ai_run_changesets`
    if "ai_run_changesets" not in tables:
        op.create_table(
            "ai_run_changesets",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("family_id", sa.String(length=64), nullable=False),
            sa.Column("conversation_id", sa.String(length=64), nullable=False),
            sa.Column("run_id", sa.String(length=64), nullable=False),
            sa.Column("message_id", sa.String(length=64), nullable=True),
            sa.Column("approval_request_id", sa.String(length=64), nullable=True),
            sa.Column(
                "bundle_kind",
                sa.String(length=40),
                nullable=False,
                server_default="plan_and_shopping",
            ),
            sa.Column("title", sa.String(length=160), nullable=False, server_default=""),
            sa.Column("summary", sa.Text(), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="staging"),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("idempotency_key", sa.String(length=120), nullable=False),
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
            sa.ForeignKeyConstraint(["family_id"], ["families.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["conversation_id"], ["ai_conversations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["run_id"], ["ai_agent_runs.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["message_id"], ["ai_messages.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(
                ["approval_request_id"],
                ["ai_approval_requests.id"],
                name="fk_ai_run_changesets_approval_request_id",
                ondelete="SET NULL",
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("idempotency_key", name="uq_ai_run_changesets_idempotency_key"),
        )

    inspector = sa.inspect(bind)
    if "ai_run_changesets" in set(inspector.get_table_names()):
        _ensure_index(
            inspector,
            "ai_run_changesets",
            "ix_ai_run_changesets_family_run_status",
            ["family_id", "run_id", "status"],
        )
        _ensure_index(
            inspector,
            "ai_run_changesets",
            "ix_ai_run_changesets_family_conv_created",
            ["family_id", "conversation_id", "created_at"],
        )

    # 2. Expand `ai_task_drafts` with staging & Dry-Run columns
    if "ai_task_drafts" in set(inspector.get_table_names()):
        draft_cols = {col["name"] for col in inspector.get_columns("ai_task_drafts")}
        if "changeset_id" not in draft_cols:
            op.add_column("ai_task_drafts", sa.Column("changeset_id", sa.String(length=64), nullable=True))
        if "changeset_seq" not in draft_cols:
            op.add_column("ai_task_drafts", sa.Column("changeset_seq", sa.Integer(), nullable=True))
        if "source_tool_call_id" not in draft_cols:
            op.add_column("ai_task_drafts", sa.Column("source_tool_call_id", sa.String(length=128), nullable=True))
        if "temp_ref_key" not in draft_cols:
            op.add_column("ai_task_drafts", sa.Column("temp_ref_key", sa.String(length=64), nullable=True))
        if "depends_on_refs" not in draft_cols:
            op.add_column("ai_task_drafts", sa.Column("depends_on_refs", sa.JSON(), nullable=True))
        if "dry_run_status" not in draft_cols:
            op.add_column("ai_task_drafts", sa.Column("dry_run_status", sa.String(length=24), nullable=True))
        if "dry_run_diagnostics" not in draft_cols:
            op.add_column("ai_task_drafts", sa.Column("dry_run_diagnostics", sa.JSON(), nullable=True))
        if "selected_for_commit" not in draft_cols:
            op.add_column(
                "ai_task_drafts",
                sa.Column("selected_for_commit", sa.Boolean(), nullable=False, server_default=sa.true()),
            )

        op.execute("UPDATE ai_task_drafts SET depends_on_refs = '[]' WHERE depends_on_refs IS NULL")
        op.execute("UPDATE ai_task_drafts SET dry_run_diagnostics = '[]' WHERE dry_run_diagnostics IS NULL")

        inspector = sa.inspect(bind)
        if is_sqlite:
            with op.batch_alter_table("ai_task_drafts") as batch_op:
                batch_op.alter_column("depends_on_refs", existing_type=sa.JSON(), nullable=False)
                batch_op.alter_column("dry_run_diagnostics", existing_type=sa.JSON(), nullable=False)
                if not _has_fk(inspector, "ai_task_drafts", "changeset_id", "ai_run_changesets"):
                    batch_op.create_foreign_key(
                        "fk_ai_task_drafts_changeset_id",
                        "ai_run_changesets",
                        ["changeset_id"],
                        ["id"],
                        ondelete="SET NULL",
                    )
        else:
            op.alter_column(
                "ai_task_drafts",
                "depends_on_refs",
                existing_type=sa.JSON(),
                existing_nullable=True,
                nullable=False,
            )
            op.alter_column(
                "ai_task_drafts",
                "dry_run_diagnostics",
                existing_type=sa.JSON(),
                existing_nullable=True,
                nullable=False,
            )
            if not _has_fk(inspector, "ai_task_drafts", "changeset_id", "ai_run_changesets"):
                op.create_foreign_key(
                    "fk_ai_task_drafts_changeset_id",
                    "ai_task_drafts",
                    "ai_run_changesets",
                    ["changeset_id"],
                    ["id"],
                    ondelete="SET NULL",
                )

        inspector = sa.inspect(bind)
        _ensure_index(inspector, "ai_task_drafts", "ix_ai_task_drafts_changeset_id", ["changeset_id"])
        _ensure_index(
            inspector,
            "ai_task_drafts",
            "ix_ai_task_drafts_run_tool_call",
            ["source_run_id", "source_tool_call_id"],
        )

    # 3. Expand `ai_approval_requests`: nullable draft_* + changeset_id/version + exclusive CHECK
    inspector = sa.inspect(bind)
    if "ai_approval_requests" in set(inspector.get_table_names()):
        appr_cols = {col["name"] for col in inspector.get_columns("ai_approval_requests")}
        if is_sqlite:
            with op.batch_alter_table("ai_approval_requests") as batch_op:
                batch_op.alter_column("draft_id", existing_type=sa.String(length=64), nullable=True)
                batch_op.alter_column("draft_version", existing_type=sa.Integer(), nullable=True)
                batch_op.alter_column("draft_schema_version", existing_type=sa.String(length=32), nullable=True)
                if "changeset_id" not in appr_cols:
                    batch_op.add_column(sa.Column("changeset_id", sa.String(length=64), nullable=True))
                if "changeset_version" not in appr_cols:
                    batch_op.add_column(sa.Column("changeset_version", sa.Integer(), nullable=True))
                if not _has_fk(inspector, "ai_approval_requests", "changeset_id", "ai_run_changesets"):
                    batch_op.create_foreign_key(
                        "fk_ai_approval_requests_changeset_id",
                        "ai_run_changesets",
                        ["changeset_id"],
                        ["id"],
                        ondelete="CASCADE",
                    )
                if not _has_check(inspector, "ai_approval_requests", "ck_ai_approval_requests_single_target"):
                    batch_op.create_check_constraint(
                        "ck_ai_approval_requests_single_target",
                        "(draft_id IS NOT NULL AND changeset_id IS NULL) "
                        "OR (draft_id IS NULL AND changeset_id IS NOT NULL)",
                    )
        else:
            op.alter_column(
                "ai_approval_requests",
                "draft_id",
                existing_type=sa.String(length=64),
                nullable=True,
            )
            op.alter_column(
                "ai_approval_requests",
                "draft_version",
                existing_type=sa.Integer(),
                nullable=True,
            )
            op.alter_column(
                "ai_approval_requests",
                "draft_schema_version",
                existing_type=sa.String(length=32),
                nullable=True,
            )
            if "changeset_id" not in appr_cols:
                op.add_column("ai_approval_requests", sa.Column("changeset_id", sa.String(length=64), nullable=True))
            if "changeset_version" not in appr_cols:
                op.add_column("ai_approval_requests", sa.Column("changeset_version", sa.Integer(), nullable=True))
            inspector = sa.inspect(bind)
            if not _has_fk(inspector, "ai_approval_requests", "changeset_id", "ai_run_changesets"):
                op.create_foreign_key(
                    "fk_ai_approval_requests_changeset_id",
                    "ai_approval_requests",
                    "ai_run_changesets",
                    ["changeset_id"],
                    ["id"],
                    ondelete="CASCADE",
                )
            if not _has_check(inspector, "ai_approval_requests", "ck_ai_approval_requests_single_target"):
                op.create_check_constraint(
                    "ck_ai_approval_requests_single_target",
                    "ai_approval_requests",
                    "(draft_id IS NOT NULL AND changeset_id IS NULL) "
                    "OR (draft_id IS NULL AND changeset_id IS NOT NULL)",
                )

        inspector = sa.inspect(bind)
        _ensure_index(
            inspector,
            "ai_approval_requests",
            "ix_ai_approval_requests_changeset_id",
            ["changeset_id"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "ai_run_changesets" in tables:
        op.execute("UPDATE ai_run_changesets SET approval_request_id = NULL")

    if "ai_approval_requests" in tables:
        appr_cols = {col["name"] for col in inspector.get_columns("ai_approval_requests")}
        if "changeset_id" in appr_cols:
            op.execute("DELETE FROM ai_approval_requests WHERE changeset_id IS NOT NULL OR draft_id IS NULL")
        if is_sqlite:
            with op.batch_alter_table("ai_approval_requests") as batch_op:
                if _has_check(inspector, "ai_approval_requests", "ck_ai_approval_requests_single_target"):
                    batch_op.drop_constraint("ck_ai_approval_requests_single_target", type_="check")
                for fk in inspector.get_foreign_keys("ai_approval_requests"):
                    if fk.get("referred_table") == "ai_run_changesets" and fk.get("name"):
                        batch_op.drop_constraint(fk["name"], type_="foreignkey")
                existing_idx = {idx.get("name") for idx in inspector.get_indexes("ai_approval_requests")}
                if "ix_ai_approval_requests_changeset_id" in existing_idx:
                    batch_op.drop_index("ix_ai_approval_requests_changeset_id")
                if "changeset_version" in appr_cols:
                    batch_op.drop_column("changeset_version")
                if "changeset_id" in appr_cols:
                    batch_op.drop_column("changeset_id")
                batch_op.alter_column("draft_id", existing_type=sa.String(length=64), nullable=False)
                batch_op.alter_column("draft_version", existing_type=sa.Integer(), nullable=False)
                batch_op.alter_column("draft_schema_version", existing_type=sa.String(length=32), nullable=False)
        else:
            if _has_check(inspector, "ai_approval_requests", "ck_ai_approval_requests_single_target"):
                op.drop_constraint("ck_ai_approval_requests_single_target", "ai_approval_requests", type_="check")
            for fk in inspector.get_foreign_keys("ai_approval_requests"):
                if fk.get("referred_table") == "ai_run_changesets" and fk.get("name"):
                    op.drop_constraint(fk["name"], "ai_approval_requests", type_="foreignkey")
            existing_idx = {idx.get("name") for idx in inspector.get_indexes("ai_approval_requests")}
            if "ix_ai_approval_requests_changeset_id" in existing_idx:
                op.drop_index("ix_ai_approval_requests_changeset_id", table_name="ai_approval_requests")
            if "changeset_version" in appr_cols:
                op.drop_column("ai_approval_requests", "changeset_version")
            if "changeset_id" in appr_cols:
                op.drop_column("ai_approval_requests", "changeset_id")
            op.alter_column(
                "ai_approval_requests",
                "draft_id",
                existing_type=sa.String(length=64),
                nullable=False,
            )
            op.alter_column(
                "ai_approval_requests",
                "draft_version",
                existing_type=sa.Integer(),
                nullable=False,
            )
            op.alter_column(
                "ai_approval_requests",
                "draft_schema_version",
                existing_type=sa.String(length=32),
                nullable=False,
            )

    inspector = sa.inspect(bind)
    if "ai_task_drafts" in set(inspector.get_table_names()):
        draft_cols = {col["name"] for col in inspector.get_columns("ai_task_drafts")}
        existing_idx = {idx.get("name") for idx in inspector.get_indexes("ai_task_drafts")}
        drop_cols = [
            col
            for col in (
                "selected_for_commit",
                "dry_run_diagnostics",
                "dry_run_status",
                "depends_on_refs",
                "temp_ref_key",
                "source_tool_call_id",
                "changeset_seq",
                "changeset_id",
            )
            if col in draft_cols
        ]
        if is_sqlite:
            with op.batch_alter_table("ai_task_drafts") as batch_op:
                for fk in inspector.get_foreign_keys("ai_task_drafts"):
                    if fk.get("referred_table") == "ai_run_changesets" and fk.get("name"):
                        batch_op.drop_constraint(fk["name"], type_="foreignkey")
                for idx_name in ("ix_ai_task_drafts_run_tool_call", "ix_ai_task_drafts_changeset_id"):
                    if idx_name in existing_idx:
                        batch_op.drop_index(idx_name)
                for col in drop_cols:
                    batch_op.drop_column(col)
        else:
            for fk in inspector.get_foreign_keys("ai_task_drafts"):
                if fk.get("referred_table") == "ai_run_changesets" and fk.get("name"):
                    op.drop_constraint(fk["name"], "ai_task_drafts", type_="foreignkey")
            for idx_name in ("ix_ai_task_drafts_run_tool_call", "ix_ai_task_drafts_changeset_id"):
                if idx_name in existing_idx:
                    op.drop_index(idx_name, table_name="ai_task_drafts")
            for col in drop_cols:
                op.drop_column("ai_task_drafts", col)

    inspector = sa.inspect(bind)
    if "ai_run_changesets" in set(inspector.get_table_names()):
        op.drop_table("ai_run_changesets")
