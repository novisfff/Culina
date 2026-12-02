from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.exc import StaleDataError

from app.core.enums import InventoryTargetType
from app.core.utils import utcnow
from app.models.domain import (
    AIMessage,
    Food,
    IngredientInventoryState,
    InventoryItem,
    InventoryOperation,
)
from app.services.ai_contracts.errors import AIConflictError
from app.services.ai_contracts.inventory_projections import (
    decimal_text,
    entity_media_map,
    inventory_record,
    inventory_state_record,
)
from app.services.clock import today_for_family
from app.services.food_inventory import (
    food_canonical_unit,
    is_food_stock_managed,
    load_food_stock_summaries,
)
from app.services.ingredient_inventory_state import PresenceStateRequiredError
from app.services.inventory_expiry_actions import STALE_INVENTORY_DETAIL
from app.services.inventory_operation_locking import (
    InventoryTargetNotFoundError,
    LockedInventoryTargets,
    lock_inventory_targets,
)
from app.services.inventory_operation_history import canonical_request_hash
from app.services.inventory_operations import (
    apply_inventory_quantity_operations,
    consume_food_inventory,
    consume_ingredient_inventory,
    dispose_food_inventory_quantity,
    dispose_inventory_quantity,
)
from app.services.inventory_usage import tracks_quantity
from app.services.inventory_versions import InventoryConflictError, require_expected_version
from app.repos.inventory_operations import IDEMPOTENCY_KEY_REUSED_CODE
from app.services.ai_timeline import AITimelineService


MISSING_INVENTORY_BOUNDARY_DETAIL = "库存草稿缺少并发校验信息，请重新生成后确认"
IDEMPOTENCY_KEY_REUSED_RECOVERY_HINT = "请重新生成新的草稿后再提交"


def _required_row_version(operation: dict[str, Any], key: str) -> int:
    if key not in operation or isinstance(operation.get(key), bool):
        raise AIConflictError(MISSING_INVENTORY_BOUNDARY_DETAIL)
    try:
        value = int(operation[key])
    except (TypeError, ValueError) as exc:
        raise AIConflictError(MISSING_INVENTORY_BOUNDARY_DETAIL) from exc
    if value < 1:
        raise AIConflictError(MISSING_INVENTORY_BOUNDARY_DETAIL)
    return value


def _optional_row_version(operation: dict[str, Any], key: str) -> int | None:
    if key not in operation:
        raise AIConflictError(MISSING_INVENTORY_BOUNDARY_DETAIL)
    if operation[key] is None:
        return None
    return _required_row_version(operation, key)


def _operation_target_type(operation: dict[str, Any]) -> str:
    raw = str(operation.get("targetType") or operation.get("target_type") or "").strip().lower()
    if raw == "food":
        return "food"
    if not raw and (operation.get("foodId") or operation.get("food_id")):
        return "food"
    return "ingredient"


def _lock_and_validate_inventory_boundaries(
    db: Session,
    *,
    family_id: str,
    operations: Any,
) -> LockedInventoryTargets:
    if not isinstance(operations, list) or not operations:
        raise ValueError("库存操作草稿不能为空")

    ingredient_ids: list[str] = []
    food_ids: list[str] = []
    state_ingredient_ids: list[str] = []
    optional_state_ingredient_ids: list[str] = []
    inventory_item_ids: list[str] = []
    for operation in operations:
        if not isinstance(operation, dict):
            raise ValueError("库存操作项格式不正确")
        target_type = _operation_target_type(operation)
        if target_type == "food":
            food_id = str(operation.get("foodId") or operation.get("food_id") or "")
            if not food_id:
                raise ValueError("食物库存操作必须引用真实食物")
            food_ids.append(food_id)
            _required_row_version(operation, "expectedFoodRowVersion")
        else:
            ingredient_id = str(operation.get("ingredientId") or "")
            if not ingredient_id:
                raise ValueError("库存操作必须引用真实食材")
            ingredient_ids.append(ingredient_id)
            if "quantityTrackingMode" not in operation:
                raise AIConflictError(MISSING_INVENTORY_BOUNDARY_DETAIL)
            _required_row_version(operation, "expectedIngredientRowVersion")
            state_id = operation.get("stateId")
            expected_state_version = _optional_row_version(operation, "expectedStateRowVersion")
            if state_id is not None:
                if not str(state_id):
                    raise AIConflictError(MISSING_INVENTORY_BOUNDARY_DETAIL)
                if expected_state_version is None:
                    raise AIConflictError(MISSING_INVENTORY_BOUNDARY_DETAIL)
                state_ingredient_ids.append(ingredient_id)
            elif expected_state_version is not None:
                raise AIConflictError(MISSING_INVENTORY_BOUNDARY_DETAIL)
            elif str(operation["quantityTrackingMode"]) == "not_track_quantity":
                optional_state_ingredient_ids.append(ingredient_id)

        explicit_item_id = operation.get("inventoryItemId")
        expected_item_version = _optional_row_version(operation, "expectedInventoryItemRowVersion")
        if expected_item_version is not None and not explicit_item_id:
            raise AIConflictError(MISSING_INVENTORY_BOUNDARY_DETAIL)
        if explicit_item_id:
            inventory_item_ids.append(str(explicit_item_id))

        batch_options = operation.get("batchOptions")
        if not isinstance(batch_options, list):
            raise AIConflictError(MISSING_INVENTORY_BOUNDARY_DETAIL)
        for option in batch_options:
            if not isinstance(option, dict) or not option.get("id"):
                raise AIConflictError(MISSING_INVENTORY_BOUNDARY_DETAIL)
            _required_row_version(option, "rowVersion")
            inventory_item_ids.append(str(option["id"]))

    try:
        locked = lock_inventory_targets(
            db,
            family_id=family_id,
            ingredient_ids=ingredient_ids,
            food_ids=food_ids,
            state_ingredient_ids=state_ingredient_ids,
            optional_state_ingredient_ids=optional_state_ingredient_ids,
            inventory_item_ids=inventory_item_ids,
        )
    except InventoryTargetNotFoundError as exc:
        raise AIConflictError(STALE_INVENTORY_DETAIL) from exc

    for operation in operations:
        target_type = _operation_target_type(operation)
        action = str(operation.get("action") or "")
        if action not in {"consume", "dispose"}:
            raise ValueError("不支持的库存操作")

        if target_type == "food":
            food_id = str(operation.get("foodId") or operation.get("food_id") or "")
            food = locked.foods.get(food_id)
            if food is None or not is_food_stock_managed(food):
                raise AIConflictError(STALE_INVENTORY_DETAIL)
            require_expected_version(
                food,
                _required_row_version(operation, "expectedFoodRowVersion"),
                entity_type="food",
                entity_id=food.id,
            )
            explicit_item_id = operation.get("inventoryItemId")
            expected_item_version = _optional_row_version(operation, "expectedInventoryItemRowVersion")
            if explicit_item_id:
                explicit_item = locked.inventory_items.get(str(explicit_item_id))
                if (
                    explicit_item is None
                    or explicit_item.target_type != InventoryTargetType.FOOD.value
                    or explicit_item.food_id != food.id
                ):
                    raise AIConflictError(STALE_INVENTORY_DETAIL)
                if expected_item_version is not None:
                    require_expected_version(
                        explicit_item,
                        expected_item_version,
                        entity_type="inventory_item",
                        entity_id=explicit_item.id,
                    )
            elif expected_item_version is not None:
                raise AIConflictError(MISSING_INVENTORY_BOUNDARY_DETAIL)

            batch_options = operation["batchOptions"]
            batch_ids: set[str] = set()
            for option in batch_options:
                option_id = str(option["id"])
                batch_ids.add(option_id)
                item = locked.inventory_items.get(option_id)
                if (
                    item is None
                    or item.target_type != InventoryTargetType.FOOD.value
                    or item.food_id != food.id
                ):
                    raise AIConflictError(STALE_INVENTORY_DETAIL)
                require_expected_version(
                    item,
                    _required_row_version(option, "rowVersion"),
                    entity_type="inventory_item",
                    entity_id=item.id,
                )

            if action == "consume" and explicit_item_id and str(explicit_item_id) not in batch_ids:
                raise ValueError("消耗库存指定的批次不在原草稿候选范围内")
            if action == "dispose":
                if not explicit_item_id or expected_item_version is None or str(explicit_item_id) not in batch_ids:
                    raise AIConflictError(MISSING_INVENTORY_BOUNDARY_DETAIL)
            continue

        ingredient_id = str(operation["ingredientId"])
        ingredient = locked.ingredients.get(ingredient_id)
        if ingredient is None:
            raise AIConflictError(STALE_INVENTORY_DETAIL)
        require_expected_version(
            ingredient,
            _required_row_version(operation, "expectedIngredientRowVersion"),
            entity_type="ingredient",
            entity_id=ingredient.id,
        )
        actual_tracking_mode = (
            ingredient.quantity_tracking_mode.value
            if hasattr(ingredient.quantity_tracking_mode, "value")
            else str(ingredient.quantity_tracking_mode)
        )
        if str(operation["quantityTrackingMode"]) != actual_tracking_mode:
            raise AIConflictError("食材数量记录方式已变化，请重新生成库存草稿")

        state_id = operation.get("stateId")
        expected_state_version = _optional_row_version(operation, "expectedStateRowVersion")
        locked_state = locked.states_by_ingredient_id.get(ingredient.id)
        if state_id is not None:
            if locked_state is None or locked_state.id != str(state_id):
                raise AIConflictError(STALE_INVENTORY_DETAIL)
            assert expected_state_version is not None
            require_expected_version(
                locked_state,
                expected_state_version,
                entity_type="ingredient_inventory_state",
                entity_id=locked_state.id,
            )
        elif locked_state is not None:
            raise AIConflictError(STALE_INVENTORY_DETAIL)

        explicit_item_id = operation.get("inventoryItemId")
        expected_item_version = _optional_row_version(operation, "expectedInventoryItemRowVersion")
        if explicit_item_id:
            explicit_item = locked.inventory_items.get(str(explicit_item_id))
            if (
                explicit_item is None
                or explicit_item.target_type != InventoryTargetType.INGREDIENT.value
                or explicit_item.ingredient_id != ingredient.id
            ):
                raise AIConflictError(STALE_INVENTORY_DETAIL)
            if expected_item_version is not None:
                require_expected_version(
                    explicit_item,
                    expected_item_version,
                    entity_type="inventory_item",
                    entity_id=explicit_item.id,
                )
        elif expected_item_version is not None:
            raise AIConflictError(MISSING_INVENTORY_BOUNDARY_DETAIL)

        batch_options = operation["batchOptions"]
        batch_ids = set()
        for option in batch_options:
            option_id = str(option["id"])
            batch_ids.add(option_id)
            item = locked.inventory_items.get(option_id)
            if (
                item is None
                or item.target_type != InventoryTargetType.INGREDIENT.value
                or item.ingredient_id != ingredient.id
            ):
                raise AIConflictError(STALE_INVENTORY_DETAIL)
            require_expected_version(
                item,
                _required_row_version(option, "rowVersion"),
                entity_type="inventory_item",
                entity_id=item.id,
            )

        if action == "consume" and explicit_item_id and str(explicit_item_id) not in batch_ids:
            raise ValueError("消耗库存指定的批次不在原草稿候选范围内")
        if action == "dispose":
            if not explicit_item_id or expected_item_version is None or str(explicit_item_id) not in batch_ids:
                raise AIConflictError(MISSING_INVENTORY_BOUNDARY_DETAIL)

    return locked


def execute_inventory_operation_draft(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    results: list[dict[str, Any]] = []
    entity_ids: list[str] = []
    today = today_for_family(family_id)
    try:
        operations = payload.get("operations")
        locked = _lock_and_validate_inventory_boundaries(
            db,
            family_id=family_id,
            operations=operations,
        )
        for operation in operations:
            action = str(operation["action"])
            target_type = _operation_target_type(operation)
            if target_type == "food":
                food = locked.foods[str(operation.get("foodId") or operation.get("food_id"))]
                if action == "consume":
                    result = consume_food_inventory(
                        db,
                        family_id=family_id,
                        user_id=user_id,
                        food=food,
                        quantity=Decimal(str(operation["quantity"])) if operation.get("quantity") is not None else None,
                        unit=str(operation.get("unit") or food_canonical_unit(food) or "份"),
                        today=today,
                        inventory_item_id=operation.get("inventoryItemId"),
                        already_locked=True,
                        enforce_one_decimal=False,
                    )
                    entity_ids.extend(result["affected_item_ids"])
                elif action == "dispose":
                    dispose_qty = (
                        None
                        if operation.get("disposeAll") is True
                        else (Decimal(str(operation["quantity"])) if operation.get("quantity") is not None else None)
                    )
                    result = dispose_food_inventory_quantity(
                        db,
                        family_id=family_id,
                        user_id=user_id,
                        food=food,
                        quantity=dispose_qty,
                        unit=str(operation.get("unit") or food_canonical_unit(food) or "份"),
                        reason=str(operation["reason"]),
                        today=today,
                        inventory_item_id=operation.get("inventoryItemId"),
                        already_locked=True,
                        enforce_one_decimal=False,
                    )
                    entity_ids.extend(result.get("affected_item_ids") or ([result["inventory_item_id"]] if result.get("inventory_item_id") else []))
                else:
                    raise ValueError("不支持的库存操作")
                results.append(result)
                continue

            ingredient = locked.ingredients[str(operation["ingredientId"])]
            if action == "consume":
                result = consume_ingredient_inventory(
                    db,
                    family_id=family_id,
                    user_id=user_id,
                    ingredient=ingredient,
                    quantity=Decimal(str(operation["quantity"])) if operation.get("quantity") is not None else None,
                    unit=str(operation.get("unit") or ingredient.default_unit),
                    today=today,
                    inventory_item_id=operation.get("inventoryItemId"),
                )
                entity_ids.extend(result["affected_item_ids"])
            elif action == "dispose":
                item = locked.inventory_items[str(operation["inventoryItemId"])]
                item.ingredient = ingredient
                result = dispose_inventory_quantity(
                    db,
                    family_id=family_id,
                    user_id=user_id,
                    item=item,
                    quantity=Decimal(str(operation["quantity"])) if operation.get("quantity") is not None else None,
                    unit=str(operation.get("unit") or item.unit),
                    reason=str(operation["reason"]),
                    already_locked=True,
                )
                entity_ids.append(item.id)
            else:
                raise ValueError("不支持的库存操作")
            results.append(result)
        db.flush()
    except PresenceStateRequiredError as exc:
        raise ValueError(str(exc)) from exc
    except InventoryConflictError as exc:
        if exc.code == IDEMPOTENCY_KEY_REUSED_CODE:
            raise AIConflictError(
                exc.message,
                code=exc.code,
                recovery_hint=IDEMPOTENCY_KEY_REUSED_RECOVERY_HINT,
            ) from exc
        if exc.code == "operation_reverted":
            raise AIConflictError(
                exc.message,
                code=exc.code,
                recovery_hint=IDEMPOTENCY_KEY_REUSED_RECOVERY_HINT,
            ) from exc
        raise AIConflictError(STALE_INVENTORY_DETAIL) from exc
    except StaleDataError as exc:
        raise AIConflictError(STALE_INVENTORY_DETAIL) from exc
    return {"operations": results}, list(dict.fromkeys(entity_ids))


def execute_inventory_operation_draft_with_ledger(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: dict[str, Any],
    client_request_id: str,
    committed_at: datetime | None,
    revertible_until: datetime | None,
) -> tuple[dict[str, Any], list[str], InventoryOperation | None]:
    operations = payload.get("operations")
    actions = {
        str(item.get("action") or "")
        for item in operations or []
        if isinstance(item, dict)
    }
    # Mixed consume/dispose batches are recorded under InventoryOperationType.ADJUSTMENT
    # in one atomic snapshot ledger; only non-consume/dispose payloads fall back.
    if not actions or not actions <= {"consume", "dispose"}:
        business_entity, entity_ids = execute_inventory_operation_draft(
            db,
            family_id=family_id,
            user_id=user_id,
            payload=payload,
        )
        return business_entity, entity_ids, None

    today = today_for_family(family_id)
    quantity_operations: list[dict[str, Any]] = []
    for item in operations:
        target_type = _operation_target_type(item)
        if target_type == "food":
            is_dispose_all = str(item["action"]) == "dispose" and item.get("disposeAll") is True
            quantity_operations.append(
                {
                    "operation_type": str(item["action"]),
                    "target_type": "food",
                    "food_id": str(item.get("foodId") or item.get("food_id")),
                    "inventory_item_id": item.get("inventoryItemId"),
                    "quantity": (
                        None
                        if is_dispose_all
                        else (Decimal(str(item["quantity"])) if item.get("quantity") is not None else None)
                    ),
                    "unit": str(item.get("unit") or ""),
                    "reason": str(item.get("reason") or ""),
                    "today": today,
                    "enforce_one_decimal": False,
                }
            )
        else:
            quantity_operations.append(
                {
                    "operation_type": str(item["action"]),
                    "target_type": "ingredient",
                    "ingredient_id": str(item["ingredientId"]),
                    "inventory_item_id": item.get("inventoryItemId"),
                    "quantity": Decimal(str(item["quantity"])) if item.get("quantity") is not None else None,
                    "unit": str(item.get("unit") or ""),
                    "reason": str(item.get("reason") or ""),
                    "today": today,
                }
            )
    try:
        ledger = apply_inventory_quantity_operations(
            db,
            family_id=family_id,
            actor_user_id=user_id,
            operations=quantity_operations,
            client_request_id=client_request_id,
            now=committed_at or utcnow(),
            revertible_until=revertible_until,
            lock_and_validate=lambda: _lock_and_validate_inventory_boundaries(
                db,
                family_id=family_id,
                operations=operations,
            ),
            reject_reverted_replay=True,
            request_hash_override=canonical_request_hash({"ai_inventory_draft_operations": operations}),
        )
        result_payload = ledger.summary_json.get("result_payload") or {"operations": []}
        results = [item for item in result_payload.get("operations") or [] if isinstance(item, dict)]
        entity_ids = list(
            dict.fromkeys(
                str(entity_id)
                for result in results
                for entity_id in [
                    result.get("inventory_item_id"),
                    *(result.get("affected_item_ids") or []),
                ]
                if entity_id
            )
        )
        return {"operations": results}, entity_ids, ledger
    except PresenceStateRequiredError as exc:
        raise ValueError(str(exc)) from exc
    except InventoryConflictError as exc:
        if exc.code == IDEMPOTENCY_KEY_REUSED_CODE:
            raise AIConflictError(
                exc.message,
                code=exc.code,
                recovery_hint=IDEMPOTENCY_KEY_REUSED_RECOVERY_HINT,
            ) from exc
        if exc.code == "operation_reverted":
            raise AIConflictError(
                exc.message,
                code=exc.code,
                recovery_hint=IDEMPOTENCY_KEY_REUSED_RECOVERY_HINT,
            ) from exc
        raise AIConflictError(STALE_INVENTORY_DETAIL) from exc
    except StaleDataError as exc:
        raise AIConflictError(STALE_INVENTORY_DETAIL) from exc


def refresh_inventory_result_card(
    db: Session,
    *,
    family_id: str,
    message_id: str | None,
    result: dict[str, Any] | None,
    user_id: str,
) -> None:
    if not message_id or not result:
        return
    message = db.scalar(
        select(AIMessage).where(AIMessage.id == message_id, AIMessage.family_id == family_id)
    )
    if message is None:
        return
    operations = [item for item in result.get("operations") or [] if isinstance(item, dict)]
    inventory_ids = list(
        dict.fromkeys(
            str(item_id)
            for operation in operations
            for item_id in [
                operation.get("inventory_item_id"),
                *(operation.get("affected_item_ids") or []),
            ]
            if item_id
        )
    )
    state_ids = list(
        dict.fromkeys(
            str(state_id)
            for operation in operations
            if (state_id := operation.get("state_id"))
        )
    )
    rows = list(
        db.scalars(
            select(InventoryItem)
            .where(InventoryItem.family_id == family_id, InventoryItem.id.in_(inventory_ids))
            .options(selectinload(InventoryItem.ingredient), selectinload(InventoryItem.food))
        )
    )
    media_map: dict = {}
    ing_ids = [item.ingredient_id for item in rows if item.ingredient_id]
    food_ids = [item.food_id for item in rows if item.food_id]
    if ing_ids:
        media_map.update(entity_media_map(db, family_id=family_id, entity_types={"ingredient"}, entity_ids=ing_ids))
    if food_ids:
        media_map.update(entity_media_map(db, family_id=family_id, entity_types={"food"}, entity_ids=food_ids))
    today = today_for_family(family_id)
    records = {item.id: inventory_record(item, media_map, today=today) for item in rows}
    affected_food_ids = list(
        dict.fromkeys(
            [
                *[str(item.food_id) for item in rows if item.food_id],
                *[str(operation.get("food_id")) for operation in operations if operation.get("food_id")],
            ]
        )
    )
    affected_foods_by_id: dict[str, Food] = {}
    affected_food_summaries: dict[str, Any] = {}
    if affected_food_ids:
        affected_foods = list(
            db.scalars(
                select(Food).where(
                    Food.family_id == family_id,
                    Food.id.in_(affected_food_ids),
                )
            )
        )
        affected_foods_by_id = {food.id: food for food in affected_foods}
        affected_food_summaries = load_food_stock_summaries(
            db,
            family_id=family_id,
            foods=affected_foods,
            today=today,
        )

    def _food_summary_update(food_id: str, *, query_focus: str) -> dict[str, Any] | None:
        food = affected_foods_by_id.get(food_id)
        summary = affected_food_summaries.get(food_id)
        if food is None or summary is None:
            return None
        threshold = food.default_low_stock_threshold
        if query_focus == "low_stock":
            usable_qty = summary.usable_quantity or Decimal("0")
            earliest_usable = summary.earliest_usable_expiry_date
            days_until_expiry = (earliest_usable - today).days if earliest_usable else None
            is_low_stock = threshold is not None and threshold > 0 and usable_qty <= threshold
            return {
                "quantity": decimal_text(usable_qty),
                "unit": summary.unit or food_canonical_unit(food) or "份",
                "displayStatus": "low_stock" if is_low_stock else "available",
                "expiryDate": earliest_usable.isoformat() if earliest_usable else None,
                "daysUntilExpiry": days_until_expiry,
                "storageLocation": summary.primary_storage_location,
                "rowVersion": int(food.row_version),
                "suggestedAction": "restock" if is_low_stock else None,
            }
        total_qty = summary.total_quantity or Decimal("0")
        usable_qty = summary.usable_quantity or Decimal("0")
        earliest_expiry = summary.earliest_expiry_date
        days_until_expiry = (earliest_expiry - today).days if earliest_expiry else None
        is_low_stock = threshold is not None and threshold > 0 and usable_qty <= threshold
        display_status = (
            "expired"
            if days_until_expiry is not None and days_until_expiry < 0 and summary.all_active_expired
            else "expiring"
            if days_until_expiry is not None and days_until_expiry <= 7 and usable_qty > 0
            else "low_stock"
            if is_low_stock
            else "available"
        )
        return {
            "quantity": decimal_text(total_qty),
            "unit": summary.unit or food_canonical_unit(food) or "份",
            "displayStatus": display_status,
            "expiryDate": earliest_expiry.isoformat() if earliest_expiry else None,
            "daysUntilExpiry": days_until_expiry,
            "storageLocation": summary.primary_storage_location,
            "rowVersion": int(food.row_version),
        }
    state_rows = list(
        db.scalars(
            select(IngredientInventoryState)
            .where(
                IngredientInventoryState.family_id == family_id,
                IngredientInventoryState.id.in_(state_ids),
            )
            .options(selectinload(IngredientInventoryState.ingredient))
        )
    )
    state_media_map = entity_media_map(
        db,
        family_id=family_id,
        entity_types={"ingredient"},
        entity_ids=[state.ingredient_id for state in state_rows],
    )
    for state in state_rows:
        ingredient = state.ingredient
        if ingredient is None or tracks_quantity(ingredient):
            continue
        record = inventory_state_record(state, ingredient, state_media_map, today=today)
        records[str(record["id"])] = record
    operation_by_item: dict[str, dict[str, Any]] = {}
    operation_by_food: dict[str, dict[str, Any]] = {}
    for operation in operations:
        handled_at = utcnow().isoformat()
        food_op_id = str(operation.get("food_id") or "")
        if food_op_id:
            operation_by_food[food_op_id] = {
                "action": operation.get("operation"),
                "quantity": operation.get("quantity"),
                "unit": operation.get("unit"),
                "reason": operation.get("reason"),
                "handledAt": handled_at,
                "handledBy": user_id,
            }
        affected_details = [
            entry
            for entry in (operation.get("affected_items") or [])
            if isinstance(entry, dict) and entry.get("inventory_item_id")
        ]
        if affected_details:
            for entry in affected_details:
                item_id = str(entry["inventory_item_id"])
                per_batch_qty = (
                    entry.get("quantity")
                    if entry.get("quantity") is not None
                    else (operation.get("quantity") if len(affected_details) == 1 else None)
                )
                operation_by_item[item_id] = {
                    "action": operation.get("operation"),
                    "quantity": per_batch_qty,
                    "unit": entry.get("unit") or operation.get("unit"),
                    "reason": operation.get("reason"),
                    "handledAt": handled_at,
                    "handledBy": user_id,
                }
        else:
            fallback_ids = [
                str(item_id)
                for item_id in [operation.get("inventory_item_id"), *(operation.get("affected_item_ids") or [])]
                if item_id
            ]
            unique_ids = list(dict.fromkeys(fallback_ids))
            for item_id in unique_ids:
                operation_by_item[item_id] = {
                    "action": operation.get("operation"),
                    "quantity": operation.get("quantity") if len(unique_ids) == 1 else None,
                    "unit": operation.get("unit"),
                    "reason": operation.get("reason"),
                    "handledAt": handled_at,
                    "handledBy": user_id,
                }
        state_id = operation.get("state_id")
        if state_id:
            operation_by_item[f"ingredient-state:{state_id}"] = {
                "action": operation.get("operation"),
                "quantity": operation.get("quantity"),
                "unit": operation.get("unit"),
                "reason": operation.get("reason"),
                "handledAt": handled_at,
                "handledBy": user_id,
            }

    replacements: list[dict[str, Any]] = []
    for part in message.parts or []:
        card = part.get("card")
        if not isinstance(card, dict) or card.get("type") != "inventory_summary":
            continue
        card_data = dict(card.get("data") or {})
        query_focus = str(card_data.get("queryFocus") or "")
        current_items = [item for item in card_data.get("items") or [] if isinstance(item, dict)]
        represented_batch_ids: set[str] = set()
        represented_food_summary_ids: set[str] = set()
        refreshed_items = []
        for item in current_items:
            item_id = str(item.get("id") or "")
            inv_item_id = str(item.get("inventoryItemId") or "")
            item_food_id = str(item.get("foodId") or "")
            is_food_summary_row = (
                bool(item_food_id)
                and item.get("sourceType") == "food"
                and (item_id == f"food:{item_food_id}" or not inv_item_id)
            )
            food_update = (
                _food_summary_update(item_food_id, query_focus=query_focus)
                if is_food_summary_row
                else None
            )
            if is_food_summary_row and food_update is not None:
                represented_food_summary_ids.add(item_food_id)
                if inv_item_id:
                    represented_batch_ids.add(inv_item_id)
                merged_food_item = {
                    **item,
                    **food_update,
                    "lastOperation": operation_by_food.get(item_food_id),
                }
                if merged_food_item.get("suggestedAction") is None:
                    merged_food_item.pop("suggestedAction", None)
                refreshed_items.append(merged_food_item)
                continue
            matched_record_key = (
                item_id
                if item_id in records
                else inv_item_id
                if inv_item_id and inv_item_id in records
                else None
            )
            if matched_record_key is None:
                if item_id:
                    represented_batch_ids.add(item_id)
                if inv_item_id:
                    represented_batch_ids.add(inv_item_id)
                refreshed_items.append(item)
                continue
            represented_batch_ids.add(matched_record_key)
            if item_id:
                represented_batch_ids.add(item_id)
            if inv_item_id:
                represented_batch_ids.add(inv_item_id)
            refreshed = {**records[matched_record_key]}
            if item_id and item_id != matched_record_key:
                refreshed["id"] = item_id
            refreshed["lastOperation"] = operation_by_item.get(matched_record_key)
            refreshed_items.append(refreshed)
        for item_id, record in records.items():
            record_food_id = str(record.get("foodId") or "")
            if record_food_id and record_food_id in represented_food_summary_ids:
                continue
            if item_id not in represented_batch_ids and len(refreshed_items) < 6:
                refreshed_items.append({**record, "lastOperation": operation_by_item.get(item_id)})
        card_data["items"] = refreshed_items
        replacements.append({**part, "card": {**card, "data": card_data}})

    timeline = AITimelineService(db)
    for replacement in replacements:
        part_id = str(replacement.get("id") or "")
        if not part_id:
            continue
        timeline.replace_part(
            family_id=message.family_id,
            conversation_id=message.conversation_id,
            message_id=message.id,
            run_id=message.run_id,
            part_id=part_id,
            part=replacement,
            created_by=user_id,
            # Inventory refresh is an explicit user action and can happen
            # after the assistant run has reached its terminal event.
            allow_after_terminal=True,
        )

    def merge_operations(metadata: dict[str, Any]) -> dict[str, Any]:
        next_metadata = dict(metadata)
        next_metadata["lastInventoryOperations"] = jsonable_encoder(operations)
        return next_metadata

    timeline.update_message_metadata(
        family_id=message.family_id,
        conversation_id=message.conversation_id,
        message_id=message.id,
        run_id=message.run_id,
        updater=merge_operations,
        created_by=user_id,
        allow_after_terminal=True,
    )


def refresh_inventory_intake_result_card(
    db: Session,
    *,
    family_id: str,
    message_id: str | None,
    result: dict[str, Any] | None,
    user_id: str,
) -> None:
    if not message_id or not isinstance(result, dict):
        return
    items = [entry for entry in (result.get("items") or []) if isinstance(entry, dict)]
    if not items:
        return
    operations: list[dict[str, Any]] = []
    for entry in items:
        food_id = entry.get("food_id")
        inv_id = entry.get("inventory_item_id")
        state_id = entry.get("state_id")
        if not (food_id or inv_id or state_id):
            continue
        operations.append(
            {
                "operation": "restock",
                "food_id": food_id,
                "inventory_item_id": inv_id,
                "state_id": state_id,
                "quantity": entry.get("entered_quantity") or entry.get("actual_quantity"),
                "unit": entry.get("entered_unit") or entry.get("unit"),
            }
        )
    if not operations:
        return
    refresh_inventory_result_card(
        db,
        family_id=family_id,
        message_id=message_id,
        result={"operations": operations},
        user_id=user_id,
    )
