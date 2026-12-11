from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import selectinload

from app.services.ai_contracts.errors import ToolExecutionError
from app.ai.observability import error_codes
from app.ai.tools.base import ToolContext, ToolDefinition
from app.ai.tools.catalog.common import decimal_text, entity_media_map, first_entity_media, register_tool, row_version_int
from app.services.ai_contracts.draft_validation import normalize_inventory_operation_draft
from app.ai.tools.registry import ToolRegistry
from app.ai.tools.schemas import (
    DAYS_INPUT,
    DAYS_LIMIT_INPUT,
    INVENTORY_OPERATION_DRAFT_INPUT_SCHEMA,
    INVENTORY_OPERATION_DRAFT_SCHEMA,
    LIMIT_INPUT,
    draft_input_schema,
    draft_output_schema,
)
from app.core.utils import create_id
from app.core.enums import IngredientQuantityTrackingMode, InventoryAvailabilityLevel, InventoryTargetType
from app.models.domain import Food, Ingredient, IngredientInventoryState, InventoryItem
from app.services.ai_contracts.inventory_projections import (
    inventory_record as _inventory_record,
    inventory_state_record as _inventory_state_record,
)
from app.services.clock import today_for_family
from app.services.food_inventory import (
    READY_LIKE_FOOD_TYPE_VALUES,
    food_canonical_storage,
    food_canonical_unit,
    is_food_stock_managed,
    load_food_stock_summaries,
    summarize_food_from_batches,
)
from app.services.ingredient_inventory_state import state_is_physically_present, state_is_usable
from app.services.ingredient_units import UnitConversionError, convert_quantity_to_default_unit
from app.services.inventory_overview import build_inventory_overview
from app.services.inventory_usage import inventory_remaining_in_default, remaining_quantity, tracks_quantity


INVENTORY_ITEM_OUTPUT = {
    "type": "object",
    "required": ["id", "sourceType", "ingredientId", "foodId", "inventoryItemId", "name", "quantity", "unit", "status", "displayStatus", "quantityTrackingMode", "rowVersion"],
    "properties": {
        "id": {"type": "string"},
        "sourceType": {"type": "string", "enum": ["ingredient", "food"]},
        "foodId": {"type": ["string", "null"]},
        "ingredientId": {"type": ["string", "null"]},
        "inventoryItemId": {"type": ["string", "null"]},
        "name": {"type": "string"},
        "image": {"type": ["object", "null"]},
        "quantity": {"type": "string"},
        "unit": {"type": "string"},
        "quantityTrackingMode": {"type": "string", "enum": ["track_quantity", "not_track_quantity"]},
        "status": {"type": "string"},
        "displayStatus": {"type": "string", "enum": ["available", "expiring", "expired", "low_stock"]},
        "expiryDate": {"type": ["string", "null"]},
        "daysUntilExpiry": {"type": ["integer", "null"]},
        "lowStockThreshold": {"type": ["string", "null"]},
        "purchaseDate": {"type": "string"},
        "storageLocation": {"type": ["string", "null"]},
        "rowVersion": {"type": "integer", "minimum": 1},
        "suggestedAction": {"type": "string", "enum": ["consume", "dispose", "restock"]},
    },
}

INVENTORY_READ_INPUT = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "view": {
            "type": ["string", "null"],
            "enum": ["summary", "available", "expiring", "expired", "low_stock", None],
            "default": "summary",
            "description": (
                "查询视图（默认 summary）：summary 返回库存概览计数与代表项；"
                "available 返回可用库存清单；expiring 返回临期批次；"
                "expired 返回已过期仍有余量批次；low_stock 返回低库存待补货项。"
            ),
        },
        "days": {
            "type": ["integer", "null"],
            "minimum": 1,
            "maximum": 30,
            "description": "可选：临期天数窗口（1~30，默认 7；仅 view=summary 或 expiring 生效）。",
        },
        "limit": {
            "type": ["integer", "null"],
            "minimum": 1,
            "maximum": 100,
            "description": "可选：最多返回条数（1~100，默认 80）。",
        },
    },
}

INVENTORY_READ_OUTPUT = {
    "type": "object",
    "required": ["queryFocus", "count", "items", "card"],
    "additionalProperties": False,
    "properties": {
        "queryFocus": {"type": "string", "enum": ["overview", "available", "expiring", "expired", "low_stock"]},
        "count": {"type": "integer", "minimum": 0},
        "availableCount": {"type": "integer", "minimum": 0},
        "expiringCount": {"type": "integer", "minimum": 0},
        "expiredCount": {"type": "integer", "minimum": 0},
        "lowStockCount": {"type": "integer", "minimum": 0},
        "foodStockCount": {"type": "integer", "minimum": 0},
        "items": {"type": "array", "items": INVENTORY_ITEM_OUTPUT},
        "card": {
            "type": "object",
            "required": ["id", "type", "title", "data"],
            "properties": {
                "id": {"type": "string"},
                "type": {"type": "string", "enum": ["inventory_summary"]},
                "title": {"type": "string"},
                "data": {"type": "object"},
            },
        },
    },
}

INVENTORY_SUMMARY_OUTPUT = {
    "type": "object",
    "required": ["queryFocus", "count", "availableCount", "expiringCount", "expiredCount", "lowStockCount", "foodStockCount", "items", "card"],
    "additionalProperties": False,
    "properties": {
        "queryFocus": {"type": "string", "enum": ["overview"]},
        "count": {"type": "integer", "minimum": 0},
        "availableCount": {"type": "integer", "minimum": 0},
        "expiringCount": {"type": "integer", "minimum": 0},
        "expiredCount": {"type": "integer", "minimum": 0},
        "lowStockCount": {"type": "integer", "minimum": 0},
        "foodStockCount": {"type": "integer", "minimum": 0},
        "items": {"type": "array", "items": INVENTORY_ITEM_OUTPUT},
        "card": INVENTORY_READ_OUTPUT["properties"]["card"],
    },
}


def inventory_items_output_schema(query_focus: str) -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["queryFocus", "count", "items", "card"],
        "properties": {
            "queryFocus": {"type": "string", "enum": [query_focus]},
            "count": {"type": "integer", "minimum": 0},
            "items": {"type": "array", "items": INVENTORY_ITEM_OUTPUT},
            "card": INVENTORY_SUMMARY_OUTPUT["properties"]["card"],
        },
    }


def _effective_item_low_stock_threshold(item: InventoryItem) -> Decimal | None:
    if item.low_stock_threshold is not None and item.low_stock_threshold > 0:
        return item.low_stock_threshold
    if (
        item.target_type == InventoryTargetType.FOOD.value
        and item.food is not None
        and item.food.default_low_stock_threshold is not None
        and item.food.default_low_stock_threshold > 0
    ):
        return item.food.default_low_stock_threshold
    return item.low_stock_threshold


def _is_low_stock_batch(item: InventoryItem) -> bool:
    remaining = remaining_quantity(item)
    if remaining <= 0:
        return False
    if item.target_type == InventoryTargetType.INGREDIENT.value and item.ingredient is not None:
        if not tracks_quantity(item.ingredient):
            return False
    threshold = _effective_item_low_stock_threshold(item)
    return threshold is not None and threshold > 0 and remaining <= threshold


def _unified_media_map(
    db,
    *,
    family_id: str,
    items: list[InventoryItem],
    extra_ingredient_ids: list[str] | None = None,
    extra_food_ids: list[str] | None = None,
) -> dict:
    ingredient_ids = [
        *[item.ingredient_id for item in items if item.ingredient_id],
        *(extra_ingredient_ids or []),
    ]
    food_ids = [
        *[item.food_id for item in items if item.food_id],
        *(extra_food_ids or []),
    ]
    media_map: dict = {}
    if ingredient_ids:
        media_map.update(
            entity_media_map(
                db,
                family_id=family_id,
                entity_types={"ingredient"},
                entity_ids=ingredient_ids,
            )
        )
    if food_ids:
        media_map.update(
            entity_media_map(
                db,
                family_id=family_id,
                entity_types={"food"},
                entity_ids=food_ids,
            )
        )
    return media_map


def inventory_record(
    item: InventoryItem,
    media_map: dict | None = None,
    *,
    today=None,
    suggested_action: str | None = None,
    food_low_stock_ids: set[str] | None = None,
    ingredient_low_stock_ids: set[str] | None = None,
) -> dict[str, Any]:
    return _inventory_record(
        item,
        media_map,
        today=today or today_for_family(item.family_id),
        suggested_action=suggested_action,
        food_low_stock_ids=food_low_stock_ids,
        ingredient_low_stock_ids=ingredient_low_stock_ids,
    )


def inventory_state_record(
    state: IngredientInventoryState,
    ingredient: Ingredient,
    media_map: dict | None = None,
    *,
    today=None,
    suggested_action: str | None = None,
) -> dict[str, Any]:
    return _inventory_state_record(
        state,
        ingredient,
        media_map,
        today=today or today_for_family(state.family_id),
        suggested_action=suggested_action,
    )


def overview_inventory_record(row: dict[str, Any]) -> dict[str, Any]:
    is_tracked = row.get("quantity_tracking_mode") != IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY.value
    raw_quantity = row.get("quantity")
    if is_tracked and raw_quantity is not None:
        quantity_text = decimal_text(Decimal(str(raw_quantity)))
        unit_text = str(row.get("unit") or "")
    else:
        quantity_text = str(row.get("quantity_label") or "")
        unit_text = ""
    return {
        "id": row["id"],
        "sourceType": row["source_type"],
        "foodId": row["source_id"] if row["source_type"] == "food" else None,
        "ingredientId": row["source_id"] if row["source_type"] == "ingredient" else None,
        "inventoryItemId": row.get("inventory_item_id"),
        "name": row["title"],
        "image": row.get("image"),
        "quantity": quantity_text,
        "unit": unit_text,
        "quantityTrackingMode": row["quantity_tracking_mode"],
        "status": row.get("status") or "food_stock",
        "displayStatus": (
            "empty"
            if row["tone"] == "empty"
            else "expired"
            if row["tone"] == "danger"
            else "expiring"
            if row["tone"] == "warning"
            else "available"
        ),
        "expiryDate": row["expiry_date"].isoformat() if hasattr(row.get("expiry_date"), "isoformat") else row.get("expiry_date"),
        "daysUntilExpiry": row.get("days_until_expiry"),
        "lowStockThreshold": None,
        "purchaseDate": "",
        "storageLocation": row["storage_location"],
        "rowVersion": row_version_int(
            (row.get("batch_row_version") or row.get("row_version"))
            if row.get("inventory_item_id")
            else row.get("row_version")
        ),
    }


def _inventory_record_key(record: dict[str, Any]) -> tuple[str, str]:
    return (
        record["sourceType"],
        str(record.get("inventoryItemId") or record.get("foodId") or record.get("ingredientId") or record["id"]),
    )


def _overview_row_key(row: dict[str, Any]) -> tuple[str, str]:
    return (row["source_type"], str(row.get("inventory_item_id") or row["source_id"]))


def _inventory_summary_card(data: dict[str, Any], *, title: str) -> dict[str, Any]:
    focus = str(data["queryFocus"])
    items = list(data.get("items") or [])
    count = int(data.get("count") or len(items))
    card_data = {
        "queryFocus": focus,
        "availableCount": (
            int(data["availableCount"])
            if focus == "overview"
            else count if focus == "available" else 0
        ),
        "expiringCount": (
            int(data["expiringCount"])
            if focus == "overview"
            else count if focus == "expiring" else 0
        ),
        "expiredCount": (
            int(data["expiredCount"])
            if focus == "overview"
            else count if focus == "expired" else 0
        ),
        "lowStockCount": (
            int(data["lowStockCount"])
            if focus == "overview"
            else count if focus == "low_stock" else 0
        ),
        "foodStockCount": (
            int(data["foodStockCount"])
            if focus == "overview"
            else sum(item.get("sourceType") == "food" for item in items)
        ),
        "items": items,
    }
    return {
        "id": create_id("ai_card"),
        "type": "inventory_summary",
        "title": title,
        "data": card_data,
    }


def _with_inventory_card(data: dict[str, Any], *, title: str) -> dict[str, Any]:
    return {**data, "card": _inventory_summary_card(data, title=title)}


def _contextual_record_sort_key(record: dict[str, Any]) -> tuple[bool, str, str, str]:
    expiry_date = record.get("expiryDate")
    purchase_date = record.get("purchaseDate") or "9999-12-31"
    return (expiry_date is None, expiry_date or "9999-12-31", purchase_date, str(record["id"]))


def _is_tracked_inventory_item(item: InventoryItem) -> bool:
    if item.target_type == InventoryTargetType.FOOD.value:
        return (
            item.food is not None
            and item.food.family_id == item.family_id
            and item.food.archived_at is None
            and is_food_stock_managed(item.food)
        )
    if item.target_type == InventoryTargetType.INGREDIENT.value:
        return (
            item.ingredient_id is not None
            and item.ingredient is not None
            and item.ingredient.family_id == item.family_id
            and item.ingredient.archived_at is None
            and tracks_quantity(item.ingredient)
        )
    return False


def _presence_low_stock_records(
    context: ToolContext,
    *,
    today: date,
    suggested_action: str | None = None,
    include_media: bool = True,
) -> list[dict[str, Any]]:
    states = list(
        context.db.scalars(
            select(IngredientInventoryState)
            .where(
                IngredientInventoryState.family_id == context.family_id,
                IngredientInventoryState.availability_level == InventoryAvailabilityLevel.LOW,
            )
            .order_by(
                IngredientInventoryState.updated_at.desc(),
                IngredientInventoryState.ingredient_id.asc(),
            )
        )
    )
    if not states:
        return []
    ingredients = {
        ingredient.id: ingredient
        for ingredient in context.db.scalars(
            select(Ingredient).where(
                Ingredient.family_id == context.family_id,
                Ingredient.archived_at.is_(None),
                Ingredient.id.in_([state.ingredient_id for state in states]),
            )
        )
    }
    media_map = (
        entity_media_map(
            context.db,
            family_id=context.family_id,
            entity_types={"ingredient"},
            entity_ids=list(ingredients),
        )
        if include_media
        else {}
    )
    records = [
        inventory_state_record(
            state,
            ingredient,
            media_map,
            today=today,
            suggested_action=suggested_action,
        )
        for state in states
        if (ingredient := ingredients.get(state.ingredient_id)) is not None
        and not tracks_quantity(ingredient)
    ]
    records.sort(key=lambda record: (str(record["name"]), str(record["id"])))
    return records


def read_inventory(context: ToolContext, *, limit: int = 80) -> list[InventoryItem]:
    items = list(
        context.db.scalars(
            select(InventoryItem)
            .options(
                selectinload(InventoryItem.ingredient),
                selectinload(InventoryItem.food),
            )
            .where(InventoryItem.family_id == context.family_id)
            .order_by(InventoryItem.purchase_date.asc(), InventoryItem.id.asc())
            .limit(limit)
        )
    )
    return [item for item in items if _is_tracked_inventory_item(item)]


def _remaining_expression():
    return InventoryItem.quantity - InventoryItem.consumed_quantity - InventoryItem.disposed_quantity


def inventory_read_available_items(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    limit = int(payload.get("limit") or 80)
    today = today_for_family(context.family_id)
    items = list(
        context.db.scalars(
            select(InventoryItem)
            .options(
                selectinload(InventoryItem.ingredient),
                selectinload(InventoryItem.food),
            )
            .where(
                InventoryItem.family_id == context.family_id,
                _remaining_expression() > 0,
            )
            .order_by(
                InventoryItem.expiry_date.is_(None),
                InventoryItem.expiry_date.asc(),
                InventoryItem.purchase_date.asc(),
                InventoryItem.id.asc(),
            )
        )
    )
    items = [item for item in items if _is_tracked_inventory_item(item)]
    states = list(
        context.db.scalars(
            select(IngredientInventoryState)
            .where(IngredientInventoryState.family_id == context.family_id)
            .order_by(IngredientInventoryState.updated_at.desc(), IngredientInventoryState.ingredient_id.asc())
        )
    )
    ingredient_ids_needed = [
        *[item.ingredient_id for item in items if item.ingredient_id],
        *[state.ingredient_id for state in states],
    ]
    ingredients = {
        ingredient.id: ingredient
        for ingredient in context.db.scalars(
            select(Ingredient).where(
                Ingredient.family_id == context.family_id,
                Ingredient.archived_at.is_(None),
                Ingredient.id.in_(ingredient_ids_needed),
            )
        )
    } if ingredient_ids_needed else {}
    media_map = _unified_media_map(
        context.db,
        family_id=context.family_id,
        items=items,
        extra_ingredient_ids=list(ingredients),
    )
    food_low_stock_ids = {
        str(record["foodId"])
        for record in _load_food_low_stock_records(context, today=today, include_media=False)
        if record.get("foodId")
    }
    _, remaining_ingredient_low = _load_ingredient_low_stock_records(
        context,
        today=today,
        include_media=False,
    )
    ingredient_low_stock_ids = {
        str(record["ingredientId"])
        for record in remaining_ingredient_low
        if record.get("ingredientId")
    }
    batch_records = [
        inventory_record(
            item,
            media_map,
            today=today,
            food_low_stock_ids=food_low_stock_ids,
            ingredient_low_stock_ids=ingredient_low_stock_ids,
        )
        for item in items
    ]
    for state in states:
        ingredient = ingredients.get(state.ingredient_id)
        if ingredient is None or tracks_quantity(ingredient):
            continue
        if not state_is_usable(state, business_date=today):
            continue
        batch_records.append(inventory_state_record(state, ingredient, media_map, today=today))
    records = sorted(batch_records, key=_contextual_record_sort_key)[:limit]
    return _with_inventory_card(
        {"queryFocus": "available", "items": records, "count": len(records)},
        title="可用库存",
    )


def inventory_read_expiring_items(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    today = today_for_family(context.family_id)
    days = int(payload.get("days") or 7)
    limit = int(payload.get("limit") or 80)
    items = list(
        context.db.scalars(
            select(InventoryItem)
            .options(
                selectinload(InventoryItem.ingredient),
                selectinload(InventoryItem.food),
            )
            .where(
                InventoryItem.family_id == context.family_id,
                _remaining_expression() > 0,
                InventoryItem.expiry_date.is_not(None),
                InventoryItem.expiry_date >= today,
                InventoryItem.expiry_date <= today + timedelta(days=days),
            )
            .order_by(InventoryItem.expiry_date.asc(), InventoryItem.purchase_date.asc(), InventoryItem.id.asc())
            .limit(limit)
        )
    )
    items = [item for item in items if _is_tracked_inventory_item(item)]
    states = list(
        context.db.scalars(
            select(IngredientInventoryState).where(IngredientInventoryState.family_id == context.family_id)
        )
    )
    ingredients = {
        ingredient.id: ingredient
        for ingredient in context.db.scalars(
            select(Ingredient).where(
                Ingredient.family_id == context.family_id,
                Ingredient.archived_at.is_(None),
                Ingredient.id.in_([state.ingredient_id for state in states]),
            )
        )
    } if states else {}
    media_map = _unified_media_map(
        context.db,
        family_id=context.family_id,
        items=items,
        extra_ingredient_ids=list(ingredients),
    )
    batch_records = [
        inventory_record(
            item,
            media_map,
            today=today,
            suggested_action="consume",
        )
        for item in items
    ]
    for state in states:
        ingredient = ingredients.get(state.ingredient_id)
        if ingredient is None or tracks_quantity(ingredient):
            continue
        if state.expiry_date is None:
            continue
        if not (today <= state.expiry_date <= today + timedelta(days=days)):
            continue
        if not state_is_physically_present(state):
            continue
        batch_records.append(
            inventory_state_record(state, ingredient, media_map, today=today, suggested_action="consume")
        )
    records = sorted(batch_records, key=_contextual_record_sort_key)[:limit]
    return _with_inventory_card(
        {"queryFocus": "expiring", "items": records, "count": len(records)},
        title="临期库存",
    )


def inventory_read_expired_items(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    today = today_for_family(context.family_id)
    limit = int(payload.get("limit") or 80)
    items = list(
        context.db.scalars(
            select(InventoryItem)
            .options(
                selectinload(InventoryItem.ingredient),
                selectinload(InventoryItem.food),
            )
            .where(
                InventoryItem.family_id == context.family_id,
                _remaining_expression() > 0,
                InventoryItem.expiry_date.is_not(None),
                InventoryItem.expiry_date < today,
            )
            .order_by(InventoryItem.expiry_date.asc(), InventoryItem.purchase_date.asc(), InventoryItem.id.asc())
            .limit(limit)
        )
    )
    items = [item for item in items if _is_tracked_inventory_item(item)]
    states = list(
        context.db.scalars(
            select(IngredientInventoryState).where(IngredientInventoryState.family_id == context.family_id)
        )
    )
    ingredients = {
        ingredient.id: ingredient
        for ingredient in context.db.scalars(
            select(Ingredient).where(
                Ingredient.family_id == context.family_id,
                Ingredient.archived_at.is_(None),
                Ingredient.id.in_([state.ingredient_id for state in states]),
            )
        )
    } if states else {}
    media_map = _unified_media_map(
        context.db,
        family_id=context.family_id,
        items=items,
        extra_ingredient_ids=list(ingredients),
    )
    batch_records = [
        inventory_record(item, media_map, today=today, suggested_action="dispose")
        for item in items
    ]
    for state in states:
        ingredient = ingredients.get(state.ingredient_id)
        if ingredient is None or tracks_quantity(ingredient):
            continue
        if state.expiry_date is None or state.expiry_date >= today:
            continue
        if not state_is_physically_present(state):
            continue
        batch_records.append(
            inventory_state_record(state, ingredient, media_map, today=today, suggested_action="dispose")
        )
    records = sorted(batch_records, key=_contextual_record_sort_key)[:limit]
    return _with_inventory_card(
        {"queryFocus": "expired", "items": records, "count": len(records)},
        title="过期库存",
    )


def _safe_ingredient_threshold_in_default(item: InventoryItem, ingredient: Ingredient) -> Decimal | None:
    if item.low_stock_threshold is None or item.low_stock_threshold <= 0:
        return None
    try:
        return convert_quantity_to_default_unit(
            item.low_stock_threshold,
            ingredient.default_unit,
            ingredient.unit_conversions,
            item.unit,
        )
    except UnitConversionError:
        return None


def _aggregate_ingredient_batches_quantity(
    batches: list[InventoryItem],
    ingredient: Ingredient,
) -> tuple[Decimal, str, bool, bool]:
    """Aggregate ingredient batches without ever mixing incompatible units.

    Returns `(quantity, unit, in_default_unit, has_unconvertible)`.
    """
    if not batches:
        return Decimal("0"), ingredient.default_unit, True, False
    converted_total = Decimal("0")
    converted_count = 0
    has_unconvertible = False
    for batch in batches:
        try:
            converted_total += inventory_remaining_in_default(batch, ingredient)
            converted_count += 1
        except UnitConversionError:
            has_unconvertible = True
    if not has_unconvertible:
        return converted_total, ingredient.default_unit, True, False
    if converted_count > 0:
        return converted_total, ingredient.default_unit, True, True
    distinct_units = {batch.unit for batch in batches if batch.unit}
    if len(distinct_units) == 1:
        return (
            sum((remaining_quantity(batch) for batch in batches), Decimal("0")),
            next(iter(distinct_units)),
            False,
            True,
        )
    return remaining_quantity(batches[0]), batches[0].unit, False, True


def _summary_low_stock_threshold(
    ingredient: Ingredient,
    lead_batch: InventoryItem,
    *,
    unit: str,
    in_default_unit: bool,
    low_record: dict[str, Any] | None = None,
) -> str | None:
    if low_record is not None:
        return low_record.get("lowStockThreshold")
    if in_default_unit:
        if ingredient.default_low_stock_threshold is not None:
            return decimal_text(ingredient.default_low_stock_threshold)
        if lead_batch.low_stock_threshold is not None:
            if lead_batch.low_stock_threshold <= 0:
                return decimal_text(lead_batch.low_stock_threshold)
            converted = _safe_ingredient_threshold_in_default(lead_batch, ingredient)
            return decimal_text(converted) if converted is not None else None
        return None
    if lead_batch.low_stock_threshold is not None and lead_batch.unit == unit:
        return decimal_text(lead_batch.low_stock_threshold)
    return None


def _load_ingredient_low_stock_records(
    context: ToolContext,
    *,
    today: date,
    suggested_action: str | None = None,
    include_media: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Evaluate tracked Ingredient low-stock on aggregated unexpired quantity in default unit.

    Returns `(depleted_records, remaining_low_records)` so callers can keep `out_of_stock`
    records first while evaluating thresholds on total usable stock across batches.
    """
    remaining = _remaining_expression()
    batch_threshold_ingredient_ids = {
        str(ingredient_id)
        for ingredient_id in context.db.scalars(
            select(InventoryItem.ingredient_id)
            .where(
                InventoryItem.family_id == context.family_id,
                InventoryItem.target_type == InventoryTargetType.INGREDIENT.value,
                InventoryItem.ingredient_id.is_not(None),
                remaining > 0,
                InventoryItem.low_stock_threshold.is_not(None),
                InventoryItem.low_stock_threshold > 0,
            )
            .distinct()
        )
        if ingredient_id is not None
    }
    threshold_condition = and_(
        Ingredient.default_low_stock_threshold.is_not(None),
        Ingredient.default_low_stock_threshold > 0,
    )
    if batch_threshold_ingredient_ids:
        threshold_condition = or_(
            threshold_condition,
            Ingredient.id.in_(sorted(batch_threshold_ingredient_ids)),
        )
    configured_ingredients = list(
        context.db.scalars(
            select(Ingredient)
            .where(
                Ingredient.family_id == context.family_id,
                Ingredient.archived_at.is_(None),
                Ingredient.quantity_tracking_mode == IngredientQuantityTrackingMode.TRACK_QUANTITY,
                threshold_condition,
            )
            .order_by(Ingredient.name.asc(), Ingredient.id.asc())
        )
    )
    if not configured_ingredients:
        return [], []

    candidate_ids = [ingredient.id for ingredient in configured_ingredients]
    active_batches = list(
        context.db.scalars(
            select(InventoryItem)
            .where(
                InventoryItem.family_id == context.family_id,
                InventoryItem.target_type == InventoryTargetType.INGREDIENT.value,
                InventoryItem.ingredient_id.in_(candidate_ids),
                remaining > 0,
            )
            .order_by(
                InventoryItem.expiry_date.is_(None),
                InventoryItem.expiry_date.asc(),
                InventoryItem.purchase_date.asc(),
                InventoryItem.id.asc(),
            )
        )
    )
    batches_by_ingredient: dict[str, list[InventoryItem]] = {}
    for batch in active_batches:
        if batch.ingredient_id is not None:
            batches_by_ingredient.setdefault(batch.ingredient_id, []).append(batch)

    media_map = (
        entity_media_map(
            context.db,
            family_id=context.family_id,
            entity_types={"ingredient"},
            entity_ids=candidate_ids,
        )
        if include_media
        else {}
    )
    depleted_records: list[dict[str, Any]] = []
    remaining_low_records: list[dict[str, Any]] = []
    for ingredient in configured_ingredients:
        if not tracks_quantity(ingredient):
            continue
        all_batches = batches_by_ingredient.get(ingredient.id, [])
        usable_batches = [
            batch
            for batch in all_batches
            if batch.expiry_date is None or batch.expiry_date >= today
        ]
        usable_total, unit, in_default_unit, _ = _aggregate_ingredient_batches_quantity(usable_batches, ingredient)
        if not usable_batches:
            threshold: Decimal | None = (
                ingredient.default_low_stock_threshold
                if ingredient.default_low_stock_threshold is not None
                and ingredient.default_low_stock_threshold > 0
                else None
            )
        elif in_default_unit:
            if ingredient.default_low_stock_threshold is not None and ingredient.default_low_stock_threshold > 0:
                threshold = ingredient.default_low_stock_threshold
            else:
                batch_thresholds = [
                    converted
                    for batch in usable_batches
                    if (converted := _safe_ingredient_threshold_in_default(batch, ingredient)) is not None
                ]
                threshold = max(batch_thresholds, default=None)
        else:
            distinct_units = {batch.unit for batch in usable_batches if batch.unit}
            if len(distinct_units) == 1:
                same_unit_thresholds = [
                    batch.low_stock_threshold
                    for batch in usable_batches
                    if batch.low_stock_threshold is not None
                    and batch.low_stock_threshold > 0
                    and batch.unit == unit
                ]
                threshold = max(same_unit_thresholds, default=None)
            else:
                threshold = None
        if threshold is None or threshold <= 0:
            continue
        if usable_total > threshold:
            continue

        if not usable_batches or usable_total <= 0:
            record: dict[str, Any] = {
                "id": f"ingredient:{ingredient.id}",
                "sourceType": "ingredient",
                "inventoryItemId": None,
                "ingredientId": ingredient.id,
                "foodId": None,
                "name": ingredient.name,
                "image": first_entity_media(media_map, "ingredient", ingredient.id),
                "quantity": "0",
                "unit": ingredient.default_unit,
                "quantityTrackingMode": "track_quantity",
                "status": "out_of_stock",
                "displayStatus": "low_stock",
                "expiryDate": None,
                "daysUntilExpiry": None,
                "lowStockThreshold": decimal_text(threshold),
                "purchaseDate": "",
                "storageLocation": ingredient.default_storage,
                "rowVersion": row_version_int(ingredient.row_version),
            }
            if suggested_action:
                record["suggestedAction"] = suggested_action
            depleted_records.append(record)
        else:
            lead_batch = usable_batches[0]
            earliest_expiry = lead_batch.expiry_date
            days_until_expiry = (earliest_expiry - today).days if earliest_expiry else None
            status = lead_batch.status.value if hasattr(lead_batch.status, "value") else str(lead_batch.status)
            record = {
                "id": lead_batch.id,
                "sourceType": "ingredient",
                "foodId": None,
                "ingredientId": ingredient.id,
                "inventoryItemId": lead_batch.id,
                "name": ingredient.name,
                "image": first_entity_media(media_map, "ingredient", ingredient.id),
                "quantity": decimal_text(usable_total),
                "unit": unit,
                "quantityTrackingMode": "track_quantity",
                "status": status,
                "displayStatus": "low_stock",
                "expiryDate": earliest_expiry.isoformat() if earliest_expiry else None,
                "daysUntilExpiry": days_until_expiry,
                "lowStockThreshold": decimal_text(threshold),
                "purchaseDate": lead_batch.purchase_date.isoformat(),
                "storageLocation": lead_batch.storage_location or ingredient.default_storage,
                "rowVersion": row_version_int(lead_batch.row_version),
            }
            if suggested_action:
                record["suggestedAction"] = suggested_action
            remaining_low_records.append(record)

    return depleted_records, remaining_low_records


def _load_ingredient_low_stock_batches(context: ToolContext) -> list[InventoryItem]:
    remaining = _remaining_expression()
    raw_items = list(
        context.db.scalars(
            select(InventoryItem)
            .join(Ingredient, InventoryItem.ingredient_id == Ingredient.id)
            .options(selectinload(InventoryItem.ingredient))
            .where(
                InventoryItem.family_id == context.family_id,
                Ingredient.family_id == context.family_id,
                Ingredient.archived_at.is_(None),
                InventoryItem.target_type == InventoryTargetType.INGREDIENT.value,
                InventoryItem.ingredient_id.is_not(None),
                remaining > 0,
            )
            .order_by(remaining.asc(), InventoryItem.purchase_date.asc(), InventoryItem.id.asc())
        )
    )
    return [
        item
        for item in raw_items
        if item.ingredient is not None
        and item.ingredient.family_id == context.family_id
        and _is_tracked_inventory_item(item)
        and _is_low_stock_batch(item)
    ]


def _load_food_low_stock_records(
    context: ToolContext,
    *,
    today: date,
    suggested_action: str | None = None,
    include_media: bool = True,
) -> list[dict[str, Any]]:
    """Evaluate ready-like Food low-stock on aggregated usable quantity in canonical unit."""
    remaining = _remaining_expression()
    batch_threshold_food_ids = {
        str(food_id)
        for food_id in context.db.scalars(
            select(InventoryItem.food_id)
            .where(
                InventoryItem.family_id == context.family_id,
                InventoryItem.target_type == InventoryTargetType.FOOD.value,
                InventoryItem.food_id.is_not(None),
                remaining > 0,
                InventoryItem.low_stock_threshold.is_not(None),
                InventoryItem.low_stock_threshold > 0,
            )
            .distinct()
        )
        if food_id is not None
    }
    threshold_condition = and_(
        Food.default_low_stock_threshold.is_not(None),
        Food.default_low_stock_threshold > 0,
    )
    if batch_threshold_food_ids:
        threshold_condition = or_(
            threshold_condition,
            Food.id.in_(sorted(batch_threshold_food_ids)),
        )
    configured_foods = list(
        context.db.scalars(
            select(Food)
            .where(
                Food.family_id == context.family_id,
                Food.archived_at.is_(None),
                Food.type.in_(READY_LIKE_FOOD_TYPE_VALUES),
                threshold_condition,
            )
            .order_by(Food.name.asc(), Food.id.asc())
        )
    )
    if not configured_foods:
        return []

    summaries = load_food_stock_summaries(
        context.db,
        family_id=context.family_id,
        foods=configured_foods,
        today=today,
    )
    media_map = (
        entity_media_map(
            context.db,
            family_id=context.family_id,
            entity_types={"food"},
            entity_ids=[food.id for food in configured_foods],
        )
        if include_media
        else {}
    )
    records: list[dict[str, Any]] = []
    for food in configured_foods:
        summary = summaries[food.id]
        threshold = (
            food.default_low_stock_threshold
            if food.default_low_stock_threshold is not None and food.default_low_stock_threshold > 0
            else max(
                (
                    batch.low_stock_threshold
                    for batch in summary.active_batches
                    if batch.low_stock_threshold is not None and batch.low_stock_threshold > 0
                ),
                default=None,
            )
        )
        if threshold is None or threshold <= 0:
            continue
        if summary.usable_quantity > threshold:
            continue

        unit = summary.unit or food_canonical_unit(food) or "份"
        if summary.usable_quantity <= 0:
            record = {
                "id": f"food:{food.id}",
                "sourceType": "food",
                "inventoryItemId": None,
                "ingredientId": None,
                "foodId": food.id,
                "name": food.name,
                "image": first_entity_media(media_map, "food", food.id),
                "quantity": "0",
                "unit": unit,
                "quantityTrackingMode": "track_quantity",
                "status": "out_of_stock",
                "displayStatus": "low_stock",
                "expiryDate": None,
                "daysUntilExpiry": None,
                "lowStockThreshold": decimal_text(threshold),
                "purchaseDate": "",
                "storageLocation": summary.primary_storage_location or food_canonical_storage(food),
                "rowVersion": row_version_int(food.row_version),
            }
        else:
            usable_batches = [
                batch
                for batch in summary.active_batches
                if batch.expiry_date is None or batch.expiry_date >= today
            ]
            lead_batch = usable_batches[0] if len(usable_batches) == 1 else None
            earliest_expiry = summary.earliest_usable_expiry_date
            days_until_expiry = (earliest_expiry - today).days if earliest_expiry else None
            status = (
                (lead_batch.status.value if hasattr(lead_batch.status, "value") else str(lead_batch.status))
                if lead_batch is not None
                else "food_stock"
            )
            record = {
                "id": lead_batch.id if lead_batch is not None else f"food:{food.id}",
                "sourceType": "food",
                "inventoryItemId": lead_batch.id if lead_batch is not None else None,
                "ingredientId": None,
                "foodId": food.id,
                "name": food.name,
                "image": first_entity_media(media_map, "food", food.id),
                "quantity": decimal_text(summary.usable_quantity),
                "unit": unit,
                "quantityTrackingMode": "track_quantity",
                "status": status,
                "displayStatus": "low_stock",
                "expiryDate": earliest_expiry.isoformat() if earliest_expiry else None,
                "daysUntilExpiry": days_until_expiry,
                "lowStockThreshold": decimal_text(threshold),
                "purchaseDate": lead_batch.purchase_date.isoformat() if lead_batch is not None else "",
                "storageLocation": (
                    (lead_batch.storage_location if lead_batch is not None else summary.primary_storage_location)
                    or food_canonical_storage(food)
                ),
                "rowVersion": row_version_int(
                    lead_batch.row_version if lead_batch is not None else food.row_version
                ),
            }
        if suggested_action:
            record["suggestedAction"] = suggested_action
        records.append(record)
    return records


def inventory_read_low_stock_items(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    limit = int(payload.get("limit") or 80)
    today = today_for_family(context.family_id)
    depleted_ingredient_records, ingredient_low_records = _load_ingredient_low_stock_records(
        context,
        today=today,
        suggested_action="restock",
    )
    presence_records = _presence_low_stock_records(
        context,
        today=today,
        suggested_action="restock",
    )
    food_low_stock_records = _load_food_low_stock_records(
        context,
        today=today,
        suggested_action="restock",
    )
    records = [
        *depleted_ingredient_records,
        *food_low_stock_records,
        *presence_records,
        *ingredient_low_records,
    ][:limit]
    return _with_inventory_card(
        {"queryFocus": "low_stock", "items": records, "count": len(records)},
        title="低库存提醒",
    )


_SUMMARY_DISPLAY_PRIORITY = {
    "expiring": 0,
    "low_stock": 1,
    "expired": 2,
    "available": 3,
}


def _summary_record_sort_key(record: dict[str, Any]) -> tuple[int, bool, int, str, str]:
    status = str(record.get("displayStatus") or "available")
    days = record.get("daysUntilExpiry")
    return (
        _SUMMARY_DISPLAY_PRIORITY.get(status, 3),
        days is None,
        int(days) if days is not None else 999999,
        str(record.get("name") or ""),
        str(record.get("id") or ""),
    )


def inventory_read_summary(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    today = today_for_family(context.family_id)
    days = int(payload.get("days") or 7)
    limit = int(payload.get("limit") or 80)
    remaining = _remaining_expression()

    overview = build_inventory_overview(
        context.db,
        family_id=context.family_id,
        scope="all",
        query="",
        today=today,
    )
    rows = [row for row in overview["items"] if row.get("tone") != "empty"]
    expiring_rows = [
        row
        for row in rows
        if row.get("days_until_expiry") is not None and 0 <= row["days_until_expiry"] <= days
    ]
    expired_count = sum(
        row.get("days_until_expiry") is not None and row["days_until_expiry"] < 0
        for row in rows
    )
    food_stock_count = sum(1 for row in rows if row.get("source_type") == "food")

    depleted_ingredient_records, remaining_ingredient_low_records = _load_ingredient_low_stock_records(
        context,
        today=today,
        include_media=True,
    )
    presence_low_records = _presence_low_stock_records(
        context,
        today=today,
        include_media=False,
    )
    food_low_records = _load_food_low_stock_records(
        context,
        today=today,
        include_media=True,
    )
    low_stock_ingredient_by_id = {
        str(record["ingredientId"]): record
        for record in remaining_ingredient_low_records
        if record.get("ingredientId")
    }
    low_stock_food_by_id = {
        str(record["foodId"]): record
        for record in food_low_records
        if record.get("foodId")
    }

    active_items = list(
        context.db.scalars(
            select(InventoryItem)
            .options(
                selectinload(InventoryItem.ingredient),
                selectinload(InventoryItem.food),
            )
            .where(
                InventoryItem.family_id == context.family_id,
                remaining > 0,
            )
            .order_by(
                InventoryItem.expiry_date.is_(None),
                InventoryItem.expiry_date.asc(),
                InventoryItem.purchase_date.asc(),
                InventoryItem.id.asc(),
            )
        )
    )
    active_items = [item for item in active_items if _is_tracked_inventory_item(item)]

    states = list(
        context.db.scalars(
            select(IngredientInventoryState)
            .where(IngredientInventoryState.family_id == context.family_id)
            .order_by(
                IngredientInventoryState.updated_at.desc(),
                IngredientInventoryState.ingredient_id.asc(),
            )
        )
    )
    presence_ingredients = (
        {
            ingredient.id: ingredient
            for ingredient in context.db.scalars(
                select(Ingredient).where(
                    Ingredient.family_id == context.family_id,
                    Ingredient.archived_at.is_(None),
                    Ingredient.id.in_([state.ingredient_id for state in states]),
                )
            )
        }
        if states
        else {}
    )
    media_map = _unified_media_map(
        context.db,
        family_id=context.family_id,
        items=active_items,
        extra_ingredient_ids=list(presence_ingredients),
    )

    ingredient_batches: dict[str, list[InventoryItem]] = {}
    food_batches: dict[str, list[InventoryItem]] = {}
    for item in active_items:
        if item.target_type == InventoryTargetType.INGREDIENT.value and item.ingredient_id:
            ingredient_batches.setdefault(item.ingredient_id, []).append(item)
        elif item.target_type == InventoryTargetType.FOOD.value and item.food_id:
            food_batches.setdefault(item.food_id, []).append(item)

    aggregated_records: list[dict[str, Any]] = []
    usable_entity_count = 0

    for ingredient_id, batches in ingredient_batches.items():
        ingredient = batches[0].ingredient
        if ingredient is None:
            continue
        usable_batches = [
            batch for batch in batches if batch.expiry_date is None or batch.expiry_date >= today
        ]
        if usable_batches:
            usable_entity_count += 1
            lead_batch = usable_batches[0]
            total_qty, unit, in_default_unit, _ = _aggregate_ingredient_batches_quantity(usable_batches, ingredient)
            earliest_expiry = lead_batch.expiry_date
            days_until_expiry = (earliest_expiry - today).days if earliest_expiry else None
            low_record = low_stock_ingredient_by_id.get(ingredient_id)
            if days_until_expiry is not None and 0 <= days_until_expiry <= days:
                display_status = "expiring"
            elif low_record is not None:
                display_status = "low_stock"
            else:
                display_status = "available"
            status = lead_batch.status.value if hasattr(lead_batch.status, "value") else str(lead_batch.status)
            aggregated_records.append(
                {
                    "id": lead_batch.id,
                    "sourceType": "ingredient",
                    "foodId": None,
                    "ingredientId": ingredient.id,
                    "inventoryItemId": lead_batch.id,
                    "name": ingredient.name,
                    "image": first_entity_media(media_map, "ingredient", ingredient.id),
                    "quantity": decimal_text(total_qty),
                    "unit": unit,
                    "quantityTrackingMode": "track_quantity",
                    "status": status,
                    "displayStatus": display_status,
                    "expiryDate": earliest_expiry.isoformat() if earliest_expiry else None,
                    "daysUntilExpiry": days_until_expiry,
                    "lowStockThreshold": _summary_low_stock_threshold(
                        ingredient,
                        lead_batch,
                        unit=unit,
                        in_default_unit=in_default_unit,
                        low_record=low_record,
                    ),
                    "purchaseDate": lead_batch.purchase_date.isoformat(),
                    "storageLocation": lead_batch.storage_location or ingredient.default_storage,
                    "rowVersion": row_version_int(lead_batch.row_version),
                }
            )
        else:
            lead_expired = batches[0]
            total_qty, unit, in_default_unit, _ = _aggregate_ingredient_batches_quantity(batches, ingredient)
            earliest_expiry = lead_expired.expiry_date
            days_until_expiry = (earliest_expiry - today).days if earliest_expiry else None
            status = lead_expired.status.value if hasattr(lead_expired.status, "value") else str(lead_expired.status)
            aggregated_records.append(
                {
                    "id": lead_expired.id,
                    "sourceType": "ingredient",
                    "foodId": None,
                    "ingredientId": ingredient.id,
                    "inventoryItemId": lead_expired.id,
                    "name": ingredient.name,
                    "image": first_entity_media(media_map, "ingredient", ingredient.id),
                    "quantity": decimal_text(total_qty),
                    "unit": unit,
                    "quantityTrackingMode": "track_quantity",
                    "status": status,
                    "displayStatus": "expired",
                    "expiryDate": earliest_expiry.isoformat() if earliest_expiry else None,
                    "daysUntilExpiry": days_until_expiry,
                    "lowStockThreshold": _summary_low_stock_threshold(
                        ingredient,
                        lead_expired,
                        unit=unit,
                        in_default_unit=in_default_unit,
                    ),
                    "purchaseDate": lead_expired.purchase_date.isoformat(),
                    "storageLocation": lead_expired.storage_location or ingredient.default_storage,
                    "rowVersion": row_version_int(lead_expired.row_version),
                }
            )

    for state in states:
        ingredient = presence_ingredients.get(state.ingredient_id)
        if ingredient is None or tracks_quantity(ingredient):
            continue
        if not state_is_physically_present(state):
            continue
        record = inventory_state_record(state, ingredient, media_map, today=today)
        days_until_expiry = record.get("daysUntilExpiry")
        if days_until_expiry is not None and days_until_expiry < 0:
            record["displayStatus"] = "expired"
        else:
            usable_entity_count += 1
            if days_until_expiry is not None and 0 <= days_until_expiry <= days:
                record["displayStatus"] = "expiring"
            elif state.availability_level is InventoryAvailabilityLevel.LOW:
                record["displayStatus"] = "low_stock"
            else:
                record["displayStatus"] = "available"
        aggregated_records.append(record)

    for food_id, batches in food_batches.items():
        food = batches[0].food
        if food is None:
            continue
        food_summary = summarize_food_from_batches(food, batches, today=today)
        usable_batches = [
            batch
            for batch in food_summary.active_batches
            if batch.expiry_date is None or batch.expiry_date >= today
        ]
        unit = food_summary.unit or food_canonical_unit(food) or "份"
        if usable_batches:
            usable_entity_count += 1
            lead_batch = usable_batches[0]
            earliest_expiry = food_summary.earliest_usable_expiry_date
            days_until_expiry = (earliest_expiry - today).days if earliest_expiry else None
            low_record = low_stock_food_by_id.get(food_id)
            if days_until_expiry is not None and 0 <= days_until_expiry <= days:
                display_status = "expiring"
            elif low_record is not None:
                display_status = "low_stock"
            else:
                display_status = "available"
            status = lead_batch.status.value if hasattr(lead_batch.status, "value") else str(lead_batch.status)
            aggregated_records.append(
                {
                    "id": lead_batch.id,
                    "sourceType": "food",
                    "foodId": food.id,
                    "ingredientId": None,
                    "inventoryItemId": lead_batch.id,
                    "name": food.name,
                    "image": first_entity_media(media_map, "food", food.id),
                    "quantity": decimal_text(food_summary.usable_quantity),
                    "unit": unit,
                    "quantityTrackingMode": "track_quantity",
                    "status": status,
                    "displayStatus": display_status,
                    "expiryDate": earliest_expiry.isoformat() if earliest_expiry else None,
                    "daysUntilExpiry": days_until_expiry,
                    "lowStockThreshold": (
                        low_record.get("lowStockThreshold")
                        if low_record is not None
                        else decimal_text(food.default_low_stock_threshold)
                        if food.default_low_stock_threshold is not None
                        else decimal_text(lead_batch.low_stock_threshold)
                        if lead_batch.low_stock_threshold is not None
                        else None
                    ),
                    "purchaseDate": lead_batch.purchase_date.isoformat(),
                    "storageLocation": lead_batch.storage_location or food_summary.primary_storage_location or food_canonical_storage(food),
                    "rowVersion": row_version_int(lead_batch.row_version),
                }
            )
        else:
            lead_expired = food_summary.active_batches[0] if food_summary.active_batches else batches[0]
            expired_qty = (
                food_summary.total_quantity
                if food_summary.total_quantity is not None
                else sum((remaining_quantity(batch) for batch in batches), Decimal("0"))
            )
            earliest_expiry = food_summary.earliest_expiry_date
            days_until_expiry = (earliest_expiry - today).days if earliest_expiry else None
            status = lead_expired.status.value if hasattr(lead_expired.status, "value") else str(lead_expired.status)
            aggregated_records.append(
                {
                    "id": lead_expired.id,
                    "sourceType": "food",
                    "foodId": food.id,
                    "ingredientId": None,
                    "inventoryItemId": lead_expired.id,
                    "name": food.name,
                    "image": first_entity_media(media_map, "food", food.id),
                    "quantity": decimal_text(expired_qty),
                    "unit": unit,
                    "quantityTrackingMode": "track_quantity",
                    "status": status,
                    "displayStatus": "expired",
                    "expiryDate": earliest_expiry.isoformat() if earliest_expiry else None,
                    "daysUntilExpiry": days_until_expiry,
                    "lowStockThreshold": (
                        decimal_text(food.default_low_stock_threshold)
                        if food.default_low_stock_threshold is not None
                        else decimal_text(lead_expired.low_stock_threshold)
                        if lead_expired.low_stock_threshold is not None
                        else None
                    ),
                    "purchaseDate": lead_expired.purchase_date.isoformat(),
                    "storageLocation": lead_expired.storage_location or food_summary.primary_storage_location or food_canonical_storage(food),
                    "rowVersion": row_version_int(lead_expired.row_version),
                }
            )

    represented_ingredients = {
        str(record["ingredientId"])
        for record in aggregated_records
        if record.get("sourceType") == "ingredient" and record.get("ingredientId")
    }
    represented_foods = {
        str(record["foodId"])
        for record in aggregated_records
        if record.get("sourceType") == "food" and record.get("foodId")
    }
    for record in depleted_ingredient_records:
        if str(record.get("ingredientId") or "") not in represented_ingredients:
            aggregated_records.append(record)
    for record in food_low_records:
        if record.get("status") == "out_of_stock" and str(record.get("foodId") or "") not in represented_foods:
            aggregated_records.append(record)

    aggregated_records.sort(key=_summary_record_sort_key)
    records = aggregated_records[:limit]
    low_stock_count = (
        len(depleted_ingredient_records)
        + len(remaining_ingredient_low_records)
        + len(presence_low_records)
        + len(food_low_records)
    )
    data = {
        "queryFocus": "overview",
        "count": len(records),
        "availableCount": usable_entity_count,
        "expiringCount": len(expiring_rows),
        "expiredCount": expired_count,
        "lowStockCount": low_stock_count,
        "foodStockCount": food_stock_count,
        "items": records,
    }
    return {**data, "card": _inventory_summary_card(data, title="库存概览")}


def inventory_read(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    view = str(payload.get("view") or "summary").strip() or "summary"
    if view == "summary":
        return inventory_read_summary(context, payload)
    if view == "available":
        return inventory_read_available_items(context, payload)
    if view == "expiring":
        return inventory_read_expiring_items(context, payload)
    if view == "expired":
        return inventory_read_expired_items(context, payload)
    if view == "low_stock":
        return inventory_read_low_stock_items(context, payload)
    raise ToolExecutionError(
        f"不支持的库存视图 view={view!r}，仅支持 summary/available/expiring/expired/low_stock。",
        code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
    )


def inventory_create_operation_draft(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    draft = payload.get("draft") if isinstance(payload.get("draft"), dict) else {}
    normalized = normalize_inventory_operation_draft(context.db, family_id=context.family_id, payload=draft)
    return {"draft": normalized, "itemCount": len(normalized["operations"])}


def register_inventory_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolDefinition(
            name="inventory.read",
            display_name="家庭库存",
            description=(
                "按视图读取当前家庭库存：view=summary 返回库存概览计数与代表项；"
                "available 返回可用库存；expiring 返回临期食材；expired 返回已过期仍有余量批次；"
                "low_stock 返回低库存待补货项。"
            ),
            input_schema=INVENTORY_READ_INPUT,
            output_schema=INVENTORY_READ_OUTPUT,
            permission="family:read",
            side_effect="read",
            concurrency_mode="parallel_safe",
            handler=inventory_read,
            terminal_output=True,
            followup_hint="库存结果卡可作为库存查询的终态输出。",
            output_types=["inventory_summary"],
        )
    )
    register_tool(
        registry,
        name="inventory.create_operation_draft",
        display_name="库存处理确认表单",
        description=(
            "生成消耗（consume）或销毁（dispose）现有库存的可编辑草稿，不直接写入业务表。"
            "支持食材（targetType='ingredient'+ingredientId）和成品食物（targetType='food'+foodId）；"
            "consume 可省略 inventoryItemId 由系统按先到期先出扣减，dispose 必须指定 inventoryItemId 与 reason（整批销毁可设 disposeAll=true）。"
            "采购入库请改用 inventory.create_intake_draft，draftType/schemaVersion 可省略。"
        ),
        side_effect="draft",
        handler=inventory_create_operation_draft,
        input_schema=draft_input_schema(INVENTORY_OPERATION_DRAFT_INPUT_SCHEMA),
        output_schema=draft_output_schema(INVENTORY_OPERATION_DRAFT_SCHEMA),
        draft_types=["inventory_operation"],
        allow_strict_mode=True,
    )
