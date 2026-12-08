from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models.domain import Family, Food, Ingredient, Recipe


@dataclass(slots=True)
class AgentContext:
    family: Family | None = None
    food: Food | None = None
    ingredients: list[Ingredient] = field(default_factory=list)

    def to_record(self) -> dict[str, Any]:
        return {
            "familyId": self.family.id if self.family else None,
            "foodId": self.food.id if self.food else None,
            "ingredientIds": [item.id for item in self.ingredients],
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
) -> AgentContext:
    food_id = _subject_value(subject, "foodId", "food_id")
    ingredient_ids = list(_subject_value(subject, "ingredientIds", "ingredient_ids", []) or [])

    family = db.scalar(select(Family).where(Family.id == family_id))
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
    return AgentContext(
        family=family,
        food=food,
        ingredients=ingredients,
    )
