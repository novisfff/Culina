from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.attributes import set_committed_value

from app.core.enums import ActivityAction, ActivityHighlightKind, InventoryTargetType, MealType
from app.core.utils import utcnow
from app.models.domain import Food, FoodPlanItem, Ingredient, InventoryItem, InventoryOperation, MealLog, MealLogFood
from app.repos.media import build_media_map, get_meal_log_food_media_map, get_media_assets_for_entities
from app.services.activity import ActivityHighlight, log_activity
from app.services.clock import today_for_family
from app.services.food_inventory import (
    food_canonical_unit,
    is_food_stock_managed,
    lock_food_inventory_batches,
)
from app.services.food_plan_locking import (
    FoodPlanConflict,
    require_expected_food_plan_item_version,
)
from app.services.food_plan_writes import mark_plan_items_cooked
from app.services.ingredient_inventory_state import PresenceStateRequiredError
from app.services.ingredient_units import normalize_unit_label, quantize_quantity
from app.services.inventory_operation_locking import (
    InventoryTargetNotFoundError,
    LockedInventoryTargets,
    lock_inventory_targets,
)
from app.services.inventory_operations import (
    apply_inventory_quantity_operations,
    compute_quantity_operations_request_hash,
)
from app.services.inventory_usage import tracks_quantity
from app.services.inventory_versions import InventoryConflictError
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
    expected_food_plan_item_row_version: int
    target_meal_log_id: str | None = None
    expected_meal_log_row_version: int | None = None
    participant_user_ids: tuple[str, ...] | None = None
    deduct_food_stock: bool = False
    deduct_quantity: Decimal | None = None
    deduct_unit: str | None = None
    deduct_linked_ingredient: bool = False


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
    food_media_map = get_meal_log_food_media_map(db, family_id=family_id, meal_logs=[meal_log])
    return serialize_meal_log(meal_log, media_map, food_media_map=food_media_map)


def _canonical_plan_completion_deduction_intent(command: CompleteFoodPlanItemCommand) -> dict:
    qty = (
        quantize_quantity(Decimal(str(command.deduct_quantity)))
        if command.deduct_quantity is not None
        else quantize_quantity(Decimal("1"))
    )
    unit = normalize_unit_label(command.deduct_unit or "") or None
    return {
        "deduct_food_stock": bool(command.deduct_food_stock),
        "deduct_linked_ingredient": bool(command.deduct_linked_ingredient),
        "deduct_quantity": format(qty, "f"),
        "deduct_unit": unit,
    }


def _build_plan_completion_deduction_ops(
    *,
    command: CompleteFoodPlanItemCommand,
    plan_item_id: str,
    food: Food,
    linked_ingredient: Ingredient | None,
    family_today: date,
) -> list[dict]:
    deduction_ops: list[dict] = []
    qty = Decimal(str(command.deduct_quantity if command.deduct_quantity is not None else Decimal("1")))
    if command.deduct_food_stock:
        if not is_food_stock_managed(food):
            raise ValueError(f"{food.name} 不是成品、速食或包装食品，不能随完成计划扣减成品库存")
        deduction_ops.append(
            {
                "operation_type": "consume",
                "target_type": "food",
                "food_id": food.id,
                "quantity": qty,
                "unit": command.deduct_unit or food_canonical_unit(food) or "份",
                "today": family_today,
                "note": f"完成菜单计划 {plan_item_id}",
                "enforce_one_decimal": False,
            }
        )
    if command.deduct_linked_ingredient:
        if not food.linked_ingredient_id:
            raise ValueError(f"{food.name} 未关联食材，无法同步扣减关联食材库存")
        if linked_ingredient is None:
            raise InventoryConflictError(
                "关联食材已变化，请刷新后重试",
                code="inventory_targets_changed",
            )
        if not tracks_quantity(linked_ingredient):
            raise PresenceStateRequiredError()
        deduction_ops.append(
            {
                "operation_type": "consume",
                "target_type": "ingredient",
                "ingredient_id": linked_ingredient.id,
                "quantity": qty,
                "unit": command.deduct_unit or linked_ingredient.default_unit,
                "today": family_today,
            }
        )
    return deduction_ops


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
    Completed replay is checked before row_version staleness.
    """
    was_in_tx = db.in_transaction()
    discovered = _load_plan_item_unlocked(
        db,
        family_id=command.family_id,
        user_id=command.actor_user_id,
        item_id=command.item_id,
    )
    discovered_food_id = discovered.food_id
    discovered_linked_ingredient_id = (
        discovered.food.linked_ingredient_id
        if command.deduct_linked_ingredient and discovered.food is not None
        else None
    )
    discovered_stored_meal_log_id = discovered.meal_log_id
    requested_target_id = command.target_meal_log_id
    has_stock_deduction = bool(command.deduct_food_stock or command.deduct_linked_ingredient)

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
    # MySQL REPEATABLE READ opens a fresh Read View after Ingredient/Food/MealLog locks.
    if not was_in_tx and db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()

    ordered_food_ids = _unique_sorted_ids(additional_food_ids)
    discovered_ingredient_ids = (
        [discovered_linked_ingredient_id] if discovered_linked_ingredient_id else []
    )
    locked_inventory_targets: LockedInventoryTargets | None = None
    try:
        if ordered_food_ids or discovered_ingredient_ids:
            locked_inventory_targets = lock_inventory_targets(
                db,
                family_id=command.family_id,
                ingredient_ids=discovered_ingredient_ids,
                food_ids=ordered_food_ids,
            )
            foods_by_id = dict(locked_inventory_targets.foods)
        else:
            foods_by_id = {}
    except InventoryTargetNotFoundError as exc:
        if discovered_ingredient_ids:
            present_food_ids = (
                set(
                    db.scalars(
                        select(Food.id).where(
                            Food.family_id == command.family_id,
                            Food.id.in_(ordered_food_ids),
                        )
                    )
                )
                if ordered_food_ids
                else set()
            )
            if len(present_food_ids) == len(ordered_food_ids):
                raise InventoryConflictError(
                    "关联食材已变化，请刷新后重试",
                    code="inventory_targets_changed",
                ) from exc
        raise FoodPlanConflict("food_plan_targets_changed", "菜单计划目标已变化，请刷新后重试") from exc

    if discovered_food_id not in foods_by_id:
        raise FoodPlanConflict("food_plan_food_not_found", "草稿包含不属于当前家庭的食物")

    # Pre-lock candidate InventoryItem rows strictly BEFORE MealLog / FoodPlanItem (global lock order).
    if has_stock_deduction and locked_inventory_targets is not None:
        if discovered_ingredient_ids:
            for batch in db.scalars(
                select(InventoryItem)
                .where(
                    InventoryItem.family_id == command.family_id,
                    InventoryItem.target_type == InventoryTargetType.INGREDIENT.value,
                    InventoryItem.ingredient_id.in_(discovered_ingredient_ids),
                )
                .order_by(InventoryItem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            ):
                locked_inventory_targets.inventory_items[batch.id] = batch
        if command.deduct_food_stock:
            for batch in lock_food_inventory_batches(
                db,
                family_id=command.family_id,
                food_ids=[discovered_food_id],
            ):
                locked_inventory_targets.inventory_items[batch.id] = batch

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
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if plan_item is None:
        raise FoodPlanConflict("food_plan_item_not_found", "餐食计划不存在或已被删除")
    if plan_item.food_id != discovered_food_id:
        raise FoodPlanConflict("food_plan_targets_changed", "菜单计划目标已变化，请刷新后重试")
    if plan_item.food_id not in foods_by_id:
        raise FoodPlanConflict("food_plan_food_not_found", "草稿包含不属于当前家庭的食物")
    set_committed_value(plan_item, "food", foods_by_id[plan_item.food_id])

    # Completed replay BEFORE row_version staleness.
    if plan_item.meal_log_id:
        stored_meal_log_id = plan_item.meal_log_id
        stored_plan_item_id = plan_item.id
        stored_food_id = plan_item.food_id
        if requested_target_id is not None and requested_target_id != stored_meal_log_id:
            raise FoodPlanConflict(
                "food_plan_item_already_completed",
                "该菜单项已经记录完成",
                meal_log_id=stored_meal_log_id,
            )
        # Release read-only transaction before reading committed MealLog / InventoryOperation
        # so MySQL REPEATABLE READ opens a fresh Read View that sees concurrent commits
        # without acquiring MealLog locks after FoodPlanItem locks.
        if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
            db.rollback()
        existing_inv_op = db.scalar(
            select(InventoryOperation)
            .where(
                InventoryOperation.family_id == command.family_id,
                InventoryOperation.client_request_id.like(
                    f"food-plan-complete:{stored_plan_item_id}:{stored_meal_log_id}:%"
                ),
            )
            .order_by(InventoryOperation.created_at.desc())
            .limit(1)
        )
        if has_stock_deduction:
            if existing_inv_op is None:
                raise FoodPlanConflict(
                    "food_plan_item_already_completed",
                    "该菜单项已经记录完成，且库存扣减参数与原记录不一致",
                    meal_log_id=stored_meal_log_id,
                )
            stored_intent = (
                existing_inv_op.summary_json.get("food_plan_completion_intent")
                if isinstance(existing_inv_op.summary_json, dict)
                else None
            )
            requested_intent = _canonical_plan_completion_deduction_intent(command)
            if isinstance(stored_intent, dict):
                if stored_intent != requested_intent:
                    raise FoodPlanConflict(
                        "food_plan_item_already_completed",
                        "该菜单项已经记录完成，且库存扣减参数与原记录不一致",
                        meal_log_id=stored_meal_log_id,
                    )
            else:
                replay_food = db.scalar(
                    select(Food).where(Food.family_id == command.family_id, Food.id == stored_food_id)
                )
                if replay_food is None:
                    raise FoodPlanConflict(
                        "food_plan_item_already_completed",
                        "该菜单项已经记录完成",
                        meal_log_id=stored_meal_log_id,
                    )
                replay_linked_ingredient: Ingredient | None = None
                if command.deduct_linked_ingredient and replay_food.linked_ingredient_id:
                    replay_linked_ingredient = db.scalar(
                        select(Ingredient).where(
                            Ingredient.family_id == command.family_id,
                            Ingredient.id == replay_food.linked_ingredient_id,
                        )
                    )
                replay_ops = _build_plan_completion_deduction_ops(
                    command=command,
                    plan_item_id=stored_plan_item_id,
                    food=replay_food,
                    linked_ingredient=replay_linked_ingredient,
                    family_today=today_for_family(command.family_id),
                )
                if existing_inv_op.request_hash != compute_quantity_operations_request_hash(replay_ops):
                    raise FoodPlanConflict(
                        "food_plan_item_already_completed",
                        "该菜单项已经记录完成，且库存扣减参数与原记录不一致",
                        meal_log_id=stored_meal_log_id,
                    )
        elif existing_inv_op is not None:
            raise FoodPlanConflict(
                "food_plan_item_already_completed",
                "该菜单项已经记录完成，且原记录包含库存扣减",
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

    # Only uncompleted items validate row_version / status / date / type.
    require_expected_food_plan_item_version(
        plan_item,
        command.expected_food_plan_item_row_version,
    )
    if plan_item.status not in {"planned", "cooked"}:
        raise FoodPlanConflict(
            "food_plan_item_not_planned",
            "该菜单项当前不可完成",
        )

    food = foods_by_id[plan_item.food_id]
    if food.archived_at is not None:
        raise FoodPlanConflict(
            "food_archived",
            f"食物“{food.name}”已归档，请先恢复后再完成菜单计划",
        )
    if food.recipe_id is not None:
        raise FoodPlanConflict(
            "food_plan_recipe_requires_cook",
            "关联菜谱的计划请通过做菜流程完成，以正确记录做法并扣减食材库存",
        )

    deduction_ops: list[dict] = []
    if has_stock_deduction:
        assert locked_inventory_targets is not None
        linked_ingredient: Ingredient | None = None
        if command.deduct_linked_ingredient:
            linked_id = food.linked_ingredient_id
            if not linked_id:
                raise ValueError(f"{food.name} 未关联食材，无法同步扣减关联食材库存")
            linked_ingredient = locked_inventory_targets.ingredients.get(linked_id)
            if linked_ingredient is None:
                raise InventoryConflictError(
                    "关联食材已变化，请刷新后重试",
                    code="inventory_targets_changed",
                )
        deduction_ops = _build_plan_completion_deduction_ops(
            command=command,
            plan_item_id=plan_item.id,
            food=food,
            linked_ingredient=linked_ingredient,
            family_today=today_for_family(command.family_id),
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

    now = utcnow()
    if deduction_ops:
        assert locked_inventory_targets is not None
        ledger = apply_inventory_quantity_operations(
            db,
            family_id=command.family_id,
            actor_user_id=command.actor_user_id,
            operations=deduction_ops,
            client_request_id=f"food-plan-complete:{plan_item.id}:{meal_log.id}:v{int(plan_item.row_version)}",
            now=now,
            lock_and_validate=lambda: locked_inventory_targets,
        )
        ledger.summary_json = {
            **(ledger.summary_json if isinstance(ledger.summary_json, dict) else {}),
            "food_plan_completion_intent": _canonical_plan_completion_deduction_intent(command),
        }
        db.flush([ledger])

    plan_item.food = food
    food_name = food.name if food is not None else "食物"
    mark_plan_items_cooked(
        db,
        family_id=command.family_id,
        user_id=command.actor_user_id,
        plan_items=[plan_item],
        meal_log_id=meal_log.id,
        completed_at=now,
        log_plan_activity=True,
        activity_summary=f"完成菜单计划 {food_name}",
        highlight_summary=None,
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
