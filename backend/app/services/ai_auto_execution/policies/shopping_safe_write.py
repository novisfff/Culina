from __future__ import annotations

from dataclasses import dataclass
from typing import Any
import unicodedata

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import (
    FoodType,
    IngredientQuantityTrackingMode,
    InventoryOperationEntityType,
)
from app.models.domain import (
    Food,
    Ingredient,
    InventoryOperation,
    InventoryOperationLine,
    ShoppingListItem,
)
from app.services.ai_auto_execution.catalog import AUTO_EXECUTION_CATALOG
from app.services.ai_auto_execution.policies._common import (
    active_actor,
    allowed,
    decimal_equal,
    decimal_value,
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
from app.services.inventory_operation_locking import (
    InventoryTargetNotFoundError,
    lock_inventory_targets,
)
from app.services.shopping_writes import (
    ShoppingWriteValidationError,
    find_open_untracked_merge_candidate_id,
    find_open_untracked_merge_candidate_snapshot,
    merge_shopping_reasons,
    validate_shopping_quantity_and_unit,
)


_READY_FOOD_TYPES = {
    FoodType.READY_MADE.value,
    FoodType.INSTANT.value,
    FoodType.PACKAGED.value,
}
_TOP_LEVEL_FIELDS = {"draftType", "schemaVersion", "sourceDraftId"}
_ITEM_FIELDS = {
    "title", "quantity", "unit", "ingredient_id", "food_id", "quantity_mode", "display_label", "reason",
}
_CREATE_OPERATION_FIELDS = {"operationId", "action", "payload"}
_MUTATION_OPERATION_FIELDS = {"operationId", "action", "targetId", "expectedRowVersion", "before", "payload"}


class ShoppingPolicyViolation(ValueError):
    def __init__(self, reason_code: str = "domain_constraint_failed") -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code


@dataclass(frozen=True)
class ShoppingServerTargets:
    ingredients: dict[str, Ingredient]
    foods: dict[str, Food]
    shopping_items: dict[str, ShoppingListItem]
    existing_catalog_names: frozenset[str] = frozenset()
    referenced_shopping_item_ids: frozenset[str] = frozenset()


def _require(condition: bool, reason: str = "domain_constraint_failed") -> None:
    if not condition:
        raise ShoppingPolicyViolation(reason)


def _normalize_catalog_name(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).split()).casefold()


def _create_target(
    item: dict[str, Any],
    *,
    targets: ShoppingServerTargets,
) -> tuple[str, str, bool]:
    _require(set(item) == _ITEM_FIELDS)
    ingredient_id = str(item.get("ingredient_id") or "")
    food_id = str(item.get("food_id") or "")
    _require(not (ingredient_id and food_id))
    if not ingredient_id and not food_id:
        _require(item.get("ingredient_id") is None and item.get("food_id") is None)
        raw_title = item.get("title")
        _require(isinstance(raw_title, str))
        normalized_title = " ".join(unicodedata.normalize("NFC", raw_title).split())
        _require(bool(normalized_title) and len(normalized_title) <= 120 and raw_title == normalized_title)
        catalog_key = _normalize_catalog_name(normalized_title)
        _require(catalog_key not in targets.existing_catalog_names)
        _require(item.get("quantity_mode") == IngredientQuantityTrackingMode.TRACK_QUANTITY.value)
        _require(item.get("display_label") is None)
        _require(decimal_value(item.get("quantity")) is not None and decimal_value(item.get("quantity")) > 0)
        raw_unit = item.get("unit")
        _require(isinstance(raw_unit, str) and bool(raw_unit.strip()) and raw_unit == raw_unit.strip())
        try:
            validate_shopping_quantity_and_unit(
                ingredient=None,
                food=None,
                quantity=item.get("quantity"),
                unit=raw_unit,
                quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            )
        except ShoppingWriteValidationError as exc:
            raise ShoppingPolicyViolation() from exc
        return "title", f"free:{catalog_key}", True
    if ingredient_id:
        ingredient = targets.ingredients.get(ingredient_id)
        _require(ingredient is not None and ingredient.archived_at is None)
        tracked = enum_value(ingredient.quantity_tracking_mode) == IngredientQuantityTrackingMode.TRACK_QUANTITY.value
        _require(item.get("title") == ingredient.name)
        if tracked:
            _require(item.get("quantity_mode") == IngredientQuantityTrackingMode.TRACK_QUANTITY.value)
            _require(item.get("display_label") is None)
            _require(decimal_value(item.get("quantity")) is not None and decimal_value(item.get("quantity")) > 0)
            _require(isinstance(item.get("unit"), str) and bool(item.get("unit").strip()) and item.get("unit") == item.get("unit").strip())
            try:
                validate_shopping_quantity_and_unit(
                    ingredient=ingredient,
                    food=None,
                    quantity=item.get("quantity"),
                    unit=item.get("unit"),
                    quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                )
            except ShoppingWriteValidationError as exc:
                raise ShoppingPolicyViolation() from exc
        else:
            _require(item.get("quantity_mode") == IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY.value)
            _require(decimal_equal(item.get("quantity"), 1))
            _require(item.get("unit") == (ingredient.default_unit or "份"))
            _require(item.get("display_label") == "需要补充")
        return "ingredient_id", ingredient.id, tracked
    food = targets.foods.get(food_id)
    _require(food is not None and food.archived_at is None and enum_value(food.type) in _READY_FOOD_TYPES)
    _require(item.get("title") == food.name)
    _require(item.get("quantity_mode") == IngredientQuantityTrackingMode.TRACK_QUANTITY.value)
    _require(item.get("display_label") is None)
    _require(decimal_value(item.get("quantity")) is not None and decimal_value(item.get("quantity")) > 0)
    _require(isinstance(item.get("unit"), str) and bool(item.get("unit").strip()) and item.get("unit") == item.get("unit").strip())
    try:
        validate_shopping_quantity_and_unit(
            ingredient=None,
            food=food,
            quantity=item.get("quantity"),
            unit=item.get("unit"),
            quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        )
    except ShoppingWriteValidationError as exc:
        raise ShoppingPolicyViolation() from exc
    return "food_id", food.id, True


def _create_requirements(
    *,
    prefix: str,
    action_field: str,
    item: dict[str, Any],
    targets: ShoppingServerTargets,
) -> list[CriticalEvidenceRequirement]:
    identity_field, identity_key, tracked = _create_target(item, targets=targets)
    if identity_field == "title":
        requirements = [
            CriticalEvidenceRequirement(action_field, "create", "explicit_action"),
            CriticalEvidenceRequirement(f"{prefix}.title", item["title"], "missing_purchasable"),
        ]
    else:
        requirements = [
            CriticalEvidenceRequirement(action_field, "create", "explicit_action"),
            CriticalEvidenceRequirement(f"{prefix}.{identity_field}", identity_key, "entity_id"),
        ]
    if tracked:
        requirements.extend((
            CriticalEvidenceRequirement(f"{prefix}.quantity", item.get("quantity"), "quantity"),
            CriticalEvidenceRequirement(f"{prefix}.unit", item.get("unit"), "unit"),
        ))
    return requirements


def shopping_critical_requirements(
    normalized_payload: dict[str, Any],
    server_targets: ShoppingServerTargets,
) -> tuple[CriticalEvidenceRequirement, ...]:
    _require(isinstance(normalized_payload, dict))
    schema_version = normalized_payload.get("schemaVersion")
    if schema_version == "shopping_list.v1":
        _require(set(normalized_payload) == _TOP_LEVEL_FIELDS | {"items"})
        items = normalized_payload.get("items")
        _require(isinstance(items, list) and bool(items))
        limit = AUTO_EXECUTION_CATALOG[ShoppingSafeWritePolicy.key].limits["add_or_restore_items"]
        _require(len(items) <= limit, "batch_limit_exceeded")
        requirements = [CriticalEvidenceRequirement("action", "create", "explicit_action")]
        identities: list[str] = []
        for index, item in enumerate(items):
            _require(isinstance(item, dict))
            identity_field, identity_key, tracked = _create_target(item, targets=server_targets)
            _require(identity_key not in identities)
            identities.append(identity_key)
            prefix = f"items[{index}]"
            if identity_field == "title":
                requirements.append(
                    CriticalEvidenceRequirement(f"{prefix}.title", item["title"], "missing_purchasable")
                )
            else:
                requirements.append(
                    CriticalEvidenceRequirement(f"{prefix}.{identity_field}", identity_key, "entity_id")
                )
            if tracked:
                requirements.extend((
                    CriticalEvidenceRequirement(f"{prefix}.quantity", item.get("quantity"), "quantity"),
                    CriticalEvidenceRequirement(f"{prefix}.unit", item.get("unit"), "unit"),
                ))
        return tuple(requirements)

    _require(schema_version == "shopping_list_operation.v1")
    _require(set(normalized_payload) == _TOP_LEVEL_FIELDS | {"operations"})
    operations = normalized_payload.get("operations")
    _require(isinstance(operations, list) and bool(operations))
    _require(all(isinstance(item, dict) for item in operations))
    actions = {str(item.get("action") or "") for item in operations}
    _require(len(actions) == 1)
    action = next(iter(actions)) if actions else ""
    requirements: list[CriticalEvidenceRequirement] = []
    if action == "create":
        limit = AUTO_EXECUTION_CATALOG[ShoppingSafeWritePolicy.key].limits["add_or_restore_items"]
        _require(len(operations) <= limit, "batch_limit_exceeded")
        identities: list[str] = []
        for index, operation in enumerate(operations):
            _require(isinstance(operation, dict) and set(operation) == _CREATE_OPERATION_FIELDS)
            item = operation.get("payload")
            _require(isinstance(item, dict))
            _, identity_key, _ = _create_target(item, targets=server_targets)
            _require(identity_key not in identities)
            identities.append(identity_key)
            requirements.extend(_create_requirements(
                prefix=f"operations[{index}].payload",
                action_field=f"operations[{index}].action",
                item=item,
                targets=server_targets,
            ))
        return tuple(requirements)

    if action == "update":
        limit = AUTO_EXECUTION_CATALOG[ShoppingSafeWritePolicy.key].limits["update_items"]
        _require(len(operations) <= limit, "batch_limit_exceeded")
        target_ids: set[str] = set()
        for index, operation in enumerate(operations):
            _require(isinstance(operation, dict) and set(operation) == _MUTATION_OPERATION_FIELDS)
            item = operation.get("payload")
            _require(isinstance(item, dict) and set(item) == _ITEM_FIELDS)
            target_id = str(operation.get("targetId") or "")
            target = server_targets.shopping_items.get(target_id)
            _require(target is not None and not target.done and target_id not in target_ids)
            _require(not (target.ingredient_id and target.food_id))
            target_ids.add(target_id)
            target_ingredient: Ingredient | None = None
            target_food: Food | None = None
            if target.ingredient_id:
                target_ingredient = server_targets.ingredients.get(str(target.ingredient_id))
                _require(target_ingredient is not None and target_ingredient.archived_at is None)
            elif target.food_id:
                target_food = server_targets.foods.get(str(target.food_id))
                _require(
                    target_food is not None
                    and target_food.archived_at is None
                    and enum_value(target_food.type) in _READY_FOOD_TYPES
                )
            _require(item.get("ingredient_id") == target.ingredient_id and item.get("food_id") == target.food_id)
            _require(item.get("title") == target.title)
            _require(item.get("quantity_mode") == enum_value(target.quantity_mode))
            _require(item.get("display_label") == target.display_label)
            if enum_value(target.quantity_mode) == IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY.value:
                _require(decimal_equal(item.get("quantity"), 1))
                _require(item.get("unit") == target.unit and item.get("display_label") == "需要补充")
            else:
                try:
                    validate_shopping_quantity_and_unit(
                        ingredient=target_ingredient,
                        food=target_food,
                        quantity=item.get("quantity"),
                        unit=item.get("unit"),
                        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                    )
                except ShoppingWriteValidationError as exc:
                    raise ShoppingPolicyViolation() from exc
            requirements.extend((
                CriticalEvidenceRequirement(f"operations[{index}].action", "update", "explicit_action"),
                CriticalEvidenceRequirement(f"operations[{index}].targetId", target.id, "entity_id"),
            ))
            for field, matcher in (("quantity", "quantity"), ("unit", "unit"), ("reason", "text")):
                current_value = getattr(target, field)
                next_value = item.get(field)
                equal = decimal_equal(current_value, next_value) if field == "quantity" else current_value == next_value
                if not equal:
                    requirements.append(
                        CriticalEvidenceRequirement(f"operations[{index}].payload.{field}", next_value, matcher)
                    )
        return tuple(requirements)

    if action == "set_done":
        limit = AUTO_EXECUTION_CATALOG[ShoppingSafeWritePolicy.key].limits["add_or_restore_items"]
        _require(len(operations) <= limit, "batch_limit_exceeded")
        target_ids: set[str] = set()
        done_values: set[bool] = set()
        for index, operation in enumerate(operations):
            _require(isinstance(operation, dict) and set(operation) == _MUTATION_OPERATION_FIELDS)
            target_id = str(operation.get("targetId") or "")
            target = server_targets.shopping_items.get(target_id)
            _require(target is not None and target_id not in target_ids)
            _require(not (target.ingredient_id and target.food_id))
            target_ids.add(target_id)
            item = operation.get("payload")
            _require(isinstance(item, dict) and set(item) == {"done", "reason"})
            done_flag = item.get("done")
            _require(isinstance(done_flag, bool) and item.get("reason") == "")
            done_values.add(done_flag)
            _require(len(done_values) == 1)
            if done_flag is True:
                # Only pure free-text daily goods (non-catalog, non-colliding with existing
                # family catalog names) may auto-complete via shopping_list; catalog-bound
                # items must flow through inventory_intake.
                expected_row_version = operation.get("expectedRowVersion")
                _require(
                    type(expected_row_version) is int
                    and int(expected_row_version) == int(target.row_version)
                )
                _require(target.ingredient_id is None and target.food_id is None)
                _require(
                    _normalize_catalog_name(target.title)
                    not in server_targets.existing_catalog_names
                )
                _require(
                    enum_value(target.quantity_mode)
                    == IngredientQuantityTrackingMode.TRACK_QUANTITY.value
                )
                _require(target.display_label is None)
                requirements.extend((
                    CriticalEvidenceRequirement(
                        f"operations[{index}].action", "set_done:true", "explicit_action"
                    ),
                    CriticalEvidenceRequirement(
                        f"operations[{index}].targetId", target.id, "entity_id"
                    ),
                    CriticalEvidenceRequirement(
                        f"operations[{index}].payload.done", True, "boolean_direction"
                    ),
                ))
            else:
                if target.ingredient_id:
                    target_ingredient = server_targets.ingredients.get(str(target.ingredient_id))
                    _require(target_ingredient is not None and target_ingredient.archived_at is None)
                    _require(
                        enum_value(target.quantity_mode)
                        == enum_value(target_ingredient.quantity_tracking_mode)
                    )
                    if (
                        enum_value(target_ingredient.quantity_tracking_mode)
                        == IngredientQuantityTrackingMode.TRACK_QUANTITY.value
                    ):
                        _require(target.display_label is None)
                        try:
                            validate_shopping_quantity_and_unit(
                                ingredient=target_ingredient,
                                food=None,
                                quantity=target.quantity,
                                unit=target.unit,
                                quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                            )
                        except ShoppingWriteValidationError as exc:
                            raise ShoppingPolicyViolation() from exc
                    else:
                        _require(decimal_equal(target.quantity, 1))
                        _require(bool((target.unit or "").strip()))
                        _require(bool((target.display_label or "").strip()))
                elif target.food_id:
                    target_food = server_targets.foods.get(str(target.food_id))
                    _require(
                        target_food is not None
                        and target_food.archived_at is None
                        and enum_value(target_food.type) in _READY_FOOD_TYPES
                    )
                    _require(
                        enum_value(target.quantity_mode)
                        == IngredientQuantityTrackingMode.TRACK_QUANTITY.value
                    )
                    _require(target.display_label is None)
                    try:
                        validate_shopping_quantity_and_unit(
                            ingredient=None,
                            food=target_food,
                            quantity=target.quantity,
                            unit=target.unit,
                            quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                        )
                    except ShoppingWriteValidationError as exc:
                        raise ShoppingPolicyViolation() from exc
                else:
                    _require(
                        enum_value(target.quantity_mode)
                        == IngredientQuantityTrackingMode.TRACK_QUANTITY.value
                    )
                    _require(target.display_label is None)
                    _require(
                        decimal_value(target.quantity) is not None
                        and decimal_value(target.quantity) > 0
                    )
                    _require(isinstance(target.unit, str) and bool(target.unit.strip()))
                    try:
                        validate_shopping_quantity_and_unit(
                            ingredient=None,
                            food=None,
                            quantity=target.quantity,
                            unit=target.unit,
                            quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                        )
                    except ShoppingWriteValidationError as exc:
                        raise ShoppingPolicyViolation() from exc
                requirements.extend((
                    CriticalEvidenceRequirement(
                        f"operations[{index}].action", "set_done:false", "explicit_action"
                    ),
                    CriticalEvidenceRequirement(
                        f"operations[{index}].targetId", target.id, "entity_id"
                    ),
                    CriticalEvidenceRequirement(
                        f"operations[{index}].payload.done", False, "boolean_direction"
                    ),
                ))
        return tuple(requirements)

    if action == "delete":
        limit = AUTO_EXECUTION_CATALOG[ShoppingSafeWritePolicy.key].limits["delete_items"]
        _require(len(operations) <= limit, "batch_limit_exceeded")
        target_ids: set[str] = set()
        for index, operation in enumerate(operations):
            _require(isinstance(operation, dict) and set(operation) == _MUTATION_OPERATION_FIELDS)
            target_id = str(operation.get("targetId") or "")
            target = server_targets.shopping_items.get(target_id)
            _require(target is not None and not target.done and target_id not in target_ids)
            _require(not (target.ingredient_id and target.food_id))
            _require(target.id not in server_targets.referenced_shopping_item_ids)
            expected_row_version = operation.get("expectedRowVersion")
            _require(
                type(expected_row_version) is int
                and int(expected_row_version) == int(target.row_version)
            )
            _require(isinstance(target.title, str) and bool(target.title.strip()))
            _require(isinstance(target.unit, str) and bool(target.unit.strip()))
            _require(isinstance(target.reason, str))
            _require(decimal_value(target.quantity) is not None and decimal_value(target.quantity) > 0)
            target_mode = enum_value(target.quantity_mode)
            if target.ingredient_id:
                target_ingredient = server_targets.ingredients.get(str(target.ingredient_id))
                _require(target_ingredient is not None and target_ingredient.archived_at is None)
                _require(target_mode == enum_value(target_ingredient.quantity_tracking_mode))
                if target_mode == IngredientQuantityTrackingMode.TRACK_QUANTITY.value:
                    try:
                        validate_shopping_quantity_and_unit(
                            ingredient=target_ingredient,
                            food=None,
                            quantity=target.quantity,
                            unit=target.unit,
                            quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                        )
                    except ShoppingWriteValidationError as exc:
                        raise ShoppingPolicyViolation() from exc
            elif target.food_id:
                target_food = server_targets.foods.get(str(target.food_id))
                _require(
                    target_food is not None
                    and target_food.archived_at is None
                    and enum_value(target_food.type) in _READY_FOOD_TYPES
                )
                _require(target_mode == IngredientQuantityTrackingMode.TRACK_QUANTITY.value)
                try:
                    validate_shopping_quantity_and_unit(
                        ingredient=None,
                        food=target_food,
                        quantity=target.quantity,
                        unit=target.unit,
                        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                    )
                except ShoppingWriteValidationError as exc:
                    raise ShoppingPolicyViolation() from exc
            else:
                _require(target_mode == IngredientQuantityTrackingMode.TRACK_QUANTITY.value)
                try:
                    validate_shopping_quantity_and_unit(
                        ingredient=None,
                        food=None,
                        quantity=target.quantity,
                        unit=target.unit,
                        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                    )
                except ShoppingWriteValidationError as exc:
                    raise ShoppingPolicyViolation() from exc
            item = operation.get("payload")
            _require(
                isinstance(item, dict)
                and set(item) == {"reason"}
                and isinstance(item.get("reason"), str)
            )
            target_ids.add(target_id)
            requirements.extend((
                CriticalEvidenceRequirement(
                    f"operations[{index}].action", "shopping_list.delete", "explicit_action"
                ),
                CriticalEvidenceRequirement(
                    f"operations[{index}].targetId", target.id, "entity_id"
                ),
            ))
        return tuple(requirements)
    raise ShoppingPolicyViolation()


def _load_server_targets(db: Session, *, family_id: str, payload: dict[str, Any]) -> ShoppingServerTargets:
    ingredient_ids: set[str] = set()
    food_ids: set[str] = set()
    shopping_item_ids: set[str] = set()
    raw_items: list[Any] = []
    if isinstance(payload.get("items"), list):
        raw_items.extend(payload["items"])
    if isinstance(payload.get("operations"), list):
        for operation in payload["operations"]:
            if not isinstance(operation, dict):
                continue
            target_id = str(operation.get("targetId") or "")
            if target_id:
                shopping_item_ids.add(target_id)
            raw_items.append(operation.get("payload"))
    has_free_text_create = False
    has_set_done_true = False
    has_delete = False
    if isinstance(payload.get("operations"), list):
        for operation in payload["operations"]:
            if not isinstance(operation, dict):
                continue
            op_action = str(operation.get("action") or "")
            if op_action == "delete":
                has_delete = True
            elif (
                op_action == "set_done"
                and isinstance(operation.get("payload"), dict)
                and operation["payload"].get("done") is True
            ):
                has_set_done_true = True
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        ingredient_id = str(item.get("ingredient_id") or "")
        food_id = str(item.get("food_id") or "")
        if ingredient_id:
            ingredient_ids.add(ingredient_id)
        elif food_id:
            food_ids.add(food_id)
        elif not shopping_item_ids and item.get("title"):
            has_free_text_create = True
    shopping_items = list(db.scalars(select(ShoppingListItem).where(
        ShoppingListItem.family_id == family_id,
        ShoppingListItem.id.in_(shopping_item_ids),
    ))) if shopping_item_ids else []
    for shopping_item in shopping_items:
        if shopping_item.ingredient_id:
            ingredient_ids.add(shopping_item.ingredient_id)
        if shopping_item.food_id:
            food_ids.add(shopping_item.food_id)
    ingredients = list(db.scalars(select(Ingredient).where(
        Ingredient.family_id == family_id,
        Ingredient.id.in_(ingredient_ids),
        Ingredient.archived_at.is_(None),
    ))) if ingredient_ids else []
    foods = list(db.scalars(select(Food).where(
        Food.family_id == family_id,
        Food.id.in_(food_ids),
        Food.archived_at.is_(None),
    ))) if food_ids else []
    existing_catalog_names: set[str] = set()
    if has_free_text_create or has_set_done_true:
        existing_catalog_names.update(
            _normalize_catalog_name(name)
            for name in db.scalars(
                select(Ingredient.name).where(
                    Ingredient.family_id == family_id,
                    Ingredient.archived_at.is_(None),
                )
            )
            if isinstance(name, str) and name.strip()
        )
        # Food.type is String(32); bind plain strings so PyMySQL does not
        # serialize Enum instances as 'FoodType.PACKAGED' on production MySQL.
        existing_catalog_names.update(
            _normalize_catalog_name(name)
            for name in db.scalars(
                select(Food.name).where(
                    Food.family_id == family_id,
                    Food.archived_at.is_(None),
                    Food.type.in_(tuple(_READY_FOOD_TYPES)),
                )
            )
            if isinstance(name, str) and name.strip()
        )
    referenced_shopping_item_ids: set[str] = set()
    if has_delete and shopping_item_ids:
        referenced_shopping_item_ids.update(
            str(entity_id)
            for entity_id in db.scalars(
                select(InventoryOperationLine.entity_id)
                .join(
                    InventoryOperation,
                    InventoryOperation.id == InventoryOperationLine.operation_id,
                )
                .where(
                    InventoryOperation.family_id == family_id,
                    InventoryOperationLine.entity_type
                    == InventoryOperationEntityType.SHOPPING_LIST_ITEM,
                    InventoryOperationLine.entity_id.in_(shopping_item_ids),
                )
            )
            if entity_id
        )
    return ShoppingServerTargets(
        ingredients={item.id: item for item in ingredients},
        foods={item.id: item for item in foods},
        shopping_items={item.id: item for item in shopping_items},
        existing_catalog_names=frozenset(existing_catalog_names),
        referenced_shopping_item_ids=frozenset(referenced_shopping_item_ids),
    )


def _extract_create_items(payload: dict[str, Any]) -> list[dict[str, Any]] | None:
    if payload.get("schemaVersion") == "shopping_list.v1":
        items = payload.get("items")
        if isinstance(items, list) and items and all(isinstance(item, dict) for item in items):
            return list(items)
        return None
    if payload.get("schemaVersion") == "shopping_list_operation.v1":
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


def _create_item_is_already_satisfied(
    db: Session,
    *,
    family_id: str,
    item: dict[str, Any],
    targets: ShoppingServerTargets,
) -> bool:
    ingredient_id = str(item.get("ingredient_id") or "")
    if not ingredient_id:
        return False
    ingredient = targets.ingredients.get(ingredient_id)
    if (
        ingredient is None
        or ingredient.archived_at is not None
        or enum_value(ingredient.quantity_tracking_mode)
        != IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY.value
    ):
        return False
    snapshot = find_open_untracked_merge_candidate_snapshot(
        db,
        family_id=family_id,
        ingredient_id=ingredient.id,
    )
    if snapshot is None:
        return False
    _, existing_reason = snapshot
    incoming_reason = str(item.get("reason") or "").strip()
    return merge_shopping_reasons(existing_reason, incoming_reason) == existing_reason


class ShoppingSafeWritePolicy:
    key = "shopping_list.safe_write"
    version = "shopping_list.safe_write.v1"
    draft_types = frozenset({"shopping_list"})
    revert_adapter_key = "shopping_list.safe_write.v1"

    def matches(self, *, draft_type: str, payload: dict[str, Any]) -> bool:
        return draft_type == "shopping_list" and payload.get("draftType") == "shopping_list"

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
        if actions == {"update"}:
            return "field_patch"
        if actions == {"set_done"}:
            done_flags = {
                item.get("payload", {}).get("done")
                for item in operations
                if isinstance(item, dict) and isinstance(item.get("payload"), dict)
            }
            if done_flags == {False}:
                return "idempotent_set"
            return "entity_version"
        return "entity_version"

    def preload_targets(
        self,
        *,
        db: Session,
        family_id: str,
        payload: dict[str, Any],
    ) -> ShoppingServerTargets:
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
            if isinstance(preloaded_targets, ShoppingServerTargets)
            else _load_server_targets(db, family_id=family_id, payload=payload)
        )
        try:
            return shopping_critical_requirements(payload, targets)
        except ShoppingPolicyViolation:
            return ()

    def evaluate(self, context: AutoExecutionPolicyContext) -> ActionPolicyEvaluation:
        if not active_actor(context.db, family_id=context.family_id, actor_user_id=context.actor_user_id):
            return denied()
        targets = (
            context.preloaded_targets
            if isinstance(context.preloaded_targets, ShoppingServerTargets)
            else _load_server_targets(context.db, family_id=context.family_id, payload=context.payload)
        )
        try:
            requirements = shopping_critical_requirements(context.payload, targets)
        except ShoppingPolicyViolation as exc:
            return denied(exc.reason_code)
        if not requirements_verified(context, requirements):
            return denied("intent_evidence_missing")
        create_items = _extract_create_items(context.payload)
        if create_items is not None:
            satisfied = [
                _create_item_is_already_satisfied(
                    context.db,
                    family_id=context.family_id,
                    item=item,
                    targets=targets,
                )
                for item in create_items
            ]
            if any(satisfied) and not all(satisfied):
                return denied()
            return allowed(all_targets_satisfied=all(satisfied))
        operations = context.payload.get("operations")
        if not isinstance(operations, list):
            return allowed()
        action = str((operations[0] if operations else {}).get("action") or "")
        if action == "update":
            satisfied = [
                (
                    decimal_equal(targets.shopping_items[str(operation["targetId"])].quantity, operation["payload"].get("quantity"))
                    and targets.shopping_items[str(operation["targetId"])].unit == operation["payload"].get("unit")
                    and targets.shopping_items[str(operation["targetId"])].reason == operation["payload"].get("reason")
                )
                for operation in operations
            ]
            if any(satisfied) and not all(satisfied):
                return denied()
            return allowed(all_targets_satisfied=all(satisfied))
        if action == "set_done":
            target_done = bool((operations[0].get("payload") or {}).get("done"))
            satisfied = [
                bool(targets.shopping_items[str(operation["targetId"])].done) is target_done
                for operation in operations
            ]
            if any(satisfied) and not all(satisfied):
                return denied()
            return allowed(all_targets_satisfied=all(satisfied))
        if action == "delete":
            return allowed(all_targets_satisfied=False)
        return allowed()

    def lock_no_change_targets(self, context: AutoExecutionPolicyContext) -> bool:
        ingredient_ids: set[str] = set()
        food_ids: set[str] = set()
        shopping_item_ids: set[str] = set()
        raw_items: list[Any] = []
        items = context.payload.get("items")
        if isinstance(items, list):
            raw_items.extend(items)
        operations = context.payload.get("operations")
        if isinstance(operations, list):
            for operation in operations:
                if not isinstance(operation, dict):
                    return False
                if str(operation.get("action") or "") == "delete":
                    return False
                target_id = str(operation.get("targetId") or "").strip()
                if target_id:
                    shopping_item_ids.add(target_id)
                raw_items.append(operation.get("payload"))
        if shopping_item_ids:
            discovered_items = list(
                context.db.scalars(
                    select(ShoppingListItem)
                    .where(
                        ShoppingListItem.family_id == context.family_id,
                        ShoppingListItem.id.in_(tuple(sorted(shopping_item_ids))),
                    )
                    .order_by(ShoppingListItem.id.asc())
                )
            )
            for item in discovered_items:
                if item.ingredient_id:
                    ingredient_ids.add(item.ingredient_id)
                if item.food_id:
                    food_ids.add(item.food_id)
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            ingredient_id = str(item.get("ingredient_id") or "").strip()
            food_id = str(item.get("food_id") or "").strip()
            if ingredient_id:
                ingredient_ids.add(ingredient_id)
            if food_id:
                food_ids.add(food_id)
        if not shopping_item_ids:
            create_items = _extract_create_items(context.payload)
            if not create_items or food_ids or len(ingredient_ids) != len(create_items):
                return False
            sorted_ingredient_ids = tuple(sorted(ingredient_ids))
            try:
                locked_parents = lock_inventory_targets(
                    context.db,
                    family_id=context.family_id,
                    ingredient_ids=sorted_ingredient_ids,
                )
            except InventoryTargetNotFoundError:
                return False
            for ingredient_id in sorted_ingredient_ids:
                ingredient = locked_parents.ingredients.get(ingredient_id)
                if (
                    ingredient is None
                    or ingredient.archived_at is not None
                    or enum_value(ingredient.quantity_tracking_mode)
                    != IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY.value
                ):
                    return False
            candidate_ids_by_ingredient: dict[str, str] = {}
            for ingredient_id in sorted_ingredient_ids:
                candidate_id = find_open_untracked_merge_candidate_id(
                    context.db,
                    family_id=context.family_id,
                    ingredient_id=ingredient_id,
                )
                if candidate_id is None:
                    return False
                candidate_ids_by_ingredient[ingredient_id] = candidate_id
            unique_candidate_ids = tuple(sorted(set(candidate_ids_by_ingredient.values())))
            if len(unique_candidate_ids) != len(candidate_ids_by_ingredient):
                return False
            try:
                locked_items = lock_inventory_targets(
                    context.db,
                    family_id=context.family_id,
                    shopping_item_ids=unique_candidate_ids,
                ).shopping_items
            except InventoryTargetNotFoundError:
                return False
            incoming_reason_by_ingredient = {
                str(item.get("ingredient_id") or "").strip(): str(item.get("reason") or "").strip()
                for item in create_items
            }
            for ingredient_id, candidate_id in candidate_ids_by_ingredient.items():
                row = locked_items.get(candidate_id)
                incoming_reason = incoming_reason_by_ingredient.get(ingredient_id, "")
                if (
                    row is None
                    or row.done
                    or row.ingredient_id != ingredient_id
                    or row.food_id is not None
                    or row.quantity_mode != IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY
                    or merge_shopping_reasons(row.reason, incoming_reason) != row.reason
                ):
                    return False
            return True
        locked = lock_inventory_targets(
            context.db,
            family_id=context.family_id,
            ingredient_ids=tuple(sorted(ingredient_ids)),
            food_ids=tuple(sorted(food_ids)),
            shopping_item_ids=tuple(sorted(shopping_item_ids)),
        )
        return set(locked.shopping_items) == shopping_item_ids
