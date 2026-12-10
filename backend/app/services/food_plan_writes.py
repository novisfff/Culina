from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import inspect as sa_inspect, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.pool import NullPool, QueuePool

from app.core.enums import ActivityAction, ActivityHighlightKind, MealType
from app.core.utils import create_id, utcnow
from app.models.domain import Food, FoodPlanItem
from app.services.activity import ActivityHighlight, log_activity
from app.services.food_plan_locking import (
    FoodPlanConflict,
    FoodPlanWriteIntent,
    LockedFoodPlanTargets,
    discover_food_plan_write_intents,
    lock_food_plan_write_intents,
    validate_food_plan_status_update,
)
from app.services.search.indexing import delete_search_document
from app.services.search.jobs import enqueue_search_index_job
from app.services.serializers import serialize_food_plan_item


MEAL_TYPE_LABELS = {
    "breakfast": "早餐",
    "lunch": "午餐",
    "dinner": "晚餐",
    "snack": "加餐/夜宵",
}


@dataclass(frozen=True, slots=True)
class FoodPlanCreateSpec:
    food_id: str
    plan_date: date
    meal_type: MealType
    note: str = ""


@dataclass(frozen=True, slots=True)
class FoodPlanUpdateSpec:
    food_id: str | None = None
    plan_date: date | None = None
    meal_type: MealType | None = None
    note: str | None = None
    status: str | None = None


def _meal_type_enum(value: MealType | str) -> MealType:
    return value if isinstance(value, MealType) else MealType(str(value))


def _meal_type_value(value: MealType | str) -> str:
    return value.value if isinstance(value, MealType) else str(value)


def _resolve_summary(
    summary: str | Callable[[FoodPlanItem], str] | None,
    item: FoodPlanItem,
    default: str,
) -> str:
    if summary is None:
        return default
    return summary(item) if callable(summary) else summary


def _is_mysql_session(db: Session) -> bool:
    bind = db.get_bind()
    engine = getattr(bind, "engine", bind)
    dialect = getattr(engine, "dialect", None)
    return getattr(dialect, "name", None) == "mysql"


def _mysql_engine_with_spare_pool(db: Session) -> Any | None:
    if not _is_mysql_session(db):
        return None
    bind = db.get_bind()
    engine = getattr(bind, "engine", bind)
    pool = getattr(engine, "pool", None)
    if isinstance(pool, QueuePool):
        max_overflow = getattr(pool, "_max_overflow", 0)
        if max_overflow >= 0:
            capacity = pool.size() + max_overflow
            if capacity <= 1 or pool.checkedout() >= capacity:
                return None
    elif not isinstance(pool, NullPool):
        return None
    return engine


def _probe_committed_mysql_row(db: Session, ordered_stmt: Any) -> tuple[bool, Any]:
    """Read the latest committed row on MySQL without gap locks or snapshot reset."""
    engine = _mysql_engine_with_spare_pool(db)
    if engine is None:
        return False, None
    with engine.connect() as probe_conn:
        try:
            return True, probe_conn.execute(ordered_stmt).first()
        finally:
            probe_conn.rollback()


def _probe_committed_mysql_ids(db: Session, stmt: Any) -> list[str]:
    """Enumerate latest committed FoodPlanItem IDs on MySQL without gap locks."""
    engine = _mysql_engine_with_spare_pool(db)
    if engine is None:
        return []
    with engine.connect() as probe_conn:
        try:
            return [str(plan_id) for plan_id in probe_conn.scalars(stmt).all()]
        finally:
            probe_conn.rollback()


def _flush_or_raise_stale(db: Session) -> None:
    try:
        db.flush()
    except StaleDataError as exc:
        raise FoodPlanConflict(
            "food_plan_item_stale",
            "菜单计划已被其他修改更新，请刷新后重试",
        ) from exc


def _planned_slot_candidate_stmt(
    *,
    family_id: str,
    plan_date: date,
    meal_type: MealType,
    food_id: str,
    exclude_ids: set[str] | None = None,
) -> Any:
    stmt = select(FoodPlanItem.id).where(
        FoodPlanItem.family_id == family_id,
        FoodPlanItem.plan_date == plan_date,
        FoodPlanItem.meal_type == meal_type,
        FoodPlanItem.food_id == food_id,
        FoodPlanItem.status == "planned",
    )
    if exclude_ids:
        stmt = stmt.where(FoodPlanItem.id.notin_(exclude_ids))
    return stmt.order_by(FoodPlanItem.created_at.asc(), FoodPlanItem.id.asc()).limit(1)


def _find_duplicate_planned_item_id(
    db: Session,
    *,
    family_id: str,
    plan_date: date,
    meal_type: MealType,
    food_id: str,
    exclude_item_id: str | None = None,
    fresh_snapshot_after_food_lock: bool = False,
) -> str | None:
    """Locate an existing planned FoodPlanItem in the same slot under a held Food lock.

    Uses current session reads first (observing uncommitted same-transaction mutations).
    When the caller may hold an earlier REPEATABLE READ snapshot on MySQL
    (``fresh_snapshot_after_food_lock=False``), probes committed state on a spare
    connection and fails closed if the pool cannot provide one. When the caller began
    its transaction strictly by locking parent Food rows (``fresh_snapshot_after_food_lock=True``),
    the current session's post-lock snapshot already observes all prior commits, so
    single-connection pools (``DB_POOL_SIZE=1, DB_MAX_OVERFLOW=0``) work reliably.
    """
    is_mysql = _is_mysql_session(db)
    tried_ids: set[str] = {exclude_item_id} if exclude_item_id else set()
    while True:
        ordered_stmt = _planned_slot_candidate_stmt(
            family_id=family_id,
            plan_date=plan_date,
            meal_type=meal_type,
            food_id=food_id,
            exclude_ids=tried_ids,
        )
        candidate_id = db.scalar(ordered_stmt)
        if candidate_id is None and is_mysql and not fresh_snapshot_after_food_lock:
            probed, probed_row = _probe_committed_mysql_row(db, ordered_stmt)
            if not probed:
                raise FoodPlanConflict(
                    "food_plan_targets_changed",
                    "当前请求繁忙，暂时无法核验最新餐食计划状态，请稍后重试",
                )
            if probed_row is not None:
                candidate_id = str(probed_row[0])
        if candidate_id is None:
            return None
        candidate_id = str(candidate_id)
        tried_ids.add(candidate_id)

        # Always re-verify the candidate in the current transaction via PK lock
        # (never takes gap locks, observes committed skips/deletes even under a
        # stale REPEATABLE READ snapshot, and respects same-transaction flushes).
        locked_candidate = db.scalar(
            select(FoodPlanItem)
            .where(
                FoodPlanItem.family_id == family_id,
                FoodPlanItem.id == candidate_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            locked_candidate is not None
            and locked_candidate.status == "planned"
            and locked_candidate.food_id == food_id
            and locked_candidate.plan_date == plan_date
            and _meal_type_enum(locked_candidate.meal_type) == meal_type
        ):
            return locked_candidate.id


def _assert_no_duplicate_planned_slot(
    db: Session,
    *,
    family_id: str,
    plan_date: date,
    meal_type: MealType,
    food: Food,
    exclude_item_id: str | None = None,
    fresh_snapshot_after_food_lock: bool = False,
) -> None:
    duplicate_id = _find_duplicate_planned_item_id(
        db,
        family_id=family_id,
        plan_date=plan_date,
        meal_type=meal_type,
        food_id=food.id,
        exclude_item_id=exclude_item_id,
        fresh_snapshot_after_food_lock=fresh_snapshot_after_food_lock,
    )
    if duplicate_id is not None:
        meal_label = MEAL_TYPE_LABELS.get(_meal_type_value(meal_type), _meal_type_value(meal_type))
        raise FoodPlanConflict(
            "food_plan_duplicate_planned",
            f"{plan_date.isoformat()} {meal_label}已安排「{food.name}」，请勿重复添加",
            existing_plan_item_id=duplicate_id,
        )


def _lock_intents(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    intents: Sequence[FoodPlanWriteIntent],
) -> tuple[LockedFoodPlanTargets, bool]:
    was_in_tx = db.in_transaction()
    discovered = discover_food_plan_write_intents(
        db,
        family_id=family_id,
        user_id=user_id,
        intents=intents,
    )
    # When we entered with no open transaction, end the unlocked discovery read
    # before taking parent Food FOR UPDATE locks so MySQL REPEATABLE READ creates
    # its snapshot strictly after all Food locks are held.
    if not was_in_tx and db.in_transaction():
        db.rollback()
    locked = lock_food_plan_write_intents(
        db,
        family_id=family_id,
        user_id=user_id,
        intents=discovered,
    )
    return locked, (not was_in_tx)


def create_plan_items(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    specs: Sequence[FoodPlanCreateSpec],
    locked: LockedFoodPlanTargets | None = None,
    emit_highlight: bool = False,
    activity_summary: str | Callable[[FoodPlanItem], str] | None = None,
) -> list[FoodPlanItem]:
    """Create one or more FoodPlanItem rows under Food lock with OPEN-001 deduplication."""
    if not specs:
        return []
    fresh_snapshot_after_food_lock = False
    if locked is None:
        locked, fresh_snapshot_after_food_lock = _lock_intents(
            db,
            family_id=family_id,
            user_id=user_id,
            intents=[
                FoodPlanWriteIntent(
                    action="create",
                    item_id=None,
                    target_food_id=spec.food_id,
                )
                for spec in specs
            ],
        )

    # Validate targets and OPEN-001 uniqueness (both intra-batch and against persisted rows)
    # before inserting any row so batch failures remain atomic.
    seen_slots: set[tuple[date, MealType, str]] = set()
    resolved_rows: list[tuple[FoodPlanCreateSpec, MealType, Food]] = []
    for spec in specs:
        if not spec.food_id:
            raise FoodPlanConflict("food_plan_food_required", "餐食计划草稿必须引用食物库里的食物")
        food = locked.foods_by_id.get(spec.food_id)
        if food is None:
            raise FoodPlanConflict("food_plan_food_not_found", "草稿包含不属于当前家庭的食物")
        if food.archived_at is not None:
            raise FoodPlanConflict("food_archived", f"食物“{food.name}”已归档，请先恢复后再加入菜单计划")
        meal_type = _meal_type_enum(spec.meal_type)
        slot_key = (spec.plan_date, meal_type, food.id)
        if slot_key in seen_slots:
            meal_label = MEAL_TYPE_LABELS.get(meal_type.value, meal_type.value)
            raise FoodPlanConflict(
                "food_plan_duplicate_planned",
                f"{spec.plan_date.isoformat()} {meal_label}重复安排了「{food.name}」，请勿重复添加",
            )
        _assert_no_duplicate_planned_slot(
            db,
            family_id=family_id,
            plan_date=spec.plan_date,
            meal_type=meal_type,
            food=food,
            fresh_snapshot_after_food_lock=fresh_snapshot_after_food_lock,
        )
        seen_slots.add(slot_key)
        resolved_rows.append((spec, meal_type, food))

    created: list[FoodPlanItem] = []
    for spec, meal_type, food in resolved_rows:
        item = FoodPlanItem(
            id=create_id("food-plan"),
            family_id=family_id,
            user_id=user_id,
            food_id=food.id,
            plan_date=spec.plan_date,
            meal_type=meal_type,
            note=spec.note,
            created_by=user_id,
            updated_by=user_id,
        )
        item.food = food
        db.add(item)
        created.append(item)

    db.flush()
    for item in created:
        food_name = item.food.name if item.food else "食物"
        enqueue_search_index_job(
            db,
            family_id=family_id,
            user_id=user_id,
            entity_type="meal_plan",
            entity_id=item.id,
            target_name=food_name,
        )
        highlight = (
            ActivityHighlight(
                kind=ActivityHighlightKind.MEAL_PLAN,
                summary=(
                    f"将 {food_name} 安排到 {item.plan_date.isoformat()} "
                    f"{MEAL_TYPE_LABELS[_meal_type_value(item.meal_type)]}"
                ),
            )
            if emit_highlight
            else None
        )
        log_activity(
            db,
            family_id=family_id,
            actor_id=user_id,
            action=ActivityAction.CREATE,
            entity_type="FoodPlanItem",
            entity_id=item.id,
            summary=_resolve_summary(activity_summary, item, f"加入菜单计划 {food_name}"),
            highlight=highlight,
        )
    return created


def update_plan_item(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    item_id: str,
    spec: FoodPlanUpdateSpec,
    expected_row_version: int | None = None,
    locked: LockedFoodPlanTargets | None = None,
    emit_material_highlight: bool = False,
    activity_summary: str | Callable[[FoodPlanItem], str] | None = None,
) -> FoodPlanItem:
    """Update a FoodPlanItem under Food -> FoodPlanItem lock, enforcing OPEN-001 and MealLog protection."""
    if spec.status is not None:
        validate_food_plan_status_update(spec.status)

    fresh_snapshot_after_food_lock = False
    if locked is None:
        action = (
            "set_status"
            if (
                spec.status is not None
                and spec.food_id is None
                and spec.plan_date is None
                and spec.meal_type is None
                and spec.note is None
            )
            else "update"
        )
        locked, fresh_snapshot_after_food_lock = _lock_intents(
            db,
            family_id=family_id,
            user_id=user_id,
            intents=[
                FoodPlanWriteIntent(
                    action=action,
                    item_id=item_id,
                    target_food_id=spec.food_id,
                    expected_row_version=expected_row_version,
                )
            ],
        )

    item = locked.items_by_id.get(item_id)
    if item is None or sa_inspect(item).deleted:
        raise FoodPlanConflict("food_plan_item_not_found", "餐食计划不存在或已被删除")
    if item.food_id in locked.foods_by_id:
        item.food = locked.foods_by_id[item.food_id]

    next_food_id = spec.food_id if spec.food_id is not None else item.food_id
    next_food = locked.foods_by_id.get(next_food_id) or item.food
    if next_food is None or next_food.id != next_food_id:
        raise FoodPlanConflict("food_plan_food_not_found", "草稿包含不属于当前家庭的食物")
    next_plan_date = spec.plan_date if spec.plan_date is not None else item.plan_date
    next_meal_type = _meal_type_enum(spec.meal_type if spec.meal_type is not None else item.meal_type)
    next_status = spec.status if spec.status is not None else item.status

    if (next_status == "planned" or spec.food_id is not None) and next_food.archived_at is not None:
        raise FoodPlanConflict(
            "food_archived",
            f"食物“{next_food.name}”已归档，请先恢复后再更新或重启菜单计划",
        )

    current_meal_type = _meal_type_enum(item.meal_type)
    slot_changed = (
        next_food_id != item.food_id
        or next_plan_date != item.plan_date
        or next_meal_type != current_meal_type
    )

    # Protect completed plans linked to a MealLog from status reversion or slot/food mutation.
    if item.meal_log_id is not None:
        if spec.status is not None:
            raise FoodPlanConflict(
                "food_plan_item_linked_to_meal_log",
                "该菜单计划已关联餐食记录，不能直接修改状态，请先撤销对应餐食记录",
                meal_log_id=item.meal_log_id,
            )
        if slot_changed:
            raise FoodPlanConflict(
                "food_plan_item_linked_to_meal_log",
                "该菜单计划已关联餐食记录，不能直接修改食物、日期或餐次，请先撤销对应餐食记录",
                meal_log_id=item.meal_log_id,
            )

    if next_status == "planned" and (item.status != "planned" or slot_changed):
        _assert_no_duplicate_planned_slot(
            db,
            family_id=family_id,
            plan_date=next_plan_date,
            meal_type=next_meal_type,
            food=next_food,
            exclude_item_id=item.id,
            fresh_snapshot_after_food_lock=fresh_snapshot_after_food_lock,
        )

    before_material = (item.food_id, item.plan_date, current_meal_type)
    if spec.food_id is not None:
        item.food = next_food
        item.food_id = next_food.id
    if spec.plan_date is not None:
        item.plan_date = next_plan_date
    if spec.meal_type is not None:
        item.meal_type = next_meal_type
    if spec.note is not None:
        item.note = spec.note
    if spec.status is not None:
        item.status = next_status
        item.completed_at = None
        item.meal_log_id = None
    item.updated_by = user_id
    _flush_or_raise_stale(db)

    after_material = (item.food_id, item.plan_date, _meal_type_enum(item.meal_type))
    materially_changed = before_material != after_material
    food_name = item.food.name if item.food else "食物"
    highlight = (
        ActivityHighlight(
            kind=ActivityHighlightKind.MEAL_PLAN,
            summary=(
                f"将 {food_name} 安排到 {item.plan_date.isoformat()} "
                f"{MEAL_TYPE_LABELS[_meal_type_value(item.meal_type)]}"
            ),
        )
        if emit_material_highlight and materially_changed
        else None
    )
    enqueue_search_index_job(
        db,
        family_id=family_id,
        user_id=user_id,
        entity_type="meal_plan",
        entity_id=item.id,
        target_name=item.food.name if item.food else "餐食计划",
    )
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.UPDATE,
        entity_type="FoodPlanItem",
        entity_id=item.id,
        summary=_resolve_summary(activity_summary, item, f"更新菜单计划 {food_name}"),
        highlight=highlight,
    )
    return item


def delete_plan_item(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    item_id: str,
    expected_row_version: int | None = None,
    locked: LockedFoodPlanTargets | None = None,
    emit_highlight: bool = False,
    activity_summary: str | Callable[[FoodPlanItem], str] | None = None,
) -> dict[str, Any]:
    """Delete an unlinked FoodPlanItem under Food -> FoodPlanItem lock."""
    if locked is None:
        locked, _ = _lock_intents(
            db,
            family_id=family_id,
            user_id=user_id,
            intents=[
                FoodPlanWriteIntent(
                    action="delete",
                    item_id=item_id,
                    target_food_id=None,
                    expected_row_version=expected_row_version,
                )
            ],
        )

    item = locked.items_by_id.get(item_id)
    if item is None or sa_inspect(item).deleted:
        raise FoodPlanConflict("food_plan_item_not_found", "餐食计划不存在或已被删除")
    if item.food_id in locked.foods_by_id:
        item.food = locked.foods_by_id[item.food_id]
    if item.meal_log_id is not None:
        raise FoodPlanConflict(
            "food_plan_item_linked_to_meal_log",
            "该菜单计划已关联餐食记录，不能直接删除，请先撤销对应餐食记录",
            meal_log_id=item.meal_log_id,
        )

    food_name = item.food.name if item.food else "食物"
    snapshot = serialize_food_plan_item(item)
    summary_text = _resolve_summary(activity_summary, item, f"移除菜单计划 {food_name}")
    deleted_item_id = item.id
    db.delete(item)
    _flush_or_raise_stale(db)
    delete_search_document(
        db,
        family_id=family_id,
        entity_type="meal_plan",
        entity_id=deleted_item_id,
        delete_vector=True,
        user_id=user_id,
    )
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.DELETE,
        entity_type="FoodPlanItem",
        entity_id=deleted_item_id,
        summary=summary_text,
        highlight=(
            ActivityHighlight(
                kind=ActivityHighlightKind.MEAL_PLAN,
                summary=f"移除菜单计划 {food_name}",
            )
            if emit_highlight
            else None
        ),
    )
    return snapshot


def mark_plan_items_cooked(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    plan_items: Sequence[FoodPlanItem],
    meal_log_id: str,
    completed_at: datetime | None = None,
    log_plan_activity: bool = True,
    activity_summary: str | Callable[[FoodPlanItem], str] | None = None,
    highlight_summary: str | Callable[[FoodPlanItem], str] | None = None,
) -> list[str]:
    """Mark already-locked FoodPlanItem rows as cooked, enqueue search reindex, and log activity."""
    if not plan_items:
        return []
    timestamp = completed_at or utcnow()
    completed_ids: list[str] = []
    for plan_item in plan_items:
        plan_item.status = "cooked"
        plan_item.completed_at = timestamp
        plan_item.meal_log_id = meal_log_id
        plan_item.updated_by = user_id
        completed_ids.append(plan_item.id)
        food_name = plan_item.food.name if plan_item.food is not None else "餐食计划"
        enqueue_search_index_job(
            db,
            family_id=family_id,
            user_id=user_id,
            entity_type="meal_plan",
            entity_id=plan_item.id,
            target_name=food_name,
        )
        if log_plan_activity:
            highlight = (
                ActivityHighlight(
                    kind=ActivityHighlightKind.MEAL_PLAN,
                    summary=_resolve_summary(highlight_summary, plan_item, f"完成 {food_name} 的菜单计划"),
                )
                if highlight_summary is not None
                else None
            )
            log_activity(
                db,
                family_id=family_id,
                actor_id=user_id,
                action=ActivityAction.UPDATE,
                entity_type="FoodPlanItem",
                entity_id=plan_item.id,
                summary=_resolve_summary(activity_summary, plan_item, f"完成菜单计划 {food_name}"),
                highlight=highlight,
            )
    return completed_ids


def restore_plan_items_to_planned(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    plan_items: Sequence[FoodPlanItem],
    foods_by_id: Mapping[str, Food] | None = None,
    fresh_snapshot_after_food_lock: bool = False,
) -> None:
    """Restore already-locked cooked FoodPlanItem rows back to planned during meal-record revert.

    Validates the entire batch against OPEN-001 under the held Food locks before mutating
    any row so a revert never recreates duplicate planned items in an occupied slot.
    """
    if not plan_items:
        return
    seen_slots: set[tuple[date, MealType, str]] = set()
    resolved_foods: list[Food] = []
    for plan_item in plan_items:
        food = (foods_by_id.get(plan_item.food_id) if foods_by_id else None) or plan_item.food
        if food is None:
            raise FoodPlanConflict("food_plan_food_not_found", "菜单计划关联的食物不存在")
        if food.archived_at is not None:
            raise FoodPlanConflict(
                "food_archived",
                f"食物“{food.name}”已归档，无法将关联菜单计划恢复为待做",
            )
        meal_type = _meal_type_enum(plan_item.meal_type)
        slot_key = (plan_item.plan_date, meal_type, food.id)
        if slot_key in seen_slots:
            meal_label = MEAL_TYPE_LABELS.get(meal_type.value, meal_type.value)
            raise FoodPlanConflict(
                "food_plan_duplicate_planned",
                f"{plan_item.plan_date.isoformat()} {meal_label}已存在「{food.name}」的待做计划，无法还原",
            )
        _assert_no_duplicate_planned_slot(
            db,
            family_id=family_id,
            plan_date=plan_item.plan_date,
            meal_type=meal_type,
            food=food,
            exclude_item_id=plan_item.id,
            fresh_snapshot_after_food_lock=fresh_snapshot_after_food_lock,
        )
        seen_slots.add(slot_key)
        resolved_foods.append(food)

    for plan_item, food in zip(plan_items, resolved_foods, strict=True):
        plan_item.status = "planned"
        plan_item.completed_at = None
        plan_item.meal_log_id = None
        plan_item.updated_by = user_id
        enqueue_search_index_job(
            db,
            family_id=family_id,
            user_id=user_id,
            entity_type="meal_plan",
            entity_id=plan_item.id,
            target_name=food.name,
        )


def enqueue_meal_plan_reindex_for_food(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    food_id: str,
    target_name: str,
) -> int:
    """Cascade search reindex jobs to all FoodPlanItems referencing a renamed/updated Food."""
    stmt = (
        select(FoodPlanItem.id)
        .where(
            FoodPlanItem.family_id == family_id,
            FoodPlanItem.food_id == food_id,
        )
        .order_by(FoodPlanItem.id.asc())
    )
    session_ids = [str(plan_id) for plan_id in db.scalars(stmt).all()]
    committed_ids = _probe_committed_mysql_ids(db, stmt)
    plan_ids = sorted(set(session_ids) | set(committed_ids))
    for plan_id in plan_ids:
        enqueue_search_index_job(
            db,
            family_id=family_id,
            user_id=user_id,
            entity_type="meal_plan",
            entity_id=plan_id,
            target_name=target_name,
        )
    return len(plan_ids)


def discover_meal_slot_plan_item_ids(
    db: Session,
    *,
    family_id: str,
    plan_date: date,
    meal_type: MealType | str,
    food_ids: Sequence[str],
) -> list[str]:
    ordered_food_ids = sorted({str(fid).strip() for fid in food_ids if str(fid or "").strip()})
    if not ordered_food_ids:
        return []
    meal_type_enum = _meal_type_enum(meal_type)
    stmt = (
        select(FoodPlanItem.id)
        .where(
            FoodPlanItem.family_id == family_id,
            FoodPlanItem.plan_date == plan_date,
            FoodPlanItem.meal_type == meal_type_enum,
            FoodPlanItem.food_id.in_(ordered_food_ids),
        )
        .order_by(FoodPlanItem.id.asc())
    )
    session_ids = [str(plan_id) for plan_id in db.scalars(stmt).all() if plan_id]
    committed_ids = _probe_committed_mysql_ids(db, stmt)
    return sorted(set(session_ids) | set(committed_ids))


def sync_meal_log_to_food_plan(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    meal_log_id: str,
    plan_date: date,
    meal_type: MealType | str,
    food_ids: Sequence[str],
    locked_foods: Mapping[str, Food],
    already_completed_food_ids: set[str] | frozenset[str] = frozenset(),
    prelocked_plan_items: Mapping[str, FoodPlanItem] | None = None,
    completed_at: datetime | None = None,
    activity_summary_complete: str | Callable[[FoodPlanItem], str] = "完成菜单计划",
    activity_summary_create: str | Callable[[FoodPlanItem], str] | None = None,
) -> tuple[list[str], list[FoodPlanItem]]:
    """Sync recorded meal foods into same-day/same-meal FoodPlanItem rows under held Food/MealLog locks.

    For each unique food_id not already completed by explicit plan completion:
    - If a `cooked` or meal-linked plan item already exists in that slot: skip (no duplicate).
    - Else if an unlinked `planned` item exists in that slot: complete it via `mark_plan_items_cooked`.
    - Else: create a new `cooked` FoodPlanItem linked to `meal_log_id`.
    """
    meal_type_enum = _meal_type_enum(meal_type)
    ordered_food_ids: list[str] = []
    seen_food_ids: set[str] = set()
    for raw_food_id in food_ids:
        fid = str(raw_food_id or "").strip()
        if not fid or fid in seen_food_ids or fid in already_completed_food_ids:
            continue
        if fid not in locked_foods:
            continue
        seen_food_ids.add(fid)
        ordered_food_ids.append(fid)
    if not ordered_food_ids:
        return [], []

    if prelocked_plan_items is not None:
        locked_candidates = [
            prelocked_plan_items[plan_id] for plan_id in sorted(prelocked_plan_items)
        ]
    else:
        candidate_ids = discover_meal_slot_plan_item_ids(
            db,
            family_id=family_id,
            plan_date=plan_date,
            meal_type=meal_type_enum,
            food_ids=ordered_food_ids,
        )
        locked_candidates = []
        if candidate_ids:
            locked_candidates = list(
                db.scalars(
                    select(FoodPlanItem)
                    .with_hint(FoodPlanItem, "FORCE INDEX (PRIMARY)", "mysql")
                    .where(
                        FoodPlanItem.family_id == family_id,
                        FoodPlanItem.id.in_(candidate_ids),
                    )
                    .order_by(FoodPlanItem.id.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )

    by_food_id: dict[str, list[FoodPlanItem]] = {}
    for candidate in locked_candidates:
        if (
            candidate.plan_date != plan_date
            or _meal_type_enum(candidate.meal_type) != meal_type_enum
            or candidate.food_id not in seen_food_ids
        ):
            continue
        if candidate.food_id in locked_foods:
            candidate.food = locked_foods[candidate.food_id]
        by_food_id.setdefault(candidate.food_id, []).append(candidate)

    timestamp = completed_at or utcnow()
    to_complete: list[FoodPlanItem] = []
    created_items: list[FoodPlanItem] = []

    for fid in ordered_food_ids:
        slot_items = by_food_id.get(fid, [])
        if any(item.status == "cooked" or item.meal_log_id is not None for item in slot_items):
            continue
        planned_items = [
            item
            for item in slot_items
            if item.status == "planned" and item.meal_log_id is None
        ]
        if planned_items:
            planned_items.sort(
                key=lambda row: (
                    row.created_at.timestamp() if row.created_at is not None else 0.0,
                    row.id,
                )
            )
            to_complete.append(planned_items[0])
            continue
        food = locked_foods[fid]
        created_item = FoodPlanItem(
            id=create_id("food-plan"),
            family_id=family_id,
            user_id=user_id,
            food_id=food.id,
            plan_date=plan_date,
            meal_type=meal_type_enum,
            note="",
            status="cooked",
            completed_at=timestamp,
            meal_log_id=meal_log_id,
            created_by=user_id,
            updated_by=user_id,
        )
        created_item.food = food
        db.add(created_item)
        created_items.append(created_item)

    auto_completed_ids: list[str] = []
    if to_complete:
        auto_completed_ids = mark_plan_items_cooked(
            db,
            family_id=family_id,
            user_id=user_id,
            plan_items=to_complete,
            meal_log_id=meal_log_id,
            completed_at=timestamp,
            log_plan_activity=True,
            activity_summary=activity_summary_complete,
            highlight_summary=None,
        )

    if created_items:
        db.flush()
        for item in created_items:
            food_name = item.food.name if item.food else "食物"
            enqueue_search_index_job(
                db,
                family_id=family_id,
                user_id=user_id,
                entity_type="meal_plan",
                entity_id=item.id,
                target_name=food_name,
            )
            log_activity(
                db,
                family_id=family_id,
                actor_id=user_id,
                action=ActivityAction.CREATE,
                entity_type="FoodPlanItem",
                entity_id=item.id,
                summary=_resolve_summary(
                    activity_summary_create,
                    item,
                    f"随餐食记录同步加入菜单计划 {food_name}",
                ),
            )

    return auto_completed_ids, created_items


def delete_synced_meal_plan_items(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    plan_items: Sequence[FoodPlanItem],
    foods_by_id: Mapping[str, Food] | None = None,
) -> list[str]:
    """Delete FoodPlanItem rows that were auto-created by `sync_meal_log_to_food_plan` during revert."""
    deleted_ids: list[str] = []
    for item in plan_items:
        food = (foods_by_id or {}).get(item.food_id) or item.food
        food_name = food.name if food is not None else "食物"
        item_id = item.id
        db.delete(item)
        deleted_ids.append(item_id)
        delete_search_document(
            db,
            family_id=family_id,
            entity_type="meal_plan",
            entity_id=item_id,
            delete_vector=True,
            user_id=user_id,
        )
        log_activity(
            db,
            family_id=family_id,
            actor_id=user_id,
            action=ActivityAction.DELETE,
            entity_type="FoodPlanItem",
            entity_id=item_id,
            summary=f"撤销随餐食记录同步生成的菜单计划 {food_name}",
        )
    if deleted_ids:
        _flush_or_raise_stale(db)
    return deleted_ids
