from __future__ import annotations

import logging
import math
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.services.ai_contracts.draft_contracts import RECIPE_COOK_V2, require_recipe_cook_schema_version
from app.services.ai_contracts.errors import AIConflictError
from app.core.enums import FoodType, IngredientExpiryMode, IngredientQuantityTrackingMode, InventoryAvailabilityLevel, InventoryStatus, MealType
from app.core.utils import create_id
from app.models.domain import AITaskDraft, Food, FoodPlanItem, Ingredient, IngredientInventoryState, InventoryItem, MealLog, MealLogFood, Recipe, ShoppingListItem
from app.schemas.foods import CreateFoodRequest
from app.schemas.ingredients import CreateIngredientRequest, IngredientPayloadRequest, IngredientTrackingModeTransitionRequest
from app.schemas.meal_logs import CreateMealLogRequest, UpdateMealCompositionRequest, UpdateMealLogRequest
from app.schemas.recipes import CookRecipeDraftFields, CreateRecipeRequest
from app.schemas.shopping import CreateShoppingListItemRequest
from app.repos.media import build_media_map, get_media_assets_for_entities
from app.services.ai_contracts.occ import extract_supplied_row_version
from app.services.clock import today_for_family
from app.services.food_plan_locking import validate_food_plan_status_update
from app.services.food_stock_quantity import normalize_food_stock_quantity, validate_food_stock_quantity_precision
from app.services.food_writes import (
    is_synced_self_made_food,
    validate_non_synced_food_payload,
    validate_synced_food_update_payload,
)
from app.services.ingredient_units import (
    UnitConversionError,
    convert_quantity_from_default_unit,
    convert_quantity_to_default_unit,
    normalize_unit_label,
    quantize_quantity,
    resolve_ratio_to_default,
    validate_unit_conversions,
)
from app.services.ingredient_inventory_state import (
    PresenceStateRequiredError,
    TRACKING_TRANSITION_REQUIRED_MESSAGE,
)
from app.services.inventory_usage import build_cook_inventory_plan, expiry_sort_key, inventory_remaining_in_default, serialize_cook_preview_item, tracks_quantity

from app.services.recipe_ingredient_refs import normalize_recipe_ingredient_items
from app.services.shopping_writes import validate_shopping_quantity_and_unit
from app.services.serializers import (
    serialize_food,
    serialize_food_plan_item,
    serialize_ingredient,
    serialize_meal_log,
    serialize_media_reference,
    serialize_recipe,
    serialize_shopping_item,
)

logger = logging.getLogger(__name__)


READY_LIKE_FOOD_TYPES = {FoodType.READY_MADE.value, FoodType.INSTANT.value, FoodType.PACKAGED.value}


def _decimal_text(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _bound_media_ids(db: Session, *, family_id: str, entity_type: str, entity_id: str) -> list[str]:
    return [
        asset.id
        for asset in get_media_assets_for_entities(
            db,
            family_id=family_id,
            entity_type=entity_type,
            entity_ids=[entity_id],
        )
    ]


def normalize_shopping_list_draft(db: Session, *, family_id: str, conversation_id: str, payload: Any, phase: str = "proposal") -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("购物清单草稿格式不正确")
    _reject_legacy_timestamp_occ(payload, phase=phase)
    raw_schema = payload.get("schemaVersion")
    if raw_schema is not None and str(raw_schema) != "shopping_list_operation.v1":
        raise ValueError("购物清单草稿仅支持 shopping_list_operation.v1，请使用 operations 结构")
    if "items" in payload and payload.get("items") is not None:
        raise ValueError("购物清单草稿已统一为 shopping_list_operation.v1，请使用 operations 替代 items")
    source_draft_id = payload.get("sourceDraftId")
    if source_draft_id:
        source_draft_id = str(source_draft_id)
        if not source_draft_id.startswith(("in_run:", "entity:", "human_in_loop:")):
            existing = db.scalar(
                select(AITaskDraft.id).where(
                    AITaskDraft.family_id == family_id,
                    AITaskDraft.conversation_id == conversation_id,
                    AITaskDraft.id == source_draft_id,
                    AITaskDraft.draft_type.in_(["meal_plan", "shopping_list"]),
                )
            )
            if existing is None:
                raise ValueError("购物清单草稿引用了不存在的来源草稿")
    return _normalize_shopping_list_operation_draft(
        db,
        family_id=family_id,
        payload=payload,
        source_draft_id=source_draft_id or None,
        phase=phase,
    )


def _normalize_shopping_item_payload(
    db: Session,
    *,
    family_id: str,
    payload: Any,
    existing: ShoppingListItem | None = None,
    phase: str = "proposal",
) -> CreateShoppingListItemRequest:
    if not isinstance(payload, dict):
        raise ValueError("购物清单项目格式不正确")
    normalized = dict(payload)
    has_ingredient_key = "ingredient_id" in normalized or "ingredientId" in normalized
    has_food_key = "food_id" in normalized or "foodId" in normalized
    raw_ingredient_id = (
        normalized["ingredient_id"]
        if "ingredient_id" in normalized and normalized["ingredient_id"] is not None
        else normalized.get("ingredientId")
    )
    raw_food_id = (
        normalized["food_id"]
        if "food_id" in normalized and normalized["food_id"] is not None
        else normalized.get("foodId")
    )
    ingredient_id = raw_ingredient_id.strip() if isinstance(raw_ingredient_id, str) and raw_ingredient_id.strip() else None
    food_id = raw_food_id.strip() if isinstance(raw_food_id, str) and raw_food_id.strip() else None
    if existing is not None:
        # Preserve M1-02B explicit-unbind contract on target IDs (`shopping.create_draft`
        # is non-strict so OpenAI Strict Mode never synthesizes null here): omitting the
        # key preserves the existing binding, whereas explicitly sending null / "" unbinds.
        if not has_ingredient_key and food_id is None:
            ingredient_id = existing.ingredient_id
        if not has_food_key and ingredient_id is None:
            food_id = existing.food_id
    has_ingredient = ingredient_id is not None
    has_food = food_id is not None
    if has_ingredient and has_food:
        raise ValueError("采购项必须且只能选择一个采购对象")
    ingredient: Ingredient | None = None
    food: Food | None = None
    if has_ingredient:
        ingredient = db.scalar(select(Ingredient).where(Ingredient.family_id == family_id, Ingredient.id == ingredient_id))
        if ingredient is None:
            raise ValueError("购物清单项目引用了不存在的食材")
        normalized["ingredient_id"] = ingredient.id
        normalized["food_id"] = None
        normalized["title"] = ingredient.name
        quantity_mode = ingredient.quantity_tracking_mode
        normalized["quantity_mode"] = quantity_mode.value if hasattr(quantity_mode, "value") else quantity_mode
    elif has_food:
        food = db.scalar(select(Food).where(Food.family_id == family_id, Food.id == food_id))
        if food is None:
            raise ValueError("购物清单项目引用了不存在的食物")
        if food.type not in READY_LIKE_FOOD_TYPES:
            raise ValueError("只有成品、速食或包装食品可以加入采购清单")
        normalized["food_id"] = food.id
        normalized["ingredient_id"] = None
        normalized["title"] = food.name
        quantity_mode = IngredientQuantityTrackingMode.TRACK_QUANTITY
        normalized["quantity_mode"] = quantity_mode.value
        normalized["display_label"] = None
    else:
        if "title" in normalized and normalized.get("title") is not None:
            raw_title = normalized.get("title")
        elif existing is not None:
            raw_title = existing.title
        else:
            raw_title = ""
        title = str(raw_title or "").strip()
        if not title:
            raise ValueError("购物项名称不能为空")
        normalized["ingredient_id"] = None
        normalized["food_id"] = None
        normalized["title"] = title
        has_mode_key = "quantity_mode" in normalized or "quantityMode" in normalized
        raw_mode = (
            normalized["quantity_mode"]
            if "quantity_mode" in normalized and normalized["quantity_mode"] is not None
            else normalized.get("quantityMode")
        )
        if raw_mode is None or raw_mode == "":
            if (not has_mode_key or (phase == "proposal" and raw_mode is None)) and existing is not None:
                existing_mode = existing.quantity_mode
                quantity_mode = (
                    existing_mode
                    if isinstance(existing_mode, IngredientQuantityTrackingMode)
                    else IngredientQuantityTrackingMode(str(existing_mode))
                )
            else:
                quantity_mode = IngredientQuantityTrackingMode.TRACK_QUANTITY
        else:
            quantity_mode = IngredientQuantityTrackingMode(str(raw_mode))
        normalized["quantity_mode"] = quantity_mode.value

    if "reason" in normalized and normalized.get("reason") is not None:
        normalized["reason"] = str(normalized.get("reason") or "").strip()
    elif existing is not None:
        normalized["reason"] = str(existing.reason or "").strip()
    else:
        normalized["reason"] = ""

    same_target = (
        existing is not None
        and ingredient_id == existing.ingredient_id
        and food_id == existing.food_id
    )
    raw_quantity = normalized.get("quantity")
    if existing is not None and ("quantity" not in normalized or raw_quantity is None):
        raw_quantity = existing.quantity
    raw_unit = normalized.get("unit")
    if (
        existing is not None
        and ("unit" not in normalized or raw_unit is None)
        and (same_target or (ingredient is None and food is None))
    ):
        raw_unit = existing.unit

    resolved_qty, resolved_unit = validate_shopping_quantity_and_unit(
        ingredient=ingredient,
        food=food,
        quantity=raw_quantity,
        unit=raw_unit,
        quantity_mode=quantity_mode,
    )
    normalized["quantity"] = float(resolved_qty)
    normalized["unit"] = resolved_unit
    if quantity_mode == IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY:
        has_display_label_key = "display_label" in normalized or "displayLabel" in normalized
        raw_display_label = (
            normalized["display_label"]
            if "display_label" in normalized and normalized["display_label"] is not None
            else normalized.get("displayLabel")
        )
        if not raw_display_label and (not has_display_label_key or (phase == "proposal" and raw_display_label is None)) and existing is not None:
            raw_display_label = existing.display_label
        normalized["display_label"] = str(raw_display_label or "").strip() or "需要补充"
    else:
        normalized["display_label"] = None
    return CreateShoppingListItemRequest.model_validate(normalized)


def _normalize_shopping_list_operation_draft(
    db: Session,
    *,
    family_id: str,
    payload: dict[str, Any],
    source_draft_id: str | None = None,
    phase: str = "proposal",
) -> dict[str, Any]:
    operations = payload.get("operations")
    if not isinstance(operations, list) or not operations:
        raise ValueError("购物清单操作草稿不能为空")
    if len(operations) > 100:
        raise ValueError("购物清单操作一次不能超过 100 项")
    target_ids = _string_ids(
        operation.get("targetId") or operation.get("target_id")
        for operation in operations
        if isinstance(operation, dict) and str(operation.get("action") or "") in {"update", "set_done", "delete"}
    )
    shopping_by_id = _load_by_id(db, ShoppingListItem, family_id=family_id, ids=target_ids, label="购物项")
    bound_in_batch = {
        str(operation.get("targetId") or operation.get("target_id") or "").strip()
        for operation in operations
        if isinstance(operation, dict)
        and str(operation.get("action") or "") == "update"
        and isinstance(operation.get("payload"), dict)
        and any(
            str(operation["payload"].get(key) or "").strip()
            for key in ("ingredient_id", "ingredientId", "food_id", "foodId")
        )
    }
    bound_in_batch.discard("")
    catalog_completed_count = 0
    for operation in operations:
        if (
            isinstance(operation, dict)
            and str(operation.get("action") or "") == "set_done"
            and isinstance(operation.get("payload"), dict)
            and operation["payload"].get("done") is True
        ):
            tid = str(operation.get("targetId") or operation.get("target_id") or "").strip()
            target = shopping_by_id.get(tid)
            if tid in bound_in_batch:
                raise ValueError(
                    "完成采购并入库请改由 inventory_analysis 处理，使用统一入库草稿同时更新购物状态和库存"
                )
            if target is not None and (target.ingredient_id is not None or target.food_id is not None):
                catalog_completed_count += 1
    if catalog_completed_count > 1:
        raise ValueError("一次只能完成一个需要入库的购物项，请按顺序逐项确认")
    normalized_operations: list[dict[str, Any]] = []
    for operation in operations:
        if not isinstance(operation, dict):
            raise ValueError("购物清单操作项格式不正确")
        _reject_legacy_timestamp_occ(operation, phase=phase)
        action = str(operation.get("action") or "")
        if action not in {"create", "update", "set_done", "delete"}:
            raise ValueError("购物清单操作类型不正确")
        if action == "create":
            op_payload = operation.get("payload")
            if not isinstance(op_payload, dict):
                raise ValueError("新增购物项操作必须提供 payload 对象")
            normalized_operations.append(
                {
                    "operationId": _normalize_operation_id(operation.get("operationId") or operation.get("operation_id")),
                    "action": "create",
                    "payload": _normalize_shopping_item_payload(
                        db,
                        family_id=family_id,
                        payload=op_payload,
                    ).model_dump(mode="json", exclude={"merge_strategy"}),
                }
            )
            continue
        target_id = str(operation.get("targetId") or operation.get("target_id") or "")
        target = shopping_by_id.get(target_id)
        if target is None:
            raise ValueError("购物清单操作必须引用真实购物项")
        supplied_version = _extract_supplied_version(operation, "expectedRowVersion", "expected_row_version")
        # Low-risk patch and restore actions may omit the concurrency fact because the
        # server can bind the initial draft to the current target.  Preserve an
        # explicitly supplied value so manual approval still detects a stale
        # draft instead of silently refreshing its baseline.
        is_restore_set_done = (
            action == "set_done"
            and isinstance(operation.get("payload"), dict)
            and operation["payload"].get("done") is False
        )
        if (action == "update" or is_restore_set_done) and phase == "proposal" and supplied_version is None:
            expected_row_version = int(target.row_version)
        else:
            expected_row_version = _normalize_expected_row_version(supplied_version)
        normalized_record: dict[str, Any] = {
            "operationId": _normalize_operation_id(operation.get("operationId") or operation.get("operation_id")),
            "action": action,
            "targetId": target.id,
            "expectedRowVersion": expected_row_version,
            "before": _serialize_shopping_before(target),
            "payload": {"reason": str((operation.get("payload") or {}).get("reason") or "")},
        }
        if action == "update":
            op_payload = operation.get("payload")
            if not isinstance(op_payload, dict):
                raise ValueError("更新购物项操作必须提供 payload 对象")
            normalized_record["payload"] = _normalize_shopping_item_payload(
                db,
                family_id=family_id,
                payload=op_payload,
                existing=target,
                phase=phase,
            ).model_dump(mode="json", exclude={"merge_strategy"})
        elif action == "set_done":
            op_payload = operation.get("payload")
            if not isinstance(op_payload, dict) or not isinstance(op_payload.get("done"), bool):
                raise ValueError("标记购物项完成状态必须提供布尔值 done")
            unknown_keys = sorted(set(op_payload) - {"done", "reason"})
            if unknown_keys:
                raise ValueError(f"标记购物项状态包含未知字段：{', '.join(unknown_keys)}")
            normalized_record["payload"] = {
                "done": op_payload["done"],
                "reason": str(op_payload.get("reason") or ""),
            }
        normalized_operations.append(normalized_record)
    return {
        "draftType": "shopping_list",
        "schemaVersion": "shopping_list_operation.v1",
        "operations": normalized_operations,
        "sourceDraftId": source_draft_id,
    }


def normalize_meal_plan_draft(db: Session, *, family_id: str, user_id: str | None = None, payload: Any, phase: str = "proposal") -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("餐食计划草稿格式不正确")
    _reject_legacy_timestamp_occ(payload, phase=phase)
    raw_schema = payload.get("schemaVersion")
    if raw_schema is not None and str(raw_schema) != "meal_plan_operation.v1":
        raise ValueError("餐食计划草稿仅支持 meal_plan_operation.v1，请使用 operations 结构")
    if "items" in payload and payload.get("items") is not None:
        raise ValueError("餐食计划草稿已统一为 meal_plan_operation.v1，请使用 operations 替代 items")
    return _normalize_meal_plan_operation_draft(db, family_id=family_id, user_id=user_id, payload=payload, phase=phase)


def _normalize_meal_plan_item_payload(
    db: Session,
    *,
    family_id: str,
    item: Any,
    foods_by_id: dict[str, Food] | None = None,
    recipes_by_id: dict[str, Recipe] | None = None,
) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise ValueError("餐食计划草稿项格式不正确")
    food_id = str(item.get("foodId") or item.get("food_id") or "").strip()
    if not food_id:
        raise ValueError("餐食计划里的每个食物都必须从食物库选择，不能生成库外食物名称")
    if foods_by_id is not None and food_id in foods_by_id:
        food = foods_by_id[food_id]
    else:
        food = _load_by_id(db, Food, family_id=family_id, ids=[food_id], label="食物")[food_id]
    plan_date = date.fromisoformat(str(item.get("date")))
    meal_type = MealType(str(item.get("mealType")))
    recipe_id = item.get("recipeId") or item.get("recipe_id")
    recipe_id = str(recipe_id) if recipe_id else food.recipe_id
    if recipe_id:
        if recipes_by_id is None or recipe_id not in recipes_by_id:
            _load_by_id(db, Recipe, family_id=family_id, ids=[recipe_id], label="菜谱")
        if food.recipe_id != recipe_id:
            raise ValueError("餐食计划草稿中的食物和菜谱关联不一致")
    missing_ingredient_items = _normalize_meal_plan_ingredient_items(
        db,
        family_id=family_id,
        value=item.get("missingIngredientItems") or item.get("missing_ingredient_items") or item.get("missingIngredients"),
    )
    return {
        "date": plan_date.isoformat(),
        "mealType": meal_type.value,
        "title": food.name,
        "foodId": food.id,
        "recipeId": recipe_id or None,
        "reason": str(item.get("reason") or item.get("note") or ""),
        "usedInventory": _string_list(item.get("usedInventory"), max_items=20),
        "missingIngredients": [entry["name"] for entry in missing_ingredient_items],
        "missingIngredientItems": missing_ingredient_items,
        "source": item.get("source") if isinstance(item.get("source"), dict) else {},
    }


def _normalize_meal_plan_operation_draft(
    db: Session,
    *,
    family_id: str,
    user_id: str | None,
    payload: dict[str, Any],
    phase: str = "proposal",
) -> dict[str, Any]:
    operations = payload.get("operations")
    if not isinstance(operations, list) or not operations:
        raise ValueError("餐食计划操作草稿不能为空")
    if len(operations) > 28:
        raise ValueError("餐食计划操作一次不能超过 28 项")
    target_ids = _string_ids(
        operation.get("targetId") or operation.get("target_id")
        for operation in operations
        if isinstance(operation, dict) and str(operation.get("action") or "") in {"update", "set_status", "delete"}
    )
    plan_items_by_id = _load_meal_plan_targets(db, family_id=family_id, user_id=user_id, ids=target_ids)
    # Preload referenced Food and Recipe rows across all create/update operations in one batch.
    batch_food_ids = _string_ids(
        op_payload.get("foodId") or op_payload.get("food_id")
        for operation in operations
        if isinstance(operation, dict)
        and str(operation.get("action") or "") in {"create", "update"}
        and isinstance((op_payload := operation.get("payload")), dict)
    )
    foods_by_id = _load_by_id(db, Food, family_id=family_id, ids=batch_food_ids, label="食物") if batch_food_ids else {}
    batch_recipe_ids = _string_ids(
        [
            *(
                op_payload.get("recipeId") or op_payload.get("recipe_id")
                for operation in operations
                if isinstance(operation, dict)
                and str(operation.get("action") or "") in {"create", "update"}
                and isinstance((op_payload := operation.get("payload")), dict)
            ),
            *(food.recipe_id for food in foods_by_id.values() if food.recipe_id),
        ]
    )
    recipes_by_id = _load_by_id(db, Recipe, family_id=family_id, ids=batch_recipe_ids, label="菜谱") if batch_recipe_ids else {}
    normalized_operations: list[dict[str, Any]] = []
    for operation in operations:
        if not isinstance(operation, dict):
            raise ValueError("餐食计划操作项格式不正确")
        _reject_legacy_timestamp_occ(operation, phase=phase)
        action = str(operation.get("action") or "")
        if action not in {"create", "update", "set_status", "delete"}:
            raise ValueError("餐食计划操作类型不正确")
        if action == "create":
            op_payload = operation.get("payload")
            if not isinstance(op_payload, dict):
                raise ValueError("新增餐食计划操作必须提供 payload 对象")
            normalized_operations.append(
                {
                    "operationId": _normalize_operation_id(operation.get("operationId") or operation.get("operation_id")),
                    "action": "create",
                    "payload": _normalize_meal_plan_item_payload(
                        db,
                        family_id=family_id,
                        item=op_payload,
                        foods_by_id=foods_by_id,
                        recipes_by_id=recipes_by_id,
                    ),
                }
            )
            continue
        target_id = str(operation.get("targetId") or operation.get("target_id") or "")
        target = plan_items_by_id.get(target_id)
        if target is None:
            raise ValueError("餐食计划操作必须引用当前家庭真实计划项")
        supplied_version = _extract_supplied_version(operation, "expectedRowVersion", "expected_row_version")
        expected_row_version = _normalize_expected_row_version(supplied_version)
        normalized_record: dict[str, Any] = {
            "operationId": _normalize_operation_id(operation.get("operationId") or operation.get("operation_id")),
            "action": action,
            "targetId": target.id,
            "expectedRowVersion": expected_row_version,
            "before": _serialize_meal_plan_before(target),
            "payload": {"reason": str((operation.get("payload") or {}).get("reason") or "")},
        }
        if action == "delete":
            if target.meal_log_id is not None:
                raise ValueError("该菜单计划已关联餐食记录，不能直接删除，请先撤销对应餐食记录")
        elif action == "update":
            op_payload = operation.get("payload")
            if not isinstance(op_payload, dict):
                raise ValueError("更新餐食计划操作必须提供 payload 对象")
            normalized_payload = _normalize_meal_plan_item_payload(
                db,
                family_id=family_id,
                item=op_payload,
                foods_by_id=foods_by_id,
                recipes_by_id=recipes_by_id,
            )
            if target.meal_log_id is not None and (
                normalized_payload["foodId"] != target.food_id
                or date.fromisoformat(str(normalized_payload["date"])) != target.plan_date
                or MealType(str(normalized_payload["mealType"])) != (
                    target.meal_type if isinstance(target.meal_type, MealType) else MealType(str(target.meal_type))
                )
            ):
                raise ValueError("该菜单计划已关联餐食记录，不能直接修改食物、日期或餐次，请先撤销对应餐食记录")
            normalized_record["payload"] = normalized_payload
        elif action == "set_status":
            op_payload = operation.get("payload")
            if not isinstance(op_payload, dict):
                raise ValueError("更新餐食计划状态必须提供 payload 对象")
            unknown_keys = sorted(set(op_payload) - {"status", "reason"})
            if unknown_keys:
                raise ValueError(f"更新餐食计划状态包含未知字段：{', '.join(unknown_keys)}")
            status = str(op_payload.get("status") or "")
            validate_food_plan_status_update(status)
            if target.meal_log_id is not None:
                raise ValueError("该菜单计划已关联餐食记录，不能直接修改状态，请先撤销对应餐食记录")
            normalized_record["payload"] = {
                "status": status,
                "reason": str(op_payload.get("reason") or ""),
            }
        normalized_operations.append(normalized_record)
    return {
        "draftType": "meal_plan",
        "schemaVersion": "meal_plan_operation.v1",
        "operations": normalized_operations,
        "source": payload.get("source") if isinstance(payload.get("source"), dict) else {},
    }


def _normalize_meal_plan_ingredient_items(
    db: Session,
    *,
    family_id: str,
    value: Any,
) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("餐食计划缺失食材格式不正确")
    if len(value) > 20:
        raise ValueError("餐食计划缺失食材不能超过 20 项")

    requested_ids = _string_ids(
        entry.get("ingredientId") or entry.get("ingredient_id")
        for entry in value
        if isinstance(entry, dict)
    )
    ingredients_by_id = _load_by_id(db, Ingredient, family_id=family_id, ids=requested_ids, label="食材")
    names = []
    for entry in value:
        if isinstance(entry, str):
            names.append(entry.strip())
        elif isinstance(entry, dict):
            names.append(str(entry.get("name") or entry.get("ingredient_name") or "").strip())
        else:
            raise ValueError("餐食计划缺失食材项格式不正确")
    matched_by_name = {
        ingredient.name: ingredient
        for ingredient in db.scalars(
            select(Ingredient).where(Ingredient.family_id == family_id, Ingredient.name.in_([name for name in names if name]))
        )
    }

    normalized: list[dict[str, Any]] = []
    for entry, fallback_name in zip(value, names, strict=True):
        record = entry if isinstance(entry, dict) else {}
        ingredient_id = str(record.get("ingredientId") or record.get("ingredient_id") or "")
        ingredient = ingredients_by_id.get(ingredient_id) if ingredient_id else matched_by_name.get(fallback_name)
        name = ingredient.name if ingredient is not None else fallback_name
        if not name:
            raise ValueError("餐食计划缺失食材名称不能为空")
        try:
            quantity = float(record.get("quantity") or 1)
        except (TypeError, ValueError) as exc:
            raise ValueError("餐食计划缺失食材数量格式不正确") from exc
        if quantity <= 0:
            raise ValueError("餐食计划缺失食材数量必须大于 0")
        unit = str(record.get("unit") or (ingredient.default_unit if ingredient is not None else "份")).strip()
        if not unit:
            raise ValueError("餐食计划缺失食材单位不能为空")
        normalized.append(
            {
                "ingredientId": ingredient.id if ingredient is not None else None,
                "name": name,
                "quantity": int(quantity) if quantity.is_integer() else quantity,
                "unit": unit,
            }
        )
    return normalized


def _normalize_operation_id(value: Any) -> str:
    text = str(value or "").strip()
    return text[:64] if text else create_id("ai_op_item")


def normalize_meal_log_draft(
    db: Session,
    *,
    family_id: str,
    user_id: str | None = None,
    payload: Any,
    phase: str = "proposal",
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("餐食记录草稿格式不正确")
    raw_schema = payload.get("schemaVersion")
    if raw_schema is not None and str(raw_schema) != "meal_log_operation.v1":
        raise ValueError("餐食记录草稿仅支持 meal_log_operation.v1，请使用 action + payload 结构")
    return _normalize_meal_log_operation_draft(
        db,
        family_id=family_id,
        user_id=user_id,
        payload=payload,
        phase=phase,
    )


def _normalize_meal_log_create_payload(
    db: Session,
    *,
    family_id: str,
    user_id: str | None = None,
    payload: dict[str, Any],
    phase: str = "proposal",
) -> dict[str, Any]:
    foods = payload.get("foods")
    if not isinstance(foods, list) or not foods:
        raise ValueError("餐食记录草稿不能为空")
    if len(foods) > 20:
        raise ValueError("餐食记录一次不能超过 20 个食物")

    food_ids = _string_ids(item.get("foodId") or item.get("food_id") for item in foods if isinstance(item, dict))
    if len(food_ids) != len(foods):
        raise ValueError("餐食记录里的每个食物都必须从食物库选择，不能生成库外食物名称")
    foods_by_id = _load_by_id(db, Food, family_id=family_id, ids=food_ids, label="食物")
    from app.services.food_inventory import load_food_stock_summaries

    food_stock_summaries = load_food_stock_summaries(
        db,
        family_id=family_id,
        foods=foods_by_id.values(),
    )

    normalized_foods: list[dict[str, Any]] = []
    for item in foods:
        if not isinstance(item, dict):
            raise ValueError("餐食记录食物项格式不正确")
        food_id = str(item.get("foodId") or item.get("food_id") or "")
        food = foods_by_id[food_id]
        food_type = food.type.value if hasattr(food.type, "value") else str(food.type)
        stock_summary = food_stock_summaries[food.id]
        current_quantity = quantize_quantity(stock_summary.total_quantity or Decimal("0"))
        effective_stock_unit = stock_summary.unit or (food.default_unit or "")
        if "servings" in item:
            raw_servings = item.get("servings")
            if raw_servings is None or isinstance(raw_servings, bool):
                raise ValueError("餐食记录食物份数必须大于 0")
            try:
                servings = float(raw_servings)
            except (TypeError, ValueError) as exc:
                raise ValueError("餐食记录食物份数格式不正确") from exc
            if not math.isfinite(servings) or servings <= 0:
                raise ValueError("餐食记录食物份数必须大于 0")
        else:
            servings = 1.0
        raw_rating = item.get("rating")
        normalized_rating: float | None = None
        if raw_rating is not None:
            if isinstance(raw_rating, bool):
                raise ValueError("评分必须在 0.5 到 5 之间")
            try:
                rating_value = float(raw_rating)
            except (TypeError, ValueError) as exc:
                raise ValueError("评分格式不正确") from exc
            if not math.isfinite(rating_value) or rating_value < 0.5 or rating_value > 5:
                raise ValueError("评分必须在 0.5 到 5 之间")
            normalized_rating = rating_value
        normalized_food = {
            "foodId": food.id,
            "name": food.name,
            "foodType": food_type,
            "servings": servings,
            "note": str(item.get("note") or ""),
            "rating": normalized_rating,
            "deductStock": False,
        }
        if food_type in READY_LIKE_FOOD_TYPES:
            normalized_food["stockCurrentQuantity"] = _decimal_text(current_quantity)
            if effective_stock_unit:
                normalized_food["stockUnit"] = effective_stock_unit
        if item.get("deductStock") is True:
            if food_type not in READY_LIKE_FOOD_TYPES:
                raise ValueError("只有成品、速食或包装食品支持随餐食记录扣减库存")
            stock_unit = normalize_unit_label(str(item.get("stockUnit") or "")) or effective_stock_unit
            if not effective_stock_unit:
                raise ValueError(f"{food.name}尚未设置库存单位")
            try:
                stock_quantity = Decimal(str(item.get("stockQuantity") or ""))
            except Exception as exc:
                raise ValueError(f"{food.name}扣减数量格式不正确") from exc
            if stock_quantity <= 0:
                raise ValueError(f"{food.name}扣减数量必须大于 0")
            if stock_unit == effective_stock_unit:
                ratio_to_default = Decimal("1")
                deduct_in_default = stock_quantity
                available_in_requested = current_quantity
            else:
                try:
                    ratio_to_default = resolve_ratio_to_default(
                        effective_stock_unit,
                        food.unit_conversions or [],
                        stock_unit,
                    )
                    deduct_in_default = convert_quantity_to_default_unit(
                        stock_quantity,
                        effective_stock_unit,
                        food.unit_conversions or [],
                        stock_unit,
                    )
                    available_in_requested = convert_quantity_from_default_unit(
                        current_quantity,
                        effective_stock_unit,
                        food.unit_conversions or [],
                        stock_unit,
                    )
                except UnitConversionError as exc:
                    if not food.unit_conversions:
                        raise ValueError(
                            f"{food.name}当前库存单位是 {effective_stock_unit}，不能按 {stock_unit or '空单位'} 扣减"
                        ) from exc
                    raise ValueError(str(exc)) from exc
            if phase == "approval":
                expected_default_unit = normalize_unit_label(str(item.get("stockDefaultUnit") or ""))
                raw_expected_ratio = item.get("stockConversionRatio")
                if expected_default_unit and expected_default_unit != effective_stock_unit:
                    raise AIConflictError(
                        f"{food.name}的库存主单位已变更（{expected_default_unit} → {effective_stock_unit}），请重新生成并确认扣减数量"
                    )
                if raw_expected_ratio is not None and str(raw_expected_ratio).strip():
                    try:
                        expected_ratio = Decimal(str(raw_expected_ratio))
                    except Exception as exc:
                        raise ValueError(f"{food.name}换算基线格式不正确") from exc
                    if expected_ratio != ratio_to_default:
                        raise AIConflictError(
                            f"{food.name}的单位换算比例已变更，当前 1{stock_unit}={_decimal_text(ratio_to_default)}{effective_stock_unit}，请重新生成并确认"
                        )
            is_exact_full_clear = (
                current_quantity > 0
                and stock_quantity == quantize_quantity(stock_quantity)
                and quantize_quantity(stock_quantity) == quantize_quantity(available_in_requested)
            )
            if not is_exact_full_clear:
                validate_food_stock_quantity_precision(stock_quantity, field_label=f"{food.name}扣减数量")
            stock_quantity = quantize_quantity(stock_quantity)
            deduct_in_default = quantize_quantity(deduct_in_default)
            if deduct_in_default <= 0:
                raise ValueError(f"{food.name}扣减数量换算后小于最小计量精度（0.01），请调整数量或单位")
            if phase == "proposal" and deduct_in_default > current_quantity:
                raise ValueError(
                    f"{food.name}当前库存不足，最多可扣减 {_decimal_text(available_in_requested)}{stock_unit}"
                )
            after_in_requested = max(quantize_quantity(available_in_requested - stock_quantity), Decimal("0"))
            stock_update: dict[str, Any] = {
                "deductStock": True,
                "stockQuantity": _decimal_text(stock_quantity),
                "stockUnit": stock_unit,
                "stockCurrentQuantity": _decimal_text(quantize_quantity(available_in_requested)),
                "stockAfterQuantity": _decimal_text(after_in_requested),
            }
            if stock_unit != effective_stock_unit:
                stock_update["stockDefaultUnit"] = effective_stock_unit
                stock_update["stockConversionRatio"] = _decimal_text(ratio_to_default)
            normalized_food.update(stock_update)
        normalized_foods.append(normalized_food)

    _reject_legacy_timestamp_occ(payload, phase=phase)
    plan_item_id = str(payload.get("planItemId") or payload.get("plan_item_id") or "") or None
    supplied_plan_version = _extract_supplied_version(
        payload,
        "expectedPlanItemRowVersion",
        "expected_plan_item_row_version",
    )
    plan_item = None
    expected_plan_item_row_version: int | None = None
    if plan_item_id:
        plan_item = _load_meal_plan_targets(db, family_id=family_id, user_id=user_id, ids=[plan_item_id])[plan_item_id]
        if phase == "proposal" and supplied_plan_version is None:
            expected_plan_item_row_version = int(plan_item.row_version)
        else:
            expected_plan_item_row_version = _normalize_expected_row_version(
                supplied_plan_version,
                field_name="expectedPlanItemRowVersion",
            )
    elif supplied_plan_version is not None:
        raise ValueError("expectedPlanItemRowVersion 不能脱离 planItemId 使用")
    return jsonable_encoder({
        "date": date.fromisoformat(str(payload.get("date"))).isoformat(),
        "mealType": MealType(str(payload.get("mealType"))).value,
        "participantUserIds": [str(item) for item in payload.get("participantUserIds") or payload.get("participant_user_ids") or [] if str(item).strip()],
        "foods": normalized_foods,
        "notes": str(payload.get("notes") or ""),
        "mood": str(payload.get("mood") or ""),
        "mediaIds": [str(item) for item in payload.get("mediaIds") or payload.get("media_ids") or [] if str(item).strip()],
        "planItemId": plan_item.id if plan_item is not None else None,
        "expectedPlanItemRowVersion": expected_plan_item_row_version,
    })


def _normalize_meal_log_operation_draft(
    db: Session,
    *,
    family_id: str,
    user_id: str | None,
    payload: dict[str, Any],
    phase: str = "proposal",
) -> dict[str, Any]:
    _reject_legacy_timestamp_occ(payload, phase=phase)
    action = str(payload.get("action") or "")
    if action not in {"create", "update_details", "rate_food", "update_composition"}:
        raise ValueError("餐食记录操作类型不正确")
    top_level_business_keys = [
        "date",
        "mealType",
        "participantUserIds",
        "participant_user_ids",
        "mood",
        "planItemId",
        "plan_item_id",
        "expectedPlanItemRowVersion",
        "expected_plan_item_row_version",
        "foods",
        "notes",
        "mediaIds",
        "media_ids",
    ]
    misplaced_top_level = sorted(
        key
        for key in top_level_business_keys
        if key in payload and payload.get(key) is not None
    )
    if misplaced_top_level:
        raise ValueError(
            f"操作式餐食记录草稿的业务字段必须放在 payload 内：{', '.join(misplaced_top_level)}"
        )
    incoming_payload = payload.get("payload")
    if not isinstance(incoming_payload, dict):
        raise ValueError("操作式餐食记录草稿必须提供 payload 对象")
    if action == "create":
        create_payload = _normalize_meal_log_create_payload(
            db,
            family_id=family_id,
            user_id=user_id,
            payload=incoming_payload,
            phase=phase,
        )
        return {
            "draftType": "meal_log",
            "schemaVersion": "meal_log_operation.v1",
            "action": "create",
            "payload": create_payload,
        }
    target_id = str(payload.get("targetId") or payload.get("target_id") or "")
    if not target_id:
        raise ValueError("餐食记录操作必须引用真实记录")
    meal_log = _load_meal_log_target(db, family_id=family_id, meal_log_id=target_id)
    supplied_version = _extract_supplied_version(payload, "expectedRowVersion", "expected_row_version")
    if action == "rate_food" and phase == "proposal" and supplied_version is None:
        expected_row_version = int(meal_log.row_version)
    else:
        expected_row_version = _normalize_expected_row_version(supplied_version)
    if phase == "approval":
        if not isinstance(payload.get("before"), dict):
            raise ValueError("确认阶段缺少餐食记录原始快照")
        before = payload["before"]
    else:
        before = _serialize_meal_log_before(meal_log)
    if action == "update_composition":
        unknown_keys = sorted(set(incoming_payload) - {"foods", "inventoryAdjustment"})
        if unknown_keys:
            raise ValueError(f"餐食组成草稿 payload 包含未知字段：{', '.join(unknown_keys)}")
        incoming_foods = incoming_payload.get("foods") or []
        if not isinstance(incoming_foods, list) or not incoming_foods:
            raise ValueError("餐食记录至少需要一个食物")
        request = UpdateMealCompositionRequest.model_validate(
            {
                "expected_row_version": expected_row_version,
                "food_entries": [
                    {
                        "id": item.get("entryId") or item.get("entry_id"),
                        "food_id": item.get("foodId") or item.get("food_id"),
                        "servings": item.get("servings") if item.get("servings") is not None else 1.0,
                        "note": item.get("note") or "",
                    }
                    for item in incoming_foods
                    if isinstance(item, dict)
                ],
            }
        )
        if len(request.food_entries) != len(incoming_foods):
            raise ValueError("餐食记录食物项格式不正确")
        food_ids = [item.food_id for item in request.food_entries]
        if len(food_ids) != len(set(food_ids)):
            raise ValueError("同一食物不能重复加入一餐")
        foods_by_id = _load_by_id(
            db,
            Food,
            family_id=family_id,
            ids=food_ids,
            label="食物",
            allow_archived=True,
        )
        entries_by_id = {entry.id: entry for entry in meal_log.food_entries}
        normalized_foods: list[dict[str, Any]] = []
        for item in request.food_entries:
            food = foods_by_id[item.food_id]
            if item.id is not None:
                existing = entries_by_id.get(item.id)
                if existing is None:
                    raise ValueError("餐食组成草稿引用了不属于该记录的食物项")
                if existing.food_id != item.food_id:
                    raise ValueError("已有餐食条目不能更换食物")
            elif food.archived_at is not None:
                raise ValueError(f"食物“{food.name}”已归档，请先恢复后再加入餐食记录")
            normalized_foods.append(
                {
                    "entryId": item.id,
                    "foodId": food.id,
                    "name": food.name,
                    "servings": item.servings,
                    "note": item.note,
                }
            )
        return {
            "draftType": "meal_log",
            "schemaVersion": "meal_log_operation.v1",
            "action": "update_composition",
            "targetId": meal_log.id,
            "expectedRowVersion": request.expected_row_version,
            "before": before,
            "payload": {
                "foods": normalized_foods,
                "inventoryAdjustment": "none",
            },
        }
    if action == "update_details":
        unknown_keys = sorted(
            set(incoming_payload)
            - {"participantUserIds", "participant_user_ids", "notes", "mood", "mediaIds", "media_ids"}
        )
        if unknown_keys:
            raise ValueError(f"餐食记录详情草稿 payload 包含未知字段：{', '.join(unknown_keys)}")
        normalized = UpdateMealLogRequest.model_validate(
            {
                "expected_row_version": expected_row_version,
                "participant_user_ids": incoming_payload.get("participantUserIds") or incoming_payload.get("participant_user_ids"),
                "notes": incoming_payload.get("notes"),
                "mood": incoming_payload.get("mood"),
                "media_ids": (
                    incoming_payload["mediaIds"]
                    if incoming_payload.get("mediaIds") is not None
                    else incoming_payload.get("media_ids")
                ),
            }
        ).model_dump(mode="json", exclude_none=True)
        if incoming_payload.get("mediaIds") is None and incoming_payload.get("media_ids") is None:
            normalized["media_ids"] = _bound_media_ids(
                db,
                family_id=family_id,
                entity_type="meal_log",
                entity_id=meal_log.id,
            )
        return {
            "draftType": "meal_log",
            "schemaVersion": "meal_log_operation.v1",
            "action": "update_details",
            "targetId": meal_log.id,
            "expectedRowVersion": expected_row_version,
            "before": before,
            "payload": {
                "participantUserIds": list(normalized.get("participant_user_ids") or []),
                "notes": normalized.get("notes") or "",
                "mood": normalized.get("mood") or "",
                "mediaIds": list(normalized.get("media_ids") or []),
            },
        }
    unknown_keys = sorted(set(incoming_payload) - {"foodEntryRatings", "food_entry_ratings"})
    if unknown_keys:
        raise ValueError(f"评分草稿 payload 包含未知字段：{', '.join(unknown_keys)}")
    ratings = incoming_payload.get("foodEntryRatings") or incoming_payload.get("food_entry_ratings") or []
    if not isinstance(ratings, list) or not ratings:
        raise ValueError("更新评分时至少需要一个食物项")
    entry_ids = {entry.id for entry in meal_log.food_entries}
    normalized_ratings = []
    for item in ratings:
        record = UpdateMealLogRequest.model_validate(
            {"expected_row_version": expected_row_version, "food_entry_ratings": [item]}
        ).model_dump(mode="json", exclude_none=True)["food_entry_ratings"][0]
        if record["id"] not in entry_ids:
            raise ValueError("评分草稿引用了不属于该餐食记录的食物项")
        normalized_ratings.append({"id": record["id"], "rating": record.get("rating")})
    return {
        "draftType": "meal_log",
        "schemaVersion": "meal_log_operation.v1",
        "action": "rate_food",
        "targetId": meal_log.id,
        "expectedRowVersion": expected_row_version,
        "before": before,
        "payload": {"foodEntryRatings": normalized_ratings},
    }


def _normalize_recipe_fields(
    db: Session,
    *,
    family_id: str,
    payload: Any,
    allowed_archived_ingredient_ids: set[str] | None = None,
) -> dict[str, Any]:
    recipe_input = dict(payload) if isinstance(payload, dict) else payload
    if isinstance(recipe_input, dict):
        for optional_key in ("tips", "scene_tags", "media_ids", "mediaIds"):
            if recipe_input.get(optional_key) is None:
                recipe_input.pop(optional_key, None)
    recipe = _strip_transport_fields(CreateRecipeRequest.model_validate(recipe_input).model_dump(mode="json"))
    try:
        normalized_items = normalize_recipe_ingredient_items(
            db,
            family_id=family_id,
            items=recipe["ingredient_items"],
            allowed_archived_ingredient_ids=allowed_archived_ingredient_ids,
        )
    except ValueError as exc:
        if getattr(exc, "code", None) == "ingredient_archived":
            raise AIConflictError(str(exc), code="ingredient_archived") from exc
        raise
    return {
        **recipe,
        "ingredient_items": normalized_items,
    }


def normalize_recipe_draft_for_tools(
    db: Session,
    *,
    family_id: str,
    payload: Any,
    phase: str = "proposal",
    allowed_archived_ingredient_ids: set[str] | None = None,
) -> dict[str, Any]:
    del allowed_archived_ingredient_ids
    if not isinstance(payload, dict):
        raise ValueError("菜谱草稿格式不正确")
    _reject_legacy_timestamp_occ(payload, phase=phase)
    raw_schema = payload.get("schemaVersion") or payload.get("schema_version")
    if raw_schema is not None and str(raw_schema) != "recipe_operation.v1":
        raise ValueError("菜谱草稿仅支持 recipe_operation.v1，请使用 action + payload 结构")
    return _normalize_recipe_operation_draft(db, family_id=family_id, payload=payload, phase=phase)


def normalize_recipe_cook_draft(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: Any,
    phase: str = "proposal",
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("做菜草稿格式不正确")
    _reject_legacy_timestamp_occ(payload, phase=phase)
    if phase == "proposal" and not str(payload.get("schemaVersion") or payload.get("schema_version") or "").strip():
        schema_version = RECIPE_COOK_V2
    else:
        schema_version = require_recipe_cook_schema_version(payload)
    if "createMealLog" in payload or "create_meal_log" in payload:
        raise ValueError("recipe_cook_operation.v2 不支持 createMealLog 字段")
    if schema_version != RECIPE_COOK_V2:
        raise ValueError(f"不支持的做菜草稿版本: {schema_version}")

    recipe_id = str(payload.get("recipeId") or payload.get("recipe_id") or "")
    if not recipe_id:
        raise ValueError("做菜草稿必须引用真实菜谱")
    recipe = _load_recipe_target(db, family_id=family_id, recipe_id=recipe_id)

    raw_servings = payload.get("servings")
    if phase == "proposal" and raw_servings is None:
        raw_servings = float(recipe.servings)
    request = CookRecipeDraftFields.model_validate(
        {
            "servings": raw_servings,
            "date": payload.get("date"),
            "meal_type": payload.get("mealType") or payload.get("meal_type"),
            "participant_user_ids": payload.get("participantUserIds") or payload.get("participant_user_ids") or [],
            "notes": payload.get("notes") or "",
            "result_note": payload.get("resultNote") or payload.get("result_note") or "",
            "adjustments": payload.get("adjustments") or "",
            "rating": payload.get("rating"),
        }
    )
    plan_item_id = payload.get("planItemId") or payload.get("food_plan_item_id")
    plan_item = _load_recipe_cook_plan_item(
        db,
        family_id=family_id,
        user_id=user_id,
        recipe_id=recipe.id,
        plan_item_id=str(plan_item_id) if plan_item_id else None,
    )
    supplied_recipe_version = _extract_supplied_version(payload, "expectedRowVersion", "expected_row_version")
    if phase == "proposal" and supplied_recipe_version is None:
        expected_row_version = int(recipe.row_version)
    else:
        expected_row_version = _normalize_expected_row_version(supplied_recipe_version)

    supplied_plan_version = _extract_supplied_version(
        payload,
        "expectedPlanItemRowVersion",
        "expected_plan_item_row_version",
    )
    expected_plan_item_row_version: int | None = None
    if plan_item is not None:
        if phase == "proposal" and supplied_plan_version is None:
            expected_plan_item_row_version = int(plan_item.row_version)
        else:
            expected_plan_item_row_version = _normalize_expected_row_version(
                supplied_plan_version,
                field_name="expectedPlanItemRowVersion",
            )
    elif supplied_plan_version is not None:
        raise ValueError("expectedPlanItemRowVersion 不能脱离 planItemId 使用")

    preview_items, shortages, inventory_boundaries = _build_recipe_cook_preview(
        db,
        family_id=family_id,
        recipe=recipe,
        servings=request.servings,
    )
    participant_user_ids = list(request.participant_user_ids or [user_id])
    normalized: dict[str, Any] = {
        "draftType": "recipe_cook",
        "schemaVersion": schema_version,
        "recipeId": recipe.id,
        "title": recipe.title,
        "expectedRowVersion": expected_row_version,
        "before": {
            "recipeId": recipe.id,
            "title": recipe.title,
            "defaultServings": recipe.servings,
            "updatedAt": recipe.updated_at.isoformat() if recipe.updated_at is not None else None,
            "linkedPlanItem": _serialize_meal_plan_before(plan_item) if plan_item is not None else None,
        },
        "servings": request.servings,
        "date": (request.date or today_for_family(family_id)).isoformat(),
        "mealType": (request.meal_type or MealType.DINNER).value,
        "participantUserIds": participant_user_ids,
        "notes": request.notes,
        "planItemId": plan_item.id if plan_item is not None else None,
        "expectedPlanItemRowVersion": expected_plan_item_row_version,
        "resultNote": request.result_note,
        "adjustments": request.adjustments,
        "rating": request.rating,
        "previewItems": preview_items,
        "shortages": shortages,
        "inventoryBoundaries": inventory_boundaries,
    }
    # Preserve nested composite identity when present.
    operation_id = payload.get("operationId") or payload.get("operation_id")
    if operation_id:
        normalized["operationId"] = str(operation_id)
    logger.info("ai_recipe_cook event=normalized version=%s", schema_version)
    return jsonable_encoder(normalized)


def _normalize_recipe_operation_draft(db: Session, *, family_id: str, payload: dict[str, Any], phase: str = "proposal") -> dict[str, Any]:
    _reject_legacy_timestamp_occ(payload, phase=phase)
    action = str(payload.get("action") or "")
    if action not in {"create", "update", "delete"}:
        raise ValueError("菜谱操作类型不正确")
    misplaced_top_level = sorted(
        key
        for key in ("title", "servings", "prep_minutes", "difficulty", "ingredient_items", "steps", "tips", "scene_tags", "media_ids", "mediaIds")
        if key in payload and payload.get(key) is not None
    )
    op_payload = payload.get("payload")
    if misplaced_top_level:
        strict_misplaced = [
            key for key in misplaced_top_level
            if key in {"title", "servings", "prep_minutes", "difficulty", "ingredient_items", "steps"}
        ] or misplaced_top_level
        raise ValueError(
            f"操作式菜谱草稿的业务字段必须放在 payload 内：{', '.join(strict_misplaced)}"
        )
    if action == "create":
        if not isinstance(op_payload, dict):
            raise ValueError("新增菜谱操作必须提供 payload 对象")
        normalized = _normalize_recipe_fields(db, family_id=family_id, payload=op_payload)
        return {
            "draftType": "recipe",
            "schemaVersion": "recipe_operation.v1",
            "action": "create",
            "payload": normalized,
        }

    target_id = str(payload.get("targetId") or payload.get("target_id") or "")
    if not target_id:
        raise ValueError("菜谱操作必须引用真实菜谱")
    recipe = _load_recipe_target(db, family_id=family_id, recipe_id=target_id)
    expected_row_version = _normalize_expected_row_version(
        _extract_supplied_version(payload, "expectedRowVersion", "expected_row_version")
    )
    before = _serialize_recipe_before(db, family_id=family_id, recipe=recipe)
    if action == "delete":
        return {
            "draftType": "recipe",
            "schemaVersion": "recipe_operation.v1",
            "action": "delete",
            "targetId": recipe.id,
            "expectedRowVersion": expected_row_version,
            "before": before,
            "payload": {"reason": str((payload.get("payload") or {}).get("reason") or "")},
        }
    incoming_payload = payload.get("payload")
    if not isinstance(incoming_payload, dict):
        raise ValueError("更新菜谱操作必须提供 payload 对象")
    recipe_input = dict(incoming_payload)
    for optional_key in ("tips", "scene_tags", "media_ids", "mediaIds"):
        if recipe_input.get(optional_key) is None:
            recipe_input.pop(optional_key, None)
    normalized = _strip_transport_fields(CreateRecipeRequest.model_validate(recipe_input).model_dump(mode="json"))
    existing_ingredient_ids = {
        item.ingredient_id
        for item in recipe.ingredient_items
        if item.ingredient_id
    }
    normalized = _normalize_recipe_fields(
        db,
        family_id=family_id,
        payload=normalized,
        allowed_archived_ingredient_ids=existing_ingredient_ids,
    )
    if incoming_payload.get("media_ids") is None and incoming_payload.get("mediaIds") is None:
        normalized["media_ids"] = _bound_media_ids(
            db,
            family_id=family_id,
            entity_type="recipe",
            entity_id=recipe.id,
        )
    return {
        "draftType": "recipe",
        "schemaVersion": "recipe_operation.v1",
        "action": "update",
        "targetId": recipe.id,
        "expectedRowVersion": expected_row_version,
        "before": before,
        "payload": normalized,
    }


def _build_recipe_cook_preview(
    db: Session,
    *,
    family_id: str,
    recipe: Recipe,
    servings: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    preview, shortages = build_cook_inventory_plan(
        db,
        family_id=family_id,
        recipe=recipe,
        servings=servings,
        today=today_for_family(family_id),
    )
    presence_ingredient_ids = [
        item.ingredient.id
        for item in preview
        if item.quantity_tracking_mode == IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY.value
    ]
    states_by_ingredient_id = {
        state.ingredient_id: state
        for state in db.scalars(
            select(IngredientInventoryState).where(
                IngredientInventoryState.family_id == family_id,
                IngredientInventoryState.ingredient_id.in_(presence_ingredient_ids),
            )
        )
    } if presence_ingredient_ids else {}

    boundaries_by_ingredient_id: dict[str, dict[str, Any]] = {}
    batch_ids_by_ingredient_id: dict[str, set[str]] = {}
    for item in preview:
        ingredient = item.ingredient
        state = states_by_ingredient_id.get(ingredient.id)
        boundary = boundaries_by_ingredient_id.setdefault(
            ingredient.id,
            {
                "ingredientId": ingredient.id,
                "quantityTrackingMode": item.quantity_tracking_mode,
                "expectedIngredientRowVersion": int(ingredient.row_version),
                "stateId": state.id if state is not None else None,
                "expectedStateRowVersion": int(state.row_version) if state is not None else None,
                "batches": [],
            },
        )
        batch_ids = batch_ids_by_ingredient_id.setdefault(ingredient.id, set())
        for deduction in item.deductions:
            if deduction.item.id in batch_ids:
                continue
            boundary["batches"].append(
                {
                    "inventoryItemId": deduction.item.id,
                    "expectedRowVersion": int(deduction.item.row_version),
                }
            )
            batch_ids.add(deduction.item.id)

    return (
        jsonable_encoder([serialize_cook_preview_item(item) for item in preview]),
        jsonable_encoder(shortages),
        list(boundaries_by_ingredient_id.values()),
    )


def _normalize_food_profile_fields(
    db: Session,
    *,
    family_id: str,
    payload: Any,
    phase: str = "proposal",
    existing_food: Food | None = None,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("食物资料草稿格式不正确")

    raw_payload = dict(payload)
    if phase == "approval":
        has_legacy_stock_value = (
            raw_payload.get("stock_quantity") not in (None, "")
            or raw_payload.get("expiry_date") not in (None, "")
        )
        if has_legacy_stock_value:
            raise ValueError("成品库存数量与到期日请使用库存入库或库存操作处理，食物资料仅维护默认单位与默认存放位置")
        if "default_unit" not in raw_payload and raw_payload.get("stock_unit") not in (None, ""):
            raw_payload["default_unit"] = raw_payload["stock_unit"]
        if "default_storage" not in raw_payload and raw_payload.get("storage_location") not in (None, ""):
            raw_payload["default_storage"] = raw_payload["storage_location"]
        for legacy_key in (
            "stock_quantity",
            "stockQuantity",
            "stock_unit",
            "stockUnit",
            "expiry_date",
            "expiryDate",
            "storage_location",
            "storageLocation",
        ):
            raw_payload.pop(legacy_key, None)
    else:
        legacy_stock_fields = [
            key
            for key in ("stock_quantity", "stock_unit", "expiry_date", "storage_location")
            if raw_payload.get(key) not in (None, "")
        ]
        if legacy_stock_fields:
            raise ValueError("成品库存数量与到期日请使用库存入库或库存操作处理，食物资料仅维护默认单位与默认存放位置")
        for legacy_key in ("stock_quantity", "stock_unit", "expiry_date", "storage_location"):
            raw_payload.pop(legacy_key, None)
    if "recipe_id" not in raw_payload and "recipeId" in raw_payload:
        raw_payload["recipe_id"] = raw_payload["recipeId"]
    if (
        existing_food is not None
        and is_synced_self_made_food(existing_food)
        and "recipe_id" not in raw_payload
    ):
        raw_payload["recipe_id"] = existing_food.recipe_id

    for optional_key in (
        "flavor_tags",
        "scene_tags",
        "suitable_meal_types",
        "source_name",
        "purchase_source",
        "scene",
        "notes",
        "routine_note",
        "favorite",
        "default_unit",
        "default_storage",
        "unit_conversions",
        "media_ids",
        "mediaIds",
    ):
        if raw_payload.get(optional_key) is None:
            raw_payload.pop(optional_key, None)
    validated_food = CreateFoodRequest.model_validate(raw_payload)
    dumped_food = {
        key: value
        for key, value in validated_food.model_dump(mode="json").items()
        if key in CreateFoodRequest.model_fields
    }
    for optional_field in (
        "default_unit",
        "default_storage",
        "linked_ingredient_id",
        "default_low_stock_threshold",
        "unit_conversions",
    ):
        if optional_field not in validated_food.model_fields_set:
            dumped_food.pop(optional_field, None)
    food = _strip_transport_fields(dumped_food)
    if not str(food.get("name") or "").strip():
        raise ValueError("食物名称不能为空")
    if not str(food.get("category") or "").strip():
        raise ValueError("食物分类不能为空")
    if "default_unit" in food:
        food["default_unit"] = normalize_unit_label(str(food["default_unit"] or ""))
    if "default_storage" in food:
        cleaned_default_storage = str(food["default_storage"] or "").strip()
        if cleaned_default_storage not in {"冷藏", "冷冻", "常温", ""}:
            raise ValueError("默认存放位置必须是 冷藏、冷冻 或 常温")
        food["default_storage"] = cleaned_default_storage
    if "linked_ingredient_id" in food:
        linked_ingredient_id = str(food.get("linked_ingredient_id") or "").strip() or None
        if linked_ingredient_id is not None:
            if food["type"] == FoodType.SELF_MADE.value:
                raise ValueError("家常菜由菜谱自动同步，不支持关联单一食材")
            _load_by_id(
                db,
                Ingredient,
                family_id=family_id,
                ids=[linked_ingredient_id],
                label="关联食材",
                allow_archived=bool(
                    existing_food is not None
                    and linked_ingredient_id == existing_food.linked_ingredient_id
                ),
            )
        food["linked_ingredient_id"] = linked_ingredient_id
    effective_default_unit = (
        str(food["default_unit"] or "")
        if "default_unit" in food
        else (existing_food.default_unit if existing_food is not None else "")
    )
    if "unit_conversions" in food:
        raw_conversions = food.get("unit_conversions") or []
        if raw_conversions:
            try:
                food["unit_conversions"] = validate_unit_conversions(effective_default_unit, raw_conversions)
            except UnitConversionError as exc:
                raise ValueError(str(exc)) from exc
        else:
            food["unit_conversions"] = []
    elif (
        "default_unit" in food
        and existing_food is not None
        and existing_food.unit_conversions
    ):
        try:
            validate_unit_conversions(effective_default_unit, existing_food.unit_conversions)
        except UnitConversionError as exc:
            raise ValueError(str(exc)) from exc
    if existing_food is not None and is_synced_self_made_food(existing_food):
        validate_synced_food_update_payload(existing_food, food["type"], food.get("recipe_id"))
        recipe_id = food.get("recipe_id")
        if recipe_id:
            recipe = _load_by_id(db, Recipe, family_id=family_id, ids=[recipe_id], label="菜谱")[str(recipe_id)]
            food["name"] = recipe.title
    else:
        validate_non_synced_food_payload(food["type"], food.get("recipe_id"))
    return food


def normalize_food_profile_draft_for_tools(
    db: Session,
    *,
    family_id: str,
    payload: Any,
    phase: str = "proposal",
    existing_food: Food | None = None,
) -> dict[str, Any]:
    del existing_food
    if not isinstance(payload, dict):
        raise ValueError("食物资料草稿格式不正确")
    _reject_legacy_timestamp_occ(payload, phase=phase)
    raw_schema = payload.get("schemaVersion") or payload.get("schema_version")
    if raw_schema is not None and str(raw_schema) != "food_profile_operation.v1":
        raise ValueError("食物资料草稿仅支持 food_profile_operation.v1，请使用 action + payload 结构")
    return _normalize_food_profile_operation_draft(db, family_id=family_id, payload=payload, phase=phase)


def _normalize_food_profile_operation_draft(db: Session, *, family_id: str, payload: dict[str, Any], phase: str = "proposal") -> dict[str, Any]:
    _reject_legacy_timestamp_occ(payload, phase=phase)
    action = str(payload.get("action") or "")
    if action not in {"create", "update", "set_favorite"}:
        raise ValueError("食物资料操作类型不正确")
    misplaced_top_level = sorted(
        key
        for key in (
            "name",
            "type",
            "category",
            "flavor_tags",
            "scene_tags",
            "suitable_meal_types",
            "source_name",
            "purchase_source",
            "scene",
            "routine_note",
            "repurchase",
            "recipe_id",
            "media_ids",
            "favorite",
            "notes",
            "price",
            "rating",
            "default_unit",
            "default_storage",
            "default_low_stock_threshold",
            "linked_ingredient_id",
            "unit_conversions",
            "stock_quantity",
            "stock_unit",
            "expiry_date",
            "storage_location",
        )
        if key in payload and payload.get(key) is not None
    )
    incoming_payload = payload.get("payload")
    if misplaced_top_level:
        raise ValueError(
            f"操作式食物资料草稿的业务字段必须放在 payload 内：{', '.join(misplaced_top_level)}"
        )
    if not isinstance(incoming_payload, dict):
        raise ValueError("操作式食物资料草稿必须提供 payload 对象")
    if action == "create":
        normalized = _normalize_food_profile_fields(db, family_id=family_id, payload=incoming_payload, phase=phase)
        return {
            "draftType": "food_profile",
            "schemaVersion": "food_profile_operation.v1",
            "action": "create",
            "payload": normalized,
        }
    target_id = str(payload.get("targetId") or payload.get("target_id") or "")
    if not target_id:
        raise ValueError("食物资料操作必须引用真实食物")
    food = _load_by_id(db, Food, family_id=family_id, ids=[target_id], label="食物")[target_id]
    supplied_version = _extract_supplied_version(payload, "expectedRowVersion", "expected_row_version")
    if action == "set_favorite":
        if not isinstance(incoming_payload.get("favorite"), bool):
            raise ValueError("设置食物收藏状态必须提供布尔值 favorite")
        unknown_keys = sorted(set(incoming_payload) - {"favorite"})
        if unknown_keys:
            raise ValueError(f"设置食物收藏状态包含未知字段：{', '.join(unknown_keys)}")
        favorite = incoming_payload["favorite"]
        return {
            "draftType": "food_profile",
            "schemaVersion": "food_profile_operation.v1",
            "action": "set_favorite",
            "targetId": food.id,
            # The favorite action may omit the concurrency fact.  When one is
            # supplied, keep it so manual approval retains strict OCC.
            "expectedRowVersion": (
                int(food.row_version)
                if phase == "proposal" and supplied_version is None
                else _normalize_expected_row_version(supplied_version)
            ),
            "before": _serialize_food_before(db, food),
            "payload": {"favorite": favorite},
        }
    expected_row_version = _normalize_expected_row_version(supplied_version)
    before = _serialize_food_before(db, food)
    normalized = _normalize_food_profile_fields(
        db,
        family_id=family_id,
        payload=incoming_payload,
        existing_food=food,
        phase=phase,
    )
    if incoming_payload.get("media_ids") is None and incoming_payload.get("mediaIds") is None:
        normalized["media_ids"] = _bound_media_ids(
            db,
            family_id=family_id,
            entity_type="food",
            entity_id=food.id,
        )
    return {
        "draftType": "food_profile",
        "schemaVersion": "food_profile_operation.v1",
        "action": "update",
        "targetId": food.id,
        "expectedRowVersion": expected_row_version,
        "before": before,
        "payload": normalized,
    }


_RESOLUTION_CAMEL_TO_SNAKE = {
    "availabilityLevel": "availability_level",
    "inventoryStatus": "inventory_status",
    "purchaseDate": "purchase_date",
    "expiryDate": "expiry_date",
    "storageLocation": "storage_location",
    "markInventoryConfirmed": "mark_inventory_confirmed",
    "confirmAbsent": "confirm_absent",
}


def _normalize_resolution_keys(raw: Any) -> Any:
    if not isinstance(raw, dict):
        return raw
    normalized: dict[str, Any] = {}
    for key, value in raw.items():
        mapped = _RESOLUTION_CAMEL_TO_SNAKE.get(str(key), str(key))
        normalized[mapped] = value
    return normalized


def _validate_ingredient_profile_fields(ingredient_payload: dict[str, Any]) -> None:
    if not str(ingredient_payload.get("name") or "").strip():
        raise ValueError("食材名称不能为空")
    if not str(ingredient_payload.get("category") or "").strip():
        raise ValueError("食材分类不能为空")
    if not str(ingredient_payload.get("default_storage") or "").strip():
        raise ValueError("食材默认存放方式不能为空")
    expiry_days = ingredient_payload.get("default_expiry_days")
    if expiry_days is not None:
        if isinstance(expiry_days, bool) or not isinstance(expiry_days, int) or expiry_days < 1 or expiry_days > 3650:
            raise ValueError("默认保质期天数必须在 1 到 3650 之间")


def _normalize_single_ingredient_operation(
    db: Session,
    *,
    family_id: str,
    operation: dict[str, Any],
    phase: str,
) -> dict[str, Any]:
    _reject_legacy_timestamp_occ(operation, phase=phase)
    action = str(operation.get("action") or "")
    if action not in {"create", "update", "transition_tracking_mode"}:
        raise ValueError("食材档案操作类型不正确")
    incoming_op_payload = operation.get("payload")
    if not isinstance(incoming_op_payload, dict):
        raise ValueError("食材档案操作必须提供 payload 对象")
    op_id = _normalize_operation_id(operation.get("operationId") or operation.get("operation_id"))

    if action == "transition_tracking_mode":
        target_id = str(operation.get("targetId") or operation.get("target_id") or "")
        if not target_id:
            raise ValueError("切换数量记录方式必须引用真实食材")
        ingredient = _load_by_id(db, Ingredient, family_id=family_id, ids=[target_id], label="食材")[target_id]
        expected_row_version = _normalize_expected_row_version(
            _extract_supplied_version(operation, "expectedRowVersion", "expected_row_version")
        )
        state = db.scalar(
            select(IngredientInventoryState).where(
                IngredientInventoryState.family_id == family_id,
                IngredientInventoryState.ingredient_id == ingredient.id,
            )
        )
        physical_batches = list(
            db.scalars(
                select(InventoryItem)
                .where(
                    InventoryItem.family_id == family_id,
                    InventoryItem.ingredient_id == ingredient.id,
                    InventoryItem.quantity - InventoryItem.consumed_quantity - InventoryItem.disposed_quantity > 0,
                )
                .order_by(InventoryItem.id.asc())
            )
        )
        incoming = incoming_op_payload
        incoming_ingredient_version = incoming.get("expected_ingredient_row_version")
        if incoming_ingredient_version is not None:
            parsed_incoming_ingredient_version = _normalize_expected_row_version(
                incoming_ingredient_version,
                field_name="expected_ingredient_row_version",
            )
            if parsed_incoming_ingredient_version != expected_row_version:
                raise ValueError("食材版本基线与切换请求不一致")
        target_mode = incoming.get("target_mode") or incoming.get("targetMode")
        current_mode = (
            ingredient.quantity_tracking_mode.value
            if hasattr(ingredient.quantity_tracking_mode, "value")
            else str(ingredient.quantity_tracking_mode)
        )
        if not target_mode or str(target_mode) == current_mode:
            raise ValueError("目标数量记录方式必须与当前方式不同")
        request = IngredientTrackingModeTransitionRequest.model_validate(
            {
                "expected_ingredient_row_version": expected_row_version,
                "target_mode": target_mode,
                "expected_state_row_version": (
                    incoming.get("expected_state_row_version")
                    if phase == "approval"
                    else int(state.row_version) if state is not None else None
                ),
                "observed_batches": (
                    incoming.get("observed_batches")
                    if phase == "approval"
                    else (
                        [
                            {
                                "inventory_item_id": item.id,
                                "expected_row_version": int(item.row_version),
                            }
                            for item in physical_batches
                        ]
                        if str(target_mode) == IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY.value
                        else []
                    )
                ),
                "presence_resolution": _normalize_resolution_keys(
                    incoming.get("presence_resolution") or incoming.get("presenceResolution")
                ),
                "exact_resolution": _normalize_resolution_keys(
                    incoming.get("exact_resolution") or incoming.get("exactResolution")
                ),
            }
        )
        if phase == "approval":
            if not isinstance(operation.get("before"), dict):
                raise ValueError("确认阶段缺少食材原始快照")
            before = operation["before"]
        else:
            before = _serialize_ingredient_before(ingredient)
            before["quantity_tracking_mode"] = current_mode
        return {
            "operationId": op_id,
            "action": "transition_tracking_mode",
            "targetId": ingredient.id,
            "expectedRowVersion": expected_row_version,
            "before": before,
            "payload": request.model_dump(mode="json"),
        }

    request_model = CreateIngredientRequest if action == "create" else IngredientPayloadRequest
    ingredient_input = dict(incoming_op_payload)
    for optional_key in (
        "unit_conversions",
        "quantity_tracking_mode",
        "default_expiry_mode",
        "notes",
        "media_ids",
        "mediaIds",
    ):
        if ingredient_input.get(optional_key) is None:
            ingredient_input.pop(optional_key, None)
    ingredient_payload = _strip_transport_fields(request_model.model_validate(ingredient_input).model_dump(mode="json"))
    _validate_ingredient_profile_fields(ingredient_payload)
    if action == "create":
        return {
            "operationId": op_id,
            "action": "create",
            "payload": ingredient_payload,
        }
    target_id = str(operation.get("targetId") or operation.get("target_id") or "")
    if not target_id:
        raise ValueError("更新食材档案必须引用真实食材")
    ingredient = _load_by_id(db, Ingredient, family_id=family_id, ids=[target_id], label="食材")[target_id]
    current_tracking_mode = (
        ingredient.quantity_tracking_mode.value
        if hasattr(ingredient.quantity_tracking_mode, "value")
        else str(ingredient.quantity_tracking_mode)
    )
    if (
        incoming_op_payload.get("quantity_tracking_mode") is not None
        and ingredient_payload["quantity_tracking_mode"] != current_tracking_mode
    ):
        raise ValueError(TRACKING_TRANSITION_REQUIRED_MESSAGE)
    ingredient_payload["quantity_tracking_mode"] = current_tracking_mode
    ingredient_payload = _strip_transport_fields(
        IngredientPayloadRequest.model_validate(ingredient_payload).model_dump(mode="json")
    )
    if incoming_op_payload.get("media_ids") is None and incoming_op_payload.get("mediaIds") is None:
        ingredient_payload["media_ids"] = _bound_media_ids(
            db,
            family_id=family_id,
            entity_type="ingredient",
            entity_id=ingredient.id,
        )
    return {
        "operationId": op_id,
        "action": "update",
        "targetId": ingredient.id,
        "expectedRowVersion": _normalize_expected_row_version(
            _extract_supplied_version(operation, "expectedRowVersion", "expected_row_version")
        ),
        "before": _serialize_ingredient_before(ingredient),
        "payload": ingredient_payload,
    }


def normalize_ingredient_profile_draft(
    db: Session,
    *,
    family_id: str,
    payload: Any,
    phase: str = "proposal",
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("食材档案草稿格式不正确")
    _reject_legacy_timestamp_occ(payload, phase=phase)
    raw_schema = payload.get("schemaVersion") or payload.get("schema_version")
    if raw_schema is not None and str(raw_schema) != "ingredient_profile_operation.v1":
        raise ValueError("食材档案草稿仅支持 ingredient_profile_operation.v1，请使用 operations 结构")
    operations = payload.get("operations")
    if not isinstance(operations, list) or not operations:
        raise ValueError("食材档案草稿已统一为 ingredient_profile_operation.v1，请提供非空 operations 列表")
    if len(operations) > 5:
        raise ValueError("食材档案操作一次不能超过 5 项")
    if any(
        isinstance(op, dict) and str(op.get("action") or "") == "transition_tracking_mode"
        for op in operations
    ) and len(operations) > 1:
        raise ValueError("切换数量记录方式仅支持单条食材操作，不能与其他操作合并")

    normalized_operations: list[dict[str, Any]] = []
    seen_operation_ids: set[str] = set()
    seen_create_names: set[str] = set()
    seen_update_targets: set[str] = set()
    seen_media_ids: set[str] = set()
    for operation in operations:
        if not isinstance(operation, dict):
            raise ValueError("食材档案操作项格式不正确")
        normalized_op = _normalize_single_ingredient_operation(
            db,
            family_id=family_id,
            operation=operation,
            phase=phase,
        )
        op_id = str(normalized_op.get("operationId") or "").strip()
        if op_id in seen_operation_ids:
            raise ValueError("同一份食材档案草稿中不能包含重复的操作标识")
        seen_operation_ids.add(op_id)
        if normalized_op["action"] == "create":
            normalized_name = str(normalized_op["payload"].get("name") or "").strip().casefold()
            if normalized_name in seen_create_names:
                raise ValueError("批量创建食材中存在重复名称")
            seen_create_names.add(normalized_name)
        elif normalized_op["action"] == "update":
            target_id = str(normalized_op.get("targetId") or "")
            if target_id in seen_update_targets:
                raise ValueError("同一份食材档案草稿中不能重复修改同一食材")
            seen_update_targets.add(target_id)
        op_payload = normalized_op.get("payload")
        if isinstance(op_payload, dict) and isinstance(op_payload.get("media_ids"), list):
            op_media_ids = {
                str(media_id).strip()
                for media_id in op_payload["media_ids"]
                if media_id is not None and str(media_id).strip()
            }
            if op_media_ids & seen_media_ids:
                raise ValueError("同一附件不能同时绑定到多个食材档案")
            seen_media_ids.update(op_media_ids)
        normalized_operations.append(normalized_op)
    return {
        "draftType": "ingredient_profile",
        "schemaVersion": "ingredient_profile_operation.v1",
        "operations": normalized_operations,
    }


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

    from app.core.enums import InventoryTargetType
    from sqlalchemy.orm.attributes import set_committed_value
    from app.services.food_inventory import (
        food_canonical_unit,
        food_item_remaining_in_default,
        is_food_stock_managed,
    )
    from app.repos.media import get_food_media_map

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
    inventory_states_by_ingredient_id = {
        state.ingredient_id: state
        for state in db.scalars(
            select(IngredientInventoryState).where(
                IngredientInventoryState.family_id == family_id,
                IngredientInventoryState.ingredient_id.in_(presence_ingredient_ids),
            )
        )
    } if presence_ingredient_ids else {}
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
    today = today_for_family(family_id)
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
            canonical_unit = food_canonical_unit(food) or (
                normalize_unit_label(inventory_item.unit) if inventory_item is not None else ""
            ) or "份"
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
            if action == "consume":
                if quantity is None:
                    raise ValueError("消耗数量不能为空")
                if inventory_item is not None:
                    candidate_items = [inventory_item]
                else:
                    candidate_items = list(
                        db.scalars(
                            select(InventoryItem)
                            .where(
                                InventoryItem.family_id == family_id,
                                InventoryItem.target_type == InventoryTargetType.FOOD.value,
                                InventoryItem.food_id == food.id,
                            )
                            .order_by(InventoryItem.id.asc())
                        )
                    )
                    for candidate in candidate_items:
                        set_committed_value(candidate, "food", food)
                try:
                    requested = (
                        quantize_quantity(quantity)
                        if unit == canonical_unit
                        else convert_quantity_to_default_unit(
                            quantity,
                            canonical_unit,
                            food.unit_conversions or [],
                            unit,
                        )
                    )
                    if quantity > 0 and requested <= 0:
                        raise ValueError(f"{food.name} 消耗数量换算后小于最小计量精度（0.01），请调整数量或单位")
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
                            food_item_remaining_in_default(item, food)
                            - reserved_by_inventory_item.get(item.id, Decimal("0")),
                            Decimal("0"),
                        )
                        for item in available_items
                    }
                    available = sum(available_by_item.values(), Decimal("0"))
                    record["batchOptions"] = [
                        {
                            "id": item.id,
                            "label": " · ".join(
                                value
                                for value in [
                                    f"到期 {item.expiry_date.isoformat()}" if item.expiry_date else "未记录到期日",
                                    item.storage_location,
                                ]
                                if value
                            ),
                            "remainingQuantity": float(
                                available_by_item[item.id]
                                if unit == canonical_unit
                                else convert_quantity_from_default_unit(
                                    available_by_item[item.id],
                                    canonical_unit,
                                    food.unit_conversions or [],
                                    unit,
                                )
                            ),
                            "unit": unit,
                            "expiryDate": item.expiry_date.isoformat() if item.expiry_date else None,
                            "rowVersion": int(item.row_version),
                        }
                        for item in available_items
                        if available_by_item[item.id] > 0
                    ]
                except UnitConversionError as exc:
                    raise ValueError(str(exc)) from exc
                if available < requested:
                    available_in_unit = (
                        available
                        if unit == canonical_unit
                        else convert_quantity_from_default_unit(
                            available,
                            canonical_unit,
                            food.unit_conversions or [],
                            unit,
                        )
                    )
                    raise ValueError(f"{food.name} 当前最多只能消费 {float(available_in_unit):g}{unit}")
                remaining_to_reserve = requested
                for item in available_items:
                    if remaining_to_reserve <= 0:
                        break
                    reservation = min(available_by_item[item.id], remaining_to_reserve)
                    reserved_by_inventory_item[item.id] = (
                        reserved_by_inventory_item.get(item.id, Decimal("0")) + reservation
                    )
                    remaining_to_reserve -= reservation
            else:
                if inventory_item is None:
                    raise ValueError("销毁操作必须指定库存批次")
                try:
                    available = max(
                        food_item_remaining_in_default(inventory_item, food)
                        - reserved_by_inventory_item.get(inventory_item.id, Decimal("0")),
                        Decimal("0"),
                    )
                except UnitConversionError as exc:
                    raise ValueError(str(exc)) from exc
                if available <= 0:
                    raise ValueError(f"{food.name} 的所选库存批次已无剩余数量")
                try:
                    available_in_unit = (
                        available
                        if unit == canonical_unit
                        else convert_quantity_from_default_unit(
                            available,
                            canonical_unit,
                            food.unit_conversions or [],
                            unit,
                        )
                    )
                    explicit_dispose_all = operation.get("disposeAll") is True
                    is_dispose_all = (
                        quantity is None
                        or (
                            explicit_dispose_all
                            and quantize_quantity(quantity) == quantize_quantity(available_in_unit)
                        )
                    )
                    if is_dispose_all:
                        quantity = available_in_unit
                        record["quantity"] = float(available_in_unit) if available_in_unit > 0 else None
                        record["disposeAll"] = True
                        requested = available
                    else:
                        requested = (
                            quantize_quantity(quantity)
                            if unit == canonical_unit
                            else convert_quantity_to_default_unit(
                                quantity,
                                canonical_unit,
                                food.unit_conversions or [],
                                unit,
                            )
                        )
                        if quantity > 0 and requested <= 0:
                            raise ValueError(
                                f"{food.name} 销毁数量换算后小于最小计量精度（0.01），请调整数量或单位"
                            )
                except UnitConversionError as exc:
                    raise ValueError(str(exc)) from exc
                if not is_dispose_all and requested > available:
                    raise ValueError(f"{food.name} 当前最多只能销毁 {float(available_in_unit):g}{unit}")
                reserved_by_inventory_item[inventory_item.id] = (
                    reserved_by_inventory_item.get(inventory_item.id, Decimal("0")) + requested
                )
                if not record["reason"]:
                    raise ValueError("销毁库存必须填写原因")
                record["remainingQuantity"] = float(available_in_unit)
                record["batchOptions"] = [
                    {
                        "id": inventory_item.id,
                        "label": " · ".join(
                            value
                            for value in [
                                f"到期 {inventory_item.expiry_date.isoformat()}"
                                if inventory_item.expiry_date
                                else "未记录到期日",
                                inventory_item.storage_location,
                            ]
                            if value
                        ),
                        "remainingQuantity": record["remainingQuantity"],
                        "unit": unit,
                        "expiryDate": inventory_item.expiry_date.isoformat()
                        if inventory_item.expiry_date
                        else None,
                        "rowVersion": int(inventory_item.row_version),
                    }
                ]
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
            "image": _serialize_draft_media(ingredient_media_map[("ingredient", ingredient.id)][0])
            if ingredient_media_map.get(("ingredient", ingredient.id))
            else None,
            "remainingQuantity": None,
            "batchOptions": [],
        }

        if action == "consume":
            if quantity is None and tracks_quantity(ingredient):
                raise ValueError("消耗数量不能为空")
            if not tracks_quantity(ingredient):
                raise PresenceStateRequiredError(
                    f"{ingredient.name} 不记录精确数量；用掉一部分后请把库存状态更新为‘少量’，用完后更新为‘没有了’"
                )
            candidate_items = [inventory_item] if inventory_item is not None else list(
                db.scalars(
                    select(InventoryItem).where(
                        InventoryItem.family_id == family_id,
                        InventoryItem.ingredient_id == ingredient.id,
                    )
                )
            )
            try:
                requested = convert_quantity_to_default_unit(
                    quantity,
                    ingredient.default_unit,
                    ingredient.unit_conversions,
                    unit,
                )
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
                        inventory_remaining_in_default(item, ingredient)
                        - reserved_by_inventory_item.get(item.id, Decimal("0")),
                        Decimal("0"),
                    )
                    for item in available_items
                }
                available = sum(available_by_item.values(), Decimal("0"))
                record["batchOptions"] = [
                    {
                        "id": item.id,
                        "label": " · ".join(
                            value
                            for value in [
                                f"到期 {item.expiry_date.isoformat()}" if item.expiry_date else "未记录到期日",
                                item.storage_location,
                            ]
                            if value
                        ),
                        "remainingQuantity": float(
                            convert_quantity_from_default_unit(
                                available_by_item[item.id],
                                ingredient.default_unit,
                                ingredient.unit_conversions,
                                unit,
                            )
                        ),
                        "unit": unit,
                        "expiryDate": item.expiry_date.isoformat() if item.expiry_date else None,
                        "rowVersion": int(item.row_version),
                    }
                    for item in available_items
                    if available_by_item[item.id] > 0
                ]
            except UnitConversionError as exc:
                raise ValueError(str(exc)) from exc
            if available < requested:
                available_in_unit = convert_quantity_from_default_unit(
                    available,
                    ingredient.default_unit,
                    ingredient.unit_conversions,
                    unit,
                )
                raise ValueError(f"{ingredient.name} 当前最多只能消费 {float(available_in_unit):g}{unit}")
            remaining_to_reserve = requested
            for item in available_items:
                if remaining_to_reserve <= 0:
                    break
                reservation = min(available_by_item[item.id], remaining_to_reserve)
                reserved_by_inventory_item[item.id] = (
                    reserved_by_inventory_item.get(item.id, Decimal("0")) + reservation
                )
                remaining_to_reserve -= reservation
        else:
            if not tracks_quantity(ingredient):
                raise PresenceStateRequiredError(
                    f"{ingredient.name} 不记录数量，请通过库存状态接口标记缺货，不能按库存批次销毁"
                )
            if inventory_item is None:
                raise ValueError("销毁操作必须指定库存批次")
            try:
                available = max(
                    inventory_remaining_in_default(inventory_item, ingredient)
                    - reserved_by_inventory_item.get(inventory_item.id, Decimal("0")),
                    Decimal("0"),
                )
            except UnitConversionError as exc:
                raise ValueError(str(exc)) from exc
            if available <= 0:
                raise ValueError(f"{ingredient.name} 的所选库存批次已无剩余数量")
            try:
                available_in_unit = convert_quantity_from_default_unit(
                    available,
                    ingredient.default_unit,
                    ingredient.unit_conversions,
                    unit,
                )
                explicit_dispose_all = operation.get("disposeAll") is True
                is_dispose_all = (
                    quantity is None
                    or (
                        explicit_dispose_all
                        and quantize_quantity(quantity) == quantize_quantity(available_in_unit)
                    )
                )
                if is_dispose_all:
                    quantity = available_in_unit
                    record["quantity"] = float(available_in_unit) if available_in_unit > 0 else None
                    record["disposeAll"] = True
                    requested = available
                else:
                    requested = convert_quantity_to_default_unit(
                        quantity,
                        ingredient.default_unit,
                        ingredient.unit_conversions,
                        unit,
                    )
                    if quantity > 0 and requested <= 0:
                        raise ValueError(
                            f"{ingredient.name} 销毁数量换算后小于最小计量精度（0.01），请调整数量或单位"
                        )
            except UnitConversionError as exc:
                raise ValueError(str(exc)) from exc
            if not is_dispose_all and requested > available:
                raise ValueError(f"{ingredient.name} 当前最多只能销毁 {float(available_in_unit):g}{unit}")
            reserved_by_inventory_item[inventory_item.id] = (
                reserved_by_inventory_item.get(inventory_item.id, Decimal("0")) + requested
            )
            if not record["reason"]:
                raise ValueError("销毁库存必须填写原因")
            record["remainingQuantity"] = float(available_in_unit)
            record["batchOptions"] = [
                {
                    "id": inventory_item.id,
                    "label": " · ".join(
                        value
                        for value in [
                            f"到期 {inventory_item.expiry_date.isoformat()}"
                            if inventory_item.expiry_date
                            else "未记录到期日",
                            inventory_item.storage_location,
                        ]
                        if value
                    ),
                    "remainingQuantity": record["remainingQuantity"],
                    "unit": unit,
                    "expiryDate": inventory_item.expiry_date.isoformat()
                    if inventory_item.expiry_date
                    else None,
                    "rowVersion": int(inventory_item.row_version),
                }
            ]
        normalized.append(record)

    return {
        "draftType": "inventory_operation",
        "schemaVersion": "inventory_operation.v1",
        "operations": normalized,
        "source": payload.get("source") if isinstance(payload.get("source"), dict) else {},
    }


def _load_by_id(
    db: Session,
    model: Any,
    *,
    family_id: str,
    ids: list[str],
    label: str,
    allow_archived: bool = False,
) -> dict[str, Any]:
    unique_ids = list(dict.fromkeys(ids))
    if not unique_ids:
        return {}
    rows = list(db.scalars(select(model).where(model.family_id == family_id, model.id.in_(unique_ids))))
    by_id = {row.id: row for row in rows}
    missing = [item for item in unique_ids if item not in by_id]
    if missing:
        raise ValueError(f"草稿包含不属于当前家庭的{label}: {', '.join(missing)}")
    if not allow_archived and model in (Food, Ingredient, Recipe):
        for item_id in unique_ids:
            row = by_id[item_id]
            if getattr(row, "archived_at", None) is not None:
                name = getattr(row, "name", None) or getattr(row, "title", None) or item_id
                code = (
                    "food_archived"
                    if model is Food
                    else ("ingredient_archived" if model is Ingredient else "recipe_archived")
                )
                raise AIConflictError(f"{label}“{name}”已归档，请先恢复后再操作", code=code)
    return by_id


def _load_meal_plan_targets(
    db: Session,
    *,
    family_id: str,
    user_id: str | None,
    ids: list[str],
) -> dict[str, FoodPlanItem]:
    unique_ids = list(dict.fromkeys(ids))
    if not unique_ids:
        return {}
    statement = (
        select(FoodPlanItem)
        .where(FoodPlanItem.family_id == family_id, FoodPlanItem.id.in_(unique_ids))
        .options(selectinload(FoodPlanItem.food))
    )
    rows = list(db.scalars(statement))
    by_id = {row.id: row for row in rows}
    missing = [item for item in unique_ids if item not in by_id]
    if missing:
        raise ValueError(f"草稿包含不属于当前家庭的餐食计划: {', '.join(missing)}")
    return by_id


_LEGACY_TIMESTAMP_OCC_FIELDS = (
    "baseUpdatedAt",
    "base_updated_at",
    "planItemBaseUpdatedAt",
    "plan_item_base_updated_at",
)


def _reject_legacy_timestamp_occ(mapping: dict[str, Any], *, phase: str = "proposal") -> None:
    for legacy_key in _LEGACY_TIMESTAMP_OCC_FIELDS:
        if legacy_key not in mapping:
            continue
        if phase == "approval":
            raise ValueError("该草稿生成于系统版本校验升级前，请刷新后重新生成草稿")
        raise ValueError(f"不再支持旧时间戳并发字段 {legacy_key}，请改用整数版本字段")


def _extract_supplied_version(mapping: dict[str, Any], camel_key: str, snake_key: str) -> Any:
    return extract_supplied_row_version(mapping, camel_key, snake_key)


def _normalize_expected_row_version(value: Any, *, field_name: str = "expectedRowVersion") -> int:
    if value is None:
        raise ValueError(f"修改或删除操作必须提供 {field_name}")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field_name} 必须是大于等于 1 的整数")
    return int(value)


def _serialize_shopping_before(item: ShoppingListItem) -> dict[str, Any]:
    record = serialize_shopping_item(item)
    return {
        "id": record["id"],
        "ingredientId": record["ingredient_id"],
        "foodId": record.get("food_id"),
        "targetType": record.get("target_type"),
        "title": record["title"],
        "quantity": record["quantity"],
        "unit": record["unit"],
        "quantityMode": record["quantity_mode"],
        "displayLabel": record["display_label"],
        "reason": record["reason"],
        "done": record["done"],
        "updatedAt": record["updated_at"].isoformat() if hasattr(record.get("updated_at"), "isoformat") else record.get("updated_at"),
    }


def _serialize_meal_plan_before(item: FoodPlanItem) -> dict[str, Any]:
    record = serialize_food_plan_item(item)
    return {
        "id": record["id"],
        "date": record["plan_date"].isoformat() if hasattr(record.get("plan_date"), "isoformat") else record.get("plan_date"),
        "mealType": record["meal_type"].value if hasattr(record.get("meal_type"), "value") else record.get("meal_type"),
        "title": record.get("food_name") or "",
        "foodId": record["food_id"],
        "reason": record["note"],
        "status": record["status"],
        "updatedAt": record["updated_at"].isoformat() if hasattr(record.get("updated_at"), "isoformat") else record.get("updated_at"),
    }


def _serialize_ingredient_before(item: Ingredient) -> dict[str, Any]:
    record = serialize_ingredient(item, {})
    return {
        "id": record["id"],
        "name": record["name"],
        "category": record["category"],
        "default_unit": record["default_unit"],
        "default_storage": record["default_storage"],
        "default_expiry_mode": record["default_expiry_mode"],
        "default_expiry_days": record["default_expiry_days"],
        "default_low_stock_threshold": record["default_low_stock_threshold"],
        "notes": record["notes"],
        "updatedAt": record["updated_at"].isoformat() if hasattr(record.get("updated_at"), "isoformat") else record.get("updated_at"),
    }


def _load_meal_log_target(db: Session, *, family_id: str, meal_log_id: str) -> Any:
    meal_log = db.scalar(
        select(MealLog)
        .where(MealLog.family_id == family_id, MealLog.id == meal_log_id)
        .options(selectinload(MealLog.food_entries).selectinload(MealLogFood.food))
    )
    if meal_log is None:
        raise ValueError("餐食记录不存在或不属于当前家庭")
    return meal_log


def _serialize_meal_log_before(item: Any) -> dict[str, Any]:
    record = serialize_meal_log(item, {})
    return jsonable_encoder(
        {
            "id": record["id"],
            "date": record["date"],
            "mealType": record["meal_type"],
            "participantUserIds": record["participant_user_ids"],
            "notes": record["notes"],
            "mood": record["mood"],
            "photos": record["photos"],
            "foods": [
                {
                    "id": entry["id"],
                    "foodId": entry["food_id"],
                    "foodName": entry["food_name"],
                    "servings": entry["servings"],
                    "note": entry["note"],
                    "rating": entry["rating"],
                }
                for entry in record["food_entries"]
            ],
            "updatedAt": record["updated_at"],
        }
    )


def _serialize_food_before(db: Session, item: Food) -> dict[str, Any]:
    record = serialize_food(item, {})
    linked_ingredient_name: str | None = None
    if item.linked_ingredient_id:
        linked_ing = db.scalar(
            select(Ingredient).where(
                Ingredient.family_id == item.family_id,
                Ingredient.id == item.linked_ingredient_id,
            )
        )
        if linked_ing is not None:
            linked_ingredient_name = linked_ing.name
    return {
        "id": record["id"],
        "name": record["name"],
        "type": record["type"],
        "category": record["category"],
        "favorite": record["favorite"],
        "recipe_id": record["recipe_id"],
        "default_unit": record["default_unit"],
        "default_storage": record["default_storage"],
        "linked_ingredient_id": record["linked_ingredient_id"],
        "linked_ingredient_name": linked_ingredient_name,
        "default_low_stock_threshold": record["default_low_stock_threshold"],
        "unit_conversions": record["unit_conversions"],
        "updatedAt": record["updated_at"].isoformat() if hasattr(record.get("updated_at"), "isoformat") else record.get("updated_at"),
    }


def _load_recipe_target(db: Session, *, family_id: str, recipe_id: str) -> Recipe:
    recipe = db.scalar(
        select(Recipe)
        .where(Recipe.family_id == family_id, Recipe.id == recipe_id)
        .options(selectinload(Recipe.ingredient_items), selectinload(Recipe.steps), selectinload(Recipe.cook_logs), selectinload(Recipe.foods))
    )
    if recipe is None:
        raise ValueError("菜谱不存在或不属于当前家庭")
    if recipe.archived_at is not None:
        raise AIConflictError(f"菜谱“{recipe.title}”已归档，请先恢复后再操作", code="recipe_archived")
    return recipe


def _load_recipe_cook_plan_item(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    recipe_id: str,
    plan_item_id: str | None,
) -> FoodPlanItem | None:
    if not plan_item_id:
        return None
    plan_item = db.scalar(
        select(FoodPlanItem)
        .options(selectinload(FoodPlanItem.food).selectinload(Food.recipe))
        .join(Food, FoodPlanItem.food_id == Food.id)
        .where(
            FoodPlanItem.family_id == family_id,
            FoodPlanItem.id == plan_item_id,
            Food.recipe_id == recipe_id,
        )
    )
    if plan_item is None:
        raise ValueError("做菜草稿引用的计划项不存在或不匹配当前菜谱")
    return plan_item


def _serialize_recipe_before(db: Session, *, family_id: str, recipe: Recipe) -> dict[str, Any]:
    record = serialize_recipe(recipe, {})
    media_count = len(record.get("images") or [])
    favorite_count = db.scalar(select(func.count(Food.id)).where(Food.family_id == family_id, Food.recipe_id == recipe.id, Food.favorite.is_(True))) or 0
    plan_item_count = db.scalar(
        select(func.count(FoodPlanItem.id))
        .join(Food, FoodPlanItem.food_id == Food.id)
        .where(FoodPlanItem.family_id == family_id, Food.recipe_id == recipe.id)
    ) or 0
    active_cook_log_count = sum(
        1 for cook_log in recipe.cook_logs if getattr(cook_log, "status", "applied") != "reverted"
    )
    return {
        "id": record["id"],
        "title": record["title"],
        "servings": record["servings"],
        "prep_minutes": record["prep_minutes"],
        "difficulty": record["difficulty"],
        "ingredient_items": record["ingredient_items"],
        "steps": record["steps"],
        "scene_tags": record["scene_tags"],
        "tips": record["tips"],
        "updatedAt": record["updated_at"].isoformat() if hasattr(record.get("updated_at"), "isoformat") else record.get("updated_at"),
        "linkedFoods": [{"id": food.id, "name": food.name, "recipe_id": food.recipe_id} for food in recipe.foods],
        "linkedFoodCount": len(recipe.foods),
        "planItemCount": plan_item_count,
        "cookLogCount": active_cook_log_count,
        "mediaCount": media_count,
        "favoriteCount": favorite_count,
        "deleteImpact": {
            "linkedFoodCount": len(recipe.foods),
            "linkedFoodIds": [food.id for food in recipe.foods],
            "linkedFoodNames": [food.name for food in recipe.foods],
            "planItemCount": plan_item_count,
            "cookLogCount": active_cook_log_count,
            "mediaCount": media_count,
            "willDeleteLinkedFoods": bool(recipe.foods),
            "willClearRecipeMedia": media_count > 0,
        },
    }


def _serialize_draft_media(asset: Any) -> dict[str, Any]:
    media = serialize_media_reference(asset)
    for key in ("created_at", "updated_at"):
        value = media.get(key)
        if hasattr(value, "isoformat"):
            media[key] = value.isoformat()
    return media


def _string_ids(values: Any) -> list[str]:
    return [str(value) for value in values if value]


def _strip_transport_fields(payload: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if key != "pending_image_job_id" or value}


def _string_list(value: Any, *, max_items: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item)[:80] for item in value[:max_items] if item]
