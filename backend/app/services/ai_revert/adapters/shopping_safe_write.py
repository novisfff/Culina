from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from app.core.enums import (
    ActivityAction,
    IngredientQuantityTrackingMode,
    InventoryOperationEntityType,
    InventoryOperationStatus,
)
from app.models.domain import InventoryOperation, InventoryOperationLine, ShoppingListItem
from app.services.activity import log_activity
from app.services.ai_revert.errors import (
    AIRevertAdapterVersionUnsupported,
    AIRevertDependencyExists,
    AIRevertTargetChanged,
)
from app.services.ai_revert.types import AIRevertContext, AIRevertResult
from app.services.inventory_operation_locking import InventoryTargetNotFoundError, lock_inventory_targets
from app.services.shopping_writes import (
    READY_LIKE_FOOD_TYPES,
    ShoppingWriteValidationError,
    find_open_untracked_merge_candidate_id,
    validate_shopping_quantity_and_unit,
)


_SAFE_FIELDS = {"quantity", "unit", "notes"}
_DELETE_SNAPSHOT_FIELDS = {
    "ingredient_id",
    "food_id",
    "title",
    "quantity",
    "unit",
    "quantity_mode",
    "display_label",
    "reason",
    "done",
    "created_by",
    "created_at",
}


def _parse_created_at(value: object) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise AIRevertAdapterVersionUnsupported()
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise AIRevertAdapterVersionUnsupported() from exc
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _validate_delete_snapshot(before: object) -> dict[str, Any]:
    if not isinstance(before, dict) or set(before) != _DELETE_SNAPSHOT_FIELDS:
        raise AIRevertAdapterVersionUnsupported()
    ingredient_id = before.get("ingredient_id")
    food_id = before.get("food_id")
    if ingredient_id is not None and (not isinstance(ingredient_id, str) or not ingredient_id.strip()):
        raise AIRevertAdapterVersionUnsupported()
    if food_id is not None and (not isinstance(food_id, str) or not food_id.strip()):
        raise AIRevertAdapterVersionUnsupported()
    if ingredient_id and food_id:
        raise AIRevertAdapterVersionUnsupported()
    title = before.get("title")
    unit = before.get("unit")
    reason = before.get("reason")
    display_label = before.get("display_label")
    created_by = before.get("created_by")
    if (
        not isinstance(title, str)
        or not title.strip()
        or not isinstance(unit, str)
        or not unit.strip()
        or not isinstance(reason, str)
        or (display_label is not None and not isinstance(display_label, str))
        or (created_by is not None and not isinstance(created_by, str))
        or before.get("done") is not False
    ):
        raise AIRevertAdapterVersionUnsupported()
    try:
        quantity_mode = IngredientQuantityTrackingMode(str(before.get("quantity_mode") or ""))
    except ValueError as exc:
        raise AIRevertAdapterVersionUnsupported() from exc
    quantity = _decimal(before.get("quantity"))
    if quantity <= 0:
        raise AIRevertAdapterVersionUnsupported()
    created_at = _parse_created_at(before.get("created_at"))
    return {
        "ingredient_id": ingredient_id,
        "food_id": food_id,
        "title": title,
        "quantity": quantity,
        "unit": unit,
        "quantity_mode": quantity_mode,
        "display_label": display_label,
        "reason": reason,
        "done": False,
        "created_by": created_by,
        "created_at": created_at,
    }


def _decimal(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise AIRevertAdapterVersionUnsupported()
    try:
        return Decimal(str(value))
    except Exception as exc:
        raise AIRevertAdapterVersionUnsupported() from exc


def _safe_values(record: object) -> tuple[Decimal, str, str]:
    if not isinstance(record, dict) or set(record) != _SAFE_FIELDS:
        raise AIRevertAdapterVersionUnsupported()
    if not isinstance(record.get("unit"), str) or not isinstance(record.get("notes"), str):
        raise AIRevertAdapterVersionUnsupported()
    return _decimal(record["quantity"]), record["unit"], record["notes"]


class ShoppingSafeWriteRevertAdapter:
    key = "shopping_list.safe_write.v1"
    schema_version = 1

    def revert(self, context: AIRevertContext) -> AIRevertResult:
        payload = context.operation.revert_context_json
        if (
            not isinstance(payload, dict)
            or set(payload) != {"schema_version", "mode", "items"}
            or type(payload.get("schema_version")) is not int
            or payload["schema_version"] != self.schema_version
            or payload.get("mode") not in {"add", "update", "restore", "complete", "delete"}
            or not isinstance(payload.get("items"), list)
            or not payload["items"]
        ):
            raise AIRevertAdapterVersionUnsupported()
        mode = payload["mode"]
        records: list[dict] = []
        for record in payload["items"]:
            if (
                not isinstance(record, dict)
                or set(record) != {"shopping_item_id", "before", "after", "after_row_version"}
                or not isinstance(record.get("shopping_item_id"), str)
                or not record["shopping_item_id"].strip()
                or type(record.get("after_row_version")) is not int
            ):
                raise AIRevertAdapterVersionUnsupported()
            records.append(record)
        item_ids = [record["shopping_item_id"] for record in records]
        if item_ids != sorted(set(item_ids)):
            raise AIRevertAdapterVersionUnsupported()

        if mode == "delete":
            return self._revert_delete(context, records=records, item_ids=item_ids)

        discovered = list(
            context.db.scalars(
                select(ShoppingListItem).where(
                    ShoppingListItem.family_id == context.family_id,
                    ShoppingListItem.id.in_(item_ids),
                )
            )
        )
        ingredient_ids = tuple(sorted({item.ingredient_id for item in discovered if item.ingredient_id}))
        food_ids = tuple(sorted({item.food_id for item in discovered if item.food_id}))
        try:
            locked = lock_inventory_targets(
                context.db,
                family_id=context.family_id,
                ingredient_ids=ingredient_ids,
                food_ids=food_ids,
                shopping_item_ids=item_ids,
            )
        except InventoryTargetNotFoundError as exc:
            raise AIRevertTargetChanged() from exc
        items = locked.shopping_items

        if mode == "add":
            delete_item_ids = [
                record["shopping_item_id"]
                for record in records
                if record["before"] is None
            ]
            used_ids = (
                set(
                    context.db.scalars(
                        select(InventoryOperationLine.entity_id)
                        .join(InventoryOperation, InventoryOperation.id == InventoryOperationLine.operation_id)
                        .where(
                            InventoryOperation.family_id == context.family_id,
                            InventoryOperation.status == InventoryOperationStatus.APPLIED,
                            InventoryOperationLine.entity_type == InventoryOperationEntityType.SHOPPING_LIST_ITEM,
                            InventoryOperationLine.entity_id.in_(delete_item_ids),
                        )
                    )
                )
                if delete_item_ids
                else set()
            )
            if used_ids:
                raise AIRevertDependencyExists()

        for record in records:
            item = items[record["shopping_item_id"]]
            if mode == "add":
                after = record["after"]
                if not isinstance(after, dict) or set(after) != _SAFE_FIELDS | {"done"}:
                    raise AIRevertAdapterVersionUnsupported()
                quantity, unit, notes = _safe_values({key: after[key] for key in _SAFE_FIELDS})
                if record["before"] is not None:
                    _safe_values(record["before"])
                if (
                    item.done
                    or int(item.row_version) != record["after_row_version"]
                    or Decimal(str(item.quantity)) != quantity
                    or item.unit != unit
                    or item.reason != notes
                    or after["done"] is not False
                ):
                    raise AIRevertTargetChanged()
            elif mode == "update":
                before = _safe_values(record["before"])
                after = _safe_values(record["after"])
                del before
                if (
                    int(item.row_version) != record["after_row_version"]
                    or Decimal(str(item.quantity)) != after[0]
                    or item.unit != after[1]
                    or item.reason != after[2]
                ):
                    raise AIRevertTargetChanged()
            elif mode == "complete":
                if record["before"] != {"done": False} or record["after"] != {"done": True}:
                    raise AIRevertAdapterVersionUnsupported()
                if (
                    int(item.row_version) != record["after_row_version"]
                    or not item.done
                    or item.ingredient_id is not None
                    or item.food_id is not None
                ):
                    raise AIRevertTargetChanged()
            else:
                if record["before"] != {"done": True} or record["after"] != {"done": False}:
                    raise AIRevertAdapterVersionUnsupported()
                if int(item.row_version) != record["after_row_version"] or item.done:
                    raise AIRevertTargetChanged()

        entities = tuple(
            {
                "id": record["shopping_item_id"],
                "label": items[record["shopping_item_id"]].title,
                "operation": "delete" if (mode == "add" and record["before"] is None) else "update",
            }
            for record in records
        )
        for record in records:
            item = items[record["shopping_item_id"]]
            if mode == "add" and record["before"] is None:
                context.db.delete(item)
            elif mode in {"add", "update"}:
                before = _safe_values(record["before"])
                item.quantity, item.unit, item.reason = before
                item.updated_by = context.actor_user_id
            elif mode == "complete":
                item.done = False
                item.updated_by = context.actor_user_id
            else:
                item.done = True
                item.updated_by = context.actor_user_id
            log_activity(
                context.db,
                family_id=context.family_id,
                actor_id=context.actor_user_id,
                action=ActivityAction.UPDATE,
                entity_type="ShoppingListItem",
                entity_id=item.id,
                summary="撤销 AI 购物清单变更",
            )
        context.db.flush()
        return AIRevertResult(
            result_json={"restored": True, "count": len(records)},
            entities=entities,
            cache_scopes=("shopping_list", "ai_conversation"),
        )

    def _revert_delete(
        self,
        context: AIRevertContext,
        *,
        records: list[dict],
        item_ids: list[str],
    ) -> AIRevertResult:
        parsed_records: list[tuple[str, dict[str, Any]]] = []
        for record in records:
            if record["after"] is not None or record["after_row_version"] != 0:
                raise AIRevertAdapterVersionUnsupported()
            parsed_records.append((record["shopping_item_id"], _validate_delete_snapshot(record["before"])))

        ingredient_ids = tuple(
            sorted({snap["ingredient_id"] for _, snap in parsed_records if snap["ingredient_id"]})
        )
        food_ids = tuple(
            sorted({snap["food_id"] for _, snap in parsed_records if snap["food_id"]})
        )
        locked_ingredients: dict[str, Any] = {}
        locked_foods: dict[str, Any] = {}
        if ingredient_ids or food_ids:
            try:
                locked = lock_inventory_targets(
                    context.db,
                    family_id=context.family_id,
                    ingredient_ids=ingredient_ids,
                    food_ids=food_ids,
                )
            except InventoryTargetNotFoundError as exc:
                raise AIRevertTargetChanged() from exc
            locked_ingredients = locked.ingredients
            locked_foods = locked.foods

        existing_ids = list(
            context.db.scalars(
                select(ShoppingListItem.id)
                .with_hint(ShoppingListItem, "FORCE INDEX (PRIMARY)", "mysql")
                .where(ShoppingListItem.id.in_(item_ids))
                .order_by(ShoppingListItem.id.asc())
                .with_for_update()
            )
        )
        if existing_ids:
            raise AIRevertTargetChanged()

        seen_untracked_ingredients: set[str] = set()
        for _, snap in parsed_records:
            ingredient_id = snap["ingredient_id"]
            food_id = snap["food_id"]
            quantity_mode: IngredientQuantityTrackingMode = snap["quantity_mode"]
            if ingredient_id is not None:
                ingredient = locked_ingredients.get(ingredient_id)
                if ingredient is None or ingredient.archived_at is not None:
                    raise AIRevertTargetChanged()
                if ingredient.quantity_tracking_mode != quantity_mode:
                    raise AIRevertTargetChanged()
                if quantity_mode == IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY:
                    if ingredient_id in seen_untracked_ingredients:
                        raise AIRevertTargetChanged()
                    seen_untracked_ingredients.add(ingredient_id)
                    if (
                        find_open_untracked_merge_candidate_id(
                            context.db,
                            family_id=context.family_id,
                            ingredient_id=ingredient_id,
                        )
                        is not None
                    ):
                        raise AIRevertTargetChanged()
                else:
                    try:
                        validate_shopping_quantity_and_unit(
                            ingredient=ingredient,
                            food=None,
                            quantity=snap["quantity"],
                            unit=snap["unit"],
                            quantity_mode=quantity_mode,
                        )
                    except ShoppingWriteValidationError as exc:
                        raise AIRevertTargetChanged() from exc
            elif food_id is not None:
                food = locked_foods.get(food_id)
                food_type = food.type.value if (food is not None and hasattr(food.type, "value")) else (str(food.type) if food is not None else "")
                if (
                    food is None
                    or food.archived_at is not None
                    or food_type not in READY_LIKE_FOOD_TYPES
                    or quantity_mode != IngredientQuantityTrackingMode.TRACK_QUANTITY
                ):
                    raise AIRevertTargetChanged()
                try:
                    validate_shopping_quantity_and_unit(
                        ingredient=None,
                        food=food,
                        quantity=snap["quantity"],
                        unit=snap["unit"],
                        quantity_mode=quantity_mode,
                    )
                except ShoppingWriteValidationError as exc:
                    raise AIRevertTargetChanged() from exc
            else:
                if quantity_mode != IngredientQuantityTrackingMode.TRACK_QUANTITY:
                    raise AIRevertTargetChanged()
                try:
                    validate_shopping_quantity_and_unit(
                        ingredient=None,
                        food=None,
                        quantity=snap["quantity"],
                        unit=snap["unit"],
                        quantity_mode=quantity_mode,
                    )
                except ShoppingWriteValidationError as exc:
                    raise AIRevertTargetChanged() from exc

        entities = tuple(
            {
                "id": item_id,
                "label": snap["title"],
                "operation": "create",
            }
            for item_id, snap in parsed_records
        )
        for item_id, snap in parsed_records:
            restored_title = snap["title"]
            if snap["ingredient_id"] is not None:
                restored_title = locked_ingredients[snap["ingredient_id"]].name
            elif snap["food_id"] is not None:
                restored_title = locked_foods[snap["food_id"]].name
            restored = ShoppingListItem(
                id=item_id,
                family_id=context.family_id,
                ingredient_id=snap["ingredient_id"],
                food_id=snap["food_id"],
                title=restored_title,
                quantity=snap["quantity"],
                unit=snap["unit"],
                quantity_mode=snap["quantity_mode"],
                display_label=snap["display_label"],
                reason=snap["reason"],
                done=False,
                created_by=snap["created_by"] or context.actor_user_id,
                updated_by=context.actor_user_id,
            )
            if snap["created_at"] is not None:
                restored.created_at = snap["created_at"]
            context.db.add(restored)
            log_activity(
                context.db,
                family_id=context.family_id,
                actor_id=context.actor_user_id,
                action=ActivityAction.CREATE,
                entity_type="ShoppingListItem",
                entity_id=item_id,
                summary="撤销 AI 购物清单删除",
            )
        context.db.flush()
        return AIRevertResult(
            result_json={"restored": True, "count": len(parsed_records)},
            entities=entities,
            cache_scopes=("shopping_list", "ai_conversation"),
        )
