from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import InvalidOperation, ROUND_HALF_UP, Decimal

from sqlalchemy import inspect as sa_inspect, select
from sqlalchemy.orm import Session

from app.core.enums import MealType
from app.core.utils import create_id
from app.models.domain import Food, MealLog, MealLogFood, Recipe, RecipeCookLog
from app.services.inventory_operation_locking import probe_committed_mysql_ids
from app.services.meal_log_references import MealLogReferenceError

MEAL_RATING_QUANTUM = Decimal("0.1")
MEAL_RATING_MIN = Decimal("0.5")
MEAL_RATING_MAX = Decimal("5.0")
DUPLICATE_MEAL_LOG_FOOD_CODE = "duplicate_meal_log_food"
DUPLICATE_MEAL_LOG_FOOD_MESSAGE = "同一食物不能重复加入一餐"
MEAL_LOG_RATING_INVALID_CODE = "meal_log_rating_invalid"
MEAL_LOG_RATING_INVALID_MESSAGE = "食物评分需在 0.5 到 5.0 之间"
MEAL_LOG_ENTRY_NOT_FOUND_CODE = "meal_log_entry_not_found"
MEAL_LOG_ENTRY_NOT_FOUND_MESSAGE = "餐食菜品条目不存在或不属于该记录"


@dataclass(frozen=True, slots=True)
class MealEntryWrite:
    food_id: str
    servings: Decimal
    note: str = ""
    rating: Decimal | float | int | None = None


@dataclass(frozen=True, slots=True)
class MealEntryRatingUpdate:
    entry_id: str
    rating: Decimal | float | int | None = None


@dataclass(frozen=True, slots=True)
class MealEntryRatingsResult:
    changed_entries: list[tuple[MealLogFood, Decimal | None]]
    cleared_cook_logs: list[tuple[RecipeCookLog, int]]
    affected_entry_ids: set[str] = field(default_factory=set)
    affected_recipe_ids: set[str] = field(default_factory=set)


def resolve_meal_entry_recipe_id(
    db: Session,
    *,
    family_id: str,
    entry: MealLogFood,
    foods_by_id: Mapping[str, Food] | None = None,
) -> str | None:
    food = foods_by_id.get(entry.food_id) if foods_by_id else None
    if food is None and _is_attr_loaded(entry, "food"):
        food = entry.food
    if food is not None:
        return food.recipe_id
    return db.scalar(
        select(Food.recipe_id).where(
            Food.family_id == family_id,
            Food.id == entry.food_id,
        )
    )


def meal_entries_affect_recipes(
    db: Session,
    *,
    family_id: str,
    entries: Sequence[MealLogFood],
    foods_by_id: Mapping[str, Food] | None = None,
) -> bool:
    for entry in entries:
        if resolve_meal_entry_recipe_id(
            db,
            family_id=family_id,
            entry=entry,
            foods_by_id=foods_by_id,
        ):
            return True
    return False


def probe_linked_rated_cook_log_recipe_ids(
    db: Session,
    *,
    family_id: str,
    meal_log_id: str,
    recipe_ids: Sequence[str],
) -> tuple[bool, set[str]]:
    """Return ``(probed, recipe_ids_with_rated_cook_log)`` without taking gap locks.

    On MySQL, returns ``(False, set())`` when committed probe capacity is unavailable
    so callers fail closed to manual confirmation instead of reading a stale snapshot
    or taking an empty-range gap lock. When ``probed`` is True on MySQL, trusts the
    committed probe result rather than unioning a stale REPEATABLE READ snapshot query.
    """
    unique_recipe_ids = sorted({recipe_id for recipe_id in recipe_ids if recipe_id})
    if not unique_recipe_ids:
        return True, set()
    stmt = (
        select(RecipeCookLog.recipe_id)
        .where(
            RecipeCookLog.family_id == family_id,
            RecipeCookLog.meal_log_id == meal_log_id,
            RecipeCookLog.recipe_id.in_(unique_recipe_ids),
            RecipeCookLog.rating.is_not(None),
            RecipeCookLog.status != "reverted",
        )
        .distinct()
    )
    probed, probed_recipe_ids = probe_committed_mysql_ids(db, stmt)
    if not probed:
        return False, set()
    bind = db.get_bind()
    engine = getattr(bind, "engine", bind)
    dialect = getattr(engine, "dialect", None)
    if getattr(dialect, "name", None) == "mysql":
        return True, {str(recipe_id) for recipe_id in probed_recipe_ids if recipe_id}
    return True, {
        str(recipe_id)
        for recipe_id in db.scalars(stmt)
        if recipe_id
    }


def canonicalize_meal_rating(value: Decimal | float | int | None) -> Decimal | None:
    """Validate and normalize any meal/cook rating to a 0.1-quantized Decimal in [0.5, 5.0]."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise MealLogReferenceError(MEAL_LOG_RATING_INVALID_CODE, MEAL_LOG_RATING_INVALID_MESSAGE)
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise MealLogReferenceError(
            MEAL_LOG_RATING_INVALID_CODE,
            MEAL_LOG_RATING_INVALID_MESSAGE,
        ) from exc
    if not parsed.is_finite():
        raise MealLogReferenceError(MEAL_LOG_RATING_INVALID_CODE, MEAL_LOG_RATING_INVALID_MESSAGE)
    if parsed < MEAL_RATING_MIN or parsed > MEAL_RATING_MAX:
        raise MealLogReferenceError(MEAL_LOG_RATING_INVALID_CODE, MEAL_LOG_RATING_INVALID_MESSAGE)
    return parsed.quantize(MEAL_RATING_QUANTUM, rounding=ROUND_HALF_UP)


def _is_attr_loaded(obj: object, attr: str) -> bool:
    state = sa_inspect(obj, raiseerr=False)
    if state is None:
        return True
    return attr not in state.unloaded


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

    if not _is_attr_loaded(food, "recipe"):
        return ratings
    recipe = getattr(food, "recipe", None)
    if recipe is None or not _is_attr_loaded(recipe, "cook_logs"):
        return ratings
    cook_logs = getattr(recipe, "cook_logs", None)
    if cook_logs:
        for cook_log in cook_logs:
            if getattr(cook_log, "status", "applied") == "reverted":
                continue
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
    date_from: date | None = None,
    date_to: date | None = None,
) -> list[float]:
    """Collect unified ratings for a Recipe from linked MealLogFood entries + deduplicated cook logs."""
    ratings: list[float] = []
    rated_meal_log_ids: set[str] = set()
    if meal_logs is not None and foods is not None:
        linked_food_ids = {food.id for food in foods if food.recipe_id == recipe.id}
        if linked_food_ids:
            for log in meal_logs:
                if date_from is not None and log.date < date_from:
                    continue
                if date_to is not None and log.date > date_to:
                    continue
                for entry in log.food_entries:
                    if entry.food_id in linked_food_ids and entry.rating is not None:
                        ratings.append(float(entry.rating))
                        rated_meal_log_ids.add(log.id)

    if not _is_attr_loaded(recipe, "cook_logs"):
        return ratings
    for cook_log in recipe.cook_logs:
        if getattr(cook_log, "status", "applied") == "reverted":
            continue
        if date_from is not None and cook_log.cook_date < date_from:
            continue
        if date_to is not None and cook_log.cook_date > date_to:
            continue
        if cook_log.rating is None:
            continue
        if cook_log.meal_log_id and cook_log.meal_log_id in rated_meal_log_ids:
            continue
        ratings.append(float(cook_log.rating))
    return ratings


def _existing_meal_log_food_ids(db: Session, *, meal_log: MealLog) -> set[str]:
    """Return active food_ids on meal_log accounting for unflushed deletes, removes, edits, and inserts."""
    deleted_ids = {
        obj.id
        for obj in db.deleted
        if isinstance(obj, MealLogFood) and obj.id is not None
    }
    rows = db.execute(
        select(MealLogFood.id, MealLogFood.food_id).where(MealLogFood.meal_log_id == meal_log.id)
    ).all()
    active_by_id: dict[str, str] = {
        entry_id: food_id
        for entry_id, food_id in rows
        if entry_id not in deleted_ids
    }
    for obj in db.dirty:
        if not isinstance(obj, MealLogFood) or obj.id is None:
            continue
        if obj.id in deleted_ids:
            active_by_id.pop(obj.id, None)
        elif obj.meal_log_id == meal_log.id:
            if obj.food_id:
                active_by_id[obj.id] = obj.food_id
        elif obj.id in active_by_id:
            active_by_id.pop(obj.id, None)

    existing = set(active_by_id.values())
    if _is_attr_loaded(meal_log, "food_entries"):
        meal_state = sa_inspect(meal_log, raiseerr=False)
        if meal_state is not None:
            removed_entries = meal_state.attrs.food_entries.history.deleted or ()
            for removed in removed_entries:
                if isinstance(removed, MealLogFood) and removed.id is not None:
                    active_by_id.pop(removed.id, None)
        existing = set(active_by_id.values())
        for entry in list(meal_log.food_entries):
            if entry in db.deleted:
                continue
            if entry.food_id:
                existing.add(entry.food_id)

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
    food_entries = append_meal_log_entries(
        db,
        meal_log=meal_log,
        entries=entries,
        _is_new_meal_log=True,
    )
    return meal_log, food_entries


def append_meal_log_entries(
    db: Session,
    *,
    meal_log: MealLog,
    entries: Sequence[MealEntryWrite],
    _is_new_meal_log: bool = False,
) -> list[MealLogFood]:
    """Create MealLogFood rows only, enforcing unique food_id per meal and 0.1 rating quantization.

    Callers own commit, activity logging, inventory mutation, participant changes,
    and exactly one parent version bump for the surrounding write.
    """
    if not entries:
        return []

    seen_in_batch: set[str] = set()
    normalized_items: list[tuple[str, MealEntryWrite, Decimal, Decimal | None]] = []
    for item in entries:
        food_id = str(item.food_id or "").strip()
        if not food_id:
            raise MealLogReferenceError("meal_log_food_not_found", "食物不存在或不属于当前家庭")
        if food_id in seen_in_batch:
            raise MealLogReferenceError(
                DUPLICATE_MEAL_LOG_FOOD_CODE,
                DUPLICATE_MEAL_LOG_FOOD_MESSAGE,
            )
        servings_dec = Decimal(str(item.servings)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if not servings_dec.is_finite() or servings_dec <= 0:
            raise MealLogReferenceError("invalid_meal_log_servings", "份量至少为 0.01")
        seen_in_batch.add(food_id)
        normalized_items.append((food_id, item, servings_dec, canonicalize_meal_rating(item.rating)))

    if not _is_new_meal_log:
        existing_food_ids = _existing_meal_log_food_ids(db, meal_log=meal_log)
        if existing_food_ids.intersection(seen_in_batch):
            raise MealLogReferenceError(
                DUPLICATE_MEAL_LOG_FOOD_CODE,
                DUPLICATE_MEAL_LOG_FOOD_MESSAGE,
            )

    created: list[MealLogFood] = []
    sync_loaded_entries = _is_attr_loaded(meal_log, "food_entries")
    for food_id, item, canonical_servings, canonical_rating in normalized_items:
        entry = MealLogFood(
            id=create_id("meal-food"),
            meal_log_id=meal_log.id,
            food_id=food_id,
            servings=canonical_servings,
            note=item.note,
            rating=canonical_rating,
        )
        db.add(entry)
        if sync_loaded_entries and entry not in meal_log.food_entries:
            meal_log.food_entries.append(entry)
        created.append(entry)
    if created:
        db.flush()
    return created


def apply_meal_log_entry_ratings(
    db: Session,
    *,
    meal_log: MealLog,
    ratings: Sequence[MealEntryRatingUpdate],
    actor_user_id: str,
) -> MealEntryRatingsResult:
    """Apply quantized ratings to MealLogFood rows under held Food->MealLog locks.

    Duplicate entry_ids in one request collapse to their last value so cleared-rating
    sync and revert tracking match the final state. When an entry's final rating is
    cleared to None, also clears any linked RecipeCookLog.rating for the same
    (family_id, meal_log_id, recipe_id) so the historical cook rating does not resurrect.
    """
    entries_by_id = {entry.id: entry for entry in meal_log.food_entries}
    final_ratings_by_entry_id: dict[str, Decimal | None] = {}
    for item in ratings:
        if item.entry_id not in entries_by_id:
            raise MealLogReferenceError(
                MEAL_LOG_ENTRY_NOT_FOUND_CODE,
                MEAL_LOG_ENTRY_NOT_FOUND_MESSAGE,
            )
        final_ratings_by_entry_id[item.entry_id] = canonicalize_meal_rating(item.rating)

    changed_entries: list[tuple[MealLogFood, Decimal | None]] = []
    affected_entry_ids: set[str] = set()
    affected_recipe_ids: set[str] = set()
    cleared_recipe_ids: set[str] = set()
    cleared_entry_ids_by_recipe_id: dict[str, set[str]] = {}
    for entry_id, next_rating in final_ratings_by_entry_id.items():
        entry = entries_by_id[entry_id]
        before_rating = canonicalize_meal_rating(entry.rating)
        recipe_id = resolve_meal_entry_recipe_id(
            db,
            family_id=meal_log.family_id,
            entry=entry,
        )
        if before_rating != next_rating:
            changed_entries.append((entry, before_rating))
            affected_entry_ids.add(entry.id)
            if recipe_id:
                affected_recipe_ids.add(recipe_id)
        entry.rating = next_rating
        if next_rating is None and recipe_id:
            cleared_recipe_ids.add(recipe_id)
            cleared_entry_ids_by_recipe_id.setdefault(recipe_id, set()).add(entry.id)

    cleared_cook_logs: list[tuple[RecipeCookLog, int]] = []
    if cleared_recipe_ids:
        linked_cook_logs = list(
            db.scalars(
                select(RecipeCookLog)
                .where(
                    RecipeCookLog.family_id == meal_log.family_id,
                    RecipeCookLog.meal_log_id == meal_log.id,
                    RecipeCookLog.recipe_id.in_(sorted(cleared_recipe_ids)),
                    RecipeCookLog.rating.is_not(None),
                    RecipeCookLog.status != "reverted",
                )
                .order_by(RecipeCookLog.id.asc())
                .with_for_update()
            )
        )
        for cook_log in linked_cook_logs:
            assert cook_log.rating is not None
            cleared_cook_logs.append((cook_log, int(cook_log.rating)))
            affected_recipe_ids.add(cook_log.recipe_id)
            affected_entry_ids.update(cleared_entry_ids_by_recipe_id.get(cook_log.recipe_id, ()))
            cook_log.rating = None
            cook_log.updated_by = actor_user_id

    return MealEntryRatingsResult(
        changed_entries=changed_entries,
        cleared_cook_logs=cleared_cook_logs,
        affected_entry_ids=affected_entry_ids,
        affected_recipe_ids=affected_recipe_ids,
    )
