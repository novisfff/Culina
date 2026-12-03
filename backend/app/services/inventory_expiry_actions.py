from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Literal, Sequence
from uuid import uuid4

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.orm.exc import StaleDataError

from app.core.enums import (
    ActivityAction,
    ActivityHighlightKind,
    InventoryAvailabilityLevel,
    InventoryOperationChangeType,
    InventoryOperationEntityType,
    InventoryOperationStatus,
    InventoryOperationType,
    InventoryTargetType,
)
from app.core.utils import utcnow
from app.models.domain import Food, Ingredient, IngredientInventoryState, InventoryItem
from app.repos.inventory_operations import claim_inventory_operation
from app.schemas.inventory_operations import InventoryOperationDisplaySummary
from app.services.activity import ActivityHighlight, log_activity
from app.services.clock import today_for_family
from app.services.food_inventory import (
    is_food_stock_managed,
    lock_food_inventory_batches,
)
from app.services.ingredient_inventory_state import PresenceStateRequiredError, upsert_inventory_state
from app.services.inventory_operation_history import (
    canonical_request_hash,
    record_food_collection_guard,
    record_ingredient_collection_guard,
    record_operation_line,
    snapshot_inventory_item,
)
from app.services.inventory_operation_locking import lock_inventory_targets
from app.services.inventory_operations import dispose_inventory_quantity
from app.services.inventory_usage import remaining_quantity, tracks_quantity
from app.services.inventory_versions import (
    InventoryConflictError,
    STALE_INVENTORY_DETAIL,
    bump_food_collection,
    bump_ingredient_collection,
    require_expected_version,
)
from app.services.search.jobs import enqueue_search_index_job

# Back-compat alias used by API routes and existing tests.
InventoryStaleVersionError = InventoryConflictError

MAX_SNOOZE_DAYS = 30
MAX_ACTIONABLE_DAYS = 7


def _format_month_day(value: date) -> str:
    return f"{value.month}月{value.day}日"


def _submitted_item_ids(item_refs: Sequence[object]) -> list[str]:
    item_ids: list[str] = []
    for ref in item_refs:
        inventory_item_id = getattr(ref, "inventory_item_id", None)
        if inventory_item_id is None and isinstance(ref, dict):
            inventory_item_id = ref["inventory_item_id"]
        if not inventory_item_id:
            raise ValueError("库存批次不能为空")
        item_ids.append(str(inventory_item_id))
    return item_ids


def _expected_versions(item_refs: Sequence[object]) -> dict[str, int]:
    expected: dict[str, int] = {}
    for ref in item_refs:
        inventory_item_id = getattr(ref, "inventory_item_id", None)
        expected_row_version = getattr(ref, "expected_row_version", None)
        if inventory_item_id is None and isinstance(ref, dict):
            inventory_item_id = ref["inventory_item_id"]
            expected_row_version = ref["expected_row_version"]
        expected[str(inventory_item_id)] = int(expected_row_version)
    return expected


def _flush_versioned_inventory(db: Session, objects: Sequence[object] | None = None) -> None:
    """Flush versioned inventory writes; map optimistic-lock conflicts to domain stale errors."""
    try:
        if objects is None:
            db.flush()
        else:
            db.flush(list(objects))
    except StaleDataError as exc:
        raise InventoryConflictError() from exc


def lock_and_validate_versioned_items(
    db: Session,
    *,
    family_id: str,
    ingredient_id: str,
    item_refs: Sequence[object],
) -> tuple[Ingredient, list[InventoryItem]]:
    submitted_ids = _submitted_item_ids(item_refs)
    if not submitted_ids:
        raise ValueError("库存批次不能为空")
    if len(set(submitted_ids)) != len(submitted_ids):
        raise ValueError("不能提交重复的库存批次")

    expected_versions = _expected_versions(item_refs)
    locked = lock_inventory_targets(
        db,
        family_id=family_id,
        ingredient_ids=[ingredient_id],
        inventory_item_ids=submitted_ids,
    )
    ingredient = locked.ingredients.get(ingredient_id)
    if ingredient is None:
        raise ValueError("食材不存在或不属于当前家庭")
    if ingredient.archived_at is not None:
        raise InventoryConflictError(
            f"食材“{ingredient.name}”已归档，请先恢复后再操作库存",
            code="ingredient_archived",
        )
    if not tracks_quantity(ingredient):
        raise PresenceStateRequiredError()
    items_by_id = locked.inventory_items
    if len(items_by_id) != len(set(submitted_ids)):
        raise ValueError("部分库存批次不存在或不属于当前家庭")

    ordered_items: list[InventoryItem] = []
    for item_id in submitted_ids:
        item = items_by_id[item_id]
        if item.target_type != InventoryTargetType.INGREDIENT.value or item.ingredient_id != ingredient_id:
            raise ValueError("库存批次不属于该食材")
        # Version must win over mutable business state (remaining qty / expiry).
        # Concurrent consume/dispose that exhausts a batch also bumps row_version;
        # clients must get 409 so they refresh, not a 400 that leaves a stale dialog.
        require_expected_version(
            item,
            expected_versions[item_id],
            entity_type="inventory_item",
            entity_id=item.id,
        )
        if remaining_quantity(item) <= 0:
            raise ValueError("库存批次已无剩余数量")
        if item.expiry_date is None:
            raise ValueError("库存批次缺少到期日")
        ordered_items.append(item)
    return ingredient, ordered_items


def lock_and_validate_versioned_food_items(
    db: Session,
    *,
    family_id: str,
    food_id: str,
    item_refs: Sequence[object],
) -> tuple[Food, list[InventoryItem], list[InventoryItem]]:
    submitted_ids = _submitted_item_ids(item_refs)
    if not submitted_ids:
        raise ValueError("库存批次不能为空")
    if len(set(submitted_ids)) != len(submitted_ids):
        raise ValueError("不能提交重复的库存批次")

    expected_versions = _expected_versions(item_refs)
    locked = lock_inventory_targets(
        db,
        family_id=family_id,
        food_ids=[food_id],
    )
    food = locked.foods.get(food_id)
    if food is None:
        raise ValueError("食物不存在或不属于当前家庭")
    if food.archived_at is not None:
        raise InventoryConflictError(
            f"食物“{food.name}”已归档，请先恢复后再操作库存",
            code="food_archived",
        )

    # Lock all batches of this food in ascending PK order after locking parent Food
    # to guarantee zero lock-order inversion with reconciliation/intake/meal writes.
    all_food_batches = lock_food_inventory_batches(
        db,
        family_id=family_id,
        food_ids=[food_id],
    )
    items_by_id = {item.id: item for item in all_food_batches}

    ordered_items: list[InventoryItem] = []
    for item_id in submitted_ids:
        item = items_by_id.get(item_id)
        if item is None:
            exists_in_family = db.scalar(
                select(InventoryItem.id).where(
                    InventoryItem.family_id == family_id,
                    InventoryItem.id == item_id,
                )
            )
            if exists_in_family is not None:
                raise ValueError("库存批次不属于该食物")
            raise ValueError("部分库存批次不存在或不属于当前家庭")
        if item.target_type != InventoryTargetType.FOOD.value or item.food_id != food_id:
            raise ValueError("库存批次不属于该食物")
        # Version must win over mutable business state (food type / remaining qty / expiry).
        require_expected_version(
            item,
            expected_versions[item_id],
            entity_type="inventory_item",
            entity_id=item.id,
        )
        ordered_items.append(item)

    if not is_food_stock_managed(food):
        raise ValueError("当前食物类型不支持按库存批次管理")

    for item in ordered_items:
        if remaining_quantity(item) <= 0:
            raise ValueError("库存批次已无剩余数量")
        if item.expiry_date is None:
            raise ValueError("库存批次缺少到期日")
    return food, ordered_items, all_food_batches


def validate_snooze_window(*, today: date, snoozed_until: date) -> None:
    """Target-independent snooze date window: tomorrow..today+30 inclusive."""
    if not (today < snoozed_until <= today + timedelta(days=MAX_SNOOZE_DAYS)):
        raise ValueError("提醒日期必须晚于今天且不超过 30 天")


# Keep private alias used by older call sites / tests that import the private name.
_validate_snooze_window = validate_snooze_window


def validate_expiry_action_eligibility(
    *,
    expiry_date: date | None,
    expiry_alert_snoozed_until: date | None,
    action: Literal["retain_expired", "snooze_upcoming"],
    today: date,
) -> None:
    """Target-independent expiry/snooze eligibility for one dated inventory target."""
    if expiry_date is None:
        raise ValueError("缺少到期日")
    actionable_cutoff = today + timedelta(days=MAX_ACTIONABLE_DAYS)
    if expiry_date > actionable_cutoff:
        raise ValueError("只能处理 7 天内到期的库存批次")
    if expiry_alert_snoozed_until is not None and expiry_alert_snoozed_until > today:
        raise ValueError("该库存批次提醒尚未到期，暂时不能再次延后")
    is_expired = expiry_date < today
    if action == "retain_expired" and not is_expired:
        raise ValueError("暂时保留仅适用于已过期批次")
    if action == "snooze_upcoming" and is_expired:
        raise ValueError("稍后提醒仅适用于未过期批次")


def _assert_snooze_eligibility(
    items: list[InventoryItem],
    *,
    action: Literal["retain_expired", "snooze_upcoming"],
    today: date,
) -> None:
    for item in items:
        validate_expiry_action_eligibility(
            expiry_date=item.expiry_date,
            expiry_alert_snoozed_until=item.expiry_alert_snoozed_until,
            action=action,
            today=today,
        )


def _lock_versioned_state(
    db: Session,
    *,
    family_id: str,
    ingredient_id: str,
    state_id: str,
    expected_row_version: int,
) -> tuple[Ingredient, IngredientInventoryState]:
    locked = lock_inventory_targets(
        db,
        family_id=family_id,
        ingredient_ids=[ingredient_id],
        state_ingredient_ids=[ingredient_id],
    )
    ingredient = locked.ingredients.get(ingredient_id)
    state = locked.states_by_ingredient_id.get(ingredient_id)
    if ingredient is None:
        raise ValueError("食材不存在或不属于当前家庭")
    if ingredient.archived_at is not None:
        raise InventoryConflictError(
            f"食材“{ingredient.name}”已归档，请先恢复后再操作库存",
            code="ingredient_archived",
        )
    if state is None or state.id != state_id:
        raise ValueError("库存状态不存在或不属于当前食材")
    if tracks_quantity(ingredient):
        raise ValueError("精确计量食材请使用库存批次接口")
    require_expected_version(
        state,
        expected_row_version,
        entity_type="ingredient_inventory_state",
        entity_id=state.id,
    )
    return ingredient, state


def snooze_expiry_alerts(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    actor_display_name: str,
    ingredient_id: str | None = None,
    food_id: str | None = None,
    action: Literal["retain_expired", "snooze_upcoming"],
    item_refs: Sequence[object],
    snoozed_until: date,
    today: date,
    reviewed_at: datetime | None = None,
) -> dict:
    if bool(ingredient_id) == bool(food_id):
        raise ValueError("ingredient_id 和 food_id 必须且只能提供一个")
    validate_snooze_window(today=today, snoozed_until=snoozed_until)

    review_timestamp = reviewed_at or utcnow()
    if food_id is not None:
        food, items, _ = lock_and_validate_versioned_food_items(
            db,
            family_id=family_id,
            food_id=food_id,
            item_refs=item_refs,
        )
        _assert_snooze_eligibility(items, action=action, today=today)
        reviewed_expired_count = 0
        for item in items:
            item.expiry_alert_snoozed_until = snoozed_until
            item.updated_by = user_id
            if action == "retain_expired":
                item.expiry_reviewed_at = review_timestamp
                item.expiry_reviewed_by = user_id
                reviewed_expired_count += 1

        bump_food_collection(food, user_id=user_id)
        if action == "retain_expired":
            summary = (
                f"{actor_display_name}确认{food.name} {len(items)} 个过期批次暂时保留，"
                f"{_format_month_day(snoozed_until)}再次提醒"
            )
        else:
            summary = (
                f"{actor_display_name}将{food.name} {len(items)} 个临期批次提醒延后至"
                f"{_format_month_day(snoozed_until)}"
            )
        log_activity(
            db,
            family_id=family_id,
            actor_id=user_id,
            action=ActivityAction.UPDATE,
            entity_type="Food",
            entity_id=food.id,
            summary=summary,
        )
        _flush_versioned_inventory(db)
        return {
            "target_type": "food",
            "ingredient_id": None,
            "food_id": food.id,
            "snoozed_item_ids": [item.id for item in items],
            "snoozed_count": len(items),
            "reviewed_expired_count": reviewed_expired_count,
            "snoozed_until": snoozed_until,
        }

    assert ingredient_id is not None
    ingredient, items = lock_and_validate_versioned_items(
        db,
        family_id=family_id,
        ingredient_id=ingredient_id,
        item_refs=item_refs,
    )
    _assert_snooze_eligibility(items, action=action, today=today)

    reviewed_expired_count = 0
    for item in items:
        item.expiry_alert_snoozed_until = snoozed_until
        item.updated_by = user_id
        if action == "retain_expired":
            item.expiry_reviewed_at = review_timestamp
            item.expiry_reviewed_by = user_id
            reviewed_expired_count += 1

    bump_ingredient_collection(ingredient, user_id=user_id)

    if action == "retain_expired":
        summary = (
            f"{actor_display_name}确认{ingredient.name} {len(items)} 个过期批次暂时保留，"
            f"{_format_month_day(snoozed_until)}再次提醒"
        )
    else:
        summary = (
            f"{actor_display_name}将{ingredient.name} {len(items)} 个临期批次提醒延后至"
            f"{_format_month_day(snoozed_until)}"
        )
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.UPDATE,
        entity_type="Ingredient",
        entity_id=ingredient.id,
        summary=summary,
    )
    _flush_versioned_inventory(db)

    return {
        "target_type": "ingredient",
        "ingredient_id": ingredient.id,
        "food_id": None,
        "snoozed_item_ids": [item.id for item in items],
        "snoozed_count": len(items),
        "reviewed_expired_count": reviewed_expired_count,
        "snoozed_until": snoozed_until,
    }


def _effective_expiry_client_request_id(prefix: str, client_request_id: str | None) -> str:
    if client_request_id is not None and client_request_id.strip():
        return client_request_id.strip()
    return f"rest-{prefix}-{uuid4().hex}"


def _correct_inventory_expiry_date_impl(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    actor_display_name: str,
    inventory_item_id: str,
    expiry_date: date,
    expected_row_version: int,
    client_request_id: str | None = None,
    now: datetime | None = None,
    need_item: bool = True,
) -> tuple[InventoryItem | None, dict[str, Any]]:
    from app.services.serializers import serialize_inventory_item

    effective_now = now or utcnow()
    effective_request_id = _effective_expiry_client_request_id("expiry-adjust", client_request_id)
    request_hash = canonical_request_hash(
        {
            "operation_type": InventoryOperationType.EXPIRY_ADJUST.value,
            "inventory_item_id": inventory_item_id,
            "expiry_date": expiry_date,
            "expected_row_version": int(expected_row_version),
        }
    )
    provisional_summary = InventoryOperationDisplaySummary(
        title="更正到期日",
        description=f"到期日更正为 {expiry_date.isoformat()}",
        adjusted_count=1,
    )
    ledger, created = claim_inventory_operation(
        db,
        family_id=family_id,
        actor_id=user_id,
        operation_type=InventoryOperationType.EXPIRY_ADJUST,
        client_request_id=effective_request_id,
        request_hash=request_hash,
        summary=provisional_summary,
        applied_at=effective_now,
    )
    if not created:
        if ledger.status == InventoryOperationStatus.REVERTED:
            raise InventoryConflictError(
                "该请求对应的库存变更已被撤销，请使用新的请求标识",
                code="operation_reverted",
            )
        saved_response = ((ledger.summary_json or {}).get("result_payload") or {}).get("response")
        if isinstance(saved_response, dict) and not need_item:
            return None, dict(saved_response)
        replayed_item = db.scalar(
            select(InventoryItem)
            .where(
                InventoryItem.family_id == family_id,
                InventoryItem.id == inventory_item_id,
            )
            .options(selectinload(InventoryItem.ingredient), selectinload(InventoryItem.food))
        )
        if isinstance(saved_response, dict):
            return replayed_item, dict(saved_response)
        if replayed_item is None:
            raise InventoryConflictError(
                "该请求对应的库存批次已不存在，请使用新的请求标识",
                code="operation_target_missing",
            )
        return replayed_item, jsonable_encoder(serialize_inventory_item(replayed_item))

    # Discover target_type and parent id first without taking locks out of order.
    provisional = db.scalar(
        select(InventoryItem)
        .where(
            InventoryItem.family_id == family_id,
            InventoryItem.id == inventory_item_id,
        )
        .options(selectinload(InventoryItem.ingredient), selectinload(InventoryItem.food))
    )
    if provisional is None or provisional.id != inventory_item_id:
        raise ValueError("库存批次不存在或不属于当前家庭")

    if provisional.target_type == InventoryTargetType.FOOD.value and provisional.food_id is not None:
        locked = lock_inventory_targets(
            db,
            family_id=family_id,
            food_ids=[provisional.food_id],
        )
        food = locked.foods.get(provisional.food_id)
        if food is None:
            raise ValueError("库存批次不存在或不属于当前家庭")
        if food.archived_at is not None:
            raise InventoryConflictError(
                f"食物“{food.name}”已归档，请先恢复后再更正到期日",
                code="food_archived",
            )
        all_food_batches = lock_food_inventory_batches(
            db,
            family_id=family_id,
            food_ids=[food.id],
        )
        item = next((entry for entry in all_food_batches if entry.id == inventory_item_id), None)
        if item is None or item.target_type != InventoryTargetType.FOOD.value or item.food_id != food.id:
            raise ValueError("库存批次不存在或不属于当前家庭")
        require_expected_version(
            item,
            expected_row_version,
            entity_type="inventory_item",
            entity_id=item.id,
        )
        if not is_food_stock_managed(food):
            raise ValueError("当前食物类型不支持按库存批次管理")

        if (
            item.expiry_date == expiry_date
            and item.expiry_alert_snoozed_until is None
            and item.expiry_reviewed_at is None
            and item.expiry_reviewed_by is None
        ):
            set_committed_value(item, "food", food)
            response_snapshot = jsonable_encoder(serialize_inventory_item(item))
            noop_summary = InventoryOperationDisplaySummary(
                title="更正到期日",
                description=f"{food.name} 到期日无变化",
                adjusted_count=0,
            )
            ledger.status = InventoryOperationStatus.APPLIED
            ledger.revertible_until = effective_now
            ledger.summary_json = {
                **noop_summary.model_dump(mode="json"),
                "result_payload": {
                    "inventory_item_id": item.id,
                    "response": response_snapshot,
                    "noop": True,
                },
            }
            db.flush()
            return item, response_snapshot

        before_item_snapshot = snapshot_inventory_item(item)
        before_food_version = int(food.row_version)
        old_expiry = item.expiry_date
        item.expiry_date = expiry_date
        item.expiry_alert_snoozed_until = None
        item.expiry_reviewed_at = None
        item.expiry_reviewed_by = None
        item.updated_by = user_id
        _flush_versioned_inventory(db, [item])
        bump_food_collection(food, user_id=user_id)
        enqueue_search_index_job(
            db,
            family_id=family_id,
            user_id=user_id,
            entity_type="food",
            entity_id=food.id,
            target_name=food.name,
        )
        old_label = old_expiry.isoformat() if old_expiry is not None else "未设置"
        log_activity(
            db,
            family_id=family_id,
            actor_id=user_id,
            action=ActivityAction.UPDATE,
            entity_type="InventoryItem",
            entity_id=item.id,
            summary=f"{actor_display_name}将{food.name}到期日从{old_label}更正为{expiry_date.isoformat()}",
        )
        _flush_versioned_inventory(db)
        set_committed_value(item, "food", food)
        after_item_snapshot = snapshot_inventory_item(item)
        record_operation_line(
            db,
            operation=ledger,
            sequence=1,
            entity_type=InventoryOperationEntityType.INVENTORY_ITEM,
            entity_id=item.id,
            change_type=InventoryOperationChangeType.UPDATE,
            before_snapshot=before_item_snapshot,
            after_snapshot=after_item_snapshot,
            before_row_version=int(before_item_snapshot["row_version"]),
            after_row_version=int(after_item_snapshot["row_version"]),
        )
        record_food_collection_guard(
            db,
            operation=ledger,
            sequence=2,
            food=food,
            before_row_version=before_food_version,
            after_row_version=int(food.row_version),
        )
        response_snapshot = jsonable_encoder(serialize_inventory_item(item))
        final_summary = InventoryOperationDisplaySummary(
            title="更正到期日",
            description=f"{food.name} 到期日从 {old_label} 更正为 {expiry_date.isoformat()}",
            adjusted_count=1,
        )
        ledger.status = InventoryOperationStatus.APPLIED
        ledger.summary_json = {
            **final_summary.model_dump(mode="json"),
            "result_payload": {"inventory_item_id": item.id, "response": response_snapshot},
        }
        db.flush()
        return item, response_snapshot

    if provisional.target_type != InventoryTargetType.INGREDIENT.value or provisional.ingredient_id is None:
        raise ValueError("库存批次不存在或不属于当前家庭")

    locked = lock_inventory_targets(
        db,
        family_id=family_id,
        ingredient_ids=[provisional.ingredient_id],
        inventory_item_ids=[inventory_item_id],
    )
    item = locked.inventory_items.get(inventory_item_id)
    ingredient = locked.ingredients.get(provisional.ingredient_id)
    if (
        item is None
        or ingredient is None
        or item.target_type != InventoryTargetType.INGREDIENT.value
        or item.ingredient_id != ingredient.id
    ):
        raise ValueError("库存批次不存在或不属于当前家庭")
    if ingredient.archived_at is not None:
        raise InventoryConflictError(
            f"食材“{ingredient.name}”已归档，请先恢复后再更正到期日",
            code="ingredient_archived",
        )
    if not tracks_quantity(ingredient):
        raise PresenceStateRequiredError()
    require_expected_version(
        item,
        expected_row_version,
        entity_type="inventory_item",
        entity_id=item.id,
    )
    if (
        item.expiry_date == expiry_date
        and item.expiry_alert_snoozed_until is None
        and item.expiry_reviewed_at is None
        and item.expiry_reviewed_by is None
    ):
        set_committed_value(item, "ingredient", ingredient)
        response_snapshot = jsonable_encoder(serialize_inventory_item(item))
        noop_summary = InventoryOperationDisplaySummary(
            title="更正到期日",
            description=f"{ingredient.name} 到期日无变化",
            adjusted_count=0,
        )
        ledger.status = InventoryOperationStatus.APPLIED
        ledger.revertible_until = effective_now
        ledger.summary_json = {
            **noop_summary.model_dump(mode="json"),
            "result_payload": {
                "inventory_item_id": item.id,
                "response": response_snapshot,
                "noop": True,
            },
        }
        db.flush()
        return item, response_snapshot

    before_item_snapshot = snapshot_inventory_item(item)
    before_ingredient_version = int(ingredient.row_version)
    old_expiry = item.expiry_date
    item.expiry_date = expiry_date
    item.expiry_alert_snoozed_until = None
    item.expiry_reviewed_at = None
    item.expiry_reviewed_by = None
    item.updated_by = user_id
    _flush_versioned_inventory(db, [item])
    bump_ingredient_collection(ingredient, user_id=user_id)

    old_label = old_expiry.isoformat() if old_expiry is not None else "未设置"
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.UPDATE,
        entity_type="InventoryItem",
        entity_id=item.id,
        summary=f"{actor_display_name}将{ingredient.name}到期日从{old_label}更正为{expiry_date.isoformat()}",
    )
    _flush_versioned_inventory(db)
    set_committed_value(item, "ingredient", ingredient)
    after_item_snapshot = snapshot_inventory_item(item)
    record_operation_line(
        db,
        operation=ledger,
        sequence=1,
        entity_type=InventoryOperationEntityType.INVENTORY_ITEM,
        entity_id=item.id,
        change_type=InventoryOperationChangeType.UPDATE,
        before_snapshot=before_item_snapshot,
        after_snapshot=after_item_snapshot,
        before_row_version=int(before_item_snapshot["row_version"]),
        after_row_version=int(after_item_snapshot["row_version"]),
    )
    record_ingredient_collection_guard(
        db,
        operation=ledger,
        sequence=2,
        ingredient=ingredient,
        before_row_version=before_ingredient_version,
        after_row_version=int(ingredient.row_version),
    )
    response_snapshot = jsonable_encoder(serialize_inventory_item(item))
    final_summary = InventoryOperationDisplaySummary(
        title="更正到期日",
        description=f"{ingredient.name} 到期日从 {old_label} 更正为 {expiry_date.isoformat()}",
        adjusted_count=1,
    )
    ledger.status = InventoryOperationStatus.APPLIED
    ledger.summary_json = {
        **final_summary.model_dump(mode="json"),
        "result_payload": {"inventory_item_id": item.id, "response": response_snapshot},
    }
    db.flush()
    return item, response_snapshot


def correct_inventory_expiry_date(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    actor_display_name: str,
    inventory_item_id: str,
    expiry_date: date,
    expected_row_version: int,
    client_request_id: str | None = None,
    now: datetime | None = None,
) -> InventoryItem:
    item, _response = _correct_inventory_expiry_date_impl(
        db,
        family_id=family_id,
        user_id=user_id,
        actor_display_name=actor_display_name,
        inventory_item_id=inventory_item_id,
        expiry_date=expiry_date,
        expected_row_version=expected_row_version,
        client_request_id=client_request_id,
        now=now,
    )
    if item is None:
        raise InventoryConflictError(
            "该请求对应的库存批次已不存在，请使用新的请求标识",
            code="operation_target_missing",
        )
    return item


def correct_inventory_expiry_date_response(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    actor_display_name: str,
    inventory_item_id: str,
    expiry_date: date,
    expected_row_version: int,
    client_request_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    _item, response = _correct_inventory_expiry_date_impl(
        db,
        family_id=family_id,
        user_id=user_id,
        actor_display_name=actor_display_name,
        inventory_item_id=inventory_item_id,
        expiry_date=expiry_date,
        expected_row_version=expected_row_version,
        client_request_id=client_request_id,
        now=now,
        need_item=False,
    )
    return response


def dispose_expired_inventory_items(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    actor_display_name: str,
    ingredient_id: str | None = None,
    food_id: str | None = None,
    item_refs: Sequence[object],
    today: date,
    client_request_id: str | None = None,
    now: datetime | None = None,
) -> dict:
    if bool(ingredient_id) == bool(food_id):
        raise ValueError("ingredient_id 和 food_id 必须且只能提供一个")

    submitted_ids = _submitted_item_ids(item_refs)
    if not submitted_ids:
        raise ValueError("库存批次不能为空")
    if len(set(submitted_ids)) != len(submitted_ids):
        raise ValueError("不能提交重复的库存批次")
    expected_versions = _expected_versions(item_refs)
    effective_now = now or utcnow()
    effective_request_id = _effective_expiry_client_request_id("dispose-expired", client_request_id)
    request_hash = canonical_request_hash(
        {
            "operation_type": InventoryOperationType.DISPOSE.value,
            "action": "dispose_expired",
            "ingredient_id": ingredient_id,
            "food_id": food_id,
            "items": [
                {
                    "inventory_item_id": item_id,
                    "expected_row_version": expected_versions[item_id],
                }
                for item_id in sorted(submitted_ids)
            ],
        }
    )
    provisional_summary = InventoryOperationDisplaySummary(
        title="销毁过期库存",
        description=f"销毁 {len(submitted_ids)} 个过期批次",
        adjusted_count=len(submitted_ids),
    )
    ledger, created = claim_inventory_operation(
        db,
        family_id=family_id,
        actor_id=user_id,
        operation_type=InventoryOperationType.DISPOSE,
        client_request_id=effective_request_id,
        request_hash=request_hash,
        summary=provisional_summary,
        applied_at=effective_now,
    )
    if not created:
        if ledger.status == InventoryOperationStatus.REVERTED:
            raise InventoryConflictError(
                "该请求对应的库存变更已被撤销，请使用新的请求标识",
                code="operation_reverted",
            )
        saved_payload = (ledger.summary_json or {}).get("result_payload")
        if isinstance(saved_payload, dict):
            return dict(saved_payload)
        raise InventoryConflictError(
            "该请求对应的库存变更记录不完整，请使用新的请求标识",
            code="operation_target_missing",
        )

    if food_id is not None:
        food, items, _all_food_batches = lock_and_validate_versioned_food_items(
            db,
            family_id=family_id,
            food_id=food_id,
            item_refs=item_refs,
        )
        for item in items:
            expiry_date = item.expiry_date
            if expiry_date is None:
                raise ValueError("库存批次缺少到期日")
            if expiry_date >= today:
                raise ValueError("只能销毁已过期的库存批次")

        before_food_version = int(food.row_version)
        before_by_id = {item.id: snapshot_inventory_item(item) for item in items}
        disposed_item_ids: list[str] = []
        for item in items:
            item.disposed_quantity += remaining_quantity(item)
            item.updated_by = user_id
            disposed_item_ids.append(item.id)

        _flush_versioned_inventory(db, items)
        bump_food_collection(food, user_id=user_id)
        enqueue_search_index_job(
            db,
            family_id=family_id,
            user_id=user_id,
            entity_type="food",
            entity_id=food.id,
            target_name=food.name,
        )
        log_activity(
            db,
            family_id=family_id,
            actor_id=user_id,
            action=ActivityAction.UPDATE,
            entity_type="Food",
            entity_id=food.id,
            summary=f"{actor_display_name}销毁{food.name} {len(disposed_item_ids)} 个过期批次",
            highlight=ActivityHighlight(
                kind=ActivityHighlightKind.INVENTORY,
                summary=f"集中处理 {len(disposed_item_ids)} 个过期批次",
            ),
        )
        _flush_versioned_inventory(db)
        sequence = 1
        for item in sorted(items, key=lambda value: value.id):
            before = before_by_id[item.id]
            after = snapshot_inventory_item(item)
            record_operation_line(
                db,
                operation=ledger,
                sequence=sequence,
                entity_type=InventoryOperationEntityType.INVENTORY_ITEM,
                entity_id=item.id,
                change_type=InventoryOperationChangeType.UPDATE,
                before_snapshot=before,
                after_snapshot=after,
                before_row_version=int(before["row_version"]),
                after_row_version=int(after["row_version"]),
            )
            sequence += 1
        record_food_collection_guard(
            db,
            operation=ledger,
            sequence=sequence,
            food=food,
            before_row_version=before_food_version,
            after_row_version=int(food.row_version),
        )
        result = {
            "target_type": "food",
            "ingredient_id": None,
            "food_id": food.id,
            "disposed_item_ids": disposed_item_ids,
            "disposed_count": len(disposed_item_ids),
        }
        final_summary = InventoryOperationDisplaySummary(
            title="销毁过期库存",
            description=f"销毁 {food.name} {len(disposed_item_ids)} 个过期批次",
            adjusted_count=len(disposed_item_ids),
        )
        ledger.status = InventoryOperationStatus.APPLIED
        ledger.summary_json = {
            **final_summary.model_dump(mode="json"),
            "result_payload": result,
        }
        db.flush()
        return result

    assert ingredient_id is not None
    ingredient, items = lock_and_validate_versioned_items(
        db,
        family_id=family_id,
        ingredient_id=ingredient_id,
        item_refs=item_refs,
    )
    for item in items:
        expiry_date = item.expiry_date
        if expiry_date is None:
            raise ValueError("库存批次缺少到期日")
        if expiry_date >= today:
            raise ValueError("只能销毁已过期的库存批次")

    before_ingredient_version = int(ingredient.row_version)
    before_by_id = {item.id: snapshot_inventory_item(item) for item in items}
    disposed_item_ids = []
    for item in items:
        dispose_inventory_quantity(
            db,
            family_id=family_id,
            user_id=user_id,
            item=item,
            quantity=None,
            unit=item.unit,
            reason="过期销毁",
            record_activity=False,
            already_locked=True,
            bump_parent=False,
        )
        disposed_item_ids.append(item.id)

    _flush_versioned_inventory(db, items)
    bump_ingredient_collection(ingredient, user_id=user_id)

    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.UPDATE,
        entity_type="Ingredient",
        entity_id=ingredient.id,
        summary=f"{actor_display_name}销毁{ingredient.name} {len(disposed_item_ids)} 个过期批次",
        highlight=ActivityHighlight(
            kind=ActivityHighlightKind.INVENTORY,
            summary=f"集中处理 {len(disposed_item_ids)} 个过期批次",
        ),
    )
    _flush_versioned_inventory(db)
    sequence = 1
    for item in sorted(items, key=lambda value: value.id):
        before = before_by_id[item.id]
        after = snapshot_inventory_item(item)
        record_operation_line(
            db,
            operation=ledger,
            sequence=sequence,
            entity_type=InventoryOperationEntityType.INVENTORY_ITEM,
            entity_id=item.id,
            change_type=InventoryOperationChangeType.UPDATE,
            before_snapshot=before,
            after_snapshot=after,
            before_row_version=int(before["row_version"]),
            after_row_version=int(after["row_version"]),
        )
        sequence += 1
    record_ingredient_collection_guard(
        db,
        operation=ledger,
        sequence=sequence,
        ingredient=ingredient,
        before_row_version=before_ingredient_version,
        after_row_version=int(ingredient.row_version),
    )
    result = {
        "target_type": "ingredient",
        "ingredient_id": ingredient.id,
        "food_id": None,
        "disposed_item_ids": disposed_item_ids,
        "disposed_count": len(disposed_item_ids),
    }
    final_summary = InventoryOperationDisplaySummary(
        title="销毁过期库存",
        description=f"销毁 {ingredient.name} {len(disposed_item_ids)} 个过期批次",
        adjusted_count=len(disposed_item_ids),
    )
    ledger.status = InventoryOperationStatus.APPLIED
    ledger.summary_json = {
        **final_summary.model_dump(mode="json"),
        "result_payload": result,
    }
    db.flush()
    return result


def snooze_state_expiry_alert(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    actor_display_name: str,
    ingredient_id: str,
    state_id: str,
    expected_row_version: int,
    action: Literal["retain_expired", "snooze_upcoming"],
    snoozed_until: date,
    today: date,
    reviewed_at: datetime | None = None,
) -> IngredientInventoryState:
    validate_snooze_window(today=today, snoozed_until=snoozed_until)
    ingredient, state = _lock_versioned_state(
        db,
        family_id=family_id,
        ingredient_id=ingredient_id,
        state_id=state_id,
        expected_row_version=expected_row_version,
    )
    if state.availability_level is InventoryAvailabilityLevel.ABSENT:
        raise ValueError("已标记为没有的食材不能处理到期提醒")
    validate_expiry_action_eligibility(
        expiry_date=state.expiry_date,
        expiry_alert_snoozed_until=state.expiry_alert_snoozed_until,
        action=action,
        today=today,
    )

    original_expiry = state.expiry_date
    review_timestamp = reviewed_at or utcnow()
    state.expiry_alert_snoozed_until = snoozed_until
    state.updated_by = user_id
    if action == "retain_expired":
        state.expiry_reviewed_at = review_timestamp
        state.expiry_reviewed_by = user_id
    # Retain must preserve the original expiry as evidence.
    state.expiry_date = original_expiry
    bump_ingredient_collection(ingredient, user_id=user_id)

    if action == "retain_expired":
        summary = (
            f"{actor_display_name}确认{ingredient.name}暂时保留，"
            f"{_format_month_day(snoozed_until)}再次提醒"
        )
    else:
        summary = (
            f"{actor_display_name}将{ingredient.name}临期提醒延后至"
            f"{_format_month_day(snoozed_until)}"
        )
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.UPDATE,
        entity_type="IngredientInventoryState",
        entity_id=state.id,
        summary=summary,
    )
    _flush_versioned_inventory(db)
    return state


def correct_state_expiry_date(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    actor_display_name: str,
    ingredient_id: str,
    state_id: str,
    expected_row_version: int,
    expiry_date: date,
) -> IngredientInventoryState:
    ingredient, state = _lock_versioned_state(
        db,
        family_id=family_id,
        ingredient_id=ingredient_id,
        state_id=state_id,
        expected_row_version=expected_row_version,
    )
    if state.availability_level is InventoryAvailabilityLevel.ABSENT:
        raise ValueError("已标记为没有的食材不能更正到期日")
    if state.purchase_date is not None and expiry_date < state.purchase_date:
        raise ValueError("到期日不能早于采购日")

    old_expiry = state.expiry_date
    state.expiry_date = expiry_date
    state.expiry_alert_snoozed_until = None
    state.expiry_reviewed_at = None
    state.expiry_reviewed_by = None
    state.updated_by = user_id
    bump_ingredient_collection(ingredient, user_id=user_id)

    old_label = old_expiry.isoformat() if old_expiry is not None else "未设置"
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.UPDATE,
        entity_type="IngredientInventoryState",
        entity_id=state.id,
        summary=f"{actor_display_name}将{ingredient.name}到期日从{old_label}更正为{expiry_date.isoformat()}",
    )
    _flush_versioned_inventory(db)
    return state


def set_inventory_state_absent(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    actor_display_name: str,
    ingredient_id: str,
    state_id: str,
    expected_row_version: int,
    today: date,
) -> IngredientInventoryState:
    ingredient, state = _lock_versioned_state(
        db,
        family_id=family_id,
        ingredient_id=ingredient_id,
        state_id=state_id,
        expected_row_version=expected_row_version,
    )
    if state.availability_level is InventoryAvailabilityLevel.ABSENT:
        raise ValueError("该食材已经标记为没有")
    if state.expiry_date is None:
        raise ValueError("缺少到期日")
    if state.expiry_date >= today:
        raise ValueError("只能将已过期的食材标记为没有")

    # Reuse upsert semantics for atomic metadata clearing; do not claim confirmation.
    # Ingredient was already locked above; upsert re-locks safely in the same transaction.
    updated = upsert_inventory_state(
        db,
        family_id=family_id,
        user_id=user_id,
        ingredient=ingredient,
        expected_ingredient_row_version=ingredient.row_version,
        state_id=state.id,
        expected_state_row_version=state.row_version,
        availability_level=InventoryAvailabilityLevel.ABSENT,
        inventory_status=state.inventory_status,
        purchase_date=None,
        expiry_date=None,
        storage_location=None,
        notes=state.notes or "",
        confirmation_source=None,
        record_activity=False,
    )
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.UPDATE,
        entity_type="IngredientInventoryState",
        entity_id=updated.id,
        summary=f"{actor_display_name}确认{ingredient.name}已过期且不再保留",
    )
    _flush_versioned_inventory(db)
    return updated
