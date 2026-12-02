"""Expand inventory_items and foods for unified inventory batches (PR-M2-01).

Revision ID: j3e4f5a6b7c8
Revises: i2d3e4f5a6b7
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal, ROUND_HALF_UP
import hashlib
from typing import Any

from alembic import op
import sqlalchemy as sa


revision = "j3e4f5a6b7c8"
down_revision = "i2d3e4f5a6b7"
branch_labels = None
depends_on = None

ELIGIBLE_FOOD_STOCK_TYPES = ("readyMade", "instant", "packaged")
QUANTITY_QUANTUM = Decimal("0.01")


def _table_exists(bind: sa.Connection, table_name: str) -> bool:
    return table_name in set(sa.inspect(bind).get_table_names())


def _table_columns(bind: sa.Connection, table_name: str) -> set[str]:
    if not _table_exists(bind, table_name):
        return set()
    return {column["name"] for column in sa.inspect(bind).get_columns(table_name)}


def _table_indexes(bind: sa.Connection, table_name: str) -> set[str]:
    if not _table_exists(bind, table_name):
        return set()
    return {index["name"] for index in sa.inspect(bind).get_indexes(table_name) if index.get("name")}


def _table_foreign_keys(bind: sa.Connection, table_name: str) -> set[str]:
    if not _table_exists(bind, table_name):
        return set()
    return {fk["name"] for fk in sa.inspect(bind).get_foreign_keys(table_name) if fk.get("name")}


def _table_check_constraints(bind: sa.Connection, table_name: str) -> set[str]:
    if not _table_exists(bind, table_name):
        return set()
    return {
        ck["name"]
        for ck in sa.inspect(bind).get_check_constraints(table_name)
        if ck.get("name")
    }


def _quantize_quantity(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(QUANTITY_QUANTUM, rounding=ROUND_HALF_UP)


def _coerce_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _coerce_datetime(value: Any, *, fallback: datetime) -> datetime:
    if value is None:
        return fallback
    if isinstance(value, datetime):
        return value
    raw = str(value).strip()
    if not raw:
        return fallback
    normalized = raw.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        return fallback


def _deterministic_food_batch_id(food_id: str) -> str:
    candidate = f"inv-food-{food_id}"
    if len(candidate) <= 64:
        return candidate
    digest = hashlib.sha256(food_id.encode("utf-8")).hexdigest()[:32]
    return f"inv-food-{digest}"


def _inventory_items_table() -> sa.TableClause:
    return sa.table(
        "inventory_items",
        sa.column("id", sa.String(64)),
        sa.column("family_id", sa.String(64)),
        sa.column("target_type", sa.String(16)),
        sa.column("ingredient_id", sa.String(64)),
        sa.column("food_id", sa.String(64)),
        sa.column("quantity", sa.Numeric(10, 2)),
        sa.column("consumed_quantity", sa.Numeric(10, 2)),
        sa.column("disposed_quantity", sa.Numeric(10, 2)),
        sa.column("unit", sa.String(32)),
        sa.column("entered_quantity", sa.Numeric(10, 2)),
        sa.column("entered_unit", sa.String(32)),
        sa.column("status", sa.String(32)),
        sa.column("purchase_date", sa.Date()),
        sa.column("expiry_date", sa.Date()),
        sa.column("storage_location", sa.String(120)),
        sa.column("notes", sa.Text()),
        sa.column("low_stock_threshold", sa.Numeric(10, 2)),
        sa.column("row_version", sa.Integer()),
        sa.column("expiry_alert_snoozed_until", sa.Date()),
        sa.column("expiry_reviewed_at", sa.DateTime(timezone=True)),
        sa.column("expiry_reviewed_by", sa.String(64)),
        sa.column("last_confirmed_at", sa.DateTime(timezone=True)),
        sa.column("last_confirmed_by", sa.String(64)),
        sa.column("last_confirmation_source", sa.String(32)),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
        sa.column("created_by", sa.String(64)),
        sa.column("updated_by", sa.String(64)),
    )


def backfill_food_stock_batches(bind: sa.Connection) -> dict[str, Any]:
    """Idempotently backfill positive packaged/ready/instant Food stock into inventory_items.

    Asserts exact quantity and expiry-date conservation across all eligible foods.
    """
    if not _table_exists(bind, "foods") or not _table_exists(bind, "inventory_items"):
        return {"inserted_count": 0, "eligible_food_count": 0, "total_quantity": Decimal("0.00")}

    eligible_rows = bind.execute(
        sa.text(
            """
            SELECT
                id,
                family_id,
                stock_quantity,
                stock_unit,
                default_unit,
                storage_location,
                default_storage,
                expiry_date,
                default_low_stock_threshold,
                inventory_last_confirmed_at,
                inventory_last_confirmed_by,
                inventory_confirmation_source,
                created_at,
                updated_at,
                created_by,
                updated_by
            FROM foods
            WHERE type IN ('readyMade', 'instant', 'packaged')
              AND stock_quantity IS NOT NULL
              AND stock_quantity > 0
            ORDER BY id ASC
            """
        )
    ).mappings().all()

    existing_food_ids = {
        str(row[0])
        for row in bind.execute(
            sa.text(
                """
                SELECT DISTINCT food_id
                FROM inventory_items
                WHERE target_type = 'food'
                  AND food_id IS NOT NULL
                """
            )
        ).all()
    }

    now = datetime.now(UTC)
    inv_table = _inventory_items_table()
    inserted_count = 0

    for row in eligible_rows:
        food_id = str(row["id"])
        if food_id in existing_food_ids:
            continue
        quantity = _quantize_quantity(row["stock_quantity"])
        if quantity <= 0:
            continue
        unit = (str(row["stock_unit"] or "").strip() or str(row["default_unit"] or "").strip() or "份")[:32]
        storage_location = (str(row["storage_location"] or "").strip() or str(row["default_storage"] or "").strip())[:120]
        # InventoryStatus is stored via SqlEnum(InventoryStatus, native_enum=False) using uppercase enum member names.
        status_value = "FROZEN" if storage_location == "冷冻" else "FRESH"
        created_at = _coerce_datetime(row["created_at"], fallback=now)
        updated_at = _coerce_datetime(row["updated_at"], fallback=created_at)
        purchase_date = _coerce_date(updated_at) or _coerce_date(created_at) or now.date()
        expiry_date = _coerce_date(row["expiry_date"])
        low_stock_threshold = (
            _quantize_quantity(row["default_low_stock_threshold"])
            if row["default_low_stock_threshold"] is not None
            else Decimal("0.00")
        )
        last_confirmed_at = (
            _coerce_datetime(row["inventory_last_confirmed_at"], fallback=updated_at)
            if row["inventory_last_confirmed_at"] is not None
            else None
        )
        bind.execute(
            inv_table.insert().values(
                id=_deterministic_food_batch_id(food_id),
                family_id=str(row["family_id"]),
                target_type="food",
                ingredient_id=None,
                food_id=food_id,
                quantity=quantity,
                consumed_quantity=Decimal("0.00"),
                disposed_quantity=Decimal("0.00"),
                unit=unit,
                entered_quantity=quantity,
                entered_unit=unit,
                status=status_value,
                purchase_date=purchase_date,
                expiry_date=expiry_date,
                storage_location=storage_location,
                notes="",
                low_stock_threshold=low_stock_threshold,
                row_version=1,
                expiry_alert_snoozed_until=None,
                expiry_reviewed_at=None,
                expiry_reviewed_by=None,
                last_confirmed_at=last_confirmed_at,
                last_confirmed_by=row["inventory_last_confirmed_by"],
                last_confirmation_source=row["inventory_confirmation_source"],
                created_at=created_at,
                updated_at=updated_at,
                created_by=row["created_by"],
                updated_by=row["updated_by"],
            )
        )
        inserted_count += 1

    # Conservation assertion: verify exact quantity and expiry-date parity for every eligible food.
    expected_by_food: dict[str, tuple[Decimal, date | None]] = {
        str(row["id"]): (quantized, _coerce_date(row["expiry_date"]))
        for row in eligible_rows
        if (quantized := _quantize_quantity(row["stock_quantity"])) > 0
    }
    expected_total = sum((qty for qty, _ in expected_by_food.values()), Decimal("0.00"))

    actual_rows = bind.execute(
        sa.text(
            """
            SELECT
                food_id,
                SUM(quantity - consumed_quantity - disposed_quantity) AS remaining_total,
                MIN(expiry_date) AS earliest_expiry
            FROM inventory_items
            WHERE target_type = 'food'
              AND food_id IS NOT NULL
            GROUP BY food_id
            """
        )
    ).mappings().all()
    actual_by_food: dict[str, tuple[Decimal, date | None]] = {
        str(row["food_id"]): (_quantize_quantity(row["remaining_total"] or 0), _coerce_date(row["earliest_expiry"]))
        for row in actual_rows
    }

    mismatches: list[str] = []
    actual_eligible_total = Decimal("0.00")
    for food_id, (expected_qty, expected_expiry) in expected_by_food.items():
        actual_qty, actual_expiry = actual_by_food.get(food_id, (Decimal("0.00"), None))
        actual_eligible_total += actual_qty
        if actual_qty != expected_qty or actual_expiry != expected_expiry:
            mismatches.append(
                f"food_id={food_id} expected=({expected_qty}, {expected_expiry}) "
                f"actual=({actual_qty}, {actual_expiry})"
            )

    if actual_eligible_total != expected_total or mismatches:
        raise RuntimeError(
            "Food stock backfill conservation check failed: "
            f"expected_total={expected_total} actual_total={actual_eligible_total} "
            f"mismatches={mismatches[:5]}"
        )

    return {
        "inserted_count": inserted_count,
        "eligible_food_count": len(expected_by_food),
        "total_quantity": expected_total,
    }


def _upgrade_inventory_items(bind: sa.Connection) -> None:
    if not _table_exists(bind, "inventory_items"):
        return

    # Sanitize any legacy invalid quantities before attaching CHECK constraints.
    op.execute("UPDATE inventory_items SET quantity = 0 WHERE quantity < 0")
    op.execute("UPDATE inventory_items SET consumed_quantity = 0 WHERE consumed_quantity < 0")
    op.execute("UPDATE inventory_items SET disposed_quantity = 0 WHERE disposed_quantity < 0")
    op.execute(
        """
        UPDATE inventory_items
        SET quantity = ROUND(consumed_quantity + disposed_quantity, 2)
        WHERE ROUND(consumed_quantity + disposed_quantity, 2) > ROUND(quantity, 2)
        """
    )

    columns = _table_columns(bind, "inventory_items")
    indexes = _table_indexes(bind, "inventory_items")
    foreign_keys = _table_foreign_keys(bind, "inventory_items")
    checks = _table_check_constraints(bind, "inventory_items")

    target_xor_expr = (
        "(target_type = 'ingredient' AND ingredient_id IS NOT NULL AND food_id IS NULL) "
        "OR (target_type = 'food' AND food_id IS NOT NULL AND ingredient_id IS NULL)"
    )
    quantities_expr = (
        "quantity >= 0 AND consumed_quantity >= 0 AND disposed_quantity >= 0 "
        "AND ROUND(consumed_quantity + disposed_quantity, 2) <= ROUND(quantity, 2)"
    )

    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("inventory_items", recreate="always") as batch_op:
            if "target_type" not in columns:
                batch_op.add_column(
                    sa.Column("target_type", sa.String(length=16), nullable=False, server_default="ingredient")
                )
            if "food_id" not in columns:
                batch_op.add_column(sa.Column("food_id", sa.String(length=64), nullable=True))
            batch_op.alter_column("ingredient_id", existing_type=sa.String(length=64), nullable=True)
            if "fk_inventory_items_food_id_foods" not in foreign_keys:
                batch_op.create_foreign_key(
                    "fk_inventory_items_food_id_foods",
                    "foods",
                    ["food_id"],
                    ["id"],
                    ondelete="CASCADE",
                )
            if "ck_inventory_items_target_xor" not in checks:
                batch_op.create_check_constraint("ck_inventory_items_target_xor", target_xor_expr)
            if "ck_inventory_items_quantities_valid" not in checks:
                batch_op.create_check_constraint("ck_inventory_items_quantities_valid", quantities_expr)
    else:
        if "target_type" not in columns:
            op.add_column(
                "inventory_items",
                sa.Column("target_type", sa.String(length=16), nullable=False, server_default="ingredient"),
            )
        if "food_id" not in columns:
            op.add_column("inventory_items", sa.Column("food_id", sa.String(length=64), nullable=True))
        op.alter_column("inventory_items", "ingredient_id", existing_type=sa.String(length=64), nullable=True)
        if "fk_inventory_items_food_id_foods" not in foreign_keys:
            op.create_foreign_key(
                "fk_inventory_items_food_id_foods",
                "inventory_items",
                "foods",
                ["food_id"],
                ["id"],
                ondelete="CASCADE",
            )
        if "ck_inventory_items_target_xor" not in checks:
            op.create_check_constraint("ck_inventory_items_target_xor", "inventory_items", target_xor_expr)
        if "ck_inventory_items_quantities_valid" not in checks:
            op.create_check_constraint("ck_inventory_items_quantities_valid", "inventory_items", quantities_expr)

    indexes = _table_indexes(bind, "inventory_items")
    if "ix_inventory_items_family_food" not in indexes:
        op.create_index("ix_inventory_items_family_food", "inventory_items", ["family_id", "food_id"], unique=False)
    if "ix_inventory_items_family_target" not in indexes:
        op.create_index(
            "ix_inventory_items_family_target",
            "inventory_items",
            ["family_id", "target_type"],
            unique=False,
        )


def _upgrade_foods(bind: sa.Connection) -> None:
    if not _table_exists(bind, "foods"):
        return

    columns = _table_columns(bind, "foods")
    threshold_expr = "default_low_stock_threshold IS NULL OR default_low_stock_threshold >= 0"

    if bind.dialect.name == "sqlite":
        # Use in-place ALTER TABLE ADD COLUMN on SQLite instead of batch table recreation:
        # recreating foods via DROP TABLE triggers inbound ON DELETE CASCADE / SET NULL on
        # meal_log_foods, food_plan_items, and shopping_list_items when PRAGMA foreign_keys = ON.
        if "default_unit" not in columns:
            op.execute("ALTER TABLE foods ADD COLUMN default_unit VARCHAR(32) NOT NULL DEFAULT ''")
        if "default_storage" not in columns:
            op.execute("ALTER TABLE foods ADD COLUMN default_storage VARCHAR(120) NOT NULL DEFAULT ''")
        if "linked_ingredient_id" not in columns:
            op.execute(
                "ALTER TABLE foods ADD COLUMN linked_ingredient_id VARCHAR(64) "
                "REFERENCES ingredients(id) ON DELETE SET NULL"
            )
        if "default_low_stock_threshold" not in columns:
            op.execute(
                "ALTER TABLE foods ADD COLUMN default_low_stock_threshold NUMERIC(10, 2) "
                f"CHECK ({threshold_expr})"
            )
        if "unit_conversions" not in columns:
            op.execute("ALTER TABLE foods ADD COLUMN unit_conversions JSON NOT NULL DEFAULT '[]'")
    else:
        if "default_unit" not in columns:
            op.add_column("foods", sa.Column("default_unit", sa.String(length=32), nullable=False, server_default=""))
        if "default_storage" not in columns:
            op.add_column("foods", sa.Column("default_storage", sa.String(length=120), nullable=False, server_default=""))
        if "linked_ingredient_id" not in columns:
            op.add_column("foods", sa.Column("linked_ingredient_id", sa.String(length=64), nullable=True))
        if "default_low_stock_threshold" not in columns:
            op.add_column("foods", sa.Column("default_low_stock_threshold", sa.Numeric(10, 2), nullable=True))
        if "unit_conversions" not in columns:
            op.add_column("foods", sa.Column("unit_conversions", sa.JSON(), nullable=True))

    op.execute("UPDATE foods SET unit_conversions = '[]' WHERE unit_conversions IS NULL")
    if "stock_unit" in columns:
        op.execute(
            """
            UPDATE foods
            SET default_unit = TRIM(stock_unit)
            WHERE default_unit = ''
              AND stock_unit IS NOT NULL
              AND TRIM(stock_unit) <> ''
            """
        )
    if "storage_location" in columns:
        op.execute(
            """
            UPDATE foods
            SET default_storage = TRIM(storage_location)
            WHERE default_storage = ''
              AND storage_location IS NOT NULL
              AND TRIM(storage_location) <> ''
            """
        )

    if bind.dialect.name != "sqlite":
        foreign_keys = _table_foreign_keys(bind, "foods")
        checks = _table_check_constraints(bind, "foods")
        # Keep expression server_default so rolling upgrades from older app instances
        # that omit unit_conversions on INSERT INTO foods succeed under MySQL strict mode.
        op.alter_column(
            "foods",
            "unit_conversions",
            existing_type=sa.JSON(),
            nullable=False,
            server_default=sa.text("(JSON_ARRAY())"),
        )
        if "fk_foods_linked_ingredient_id_ingredients" not in foreign_keys:
            op.create_foreign_key(
                "fk_foods_linked_ingredient_id_ingredients",
                "foods",
                "ingredients",
                ["linked_ingredient_id"],
                ["id"],
                ondelete="SET NULL",
            )
        if "ck_foods_default_low_stock_threshold_non_negative" not in checks:
            op.create_check_constraint(
                "ck_foods_default_low_stock_threshold_non_negative",
                "foods",
                threshold_expr,
            )

    indexes = _table_indexes(bind, "foods")
    if "ix_foods_family_linked_ingredient" not in indexes:
        op.create_index(
            "ix_foods_family_linked_ingredient",
            "foods",
            ["family_id", "linked_ingredient_id"],
            unique=False,
        )


def _upgrade_meal_log_record_operations(bind: sa.Connection) -> None:
    if not _table_exists(bind, "meal_log_record_operations"):
        return

    columns = _table_columns(bind, "meal_log_record_operations")
    foreign_keys = _table_foreign_keys(bind, "meal_log_record_operations")

    if bind.dialect.name == "sqlite":
        if "inventory_operation_id" not in columns:
            op.execute(
                "ALTER TABLE meal_log_record_operations ADD COLUMN inventory_operation_id VARCHAR(64) "
                "REFERENCES inventory_operations(id) ON DELETE SET NULL"
            )
        indexes = _table_indexes(bind, "meal_log_record_operations")
        if "ix_meal_log_record_operations_inventory_op" not in indexes:
            op.create_index(
                "ix_meal_log_record_operations_inventory_op",
                "meal_log_record_operations",
                ["inventory_operation_id"],
                unique=False,
            )
    else:
        if "inventory_operation_id" not in columns:
            op.add_column(
                "meal_log_record_operations",
                sa.Column("inventory_operation_id", sa.String(length=64), nullable=True),
            )
        # Create explicit index before FK on MySQL so InnoDB reuses it instead of
        # generating a redundant implicit single-column FK index.
        indexes = _table_indexes(bind, "meal_log_record_operations")
        if "ix_meal_log_record_operations_inventory_op" not in indexes:
            op.create_index(
                "ix_meal_log_record_operations_inventory_op",
                "meal_log_record_operations",
                ["inventory_operation_id"],
                unique=False,
            )
        if "fk_meal_log_record_operations_inventory_op" not in foreign_keys:
            op.create_foreign_key(
                "fk_meal_log_record_operations_inventory_op",
                "meal_log_record_operations",
                "inventory_operations",
                ["inventory_operation_id"],
                ["id"],
                ondelete="SET NULL",
            )


def upgrade() -> None:
    bind = op.get_bind()
    _upgrade_inventory_items(bind)
    _upgrade_foods(bind)
    _upgrade_meal_log_record_operations(bind)
    backfill_food_stock_batches(bind)


def downgrade() -> None:
    bind = op.get_bind()

    # 1. Remove food batches so ingredient_id can safely return to NOT NULL.
    if _table_exists(bind, "inventory_items") and "target_type" in _table_columns(bind, "inventory_items"):
        op.execute("DELETE FROM inventory_items WHERE target_type = 'food' OR ingredient_id IS NULL")

    # 2. Revert meal_log_record_operations.
    if _table_exists(bind, "meal_log_record_operations"):
        columns = _table_columns(bind, "meal_log_record_operations")
        indexes = _table_indexes(bind, "meal_log_record_operations")
        foreign_keys = _table_foreign_keys(bind, "meal_log_record_operations")
        if bind.dialect.name == "sqlite":
            if "ix_meal_log_record_operations_inventory_op" in indexes:
                op.drop_index("ix_meal_log_record_operations_inventory_op", table_name="meal_log_record_operations")
            if "inventory_operation_id" in columns:
                op.execute("ALTER TABLE meal_log_record_operations DROP COLUMN inventory_operation_id")
        else:
            if "fk_meal_log_record_operations_inventory_op" in foreign_keys:
                op.drop_constraint(
                    "fk_meal_log_record_operations_inventory_op",
                    "meal_log_record_operations",
                    type_="foreignkey",
                )
            if "ix_meal_log_record_operations_inventory_op" in indexes:
                op.drop_index("ix_meal_log_record_operations_inventory_op", table_name="meal_log_record_operations")
            if "inventory_operation_id" in columns:
                op.drop_column("meal_log_record_operations", "inventory_operation_id")

    # 3. Revert foods.
    if _table_exists(bind, "foods"):
        columns = _table_columns(bind, "foods")
        indexes = _table_indexes(bind, "foods")
        foreign_keys = _table_foreign_keys(bind, "foods")
        checks = _table_check_constraints(bind, "foods")
        if bind.dialect.name == "sqlite":
            if "ix_foods_family_linked_ingredient" in indexes:
                op.drop_index("ix_foods_family_linked_ingredient", table_name="foods")
            # Drop columns in-place so DROP TABLE foods never cascades inbound child references.
            for column_name in (
                "unit_conversions",
                "default_low_stock_threshold",
                "linked_ingredient_id",
                "default_storage",
                "default_unit",
            ):
                if column_name in columns:
                    op.execute(f"ALTER TABLE foods DROP COLUMN {column_name}")
        else:
            if "ck_foods_default_low_stock_threshold_non_negative" in checks:
                op.drop_constraint("ck_foods_default_low_stock_threshold_non_negative", "foods", type_="check")
            if "fk_foods_linked_ingredient_id_ingredients" in foreign_keys:
                op.drop_constraint("fk_foods_linked_ingredient_id_ingredients", "foods", type_="foreignkey")
            if "ix_foods_family_linked_ingredient" in indexes:
                op.drop_index("ix_foods_family_linked_ingredient", table_name="foods")
            for column_name in (
                "unit_conversions",
                "default_low_stock_threshold",
                "linked_ingredient_id",
                "default_storage",
                "default_unit",
            ):
                if column_name in columns:
                    op.drop_column("foods", column_name)

    # 4. Revert inventory_items.
    if _table_exists(bind, "inventory_items"):
        columns = _table_columns(bind, "inventory_items")
        indexes = _table_indexes(bind, "inventory_items")
        foreign_keys = _table_foreign_keys(bind, "inventory_items")
        checks = _table_check_constraints(bind, "inventory_items")
        if bind.dialect.name == "sqlite":
            if "ix_inventory_items_family_target" in indexes:
                op.drop_index("ix_inventory_items_family_target", table_name="inventory_items")
            if "ix_inventory_items_family_food" in indexes:
                op.drop_index("ix_inventory_items_family_food", table_name="inventory_items")
            with op.batch_alter_table("inventory_items", recreate="always") as batch_op:
                if "ck_inventory_items_quantities_valid" in checks:
                    batch_op.drop_constraint("ck_inventory_items_quantities_valid", type_="check")
                if "ck_inventory_items_target_xor" in checks:
                    batch_op.drop_constraint("ck_inventory_items_target_xor", type_="check")
                if "fk_inventory_items_food_id_foods" in foreign_keys:
                    batch_op.drop_constraint("fk_inventory_items_food_id_foods", type_="foreignkey")
                batch_op.alter_column("ingredient_id", existing_type=sa.String(length=64), nullable=False)
                if "food_id" in columns:
                    batch_op.drop_column("food_id")
                if "target_type" in columns:
                    batch_op.drop_column("target_type")
        else:
            if "ck_inventory_items_quantities_valid" in checks:
                op.drop_constraint("ck_inventory_items_quantities_valid", "inventory_items", type_="check")
            if "ck_inventory_items_target_xor" in checks:
                op.drop_constraint("ck_inventory_items_target_xor", "inventory_items", type_="check")
            if "fk_inventory_items_food_id_foods" in foreign_keys:
                op.drop_constraint("fk_inventory_items_food_id_foods", "inventory_items", type_="foreignkey")
            if "ix_inventory_items_family_target" in indexes:
                op.drop_index("ix_inventory_items_family_target", table_name="inventory_items")
            if "ix_inventory_items_family_food" in indexes:
                op.drop_index("ix_inventory_items_family_food", table_name="inventory_items")
            op.alter_column("inventory_items", "ingredient_id", existing_type=sa.String(length=64), nullable=False)
            if "food_id" in columns:
                op.drop_column("inventory_items", "food_id")
            if "target_type" in columns:
                op.drop_column("inventory_items", "target_type")
