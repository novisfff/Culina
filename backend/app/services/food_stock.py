from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from app.core.enums import ActivityAction, InventoryConfirmationSource
from app.core.utils import utcnow
from app.models.domain import Food
from app.services.activity import log_activity
from app.services.food_stock_quantity import (
    format_food_stock_quantity,
    normalize_food_stock_quantity,
    validate_food_stock_quantity_precision,
)
from app.services.inventory_overview import is_ready_like_food
from app.services.search.jobs import enqueue_search_index_job


def _normalize_unit(unit: str | None, fallback: str) -> str:
    normalized = (unit or fallback or "份").strip()
    if not normalized:
        raise ValueError("单位不能为空")
    return normalized


def _require_food_stock_managed(food: Food) -> None:
    if not is_ready_like_food(food):
        raise ValueError("只有成品、速食和包装食品支持食物库存操作")


def _current_quantity(food: Food) -> Decimal:
    return normalize_food_stock_quantity(Decimal(str(food.stock_quantity or 0)))


def _format_quantity(value: Decimal, unit: str) -> str:
    return format_food_stock_quantity(value, unit, fallback=f"0{unit or '份'}")


def merge_food_intake_expiry(
    *,
    current_quantity: Decimal,
    current_expiry: date | None,
    incoming_expiry: date | None,
) -> date | None:
    """Keep the earliest known expiry while old stock remains."""
    if current_quantity <= 0:
        return incoming_expiry
    if current_expiry is None:
        return incoming_expiry
    if incoming_expiry is None:
        return current_expiry
    return min(current_expiry, incoming_expiry)


def _touch_food_stock(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    food: Food,
    summary: str,
    record_activity: bool = True,
) -> Food:
    food.updated_by = user_id
    if record_activity:
        log_activity(
            db,
            family_id=family_id,
            actor_id=user_id,
            action=ActivityAction.UPDATE,
            entity_type="Food",
            entity_id=food.id,
            summary=summary,
        )
    enqueue_search_index_job(
        db,
        family_id=family_id,
        user_id=user_id,
        entity_type="food",
        entity_id=food.id,
        target_name=food.name,
    )
    db.flush()
    return food


def apply_food_stock_restock(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    food: Food,
    quantity: Decimal,
    unit: str | None,
    expiry_date: date | None,
    purchase_source: str | None,
    storage_location: str | None,
    note: str = "",
    record_activity: bool = True,
) -> Food:
    from app.services.clock import today_for_family
    from app.services.inventory_operations import create_food_inventory_batch

    create_food_inventory_batch(
        db,
        family_id=family_id,
        user_id=user_id,
        food=food,
        quantity=quantity,
        unit=unit,
        purchase_date=today_for_family(family_id),
        expiry_date=expiry_date,
        storage_location=storage_location,
        purchase_source=purchase_source,
        notes=note,
        record_activity=record_activity,
        already_locked=True,
    )
    return food


def apply_food_stock_intake(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    food: Food,
    quantity: Decimal,
    unit: str,
    expiry_date: date | None,
    storage_location: str,
    note: str = "",
    record_activity: bool = False,
) -> Food:
    """Add purchased food stock as an InventoryItem(target_type='food') batch. Never commits."""
    from app.services.clock import today_for_family
    from app.services.inventory_operations import create_food_inventory_batch

    location = (storage_location or "").strip()
    if not location:
        raise ValueError("存放位置不能为空")
    create_food_inventory_batch(
        db,
        family_id=family_id,
        user_id=user_id,
        food=food,
        quantity=quantity,
        unit=unit,
        purchase_date=today_for_family(family_id),
        expiry_date=expiry_date,
        storage_location=location,
        notes=note,
        confirmation_source=InventoryConfirmationSource.SHOPPING_INTAKE,
        confirmed_at=utcnow(),
        record_activity=record_activity,
        already_locked=True,
    )
    return food


def apply_food_stock_consume(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    food: Food,
    quantity: Decimal,
    unit: str | None,
    note: str = "",
    record_activity: bool = True,
) -> Food:
    from app.services.clock import today_for_family
    from app.services.inventory_operations import consume_food_inventory

    consume_food_inventory(
        db,
        family_id=family_id,
        user_id=user_id,
        food=food,
        quantity=quantity,
        unit=unit,
        today=today_for_family(family_id),
        note=note,
        record_activity=record_activity,
        already_locked=True,
    )
    return food


def apply_food_stock_dispose(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    food: Food,
    quantity: Decimal,
    unit: str | None,
    reason: str,
    record_activity: bool = True,
) -> Food:
    from app.services.clock import today_for_family
    from app.services.inventory_operations import dispose_food_inventory_quantity

    dispose_food_inventory_quantity(
        db,
        family_id=family_id,
        user_id=user_id,
        food=food,
        quantity=quantity,
        unit=unit,
        reason=reason,
        today=today_for_family(family_id),
        record_activity=record_activity,
        already_locked=True,
    )
    return food


def apply_food_inventory_confirm(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    food: Food,
    record_activity: bool = False,
) -> Food:
    """Confirm active InventoryItem(target_type='food') batches (or empty food confirmation)."""
    from app.services.clock import today_for_family
    from app.services.food_inventory import (
        ensure_legacy_food_stock_materialized,
        lock_food_inventory_batches,
        sync_food_legacy_stock_cache,
    )
    from app.services.inventory_usage import remaining_quantity
    from app.services.inventory_versions import bump_food_collection

    _require_food_stock_managed(food)
    today = today_for_family(family_id)
    now = utcnow()
    ensure_legacy_food_stock_materialized(db, food=food, user_id=user_id, today=today)
    batches = lock_food_inventory_batches(db, family_id=family_id, food_ids=[food.id])
    active_batches = [item for item in batches if remaining_quantity(item) > 0]
    if active_batches:
        for item in active_batches:
            item.last_confirmed_at = now
            item.last_confirmed_by = user_id
            item.last_confirmation_source = InventoryConfirmationSource.RECONCILIATION
            item.updated_by = user_id
        db.flush(active_batches)
        sync_food_legacy_stock_cache(db, food=food, today=today, locked_batches=batches)
        bump_food_collection(food, user_id=user_id)
    else:
        food.inventory_last_confirmed_at = now
        food.inventory_last_confirmed_by = user_id
        food.inventory_confirmation_source = InventoryConfirmationSource.RECONCILIATION
    return _touch_food_stock(
        db,
        family_id=family_id,
        user_id=user_id,
        food=food,
        summary=f"确认食物库存 {food.name}",
        record_activity=record_activity,
    )


def apply_food_inventory_set_stock(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    food: Food,
    stock_quantity: Decimal,
    stock_unit: str | None,
    expiry_date: date | None,
    storage_location: str | None,
    record_activity: bool = False,
) -> Food:
    """Set absolute food stock through InventoryItem(target_type='food'). Zero means absent."""
    from app.services.clock import today_for_family
    from app.services.food_inventory import (
        ensure_legacy_food_stock_materialized,
        food_batch_status_for_storage,
        food_canonical_unit,
        lock_food_inventory_batches,
        sync_food_legacy_stock_cache,
    )
    from app.services.inventory_operations import create_food_inventory_batch
    from app.services.inventory_usage import remaining_quantity
    from app.services.inventory_versions import bump_food_collection

    _require_food_stock_managed(food)
    if stock_quantity < 0:
        raise ValueError("库存数量不能为负")
    validate_food_stock_quantity_precision(stock_quantity)

    today = today_for_family(family_id)
    now = utcnow()
    ensure_legacy_food_stock_materialized(db, food=food, user_id=user_id, today=today)
    batches = lock_food_inventory_batches(db, family_id=family_id, food_ids=[food.id])
    active_batches = [item for item in batches if remaining_quantity(item) > 0]

    if stock_quantity > 0:
        normalized_unit = _normalize_unit(stock_unit, food_canonical_unit(food))
        location = (storage_location or "").strip()
        if not location:
            raise ValueError("存放位置不能为空")
        for item in active_batches:
            item.disposed_quantity += remaining_quantity(item)
            item.last_confirmed_at = now
            item.last_confirmed_by = user_id
            item.last_confirmation_source = InventoryConfirmationSource.RECONCILIATION
            item.updated_by = user_id
        if active_batches:
            db.flush(active_batches)
        created = create_food_inventory_batch(
            db,
            family_id=family_id,
            user_id=user_id,
            food=food,
            quantity=normalize_food_stock_quantity(stock_quantity),
            unit=normalized_unit,
            purchase_date=today,
            expiry_date=expiry_date,
            storage_location=location,
            status=food_batch_status_for_storage(location),
            confirmation_source=InventoryConfirmationSource.RECONCILIATION,
            confirmed_at=now,
            record_activity=False,
            already_locked=True,
            bump_parent=False,
        )
        batches.append(created)
        if not (food.default_unit or "").strip():
            food.default_unit = normalized_unit
        if not (food.default_storage or "").strip():
            food.default_storage = location
        sync_food_legacy_stock_cache(db, food=food, today=today, locked_batches=batches)
        bump_food_collection(food, user_id=user_id)
        summary = f"调整食物库存 {food.name} 为 {_format_quantity(stock_quantity, normalized_unit)}"
    else:
        if stock_unit:
            normalized_unit = _normalize_unit(stock_unit, food_canonical_unit(food))
            food.stock_unit = normalized_unit
            if not (food.default_unit or "").strip():
                food.default_unit = normalized_unit
        if active_batches:
            for item in active_batches:
                item.disposed_quantity += remaining_quantity(item)
                item.last_confirmed_at = now
                item.last_confirmed_by = user_id
                item.last_confirmation_source = InventoryConfirmationSource.RECONCILIATION
                item.updated_by = user_id
            db.flush(active_batches)
            sync_food_legacy_stock_cache(
                db,
                food=food,
                today=today,
                locked_batches=batches,
                clear_storage_when_empty=True,
                clear_expiry_when_empty=expiry_date is None,
                explicit_empty_expiry=expiry_date,
                explicit_empty_storage=storage_location,
            )
            bump_food_collection(food, user_id=user_id)
        else:
            food.stock_quantity = normalize_food_stock_quantity(Decimal("0"))
            food.storage_location = (storage_location or "").strip()
            food.expiry_date = expiry_date
            food.inventory_last_confirmed_at = now
            food.inventory_last_confirmed_by = user_id
            food.inventory_confirmation_source = InventoryConfirmationSource.RECONCILIATION
        summary = f"确认没有 {food.name}"

    return _touch_food_stock(
        db,
        family_id=family_id,
        user_id=user_id,
        food=food,
        summary=summary,
        record_activity=record_activity,
    )

