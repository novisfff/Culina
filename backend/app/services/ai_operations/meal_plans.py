from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import MealType
from app.models.domain import FoodPlanItem, RecipeCookLog
from app.services.ai_auto_execution.catalog import AUTO_EXECUTION_CATALOG
from app.services.ai_auto_execution.policy_types import ConcurrencyStrategy, DraftExecutionReceipt
from app.services.ai_contracts.errors import AIConflictError
from app.services.ai_operations.registry_types import DraftExecuteContext
from app.services.food_plan_locking import (
    FoodPlanConflict,
    FoodPlanWriteIntent,
    LockedFoodPlanTargets,
    discover_food_plan_write_intents,
    lock_food_plan_write_intents,
)
from app.services.food_plan_writes import (
    FoodPlanCreateSpec,
    FoodPlanUpdateSpec,
    create_plan_items,
    delete_plan_item,
    update_plan_item,
)
from app.services.serializers import serialize_food_plan_item


_SIMPLE_PLAN_FIELDS = {"draftType", "schemaVersion", "items", "source"}
_PLAN_OPS_FIELDS = {"draftType", "schemaVersion", "operations", "source"}
_SIMPLE_PLAN_ITEM_FIELDS = {
    "date",
    "mealType",
    "title",
    "foodId",
    "recipeId",
    "reason",
    "usedInventory",
    "missingIngredients",
    "missingIngredientItems",
    "source",
}
_PLAN_CREATE_OP_FIELDS = {"operationId", "action", "payload"}
_PLAN_MUTATION_OP_FIELDS = {
    "operationId",
    "action",
    "targetId",
    "expectedRowVersion",
    "before",
    "payload",
}
_ALLOWED_STATUSES = {"planned", "skipped"}


def _meal_type_str(value: Any) -> str:
    return value.value if hasattr(value, "value") else str(value or "")


def _simple_plan_revert_eligible(
    payload: dict[str, Any],
    business_entity: dict[str, Any],
    *,
    in_changeset: bool = False,
) -> bool:
    items = payload.get("items")
    created = business_entity.get("items")
    max_items = 50 if in_changeset else AUTO_EXECUTION_CATALOG["meal_plan.simple_create"].limits["items"]
    if (
        set(payload) != _SIMPLE_PLAN_FIELDS
        or payload.get("schemaVersion") != "meal_plan.v1"
        or payload.get("draftType") != "meal_plan"
        or not isinstance(payload.get("source"), dict)
        or not isinstance(items, list)
        or not items
        or len(items) > max_items
        or not isinstance(created, list)
        or len(created) != len(items)
    ):
        return False
    keys: set[tuple[date, str, str]] = set()
    for item, persisted in zip(items, created, strict=True):
        if (
            not isinstance(item, dict)
            or set(item) != _SIMPLE_PLAN_ITEM_FIELDS
            or item.get("mealType") not in {member.value for member in MealType}
            or (
                not isinstance(item.get("missingIngredients"), list)
                if in_changeset
                else item.get("missingIngredients") != []
            )
            or (
                not isinstance(item.get("missingIngredientItems"), list)
                if in_changeset
                else item.get("missingIngredientItems") != []
            )
            or not isinstance(item.get("usedInventory"), list)
            or not isinstance(item.get("source"), dict)
            or not isinstance(persisted, dict)
        ):
            return False
        try:
            plan_date = date.fromisoformat(str(item.get("date")))
        except ValueError:
            return False
        food_id = str(item.get("foodId") or "")
        key = (plan_date, str(item["mealType"]), food_id)
        if not food_id or key in keys:
            return False
        keys.add(key)
        recipe_id = str(item.get("recipeId") or "") or None
        if (
            item.get("title") != persisted.get("food_name")
            or food_id != persisted.get("food_id")
            or recipe_id != persisted.get("recipe_id")
        ):
            return False
    return True


def _meal_plan_operation_safe_mode(
    payload: dict[str, Any],
    *,
    in_changeset: bool = False,
) -> str | None:
    if (
        payload.get("draftType") != "meal_plan"
        or payload.get("schemaVersion") != "meal_plan_operation.v1"
        or set(payload) != _PLAN_OPS_FIELDS
        or not isinstance(payload.get("source"), dict)
    ):
        return None
    operations = payload.get("operations")
    max_items = 50 if in_changeset else AUTO_EXECUTION_CATALOG["meal_plan.simple_create"].limits["items"]
    if (
        not isinstance(operations, list)
        or not operations
        or len(operations) > max_items
        or not all(isinstance(op, dict) for op in operations)
    ):
        return None
    actions = {str(op.get("action") or "") for op in operations}
    if len(actions) != 1:
        return None
    action = next(iter(actions))
    valid_meal_types = {member.value for member in MealType}

    if action == "create":
        seen_slots: set[tuple[date, str, str]] = set()
        for op in operations:
            item = op.get("payload")
            if (
                set(op) != _PLAN_CREATE_OP_FIELDS
                or not isinstance(item, dict)
                or set(item) != _SIMPLE_PLAN_ITEM_FIELDS
                or item.get("mealType") not in valid_meal_types
                or (
                    not isinstance(item.get("missingIngredients"), list)
                    if in_changeset
                    else item.get("missingIngredients") != []
                )
                or (
                    not isinstance(item.get("missingIngredientItems"), list)
                    if in_changeset
                    else item.get("missingIngredientItems") != []
                )
                or not isinstance(item.get("usedInventory"), list)
                or not isinstance(item.get("source"), dict)
            ):
                return None
            try:
                plan_date = date.fromisoformat(str(item.get("date")))
            except ValueError:
                return None
            food_id = str(item.get("foodId") or "")
            slot = (plan_date, str(item["mealType"]), food_id)
            if not food_id or slot in seen_slots:
                return None
            seen_slots.add(slot)
        return "add"

    target_ids = [str(op.get("targetId") or "") for op in operations]
    if any(not tid for tid in target_ids) or len(set(target_ids)) != len(target_ids):
        return None

    if action == "update":
        seen_slots = set()
        for op in operations:
            item = op.get("payload")
            if (
                set(op) != _PLAN_MUTATION_OP_FIELDS
                or not isinstance(op.get("before"), dict)
                or not isinstance(item, dict)
                or set(item) != _SIMPLE_PLAN_ITEM_FIELDS
                or item.get("mealType") not in valid_meal_types
                or (
                    not isinstance(item.get("missingIngredients"), list)
                    if in_changeset
                    else item.get("missingIngredients") != []
                )
                or (
                    not isinstance(item.get("missingIngredientItems"), list)
                    if in_changeset
                    else item.get("missingIngredientItems") != []
                )
                or not isinstance(item.get("usedInventory"), list)
                or not isinstance(item.get("source"), dict)
            ):
                return None
            try:
                plan_date = date.fromisoformat(str(item.get("date")))
            except ValueError:
                return None
            food_id = str(item.get("foodId") or "")
            slot = (plan_date, str(item["mealType"]), food_id)
            if not food_id or slot in seen_slots:
                return None
            seen_slots.add(slot)
        return "update"

    if action == "set_status":
        statuses: set[str] = set()
        for op in operations:
            item = op.get("payload")
            if (
                set(op) != _PLAN_MUTATION_OP_FIELDS
                or not isinstance(op.get("before"), dict)
                or not isinstance(item, dict)
                or set(item) != {"status", "reason"}
                or item.get("status") not in _ALLOWED_STATUSES
                or item.get("reason") != ""
            ):
                return None
            statuses.add(str(item["status"]))
        return "set_status" if len(statuses) == 1 else None

    if action == "delete":
        for op in operations:
            item = op.get("payload")
            if (
                set(op) != _PLAN_MUTATION_OP_FIELDS
                or not isinstance(op.get("before"), dict)
                or not isinstance(item, dict)
                or set(item) != {"reason"}
                or not isinstance(item.get("reason"), str)
            ):
                return None
        return "delete"

    return None


def _plan_update_snapshot(item: FoodPlanItem) -> dict[str, Any]:
    return {
        "food_id": item.food_id,
        "plan_date": item.plan_date.isoformat(),
        "meal_type": _meal_type_str(item.meal_type),
        "note": item.note,
        "status": item.status,
    }


def _plan_delete_snapshot(item: FoodPlanItem) -> dict[str, Any]:
    return {
        "user_id": item.user_id,
        "food_id": item.food_id,
        "plan_date": item.plan_date.isoformat(),
        "meal_type": _meal_type_str(item.meal_type),
        "note": item.note,
        "status": item.status,
        "created_by": item.created_by,
        "created_at": item.created_at.isoformat() if item.created_at is not None else None,
    }


def execute_meal_plan_draft(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: dict[str, Any],
    concurrency_strategy: ConcurrencyStrategy = "entity_version",
    revert_capture: dict[str, Any] | None = None,
    in_changeset: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    if isinstance(payload.get("operations"), list):
        return _apply_meal_plan_operations(
            db,
            family_id=family_id,
            user_id=user_id,
            payload=payload,
            concurrency_strategy=concurrency_strategy,
            revert_capture=revert_capture,
            in_changeset=in_changeset,
        )
    return _create_meal_plan_items_from_payload(
        db,
        family_id=family_id,
        user_id=user_id,
        payload=payload,
        revert_capture=revert_capture,
    )


def _map_food_plan_conflict(exc: FoodPlanConflict) -> Exception:
    if exc.code in {
        "food_plan_item_not_found",
        "food_plan_targets_changed",
        "food_plan_item_stale",
        "food_plan_item_already_completed",
        "food_plan_item_linked_to_meal_log",
        "food_plan_duplicate_planned",
        "food_plan_food_mismatch",
        "food_archived",
    }:
        return AIConflictError(exc.message)
    return ValueError(exc.message)


def _apply_meal_plan_operations(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: dict[str, Any],
    concurrency_strategy: ConcurrencyStrategy = "entity_version",
    revert_capture: dict[str, Any] | None = None,
    in_changeset: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    operations = list(payload.get("operations") or [])
    eligible_mode = _meal_plan_operation_safe_mode(payload, in_changeset=in_changeset)
    relaxed_set_status = (
        concurrency_strategy == "idempotent_set"
        and bool(operations)
        and all(
            isinstance(op, dict) and str(op.get("action") or "") == "set_status"
            for op in operations
        )
    )
    try:
        if relaxed_set_status:
            base_intents = [
                FoodPlanWriteIntent(
                    action="set_status",
                    item_id=str(op.get("targetId") or op.get("target_id") or "").strip() or None,
                    target_food_id=None,
                    expected_row_version=None,
                )
                for op in operations
            ]
            intents = discover_food_plan_write_intents(
                db,
                family_id=family_id,
                user_id=user_id,
                intents=base_intents,
            )
        else:
            intents = discover_food_plan_write_intents(
                db,
                family_id=family_id,
                user_id=user_id,
                operations=operations,
            )
        locked = lock_food_plan_write_intents(
            db,
            family_id=family_id,
            user_id=user_id,
            intents=intents,
        )
    except FoodPlanConflict as exc:
        raise _map_food_plan_conflict(exc) from exc

    cook_referenced_plan_ids: set[str] = set()
    if eligible_mode == "delete" and locked.items_by_id:
        cook_referenced_plan_ids = {
            str(ref_id)
            for ref_id in db.scalars(
                select(RecipeCookLog.food_plan_item_id).where(
                    RecipeCookLog.family_id == family_id,
                    RecipeCookLog.food_plan_item_id.in_(sorted(locked.items_by_id)),
                )
            )
            if ref_id
        }

    results: list[dict[str, Any]] = []
    entity_ids: list[str] = []
    captured_items: list[dict[str, Any]] = []
    for operation in operations:
        action = str(operation.get("action") or "")
        item_id = str(operation.get("targetId") or "")
        before_update_snap: dict[str, Any] | None = None
        before_status: str | None = None
        before_delete_snap: dict[str, Any] | None = None
        if eligible_mode == "update":
            existing_row = locked.items_by_id.get(item_id)
            if (
                existing_row is not None
                and existing_row.meal_log_id is None
                and existing_row.status == "planned"
            ):
                before_update_snap = _plan_update_snapshot(existing_row)
        elif eligible_mode == "set_status":
            existing_row = locked.items_by_id.get(item_id)
            if (
                existing_row is not None
                and existing_row.meal_log_id is None
                and existing_row.status in _ALLOWED_STATUSES
            ):
                before_status = existing_row.status
        elif eligible_mode == "delete":
            existing_row = locked.items_by_id.get(item_id)
            if (
                existing_row is not None
                and existing_row.meal_log_id is None
                and existing_row.status in _ALLOWED_STATUSES
                and existing_row.id not in cook_referenced_plan_ids
            ):
                before_delete_snap = _plan_delete_snapshot(existing_row)

        try:
            result, ids, persisted_item = _apply_locked_food_plan_operation_with_row(
                db,
                operation=operation,
                locked=locked,
                family_id=family_id,
                user_id=user_id,
            )
        except FoodPlanConflict as exc:
            raise _map_food_plan_conflict(exc) from exc

        if eligible_mode == "add":
            if (
                persisted_item is not None
                and isinstance(operation.get("payload"), dict)
                and operation["payload"].get("title")
                == (persisted_item.food.name if persisted_item.food else None)
                and str(operation["payload"].get("foodId") or "") == persisted_item.food_id
                and (str(operation["payload"].get("recipeId") or "") or None)
                == (persisted_item.food.recipe_id if persisted_item.food else None)
            ):
                captured_items.append(
                    {
                        "food_plan_item_id": persisted_item.id,
                        "after_row_version": int(persisted_item.row_version),
                    }
                )
            else:
                eligible_mode = None
                captured_items.clear()
        elif eligible_mode == "update":
            if persisted_item is not None and before_update_snap is not None:
                after_update_snap = _plan_update_snapshot(persisted_item)
                if after_update_snap != before_update_snap and persisted_item.meal_log_id is None:
                    captured_items.append(
                        {
                            "food_plan_item_id": persisted_item.id,
                            "before": before_update_snap,
                            "after": after_update_snap,
                            "after_row_version": int(persisted_item.row_version),
                        }
                    )
                else:
                    eligible_mode = None
                    captured_items.clear()
            else:
                eligible_mode = None
                captured_items.clear()
        elif eligible_mode == "set_status":
            if persisted_item is not None and before_status is not None:
                if persisted_item.status == before_status:
                    if relaxed_set_status:
                        raise AIConflictError("菜单计划已被其他修改更新，请刷新后重试")
                    eligible_mode = None
                    captured_items.clear()
                else:
                    captured_items.append(
                        {
                            "food_plan_item_id": persisted_item.id,
                            "before": {"status": before_status},
                            "after": {"status": persisted_item.status},
                            "after_row_version": int(persisted_item.row_version),
                        }
                    )
            else:
                if relaxed_set_status:
                    raise AIConflictError("菜单计划已被其他修改更新，请刷新后重试")
                eligible_mode = None
                captured_items.clear()
        elif eligible_mode == "delete":
            if before_delete_snap is not None:
                captured_items.append(
                    {
                        "food_plan_item_id": item_id,
                        "before": before_delete_snap,
                        "after": None,
                        "after_row_version": 0,
                    }
                )
            else:
                eligible_mode = None
                captured_items.clear()

        results.append(result)
        entity_ids.extend(ids)

    if (
        revert_capture is not None
        and eligible_mode
        and len(captured_items) == len(operations)
        and len({record["food_plan_item_id"] for record in captured_items}) == len(captured_items)
    ):
        revert_capture.update(
            {
                "schema_version": 2,
                "mode": eligible_mode,
                "items": sorted(captured_items, key=lambda record: record["food_plan_item_id"]),
            }
        )
    return {"operations": results}, list(dict.fromkeys(entity_ids))


def apply_locked_food_plan_operation(
    db: Session,
    *,
    operation: dict[str, Any],
    locked: LockedFoodPlanTargets,
    family_id: str,
    user_id: str,
) -> tuple[dict[str, Any], list[str]]:
    result, ids, _ = _apply_locked_food_plan_operation_with_row(
        db,
        operation=operation,
        locked=locked,
        family_id=family_id,
        user_id=user_id,
    )
    return result, ids


def _apply_locked_food_plan_operation_with_row(
    db: Session,
    *,
    operation: dict[str, Any],
    locked: LockedFoodPlanTargets,
    family_id: str,
    user_id: str,
) -> tuple[dict[str, Any], list[str], FoodPlanItem | None]:
    action = str(operation.get("action") or "")
    if action == "create":
        item_payload = operation.get("payload") or {}
        food_id = item_payload.get("foodId")
        if not food_id:
            raise ValueError("餐食计划草稿必须引用食物库里的食物")
        created = create_plan_items(
            db,
            family_id=family_id,
            user_id=user_id,
            specs=[
                FoodPlanCreateSpec(
                    food_id=str(food_id),
                    plan_date=date.fromisoformat(str(item_payload["date"])),
                    meal_type=MealType(str(item_payload["mealType"])),
                    note=str(item_payload.get("reason") or ""),
                )
            ],
            locked=locked,
            emit_highlight=False,
            activity_summary=lambda row: f"AI 加入菜单计划 {row.food.name if row.food else '食物'}",
        )
        created_row = created[0] if created else None
        created_item = serialize_food_plan_item(created_row) if created_row is not None else None
        ids = [created_row.id] if created_row is not None else []
        return (
            {"operationId": operation.get("operationId"), "action": "create", "item": created_item},
            ids,
            created_row,
        )

    item_id = str(operation.get("targetId") or "")
    if action == "delete":
        snapshot = delete_plan_item(
            db,
            family_id=family_id,
            user_id=user_id,
            item_id=item_id,
            locked=locked,
            emit_highlight=False,
            activity_summary=lambda row: f"AI 删除菜单计划 {row.food.name if row.food is not None else '计划项'}",
        )
        return {"operationId": operation.get("operationId"), "action": "delete", "item": snapshot}, [item_id], None

    if action == "set_status":
        next_status = str((operation.get("payload") or {}).get("status") or "")
        item = update_plan_item(
            db,
            family_id=family_id,
            user_id=user_id,
            item_id=item_id,
            spec=FoodPlanUpdateSpec(status=next_status),
            locked=locked,
            emit_material_highlight=False,
            activity_summary=lambda row: (
                f"AI 将菜单计划 {row.food.name if row.food is not None else '计划项'} 标记为 {next_status}"
            ),
        )
        return (
            {
                "operationId": operation.get("operationId"),
                "action": "set_status",
                "item": serialize_food_plan_item(item),
            },
            [item.id],
            item,
        )

    item_payload = operation.get("payload") or {}
    item = update_plan_item(
        db,
        family_id=family_id,
        user_id=user_id,
        item_id=item_id,
        spec=FoodPlanUpdateSpec(
            food_id=str(item_payload["foodId"]),
            plan_date=date.fromisoformat(str(item_payload["date"])),
            meal_type=MealType(str(item_payload["mealType"])),
            note=str(item_payload.get("reason") or ""),
        ),
        locked=locked,
        emit_material_highlight=False,
        activity_summary=lambda row: f"AI 更新菜单计划 {row.food.name if row.food is not None else '食物'}",
    )
    return (
        {
            "operationId": operation.get("operationId"),
            "action": "update",
            "item": serialize_food_plan_item(item),
        },
        [item.id],
        item,
    )


def _create_meal_plan_items_from_payload(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: dict[str, Any],
    locked: LockedFoodPlanTargets | None = None,
    revert_capture: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    items_payload = list(payload.get("items") or [])
    specs: list[FoodPlanCreateSpec] = []
    for item_payload in items_payload:
        food_id = item_payload.get("foodId")
        if not food_id:
            raise ValueError("餐食计划草稿必须引用食物库里的食物")
        specs.append(
            FoodPlanCreateSpec(
                food_id=str(food_id),
                plan_date=date.fromisoformat(str(item_payload["date"])),
                meal_type=MealType(str(item_payload["mealType"])),
                note=str(item_payload.get("reason") or ""),
            )
        )
    try:
        created = create_plan_items(
            db,
            family_id=family_id,
            user_id=user_id,
            specs=specs,
            locked=locked,
            emit_highlight=False,
            activity_summary=lambda row: f"AI 加入菜单计划 {row.food.name if row.food else '食物'}",
        )
    except FoodPlanConflict as exc:
        raise _map_food_plan_conflict(exc) from exc
    if revert_capture is not None and created:
        revert_capture.update(
            {
                "schema_version": 1,
                "items": [
                    {
                        "food_plan_item_id": item.id,
                        "after_row_version": int(item.row_version),
                    }
                    for item in sorted(created, key=lambda row: row.id)
                ],
            }
        )
    return {"items": [serialize_food_plan_item(item) for item in created]}, [item.id for item in created]


def execute_meal_plan_draft_receipt(context: DraftExecuteContext) -> DraftExecutionReceipt:
    revert_context: dict[str, Any] = {}
    in_changeset = bool(context.changeset_id)
    business_entity, entity_ids = execute_meal_plan_draft(
        context.db,
        family_id=context.family_id,
        user_id=context.user_id,
        payload=context.payload,
        concurrency_strategy=context.concurrency_strategy,
        revert_capture=revert_context,
        in_changeset=in_changeset,
    )
    if isinstance(context.payload.get("operations"), list):
        eligible = (
            _meal_plan_operation_safe_mode(context.payload, in_changeset=in_changeset) is not None
            and bool(revert_context)
        )
    else:
        eligible = (
            _simple_plan_revert_eligible(
                context.payload,
                business_entity,
                in_changeset=in_changeset,
            )
            and bool(revert_context)
        )
    return DraftExecutionReceipt(
        business_entity=business_entity,
        entity_ids=tuple(sorted(entity_ids)),
        cache_scopes=("meal_plan", "ai_conversation"),
        revert_adapter_key="meal_plan.simple_create.v1" if eligible else None,
        revert_context=revert_context if eligible else None,
    )


def _operation_error_message(operation: dict[str, Any], exc: Exception) -> str:
    operation_id = str(operation.get("operationId") or "").strip() or "unknown"
    return f"操作 {operation_id} 失败：{exc}"
