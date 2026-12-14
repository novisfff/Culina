from __future__ import annotations
import sys
import logging
from app.core.enums import FoodType
from app.core.utils import create_id
from app.models.domain import (
    Food,
    FoodPlanItem,
    Ingredient,
    MealLog,
    MealLogFood,
    Recipe,
    ShoppingListItem,
)
from app.repos.media import get_media_assets_for_entities, get_recipe_media_map
from app.services.ai_contracts.errors import AIConflictError
from app.services.ai_contracts.occ import extract_supplied_row_version
from app.services.clock import today_for_family
from app.services.serializers import (
    serialize_food,
    serialize_food_plan_item,
    serialize_ingredient,
    serialize_meal_log,
    serialize_media_reference,
    serialize_recipe,
    serialize_shopping_item,
)
from datetime import date
from decimal import Decimal
from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload
from typing import Any


logger = logging.getLogger(__name__)

READY_LIKE_FOOD_TYPES = {FoodType.READY_MADE.value, FoodType.INSTANT.value, FoodType.PACKAGED.value}

def _decimal_text(value: Decimal) -> str:
    return format(value.normalize(), "f")

def _bound_media_ids(db: Session, *, family_id: str, entity_type: str, entity_id: str) -> list[str]:
    return [
        asset.id
        for asset in get_media_assets_for_entities(
            db,
            family_id=family_id,
            entity_type=entity_type,
            entity_ids=[entity_id],
        )
    ]

def _normalize_operation_id(value: Any) -> str:
    text = str(value or "").strip()
    return text[:64] if text else create_id("ai_op_item")

def _load_by_id(
    db: Session,
    model: Any,
    *,
    family_id: str,
    ids: list[str],
    label: str,
    allow_archived: bool = False,
) -> dict[str, Any]:
    unique_ids = list(dict.fromkeys(ids))
    if not unique_ids:
        return {}
    rows = list(db.scalars(select(model).where(model.family_id == family_id, model.id.in_(unique_ids))))
    by_id = {row.id: row for row in rows}
    missing = [item for item in unique_ids if item not in by_id]
    if missing:
        raise ValueError(f"草稿包含不属于当前家庭的{label}: {', '.join(missing)}")
    if not allow_archived and model in (Food, Ingredient, Recipe):
        for item_id in unique_ids:
            row = by_id[item_id]
            if getattr(row, "archived_at", None) is not None:
                name = getattr(row, "name", None) or getattr(row, "title", None) or item_id
                code = (
                    "food_archived"
                    if model is Food
                    else ("ingredient_archived" if model is Ingredient else "recipe_archived")
                )
                raise AIConflictError(f"{label}“{name}”已归档，请先恢复后再操作", code=code)
    return by_id

def _load_meal_plan_targets(
    db: Session,
    *,
    family_id: str,
    user_id: str | None,
    ids: list[str],
) -> dict[str, FoodPlanItem]:
    unique_ids = list(dict.fromkeys(ids))
    if not unique_ids:
        return {}
    statement = (
        select(FoodPlanItem)
        .where(FoodPlanItem.family_id == family_id, FoodPlanItem.id.in_(unique_ids))
        .options(selectinload(FoodPlanItem.food))
    )
    rows = list(db.scalars(statement))
    by_id = {row.id: row for row in rows}
    missing = [item for item in unique_ids if item not in by_id]
    if missing:
        raise ValueError(f"草稿包含不属于当前家庭的餐食计划: {', '.join(missing)}")
    return by_id

_LEGACY_TIMESTAMP_OCC_FIELDS = (
    "baseUpdatedAt",
    "base_updated_at",
    "planItemBaseUpdatedAt",
    "plan_item_base_updated_at",
)

def _reject_legacy_timestamp_occ(mapping: dict[str, Any], *, phase: str = "proposal") -> None:
    for legacy_key in _LEGACY_TIMESTAMP_OCC_FIELDS:
        if legacy_key not in mapping:
            continue
        if phase == "approval":
            raise ValueError("该草稿生成于系统版本校验升级前，请刷新后重新生成草稿")
        raise ValueError(f"不再支持旧时间戳并发字段 {legacy_key}，请改用整数版本字段")

def _extract_supplied_version(mapping: dict[str, Any], camel_key: str, snake_key: str) -> Any:
    return extract_supplied_row_version(mapping, camel_key, snake_key)

def _normalize_expected_row_version(value: Any, *, field_name: str = "expectedRowVersion") -> int:
    if value is None:
        raise ValueError(f"修改或删除操作必须提供 {field_name}")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field_name} 必须是大于等于 1 的整数")
    return int(value)

def _serialize_shopping_before(item: ShoppingListItem) -> dict[str, Any]:
    record = serialize_shopping_item(item)
    return {
        "id": record["id"],
        "ingredientId": record["ingredient_id"],
        "foodId": record.get("food_id"),
        "targetType": record.get("target_type"),
        "title": record["title"],
        "quantity": record["quantity"],
        "unit": record["unit"],
        "quantityMode": record["quantity_mode"],
        "displayLabel": record["display_label"],
        "reason": record["reason"],
        "done": record["done"],
        "updatedAt": record["updated_at"].isoformat() if hasattr(record.get("updated_at"), "isoformat") else record.get("updated_at"),
    }

def _serialize_meal_plan_before(item: FoodPlanItem) -> dict[str, Any]:
    record = serialize_food_plan_item(item)
    return {
        "id": record["id"],
        "date": record["plan_date"].isoformat() if hasattr(record.get("plan_date"), "isoformat") else record.get("plan_date"),
        "mealType": record["meal_type"].value if hasattr(record.get("meal_type"), "value") else record.get("meal_type"),
        "title": record.get("food_name") or "",
        "foodId": record["food_id"],
        "reason": record["note"],
        "status": record["status"],
        "updatedAt": record["updated_at"].isoformat() if hasattr(record.get("updated_at"), "isoformat") else record.get("updated_at"),
    }

def _serialize_ingredient_before(item: Ingredient) -> dict[str, Any]:
    record = serialize_ingredient(item, {})
    return {
        "id": record["id"],
        "name": record["name"],
        "category": record["category"],
        "default_unit": record["default_unit"],
        "default_storage": record["default_storage"],
        "default_expiry_mode": record["default_expiry_mode"],
        "default_expiry_days": record["default_expiry_days"],
        "default_low_stock_threshold": record["default_low_stock_threshold"],
        "notes": record["notes"],
        "updatedAt": record["updated_at"].isoformat() if hasattr(record.get("updated_at"), "isoformat") else record.get("updated_at"),
    }

def _load_meal_log_target(db: Session, *, family_id: str, meal_log_id: str) -> Any:
    meal_log = db.scalar(
        select(MealLog)
        .where(MealLog.family_id == family_id, MealLog.id == meal_log_id)
        .options(selectinload(MealLog.food_entries).selectinload(MealLogFood.food))
    )
    if meal_log is None:
        raise ValueError("餐食记录不存在或不属于当前家庭")
    return meal_log

def _serialize_meal_log_before(item: Any) -> dict[str, Any]:
    record = serialize_meal_log(item, {})
    return jsonable_encoder(
        {
            "id": record["id"],
            "date": record["date"],
            "mealType": record["meal_type"],
            "participantUserIds": record["participant_user_ids"],
            "notes": record["notes"],
            "mood": record["mood"],
            "photos": record["photos"],
            "foods": [
                {
                    "id": entry["id"],
                    "foodId": entry["food_id"],
                    "foodName": entry["food_name"],
                    "servings": entry["servings"],
                    "note": entry["note"],
                    "rating": entry["rating"],
                }
                for entry in record["food_entries"]
            ],
            "updatedAt": record["updated_at"],
        }
    )

def _serialize_food_before(db: Session, item: Food) -> dict[str, Any]:
    record = serialize_food(item, {})
    linked_ingredient_name: str | None = None
    if item.linked_ingredient_id:
        linked_ing = db.scalar(
            select(Ingredient).where(
                Ingredient.family_id == item.family_id,
                Ingredient.id == item.linked_ingredient_id,
            )
        )
        if linked_ing is not None:
            linked_ingredient_name = linked_ing.name
    return {
        "id": record["id"],
        "name": record["name"],
        "type": record["type"],
        "category": record["category"],
        "favorite": record["favorite"],
        "recipe_id": record["recipe_id"],
        "default_unit": record["default_unit"],
        "default_storage": record["default_storage"],
        "linked_ingredient_id": record["linked_ingredient_id"],
        "linked_ingredient_name": linked_ingredient_name,
        "default_low_stock_threshold": record["default_low_stock_threshold"],
        "unit_conversions": record["unit_conversions"],
        "updatedAt": record["updated_at"].isoformat() if hasattr(record.get("updated_at"), "isoformat") else record.get("updated_at"),
    }

def _load_recipe_target(db: Session, *, family_id: str, recipe_id: str) -> Recipe:
    recipe = db.scalar(
        select(Recipe)
        .where(Recipe.family_id == family_id, Recipe.id == recipe_id)
        .options(selectinload(Recipe.ingredient_items), selectinload(Recipe.steps), selectinload(Recipe.cook_logs), selectinload(Recipe.foods))
    )
    if recipe is None:
        raise ValueError("菜谱不存在或不属于当前家庭")
    if recipe.archived_at is not None:
        raise AIConflictError(f"菜谱“{recipe.title}”已归档，请先恢复后再操作", code="recipe_archived")
    return recipe

def _load_recipe_cook_plan_item(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    recipe_id: str,
    plan_item_id: str | None,
) -> FoodPlanItem | None:
    if not plan_item_id:
        return None
    plan_item = db.scalar(
        select(FoodPlanItem)
        .options(selectinload(FoodPlanItem.food).selectinload(Food.recipe))
        .join(Food, FoodPlanItem.food_id == Food.id)
        .where(
            FoodPlanItem.family_id == family_id,
            FoodPlanItem.id == plan_item_id,
            Food.recipe_id == recipe_id,
        )
    )
    if plan_item is None:
        raise ValueError("做菜草稿引用的计划项不存在或不匹配当前菜谱")
    return plan_item

def _serialize_recipe_before(db: Session, *, family_id: str, recipe: Recipe) -> dict[str, Any]:
    media_map = get_recipe_media_map(db, family_id=family_id, recipe_ids=[recipe.id])
    record = serialize_recipe(recipe, media_map)
    assets_by_id = {
        asset.id: asset
        for asset in (
            *media_map.get(("recipe", recipe.id), []),
            *media_map.get(("recipe_step", recipe.id), []),
        )
    }
    durable_steps: list[dict[str, Any]] = []
    unique_media_ids = {
        str(img.get("id") or "")
        for img in (record.get("images") or [])
        if isinstance(img, dict) and img.get("id")
    }
    for step in record.get("steps") or []:
        if not isinstance(step, dict):
            continue
        durable_step_images: list[dict[str, Any]] = []
        for step_img in step.get("step_images") or []:
            if not isinstance(step_img, dict):
                continue
            media_id = str(step_img.get("media_id") or "").strip()
            asset = assets_by_id.get(media_id)
            if not media_id or asset is None:
                continue
            unique_media_ids.add(media_id)
            durable_step_images.append(
                {
                    "media_id": media_id,
                    "caption": str(step_img.get("caption") or "").strip()[:80],
                    # Persist durable media reference (never short-lived signed tickets) so
                    # rehydrate_media_access re-signs cleanly without breaking approval baseline equality.
                    "image": _serialize_draft_media(asset),
                }
            )
        durable_steps.append({**step, "step_images": durable_step_images})
    media_count = len(unique_media_ids)
    favorite_count = db.scalar(select(func.count(Food.id)).where(Food.family_id == family_id, Food.recipe_id == recipe.id, Food.favorite.is_(True))) or 0
    plan_item_count = db.scalar(
        select(func.count(FoodPlanItem.id))
        .join(Food, FoodPlanItem.food_id == Food.id)
        .where(FoodPlanItem.family_id == family_id, Food.recipe_id == recipe.id)
    ) or 0
    active_cook_log_count = sum(
        1 for cook_log in recipe.cook_logs if getattr(cook_log, "status", "applied") != "reverted"
    )
    return {
        "id": record["id"],
        "title": record["title"],
        "servings": record["servings"],
        "prep_minutes": record["prep_minutes"],
        "difficulty": record["difficulty"],
        "ingredient_items": record["ingredient_items"],
        "steps": durable_steps,
        "scene_tags": record["scene_tags"],
        "tips": record["tips"],
        "updatedAt": record["updated_at"].isoformat() if hasattr(record.get("updated_at"), "isoformat") else record.get("updated_at"),
        "linkedFoods": [{"id": food.id, "name": food.name, "recipe_id": food.recipe_id} for food in recipe.foods],
        "linkedFoodCount": len(recipe.foods),
        "planItemCount": plan_item_count,
        "cookLogCount": active_cook_log_count,
        "mediaCount": media_count,
        "favoriteCount": favorite_count,
        "deleteImpact": {
            "linkedFoodCount": len(recipe.foods),
            "linkedFoodIds": [food.id for food in recipe.foods],
            "linkedFoodNames": [food.name for food in recipe.foods],
            "planItemCount": plan_item_count,
            "cookLogCount": active_cook_log_count,
            "mediaCount": media_count,
            "willDeleteLinkedFoods": bool(recipe.foods),
            "willClearRecipeMedia": media_count > 0,
        },
    }

def _serialize_draft_media(asset: Any) -> dict[str, Any]:
    media = serialize_media_reference(asset)
    for key in ("created_at", "updated_at"):
        value = media.get(key)
        if hasattr(value, "isoformat"):
            media[key] = value.isoformat()
    return media

def _string_ids(values: Any) -> list[str]:
    return [str(value) for value in values if value]

def _strip_transport_fields(payload: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if key != "pending_image_job_id" or value}

def _string_list(value: Any, *, max_items: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item)[:80] for item in value[:max_items] if item]


def _today_for_family(family_id: str) -> date:
    pkg = sys.modules.get("app.services.ai_contracts.draft_validation")
    fn = getattr(pkg, "today_for_family", today_for_family) if pkg is not None else today_for_family
    return fn(family_id)
