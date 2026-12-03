"""Add recipe_cook_logs revert columns and inventory_operation_lines entity index (PR-M2-04B).

Revision ID: m6b7c8d9e0f1
Revises: l5a6b7c8d9e0
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "m6b7c8d9e0f1"
down_revision = "l5a6b7c8d9e0"
branch_labels = None
depends_on = None

COOK_LOG_FAMILY_STATUS_IDX = "ix_recipe_cook_logs_family_status_revertible"
COOK_LOG_INVENTORY_OP_IDX = "ix_recipe_cook_logs_inventory_operation_id"
OP_LINE_ENTITY_IDX = "ix_inventory_operation_lines_entity"

FK_COOK_LOG_INVENTORY_OP = "fk_recipe_cook_logs_inventory_operation_id"
FK_COOK_LOG_FOOD_PLAN = "fk_recipe_cook_logs_food_plan_item_id"
FK_COOK_LOG_REVERTED_BY = "fk_recipe_cook_logs_reverted_by_users"


def _table_exists(bind: sa.Connection, table_name: str) -> bool:
    return table_name in set(sa.inspect(bind).get_table_names())


def _table_columns(bind: sa.Connection, table_name: str) -> set[str]:
    if not _table_exists(bind, table_name):
        return set()
    return {col["name"] for col in sa.inspect(bind).get_columns(table_name)}


def _table_indexes(bind: sa.Connection, table_name: str) -> set[str]:
    if not _table_exists(bind, table_name):
        return set()
    return {idx["name"] for idx in sa.inspect(bind).get_indexes(table_name) if idx.get("name")}


def _table_foreign_keys(bind: sa.Connection, table_name: str) -> set[str]:
    if not _table_exists(bind, table_name):
        return set()
    return {fk["name"] for fk in sa.inspect(bind).get_foreign_keys(table_name) if fk.get("name")}


def _new_cook_log_columns() -> list[sa.Column]:
    return [
        sa.Column("status", sa.String(length=24), nullable=False, server_default="applied"),
        sa.Column("inventory_operation_id", sa.String(length=64), nullable=True),
        sa.Column("food_plan_item_id", sa.String(length=64), nullable=True),
        sa.Column("meal_log_target_kind", sa.String(length=16), nullable=True),
        sa.Column("created_meal_entry_id", sa.String(length=64), nullable=True),
        sa.Column("created_food_id", sa.String(length=64), nullable=True),
        sa.Column("revertible_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reverted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reverted_by", sa.String(length=64), nullable=True),
        sa.Column("revert_result_json", sa.JSON(), nullable=True),
    ]


def upgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    if _table_exists(bind, "recipe_cook_logs"):
        existing_cols = _table_columns(bind, "recipe_cook_logs")
        existing_fks = _table_foreign_keys(bind, "recipe_cook_logs")
        existing_idxs = _table_indexes(bind, "recipe_cook_logs")

        if is_sqlite:
            with op.batch_alter_table("recipe_cook_logs") as batch_op:
                for column in _new_cook_log_columns():
                    if column.name not in existing_cols:
                        batch_op.add_column(column)
                if FK_COOK_LOG_INVENTORY_OP not in existing_fks:
                    batch_op.create_foreign_key(
                        FK_COOK_LOG_INVENTORY_OP,
                        "inventory_operations",
                        ["inventory_operation_id"],
                        ["id"],
                        ondelete="SET NULL",
                    )
                if FK_COOK_LOG_FOOD_PLAN not in existing_fks:
                    batch_op.create_foreign_key(
                        FK_COOK_LOG_FOOD_PLAN,
                        "food_plan_items",
                        ["food_plan_item_id"],
                        ["id"],
                        ondelete="SET NULL",
                    )
                if FK_COOK_LOG_REVERTED_BY not in existing_fks:
                    batch_op.create_foreign_key(
                        FK_COOK_LOG_REVERTED_BY,
                        "users",
                        ["reverted_by"],
                        ["id"],
                        ondelete="SET NULL",
                    )
            refreshed_idxs = _table_indexes(bind, "recipe_cook_logs")
            if COOK_LOG_INVENTORY_OP_IDX not in refreshed_idxs:
                op.create_index(
                    COOK_LOG_INVENTORY_OP_IDX,
                    "recipe_cook_logs",
                    ["inventory_operation_id"],
                )
            if COOK_LOG_FAMILY_STATUS_IDX not in refreshed_idxs:
                op.create_index(
                    COOK_LOG_FAMILY_STATUS_IDX,
                    "recipe_cook_logs",
                    ["family_id", "status", "revertible_until"],
                )
        else:
            for column in _new_cook_log_columns():
                if column.name not in existing_cols:
                    op.add_column("recipe_cook_logs", column)
            if COOK_LOG_INVENTORY_OP_IDX not in existing_idxs:
                op.create_index(
                    COOK_LOG_INVENTORY_OP_IDX,
                    "recipe_cook_logs",
                    ["inventory_operation_id"],
                )
            if COOK_LOG_FAMILY_STATUS_IDX not in existing_idxs:
                op.create_index(
                    COOK_LOG_FAMILY_STATUS_IDX,
                    "recipe_cook_logs",
                    ["family_id", "status", "revertible_until"],
                )
            if FK_COOK_LOG_INVENTORY_OP not in existing_fks:
                op.create_foreign_key(
                    FK_COOK_LOG_INVENTORY_OP,
                    "recipe_cook_logs",
                    "inventory_operations",
                    ["inventory_operation_id"],
                    ["id"],
                    ondelete="SET NULL",
                )
            if FK_COOK_LOG_FOOD_PLAN not in existing_fks:
                op.create_foreign_key(
                    FK_COOK_LOG_FOOD_PLAN,
                    "recipe_cook_logs",
                    "food_plan_items",
                    ["food_plan_item_id"],
                    ["id"],
                    ondelete="SET NULL",
                )
            if FK_COOK_LOG_REVERTED_BY not in existing_fks:
                op.create_foreign_key(
                    FK_COOK_LOG_REVERTED_BY,
                    "recipe_cook_logs",
                    "users",
                    ["reverted_by"],
                    ["id"],
                    ondelete="SET NULL",
                )

    if _table_exists(bind, "inventory_operation_lines"):
        op_line_idxs = _table_indexes(bind, "inventory_operation_lines")
        if OP_LINE_ENTITY_IDX not in op_line_idxs:
            op.create_index(
                OP_LINE_ENTITY_IDX,
                "inventory_operation_lines",
                ["entity_type", "entity_id"],
            )


def downgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    # Fail closed before any DDL if rows rely on M2-04B revert semantics or
    # RECIPE_COOK inventory operations unsupported by pre-M2-04B code.
    if _table_exists(bind, "recipe_cook_logs") and "status" in _table_columns(bind, "recipe_cook_logs"):
        reverted_count = bind.execute(
            sa.text("SELECT COUNT(*) FROM recipe_cook_logs WHERE status = 'reverted'")
        ).scalar_one()
        if int(reverted_count or 0) > 0:
            raise RuntimeError(
                "Cannot downgrade m6b7c8d9e0f1: reverted recipe_cook_logs rows exist "
                "and dropping status would turn reverted cooks back into applied records."
            )
    if _table_exists(bind, "inventory_operations") and "operation_type" in _table_columns(bind, "inventory_operations"):
        recipe_cook_op_count = bind.execute(
            sa.text(
                "SELECT COUNT(*) FROM inventory_operations "
                "WHERE operation_type IN ('recipe_cook', 'RECIPE_COOK')"
            )
        ).scalar_one()
        if int(recipe_cook_op_count or 0) > 0:
            raise RuntimeError(
                "Cannot downgrade m6b7c8d9e0f1: inventory_operations contains recipe_cook "
                "records that pre-M2-04B code cannot deserialize."
            )

    if _table_exists(bind, "inventory_operation_lines"):
        op_line_idxs = _table_indexes(bind, "inventory_operation_lines")
        if OP_LINE_ENTITY_IDX in op_line_idxs:
            op.drop_index(OP_LINE_ENTITY_IDX, table_name="inventory_operation_lines")

    if _table_exists(bind, "recipe_cook_logs"):
        existing_cols = _table_columns(bind, "recipe_cook_logs")
        existing_fks = _table_foreign_keys(bind, "recipe_cook_logs")
        existing_idxs = _table_indexes(bind, "recipe_cook_logs")
        drop_cols = [col.name for col in reversed(_new_cook_log_columns()) if col.name in existing_cols]

        if is_sqlite:
            if COOK_LOG_FAMILY_STATUS_IDX in existing_idxs:
                op.drop_index(COOK_LOG_FAMILY_STATUS_IDX, table_name="recipe_cook_logs")
            if COOK_LOG_INVENTORY_OP_IDX in existing_idxs:
                op.drop_index(COOK_LOG_INVENTORY_OP_IDX, table_name="recipe_cook_logs")
            with op.batch_alter_table("recipe_cook_logs") as batch_op:
                for fk_name in (FK_COOK_LOG_REVERTED_BY, FK_COOK_LOG_FOOD_PLAN, FK_COOK_LOG_INVENTORY_OP):
                    if fk_name in existing_fks:
                        batch_op.drop_constraint(fk_name, type_="foreignkey")
                for col_name in drop_cols:
                    batch_op.drop_column(col_name)
        else:
            for fk_name in (FK_COOK_LOG_REVERTED_BY, FK_COOK_LOG_FOOD_PLAN, FK_COOK_LOG_INVENTORY_OP):
                if fk_name in existing_fks:
                    op.drop_constraint(fk_name, "recipe_cook_logs", type_="foreignkey")
            if COOK_LOG_FAMILY_STATUS_IDX in existing_idxs:
                op.drop_index(COOK_LOG_FAMILY_STATUS_IDX, table_name="recipe_cook_logs")
            if COOK_LOG_INVENTORY_OP_IDX in existing_idxs:
                op.drop_index(COOK_LOG_INVENTORY_OP_IDX, table_name="recipe_cook_logs")
            for col_name in drop_cols:
                op.drop_column("recipe_cook_logs", col_name)
