from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.attributes import set_committed_value

from app.models.domain import Food, FoodPlanItem, Recipe
from app.services.inventory_operation_locking import InventoryTargetNotFoundError, lock_inventory_targets

FoodPlanAction = Literal["create", "update", "delete", "set_status"]


@dataclass(frozen=True, slots=True)
class FoodPlanWriteIntent:
    action: FoodPlanAction
    item_id: str | None
    target_food_id: str | None
    current_food_id: str | None = None
    expected_row_version: int | None = None


@dataclass(frozen=True, slots=True)
class LockedFoodPlanTargets:
    foods_by_id: dict[str, Food]
    items_by_id: dict[str, FoodPlanItem]


class FoodPlanConflict(ValueError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        meal_log_id: str | None = None,
        existing_plan_item_id: str | None = None,
        expected_row_version: int | None = None,
        current_row_version: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.meal_log_id = meal_log_id
        self.existing_plan_item_id = existing_plan_item_id
        self.expected_row_version = expected_row_version
        self.current_row_version = current_row_version


def food_plan_conflict_detail(exc: FoodPlanConflict) -> dict[str, Any]:
    detail: dict[str, Any] = {
        "code": exc.code,
        "message": exc.message,
    }
    if exc.meal_log_id is not None:
        detail["meal_log_id"] = exc.meal_log_id
    if exc.existing_plan_item_id is not None:
        detail["existing_plan_item_id"] = exc.existing_plan_item_id
    if exc.expected_row_version is not None:
        detail["expected_row_version"] = exc.expected_row_version
    if exc.current_row_version is not None:
        detail["current_row_version"] = exc.current_row_version
    return detail


def validate_food_plan_status_update(next_status: str) -> None:
    if next_status == "cooked":
        raise FoodPlanConflict(
            "food_plan_completion_required",
            "请通过做菜完成或记录这餐来完成计划，并关联餐食记录",
        )
    if next_status not in {"planned", "skipped"}:
        raise FoodPlanConflict("food_plan_status_invalid", "餐食计划状态不正确")


def _unique_sorted_ids(ids: Sequence[str | None]) -> list[str]:
    return sorted({item_id for item_id in ids if item_id})


def _parse_expected_row_version(value: object) -> int | None:
    from app.services.ai_contracts.occ import parse_optional_expected_row_version

    try:
        return parse_optional_expected_row_version(value, field_name="expectedRowVersion")
    except ValueError as exc:
        raise FoodPlanConflict(
            "food_plan_expected_row_version_invalid",
            "expectedRowVersion 必须是大于等于 1 的整数",
        ) from exc


def _operation_action(operation: Mapping[str, Any]) -> FoodPlanAction:
    action = str(operation.get("action") or "").strip()
    if action not in {"create", "update", "delete", "set_status"}:
        raise FoodPlanConflict("food_plan_action_invalid", f"不支持的菜单计划操作：{action or 'unknown'}")
    return action  # type: ignore[return-value]


def _operation_target_food_id(operation: Mapping[str, Any], *, action: FoodPlanAction) -> str | None:
    payload = operation.get("payload") or {}
    if not isinstance(payload, Mapping):
        payload = {}
    if action == "create":
        food_id = payload.get("foodId") or payload.get("food_id") or operation.get("foodId") or operation.get("food_id")
        return str(food_id).strip() if food_id else None
    if action == "update":
        food_id = payload.get("foodId") or payload.get("food_id")
        return str(food_id).strip() if food_id else None
    return None


def _operation_item_id(operation: Mapping[str, Any], *, action: FoodPlanAction) -> str | None:
    if action == "create":
        return None
    item_id = operation.get("targetId") or operation.get("target_id") or operation.get("item_id")
    return str(item_id).strip() if item_id else None


def _intent_from_operation(operation: Mapping[str, Any]) -> FoodPlanWriteIntent:
    for legacy_key in ("baseUpdatedAt", "base_updated_at"):
        if legacy_key in operation:
            raise FoodPlanConflict(
                "food_plan_expected_row_version_invalid",
                f"不再支持 {legacy_key}，请使用 expectedRowVersion",
            )
    action = _operation_action(operation)
    camel_present = "expectedRowVersion" in operation and operation["expectedRowVersion"] is not None
    snake_present = "expected_row_version" in operation and operation["expected_row_version"] is not None
    if camel_present and snake_present:
        if (
            operation["expectedRowVersion"] != operation["expected_row_version"]
            or type(operation["expectedRowVersion"]) is not type(operation["expected_row_version"])
        ):
            raise FoodPlanConflict(
                "food_plan_expected_row_version_invalid",
                "expectedRowVersion 与 expected_row_version 不一致",
            )
        raw_version = operation["expectedRowVersion"]
    elif camel_present:
        raw_version = operation["expectedRowVersion"]
    elif snake_present:
        raw_version = operation["expected_row_version"]
    else:
        raw_version = None
    expected_row_version = _parse_expected_row_version(raw_version)
    if action != "create" and expected_row_version is None:
        raise FoodPlanConflict(
            "food_plan_expected_row_version_required",
            "修改或删除菜单计划必须提供 expectedRowVersion",
        )
    return FoodPlanWriteIntent(
        action=action,
        item_id=_operation_item_id(operation, action=action),
        target_food_id=_operation_target_food_id(operation, action=action),
        expected_row_version=expected_row_version,
    )


def _load_plan_items_for_discovery(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    item_ids: Sequence[str],
) -> dict[str, FoodPlanItem]:
    ordered_ids = _unique_sorted_ids(list(item_ids))
    if not ordered_ids:
        return {}
    items = list(
        db.scalars(
            select(FoodPlanItem)
            .where(
                FoodPlanItem.family_id == family_id,
                FoodPlanItem.id.in_(ordered_ids),
            )
            .options(selectinload(FoodPlanItem.food))
        )
    )
    return {item.id: item for item in items}


def discover_food_plan_write_intents(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    operations: Sequence[Mapping[str, Any]] | None = None,
    intents: Sequence[FoodPlanWriteIntent] | None = None,
) -> list[FoodPlanWriteIntent]:
    """Discover family-shared plans; user_id is retained for caller compatibility."""
    if intents is None:
        if operations is None:
            return []
        base_intents = [_intent_from_operation(operation) for operation in operations]
    else:
        base_intents = list(intents)

    existing_ids = [intent.item_id for intent in base_intents if intent.item_id]
    items_by_id = _load_plan_items_for_discovery(
        db,
        family_id=family_id,
        user_id=user_id,
        item_ids=existing_ids,
    )

    discovered: list[FoodPlanWriteIntent] = []
    for intent in base_intents:
        if intent.action == "create":
            if not intent.target_food_id:
                raise FoodPlanConflict("food_plan_food_required", "餐食计划草稿必须引用食物库里的食物")
            discovered.append(intent)
            continue
        if not intent.item_id:
            raise FoodPlanConflict("food_plan_item_required", "菜单计划项 ID 不能为空")
        item = items_by_id.get(intent.item_id)
        if item is None:
            raise FoodPlanConflict("food_plan_item_not_found", "餐食计划不存在或已被删除")
        target_food_id = intent.target_food_id or item.food_id
        discovered.append(
            replace(
                intent,
                current_food_id=item.food_id,
                target_food_id=target_food_id,
            )
        )
    return discovered


def lock_food_plan_write_intents(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    intents: Sequence[FoodPlanWriteIntent],
) -> LockedFoodPlanTargets:
    """Lock Food then family-shared plans; user_id never narrows visibility."""
    food_ids = _unique_sorted_ids(
        [
            *[intent.current_food_id for intent in intents],
            *[intent.target_food_id for intent in intents],
        ]
    )
    item_ids = _unique_sorted_ids([intent.item_id for intent in intents])

    try:
        foods_by_id = (
            lock_inventory_targets(
                db,
                family_id=family_id,
                food_ids=food_ids,
            ).foods
            if food_ids
            else {}
        )
    except InventoryTargetNotFoundError as exc:
        raise FoodPlanConflict("food_plan_food_not_found", "草稿包含不属于当前家庭的食物") from exc

    if foods_by_id:
        recipe_ids = sorted({food.recipe_id for food in foods_by_id.values() if food.recipe_id})
        recipes_by_id: dict[str, Recipe] = {}
        if recipe_ids:
            recipes_by_id = {
                recipe.id: recipe
                for recipe in db.scalars(
                    select(Recipe).where(
                        Recipe.family_id == family_id,
                        Recipe.id.in_(recipe_ids),
                    )
                )
            }
        for food in foods_by_id.values():
            set_committed_value(
                food,
                "recipe",
                recipes_by_id.get(food.recipe_id) if food.recipe_id else None,
            )

    items_by_id: dict[str, FoodPlanItem] = {}
    if item_ids:
        locked_items = list(
            db.scalars(
                select(FoodPlanItem)
                .where(
                    FoodPlanItem.family_id == family_id,
                    FoodPlanItem.id.in_(item_ids),
                )
                .order_by(FoodPlanItem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        if len(locked_items) != len(item_ids):
            raise FoodPlanConflict("food_plan_targets_changed", "菜单计划目标已变化，请刷新后重试")
        # Attach already-locked Food rows directly instead of selectinload:
        # SQLAlchemy propagates populate_existing=True to non-locking selectinload
        # SELECTs, which would overwrite locked Food rows with a stale snapshot under
        # MySQL REPEATABLE READ.
        for item in locked_items:
            if item.food_id in foods_by_id:
                set_committed_value(item, "food", foods_by_id[item.food_id])
        items_by_id = {item.id: item for item in locked_items}

    for intent in intents:
        if intent.action == "create":
            assert intent.target_food_id is not None
            if intent.target_food_id not in foods_by_id:
                raise FoodPlanConflict("food_plan_food_not_found", "草稿包含不属于当前家庭的食物")
            continue

        assert intent.item_id is not None
        item = items_by_id.get(intent.item_id)
        if item is None:
            raise FoodPlanConflict("food_plan_targets_changed", "菜单计划目标已变化，请刷新后重试")
        if item.family_id != family_id:
            raise FoodPlanConflict("food_plan_item_not_found", "餐食计划不存在或已被删除")
        if intent.current_food_id is not None and item.food_id != intent.current_food_id:
            raise FoodPlanConflict("food_plan_targets_changed", "菜单计划目标已变化，请刷新后重试")
        if intent.current_food_id is not None and intent.current_food_id not in foods_by_id:
            raise FoodPlanConflict("food_plan_food_not_found", "草稿包含不属于当前家庭的食物")
        if intent.target_food_id is not None and intent.target_food_id not in foods_by_id:
            raise FoodPlanConflict("food_plan_food_not_found", "草稿包含不属于当前家庭的食物")
        if intent.expected_row_version is not None:
            require_expected_food_plan_item_version(item, intent.expected_row_version)
        if intent.action == "set_status":
            # Status validation stays at the caller; lock only ensures ownership and freshness.
            pass

    return LockedFoodPlanTargets(foods_by_id=foods_by_id, items_by_id=items_by_id)


def require_expected_food_plan_item_version(
    item: FoodPlanItem,
    expected_row_version: int,
) -> None:
    """Compare integer FoodPlanItem.row_version and raise structured conflict on mismatch."""
    if isinstance(expected_row_version, bool) or not isinstance(expected_row_version, int) or expected_row_version < 1:
        raise FoodPlanConflict(
            "food_plan_expected_row_version_invalid",
            "expectedRowVersion 必须是大于等于 1 的整数",
        )
    current = getattr(item, "row_version", None)
    if current is None:
        raise ValueError("food_plan_item missing row_version")
    current_version = int(current)
    expected_version = int(expected_row_version)
    if current_version != expected_version:
        raise FoodPlanConflict(
            "food_plan_item_stale",
            "菜单计划已被其他修改更新，请刷新后重试",
            expected_row_version=expected_version,
            current_row_version=current_version,
        )


def lock_plan_item_after_food(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    item_id: str,
    expected_food_id: str | None = None,
    expected_food_ids: Collection[str] | None = None,
    expected_row_version: int | None = None,
    require_planned: bool = False,
) -> FoodPlanItem:
    """Lock one FoodPlanItem after its Food parent(s) are already locked."""
    allowed_food_ids: set[str] = set()
    if expected_food_id is not None:
        allowed_food_ids.add(expected_food_id)
    if expected_food_ids is not None:
        allowed_food_ids.update(str(value).strip() for value in expected_food_ids if str(value).strip())
    if not allowed_food_ids:
        raise FoodPlanConflict("food_plan_food_mismatch", "菜单计划关联的食物已变化，请刷新后重试")

    plan_item = db.scalar(
        select(FoodPlanItem)
        .where(
            FoodPlanItem.family_id == family_id,
            FoodPlanItem.id == item_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if plan_item is None:
        raise FoodPlanConflict("food_plan_item_not_found", "餐食计划不存在或已被删除")
    if plan_item.food_id not in allowed_food_ids:
        raise FoodPlanConflict("food_plan_food_mismatch", "菜单计划关联的食物已变化，请刷新后重试")
    if expected_row_version is not None:
        require_expected_food_plan_item_version(plan_item, expected_row_version)
    if require_planned:
        if plan_item.meal_log_id:
            raise FoodPlanConflict(
                "food_plan_item_already_completed",
                "该菜单项已经记录完成",
                meal_log_id=plan_item.meal_log_id,
            )
        # Older status-only updates may have left cooked plans without a record.
        if plan_item.status not in {"planned", "cooked"}:
            raise FoodPlanConflict(
                "food_plan_item_not_planned",
                "该菜单项当前不可完成",
            )
    return plan_item
