from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from collections.abc import Callable
from typing import Any, Literal, cast
from uuid import uuid4

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.enums import (
    ActivityAction,
    InventoryConfirmationSource,
    InventoryOperationChangeType,
    InventoryOperationEntityType,
    InventoryOperationStatus,
    InventoryOperationType,
    InventoryStatus,
    InventoryTargetType,
)
from app.core.utils import create_id, utcnow
from app.models.domain import Food, Ingredient, InventoryItem, InventoryOperation
from app.repos.inventory_operations import claim_inventory_operation
from app.schemas.inventory_operations import InventoryOperationDisplaySummary
from app.services.activity import log_activity
from app.services.clock import today_for_family
from app.services.food_inventory import (
    build_food_consumption_plan,
    food_batch_status_for_storage,
    food_canonical_storage,
    food_canonical_unit,
    food_item_remaining_in_default,
    is_food_stock_managed,
    lock_food_inventory_batches,
    summarize_food_from_batches,
)
from app.services.food_stock_quantity import (
    format_food_stock_quantity,
    validate_food_stock_quantity_precision,
)
from app.services.ingredient_units import (
    UnitConversionError,
    convert_quantity_from_default_unit,
    convert_quantity_to_default_unit,
    normalize_unit_label,
    quantize_quantity,
)
from app.services.inventory_operation_locking import (
    InventoryTargetNotFoundError,
    LockedInventoryTargets,
    lock_inventory_targets,
)
from app.services.inventory_operation_history import (
    canonical_request_hash,
    record_food_collection_guard,
    record_ingredient_collection_guard,
    record_operation_line,
    snapshot_inventory_item,
)
from app.services.ingredient_inventory_state import PresenceStateRequiredError
from app.services.inventory_usage import (
    build_ingredient_consumption_plan,
    inventory_remaining_in_default,
    remaining_quantity,
    tracks_quantity,
)
from app.services.inventory_versions import (
    InventoryConflictError,
    bump_food_collection,
    bump_ingredient_collection,
    require_expected_version,
)
from app.services.search.jobs import enqueue_search_index_job


def require_ingredient(
    db: Session,
    *,
    family_id: str,
    ingredient_id: str,
    for_update: bool = False,
) -> Ingredient:
    statement = select(Ingredient).where(Ingredient.family_id == family_id, Ingredient.id == ingredient_id)
    if for_update:
        statement = statement.with_for_update()
    ingredient = db.scalar(statement)
    if ingredient is None:
        raise ValueError("食材不存在或不属于当前家庭")
    return ingredient


def require_inventory_item(
    db: Session,
    *,
    family_id: str,
    inventory_item_id: str,
    for_update: bool = False,
) -> InventoryItem:
    statement = (
        select(InventoryItem)
        .where(InventoryItem.family_id == family_id, InventoryItem.id == inventory_item_id)
        .options(selectinload(InventoryItem.ingredient), selectinload(InventoryItem.food))
    )
    if for_update:
        statement = statement.with_for_update()
    item = db.scalar(statement)
    if item is None:
        raise ValueError("库存批次不存在或不属于当前家庭")
    return item


def _lock_parent_ingredient(
    db: Session,
    *,
    family_id: str,
    ingredient: Ingredient,
) -> Ingredient:
    locked = lock_inventory_targets(
        db,
        family_id=family_id,
        ingredient_ids=[ingredient.id],
    ).ingredients.get(ingredient.id)
    if locked is None:
        raise ValueError("食材不存在或不属于当前家庭")
    return locked


def _lock_parent_food(
    db: Session,
    *,
    family_id: str,
    food: Food,
) -> Food:
    locked = lock_inventory_targets(
        db,
        family_id=family_id,
        food_ids=[food.id],
    ).foods.get(food.id)
    if locked is None:
        raise ValueError("食物不存在或不属于当前家庭")
    return locked


def _lock_food_batches(
    db: Session,
    *,
    family_id: str,
    food_id: str,
) -> list[InventoryItem]:
    return lock_food_inventory_batches(
        db,
        family_id=family_id,
        food_ids=[food_id],
    )


def create_food_inventory_batch(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    food: Food,
    quantity: Decimal | None,
    unit: str | None,
    purchase_date: date,
    expiry_date: date | None = None,
    storage_location: str | None = None,
    status: InventoryStatus | None = None,
    purchase_source: str | None = None,
    notes: str = "",
    low_stock_threshold: Decimal | None = None,
    confirmation_source: InventoryConfirmationSource | None = None,
    confirmed_at: datetime | None = None,
    record_activity: bool = True,
    already_locked: bool = False,
    bump_parent: bool = True,
    enforce_one_decimal: bool = True,
) -> InventoryItem:
    """Create one concrete InventoryItem(target_type='food') batch under a locked Food."""
    if not already_locked:
        food = _lock_parent_food(db, family_id=family_id, food=food)
    if food.archived_at is not None:
        raise InventoryConflictError(
            f"食物“{food.name}”已归档，请先恢复后再操作库存",
            code="food_archived",
        )
    if not is_food_stock_managed(food):
        raise ValueError("只有成品、速食和包装食品支持食物库存操作")
    if quantity is None or quantity <= 0:
        raise ValueError("库存数量必须大于 0")
    if enforce_one_decimal:
        validate_food_stock_quantity_precision(quantity)

    existing_batches = _lock_food_batches(db, family_id=family_id, food_id=food.id)
    active_batches = [batch for batch in existing_batches if remaining_quantity(batch) > 0]
    has_active_stock = bool(active_batches)

    canonical_unit = food_canonical_unit(food)
    if not canonical_unit and active_batches:
        existing_units = sorted(
            {normalize_unit_label(batch.unit) for batch in active_batches if normalize_unit_label(batch.unit)}
        )
        if len(existing_units) == 1:
            canonical_unit = existing_units[0]
            food.default_unit = canonical_unit
        elif len(existing_units) > 1:
            raise ValueError(
                f"当前存在多个不同单位的在库批次（{'、'.join(existing_units)}），请先配置默认单位与换算关系"
            )
    normalized_unit = normalize_unit_label(unit or canonical_unit or "份")
    if not normalized_unit:
        raise ValueError("单位不能为空")

    if canonical_unit:
        if normalized_unit == canonical_unit:
            normalized_quantity = quantize_quantity(quantity)
        else:
            try:
                normalized_quantity = convert_quantity_to_default_unit(
                    quantity,
                    canonical_unit,
                    food.unit_conversions or [],
                    normalized_unit,
                )
            except UnitConversionError as exc:
                if has_active_stock or bool(food.unit_conversions):
                    if not food.unit_conversions:
                        raise ValueError(
                            f"当前库存单位是 {canonical_unit}，请先清空或使用相同单位"
                        ) from exc
                    raise ValueError(str(exc)) from exc
                # 0 active stock and no conversions: allow switching canonical unit cleanly.
                canonical_unit = normalized_unit
                food.default_unit = normalized_unit
                normalized_quantity = quantize_quantity(quantity)
    else:
        canonical_unit = normalized_unit
        food.default_unit = normalized_unit
        normalized_quantity = quantize_quantity(quantity)

    if normalized_quantity <= 0:
        raise ValueError("库存数量必须大于 0")

    cleaned_storage = (
        storage_location.strip()
        if storage_location is not None
        else food_canonical_storage(food)
    )
    resolved_status = status or food_batch_status_for_storage(cleaned_storage)

    threshold = low_stock_threshold
    if food.default_low_stock_threshold is not None:
        threshold = food.default_low_stock_threshold
    elif threshold is not None and threshold > 0 and normalized_unit != canonical_unit:
        try:
            threshold = convert_quantity_to_default_unit(
                threshold,
                canonical_unit,
                food.unit_conversions or [],
                normalized_unit,
            )
        except UnitConversionError as exc:
            raise ValueError(str(exc)) from exc

    entered_quantity = quantize_quantity(quantity)
    item = InventoryItem(
        id=create_id("inventory"),
        family_id=family_id,
        target_type=InventoryTargetType.FOOD.value,
        ingredient_id=None,
        food_id=food.id,
        quantity=normalized_quantity,
        consumed_quantity=Decimal("0"),
        disposed_quantity=Decimal("0"),
        unit=canonical_unit,
        entered_quantity=entered_quantity,
        entered_unit=normalized_unit,
        status=resolved_status,
        purchase_date=purchase_date,
        expiry_date=expiry_date,
        storage_location=cleaned_storage,
        notes=(notes or "").strip(),
        low_stock_threshold=threshold or Decimal("0"),
        last_confirmed_at=confirmed_at,
        last_confirmed_by=user_id if confirmed_at is not None else None,
        last_confirmation_source=confirmation_source if confirmed_at is not None else None,
        created_by=user_id,
        updated_by=user_id,
    )
    item.food = food
    db.add(item)
    # Flush ONLY the new batch so parent Food collection version advances cleanly once.
    db.flush([item])

    if bump_parent:
        if not (food.default_unit or "").strip():
            food.default_unit = canonical_unit
        if cleaned_storage and not (food.default_storage or "").strip():
            food.default_storage = cleaned_storage
        if purchase_source is not None:
            food.purchase_source = purchase_source.strip()

        bump_food_collection(food, user_id=user_id)
        enqueue_search_index_job(
            db,
            family_id=family_id,
            user_id=user_id,
            entity_type="food",
            entity_id=food.id,
            target_name=food.name,
        )
    if record_activity:
        detail = f"补充食物库存 {food.name} {format_food_stock_quantity(quantity, normalized_unit, fallback=f'0{normalized_unit}')}"
        if (notes or "").strip():
            detail = f"{detail}：{notes.strip()}"
        log_activity(
            db,
            family_id=family_id,
            actor_id=user_id,
            action=ActivityAction.UPDATE,
            entity_type="Food",
            entity_id=food.id,
            summary=detail,
        )
    if bump_parent or record_activity:
        db.flush()
    return item


def consume_food_inventory(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    food: Food,
    quantity: Decimal | None,
    unit: str | None,
    today: date,
    inventory_item_id: str | None = None,
    note: str = "",
    record_activity: bool = True,
    already_locked: bool = False,
    bump_parent: bool = True,
    enforce_one_decimal: bool = True,
    include_expired_fallback: bool = True,
) -> dict[str, Any]:
    """Consume Food stock across InventoryItem(target_type='food') batches in FEFO order."""
    if not already_locked:
        food = _lock_parent_food(db, family_id=family_id, food=food)
    if food.archived_at is not None:
        raise InventoryConflictError(
            f"食物“{food.name}”已归档，请先恢复后再操作库存",
            code="food_archived",
        )
    if not is_food_stock_managed(food):
        raise ValueError("只有成品、速食和包装食品支持食物库存操作")
    if quantity is None or quantity <= 0:
        raise ValueError("库存数量必须大于 0")
    if enforce_one_decimal and quantity != quantize_quantity(quantity):
        validate_food_stock_quantity_precision(quantity)

    all_food_batches = _lock_food_batches(db, family_id=family_id, food_id=food.id)
    target_items = all_food_batches
    if inventory_item_id:
        target_items = [item for item in all_food_batches if item.id == inventory_item_id]
        if not target_items:
            raise ValueError("指定库存批次不存在或不属于该食物")

    canonical_unit = food_canonical_unit(food) or (
        normalize_unit_label(target_items[0].unit) if target_items else ""
    )
    normalized_unit = normalize_unit_label(unit or canonical_unit or "份")
    if not normalized_unit:
        raise ValueError("单位不能为空")

    try:
        requested_in_default, available_total, deductions = build_food_consumption_plan(
            food=food,
            items=target_items,
            requested_quantity=quantity,
            unit=normalized_unit,
            today=today,
            prefer_non_expired=True,
            include_expired_fallback=include_expired_fallback,
        )
    except UnitConversionError as exc:
        if canonical_unit and not food.unit_conversions:
            raise ValueError(f"当前库存单位是 {canonical_unit}，不能按 {normalized_unit} 扣减") from exc
        raise ValueError(str(exc)) from exc

    try:
        available_in_requested = (
            available_total
            if not canonical_unit or normalized_unit == canonical_unit
            else convert_quantity_from_default_unit(
                available_total,
                canonical_unit,
                food.unit_conversions or [],
                normalized_unit,
            )
        )
    except UnitConversionError:
        available_in_requested = available_total

    if enforce_one_decimal:
        # Allow exact full-clear of a 2-decimal balance produced by unit conversion (e.g. 1.25 or 0.05),
        # while still enforcing 1-decimal precision on all arbitrary user inputs.
        is_exact_full_clear = (
            available_total > 0
            and quantity == quantize_quantity(quantity)
            and quantize_quantity(quantity) == quantize_quantity(available_in_requested)
        )
        if not is_exact_full_clear:
            validate_food_stock_quantity_precision(quantity)

    if available_total < requested_in_default:
        raise ValueError(
            f"当前最多只能处理 {format_food_stock_quantity(available_in_requested, normalized_unit, fallback=f'0{normalized_unit}')}"
        )

    affected_items: list[InventoryItem] = []
    affected_ids: list[str] = []
    for deduction in deductions:
        deduction.item.consumed_quantity += deduction.quantity
        deduction.item.updated_by = user_id
        affected_items.append(deduction.item)
        affected_ids.append(deduction.item.id)
    if affected_items:
        db.flush(affected_items)

    if bump_parent:
        bump_food_collection(food, user_id=user_id)
        enqueue_search_index_job(
            db,
            family_id=family_id,
            user_id=user_id,
            entity_type="food",
            entity_id=food.id,
            target_name=food.name,
        )
    if record_activity:
        detail = f"记录食用 {food.name} {format_food_stock_quantity(quantity, normalized_unit, fallback=f'0{normalized_unit}')}"
        if (note or "").strip():
            detail = f"{detail}：{note.strip()}"
        log_activity(
            db,
            family_id=family_id,
            actor_id=user_id,
            action=ActivityAction.UPDATE,
            entity_type="Food",
            entity_id=food.id,
            summary=detail,
        )
    if bump_parent:
        db.flush()
    return {
        "operation": "consume",
        "food_id": food.id,
        "food_name": food.name,
        "unit": normalized_unit,
        "quantity": float(quantity),
        "affected_item_ids": affected_ids,
        "affected_items": [
            {
                "inventory_item_id": deduction.item.id,
                "quantity": float(deduction.quantity),
                "remaining_quantity": float(remaining_quantity(deduction.item)),
                "unit": deduction.item.unit,
            }
            for deduction in deductions
        ],
    }


def dispose_food_inventory_quantity(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    food: Food,
    quantity: Decimal | None,
    unit: str | None,
    reason: str,
    today: date,
    inventory_item_id: str | None = None,
    record_activity: bool = True,
    already_locked: bool = False,
    bump_parent: bool = True,
    enforce_one_decimal: bool = True,
) -> dict[str, Any]:
    """Dispose Food stock across InventoryItem(target_type='food') batches (single batch or earliest-first FEFO)."""
    cleaned_reason = (reason or "").strip()
    if not cleaned_reason:
        raise ValueError("请填写处理原因")
    if not already_locked:
        food = _lock_parent_food(db, family_id=family_id, food=food)
    if food.archived_at is not None:
        raise InventoryConflictError(
            f"食物“{food.name}”已归档，请先恢复后再操作库存",
            code="food_archived",
        )
    if not is_food_stock_managed(food):
        raise ValueError("只有成品、速食和包装食品支持食物库存操作")

    all_food_batches = _lock_food_batches(db, family_id=family_id, food_id=food.id)
    target_items = all_food_batches
    if inventory_item_id:
        target_items = [item for item in all_food_batches if item.id == inventory_item_id]
        if not target_items:
            raise ValueError("指定库存批次不存在或不属于该食物")

    canonical_unit = food_canonical_unit(food) or (
        normalize_unit_label(target_items[0].unit) if target_items else ""
    )
    normalized_unit = normalize_unit_label(unit or canonical_unit or "份")
    if not normalized_unit:
        raise ValueError("单位不能为空")

    affected_items: list[InventoryItem] = []
    affected_ids: list[str] = []
    affected_item_details: list[dict[str, Any]] = []
    if quantity is None:
        # Dispose exact remaining_quantity on every active targeted batch without round-tripping
        # through requested_unit (which could round up and fail or round down and leave ghost dust).
        active_targets = [item for item in target_items if remaining_quantity(item) > 0]
        if not active_targets:
            raise ValueError("库存批次已无剩余数量")
        available_in_default = sum(
            (food_item_remaining_in_default(item, food) for item in active_targets),
            Decimal("0"),
        )
        if available_in_default <= 0:
            raise ValueError("库存批次已无剩余数量")
        try:
            requested_quantity = (
                available_in_default
                if not canonical_unit or normalized_unit == canonical_unit
                else convert_quantity_from_default_unit(
                    available_in_default,
                    canonical_unit,
                    food.unit_conversions or [],
                    normalized_unit,
                )
            )
        except UnitConversionError as exc:
            if canonical_unit and not food.unit_conversions:
                raise ValueError(f"当前库存单位是 {canonical_unit}，不能按 {normalized_unit} 处理") from exc
            raise ValueError(str(exc)) from exc
        for item in active_targets:
            disposed_delta = remaining_quantity(item)
            item.disposed_quantity += disposed_delta
            item.updated_by = user_id
            affected_items.append(item)
            affected_ids.append(item.id)
            affected_item_details.append(
                {
                    "inventory_item_id": item.id,
                    "quantity": float(disposed_delta),
                    "remaining_quantity": float(remaining_quantity(item)),
                    "unit": item.unit,
                }
            )
    else:
        if quantity <= 0:
            raise ValueError("库存数量必须大于 0")
        if enforce_one_decimal and quantity != quantize_quantity(quantity):
            validate_food_stock_quantity_precision(quantity)
        requested_quantity = quantity
        try:
            requested_in_default, available_total, deductions = build_food_consumption_plan(
                food=food,
                items=target_items,
                requested_quantity=requested_quantity,
                unit=normalized_unit,
                today=today,
                prefer_non_expired=False,
                include_expired_fallback=True,
            )
        except UnitConversionError as exc:
            if canonical_unit and not food.unit_conversions:
                raise ValueError(f"当前库存单位是 {canonical_unit}，不能按 {normalized_unit} 处理") from exc
            raise ValueError(str(exc)) from exc

        try:
            available_in_requested = (
                available_total
                if not canonical_unit or normalized_unit == canonical_unit
                else convert_quantity_from_default_unit(
                    available_total,
                    canonical_unit,
                    food.unit_conversions or [],
                    normalized_unit,
                )
            )
        except UnitConversionError:
            available_in_requested = available_total

        if enforce_one_decimal:
            is_exact_full_clear = (
                available_total > 0
                and quantity == quantize_quantity(quantity)
                and quantize_quantity(quantity) == quantize_quantity(available_in_requested)
            )
            if not is_exact_full_clear:
                validate_food_stock_quantity_precision(quantity)

        if available_total < requested_in_default:
            raise ValueError(
                f"当前最多只能处理 {format_food_stock_quantity(available_in_requested, normalized_unit, fallback=f'0{normalized_unit}')}"
            )

        for deduction in deductions:
            deduction.item.disposed_quantity += deduction.quantity
            deduction.item.updated_by = user_id
            affected_items.append(deduction.item)
            affected_ids.append(deduction.item.id)
            affected_item_details.append(
                {
                    "inventory_item_id": deduction.item.id,
                    "quantity": float(deduction.quantity),
                    "remaining_quantity": float(remaining_quantity(deduction.item)),
                    "unit": deduction.item.unit,
                }
            )

    if affected_items:
        db.flush(affected_items)

    if bump_parent:
        summary = summarize_food_from_batches(food, all_food_batches, today=today)
        bump_food_collection(food, user_id=user_id)
        enqueue_search_index_job(
            db,
            family_id=family_id,
            user_id=user_id,
            entity_type="food",
            entity_id=food.id,
            target_name=food.name,
        )
    else:
        summary = summarize_food_from_batches(food, all_food_batches, today=today)
    if record_activity:
        log_activity(
            db,
            family_id=family_id,
            actor_id=user_id,
            action=ActivityAction.UPDATE,
            entity_type="Food",
            entity_id=food.id,
            summary=(
                f"处理食物库存 {food.name} "
                f"{format_food_stock_quantity(requested_quantity, normalized_unit, fallback=f'0{normalized_unit}')}："
                f"{cleaned_reason}"
            ),
        )
    if bump_parent:
        db.flush()
    return {
        "operation": "dispose",
        "food_id": food.id,
        "food_name": food.name,
        "inventory_item_id": affected_ids[0] if len(affected_ids) == 1 else inventory_item_id,
        "affected_item_ids": affected_ids,
        "affected_items": affected_item_details,
        "unit": normalized_unit,
        "quantity": float(requested_quantity),
        "reason": cleaned_reason,
        "remaining_quantity": float(summary.total_quantity or Decimal("0")),
    }


def create_inventory_batch(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    ingredient: Ingredient,
    quantity: Decimal | None,
    unit: str | None,
    status: InventoryStatus,
    purchase_date: date,
    expiry_date: date | None,
    storage_location: str,
    notes: str = "",
    low_stock_threshold: Decimal | None = None,
    record_activity: bool = True,
    already_locked: bool = False,
) -> InventoryItem:
    if not already_locked:
        ingredient = _lock_parent_ingredient(db, family_id=family_id, ingredient=ingredient)
    if ingredient.archived_at is not None:
        raise InventoryConflictError(
            f"食材“{ingredient.name}”已归档，请先恢复后再操作库存",
            code="ingredient_archived",
        )
    if not tracks_quantity(ingredient):
        raise PresenceStateRequiredError()
    if quantity is None:
        raise ValueError("库存数量不能为空")
    normalized_unit = normalize_unit_label(unit or "")
    if not normalized_unit:
        raise ValueError("单位不能为空")
    try:
        normalized_quantity = convert_quantity_to_default_unit(
            quantity,
            ingredient.default_unit,
            ingredient.unit_conversions,
            normalized_unit,
        )
    except UnitConversionError as exc:
        raise ValueError(str(exc)) from exc

    threshold = low_stock_threshold
    if ingredient.default_low_stock_threshold is not None:
        threshold = ingredient.default_low_stock_threshold
    elif threshold:
        try:
            threshold = convert_quantity_to_default_unit(
                threshold,
                ingredient.default_unit,
                ingredient.unit_conversions,
                normalized_unit,
            )
        except UnitConversionError as exc:
            raise ValueError(str(exc)) from exc
    entered_quantity = quantize_quantity(quantity)

    item = InventoryItem(
        id=create_id("inventory"),
        family_id=family_id,
        ingredient_id=ingredient.id,
        quantity=normalized_quantity,
        consumed_quantity=Decimal("0"),
        disposed_quantity=Decimal("0"),
        unit=ingredient.default_unit,
        entered_quantity=entered_quantity,
        entered_unit=normalized_unit,
        status=status,
        purchase_date=purchase_date,
        expiry_date=expiry_date,
        storage_location=storage_location,
        notes=notes,
        low_stock_threshold=threshold or Decimal("0"),
        created_by=user_id,
        updated_by=user_id,
    )
    item.ingredient = ingredient
    db.add(item)
    bump_ingredient_collection(ingredient, user_id=user_id)
    db.flush()
    if record_activity:
        log_activity(
            db,
            family_id=family_id,
            actor_id=user_id,
            action=ActivityAction.CREATE,
            entity_type="InventoryItem",
            entity_id=item.id,
            summary=f"录入库存 {ingredient.name} {float(quantity or 0):g}{normalized_unit}",
        )
    return item


def consume_ingredient_inventory(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    ingredient: Ingredient,
    quantity: Decimal | None,
    unit: str | None,
    today: date,
    inventory_item_id: str | None = None,
    record_activity: bool = True,
    already_locked: bool = False,
    bump_parent: bool = True,
) -> dict:
    if not already_locked:
        ingredient = _lock_parent_ingredient(db, family_id=family_id, ingredient=ingredient)
    if ingredient.archived_at is not None:
        raise InventoryConflictError(
            f"食材“{ingredient.name}”已归档，请先恢复后再操作库存",
            code="ingredient_archived",
        )
    if not tracks_quantity(ingredient):
        raise PresenceStateRequiredError()

    if quantity is None:
        raise ValueError("消费数量不能为空")
    normalized_unit = normalize_unit_label(unit or "")
    if not normalized_unit:
        raise ValueError("单位不能为空")
    items = list(
        db.scalars(
            select(InventoryItem)
            .where(
                InventoryItem.family_id == family_id,
                InventoryItem.ingredient_id == ingredient.id,
            )
            .order_by(InventoryItem.id.asc())
            .with_for_update()
        )
    )
    if inventory_item_id:
        items = [item for item in items if item.id == inventory_item_id]
        if not items:
            raise ValueError("指定库存批次不存在或不属于该食材")
    try:
        requested_in_default, available_total, deductions = build_ingredient_consumption_plan(
            ingredient=ingredient,
            items=items,
            requested_quantity=quantity,
            unit=normalized_unit,
            today=today,
        )
    except UnitConversionError as exc:
        raise ValueError(str(exc)) from exc
    if available_total < requested_in_default:
        try:
            available_in_requested = convert_quantity_from_default_unit(
                available_total,
                ingredient.default_unit,
                ingredient.unit_conversions,
                normalized_unit,
            )
        except UnitConversionError:
            available_in_requested = available_total
        raise ValueError(f"当前最多只能消费 {float(available_in_requested):g}{normalized_unit}")
    affected_ids: list[str] = []
    for deduction in deductions:
        deduction.item.consumed_quantity += deduction.quantity
        deduction.item.updated_by = user_id
        affected_ids.append(deduction.item.id)
    if affected_ids and bump_parent:
        bump_ingredient_collection(ingredient, user_id=user_id)
    if record_activity:
        log_activity(
            db,
            family_id=family_id,
            actor_id=user_id,
            action=ActivityAction.UPDATE,
            entity_type="Ingredient",
            entity_id=ingredient.id,
            summary=f"消费食材 {ingredient.name} {float(quantity):g}{normalized_unit}",
        )
    return {
        "operation": "consume",
        "ingredient_id": ingredient.id,
        "ingredient_name": ingredient.name,
        "unit": normalized_unit,
        "quantity": float(quantity),
        "affected_item_ids": affected_ids,
        "affected_items": [
            {
                "inventory_item_id": deduction.item.id,
                "quantity": float(deduction.quantity),
                "remaining_quantity": float(remaining_quantity(deduction.item)),
                "unit": deduction.item.unit,
            }
            for deduction in deductions
        ],
    }


def dispose_inventory_quantity(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    item: InventoryItem,
    quantity: Decimal | None,
    unit: str | None,
    reason: str,
    record_activity: bool = True,
    expected_row_version: int | None = None,
    already_locked: bool = False,
    bump_parent: bool = True,
) -> dict:
    """Dispose quantity from a batch with parent-first locking.

    Callers must not hold an InventoryItem row lock before this entrypoint unless
    they already locked Ingredient first (set already_locked=True).
    """
    reason = reason.strip()
    if not reason:
        raise ValueError("请填写销毁原因")

    if already_locked:
        if item.target_type != InventoryTargetType.INGREDIENT.value or item.ingredient_id is None:
            raise ValueError("库存批次不存在或不属于当前家庭")
        ingredient = item.ingredient
        if ingredient is None or ingredient.id != item.ingredient_id:
            ingredient = require_ingredient(
                db,
                family_id=family_id,
                ingredient_id=item.ingredient_id,
            )
            item.ingredient = ingredient
    else:
        # Discover ingredient_id without locking child first, then lock parent→child.
        provisional = item
        if provisional.target_type != InventoryTargetType.INGREDIENT.value:
            raise ValueError("库存批次不存在或不属于当前家庭")
        if provisional.ingredient_id is None:
            provisional = require_inventory_item(
                db,
                family_id=family_id,
                inventory_item_id=item.id,
                for_update=False,
            )
        if provisional.target_type != InventoryTargetType.INGREDIENT.value or provisional.ingredient_id is None:
            raise ValueError("库存批次不存在或不属于当前家庭")
        locked = lock_inventory_targets(
            db,
            family_id=family_id,
            ingredient_ids=[provisional.ingredient_id],
            inventory_item_ids=[item.id],
        )
        ingredient = locked.ingredients.get(provisional.ingredient_id)
        locked_item = locked.inventory_items.get(item.id)
        if ingredient is None or locked_item is None:
            raise ValueError("库存批次不存在或不属于当前家庭")
        item = locked_item
        item.ingredient = ingredient

    if expected_row_version is not None:
        require_expected_version(
            item,
            expected_row_version,
            entity_type="inventory_item",
            entity_id=item.id,
        )
    if ingredient.archived_at is not None:
        raise InventoryConflictError(
            f"食材“{ingredient.name}”已归档，请先恢复后再处理库存",
            code="ingredient_archived",
        )

    if not tracks_quantity(ingredient):
        raise PresenceStateRequiredError()
    available_in_default = inventory_remaining_in_default(item, ingredient)
    if available_in_default <= 0:
        raise ValueError("库存批次已无剩余数量")
    requested_unit = normalize_unit_label(unit or item.unit)
    if not requested_unit:
        raise ValueError("单位不能为空")
    if quantity is None:
        requested_in_default = available_in_default
        requested_quantity = convert_quantity_from_default_unit(
            available_in_default,
            ingredient.default_unit,
            ingredient.unit_conversions,
            requested_unit,
        )
    else:
        requested_quantity = quantity
        if requested_quantity <= 0:
            raise ValueError("销毁数量必须大于 0")
        try:
            requested_in_default = convert_quantity_to_default_unit(
                requested_quantity,
                ingredient.default_unit,
                ingredient.unit_conversions,
                requested_unit,
            )
        except UnitConversionError as exc:
            raise ValueError(str(exc)) from exc
        if requested_in_default <= 0:
            raise ValueError("销毁数量换算后小于最小计量精度（0.01），请调整数量或单位")
    if requested_in_default > available_in_default:
        available_in_requested = convert_quantity_from_default_unit(
            available_in_default,
            ingredient.default_unit,
            ingredient.unit_conversions,
            requested_unit,
        )
        raise ValueError(f"当前最多只能销毁 {float(available_in_requested):g}{requested_unit}")
    disposed_in_item_unit = convert_quantity_from_default_unit(
        requested_in_default,
        ingredient.default_unit,
        ingredient.unit_conversions,
        item.unit,
    )
    if disposed_in_item_unit <= 0:
        raise ValueError("销毁数量换算后小于批次最小计量精度（0.01），请调整数量或单位")
    item.disposed_quantity += disposed_in_item_unit
    item.updated_by = user_id
    if bump_parent:
        bump_ingredient_collection(ingredient, user_id=user_id)
    remaining = remaining_quantity(item)
    if record_activity:
        log_activity(
            db,
            family_id=family_id,
            actor_id=user_id,
            action=ActivityAction.UPDATE,
            entity_type="InventoryItem",
            entity_id=item.id,
            summary=f"销毁库存 {ingredient.name} {float(requested_quantity):g}{requested_unit}：{reason}",
        )
    return {
        "operation": "dispose",
        "ingredient_id": ingredient.id,
        "ingredient_name": ingredient.name,
        "inventory_item_id": item.id,
        "unit": requested_unit,
        "quantity": float(requested_quantity),
        "reason": reason,
        "remaining_quantity": float(remaining),
    }


def _operation_target_type(operation: dict[str, Any]) -> Literal["ingredient", "food"]:
    raw = str(operation.get("target_type") or "").strip().lower()
    if raw == InventoryTargetType.FOOD.value or (not raw and operation.get("food_id") and not operation.get("ingredient_id")):
        return "food"
    if raw in {"", InventoryTargetType.INGREDIENT.value}:
        return "ingredient"
    raise ValueError(f"不支持的库存操作目标类型: {raw}")


def hash_inventory_quantity_request(
    *,
    operation_type: Literal["consume", "dispose"],
    ingredient_id: str | None = None,
    food_id: str | None = None,
    target_type: Literal["ingredient", "food"] = "ingredient",
    inventory_item_id: str | None,
    quantity: Decimal | None,
    unit: str | None,
    reason: str = "",
    note: str = "",
    expected_row_version: int | None = None,
) -> str:
    if target_type == "food":
        payload: dict[str, Any] = {
            "operation_type": operation_type,
            "target_type": "food",
            "food_id": str(food_id or ""),
            "inventory_item_id": inventory_item_id,
            "quantity": quantity,
            "unit": normalize_unit_label(unit or "") or None,
            "reason": reason.strip(),
        }
    else:
        payload = {
            "operation_type": operation_type,
            "ingredient_id": str(ingredient_id or ""),
            "inventory_item_id": inventory_item_id,
            "quantity": quantity,
            "unit": normalize_unit_label(unit or "") or None,
            "reason": reason.strip(),
        }
    cleaned_note = note.strip()
    if cleaned_note:
        payload["note"] = cleaned_note
    if expected_row_version is not None:
        payload["expected_row_version"] = int(expected_row_version)
    return canonical_request_hash(payload)


def build_quantity_operation_summary(
    operation_type: Literal["consume", "dispose"],
    quantity: Decimal | None,
    unit: str | None,
) -> InventoryOperationDisplaySummary:
    label = "消耗" if operation_type == "consume" else "销毁"
    amount = "全部" if quantity is None else f"{float(quantity):g}{normalize_unit_label(unit or '')}"
    return InventoryOperationDisplaySummary(
        title=f"{label}库存",
        description=f"{label} {amount}",
        adjusted_count=1,
    )


def _quantity_batch_request_hash(operations: list[dict[str, Any]]) -> str:
    normalized: list[dict[str, Any]] = []
    for operation in operations:
        target_type = _operation_target_type(operation)
        if target_type == "food":
            entry: dict[str, Any] = {
                "operation_type": str(operation["operation_type"]),
                "target_type": "food",
                "food_id": str(operation["food_id"]),
                "inventory_item_id": operation.get("inventory_item_id"),
                "quantity": operation.get("quantity"),
                "unit": normalize_unit_label(str(operation.get("unit") or "")) or None,
                "reason": str(operation.get("reason") or "").strip(),
            }
        else:
            entry = {
                "operation_type": str(operation["operation_type"]),
                "ingredient_id": str(operation["ingredient_id"]),
                "inventory_item_id": operation.get("inventory_item_id"),
                "quantity": operation.get("quantity"),
                "unit": normalize_unit_label(str(operation.get("unit") or "")) or None,
                "reason": str(operation.get("reason") or "").strip(),
            }
        cleaned_note = str(operation.get("note") or "").strip()
        if cleaned_note:
            entry["note"] = cleaned_note
        if operation.get("expected_row_version") is not None:
            entry["expected_row_version"] = int(operation["expected_row_version"])
        normalized.append(entry)
    return canonical_request_hash({"operations": normalized})


def compute_quantity_operations_request_hash(operations: list[dict[str, Any]]) -> str:
    if len(operations) == 1:
        only = operations[0]
        action = cast(Literal["consume", "dispose"], str(only.get("operation_type") or ""))
        only_target_type = _operation_target_type(only)
        quantity = only.get("quantity")
        parsed_quantity = (
            quantity if isinstance(quantity, Decimal) or quantity is None else Decimal(str(quantity))
        )
        return hash_inventory_quantity_request(
            operation_type=action,
            target_type=only_target_type,
            ingredient_id=str(only["ingredient_id"]) if only_target_type == "ingredient" else None,
            food_id=str(only["food_id"]) if only_target_type == "food" else None,
            inventory_item_id=(
                str(only["inventory_item_id"]) if only.get("inventory_item_id") else None
            ),
            quantity=parsed_quantity,
            unit=str(only.get("unit") or "") or None,
            reason=str(only.get("reason") or ""),
            note=str(only.get("note") or ""),
            expected_row_version=(
                int(only["expected_row_version"])
                if only.get("expected_row_version") is not None
                else None
            ),
        )
    return _quantity_batch_request_hash(operations)


def apply_inventory_quantity_operations(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    operations: list[dict[str, Any]],
    client_request_id: str,
    now: datetime,
    revertible_until: datetime | None = None,
    lock_and_validate: Callable[[], LockedInventoryTargets] | None = None,
    reject_reverted_replay: bool = False,
    request_hash_override: str | None = None,
) -> InventoryOperation:
    """Apply a consume/dispose (or mixed consume+dispose) batch and record one atomic snapshot ledger."""
    if not operations:
        raise ValueError("库存数量操作不能为空")
    action_values = {str(item.get("operation_type") or "") for item in operations}
    if not action_values or not action_values <= {"consume", "dispose"}:
        raise ValueError("库存数量操作仅支持 consume 或 dispose")
    if len(action_values) == 1:
        single_action = cast(Literal["consume", "dispose"], next(iter(action_values)))
        operation_type = InventoryOperationType(single_action)
        if len(operations) == 1:
            only = operations[0]
            quantity = only.get("quantity")
            parsed_summary_quantity = (
                quantity if isinstance(quantity, Decimal) or quantity is None else Decimal(str(quantity))
            )
            summary = build_quantity_operation_summary(
                single_action,
                parsed_summary_quantity,
                str(only.get("unit") or "") or None,
            )
        else:
            summary = InventoryOperationDisplaySummary(
                title="消耗库存" if single_action == "consume" else "销毁库存",
                description=f"处理 {len(operations)} 项",
                adjusted_count=len(operations),
            )
    else:
        operation_type = InventoryOperationType.ADJUSTMENT
        summary = InventoryOperationDisplaySummary(
            title="消耗与销毁库存",
            description=f"处理 {len(operations)} 项",
            adjusted_count=len(operations),
        )
    request_hash = request_hash_override or compute_quantity_operations_request_hash(operations)
    ledger, created = claim_inventory_operation(
        db,
        family_id=family_id,
        actor_id=actor_user_id,
        operation_type=operation_type,
        client_request_id=client_request_id,
        request_hash=request_hash,
        summary=summary,
        applied_at=now,
        revertible_until=revertible_until,
    )
    if not created:
        if reject_reverted_replay and ledger.status == InventoryOperationStatus.REVERTED:
            raise InventoryConflictError(
                "该请求对应的库存变更已被撤销，请使用新的请求标识",
                code="operation_reverted",
            )
        return ledger

    requested_ingredient_ids = [
        str(item.get("ingredient_id") or "")
        for item in operations
        if _operation_target_type(item) == "ingredient"
    ]
    if any(not item_id.strip() for item_id in requested_ingredient_ids):
        raise InventoryTargetNotFoundError("食材不存在或不属于当前家庭")
    requested_food_ids = [
        str(item.get("food_id") or "")
        for item in operations
        if _operation_target_type(item) == "food"
    ]
    if any(not item_id.strip() for item_id in requested_food_ids):
        raise InventoryTargetNotFoundError("食物不存在或不属于当前家庭")
    ingredient_ids = sorted(set(requested_ingredient_ids))
    food_ids = sorted(set(requested_food_ids))
    inventory_item_ids = sorted(
        {str(item["inventory_item_id"]) for item in operations if item.get("inventory_item_id")}
    )
    locked = None
    if lock_and_validate is not None:
        locked = lock_and_validate()
    if locked is None:
        locked = lock_inventory_targets(
            db,
            family_id=family_id,
            ingredient_ids=ingredient_ids,
            food_ids=food_ids,
            inventory_item_ids=inventory_item_ids,
        )
    # Guard MySQL case-insensitive collation matches: require exact PK match.
    for ingredient_id in ingredient_ids:
        if ingredient_id not in locked.ingredients:
            raise InventoryTargetNotFoundError("食材不存在或不属于当前家庭")
    for food_id in food_ids:
        if food_id not in locked.foods:
            raise InventoryTargetNotFoundError("食物不存在或不属于当前家庭")

    family_today = today_for_family(family_id)
    food_today_by_id: dict[str, date] = {}
    for operation in operations:
        if _operation_target_type(operation) == "food":
            op_food_id = str(operation["food_id"])
            op_today = operation.get("today")
            if isinstance(op_today, date) and op_food_id not in food_today_by_id:
                food_today_by_id[op_food_id] = op_today

    # Consume/dispose without an explicit batch may span several rows. Lock and snapshot
    # every current child under the already locked parents, then persist only rows
    # whose snapshot actually changed.
    all_items: list[InventoryItem] = []
    if ingredient_ids:
        all_items.extend(
            db.scalars(
                select(InventoryItem)
                .where(
                    InventoryItem.family_id == family_id,
                    InventoryItem.target_type == InventoryTargetType.INGREDIENT.value,
                    InventoryItem.ingredient_id.in_(ingredient_ids),
                )
                .order_by(InventoryItem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
    if food_ids:
        all_items.extend(
            lock_food_inventory_batches(
                db,
                family_id=family_id,
                food_ids=food_ids,
            )
        )
    all_items.sort(key=lambda value: value.id)
    for item in all_items:
        locked.inventory_items[item.id] = item

    ingredient_before_versions = {
        ingredient_id: int(locked.ingredients[ingredient_id].row_version)
        for ingredient_id in ingredient_ids
    }
    food_before_versions = {
        food_id: int(locked.foods[food_id].row_version)
        for food_id in food_ids
    }
    item_before = {item.id: snapshot_inventory_item(item) for item in all_items}
    results: list[dict[str, Any]] = []
    for item in operations:
        item_action = str(item.get("operation_type") or "")
        target_type = _operation_target_type(item)
        quantity = item.get("quantity")
        parsed_quantity = (
            quantity
            if isinstance(quantity, Decimal) or quantity is None
            else Decimal(str(quantity))
        )
        if target_type == "food":
            food = locked.foods[str(item["food_id"])]
            raw_unit = item.get("unit")
            resolved_food_unit = str(raw_unit).strip() if isinstance(raw_unit, str) and raw_unit.strip() else None
            if item_action == "consume":
                result = consume_food_inventory(
                    db,
                    family_id=family_id,
                    user_id=actor_user_id,
                    food=food,
                    quantity=parsed_quantity,
                    unit=resolved_food_unit,
                    today=item.get("today") or family_today,
                    inventory_item_id=item.get("inventory_item_id"),
                    note=str(item.get("note") or ""),
                    already_locked=True,
                    bump_parent=False,
                    enforce_one_decimal=bool(item.get("enforce_one_decimal", False)),
                )
            else:
                result = dispose_food_inventory_quantity(
                    db,
                    family_id=family_id,
                    user_id=actor_user_id,
                    food=food,
                    quantity=parsed_quantity,
                    unit=resolved_food_unit,
                    reason=str(item["reason"]) if "reason" in item else "库存处理",
                    today=item.get("today") or family_today,
                    inventory_item_id=item.get("inventory_item_id"),
                    already_locked=True,
                    bump_parent=False,
                    enforce_one_decimal=bool(item.get("enforce_one_decimal", False)),
                )
            results.append(result)
            continue

        ingredient = locked.ingredients[str(item["ingredient_id"])]
        if item_action == "consume":
            raw_ing_unit = item.get("unit")
            if item.get("allow_default_unit_fallback", True):
                resolved_ing_unit = str(raw_ing_unit or ingredient.default_unit)
            else:
                resolved_ing_unit = str(raw_ing_unit) if raw_ing_unit is not None else None
            result = consume_ingredient_inventory(
                db,
                family_id=family_id,
                user_id=actor_user_id,
                ingredient=ingredient,
                quantity=parsed_quantity,
                unit=resolved_ing_unit,
                today=item.get("today") or now.date(),
                inventory_item_id=item.get("inventory_item_id"),
                already_locked=True,
                bump_parent=False,
            )
        else:
            inventory_item_id = str(item.get("inventory_item_id") or "")
            inventory_item = locked.inventory_items.get(inventory_item_id)
            if inventory_item is None or inventory_item.ingredient_id != ingredient.id:
                raise ValueError("库存批次不存在或不属于当前家庭")
            inventory_item.ingredient = ingredient
            expected_item_version = (
                int(item["expected_row_version"])
                if item.get("expected_row_version") is not None
                else None
            )
            result = dispose_inventory_quantity(
                db,
                family_id=family_id,
                user_id=actor_user_id,
                item=inventory_item,
                quantity=parsed_quantity,
                unit=str(item.get("unit") or inventory_item.unit),
                reason=str(item.get("reason") or "库存处理"),
                expected_row_version=expected_item_version,
                already_locked=True,
                bump_parent=False,
            )
        results.append(result)

    db.flush()
    sequence = 1
    changed_ingredient_ids: set[str] = set()
    changed_food_ids: set[str] = set()
    for item in sorted(all_items, key=lambda value: value.id):
        before = item_before[item.id]
        after = snapshot_inventory_item(item)
        if before == after:
            continue
        if item.target_type == InventoryTargetType.FOOD.value and item.food_id:
            changed_food_ids.add(item.food_id)
        elif item.ingredient_id:
            changed_ingredient_ids.add(item.ingredient_id)
        record_operation_line(
            db,
            operation=ledger,
            sequence=sequence,
            entity_type=InventoryOperationEntityType.INVENTORY_ITEM,
            entity_id=item.id,
            change_type=InventoryOperationChangeType.UPDATE,
            before_snapshot=before,
            after_snapshot=after,
            before_row_version=int(before["row_version"]),
            after_row_version=int(after["row_version"]),
        )
        sequence += 1
    if sequence == 1:
        raise ValueError("本次库存操作未产生可记录的数量变更，请调整数量或单位")
    for food_id in sorted(changed_food_ids):
        food = locked.foods[food_id]
        bump_food_collection(food, user_id=actor_user_id)
        enqueue_search_index_job(
            db,
            family_id=family_id,
            user_id=actor_user_id,
            entity_type="food",
            entity_id=food.id,
            target_name=food.name,
        )
        db.flush([food])
        record_food_collection_guard(
            db,
            operation=ledger,
            sequence=sequence,
            food=food,
            before_row_version=food_before_versions[food_id],
            after_row_version=int(food.row_version),
        )
        sequence += 1
    for ingredient_id in sorted(changed_ingredient_ids):
        ingredient = locked.ingredients[ingredient_id]
        bump_ingredient_collection(ingredient, user_id=actor_user_id)
        db.flush([ingredient])
        record_ingredient_collection_guard(
            db,
            operation=ledger,
            sequence=sequence,
            ingredient=ingredient,
            before_row_version=ingredient_before_versions[ingredient_id],
            after_row_version=int(ingredient.row_version),
        )
        sequence += 1

    ledger.status = InventoryOperationStatus.APPLIED
    ledger.summary_json = {
        **summary.model_dump(mode="json"),
        "result_payload": {"operations": results},
    }
    db.flush()
    return ledger


def apply_inventory_quantity_operation(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    operation_type: Literal["consume", "dispose"],
    ingredient_id: str,
    inventory_item_id: str | None,
    quantity: Decimal | None,
    unit: str | None,
    client_request_id: str,
    now: datetime,
    revertible_until: datetime | None = None,
    reason: str = "",
) -> InventoryOperation:
    return apply_inventory_quantity_operations(
        db,
        family_id=family_id,
        actor_user_id=actor_user_id,
        operations=[
            {
                "operation_type": operation_type,
                "ingredient_id": ingredient_id,
                "inventory_item_id": inventory_item_id,
                "quantity": quantity,
                "unit": unit,
                "reason": reason,
            }
        ],
        client_request_id=client_request_id,
        now=now,
        revertible_until=revertible_until,
    )


def _effective_rest_client_request_id(prefix: str, client_request_id: str | None) -> str:
    if client_request_id is not None and client_request_id.strip():
        return client_request_id.strip()
    return f"rest-{prefix}-{uuid4().hex}"


def _serialize_food_response_snapshot(
    db: Session,
    *,
    family_id: str,
    food: Food,
    current_read: bool = True,
) -> dict[str, Any]:
    from app.repos.media import get_food_media_map
    from app.services.food_inventory import load_food_stock_summary
    from app.services.serializers import serialize_food

    media_map = get_food_media_map(db, family_id=family_id, food_ids=[food.id], foods=[food])
    stock_summary = load_food_stock_summary(
        db,
        family_id=family_id,
        food=food,
        current_read=current_read,
    )
    return jsonable_encoder(serialize_food(food, media_map, stock_summary=stock_summary))


def _refresh_food_snapshot_media(
    db: Session,
    *,
    family_id: str,
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    """Return a copy of a saved Food response snapshot with freshly signed media URLs."""
    from app.models.domain import MediaAsset
    from app.services.serializers import serialize_media

    refreshed = dict(snapshot)
    raw_images = refreshed.get("images")
    if not isinstance(raw_images, list) or not raw_images:
        return refreshed
    image_ids = [
        str(item["id"])
        for item in raw_images
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip()
    ]
    if not image_ids:
        return refreshed
    assets_by_id = {
        asset.id: asset
        for asset in db.scalars(
            select(MediaAsset).where(
                MediaAsset.family_id == family_id,
                MediaAsset.id.in_(sorted(set(image_ids))),
            )
        )
    }
    updated_images: list[Any] = []
    for item in raw_images:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            asset = assets_by_id.get(item["id"])
            if asset is not None:
                updated_images.append(jsonable_encoder(serialize_media(asset)))
                continue
        updated_images.append(item)
    refreshed["images"] = updated_images
    return refreshed


def _serialize_inventory_item_response_snapshot(item: InventoryItem) -> dict[str, Any]:
    from app.services.serializers import serialize_inventory_item

    return jsonable_encoder(serialize_inventory_item(item))


def create_inventory_batch_with_ledger(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    ingredient_id: str,
    quantity: Decimal | None,
    unit: str | None,
    status: InventoryStatus,
    purchase_date: date,
    expiry_date: date | None,
    storage_location: str,
    notes: str = "",
    low_stock_threshold: Decimal | None = None,
    client_request_id: str | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], InventoryOperation]:
    """Create one ingredient inventory batch and record an atomic BATCH_CREATE ledger."""
    effective_now = now or utcnow()
    effective_request_id = _effective_rest_client_request_id("batch-create", client_request_id)
    normalized_unit = normalize_unit_label(unit or "")
    request_hash = canonical_request_hash(
        {
            "operation_type": InventoryOperationType.BATCH_CREATE.value,
            "ingredient_id": ingredient_id,
            "quantity": quantity,
            "unit": normalized_unit or None,
            "status": status.value if isinstance(status, InventoryStatus) else str(status),
            "purchase_date": purchase_date,
            "expiry_date": expiry_date,
            "storage_location": storage_location,
            "notes": notes,
            "low_stock_threshold": low_stock_threshold,
        }
    )
    amount_label = (
        f"{float(quantity):g}{normalized_unit}"
        if quantity is not None
        else normalized_unit
    )
    provisional_summary = InventoryOperationDisplaySummary(
        title="新增库存批次",
        description=f"录入 {amount_label}" if amount_label else "新增库存批次",
        adjusted_count=1,
    )
    ledger, created = claim_inventory_operation(
        db,
        family_id=family_id,
        actor_id=user_id,
        operation_type=InventoryOperationType.BATCH_CREATE,
        client_request_id=effective_request_id,
        request_hash=request_hash,
        summary=provisional_summary,
        applied_at=effective_now,
    )
    if not created:
        if ledger.status == InventoryOperationStatus.REVERTED:
            raise InventoryConflictError(
                "该请求对应的库存变更已被撤销，请使用新的请求标识",
                code="operation_reverted",
            )
        payload = (ledger.summary_json or {}).get("result_payload") or {}
        saved_response = payload.get("response")
        if isinstance(saved_response, dict):
            return dict(saved_response), ledger
        created_item_id = payload.get("inventory_item_id")
        if not isinstance(created_item_id, str) or not created_item_id:
            raise InventoryConflictError(
                "该请求对应的库存批次记录不完整，请使用新的请求标识",
                code="operation_target_missing",
            )
        existing_item = db.scalar(
            select(InventoryItem)
            .where(InventoryItem.family_id == family_id, InventoryItem.id == created_item_id)
            .options(selectinload(InventoryItem.ingredient), selectinload(InventoryItem.food))
        )
        if existing_item is None:
            raise InventoryConflictError(
                "该请求对应的库存批次已不存在，请使用新的请求标识",
                code="operation_target_missing",
            )
        return _serialize_inventory_item_response_snapshot(existing_item), ledger

    if not ingredient_id or not ingredient_id.strip():
        raise InventoryTargetNotFoundError("食材不存在或不属于当前家庭")
    locked = lock_inventory_targets(
        db,
        family_id=family_id,
        ingredient_ids=[ingredient_id],
    )
    ingredient = locked.ingredients.get(ingredient_id)
    if ingredient is None:
        raise InventoryTargetNotFoundError("食材不存在或不属于当前家庭")
    before_ingredient_version = int(ingredient.row_version)
    item = create_inventory_batch(
        db,
        family_id=family_id,
        user_id=user_id,
        ingredient=ingredient,
        quantity=quantity,
        unit=unit,
        status=status,
        purchase_date=purchase_date,
        expiry_date=expiry_date,
        storage_location=storage_location,
        notes=notes,
        low_stock_threshold=low_stock_threshold,
        already_locked=True,
    )
    db.flush()
    after_snapshot = snapshot_inventory_item(item)
    record_operation_line(
        db,
        operation=ledger,
        sequence=1,
        entity_type=InventoryOperationEntityType.INVENTORY_ITEM,
        entity_id=item.id,
        change_type=InventoryOperationChangeType.CREATE,
        before_snapshot=None,
        after_snapshot=after_snapshot,
        before_row_version=None,
        after_row_version=int(item.row_version),
    )
    record_ingredient_collection_guard(
        db,
        operation=ledger,
        sequence=2,
        ingredient=ingredient,
        before_row_version=before_ingredient_version,
        after_row_version=int(ingredient.row_version),
    )
    response_snapshot = _serialize_inventory_item_response_snapshot(item)
    final_summary = InventoryOperationDisplaySummary(
        title="新增库存批次",
        description=f"录入 {ingredient.name} {amount_label}".strip(),
        adjusted_count=1,
    )
    ledger.status = InventoryOperationStatus.APPLIED
    ledger.summary_json = {
        **final_summary.model_dump(mode="json"),
        "result_payload": {
            "inventory_item_id": item.id,
            "response": response_snapshot,
        },
    }
    db.flush()
    return response_snapshot, ledger


def dispose_inventory_batch_with_ledger(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    inventory_item_id: str,
    expected_row_version: int,
    quantity: Decimal | None,
    unit: str | None,
    reason: str,
    client_request_id: str | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], InventoryOperation]:
    """Claim ledger FIRST, then discover/lock Ingredient -> InventoryItem and dispose atomically."""
    effective_now = now or utcnow()
    effective_request_id = _effective_rest_client_request_id("dispose", client_request_id)
    normalized_unit = normalize_unit_label(unit or "") or None
    request_hash = canonical_request_hash(
        {
            "operation_type": InventoryOperationType.DISPOSE.value,
            "inventory_item_id": inventory_item_id,
            "expected_row_version": int(expected_row_version),
            "quantity": quantity,
            "unit": normalized_unit,
            "reason": reason.strip(),
        }
    )
    summary = build_quantity_operation_summary("dispose", quantity, normalized_unit)
    ledger, created = claim_inventory_operation(
        db,
        family_id=family_id,
        actor_id=user_id,
        operation_type=InventoryOperationType.DISPOSE,
        client_request_id=effective_request_id,
        request_hash=request_hash,
        summary=summary,
        applied_at=effective_now,
    )
    if not created:
        if ledger.status == InventoryOperationStatus.REVERTED:
            raise InventoryConflictError(
                "该请求对应的库存变更已被撤销，请使用新的请求标识",
                code="operation_reverted",
            )
        result_ops = ((ledger.summary_json or {}).get("result_payload") or {}).get("operations") or []
        if result_ops and isinstance(result_ops[0], dict):
            return dict(result_ops[0]), ledger
        raise InventoryConflictError(
            "该请求对应的库存变更记录不完整，请使用新的请求标识",
            code="operation_target_missing",
        )

    if not inventory_item_id or not inventory_item_id.strip():
        raise ValueError("库存批次不存在或不属于当前家庭")
    provisional = require_inventory_item(
        db,
        family_id=family_id,
        inventory_item_id=inventory_item_id,
        for_update=False,
    )
    if (
        provisional.id != inventory_item_id
        or provisional.target_type != InventoryTargetType.INGREDIENT.value
        or provisional.ingredient_id is None
    ):
        raise ValueError("库存批次不存在或不属于当前家庭")
    locked = lock_inventory_targets(
        db,
        family_id=family_id,
        ingredient_ids=[provisional.ingredient_id],
        inventory_item_ids=[provisional.id],
    )
    ingredient = locked.ingredients.get(provisional.ingredient_id)
    item = locked.inventory_items.get(provisional.id)
    if (
        ingredient is None
        or item is None
        or item.target_type != InventoryTargetType.INGREDIENT.value
        or item.ingredient_id != ingredient.id
    ):
        raise ValueError("库存批次不存在或不属于当前家庭")
    item.ingredient = ingredient
    before_ingredient_version = int(ingredient.row_version)
    before_snapshot = snapshot_inventory_item(item)
    result = dispose_inventory_quantity(
        db,
        family_id=family_id,
        user_id=user_id,
        item=item,
        quantity=quantity,
        unit=unit,
        reason=reason,
        expected_row_version=expected_row_version,
        already_locked=True,
        bump_parent=False,
    )
    db.flush([item])
    after_snapshot = snapshot_inventory_item(item)
    record_operation_line(
        db,
        operation=ledger,
        sequence=1,
        entity_type=InventoryOperationEntityType.INVENTORY_ITEM,
        entity_id=item.id,
        change_type=InventoryOperationChangeType.UPDATE,
        before_snapshot=before_snapshot,
        after_snapshot=after_snapshot,
        before_row_version=int(before_snapshot["row_version"]),
        after_row_version=int(after_snapshot["row_version"]),
    )
    bump_ingredient_collection(ingredient, user_id=user_id)
    db.flush([ingredient])
    record_ingredient_collection_guard(
        db,
        operation=ledger,
        sequence=2,
        ingredient=ingredient,
        before_row_version=before_ingredient_version,
        after_row_version=int(ingredient.row_version),
    )
    ledger.status = InventoryOperationStatus.APPLIED
    ledger.summary_json = {
        **summary.model_dump(mode="json"),
        "result_payload": {"operations": [result]},
    }
    db.flush()
    return result, ledger


def restock_food_inventory_with_ledger(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    food_id: str,
    expected_row_version: int,
    quantity: Decimal,
    unit: str | None,
    purchase_date: date,
    expiry_date: date | None = None,
    purchase_source: str | None = None,
    storage_location: str | None = None,
    notes: str = "",
    client_request_id: str | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], InventoryOperation]:
    """Restock a managed Food via a new batch and record an atomic RESTOCK ledger."""
    effective_now = now or utcnow()
    effective_request_id = _effective_rest_client_request_id("food-restock", client_request_id)
    normalized_unit = normalize_unit_label(unit or "")
    # Hash only client-supplied fields (never server-derived purchase_date) so
    # retries across local midnight replay cleanly instead of hitting 409.
    request_hash = canonical_request_hash(
        {
            "operation_type": InventoryOperationType.RESTOCK.value,
            "food_id": food_id,
            "expected_row_version": int(expected_row_version),
            "quantity": quantity,
            "unit": normalized_unit or None,
            "expiry_date": expiry_date,
            "purchase_source": purchase_source.strip() if isinstance(purchase_source, str) else None,
            "storage_location": storage_location.strip() if isinstance(storage_location, str) else None,
            "notes": notes.strip(),
        }
    )
    provisional_summary = InventoryOperationDisplaySummary(
        title="补充食物库存",
        description=f"补货 {float(quantity):g}{normalized_unit}".strip(),
        adjusted_count=1,
    )
    ledger, created = claim_inventory_operation(
        db,
        family_id=family_id,
        actor_id=user_id,
        operation_type=InventoryOperationType.RESTOCK,
        client_request_id=effective_request_id,
        request_hash=request_hash,
        summary=provisional_summary,
        applied_at=effective_now,
    )
    if not created:
        if ledger.status == InventoryOperationStatus.REVERTED:
            raise InventoryConflictError(
                "该请求对应的库存变更已被撤销，请使用新的请求标识",
                code="operation_reverted",
            )
        payload = (ledger.summary_json or {}).get("result_payload") or {}
        saved_response = payload.get("response")
        if isinstance(saved_response, dict):
            return _refresh_food_snapshot_media(db, family_id=family_id, snapshot=saved_response), ledger
        existing_food = db.scalar(
            select(Food).where(Food.family_id == family_id, Food.id == food_id)
        )
        if existing_food is None or existing_food.id != food_id:
            raise InventoryConflictError(
                "该请求对应的食物记录已不存在，请使用新的请求标识",
                code="operation_target_missing",
            )
        return _serialize_food_response_snapshot(
            db,
            family_id=family_id,
            food=existing_food,
            current_read=False,
        ), ledger

    if not food_id or not food_id.strip():
        raise InventoryTargetNotFoundError("食物不存在或不属于当前家庭")
    locked = lock_inventory_targets(
        db,
        family_id=family_id,
        food_ids=[food_id],
    )
    food = locked.foods.get(food_id)
    if food is None:
        raise InventoryTargetNotFoundError("食物不存在或不属于当前家庭")
    require_expected_version(
        food,
        expected_row_version,
        entity_type="food",
        entity_id=food.id,
    )
    before_food_version = int(food.row_version)
    before_profile = {
        "default_unit": food.default_unit or "",
        "default_storage": food.default_storage or "",
        "purchase_source": food.purchase_source or "",
    }
    item = create_food_inventory_batch(
        db,
        family_id=family_id,
        user_id=user_id,
        food=food,
        quantity=quantity,
        unit=unit,
        purchase_date=purchase_date,
        expiry_date=expiry_date,
        purchase_source=purchase_source,
        storage_location=storage_location,
        notes=notes,
        already_locked=True,
        bump_parent=True,
    )
    db.flush()
    after_profile = {
        "default_unit": food.default_unit or "",
        "default_storage": food.default_storage or "",
        "purchase_source": food.purchase_source or "",
    }
    guard_extra = (
        {"before_profile": before_profile, "after_profile": after_profile}
        if before_profile != after_profile
        else None
    )
    record_operation_line(
        db,
        operation=ledger,
        sequence=1,
        entity_type=InventoryOperationEntityType.INVENTORY_ITEM,
        entity_id=item.id,
        change_type=InventoryOperationChangeType.CREATE,
        before_snapshot=None,
        after_snapshot=snapshot_inventory_item(item),
        before_row_version=None,
        after_row_version=int(item.row_version),
    )
    record_food_collection_guard(
        db,
        operation=ledger,
        sequence=2,
        food=food,
        before_row_version=before_food_version,
        after_row_version=int(food.row_version),
        extra_metadata=guard_extra,
    )
    response_snapshot = _serialize_food_response_snapshot(db, family_id=family_id, food=food)
    effective_unit = normalized_unit or item.entered_unit or item.unit
    final_summary = InventoryOperationDisplaySummary(
        title="补充食物库存",
        description=f"补充 {food.name} {format_food_stock_quantity(quantity, effective_unit, fallback=f'0{effective_unit}')}",
        adjusted_count=1,
    )
    ledger.status = InventoryOperationStatus.APPLIED
    ledger.summary_json = {
        **final_summary.model_dump(mode="json"),
        "result_payload": {
            "food_id": food.id,
            "inventory_item_id": item.id,
            "response": response_snapshot,
        },
    }
    db.flush()
    return response_snapshot, ledger


def consume_food_inventory_with_ledger(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    food_id: str,
    expected_row_version: int,
    quantity: Decimal,
    unit: str | None,
    today: date,
    note: str = "",
    client_request_id: str | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], InventoryOperation]:
    """Consume managed Food stock and record an atomic CONSUME ledger."""
    effective_now = now or utcnow()
    effective_request_id = _effective_rest_client_request_id("food-consume", client_request_id)
    applied_here = False
    locked_food_ref: dict[str, Food] = {}

    def _lock_and_validate() -> LockedInventoryTargets:
        nonlocal applied_here
        if not food_id or not food_id.strip():
            raise InventoryTargetNotFoundError("食物不存在或不属于当前家庭")
        locked = lock_inventory_targets(db, family_id=family_id, food_ids=[food_id])
        food = locked.foods.get(food_id)
        if food is None:
            raise InventoryTargetNotFoundError("食物不存在或不属于当前家庭")
        require_expected_version(
            food,
            expected_row_version,
            entity_type="food",
            entity_id=food.id,
        )
        locked_food_ref["food"] = food
        applied_here = True
        return locked

    ledger = apply_inventory_quantity_operations(
        db,
        family_id=family_id,
        actor_user_id=user_id,
        operations=[
            {
                "operation_type": "consume",
                "target_type": "food",
                "food_id": food_id,
                "inventory_item_id": None,
                "quantity": quantity,
                "unit": unit,
                "note": note,
                "today": today,
                "expected_row_version": int(expected_row_version),
                "enforce_one_decimal": True,
            }
        ],
        client_request_id=effective_request_id,
        now=effective_now,
        lock_and_validate=_lock_and_validate,
        reject_reverted_replay=True,
    )
    if not applied_here:
        payload = (ledger.summary_json or {}).get("result_payload") or {}
        saved_response = payload.get("response")
        if isinstance(saved_response, dict):
            return _refresh_food_snapshot_media(db, family_id=family_id, snapshot=saved_response), ledger
        existing_food = db.scalar(select(Food).where(Food.family_id == family_id, Food.id == food_id))
        if existing_food is None or existing_food.id != food_id:
            raise InventoryConflictError(
                "该请求对应的食物记录已不存在，请使用新的请求标识",
                code="operation_target_missing",
            )
        return _serialize_food_response_snapshot(
            db,
            family_id=family_id,
            food=existing_food,
            current_read=False,
        ), ledger

    food = locked_food_ref["food"]
    response_snapshot = _serialize_food_response_snapshot(db, family_id=family_id, food=food)
    summary_json = dict(ledger.summary_json or {})
    result_payload = dict(summary_json.get("result_payload") or {})
    result_payload["response"] = response_snapshot
    summary_json["result_payload"] = result_payload
    ledger.summary_json = summary_json
    db.flush()
    return response_snapshot, ledger


def dispose_food_inventory_with_ledger(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    food_id: str,
    expected_row_version: int,
    quantity: Decimal,
    unit: str | None,
    reason: str,
    today: date,
    client_request_id: str | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], InventoryOperation]:
    """Dispose managed Food stock and record an atomic DISPOSE ledger."""
    effective_now = now or utcnow()
    effective_request_id = _effective_rest_client_request_id("food-dispose", client_request_id)
    applied_here = False
    locked_food_ref: dict[str, Food] = {}

    def _lock_and_validate() -> LockedInventoryTargets:
        nonlocal applied_here
        if not food_id or not food_id.strip():
            raise InventoryTargetNotFoundError("食物不存在或不属于当前家庭")
        locked = lock_inventory_targets(db, family_id=family_id, food_ids=[food_id])
        food = locked.foods.get(food_id)
        if food is None:
            raise InventoryTargetNotFoundError("食物不存在或不属于当前家庭")
        require_expected_version(
            food,
            expected_row_version,
            entity_type="food",
            entity_id=food.id,
        )
        locked_food_ref["food"] = food
        applied_here = True
        return locked

    ledger = apply_inventory_quantity_operations(
        db,
        family_id=family_id,
        actor_user_id=user_id,
        operations=[
            {
                "operation_type": "dispose",
                "target_type": "food",
                "food_id": food_id,
                "inventory_item_id": None,
                "quantity": quantity,
                "unit": unit,
                "reason": reason,
                "today": today,
                "expected_row_version": int(expected_row_version),
                "enforce_one_decimal": True,
            }
        ],
        client_request_id=effective_request_id,
        now=effective_now,
        lock_and_validate=_lock_and_validate,
        reject_reverted_replay=True,
    )
    if not applied_here:
        payload = (ledger.summary_json or {}).get("result_payload") or {}
        saved_response = payload.get("response")
        if isinstance(saved_response, dict):
            return _refresh_food_snapshot_media(db, family_id=family_id, snapshot=saved_response), ledger
        existing_food = db.scalar(select(Food).where(Food.family_id == family_id, Food.id == food_id))
        if existing_food is None or existing_food.id != food_id:
            raise InventoryConflictError(
                "该请求对应的食物记录已不存在，请使用新的请求标识",
                code="operation_target_missing",
            )
        return _serialize_food_response_snapshot(
            db,
            family_id=family_id,
            food=existing_food,
            current_read=False,
        ), ledger

    food = locked_food_ref["food"]
    response_snapshot = _serialize_food_response_snapshot(db, family_id=family_id, food=food)
    summary_json = dict(ledger.summary_json or {})
    result_payload = dict(summary_json.get("result_payload") or {})
    result_payload["response"] = response_snapshot
    summary_json["result_payload"] = result_payload
    ledger.summary_json = summary_json
    db.flush()
    return response_snapshot, ledger
