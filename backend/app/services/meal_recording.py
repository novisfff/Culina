from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.core.enums import (
    ActivityAction,
    ActivityHighlightKind,
    InventoryTargetType,
    MealLogRecordStatus,
    MealLogRecordTargetKind,
    MealType,
)
from app.core.utils import create_id
from app.models.domain import (
    Food,
    FoodPlanItem,
    InventoryItem,
    MealLog,
    MealLogRecordOperation,
    RecipeCookLog,
)
from app.repos.meal_log_record_operations import (
    MealRecordIdempotencyError,
    claim_record_operation,
)
from app.repos.media import (
    build_media_map,
    get_food_media_map,
    get_meal_log_food_media_map,
    get_media_assets_for_entities,
)
from app.schemas.meal_recording import (
    RecordMealEntryIn,
    RecordMealRequest,
    RecordMealResponse,
    RecordMealTargetExisting,
)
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
from app.services.food_plan_writes import (
    discover_meal_slot_plan_item_ids,
    mark_plan_items_cooked,
    sync_meal_log_to_food_plan,
)
from app.services.ingredient_inventory_state import PresenceStateRequiredError
from app.services.inventory_operation_locking import (
    InventoryTargetNotFoundError,
    LockedInventoryTargets,
    lock_inventory_targets,
)
from app.services.inventory_operations import apply_inventory_quantity_operations
from app.services.inventory_usage import tracks_quantity
from app.services.inventory_versions import InventoryConflictError
from app.services.meal_log_foods import create_minimal_meal_food
from app.services.meal_log_references import (
    MealLogReferenceError,
    normalize_and_validate_participant_user_ids,
)
from app.services.meal_log_versions import (
    MEAL_LOG_DATE_MISMATCH_CODE,
    MEAL_LOG_DATE_MISMATCH_MESSAGE,
    MEAL_LOG_STALE_RECOVERY_HINT,
    MEAL_LOG_TARGETS_CHANGED_CODE,
    MEAL_LOG_TARGETS_CHANGED_MESSAGE,
    MealLogConflictError,
    bump_meal_log_collection,
    discover_meal_log_entry_food_ids,
    load_meal_log_for_serialization,
    lock_meal_log_write_targets,
    require_meal_log_version,
)
from app.services.meal_log_writes import MealEntryWrite, append_meal_log_entries, create_meal_log_with_entries
from app.services.serializers import serialize_food, serialize_meal_log

MEAL_TYPE_LABELS = {
    "breakfast": "早餐",
    "lunch": "午餐",
    "dinner": "晚餐",
    "snack": "加餐/夜宵",
}

MEAL_LOG_DUPLICATE_FOOD_CODE = "duplicate_meal_log_food"
MEAL_LOG_DUPLICATE_FOOD_MESSAGE = "同一食物不能重复加入一餐"
MEAL_LOG_FOOD_NOT_FOUND_CODE = "meal_log_food_not_found"
MEAL_LOG_FOOD_NOT_FOUND_MESSAGE = "食物不存在或不属于当前家庭"


class MealRecordValidationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _as_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _decimal_string(value: Decimal | float | int | str) -> str:
    return format(Decimal(str(value)).normalize(), "f")


def _normalize_for_hash(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return _normalize_for_hash(value.model_dump(mode="python"))
    if isinstance(value, dict):
        return {str(key): _normalize_for_hash(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize_for_hash(item) for item in value]
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return _decimal_string(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return value


def _entry_payload_for_hash(entry: RecordMealEntryIn) -> dict[str, Any]:
    raw = entry.model_dump(mode="python")
    # Preserve the legacy hash layout when stock deduction is not requested so
    # in-flight non-deducting idempotency replays never falsely fail.
    if (
        not entry.deduct_food_stock
        and not entry.deduct_linked_ingredient
        and entry.deduct_quantity is None
        and entry.deduct_unit is None
    ):
        for key in (
            "deduct_food_stock",
            "deduct_quantity",
            "deduct_unit",
            "deduct_linked_ingredient",
        ):
            raw.pop(key, None)
    return raw


def canonical_record_request_hash(request: RecordMealRequest) -> str:
    """SHA-256 of normalized business payload excluding client_request_id."""
    payload: dict[str, Any] = {
        "date": request.date,
        "meal_type": request.meal_type,
        "target": request.target,
        "new_foods": request.new_foods,
        "entries": [_entry_payload_for_hash(entry) for entry in request.entries],
        "plan_item_completions": request.plan_item_completions,
        "notes": request.notes,
        "mood": request.mood,
    }
    # Preserve the legacy hash layout when participant_user_ids is omitted (None) or
    # empty ([], which also defaults to [actor_user_id]) so in-flight idempotency
    # replays never falsely fail with idempotency_key_reused.
    if request.participant_user_ids:
        payload["participant_user_ids"] = sorted(
            {str(value).strip() for value in request.participant_user_ids if str(value).strip()}
        )
    if request.sync_to_plan:
        payload["sync_to_plan"] = True
    normalized = _normalize_for_hash(payload)
    canonical = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _compute_can_revert(operation: MealLogRecordOperation, *, now: datetime) -> bool:
    if operation.status != MealLogRecordStatus.APPLIED:
        return False
    return _as_aware(now) <= _as_aware(operation.revertible_until)


def _build_operation_out(operation: MealLogRecordOperation, *, now: datetime) -> dict[str, Any]:
    return {
        "id": operation.id,
        "status": operation.status.value if hasattr(operation.status, "value") else operation.status,
        "revertible_until": _as_aware(operation.revertible_until),
        "can_revert": _compute_can_revert(operation, now=now),
        "created_entry_ids": [
            str(item) for item in (operation.created_entry_ids_json or []) if str(item).strip()
        ],
        "inventory_operation_id": operation.inventory_operation_id,
    }


def _response_from_saved(
    operation: MealLogRecordOperation,
    *,
    now: datetime,
    outcome: str = "replayed",
) -> RecordMealResponse:
    saved = dict(operation.result_json or {})
    saved["outcome"] = outcome
    saved["operation"] = _build_operation_out(operation, now=now)
    return RecordMealResponse.model_validate(saved)


def replay_record_operation(
    operation: MealLogRecordOperation,
    *,
    now: datetime,
) -> RecordMealResponse:
    if operation.status == MealLogRecordStatus.REVERTED:
        raise MealRecordIdempotencyError(
            "record_operation_reverted",
            "该快速记录已被撤销，请重新发起记录",
        )
    return _response_from_saved(operation, now=now, outcome="replayed")


def _meal_type_label(meal_type: MealType | str) -> str:
    value = meal_type.value if hasattr(meal_type, "value") else str(meal_type)
    return MEAL_TYPE_LABELS.get(value, value)


def _serialize_created_foods(db: Session, *, family_id: str, foods: list[Any]) -> list[dict[str, Any]]:
    if not foods:
        return []
    from app.services.food_inventory import load_food_stock_summaries

    media_map = get_food_media_map(
        db,
        family_id=family_id,
        food_ids=[food.id for food in foods],
        foods=foods,
    )
    stock_summaries = load_food_stock_summaries(db, family_id=family_id, foods=foods)
    return [
        serialize_food(food, media_map, stock_summary=stock_summaries.get(food.id))
        for food in foods
    ]


def _serialize_meal_log_payload(db: Session, *, family_id: str, meal_log_id: str) -> dict[str, Any]:
    # Expire any identity-mapped MealLog so selectinload re-reads food_entries after append.
    cached = db.get(MealLog, meal_log_id)
    if cached is not None:
        db.expire(cached)
    meal_log = load_meal_log_for_serialization(db, family_id=family_id, meal_log_id=meal_log_id)
    if meal_log is None:
        raise MealLogConflictError(
            "meal_log_not_found",
            "餐食记录不存在或已被删除",
            recovery_hint="refresh_and_review",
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


def _request_existing_food_ids(request: RecordMealRequest) -> list[str]:
    return sorted({entry.food_id for entry in request.entries if entry.food_id is not None})


def _create_inline_foods(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    request: RecordMealRequest,
) -> tuple[dict[str, str], list[Any]]:
    client_to_food_id: dict[str, str] = {}
    created_foods: list[Any] = []
    for item in request.new_foods:
        food = create_minimal_meal_food(
            db,
            family_id=family_id,
            user_id=actor_user_id,
            name=item.name,
            food_type=item.type,
        )
        client_to_food_id[item.client_food_id] = food.id
        created_foods.append(food)
    return client_to_food_id, created_foods


def _resolve_entry_writes(
    request: RecordMealRequest,
    *,
    client_to_food_id: dict[str, str],
) -> list[MealEntryWrite]:
    writes: list[MealEntryWrite] = []
    final_food_ids: list[str] = []
    for entry in request.entries:
        if entry.food_id is not None:
            food_id = entry.food_id
        else:
            assert entry.client_food_id is not None
            food_id = client_to_food_id[entry.client_food_id]
        final_food_ids.append(food_id)
        writes.append(
            MealEntryWrite(
                food_id=food_id,
                servings=Decimal(str(entry.servings)),
                note=entry.note,
                rating=entry.rating,
            )
        )
    if len(final_food_ids) != len(set(final_food_ids)):
        raise MealRecordValidationError(
            MEAL_LOG_DUPLICATE_FOOD_CODE,
            MEAL_LOG_DUPLICATE_FOOD_MESSAGE,
        )
    return writes


def _validate_existing_target(
    meal_log: MealLog,
    *,
    request: RecordMealRequest,
    expected_row_version: int,
) -> None:
    require_meal_log_version(meal_log, expected_row_version)
    if meal_log.date != request.date or meal_log.meal_type != request.meal_type:
        raise MealLogConflictError(
            MEAL_LOG_DATE_MISMATCH_CODE,
            MEAL_LOG_DATE_MISMATCH_MESSAGE,
            recovery_hint="refresh_and_review",
        )


def _complete_requested_plan_items(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    request: RecordMealRequest,
    meal_log: MealLog,
    included_food_ids: set[str],
    locked_foods: dict[str, Food],
    now: datetime,
    prelocked_plan_items: dict[str, FoodPlanItem] | None = None,
) -> list[str]:
    if not request.plan_item_completions:
        return []

    refs_by_id = {
        item.food_plan_item_id: item
        for item in request.plan_item_completions
    }
    ordered_ids = sorted(refs_by_id)
    if prelocked_plan_items is not None:
        items_by_id = {
            item_id: prelocked_plan_items[item_id]
            for item_id in ordered_ids
            if item_id in prelocked_plan_items
        }
    else:
        plan_items = list(
            db.scalars(
                select(FoodPlanItem)
                .with_hint(FoodPlanItem, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    FoodPlanItem.family_id == family_id,
                    FoodPlanItem.id.in_(ordered_ids),
                )
                .order_by(FoodPlanItem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        items_by_id = {item.id: item for item in plan_items}
    if set(items_by_id) != set(ordered_ids):
        raise FoodPlanConflict("food_plan_item_not_found", "餐食计划不存在或已被删除")

    validated_plan_items: list[FoodPlanItem] = []
    for item_id in ordered_ids:
        plan_item = items_by_id[item_id]
        if plan_item.food_id in locked_foods:
            set_committed_value(plan_item, "food", locked_foods[plan_item.food_id])
        reference = refs_by_id[item_id]
        require_expected_food_plan_item_version(
            plan_item,
            reference.expected_food_plan_item_row_version,
        )
        if plan_item.status not in {"planned", "cooked"} or plan_item.meal_log_id:
            raise FoodPlanConflict(
                "food_plan_item_already_completed"
                if plan_item.meal_log_id
                else "food_plan_item_not_planned",
                "该菜单项已经记录完成"
                if plan_item.meal_log_id
                else "该菜单项当前不可完成",
                meal_log_id=plan_item.meal_log_id,
            )
        if plan_item.plan_date != request.date or plan_item.meal_type != request.meal_type:
            raise FoodPlanConflict("food_plan_slot_mismatch", "菜单计划日期或餐次已变化，请刷新后重试")
        if plan_item.food_id not in included_food_ids:
            raise FoodPlanConflict("food_plan_food_not_selected", "计划食物不在本次餐食中，请重新确认")
        validated_plan_items.append(plan_item)

    return mark_plan_items_cooked(
        db,
        family_id=family_id,
        user_id=actor_user_id,
        plan_items=validated_plan_items,
        meal_log_id=meal_log.id,
        completed_at=now,
        log_plan_activity=True,
        activity_summary="完成菜单计划",
        highlight_summary=None,
    )


def _discover_linked_ingredient_ids(
    db: Session,
    *,
    family_id: str,
    food_ids: list[str],
) -> list[str]:
    if not food_ids:
        return []
    rows = db.scalars(
        select(Food.linked_ingredient_id).where(
            Food.family_id == family_id,
            Food.id.in_(sorted(set(food_ids))),
            Food.linked_ingredient_id.is_not(None),
        )
    )
    return sorted({str(value) for value in rows if value})


def _prepare_meal_deduction_operations(
    *,
    entries: list[RecordMealEntryIn],
    locked_targets: LockedInventoryTargets,
    family_today: date,
    meal_log_id: str,
) -> list[dict[str, Any]]:
    deduction_ops: list[dict[str, Any]] = []
    for entry in entries:
        if not entry.deduct_food_stock and not entry.deduct_linked_ingredient:
            continue
        assert entry.food_id is not None
        food = locked_targets.foods[entry.food_id]
        qty = Decimal(str(entry.deduct_quantity if entry.deduct_quantity is not None else entry.servings))
        if entry.deduct_food_stock:
            if not is_food_stock_managed(food):
                raise MealRecordValidationError(
                    "food_stock_not_managed",
                    f"{food.name} 不是成品、速食或包装食品，不能随记餐扣减成品库存",
                )
            unit = entry.deduct_unit or food_canonical_unit(food) or "份"
            deduction_ops.append(
                {
                    "operation_type": "consume",
                    "target_type": "food",
                    "food_id": food.id,
                    "quantity": qty,
                    "unit": unit,
                    "today": family_today,
                    "note": f"餐食记录 {meal_log_id}",
                    "enforce_one_decimal": False,
                }
            )
        if entry.deduct_linked_ingredient:
            linked_id = food.linked_ingredient_id
            if not linked_id:
                raise MealRecordValidationError(
                    "food_linked_ingredient_missing",
                    f"{food.name} 未关联食材，无法同步扣减关联食材库存",
                )
            linked_ingredient = locked_targets.ingredients.get(linked_id)
            if linked_ingredient is None:
                raise InventoryConflictError(
                    "关联食材已变化，请刷新后重试",
                    code="inventory_targets_changed",
                )
            if not tracks_quantity(linked_ingredient):
                raise PresenceStateRequiredError()
            ing_unit = entry.deduct_unit or linked_ingredient.default_unit
            deduction_ops.append(
                {
                    "operation_type": "consume",
                    "target_type": "ingredient",
                    "ingredient_id": linked_ingredient.id,
                    "quantity": qty,
                    "unit": ing_unit,
                    "today": family_today,
                }
            )
    return deduction_ops


def record_meal(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    request: RecordMealRequest,
    now: datetime,
    revertible_until: datetime | None = None,
    emit_highlight: bool = True,
) -> RecordMealResponse:
    """Claim-first atomic meal recording. Never commits; route owns commit once."""
    request_hash = canonical_record_request_hash(request)
    allocated_meal_log_id = (
        request.target.meal_log_id
        if isinstance(request.target, RecordMealTargetExisting)
        else create_id("meal")
    )
    target_kind = (
        MealLogRecordTargetKind.EXISTING
        if isinstance(request.target, RecordMealTargetExisting)
        else MealLogRecordTargetKind.NEW
    )

    operation, created = claim_record_operation(
        db,
        family_id=family_id,
        actor_user_id=actor_user_id,
        client_request_id=request.client_request_id,
        request_hash=request_hash,
        target_kind=target_kind,
        meal_log_id=allocated_meal_log_id,
        now=now,
        revertible_until=revertible_until,
    )
    if not created:
        return replay_record_operation(operation, now=now)

    existing_food_ids = _request_existing_food_ids(request)
    deduct_food_ids = sorted(
        {
            entry.food_id
            for entry in request.entries
            if entry.food_id is not None and entry.deduct_food_stock
        }
    )
    deduct_linked_food_ids = sorted(
        {
            entry.food_id
            for entry in request.entries
            if entry.food_id is not None and entry.deduct_linked_ingredient
        }
    )
    has_stock_deduction = bool(deduct_food_ids or deduct_linked_food_ids)
    family_today = today_for_family(family_id)

    try:
        locked_inventory_targets: LockedInventoryTargets | None = None
        locked_foods: dict[str, Food] = {}

        if has_stock_deduction:
            discovered_ingredient_ids = _discover_linked_ingredient_ids(
                db,
                family_id=family_id,
                food_ids=deduct_linked_food_ids,
            )
            discovered_meal_food_ids = (
                list(
                    discover_meal_log_entry_food_ids(
                        db,
                        family_id=family_id,
                        meal_log_id=request.target.meal_log_id,
                    )
                )
                if isinstance(request.target, RecordMealTargetExisting)
                else []
            )
            all_food_ids = sorted({*existing_food_ids, *discovered_meal_food_ids})
            try:
                locked_inventory_targets = lock_inventory_targets(
                    db,
                    family_id=family_id,
                    ingredient_ids=discovered_ingredient_ids,
                    food_ids=all_food_ids,
                )
            except InventoryTargetNotFoundError as exc:
                present_food_ids = (
                    set(
                        db.scalars(
                            select(Food.id).where(
                                Food.family_id == family_id,
                                Food.id.in_(all_food_ids),
                            )
                        )
                    )
                    if all_food_ids
                    else set()
                )
                missing_request_foods = set(existing_food_ids) - present_food_ids
                missing_discovered_foods = set(discovered_meal_food_ids) - present_food_ids
                if missing_request_foods and not missing_discovered_foods:
                    raise MealRecordValidationError(
                        MEAL_LOG_FOOD_NOT_FOUND_CODE,
                        MEAL_LOG_FOOD_NOT_FOUND_MESSAGE,
                    ) from exc
                if missing_discovered_foods:
                    raise MealLogConflictError(
                        MEAL_LOG_TARGETS_CHANGED_CODE,
                        MEAL_LOG_TARGETS_CHANGED_MESSAGE,
                        recovery_hint=MEAL_LOG_STALE_RECOVERY_HINT,
                    ) from exc
                raise InventoryConflictError(
                    "关联食材已变化，请刷新后重试",
                    code="inventory_targets_changed",
                ) from exc

            locked_foods = dict(locked_inventory_targets.foods)
            # Validate post-lock invariants and pre-lock all candidate InventoryItem
            # rows strictly BEFORE locking MealLog / FoodPlanItem (global lock order).
            deduction_ops = _prepare_meal_deduction_operations(
                entries=request.entries,
                locked_targets=locked_inventory_targets,
                family_today=family_today,
                meal_log_id=operation.meal_log_id,
            )
            if discovered_ingredient_ids:
                for batch in db.scalars(
                    select(InventoryItem)
                    .where(
                        InventoryItem.family_id == family_id,
                        InventoryItem.target_type == InventoryTargetType.INGREDIENT.value,
                        InventoryItem.ingredient_id.in_(discovered_ingredient_ids),
                    )
                    .order_by(InventoryItem.id.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                ):
                    locked_inventory_targets.inventory_items[batch.id] = batch
            if deduct_food_ids:
                for batch in lock_food_inventory_batches(
                    db,
                    family_id=family_id,
                    food_ids=deduct_food_ids,
                ):
                    locked_inventory_targets.inventory_items[batch.id] = batch
        else:
            deduction_ops = []

        if isinstance(request.target, RecordMealTargetExisting):
            if request.participant_user_ids is not None:
                raise MealRecordValidationError(
                    "meal_log_participant_not_allowed",
                    "追加到已有餐食时不能通过此接口修改参与人，请留空并单独更新餐食详情",
                )
            try:
                locked = lock_meal_log_write_targets(
                    db,
                    family_id=family_id,
                    meal_log_id=request.target.meal_log_id,
                    additional_food_ids=existing_food_ids,
                    prelocked_foods=locked_foods if has_stock_deduction else None,
                )
            except InventoryTargetNotFoundError as exc:
                # Request-only missing/cross-family Food (not entry-set race).
                raise MealRecordValidationError(
                    MEAL_LOG_FOOD_NOT_FOUND_CODE,
                    MEAL_LOG_FOOD_NOT_FOUND_MESSAGE,
                ) from exc
            meal_log = locked.meal_log
            locked_foods.update(locked.foods_by_id)
            _validate_existing_target(
                meal_log,
                request=request,
                expected_row_version=request.target.expected_row_version,
            )
            # Existing foods from request must already be in the locked set.
            missing = [food_id for food_id in existing_food_ids if food_id not in locked.foods_by_id]
            if missing:
                raise MealRecordValidationError(
                    MEAL_LOG_FOOD_NOT_FOUND_CODE,
                    MEAL_LOG_FOOD_NOT_FOUND_MESSAGE,
                )
            for food_id in existing_food_ids:
                if locked.foods_by_id[food_id].archived_at is not None:
                    raise MealRecordValidationError(
                        "food_archived",
                        f"食物“{locked.foods_by_id[food_id].name}”已归档，请先恢复后再记录用餐",
                    )

            client_to_food_id, created_foods = _create_inline_foods(
                db,
                family_id=family_id,
                actor_user_id=actor_user_id,
                request=request,
            )
            for food in created_foods:
                locked_foods[food.id] = food
            entry_writes = _resolve_entry_writes(request, client_to_food_id=client_to_food_id)
            created_entries = append_meal_log_entries(db, meal_log=meal_log, entries=entry_writes)
            bump_meal_log_collection(meal_log, user_id=actor_user_id)
            outcome = "appended"
            action = ActivityAction.UPDATE
            summary = f"追加了{_meal_type_label(request.meal_type)}"
        else:
            if request.participant_user_ids is not None:
                resolved_participants = list(
                    normalize_and_validate_participant_user_ids(
                        db,
                        family_id=family_id,
                        actor_user_id=actor_user_id,
                        participant_user_ids=request.participant_user_ids,
                    )
                )
            else:
                resolved_participants = [actor_user_id]

            if existing_food_ids and not has_stock_deduction:
                try:
                    locked_foods = lock_inventory_targets(
                        db,
                        family_id=family_id,
                        food_ids=existing_food_ids,
                    ).foods
                except InventoryTargetNotFoundError as exc:
                    raise MealRecordValidationError(
                        MEAL_LOG_FOOD_NOT_FOUND_CODE,
                        MEAL_LOG_FOOD_NOT_FOUND_MESSAGE,
                    ) from exc
                if len(locked_foods) != len(existing_food_ids):
                    raise MealRecordValidationError(
                        MEAL_LOG_FOOD_NOT_FOUND_CODE,
                        MEAL_LOG_FOOD_NOT_FOUND_MESSAGE,
                    )
            for food_id in existing_food_ids:
                if food_id in locked_foods and locked_foods[food_id].archived_at is not None:
                    raise MealRecordValidationError(
                        "food_archived",
                        f"食物“{locked_foods[food_id].name}”已归档，请先恢复后再记录用餐",
                    )

            client_to_food_id, created_foods = _create_inline_foods(
                db,
                family_id=family_id,
                actor_user_id=actor_user_id,
                request=request,
            )
            for food in created_foods:
                locked_foods[food.id] = food
            entry_writes = _resolve_entry_writes(request, client_to_food_id=client_to_food_id)
            meal_log, created_entries = create_meal_log_with_entries(
                db,
                family_id=family_id,
                user_id=actor_user_id,
                date=request.date,
                meal_type=request.meal_type,
                entries=entry_writes,
                participant_user_ids=resolved_participants,
                notes=request.notes,
                mood=request.mood,
                meal_log_id=operation.meal_log_id,
            )
            outcome = "created"
            action = ActivityAction.CREATE
            day_label = "今天" if request.date == family_today else request.date.isoformat()
            summary = f"记录了{day_label}的{_meal_type_label(request.meal_type)}"

        prelocked_plan_items: dict[str, FoodPlanItem] | None = None
        if request.plan_item_completions and request.sync_to_plan:
            requested_plan_ids = {
                item.food_plan_item_id for item in request.plan_item_completions
            }
            slot_candidate_ids = discover_meal_slot_plan_item_ids(
                db,
                family_id=family_id,
                plan_date=meal_log.date,
                meal_type=meal_log.meal_type,
                food_ids=[item.food_id for item in entry_writes],
            )
            combined_plan_ids = sorted(requested_plan_ids | set(slot_candidate_ids))
            prelocked_plan_items = (
                {
                    item.id: item
                    for item in db.scalars(
                        select(FoodPlanItem)
                        .with_hint(FoodPlanItem, "FORCE INDEX (PRIMARY)", "mysql")
                        .where(
                            FoodPlanItem.family_id == family_id,
                            FoodPlanItem.id.in_(combined_plan_ids),
                        )
                        .order_by(FoodPlanItem.id.asc())
                        .with_for_update()
                        .execution_options(populate_existing=True)
                    )
                }
                if combined_plan_ids
                else {}
            )

        completed_plan_item_ids = _complete_requested_plan_items(
            db,
            family_id=family_id,
            actor_user_id=actor_user_id,
            request=request,
            meal_log=meal_log,
            included_food_ids={item.food_id for item in entry_writes},
            locked_foods=locked_foods,
            now=now,
            prelocked_plan_items=prelocked_plan_items,
        )
        created_plan_items: list[FoodPlanItem] = []
        if request.sync_to_plan:
            already_completed_food_ids: set[str] = set()
            if completed_plan_item_ids:
                if prelocked_plan_items is not None:
                    already_completed_food_ids.update(
                        str(prelocked_plan_items[pid].food_id)
                        for pid in completed_plan_item_ids
                        if pid in prelocked_plan_items and prelocked_plan_items[pid].food_id
                    )
                else:
                    already_completed_food_ids.update(
                        str(fid)
                        for fid in db.scalars(
                            select(FoodPlanItem.food_id).where(
                                FoodPlanItem.family_id == family_id,
                                FoodPlanItem.id.in_(completed_plan_item_ids),
                            )
                        )
                        if fid
                    )
            auto_completed_ids, created_plan_items = sync_meal_log_to_food_plan(
                db,
                family_id=family_id,
                user_id=actor_user_id,
                meal_log_id=meal_log.id,
                plan_date=meal_log.date,
                meal_type=meal_log.meal_type,
                food_ids=[item.food_id for item in entry_writes],
                locked_foods=locked_foods,
                already_completed_food_ids=already_completed_food_ids,
                prelocked_plan_items=prelocked_plan_items,
                completed_at=now,
            )
            if auto_completed_ids:
                completed_plan_item_ids = sorted({*completed_plan_item_ids, *auto_completed_ids})
        created_plan_item_ids = sorted(item.id for item in created_plan_items)

        if deduction_ops:
            assert locked_inventory_targets is not None
            ledger = apply_inventory_quantity_operations(
                db,
                family_id=family_id,
                actor_user_id=actor_user_id,
                operations=deduction_ops,
                client_request_id=f"meal-record:{operation.id}",
                now=now,
                revertible_until=operation.revertible_until,
                lock_and_validate=lambda: locked_inventory_targets,
            )
            operation.inventory_operation_id = ledger.id

        operation.created_entry_ids_json = [entry.id for entry in created_entries]
        operation.created_food_ids_json = [food.id for food in created_foods]
        operation.meal_log_id = meal_log.id

        # Persist mutations before reload/serialize so row_version and entries are current.
        db.flush()

        meal_log_payload = _serialize_meal_log_payload(db, family_id=family_id, meal_log_id=meal_log.id)
        created_foods_payload = _serialize_created_foods(db, family_id=family_id, foods=created_foods)
        completed_plan_set = set(completed_plan_item_ids)
        created_plan_set = set(created_plan_item_ids)
        own_plan_set = completed_plan_set | created_plan_set
        # Capture post_state_refs via FOR SHARE current reads (in ascending PK
        # order after MealLog is already locked) so MySQL REPEATABLE READ never
        # persists a pre-lock stale FoodPlanItem row_version or misses cook logs.
        linked_plans = list(
            db.scalars(
                select(FoodPlanItem)
                .where(
                    FoodPlanItem.family_id == family_id,
                    FoodPlanItem.meal_log_id == meal_log.id,
                )
                .order_by(FoodPlanItem.id.asc())
                .with_for_update(read=True)
                .execution_options(populate_existing=True)
            )
        )
        existing_other_plan_versions = {
            str(plan.id): int(plan.row_version)
            for plan in linked_plans
            if plan.id not in own_plan_set
        }
        created_plan_versions = {
            str(plan.id): int(plan.row_version)
            for plan in linked_plans
            if plan.id in created_plan_set
        }
        existing_cook_log_ids = sorted(
            str(cook_id)
            for cook_id in db.scalars(
                select(RecipeCookLog.id)
                .where(
                    RecipeCookLog.family_id == family_id,
                    RecipeCookLog.meal_log_id == meal_log.id,
                    RecipeCookLog.status != "reverted",
                )
                .order_by(RecipeCookLog.id.asc())
                .with_for_update(read=True)
                .execution_options(populate_existing=True)
            )
        )
        response_payload = {
            "meal_log": meal_log_payload,
            "created_foods": created_foods_payload,
            "outcome": outcome,
            "operation": _build_operation_out(operation, now=now),
            "completed_plan_item_ids": completed_plan_item_ids,
            "created_plan_item_ids": created_plan_item_ids,
        }
        stored_result_json = jsonable_encoder(response_payload)
        post_state_refs: dict[str, Any] = {
            "other_plan_versions": existing_other_plan_versions,
            "cook_log_ids": existing_cook_log_ids,
        }
        if created_plan_versions:
            post_state_refs["created_plan_versions"] = created_plan_versions
        stored_result_json["post_state_refs"] = post_state_refs
        operation.result_json = stored_result_json

        log_activity(
            db,
            family_id=family_id,
            actor_id=actor_user_id,
            action=action,
            entity_type="MealLog",
            entity_id=meal_log.id,
            summary=summary,
            highlight=(
                ActivityHighlight(
                    kind=ActivityHighlightKind.MEAL,
                    summary=f"记录了{_meal_type_label(meal_log.meal_type)}",
                )
                if emit_highlight
                else None
            ),
        )
        db.flush()
        return RecordMealResponse.model_validate(response_payload)
    except Exception:
        # Route always rolls back on error; re-raise domain errors as-is.
        raise
