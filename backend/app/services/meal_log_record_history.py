from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.attributes import set_committed_value

from app.core.enums import (
    ActivityAction,
    ActivityHighlightKind,
    InventoryOperationStatus,
    MealLogRecordStatus,
    MealLogRecordTargetKind,
    UserRole,
)
from app.models.domain import (
    Food,
    FoodPlanItem,
    MealLog,
    MealLogFood,
    MealLogRecordOperation,
    MediaAsset,
    RecipeCookLog,
)
from app.repos.inventory_operations import get_family_operation_with_lines
from app.repos.meal_log_record_operations import (
    get_family_record_operation,
    list_active_record_operations_for_actor,
)
from app.repos.media import (
    build_media_map,
    get_food_media_map,
    get_meal_log_food_media_map,
    get_media_assets_for_entities,
)
from app.schemas.meal_recording import (
    MealLogRecordOperationSummaryOut,
    RevertMealRecordResponse,
)
from app.services.activity import ActivityHighlight, log_activity
from app.services.food_plan_locking import FoodPlanConflict
from app.services.food_plan_writes import (
    delete_synced_meal_plan_items,
    restore_plan_items_to_planned,
)
from app.services.inventory_operation_history import (
    InventoryOperationNotFoundError,
    InventoryOperationPermissionError,
    _collect_lock_ids as collect_inventory_operation_lock_ids,
    revert_inventory_operation,
)
from app.services.inventory_operation_locking import (
    InventoryTargetNotFoundError,
    lock_inventory_targets,
    probe_committed_mysql_ids,
)
from app.services.inventory_versions import InventoryConflictError
from app.services.meal_log_foods import can_delete_record_created_food
from app.services.meal_log_versions import (
    bump_meal_log_collection,
    load_meal_log_for_serialization,
    lock_meal_log_entries_by_pk,
)
from app.services.media import replace_media_assets
from app.services.search.jobs import enqueue_search_index_job
from app.services.serializers import serialize_media, serialize_meal_log

RECORD_OPERATION_NOT_FOUND_CODE = "record_operation_not_found"
RECORD_OPERATION_NOT_FOUND_MESSAGE = "快速记录不存在或不属于当前家庭"
RECORD_OPERATION_FORBIDDEN_CODE = "record_operation_forbidden"
RECORD_OPERATION_FORBIDDEN_MESSAGE = "只有操作者或家庭管理员可以撤销"
RECORD_OPERATION_EXPIRED_CODE = "record_operation_expired"
RECORD_OPERATION_EXPIRED_MESSAGE = "撤销时间已过，可以打开记录修改"
RECORD_OPERATION_REVERTED_CODE = "record_operation_reverted"
RECORD_OPERATION_REVERTED_MESSAGE = "该快速记录已被撤销"
RECORD_OPERATION_TARGET_CHANGED_CODE = "meal_record_target_changed"
RECORD_OPERATION_TARGET_CHANGED_MESSAGE = "餐食记录已变化，无法撤销"
RECORD_OPERATION_DEPENDENCY_EXISTS_CODE = "meal_record_dependency_exists"
RECORD_OPERATION_DEPENDENCY_EXISTS_MESSAGE = "餐食记录已有后续依赖，无法撤销"
RECORD_OPERATION_PLAN_PROBE_UNAVAILABLE_CODE = "meal_record_plan_probe_unavailable"


class MealRecordHistoryError(ValueError):
    def __init__(self, code: str, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class MealRecordHistoryNotFoundError(MealRecordHistoryError):
    def __init__(self, message: str = RECORD_OPERATION_NOT_FOUND_MESSAGE) -> None:
        super().__init__(RECORD_OPERATION_NOT_FOUND_CODE, message, status_code=404)


class MealRecordHistoryPermissionError(MealRecordHistoryError):
    def __init__(self, message: str = RECORD_OPERATION_FORBIDDEN_MESSAGE) -> None:
        super().__init__(RECORD_OPERATION_FORBIDDEN_CODE, message, status_code=403)


def _as_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _unique_sorted_ids(ids: list[str] | tuple[str, ...] | set[str]) -> list[str]:
    return sorted({str(item_id).strip() for item_id in ids if str(item_id).strip()})


def _sorted_media(assets: list[MediaAsset]) -> list[MediaAsset]:
    return sorted(
        assets,
        key=lambda asset: (
            asset.created_at or datetime.min.replace(tzinfo=timezone.utc),
            asset.id,
        ),
    )


def _compute_can_revert(
    operation: MealLogRecordOperation,
    *,
    user_id: str,
    user_role: UserRole | str,
    now: datetime,
) -> bool:
    if operation.status != MealLogRecordStatus.APPLIED:
        return False
    deadline = _as_aware(operation.revertible_until)
    current = _as_aware(now)
    if current > deadline:
        return False
    role = user_role if isinstance(user_role, UserRole) else UserRole(user_role)
    if operation.created_by == user_id:
        return True
    return role == UserRole.OWNER


def _effect_entry_ids(operation: MealLogRecordOperation) -> list[str]:
    return [str(item) for item in (operation.created_entry_ids_json or []) if str(item).strip()]


def _created_food_ids(operation: MealLogRecordOperation) -> list[str]:
    return [str(item) for item in (operation.created_food_ids_json or []) if str(item).strip()]


def _completed_plan_item_ids(operation: MealLogRecordOperation) -> list[str]:
    result = operation.result_json or {}
    if not isinstance(result, dict):
        return []
    return _unique_sorted_ids(
        [str(item) for item in (result.get("completed_plan_item_ids") or []) if str(item).strip()]
    )


def _created_plan_item_ids(operation: MealLogRecordOperation) -> list[str]:
    result = operation.result_json or {}
    if not isinstance(result, dict):
        return []
    return _unique_sorted_ids(
        [str(item) for item in (result.get("created_plan_item_ids") or []) if str(item).strip()]
    )


def _discover_effect_entry_food_ids(
    db: Session,
    *,
    entry_ids: list[str],
) -> list[str]:
    if not entry_ids:
        return []
    food_ids = list(
        db.scalars(
            select(MealLogFood.food_id).where(MealLogFood.id.in_(entry_ids)).order_by(MealLogFood.food_id.asc())
        )
    )
    return _unique_sorted_ids(food_ids)


def _read_committed_food_names(
    db: Session,
    *,
    family_id: str,
    food_ids: list[str],
) -> dict[str, str]:
    if not food_ids:
        return {}
    names: dict[str, str] = {
        str(food.id): str(food.name)
        for food in db.scalars(
            select(Food).where(Food.family_id == family_id, Food.id.in_(food_ids))
        )
    }
    missing = [fid for fid in food_ids if fid not in names]
    if not missing:
        return names
    bind = db.get_bind()
    engine = getattr(bind, "engine", bind)
    if getattr(getattr(engine, "dialect", None), "name", None) == "mysql":
        try:
            with engine.connect() as probe_conn:
                try:
                    rows = probe_conn.execute(
                        select(Food.id, Food.name).where(
                            Food.family_id == family_id,
                            Food.id.in_(missing),
                        )
                    ).all()
                    for row_id, row_name in rows:
                        names[str(row_id)] = str(row_name)
                finally:
                    probe_conn.rollback()
        except Exception:
            pass
    return names


def _serialize_locked_meal_log_payload(
    db: Session,
    *,
    family_id: str,
    meal_log: MealLog,
    remaining_entries: list[MealLogFood],
    locked_foods: dict[str, Food],
) -> dict[str, Any]:
    missing_food_ids = sorted(
        {entry.food_id for entry in remaining_entries if entry.food_id and entry.food_id not in locked_foods}
    )
    fallback_names = _read_committed_food_names(db, family_id=family_id, food_ids=missing_food_ids)
    for entry in remaining_entries:
        if entry.food_id not in locked_foods:
            set_committed_value(entry, "food", None)
    media_map = build_media_map(
        get_media_assets_for_entities(
            db,
            family_id=family_id,
            entity_type="meal_log",
            entity_ids=[meal_log.id],
        )
    )
    # Build directly from freshly locked remaining_entries without expiring meal_log or
    # running a non-locking selectinload that would fall back to an older REPEATABLE READ view.
    serialized = serialize_meal_log(meal_log, media_map)
    if fallback_names:
        for entry_payload in serialized.get("food_entries") or []:
            if not entry_payload.get("food_name"):
                entry_payload["food_name"] = fallback_names.get(str(entry_payload.get("food_id") or ""), "")
    return serialized


def _serialize_meal_log_payload(
    db: Session,
    *,
    family_id: str,
    meal_log_id: str,
) -> dict[str, Any] | None:
    cached = db.get(MealLog, meal_log_id)
    if cached is not None:
        db.expire(cached)
    meal_log = load_meal_log_for_serialization(db, family_id=family_id, meal_log_id=meal_log_id)
    if meal_log is None:
        return None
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


def _build_summary_foods(
    db: Session,
    *,
    family_id: str,
    operation: MealLogRecordOperation,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Build Food names/media summary for this operation's effect only.

    Prefer created_entry_ids so append summaries do not list the whole meal.
    """
    result = operation.result_json or {}
    meal_log_payload = result.get("meal_log") if isinstance(result, dict) else None
    created_foods_payload = result.get("created_foods") if isinstance(result, dict) else None
    effect_entry_ids = set(_effect_entry_ids(operation))

    foods: list[dict[str, Any]] = []
    seen_food_ids: set[str] = set()
    first_cover: dict[str, Any] | None = None

    if isinstance(meal_log_payload, dict):
        for entry in meal_log_payload.get("food_entries") or []:
            if not isinstance(entry, dict):
                continue
            entry_id = str(entry.get("id") or "").strip()
            # When effect entry ids are known, only include this-op entries.
            if effect_entry_ids and entry_id and entry_id not in effect_entry_ids:
                continue
            food_id = str(entry.get("food_id") or "").strip()
            if not food_id or food_id in seen_food_ids:
                continue
            seen_food_ids.add(food_id)
            foods.append(
                {
                    "food_id": food_id,
                    "name": str(entry.get("food_name") or ""),
                    "food_type": "",
                    "cover": None,
                }
            )

    if isinstance(created_foods_payload, list):
        for item in created_foods_payload:
            if not isinstance(item, dict):
                continue
            food_id = str(item.get("id") or "").strip()
            if not food_id:
                continue
            images = item.get("images") or []
            cover = images[0] if images else None
            if food_id in seen_food_ids:
                for food in foods:
                    if food["food_id"] == food_id:
                        food["name"] = str(item.get("name") or food["name"])
                        food["food_type"] = str(item.get("type") or food["food_type"])
                        if cover is not None and food["cover"] is None:
                            food["cover"] = cover
                        break
            else:
                seen_food_ids.add(food_id)
                foods.append(
                    {
                        "food_id": food_id,
                        "name": str(item.get("name") or ""),
                        "food_type": str(item.get("type") or ""),
                        "cover": cover,
                    }
                )
            if first_cover is None and cover is not None:
                first_cover = cover

    # Enrich missing type / cover from live Food + media when result is sparse.
    missing_ids = [food["food_id"] for food in foods if not food["food_type"] or food["cover"] is None]
    live_foods: dict[str, Food] = {}
    if missing_ids:
        live_foods = {
            food.id: food
            for food in db.scalars(
                select(Food).where(Food.family_id == family_id, Food.id.in_(missing_ids))
            )
        }
        food_media_map = get_food_media_map(
            db,
            family_id=family_id,
            food_ids=missing_ids,
            foods=live_foods.values(),
        )
        for food in foods:
            live = live_foods.get(food["food_id"])
            if live is not None and not food["food_type"]:
                food["food_type"] = live.type.value if hasattr(live.type, "value") else str(live.type)
            if food["cover"] is None:
                photos = _sorted_media(food_media_map.get(("food", food["food_id"]), []))
                if photos:
                    food["cover"] = serialize_media(photos[0])
                    if first_cover is None:
                        first_cover = food["cover"]

    meal_photos: list[MediaAsset] = []
    if operation.meal_log_id:
        meal_media_map = build_media_map(
            get_media_assets_for_entities(
                db,
                family_id=family_id,
                entity_type="meal_log",
                entity_ids=[operation.meal_log_id],
            )
        )
        meal_photos = _sorted_media(meal_media_map.get(("meal_log", operation.meal_log_id), []))

    preview_media = serialize_media(meal_photos[0]) if meal_photos else first_cover
    return foods, preview_media


def list_active_record_operations(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    user_role: UserRole | str,
    now: datetime,
) -> list[MealLogRecordOperationSummaryOut]:
    max_summaries = 50
    batch_size = 50
    offset = 0
    summaries: list[MealLogRecordOperationSummaryOut] = []
    while len(summaries) < max_summaries:
        operations = list_active_record_operations_for_actor(
            db,
            family_id=family_id,
            actor_user_id=actor_user_id,
            now=now,
            limit=batch_size,
            offset=offset,
        )
        if not operations:
            break
        offset += len(operations)
        meal_log_ids = sorted({operation.meal_log_id for operation in operations if operation.meal_log_id})
        current_meal_versions: dict[str, int] = {}
        if meal_log_ids:
            for row_id, row_version in db.execute(
                select(MealLog.id, MealLog.row_version).where(
                    MealLog.family_id == family_id,
                    MealLog.id.in_(meal_log_ids),
                )
            ):
                current_meal_versions[str(row_id)] = int(row_version)

        for operation in operations:
            saved_result = operation.result_json if isinstance(operation.result_json, dict) else {}
            saved_meal = saved_result.get("meal_log") if isinstance(saved_result.get("meal_log"), dict) else None
            if saved_meal is not None:
                saved_version = saved_meal.get("row_version")
                current_version = current_meal_versions.get(operation.meal_log_id)
                if current_version is None:
                    continue
                if saved_version is not None and current_version != int(saved_version):
                    continue
            foods, preview_media = _build_summary_foods(db, family_id=family_id, operation=operation)
            summaries.append(
                MealLogRecordOperationSummaryOut.model_validate(
                    {
                        "id": operation.id,
                        "meal_log_id": operation.meal_log_id,
                        "foods": foods,
                        "preview_media": preview_media,
                        "revertible_until": _as_aware(operation.revertible_until),
                        "can_revert": _compute_can_revert(
                            operation,
                            user_id=actor_user_id,
                            user_role=user_role,
                            now=now,
                        ),
                    }
                )
            )
            if len(summaries) >= max_summaries:
                break
        if len(operations) < batch_size:
            break
    return summaries


def _authorize_revert_actor(
    operation: MealLogRecordOperation,
    *,
    user_id: str,
    user_role: UserRole | str,
) -> None:
    """Actor/Owner authorization only — required for both first revert and REVERTED replay."""
    role = user_role if isinstance(user_role, UserRole) else UserRole(user_role)
    if operation.created_by != user_id and role != UserRole.OWNER:
        raise MealRecordHistoryPermissionError()


def _authorize_revert(
    operation: MealLogRecordOperation,
    *,
    user_id: str,
    user_role: UserRole | str,
    now: datetime,
) -> None:
    _authorize_revert_actor(operation, user_id=user_id, user_role=user_role)
    deadline = _as_aware(operation.revertible_until)
    current = _as_aware(now)
    if current > deadline:
        raise MealRecordHistoryError(
            RECORD_OPERATION_EXPIRED_CODE,
            RECORD_OPERATION_EXPIRED_MESSAGE,
            status_code=409,
        )


def _response_from_saved_revert(
    operation: MealLogRecordOperation,
    *,
    replayed: bool,
) -> RevertMealRecordResponse:
    saved = dict(operation.revert_result_json or {})
    saved["replayed"] = replayed
    if "status" not in saved:
        saved["status"] = "reverted"
    if "removed_food_ids" not in saved:
        saved["removed_food_ids"] = []
    if "removed_plan_item_ids" not in saved:
        saved["removed_plan_item_ids"] = []
    if "meal_log" not in saved:
        saved["meal_log"] = None
    if "reverted_inventory_operation_id" not in saved:
        saved["reverted_inventory_operation_id"] = None
    return RevertMealRecordResponse.model_validate(saved)


def _decimal_or_none(value: object) -> str | None:
    if value is None:
        return None
    return format(Decimal(str(value)).normalize(), "f")


def _discover_meal_log_related_ids(
    db: Session,
    *,
    family_id: str,
    meal_log_id: str,
) -> tuple[bool, list[str], list[str], list[str]]:
    """Discover linked FoodPlanItem/RecipeCookLog/MediaAsset PKs without empty-range gap locks."""
    plan_stmt = select(FoodPlanItem.id).where(
        FoodPlanItem.family_id == family_id,
        FoodPlanItem.meal_log_id == meal_log_id,
    )
    cook_stmt = select(RecipeCookLog.id).where(
        RecipeCookLog.family_id == family_id,
        RecipeCookLog.meal_log_id == meal_log_id,
        RecipeCookLog.status != "reverted",
    )
    media_stmt = select(MediaAsset.id).where(
        MediaAsset.family_id == family_id,
        MediaAsset.entity_type == "meal_log",
        MediaAsset.entity_id == meal_log_id,
    )

    plan_probed_ok, probed_plan_ids = probe_committed_mysql_ids(db, plan_stmt)
    cook_probed_ok, probed_cook_ids = probe_committed_mysql_ids(db, cook_stmt)
    media_probed_ok, probed_media_ids = probe_committed_mysql_ids(db, media_stmt)
    all_probed_ok = plan_probed_ok and cook_probed_ok and media_probed_ok

    session_plan_ids = [str(v) for v in db.scalars(plan_stmt) if v]
    session_cook_ids = [str(v) for v in db.scalars(cook_stmt) if v]
    session_media_ids = [str(v) for v in db.scalars(media_stmt) if v]

    return (
        all_probed_ok,
        _unique_sorted_ids([*session_plan_ids, *probed_plan_ids]),
        _unique_sorted_ids([*session_cook_ids, *probed_cook_ids]),
        _unique_sorted_ids([*session_media_ids, *probed_media_ids]),
    )


def _assert_pristine_record_target(
    db: Session,
    *,
    family_id: str,
    operation: MealLogRecordOperation,
    meal_log: MealLog | None,
    other_plans: list[FoodPlanItem],
    cook_logs: list[RecipeCookLog],
    current_media_ids: set[str],
) -> None:
    """Validate the saved post-operation MealLog snapshot before revert mutates anything."""
    del db, family_id
    saved_result = operation.result_json if isinstance(operation.result_json, dict) else {}
    saved_meal = saved_result.get("meal_log")
    if meal_log is None or not isinstance(saved_meal, dict):
        raise MealRecordHistoryError(
            RECORD_OPERATION_TARGET_CHANGED_CODE,
            RECORD_OPERATION_TARGET_CHANGED_MESSAGE,
        )

    saved_entries = {
        str(item.get("id") or ""): item
        for item in (saved_meal.get("food_entries") or [])
        if isinstance(item, dict) and str(item.get("id") or "")
    }
    effect_entry_ids = set(_effect_entry_ids(operation))
    expected_entry_ids = set(saved_entries)
    saved_photo_ids = {
        str(photo.get("id") or "")
        for photo in (saved_meal.get("photos") or [])
        if isinstance(photo, dict) and str(photo.get("id") or "")
    }
    # Only NEW operations delete MealLog; EXISTING appends always keep MealLog alive.
    will_delete_meal = operation.target_kind == MealLogRecordTargetKind.NEW
    op_created_at = _as_aware(operation.created_at) if operation.created_at is not None else None
    post_state_refs = saved_result.get("post_state_refs")

    dependent_plan = False
    plan_target_changed = False
    dependent_cook = False
    cook_target_changed = False

    if will_delete_meal:
        dependent_plan = bool(other_plans)
        dependent_cook = bool(cook_logs)
    elif isinstance(post_state_refs, dict):
        raw_plan_versions = post_state_refs.get("other_plan_versions")
        saved_plan_versions = (
            {str(k): int(v) for k, v in raw_plan_versions.items()}
            if isinstance(raw_plan_versions, dict)
            else {}
        )
        raw_cook_ids = post_state_refs.get("cook_log_ids")
        saved_cook_ids = (
            {str(v) for v in raw_cook_ids if v}
            if isinstance(raw_cook_ids, list)
            else set()
        )
        current_other_plan_ids = {plan.id for plan in other_plans}
        if current_other_plan_ids - set(saved_plan_versions):
            dependent_plan = True
        elif current_other_plan_ids != set(saved_plan_versions) or any(
            int(plan.row_version) != saved_plan_versions[plan.id]
            for plan in other_plans
        ):
            plan_target_changed = True

        current_cook_ids = {cook_log.id for cook_log in cook_logs}
        if current_cook_ids - saved_cook_ids:
            dependent_cook = True
        elif current_cook_ids != saved_cook_ids:
            cook_target_changed = True
    else:
        # Backward-compatible fallback for pre-M2-04A rows recorded without post_state_refs.
        dependent_plan = any(
            op_created_at is not None
            and plan.updated_at is not None
            and _as_aware(plan.updated_at) > op_created_at
            for plan in other_plans
        )
        dependent_cook = any(
            op_created_at is not None
            and cook_log.created_at is not None
            and _as_aware(cook_log.created_at) > op_created_at
            for cook_log in cook_logs
        )

    added_media_ids = current_media_ids - saved_photo_ids
    removed_media_ids = saved_photo_ids - current_media_ids

    current_entry_ids = {entry.id for entry in meal_log.food_entries}
    if (
        dependent_plan
        or dependent_cook
        or added_media_ids
        or (current_entry_ids - expected_entry_ids)
    ):
        raise MealRecordHistoryError(
            RECORD_OPERATION_DEPENDENCY_EXISTS_CODE,
            RECORD_OPERATION_DEPENDENCY_EXISTS_MESSAGE,
        )
    if (
        plan_target_changed
        or cook_target_changed
        or current_entry_ids != expected_entry_ids
        or removed_media_ids
        or not effect_entry_ids.issubset(expected_entry_ids)
    ):
        raise MealRecordHistoryError(
            RECORD_OPERATION_TARGET_CHANGED_CODE,
            RECORD_OPERATION_TARGET_CHANGED_MESSAGE,
        )

    parent_fields_match = (
        str(saved_meal.get("id") or "") == meal_log.id
        and str(saved_meal.get("family_id") or "") == meal_log.family_id
        and str(saved_meal.get("date") or "") == meal_log.date.isoformat()
        and str(saved_meal.get("meal_type") or "")
        == (meal_log.meal_type.value if hasattr(meal_log.meal_type, "value") else str(meal_log.meal_type))
        and list(saved_meal.get("participant_user_ids") or []) == list(meal_log.participant_user_ids or [])
        and str(saved_meal.get("notes") or "") == meal_log.notes
        and str(saved_meal.get("mood") or "") == meal_log.mood
        and int(saved_meal.get("row_version") or 0) == int(meal_log.row_version)
    )
    entries_match = all(
        str(saved_entries[entry.id].get("food_id") or "") == entry.food_id
        and _decimal_or_none(saved_entries[entry.id].get("servings")) == _decimal_or_none(entry.servings)
        and str(saved_entries[entry.id].get("note") or "") == entry.note
        and _decimal_or_none(saved_entries[entry.id].get("rating")) == _decimal_or_none(entry.rating)
        for entry in meal_log.food_entries
    )
    if not parent_fields_match or not entries_match:
        raise MealRecordHistoryError(
            RECORD_OPERATION_TARGET_CHANGED_CODE,
            RECORD_OPERATION_TARGET_CHANGED_MESSAGE,
        )


def _unbind_meal_log_media(
    db: Session,
    *,
    family_id: str,
    meal_log_id: str,
) -> None:
    replace_media_assets(
        db,
        family_id=family_id,
        media_ids=[],
        entity_type="meal_log",
        entity_id=meal_log_id,
    )


def _delete_created_foods_if_eligible(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    created_food_ids: list[str],
    locked_foods: dict[str, Food],
) -> list[str]:
    removed: list[str] = []
    for food_id in created_food_ids:
        food = locked_foods.get(food_id)
        if food is None:
            # Already gone; treat as removed for response stability only when previously deleted.
            continue
        if not can_delete_record_created_food(db, food):
            continue
        enqueue_search_index_job(
            db,
            family_id=family_id,
            user_id=actor_user_id,
            entity_type="food",
            entity_id=food.id,
            target_name=food.name,
        )
        db.delete(food)
        locked_foods.pop(food_id, None)
        removed.append(food_id)
    return removed


def _lock_present_foods(
    db: Session,
    *,
    family_id: str,
    food_ids: list[str],
) -> dict[str, Food]:
    """Lock as many of the requested Foods as currently exist.

    Retries present-only locking until stable so concurrent deletes cannot
    surface as 500 when some created Foods disappear between SELECT and lock.
    Deletes still only operate on foods that were successfully locked.
    """
    remaining = _unique_sorted_ids(food_ids)
    if not remaining:
        return {}

    # Bound retries: each miss shrinks the candidate set, so at most len(ids)+1 loops.
    for _ in range(len(remaining) + 1):
        try:
            return lock_inventory_targets(
                db,
                family_id=family_id,
                food_ids=remaining,
            ).foods
        except InventoryTargetNotFoundError:
            present_ids = list(
                db.scalars(
                    select(Food.id).where(
                        Food.family_id == family_id,
                        Food.id.in_(remaining),
                    )
                )
            )
            remaining = _unique_sorted_ids(present_ids)
            if not remaining:
                return {}
    # Exhausted retries with a non-empty set still racing; lock whatever is locked-stable
    # by falling through to empty rather than raising 500.
    return {}


def revert_record_operation(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    user_role: UserRole | str,
    operation_id: str,
    now: datetime,
    require_pristine_target: bool = False,
) -> RevertMealRecordResponse:
    """Atomically revert one meal record operation by effect IDs. Never commits."""
    operation = get_family_record_operation(
        db,
        family_id=family_id,
        operation_id=operation_id,
        for_update=True,
    )
    if operation is None:
        raise MealRecordHistoryNotFoundError()

    if operation.status == MealLogRecordStatus.REVERTED:
        # Idempotent replay: auth required; deadline skipped for post-window network retry.
        # Never re-load MealLog/Food or re-mutate.
        _authorize_revert_actor(operation, user_id=actor_user_id, user_role=user_role)
        return _response_from_saved_revert(operation, replayed=True)

    if operation.status != MealLogRecordStatus.APPLIED:
        raise MealRecordHistoryError(
            RECORD_OPERATION_REVERTED_CODE,
            RECORD_OPERATION_REVERTED_MESSAGE,
            status_code=409,
        )

    _authorize_revert(operation, user_id=actor_user_id, user_role=user_role, now=now)

    effect_entry_ids = _effect_entry_ids(operation)
    created_food_ids = _created_food_ids(operation)
    completed_plan_item_ids = _completed_plan_item_ids(operation)
    created_plan_item_ids = _created_plan_item_ids(operation)
    own_plan_item_ids = _unique_sorted_ids([*completed_plan_item_ids, *created_plan_item_ids])

    # Pre-read effect entry and linked plan Food IDs without row locks, then lock in
    # strict global order: MealLogRecordOperation → InventoryOperation → Ingredient → Food → InventoryItem → MealLog → FoodPlanItem.
    effect_food_ids = _discover_effect_entry_food_ids(db, entry_ids=effect_entry_ids)
    plan_food_ids = (
        list(
            db.scalars(
                select(FoodPlanItem.food_id).where(
                    FoodPlanItem.family_id == family_id,
                    FoodPlanItem.id.in_(own_plan_item_ids),
                )
            )
        )
        if own_plan_item_ids
        else []
    )

    linked_inv_op_id = operation.inventory_operation_id
    inv_ingredient_ids: set[str] = set()
    inv_food_ids: set[str] = set()
    if linked_inv_op_id:
        inv_op = get_family_operation_with_lines(
            db,
            family_id=family_id,
            operation_id=linked_inv_op_id,
            for_update=True,
        )
        if inv_op is not None and inv_op.status == InventoryOperationStatus.APPLIED:
            inv_ingredient_ids, inv_food_ids, _state_ids, _item_ids, _shop_ids = (
                collect_inventory_operation_lock_ids(list(inv_op.lines))
            )

    if inv_ingredient_ids:
        try:
            lock_inventory_targets(
                db,
                family_id=family_id,
                ingredient_ids=sorted(inv_ingredient_ids),
            )
        except InventoryTargetNotFoundError as exc:
            raise MealRecordHistoryError(
                "meal_record_inventory_changed",
                "关联库存对象已不存在，无法安全撤销",
                status_code=409,
            ) from exc

    ordered_food_ids = _unique_sorted_ids([*effect_food_ids, *created_food_ids, *plan_food_ids, *inv_food_ids])

    locked_foods: dict[str, Food] = {}
    if ordered_food_ids:
        locked_foods = _lock_present_foods(
            db,
            family_id=family_id,
            food_ids=ordered_food_ids,
        )

    reverted_inventory_operation_id: str | None = None
    if linked_inv_op_id:
        resolved_role = user_role if isinstance(user_role, UserRole) else UserRole(user_role)
        try:
            revert_inventory_operation(
                db,
                family_id=family_id,
                user_id=actor_user_id,
                user_role=resolved_role,
                operation_id=linked_inv_op_id,
                now=now,
            )
            reverted_inventory_operation_id = linked_inv_op_id
        except InventoryOperationPermissionError as exc:
            raise MealRecordHistoryPermissionError(str(exc)) from exc
        except InventoryOperationNotFoundError as exc:
            raise MealRecordHistoryError(
                "meal_record_inventory_changed",
                "关联库存操作已不存在，无法撤销本次餐食记录",
                status_code=409,
            ) from exc
        except InventoryConflictError as exc:
            raise MealRecordHistoryError(
                exc.code or "meal_record_inventory_changed",
                exc.message or "关联库存已变化，无法撤销本次餐食记录",
                status_code=409,
            ) from exc

    meal_log = db.scalar(
        select(MealLog)
        .where(MealLog.id == operation.meal_log_id, MealLog.family_id == family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if meal_log is not None:
        locked_entries = lock_meal_log_entries_by_pk(db, meal_log_id=meal_log.id)
        for entry in locked_entries:
            if entry.food_id in locked_foods:
                set_committed_value(entry, "food", locked_foods[entry.food_id])
        set_committed_value(meal_log, "food_entries", locked_entries)

    completed_plan_id_set = set(completed_plan_item_ids)
    created_plan_id_set = set(created_plan_item_ids)
    own_plan_id_set = completed_plan_id_set | created_plan_id_set
    other_plans: list[FoodPlanItem] = []
    cook_logs: list[RecipeCookLog] = []
    current_media_ids: set[str] = set()

    if require_pristine_target and meal_log is not None:
        # Lock ALL FoodPlanItem rows (completed + created + linked) in ONE ascending-PK
        # FORCE INDEX (PRIMARY) query to preserve global lock order and avoid
        # MySQL secondary-index empty-range gap locks.
        probed_ok, discovered_plan_ids, discovered_cook_ids, discovered_media_ids = (
            _discover_meal_log_related_ids(db, family_id=family_id, meal_log_id=meal_log.id)
        )
        if probed_ok:
            all_plan_ids = _unique_sorted_ids([*own_plan_item_ids, *discovered_plan_ids])
            locked_plans = (
                list(
                    db.scalars(
                        select(FoodPlanItem)
                        .with_hint(FoodPlanItem, "FORCE INDEX (PRIMARY)", "mysql")
                        .where(
                            FoodPlanItem.family_id == family_id,
                            FoodPlanItem.id.in_(all_plan_ids),
                        )
                        .order_by(FoodPlanItem.id.asc())
                        .with_for_update()
                        .execution_options(populate_existing=True)
                    )
                )
                if all_plan_ids
                else []
            )
            cook_logs = (
                list(
                    db.scalars(
                        select(RecipeCookLog)
                        .with_hint(RecipeCookLog, "FORCE INDEX (PRIMARY)", "mysql")
                        .where(
                            RecipeCookLog.family_id == family_id,
                            RecipeCookLog.id.in_(discovered_cook_ids),
                        )
                        .order_by(RecipeCookLog.id.asc())
                        .with_for_update()
                        .execution_options(populate_existing=True)
                    )
                )
                if discovered_cook_ids
                else []
            )
            cook_logs = [
                log
                for log in cook_logs
                if log.meal_log_id == meal_log.id and getattr(log, "status", "applied") != "reverted"
            ]
            current_media_ids = (
                set(
                    db.scalars(
                        select(MediaAsset.id)
                        .with_hint(MediaAsset, "FORCE INDEX (PRIMARY)", "mysql")
                        .where(
                            MediaAsset.family_id == family_id,
                            MediaAsset.id.in_(discovered_media_ids),
                            MediaAsset.entity_type == "meal_log",
                            MediaAsset.entity_id == meal_log.id,
                        )
                        .order_by(MediaAsset.id.asc())
                        .with_for_update()
                        .execution_options(populate_existing=True)
                    )
                )
                if discovered_media_ids
                else set()
            )
        else:
            # Pool-saturated MySQL fallback: lock all completed, created, and linked plans
            # in ONE ascending-PK query so lock order is never inverted.
            fallback_condition = (
                or_(
                    FoodPlanItem.meal_log_id == meal_log.id,
                    FoodPlanItem.id.in_(own_plan_item_ids),
                )
                if own_plan_item_ids
                else (FoodPlanItem.meal_log_id == meal_log.id)
            )
            locked_plans = list(
                db.scalars(
                    select(FoodPlanItem)
                    .where(
                        FoodPlanItem.family_id == family_id,
                        fallback_condition,
                    )
                    .order_by(FoodPlanItem.id.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            cook_logs = list(
                db.scalars(
                    select(RecipeCookLog)
                    .where(
                        RecipeCookLog.family_id == family_id,
                        RecipeCookLog.meal_log_id == meal_log.id,
                        RecipeCookLog.status != "reverted",
                    )
                    .order_by(RecipeCookLog.id.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            current_media_ids = set(
                db.scalars(
                    select(MediaAsset.id)
                    .where(
                        MediaAsset.family_id == family_id,
                        MediaAsset.entity_type == "meal_log",
                        MediaAsset.entity_id == meal_log.id,
                    )
                    .order_by(MediaAsset.id.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
        completed_plan_items = [plan for plan in locked_plans if plan.id in completed_plan_id_set]
        created_plan_items = [plan for plan in locked_plans if plan.id in created_plan_id_set]
        other_plans = [
            plan
            for plan in locked_plans
            if plan.id not in own_plan_id_set and plan.meal_log_id == meal_log.id
        ]
    else:
        locked_own_plans = (
            list(
                db.scalars(
                    select(FoodPlanItem)
                    .with_hint(FoodPlanItem, "FORCE INDEX (PRIMARY)", "mysql")
                    .where(
                        FoodPlanItem.family_id == family_id,
                        FoodPlanItem.id.in_(own_plan_item_ids),
                    )
                    .order_by(FoodPlanItem.id.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            if own_plan_item_ids
            else []
        )
        completed_plan_items = [plan for plan in locked_own_plans if plan.id in completed_plan_id_set]
        created_plan_items = [plan for plan in locked_own_plans if plan.id in created_plan_id_set]

    for plan_item in (*completed_plan_items, *created_plan_items):
        if plan_item.food_id in locked_foods:
            set_committed_value(plan_item, "food", locked_foods[plan_item.food_id])
    if require_pristine_target:
        _assert_pristine_record_target(
            db,
            family_id=family_id,
            operation=operation,
            meal_log=meal_log,
            other_plans=other_plans,
            cook_logs=cook_logs,
            current_media_ids=current_media_ids,
        )
    if len(completed_plan_items) != len(completed_plan_item_ids) or len(created_plan_items) != len(created_plan_item_ids):
        raise MealRecordHistoryError(
            "meal_record_plan_changed",
            "本次记录关联的菜单计划已变化，无法撤销",
            status_code=409,
        )
    saved_result_json = operation.result_json if isinstance(operation.result_json, dict) else {}
    saved_post_refs = saved_result_json.get("post_state_refs") if isinstance(saved_result_json.get("post_state_refs"), dict) else {}
    raw_created_plan_versions = saved_post_refs.get("created_plan_versions")
    saved_created_plan_versions = (
        {str(k): int(v) for k, v in raw_created_plan_versions.items()}
        if isinstance(raw_created_plan_versions, dict)
        else {}
    )
    for plan_item in (*completed_plan_items, *created_plan_items):
        if (
            plan_item.status != "cooked"
            or plan_item.meal_log_id != operation.meal_log_id
            or plan_item.food_id not in locked_foods
        ):
            raise MealRecordHistoryError(
                "meal_record_plan_changed",
                "本次记录关联的菜单计划已变化，无法撤销",
                status_code=409,
            )
    if require_pristine_target and created_plan_items and saved_created_plan_versions:
        for plan_item in created_plan_items:
            expected_version = saved_created_plan_versions.get(plan_item.id)
            if expected_version is not None and int(plan_item.row_version) != expected_version:
                raise MealRecordHistoryError(
                    RECORD_OPERATION_TARGET_CHANGED_CODE,
                    "本次记录同步生成的菜单计划已变化，无法撤销",
                    status_code=409,
                )
    if completed_plan_items:
        try:
            restore_plan_items_to_planned(
                db,
                family_id=family_id,
                user_id=actor_user_id,
                plan_items=completed_plan_items,
                foods_by_id=locked_foods,
            )
        except FoodPlanConflict as exc:
            error_code = (
                RECORD_OPERATION_PLAN_PROBE_UNAVAILABLE_CODE
                if exc.code == "food_plan_targets_changed"
                else "meal_record_plan_changed"
            )
            raise MealRecordHistoryError(
                error_code,
                exc.message,
                status_code=409,
            ) from exc
    removed_plan_item_ids: list[str] = []
    if created_plan_items:
        try:
            removed_plan_item_ids = delete_synced_meal_plan_items(
                db,
                family_id=family_id,
                user_id=actor_user_id,
                plan_items=created_plan_items,
                foods_by_id=locked_foods,
            )
        except FoodPlanConflict as exc:
            raise MealRecordHistoryError(
                "meal_record_plan_changed",
                exc.message,
                status_code=409,
            ) from exc

    remaining_meal_log_payload: dict[str, Any] | None = None
    removed_food_ids: list[str] = []

    if meal_log is not None:
        entries_by_id = {entry.id: entry for entry in list(meal_log.food_entries)}
        # Revalidate: only delete matching effect entries that still belong to this MealLog.
        to_delete = [
            entries_by_id[entry_id]
            for entry_id in effect_entry_ids
            if entry_id in entries_by_id and entries_by_id[entry_id].meal_log_id == meal_log.id
        ]
        for entry in to_delete:
            db.delete(entry)
            meal_log.food_entries.remove(entry)

        db.flush()

        remaining_entries = list(meal_log.food_entries)
        if remaining_entries or operation.target_kind == MealLogRecordTargetKind.EXISTING:
            bump_meal_log_collection(meal_log, user_id=actor_user_id)
            db.flush()
            remaining_meal_log_payload = _serialize_locked_meal_log_payload(
                db,
                family_id=family_id,
                meal_log=meal_log,
                remaining_entries=remaining_entries,
                locked_foods=locked_foods,
            )
        else:
            _unbind_meal_log_media(db, family_id=family_id, meal_log_id=meal_log.id)
            db.delete(meal_log)
            db.flush()
            remaining_meal_log_payload = None
    else:
        # MealLog already gone; still attempt created-Food cleanup under locks.
        remaining_meal_log_payload = None

    removed_food_ids = _delete_created_foods_if_eligible(
        db,
        family_id=family_id,
        actor_user_id=actor_user_id,
        created_food_ids=created_food_ids,
        locked_foods=locked_foods,
    )
    db.flush()

    current = _as_aware(now)
    response_payload = {
        "status": "reverted",
        "meal_log": remaining_meal_log_payload,
        "removed_food_ids": removed_food_ids,
        "removed_plan_item_ids": removed_plan_item_ids,
        "replayed": False,
        "reverted_inventory_operation_id": reverted_inventory_operation_id,
    }
    operation.status = MealLogRecordStatus.REVERTED
    operation.reverted_at = current
    operation.reverted_by = actor_user_id
    operation.revert_result_json = jsonable_encoder(response_payload)

    log_activity(
        db,
        family_id=family_id,
        actor_id=actor_user_id,
        action=ActivityAction.REVERT,
        entity_type="MealLog",
        entity_id=operation.meal_log_id,
        summary="撤销了刚才的餐食记录",
        highlight=ActivityHighlight(
            kind=ActivityHighlightKind.MEAL,
            summary="撤销了刚才的餐食记录",
        ),
    )
    db.flush()
    return RevertMealRecordResponse.model_validate(response_payload)
