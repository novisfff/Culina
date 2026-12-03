from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import case, func, select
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


@dataclass(frozen=True)
class ActiveFoodInsightSummary:
    food_id: str
    food_name: str
    food_type: str
    total_meal_count: int
    recent_meal_count: int
    last_eaten_on: date
    rating_count: int
    rating_sum: Decimal
    latest_rating: Decimal | None


def list_active_food_insight_summaries(
    db: Session,
    *,
    family_id: str,
    today: date,
    active_window_days: int = 180,
    recent_window_days: int = 30,
) -> list[ActiveFoodInsightSummary]:
    """Return SQL-aggregated insight metrics for non-archived foods eaten within the active window.

    Filters out archived foods and foods not eaten in [today - active_window_days, today],
    then aggregates exact lifetime meal/rating metrics (for meals <= today) in SQL so
    result size scales with active foods rather than historical meal log count.
    """
    active_since = today - timedelta(days=active_window_days)
    recent_since = today - timedelta(days=recent_window_days)

    active_food_ids = (
        select(MealLogFood.food_id)
        .join(MealLog, MealLog.id == MealLogFood.meal_log_id)
        .join(Food, Food.id == MealLogFood.food_id)
        .where(
            MealLog.family_id == family_id,
            Food.family_id == family_id,
            Food.archived_at.is_(None),
            MealLog.date >= active_since,
            MealLog.date <= today,
        )
        .distinct()
    )

    recent_meal_id = case(
        (MealLog.date >= recent_since, MealLog.id),
        else_=None,
    )

    summary_rows = db.execute(
        select(
            Food.id,
            Food.name,
            Food.type,
            func.count(func.distinct(MealLog.id)),
            func.count(func.distinct(recent_meal_id)),
            func.max(MealLog.date),
            func.count(MealLogFood.rating),
            func.sum(MealLogFood.rating),
        )
        .join(MealLogFood, MealLogFood.food_id == Food.id)
        .join(MealLog, MealLog.id == MealLogFood.meal_log_id)
        .where(
            MealLog.family_id == family_id,
            Food.family_id == family_id,
            Food.archived_at.is_(None),
            MealLog.date <= today,
            Food.id.in_(active_food_ids),
        )
        .group_by(Food.id, Food.name, Food.type)
    ).all()

    if not summary_rows:
        return []

    rated_food_ids = [
        str(row[0])
        for row in summary_rows
        if int(row[6] or 0) > 0
    ]
    latest_rating_by_food_id: dict[str, Decimal] = {}
    if rated_food_ids:
        ranked_ratings = (
            select(
                MealLogFood.food_id.label("food_id"),
                MealLogFood.rating.label("rating"),
                func.row_number()
                .over(
                    partition_by=MealLogFood.food_id,
                    order_by=(
                        MealLog.date.desc(),
                        MealLog.created_at.desc(),
                        MealLog.id.desc(),
                    ),
                )
                .label("rn"),
            )
            .join(MealLog, MealLog.id == MealLogFood.meal_log_id)
            .where(
                MealLog.family_id == family_id,
                MealLog.date <= today,
                MealLogFood.food_id.in_(rated_food_ids),
                MealLogFood.rating.is_not(None),
            )
            .subquery()
        )
        for food_id, latest_rating in db.execute(
            select(ranked_ratings.c.food_id, ranked_ratings.c.rating).where(
                ranked_ratings.c.rn == 1
            )
        ).all():
            if latest_rating is not None:
                latest_rating_by_food_id[str(food_id)] = Decimal(str(latest_rating))

    summaries: list[ActiveFoodInsightSummary] = []
    for (
        food_id,
        food_name,
        food_type,
        total_meal_count,
        recent_meal_count,
        last_eaten_on,
        rating_count,
        rating_sum,
    ) in summary_rows:
        if last_eaten_on is None:
            continue
        food_type_value = food_type.value if hasattr(food_type, "value") else str(food_type)
        food_id_str = str(food_id)
        summaries.append(
            ActiveFoodInsightSummary(
                food_id=food_id_str,
                food_name=str(food_name),
                food_type=food_type_value,
                total_meal_count=int(total_meal_count or 0),
                recent_meal_count=int(recent_meal_count or 0),
                last_eaten_on=last_eaten_on,
                rating_count=int(rating_count or 0),
                rating_sum=Decimal(str(rating_sum)) if rating_sum is not None else Decimal("0"),
                latest_rating=latest_rating_by_food_id.get(food_id_str),
            )
        )
    return summaries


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
