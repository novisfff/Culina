from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.models.domain import Food, FoodPlanItem, RecipeCookLog
from app.services.ai_auto_execution.catalog import AUTO_EXECUTION_CATALOG
from app.services.ai_auto_execution.policies._common import (
    active_actor,
    allowed,
    denied,
    enum_value,
    requirements_verified,
)
from app.services.ai_auto_execution.policy_types import (
    ActionPolicyEvaluation,
    AutoExecutionPolicyContext,
    ConcurrencyStrategy,
    CriticalEvidenceRequirement,
)
from app.services.inventory_operation_locking import lock_inventory_targets


_MEAL_TYPES = {"breakfast", "lunch", "dinner", "snack"}
_ALLOWED_STATUSES = {"planned", "skipped"}
_TOP_LEVEL_ITEMS_FIELDS = {"draftType", "schemaVersion", "items", "source"}
_TOP_LEVEL_OPS_FIELDS = {"draftType", "schemaVersion", "operations", "source"}
_ITEM_FIELDS = {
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
_CREATE_OPERATION_FIELDS = {"operationId", "action", "payload"}
_MUTATION_OPERATION_FIELDS = {
    "operationId",
    "action",
    "targetId",
    "expectedRowVersion",
    "before",
    "payload",
}


class PlanPolicyViolation(ValueError):
    def __init__(self, reason_code: str = "domain_constraint_failed") -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code


@dataclass(frozen=True)
class PlanServerTargets:
    foods: dict[str, Food]
    plan_items: dict[str, FoodPlanItem]
    cook_referenced_plan_ids: frozenset[str] = frozenset()


def _require(condition: bool, reason: str = "domain_constraint_failed") -> None:
    if not condition:
        raise PlanPolicyViolation(reason)


def _validate_item_payload(
    item: Any,
    *,
    targets: PlanServerTargets,
) -> tuple[date, str, str, str]:
    _require(isinstance(item, dict))
    _require(set(item) == _ITEM_FIELDS)
    meal_type = item.get("mealType")
    _require(meal_type in _MEAL_TYPES)
    _require(item.get("missingIngredients") == [])
    _require(item.get("missingIngredientItems") == [])
    _require(isinstance(item.get("usedInventory"), list))
    _require(isinstance(item.get("source"), dict))
    reason = item.get("reason")
    _require(isinstance(reason, str))
    try:
        plan_date = date.fromisoformat(str(item.get("date")))
    except ValueError as exc:
        raise PlanPolicyViolation() from exc
    food_id = str(item.get("foodId") or "")
    _require(bool(food_id))
    food = targets.foods.get(food_id)
    _require(food is not None and food.archived_at is None)
    _require(item.get("title") == food.name)
    recipe_id = str(item.get("recipeId") or "") or None
    _require(recipe_id == food.recipe_id)
    return plan_date, str(meal_type), food.id, reason


def _load_server_targets(
    db: Session,
    *,
    family_id: str,
    payload: dict[str, Any],
) -> PlanServerTargets:
    food_ids: set[str] = set()
    plan_item_ids: set[str] = set()
    has_delete = False
    if isinstance(payload.get("items"), list):
        for item in payload["items"]:
            if isinstance(item, dict) and item.get("foodId"):
                food_ids.add(str(item["foodId"]))
    if isinstance(payload.get("operations"), list):
        for operation in payload["operations"]:
            if not isinstance(operation, dict):
                continue
            action = str(operation.get("action") or "")
            if action == "delete":
                has_delete = True
            target_id = str(operation.get("targetId") or "")
            if target_id:
                plan_item_ids.add(target_id)
            op_payload = operation.get("payload")
            if isinstance(op_payload, dict) and op_payload.get("foodId"):
                food_ids.add(str(op_payload["foodId"]))

    plan_items = (
        list(
            db.scalars(
                select(FoodPlanItem).where(
                    FoodPlanItem.family_id == family_id,
                    FoodPlanItem.id.in_(plan_item_ids),
                )
            )
        )
        if plan_item_ids
        else []
    )
    for plan_item in plan_items:
        if plan_item.food_id:
            food_ids.add(plan_item.food_id)

    foods = (
        list(
            db.scalars(
                select(Food).where(
                    Food.family_id == family_id,
                    Food.id.in_(food_ids),
                    Food.archived_at.is_(None),
                )
            )
        )
        if food_ids
        else []
    )

    cook_referenced_plan_ids: set[str] = set()
    if has_delete and plan_item_ids:
        cook_referenced_plan_ids.update(
            str(ref_id)
            for ref_id in db.scalars(
                select(RecipeCookLog.food_plan_item_id).where(
                    RecipeCookLog.family_id == family_id,
                    RecipeCookLog.food_plan_item_id.in_(plan_item_ids),
                )
            )
            if ref_id
        )

    return PlanServerTargets(
        foods={item.id: item for item in foods},
        plan_items={item.id: item for item in plan_items},
        cook_referenced_plan_ids=frozenset(cook_referenced_plan_ids),
    )


def plan_critical_requirements(
    normalized_payload: dict[str, Any],
    server_targets: PlanServerTargets,
    *,
    enforce_limit: bool = True,
) -> tuple[CriticalEvidenceRequirement, ...]:
    _require(isinstance(normalized_payload, dict))
    _require(normalized_payload.get("draftType") == "meal_plan")
    _require(isinstance(normalized_payload.get("source"), dict))
    limit = AUTO_EXECUTION_CATALOG[SimplePlanPolicy.key].limits["items"]
    schema_version = normalized_payload.get("schemaVersion")

    if schema_version == "meal_plan.v1":
        _require(set(normalized_payload) == _TOP_LEVEL_ITEMS_FIELDS)
        items = normalized_payload.get("items")
        _require(isinstance(items, list) and bool(items))
        if enforce_limit:
            _require(len(items) <= limit, "batch_limit_exceeded")
        requirements: list[CriticalEvidenceRequirement] = [
            CriticalEvidenceRequirement("action", SimplePlanPolicy.key, "explicit_action")
        ]
        seen_slots: set[tuple[date, str, str]] = set()
        for index, item in enumerate(items):
            plan_date, meal_type, food_id, _ = _validate_item_payload(item, targets=server_targets)
            slot = (plan_date, meal_type, food_id)
            _require(slot not in seen_slots)
            seen_slots.add(slot)
            requirements.extend((
                CriticalEvidenceRequirement(f"items[{index}].date", item.get("date"), "date"),
                CriticalEvidenceRequirement(f"items[{index}].mealType", item.get("mealType"), "meal_type"),
                CriticalEvidenceRequirement(f"items[{index}].foodId", food_id, "entity_id"),
            ))
        return tuple(requirements)

    _require(schema_version == "meal_plan_operation.v1")
    _require(set(normalized_payload) == _TOP_LEVEL_OPS_FIELDS)
    operations = normalized_payload.get("operations")
    _require(isinstance(operations, list) and bool(operations))
    _require(all(isinstance(op, dict) for op in operations))
    if enforce_limit:
        _require(len(operations) <= limit, "batch_limit_exceeded")
    actions = {str(op.get("action") or "") for op in operations}
    _require(len(actions) == 1)
    action = next(iter(actions))
    requirements = []

    if action == "create":
        seen_slots = set()
        for index, operation in enumerate(operations):
            _require(set(operation) == _CREATE_OPERATION_FIELDS)
            item = operation.get("payload")
            plan_date, meal_type, food_id, _ = _validate_item_payload(item, targets=server_targets)
            slot = (plan_date, meal_type, food_id)
            _require(slot not in seen_slots)
            seen_slots.add(slot)
            requirements.extend((
                CriticalEvidenceRequirement(
                    f"operations[{index}].action", SimplePlanPolicy.key, "explicit_action"
                ),
                CriticalEvidenceRequirement(
                    f"operations[{index}].payload.date", item.get("date"), "date"
                ),
                CriticalEvidenceRequirement(
                    f"operations[{index}].payload.mealType", item.get("mealType"), "meal_type"
                ),
                CriticalEvidenceRequirement(
                    f"operations[{index}].payload.foodId", food_id, "entity_id"
                ),
            ))
        return tuple(requirements)

    if action == "update":
        target_ids: set[str] = set()
        seen_slots = set()
        for index, operation in enumerate(operations):
            _require(set(operation) == _MUTATION_OPERATION_FIELDS)
            _require(isinstance(operation.get("before"), dict))
            target_id = str(operation.get("targetId") or "")
            target = server_targets.plan_items.get(target_id)
            _require(
                target is not None
                and target_id not in target_ids
                and target.meal_log_id is None
                and target.status == "planned"
            )
            expected_rv = operation.get("expectedRowVersion")
            _require(type(expected_rv) is int and int(expected_rv) == int(target.row_version))
            orig_food = server_targets.foods.get(target.food_id)
            _require(orig_food is not None and orig_food.archived_at is None)
            target_ids.add(target_id)

            item = operation.get("payload")
            plan_date, meal_type, food_id, reason = _validate_item_payload(
                item, targets=server_targets
            )
            slot = (plan_date, meal_type, food_id)
            _require(slot not in seen_slots)
            seen_slots.add(slot)

            requirements.extend((
                CriticalEvidenceRequirement(
                    f"operations[{index}].action", "meal_plan.update", "explicit_action"
                ),
                CriticalEvidenceRequirement(
                    f"operations[{index}].targetId", target.id, "entity_id"
                ),
            ))
            if plan_date != target.plan_date:
                requirements.append(
                    CriticalEvidenceRequirement(
                        f"operations[{index}].payload.date", item.get("date"), "date"
                    )
                )
            if meal_type != enum_value(target.meal_type):
                requirements.append(
                    CriticalEvidenceRequirement(
                        f"operations[{index}].payload.mealType", item.get("mealType"), "meal_type"
                    )
                )
            if food_id != target.food_id:
                requirements.append(
                    CriticalEvidenceRequirement(
                        f"operations[{index}].payload.foodId", food_id, "entity_id"
                    )
                )
            if reason != target.note:
                requirements.append(
                    CriticalEvidenceRequirement(
                        f"operations[{index}].payload.reason", reason, "text"
                    )
                )
        return tuple(requirements)

    if action == "set_status":
        target_ids = set()
        target_statuses: set[str] = set()
        restored_planned_slots: set[tuple[date, str, str]] = set()
        for index, operation in enumerate(operations):
            _require(set(operation) == _MUTATION_OPERATION_FIELDS)
            _require(isinstance(operation.get("before"), dict))
            target_id = str(operation.get("targetId") or "")
            target = server_targets.plan_items.get(target_id)
            _require(
                target is not None
                and target_id not in target_ids
                and target.meal_log_id is None
                and target.status in _ALLOWED_STATUSES
            )
            expected_rv = operation.get("expectedRowVersion")
            _require(type(expected_rv) is int and int(expected_rv) == int(target.row_version))
            orig_food = server_targets.foods.get(target.food_id)
            _require(orig_food is not None and orig_food.archived_at is None)
            target_ids.add(target_id)
            item = operation.get("payload")
            _require(isinstance(item, dict) and set(item) == {"status", "reason"})
            next_status = item.get("status")
            _require(next_status in _ALLOWED_STATUSES and item.get("reason") == "")
            target_statuses.add(str(next_status))
            _require(len(target_statuses) == 1)
            if next_status == "planned":
                slot = (target.plan_date, enum_value(target.meal_type), target.food_id)
                _require(slot not in restored_planned_slots)
                restored_planned_slots.add(slot)
            requirements.extend((
                CriticalEvidenceRequirement(
                    f"operations[{index}].action",
                    f"meal_plan.set_status:{next_status}",
                    "explicit_action",
                ),
                CriticalEvidenceRequirement(
                    f"operations[{index}].targetId", target.id, "entity_id"
                ),
                CriticalEvidenceRequirement(
                    f"operations[{index}].payload.status", str(next_status), "plan_status"
                ),
            ))
        return tuple(requirements)

    if action == "delete":
        target_ids = set()
        for index, operation in enumerate(operations):
            _require(set(operation) == _MUTATION_OPERATION_FIELDS)
            _require(isinstance(operation.get("before"), dict))
            target_id = str(operation.get("targetId") or "")
            target = server_targets.plan_items.get(target_id)
            _require(
                target is not None
                and target_id not in target_ids
                and target.meal_log_id is None
                and target.status in _ALLOWED_STATUSES
                and target.id not in server_targets.cook_referenced_plan_ids
            )
            expected_rv = operation.get("expectedRowVersion")
            _require(type(expected_rv) is int and int(expected_rv) == int(target.row_version))
            target_food = server_targets.foods.get(target.food_id)
            _require(target_food is not None and target_food.archived_at is None)
            item = operation.get("payload")
            _require(
                isinstance(item, dict)
                and set(item) == {"reason"}
                and isinstance(item.get("reason"), str)
            )
            target_ids.add(target_id)
            requirements.extend((
                CriticalEvidenceRequirement(
                    f"operations[{index}].action", "meal_plan.delete", "explicit_action"
                ),
                CriticalEvidenceRequirement(
                    f"operations[{index}].targetId", target.id, "entity_id"
                ),
            ))
        return tuple(requirements)

    raise PlanPolicyViolation()


def _extract_create_items(payload: dict[str, Any]) -> list[dict[str, Any]] | None:
    if payload.get("schemaVersion") == "meal_plan.v1":
        items = payload.get("items")
        if isinstance(items, list) and items and all(isinstance(item, dict) for item in items):
            return list(items)
        return None
    if payload.get("schemaVersion") == "meal_plan_operation.v1":
        operations = payload.get("operations")
        if (
            isinstance(operations, list)
            and operations
            and all(
                isinstance(op, dict)
                and op.get("action") == "create"
                and isinstance(op.get("payload"), dict)
                for op in operations
            )
        ):
            return [op["payload"] for op in operations]
    return None


class SimplePlanPolicy:
    key = "meal_plan.simple_create"
    version = "meal_plan.simple_create.v1"
    draft_types = frozenset({"meal_plan"})
    revert_adapter_key = "meal_plan.simple_create.v1"

    def matches(self, *, draft_type: str, payload: dict[str, Any]) -> bool:
        if draft_type != "meal_plan" or payload.get("draftType") != "meal_plan":
            return False
        schema_version = payload.get("schemaVersion")
        if schema_version == "meal_plan.v1":
            return "items" in payload and "operations" not in payload
        if schema_version == "meal_plan_operation.v1":
            return "operations" in payload and "items" not in payload
        return False

    def concurrency_strategy(
        self,
        *,
        draft_type: str,
        payload: dict[str, Any],
    ) -> ConcurrencyStrategy:
        del draft_type
        operations = payload.get("operations")
        if not isinstance(operations, list) or not operations:
            return "insert"
        actions = {str(item.get("action") or "") for item in operations if isinstance(item, dict)}
        if actions == {"create"}:
            return "insert"
        return "entity_version"

    def preload_targets(
        self,
        *,
        db: Session,
        family_id: str,
        payload: dict[str, Any],
    ) -> PlanServerTargets:
        return _load_server_targets(db, family_id=family_id, payload=payload)

    def evidence_requirements(
        self,
        *,
        db: Session,
        family_id: str,
        actor_user_id: str,
        payload: dict[str, Any],
        preloaded_targets: Any = None,
    ) -> tuple[CriticalEvidenceRequirement, ...]:
        del actor_user_id
        targets = (
            preloaded_targets
            if isinstance(preloaded_targets, PlanServerTargets)
            else _load_server_targets(db, family_id=family_id, payload=payload)
        )
        try:
            return plan_critical_requirements(payload, targets, enforce_limit=False)
        except PlanPolicyViolation:
            return ()

    def evaluate(self, context: AutoExecutionPolicyContext) -> ActionPolicyEvaluation:
        if not active_actor(
            context.db,
            family_id=context.family_id,
            actor_user_id=context.actor_user_id,
        ):
            return denied()
        targets = (
            context.preloaded_targets
            if isinstance(context.preloaded_targets, PlanServerTargets)
            else _load_server_targets(
                context.db,
                family_id=context.family_id,
                payload=context.payload,
            )
        )
        try:
            requirements = plan_critical_requirements(context.payload, targets)
        except PlanPolicyViolation as exc:
            return denied(exc.reason_code)
        if not requirements_verified(context, requirements):
            return denied("intent_evidence_missing")

        create_items = _extract_create_items(context.payload)
        if create_items is not None:
            satisfaction: list[bool] = []
            for item in create_items:
                plan_date = date.fromisoformat(str(item["date"]))
                meal_type = str(item["mealType"])
                food_id = str(item["foodId"])
                existing = list(
                    context.db.scalars(
                        select(FoodPlanItem).where(
                            FoodPlanItem.family_id == context.family_id,
                            FoodPlanItem.food_id == food_id,
                            FoodPlanItem.plan_date == plan_date,
                            FoodPlanItem.meal_type == meal_type,
                        )
                    )
                )
                if len(existing) > 1 or (existing and existing[0].status != "planned"):
                    return denied()
                satisfaction.append(bool(existing))
            if any(satisfaction) and not all(satisfaction):
                return denied()
            return allowed(all_targets_satisfied=all(satisfaction))

        operations = context.payload.get("operations")
        if not isinstance(operations, list) or not operations:
            return denied()
        action = str(operations[0].get("action") or "")

        if action == "update":
            satisfaction = []
            for operation in operations:
                target = targets.plan_items[str(operation["targetId"])]
                item = operation["payload"]
                next_date = date.fromisoformat(str(item["date"]))
                next_meal_type = str(item["mealType"])
                next_food_id = str(item["foodId"])
                next_reason = str(item["reason"])
                slot_changed = (
                    next_date != target.plan_date
                    or next_meal_type != enum_value(target.meal_type)
                    or next_food_id != target.food_id
                )
                if slot_changed:
                    conflict = context.db.scalar(
                        select(FoodPlanItem.id).where(
                            FoodPlanItem.family_id == context.family_id,
                            FoodPlanItem.food_id == next_food_id,
                            FoodPlanItem.plan_date == next_date,
                            FoodPlanItem.meal_type == next_meal_type,
                            FoodPlanItem.status == "planned",
                            FoodPlanItem.id != target.id,
                        )
                    )
                    if conflict is not None:
                        return denied()
                satisfaction.append(not slot_changed and next_reason == target.note)
            if any(satisfaction) and not all(satisfaction):
                return denied()
            return allowed(all_targets_satisfied=all(satisfaction))

        if action == "set_status":
            satisfaction = []
            for operation in operations:
                target = targets.plan_items[str(operation["targetId"])]
                next_status = str(operation["payload"]["status"])
                if next_status == "planned" and target.status != "planned":
                    conflict = context.db.scalar(
                        select(FoodPlanItem.id).where(
                            FoodPlanItem.family_id == context.family_id,
                            FoodPlanItem.food_id == target.food_id,
                            FoodPlanItem.plan_date == target.plan_date,
                            FoodPlanItem.meal_type == enum_value(target.meal_type),
                            FoodPlanItem.status == "planned",
                            FoodPlanItem.id != target.id,
                        )
                    )
                    if conflict is not None:
                        return denied()
                satisfaction.append(target.status == next_status)
            if any(satisfaction) and not all(satisfaction):
                return denied()
            return allowed(all_targets_satisfied=all(satisfaction))

        if action == "delete":
            return allowed(all_targets_satisfied=False)

        return denied()

    def lock_no_change_targets(self, context: AutoExecutionPolicyContext) -> bool:
        create_items = _extract_create_items(context.payload)
        if create_items is not None:
            keys: set[tuple[date, str, str]] = set()
            for item in create_items:
                if not isinstance(item, dict):
                    return False
                food_id = str(item.get("foodId") or "").strip()
                meal_type = str(item.get("mealType") or "").strip()
                try:
                    plan_date = date.fromisoformat(str(item.get("date") or ""))
                except ValueError:
                    return False
                if not food_id or meal_type not in _MEAL_TYPES:
                    return False
                keys.add((plan_date, meal_type, food_id))
            if len(keys) != len(create_items):
                return False
            food_ids = tuple(sorted({food_id for _, _, food_id in keys}))
            lock_inventory_targets(
                context.db,
                family_id=context.family_id,
                food_ids=food_ids,
            )
            locked_items = list(
                context.db.scalars(
                    select(FoodPlanItem)
                    .where(
                        FoodPlanItem.family_id == context.family_id,
                        tuple_(
                            FoodPlanItem.plan_date,
                            FoodPlanItem.meal_type,
                            FoodPlanItem.food_id,
                        ).in_(tuple(sorted(keys))),
                    )
                    .order_by(FoodPlanItem.id.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            locked_keys = {
                (item.plan_date, enum_value(item.meal_type), item.food_id)
                for item in locked_items
            }
            return (
                len(locked_items) == len(keys)
                and locked_keys == keys
                and all(item.status == "planned" for item in locked_items)
            )

        operations = context.payload.get("operations")
        if not isinstance(operations, list) or not operations:
            return False
        actions = {str(op.get("action") or "") for op in operations if isinstance(op, dict)}
        if actions not in ({"update"}, {"set_status"}):
            return False
        target_ids = sorted(
            {
                str(op.get("targetId") or "").strip()
                for op in operations
                if isinstance(op, dict) and str(op.get("targetId") or "").strip()
            }
        )
        if len(target_ids) != len(operations):
            return False
        discovered = list(
            context.db.scalars(
                select(FoodPlanItem).where(
                    FoodPlanItem.family_id == context.family_id,
                    FoodPlanItem.id.in_(target_ids),
                )
            )
        )
        if len(discovered) != len(target_ids):
            return False
        food_ids_set = {item.food_id for item in discovered if item.food_id}
        for op in operations:
            op_payload = op.get("payload")
            if isinstance(op_payload, dict) and op_payload.get("foodId"):
                food_ids_set.add(str(op_payload["foodId"]))
        if food_ids_set:
            lock_inventory_targets(
                context.db,
                family_id=context.family_id,
                food_ids=tuple(sorted(food_ids_set)),
            )
        locked_items = list(
            context.db.scalars(
                select(FoodPlanItem)
                .with_hint(FoodPlanItem, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    FoodPlanItem.family_id == context.family_id,
                    FoodPlanItem.id.in_(target_ids),
                )
                .order_by(FoodPlanItem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        if len(locked_items) != len(target_ids):
            return False
        return all(item.food_id in food_ids_set for item in locked_items)
