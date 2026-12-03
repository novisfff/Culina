from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.domain import Food, MealLog, MealLogFood


@dataclass(frozen=True)
class MealFoodOccurrence:
    meal_log_id: str
    meal_date: date
    meal_created_at: datetime
    food_id: str
    food_name: str
    food_type: str
    entry_rating: Decimal | None
    food_archived: bool = False


def list_meal_food_occurrences(
    db: Session,
    *,
    family_id: str,
    active_since: date | None = None,
    history_since: date | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    exclude_archived: bool = True,
) -> list[MealFoodOccurrence]:
    """Return family-scoped occurrence rows for insight aggregation.

    Each MealLogFood entry becomes one row. The service layer is responsible for
    collapsing duplicate entries within the same meal.
    """
    conditions = [
        MealLog.family_id == family_id,
        Food.family_id == family_id,
    ]
    if exclude_archived:
        conditions.append(Food.archived_at.is_(None))
    effective_lower_bound = date_from if date_from is not None else history_since
    if effective_lower_bound is not None:
        conditions.append(MealLog.date >= effective_lower_bound)
    if date_to is not None:
        conditions.append(MealLog.date <= date_to)
    if active_since is not None:
        active_conditions = [
            MealLog.family_id == family_id,
            MealLog.date >= active_since,
        ]
        if date_to is not None:
            active_conditions.append(MealLog.date <= date_to)
        active_food_ids = (
            select(MealLogFood.food_id)
            .join(MealLog, MealLog.id == MealLogFood.meal_log_id)
            .where(*active_conditions)
            .distinct()
        )
        conditions.append(Food.id.in_(active_food_ids))

    rows = db.execute(
        select(
            MealLog.id,
            MealLog.date,
            MealLog.created_at,
            Food.id,
            Food.name,
            Food.type,
            MealLogFood.rating,
            Food.archived_at,
        )
        .join(MealLogFood, MealLogFood.meal_log_id == MealLog.id)
        .join(Food, Food.id == MealLogFood.food_id)
        .where(*conditions)
        .order_by(
            MealLog.date.desc(),
            MealLog.created_at.desc(),
            MealLog.id.desc(),
            Food.id.asc(),
            MealLogFood.id.asc(),
        )
    ).all()

    occurrences: list[MealFoodOccurrence] = []
    for (
        meal_log_id,
        meal_date,
        meal_created_at,
        food_id,
        food_name,
        food_type,
        entry_rating,
        food_archived_at,
    ) in rows:
        food_type_value = food_type.value if hasattr(food_type, "value") else str(food_type)
        occurrences.append(
            MealFoodOccurrence(
                meal_log_id=meal_log_id,
                meal_date=meal_date,
                meal_created_at=meal_created_at,
                food_id=food_id,
                food_name=food_name,
                food_type=food_type_value,
                entry_rating=entry_rating,
                food_archived=food_archived_at is not None,
            )
        )
    return occurrences
