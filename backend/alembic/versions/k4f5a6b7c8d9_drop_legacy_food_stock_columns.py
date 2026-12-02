"""Drop legacy inline stock columns from foods after unified InventoryItem cutover (PR-M2-03).

Revision ID: k4f5a6b7c8d9
Revises: j3e4f5a6b7c8
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from typing import Any

from alembic import op
import sqlalchemy as sa


revision = "k4f5a6b7c8d9"
down_revision = "j3e4f5a6b7c8"
branch_labels = None
depends_on = None

LEGACY_FOOD_STOCK_COLUMNS = (
    "stock_quantity",
    "stock_unit",
    "expiry_date",
    "storage_location",
    "inventory_last_confirmed_at",
    "inventory_last_confirmed_by",
    "inventory_confirmation_source",
)
LEGACY_CONFIRMED_BY_FK = "fk_foods_inventory_last_confirmed_by_users"
QUANTITY_QUANTUM = Decimal("0.01")


def _table_exists(bind: sa.Connection, table_name: str) -> bool:
    return table_name in set(sa.inspect(bind).get_table_names())


def _table_columns(bind: sa.Connection, table_name: str) -> set[str]:
    if not _table_exists(bind, table_name):
        return set()
    return {col["name"] for col in sa.inspect(bind).get_columns(table_name)}


def _find_confirmed_by_fk_names(bind: sa.Connection) -> list[str]:
    if not _table_exists(bind, "foods"):
        return []
    names: list[str] = []
    for fk in sa.inspect(bind).get_foreign_keys("foods"):
        constrained = set(fk.get("constrained_columns") or [])
        name = fk.get("name")
        if "inventory_last_confirmed_by" in constrained and name:
            names.append(str(name))
    return names


def _quantize(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(QUANTITY_QUANTUM, rounding=ROUND_HALF_UP)


def _coerce_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    raw = str(value).strip().replace("Z", "+00:00")
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _as_aware_dt(value: Any) -> datetime:
    parsed = _coerce_datetime(value)
    return parsed if parsed is not None else datetime.min.replace(tzinfo=timezone.utc)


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


def _backfill_legacy_columns_for_downgrade(bind: sa.Connection) -> None:
    """Restore legacy inline stock columns from default_unit/default_storage and active food batches."""
    if not _table_exists(bind, "foods"):
        return

    bind.execute(
        sa.text(
            """
            UPDATE foods
            SET stock_unit = COALESCE(default_unit, ''),
                storage_location = COALESCE(default_storage, '')
            """
        )
    )
    if not _table_exists(bind, "inventory_items"):
        return

    rows = bind.execute(
        sa.text(
            """
            SELECT
                id,
                food_id,
                quantity,
                consumed_quantity,
                disposed_quantity,
                unit,
                expiry_date,
                storage_location,
                last_confirmed_at,
                last_confirmed_by,
                last_confirmation_source,
                purchase_date,
                created_at
            FROM inventory_items
            WHERE target_type = 'food'
              AND food_id IS NOT NULL
            ORDER BY food_id ASC, id ASC
            """
        )
    ).mappings().all()

    by_food: dict[str, list[Any]] = {}
    for row in rows:
        by_food.setdefault(str(row["food_id"]), []).append(row)

    foods_table = sa.table(
        "foods",
        sa.column("id", sa.String(64)),
        sa.column("stock_quantity", sa.Numeric(10, 2)),
        sa.column("stock_unit", sa.String(32)),
        sa.column("expiry_date", sa.Date()),
        sa.column("storage_location", sa.String(120)),
        sa.column("inventory_last_confirmed_at", sa.DateTime(timezone=True)),
        sa.column("inventory_last_confirmed_by", sa.String(64)),
        sa.column("inventory_confirmation_source", sa.String(32)),
    )

    food_meta_rows = bind.execute(
        sa.text("SELECT id, default_unit, unit_conversions FROM foods")
    ).mappings().all()
    food_default_unit: dict[str, str] = {}
    food_conversions: dict[str, dict[str, Decimal]] = {}
    for meta in food_meta_rows:
        fid = str(meta["id"])
        default_unit = str(meta["default_unit"] or "").strip()
        food_default_unit[fid] = default_unit
        raw_conv = meta["unit_conversions"]
        if isinstance(raw_conv, str):
            try:
                raw_conv = json.loads(raw_conv)
            except ValueError:
                raw_conv = []
        ratio_map: dict[str, Decimal] = {}
        if isinstance(raw_conv, list):
            for entry in raw_conv:
                if isinstance(entry, dict):
                    u = str(entry.get("unit") or "").strip()
                    r = entry.get("ratio_to_default")
                    if u and r is not None:
                        try:
                            dec_r = Decimal(str(r))
                            if dec_r > 0:
                                ratio_map[u] = dec_r
                        except Exception:
                            pass
        food_conversions[fid] = ratio_map

    for food_id, batches in by_food.items():
        canonical_unit = food_default_unit.get(food_id, "")
        ratio_map = food_conversions.get(food_id, {})
        active: list[tuple[Any, Decimal]] = []
        for batch in batches:
            rem = _quantize(
                Decimal(str(batch["quantity"] or 0))
                - Decimal(str(batch["consumed_quantity"] or 0))
                - Decimal(str(batch["disposed_quantity"] or 0))
            )
            if rem > 0:
                batch_unit = str(batch["unit"] or "").strip()
                if canonical_unit and batch_unit and batch_unit != canonical_unit and batch_unit in ratio_map:
                    rem_in_default = _quantize(rem * ratio_map[batch_unit])
                else:
                    rem_in_default = rem
                active.append((batch, rem_in_default))

        total_qty = sum((rem for _, rem in active), Decimal("0.00"))
        active_expiries = [
            dt for batch, _ in active if (dt := _coerce_date(batch["expiry_date"])) is not None
        ]
        earliest_expiry = min(active_expiries) if active_expiries else None

        unit_val: str | None = canonical_unit or None
        storage_val: str | None = None
        if active:
            newest = max(
                active,
                key=lambda entry: (_as_aware_dt(entry[0]["created_at"]), str(entry[0]["id"])),
            )[0]
            if unit_val is None and str(newest["unit"] or "").strip():
                unit_val = str(newest["unit"]).strip()
            if str(newest["storage_location"] or "").strip():
                storage_val = str(newest["storage_location"]).strip()

        confirmed_candidates = [batch for batch, _ in active if batch["last_confirmed_at"] is not None]
        if not confirmed_candidates:
            confirmed_candidates = [batch for batch in batches if batch["last_confirmed_at"] is not None]
        latest_confirmed = (
            max(
                confirmed_candidates,
                key=lambda batch: (_as_aware_dt(batch["last_confirmed_at"]), str(batch["id"])),
            )
            if confirmed_candidates
            else None
        )

        values: dict[str, Any] = {
            "stock_quantity": _quantize(total_qty),
            "expiry_date": earliest_expiry,
            "inventory_last_confirmed_at": (
                _coerce_datetime(latest_confirmed["last_confirmed_at"]) if latest_confirmed else None
            ),
            "inventory_last_confirmed_by": latest_confirmed["last_confirmed_by"] if latest_confirmed else None,
            "inventory_confirmation_source": (
                latest_confirmed["last_confirmation_source"] if latest_confirmed else None
            ),
        }
        if unit_val is not None:
            values["stock_unit"] = unit_val
        if storage_val is not None:
            values["storage_location"] = storage_val

        bind.execute(foods_table.update().where(foods_table.c.id == food_id).values(**values))


def upgrade() -> None:
    bind = op.get_bind()
    if not _table_exists(bind, "foods"):
        return

    existing_columns = _table_columns(bind, "foods")
    columns_to_drop = [col for col in LEGACY_FOOD_STOCK_COLUMNS if col in existing_columns]
    if not columns_to_drop:
        return

    fk_names = _find_confirmed_by_fk_names(bind)
    if bind.dialect.name == "sqlite":
        # Prefer in-place ALTER TABLE DROP COLUMN on SQLite so DROP TABLE foods
        # never triggers inbound ON DELETE CASCADE/RESTRICT on child tables when
        # PRAGMA foreign_keys = ON. Fall back to batch recreation only if an older
        # schema attached a table-level FK to inventory_last_confirmed_by.
        remaining_cols = list(columns_to_drop)
        for col in list(remaining_cols):
            try:
                op.execute(f"ALTER TABLE foods DROP COLUMN {col}")
                remaining_cols.remove(col)
            except sa.exc.OperationalError:
                pass
        if remaining_cols:
            with op.batch_alter_table("foods", recreate="always") as batch_op:
                for fk_name in fk_names:
                    batch_op.drop_constraint(fk_name, type_="foreignkey")
                for col in remaining_cols:
                    batch_op.drop_column(col)
    else:
        for fk_name in fk_names:
            op.drop_constraint(fk_name, "foods", type_="foreignkey")
        for col in columns_to_drop:
            op.drop_column("foods", col)


def downgrade() -> None:
    bind = op.get_bind()
    if not _table_exists(bind, "foods"):
        return

    existing_columns = _table_columns(bind, "foods")
    if bind.dialect.name == "sqlite":
        # Add columns in-place with inline FK on SQLite to avoid recreating foods
        # while child tables hold inbound FKs.
        sqlite_ddl = [
            ("expiry_date", "ALTER TABLE foods ADD COLUMN expiry_date DATE"),
            ("stock_quantity", "ALTER TABLE foods ADD COLUMN stock_quantity NUMERIC(10, 2)"),
            ("stock_unit", "ALTER TABLE foods ADD COLUMN stock_unit VARCHAR(32) NOT NULL DEFAULT ''"),
            ("storage_location", "ALTER TABLE foods ADD COLUMN storage_location VARCHAR(120) NOT NULL DEFAULT ''"),
            ("inventory_last_confirmed_at", "ALTER TABLE foods ADD COLUMN inventory_last_confirmed_at DATETIME"),
            (
                "inventory_last_confirmed_by",
                "ALTER TABLE foods ADD COLUMN inventory_last_confirmed_by VARCHAR(64) REFERENCES users(id) ON DELETE SET NULL",
            ),
            ("inventory_confirmation_source", "ALTER TABLE foods ADD COLUMN inventory_confirmation_source VARCHAR(32)"),
        ]
        for col_name, ddl in sqlite_ddl:
            if col_name not in existing_columns:
                op.execute(ddl)
    else:
        column_specs: list[tuple[str, sa.Column[Any]]] = [
            ("expiry_date", sa.Column("expiry_date", sa.Date(), nullable=True)),
            ("stock_quantity", sa.Column("stock_quantity", sa.Numeric(10, 2), nullable=True)),
            ("stock_unit", sa.Column("stock_unit", sa.String(32), nullable=False, server_default="")),
            ("storage_location", sa.Column("storage_location", sa.String(120), nullable=False, server_default="")),
            (
                "inventory_last_confirmed_at",
                sa.Column("inventory_last_confirmed_at", sa.DateTime(timezone=True), nullable=True),
            ),
            (
                "inventory_last_confirmed_by",
                sa.Column("inventory_last_confirmed_by", sa.String(64), nullable=True),
            ),
            (
                "inventory_confirmation_source",
                sa.Column("inventory_confirmation_source", sa.String(32), nullable=True),
            ),
        ]
        for col_name, col in column_specs:
            if col_name not in existing_columns:
                op.add_column("foods", col)
        if not _find_confirmed_by_fk_names(bind):
            op.create_foreign_key(
                LEGACY_CONFIRMED_BY_FK,
                "foods",
                "users",
                ["inventory_last_confirmed_by"],
                ["id"],
                ondelete="SET NULL",
            )

    _backfill_legacy_columns_for_downgrade(bind)
