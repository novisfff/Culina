from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import MealType
from app.core.utils import create_id
from app.models.domain import Food, MealLog, MealLogFood, Recipe
from app.services.meal_log_references import MealLogReferenceError

MEAL_RATING_QUANTUM = Decimal("0.1")
DUPLICATE_MEAL_LOG_FOOD_CODE = "duplicate_meal_log_food"
DUPLICATE_MEAL_LOG_FOOD_MESSAGE = "同一食物不能重复加入一餐"


@dataclass(frozen=True, slots=True)
class MealEntryWrite:
    food_id: str
    servings: Decimal
    note: str = ""
    rating: Decimal | float | int | None = None


def canonicalize_meal_rating(value: Decimal | float | int | None) -> Decimal | None:
    """Normalize any meal/cook rating to a 0.1-quantized Decimal."""
    if value is None:
        return None
    return Decimal(str(value)).quantize(MEAL_RATING_QUANTUM, rounding=ROUND_HALF_UP)


def collect_food_ratings(
    food: Food,
    meal_logs: Sequence[MealLog],
) -> list[float]:
    """Collect unified ratings for a Food from MealLogFood and deduplicated legacy cook logs."""
    ratings: list[float] = []
    rated_meal_log_ids: set[str] = set()
    for log in meal_logs:
        for entry in log.food_entries:
            if entry.food_id == food.id and entry.rating is not None:
                ratings.append(float(entry.rating))
                rated_meal_log_ids.add(log.id)

    recipe = getattr(food, "recipe", None)
    cook_logs = getattr(recipe, "cook_logs", None) if recipe is not None else None
    if cook_logs:
        for cook_log in cook_logs:
            if cook_log.rating is None:
                continue
            if cook_log.meal_log_id and cook_log.meal_log_id in rated_meal_log_ids:
                continue
            ratings.append(float(cook_log.rating))
    return ratings


def collect_recipe_ratings(
    recipe: Recipe,
    *,
    meal_logs: Sequence[MealLog] | None = None,
    foods: Sequence[Food] | None = None,
) -> list[float]:
    """Collect unified ratings for a Recipe from linked MealLogFood entries + deduplicated cook logs."""
    ratings: list[float] = []
    rated_meal_log_ids: set[str] = set()
    if meal_logs is not None and foods is not None:
        linked_food_ids = {food.id for food in foods if food.recipe_id == recipe.id}
        if linked_food_ids:
            for log in meal_logs:
                for entry in log.food_entries:
                    if entry.food_id in linked_food_ids and entry.rating is not None:
                        ratings.append(float(entry.rating))
                        rated_meal_log_ids.add(log.id)

    for cook_log in recipe.cook_logs:
        if cook_log.rating is None:
            continue
        if cook_log.meal_log_id and cook_log.meal_log_id in rated_meal_log_ids:
            continue
        ratings.append(float(cook_log.rating))
    return ratings


def _existing_meal_log_food_ids(db: Session, *, meal_log: MealLog) -> set[str]:
    """Return active food_ids on meal_log accounting for unflushed deletes/inserts."""
    deleted_ids = {
        obj.id
        for obj in db.deleted
        if isinstance(obj, MealLogFood) and obj.meal_log_id == meal_log.id
    }
    rows = db.execute(
        select(MealLogFood.id, MealLogFood.food_id).where(MealLogFood.meal_log_id == meal_log.id)
    ).all()
    existing = {
        food_id
        for entry_id, food_id in rows
        if entry_id not in deleted_ids
    }
    for obj in db.new:
        if isinstance(obj, MealLogFood) and obj.meal_log_id == meal_log.id and obj.food_id:
            existing.add(obj.food_id)
    return existing


def create_meal_log_with_entries(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    date: date,
    meal_type: MealType,
    entries: Sequence[MealEntryWrite],
    participant_user_ids: Sequence[str],
    notes: str = "",
    mood: str = "",
    meal_log_id: str | None = None,
) -> tuple[MealLog, list[MealLogFood]]:
    """Create a MealLog and its MealLogFood rows without commit/activity/inventory side effects."""
    if not entries:
        raise MealLogReferenceError("meal_log_food_required", "餐食记录至少需要一个食物")
    meal_log = MealLog(
        id=meal_log_id or create_id("meal"),
        family_id=family_id,
        date=date,
        meal_type=meal_type,
        participant_user_ids=list(participant_user_ids),
        notes=notes,
        mood=mood,
        created_by=user_id,
        updated_by=user_id,
    )
    db.add(meal_log)
    db.flush()
    food_entries = append_meal_log_entries(db, meal_log=meal_log, entries=entries)
    return meal_log, food_entries


def append_meal_log_entries(
    db: Session,
    *,
    meal_log: MealLog,
    entries: Sequence[MealEntryWrite],
) -> list[MealLogFood]:
    """Create MealLogFood rows only, enforcing unique food_id per meal and 0.1 rating quantization.

    Callers own commit, activity logging, inventory mutation, participant changes,
    and exactly one parent version bump for the surrounding write.
    """
    if not entries:
        return []

    seen_in_batch: set[str] = set()
    for item in entries:
        food_id = str(item.food_id or "").strip()
        if not food_id:
            raise MealLogReferenceError("meal_log_food_not_found", "食物不存在或不属于当前家庭")
        if food_id in seen_in_batch:
            raise MealLogReferenceError(
                DUPLICATE_MEAL_LOG_FOOD_CODE,
                DUPLICATE_MEAL_LOG_FOOD_MESSAGE,
            )
        seen_in_batch.add(food_id)

    existing_food_ids = _existing_meal_log_food_ids(db, meal_log=meal_log)
    if existing_food_ids.intersection(seen_in_batch):
        raise MealLogReferenceError(
            DUPLICATE_MEAL_LOG_FOOD_CODE,
            DUPLICATE_MEAL_LOG_FOOD_MESSAGE,
        )

    created: list[MealLogFood] = []
    for item in entries:
        entry = MealLogFood(
            id=create_id("meal-food"),
            meal_log_id=meal_log.id,
            food_id=str(item.food_id).strip(),
            servings=item.servings,
            note=item.note,
            rating=canonicalize_meal_rating(item.rating),
        )
        db.add(entry)
        created.append(entry)
    if created:
        db.flush()
    return created
