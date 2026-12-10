from __future__ import annotations
import math
from app.core.enums import IngredientQuantityTrackingMode, MealType
from app.models.domain import (
    AITaskDraft,
    Food,
    Ingredient,
    Recipe,
    ShoppingListItem,
)
from app.schemas.meal_logs import UpdateMealCompositionRequest, UpdateMealLogRequest
from app.schemas.shopping import CreateShoppingListItemRequest
from app.services.ai_contracts.draft_validation.common import (
    READY_LIKE_FOOD_TYPES,
    _bound_media_ids,
    _decimal_text,
    _extract_supplied_version,
    _load_by_id,
    _load_meal_log_target,
    _load_meal_plan_targets,
    _normalize_expected_row_version,
    _normalize_operation_id,
    _reject_legacy_timestamp_occ,
    _serialize_meal_log_before,
    _serialize_meal_plan_before,
    _serialize_shopping_before,
    _string_ids,
    _string_list,
)
from app.services.ai_contracts.errors import AIConflictError
from app.services.food_plan_locking import validate_food_plan_status_update
from app.services.food_stock_quantity import validate_food_stock_quantity_precision
from app.services.ingredient_units import (
    UnitConversionError,
    convert_quantity_from_default_unit,
    convert_quantity_to_default_unit,
    normalize_unit_label,
    quantize_quantity,
    resolve_ratio_to_default,
)
from app.services.shopping_writes import validate_shopping_quantity_and_unit
from datetime import date
from decimal import Decimal
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session
from typing import Any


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
    raw_sync_to_plan = (
        payload.get("syncToPlan")
        if "syncToPlan" in payload
        else payload.get("sync_to_plan")
    )
    if plan_item is not None:
        sync_to_plan = False
    elif isinstance(raw_sync_to_plan, bool):
        sync_to_plan = raw_sync_to_plan
    elif raw_sync_to_plan is None:
        sync_to_plan = True
    else:
        raise ValueError("syncToPlan 必须是布尔值")
    participant_user_ids = [
        str(item).strip()
        for item in payload.get("participantUserIds") or payload.get("participant_user_ids") or []
        if str(item).strip()
    ]
    if not participant_user_ids and user_id and str(user_id).strip():
        participant_user_ids = [str(user_id).strip()]
    return jsonable_encoder({
        "date": date.fromisoformat(str(payload.get("date"))).isoformat(),
        "mealType": MealType(str(payload.get("mealType"))).value,
        "participantUserIds": participant_user_ids,
        "foods": normalized_foods,
        "notes": str(payload.get("notes") or ""),
        "mood": str(payload.get("mood") or ""),
        "mediaIds": [str(item) for item in payload.get("mediaIds") or payload.get("media_ids") or [] if str(item).strip()],
        "planItemId": plan_item.id if plan_item is not None else None,
        "expectedPlanItemRowVersion": expected_plan_item_row_version,
        "syncToPlan": sync_to_plan,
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
