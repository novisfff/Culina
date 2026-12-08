from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.core.enums import InventoryTargetType
from app.models.domain import Food, Ingredient, IngredientInventoryState, InventoryItem
from app.repos.media import build_media_map, get_food_media_map, get_media_assets_for_entities
from app.services.ai_contracts.draft_validation.common import (
    _load_by_id,
    _serialize_draft_media,
    _string_ids,
    _today_for_family,
)
from app.services.food_inventory import (
    food_canonical_unit,
    food_item_remaining_in_default,
    is_food_stock_managed,
)
from app.services.ingredient_inventory_state import PresenceStateRequiredError
from app.services.ingredient_units import (
    UnitConversionError,
    convert_quantity_from_default_unit,
    convert_quantity_to_default_unit,
    normalize_unit_label,
    quantize_quantity,
)
from app.services.inventory_usage import expiry_sort_key, inventory_remaining_in_default, tracks_quantity


def _resolve_inventory_operation_target(operation: dict[str, Any]) -> tuple[str, str]:
    raw_target = str(operation.get("targetType") or operation.get("target_type") or "").strip().lower()
    ingredient_id = str(operation.get("ingredientId") or operation.get("ingredient_id") or "").strip()
    food_id = str(operation.get("foodId") or operation.get("food_id") or "").strip()
    if raw_target and raw_target not in {"ingredient", "food"}:
        raise ValueError("库存操作目标类型不正确")
    if ingredient_id and food_id:
        raise ValueError("单个库存操作不能同时引用食材和食物")
    if raw_target == "food" or (not raw_target and food_id):
        if not food_id:
            raise ValueError("食物库存操作必须引用食物库中的食物")
        return "food", food_id
    if not ingredient_id:
        raise ValueError("每个库存操作都必须引用食材库中的食材或食物库中的成品食物")
    return "ingredient", ingredient_id


def _batch_option_label(item: InventoryItem) -> str:
    return " · ".join(
        value
        for value in (
            f"到期 {item.expiry_date.isoformat()}" if item.expiry_date else "未记录到期日",
            item.storage_location,
        )
        if value
    )


def _build_batch_option(
    item: InventoryItem,
    *,
    remaining_quantity: float,
    unit: str,
) -> dict[str, Any]:
    return {
        "id": item.id,
        "label": _batch_option_label(item),
        "remainingQuantity": remaining_quantity,
        "unit": unit,
        "expiryDate": item.expiry_date.isoformat() if item.expiry_date else None,
        "rowVersion": int(item.row_version),
    }


def _to_default_unit(
    quantity: Decimal,
    *,
    canonical_unit: str,
    unit_conversions: Any,
    unit: str,
    short_circuit_same_unit: bool,
) -> Decimal:
    if short_circuit_same_unit and unit == canonical_unit:
        return quantize_quantity(quantity)
    return convert_quantity_to_default_unit(quantity, canonical_unit, unit_conversions, unit)


def _from_default_unit(
    amount: Decimal,
    *,
    canonical_unit: str,
    unit_conversions: Any,
    unit: str,
    short_circuit_same_unit: bool,
) -> Decimal:
    if short_circuit_same_unit and unit == canonical_unit:
        return amount
    return convert_quantity_from_default_unit(amount, canonical_unit, unit_conversions, unit)


def _apply_tracked_consume_or_dispose(
    *,
    action: str,
    operation: dict[str, Any],
    record: dict[str, Any],
    target_name: str,
    canonical_unit: str,
    unit_conversions: Any,
    unit: str,
    quantity: Decimal | None,
    inventory_item: InventoryItem | None,
    today: date,
    reserved_by_inventory_item: dict[str, Decimal],
    load_candidates: Callable[[], list[InventoryItem]],
    remaining_in_default: Callable[[InventoryItem], Decimal],
    short_circuit_same_unit: bool,
    check_consume_precision: bool,
) -> None:
    if action == "consume":
        if quantity is None:
            raise ValueError("消耗数量不能为空")
        candidate_items = [inventory_item] if inventory_item is not None else load_candidates()
        try:
            requested = _to_default_unit(
                quantity,
                canonical_unit=canonical_unit,
                unit_conversions=unit_conversions,
                unit=unit,
                short_circuit_same_unit=short_circuit_same_unit,
            )
            if check_consume_precision and quantity > 0 and requested <= 0:
                raise ValueError(f"{target_name} 消耗数量换算后小于最小计量精度（0.01），请调整数量或单位")
            available_items = [
                item
                for item in candidate_items
                if item is not None and (item.expiry_date is None or item.expiry_date >= today)
            ]
            available_items.sort(
                key=lambda item: (*expiry_sort_key(item.expiry_date), item.purchase_date, item.created_at)
            )
            available_by_item = {
                item.id: max(
                    remaining_in_default(item) - reserved_by_inventory_item.get(item.id, Decimal("0")),
                    Decimal("0"),
                )
                for item in available_items
            }
            available = sum(available_by_item.values(), Decimal("0"))
            record["batchOptions"] = [
                _build_batch_option(
                    item,
                    remaining_quantity=float(
                        _from_default_unit(
                            available_by_item[item.id],
                            canonical_unit=canonical_unit,
                            unit_conversions=unit_conversions,
                            unit=unit,
                            short_circuit_same_unit=short_circuit_same_unit,
                        )
                    ),
                    unit=unit,
                )
                for item in available_items
                if available_by_item[item.id] > 0
            ]
        except UnitConversionError as exc:
            raise ValueError(str(exc)) from exc
        if available < requested:
            available_in_unit = _from_default_unit(
                available,
                canonical_unit=canonical_unit,
                unit_conversions=unit_conversions,
                unit=unit,
                short_circuit_same_unit=short_circuit_same_unit,
            )
            raise ValueError(f"{target_name} 当前最多只能消费 {float(available_in_unit):g}{unit}")
        remaining_to_reserve = requested
        for item in available_items:
            if remaining_to_reserve <= 0:
                break
            reservation = min(available_by_item[item.id], remaining_to_reserve)
            reserved_by_inventory_item[item.id] = (
                reserved_by_inventory_item.get(item.id, Decimal("0")) + reservation
            )
            remaining_to_reserve -= reservation
        return

    if inventory_item is None:
        raise ValueError("销毁操作必须指定库存批次")
    try:
        available = max(
            remaining_in_default(inventory_item)
            - reserved_by_inventory_item.get(inventory_item.id, Decimal("0")),
            Decimal("0"),
        )
    except UnitConversionError as exc:
        raise ValueError(str(exc)) from exc
    if available <= 0:
        raise ValueError(f"{target_name} 的所选库存批次已无剩余数量")
    try:
        available_in_unit = _from_default_unit(
            available,
            canonical_unit=canonical_unit,
            unit_conversions=unit_conversions,
            unit=unit,
            short_circuit_same_unit=short_circuit_same_unit,
        )
        explicit_dispose_all = operation.get("disposeAll") is True
        is_dispose_all = quantity is None or (
            explicit_dispose_all and quantize_quantity(quantity) == quantize_quantity(available_in_unit)
        )
        if is_dispose_all:
            quantity = available_in_unit
            record["quantity"] = float(available_in_unit) if available_in_unit > 0 else None
            record["disposeAll"] = True
            requested = available
        else:
            requested = _to_default_unit(
                quantity,
                canonical_unit=canonical_unit,
                unit_conversions=unit_conversions,
                unit=unit,
                short_circuit_same_unit=short_circuit_same_unit,
            )
            if quantity > 0 and requested <= 0:
                raise ValueError(
                    f"{target_name} 销毁数量换算后小于最小计量精度（0.01），请调整数量或单位"
                )
    except UnitConversionError as exc:
        raise ValueError(str(exc)) from exc
    if not is_dispose_all and requested > available:
        raise ValueError(f"{target_name} 当前最多只能销毁 {float(available_in_unit):g}{unit}")
    reserved_by_inventory_item[inventory_item.id] = (
        reserved_by_inventory_item.get(inventory_item.id, Decimal("0")) + requested
    )
    if not record["reason"]:
        raise ValueError("销毁库存必须填写原因")
    record["remainingQuantity"] = float(available_in_unit)
    record["batchOptions"] = [
        _build_batch_option(
            inventory_item,
            remaining_quantity=record["remainingQuantity"],
            unit=unit,
        )
    ]


def normalize_inventory_operation_draft(db: Session, *, family_id: str, payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("库存操作草稿格式不正确")
    operations = payload.get("operations")
    if not isinstance(operations, list) or not operations:
        raise ValueError("库存操作草稿不能为空")
    if len(operations) > 50:
        raise ValueError("库存操作一次不能超过 50 项")
    for operation in operations:
        if isinstance(operation, dict) and str(operation.get("action") or "") == "restock":
            raise ValueError("入库请使用 inventory_intake 草稿")

    ingredient_ids: list[str] = []
    food_ids: list[str] = []
    resolved_targets: list[tuple[str, str]] = []
    for operation in operations:
        if not isinstance(operation, dict):
            raise ValueError("库存操作项格式不正确")
        target_type, target_id = _resolve_inventory_operation_target(operation)
        resolved_targets.append((target_type, target_id))
        if target_type == "food":
            food_ids.append(target_id)
        else:
            ingredient_ids.append(target_id)

    ingredients = _load_by_id(db, Ingredient, family_id=family_id, ids=ingredient_ids, label="食材")
    foods = _load_by_id(db, Food, family_id=family_id, ids=food_ids, label="食物")
    presence_ingredient_ids = [
        ingredient_id
        for ingredient_id in dict.fromkeys(ingredient_ids)
        if not tracks_quantity(ingredients[ingredient_id])
    ]
    inventory_states_by_ingredient_id = (
        {
            state.ingredient_id: state
            for state in db.scalars(
                select(IngredientInventoryState).where(
                    IngredientInventoryState.family_id == family_id,
                    IngredientInventoryState.ingredient_id.in_(presence_ingredient_ids),
                )
            )
        }
        if presence_ingredient_ids
        else {}
    )
    inventory_ids = _string_ids(
        operation.get("inventoryItemId") or operation.get("inventory_item_id")
        for operation in operations
        if isinstance(operation, dict)
    )
    inventory_items = _load_by_id(db, InventoryItem, family_id=family_id, ids=inventory_ids, label="库存批次")
    ingredient_media_map = (
        build_media_map(
            get_media_assets_for_entities(
                db,
                family_id=family_id,
                entity_type="ingredient",
                entity_ids=ingredient_ids,
            )
        )
        if ingredient_ids
        else {}
    )
    food_media_map = (
        get_food_media_map(
            db,
            family_id=family_id,
            food_ids=list(foods.keys()),
            foods=foods.values(),
        )
        if foods
        else {}
    )
    today = _today_for_family(family_id)
    normalized: list[dict[str, Any]] = []
    reserved_by_inventory_item: dict[str, Decimal] = {}

    for operation, (target_type, target_id) in zip(operations, resolved_targets, strict=True):
        action = str(operation.get("action") or "")
        if action not in {"consume", "dispose"}:
            raise ValueError("库存操作类型不正确")
        inventory_item_id = operation.get("inventoryItemId") or operation.get("inventory_item_id")
        inventory_item = inventory_items.get(str(inventory_item_id)) if inventory_item_id else None
        raw_quantity = operation.get("quantity")
        quantity = Decimal(str(raw_quantity)) if raw_quantity is not None else None
        if quantity is not None and quantity <= 0:
            raise ValueError("库存操作数量必须大于 0")

        if target_type == "food":
            food = foods[target_id]
            if not is_food_stock_managed(food):
                raise ValueError(f"{food.name} 不是成品、速食或包装食品，不支持食物库存操作")
            if inventory_item is not None and (
                inventory_item.target_type != InventoryTargetType.FOOD.value
                or inventory_item.food_id != food.id
            ):
                raise ValueError("库存批次不属于所选食物")
            canonical_unit = (
                food_canonical_unit(food)
                or (normalize_unit_label(inventory_item.unit) if inventory_item is not None else "")
                or "份"
            )
            unit = normalize_unit_label(str(operation.get("unit") or canonical_unit))
            if not unit:
                raise ValueError("库存操作单位不能为空")
            food_photos = food_media_map.get(("food", food.id), [])
            record: dict[str, Any] = {
                "action": action,
                "targetType": "food",
                "ingredientId": None,
                "ingredientName": None,
                "foodId": food.id,
                "foodName": food.name,
                "quantityTrackingMode": "track_quantity",
                "expectedIngredientRowVersion": None,
                "expectedFoodRowVersion": int(food.row_version),
                "stateId": None,
                "expectedStateRowVersion": None,
                "inventoryItemId": inventory_item.id if inventory_item is not None else None,
                "expectedInventoryItemRowVersion": int(inventory_item.row_version) if inventory_item is not None else None,
                "quantity": float(quantity) if quantity is not None else None,
                "unit": unit,
                "reason": str(operation.get("reason") or "").strip(),
                "image": _serialize_draft_media(food_photos[0]) if food_photos else None,
                "remainingQuantity": None,
                "batchOptions": [],
            }

            def _load_food_candidates(bound_food: Food = food) -> list[InventoryItem]:
                rows = list(
                    db.scalars(
                        select(InventoryItem)
                        .where(
                            InventoryItem.family_id == family_id,
                            InventoryItem.target_type == InventoryTargetType.FOOD.value,
                            InventoryItem.food_id == bound_food.id,
                        )
                        .order_by(InventoryItem.id.asc())
                    )
                )
                for candidate in rows:
                    set_committed_value(candidate, "food", bound_food)
                return rows

            _apply_tracked_consume_or_dispose(
                action=action,
                operation=operation,
                record=record,
                target_name=food.name,
                canonical_unit=canonical_unit,
                unit_conversions=food.unit_conversions or [],
                unit=unit,
                quantity=quantity,
                inventory_item=inventory_item,
                today=today,
                reserved_by_inventory_item=reserved_by_inventory_item,
                load_candidates=_load_food_candidates,
                remaining_in_default=lambda item, bound_food=food: food_item_remaining_in_default(item, bound_food),
                short_circuit_same_unit=True,
                check_consume_precision=True,
            )
            normalized.append(record)
            continue

        ingredient = ingredients[target_id]
        tracking_mode = (
            ingredient.quantity_tracking_mode.value
            if hasattr(ingredient.quantity_tracking_mode, "value")
            else str(ingredient.quantity_tracking_mode)
        )
        inventory_state = inventory_states_by_ingredient_id.get(ingredient.id)
        if inventory_item is not None and (
            inventory_item.target_type != InventoryTargetType.INGREDIENT.value
            or inventory_item.ingredient_id != ingredient.id
        ):
            raise ValueError("库存批次不属于所选食材")
        unit = normalize_unit_label(str(operation.get("unit") or ingredient.default_unit))
        if not unit:
            raise ValueError("库存操作单位不能为空")

        record = {
            "action": action,
            "targetType": "ingredient",
            "ingredientId": ingredient.id,
            "ingredientName": ingredient.name,
            "foodId": None,
            "foodName": None,
            "quantityTrackingMode": tracking_mode,
            "expectedIngredientRowVersion": int(ingredient.row_version),
            "expectedFoodRowVersion": None,
            "stateId": inventory_state.id if inventory_state is not None else None,
            "expectedStateRowVersion": int(inventory_state.row_version) if inventory_state is not None else None,
            "inventoryItemId": inventory_item.id if inventory_item is not None else None,
            "expectedInventoryItemRowVersion": int(inventory_item.row_version) if inventory_item is not None else None,
            "quantity": float(quantity) if quantity is not None else None,
            "unit": unit,
            "reason": str(operation.get("reason") or "").strip(),
            "image": (
                _serialize_draft_media(ingredient_media_map[("ingredient", ingredient.id)][0])
                if ingredient_media_map.get(("ingredient", ingredient.id))
                else None
            ),
            "remainingQuantity": None,
            "batchOptions": [],
        }

        if not tracks_quantity(ingredient):
            if action == "consume":
                raise PresenceStateRequiredError(
                    f"{ingredient.name} 不记录精确数量；用掉一部分后请把库存状态更新为‘少量’，用完后更新为‘没有了’"
                )
            raise PresenceStateRequiredError(
                f"{ingredient.name} 不记录数量，请通过库存状态接口标记缺货，不能按库存批次销毁"
            )

        _apply_tracked_consume_or_dispose(
            action=action,
            operation=operation,
            record=record,
            target_name=ingredient.name,
            canonical_unit=ingredient.default_unit,
            unit_conversions=ingredient.unit_conversions,
            unit=unit,
            quantity=quantity,
            inventory_item=inventory_item,
            today=today,
            reserved_by_inventory_item=reserved_by_inventory_item,
            load_candidates=lambda bound_ing=ingredient: list(
                db.scalars(
                    select(InventoryItem).where(
                        InventoryItem.family_id == family_id,
                        InventoryItem.ingredient_id == bound_ing.id,
                    )
                )
            ),
            remaining_in_default=lambda item, bound_ing=ingredient: inventory_remaining_in_default(item, bound_ing),
            short_circuit_same_unit=False,
            check_consume_precision=False,
        )
        normalized.append(record)

    return {
        "draftType": "inventory_operation",
        "schemaVersion": "inventory_operation.v1",
        "operations": normalized,
        "source": payload.get("source") if isinstance(payload.get("source"), dict) else {},
    }
