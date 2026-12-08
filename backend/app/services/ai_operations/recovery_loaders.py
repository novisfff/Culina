from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models.domain import Food, FoodPlanItem, Ingredient, MealLog, MealLogFood, Recipe, ShoppingListItem
from app.repos.media import build_media_map, get_food_media_map, get_media_assets_for_entities
from app.services.serializers import (
    serialize_food,
    serialize_food_plan_item,
    serialize_ingredient,
    serialize_meal_log,
    serialize_recipe,
    serialize_shopping_item,
)


_MEAL_TYPE_LABELS = {
    "breakfast": "早餐",
    "lunch": "午餐",
    "dinner": "晚餐",
    "snack": "加餐",
}

_MEAL_PLAN_STATUS_LABELS = {
    "planned": "计划中",
    "cooked": "已完成",
    "skipped": "已跳过",
}


def build_meal_plan_current_value(
    item: FoodPlanItem,
    *,
    localize_labels: bool = False,
) -> dict[str, Any]:
    payload = serialize_food_plan_item(item)
    raw_meal_type = str(payload.get("meal_type") or "")
    raw_status = str(payload.get("status") or "")
    meal_part = _MEAL_TYPE_LABELS.get(raw_meal_type, raw_meal_type) if localize_labels else raw_meal_type
    status_part = _MEAL_PLAN_STATUS_LABELS.get(raw_status, raw_status) if localize_labels else raw_status
    return {
        "id": item.id,
        "label": str(payload.get("food_name") or "当前计划"),
        "summary": " · ".join(
            [part for part in (str(payload.get("plan_date") or ""), meal_part, status_part) if part]
        ),
        "row_version": int(item.row_version),
        "payload": payload,
    }


def load_meal_plan_current_value(db: Session, *, family_id: str, target_id: str) -> dict[str, Any] | None:
    item = db.scalar(
        select(FoodPlanItem)
        .options(selectinload(FoodPlanItem.food).selectinload(Food.recipe))
        .where(FoodPlanItem.family_id == family_id, FoodPlanItem.id == target_id)
    )
    if item is None:
        return {"id": target_id, "label": "当前计划已不存在", "summary": "该计划可能已被删除或移出当前范围", "payload": None}
    return build_meal_plan_current_value(item, localize_labels=False)


def build_shopping_list_current_value(item: ShoppingListItem) -> dict[str, Any]:
    payload = serialize_shopping_item(item)
    status = "已完成" if payload.get("done") else "待购买"
    return {
        "id": item.id,
        "label": str(payload.get("title") or "当前购物项"),
        "summary": f"{payload.get('quantity')} {payload.get('unit')} · {status}",
        "row_version": int(item.row_version),
        "payload": payload,
    }


def load_shopping_list_current_value(db: Session, *, family_id: str, target_id: str) -> dict[str, Any] | None:
    item = db.scalar(select(ShoppingListItem).where(ShoppingListItem.family_id == family_id, ShoppingListItem.id == target_id))
    if item is None:
        return {"id": target_id, "label": "当前购物项已不存在", "summary": "该购物项可能已被删除", "payload": None}
    return build_shopping_list_current_value(item)


def load_meal_log_current_value(db: Session, *, family_id: str, target_id: str) -> dict[str, Any] | None:
    item = db.scalar(
        select(MealLog)
        .where(MealLog.family_id == family_id, MealLog.id == target_id)
        .options(selectinload(MealLog.food_entries).selectinload(MealLogFood.food))
    )
    if item is None:
        return {"id": target_id, "label": "当前餐食记录已不存在", "summary": "该记录可能已被删除", "payload": None}
    media_map = build_media_map(get_media_assets_for_entities(db, family_id=family_id, entity_type="meal_log", entity_ids=[item.id]))
    payload = serialize_meal_log(item, media_map)
    return {
        "id": item.id,
        "label": "当前餐食记录",
        "summary": " · ".join([str(payload.get("date") or ""), str(payload.get("meal_type") or ""), str(len(payload.get("foods") or [])) + " 项食物"]),
        "payload": payload,
    }


def load_food_profile_current_value(db: Session, *, family_id: str, target_id: str) -> dict[str, Any] | None:
    from app.services.food_inventory import load_food_stock_summary

    item = db.scalar(select(Food).where(Food.family_id == family_id, Food.id == target_id))
    if item is None:
        return {"id": target_id, "label": "当前食物资料已不存在", "summary": "该食物可能已被删除", "payload": None}
    media_map = get_food_media_map(db, family_id=family_id, food_ids=[item.id], foods=[item])
    stock_summary = load_food_stock_summary(db, family_id=family_id, food=item)
    payload = serialize_food(item, media_map, stock_summary=stock_summary)
    return {
        "id": item.id,
        "label": str(payload.get("name") or "当前食物"),
        "summary": " · ".join([str(payload.get("type") or ""), str(payload.get("category") or "")]).strip(" · "),
        "payload": payload,
    }


def build_ingredient_profile_current_value(
    db: Session,
    *,
    family_id: str,
    item: Ingredient,
) -> dict[str, Any]:
    media_map = build_media_map(get_media_assets_for_entities(db, family_id=family_id, entity_type="ingredient", entity_ids=[item.id]))
    payload = serialize_ingredient(item, media_map)
    return {
        "id": item.id,
        "label": str(payload.get("name") or "当前食材"),
        "summary": " · ".join(
            [part for part in (str(payload.get("category") or ""), str(payload.get("default_unit") or "")) if part]
        ),
        "row_version": int(item.row_version),
        "payload": payload,
    }


def load_ingredient_profile_current_value(db: Session, *, family_id: str, target_id: str) -> dict[str, Any] | None:
    item = db.scalar(select(Ingredient).where(Ingredient.family_id == family_id, Ingredient.id == target_id))
    if item is None:
        return {"id": target_id, "label": "当前食材档案已不存在", "summary": "该食材可能已被删除", "payload": None}
    return build_ingredient_profile_current_value(db, family_id=family_id, item=item)


def load_recipe_current_value(db: Session, *, family_id: str, target_id: str) -> dict[str, Any] | None:
    item = db.scalar(
        select(Recipe)
        .where(Recipe.family_id == family_id, Recipe.id == target_id)
        .options(selectinload(Recipe.ingredient_items), selectinload(Recipe.steps), selectinload(Recipe.cook_logs))
    )
    if item is None:
        return {"id": target_id, "label": "当前菜谱已不存在", "summary": "该菜谱可能已被删除", "payload": None}
    media_map = build_media_map(get_media_assets_for_entities(db, family_id=family_id, entity_type="recipe", entity_ids=[item.id]))
    payload = serialize_recipe(item, media_map)
    return {
        "id": item.id,
        "label": str(payload.get("title") or "当前菜谱"),
        "summary": " · ".join([f"{payload.get('servings')} 人份", f"{payload.get('prep_minutes')} 分钟"]),
        "payload": payload,
    }
