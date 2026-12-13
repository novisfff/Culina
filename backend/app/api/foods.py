from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.exc import StaleDataError
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.deps import get_current_auth
from app.core.enums import FoodType, MealType
from app.core.utils import utcnow
from app.db.session import get_db
from app.db.transactions import commit_session
from app.models.domain import Food, MealLog, MealLogFood, Recipe, RecipeCookLog
from app.repos.media import get_food_media_map
from app.schemas.deletion import FoodRecipeDeletionCheckOut
from app.schemas.foods import (
    CreateFoodRequest,
    FoodArchiveRequest,
    FoodOut,
    FoodRecommendationsOut,
    FoodStockChangeOut,
    FoodStockChangeRequest,
    UpdateFoodFavoriteRequest,
    UpdateFoodRequest,
)
from app.services.entity_deletion import (
    EntityDeletionConflictError,
    EntityDeletionNotFoundError,
    check_food_deletion,
    delete_food_with_guard,
    entity_deletion_conflict_detail,
)
from app.services.clock import now_for_family, today_for_family
from app.services.dietary_avoidances import (
    collect_effective_family_avoidances,
    food_matches_avoidances,
    load_ingredients_for_avoidance_check,
)
from app.services.food_inventory import (
    FoodStockSummary,
    load_food_stock_summaries,
    load_food_stock_summary,
)
from app.services.food_writes import (
    FoodMediaJobNotFoundError,
    FoodNotFoundError,
    FoodWriteValidationError,
    READY_LIKE_TYPES,
    create_food as create_food_record,
    set_food_favorite as set_food_favorite_record,
    update_food as update_food_record,
)
from app.services.inventory_operation_locking import InventoryTargetNotFoundError
from app.services.inventory_operations import (
    consume_food_inventory_with_ledger,
    dispose_food_inventory_with_ledger,
    restock_food_inventory_with_ledger,
)
from app.services.inventory_versions import STALE_INVENTORY_DETAIL, InventoryConflictError, conflict_detail, require_expected_version
from app.services.ingredient_units import UnitConversionError
from app.services.inventory_usage import load_available_inventory_by_ingredient, recipe_availability_summary
from app.services.meal_log_foods import is_food_recommendation_eligible
from app.services.meal_log_writes import collect_food_ratings
from app.services.search.hybrid import hybrid_search
from app.services.serializers import serialize_food
from app.services.soft_archive import (
    SoftArchiveConflictError,
    SoftArchiveNotFoundError,
    archive_food as archive_food_record,
    restore_food as restore_food_record,
    soft_archive_conflict_detail,
)

router = APIRouter(tags=["foods"])


OUTSIDE_TYPES = {FoodType.TAKEOUT.value, FoodType.DINING_OUT.value}
POSITIVE_REASON_LABELS = {
    "target_meal": "适合{meal}",
    "meal_needed": "今天还没吃{meal}",
    "regular_meal": "适合正餐",
    "favorite": "已收藏",
    "frequent": "常吃",
    "high_rating": "高评分",
    "repurchase": "愿意复购",
    "expiring_today": "今天到期",
    "expiring_soon": "{days} 天内到期",
    "recipe_ready": "家里可直接做",
    "recipe_partial": "食材基本够",
    "quick_recipe": "20 分钟内",
    "fresh_gap": "最近没吃过",
}


def _commit_food_session(db: Session) -> None:
    try:
        commit_session(db)
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=STALE_INVENTORY_DETAIL,
        ) from exc


def _food_conflict_http(exc: InventoryConflictError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=conflict_detail(exc))


def _require_expected_food_version(food: Food, expected_row_version: int) -> None:
    try:
        require_expected_version(
            food,
            expected_row_version,
            entity_type="food",
            entity_id=food.id,
        )
    except InventoryConflictError as exc:
        raise _food_conflict_http(exc) from exc


def _normalize_meal_type_value(value: MealType | str) -> str:
    return value.value if isinstance(value, MealType) else value


FOOD_RECOMMENDATION_WINDOW_DAYS = 90


@dataclass(slots=True)
class _FoodRecommendationUsage:
    count_90_days: int = 0
    last_used: date | None = None
    rating_sum: float = 0.0
    rating_count: int = 0


def _resolve_target_meal_type_from_slots(
    now: datetime,
    logged_meal_slots: set[tuple[date, str]],
    meal_type: MealType | None,
) -> MealType:
    if meal_type is not None:
        return meal_type
    current_time = now.time()
    if time(4, 0) <= current_time < time(9, 30):
        target = MealType.BREAKFAST
    elif time(9, 30) <= current_time < time(13, 30):
        target = MealType.LUNCH
    elif time(13, 30) <= current_time < time(20, 30):
        target = MealType.DINNER
    else:
        target = MealType.SNACK
    if (now.date(), target.value) in logged_meal_slots:
        return {
            MealType.BREAKFAST: MealType.LUNCH,
            MealType.LUNCH: MealType.DINNER,
            MealType.DINNER: MealType.SNACK,
            MealType.SNACK: MealType.BREAKFAST,
        }[target]
    return target


def _resolve_target_meal_type(now: datetime, meal_logs: list[MealLog], meal_type: MealType | None) -> MealType:
    logged_meal_slots = {
        (log.date, _normalize_meal_type_value(log.meal_type))
        for log in meal_logs
        if log.date == now.date()
    }
    return _resolve_target_meal_type_from_slots(now, logged_meal_slots, meal_type)


def _food_usage(food: Food, meal_logs: list[MealLog], today: date) -> tuple[int, int, date | None, bool]:
    count_90_days = 0
    last_used: date | None = None
    eaten_today = False
    window_start = today - timedelta(days=FOOD_RECOMMENDATION_WINDOW_DAYS)
    for log in meal_logs:
        if not any(entry.food_id == food.id for entry in log.food_entries):
            continue
        if window_start <= log.date <= today:
            count_90_days += 1
        if last_used is None or log.date > last_used:
            last_used = log.date
        if log.date == today:
            eaten_today = True
    days_since = (today - last_used).days if last_used is not None else 999
    return count_90_days, days_since, last_used, eaten_today


def _load_food_recommendation_usage(
    db: Session,
    *,
    family_id: str,
    foods: list[Food],
    target_date: date,
) -> dict[str, _FoodRecommendationUsage]:
    window_start = target_date - timedelta(days=FOOD_RECOMMENDATION_WINDOW_DAYS)
    usage_by_food_id: dict[str, _FoodRecommendationUsage] = {}
    rows = db.execute(
        select(
            MealLogFood.food_id,
            func.count(func.distinct(MealLog.id)),
            func.max(MealLog.date),
            func.sum(MealLogFood.rating),
            func.count(MealLogFood.rating),
        )
        .join(MealLog, MealLog.id == MealLogFood.meal_log_id)
        .where(
            MealLog.family_id == family_id,
            MealLog.date >= window_start,
            MealLog.date <= target_date,
        )
        .group_by(MealLogFood.food_id)
    ).all()
    for food_id, distinct_meals, last_date, rating_sum, rating_count in rows:
        usage_by_food_id[food_id] = _FoodRecommendationUsage(
            count_90_days=int(distinct_meals or 0),
            last_used=last_date,
            rating_sum=float(rating_sum or 0.0),
            rating_count=int(rating_count or 0),
        )

    recipe_to_food_ids: dict[str, list[str]] = {}
    for food in foods:
        if food.recipe_id:
            recipe_to_food_ids.setdefault(food.recipe_id, []).append(food.id)

    if recipe_to_food_ids:
        rated_same_recipe_meal = exists(
            select(MealLogFood.id)
            .join(Food, Food.id == MealLogFood.food_id)
            .where(
                MealLogFood.meal_log_id == RecipeCookLog.meal_log_id,
                Food.family_id == family_id,
                Food.recipe_id == RecipeCookLog.recipe_id,
                MealLogFood.rating.is_not(None),
            )
        )
        cook_rows = db.execute(
            select(
                RecipeCookLog.recipe_id,
                func.sum(RecipeCookLog.rating),
                func.count(RecipeCookLog.rating),
            )
            .where(
                RecipeCookLog.family_id == family_id,
                RecipeCookLog.recipe_id.in_(list(recipe_to_food_ids.keys())),
                RecipeCookLog.status != "reverted",
                RecipeCookLog.rating.is_not(None),
                RecipeCookLog.cook_date >= window_start,
                RecipeCookLog.cook_date <= target_date,
                or_(
                    RecipeCookLog.meal_log_id.is_(None),
                    ~rated_same_recipe_meal,
                ),
            )
            .group_by(RecipeCookLog.recipe_id)
        ).all()
        for recipe_id, cook_rating_sum, cook_rating_count in cook_rows:
            add_sum = float(cook_rating_sum or 0.0)
            add_count = int(cook_rating_count or 0)
            if add_count <= 0:
                continue
            for food_id in recipe_to_food_ids.get(recipe_id, ()):
                entry = usage_by_food_id.setdefault(food_id, _FoodRecommendationUsage())
                entry.rating_sum += add_sum
                entry.rating_count += add_count

    return usage_by_food_id


def _days_until(value: date | None, today: date) -> int | None:
    return None if value is None else (value - today).days


def _food_has_missing_decision_info(
    food: Food,
    *,
    stock_summary: FoodStockSummary | None = None,
) -> bool:
    food_type = food.type.value if hasattr(food.type, "value") else food.type
    if not food.suitable_meal_types:
        return True
    if food_type != FoodType.SELF_MADE.value and not food.source_name.strip() and not food.purchase_source.strip():
        return True
    if not food.routine_note.strip() and not food.notes.strip() and not food.scene.strip() and not (food.scene_tags or []):
        return True
    if food_type in READY_LIKE_TYPES:
        if (
            stock_summary is None
            or not stock_summary.has_batches
            or stock_summary.total_quantity is None
            or stock_summary.total_quantity <= 0
            or not stock_summary.unit.strip()
            or stock_summary.earliest_expiry_date is None
        ):
            return True
    return False


def _reason_text(key: str, *, target_meal_type: MealType, days: int | None = None) -> str:
    template = POSITIVE_REASON_LABELS[key]
    meal_labels = {
        MealType.BREAKFAST: "早餐",
        MealType.LUNCH: "午餐",
        MealType.DINNER: "晚餐",
        MealType.SNACK: "加餐",
    }
    return template.format(meal=meal_labels[target_meal_type], days=days or 0)


def _score_food(
    *,
    food: Food,
    meal_logs: list[MealLog] | None = None,
    usage: _FoodRecommendationUsage | None = None,
    target_meal_missing: bool | None = None,
    target_meal_type: MealType,
    target_date: date,
    recipe_availability_by_id: dict[str, dict],
    stock_summary: FoodStockSummary | None = None,
) -> dict:
    food_type = food.type.value if hasattr(food.type, "value") else food.type
    target_meal_value = target_meal_type.value
    suitable_meals = [_normalize_meal_type_value(item) for item in (food.suitable_meal_types or [])]
    score = 0.0
    reason_scores: list[tuple[float, str]] = []
    recipe_availability = None

    def add(value: float, reason_key: str | None = None, days: int | None = None) -> None:
        nonlocal score
        score += value
        if reason_key and value > 0:
            reason_scores.append((value, _reason_text(reason_key, target_meal_type=target_meal_type, days=days)))

    if target_meal_value in suitable_meals:
        add(180, "target_meal")
    elif target_meal_type in {MealType.LUNCH, MealType.DINNER} and any(item in {"lunch", "dinner"} for item in suitable_meals):
        add(50, "regular_meal")

    if target_meal_missing is None:
        logs = meal_logs or []
        target_meal_missing = not any(
            log.date == target_date and _normalize_meal_type_value(log.meal_type) == target_meal_type.value
            for log in logs
        )
    if target_meal_missing:
        add(60, "meal_needed")

    if usage is not None:
        usage_count = usage.count_90_days
        last_used = usage.last_used
        days_since = (target_date - last_used).days if last_used is not None else 999
        eaten_today = last_used == target_date
    else:
        usage_count, days_since, _, eaten_today = _food_usage(food, meal_logs or [], target_date)
    if eaten_today:
        add(-220)
    elif days_since <= 1:
        add(-160)
    elif days_since <= 3:
        add(-90)
    elif days_since <= 7:
        add(-35)
    elif days_since >= 8 and usage_count > 0:
        add(25, "fresh_gap")

    if food.favorite:
        add(70, "favorite")
    if usage_count >= 3:
        add(45, "frequent")
    if usage is not None:
        effective_rating = (
            usage.rating_sum / usage.rating_count
            if usage.rating_count > 0
            else (float(food.rating) if food.rating is not None else None)
        )
    else:
        meal_ratings = collect_food_ratings(food, meal_logs or [])
        effective_rating = (
            sum(meal_ratings) / len(meal_ratings)
            if meal_ratings
            else (float(food.rating) if food.rating is not None else None)
        )
    if effective_rating is not None and effective_rating >= 4:
        add(55, "high_rating")
    elif effective_rating is not None and effective_rating < 3:
        add(-20)
    if food.repurchase is True:
        add(45, "repurchase")
    elif food.repurchase is False:
        add(-140)

    effective_expiry = (
        stock_summary.earliest_usable_expiry_date
        if stock_summary is not None and stock_summary.has_batches
        else None
    )
    effective_qty = (
        stock_summary.total_quantity
        if stock_summary is not None and stock_summary.has_batches
        else None
    )
    if food_type in READY_LIKE_TYPES:
        days = _days_until(effective_expiry, target_date)
        if effective_qty is not None and effective_qty <= 0:
            add(-180)
        if days is not None:
            if days == 0:
                add(260, "expiring_today")
            elif 0 < days <= 3:
                add(220, "expiring_soon", days=days)
            elif 3 < days <= 7:
                add(150, "expiring_soon", days=days)

    if food_type == FoodType.SELF_MADE.value:
        if food.recipe is None:
            add(-90)
        else:
            recipe_availability = recipe_availability_by_id.get(food.recipe.id)
            if recipe_availability["availability"] == "ready":
                add(130, "recipe_ready")
            elif recipe_availability["availability"] == "partial":
                add(40, "recipe_partial")
            else:
                add(-90)
            if food.recipe.prep_minutes <= 20:
                add(35, "quick_recipe")

    if _food_has_missing_decision_info(food, stock_summary=stock_summary):
        add(-35)

    primary_action = (
        "cook_recipe"
        if food_type == FoodType.SELF_MADE.value and food.recipe_id
        else "quick_add_meal"
        if food_type in OUTSIDE_TYPES or food_type in READY_LIKE_TYPES
        else "review_food"
    )
    reasons = [reason for _, reason in sorted(reason_scores, key=lambda item: item[0], reverse=True)]
    deduped_reasons = list(dict.fromkeys(reasons))[:3] or ["可作为备选"]
    expiry_days = _days_until(effective_expiry, target_date)
    return {
        "food": food,
        "score": score,
        "reasons": deduped_reasons,
        "primary_action": primary_action,
        "recipe_availability": recipe_availability,
        "food_type": food_type,
        "is_expiring": food_type in READY_LIKE_TYPES and (expiry_days is not None and 0 <= expiry_days <= 7),
    }


def _recommendation_bucket(food_type: str) -> str:
    if food_type == FoodType.SELF_MADE.value:
        return "selfMade"
    if food_type in OUTSIDE_TYPES:
        return "outside"
    if food_type in READY_LIKE_TYPES:
        return "ready"
    return food_type


def _diversify_recommendations(scored: list[dict], limit: int) -> list[dict]:
    if limit <= 3:
        return scored[:limit]
    expiring = [item for item in scored if item["is_expiring"]]
    selected: list[dict] = []
    for item in expiring[:3]:
        if item not in selected:
            selected.append(item)
    for bucket in ["selfMade", "outside", "ready"]:
        if len(selected) >= 3:
            break
        candidate = next((item for item in scored if item not in selected and _recommendation_bucket(item["food_type"]) == bucket), None)
        if candidate:
            selected.append(candidate)
    for item in scored:
        if len(selected) >= limit:
            break
        if item not in selected:
            selected.append(item)
    return selected[:limit]


@router.get("/api/foods/recommendations", response_model=FoodRecommendationsOut)
def recommend_foods(
    limit: int = Query(default=12, ge=3, le=30),
    now: datetime | None = Query(default=None),
    meal_type: MealType | None = Query(default=None),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    _, membership = auth
    # Browser ISO timestamps are UTC; retain the legacy local-time meaning of
    # explicitly supplied naive timestamps while normalizing aware instants.
    resolved_now = now if now is not None and now.tzinfo is None else now_for_family(membership.family_id, at=now)
    foods = list(
        db.scalars(
            select(Food)
            .where(Food.family_id == membership.family_id, Food.archived_at.is_(None))
            .options(
                selectinload(Food.recipe).selectinload(Recipe.ingredient_items),
            )
        )
    )
    candidate_slot_dates = {resolved_now.date(), resolved_now.date() + timedelta(days=1)}
    logged_meal_slots = {
        (row_date, _normalize_meal_type_value(row_meal_type))
        for row_date, row_meal_type in db.execute(
            select(MealLog.date, MealLog.meal_type)
            .where(
                MealLog.family_id == membership.family_id,
                MealLog.date.in_(candidate_slot_dates),
            )
            .distinct()
        ).all()
    }
    target_meal_type = _resolve_target_meal_type_from_slots(resolved_now, logged_meal_slots, meal_type)
    target_date = resolved_now.date()
    if meal_type is None and target_meal_type == MealType.BREAKFAST and resolved_now.time() >= time(20, 30):
        target_date = target_date + timedelta(days=1)
    target_meal_missing = (target_date, target_meal_type.value) not in logged_meal_slots
    usage_by_food_id = _load_food_recommendation_usage(
        db,
        family_id=membership.family_id,
        foods=foods,
        target_date=target_date,
    )
    distinct_meal_counts = {
        food_id: item.count_90_days for food_id, item in usage_by_food_id.items()
    }

    stock_summaries = load_food_stock_summaries(
        db,
        family_id=membership.family_id,
        foods=foods,
        today=target_date,
    )
    # Preserve lifetime >=2-meal eligibility for minimal foods not already eligible via other signals.
    lifetime_count_candidates = [
        food.id
        for food in foods
        if distinct_meal_counts.get(food.id, 0) < 2
        and not is_food_recommendation_eligible(
            food,
            distinct_meal_counts.get(food.id, 0),
            target_date=target_date,
            stock_summary=stock_summaries.get(food.id),
        )
    ]
    if lifetime_count_candidates:
        for food_id, lifetime_meals in db.execute(
            select(MealLogFood.food_id, func.count(func.distinct(MealLog.id)))
            .join(MealLog, MealLog.id == MealLogFood.meal_log_id)
            .where(
                MealLog.family_id == membership.family_id,
                MealLogFood.food_id.in_(lifetime_count_candidates),
            )
            .group_by(MealLogFood.food_id)
            .having(func.count(func.distinct(MealLog.id)) >= 2)
        ).all():
            distinct_meal_counts[food_id] = max(
                distinct_meal_counts.get(food_id, 0),
                int(lifetime_meals or 0),
            )
    effective_avoidances = collect_effective_family_avoidances(db, family_id=membership.family_id)
    avoidance_ingredient_ids = [
        food.linked_ingredient_id
        for food in foods
        if food.linked_ingredient_id
    ] + [
        item.ingredient_id
        for food in foods
        if food.recipe is not None
        for item in food.recipe.ingredient_items
        if item.ingredient_id
    ]
    avoidance_ingredient_lookup = (
        load_ingredients_for_avoidance_check(
            db,
            family_id=membership.family_id,
            ingredient_ids=avoidance_ingredient_ids,
        )
        if effective_avoidances
        else {}
    )
    eligible_foods = [
        food
        for food in foods
        if is_food_recommendation_eligible(
            food,
            distinct_meal_counts.get(food.id, 0),
            target_date=target_date,
            stock_summary=stock_summaries.get(food.id),
        )
        and not food_matches_avoidances(
            food,
            effective_avoidances,
            ingredient_lookup=avoidance_ingredient_lookup,
        )
    ]
    recipes = [food.recipe for food in eligible_foods if food.recipe is not None]
    ingredient_ids = [item.ingredient_id for recipe in recipes for item in recipe.ingredient_items if item.ingredient_id]
    inventory_by_ingredient = load_available_inventory_by_ingredient(db, family_id=membership.family_id, ingredient_ids=ingredient_ids, today=target_date)
    try:
        recipe_availability_by_id = {
            recipe.id: recipe_availability_summary(
                db,
                family_id=membership.family_id,
                recipe=recipe,
                today=target_date,
                inventory_by_ingredient=inventory_by_ingredient,
            )
            for recipe in recipes
        }
    except UnitConversionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    scored = [
        _score_food(
            food=food,
            usage=usage_by_food_id.get(food.id, _FoodRecommendationUsage()),
            target_meal_missing=target_meal_missing,
            target_meal_type=target_meal_type,
            target_date=target_date,
            recipe_availability_by_id=recipe_availability_by_id,
            stock_summary=stock_summaries.get(food.id),
        )
        for food in eligible_foods
    ]
    scored.sort(key=lambda item: (item["score"], item["food"].updated_at), reverse=True)
    selected = _diversify_recommendations(scored, limit)
    selected_foods = [item["food"] for item in selected]
    media_map = get_food_media_map(
        db,
        family_id=membership.family_id,
        food_ids=[food.id for food in selected_foods],
        foods=selected_foods,
    )
    return {
        "target_meal_type": target_meal_type,
        "target_date": target_date,
        "items": [
            {
                "food": serialize_food(
                    item["food"],
                    media_map,
                    stock_summary=stock_summaries.get(item["food"].id),
                ),
                "score": item["score"],
                "reasons": item["reasons"],
                "primary_action": item["primary_action"],
                "recipe_availability": item["recipe_availability"],
            }
            for item in selected
        ],
    }


def _food_matches_query(food: Food, query_lower: str) -> bool:
    haystack = " ".join(
        part
        for part in (
            food.name,
            food.category,
            food.source_name,
            food.purchase_source,
            food.scene,
            food.notes,
            food.routine_note,
            *(food.flavor_tags or []),
            *(food.scene_tags or []),
        )
        if part
    ).lower()
    return query_lower in haystack


@router.get("/api/foods", response_model=list[FoodOut])
def list_foods(
    q: str = Query(default="", max_length=100),
    include_archived: bool = Query(default=False),
    limit: int | None = Query(default=None, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> list[dict]:
    user, membership = auth
    query = q.strip()
    if query:
        search_limit = max(100, offset + (limit or 100)) if include_archived else (limit or 100)
        search_offset = 0 if include_archived else (offset if limit is not None else 0)
        search_result = hybrid_search(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            query=query,
            scopes=["food"],
            limit=search_limit,
            offset=search_offset,
        )
        ids = [item.entity_id for item in search_result.items if item.entity_type == "food"]
        foods_by_id: dict[str, Food] = {}
        if ids:
            stmt = select(Food).where(Food.family_id == membership.family_id, Food.id.in_(ids))
            if not include_archived:
                stmt = stmt.where(Food.archived_at.is_(None))
            foods_by_id = {item.id: item for item in db.scalars(stmt)}
        foods = [foods_by_id[item_id] for item_id in ids if item_id in foods_by_id]
        if include_archived:
            query_lower = query.lower()
            archived_rows = list(
                db.scalars(
                    select(Food)
                    .where(
                        Food.family_id == membership.family_id,
                        Food.archived_at.is_not(None),
                    )
                    .order_by(Food.updated_at.desc(), Food.id)
                )
            )
            foods.extend(
                item
                for item in archived_rows
                if item.id not in foods_by_id and _food_matches_query(item, query_lower)
            )
            if offset:
                foods = foods[offset:]
            if limit is not None:
                foods = foods[:limit]
        if not foods:
            return []
        media_map = get_food_media_map(
            db,
            family_id=membership.family_id,
            food_ids=[food.id for food in foods],
            foods=foods,
        )
        stock_summaries = load_food_stock_summaries(db, family_id=membership.family_id, foods=foods)
        return [
            serialize_food(food, media_map, stock_summary=stock_summaries.get(food.id))
            for food in foods
        ]

    statement = select(Food).where(Food.family_id == membership.family_id)
    if not include_archived:
        statement = statement.where(Food.archived_at.is_(None))
    statement = statement.order_by(Food.updated_at.desc(), Food.id)
    if limit is not None:
        statement = statement.offset(offset).limit(limit)
    foods = list(db.scalars(statement))
    media_map = get_food_media_map(
        db,
        family_id=membership.family_id,
        food_ids=[food.id for food in foods],
        foods=foods,
    )
    stock_summaries = load_food_stock_summaries(db, family_id=membership.family_id, foods=foods)
    return [
        serialize_food(food, media_map, stock_summary=stock_summaries.get(food.id))
        for food in foods
    ]


def _reject_legacy_food_stock_create_intent(payload: CreateFoodRequest) -> None:
    extra = payload.model_extra or {}
    if extra.get("stock_quantity") is not None or extra.get("expiry_date") not in (None, ""):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="食物资料接口不再写入库存数量或到期日，请先保存食物资料后再前往库存入库",
        )
    legacy_unit = str(extra.get("stock_unit") or "").strip()
    if legacy_unit and "default_unit" not in payload.model_fields_set:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请使用 default_unit 设置食物默认单位，不再通过旧字段 stock_unit 写入",
        )
    legacy_storage = str(extra.get("storage_location") or "").strip()
    if legacy_storage and "default_storage" not in payload.model_fields_set:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请使用 default_storage 设置食物默认存放位置，不再通过旧字段 storage_location 写入",
        )


def _reject_legacy_food_stock_update_intent(
    db: Session,
    *,
    family_id: str,
    food: Food,
    payload: UpdateFoodRequest,
) -> None:
    extra = payload.model_extra or {}
    has_qty_key = "stock_quantity" in extra
    has_expiry_key = "expiry_date" in extra
    has_unit_key = "stock_unit" in extra and "default_unit" not in payload.model_fields_set
    has_storage_key = "storage_location" in extra and "default_storage" not in payload.model_fields_set
    if not (has_qty_key or has_expiry_key or has_unit_key or has_storage_key):
        return
    current_summary = load_food_stock_summary(
        db,
        family_id=family_id,
        food=food,
        current_read=True,
    )
    if has_qty_key:
        raw_qty = extra["stock_quantity"]
        current_qty = (
            current_summary.total_quantity.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if current_summary.has_batches and current_summary.total_quantity is not None
            else None
        )
        if raw_qty is None:
            if current_qty is not None:
                raise FoodWriteValidationError("食物资料接口不再修改库存数量或到期日，请前往库存页操作")
        else:
            try:
                submitted_qty = Decimal(str(raw_qty)).quantize(
                    Decimal("0.01"),
                    rounding=ROUND_HALF_UP,
                )
            except Exception as exc:  # noqa: BLE001
                raise FoodWriteValidationError("食物资料接口不再修改库存数量或到期日，请前往库存页操作") from exc
            if current_qty is None or submitted_qty != current_qty:
                raise FoodWriteValidationError("食物资料接口不再修改库存数量或到期日，请前往库存页操作")
    if has_expiry_key:
        raw_exp = extra["expiry_date"]
        current_exp = (
            current_summary.earliest_expiry_date.isoformat()
            if current_summary.has_batches and current_summary.earliest_expiry_date is not None
            else None
        )
        if raw_exp in (None, ""):
            if current_exp is not None:
                raise FoodWriteValidationError("食物资料接口不再修改库存数量或到期日，请前往库存页操作")
        else:
            submitted_exp = raw_exp.isoformat() if hasattr(raw_exp, "isoformat") else str(raw_exp).strip()[:10]
            if submitted_exp != current_exp:
                raise FoodWriteValidationError("食物资料接口不再修改库存数量或到期日，请前往库存页操作")
    if has_unit_key:
        submitted_unit = str(extra.get("stock_unit") or "").strip()
        current_unit = (
            current_summary.unit or (food.default_unit or "")
            if current_summary.has_batches
            else (food.default_unit or "")
        ).strip()
        if submitted_unit != current_unit:
            raise FoodWriteValidationError("食物资料接口不再通过旧字段 stock_unit 修改单位，请使用 default_unit 或前往库存页操作")
    if has_storage_key:
        submitted_storage = str(extra.get("storage_location") or "").strip()
        current_storage = (
            current_summary.primary_storage_location or (food.default_storage or "")
            if current_summary.has_batches
            else (food.default_storage or "")
        ).strip()
        if submitted_storage != current_storage:
            raise FoodWriteValidationError("食物资料接口不再通过旧字段 storage_location 修改位置，请使用 default_storage 或前往库存页操作")


@router.post("/api/foods", response_model=FoodOut, status_code=status.HTTP_201_CREATED)
def create_food(
    payload: CreateFoodRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    _reject_legacy_food_stock_create_intent(payload)
    try:
        food = create_food_record(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            payload=payload,
        )
    except FoodWriteValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except FoodMediaJobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    commit_session(db)
    media_map = get_food_media_map(db, family_id=membership.family_id, food_ids=[food.id], foods=[food])
    stock_summary = load_food_stock_summary(db, family_id=membership.family_id, food=food)
    return serialize_food(food, media_map, stock_summary=stock_summary)


@router.patch("/api/foods/{food_id}", response_model=FoodOut)
def update_food(
    food_id: str,
    payload: UpdateFoodRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    if payload.expected_row_version is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="expected_row_version is required",
        )
    # End any read-only auth transaction so MySQL REPEATABLE READ opens its
    # snapshot AFTER locking Food and observes concurrently created plan items.
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    try:
        food = update_food_record(
            db,
            family_id=family_id,
            user_id=user_id,
            food_id=food_id,
            payload=payload,
            expected_row_version=payload.expected_row_version,
            before_update_check=lambda locked_food: _reject_legacy_food_stock_update_intent(
                db,
                family_id=family_id,
                food=locked_food,
                payload=payload,
            ),
        )
    except FoodNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Food not found") from exc
    except InventoryConflictError as exc:
        raise _food_conflict_http(exc) from exc
    except FoodWriteValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except FoodMediaJobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    _commit_food_session(db)
    media_map = get_food_media_map(db, family_id=family_id, food_ids=[food.id], foods=[food])
    stock_summary = load_food_stock_summary(db, family_id=family_id, food=food)
    return serialize_food(food, media_map, stock_summary=stock_summary)


@router.patch("/api/foods/{food_id}/favorite", response_model=FoodOut)
def update_food_favorite(
    food_id: str,
    payload: UpdateFoodFavoriteRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        food, _ = set_food_favorite_record(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            food_id=food_id,
            favorite=payload.favorite,
            expected_row_version=payload.expected_row_version,
        )
    except FoodNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Food not found") from exc
    except InventoryConflictError as exc:
        raise _food_conflict_http(exc) from exc
    _commit_food_session(db)
    media_map = get_food_media_map(db, family_id=membership.family_id, food_ids=[food.id], foods=[food])
    stock_summary = load_food_stock_summary(db, family_id=membership.family_id, food=food)
    return serialize_food(food, media_map, stock_summary=stock_summary)


@router.post("/api/foods/{food_id}/stock/restock", response_model=FoodStockChangeOut)
def restock_food_stock(
    food_id: str,
    payload: FoodStockChangeRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    try:
        response_payload, _ledger = restock_food_inventory_with_ledger(
            db,
            family_id=family_id,
            user_id=user_id,
            food_id=food_id,
            expected_row_version=payload.expected_row_version,
            quantity=Decimal(str(payload.quantity)),
            unit=payload.unit,
            purchase_date=today_for_family(family_id),
            expiry_date=payload.expiry_date,
            purchase_source=payload.purchase_source,
            storage_location=payload.storage_location,
            notes=payload.note,
            client_request_id=payload.client_request_id,
            now=utcnow(),
        )
    except InventoryTargetNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Food not found") from exc
    except InventoryConflictError as exc:
        db.rollback()
        raise _food_conflict_http(exc) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _commit_food_session(db)
    return response_payload


@router.post("/api/foods/{food_id}/stock/consume", response_model=FoodStockChangeOut)
def consume_food_stock(
    food_id: str,
    payload: FoodStockChangeRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    try:
        response_payload, _ledger = consume_food_inventory_with_ledger(
            db,
            family_id=family_id,
            user_id=user_id,
            food_id=food_id,
            expected_row_version=payload.expected_row_version,
            quantity=Decimal(str(payload.quantity)),
            unit=payload.unit,
            today=today_for_family(family_id),
            note=payload.note,
            client_request_id=payload.client_request_id,
            now=utcnow(),
        )
    except InventoryTargetNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Food not found") from exc
    except InventoryConflictError as exc:
        db.rollback()
        raise _food_conflict_http(exc) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _commit_food_session(db)
    return response_payload


@router.post("/api/foods/{food_id}/stock/dispose", response_model=FoodStockChangeOut)
def dispose_food_stock(
    food_id: str,
    payload: FoodStockChangeRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    try:
        response_payload, _ledger = dispose_food_inventory_with_ledger(
            db,
            family_id=family_id,
            user_id=user_id,
            food_id=food_id,
            expected_row_version=payload.expected_row_version,
            quantity=Decimal(str(payload.quantity)),
            unit=payload.unit,
            reason=payload.reason,
            today=today_for_family(family_id),
            client_request_id=payload.client_request_id,
            now=utcnow(),
        )
    except InventoryTargetNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Food not found") from exc
    except InventoryConflictError as exc:
        db.rollback()
        raise _food_conflict_http(exc) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _commit_food_session(db)
    return response_payload


@router.post("/api/foods/{food_id}/archive", response_model=FoodOut)
def archive_food(
    food_id: str,
    payload: FoodArchiveRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    try:
        food = archive_food_record(
            db,
            family_id=family_id,
            actor_user_id=user_id,
            food_id=food_id,
            expected_row_version=payload.expected_row_version,
        )
    except SoftArchiveNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Food not found") from exc
    except InventoryConflictError as exc:
        db.rollback()
        raise _food_conflict_http(exc) from exc
    except SoftArchiveConflictError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=soft_archive_conflict_detail(exc),
        ) from exc
    _commit_food_session(db)
    media_map = get_food_media_map(db, family_id=family_id, food_ids=[food.id], foods=[food])
    stock_summary = load_food_stock_summary(db, family_id=family_id, food=food)
    return serialize_food(food, media_map, stock_summary=stock_summary)


@router.post("/api/foods/{food_id}/restore", response_model=FoodOut)
def restore_food(
    food_id: str,
    payload: FoodArchiveRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    try:
        food = restore_food_record(
            db,
            family_id=family_id,
            actor_user_id=user_id,
            food_id=food_id,
            expected_row_version=payload.expected_row_version,
        )
    except SoftArchiveNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Food not found") from exc
    except InventoryConflictError as exc:
        db.rollback()
        raise _food_conflict_http(exc) from exc
    except SoftArchiveConflictError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=soft_archive_conflict_detail(exc),
        ) from exc
    _commit_food_session(db)
    media_map = get_food_media_map(db, family_id=family_id, food_ids=[food.id], foods=[food])
    stock_summary = load_food_stock_summary(db, family_id=family_id, food=food)
    return serialize_food(food, media_map, stock_summary=stock_summary)


@router.get("/api/foods/{food_id}/deletion-check", response_model=FoodRecipeDeletionCheckOut)
def get_food_deletion_check(
    food_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> FoodRecipeDeletionCheckOut:
    _, membership = auth
    try:
        return check_food_deletion(
            db,
            family_id=membership.family_id,
            food_id=food_id,
        )
    except EntityDeletionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Food not found") from exc


@router.delete("/api/foods/{food_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
def delete_food(
    food_id: str,
    expected_row_version: int = Query(..., ge=1),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> None:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    try:
        delete_food_with_guard(
            db,
            family_id=family_id,
            actor_user_id=user_id,
            food_id=food_id,
            expected_row_version=expected_row_version,
        )
    except EntityDeletionNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Food not found") from exc
    except InventoryConflictError as exc:
        db.rollback()
        raise _food_conflict_http(exc) from exc
    except EntityDeletionConflictError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=entity_deletion_conflict_detail(exc),
        ) from exc
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=STALE_INVENTORY_DETAIL,
        ) from exc
    _commit_food_session(db)
    return None
