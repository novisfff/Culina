from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import InventoryAvailabilityLevel, InventoryTargetType
from app.models.domain import Ingredient, IngredientInventoryState, InventoryItem, MediaAsset
from app.repos.media import populate_food_media_fallback
from app.services.clock import today_for_family
from app.services.inventory_usage import remaining_quantity, tracks_quantity
from app.services.serializers import group_media_by_entity, serialize_media_reference


def decimal_text(value: Decimal | int | float | None) -> str:
    if value is None:
        return "0"
    return f"{float(value):g}"


def row_version_int(value: Any) -> int:
    return 1 if value is None else int(value)


def entity_media_map(
    db: Session,
    *,
    family_id: str,
    entity_types: set[str],
    entity_ids: list[str],
) -> dict[tuple[str, str], list[MediaAsset]]:
    ids = list(dict.fromkeys(item for item in entity_ids if item))
    if not ids:
        return {}
    assets = list(
        db.scalars(
            select(MediaAsset).where(
                MediaAsset.family_id == family_id,
                MediaAsset.entity_type.in_(entity_types),
                MediaAsset.entity_id.in_(ids),
            )
        )
    )
    media_map = group_media_by_entity(assets)
    if "food" in entity_types:
        populate_food_media_fallback(
            db,
            family_id=family_id,
            media_map=media_map,
            food_ids=ids,
        )
    return media_map


def first_entity_media(
    media_map: dict[tuple[str, str], list[MediaAsset]],
    entity_type: str,
    entity_id: str,
) -> dict[str, Any] | None:
    assets = media_map.get((entity_type, entity_id), [])
    if not assets:
        return None
    media = serialize_media_reference(assets[0])
    created_at = media.get("created_at")
    if hasattr(created_at, "isoformat"):
        media["created_at"] = created_at.isoformat()
    return media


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


def inventory_record(
    item: InventoryItem,
    media_map: dict | None = None,
    *,
    today=None,
    suggested_action: str | None = None,
    food_low_stock_ids: set[str] | None = None,
    ingredient_low_stock_ids: set[str] | None = None,
) -> dict[str, Any]:
    status = item.status.value if hasattr(item.status, "value") else str(item.status)
    remaining = remaining_quantity(item)
    resolved_today = today or today_for_family(item.family_id)
    days_until_expiry = (item.expiry_date - resolved_today).days if item.expiry_date else None

    if item.target_type == InventoryTargetType.FOOD.value:
        threshold = _effective_item_low_stock_threshold(item)
        if food_low_stock_ids is not None:
            is_low_stock = bool(item.food_id and item.food_id in food_low_stock_ids)
        else:
            is_low_stock = threshold is not None and threshold > 0 and remaining <= threshold
        display_status = (
            "expired"
            if days_until_expiry is not None and days_until_expiry < 0
            else "expiring"
            if days_until_expiry is not None and days_until_expiry <= 7
            else "low_stock"
            if is_low_stock
            else "available"
        )
        record = {
            "id": item.id,
            "sourceType": "food",
            "foodId": item.food_id,
            "ingredientId": None,
            "inventoryItemId": item.id,
            "name": item.food.name if item.food else (item.food_id or ""),
            "image": first_entity_media(media_map or {}, "food", item.food_id) if item.food_id else None,
            "quantity": decimal_text(remaining),
            "unit": item.unit,
            "quantityTrackingMode": "track_quantity",
            "status": status,
            "displayStatus": display_status,
            "expiryDate": item.expiry_date.isoformat() if item.expiry_date else None,
            "daysUntilExpiry": days_until_expiry,
            "lowStockThreshold": decimal_text(threshold) if threshold is not None else None,
            "purchaseDate": item.purchase_date.isoformat(),
            "storageLocation": item.storage_location,
            "rowVersion": row_version_int(item.row_version),
        }
        if suggested_action:
            record["suggestedAction"] = suggested_action
        return record

    quantity_tracking_mode = (
        item.ingredient.quantity_tracking_mode.value
        if item.ingredient and hasattr(item.ingredient.quantity_tracking_mode, "value")
        else str(item.ingredient.quantity_tracking_mode)
        if item.ingredient
        else "track_quantity"
    )
    is_tracked = item.ingredient is None or tracks_quantity(item.ingredient)
    if ingredient_low_stock_ids is not None:
        is_low_stock = bool(is_tracked and item.ingredient_id and item.ingredient_id in ingredient_low_stock_ids)
    else:
        is_low_stock = (
            is_tracked
            and item.low_stock_threshold is not None
            and item.low_stock_threshold > 0
            and remaining <= item.low_stock_threshold
        )
    display_status = (
        "expired"
        if days_until_expiry is not None and days_until_expiry < 0
        else "expiring"
        if days_until_expiry is not None and days_until_expiry <= 7
        else "low_stock"
        if is_low_stock
        else "available"
    )
    record = {
        "id": item.id,
        "sourceType": "ingredient",
        "foodId": None,
        "ingredientId": item.ingredient_id,
        "inventoryItemId": item.id,
        "name": item.ingredient.name if item.ingredient else item.ingredient_id,
        "image": first_entity_media(media_map or {}, "ingredient", item.ingredient_id),
        "quantity": decimal_text(remaining) if is_tracked else "已有",
        "unit": item.unit if is_tracked else "",
        "quantityTrackingMode": quantity_tracking_mode,
        "status": status,
        "displayStatus": display_status,
        "expiryDate": item.expiry_date.isoformat() if item.expiry_date else None,
        "daysUntilExpiry": days_until_expiry,
        "lowStockThreshold": decimal_text(item.low_stock_threshold) if item.low_stock_threshold is not None else None,
        "purchaseDate": item.purchase_date.isoformat(),
        "storageLocation": item.storage_location,
        "rowVersion": row_version_int(item.row_version),
    }
    if suggested_action:
        record["suggestedAction"] = suggested_action
    return record


def inventory_state_record(
    state: IngredientInventoryState,
    ingredient: Ingredient,
    media_map: dict | None = None,
    *,
    today=None,
    suggested_action: str | None = None,
) -> dict[str, Any]:
    status = state.inventory_status.value if hasattr(state.inventory_status, "value") else str(state.inventory_status)
    resolved_today = today or today_for_family(state.family_id)
    days_until_expiry = (state.expiry_date - resolved_today).days if state.expiry_date else None
    if days_until_expiry is not None and days_until_expiry < 0:
        display_status = "expired"
    elif days_until_expiry is not None and days_until_expiry <= 7:
        display_status = "expiring"
    elif state.availability_level is InventoryAvailabilityLevel.LOW:
        display_status = "low_stock"
    else:
        display_status = "available"
    quantity_label = {
        InventoryAvailabilityLevel.LOW: "偏低",
        InventoryAvailabilityLevel.SUFFICIENT: "充足",
        InventoryAvailabilityLevel.ABSENT: "没有",
    }.get(state.availability_level, "已有")
    record = {
        "id": f"ingredient-state:{state.id}",
        "sourceType": "ingredient",
        "foodId": None,
        "ingredientId": ingredient.id,
        "inventoryItemId": None,
        "name": ingredient.name,
        "image": first_entity_media(media_map or {}, "ingredient", ingredient.id),
        "quantity": quantity_label,
        "unit": "",
        "quantityTrackingMode": "not_track_quantity",
        "status": status,
        "displayStatus": display_status,
        "expiryDate": state.expiry_date.isoformat() if state.expiry_date else None,
        "daysUntilExpiry": days_until_expiry,
        "lowStockThreshold": None,
        "purchaseDate": state.purchase_date.isoformat() if state.purchase_date else "",
        "storageLocation": state.storage_location,
        "rowVersion": row_version_int(state.row_version),
    }
    if suggested_action:
        record["suggestedAction"] = suggested_action
    return record
