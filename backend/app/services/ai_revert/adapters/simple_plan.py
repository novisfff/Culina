from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.attributes import set_committed_value

from app.core.enums import ActivityAction, MealType
from app.models.domain import Food, FoodPlanItem, RecipeCookLog, User
from app.services.activity import log_activity
from app.services.ai_revert.errors import (
    AIRevertAdapterVersionUnsupported,
    AIRevertDependencyExists,
    AIRevertError,
    AIRevertTargetChanged,
)
from app.services.ai_revert.types import AIRevertContext, AIRevertResult
from app.services.food_plan_locking import FoodPlanConflict
from app.services.food_plan_writes import (
    _assert_no_duplicate_planned_slot,
    _find_duplicate_planned_item_id,
)
from app.services.inventory_operation_locking import InventoryTargetNotFoundError, lock_inventory_targets
from app.services.search.jobs import (
    clear_search_document_deletion_fence,
    enqueue_search_document_deletion_job,
    enqueue_search_index_job,
)


_UPDATE_SNAPSHOT_FIELDS = {"food_id", "plan_date", "meal_type", "note", "status"}
_DELETE_SNAPSHOT_FIELDS = {
    "user_id",
    "food_id",
    "plan_date",
    "meal_type",
    "note",
    "status",
    "created_by",
    "created_at",
}
_ALLOWED_STATUSES = {"planned", "skipped"}


def _meal_type_str(value: Any) -> str:
    return value.value if hasattr(value, "value") else str(value or "")


def _raise_plan_conflict_as_revert_error(exc: FoodPlanConflict) -> None:
    if exc.code == "food_plan_targets_changed":
        raise AIRevertError(
            "operation_not_revertible",
            exc.message,
            status_code=409,
            permanent_block=False,
        ) from exc
    raise AIRevertTargetChanged() from exc


def _parse_created_at(value: object) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise AIRevertAdapterVersionUnsupported()
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise AIRevertAdapterVersionUnsupported() from exc
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _validate_update_snapshot(snapshot: object) -> dict[str, Any]:
    if not isinstance(snapshot, dict) or set(snapshot) != _UPDATE_SNAPSHOT_FIELDS:
        raise AIRevertAdapterVersionUnsupported()
    food_id = snapshot.get("food_id")
    note = snapshot.get("note")
    status = snapshot.get("status")
    if (
        not isinstance(food_id, str)
        or not food_id.strip()
        or not isinstance(note, str)
        or status not in _ALLOWED_STATUSES
    ):
        raise AIRevertAdapterVersionUnsupported()
    try:
        plan_date = date.fromisoformat(str(snapshot.get("plan_date") or ""))
        meal_type = MealType(str(snapshot.get("meal_type") or ""))
    except ValueError as exc:
        raise AIRevertAdapterVersionUnsupported() from exc
    return {
        "food_id": food_id,
        "plan_date": plan_date,
        "meal_type": meal_type,
        "note": note,
        "status": str(status),
    }


def _validate_delete_snapshot(snapshot: object) -> dict[str, Any]:
    if not isinstance(snapshot, dict) or set(snapshot) != _DELETE_SNAPSHOT_FIELDS:
        raise AIRevertAdapterVersionUnsupported()
    user_id = snapshot.get("user_id")
    food_id = snapshot.get("food_id")
    note = snapshot.get("note")
    status = snapshot.get("status")
    created_by = snapshot.get("created_by")
    if (
        (user_id is not None and not isinstance(user_id, str))
        or not isinstance(food_id, str)
        or not food_id.strip()
        or not isinstance(note, str)
        or status not in _ALLOWED_STATUSES
        or (created_by is not None and not isinstance(created_by, str))
    ):
        raise AIRevertAdapterVersionUnsupported()
    try:
        plan_date = date.fromisoformat(str(snapshot.get("plan_date") or ""))
        meal_type = MealType(str(snapshot.get("meal_type") or ""))
    except ValueError as exc:
        raise AIRevertAdapterVersionUnsupported() from exc
    created_at = _parse_created_at(snapshot.get("created_at"))
    return {
        "user_id": user_id,
        "food_id": food_id,
        "plan_date": plan_date,
        "meal_type": meal_type,
        "note": note,
        "status": str(status),
        "created_by": created_by,
        "created_at": created_at,
    }


class SimplePlanRevertAdapter:
    key = "meal_plan.simple_create.v1"
    schema_version = 1

    def revert(self, context: AIRevertContext) -> AIRevertResult:
        payload = context.operation.revert_context_json
        if (
            not isinstance(payload, dict)
            or type(payload.get("schema_version")) is not int
            or payload["schema_version"] != self.schema_version
        ):
            raise AIRevertAdapterVersionUnsupported()
        if set(payload) == {"schema_version", "items"}:
            if not isinstance(payload.get("items"), list) or not payload["items"]:
                raise AIRevertAdapterVersionUnsupported()
            return self._revert_add(context, raw_items=payload["items"])
        if set(payload) == {"schema_version", "mode", "items"}:
            if (
                payload.get("mode") not in {"add", "update", "set_status", "delete"}
                or not isinstance(payload.get("items"), list)
                or not payload["items"]
            ):
                raise AIRevertAdapterVersionUnsupported()
            mode = payload["mode"]
            if mode == "add":
                return self._revert_add(context, raw_items=payload["items"])
            if mode == "update":
                return self._revert_update(context, raw_items=payload["items"])
            if mode == "set_status":
                return self._revert_set_status(context, raw_items=payload["items"])
            return self._revert_delete(context, raw_items=payload["items"])
        raise AIRevertAdapterVersionUnsupported()

    def _lock_plan_items_with_foods(
        self,
        context: AIRevertContext,
        *,
        item_ids: list[str],
        extra_food_ids: tuple[str, ...] = (),
    ) -> tuple[dict[str, Food], dict[str, FoodPlanItem]]:
        discovered = list(
            context.db.scalars(
                select(FoodPlanItem).where(
                    FoodPlanItem.family_id == context.family_id,
                    FoodPlanItem.id.in_(item_ids),
                )
            )
        )
        if len(discovered) != len(item_ids):
            raise AIRevertTargetChanged()
        food_ids = tuple(sorted({*(item.food_id for item in discovered), *extra_food_ids}))
        try:
            locked = lock_inventory_targets(context.db, family_id=context.family_id, food_ids=food_ids)
        except InventoryTargetNotFoundError as exc:
            raise AIRevertTargetChanged() from exc
        items_list = list(
            context.db.scalars(
                select(FoodPlanItem)
                .with_hint(FoodPlanItem, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    FoodPlanItem.family_id == context.family_id,
                    FoodPlanItem.id.in_(item_ids),
                )
                .order_by(FoodPlanItem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        if len(items_list) != len(item_ids) or not {item.food_id for item in items_list}.issubset(
            set(locked.foods)
        ):
            raise AIRevertTargetChanged()
        # Attach already-locked Food rows directly instead of selectinload:
        # SQLAlchemy propagates populate_existing=True to non-locking selectinload
        # SELECTs, which would overwrite locked Food rows with a stale snapshot under
        # MySQL REPEATABLE READ.
        for item in items_list:
            if item.food_id in locked.foods:
                set_committed_value(item, "food", locked.foods[item.food_id])
        return locked.foods, {item.id: item for item in items_list}

    def _revert_add(
        self,
        context: AIRevertContext,
        *,
        raw_items: list[Any],
    ) -> AIRevertResult:
        records: list[dict[str, Any]] = []
        for record in raw_items:
            if (
                not isinstance(record, dict)
                or set(record) != {"food_plan_item_id", "after_row_version"}
                or not isinstance(record.get("food_plan_item_id"), str)
                or not record["food_plan_item_id"].strip()
                or type(record.get("after_row_version")) is not int
            ):
                raise AIRevertAdapterVersionUnsupported()
            records.append(record)
        item_ids = [record["food_plan_item_id"] for record in records]
        if item_ids != sorted(set(item_ids)):
            raise AIRevertAdapterVersionUnsupported()

        _, items = self._lock_plan_items_with_foods(context, item_ids=item_ids)
        cook_ref = context.db.scalar(
            select(RecipeCookLog.id).where(
                RecipeCookLog.family_id == context.family_id,
                RecipeCookLog.food_plan_item_id.in_(item_ids),
            )
        )
        if cook_ref is not None:
            raise AIRevertDependencyExists()

        for record in records:
            item = items[record["food_plan_item_id"]]
            if item.status == "cooked" or item.meal_log_id is not None:
                raise AIRevertDependencyExists()
            if item.status != "planned" or int(item.row_version) != record["after_row_version"]:
                raise AIRevertTargetChanged()

        entities = tuple(
            {
                "id": item_id,
                "label": items[item_id].food.name if items[item_id].food else "餐食计划",
                "operation": "delete",
            }
            for item_id in item_ids
        )
        for item_id in item_ids:
            item = items[item_id]
            enqueue_search_document_deletion_job(
                context.db,
                family_id=context.family_id,
                user_id=context.actor_user_id,
                entity_type="meal_plan",
                entity_id=item.id,
                target_name=item.food.name if item.food else "餐食计划",
            )
            context.db.delete(item)
            log_activity(
                context.db,
                family_id=context.family_id,
                actor_id=context.actor_user_id,
                action=ActivityAction.UPDATE,
                entity_type="FoodPlanItem",
                entity_id=item.id,
                summary="撤销 AI 餐食计划创建",
            )
        context.db.flush()
        return AIRevertResult(
            result_json={"restored": True, "count": len(records)},
            entities=entities,
            cache_scopes=("meal_plan", "ai_conversation"),
        )

    def _revert_update(
        self,
        context: AIRevertContext,
        *,
        raw_items: list[Any],
    ) -> AIRevertResult:
        parsed: list[tuple[str, dict[str, Any], dict[str, Any], int]] = []
        for record in raw_items:
            if (
                not isinstance(record, dict)
                or set(record) != {"food_plan_item_id", "before", "after", "after_row_version"}
                or not isinstance(record.get("food_plan_item_id"), str)
                or not record["food_plan_item_id"].strip()
                or type(record.get("after_row_version")) is not int
            ):
                raise AIRevertAdapterVersionUnsupported()
            before = _validate_update_snapshot(record["before"])
            after = _validate_update_snapshot(record["after"])
            parsed.append(
                (record["food_plan_item_id"], before, after, int(record["after_row_version"]))
            )
        item_ids = [item_id for item_id, _, _, _ in parsed]
        if item_ids != sorted(set(item_ids)):
            raise AIRevertAdapterVersionUnsupported()
        item_id_set = set(item_ids)
        extra_food_ids = tuple(
            sorted(
                {
                    *(before["food_id"] for _, before, _, _ in parsed),
                    *(after["food_id"] for _, _, after, _ in parsed),
                }
            )
        )
        locked_foods, items = self._lock_plan_items_with_foods(
            context,
            item_ids=item_ids,
            extra_food_ids=extra_food_ids,
        )

        seen_before_planned_slots: set[tuple[date, MealType, str]] = set()
        for item_id, before, after, after_rv in parsed:
            item = items[item_id]
            if item.status == "cooked" or item.meal_log_id is not None:
                raise AIRevertDependencyExists()
            if (
                int(item.row_version) != after_rv
                or item.food_id != after["food_id"]
                or item.plan_date != after["plan_date"]
                or _meal_type_str(item.meal_type) != after["meal_type"].value
                or item.note != after["note"]
                or item.status != after["status"]
            ):
                raise AIRevertTargetChanged()
            before_food = locked_foods.get(before["food_id"])
            if before_food is None:
                raise AIRevertTargetChanged()
            if before["status"] == "planned":
                if before_food.archived_at is not None:
                    raise AIRevertTargetChanged()
                slot = (before["plan_date"], before["meal_type"], before["food_id"])
                if slot in seen_before_planned_slots:
                    raise AIRevertTargetChanged()
                seen_before_planned_slots.add(slot)
                slot_changed = (
                    before["food_id"] != item.food_id
                    or before["plan_date"] != item.plan_date
                    or before["meal_type"].value != _meal_type_str(item.meal_type)
                    or item.status != "planned"
                )
                if slot_changed:
                    try:
                        duplicate_id = _find_duplicate_planned_item_id(
                            context.db,
                            family_id=context.family_id,
                            plan_date=before["plan_date"],
                            meal_type=before["meal_type"],
                            food_id=before["food_id"],
                            exclude_item_id=item.id,
                        )
                    except FoodPlanConflict as exc:
                        _raise_plan_conflict_as_revert_error(exc)
                    if duplicate_id is not None and duplicate_id not in item_id_set:
                        raise AIRevertTargetChanged()

        entities = tuple(
            {
                "id": item_id,
                "label": locked_foods[before["food_id"]].name,
                "operation": "update",
            }
            for item_id, before, _, _ in parsed
        )
        for item_id, before, _, _ in parsed:
            item = items[item_id]
            before_food = locked_foods[before["food_id"]]
            item.food = before_food
            item.food_id = before_food.id
            item.plan_date = before["plan_date"]
            item.meal_type = before["meal_type"]
            item.note = before["note"]
            item.status = before["status"]
            item.completed_at = None
            item.meal_log_id = None
            item.updated_by = context.actor_user_id
            enqueue_search_index_job(
                context.db,
                family_id=context.family_id,
                user_id=context.actor_user_id,
                entity_type="meal_plan",
                entity_id=item.id,
                target_name=before_food.name,
            )
            log_activity(
                context.db,
                family_id=context.family_id,
                actor_id=context.actor_user_id,
                action=ActivityAction.UPDATE,
                entity_type="FoodPlanItem",
                entity_id=item.id,
                summary="撤销 AI 餐食计划修改",
            )
        context.db.flush()
        return AIRevertResult(
            result_json={"restored": True, "count": len(parsed)},
            entities=entities,
            cache_scopes=("meal_plan", "ai_conversation"),
        )

    def _revert_set_status(
        self,
        context: AIRevertContext,
        *,
        raw_items: list[Any],
    ) -> AIRevertResult:
        parsed: list[tuple[str, str, str, int]] = []
        for record in raw_items:
            if (
                not isinstance(record, dict)
                or set(record) != {"food_plan_item_id", "before", "after", "after_row_version"}
                or not isinstance(record.get("food_plan_item_id"), str)
                or not record["food_plan_item_id"].strip()
                or type(record.get("after_row_version")) is not int
                or not isinstance(record.get("before"), dict)
                or set(record["before"]) != {"status"}
                or not isinstance(record.get("after"), dict)
                or set(record["after"]) != {"status"}
                or record["before"]["status"] not in _ALLOWED_STATUSES
                or record["after"]["status"] not in _ALLOWED_STATUSES
                or record["before"]["status"] == record["after"]["status"]
            ):
                raise AIRevertAdapterVersionUnsupported()
            parsed.append(
                (
                    record["food_plan_item_id"],
                    str(record["before"]["status"]),
                    str(record["after"]["status"]),
                    int(record["after_row_version"]),
                )
            )
        item_ids = [item_id for item_id, _, _, _ in parsed]
        if item_ids != sorted(set(item_ids)):
            raise AIRevertAdapterVersionUnsupported()

        locked_foods, items = self._lock_plan_items_with_foods(context, item_ids=item_ids)
        seen_restored_planned_slots: set[tuple[date, MealType, str]] = set()
        for item_id, before_status, after_status, after_rv in parsed:
            item = items[item_id]
            if item.status == "cooked" or item.meal_log_id is not None:
                raise AIRevertDependencyExists()
            if item.status != after_status or int(item.row_version) != after_rv:
                raise AIRevertTargetChanged()
            if before_status == "planned":
                food = locked_foods.get(item.food_id)
                if food is None or food.archived_at is not None:
                    raise AIRevertTargetChanged()
                meal_type = item.meal_type if isinstance(item.meal_type, MealType) else MealType(str(item.meal_type))
                slot = (item.plan_date, meal_type, food.id)
                if slot in seen_restored_planned_slots:
                    raise AIRevertTargetChanged()
                seen_restored_planned_slots.add(slot)
                try:
                    _assert_no_duplicate_planned_slot(
                        context.db,
                        family_id=context.family_id,
                        plan_date=item.plan_date,
                        meal_type=meal_type,
                        food=food,
                        exclude_item_id=item.id,
                    )
                except FoodPlanConflict as exc:
                    _raise_plan_conflict_as_revert_error(exc)

        entities = tuple(
            {
                "id": item_id,
                "label": items[item_id].food.name if items[item_id].food else "餐食计划",
                "operation": "update",
            }
            for item_id, _, _, _ in parsed
        )
        for item_id, before_status, _, _ in parsed:
            item = items[item_id]
            item.status = before_status
            item.completed_at = None
            item.meal_log_id = None
            item.updated_by = context.actor_user_id
            enqueue_search_index_job(
                context.db,
                family_id=context.family_id,
                user_id=context.actor_user_id,
                entity_type="meal_plan",
                entity_id=item.id,
                target_name=item.food.name if item.food else "餐食计划",
            )
            log_activity(
                context.db,
                family_id=context.family_id,
                actor_id=context.actor_user_id,
                action=ActivityAction.UPDATE,
                entity_type="FoodPlanItem",
                entity_id=item.id,
                summary="撤销 AI 餐食计划状态变更",
            )
        context.db.flush()
        return AIRevertResult(
            result_json={"restored": True, "count": len(parsed)},
            entities=entities,
            cache_scopes=("meal_plan", "ai_conversation"),
        )

    def _revert_delete(
        self,
        context: AIRevertContext,
        *,
        raw_items: list[Any],
    ) -> AIRevertResult:
        parsed: list[tuple[str, dict[str, Any]]] = []
        for record in raw_items:
            if (
                not isinstance(record, dict)
                or set(record) != {"food_plan_item_id", "before", "after", "after_row_version"}
                or not isinstance(record.get("food_plan_item_id"), str)
                or not record["food_plan_item_id"].strip()
                or record.get("after") is not None
                or type(record.get("after_row_version")) is not int
                or record["after_row_version"] != 0
            ):
                raise AIRevertAdapterVersionUnsupported()
            parsed.append((record["food_plan_item_id"], _validate_delete_snapshot(record["before"])))
        item_ids = [item_id for item_id, _ in parsed]
        if item_ids != sorted(set(item_ids)):
            raise AIRevertAdapterVersionUnsupported()

        food_ids = tuple(sorted({snap["food_id"] for _, snap in parsed}))
        try:
            locked_foods = lock_inventory_targets(
                context.db,
                family_id=context.family_id,
                food_ids=food_ids,
            ).foods
        except InventoryTargetNotFoundError as exc:
            raise AIRevertTargetChanged() from exc

        existing_ids = list(
            context.db.scalars(
                select(FoodPlanItem.id)
                .with_hint(FoodPlanItem, "FORCE INDEX (PRIMARY)", "mysql")
                .where(FoodPlanItem.id.in_(item_ids))
                .order_by(FoodPlanItem.id.asc())
            )
        )
        if existing_ids:
            raise AIRevertTargetChanged()

        seen_planned_slots: set[tuple[date, MealType, str]] = set()
        for _, snap in parsed:
            food = locked_foods.get(snap["food_id"])
            if food is None:
                raise AIRevertTargetChanged()
            if snap["status"] == "planned":
                if food.archived_at is not None:
                    raise AIRevertTargetChanged()
                slot = (snap["plan_date"], snap["meal_type"], food.id)
                if slot in seen_planned_slots:
                    raise AIRevertTargetChanged()
                seen_planned_slots.add(slot)
                try:
                    _assert_no_duplicate_planned_slot(
                        context.db,
                        family_id=context.family_id,
                        plan_date=snap["plan_date"],
                        meal_type=snap["meal_type"],
                        food=food,
                    )
                except FoodPlanConflict as exc:
                    _raise_plan_conflict_as_revert_error(exc)

        candidate_user_ids = sorted({snap["user_id"] for _, snap in parsed if snap["user_id"]})
        valid_user_ids = (
            set(context.db.scalars(select(User.id).where(User.id.in_(candidate_user_ids))))
            if candidate_user_ids
            else set()
        )

        entities = tuple(
            {
                "id": item_id,
                "label": locked_foods[snap["food_id"]].name,
                "operation": "create",
            }
            for item_id, snap in parsed
        )
        try:
            with context.db.begin_nested():
                for item_id, snap in parsed:
                    food = locked_foods[snap["food_id"]]
                    restored_user_id = snap["user_id"] if snap["user_id"] in valid_user_ids else None
                    restored = FoodPlanItem(
                        id=item_id,
                        family_id=context.family_id,
                        user_id=restored_user_id,
                        food_id=food.id,
                        plan_date=snap["plan_date"],
                        meal_type=snap["meal_type"],
                        note=snap["note"],
                        status=snap["status"],
                        completed_at=None,
                        meal_log_id=None,
                        created_by=snap["created_by"] or context.actor_user_id,
                        updated_by=context.actor_user_id,
                    )
                    if snap["created_at"] is not None:
                        restored.created_at = snap["created_at"]
                    restored.food = food
                    context.db.add(restored)
                context.db.flush()
        except IntegrityError as exc:
            raise AIRevertTargetChanged() from exc

        for item_id, snap in parsed:
            food = locked_foods[snap["food_id"]]
            if not clear_search_document_deletion_fence(
                context.db,
                family_id=context.family_id,
                entity_type="meal_plan",
                entity_id=item_id,
            ):
                enqueue_search_index_job(
                    context.db,
                    family_id=context.family_id,
                    user_id=context.actor_user_id,
                    entity_type="meal_plan",
                    entity_id=item_id,
                    target_name=food.name,
                )
            log_activity(
                context.db,
                family_id=context.family_id,
                actor_id=context.actor_user_id,
                action=ActivityAction.CREATE,
                entity_type="FoodPlanItem",
                entity_id=item_id,
                summary="撤销 AI 餐食计划删除",
            )
        context.db.flush()
        return AIRevertResult(
            result_json={"restored": True, "count": len(parsed)},
            entities=entities,
            cache_scopes=("meal_plan", "ai_conversation"),
        )
