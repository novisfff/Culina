from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.enums import ActivityAction, ActivityHighlightKind, MealType
from app.core.utils import utcnow
from app.models.domain import Food, FoodPlanItem, MealLog, MealLogFood
from app.repos.media import build_media_map, get_media_assets_for_entities
from app.services.activity import ActivityHighlight, log_activity
from app.services.food_plan_locking import (
    FoodPlanConflict,
    assert_food_plan_base_updated_at_matches,
    normalize_food_plan_datetime,
)
from app.services.food_plan_writes import mark_plan_items_cooked
from app.services.inventory_operation_locking import InventoryTargetNotFoundError, lock_inventory_targets
from app.services.meal_log_references import (
    MealLogReferenceError,
    normalize_and_validate_participant_user_ids,
)
from app.services.meal_log_versions import (
    MEAL_LOG_DATE_MISMATCH_CODE,
    MEAL_LOG_DATE_MISMATCH_MESSAGE,
    MealLogConflictError,
    bump_meal_log_collection,
    load_meal_log_for_serialization,
    lock_meal_log_write_targets,
    require_meal_log_version,
)
from app.services.meal_log_writes import MealEntryWrite, append_meal_log_entries, create_meal_log_with_entries
from app.services.serializers import serialize_meal_log

MEAL_TYPE_LABELS = {
    "breakfast": "早餐",
    "lunch": "午餐",
    "dinner": "晚餐",
    "snack": "加餐/夜宵",
}


@dataclass(frozen=True, slots=True)
class CompleteFoodPlanItemCommand:
    family_id: str
    actor_user_id: str
    item_id: str
    food_plan_item_base_updated_at: datetime
    target_meal_log_id: str | None = None
    expected_meal_log_row_version: int | None = None
    participant_user_ids: tuple[str, ...] | None = None


def _unique_sorted_ids(ids: list[str | None]) -> list[str]:
    return sorted({item_id for item_id in ids if item_id})


def _load_plan_item_unlocked(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    item_id: str,
) -> FoodPlanItem:
    item = db.scalar(
        select(FoodPlanItem)
        .where(
            FoodPlanItem.family_id == family_id,
            FoodPlanItem.id == item_id,
        )
        .options(selectinload(FoodPlanItem.food))
    )
    if item is None:
        raise FoodPlanConflict("food_plan_item_not_found", "餐食计划不存在或已被删除")
    return item


def _serialize_current_meal_log(
    db: Session,
    *,
    family_id: str,
    meal_log_id: str,
) -> dict:
    cached = db.get(MealLog, meal_log_id)
    if cached is not None:
        db.expire(cached)
    meal_log = load_meal_log_for_serialization(db, family_id=family_id, meal_log_id=meal_log_id)
    if meal_log is None:
        raise FoodPlanConflict(
            "food_plan_item_already_completed",
            "该菜单项已经记录完成",
            meal_log_id=meal_log_id,
        )
    media_map = build_media_map(
        get_media_assets_for_entities(
            db,
            family_id=family_id,
            entity_type="meal_log",
            entity_ids=[meal_log.id],
        )
    )
    return serialize_meal_log(meal_log, media_map)


def _validate_target_meal_log(
    meal_log: MealLog,
    *,
    plan_item: FoodPlanItem,
    expected_row_version: int | None,
) -> None:
    if expected_row_version is not None:
        require_meal_log_version(meal_log, expected_row_version)
    if meal_log.date != plan_item.plan_date or meal_log.meal_type != plan_item.meal_type:
        raise MealLogConflictError(
            MEAL_LOG_DATE_MISMATCH_CODE,
            MEAL_LOG_DATE_MISMATCH_MESSAGE,
            recovery_hint="refresh_and_review",
        )


def complete_food_plan_item(db: Session, command: CompleteFoodPlanItemCommand) -> dict:
    """Complete a non-Recipe plan item by creating or appending a MealLog.

    Does not create a record operation or another completion table. Route owns commit.
    Lock order: sorted Food → optional target MealLog → plan item, then revalidate.
    Completed replay is checked before base-timestamp staleness.
    """
    was_in_tx = db.in_transaction()
    discovered = _load_plan_item_unlocked(
        db,
        family_id=command.family_id,
        user_id=command.actor_user_id,
        item_id=command.item_id,
    )
    discovered_food_id = discovered.food_id
    discovered_stored_meal_log_id = discovered.meal_log_id
    requested_target_id = command.target_meal_log_id

    meal_log_ids_to_consider = _unique_sorted_ids(
        [discovered_stored_meal_log_id, requested_target_id]
    )

    # Discover entry Food IDs for any MealLog we may lock, without holding locks.
    additional_food_ids: list[str] = [discovered_food_id]
    for meal_log_id in meal_log_ids_to_consider:
        entry_food_ids = list(
            db.scalars(
                select(MealLogFood.food_id)
                .where(MealLogFood.meal_log_id == meal_log_id)
                .order_by(MealLogFood.food_id.asc())
            )
        )
        additional_food_ids.extend(entry_food_ids)

    # Reset the read-only discovery transaction before acquiring parent locks so
    # MySQL REPEATABLE READ opens a fresh Read View after Food/MealLog locks.
    if not was_in_tx and db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()

    ordered_food_ids = _unique_sorted_ids(additional_food_ids)
    try:
        foods_by_id = (
            lock_inventory_targets(
                db,
                family_id=command.family_id,
                food_ids=ordered_food_ids,
            ).foods
            if ordered_food_ids
            else {}
        )
    except InventoryTargetNotFoundError as exc:
        raise FoodPlanConflict("food_plan_targets_changed", "菜单计划目标已变化，请刷新后重试") from exc

    if discovered_food_id not in foods_by_id:
        raise FoodPlanConflict("food_plan_food_not_found", "草稿包含不属于当前家庭的食物")

    locked_target_meal_log: MealLog | None = None
    # Prefer explicit target for write path; stored id is used for completed replay.
    # Foods already locked above — MealLog-only lock via prelocked_foods (no second Food pass).
    lock_meal_log_id = requested_target_id or None
    if lock_meal_log_id is not None:
        locked = lock_meal_log_write_targets(
            db,
            family_id=command.family_id,
            meal_log_id=lock_meal_log_id,
            additional_food_ids=[discovered_food_id],
            prelocked_foods=foods_by_id,
        )
        locked_target_meal_log = locked.meal_log
        foods_by_id.update(locked.foods_by_id)

    plan_item = db.scalar(
        select(FoodPlanItem)
        .where(
            FoodPlanItem.family_id == command.family_id,
            FoodPlanItem.id == command.item_id,
        )
        .options(selectinload(FoodPlanItem.food).selectinload(Food.recipe))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if plan_item is None:
        raise FoodPlanConflict("food_plan_item_not_found", "餐食计划不存在或已被删除")
    if plan_item.food_id != discovered_food_id:
        raise FoodPlanConflict("food_plan_targets_changed", "菜单计划目标已变化，请刷新后重试")
    if plan_item.food_id not in foods_by_id:
        raise FoodPlanConflict("food_plan_food_not_found", "草稿包含不属于当前家庭的食物")

    # Completed replay BEFORE base timestamp staleness.
    if plan_item.meal_log_id:
        stored_meal_log_id = plan_item.meal_log_id
        if requested_target_id is not None and requested_target_id != stored_meal_log_id:
            raise FoodPlanConflict(
                "food_plan_item_already_completed",
                "该菜单项已经记录完成",
                meal_log_id=stored_meal_log_id,
            )
        replayed_payload = _serialize_current_meal_log(
            db,
            family_id=command.family_id,
            meal_log_id=stored_meal_log_id,
        )
        if command.participant_user_ids is not None:
            requested_participants: list[str] = []
            for raw_id in command.participant_user_ids:
                cleaned = str(raw_id or "").strip()
                if not cleaned:
                    raise MealLogReferenceError("meal_log_participant_not_found", "参与成员不存在或不属于当前家庭")
                requested_participants.append(cleaned)
            expected_participants = sorted(set(requested_participants)) if requested_participants else [command.actor_user_id]
            actual_participants = sorted(set(replayed_payload.get("participant_user_ids") or []))
            if expected_participants != actual_participants:
                # Reject cross-family/invalid participants as 404 before reporting replay conflict.
                normalize_and_validate_participant_user_ids(
                    db,
                    family_id=command.family_id,
                    actor_user_id=command.actor_user_id,
                    participant_user_ids=expected_participants,
                )
                raise FoodPlanConflict(
                    "food_plan_item_already_completed",
                    "该菜单项已经记录完成",
                    meal_log_id=stored_meal_log_id,
                )
        return replayed_payload

    # Only uncompleted items validate base timestamp / status / date / type.
    assert_food_plan_base_updated_at_matches(
        actual=plan_item.updated_at,
        expected=command.food_plan_item_base_updated_at,
        label="菜单计划",
    )
    if plan_item.status not in {"planned", "cooked"}:
        raise FoodPlanConflict(
            "food_plan_item_not_planned",
            "该菜单项当前不可完成",
        )

    food = foods_by_id[plan_item.food_id]
    if food.recipe_id is not None:
        raise FoodPlanConflict(
            "food_plan_recipe_requires_cook",
            "关联菜谱的计划请通过做菜流程完成，以正确记录做法并扣减食材库存",
        )
    entry = MealEntryWrite(food_id=food.id, servings=Decimal("1"), note="")

    if locked_target_meal_log is not None:
        if command.participant_user_ids is not None:
            raise MealLogReferenceError(
                "meal_log_participant_not_allowed",
                "加入已有餐时不能通过此接口修改参与人，请留空并单独更新餐食详情",
            )
        assert command.expected_meal_log_row_version is not None
        _validate_target_meal_log(
            locked_target_meal_log,
            plan_item=plan_item,
            expected_row_version=command.expected_meal_log_row_version,
        )
        append_meal_log_entries(db, meal_log=locked_target_meal_log, entries=[entry])
        bump_meal_log_collection(locked_target_meal_log, user_id=command.actor_user_id)
        meal_log = locked_target_meal_log
        activity_action = ActivityAction.UPDATE
        activity_summary = f"追加了{MEAL_TYPE_LABELS.get(plan_item.meal_type.value, plan_item.meal_type.value)}"
    else:
        if command.participant_user_ids is not None:
            resolved_participants = list(
                normalize_and_validate_participant_user_ids(
                    db,
                    family_id=command.family_id,
                    actor_user_id=command.actor_user_id,
                    participant_user_ids=command.participant_user_ids,
                )
            )
        else:
            resolved_participants = [command.actor_user_id]
        meal_log, _ = create_meal_log_with_entries(
            db,
            family_id=command.family_id,
            user_id=command.actor_user_id,
            date=plan_item.plan_date,
            meal_type=plan_item.meal_type if isinstance(plan_item.meal_type, MealType) else MealType(plan_item.meal_type),
            entries=[entry],
            participant_user_ids=resolved_participants,
            notes="",
            mood="",
        )
        activity_action = ActivityAction.CREATE
        activity_summary = f"记录了{MEAL_TYPE_LABELS.get(plan_item.meal_type.value, plan_item.meal_type.value)}"

    plan_item.food = food
    food_name = food.name if food is not None else "食物"
    mark_plan_items_cooked(
        db,
        family_id=command.family_id,
        user_id=command.actor_user_id,
        plan_items=[plan_item],
        meal_log_id=meal_log.id,
        completed_at=utcnow(),
        log_plan_activity=True,
        activity_summary=f"完成菜单计划 {food_name}",
        highlight_summary=f"完成 {food_name} 的菜单计划",
    )
    log_activity(
        db,
        family_id=command.family_id,
        actor_id=command.actor_user_id,
        action=activity_action,
        entity_type="MealLog",
        entity_id=meal_log.id,
        summary=activity_summary,
        highlight=ActivityHighlight(
            kind=ActivityHighlightKind.MEAL,
            summary=f"记下 {food_name}",
        ),
    )
    db.flush()

    return _serialize_current_meal_log(
        db,
        family_id=command.family_id,
        meal_log_id=meal_log.id,
    )


# Re-export for tests / callers that may need datetime normalization helpers.
normalize_plan_base_updated_at = normalize_food_plan_datetime
