from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.enums import FoodType, InventoryTargetType
from app.models.domain import Family, Food, Ingredient, IngredientInventoryState, InventoryItem, MealLog, MealLogFood, Recipe
from app.services.food_inventory import is_food_stock_managed
from app.services.inventory_usage import tracks_quantity


@dataclass(slots=True)
class AgentContext:
    family: Family | None = None
    inventory_items: list[InventoryItem] = field(default_factory=list)
    presence_states: list[IngredientInventoryState] = field(default_factory=list)
    meal_logs: list[MealLog] = field(default_factory=list)
    food: Food | None = None
    ingredients: list[Ingredient] = field(default_factory=list)
    recommendation_foods: list[Food] = field(default_factory=list)

    def to_record(self) -> dict[str, Any]:
        return {
            "familyId": self.family.id if self.family else None,
            "inventoryItemCount": len(self.inventory_items),
            "presenceStateCount": len(self.presence_states),
            "mealLogCount": len(self.meal_logs),
            "foodId": self.food.id if self.food else None,
            "ingredientIds": [item.id for item in self.ingredients],
            "recommendationFoodCount": len(self.recommendation_foods),
        }


def _subject_value(subject: dict[str, Any], camel_key: str, snake_key: str, default: Any = None) -> Any:
    if camel_key in subject:
        return subject[camel_key]
    if snake_key in subject:
        return subject[snake_key]
    return default


def load_agent_context(
    db: Session,
    *,
    family_id: str,
    subject: dict[str, Any],
    include_inventory: bool = True,
    include_meal_logs: bool = True,
    include_recommendation_foods: bool = False,
) -> AgentContext:
    food_id = _subject_value(subject, "foodId", "food_id")
    ingredient_ids = list(_subject_value(subject, "ingredientIds", "ingredient_ids", []) or [])

    family = db.scalar(select(Family).where(Family.id == family_id))
    inventory_items: list[InventoryItem] = []
    presence_states: list[IngredientInventoryState] = []
    if include_inventory:
        raw_items = list(
            db.scalars(
                select(InventoryItem)
                .where(InventoryItem.family_id == family_id)
                .options(
                    selectinload(InventoryItem.ingredient),
                    selectinload(InventoryItem.food),
                )
            )
        )
        # Historical not_track_quantity placeholders and non-stock-managed foods are excluded.
        inventory_items = [
            item
            for item in raw_items
            if (
                item.target_type == InventoryTargetType.FOOD.value
                and item.food is not None
                and item.food.archived_at is None
                and is_food_stock_managed(item.food)
            )
            or (
                item.target_type == InventoryTargetType.INGREDIENT.value
                and item.ingredient_id is not None
                and (
                    item.ingredient is None
                    or (item.ingredient.archived_at is None and tracks_quantity(item.ingredient))
                )
            )
        ]
        presence_states = list(
            db.scalars(
                select(IngredientInventoryState)
                .join(Ingredient, Ingredient.id == IngredientInventoryState.ingredient_id)
                .where(
                    IngredientInventoryState.family_id == family_id,
                    Ingredient.family_id == family_id,
                    Ingredient.archived_at.is_(None),
                )
                .order_by(
                    IngredientInventoryState.updated_at.desc(),
                    IngredientInventoryState.ingredient_id.asc(),
                )
            )
        )
    meal_logs = (
        list(
            db.scalars(
                select(MealLog)
                .where(MealLog.family_id == family_id)
                .options(selectinload(MealLog.food_entries).selectinload(MealLogFood.food))
                .order_by(MealLog.date.desc(), MealLog.created_at.desc())
                .limit(5)
            )
        )
        if include_meal_logs
        else []
    )
    food = (
        db.scalar(
            select(Food)
            .where(Food.family_id == family_id, Food.id == food_id)
            .options(selectinload(Food.recipe).selectinload(Recipe.ingredient_items))
        )
        if food_id
        else None
    )
    ingredients = (
        list(
            db.scalars(
                select(Ingredient).where(Ingredient.family_id == family_id, Ingredient.id.in_(ingredient_ids))
            )
        )
        if ingredient_ids
        else []
    )
    recommendation_foods = (
        list(
            db.scalars(
                select(Food)
                .where(
                    Food.family_id == family_id,
                    Food.type == FoodType.SELF_MADE.value,
                    Food.archived_at.is_(None),
                )
                .options(selectinload(Food.recipe).selectinload(Recipe.ingredient_items))
            )
        )
        if include_recommendation_foods
        else []
    )

    return AgentContext(
        family=family,
        inventory_items=inventory_items,
        presence_states=presence_states,
        meal_logs=meal_logs,
        food=food,
        ingredients=ingredients,
        recommendation_foods=recommendation_foods,
    )
