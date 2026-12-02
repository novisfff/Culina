"""Drop legacy inline stock columns from foods after unified InventoryItem cutover (PR-M2-03).

Contract migration note (Expand -> Switch -> Contract):
Run this migration only after all application instances have completed the M2-02 Switch cutover
(so no legacy writer mutates `foods.stock_*` concurrently with MySQL DDL implicit commits).

Revision ID: k4f5a6b7c8d9
Revises: j3e4f5a6b7c8
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import re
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
MAX_LEGACY_STOCK_QUANTITY = Decimal("99999999.99")
READY_LIKE_FOOD_TYPES = ("readyMade", "instant", "packaged")
CHINA_TZ = timezone(timedelta(hours=8))
SQLITE_TABLE_LEVEL_FK_RE = re.compile(
    r"FOREIGN\s+KEY\s*\([^)]*\binventory_last_confirmed_by\b[^)]*\)",
    re.IGNORECASE,
)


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


def _has_unnamed_confirmed_by_fk(bind: sa.Connection) -> bool:
    if not _table_exists(bind, "foods"):
        return False
    for fk in sa.inspect(bind).get_foreign_keys("foods"):
        constrained = set(fk.get("constrained_columns") or [])
        if "inventory_last_confirmed_by" in constrained and not fk.get("name"):
            return True
    return False


def _sqlite_dbapi_in_transaction(bind: sa.Connection) -> bool:
    try:
        dbapi_conn = bind.connection.dbapi_connection
    except Exception:  # noqa: BLE001
        return bool(bind.in_transaction())
    return bool(getattr(dbapi_conn, "in_transaction", False))


def _sqlite_end_tx(bind: sa.Connection, *, caller_opened_tx: bool, commit: bool) -> None:
    """Commit or roll back SQLite's active DBAPI transaction cleanly so PRAGMA foreign_keys takes effect."""
    if not caller_opened_tx:
        if bind.in_transaction():
            if commit:
                bind.commit()
            else:
                bind.rollback()
        return
    try:
        dbapi_conn = bind.connection.dbapi_connection
    except Exception:  # noqa: BLE001
        dbapi_conn = None
    if dbapi_conn is not None and getattr(dbapi_conn, "in_transaction", False):
        if commit:
            dbapi_conn.commit()
        else:
            dbapi_conn.rollback()


def _sqlite_requires_foods_rebuild(bind: sa.Connection, columns_to_drop: list[str]) -> bool:
    """Detect before any DDL whether dropping legacy food columns requires SQLite table recreation."""
    if "inventory_last_confirmed_by" not in columns_to_drop:
        return False
    ddl = bind.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'foods'")
    ).scalar()
    if isinstance(ddl, str) and SQLITE_TABLE_LEVEL_FK_RE.search(ddl):
        return True
    # Also conservatively check reflected FKs on any dropped column if unnamed/named constraint exists
    # and the DDL does not clearly use inline column REFERENCES only.
    for fk in sa.inspect(bind).get_foreign_keys("foods"):
        constrained = set(fk.get("constrained_columns") or [])
        if constrained & set(columns_to_drop):
            if fk.get("name"):
                return True
            if isinstance(ddl, str) and re.search(r"FOREIGN\s+KEY\s*\(", ddl, re.IGNORECASE):
                return True
    return False


def _quantize(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(QUANTITY_QUANTUM, rounding=ROUND_HALF_UP)


def _deterministic_food_batch_id(food_id: str) -> str:
    candidate = f"inv-food-{food_id}"
    if len(candidate) <= 64:
        return candidate
    digest = hashlib.sha256(food_id.encode("utf-8")).hexdigest()[:32]
    return f"inv-food-{digest}"


def _coerce_datetime_utc(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    raw = str(value).strip().replace("Z", "+00:00")
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    aware = parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
    return aware.astimezone(timezone.utc)


def _bind_datetime(bind: sa.Connection, value: datetime | None) -> datetime | None:
    if value is None:
        return None
    utc_dt = value.astimezone(timezone.utc)
    if bind.dialect.name == "sqlite":
        # SQLite DateTime bind strips tzinfo without converting; bind naive UTC so reads as UTC match exactly.
        return utc_dt.replace(tzinfo=None)
    return utc_dt


def _as_aware_dt(value: Any) -> datetime:
    parsed = _coerce_datetime_utc(value)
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


def _parse_unit_conversion_map(raw_conv: Any) -> dict[str, Decimal]:
    if isinstance(raw_conv, str):
        try:
            raw_conv = json.loads(raw_conv)
        except ValueError:
            raw_conv = []
    ratio_map: dict[str, Decimal] = {}
    if isinstance(raw_conv, list):
        for entry in raw_conv:
            if isinstance(entry, dict):
                unit = str(entry.get("unit") or "").strip()
                ratio = entry.get("ratio_to_default")
                if unit and ratio is not None:
                    try:
                        dec_r = Decimal(str(ratio))
                        if dec_r > 0:
                            ratio_map[unit] = dec_r
                    except (InvalidOperation, ValueError):
                        pass
    return ratio_map


def _convert_unit_strict(
    quantity: Decimal,
    *,
    from_unit: str,
    to_unit: str,
    default_unit: str,
    ratio_map: dict[str, Decimal],
) -> Decimal | None:
    src = from_unit.strip()
    dst = to_unit.strip()
    if not src or not dst or src == dst:
        return _quantize(quantity)
    # Normalize src -> default_unit
    if src == default_unit:
        in_default = quantity
    elif src in ratio_map:
        in_default = quantity * ratio_map[src]
    else:
        return None
    # Normalize default_unit -> dst
    if dst == default_unit:
        return _quantize(in_default)
    if dst in ratio_map and ratio_map[dst] > 0:
        return _quantize(in_default / ratio_map[dst])
    return None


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


def _assert_no_cross_family_food_batches(bind: sa.Connection) -> None:
    """Fail closed before any DDL if any food inventory batch belongs to a different family than its Food."""
    if not _table_exists(bind, "foods") or not _table_exists(bind, "inventory_items"):
        return
    mismatches = bind.execute(
        sa.text(
            """
            SELECT ii.id, ii.family_id AS item_family_id, ii.food_id, f.family_id AS food_family_id
            FROM inventory_items ii
            JOIN foods f ON f.id = ii.food_id
            WHERE ii.target_type = 'food'
              AND ii.food_id IS NOT NULL
              AND ii.family_id != f.family_id
            ORDER BY ii.id ASC
            """
        )
    ).mappings().all()
    if mismatches:
        details = ", ".join(
            f"inventory_item={row['id']} (item_family={row['item_family_id']}, food={row['food_id']}, food_family={row['food_family_id']})"
            for row in mismatches[:10]
        )
        raise RuntimeError(
            f"Aborting migration k4f5a6b7c8d9: found {len(mismatches)} cross-family food inventory_items ({details})"
        )


def _reconcile_legacy_food_stock_before_drop(bind: sa.Connection, existing_columns: set[str]) -> set[tuple[str, str]]:
    """Final pre-drop catch-up sync for any legacy inline food stock writes made after M2-01 backfill.

    Preserves:
    1. Ready-like foods with non-negative stock_quantity (including explicit 0) that have zero inventory_items rows.
    2. Ready-like foods whose ONLY inventory_items row is the untouched M2-01 deterministic backfill row
       (no consumption/disposal, row_version == 1, no inventory_operation_lines) whose inline legacy stock
       changed (or was explicitly cleared to NULL) during the rolling upgrade window.
    Multi-batch or ledger-touched foods treat inventory_items as authoritative and are left untouched.
    Fails closed before any DML/DDL if legacy stock_unit cannot convert to food.default_unit.
    """
    required_legacy = {"stock_quantity", "stock_unit", "expiry_date", "storage_location"}
    if not required_legacy.issubset(existing_columns) or not _table_exists(bind, "inventory_items"):
        return set()

    def _opt(col: str) -> str:
        return col if col in existing_columns else f"NULL AS {col}"

    lock_clause = " FOR UPDATE" if bind.dialect.name != "sqlite" else ""
    food_rows = bind.execute(
        sa.text(
            f"""
            SELECT
                id,
                family_id,
                type,
                stock_quantity,
                stock_unit,
                {_opt('default_unit')},
                storage_location,
                {_opt('default_storage')},
                expiry_date,
                {_opt('default_low_stock_threshold')},
                {_opt('unit_conversions')},
                {_opt('inventory_last_confirmed_at')},
                {_opt('inventory_last_confirmed_by')},
                {_opt('inventory_confirmation_source')},
                {_opt('created_at')},
                {_opt('updated_at')},
                {_opt('created_by')},
                {_opt('updated_by')}
            FROM foods
            WHERE type IN ('readyMade', 'instant', 'packaged')
            ORDER BY family_id ASC, id ASC{lock_clause}
            """
        )
    ).mappings().all()
    if not food_rows:
        return set()

    existing_batches = bind.execute(
        sa.text(
            f"""
            SELECT
                id,
                family_id,
                food_id,
                quantity,
                consumed_quantity,
                disposed_quantity,
                unit,
                expiry_date,
                storage_location,
                row_version,
                last_confirmed_at,
                last_confirmed_by,
                last_confirmation_source
            FROM inventory_items
            WHERE target_type = 'food'
              AND food_id IS NOT NULL
            ORDER BY family_id ASC, food_id ASC, id ASC{lock_clause}
            """
        )
    ).mappings().all()
    batches_by_key: dict[tuple[str, str], list[Any]] = {}
    for row in existing_batches:
        batches_by_key.setdefault((str(row["family_id"]), str(row["food_id"])), []).append(row)

    referenced_item_ids: set[str] = set()
    if _table_exists(bind, "inventory_operation_lines"):
        referenced_item_ids = {
            str(row[0])
            for row in bind.execute(
                sa.text(
                    """
                    SELECT DISTINCT entity_id
                    FROM inventory_operation_lines
                    WHERE LOWER(entity_type) = 'inventory_item'
                    """
                )
            ).all()
        }

    # Pre-validate unit convertibility BEFORE any DML or DDL so incompatible legacy stock fails closed cleanly.
    unit_errors: list[str] = []
    for food in food_rows:
        family_id = str(food["family_id"])
        food_id = str(food["id"])
        key = (family_id, food_id)
        batches = batches_by_key.get(key, [])
        raw_qty = food["stock_quantity"]
        if raw_qty is None:
            continue
        legacy_qty = _quantize(raw_qty)
        if legacy_qty <= Decimal("0.00"):
            continue
        default_unit = str(food["default_unit"] or "").strip()
        legacy_unit = str(food["stock_unit"] or "").strip()
        ratio_map = _parse_unit_conversion_map(food["unit_conversions"])
        det_id = _deterministic_food_batch_id(food_id)
        will_reconcile_untouched = (
            len(batches) == 1
            and str(batches[0]["id"]) == det_id
            and _quantize(batches[0]["consumed_quantity"] or 0) == Decimal("0.00")
            and _quantize(batches[0]["disposed_quantity"] or 0) == Decimal("0.00")
            and int(batches[0]["row_version"] or 1) == 1
            and str(batches[0]["id"]) not in referenced_item_ids
        )
        if not batches or will_reconcile_untouched:
            if default_unit and legacy_unit and legacy_unit != default_unit:
                converted = _convert_unit_strict(
                    legacy_qty,
                    from_unit=legacy_unit,
                    to_unit=default_unit,
                    default_unit=default_unit,
                    ratio_map=ratio_map,
                )
                if converted is None:
                    unit_errors.append(
                        f"food={food_id} legacy stock_unit '{legacy_unit}' cannot convert to default_unit '{default_unit}'"
                    )
        # Also reject pre-existing positive food batches whose unit cannot convert to food.default_unit.
        for batch in batches:
            rem = _quantize(
                Decimal(str(batch["quantity"] or 0))
                - Decimal(str(batch["consumed_quantity"] or 0))
                - Decimal(str(batch["disposed_quantity"] or 0))
            )
            batch_unit = str(batch["unit"] or "").strip()
            if rem > 0 and default_unit and batch_unit and batch_unit != default_unit:
                if (
                    _convert_unit_strict(
                        rem,
                        from_unit=batch_unit,
                        to_unit=default_unit,
                        default_unit=default_unit,
                        ratio_map=ratio_map,
                    )
                    is None
                ):
                    unit_errors.append(
                        f"food={food_id} batch={batch['id']} unit '{batch_unit}' cannot convert to default_unit '{default_unit}'"
                    )
    if unit_errors:
        raise RuntimeError(
            "Aborting upgrade k4f5a6b7c8d9 before DDL due to unconvertible food stock units: "
            + "; ".join(unit_errors[:10])
        )

    now = datetime.now(timezone.utc)
    inv_table = _inventory_items_table()
    foods_default_unit_table = sa.table(
        "foods",
        sa.column("id", sa.String(64)),
        sa.column("family_id", sa.String(64)),
        sa.column("default_unit", sa.String(32)),
    )
    expected_reconciled: dict[tuple[str, str], tuple[Decimal, datetime | None, Any, Any]] = {}
    expected_deleted: set[tuple[str, str]] = set()
    touched_keys: set[tuple[str, str]] = set()

    for food in food_rows:
        family_id = str(food["family_id"])
        food_id = str(food["id"])
        key = (family_id, food_id)
        batches = batches_by_key.get(key, [])
        raw_qty = food["stock_quantity"]
        det_id = _deterministic_food_batch_id(food_id)

        if raw_qty is None:
            # If the ONLY batch is an untouched M2-01 deterministic backfill row and legacy stock_quantity
            # was subsequently cleared to NULL, delete the stale backfill batch so cleared stock isn't resurrected.
            if len(batches) == 1:
                only = batches[0]
                only_id = str(only["id"])
                if (
                    only_id == det_id
                    and _quantize(only["consumed_quantity"] or 0) == Decimal("0.00")
                    and _quantize(only["disposed_quantity"] or 0) == Decimal("0.00")
                    and int(only["row_version"] or 1) == 1
                    and only_id not in referenced_item_ids
                ):
                    bind.execute(
                        inv_table.delete().where(
                            inv_table.c.id == only_id,
                            inv_table.c.family_id == family_id,
                        )
                    )
                    expected_deleted.add(key)
                    touched_keys.add(key)
            continue

        legacy_qty = _quantize(raw_qty)
        if legacy_qty < Decimal("0.00"):
            continue
        confirm_at = _coerce_datetime_utc(food["inventory_last_confirmed_at"])
        confirm_by = food["inventory_last_confirmed_by"]
        confirm_source = food["inventory_confirmation_source"]

        default_unit = str(food["default_unit"] or "").strip()
        legacy_unit = str(food["stock_unit"] or "").strip()
        ratio_map = _parse_unit_conversion_map(food["unit_conversions"])
        canonical_unit = (default_unit or legacy_unit or "份")[:32]
        legacy_expiry = _coerce_date(food["expiry_date"]) if legacy_qty > 0 else None
        legacy_storage = (
            str(food["storage_location"] or "").strip() or str(food["default_storage"] or "").strip()
        )[:120]
        status_value = "FROZEN" if legacy_storage == "冷冻" else "FRESH"
        created_at = _coerce_datetime_utc(food["created_at"]) or now
        updated_at = _coerce_datetime_utc(food["updated_at"]) or created_at
        purchase_date = _coerce_date(updated_at) or _coerce_date(created_at) or now.date()
        low_stock_threshold = (
            _quantize(food["default_low_stock_threshold"])
            if food["default_low_stock_threshold"] is not None
            else Decimal("0.00")
        )

        if not batches:
            target_qty = legacy_qty
            if legacy_qty > 0 and legacy_unit and canonical_unit and legacy_unit != canonical_unit:
                converted = _convert_unit_strict(
                    legacy_qty,
                    from_unit=legacy_unit,
                    to_unit=canonical_unit,
                    default_unit=default_unit or canonical_unit,
                    ratio_map=ratio_map,
                )
                assert converted is not None
                target_qty = converted
            if not default_unit and legacy_unit and "default_unit" in existing_columns:
                bind.execute(
                    foods_default_unit_table.update()
                    .where(
                        foods_default_unit_table.c.id == food_id,
                        foods_default_unit_table.c.family_id == family_id,
                    )
                    .values(default_unit=legacy_unit[:32])
                )
            bind.execute(
                inv_table.insert().values(
                    id=det_id,
                    family_id=family_id,
                    target_type="food",
                    ingredient_id=None,
                    food_id=food_id,
                    quantity=target_qty,
                    consumed_quantity=Decimal("0.00"),
                    disposed_quantity=Decimal("0.00"),
                    unit=canonical_unit,
                    entered_quantity=legacy_qty,
                    entered_unit=(legacy_unit or canonical_unit)[:32],
                    status=status_value,
                    purchase_date=purchase_date,
                    expiry_date=legacy_expiry,
                    storage_location=legacy_storage,
                    notes="",
                    low_stock_threshold=low_stock_threshold,
                    row_version=1,
                    expiry_alert_snoozed_until=None,
                    expiry_reviewed_at=None,
                    expiry_reviewed_by=None,
                    last_confirmed_at=_bind_datetime(bind, confirm_at),
                    last_confirmed_by=confirm_by,
                    last_confirmation_source=confirm_source,
                    created_at=_bind_datetime(bind, created_at),
                    updated_at=_bind_datetime(bind, updated_at),
                    created_by=food["created_by"],
                    updated_by=food["updated_by"],
                )
            )
            expected_reconciled[key] = (target_qty, confirm_at, confirm_by, confirm_source)
            touched_keys.add(key)
            continue

        # Single untouched M2-01 deterministic backfill row: reconcile late legacy inline writes.
        if len(batches) == 1:
            only = batches[0]
            only_id = str(only["id"])
            if (
                only_id == det_id
                and _quantize(only["consumed_quantity"] or 0) == Decimal("0.00")
                and _quantize(only["disposed_quantity"] or 0) == Decimal("0.00")
                and int(only["row_version"] or 1) == 1
                and only_id not in referenced_item_ids
            ):
                batch_unit = str(only["unit"] or "").strip() or canonical_unit
                target_unit = default_unit or batch_unit
                target_qty = legacy_qty
                if legacy_qty > 0 and legacy_unit and target_unit and legacy_unit != target_unit:
                    converted = _convert_unit_strict(
                        legacy_qty,
                        from_unit=legacy_unit,
                        to_unit=target_unit,
                        default_unit=default_unit or target_unit,
                        ratio_map=ratio_map,
                    )
                    if converted is not None:
                        target_qty = converted
                    elif not default_unit:
                        target_unit = legacy_unit[:32]

                if not default_unit and target_unit and "default_unit" in existing_columns:
                    bind.execute(
                        foods_default_unit_table.update()
                        .where(
                            foods_default_unit_table.c.id == food_id,
                            foods_default_unit_table.c.family_id == family_id,
                        )
                        .values(default_unit=target_unit[:32])
                    )

                batch_qty = _quantize(only["quantity"] or 0)
                batch_expiry = _coerce_date(only["expiry_date"])
                batch_storage = str(only["storage_location"] or "").strip()
                batch_confirm_at = _coerce_datetime_utc(only["last_confirmed_at"])
                batch_confirm_by = only["last_confirmed_by"]
                batch_confirm_source = only["last_confirmation_source"]
                resolved_confirm_at = confirm_at if confirm_at is not None else batch_confirm_at
                resolved_confirm_by = confirm_by if confirm_at is not None else batch_confirm_by
                resolved_confirm_source = (
                    confirm_source if confirm_at is not None else batch_confirm_source
                )

                needs_update = (
                    batch_qty != target_qty
                    or batch_unit != target_unit
                    or (legacy_qty > 0 and batch_expiry != legacy_expiry)
                    or (legacy_qty > 0 and legacy_storage and batch_storage != legacy_storage)
                    or resolved_confirm_at != batch_confirm_at
                    or resolved_confirm_by != batch_confirm_by
                    or resolved_confirm_source != batch_confirm_source
                )
                if needs_update:
                    update_values: dict[str, Any] = {
                        "quantity": target_qty,
                        "unit": target_unit,
                        "entered_quantity": legacy_qty,
                        "entered_unit": (legacy_unit or target_unit)[:32],
                        "expiry_date": legacy_expiry,
                        "last_confirmed_at": _bind_datetime(bind, resolved_confirm_at),
                        "last_confirmed_by": resolved_confirm_by,
                        "last_confirmation_source": resolved_confirm_source,
                        "updated_at": _bind_datetime(bind, updated_at),
                    }
                    if legacy_qty > 0 and legacy_storage:
                        update_values["storage_location"] = legacy_storage
                        update_values["status"] = status_value
                    bind.execute(
                        inv_table.update()
                        .where(
                            inv_table.c.id == only_id,
                            inv_table.c.family_id == family_id,
                        )
                        .values(**update_values)
                    )
                    expected_reconciled[key] = (
                        target_qty,
                        resolved_confirm_at,
                        resolved_confirm_by,
                        resolved_confirm_source,
                    )
                    touched_keys.add(key)

    # Conservation verification for every food created/reconciled/deleted above before any destructive DDL.
    if expected_reconciled or expected_deleted:
        verify_rows = bind.execute(
            sa.text(
                """
                SELECT family_id, food_id, quantity, consumed_quantity, disposed_quantity,
                       last_confirmed_at, last_confirmed_by, last_confirmation_source
                FROM inventory_items
                WHERE target_type = 'food'
                  AND food_id IS NOT NULL
                """
            )
        ).mappings().all()
        actual_qty: dict[tuple[str, str], Decimal] = {}
        actual_confirm: dict[tuple[str, str], tuple[datetime | None, Any, Any]] = {}
        actual_keys: set[tuple[str, str]] = set()
        for row in verify_rows:
            k = (str(row["family_id"]), str(row["food_id"]))
            actual_keys.add(k)
            if k not in expected_reconciled:
                continue
            rem = _quantize(
                Decimal(str(row["quantity"] or 0))
                - Decimal(str(row["consumed_quantity"] or 0))
                - Decimal(str(row["disposed_quantity"] or 0))
            )
            actual_qty[k] = _quantize(actual_qty.get(k, Decimal("0.00")) + rem)
            dt = _coerce_datetime_utc(row["last_confirmed_at"])
            prev = actual_confirm.get(k)
            if dt is not None and (prev is None or prev[0] is None or dt >= prev[0]):
                actual_confirm[k] = (dt, row["last_confirmed_by"], row["last_confirmation_source"])

        for k in expected_deleted:
            if k in actual_keys:
                raise RuntimeError(
                    f"Pre-drop deletion verification failed for cleared food={k[1]} family={k[0]}"
                )

        for k, (exp_qty, exp_confirm_at, exp_confirm_by, exp_confirm_source) in expected_reconciled.items():
            got_qty = actual_qty.get(k)
            if got_qty != exp_qty:
                raise RuntimeError(
                    f"Pre-drop conservation mismatch for food={k[1]} family={k[0]}: expected {exp_qty}, got {got_qty}"
                )
            if exp_confirm_at is not None:
                got_confirm = actual_confirm.get(k)
                if got_confirm is None or got_confirm[0] is None:
                    raise RuntimeError(
                        f"Pre-drop confirmation mismatch for food={k[1]} family={k[0]}: lost last_confirmed_at"
                    )
                if got_confirm[1] != exp_confirm_by or got_confirm[2] != exp_confirm_source:
                    raise RuntimeError(
                        f"Pre-drop confirmation metadata mismatch for food={k[1]} family={k[0]}"
                    )

    return touched_keys


def _plan_downgrade_backfill(bind: sa.Connection) -> list[tuple[str, str, dict[str, Any]]]:
    """Validate and compute every food's downgrade backfill BEFORE executing any DDL."""
    if not _table_exists(bind, "foods") or not _table_exists(bind, "inventory_items"):
        return []

    food_meta_rows = bind.execute(
        sa.text("SELECT id, family_id, default_unit, default_storage, unit_conversions FROM foods")
    ).mappings().all()
    food_meta_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for meta in food_meta_rows:
        key = (str(meta["family_id"]), str(meta["id"]))
        food_meta_by_key[key] = {
            "default_unit": str(meta["default_unit"] or "").strip(),
            "default_storage": str(meta["default_storage"] or "").strip(),
            "ratio_map": _parse_unit_conversion_map(meta["unit_conversions"]),
        }

    batch_rows = bind.execute(
        sa.text(
            """
            SELECT
                id,
                family_id,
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
            ORDER BY family_id ASC, food_id ASC, id ASC
            """
        )
    ).mappings().all()

    by_key: dict[tuple[str, str], list[Any]] = {}
    for row in batch_rows:
        key = (str(row["family_id"]), str(row["food_id"]))
        if key not in food_meta_by_key:
            raise RuntimeError(
                f"Aborting downgrade k4f5a6b7c8d9: inventory_item={row['id']} references missing or cross-family food={row['food_id']} in family={row['family_id']}"
            )
        by_key.setdefault(key, []).append(row)

    today_biz = datetime.now(CHINA_TZ).date()
    plan: list[tuple[str, str, dict[str, Any]]] = []
    errors: list[str] = []

    for (family_id, food_id), batches in by_key.items():
        meta = food_meta_by_key[(family_id, food_id)]
        default_unit = meta["default_unit"]
        ratio_map = meta["ratio_map"]

        raw_active: list[tuple[Any, Decimal, str]] = []
        for batch in batches:
            rem = _quantize(
                Decimal(str(batch["quantity"] or 0))
                - Decimal(str(batch["consumed_quantity"] or 0))
                - Decimal(str(batch["disposed_quantity"] or 0))
            )
            if rem > 0:
                raw_active.append((batch, rem, str(batch["unit"] or "").strip()))

        canonical_unit = default_unit
        if not canonical_unit and raw_active:
            distinct_units = sorted({u for _, _, u in raw_active if u})
            if len(distinct_units) > 1:
                errors.append(
                    f"food={food_id} has blank default_unit with incompatible active batch units {distinct_units}"
                )
                continue
            canonical_unit = distinct_units[0] if distinct_units else ""

        active: list[tuple[Any, Decimal]] = []
        food_unit_error = False
        for batch, rem, batch_unit in raw_active:
            if canonical_unit and not batch_unit:
                errors.append(
                    f"food={food_id} batch={batch['id']} has blank unit and cannot convert to '{canonical_unit}'"
                )
                food_unit_error = True
                continue
            if canonical_unit and batch_unit and batch_unit != canonical_unit:
                converted = _convert_unit_strict(
                    rem,
                    from_unit=batch_unit,
                    to_unit=canonical_unit,
                    default_unit=default_unit or canonical_unit,
                    ratio_map=ratio_map,
                )
                if converted is None:
                    errors.append(
                        f"food={food_id} batch={batch['id']} unit '{batch_unit}' cannot convert to '{canonical_unit}'"
                    )
                    food_unit_error = True
                    continue
                rem_in_default = converted
            else:
                rem_in_default = rem
            active.append((batch, rem_in_default))
        if food_unit_error:
            continue

        total_qty = _quantize(sum((rem for _, rem in active), Decimal("0.00")))
        if total_qty > MAX_LEGACY_STOCK_QUANTITY:
            errors.append(
                f"food={food_id} aggregated stock_quantity {total_qty} exceeds legacy DECIMAL(10,2) max {MAX_LEGACY_STOCK_QUANTITY}"
            )
            continue

        # Mirror summarize_food_from_batches: prefer earliest non-expired expiry when usable stock exists,
        # falling back to earliest active expiry when all active batches are expired.
        usable_expiries: list[date] = []
        active_expiries: list[date] = []
        for batch, _ in active:
            exp = _coerce_date(batch["expiry_date"])
            if exp is not None:
                active_expiries.append(exp)
                if exp >= today_biz:
                    usable_expiries.append(exp)
        earliest_expiry = (
            min(usable_expiries)
            if usable_expiries
            else (min(active_expiries) if active_expiries else None)
        )

        unit_val: str | None = canonical_unit or None
        storage_val: str | None = None
        if active:
            preferred_storage = meta["default_storage"]
            newest = max(
                active,
                key=lambda entry: (
                    _as_aware_dt(entry[0]["created_at"]),
                    _coerce_date(entry[0]["purchase_date"]) or date.min,
                    1 if preferred_storage and str(entry[0]["storage_location"] or "").strip() == preferred_storage else 0,
                    str(entry[0]["id"]),
                ),
            )[0]
            if unit_val is None and str(newest["unit"] or "").strip():
                unit_val = str(newest["unit"]).strip()
            if str(newest["storage_location"] or "").strip():
                storage_val = str(newest["storage_location"]).strip()
            else:
                for batch, _ in active:
                    if str(batch["storage_location"] or "").strip():
                        storage_val = str(batch["storage_location"]).strip()
                        break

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
            "stock_quantity": total_qty,
            "expiry_date": earliest_expiry,
            "inventory_last_confirmed_at": (
                _bind_datetime(bind, _coerce_datetime_utc(latest_confirmed["last_confirmed_at"]))
                if latest_confirmed
                else None
            ),
            "inventory_last_confirmed_by": latest_confirmed["last_confirmed_by"] if latest_confirmed else None,
            "inventory_confirmation_source": (
                latest_confirmed["last_confirmation_source"] if latest_confirmed else None
            ),
        }
        if unit_val is not None:
            values["stock_unit"] = unit_val[:32]
        if storage_val is not None:
            values["storage_location"] = storage_val[:120]
        plan.append((family_id, food_id, values))

    if errors:
        raise RuntimeError(
            "Aborting downgrade k4f5a6b7c8d9 before DDL due to incompatible food stock data: "
            + "; ".join(errors[:10])
        )
    return plan


def _apply_downgrade_backfill(bind: sa.Connection, plan: list[tuple[str, str, dict[str, Any]]]) -> None:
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
    if not plan:
        return

    foods_table = sa.table(
        "foods",
        sa.column("id", sa.String(64)),
        sa.column("family_id", sa.String(64)),
        sa.column("stock_quantity", sa.Numeric(10, 2)),
        sa.column("stock_unit", sa.String(32)),
        sa.column("expiry_date", sa.Date()),
        sa.column("storage_location", sa.String(120)),
        sa.column("inventory_last_confirmed_at", sa.DateTime(timezone=True)),
        sa.column("inventory_last_confirmed_by", sa.String(64)),
        sa.column("inventory_confirmation_source", sa.String(32)),
    )
    for family_id, food_id, values in plan:
        bind.execute(
            foods_table.update()
            .where(foods_table.c.id == food_id, foods_table.c.family_id == family_id)
            .values(**values)
        )


def _snapshot_sqlite_food_references(bind: sa.Connection) -> dict[str, set[tuple[str, str]]]:
    """Capture exact child-table food references before SQLite foods rebuild so zero rows/links can silently vanish."""
    snapshot: dict[str, set[tuple[str, str]]] = {}
    for table_name in ("inventory_items", "shopping_list_items", "food_plan_items", "meal_log_foods"):
        if not _table_exists(bind, table_name):
            continue
        cols = _table_columns(bind, table_name)
        if "id" not in cols or "food_id" not in cols:
            continue
        rows = bind.execute(
            sa.text(f"SELECT id, food_id FROM {table_name} WHERE food_id IS NOT NULL")
        ).all()
        snapshot[table_name] = {(str(row[0]), str(row[1])) for row in rows}
    return snapshot


def _refresh_food_search_after_upgrade(
    bind: sa.Connection,
    touched_keys: set[tuple[str, str]],
) -> None:
    """Refresh stale j3 food search documents & enqueue index jobs for foods with live batch locations."""
    has_jobs = _table_exists(bind, "search_index_jobs")
    has_docs = _table_exists(bind, "search_documents")
    if not has_jobs and not has_docs:
        return
    if not _table_exists(bind, "inventory_items"):
        return

    food_rows = bind.execute(
        sa.text("SELECT id, family_id, name, default_storage FROM foods")
    ).mappings().all()
    if not food_rows:
        return
    food_by_key = {
        (str(row["family_id"]), str(row["id"])): (
            str(row["name"] or ""),
            str(row["default_storage"] or "").strip(),
        )
        for row in food_rows
    }

    batch_rows = bind.execute(
        sa.text(
            """
            SELECT id, family_id, food_id, quantity, consumed_quantity, disposed_quantity,
                   storage_location, purchase_date, created_at
            FROM inventory_items
            WHERE target_type = 'food'
              AND food_id IS NOT NULL
            ORDER BY family_id ASC, food_id ASC, id ASC
            """
        )
    ).mappings().all()
    active_by_key: dict[tuple[str, str], list[Any]] = {}
    for row in batch_rows:
        rem = _quantize(
            Decimal(str(row["quantity"] or 0))
            - Decimal(str(row["consumed_quantity"] or 0))
            - Decimal(str(row["disposed_quantity"] or 0))
        )
        if rem > 0:
            active_by_key.setdefault((str(row["family_id"]), str(row["food_id"])), []).append(row)

    keys_to_refresh: set[tuple[str, str]] = set(touched_keys)
    locations_by_key: dict[tuple[str, str], list[str]] = {}
    for key, batches in active_by_key.items():
        if key not in food_by_key:
            continue
        _name, default_storage = food_by_key[key]
        newest = max(
            batches,
            key=lambda b: (
                _as_aware_dt(b["created_at"]),
                _coerce_date(b["purchase_date"]) or date.min,
                1 if default_storage and str(b["storage_location"] or "").strip() == default_storage else 0,
                str(b["id"]),
            ),
        )
        ordered_locs: list[str] = []
        primary_loc = str(newest["storage_location"] or "").strip()
        if primary_loc:
            ordered_locs.append(primary_loc)
        for b in batches:
            loc = str(b["storage_location"] or "").strip()
            if loc and loc not in ordered_locs:
                ordered_locs.append(loc)
        locations_by_key[key] = ordered_locs
        if ordered_locs and (len(ordered_locs) > 1 or ordered_locs[0] != default_storage):
            keys_to_refresh.add(key)

    if not keys_to_refresh:
        return

    now = datetime.now(timezone.utc)
    if has_docs:
        doc_rows = bind.execute(
            sa.text(
                """
                SELECT id, family_id, entity_id, keyword_text, semantic_text, metadata_json
                FROM search_documents
                WHERE entity_type = 'food'
                """
            )
        ).mappings().all()
        docs_table = sa.table(
            "search_documents",
            sa.column("id", sa.String(64)),
            sa.column("keyword_text", sa.Text()),
            sa.column("semantic_text", sa.Text()),
            sa.column("metadata_json", sa.JSON()),
        )
        for doc in doc_rows:
            key = (str(doc["family_id"]), str(doc["entity_id"]))
            if key not in keys_to_refresh or key not in food_by_key:
                continue
            _name, default_storage = food_by_key[key]
            locs = locations_by_key.get(key, [])
            actual_storage = locs[0] if locs else ""
            raw_meta = doc["metadata_json"]
            if isinstance(raw_meta, str):
                try:
                    meta = json.loads(raw_meta)
                except ValueError:
                    meta = {}
            elif isinstance(raw_meta, dict):
                meta = dict(raw_meta)
            else:
                meta = {}
            meta["storage_location"] = actual_storage
            meta["default_storage"] = default_storage
            meta["active_storage_locations"] = locs
            kw = str(doc["keyword_text"] or "")
            sem = str(doc["semantic_text"] or "")
            missing_locs = [loc for loc in locs if loc not in kw]
            if missing_locs:
                kw = f"{kw} {' '.join(missing_locs)}".strip()
            missing_sem = [loc for loc in locs if loc not in sem]
            if missing_sem:
                sem = f"{sem}\n存放位置：{'、'.join(locs)}".strip()
            bind.execute(
                docs_table.update()
                .where(docs_table.c.id == str(doc["id"]))
                .values(keyword_text=kw, semantic_text=sem, metadata_json=meta)
            )

    if has_jobs:
        existing_queued = {
            (str(row[0]), str(row[1]))
            for row in bind.execute(
                sa.text(
                    """
                    SELECT family_id, entity_id
                    FROM search_index_jobs
                    WHERE entity_type = 'food'
                      AND status = 'queued'
                    """
                )
            ).all()
        }
        jobs_table = sa.table(
            "search_index_jobs",
            sa.column("id", sa.String(64)),
            sa.column("family_id", sa.String(64)),
            sa.column("user_id", sa.String(64)),
            sa.column("status", sa.String(32)),
            sa.column("entity_type", sa.String(32)),
            sa.column("entity_id", sa.String(64)),
            sa.column("target_name", sa.String(255)),
            sa.column("vector_status", sa.String(32)),
            sa.column("attempt_count", sa.Integer()),
            sa.column("created_at", sa.DateTime(timezone=True)),
            sa.column("updated_at", sa.DateTime(timezone=True)),
        )
        for family_id, food_id in sorted(keys_to_refresh):
            if (family_id, food_id) in existing_queued or (family_id, food_id) not in food_by_key:
                continue
            food_name, _default_storage = food_by_key[(family_id, food_id)]
            digest = hashlib.sha256(f"{family_id}:{food_id}".encode("utf-8")).hexdigest()[:32]
            bind.execute(
                jobs_table.insert().values(
                    id=f"sij-k4-{digest}",
                    family_id=family_id,
                    user_id="migration:k4f5a6b7c8d9",
                    status="queued",
                    entity_type="food",
                    entity_id=food_id,
                    target_name=food_name[:255],
                    vector_status="pending",
                    attempt_count=0,
                    created_at=_bind_datetime(bind, now),
                    updated_at=_bind_datetime(bind, now),
                )
            )


def upgrade() -> None:
    bind = op.get_bind()
    caller_opened_tx = bind.in_transaction()
    caller_had_active_sqlite_tx = (
        _sqlite_dbapi_in_transaction(bind) if bind.dialect.name == "sqlite" else False
    )
    if not _table_exists(bind, "foods"):
        return

    existing_columns = _table_columns(bind, "foods")
    columns_to_drop = [col for col in LEGACY_FOOD_STOCK_COLUMNS if col in existing_columns]
    if not columns_to_drop:
        return

    needs_sqlite_rebuild = (
        bind.dialect.name == "sqlite" and _sqlite_requires_foods_rebuild(bind, columns_to_drop)
    )
    fk_was_on = (
        int(bind.exec_driver_sql("PRAGMA foreign_keys").scalar() or 0)
        if bind.dialect.name == "sqlite"
        else 0
    )
    # Fail closed BEFORE any DML or DDL if SQLite requires a table rebuild inside an already-active
    # DBAPI transaction while PRAGMA foreign_keys = ON (we cannot disable FKs without committing caller DML).
    if needs_sqlite_rebuild and fk_was_on == 1 and caller_had_active_sqlite_tx:
        raise RuntimeError(
            "Aborting SQLite upgrade k4f5a6b7c8d9 before DDL: foods requires table rebuild, "
            "and PRAGMA foreign_keys is ON inside an active caller DBAPI transaction. "
            "Run upgrade outside an explicit DML transaction or with PRAGMA foreign_keys = OFF."
        )

    # 1. Pre-DDL family integrity & final legacy stock reconciliation.
    _assert_no_cross_family_food_batches(bind)
    touched_keys = _reconcile_legacy_food_stock_before_drop(bind, existing_columns)

    fk_names = _find_confirmed_by_fk_names(bind)
    has_unnamed_fk = _has_unnamed_confirmed_by_fk(bind)
    if bind.dialect.name == "sqlite":
        if not needs_sqlite_rebuild:
            for col in columns_to_drop:
                op.execute(f"ALTER TABLE foods DROP COLUMN {col}")
            _refresh_food_search_after_upgrade(bind, touched_keys)
            return

        # Table-level FK on SQLite requires recreating `foods`. We MUST NEVER execute DROP TABLE foods
        # while PRAGMA foreign_keys = ON, because inbound ON DELETE CASCADE / SET NULL on child tables
        # (inventory_items, shopping_list_items, food_plan_items, meal_log_foods) would silently destroy data.
        pre_snapshot = _snapshot_sqlite_food_references(bind)

        if fk_was_on == 1:
            # SQLite silently ignores PRAGMA foreign_keys = OFF inside a DBAPI transaction.
            # Commit our own pre-drop reconciliation above so PRAGMA takes effect cleanly.
            _sqlite_end_tx(bind, caller_opened_tx=caller_opened_tx, commit=True)
            bind.exec_driver_sql("PRAGMA foreign_keys = OFF")
            fk_now = int(bind.exec_driver_sql("PRAGMA foreign_keys").scalar() or 0)
            if fk_now != 0:
                raise RuntimeError(
                    "Aborting SQLite upgrade k4f5a6b7c8d9 before DDL: foods requires table rebuild, "
                    "and PRAGMA foreign_keys remained ON inside an active caller transaction. "
                    "Run upgrade outside an explicit transaction or with PRAGMA foreign_keys = OFF."
                )

        naming_convention = {
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        }
        rebuilt = False
        try:
            with op.batch_alter_table(
                "foods",
                recreate="always",
                naming_convention=naming_convention,
            ) as batch_op:
                dropped_fks: set[str] = set()
                for fk_name in fk_names:
                    batch_op.drop_constraint(fk_name, type_="foreignkey")
                    dropped_fks.add(fk_name)
                if (
                    "inventory_last_confirmed_by" in columns_to_drop
                    and has_unnamed_fk
                    and LEGACY_CONFIRMED_BY_FK not in dropped_fks
                ):
                    batch_op.drop_constraint(LEGACY_CONFIRMED_BY_FK, type_="foreignkey")
                for col in columns_to_drop:
                    batch_op.drop_column(col)
            rebuilt = True
        finally:
            if fk_was_on == 1:
                _sqlite_end_tx(bind, caller_opened_tx=caller_opened_tx, commit=rebuilt)
                bind.exec_driver_sql("PRAGMA foreign_keys = ON")
                fk_restored = int(bind.exec_driver_sql("PRAGMA foreign_keys").scalar() or 0)
                if fk_restored != 1 and rebuilt:
                    raise RuntimeError(
                        "SQLite upgrade k4f5a6b7c8d9 failed to restore PRAGMA foreign_keys = ON after foods rebuild"
                    )

        fk_violations = bind.exec_driver_sql("PRAGMA foreign_key_check").all()
        if fk_violations:
            raise RuntimeError(
                f"SQLite foreign_key_check failed after foods rebuild: {fk_violations[:5]}"
            )
        post_snapshot = _snapshot_sqlite_food_references(bind)
        if post_snapshot != pre_snapshot:
            raise RuntimeError(
                "SQLite foods rebuild altered child-table food references; aborting"
            )
        _refresh_food_search_after_upgrade(bind, touched_keys)
    else:
        for fk_name in fk_names:
            op.drop_constraint(fk_name, "foods", type_="foreignkey")
        for col in columns_to_drop:
            op.drop_column("foods", col)
        _refresh_food_search_after_upgrade(bind, touched_keys)


def downgrade() -> None:
    bind = op.get_bind()
    if not _table_exists(bind, "foods"):
        return

    # 1. Pre-DDL cross-family integrity, unit convertibility, and DECIMAL(10,2) overflow checks.
    _assert_no_cross_family_food_batches(bind)
    backfill_plan = _plan_downgrade_backfill(bind)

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
        _apply_downgrade_backfill(bind, backfill_plan)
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
        _apply_downgrade_backfill(bind, backfill_plan)
        # Drop temporary server defaults so restored j3 schema matches original NOT NULL (no default) columns.
        op.alter_column(
            "foods",
            "stock_unit",
            existing_type=sa.String(32),
            existing_nullable=False,
            server_default=None,
        )
        op.alter_column(
            "foods",
            "storage_location",
            existing_type=sa.String(120),
            existing_nullable=False,
            server_default=None,
        )
