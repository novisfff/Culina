from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.enums import (
    ActivityAction,
    ActivityHighlightKind,
    InventoryOperationChangeType,
    InventoryOperationEntityType,
    InventoryOperationStatus,
    InventoryOperationType,
    UserRole,
)
from app.core.utils import create_id, utcnow
from app.models.domain import (
    Food,
    Ingredient,
    IngredientInventoryState,
    InventoryItem,
    InventoryOperation,
    InventoryOperationLine,
    ShoppingListItem,
    User,
)
from app.repos.inventory_operations import (
    claim_inventory_operation,
    get_family_operation_with_lines,
    list_family_operations,
)
from app.schemas.inventory_operations import (
    SNAPSHOT_SCHEMA_VERSION,
    InventoryOperationDetailOut,
    InventoryOperationDisplaySummary,
    InventoryOperationLineDisplayOut,
    InventoryOperationResult,
    InventoryOperationSummaryOut,
)
from app.services.activity import ActivityHighlight, log_activity
from app.services.inventory_operation_locking import InventoryTargetNotFoundError, lock_inventory_targets
from app.services.inventory_versions import (
    InventoryConflictError,
    bump_food_collection,
    bump_ingredient_collection,
)
from app.services.media import replace_media_assets
from app.services.revert_window import DOMAIN_REVERT_WINDOW
from app.services.search.indexing import delete_search_document
from app.services.search.jobs import enqueue_search_index_job


class InventoryOperationNotFoundError(LookupError):
    """Family-safe missing operation."""


class InventoryOperationPermissionError(PermissionError):
    """Same-family permission denial (e.g. Member reverting another member)."""


def _enum_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    return value


def _decimal_string(value: Decimal | None) -> str | None:
    if value is None:
        return None
    normalized = format(value.normalize(), "f")
    if "." in normalized:
        normalized = normalized.rstrip("0").rstrip(".")
    if normalized in {"", "-0"}:
        return "0"
    return normalized


def _date_value(value: date | datetime | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return value.isoformat()


def _parse_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _parse_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    text = str(value)
    if "T" in text:
        return datetime.fromisoformat(text).date()
    return date.fromisoformat(text)


def _parse_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
    text = str(value)
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _as_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _normalize_for_hash(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return _normalize_for_hash(value.model_dump(mode="python"))
    if isinstance(value, dict):
        return {str(key): _normalize_for_hash(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize_for_hash(item) for item in value]
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return _decimal_string(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return value


def canonical_request_hash(payload: Any) -> str:
    """SHA-256 of a stable JSON encoding of the business payload."""
    normalized = _normalize_for_hash(payload)
    canonical = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def snapshot_ingredient_collection_guard(ingredient: Ingredient) -> dict[str, object]:
    return {
        "id": ingredient.id,
        "family_id": ingredient.family_id,
        "quantity_tracking_mode": _enum_value(ingredient.quantity_tracking_mode),
        "row_version": int(ingredient.row_version),
    }


def snapshot_inventory_item(item: InventoryItem) -> dict[str, object]:
    return {
        "id": item.id,
        "family_id": item.family_id,
        "target_type": item.target_type,
        "ingredient_id": item.ingredient_id,
        "food_id": item.food_id,
        "quantity": _decimal_string(item.quantity),
        "consumed_quantity": _decimal_string(item.consumed_quantity),
        "disposed_quantity": _decimal_string(item.disposed_quantity),
        "unit": item.unit,
        "entered_quantity": _decimal_string(item.entered_quantity),
        "entered_unit": item.entered_unit,
        "status": _enum_value(item.status),
        "purchase_date": _date_value(item.purchase_date),
        "expiry_date": _date_value(item.expiry_date),
        "storage_location": item.storage_location,
        "notes": item.notes,
        "low_stock_threshold": _decimal_string(item.low_stock_threshold),
        "expiry_alert_snoozed_until": _date_value(item.expiry_alert_snoozed_until),
        "expiry_reviewed_at": _date_value(item.expiry_reviewed_at),
        "expiry_reviewed_by": item.expiry_reviewed_by,
        "last_confirmed_at": _date_value(item.last_confirmed_at),
        "last_confirmed_by": item.last_confirmed_by,
        "last_confirmation_source": _enum_value(item.last_confirmation_source),
        "row_version": int(item.row_version),
    }


def snapshot_inventory_state(state: IngredientInventoryState) -> dict[str, object]:
    return {
        "id": state.id,
        "family_id": state.family_id,
        "ingredient_id": state.ingredient_id,
        "availability_level": _enum_value(state.availability_level),
        "inventory_status": _enum_value(state.inventory_status),
        "purchase_date": _date_value(state.purchase_date),
        "expiry_date": _date_value(state.expiry_date),
        "storage_location": state.storage_location,
        "notes": state.notes,
        "expiry_alert_snoozed_until": _date_value(state.expiry_alert_snoozed_until),
        "expiry_reviewed_at": _date_value(state.expiry_reviewed_at),
        "expiry_reviewed_by": state.expiry_reviewed_by,
        "last_confirmed_at": _date_value(state.last_confirmed_at),
        "last_confirmed_by": state.last_confirmed_by,
        "last_confirmation_source": _enum_value(state.last_confirmation_source),
        "row_version": int(state.row_version),
    }


def snapshot_food_inventory(food: Food) -> dict[str, object]:
    return {
        "id": food.id,
        "family_id": food.family_id,
        "default_unit": food.default_unit,
        "default_storage": food.default_storage,
        "row_version": int(food.row_version),
    }


def snapshot_shopping_item(item: ShoppingListItem) -> dict[str, object]:
    return {
        "id": item.id,
        "family_id": item.family_id,
        "ingredient_id": item.ingredient_id,
        "food_id": item.food_id,
        "title": item.title,
        "quantity": _decimal_string(item.quantity),
        "unit": item.unit,
        "quantity_mode": _enum_value(item.quantity_mode),
        "display_label": item.display_label,
        "reason": item.reason,
        "done": bool(item.done),
        "row_version": int(item.row_version),
    }


def start_operation(
    db: Session,
    *,
    family_id: str,
    actor_id: str,
    operation_type: InventoryOperationType,
    client_request_id: str,
    request_hash: str,
    summary: InventoryOperationDisplaySummary,
) -> InventoryOperation:
    """Create and flush an applied operation window without committing."""
    operation, _created = claim_inventory_operation(
        db,
        family_id=family_id,
        actor_id=actor_id,
        operation_type=operation_type,
        client_request_id=client_request_id,
        request_hash=request_hash,
        summary=summary,
    )
    if operation.applied_at is None:
        operation.applied_at = utcnow()
    if operation.revertible_until is None:
        operation.revertible_until = operation.applied_at + DOMAIN_REVERT_WINDOW
    if operation.status is None:
        operation.status = InventoryOperationStatus.APPLIED
    if not operation.summary_json:
        operation.summary_json = summary.model_dump(mode="json")
    db.flush()
    return operation


def record_operation_line(
    db: Session,
    *,
    operation: InventoryOperation,
    sequence: int,
    entity_type: InventoryOperationEntityType,
    entity_id: str,
    change_type: InventoryOperationChangeType,
    before_snapshot: dict[str, object] | None,
    after_snapshot: dict[str, object] | None,
    before_row_version: int | None,
    after_row_version: int | None,
    change_metadata: dict[str, object] | None = None,
) -> InventoryOperationLine:
    line = InventoryOperationLine(
        id=create_id("inventory-operation-line"),
        operation_id=operation.id,
        sequence=sequence,
        entity_type=entity_type,
        entity_id=entity_id,
        change_type=change_type,
        before_snapshot=before_snapshot,
        after_snapshot=after_snapshot,
        before_row_version=before_row_version,
        after_row_version=after_row_version,
        change_metadata=change_metadata,
        snapshot_schema_version=SNAPSHOT_SCHEMA_VERSION,
    )
    db.add(line)
    return line


def record_ingredient_collection_guard(
    db: Session,
    *,
    operation: InventoryOperation,
    sequence: int,
    ingredient: Ingredient,
    before_row_version: int,
    after_row_version: int,
) -> InventoryOperationLine:
    """Record exactly one parent collection-version guard for an Ingredient."""
    before_snapshot = {
        "id": ingredient.id,
        "family_id": ingredient.family_id,
        "quantity_tracking_mode": _enum_value(ingredient.quantity_tracking_mode),
        "row_version": int(before_row_version),
    }
    after_snapshot = {
        "id": ingredient.id,
        "family_id": ingredient.family_id,
        "quantity_tracking_mode": _enum_value(ingredient.quantity_tracking_mode),
        "row_version": int(after_row_version),
    }
    return record_operation_line(
        db,
        operation=operation,
        sequence=sequence,
        entity_type=InventoryOperationEntityType.INGREDIENT,
        entity_id=ingredient.id,
        change_type=InventoryOperationChangeType.UPDATE,
        before_snapshot=before_snapshot,
        after_snapshot=after_snapshot,
        before_row_version=before_row_version,
        after_row_version=after_row_version,
        change_metadata={"role": "collection_version_guard"},
    )


def record_food_collection_guard(
    db: Session,
    *,
    operation: InventoryOperation,
    sequence: int,
    food: Food,
    before_row_version: int,
    after_row_version: int,
    extra_metadata: dict[str, object] | None = None,
) -> InventoryOperationLine:
    """Record exactly one parent collection-version guard for a Food."""
    before_snapshot = {
        "id": food.id,
        "family_id": food.family_id,
        "row_version": int(before_row_version),
    }
    after_snapshot = {
        "id": food.id,
        "family_id": food.family_id,
        "row_version": int(after_row_version),
    }
    metadata: dict[str, object] = {"role": "collection_version_guard"}
    if extra_metadata:
        metadata.update(extra_metadata)
    return record_operation_line(
        db,
        operation=operation,
        sequence=sequence,
        entity_type=InventoryOperationEntityType.FOOD,
        entity_id=food.id,
        change_type=InventoryOperationChangeType.UPDATE,
        before_snapshot=before_snapshot,
        after_snapshot=after_snapshot,
        before_row_version=before_row_version,
        after_row_version=after_row_version,
        change_metadata=metadata,
    )


_OPERATION_DEFAULT_TITLES: dict[InventoryOperationType, str] = {
    InventoryOperationType.RECONCILIATION: "完成了一次库存盘点",
    InventoryOperationType.SHOPPING_INTAKE: "登记了本次购买",
    InventoryOperationType.CONSUME: "消耗库存",
    InventoryOperationType.DISPOSE: "销毁库存",
    InventoryOperationType.BATCH_CREATE: "新增库存批次",
    InventoryOperationType.RESTOCK: "补充食物库存",
    InventoryOperationType.EXPIRY_ADJUST: "更正到期日",
    InventoryOperationType.ADJUSTMENT: "库存变更",
    InventoryOperationType.RECIPE_COOK: "做菜扣减库存",
}


def _default_operation_title(operation_type: InventoryOperationType | str) -> str:
    try:
        resolved = (
            operation_type
            if isinstance(operation_type, InventoryOperationType)
            else InventoryOperationType(str(operation_type))
        )
    except ValueError:
        return "库存操作"
    return _OPERATION_DEFAULT_TITLES.get(resolved, "库存操作")


def _summary_from_operation(operation: InventoryOperation) -> InventoryOperationDisplaySummary:
    summary_data = operation.summary_json or {}
    return InventoryOperationDisplaySummary(
        title=str(summary_data.get("title") or _default_operation_title(operation.operation_type)),
        description=str(summary_data.get("description") or ""),
        confirmed_count=int(summary_data.get("confirmed_count") or 0),
        adjusted_count=int(summary_data.get("adjusted_count") or 0),
        completed_count=int(summary_data.get("completed_count") or 0),
        partial_count=int(summary_data.get("partial_count") or 0),
    )


def operation_has_retired_legacy_food_stock_line(
    lines: Iterable[InventoryOperationLine] | None,
) -> bool:
    """Return True when an operation contains a retired pre-M2-03 non-guard FOOD update line."""
    if not lines:
        return False
    return any(
        line.entity_type == InventoryOperationEntityType.FOOD
        and not _is_collection_guard(line)
        and line.change_type != InventoryOperationChangeType.CREATE
        for line in lines
    )


def _is_noop_operation(operation: InventoryOperation) -> bool:
    summary_data = operation.summary_json or {}
    if not isinstance(summary_data, dict):
        return False
    result_payload = summary_data.get("result_payload")
    return isinstance(result_payload, dict) and bool(result_payload.get("noop"))


def compute_can_revert(
    operation: InventoryOperation,
    *,
    user_id: str,
    user_role: UserRole,
    now: datetime,
    has_retired_legacy_food_stock: bool = False,
) -> bool:
    """Whether the requesting member may currently request a whole-operation revert."""
    if operation.status != InventoryOperationStatus.APPLIED:
        return False
    if operation.operation_type == InventoryOperationType.RECIPE_COOK:
        return False
    if has_retired_legacy_food_stock or _is_noop_operation(operation):
        return False
    deadline = _as_aware(operation.revertible_until)
    current = _as_aware(now) or now
    if deadline is None or current > deadline:
        return False
    if operation.actor_id == user_id:
        return True
    return user_role == UserRole.OWNER


def _actor_display_names(db: Session, actor_ids: set[str]) -> dict[str, str]:
    if not actor_ids:
        return {}
    users = list(db.scalars(select(User).where(User.id.in_(sorted(actor_ids)))))
    return {user.id: (user.display_name or user.username or "家庭成员") for user in users}


def _is_collection_guard(line: InventoryOperationLine) -> bool:
    metadata = line.change_metadata or {}
    return (
        line.entity_type
        in {InventoryOperationEntityType.INGREDIENT, InventoryOperationEntityType.FOOD}
        and metadata.get("role") == "collection_version_guard"
    )


def _line_title(line: InventoryOperationLine, labels: dict[str, str]) -> str:
    entity_type = line.entity_type
    entity_id = line.entity_id
    if entity_type == InventoryOperationEntityType.INVENTORY_ITEM:
        return labels.get(entity_id) or labels.get(f"item:{entity_id}") or "库存批次"
    if entity_type == InventoryOperationEntityType.NON_TRACKED_INGREDIENT_STATE:
        return labels.get(entity_id) or labels.get(f"state:{entity_id}") or "食材状态"
    if entity_type == InventoryOperationEntityType.FOOD:
        return labels.get(entity_id) or labels.get(f"food:{entity_id}") or "成品库存"
    if entity_type == InventoryOperationEntityType.SHOPPING_LIST_ITEM:
        return labels.get(entity_id) or labels.get(f"shopping:{entity_id}") or "采购项"
    if entity_type == InventoryOperationEntityType.INGREDIENT:
        return labels.get(entity_id) or labels.get(f"ingredient:{entity_id}") or "食材"
    return "库存变化"


def _format_qty(value: Any, unit: Any = None) -> str:
    qty = _decimal_string(_parse_decimal(value)) if value is not None else None
    unit_text = str(unit or "").strip()
    if qty is None:
        return unit_text or "—"
    if unit_text:
        return f"{qty}{unit_text}"
    return qty


def _line_description(line: InventoryOperationLine) -> str:
    change = line.change_type
    before = line.before_snapshot or {}
    after = line.after_snapshot or {}
    metadata = line.change_metadata or {}

    if line.entity_type == InventoryOperationEntityType.INVENTORY_ITEM:
        if change == InventoryOperationChangeType.CREATE:
            return f"新增批次 {_format_qty(after.get('quantity'), after.get('unit'))}"
        if change == InventoryOperationChangeType.DELETE:
            return "删除批次"
        unit = after.get("unit") or before.get("unit")
        before_qty = _format_qty(before.get("quantity"), before.get("unit") or after.get("unit"))
        after_qty = _format_qty(after.get("quantity"), after.get("unit") or before.get("unit"))
        if before_qty != after_qty:
            return f"数量从 {before_qty} 调整为 {after_qty}"
        before_consumed = _parse_decimal(before.get("consumed_quantity")) or Decimal("0")
        after_consumed = _parse_decimal(after.get("consumed_quantity")) or Decimal("0")
        before_disposed = _parse_decimal(before.get("disposed_quantity")) or Decimal("0")
        after_disposed = _parse_decimal(after.get("disposed_quantity")) or Decimal("0")
        consumed_delta = after_consumed - before_consumed
        disposed_delta = after_disposed - before_disposed
        after_total = _parse_decimal(after.get("quantity"))
        after_remaining = (
            max(Decimal("0"), after_total - after_consumed - after_disposed)
            if after_total is not None
            else None
        )
        if consumed_delta > 0 and disposed_delta > 0:
            return (
                f"消耗 {_format_qty(consumed_delta, unit)}、销毁 {_format_qty(disposed_delta, unit)}，"
                f"剩余 {_format_qty(after_remaining, unit)}"
            )
        if consumed_delta > 0:
            return f"消耗 {_format_qty(consumed_delta, unit)}，剩余 {_format_qty(after_remaining, unit)}"
        if disposed_delta > 0:
            return f"销毁 {_format_qty(disposed_delta, unit)}，剩余 {_format_qty(after_remaining, unit)}"
        before_expiry = before.get("expiry_date")
        after_expiry = after.get("expiry_date")
        if before_expiry != after_expiry:
            return f"到期日从 {before_expiry or '未设置'} 更正为 {after_expiry or '未设置'}"
        action = metadata.get("action")
        if action == "confirm_all" or action == "confirm_observed":
            return "确认批次仍在"
        if action == "set_absent":
            return "清零批次"
        return "更新批次信息"

    if line.entity_type == InventoryOperationEntityType.NON_TRACKED_INGREDIENT_STATE:
        if change == InventoryOperationChangeType.CREATE:
            level = after.get("availability_level") or "present_unknown"
            return f"记录状态为 {level}"
        if change == InventoryOperationChangeType.DELETE:
            return "删除食材状态"
        before_level = before.get("availability_level")
        after_level = after.get("availability_level")
        if before_level != after_level:
            return f"状态从 {before_level} 调整为 {after_level}"
        return "更新食材状态"

    if line.entity_type == InventoryOperationEntityType.FOOD:
        if change == InventoryOperationChangeType.CREATE:
            return f"新增成品库存 {_format_qty(after.get('stock_quantity'), after.get('stock_unit'))}"
        if change == InventoryOperationChangeType.DELETE:
            return "删除成品库存"
        before_qty = _format_qty(before.get("stock_quantity"), before.get("stock_unit") or after.get("stock_unit"))
        after_qty = _format_qty(after.get("stock_quantity"), after.get("stock_unit") or before.get("stock_unit"))
        if before_qty != after_qty:
            return f"成品库存从 {before_qty} 调整为 {after_qty}"
        action = metadata.get("action")
        if action == "confirm":
            return "确认成品库存"
        return "更新成品库存"

    if line.entity_type == InventoryOperationEntityType.SHOPPING_LIST_ITEM:
        result = metadata.get("result")
        if result == "partial":
            remaining = metadata.get("remaining_planned_quantity")
            if remaining is not None:
                return f"部分买到，剩余计划 {remaining}"
            return "部分买到"
        if result == "completed_without_inventory":
            return "仅标记完成，未入库"
        if result in {"completed", "stocked"}:
            return "采购完成并入库" if result == "stocked" else "采购完成"
        if change == InventoryOperationChangeType.UPDATE:
            if bool(before.get("done")) != bool(after.get("done")):
                return "更新采购完成状态"
            return "更新采购项"
        return "更新采购项"

    return "库存变化"


def _resolve_display_labels(
    db: Session,
    lines: list[InventoryOperationLine],
    *,
    family_id: str,
) -> dict[str, str]:
    ingredient_ids: set[str] = set()
    food_ids: set[str] = set()
    item_ids: set[str] = set()
    state_ids: set[str] = set()
    shopping_ids: set[str] = set()
    labels: dict[str, str] = {}

    item_parent_refs: dict[str, tuple[str | None, str | None]] = {}
    for line in lines:
        if _is_collection_guard(line):
            continue
        snapshot = line.after_snapshot or line.before_snapshot or {}
        if line.entity_type == InventoryOperationEntityType.INVENTORY_ITEM:
            item_ids.add(line.entity_id)
            ingredient_id = snapshot.get("ingredient_id")
            food_id = snapshot.get("food_id")
            if isinstance(ingredient_id, str) and ingredient_id:
                ingredient_ids.add(ingredient_id)
            if isinstance(food_id, str) and food_id:
                food_ids.add(food_id)
            item_parent_refs[line.entity_id] = (
                ingredient_id if isinstance(ingredient_id, str) and ingredient_id else None,
                food_id if isinstance(food_id, str) and food_id else None,
            )
        elif line.entity_type == InventoryOperationEntityType.NON_TRACKED_INGREDIENT_STATE:
            state_ids.add(line.entity_id)
            ingredient_id = snapshot.get("ingredient_id")
            if isinstance(ingredient_id, str):
                ingredient_ids.add(ingredient_id)
        elif line.entity_type == InventoryOperationEntityType.FOOD:
            food_ids.add(line.entity_id)
        elif line.entity_type == InventoryOperationEntityType.SHOPPING_LIST_ITEM:
            shopping_ids.add(line.entity_id)
            title = snapshot.get("title")
            if isinstance(title, str) and title.strip():
                labels[line.entity_id] = title.strip()
        elif line.entity_type == InventoryOperationEntityType.INGREDIENT:
            ingredient_ids.add(line.entity_id)

    if ingredient_ids:
        for ingredient in db.scalars(
            select(Ingredient).where(
                Ingredient.family_id == family_id,
                Ingredient.id.in_(sorted(ingredient_ids)),
            )
        ):
            labels[ingredient.id] = ingredient.name
            labels[f"ingredient:{ingredient.id}"] = ingredient.name
    if food_ids:
        for food in db.scalars(
            select(Food).where(
                Food.family_id == family_id,
                Food.id.in_(sorted(food_ids)),
            )
        ):
            labels[food.id] = food.name
            labels[f"food:{food.id}"] = food.name
    if item_ids:
        for item in db.scalars(
            select(InventoryItem)
            .where(
                InventoryItem.family_id == family_id,
                InventoryItem.id.in_(sorted(item_ids)),
            )
            .options(selectinload(InventoryItem.ingredient), selectinload(InventoryItem.food))
        ):
            if item.food is not None and item.food.family_id == family_id:
                name = item.food.name
            elif item.ingredient is not None and item.ingredient.family_id == family_id:
                name = item.ingredient.name
            else:
                name = "库存批次"
            labels[item.id] = name
            labels[f"item:{item.id}"] = name
        # Populate labels for created-then-reverted (deleted) batches via their snapshot parent refs.
        for item_id, (ingredient_id, food_id) in item_parent_refs.items():
            if item_id in labels:
                continue
            fallback_name = (
                labels.get(f"food:{food_id}")
                if food_id
                else labels.get(f"ingredient:{ingredient_id}")
                if ingredient_id
                else None
            )
            if fallback_name:
                labels[item_id] = fallback_name
                labels[f"item:{item_id}"] = fallback_name
    if state_ids:
        for state in db.scalars(
            select(IngredientInventoryState)
            .where(
                IngredientInventoryState.family_id == family_id,
                IngredientInventoryState.id.in_(sorted(state_ids)),
            )
            .options(selectinload(IngredientInventoryState.ingredient))
        ):
            name = (
                state.ingredient.name
                if state.ingredient is not None and state.ingredient.family_id == family_id
                else "食材状态"
            )
            labels[state.id] = name
            labels[f"state:{state.id}"] = name
    if shopping_ids:
        for shopping in db.scalars(
            select(ShoppingListItem).where(
                ShoppingListItem.family_id == family_id,
                ShoppingListItem.id.in_(sorted(shopping_ids)),
            )
        ):
            labels[shopping.id] = shopping.title
            labels[f"shopping:{shopping.id}"] = shopping.title
    return labels


def _display_lines(
    db: Session,
    lines: list[InventoryOperationLine],
    *,
    family_id: str,
) -> list[InventoryOperationLineDisplayOut]:
    visible = [line for line in lines if not _is_collection_guard(line)]
    labels = _resolve_display_labels(db, visible, family_id=family_id)
    ordered = sorted(visible, key=lambda item: item.sequence)
    return [
        InventoryOperationLineDisplayOut(
            sequence=line.sequence,
            entity_type=line.entity_type,
            change_type=line.change_type,
            title=_line_title(line, labels),
            description=_line_description(line),
        )
        for line in ordered
    ]


def _serialize_summary(
    operation: InventoryOperation,
    *,
    actor_display_name: str,
    user_id: str,
    user_role: UserRole,
    now: datetime,
    has_retired_legacy_food_stock: bool = False,
) -> InventoryOperationSummaryOut:
    return InventoryOperationSummaryOut(
        operation_id=operation.id,
        operation_type=operation.operation_type,
        status=operation.status,
        applied_at=_as_aware(operation.applied_at) or operation.applied_at,
        revertible_until=_as_aware(operation.revertible_until) or operation.revertible_until,
        can_revert=compute_can_revert(
            operation,
            user_id=user_id,
            user_role=user_role,
            now=now,
            has_retired_legacy_food_stock=has_retired_legacy_food_stock,
        ),
        summary=_summary_from_operation(operation),
        actor_display_name=actor_display_name,
    )


def _serialize_result(
    operation: InventoryOperation,
    *,
    user_id: str,
    user_role: UserRole,
    now: datetime,
    has_retired_legacy_food_stock: bool = False,
) -> InventoryOperationResult:
    return InventoryOperationResult(
        operation_id=operation.id,
        operation_type=operation.operation_type,
        status=operation.status,
        applied_at=_as_aware(operation.applied_at) or operation.applied_at,
        revertible_until=_as_aware(operation.revertible_until) or operation.revertible_until,
        can_revert=compute_can_revert(
            operation,
            user_id=user_id,
            user_role=user_role,
            now=now,
            has_retired_legacy_food_stock=has_retired_legacy_food_stock,
        ),
        summary=_summary_from_operation(operation),
    )


def serialize_inventory_operation_result(
    operation: InventoryOperation,
    *,
    user_id: str,
    user_role: UserRole,
    now: datetime,
    has_retired_legacy_food_stock: bool = False,
) -> InventoryOperationResult:
    """Serialize an already-loaded InventoryOperation into InventoryOperationResult."""
    return _serialize_result(
        operation,
        user_id=user_id,
        user_role=user_role,
        now=now,
        has_retired_legacy_food_stock=has_retired_legacy_food_stock,
    )


def list_inventory_operations(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    user_role: UserRole,
    now: datetime,
    limit: int = 20,
) -> list[InventoryOperationSummaryOut]:
    if limit < 1 or limit > 50:
        raise ValueError("limit 必须在 1 到 50 之间")
    raw_operations = list_family_operations(db, family_id=family_id, limit=min(100, limit * 2))
    operations = [op for op in raw_operations if not _is_noop_operation(op)][:limit]
    names = _actor_display_names(db, {operation.actor_id for operation in operations})
    retired_op_ids: set[str] = set()
    op_ids = [operation.id for operation in operations]
    if op_ids:
        food_lines = list(
            db.scalars(
                select(InventoryOperationLine).where(
                    InventoryOperationLine.operation_id.in_(op_ids),
                    InventoryOperationLine.entity_type == InventoryOperationEntityType.FOOD,
                    InventoryOperationLine.change_type != InventoryOperationChangeType.CREATE,
                )
            )
        )
        for line in food_lines:
            if not _is_collection_guard(line):
                retired_op_ids.add(line.operation_id)
    return [
        _serialize_summary(
            operation,
            actor_display_name=names.get(operation.actor_id, "家庭成员"),
            user_id=user_id,
            user_role=user_role,
            now=now,
            has_retired_legacy_food_stock=operation.id in retired_op_ids,
        )
        for operation in operations
    ]


def get_inventory_operation_detail(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    user_role: UserRole,
    operation_id: str,
    now: datetime,
) -> InventoryOperationDetailOut:
    operation = get_family_operation_with_lines(
        db,
        family_id=family_id,
        operation_id=operation_id,
        for_update=False,
    )
    if operation is None:
        raise InventoryOperationNotFoundError("库存操作不存在")
    names = _actor_display_names(db, {operation.actor_id})
    summary = _serialize_summary(
        operation,
        actor_display_name=names.get(operation.actor_id, "家庭成员"),
        user_id=user_id,
        user_role=user_role,
        now=now,
        has_retired_legacy_food_stock=operation_has_retired_legacy_food_stock_line(operation.lines),
    )
    return InventoryOperationDetailOut(
        **summary.model_dump(),
        lines=_display_lines(db, list(operation.lines), family_id=operation.family_id),
    )


def _conflict(
    code: str,
    message: str,
    *,
    conflicts: list[dict[str, object]] | None = None,
) -> InventoryConflictError:
    return InventoryConflictError(message, code=code, conflicts=conflicts or [])


def _entity_type_key(entity_type: InventoryOperationEntityType) -> str:
    return entity_type.value


def _current_version(entity: Any) -> int:
    return int(getattr(entity, "row_version"))


def _touch_entity(entity: Any, *, user_id: str) -> None:
    if hasattr(entity, "updated_by"):
        entity.updated_by = user_id
    # Force SQLAlchemy version counter advancement even if only audit fields changed.
    entity.row_version = int(entity.row_version) + 1


def _restore_inventory_item(item: InventoryItem, snapshot: dict[str, Any], *, user_id: str) -> None:
    item.quantity = _parse_decimal(snapshot.get("quantity")) or Decimal("0")
    item.consumed_quantity = _parse_decimal(snapshot.get("consumed_quantity")) or Decimal("0")
    item.disposed_quantity = _parse_decimal(snapshot.get("disposed_quantity")) or Decimal("0")
    item.unit = str(snapshot.get("unit") or item.unit)
    item.entered_quantity = _parse_decimal(snapshot.get("entered_quantity"))
    entered_unit = snapshot.get("entered_unit")
    item.entered_unit = str(entered_unit) if entered_unit is not None else None
    status = snapshot.get("status")
    if status is not None:
        item.status = status
    item.purchase_date = _parse_date(snapshot.get("purchase_date")) or item.purchase_date
    item.expiry_date = _parse_date(snapshot.get("expiry_date"))
    item.storage_location = str(snapshot.get("storage_location") or "")
    item.notes = str(snapshot.get("notes") or "")
    threshold = _parse_decimal(snapshot.get("low_stock_threshold"))
    if threshold is not None:
        item.low_stock_threshold = threshold
    if "expiry_alert_snoozed_until" in snapshot:
        item.expiry_alert_snoozed_until = _parse_date(snapshot.get("expiry_alert_snoozed_until"))
    if "expiry_reviewed_at" in snapshot:
        item.expiry_reviewed_at = _parse_datetime(snapshot.get("expiry_reviewed_at"))
    if "expiry_reviewed_by" in snapshot:
        item.expiry_reviewed_by = snapshot.get("expiry_reviewed_by")
    item.last_confirmed_at = _parse_datetime(snapshot.get("last_confirmed_at"))
    item.last_confirmed_by = snapshot.get("last_confirmed_by")
    item.last_confirmation_source = snapshot.get("last_confirmation_source")
    item.updated_by = user_id


def _restore_inventory_state(state: IngredientInventoryState, snapshot: dict[str, Any], *, user_id: str) -> None:
    availability = snapshot.get("availability_level")
    if availability is not None:
        state.availability_level = availability
    inventory_status = snapshot.get("inventory_status")
    if inventory_status is not None:
        state.inventory_status = inventory_status
    state.purchase_date = _parse_date(snapshot.get("purchase_date"))
    state.expiry_date = _parse_date(snapshot.get("expiry_date"))
    storage = snapshot.get("storage_location")
    state.storage_location = str(storage) if storage is not None else None
    state.notes = str(snapshot.get("notes") or "")
    state.expiry_alert_snoozed_until = _parse_date(snapshot.get("expiry_alert_snoozed_until"))
    state.expiry_reviewed_at = _parse_datetime(snapshot.get("expiry_reviewed_at"))
    state.expiry_reviewed_by = snapshot.get("expiry_reviewed_by")
    state.last_confirmed_at = _parse_datetime(snapshot.get("last_confirmed_at"))
    state.last_confirmed_by = snapshot.get("last_confirmed_by")
    state.last_confirmation_source = snapshot.get("last_confirmation_source")
    state.updated_by = user_id


def _restore_shopping(item: ShoppingListItem, snapshot: dict[str, Any], *, user_id: str) -> None:
    item.ingredient_id = snapshot.get("ingredient_id")
    item.food_id = snapshot.get("food_id")
    item.title = str(snapshot.get("title") or item.title)
    quantity = _parse_decimal(snapshot.get("quantity"))
    if quantity is not None:
        item.quantity = quantity
    item.unit = str(snapshot.get("unit") or item.unit)
    quantity_mode = snapshot.get("quantity_mode")
    if quantity_mode is not None:
        item.quantity_mode = quantity_mode
    display_label = snapshot.get("display_label")
    item.display_label = str(display_label) if display_label is not None else None
    item.reason = str(snapshot.get("reason") or "")
    item.done = bool(snapshot.get("done"))
    item.updated_by = user_id


def _assert_create_safe(entity: Any, after_snapshot: dict[str, Any] | None, entity_type: InventoryOperationEntityType) -> None:
    if entity is None:
        raise _conflict(
            "operation_not_revertible",
            "操作涉及的对象已不存在，无法安全撤销",
            conflicts=[{"entity_type": entity_type.value, "reason": "missing"}],
        )
    if entity_type == InventoryOperationEntityType.INVENTORY_ITEM:
        consumed = Decimal(str(getattr(entity, "consumed_quantity", 0) or 0))
        disposed = Decimal(str(getattr(entity, "disposed_quantity", 0) or 0))
        if consumed > 0 or disposed > 0:
            raise _conflict(
                "operation_not_revertible",
                "新建批次已被消费或销毁，无法安全撤销",
                conflicts=[
                    {
                        "entity_type": entity_type.value,
                        "entity_id": getattr(entity, "id", None),
                        "reason": "consumed_or_disposed",
                    }
                ],
            )
        expected_consumed = _parse_decimal((after_snapshot or {}).get("consumed_quantity")) or Decimal("0")
        expected_disposed = _parse_decimal((after_snapshot or {}).get("disposed_quantity")) or Decimal("0")
        if consumed != expected_consumed or disposed != expected_disposed:
            raise _conflict(
                "operation_modified_after_apply",
                "操作后对象已变化，无法安全撤销",
                conflicts=[
                    {
                        "entity_type": entity_type.value,
                        "entity_id": getattr(entity, "id", None),
                        "reason": "modified",
                    }
                ],
            )


def _collect_lock_ids(lines: list[InventoryOperationLine]) -> tuple[set[str], set[str], set[str], set[str], set[str]]:
    ingredient_ids: set[str] = set()
    food_ids: set[str] = set()
    state_ingredient_ids: set[str] = set()
    inventory_item_ids: set[str] = set()
    shopping_item_ids: set[str] = set()

    for line in lines:
        snapshot = line.after_snapshot or line.before_snapshot or {}
        if line.entity_type == InventoryOperationEntityType.INGREDIENT:
            ingredient_ids.add(line.entity_id)
        elif line.entity_type == InventoryOperationEntityType.INVENTORY_ITEM:
            inventory_item_ids.add(line.entity_id)
            ingredient_id = snapshot.get("ingredient_id")
            if isinstance(ingredient_id, str) and ingredient_id:
                ingredient_ids.add(ingredient_id)
            food_id = snapshot.get("food_id")
            if isinstance(food_id, str) and food_id:
                food_ids.add(food_id)
        elif line.entity_type == InventoryOperationEntityType.NON_TRACKED_INGREDIENT_STATE:
            ingredient_id = snapshot.get("ingredient_id")
            if isinstance(ingredient_id, str) and ingredient_id:
                ingredient_ids.add(ingredient_id)
                state_ingredient_ids.add(ingredient_id)
        elif line.entity_type == InventoryOperationEntityType.FOOD:
            food_ids.add(line.entity_id)
        elif line.entity_type == InventoryOperationEntityType.SHOPPING_LIST_ITEM:
            shopping_item_ids.add(line.entity_id)
            for snap in (line.before_snapshot, line.after_snapshot):
                if not isinstance(snap, dict):
                    continue
                snap_ingredient_id = snap.get("ingredient_id")
                if isinstance(snap_ingredient_id, str) and snap_ingredient_id:
                    ingredient_ids.add(snap_ingredient_id)
                snap_food_id = snap.get("food_id")
                if isinstance(snap_food_id, str) and snap_food_id:
                    food_ids.add(snap_food_id)
    return ingredient_ids, food_ids, state_ingredient_ids, inventory_item_ids, shopping_item_ids


def revert_inventory_operation(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    user_role: UserRole,
    operation_id: str,
    now: datetime,
    allow_recipe_cook_revert: bool = False,
    prelocked_operation: InventoryOperation | None = None,
) -> InventoryOperationResult:
    """Atomically revert one whole operation. Never commits."""
    if (
        prelocked_operation is not None
        and prelocked_operation.family_id == family_id
        and prelocked_operation.id == operation_id
    ):
        operation = prelocked_operation
    else:
        operation = get_family_operation_with_lines(
            db,
            family_id=family_id,
            operation_id=operation_id,
            for_update=True,
        )
    if operation is None:
        raise InventoryOperationNotFoundError("库存操作不存在")

    # Actor/Owner authorization must happen before REVERTED idempotent replay so
    # unauthorized members never learn whether an operation was already reverted.
    if operation.actor_id != user_id and user_role != UserRole.OWNER:
        raise InventoryOperationPermissionError("只有操作者或家庭管理员可以撤销")

    if operation.operation_type == InventoryOperationType.RECIPE_COOK and not allow_recipe_cook_revert:
        raise _conflict(
            "recipe_cook_must_revert_as_whole",
            "该库存扣减来自菜谱做菜记录，请前往菜谱页撤销整条做菜记录",
        )

    # Idempotent replay (authorized actor/Owner only; deadline skipped for network retry).
    if operation.status == InventoryOperationStatus.REVERTED:
        return _serialize_result(operation, user_id=user_id, user_role=user_role, now=now)

    if operation.status != InventoryOperationStatus.APPLIED:
        raise _conflict("operation_not_revertible", "该操作当前不可撤销")

    deadline = _as_aware(operation.revertible_until)
    current = _as_aware(now) or now
    if deadline is None or current > deadline:
        raise _conflict("operation_expired", "撤销时限已过，无法撤销")

    lines = sorted(list(operation.lines), key=lambda item: item.sequence)
    if not lines:
        raise _conflict("operation_not_revertible", "该操作没有可恢复的变更")

    for line in lines:
        if int(line.snapshot_schema_version) != SNAPSHOT_SCHEMA_VERSION:
            raise _conflict("operation_not_revertible", "操作快照版本不受支持，无法撤销")

    ingredient_ids, food_ids, state_ingredient_ids, inventory_item_ids, shopping_item_ids = _collect_lock_ids(lines)

    # For create lines that may already be deleted, lock only present parents first; missing children
    # are treated as not-revertible after version checks.
    try:
        locked = lock_inventory_targets(
            db,
            family_id=family_id,
            ingredient_ids=ingredient_ids,
            food_ids=food_ids,
            state_ingredient_ids=state_ingredient_ids,
            inventory_item_ids=inventory_item_ids,
            shopping_item_ids=shopping_item_ids,
        )
    except InventoryTargetNotFoundError as exc:
        # Distinguish deleted create targets from modified/missing concurrent rows.
        raise _conflict(
            "operation_not_revertible",
            "操作涉及的对象已不存在，无法安全撤销",
            conflicts=[{"reason": "missing", "message": str(exc)}],
        ) from exc

    # Validate every line against current versions / create invariants before mutating.
    for line in lines:
        entity_type = line.entity_type
        entity_id = line.entity_id
        expected_after = line.after_row_version
        entity: Any | None = None

        if entity_type == InventoryOperationEntityType.INGREDIENT:
            entity = locked.ingredients.get(entity_id)
        elif entity_type == InventoryOperationEntityType.FOOD:
            if not _is_collection_guard(line) and line.change_type != InventoryOperationChangeType.CREATE:
                raise _conflict(
                    "operation_not_revertible",
                    "该成品库存历史记录属于旧版存储格式，已无法自动撤销",
                    conflicts=[{"entity_type": entity_type.value, "entity_id": entity_id, "reason": "legacy_food_stock_retired"}],
                )
            entity = locked.foods.get(entity_id)
        elif entity_type == InventoryOperationEntityType.INVENTORY_ITEM:
            entity = locked.inventory_items.get(entity_id)
        elif entity_type == InventoryOperationEntityType.NON_TRACKED_INGREDIENT_STATE:
            entity = next((state for state in locked.states_by_ingredient_id.values() if state.id == entity_id), None)
        elif entity_type == InventoryOperationEntityType.SHOPPING_LIST_ITEM:
            entity = locked.shopping_items.get(entity_id)

        if line.change_type == InventoryOperationChangeType.CREATE:
            _assert_create_safe(entity, line.after_snapshot, entity_type)
            if entity is None:
                raise _conflict(
                    "operation_not_revertible",
                    "操作涉及的对象已不存在，无法安全撤销",
                    conflicts=[{"entity_type": entity_type.value, "entity_id": entity_id, "reason": "missing"}],
                )
            if expected_after is not None and _current_version(entity) != int(expected_after):
                raise _conflict(
                    "operation_modified_after_apply",
                    "操作后对象已变化，无法安全撤销",
                    conflicts=[
                        {
                            "entity_type": entity_type.value,
                            "entity_id": entity_id,
                            "expected_row_version": expected_after,
                            "current_row_version": _current_version(entity),
                        }
                    ],
                )
            continue

        if entity is None:
            raise _conflict(
                "operation_not_revertible",
                "操作涉及的对象已不存在，无法安全撤销",
                conflicts=[{"entity_type": entity_type.value, "entity_id": entity_id, "reason": "missing"}],
            )
        if expected_after is None:
            raise _conflict("operation_not_revertible", "操作缺少版本信息，无法撤销")
        if _current_version(entity) != int(expected_after):
            raise _conflict(
                "operation_modified_after_apply",
                "操作后对象已变化，无法安全撤销",
                conflicts=[
                    {
                        "entity_type": entity_type.value,
                        "entity_id": entity_id,
                        "expected_row_version": expected_after,
                        "current_row_version": _current_version(entity),
                    }
                ],
            )

    # Apply restores in reverse sequence so dependent creates are removed after parent checks.
    food_ids_to_reindex: set[str] = set()
    guarded_food_ids: set[str] = set()
    pending_deleted_inventory_items: list[InventoryItem] = []
    for line in reversed(lines):
        entity_type = line.entity_type
        entity_id = line.entity_id

        if entity_type == InventoryOperationEntityType.INGREDIENT:
            ingredient = locked.ingredients[entity_id]
            # Guard lines validate and bump only; never restore Ingredient profile fields.
            bump_ingredient_collection(ingredient, user_id=user_id)
            continue

        if entity_type == InventoryOperationEntityType.INVENTORY_ITEM:
            item = locked.inventory_items.get(entity_id)
            snapshot = line.after_snapshot or line.before_snapshot or {}
            snapshot_food_id = snapshot.get("food_id")
            item_food_id = (
                item.food_id
                if item is not None and item.food_id
                else (snapshot_food_id if isinstance(snapshot_food_id, str) and snapshot_food_id else None)
            )
            if line.change_type == InventoryOperationChangeType.CREATE:
                if item is not None:
                    db.delete(item)
                    pending_deleted_inventory_items.append(item)
                    locked.inventory_items.pop(entity_id, None)
                if item_food_id:
                    food_ids_to_reindex.add(item_food_id)
                continue
            assert item is not None
            if line.before_snapshot is None:
                raise _conflict("operation_not_revertible", "缺少恢复快照，无法撤销")
            _restore_inventory_item(item, line.before_snapshot, user_id=user_id)
            if item_food_id:
                food_ids_to_reindex.add(item_food_id)
            continue

        if entity_type == InventoryOperationEntityType.NON_TRACKED_INGREDIENT_STATE:
            state = next((value for value in locked.states_by_ingredient_id.values() if value.id == entity_id), None)
            if line.change_type == InventoryOperationChangeType.CREATE:
                if state is not None:
                    db.delete(state)
                    locked.states_by_ingredient_id.pop(state.ingredient_id, None)
                continue
            assert state is not None
            if line.before_snapshot is None:
                raise _conflict("operation_not_revertible", "缺少恢复快照，无法撤销")
            _restore_inventory_state(state, line.before_snapshot, user_id=user_id)
            continue

        if entity_type == InventoryOperationEntityType.FOOD:
            food = locked.foods.get(entity_id)
            if _is_collection_guard(line):
                assert food is not None
                before_profile = (line.change_metadata or {}).get("before_profile")
                if isinstance(before_profile, dict):
                    if "default_unit" in before_profile:
                        food.default_unit = str(before_profile["default_unit"] or "")
                    if "default_storage" in before_profile:
                        food.default_storage = str(before_profile["default_storage"] or "")
                    if "purchase_source" in before_profile:
                        food.purchase_source = str(before_profile["purchase_source"] or "")
                guarded_food_ids.add(food.id)
                food_ids_to_reindex.add(food.id)
                continue
            if line.change_type == InventoryOperationChangeType.CREATE:
                if food is not None:
                    if pending_deleted_inventory_items:
                        db.flush(pending_deleted_inventory_items)
                        pending_deleted_inventory_items.clear()
                    # Refuse cascade-delete when meal/plan/inventory history exists.
                    from app.services.recipe_deletion import FoodHasHistoryError, assert_food_deletable

                    try:
                        assert_food_deletable(db, food_id=food.id, family_id=operation.family_id)
                    except FoodHasHistoryError as exc:
                        raise _conflict(
                            "food_has_history",
                            str(exc),
                        ) from exc
                    food_id_deleted = food.id
                    replace_media_assets(
                        db,
                        family_id=operation.family_id,
                        media_ids=[],
                        entity_type="food",
                        entity_id=food_id_deleted,
                    )
                    db.delete(food)
                    delete_search_document(
                        db,
                        family_id=operation.family_id,
                        entity_type="food",
                        entity_id=food_id_deleted,
                        delete_vector=True,
                        user_id=user_id,
                    )
                    locked.foods.pop(entity_id, None)
                    food_ids_to_reindex.discard(food_id_deleted)
                    guarded_food_ids.discard(food_id_deleted)
                continue
            raise _conflict(
                "operation_not_revertible",
                "该成品库存历史记录属于旧版存储格式，已无法自动撤销",
            )

        if entity_type == InventoryOperationEntityType.SHOPPING_LIST_ITEM:
            shopping = locked.shopping_items.get(entity_id)
            if line.change_type == InventoryOperationChangeType.CREATE:
                if shopping is not None:
                    db.delete(shopping)
                    locked.shopping_items.pop(entity_id, None)
                continue
            assert shopping is not None
            if line.before_snapshot is None:
                raise _conflict("operation_not_revertible", "缺少恢复快照，无法撤销")
            if not bool(line.before_snapshot.get("done", False)):
                snap_ing_id = line.before_snapshot.get("ingredient_id")
                if isinstance(snap_ing_id, str) and snap_ing_id:
                    parent_ing = locked.ingredients.get(snap_ing_id)
                    if parent_ing is not None and parent_ing.archived_at is not None:
                        raise _conflict(
                            "ingredient_archived",
                            f"食材“{parent_ing.name}”已归档，无法撤销并重启其采购项",
                        )
                snap_food_id = line.before_snapshot.get("food_id")
                if isinstance(snap_food_id, str) and snap_food_id:
                    parent_food = locked.foods.get(snap_food_id)
                    if parent_food is not None and parent_food.archived_at is not None:
                        raise _conflict(
                            "food_archived",
                            f"食物“{parent_food.name}”已归档，无法撤销并重启其采购项",
                        )
            _restore_shopping(shopping, line.before_snapshot, user_id=user_id)
            continue

    for food_id in sorted(guarded_food_ids):
        food = locked.foods.get(food_id)
        if food is not None:
            bump_food_collection(food, user_id=user_id)

    operation.status = InventoryOperationStatus.REVERTED
    operation.reverted_at = current
    operation.reverted_by = user_id

    summary = _summary_from_operation(operation)
    if operation.operation_type == InventoryOperationType.SHOPPING_INTAKE:
        activity_summary = f"撤销了刚才的采购入库：{summary.description}" if summary.description else "撤销了刚才的采购入库"
        highlight = ActivityHighlight(
            kind=ActivityHighlightKind.SHOPPING,
            summary="撤销一次采购入库",
        )
    elif operation.operation_type == InventoryOperationType.RECONCILIATION:
        activity_summary = f"撤销了刚才的库存盘点：{summary.description}" if summary.description else "撤销了刚才的库存盘点"
        highlight = ActivityHighlight(
            kind=ActivityHighlightKind.INVENTORY,
            summary="撤销一次库存盘点",
        )
    else:
        op_title = _default_operation_title(operation.operation_type)
        activity_summary = (
            f"撤销了{op_title}：{summary.description}"
            if summary.description
            else f"撤销了{op_title}"
        )
        highlight = None

    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.REVERT,
        entity_type="InventoryOperation",
        entity_id=operation.id,
        summary=activity_summary,
        highlight=highlight,
    )
    for food_id in sorted(food_ids_to_reindex):
        food = locked.foods.get(food_id)
        if food is not None:
            enqueue_search_index_job(
                db,
                family_id=family_id,
                user_id=user_id,
                entity_type="food",
                entity_id=food.id,
                target_name=food.name,
            )
    db.flush()
    return _serialize_result(operation, user_id=user_id, user_role=user_role, now=now)
