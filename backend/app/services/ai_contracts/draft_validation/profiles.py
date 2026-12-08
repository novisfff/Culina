from __future__ import annotations
from app.core.enums import FoodType, IngredientQuantityTrackingMode
from app.models.domain import (
    Food,
    Ingredient,
    IngredientInventoryState,
    InventoryItem,
    Recipe,
)
from app.schemas.foods import CreateFoodRequest
from app.schemas.ingredients import (
    CreateIngredientRequest,
    IngredientPayloadRequest,
    IngredientTrackingModeTransitionRequest,
)
from app.services.ai_contracts.draft_validation.common import (
    _bound_media_ids,
    _extract_supplied_version,
    _load_by_id,
    _normalize_expected_row_version,
    _normalize_operation_id,
    _reject_legacy_timestamp_occ,
    _serialize_food_before,
    _serialize_ingredient_before,
    _strip_transport_fields,
)
from app.services.food_writes import (
    is_synced_self_made_food,
    validate_non_synced_food_payload,
    validate_synced_food_update_payload,
)
from app.services.ingredient_inventory_state import TRACKING_TRANSITION_REQUIRED_MESSAGE
from app.services.ingredient_units import (
    UnitConversionError,
    normalize_unit_label,
    validate_unit_conversions,
)
from sqlalchemy import select
from sqlalchemy.orm import Session
from typing import Any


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
