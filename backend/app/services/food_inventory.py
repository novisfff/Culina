from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import (
    FoodType,
    InventoryConfirmationSource,
    InventoryStatus,
    InventoryTargetType,
)
from app.models.domain import Food, InventoryItem
from app.services.clock import today_for_family
from app.services.ingredient_units import (
    UnitConversionError,
    convert_quantity_from_default_unit,
    convert_quantity_to_default_unit,
    normalize_unit_label,
    quantize_quantity,
)
from app.services.inventory_operation_locking import probe_committed_mysql_ids
from app.services.inventory_usage import (
    InventoryDeduction,
    expiry_sort_key,
    remaining_quantity,
)

READY_LIKE_FOOD_TYPE_VALUES = frozenset(
    {
        FoodType.READY_MADE.value,
        FoodType.INSTANT.value,
        FoodType.PACKAGED.value,
    }
)


def is_food_stock_managed(food: Food) -> bool:
    food_type = food.type.value if hasattr(food.type, "value") else str(food.type)
    return food_type in READY_LIKE_FOOD_TYPE_VALUES


def food_canonical_unit(food: Food) -> str:
    return normalize_unit_label(food.default_unit)


def food_canonical_storage(food: Food) -> str:
    return (food.default_storage or "").strip()


def food_batch_status_for_storage(storage_location: str | None) -> InventoryStatus:
    return InventoryStatus.FROZEN if (storage_location or "").strip() == "冷冻" else InventoryStatus.FRESH


def _as_aware_dt(value: datetime | None) -> datetime:
    if value is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def food_item_remaining_in_default(
    item: InventoryItem,
    food: Food,
    *,
    canonical_unit_override: str | None = None,
) -> Decimal:
    rem = remaining_quantity(item)
    default_unit = (
        normalize_unit_label(canonical_unit_override)
        if canonical_unit_override is not None
        else food_canonical_unit(food)
    ) or normalize_unit_label(item.unit)
    item_unit = normalize_unit_label(item.unit)
    if not default_unit or not item_unit or item_unit == default_unit:
        return rem
    return convert_quantity_to_default_unit(
        rem,
        default_unit,
        food.unit_conversions or [],
        item_unit,
    )


def convert_food_default_to_item_unit(
    quantity: Decimal,
    item: InventoryItem,
    food: Food,
    *,
    canonical_unit_override: str | None = None,
) -> Decimal:
    default_unit = (
        normalize_unit_label(canonical_unit_override)
        if canonical_unit_override is not None
        else food_canonical_unit(food)
    ) or normalize_unit_label(item.unit)
    item_unit = normalize_unit_label(item.unit)
    if not default_unit or not item_unit or item_unit == default_unit:
        return quantity
    return convert_quantity_from_default_unit(
        quantity,
        default_unit,
        food.unit_conversions or [],
        item_unit,
    )


@dataclass(frozen=True, slots=True)
class FoodStockSummary:
    """Aggregated stock summary for one ready-like Food backed by InventoryItem(target_type='food')."""

    food_id: str
    has_batches: bool
    active_batch_count: int
    usable_batch_count: int
    total_quantity: Decimal | None
    usable_quantity: Decimal
    unit: str
    earliest_expiry_date: date | None
    earliest_usable_expiry_date: date | None
    all_active_expired: bool
    primary_storage_location: str
    last_confirmed_at: datetime | None
    last_confirmed_by: str | None
    last_confirmation_source: InventoryConfirmationSource | None
    active_batches: tuple[InventoryItem, ...] = ()
    has_unconvertible_units: bool = False


def _fefo_sort_key(item: InventoryItem) -> tuple[int, date, date, datetime, str]:
    return (
        *expiry_sort_key(item.expiry_date),
        item.purchase_date,
        _as_aware_dt(item.created_at),
        item.id,
    )


def summarize_food_from_batches(
    food: Food,
    rows: list[InventoryItem],
    *,
    today: date,
) -> FoodStockSummary:
    if not is_food_stock_managed(food) or not rows:
        return FoodStockSummary(
            food_id=food.id,
            has_batches=False,
            active_batch_count=0,
            usable_batch_count=0,
            total_quantity=None,
            usable_quantity=Decimal("0"),
            unit=food_canonical_unit(food),
            earliest_expiry_date=None,
            earliest_usable_expiry_date=None,
            all_active_expired=False,
            primary_storage_location=food_canonical_storage(food),
            last_confirmed_at=None,
            last_confirmed_by=None,
            last_confirmation_source=None,
            active_batches=(),
        )

    active = [item for item in rows if remaining_quantity(item) > 0]
    active.sort(key=_fefo_sort_key)
    usable = [item for item in active if item.expiry_date is None or item.expiry_date >= today]

    canonical_unit = (
        food_canonical_unit(food)
        or (normalize_unit_label(active[0].unit) if active else "")
        or normalize_unit_label(rows[0].unit)
    )

    total_qty: Decimal | None = Decimal("0")
    converted_active_count = 0
    has_unconvertible_units = False
    for item in active:
        try:
            total_qty = (total_qty or Decimal("0")) + food_item_remaining_in_default(
                item,
                food,
                canonical_unit_override=canonical_unit or None,
            )
            converted_active_count += 1
        except UnitConversionError:
            has_unconvertible_units = True
    if active and converted_active_count == 0 and has_unconvertible_units:
        total_qty = None

    usable_qty = Decimal("0")
    for item in usable:
        try:
            usable_qty += food_item_remaining_in_default(
                item,
                food,
                canonical_unit_override=canonical_unit or None,
            )
        except UnitConversionError:
            has_unconvertible_units = True

    usable_expiries = [item.expiry_date for item in usable if item.expiry_date is not None]
    active_expiries = [item.expiry_date for item in active if item.expiry_date is not None]
    earliest_usable_expiry = min(usable_expiries) if usable_expiries else None
    # Surface earliest non-expired expiry when usable stock exists; if all active stock is
    # expired (or only expired batches have dates), surface earliest active expiry.
    earliest_expiry = (
        earliest_usable_expiry
        if earliest_usable_expiry is not None
        else (min(active_expiries) if active_expiries else None)
    )

    primary_storage = food_canonical_storage(food)
    if active:
        preferred_storage = primary_storage
        newest_active = max(
            active,
            key=lambda item: (
                _as_aware_dt(item.created_at),
                item.purchase_date,
                1
                if preferred_storage and (item.storage_location or "").strip() == preferred_storage
                else 0,
                item.id,
            ),
        )
        if (newest_active.storage_location or "").strip():
            primary_storage = newest_active.storage_location.strip()
        else:
            for item in active:
                if (item.storage_location or "").strip():
                    primary_storage = item.storage_location.strip()
                    break

    confirmed_candidates = [item for item in active if item.last_confirmed_at is not None]
    if not confirmed_candidates:
        confirmed_candidates = [item for item in rows if item.last_confirmed_at is not None]
    if confirmed_candidates:
        latest_confirmed = max(
            confirmed_candidates,
            key=lambda item: (_as_aware_dt(item.last_confirmed_at), item.id),
        )
        last_confirmed_at = latest_confirmed.last_confirmed_at
        last_confirmed_by = latest_confirmed.last_confirmed_by
        last_confirmation_source = latest_confirmed.last_confirmation_source
    else:
        last_confirmed_at = None
        last_confirmed_by = None
        last_confirmation_source = None

    return FoodStockSummary(
        food_id=food.id,
        has_batches=True,
        active_batch_count=len(active),
        usable_batch_count=len(usable),
        total_quantity=total_qty,
        usable_quantity=usable_qty,
        unit=canonical_unit,
        earliest_expiry_date=earliest_expiry,
        earliest_usable_expiry_date=earliest_usable_expiry,
        all_active_expired=bool(active) and not usable,
        primary_storage_location=primary_storage,
        last_confirmed_at=last_confirmed_at,
        last_confirmed_by=last_confirmed_by,
        last_confirmation_source=last_confirmation_source,
        active_batches=tuple(active),
        has_unconvertible_units=has_unconvertible_units,
    )


def load_food_stock_summaries(
    db: Session,
    *,
    family_id: str,
    foods: Iterable[Food],
    today: date | None = None,
    current_read: bool = False,
) -> dict[str, FoodStockSummary]:
    """Batch-load live stock summaries for multiple Foods in a single SQL query (no N+1).

    When ``current_read=True`` (callers MUST already hold the parent Food lock to preserve
    global lock order ``Food -> InventoryItem``), batches are read via ``lock_food_inventory_batches``
    so MySQL ``REPEATABLE READ`` observes concurrently committed batches in the same write receipt.
    """
    food_list = [food for food in foods if food is not None]
    if not food_list:
        return {}
    resolved_today = today or today_for_family(family_id)
    ready_food_ids = sorted(
        {food.id for food in food_list if is_food_stock_managed(food)}
    )
    rows_by_food_id: dict[str, list[InventoryItem]] = {food_id: [] for food_id in ready_food_ids}
    if ready_food_ids:
        if current_read:
            batch_rows = lock_food_inventory_batches(
                db,
                family_id=family_id,
                food_ids=ready_food_ids,
            )
        else:
            batch_rows = list(
                db.scalars(
                    select(InventoryItem)
                    .where(
                        InventoryItem.family_id == family_id,
                        InventoryItem.target_type == InventoryTargetType.FOOD.value,
                        InventoryItem.food_id.in_(ready_food_ids),
                    )
                    .order_by(InventoryItem.id.asc())
                )
            )
        for item in batch_rows:
            if item.food_id is not None:
                rows_by_food_id.setdefault(item.food_id, []).append(item)

    return {
        food.id: summarize_food_from_batches(
            food,
            rows_by_food_id.get(food.id, []),
            today=resolved_today,
        )
        for food in food_list
    }


def load_food_stock_summary(
    db: Session,
    *,
    family_id: str,
    food: Food,
    today: date | None = None,
    current_read: bool = False,
) -> FoodStockSummary:
    return load_food_stock_summaries(
        db,
        family_id=family_id,
        foods=[food],
        today=today,
        current_read=current_read,
    )[food.id]


def lock_food_inventory_batches(
    db: Session,
    *,
    family_id: str,
    food_ids: Iterable[str],
) -> list[InventoryItem]:
    """Lock all InventoryItem(target_type='food') rows for the given food_ids in ascending PK order.

    Callers MUST already hold a FOR UPDATE lock on the parent Food rows (global lock order:
    Food -> InventoryItem). Uses committed PK probing + FORCE INDEX (PRIMARY) on MySQL to
    avoid empty secondary-index gap-lock deadlocks under REPEATABLE READ.
    """
    unique_food_ids = sorted({str(food_id) for food_id in food_ids if food_id})
    if not unique_food_ids:
        return []

    candidate_stmt = select(InventoryItem.id).where(
        InventoryItem.family_id == family_id,
        InventoryItem.target_type == InventoryTargetType.FOOD.value,
        InventoryItem.food_id.in_(unique_food_ids),
    )
    probed_ok, probed_ids = probe_committed_mysql_ids(db, candidate_stmt)
    if probed_ok:
        candidate_ids = sorted(
            {
                *(str(value) for value in db.scalars(candidate_stmt) if value),
                *probed_ids,
            }
        )
        if not candidate_ids:
            return []
        food_id_set = set(unique_food_ids)
        locked = list(
            db.scalars(
                select(InventoryItem)
                .with_hint(InventoryItem, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    InventoryItem.family_id == family_id,
                    InventoryItem.id.in_(candidate_ids),
                )
                .order_by(InventoryItem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        return [
            item
            for item in locked
            if item.target_type == InventoryTargetType.FOOD.value
            and item.food_id in food_id_set
        ]

    return list(
        db.scalars(
            select(InventoryItem)
            .where(
                InventoryItem.family_id == family_id,
                InventoryItem.target_type == InventoryTargetType.FOOD.value,
                InventoryItem.food_id.in_(unique_food_ids),
            )
            .order_by(InventoryItem.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )


def build_food_consumption_plan(
    *,
    food: Food,
    items: list[InventoryItem],
    requested_quantity: Decimal,
    unit: str,
    today: date,
    prefer_non_expired: bool = True,
    include_expired_fallback: bool = True,
) -> tuple[Decimal, Decimal, list[InventoryDeduction]]:
    """Build a FEFO deduction plan across Food InventoryItem batches.

    When ``prefer_non_expired`` is True (consumption), non-expired batches are deducted
    first in FEFO order, falling back to expired batches only if ``include_expired_fallback``
    is True. When ``prefer_non_expired`` is False (disposal), earliest-expiring (including
    already-expired) batches are deducted first.
    """
    canonical_unit = food_canonical_unit(food)
    normalized_unit = normalize_unit_label(unit)
    active_items = [
        item
        for item in items
        if item.target_type == InventoryTargetType.FOOD.value
        and item.food_id == food.id
        and remaining_quantity(item) > 0
    ]
    if not canonical_unit:
        distinct_active_units = sorted(
            {normalize_unit_label(item.unit) for item in active_items if normalize_unit_label(item.unit)}
        )
        if len(distinct_active_units) > 1:
            raise UnitConversionError(
                f"该食物缺少默认单位且存在多个不可换算的批次单位（{'、'.join(distinct_active_units)}），请先设置默认单位和换算关系"
            )
        canonical_unit = (
            distinct_active_units[0]
            if distinct_active_units
            else (
                normalize_unit_label(items[0].unit)
                if items and normalize_unit_label(items[0].unit)
                else (normalized_unit or "份")
            )
        )
    if normalized_unit == canonical_unit:
        requested_in_default = quantize_quantity(requested_quantity)
    else:
        requested_in_default = convert_quantity_to_default_unit(
            requested_quantity,
            canonical_unit,
            food.unit_conversions or [],
            normalized_unit,
        )
    if requested_quantity > 0 and requested_in_default <= 0:
        raise ValueError("扣减数量换算后小于最小计量精度（0.01），请调整数量或单位")

    candidates: list[tuple[InventoryItem, Decimal]] = []
    for item in items:
        if item.target_type != InventoryTargetType.FOOD.value or item.food_id != food.id:
            continue
        is_expired = item.expiry_date is not None and item.expiry_date < today
        if is_expired and not include_expired_fallback:
            continue
        try:
            rem_default = food_item_remaining_in_default(
                item,
                food,
                canonical_unit_override=canonical_unit,
            )
        except UnitConversionError:
            continue
        if rem_default > 0:
            candidates.append((item, rem_default))

    if prefer_non_expired:
        candidates.sort(
            key=lambda entry: (
                1 if (entry[0].expiry_date is not None and entry[0].expiry_date < today) else 0,
                *_fefo_sort_key(entry[0]),
            )
        )
    else:
        candidates.sort(key=lambda entry: _fefo_sort_key(entry[0]))

    available_total = sum((rem for _, rem in candidates), Decimal("0"))
    deductions: list[InventoryDeduction] = []
    if available_total < requested_in_default:
        return requested_in_default, available_total, deductions

    remaining_to_deduct = requested_in_default
    for item, rem_default in candidates:
        if remaining_to_deduct <= 0:
            break
        exact_item_remaining = remaining_quantity(item)
        if exact_item_remaining <= 0:
            continue
        if remaining_to_deduct >= rem_default:
            deduct_default = rem_default
            deduct_item_unit = exact_item_remaining
        else:
            deduct_default = remaining_to_deduct
            deduct_item_unit = min(
                convert_food_default_to_item_unit(deduct_default, item, food),
                exact_item_remaining,
            )
        if deduct_default <= 0 or deduct_item_unit <= 0:
            continue
        deductions.append(
            InventoryDeduction(
                item=item,
                quantity=deduct_item_unit,
                quantity_in_default=deduct_default,
            )
        )
        remaining_to_deduct -= deduct_default
    if requested_in_default > 0 and (not deductions or remaining_to_deduct > 0):
        raise ValueError("扣减数量换算后小于批次最小计量精度（0.01），请调整数量或单位")
    return requested_in_default, available_total, deductions
