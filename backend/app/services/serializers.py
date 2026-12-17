from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
import math
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.services.food_inventory import FoodStockSummary

from app.core.utils import utcnow
from app.models.domain import (
    ActivityLog,
    AIConversation,
    AIAgentRun,
    AIApprovalRequest,
    AIMessage,
    AIOperation,
    AIRunCancelRequest,
    AIRunChangeset,
    AIRunEvent,
    AITaskDraft,
    Family,
    Food,
    FoodPlanItem,
    Ingredient,
    IngredientInventoryState,
    InventoryItem,
    MealLog,
    MediaAsset,
    Membership,
    Recipe,
    RecipeCookLog,
    FoodScene,
    ShoppingListItem,
    User,
)
from app.services.ai_contracts.result_hydration import hydrate_operation_result_server_now
from app.services.ai_contracts.status import normalize_draft_status, normalize_operation_status
from app.services.food_stock_quantity import normalize_food_stock_quantity
from app.services.ingredient_units import quantize_quantity, serialize_unit_conversions
from app.services.media import signed_media_content_access, signed_media_variants


def _to_float(value: Decimal | float | int | None) -> float:
    if value is None:
        return 0.0
    return float(value)


def _serialize_step_ingredients(raw_items: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    result: list[dict[str, Any]] = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("ingredient_name") or "").strip()
        if not name:
            continue
        raw_qty = entry.get("quantity")
        quantity: float | None = None
        if raw_qty is not None and not isinstance(raw_qty, bool):
            try:
                parsed = float(raw_qty)
            except (TypeError, ValueError):
                parsed = 0.0
            if math.isfinite(parsed) and parsed > 0:
                quantity = parsed
        result.append(
            {
                "ingredient_name": name,
                "quantity": quantity,
                "unit": str(entry.get("unit") or "").strip(),
                "note": str(entry.get("note") or "").strip(),
            }
        )
    return result


def _serialize_step_images(
    raw_items: Any,
    assets_by_id: dict[str, MediaAsset],
) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        media_id = str(entry.get("media_id") or "").strip()
        if not media_id or media_id in seen:
            continue
        asset = assets_by_id.get(media_id)
        if asset is None:
            continue
        seen.add(media_id)
        result.append(
            {
                "media_id": media_id,
                "caption": str(entry.get("caption") or "").strip()[:80],
                "image": serialize_media(asset),
            }
        )
        if len(result) >= 3:
            break
    return result


def _to_optional_float(value: Decimal | float | int | None) -> float | None:
    if value is None:
        return None
    return float(value)


def _utc_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _remaining_quantity(
    quantity: Decimal | float | int | None,
    consumed_quantity: Decimal | float | int | None,
    disposed_quantity: Decimal | float | int | None = None,
) -> float:
    quantity_value = Decimal(str(quantity or 0))
    consumed_value = Decimal(str(consumed_quantity or 0))
    disposed_value = Decimal(str(disposed_quantity or 0))
    return float(max(quantity_value - consumed_value - disposed_value, Decimal("0")))


def serialize_media(asset: MediaAsset) -> dict:
    original_access = signed_media_content_access(asset, "original")
    return {
        "id": asset.id,
        "name": asset.name,
        **original_access,
        "source": asset.source,
        "alt": asset.alt,
        "generation_mode": asset.generation_mode,
        "reference_media_id": asset.reference_media_id,
        "style_key": asset.style_key,
        "prompt_version": asset.prompt_version,
        "variants": signed_media_variants(asset),
        "created_at": _utc_datetime(asset.created_at),
        "created_by": asset.created_by,
    }


def serialize_media_reference(asset: MediaAsset) -> dict:
    """Serialize durable media identity without persisting a transport credential."""
    return {
        "media_reference": True,
        "id": asset.id,
        "name": asset.name,
        "source": asset.source,
        "alt": asset.alt,
        "generation_mode": asset.generation_mode,
        "reference_media_id": asset.reference_media_id,
        "style_key": asset.style_key,
        "prompt_version": asset.prompt_version,
        "created_at": _utc_datetime(asset.created_at),
        "created_by": asset.created_by,
    }


def group_media_by_entity(assets: list[MediaAsset]) -> dict[tuple[str, str], list[MediaAsset]]:
    grouped: dict[tuple[str, str], list[MediaAsset]] = defaultdict(list)
    for asset in assets:
        if asset.entity_type and asset.entity_id:
            grouped[(asset.entity_type, asset.entity_id)].append(asset)
    return grouped


def serialize_user(user: User, media_map: dict[tuple[str, str], list[MediaAsset]] | None = None) -> dict:
    media = (media_map or {}).get(("user", user.id), [])
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "email": user.email,
        "phone": user.phone,
        "avatar_seed": user.avatar_seed,
        "avatar_image": serialize_media(media[0]) if media else None,
        "must_change_password": bool(getattr(user, "must_change_password", False)),
    }


def serialize_membership(membership: Membership) -> dict:
    return {
        "id": membership.id,
        "family_id": membership.family_id,
        "user_id": membership.user_id,
        "role": membership.role,
        "status": membership.status.value if hasattr(membership.status, "value") else membership.status,
        "food_preferences": list(getattr(membership, "food_preferences", None) or []),
        "food_avoidances": list(getattr(membership, "food_avoidances", None) or []),
    }


def serialize_family(
    family: Family,
    media_map: dict[tuple[str, str], list[MediaAsset]] | None = None,
) -> dict:
    media = (media_map or {}).get(("family", family.id), [])
    return {
        "id": family.id,
        "name": family.name,
        "motto": family.motto,
        "location": family.location,
        "food_preferences": list(family.food_preferences or []),
        "food_avoidances": list(family.food_avoidances or []),
        "image": serialize_media(media[0]) if media else None,
        "created_at": _utc_datetime(family.created_at),
        "updated_at": _utc_datetime(family.updated_at),
    }


def serialize_member(user: User, membership: Membership, media_map: dict[tuple[str, str], list[MediaAsset]] | None = None) -> dict:
    return {
        **serialize_user(user, media_map),
        "role": membership.role,
        "status": membership.status.value if hasattr(membership.status, "value") else membership.status,
        "food_preferences": list(getattr(membership, "food_preferences", None) or []),
        "food_avoidances": list(getattr(membership, "food_avoidances", None) or []),
    }


def serialize_ingredient(ingredient: Ingredient, media_map: dict[tuple[str, str], list[MediaAsset]]) -> dict:
    media = media_map.get(("ingredient", ingredient.id), [])
    return {
        "id": ingredient.id,
        "family_id": ingredient.family_id,
        "name": ingredient.name,
        "category": ingredient.category,
        "default_unit": ingredient.default_unit,
        "unit_conversions": serialize_unit_conversions(ingredient.default_unit, ingredient.unit_conversions),
        "quantity_tracking_mode": ingredient.quantity_tracking_mode.value if hasattr(ingredient.quantity_tracking_mode, "value") else ingredient.quantity_tracking_mode,
        "default_storage": ingredient.default_storage,
        "default_expiry_mode": ingredient.default_expiry_mode,
        "default_expiry_days": ingredient.default_expiry_days,
        "default_low_stock_threshold": _to_optional_float(ingredient.default_low_stock_threshold),
        "notes": ingredient.notes,
        "image": serialize_media(media[0]) if media else None,
        "archived_at": _utc_datetime(getattr(ingredient, "archived_at", None)),
        "row_version": int(ingredient.row_version),
        "created_at": _utc_datetime(ingredient.created_at),
        "updated_at": _utc_datetime(ingredient.updated_at),
        "created_by": ingredient.created_by,
        "updated_by": ingredient.updated_by,
    }


def serialize_inventory_item(item: InventoryItem) -> dict:
    raw_target_type = item.target_type.value if hasattr(item.target_type, "value") else item.target_type
    target_type = "food" if raw_target_type == "food" or (item.food_id and not item.ingredient_id) else "ingredient"
    matched_ingredient = (
        item.ingredient
        if item.ingredient is not None and item.ingredient.family_id == item.family_id
        else None
    )
    matched_food = (
        item.food
        if item.food is not None and item.food.family_id == item.family_id
        else None
    )
    return {
        "id": item.id,
        "family_id": item.family_id,
        "target_type": target_type,
        "ingredient_id": item.ingredient_id if target_type == "ingredient" else None,
        "ingredient_name": matched_ingredient.name if matched_ingredient else "",
        "food_id": item.food_id if target_type == "food" and matched_food is not None else None,
        "food_name": matched_food.name if matched_food is not None else None,
        "quantity_tracking_mode": (
            matched_ingredient.quantity_tracking_mode.value
            if matched_ingredient and hasattr(matched_ingredient.quantity_tracking_mode, "value")
            else matched_ingredient.quantity_tracking_mode
            if matched_ingredient
            else "track_quantity"
        ),
        "quantity": _to_float(item.quantity),
        "consumed_quantity": _to_float(item.consumed_quantity),
        "disposed_quantity": _to_float(item.disposed_quantity),
        "remaining_quantity": _remaining_quantity(item.quantity, item.consumed_quantity, item.disposed_quantity),
        "unit": item.unit,
        "entered_quantity": _to_optional_float(item.entered_quantity),
        "entered_unit": item.entered_unit,
        "status": item.status,
        "purchase_date": item.purchase_date,
        "expiry_date": item.expiry_date,
        "storage_location": item.storage_location,
        "notes": item.notes,
        "low_stock_threshold": _to_float(item.low_stock_threshold),
        "created_at": _utc_datetime(item.created_at),
        "updated_at": _utc_datetime(item.updated_at),
        "created_by": item.created_by,
        "updated_by": item.updated_by,
        "row_version": item.row_version,
        "expiry_alert_snoozed_until": item.expiry_alert_snoozed_until,
        "expiry_reviewed_at": _utc_datetime(item.expiry_reviewed_at),
        "expiry_reviewed_by": item.expiry_reviewed_by,
        "last_confirmed_at": _utc_datetime(item.last_confirmed_at),
        "last_confirmed_by": item.last_confirmed_by,
        "last_confirmation_source": item.last_confirmation_source,
    }


def serialize_ingredient_inventory_state(state: IngredientInventoryState) -> dict:
    return {
        "id": state.id,
        "family_id": state.family_id,
        "ingredient_id": state.ingredient_id,
        "availability_level": state.availability_level,
        "inventory_status": state.inventory_status,
        "purchase_date": state.purchase_date,
        "expiry_date": state.expiry_date,
        "storage_location": state.storage_location,
        "notes": state.notes,
        "expiry_alert_snoozed_until": state.expiry_alert_snoozed_until,
        "expiry_reviewed_at": _utc_datetime(state.expiry_reviewed_at),
        "expiry_reviewed_by": state.expiry_reviewed_by,
        "last_confirmed_at": _utc_datetime(state.last_confirmed_at),
        "last_confirmed_by": state.last_confirmed_by,
        "last_confirmation_source": state.last_confirmation_source,
        "row_version": state.row_version,
        "created_at": _utc_datetime(state.created_at),
        "updated_at": _utc_datetime(state.updated_at),
    }


def serialize_shopping_item(item: ShoppingListItem) -> dict:
    if item.food_id:
        target_type = "food"
    elif item.ingredient_id:
        target_type = "ingredient"
    else:
        target_type = "free_text"
    return {
        "id": item.id,
        "family_id": item.family_id,
        "ingredient_id": item.ingredient_id,
        "food_id": item.food_id,
        "target_type": target_type,
        "title": item.title,
        "quantity": _to_float(item.quantity),
        "unit": item.unit,
        "quantity_mode": item.quantity_mode.value if hasattr(item.quantity_mode, "value") else item.quantity_mode,
        "display_label": item.display_label,
        "reason": item.reason,
        "done": item.done,
        "created_at": _utc_datetime(item.created_at),
        "updated_at": _utc_datetime(item.updated_at),
        "created_by": item.created_by,
        "updated_by": item.updated_by,
        "row_version": item.row_version,
    }


def serialize_recipe(
    recipe: Recipe,
    media_map: dict[tuple[str, str], list[MediaAsset]],
    *,
    user_id: str | None = None,
    user_role: object | None = None,
    now: datetime | None = None,
    availability: dict | None = None,
) -> dict:
    active_cook_logs = [
        item
        for item in list(recipe.cook_logs)
        if getattr(item, "status", "applied") != "reverted"
    ]
    recent_cook_logs = list(active_cook_logs[:5])
    recent_cook_log_ids = {item.id for item in recent_cook_logs}
    for item in active_cook_logs[5:]:
        if item.id not in recent_cook_log_ids and _compute_cook_log_can_revert(
            item,
            user_id=user_id,
            user_role=user_role,
            now=now,
        ):
            recent_cook_logs.append(item)
            recent_cook_log_ids.add(item.id)
    step_assets_by_id: dict[str, MediaAsset] = {
        asset.id: asset
        for asset in (
            *media_map.get(("recipe", recipe.id), []),
            *media_map.get(("recipe_step", recipe.id), []),
        )
    }
    return {
        "id": recipe.id,
        "family_id": recipe.family_id,
        "title": recipe.title,
        "servings": recipe.servings,
        "prep_minutes": recipe.prep_minutes,
        "difficulty": recipe.difficulty,
        "ingredient_items": [
            {
                "id": item.id,
                "ingredient_id": item.ingredient_id,
                "ingredient_name": item.ingredient_name,
                "quantity": _to_float(item.quantity),
                "unit": item.unit,
                "note": item.note,
            }
            for item in recipe.ingredient_items
        ],
        "steps": [
            {
                "id": step.id,
                "title": step.title or "",
                "text": step.text,
                "icon": step.icon or "pan",
                "summary": step.summary or "",
                "estimated_minutes": step.estimated_minutes,
                "tip": step.tip or "",
                "key_points": step.key_points or [],
                "step_ingredients": _serialize_step_ingredients(getattr(step, "step_ingredients", None)),
                "step_images": _serialize_step_images(getattr(step, "step_images", None), step_assets_by_id),
            }
            for step in recipe.steps
        ],
        "tips": recipe.tips,
        "scene_tags": list(recipe.scene_tags or []),
        "images": [serialize_media(asset) for asset in media_map.get(("recipe", recipe.id), [])],
        "cook_logs": [
            serialize_recipe_cook_log(
                item,
                user_id=user_id,
                user_role=user_role,
                now=now,
            )
            for item in recent_cook_logs
        ],
        "availability": (
            {key: value for key, value in availability.items() if key != "plan_count"}
            if availability is not None
            else None
        ),
        "archived_at": _utc_datetime(getattr(recipe, "archived_at", None)),
        "row_version": 1 if recipe.row_version is None else int(recipe.row_version),
        "created_at": _utc_datetime(recipe.created_at),
        "updated_at": _utc_datetime(recipe.updated_at),
        "created_by": recipe.created_by,
        "updated_by": recipe.updated_by,
    }


def _compute_cook_log_can_revert(
    item: RecipeCookLog,
    *,
    user_id: str | None,
    user_role: object | None,
    now: datetime | None,
) -> bool:
    if user_id is None:
        return False
    status_value = getattr(item, "status", "applied") or "applied"
    if status_value != "applied":
        return False
    if not getattr(item, "meal_log_id", None) or not getattr(item, "created_meal_entry_id", None):
        return False
    deadline = _utc_datetime(getattr(item, "revertible_until", None))
    if deadline is None:
        return False
    current = _utc_datetime(now) if now is not None else datetime.now(UTC)
    if current is None or current > deadline:
        return False
    role_value = user_role.value if hasattr(user_role, "value") else str(user_role or "")
    return item.created_by == user_id or role_value == "owner"


def serialize_recipe_cook_log(
    item: RecipeCookLog,
    *,
    user_id: str | None = None,
    user_role: object | None = None,
    now: datetime | None = None,
) -> dict:
    return {
        "id": item.id,
        "family_id": item.family_id,
        "recipe_id": item.recipe_id,
        "meal_log_id": item.meal_log_id,
        "cook_date": item.cook_date,
        "meal_type": item.meal_type,
        "servings": _to_float(item.servings),
        "result_note": item.result_note,
        "adjustments": item.adjustments,
        "rating": item.rating,
        "status": getattr(item, "status", "applied") or "applied",
        "inventory_operation_id": getattr(item, "inventory_operation_id", None),
        "food_plan_item_id": getattr(item, "food_plan_item_id", None),
        "revertible_until": _utc_datetime(getattr(item, "revertible_until", None)),
        "reverted_at": _utc_datetime(getattr(item, "reverted_at", None)),
        "can_revert": _compute_cook_log_can_revert(
            item,
            user_id=user_id,
            user_role=user_role,
            now=now,
        ),
        "created_at": _utc_datetime(item.created_at),
        "updated_at": _utc_datetime(item.updated_at),
        "created_by": item.created_by,
        "updated_by": item.updated_by,
    }


def serialize_food_scene(item: FoodScene, media_map: dict[tuple[str, str], list[MediaAsset]]) -> dict:
    images = media_map.get(("food_scene", item.id), [])
    return {
        "id": item.id,
        "family_id": item.family_id,
        "name": item.name,
        "description": item.description,
        "image_prompt": item.image_prompt,
        "image": serialize_media(images[0]) if images else None,
        "hidden": item.hidden,
        "custom": item.custom,
        "sort_order": item.sort_order,
        "created_at": _utc_datetime(item.created_at),
        "updated_at": _utc_datetime(item.updated_at),
        "created_by": item.created_by,
        "updated_by": item.updated_by,
    }


def serialize_food_plan_item(item: FoodPlanItem) -> dict:
    recipe = item.food.recipe if item.food else None
    return {
        "id": item.id,
        "family_id": item.family_id,
        "user_id": item.user_id,
        "food_id": item.food_id,
        "food_name": item.food.name if item.food else "",
        "food_type": item.food.type if item.food else "",
        "recipe_id": recipe.id if recipe else None,
        "recipe_title": recipe.title if recipe else "",
        "plan_date": item.plan_date,
        "meal_type": item.meal_type,
        "note": item.note,
        "status": item.status,
        "completed_at": _utc_datetime(item.completed_at),
        "meal_log_id": item.meal_log_id,
        "created_at": _utc_datetime(item.created_at),
        "updated_at": _utc_datetime(item.updated_at),
        "created_by": item.created_by,
        "updated_by": item.updated_by,
        "row_version": int(item.row_version),
    }


serialize_recipe_plan_item = serialize_food_plan_item


def serialize_food(
    food: Food,
    media_map: dict[tuple[str, str], list[MediaAsset]],
    *,
    stock_summary: FoodStockSummary | None = None,
) -> dict:
    recipe_media = media_map.get(("recipe", food.recipe_id)) if food.recipe_id else None
    food_media = recipe_media or media_map.get(("food", food.id))

    if stock_summary is not None and stock_summary.has_batches:
        stock_quantity = (
            float(quantize_quantity(stock_summary.total_quantity))
            if stock_summary.total_quantity is not None
            else None
        )
        stock_unit = stock_summary.unit or (food.default_unit or "")
        storage_location = stock_summary.primary_storage_location or (food.default_storage or "")
        expiry_date = stock_summary.earliest_expiry_date
        last_confirmed_at = _utc_datetime(stock_summary.last_confirmed_at)
        last_confirmed_by = stock_summary.last_confirmed_by
        confirmation_source = stock_summary.last_confirmation_source
    else:
        stock_quantity = None
        stock_unit = food.default_unit or ""
        storage_location = food.default_storage or ""
        expiry_date = None
        last_confirmed_at = None
        last_confirmed_by = None
        confirmation_source = None

    default_unit = (food.default_unit or "").strip()
    default_storage = (food.default_storage or "").strip()
    return {
        "id": food.id,
        "family_id": food.family_id,
        "name": food.name,
        "type": food.type.value if hasattr(food.type, "value") else food.type,
        "category": food.category,
        "flavor_tags": list(food.flavor_tags or []),
        "scene_tags": list(food.scene_tags or []),
        "suitable_meal_types": list(food.suitable_meal_types or []),
        "source_name": food.source_name,
        "purchase_source": food.purchase_source,
        "scene": food.scene,
        "images": [serialize_media(asset) for asset in (food_media or [])],
        "notes": food.notes,
        "routine_note": food.routine_note,
        "price": float(food.price) if food.price is not None else None,
        "rating": food.rating,
        "repurchase": food.repurchase,
        "expiry_date": expiry_date,
        "stock_quantity": stock_quantity,
        "stock_unit": stock_unit,
        "storage_location": storage_location,
        "default_unit": default_unit,
        "default_storage": default_storage,
        "linked_ingredient_id": food.linked_ingredient_id,
        "default_low_stock_threshold": _to_optional_float(food.default_low_stock_threshold),
        "unit_conversions": serialize_unit_conversions(default_unit, food.unit_conversions),
        "favorite": food.favorite,
        "recipe_id": food.recipe_id,
        "archived_at": _utc_datetime(getattr(food, "archived_at", None)),
        "created_at": _utc_datetime(food.created_at),
        "updated_at": _utc_datetime(food.updated_at),
        "created_by": food.created_by,
        "updated_by": food.updated_by,
        "row_version": food.row_version,
        "inventory_last_confirmed_at": last_confirmed_at,
        "inventory_last_confirmed_by": last_confirmed_by,
        "inventory_confirmation_source": confirmation_source,
    }


def serialize_meal_log(
    meal_log: MealLog,
    media_map: dict[tuple[str, str], list[MediaAsset]],
    *,
    food_media_map: dict[tuple[str, str], list[MediaAsset]] | None = None,
) -> dict:
    resolved_food_media = food_media_map if food_media_map is not None else media_map
    return {
        "id": meal_log.id,
        "family_id": meal_log.family_id,
        "date": meal_log.date,
        "meal_type": meal_log.meal_type,
        "food_entries": [
            {
                "id": entry.id,
                "food_id": entry.food_id,
                "food_name": entry.food.name if entry.food else "",
                "food_cover": (
                    serialize_media(food_assets[0])
                    if (
                        food_assets := (
                            (
                                resolved_food_media.get(("recipe", entry.food.recipe_id))
                                if entry.food and entry.food.recipe_id
                                else None
                            )
                            or resolved_food_media.get(("food", entry.food_id), [])
                        )
                    )
                    else None
                ),
                "servings": _to_float(entry.servings),
                "note": entry.note,
                "rating": _to_optional_float(entry.rating),
            }
            for entry in meal_log.food_entries
        ],
        "participant_user_ids": list(meal_log.participant_user_ids or []),
        "notes": meal_log.notes,
        "mood": meal_log.mood,
        "photos": [serialize_media(asset) for asset in media_map.get(("meal_log", meal_log.id), [])],
        "row_version": int(meal_log.row_version),
        "created_at": _utc_datetime(meal_log.created_at),
        "updated_at": _utc_datetime(meal_log.updated_at),
        "created_by": meal_log.created_by,
        "updated_by": meal_log.updated_by,
    }


def serialize_activity(log: ActivityLog, actor_name: str | None = None) -> dict:
    return {
        "id": log.id,
        "family_id": log.family_id,
        "actor_id": log.actor_id,
        "actor_name": actor_name,
        "action": log.action.value if hasattr(log.action, "value") else log.action,
        "entity_type": log.entity_type,
        "entity_id": log.entity_id,
        "summary": log.summary,
        "created_at": _utc_datetime(log.created_at),
    }


def serialize_ai_conversation(item: AIConversation, *, owner_display_name: str, current_user_id: str) -> dict:
    return {
        "id": item.id,
        "family_id": item.family_id,
        "owner_user_id": item.owner_user_id,
        "owner_display_name": owner_display_name,
        "visibility": item.visibility,
        "is_owner": item.owner_user_id == current_user_id,
        "prompt": item.prompt,
        "response": item.response,
        "created_at": _utc_datetime(item.created_at),
        "created_by": item.created_by,
        "context": item.context,
        "title": item.title,
        "summary": item.summary,
        "status": item.status,
        "last_message_at": _utc_datetime(item.last_message_at),
        "last_run_status": item.last_run_status,
    }


def _normalize_legacy_inventory_item(item: dict) -> dict:
    normalized = dict(item)
    source_type = str(normalized.get("sourceType") or "").strip()
    if source_type not in {"ingredient", "food"}:
        source_type = "food" if normalized.get("foodId") else "ingredient"
    normalized["sourceType"] = source_type
    normalized.setdefault("ingredientId", None)
    normalized.setdefault("foodId", None)
    if "inventoryItemId" not in normalized:
        item_id = str(normalized.get("id") or "").strip()
        normalized["inventoryItemId"] = (
            item_id
            if source_type == "ingredient" and item_id and not item_id.startswith("ingredient:")
            else None
        )
    if "quantityTrackingMode" not in normalized:
        normalized["quantityTrackingMode"] = (
            "not_track_quantity"
            if str(normalized.get("quantity") or "").strip() == "已有"
            else "track_quantity"
        )
    return normalized


def _normalize_legacy_inventory_card(card: dict) -> dict:
    if card.get("type") != "inventory_summary" or not isinstance(card.get("data"), dict):
        return dict(card)
    normalized = dict(card)
    data = dict(card["data"])
    items = [
        _normalize_legacy_inventory_item(item)
        for item in data.get("items") or []
        if isinstance(item, dict)
    ]
    data.setdefault("queryFocus", "overview")
    data.setdefault("availableCount", len(items))
    data.setdefault(
        "expiringCount",
        sum(item.get("displayStatus") == "expiring" for item in items),
    )
    data.setdefault(
        "expiredCount",
        sum(item.get("displayStatus") == "expired" for item in items),
    )
    data.setdefault(
        "lowStockCount",
        sum(item.get("displayStatus") == "low_stock" for item in items),
    )
    data.setdefault(
        "foodStockCount",
        sum(item.get("sourceType") == "food" for item in items),
    )
    data["items"] = items
    normalized["data"] = data
    return normalized


def _normalize_ai_message_parts(parts: list[dict] | None) -> list[dict]:
    normalized: list[dict] = []
    for part in parts or []:
        if not isinstance(part, dict):
            continue
        next_part = dict(part)
        if isinstance(part.get("card"), dict):
            next_part["card"] = _normalize_legacy_operation_result_card(
                _normalize_legacy_inventory_card(part["card"])
            )
        normalized.append(next_part)
    return normalized


def _normalize_legacy_operation_result_card(card: dict) -> dict:
    if card.get("type") != "operation_result" or not isinstance(card.get("data"), dict):
        return card
    data = dict(card["data"])
    if data.get("draft_id"):
        return card
    draft_id = data.get("draftId")
    if not isinstance(draft_id, str) or not draft_id:
        return card
    entities = [
        dict(entity)
        for entity in data.get("entities") or []
        if isinstance(entity, dict)
        and isinstance(entity.get("id"), str)
        and isinstance(entity.get("label"), str)
    ]
    operation_id = data.get("operationId")
    data.update(
        {
            "draft_id": draft_id,
            "operation_id": operation_id if isinstance(operation_id, str) else None,
            "result_status": "completed",
            "execution_mode": "manual_approval",
            "operation_status": "completed",
            "execution_explanation": str(data.get("actionSummary") or "已按你的确认执行。"),
            "revert_availability": "unsupported",
            "revertible_until": None,
            "revert_blocked_code": None,
            "server_now": "",
            "entities": entities,
            "cache_scopes": ["ai_conversation"],
        }
    )
    return {**card, "data": data}


def serialize_ai_message(item: AIMessage, *, response_now: datetime | None = None) -> dict:
    serialized_at = response_now or utcnow()
    return {
        "id": item.id,
        "conversation_id": item.conversation_id,
        "role": item.role,
        "content": item.content,
        "content_type": item.content_type,
        "parts": [
            hydrate_operation_result_server_now(part, serialized_at)
            for part in _normalize_ai_message_parts(item.parts)
        ],
        "run_id": item.run_id,
        "status": item.status,
        "metadata": hydrate_operation_result_server_now(
            item.message_metadata or {},
            serialized_at,
        ),
        "client_message_id": item.client_message_id,
        "created_at": _utc_datetime(item.created_at),
        "timeline_position": int(getattr(item, "timeline_position", 0) or 0),
        "snapshot_sequence": int(getattr(item, "snapshot_sequence", 0) or 0),
    }


def serialize_ai_run(item: AIAgentRun) -> dict:
    fallback_payload = item.output.get("model_usage_fallback") if isinstance(item.output, dict) else None
    fallback_used = bool(fallback_payload.get("used")) if isinstance(fallback_payload, dict) else False
    fallback_reason_code = fallback_payload.get("reason_code") if isinstance(fallback_payload, dict) else None
    if not isinstance(fallback_reason_code, str) or not fallback_reason_code.startswith("model_usage_"):
        fallback_reason_code = None
    return {
        "id": item.id,
        "agent_key": item.agent_key,
        "intent": item.intent,
        "status": item.status,
        "model": item.model,
        "fallback_used": fallback_used,
        "fallback_reason_code": fallback_reason_code if fallback_used else None,
        "created_at": _utc_datetime(item.created_at),
    }


def serialize_ai_run_cancel_request(item: AIRunCancelRequest) -> dict:
    return {
        "run_id": item.run_id,
        "status": item.status,
        "outcome_code": item.outcome_code,
        "requested_at": _utc_datetime(item.requested_at),
        "resolved_at": _utc_datetime(item.resolved_at) if item.resolved_at else None,
    }


def _serialize_public_run_event_payload(item: AIRunEvent) -> dict | None:
    if item.type != "steer" or not isinstance(item.payload, dict):
        return None
    raw_steers = item.payload.get("steers")
    steers: list[dict[str, str]] = []
    if isinstance(raw_steers, list):
        for entry in raw_steers[:5]:
            if not isinstance(entry, dict):
                continue
            content = str(entry.get("content") or "").strip()
            if not content:
                continue
            if len(content) > 120:
                content = f"{content[:119]}…"
            steers.append({"content": content})
    raw_count = item.payload.get("count")
    count = int(raw_count) if isinstance(raw_count, int) and raw_count > 0 else len(steers)
    if count <= 0 and not steers:
        return None
    return {"count": count, "steers": steers}


def serialize_ai_run_event(item: AIRunEvent) -> dict:
    result: dict = {
        "id": item.id,
        "run_id": item.run_id,
        "type": item.type,
        "internal_code": item.internal_code,
        "user_message": item.user_message,
        "status": item.status,
        "created_at": _utc_datetime(item.created_at),
    }
    public_payload = _serialize_public_run_event_payload(item)
    if public_payload is not None:
        result["payload"] = public_payload
    return result


def serialize_ai_task_draft(item: AITaskDraft) -> dict:
    return {
        "id": item.id,
        "conversation_id": item.conversation_id,
        "message_id": item.message_id,
        "run_id": item.source_run_id,
        "draft_type": item.draft_type,
        "payload": item.payload,
        "preview_summary": item.preview_summary,
        "status": normalize_draft_status(item.status),
        "version": item.version,
        "schema_version": item.schema_version,
        "validation_errors": item.validation_errors,
        "changeset_id": item.changeset_id,
        "changeset_seq": item.changeset_seq,
        "temp_ref_key": item.temp_ref_key,
        "depends_on_refs": list(item.depends_on_refs or []),
        "dry_run_status": item.dry_run_status,
        "dry_run_diagnostics": list(item.dry_run_diagnostics or []),
        "selected_for_commit": bool(item.selected_for_commit),
        "created_at": _utc_datetime(item.created_at),
        "updated_at": _utc_datetime(item.updated_at),
    }


def serialize_ai_run_changeset(
    item: AIRunChangeset,
    *,
    drafts: list[AITaskDraft] | None = None,
) -> dict:
    serialized_items: list[dict] = []
    if drafts is not None:
        ordered = sorted(
            drafts,
            key=lambda d: (
                d.changeset_seq if d.changeset_seq is not None else 999999,
                d.id,
            ),
        )
        serialized_items = [serialize_ai_task_draft(draft) for draft in ordered]
    return {
        "id": item.id,
        "family_id": item.family_id,
        "conversation_id": item.conversation_id,
        "run_id": item.run_id,
        "message_id": item.message_id,
        "approval_request_id": item.approval_request_id,
        "bundle_kind": item.bundle_kind,
        "title": item.title,
        "summary": item.summary,
        "status": item.status,
        "version": int(item.version or 1),
        "items": serialized_items,
        "created_at": _utc_datetime(item.created_at),
        "updated_at": _utc_datetime(item.updated_at),
    }


def serialize_ai_approval_request(item: AIApprovalRequest) -> dict:
    request_payload = item.request_payload or {}
    return {
        "id": item.id,
        "conversation_id": item.conversation_id,
        "message_id": item.message_id,
        "run_id": item.run_id,
        "draft_id": item.draft_id,
        "draft_version": item.draft_version,
        "draft_schema_version": item.draft_schema_version,
        "changeset_id": item.changeset_id,
        "changeset_version": item.changeset_version,
        "approval_type": item.approval_type,
        "status": item.status,
        "title": request_payload.get("title", ""),
        "instruction": request_payload.get("instruction", ""),
        "approve_label": request_payload.get("approveLabel", "确认"),
        "reject_label": request_payload.get("rejectLabel", "拒绝"),
        "require_reject_comment": bool(request_payload.get("requireRejectComment", False)),
        "failure_summary": request_payload.get("failureSummary"),
        "field_schema": item.field_schema,
        "initial_values": item.initial_values,
        "submitted_values": item.submitted_values,
        "decision": item.decision,
        "comment": item.comment,
        "resolved_at": _utc_datetime(item.resolved_at),
        "created_at": _utc_datetime(item.created_at),
    }


def serialize_ai_operation(item: AIOperation) -> dict:
    return {
        "id": item.id,
        "approval_request_id": item.approval_request_id,
        "draft_id": item.draft_id,
        "operation_type": item.operation_type,
        "status": normalize_operation_status(item.status),
        "business_entity_type": item.business_entity_type,
        "business_entity_ids": item.business_entity_ids,
        "execution_mode": item.execution_mode,
        "error_code": item.error_code,
        "error_message": item.error_message,
        "failed_at": _utc_datetime(item.failed_at) if item.failed_at else None,
        "revertible_until": _utc_datetime(item.revertible_until) if item.revertible_until else None,
        "completed_at": _utc_datetime(item.completed_at),
        "created_at": _utc_datetime(item.created_at),
    }
