from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.enums import (
    FoodType,
    InventoryConfirmationSource,
    InventoryStatus,
    InventoryTargetType,
)
from app.core.utils import create_id, utcnow
from app.models.domain import Food, InventoryItem
from app.services.clock import today_for_family
from app.services.food_stock_quantity import normalize_food_stock_quantity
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
    return normalize_unit_label(food.default_unit) or normalize_unit_label(food.stock_unit)


def food_canonical_storage(food: Food) -> str:
    return (food.default_storage or "").strip() or (food.storage_location or "").strip()


def food_batch_status_for_storage(storage_location: str | None) -> InventoryStatus:
    return InventoryStatus.FROZEN if (storage_location or "").strip() == "冷冻" else InventoryStatus.FRESH


def _as_aware_dt(value: datetime | None) -> datetime:
    if value is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _optional_aware_dt(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return _as_aware_dt(value)


def deterministic_m2_food_batch_id(food_id: str) -> str:
    """Match PR-M2-01 migration j3e4f5a6b7c8 deterministic backfill InventoryItem ID."""
    candidate = f"inv-food-{food_id}"
    if len(candidate) <= 64:
        return candidate
    digest = hashlib.sha256(food_id.encode("utf-8")).hexdigest()[:32]
    return f"inv-food-{digest}"


def is_stale_m2_backfill_batch(food: Food, rows: list[InventoryItem]) -> bool:
    """Return True when ``rows`` is solely an untouched PR-M2-01 backfill row superseded by post-M2-01 legacy writes.

    During the upgrade window between PR-M2-01 (which backfilled ``inv-food-<id>`` at
    ``row_version=1``) and PR-M2-02A (which switches reads/writes to ``inventory_items``),
    legacy app instances only updated ``foods.stock_*``. Once reconciled or mutated by
    PR-M2-02A, ``row_version >= 2`` (or additional batches exist) and this permanently
    returns False. Removed in PR-M2-03 once legacy columns are dropped.
    """
    if not is_food_stock_managed(food) or len(rows) != 1:
        return False
    row = rows[0]
    if row.id != deterministic_m2_food_batch_id(food.id):
        return False
    if (
        int(row.row_version) != 1
        or row.consumed_quantity != 0
        or row.disposed_quantity != 0
    ):
        return False
    legacy_qty = (
        quantize_quantity(Decimal(str(food.stock_quantity)))
        if food.stock_quantity is not None
        else Decimal("0.00")
    )
    row_qty = quantize_quantity(row.quantity)
    legacy_unit = food_canonical_unit(food) or "份"
    row_unit = normalize_unit_label(row.unit) or "份"
    legacy_storage = (food.storage_location or "").strip() or (food.default_storage or "").strip()
    row_storage = (row.storage_location or "").strip()
    return (
        legacy_qty != row_qty
        or legacy_unit != row_unit
        or food.expiry_date != row.expiry_date
        or legacy_storage != row_storage
        or _optional_aware_dt(food.inventory_last_confirmed_at)
        != _optional_aware_dt(row.last_confirmed_at)
        or food.inventory_last_confirmed_by != row.last_confirmed_by
        or food.inventory_confirmation_source != row.last_confirmation_source
    )


def filter_out_stale_m2_food_backfill_items(
    db: Session,
    *,
    family_id: str,
    items: list[InventoryItem],
) -> list[InventoryItem]:
    """Exclude untouched stale PR-M2-01 backfill rows from raw InventoryItem reads.

    Verifies via a single batched ``GROUP BY food_id`` count query that any candidate
    ``inv-food-<id>`` (``row_version == 1``) truly has only 1 total InventoryItem row
    in the database before excluding it, so filtered/limited subsets (expiring, expired,
    available, or ``limit`` queries) never drop a valid PR-M2-01 batch once a second
    batch exists for the same food.
    """
    candidates_by_food_id: dict[str, InventoryItem] = {}
    for item in items:
        if (
            item.target_type == InventoryTargetType.FOOD.value
            and item.food_id
            and item.food is not None
            and item.id == deterministic_m2_food_batch_id(item.food_id)
            and int(item.row_version) == 1
            and item.consumed_quantity == 0
            and item.disposed_quantity == 0
        ):
            candidates_by_food_id[item.food_id] = item
    if not candidates_by_food_id:
        return items

    total_counts = {
        str(food_id): int(count)
        for food_id, count in db.execute(
            select(InventoryItem.food_id, func.count(InventoryItem.id))
            .where(
                InventoryItem.family_id == family_id,
                InventoryItem.target_type == InventoryTargetType.FOOD.value,
                InventoryItem.food_id.in_(sorted(candidates_by_food_id)),
            )
            .group_by(InventoryItem.food_id)
        ).all()
        if food_id is not None
    }
    stale_item_ids: set[str] = set()
    for food_id, item in candidates_by_food_id.items():
        if total_counts.get(food_id, 0) != 1:
            continue
        if item.food is not None and is_stale_m2_backfill_batch(item.food, [item]):
            stale_item_ids.add(item.id)
    if not stale_item_ids:
        return items
    return [item for item in items if item.id not in stale_item_ids]


def reconcile_stale_m2_backfill_batch(
    db: Session,
    *,
    food: Food,
    existing_batches: list[InventoryItem],
    user_id: str,
) -> bool:
    """Align an untouched stale PR-M2-01 backfill row with post-M2-01 legacy ``foods.stock_*``.

    Callers MUST already hold a FOR UPDATE lock on ``food`` and locked ``existing_batches``.
    Flushes ONLY the reconciled InventoryItem row (bumping its ``row_version`` to 2 so it is
    never treated as stale again) without bumping ``food.row_version``.
    """
    if not is_stale_m2_backfill_batch(food, existing_batches):
        return False
    row = existing_batches[0]
    legacy_qty = (
        quantize_quantity(Decimal(str(food.stock_quantity)))
        if food.stock_quantity is not None
        else Decimal("0.00")
    )
    legacy_unit = food_canonical_unit(food) or normalize_unit_label(row.unit) or "份"
    legacy_storage = (food.storage_location or "").strip() or (food.default_storage or "").strip()
    if legacy_qty <= Decimal("0.00"):
        row.consumed_quantity = row.quantity
        row.disposed_quantity = Decimal("0.00")
    else:
        row.quantity = legacy_qty
        row.consumed_quantity = Decimal("0.00")
        row.disposed_quantity = Decimal("0.00")
        row.unit = legacy_unit
        row.entered_quantity = legacy_qty
        row.entered_unit = legacy_unit
    row.expiry_date = food.expiry_date
    row.storage_location = legacy_storage
    row.status = food_batch_status_for_storage(legacy_storage)
    row.last_confirmed_at = food.inventory_last_confirmed_at
    row.last_confirmed_by = food.inventory_last_confirmed_by
    row.last_confirmation_source = food.inventory_confirmation_source
    row.updated_by = food.updated_by or user_id
    row.row_version = int(row.row_version) + 1
    db.flush([row])
    return True


def food_item_remaining_in_default(item: InventoryItem, food: Food) -> Decimal:
    rem = remaining_quantity(item)
    default_unit = food_canonical_unit(food) or normalize_unit_label(item.unit)
    item_unit = normalize_unit_label(item.unit)
    if not default_unit or not item_unit or item_unit == default_unit:
        return rem
    return convert_quantity_to_default_unit(
        rem,
        default_unit,
        food.unit_conversions or [],
        item_unit,
    )


def convert_food_default_to_item_unit(quantity: Decimal, item: InventoryItem, food: Food) -> Decimal:
    default_unit = food_canonical_unit(food) or normalize_unit_label(item.unit)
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
    check_stale_m2_backfill: bool = True,
) -> FoodStockSummary:
    if not is_food_stock_managed(food):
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

    if rows and (not check_stale_m2_backfill or not is_stale_m2_backfill_batch(food, rows)):
        active = [item for item in rows if remaining_quantity(item) > 0]
        active.sort(key=_fefo_sort_key)
        usable = [item for item in active if item.expiry_date is None or item.expiry_date >= today]

        canonical_unit = (
            food_canonical_unit(food)
            or (normalize_unit_label(active[0].unit) if active else "")
            or normalize_unit_label(rows[0].unit)
        )

        total_qty = Decimal("0")
        for item in active:
            try:
                total_qty += food_item_remaining_in_default(item, food)
            except UnitConversionError:
                total_qty += remaining_quantity(item)

        usable_qty = Decimal("0")
        for item in usable:
            try:
                usable_qty += food_item_remaining_in_default(item, food)
            except UnitConversionError:
                usable_qty += remaining_quantity(item)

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
            preferred_storage = (food.storage_location or "").strip()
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

        # When all batches are depleted, empty-food confirm / set_stock(0) writes confirmation
        # onto Food directly; surface whichever timestamp is newer so confirmation never disappears.
        if not active and food.inventory_last_confirmed_at is not None:
            if last_confirmed_at is None or _as_aware_dt(food.inventory_last_confirmed_at) >= _as_aware_dt(
                last_confirmed_at
            ):
                last_confirmed_at = food.inventory_last_confirmed_at
                last_confirmed_by = food.inventory_last_confirmed_by
                last_confirmation_source = food.inventory_confirmation_source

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
        )

    # Expand/Switch-phase compatibility fallback (removed in PR-M2-03 when legacy columns drop):
    # only consulted when a Food has ZERO rows in inventory_items (e.g. legacy ORM test seeds).
    legacy_qty = (
        normalize_food_stock_quantity(Decimal(str(food.stock_quantity)))
        if food.stock_quantity is not None
        else None
    )
    has_positive_legacy = legacy_qty is not None and legacy_qty > 0
    legacy_expired = (
        has_positive_legacy and food.expiry_date is not None and food.expiry_date < today
    )
    legacy_usable = has_positive_legacy and not legacy_expired
    return FoodStockSummary(
        food_id=food.id,
        has_batches=False,
        active_batch_count=1 if has_positive_legacy else 0,
        usable_batch_count=1 if legacy_usable else 0,
        total_quantity=legacy_qty,
        usable_quantity=legacy_qty if legacy_usable and legacy_qty is not None else Decimal("0"),
        unit=food_canonical_unit(food),
        earliest_expiry_date=food.expiry_date if has_positive_legacy else None,
        earliest_usable_expiry_date=food.expiry_date if legacy_usable else None,
        all_active_expired=legacy_expired,
        primary_storage_location=(food.storage_location or "").strip() or (food.default_storage or "").strip(),
        last_confirmed_at=food.inventory_last_confirmed_at,
        last_confirmed_by=food.inventory_last_confirmed_by,
        last_confirmation_source=food.inventory_confirmation_source,
        active_batches=(),
    )


def load_food_stock_summaries(
    db: Session,
    *,
    family_id: str,
    foods: Iterable[Food],
    today: date | None = None,
) -> dict[str, FoodStockSummary]:
    """Batch-load live stock summaries for multiple Foods in a single SQL query (no N+1)."""
    food_list = [food for food in foods if food is not None]
    if not food_list:
        return {}
    resolved_today = today or today_for_family(family_id)
    ready_food_ids = sorted(
        {food.id for food in food_list if is_food_stock_managed(food)}
    )
    rows_by_food_id: dict[str, list[InventoryItem]] = {food_id: [] for food_id in ready_food_ids}
    if ready_food_ids:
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
) -> FoodStockSummary:
    return load_food_stock_summaries(
        db,
        family_id=family_id,
        foods=[food],
        today=today,
    )[food.id]


def lock_food_inventory_batches(
    db: Session,
    *,
    family_id: str,
    food_ids: Iterable[str],
) -> list[InventoryItem]:
    """Lock all InventoryItem(target_type='food') rows for already-locked Food PKs.

    Uses probe_committed_mysql_ids + FORCE INDEX (PRIMARY) PK locking so empty food
    batch ranges never acquire overlapping gap locks on ix_inventory_items_family_food
    under MySQL 8.4 REPEATABLE READ, while always returning a current locking read.
    """
    unique_food_ids = sorted({str(food_id) for food_id in food_ids if food_id})
    if not unique_food_ids:
        return []
    food_id_set = set(unique_food_ids)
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


def ensure_legacy_food_stock_materialized(
    db: Session,
    *,
    food: Food,
    user_id: str,
    today: date | None = None,
) -> InventoryItem | None:
    """Materialize un-migrated inline Food.stock_quantity > 0 into an InventoryItem batch.

    Callers MUST already hold a FOR UPDATE lock on ``food``.
    Flushes ONLY the newly created InventoryItem so ``food.row_version`` is never bumped early.
    Removed in PR-M2-03 once legacy food stock columns are dropped.
    """
    if not is_food_stock_managed(food):
        return None
    existing = lock_food_inventory_batches(
        db,
        family_id=food.family_id,
        food_ids=[food.id],
    )
    if existing:
        reconcile_stale_m2_backfill_batch(
            db,
            food=food,
            existing_batches=existing,
            user_id=user_id,
        )
        return None
    if food.stock_quantity is None:
        return None
    legacy_qty = normalize_food_stock_quantity(Decimal(str(food.stock_quantity)))
    if legacy_qty <= 0:
        return None

    unit = food_canonical_unit(food) or "份"
    storage = (food.storage_location or "").strip() or (food.default_storage or "").strip()
    now = utcnow()
    raw_created = _as_aware_dt(food.created_at) if food.created_at is not None else now
    created_at = min(raw_created, now - timedelta(seconds=1))
    updated_at = food.updated_at or created_at
    resolved_today = today or today_for_family(food.family_id)
    purchase_date = updated_at.date() if isinstance(updated_at, datetime) else resolved_today

    item = InventoryItem(
        id=create_id("inventory"),
        family_id=food.family_id,
        target_type=InventoryTargetType.FOOD.value,
        ingredient_id=None,
        food_id=food.id,
        quantity=legacy_qty,
        consumed_quantity=Decimal("0"),
        disposed_quantity=Decimal("0"),
        unit=unit,
        entered_quantity=legacy_qty,
        entered_unit=unit,
        status=food_batch_status_for_storage(storage),
        purchase_date=purchase_date,
        expiry_date=food.expiry_date,
        storage_location=storage,
        notes="",
        low_stock_threshold=food.default_low_stock_threshold or Decimal("0"),
        last_confirmed_at=food.inventory_last_confirmed_at,
        last_confirmed_by=food.inventory_last_confirmed_by,
        last_confirmation_source=food.inventory_confirmation_source,
        created_at=created_at,
        updated_at=updated_at,
        created_by=food.created_by or user_id,
        updated_by=food.updated_by or user_id,
    )
    item.food = food
    db.add(item)
    db.flush([item])
    return item


def sync_food_legacy_stock_cache(
    db: Session,
    *,
    food: Food,
    today: date | None = None,
    locked_batches: list[InventoryItem] | None = None,
    clear_storage_when_empty: bool = False,
    clear_expiry_when_empty: bool = True,
    explicit_empty_expiry: date | None = None,
    explicit_empty_storage: str | None = None,
) -> FoodStockSummary:
    """Mirror live InventoryItem(target_type='food') state onto legacy Food stock columns.

    Uses caller-provided already-locked batches or performs a current PK locking read via
    ``lock_food_inventory_batches`` so MySQL REPEATABLE READ never overwrites legacy columns
    from a stale snapshot. Does NOT call db.flush() so callers keep exact single-increment
    row_version semantics. Removed in PR-M2-03 once legacy food stock columns are dropped.
    """
    resolved_today = today or today_for_family(food.family_id)
    if locked_batches is not None:
        batch_rows = [
            item
            for item in locked_batches
            if item.target_type == InventoryTargetType.FOOD.value and item.food_id == food.id
        ]
    else:
        batch_rows = lock_food_inventory_batches(
            db,
            family_id=food.family_id,
            food_ids=[food.id],
        )
    summary = summarize_food_from_batches(food, batch_rows, today=resolved_today)
    if not summary.has_batches:
        food.stock_quantity = Decimal("0.00")
        food.expiry_date = explicit_empty_expiry if not clear_expiry_when_empty else None
        if clear_storage_when_empty:
            food.storage_location = (explicit_empty_storage or "").strip()
        food.inventory_last_confirmed_at = None
        food.inventory_last_confirmed_by = None
        food.inventory_confirmation_source = None
        return summary

    food.stock_quantity = quantize_quantity(summary.total_quantity or Decimal("0"))
    if summary.unit:
        food.stock_unit = summary.unit
    if summary.active_batch_count > 0:
        food.expiry_date = summary.earliest_expiry_date
        food.storage_location = summary.primary_storage_location
    else:
        food.expiry_date = explicit_empty_expiry if not clear_expiry_when_empty else None
        if clear_storage_when_empty:
            food.storage_location = (explicit_empty_storage or "").strip()
    food.inventory_last_confirmed_at = summary.last_confirmed_at
    food.inventory_last_confirmed_by = summary.last_confirmed_by
    food.inventory_confirmation_source = summary.last_confirmation_source
    return summary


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
    if not canonical_unit:
        canonical_unit = normalized_unit or (normalize_unit_label(items[0].unit) if items else "份")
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
            rem_default = food_item_remaining_in_default(item, food)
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
