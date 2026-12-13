from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from sqlalchemy import inspect as sa_inspect, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool, QueuePool

from app.core.enums import ActivityAction, FoodType, IngredientQuantityTrackingMode
from app.core.utils import create_id
from app.models.domain import Food, Ingredient, ShoppingListItem
from app.schemas.shopping import CreateShoppingListItemRequest, UpdateShoppingListItemRequest
from app.services.activity import log_activity
from app.services.food_stock_quantity import (
    normalize_food_stock_quantity,
    validate_food_stock_quantity_precision,
)
from app.services.ingredient_inventory_state import sync_shopping_item_for_tracking_mode
from app.services.ingredient_units import (
    get_supported_units,
    normalize_unit_label,
    quantize_quantity,
)
from app.services.inventory_operation_locking import (
    InventoryTargetNotFoundError,
    LockedInventoryTargets,
    lock_inventory_targets,
)
from app.services.inventory_versions import InventoryConflictError, require_expected_version
from app.services.serializers import serialize_shopping_item


READY_LIKE_FOOD_TYPES = {
    FoodType.READY_MADE.value,
    FoodType.INSTANT.value,
    FoodType.PACKAGED.value,
}
ShoppingMergeStrategy = Literal["merge", "separate"]
SHOPPING_REASON_MAX_LENGTH = 255


class ShoppingWriteValidationError(ValueError):
    """Domain validation error for ShoppingListItem writes (maps to HTTP 422)."""


class ShoppingTargetNotFoundError(LookupError):
    """Raised when a referenced Ingredient or Food does not exist in the family."""


class ShoppingItemNotFoundError(LookupError):
    """Raised when the target ShoppingListItem does not exist in the family."""


@dataclass(frozen=True, slots=True)
class ShoppingWriteResult:
    item: ShoppingListItem
    merged: bool = False
    before_snapshot: dict[str, Any] | None = None


def _enum_value(value: Any) -> str:
    return value.value if hasattr(value, "value") else str(value)


def _format_decimal_compact(value: Decimal) -> str:
    normalized = value.normalize()
    text = format(normalized, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def merge_shopping_reasons(
    existing: str | None,
    incoming: str | None,
    *,
    max_length: int = SHOPPING_REASON_MAX_LENGTH,
) -> str:
    segments: list[str] = []
    for raw in (existing, incoming):
        if not raw:
            continue
        for part in str(raw).replace(";", "；").split("；"):
            cleaned = part.strip()
            if cleaned and cleaned not in segments:
                segments.append(cleaned)
    merged = "；".join(segments)
    if len(merged) <= max_length:
        return merged
    return merged[:max_length].rstrip("；").strip()


def validate_shopping_quantity_and_unit(
    *,
    ingredient: Ingredient | None,
    food: Food | None,
    quantity: float | int | Decimal | None,
    unit: str | None,
    quantity_mode: IngredientQuantityTrackingMode,
) -> tuple[Decimal, str]:
    normalized_unit = normalize_unit_label(unit)
    if quantity_mode == IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY:
        if quantity is not None:
            try:
                parsed = Decimal(str(quantity))
            except (InvalidOperation, ValueError, TypeError) as exc:
                raise ShoppingWriteValidationError("采购数量格式不正确") from exc
            if parsed <= 0:
                raise ShoppingWriteValidationError("采购数量必须大于 0")
        default_unit = (
            normalize_unit_label(ingredient.default_unit)
            if ingredient is not None
            else ""
        )
        return Decimal("1"), normalized_unit or default_unit or "份"

    if quantity is None:
        if ingredient is None and food is None:
            numeric_quantity = Decimal("1")
        else:
            raise ShoppingWriteValidationError("采购数量必须大于 0")
    else:
        try:
            numeric_quantity = Decimal(str(quantity))
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise ShoppingWriteValidationError("采购数量格式不正确") from exc
        if numeric_quantity <= 0:
            raise ShoppingWriteValidationError("采购数量必须大于 0")

    if food is not None:
        try:
            validate_food_stock_quantity_precision(numeric_quantity, field_label="采购数量")
        except ValueError as exc:
            raise ShoppingWriteValidationError(str(exc)) from exc
        resolved_quantity = normalize_food_stock_quantity(numeric_quantity)
        default_unit = normalize_unit_label(food.default_unit)
        resolved_unit = normalized_unit or default_unit or "份"
        if not resolved_unit:
            raise ShoppingWriteValidationError("采购单位不能为空")
        if default_unit:
            supported_units = get_supported_units(default_unit, food.unit_conversions or [])
            if resolved_unit not in supported_units:
                if food.unit_conversions:
                    raise ShoppingWriteValidationError(
                        f"食物「{food.name}」不支持单位「{resolved_unit}」"
                    )
                raise ShoppingWriteValidationError(
                    f"食物「{food.name}」的采购单位必须与库存单位「{default_unit}」一致"
                )
        return resolved_quantity, resolved_unit

    if ingredient is not None:
        resolved_quantity = quantize_quantity(numeric_quantity)
        if resolved_quantity <= 0:
            raise ShoppingWriteValidationError("采购数量必须大于 0")
        resolved_unit = normalized_unit or normalize_unit_label(ingredient.default_unit)
        if not resolved_unit:
            raise ShoppingWriteValidationError("采购单位不能为空")
        supported_units = get_supported_units(ingredient.default_unit, ingredient.unit_conversions)
        if supported_units and resolved_unit not in supported_units:
            raise ShoppingWriteValidationError(
                f"食材「{ingredient.name}」不支持单位「{resolved_unit}」"
            )
        return resolved_quantity, resolved_unit

    resolved_quantity = quantize_quantity(numeric_quantity)
    if resolved_quantity <= 0:
        raise ShoppingWriteValidationError("采购数量必须大于 0")
    return resolved_quantity, normalized_unit or "份"


def _resolve_and_lock_target(
    db: Session,
    *,
    family_id: str,
    ingredient_id: str | None,
    food_id: str | None,
    allow_free_text: bool,
    locked_targets: LockedInventoryTargets | None = None,
) -> tuple[Ingredient | None, Food | None]:
    if ingredient_id and food_id:
        raise ShoppingWriteValidationError("采购项必须且只能选择一个采购对象")
    if not ingredient_id and not food_id:
        if not allow_free_text:
            raise ShoppingWriteValidationError("购物清单项目必须引用真实食材或成品采购对象")
        return None, None
    if ingredient_id:
        if locked_targets is not None and ingredient_id in locked_targets.ingredients:
            ingredient = locked_targets.ingredients[ingredient_id]
        else:
            try:
                ingredient = lock_inventory_targets(
                    db,
                    family_id=family_id,
                    ingredient_ids=[ingredient_id],
                ).ingredients[ingredient_id]
            except (InventoryTargetNotFoundError, KeyError) as exc:
                raise ShoppingTargetNotFoundError("Ingredient not found") from exc
        return ingredient, None

    assert food_id is not None
    if locked_targets is not None and food_id in locked_targets.foods:
        food = locked_targets.foods[food_id]
    else:
        try:
            food = lock_inventory_targets(
                db,
                family_id=family_id,
                food_ids=[food_id],
            ).foods[food_id]
        except (InventoryTargetNotFoundError, KeyError) as exc:
            raise ShoppingTargetNotFoundError("Food not found") from exc
    if _enum_value(food.type) not in READY_LIKE_FOOD_TYPES:
        raise ShoppingWriteValidationError("只有成品、速食或包装食品可以加入采购")
    return None, food


def _has_pending_shopping_changes(db: Session) -> bool:
    return any(
        isinstance(obj, ShoppingListItem)
        for obj in (*db.new, *db.dirty, *db.deleted)
    )


def _probe_committed_mysql_row(db: Session, ordered_stmt: Any) -> tuple[bool, Any]:
    """Read the latest committed row on MySQL without gap locks or snapshot reset.

    Returns ``(True, row_or_none)`` when the committed probe ran, or ``(False, None)``
    when the session is not on MySQL or the connection pool has no spare capacity.
    """
    bind = db.get_bind()
    engine = getattr(bind, "engine", bind)
    dialect = getattr(engine, "dialect", None)
    if getattr(dialect, "name", None) != "mysql":
        return False, None
    pool = getattr(engine, "pool", None)
    if isinstance(pool, QueuePool):
        max_overflow = getattr(pool, "_max_overflow", 0)
        if max_overflow >= 0:
            capacity = pool.size() + max_overflow
            if capacity <= 1 or pool.checkedout() >= capacity:
                return False, None
    elif not isinstance(pool, NullPool):
        return False, None
    with engine.connect() as probe_conn:
        try:
            return True, probe_conn.execute(ordered_stmt).first()
        finally:
            probe_conn.rollback()


def _open_merge_candidate_stmt(
    *,
    family_id: str,
    ingredient_id: str | None,
    food_id: str | None,
    unit: str | None,
    quantity_mode: IngredientQuantityTrackingMode,
    exclude_ids: set[str] | None = None,
    include_reason: bool = False,
) -> Any:
    stmt = (
        select(ShoppingListItem.id, ShoppingListItem.reason)
        if include_reason
        else select(ShoppingListItem.id)
    ).where(
        ShoppingListItem.family_id == family_id,
        ShoppingListItem.done.is_(False),
    )
    if ingredient_id is not None:
        stmt = stmt.where(
            ShoppingListItem.ingredient_id == ingredient_id,
            ShoppingListItem.food_id.is_(None),
            ShoppingListItem.quantity_mode == quantity_mode,
        )
        if quantity_mode == IngredientQuantityTrackingMode.TRACK_QUANTITY:
            stmt = stmt.where(ShoppingListItem.unit == unit)
    else:
        assert food_id is not None
        stmt = stmt.where(
            ShoppingListItem.food_id == food_id,
            ShoppingListItem.ingredient_id.is_(None),
            ShoppingListItem.unit == unit,
        )
    if exclude_ids:
        stmt = stmt.where(ShoppingListItem.id.notin_(exclude_ids))
    return stmt.order_by(ShoppingListItem.created_at.asc(), ShoppingListItem.id.asc()).limit(1)


def find_open_untracked_merge_candidate_snapshot(
    db: Session,
    *,
    family_id: str,
    ingredient_id: str,
) -> tuple[str, str] | None:
    """Return ``(id, reason)`` of the oldest open NOT_TRACK_QUANTITY shopping item.

    On MySQL with spare pool capacity and no pending ShoppingListItem writes in ``db``,
    reads directly from a fresh committed snapshot so policy evaluation is not misled by
    a stale REPEATABLE READ Read View (neither missing new inserts nor seeing stale reasons).
    """
    ordered_stmt = _open_merge_candidate_stmt(
        family_id=family_id,
        ingredient_id=ingredient_id,
        food_id=None,
        unit=None,
        quantity_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
        include_reason=True,
    )
    if not _has_pending_shopping_changes(db):
        probed, row = _probe_committed_mysql_row(db, ordered_stmt)
        if probed:
            if row is None:
                return None
            return str(row[0]), str(row[1] or "")
    row = db.execute(ordered_stmt).first()
    if row is None:
        return None
    return str(row[0]), str(row[1] or "")


def find_open_untracked_merge_candidate_id(
    db: Session,
    *,
    family_id: str,
    ingredient_id: str,
) -> str | None:
    """Locate the oldest open NOT_TRACK_QUANTITY shopping item ID."""
    snapshot = find_open_untracked_merge_candidate_snapshot(
        db,
        family_id=family_id,
        ingredient_id=ingredient_id,
    )
    return snapshot[0] if snapshot is not None else None


def _find_and_lock_open_merge_candidate(
    db: Session,
    *,
    family_id: str,
    ingredient: Ingredient | None,
    food: Food | None,
    unit: str,
    quantity_mode: IngredientQuantityTrackingMode,
) -> ShoppingListItem | None:
    """Locate and PK-lock the oldest matching open shopping item without taking gap locks."""
    if ingredient is None and food is None:
        return None

    tried_ids: set[str] = set()
    while True:
        ordered_stmt = _open_merge_candidate_stmt(
            family_id=family_id,
            ingredient_id=ingredient.id if ingredient is not None else None,
            food_id=food.id if food is not None else None,
            unit=unit,
            quantity_mode=quantity_mode,
            exclude_ids=tried_ids,
        )
        candidate_id = db.scalar(ordered_stmt)
        if candidate_id is None:
            _, probed_row = _probe_committed_mysql_row(db, ordered_stmt)
            candidate_id = str(probed_row[0]) if probed_row is not None else None
        if candidate_id is None:
            return None
        tried_ids.add(candidate_id)

        try:
            candidate = lock_inventory_targets(
                db,
                family_id=family_id,
                shopping_item_ids=[candidate_id],
            ).shopping_items[candidate_id]
        except (InventoryTargetNotFoundError, KeyError):
            continue

        if candidate.done:
            continue
        if ingredient is not None:
            if candidate.ingredient_id != ingredient.id or candidate.food_id is not None:
                continue
            if quantity_mode == IngredientQuantityTrackingMode.TRACK_QUANTITY:
                if candidate.quantity_mode != IngredientQuantityTrackingMode.TRACK_QUANTITY:
                    continue
                if candidate.unit != unit:
                    continue
            else:
                if candidate.quantity_mode != IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY:
                    continue
        else:
            assert food is not None
            if (
                candidate.food_id != food.id
                or candidate.ingredient_id is not None
                or candidate.unit != unit
            ):
                continue
        return candidate


def _resolve_activity_summary(
    activity_summary: str | Callable[[ShoppingListItem, bool], str] | None,
    item: ShoppingListItem,
    merged: bool,
    default: str,
) -> str:
    if activity_summary is None:
        return default
    return activity_summary(item, merged) if callable(activity_summary) else activity_summary


def _shopping_snapshot_for_revert(item: ShoppingListItem) -> dict[str, Any]:
    return {
        "quantity": float(item.quantity),
        "unit": item.unit,
        "notes": item.reason,
    }


def create_or_merge_shopping_item(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: CreateShoppingListItemRequest,
    merge_strategy: ShoppingMergeStrategy | None = None,
    allow_free_text: bool = True,
    locked_targets: LockedInventoryTargets | None = None,
    activity_summary: str | Callable[[ShoppingListItem, bool], str] | None = None,
) -> ShoppingWriteResult:
    """Create a ShoppingListItem or merge into an open same-target/unit item. Never commits."""
    effective_merge_strategy: ShoppingMergeStrategy = (
        merge_strategy
        if merge_strategy is not None
        else payload.merge_strategy
    )
    ingredient, food = _resolve_and_lock_target(
        db,
        family_id=family_id,
        ingredient_id=payload.ingredient_id,
        food_id=payload.food_id,
        allow_free_text=allow_free_text,
        locked_targets=locked_targets,
    )

    if ingredient is not None:
        if ingredient.archived_at is not None:
            raise InventoryConflictError(
                f"食材“{ingredient.name}”已归档，请先恢复后再加入购物清单",
                code="ingredient_archived",
            )
        title = ingredient.name
        quantity_mode = ingredient.quantity_tracking_mode
        display_label = (
            (payload.display_label or "需要补充")
            if quantity_mode == IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY
            else None
        )
    elif food is not None:
        if food.archived_at is not None:
            raise InventoryConflictError(
                f"食物“{food.name}”已归档，请先恢复后再加入购物清单",
                code="food_archived",
            )
        title = food.name
        quantity_mode = IngredientQuantityTrackingMode.TRACK_QUANTITY
        display_label = None
    else:
        title = payload.title
        quantity_mode = payload.quantity_mode
        display_label = (
            (payload.display_label or "需要补充")
            if quantity_mode == IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY
            else payload.display_label
        )

    resolved_quantity, resolved_unit = validate_shopping_quantity_and_unit(
        ingredient=ingredient,
        food=food,
        quantity=payload.quantity,
        unit=payload.unit,
        quantity_mode=quantity_mode,
    )
    incoming_reason = (payload.reason or "").strip()

    if effective_merge_strategy == "merge" and (ingredient is not None or food is not None):
        existing = _find_and_lock_open_merge_candidate(
            db,
            family_id=family_id,
            ingredient=ingredient,
            food=food,
            unit=resolved_unit,
            quantity_mode=quantity_mode,
        )
        if existing is not None:
            before_snapshot = _shopping_snapshot_for_revert(existing)
            changed = False
            if quantity_mode != IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY:
                existing_quantity = Decimal(str(existing.quantity))
                if food is not None:
                    try:
                        validate_food_stock_quantity_precision(
                            existing_quantity,
                            field_label="已有采购数量",
                        )
                    except ValueError as exc:
                        raise ShoppingWriteValidationError(str(exc)) from exc
                    next_quantity = normalize_food_stock_quantity(
                        existing_quantity + resolved_quantity
                    )
                else:
                    next_quantity = quantize_quantity(existing_quantity + resolved_quantity)
                if existing_quantity != next_quantity:
                    existing.quantity = next_quantity
                    changed = True
            next_reason = merge_shopping_reasons(existing.reason, incoming_reason)
            if existing.reason != next_reason:
                existing.reason = next_reason
                changed = True
            if changed:
                existing.updated_by = user_id
                db.flush()
            default_summary = (
                f"合并待买 {existing.title}"
                if quantity_mode == IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY
                else f"合并待买 {existing.title}（共 {_format_decimal_compact(Decimal(str(existing.quantity)))}{existing.unit}）"
            )
            log_activity(
                db,
                family_id=family_id,
                actor_id=user_id,
                action=ActivityAction.UPDATE,
                entity_type="ShoppingListItem",
                entity_id=existing.id,
                summary=_resolve_activity_summary(activity_summary, existing, True, default_summary),
            )
            return ShoppingWriteResult(
                item=existing,
                merged=True,
                before_snapshot=before_snapshot,
            )

    item = ShoppingListItem(
        id=create_id("shopping"),
        family_id=family_id,
        ingredient_id=ingredient.id if ingredient is not None else None,
        food_id=food.id if food is not None else None,
        title=title,
        quantity=resolved_quantity,
        unit=resolved_unit,
        quantity_mode=quantity_mode,
        display_label=display_label,
        reason=incoming_reason[:SHOPPING_REASON_MAX_LENGTH],
        done=False,
        created_by=user_id,
        updated_by=user_id,
    )
    db.add(item)
    db.flush()
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.CREATE,
        entity_type="ShoppingListItem",
        entity_id=item.id,
        summary=_resolve_activity_summary(activity_summary, item, False, f"加入购物清单 {item.title}"),
    )
    return ShoppingWriteResult(item=item, merged=False, before_snapshot=None)


def _lock_shopping_item_with_parents(
    db: Session,
    *,
    family_id: str,
    item_id: str,
    extra_ingredient_id: str | None = None,
    extra_food_id: str | None = None,
    locked_targets: LockedInventoryTargets | None = None,
) -> tuple[ShoppingListItem, LockedInventoryTargets | None]:
    if locked_targets is not None and item_id in locked_targets.shopping_items:
        candidate = locked_targets.shopping_items[item_id]
        if not sa_inspect(candidate).deleted:
            return candidate, locked_targets
        locked_targets.shopping_items.pop(item_id, None)

    discovered = db.scalar(
        select(ShoppingListItem).where(
            ShoppingListItem.family_id == family_id,
            ShoppingListItem.id == item_id,
        )
    )
    if discovered is None:
        raise ShoppingItemNotFoundError("Shopping item not found")

    ingredient_ids = sorted(
        {
            target_id
            for target_id in (discovered.ingredient_id, extra_ingredient_id)
            if target_id
        }
    )
    food_ids = sorted(
        {
            target_id
            for target_id in (discovered.food_id, extra_food_id)
            if target_id
        }
    )
    if ingredient_ids:
        existing_ingredients = set(
            db.scalars(
                select(Ingredient.id).where(
                    Ingredient.family_id == family_id,
                    Ingredient.id.in_(ingredient_ids),
                )
            )
        )
        if extra_ingredient_id and extra_ingredient_id not in existing_ingredients:
            raise ShoppingTargetNotFoundError("Ingredient not found")
        ingredient_ids = sorted(existing_ingredients)
    if food_ids:
        existing_foods = set(
            db.scalars(
                select(Food.id).where(
                    Food.family_id == family_id,
                    Food.id.in_(food_ids),
                )
            )
        )
        if extra_food_id and extra_food_id not in existing_foods:
            raise ShoppingTargetNotFoundError("Food not found")
        food_ids = sorted(existing_foods)

    try:
        locked = lock_inventory_targets(
            db,
            family_id=family_id,
            ingredient_ids=ingredient_ids,
            food_ids=food_ids,
            shopping_item_ids=[item_id],
        )
    except InventoryTargetNotFoundError as exc:
        raise ShoppingItemNotFoundError("Shopping item not found") from exc
    return locked.shopping_items[item_id], locked


def update_shopping_item(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    item_id: str,
    payload: UpdateShoppingListItemRequest,
    expected_row_version: int | None = None,
    before_update_check: Callable[[ShoppingListItem], None] | None = None,
    allow_free_text: bool = True,
    locked_targets: LockedInventoryTargets | None = None,
    activity_summary: str | Callable[[ShoppingListItem], str] | None = None,
) -> ShoppingListItem:
    """Lock, validate, update a ShoppingListItem, flush, and log activity. Never commits."""
    fields_set = payload.model_fields_set
    content_fields = fields_set - {"done", "expected_row_version"}
    has_target_field = "ingredient_id" in fields_set or "food_id" in fields_set
    requested_ingredient_id = payload.ingredient_id if "ingredient_id" in fields_set else None
    requested_food_id = payload.food_id if "food_id" in fields_set else None

    if has_target_field and requested_ingredient_id and requested_food_id:
        raise ShoppingWriteValidationError("采购项必须且只能选择一个采购对象")

    item, effective_locked = _lock_shopping_item_with_parents(
        db,
        family_id=family_id,
        item_id=item_id,
        extra_ingredient_id=requested_ingredient_id if content_fields else None,
        extra_food_id=requested_food_id if content_fields else None,
        locked_targets=locked_targets,
    )
    if expected_row_version is not None:
        require_expected_version(
            item,
            expected_row_version,
            entity_type="shopping_list_item",
            entity_id=item.id,
        )
    if before_update_check is not None:
        before_update_check(item)

    ingredient: Ingredient | None = None
    food: Food | None = None
    target_changed = False
    before_done = bool(item.done)

    if content_fields:
        if has_target_field:
            ingredient_id = requested_ingredient_id
            food_id = requested_food_id
        else:
            ingredient_id = item.ingredient_id
            food_id = item.food_id

        ingredient, food = _resolve_and_lock_target(
            db,
            family_id=family_id,
            ingredient_id=ingredient_id,
            food_id=food_id,
            allow_free_text=allow_free_text,
            locked_targets=effective_locked,
        )
        target_changed = ingredient_id != item.ingredient_id or food_id != item.food_id

        if ingredient is not None:
            item.title = ingredient.name
        elif food is not None:
            item.title = food.name
        elif "title" in fields_set and payload.title is not None:
            item.title = payload.title

        if has_target_field:
            if ingredient is not None:
                item.ingredient_id = ingredient.id
                item.food_id = None
            elif food is not None:
                item.food_id = food.id
                item.ingredient_id = None
            else:
                item.ingredient_id = None
                item.food_id = None

        if "done" in fields_set and payload.done is not None:
            item.done = payload.done
            if not target_changed:
                # Reopening a completed ingredient item alongside reason/content
                # edits must normalize legacy inherited unit/mode first, before
                # applying and validating explicitly submitted fields below.
                _sync_reopened_ingredient_shopping_item(
                    db,
                    family_id=family_id,
                    item=item,
                    before_done=before_done,
                    locked_targets=effective_locked,
                    user_id=user_id,
                )

        if ingredient is not None:
            item.quantity_mode = ingredient.quantity_tracking_mode
            next_unit = (
                payload.unit
                if "unit" in fields_set and payload.unit is not None
                else (item.unit if not target_changed else None)
            ) or ingredient.default_unit
        elif food is not None:
            item.quantity_mode = IngredientQuantityTrackingMode.TRACK_QUANTITY
            next_unit = (
                payload.unit
                if "unit" in fields_set and payload.unit is not None
                else (item.unit if not target_changed else None)
            ) or normalize_unit_label(food.default_unit) or "份"
            item.display_label = None
        else:
            if "quantity_mode" in fields_set and payload.quantity_mode is not None:
                item.quantity_mode = payload.quantity_mode
            next_unit = (
                payload.unit
                if "unit" in fields_set and payload.unit is not None
                else item.unit
            )

        next_quantity: float | Decimal | None = (
            payload.quantity
            if "quantity" in fields_set and payload.quantity is not None
            else item.quantity
        )
        if "display_label" in fields_set:
            item.display_label = payload.display_label
        if "reason" in fields_set and payload.reason is not None:
            item.reason = payload.reason[:SHOPPING_REASON_MAX_LENGTH]

        resolved_quantity, resolved_unit = validate_shopping_quantity_and_unit(
            ingredient=ingredient,
            food=food,
            quantity=next_quantity,
            unit=next_unit,
            quantity_mode=item.quantity_mode,
        )
        item.quantity = resolved_quantity
        item.unit = resolved_unit
        if item.quantity_mode == IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY:
            item.display_label = item.display_label or "需要补充"
        elif item.ingredient_id is not None or item.food_id is not None:
            item.display_label = None
    else:
        if "done" in fields_set and payload.done is not None:
            item.done = payload.done
            _sync_reopened_ingredient_shopping_item(
                db,
                family_id=family_id,
                item=item,
                before_done=before_done,
                locked_targets=effective_locked,
                user_id=user_id,
            )

    if not item.done:
        if item.ingredient_id is not None:
            active_ingredient = (
                effective_locked.ingredients.get(item.ingredient_id)
                if effective_locked is not None
                else None
            )
            if active_ingredient is None:
                raise InventoryConflictError(
                    "购物项关联食材已变化，请刷新后重试",
                    code="shopping_targets_changed",
                )
            if active_ingredient.archived_at is not None:
                raise InventoryConflictError(
                    f"食材“{active_ingredient.name}”已归档，请先恢复后再加入或重启购物清单",
                    code="ingredient_archived",
                )
        if item.food_id is not None:
            active_food = (
                effective_locked.foods.get(item.food_id)
                if effective_locked is not None
                else None
            )
            if active_food is None:
                raise InventoryConflictError(
                    "购物项关联食物已变化，请刷新后重试",
                    code="shopping_targets_changed",
                )
            if active_food.archived_at is not None:
                raise InventoryConflictError(
                    f"食物“{active_food.name}”已归档，请先恢复后再加入或重启购物清单",
                    code="food_archived",
                )

    item.updated_by = user_id
    mutation_fields = fields_set - {"expected_row_version"}
    if mutation_fields == {"done"}:
        default_summary = f"{item.title}已标记为{'完成' if item.done else '待办'}"
    else:
        default_summary = f"更新购物清单 {item.title}"
    summary = (
        activity_summary(item)
        if callable(activity_summary)
        else (activity_summary if activity_summary is not None else default_summary)
    )
    db.flush()
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.UPDATE,
        entity_type="ShoppingListItem",
        entity_id=item.id,
        summary=summary,
    )
    return item


def _sync_reopened_ingredient_shopping_item(
    db: Session,
    *,
    family_id: str,
    item: ShoppingListItem,
    before_done: bool,
    locked_targets: LockedInventoryTargets | None,
    user_id: str,
) -> None:
    if not (before_done and not item.done):
        return
    if not item.ingredient_id or item.food_id is not None:
        return
    ingredient = (
        locked_targets.ingredients.get(item.ingredient_id)
        if locked_targets is not None
        else None
    )
    if ingredient is None:
        ingredient = db.scalar(
            select(Ingredient).where(
                Ingredient.family_id == family_id,
                Ingredient.id == item.ingredient_id,
            )
        )
    if ingredient is None:
        return
    sync_shopping_item_for_tracking_mode(
        item,
        ingredient=ingredient,
        target_mode=ingredient.quantity_tracking_mode,
        user_id=user_id,
    )


def set_shopping_item_done(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    item_id: str,
    done: bool,
    expected_row_version: int | None = None,
    before_update_check: Callable[[ShoppingListItem], None] | None = None,
    locked_targets: LockedInventoryTargets | None = None,
    activity_summary: str | Callable[[ShoppingListItem], str] | None = None,
) -> tuple[ShoppingListItem, bool]:
    """Lock, validate, update ShoppingListItem.done, flush, and log activity. Never commits."""
    item, effective_locked = _lock_shopping_item_with_parents(
        db,
        family_id=family_id,
        item_id=item_id,
        locked_targets=locked_targets,
    )
    if expected_row_version is not None:
        require_expected_version(
            item,
            expected_row_version,
            entity_type="shopping_list_item",
            entity_id=item.id,
        )
    if before_update_check is not None:
        before_update_check(item)

    before_done = bool(item.done)
    item.done = bool(done)
    _sync_reopened_ingredient_shopping_item(
        db,
        family_id=family_id,
        item=item,
        before_done=before_done,
        locked_targets=effective_locked,
        user_id=user_id,
    )
    if not item.done:
        if item.ingredient_id is not None:
            active_ingredient = (
                effective_locked.ingredients.get(item.ingredient_id)
                if effective_locked is not None
                else None
            )
            if active_ingredient is None:
                raise InventoryConflictError(
                    "购物项关联食材已变化，请刷新后重试",
                    code="shopping_targets_changed",
                )
            if active_ingredient.archived_at is not None:
                raise InventoryConflictError(
                    f"食材“{active_ingredient.name}”已归档，请先恢复后再加入或重启购物清单",
                    code="ingredient_archived",
                )
        if item.food_id is not None:
            active_food = (
                effective_locked.foods.get(item.food_id)
                if effective_locked is not None
                else None
            )
            if active_food is None:
                raise InventoryConflictError(
                    "购物项关联食物已变化，请刷新后重试",
                    code="shopping_targets_changed",
                )
            if active_food.archived_at is not None:
                raise InventoryConflictError(
                    f"食物“{active_food.name}”已归档，请先恢复后再加入或重启购物清单",
                    code="food_archived",
                )

    item.updated_by = user_id
    db.flush()
    default_summary = f"{item.title}已标记为{'完成' if item.done else '待办'}"
    summary = (
        activity_summary(item)
        if callable(activity_summary)
        else (activity_summary if activity_summary is not None else default_summary)
    )
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.UPDATE,
        entity_type="ShoppingListItem",
        entity_id=item.id,
        summary=summary,
    )
    return item, before_done


def delete_shopping_item(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    item_id: str,
    expected_row_version: int | None = None,
    before_delete_check: Callable[[ShoppingListItem], None] | None = None,
    locked_targets: LockedInventoryTargets | None = None,
    activity_summary: str | Callable[[ShoppingListItem], str] | None = None,
) -> dict[str, Any]:
    """Lock, validate, delete a ShoppingListItem, log activity, and return snapshot. Never commits."""
    item, _ = _lock_shopping_item_with_parents(
        db,
        family_id=family_id,
        item_id=item_id,
        locked_targets=locked_targets,
    )
    if expected_row_version is not None:
        require_expected_version(
            item,
            expected_row_version,
            entity_type="shopping_list_item",
            entity_id=item.id,
        )
    if before_delete_check is not None:
        before_delete_check(item)

    snapshot = serialize_shopping_item(item)
    default_summary = f"删除购物清单 {item.title}"
    summary = (
        activity_summary(item)
        if callable(activity_summary)
        else (activity_summary if activity_summary is not None else default_summary)
    )
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.DELETE,
        entity_type="ShoppingListItem",
        entity_id=item.id,
        summary=summary,
    )
    db.delete(item)
    db.flush()
    if locked_targets is not None:
        locked_targets.shopping_items.pop(item.id, None)
    return snapshot


def clear_completed_shopping_items(
    db: Session,
    *,
    family_id: str,
    user_id: str,
) -> int:
    """Lock and delete all completed ShoppingListItem rows for the family. Never commits."""
    if (
        not db.in_nested_transaction()
        and db.in_transaction()
        and not db.new
        and not db.dirty
        and not db.deleted
    ):
        db.rollback()

    done_id_stmt = select(ShoppingListItem.id).where(
        ShoppingListItem.family_id == family_id,
        ShoppingListItem.done.is_(True),
    )
    from app.services.inventory_operation_locking import probe_committed_mysql_ids

    probed, probed_ids = probe_committed_mysql_ids(db, done_id_stmt)
    if probed:
        candidate_ids = sorted(
            {
                *(str(item_id) for item_id in db.scalars(done_id_stmt) if item_id),
                *probed_ids,
            }
        )
        locked_items = (
            list(
                db.scalars(
                    select(ShoppingListItem)
                    .with_hint(ShoppingListItem, "FORCE INDEX (PRIMARY)", "mysql")
                    .where(
                        ShoppingListItem.family_id == family_id,
                        ShoppingListItem.id.in_(candidate_ids),
                    )
                    .order_by(ShoppingListItem.id.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            if candidate_ids
            else []
        )
    else:
        locked_items = list(
            db.scalars(
                select(ShoppingListItem)
                .where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.done.is_(True),
                )
                .order_by(ShoppingListItem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )

    items_to_delete = [item for item in locked_items if item.done]
    deleted_count = len(items_to_delete)
    if deleted_count == 0:
        return 0

    for item in items_to_delete:
        db.delete(item)
    db.flush()

    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.DELETE,
        entity_type="ShoppingListItem",
        entity_id=family_id,
        summary=f"清空 {deleted_count} 项已购清单",
    )
    return deleted_count
