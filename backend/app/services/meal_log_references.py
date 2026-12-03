from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.core.enums import MembershipStatus
from app.models.domain import Food, Membership, User
from app.services.inventory_operation_locking import InventoryTargetNotFoundError, lock_inventory_targets


@dataclass(frozen=True, slots=True)
class ValidatedMealLogReferences:
    foods_by_id: dict[str, Food]
    participant_user_ids: tuple[str, ...]


class MealLogReferenceError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def meal_log_reference_error_detail(exc: MealLogReferenceError) -> dict[str, str]:
    return {
        "code": exc.code,
        "message": exc.message,
    }


def active_family_participant_statement(family_id: str, user_ids: Sequence[str]) -> Select[tuple[str]]:
    return (
        select(Membership.user_id)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.family_id == family_id,
            Membership.user_id.in_(list(user_ids)),
            Membership.status == MembershipStatus.ACTIVE,
            User.is_active.is_(True),
        )
    )


def family_participant_statement(family_id: str, user_ids: Sequence[str]) -> Select[tuple[str]]:
    """Return user IDs that held an active/former Membership row (ACTIVE, DISABLED, REMOVED) in the family."""
    return (
        select(Membership.user_id)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.family_id == family_id,
            Membership.user_id.in_(list(user_ids)),
            Membership.status.in_(
                (MembershipStatus.ACTIVE, MembershipStatus.DISABLED, MembershipStatus.REMOVED)
            ),
            User.is_active.is_(True),
        )
    )


def normalize_and_validate_participant_user_ids(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    participant_user_ids: Sequence[str],
    preserved_participant_user_ids: Sequence[str] = (),
) -> tuple[str, ...]:
    normalized = tuple(sorted({str(value).strip() for value in participant_user_ids if str(value).strip()}))
    if not normalized:
        normalized = (actor_user_id,)
    preserved_set = {
        str(value).strip()
        for value in preserved_participant_user_ids
        if str(value).strip()
    }
    requested_set = set(normalized)
    preserved_requested = sorted(requested_set & preserved_set)
    newly_added_requested = sorted(requested_set - preserved_set)

    valid_ids: set[str] = set()
    if preserved_requested:
        valid_ids.update(db.scalars(family_participant_statement(family_id, preserved_requested)))
    if newly_added_requested:
        valid_ids.update(db.scalars(active_family_participant_statement(family_id, newly_added_requested)))

    if valid_ids != requested_set:
        raise MealLogReferenceError("meal_log_participant_not_found", "参与成员不存在或不属于当前家庭")
    return normalized


def lock_and_validate_meal_log_references(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    food_ids: Sequence[str],
    participant_user_ids: Sequence[str],
    prelocked_foods: Mapping[str, Food] | None = None,
    allow_archived: bool = False,
    preserved_participant_user_ids: Sequence[str] = (),
) -> ValidatedMealLogReferences:
    raw_food_ids = list(food_ids)
    if not raw_food_ids:
        raise MealLogReferenceError("meal_log_food_required", "餐食记录至少需要一个食物")
    requested_food_ids: list[str] = []
    for value in raw_food_ids:
        cleaned = str(value or "").strip()
        if not cleaned:
            raise MealLogReferenceError("meal_log_food_not_found", "食物不存在或不属于当前家庭")
        requested_food_ids.append(cleaned)
    if len(requested_food_ids) != len(set(requested_food_ids)):
        raise MealLogReferenceError("duplicate_meal_log_food", "同一食物不能重复加入一餐")

    ordered_food_ids = sorted(requested_food_ids)
    if prelocked_foods is None:
        try:
            foods_by_id = lock_inventory_targets(
                db,
                family_id=family_id,
                food_ids=ordered_food_ids,
            ).foods
        except InventoryTargetNotFoundError as exc:
            raise MealLogReferenceError("meal_log_food_not_found", "食物不存在或不属于当前家庭") from exc
    else:
        foods_by_id = {
            food_id: prelocked_foods[food_id]
            for food_id in ordered_food_ids
            if food_id in prelocked_foods
        }
        if len(foods_by_id) != len(ordered_food_ids) or any(
            food.family_id != family_id for food in foods_by_id.values()
        ):
            raise MealLogReferenceError("meal_log_food_not_found", "食物不存在或不属于当前家庭")

    if not allow_archived:
        for food_id in ordered_food_ids:
            food = foods_by_id[food_id]
            if food.archived_at is not None:
                raise MealLogReferenceError(
                    "food_archived",
                    f"食物“{food.name}”已归档，请先恢复后再记录餐食",
                )

    normalized_participants = normalize_and_validate_participant_user_ids(
        db,
        family_id=family_id,
        actor_user_id=actor_user_id,
        participant_user_ids=participant_user_ids,
        preserved_participant_user_ids=preserved_participant_user_ids,
    )
    return ValidatedMealLogReferences(
        foods_by_id=foods_by_id,
        participant_user_ids=normalized_participants,
    )
