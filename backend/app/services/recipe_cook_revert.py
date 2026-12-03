from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import or_, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.core.enums import (
    ActivityAction,
    ActivityHighlightKind,
    InventoryOperationEntityType,
    RecipeCookLogStatus,
    UserRole,
)
from app.models.domain import (
    Food,
    FoodPlanItem,
    Ingredient,
    InventoryItem,
    MealLog,
    MealLogFood,
    MediaAsset,
    Recipe,
    RecipeCookLog,
)
from app.repos.inventory_operations import get_family_operation_with_lines
from app.schemas.recipes import RevertRecipeCookLogResponse
from app.services.activity import ActivityHighlight, log_activity
from app.services.food_plan_locking import FoodPlanConflict
from app.services.food_plan_writes import restore_plan_items_to_planned
from app.services.inventory_operation_history import (
    InventoryOperationNotFoundError,
    InventoryOperationPermissionError,
    revert_inventory_operation,
)
from app.services.inventory_operation_locking import probe_committed_mysql_ids
from app.services.inventory_versions import InventoryConflictError
from app.services.meal_log_versions import (
    bump_meal_log_collection,
    lock_meal_log_entries_by_pk,
)
from app.services.media import replace_media_assets
from app.services.search.jobs import enqueue_search_index_job

RECIPE_COOK_NOT_FOUND_CODE = "recipe_cook_log_not_found"
RECIPE_COOK_FORBIDDEN_CODE = "recipe_cook_revert_forbidden"
RECIPE_COOK_EXPIRED_CODE = "recipe_cook_revert_expired"
RECIPE_COOK_TARGET_CHANGED_CODE = "recipe_cook_target_changed"
RECIPE_COOK_PLAN_CHANGED_CODE = "recipe_cook_plan_changed"
RECIPE_COOK_INVENTORY_CHANGED_CODE = "recipe_cook_inventory_changed"
RECIPE_COOK_NOT_REVERTIBLE_CODE = "recipe_cook_not_revertible"
RECIPE_COOK_RETRYABLE_CONFLICT_CODE = "recipe_cook_revert_retryable"


class RecipeCookRevertError(Exception):
    def __init__(self, code: str, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class RecipeCookRevertNotFoundError(RecipeCookRevertError):
    def __init__(self, message: str = "做菜记录不存在") -> None:
        super().__init__(RECIPE_COOK_NOT_FOUND_CODE, message, status_code=404)


class RecipeCookRevertPermissionError(RecipeCookRevertError):
    def __init__(self, message: str = "只有操作者或家庭管理员可以撤销") -> None:
        super().__init__(RECIPE_COOK_FORBIDDEN_CODE, message, status_code=403)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _unique_sorted(values: list[str | None]) -> list[str]:
    return sorted({value for value in values if isinstance(value, str) and value.strip()})


def _discover_meal_related_ids(
    db: Session,
    *,
    family_id: str,
    meal_log_id: str,
) -> tuple[bool, list[str], list[str], list[str]]:
    plan_stmt = select(FoodPlanItem.id).where(
        FoodPlanItem.family_id == family_id,
        FoodPlanItem.meal_log_id == meal_log_id,
    )
    cook_stmt = select(RecipeCookLog.id).where(
        RecipeCookLog.family_id == family_id,
        RecipeCookLog.meal_log_id == meal_log_id,
        RecipeCookLog.status != RecipeCookLogStatus.REVERTED.value,
    )
    media_stmt = select(MediaAsset.id).where(
        MediaAsset.family_id == family_id,
        MediaAsset.entity_type == "meal_log",
        MediaAsset.entity_id == meal_log_id,
    )
    ok_plan, probed_plan = probe_committed_mysql_ids(db, plan_stmt)
    ok_cook, probed_cook = probe_committed_mysql_ids(db, cook_stmt)
    ok_media, probed_media = probe_committed_mysql_ids(db, media_stmt)
    if not (ok_plan and ok_cook and ok_media):
        return False, [], [], []
    plan_ids = _unique_sorted([*(str(v) for v in db.scalars(plan_stmt)), *probed_plan])
    cook_ids = _unique_sorted([*(str(v) for v in db.scalars(cook_stmt)), *probed_cook])
    media_ids = _unique_sorted([*(str(v) for v in db.scalars(media_stmt)), *probed_media])
    return True, plan_ids, cook_ids, media_ids


def _extract_post_state_refs(cook_log: RecipeCookLog) -> dict[str, Any] | None:
    envelope = cook_log.completion_result_json
    if not isinstance(envelope, dict):
        return None
    refs = envelope.get("post_state_refs")
    return refs if isinstance(refs, dict) else None


def _assert_pristine_cook_target(
    *,
    cook_log: RecipeCookLog,
    meal_log: MealLog | None,
    other_plans: list[FoodPlanItem],
    other_cook_logs: list[RecipeCookLog],
    current_media_ids: set[str],
) -> None:
    target_kind = str(cook_log.meal_log_target_kind or "").strip()
    if target_kind not in {"new", "existing"} or not cook_log.created_meal_entry_id:
        raise RecipeCookRevertError(
            RECIPE_COOK_NOT_REVERTIBLE_CODE,
            "历史做菜记录缺少撤销元数据，无法自动撤销",
            status_code=409,
        )
    if meal_log is None or not cook_log.meal_log_id:
        raise RecipeCookRevertError(
            RECIPE_COOK_TARGET_CHANGED_CODE,
            "关联的餐食记录已被删除，无法撤销本次做菜记录",
            status_code=409,
        )

    refs = _extract_post_state_refs(cook_log)
    if refs is None or refs.get("meal_log_row_version") is None:
        raise RecipeCookRevertError(
            RECIPE_COOK_NOT_REVERTIBLE_CODE,
            "做菜记录缺少版本快照，无法安全撤销",
            status_code=409,
        )

    expected_meal_version = int(refs["meal_log_row_version"])
    if int(meal_log.row_version) != expected_meal_version:
        raise RecipeCookRevertError(
            RECIPE_COOK_TARGET_CHANGED_CODE,
            "关联的餐食记录已被后续修改，无法撤销本次做菜记录",
            status_code=409,
        )

    entry_ids = {entry.id for entry in list(meal_log.food_entries)}
    if cook_log.created_meal_entry_id not in entry_ids:
        raise RecipeCookRevertError(
            RECIPE_COOK_TARGET_CHANGED_CODE,
            "本次做菜生成的餐食菜品已被删除或调整，无法撤销",
            status_code=409,
        )

    if target_kind == "new" and len(entry_ids) != 1:
        raise RecipeCookRevertError(
            RECIPE_COOK_TARGET_CHANGED_CODE,
            "关联的餐食记录已新增其他菜品，无法整单撤销",
            status_code=409,
        )

    expected_other_plans = refs.get("other_plan_versions")
    if isinstance(expected_other_plans, dict):
        current_other_plans = {str(plan.id): int(plan.row_version) for plan in other_plans}
        normalized_expected = {str(k): int(v) for k, v in expected_other_plans.items()}
        if current_other_plans != normalized_expected:
            raise RecipeCookRevertError(
                RECIPE_COOK_TARGET_CHANGED_CODE,
                "关联的餐食已绑定新的菜单计划变更，无法撤销本次做菜记录",
                status_code=409,
            )
    elif other_plans:
        raise RecipeCookRevertError(
            RECIPE_COOK_TARGET_CHANGED_CODE,
            "关联的餐食已有其他菜单计划引用，无法撤销本次做菜记录",
            status_code=409,
        )

    expected_other_cooks = refs.get("other_cook_log_ids")
    current_other_cook_ids = sorted(
        str(log.id)
        for log in other_cook_logs
        if log.id != cook_log.id and log.status != RecipeCookLogStatus.REVERTED.value
    )
    if isinstance(expected_other_cooks, list):
        if current_other_cook_ids != sorted(str(cid) for cid in expected_other_cooks):
            raise RecipeCookRevertError(
                RECIPE_COOK_TARGET_CHANGED_CODE,
                "关联的餐食已有新的做菜记录引用，无法撤销本次做菜记录",
                status_code=409,
            )
    elif current_other_cook_ids:
        raise RecipeCookRevertError(
            RECIPE_COOK_TARGET_CHANGED_CODE,
            "关联的餐食已有其他做菜记录引用，无法撤销本次做菜记录",
            status_code=409,
        )

    expected_media_ids = refs.get("media_ids")
    if isinstance(expected_media_ids, list):
        if current_media_ids != {str(mid) for mid in expected_media_ids}:
            raise RecipeCookRevertError(
                RECIPE_COOK_TARGET_CHANGED_CODE,
                "关联的餐食照片已变更，无法撤销本次做菜记录",
                status_code=409,
            )
    elif current_media_ids:
        raise RecipeCookRevertError(
            RECIPE_COOK_TARGET_CHANGED_CODE,
            "关联的餐食已新增照片，无法撤销本次做菜记录",
            status_code=409,
        )


def _replay_reverted_response(cook_log: RecipeCookLog) -> RevertRecipeCookLogResponse:
    saved = cook_log.revert_result_json
    if isinstance(saved, dict):
        try:
            parsed = RevertRecipeCookLogResponse.model_validate(saved)
            return parsed.model_copy(
                update={
                    "replayed": True,
                    "reverted_at": _as_utc(parsed.reverted_at) or _as_utc(cook_log.reverted_at) or datetime.now(timezone.utc),
                }
            )
        except Exception:
            pass
    reverted_at = _as_utc(cook_log.reverted_at) or datetime.now(timezone.utc)
    return RevertRecipeCookLogResponse(
        cook_log_id=cook_log.id,
        recipe_id=cook_log.recipe_id,
        status=RecipeCookLogStatus.REVERTED.value,
        reverted_at=reverted_at,
        reverted_inventory_operation_id=cook_log.inventory_operation_id,
        deleted_meal_log_id=None,
        updated_meal_log_id=None,
        restored_food_plan_item_id=cook_log.food_plan_item_id,
        replayed=True,
    )


def revert_recipe_cook_log(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    user_role: UserRole | str,
    cook_log_id: str,
    now: datetime,
) -> RevertRecipeCookLogResponse:
    """Atomically revert a RecipeCookLog (inventory + meal log + food plan). Never commits."""
    resolved_role = user_role if isinstance(user_role, UserRole) else UserRole(str(user_role))
    current = _as_utc(now) or datetime.now(timezone.utc)

    # Phase 1: Unlocked discovery of linked IDs so all locks can be acquired in
    # canonical deadlock-free order:
    # InventoryOperation -> Recipe -> Ingredient -> Food -> InventoryItem
    # -> MealLog -> FoodPlanItem -> RecipeCookLog -> MediaAsset.
    discovered = db.scalar(
        select(RecipeCookLog).where(
            RecipeCookLog.family_id == family_id,
            RecipeCookLog.id == cook_log_id,
        )
    )
    if discovered is None:
        raise RecipeCookRevertNotFoundError()

    discovered_inv_op_id = discovered.inventory_operation_id
    discovered_recipe_id = discovered.recipe_id
    discovered_meal_log_id = discovered.meal_log_id
    discovered_plan_id = discovered.food_plan_item_id

    inv_ingredient_ids: list[str] = []
    inv_food_ids: list[str] = []
    inv_item_ids: list[str] = []
    discovered_inv_line_ids: list[str] | None = None
    if discovered_inv_op_id:
        inv_op_preview = get_family_operation_with_lines(
            db,
            family_id=family_id,
            operation_id=discovered_inv_op_id,
            for_update=False,
        )
        if inv_op_preview is not None:
            discovered_inv_line_ids = [str(line.id) for line in inv_op_preview.lines if line.id]
            for line in inv_op_preview.lines:
                snap = line.after_snapshot or line.before_snapshot or {}
                if line.entity_type == InventoryOperationEntityType.INGREDIENT:
                    inv_ingredient_ids.append(line.entity_id)
                elif line.entity_type == InventoryOperationEntityType.FOOD:
                    inv_food_ids.append(line.entity_id)
                elif line.entity_type == InventoryOperationEntityType.INVENTORY_ITEM:
                    inv_item_ids.append(line.entity_id)
                    if isinstance(snap.get("ingredient_id"), str):
                        inv_ingredient_ids.append(snap["ingredient_id"])
                    if isinstance(snap.get("food_id"), str):
                        inv_food_ids.append(snap["food_id"])

    meal_food_ids: list[str] = []
    if discovered_meal_log_id:
        # Permissive discovery: if the MealLog was deleted out-of-band (or under
        # SQLite without FK enforcement), return [] so Phase 3 auth-before-replay
        # and Phase 4 missing-target checks still run cleanly without raising 500.
        meal_food_ids = [
            str(fid)
            for fid in db.scalars(
                select(MealLogFood.food_id)
                .join(MealLog, MealLog.id == MealLogFood.meal_log_id)
                .where(
                    MealLog.family_id == family_id,
                    MealLog.id == discovered_meal_log_id,
                )
            )
            if fid
        ]
    plan_food_ids: list[str] = []
    if discovered_plan_id:
        plan_food_id = db.scalar(
            select(FoodPlanItem.food_id).where(
                FoodPlanItem.family_id == family_id,
                FoodPlanItem.id == discovered_plan_id,
            )
        )
        if plan_food_id:
            plan_food_ids.append(str(plan_food_id))
    recipe_food_ids = [
        str(fid)
        for fid in db.scalars(
            select(Food.id).where(
                Food.family_id == family_id,
                Food.recipe_id == discovered_recipe_id,
            )
        )
    ]

    # Reset unlocked read-only discovery snapshot when on a root transaction so
    # MySQL REPEATABLE READ starts fresh for the locking phase. Every query before
    # Food lock below is a locking read, so the first MVCC read view opens strictly
    # after Food rows are locked (making single-connection pools safe too).
    fresh_snapshot_after_food_lock = False
    if not db.in_nested_transaction():
        if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
            db.rollback()
            db.expunge_all()
            fresh_snapshot_after_food_lock = True
        elif not db.in_transaction():
            db.expunge_all()
            fresh_snapshot_after_food_lock = True

    # Phase 2: Acquire write locks strictly in canonical global order.
    locked_inv_op = None
    if discovered_inv_op_id:
        locked_inv_op = get_family_operation_with_lines(
            db,
            family_id=family_id,
            operation_id=discovered_inv_op_id,
            for_update=True,
            known_line_ids=discovered_inv_line_ids,
        )
        if locked_inv_op is not None:
            for line in locked_inv_op.lines:
                snap = line.after_snapshot or line.before_snapshot or {}
                if line.entity_type == InventoryOperationEntityType.INGREDIENT:
                    inv_ingredient_ids.append(line.entity_id)
                elif line.entity_type == InventoryOperationEntityType.FOOD:
                    inv_food_ids.append(line.entity_id)
                elif line.entity_type == InventoryOperationEntityType.INVENTORY_ITEM:
                    inv_item_ids.append(line.entity_id)
                    if isinstance(snap.get("ingredient_id"), str):
                        inv_ingredient_ids.append(snap["ingredient_id"])
                    if isinstance(snap.get("food_id"), str):
                        inv_food_ids.append(snap["food_id"])

    locked_recipe = db.scalar(
        select(Recipe)
        .with_hint(Recipe, "FORCE INDEX (PRIMARY)", "mysql")
        .where(Recipe.family_id == family_id, Recipe.id == discovered_recipe_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )

    ordered_ingredient_ids = _unique_sorted(inv_ingredient_ids)
    if ordered_ingredient_ids:
        list(
            db.scalars(
                select(Ingredient)
                .with_hint(Ingredient, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    Ingredient.family_id == family_id,
                    Ingredient.id.in_(ordered_ingredient_ids),
                )
                .order_by(Ingredient.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )

    ordered_food_ids = _unique_sorted([*inv_food_ids, *meal_food_ids, *plan_food_ids, *recipe_food_ids])
    locked_foods: dict[str, Food] = {}
    if ordered_food_ids:
        for food in db.scalars(
            select(Food)
            .with_hint(Food, "FORCE INDEX (PRIMARY)", "mysql")
            .where(Food.family_id == family_id, Food.id.in_(ordered_food_ids))
            .order_by(Food.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        ):
            locked_foods[food.id] = food

    ordered_item_ids = _unique_sorted(inv_item_ids)
    if ordered_item_ids:
        list(
            db.scalars(
                select(InventoryItem)
                .with_hint(InventoryItem, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    InventoryItem.family_id == family_id,
                    InventoryItem.id.in_(ordered_item_ids),
                )
                .order_by(InventoryItem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )

    meal_log: MealLog | None = None
    if discovered_meal_log_id:
        meal_log = db.scalar(
            select(MealLog)
            .with_hint(MealLog, "FORCE INDEX (PRIMARY)", "mysql")
            .where(MealLog.family_id == family_id, MealLog.id == discovered_meal_log_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if meal_log is not None:
            locked_entries = lock_meal_log_entries_by_pk(db, meal_log_id=meal_log.id)
            for entry in locked_entries:
                if entry.food_id in locked_foods:
                    set_committed_value(entry, "food", locked_foods[entry.food_id])
            set_committed_value(meal_log, "food_entries", locked_entries)

    # Lock FoodPlanItem, RecipeCookLog, and MediaAsset in ascending PK order.
    target_plan_item: FoodPlanItem | None = None
    other_plans: list[FoodPlanItem] = []
    other_cook_logs: list[RecipeCookLog] = []
    current_media_ids: set[str] = set()
    cook_log: RecipeCookLog | None = None

    if meal_log is not None:
        probed_ok, probed_plan_ids, probed_cook_ids, probed_media_ids = _discover_meal_related_ids(
            db,
            family_id=family_id,
            meal_log_id=meal_log.id,
        )
        if probed_ok:
            all_plan_ids = _unique_sorted([discovered_plan_id, *probed_plan_ids])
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
            all_cook_ids = _unique_sorted([cook_log_id, *probed_cook_ids])
            locked_cooks = list(
                db.scalars(
                    select(RecipeCookLog)
                    .with_hint(RecipeCookLog, "FORCE INDEX (PRIMARY)", "mysql")
                    .where(
                        RecipeCookLog.family_id == family_id,
                        RecipeCookLog.id.in_(all_cook_ids),
                    )
                    .order_by(RecipeCookLog.id.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            current_media_ids = (
                set(
                    db.scalars(
                        select(MediaAsset.id)
                        .with_hint(MediaAsset, "FORCE INDEX (PRIMARY)", "mysql")
                        .where(
                            MediaAsset.family_id == family_id,
                            MediaAsset.id.in_(probed_media_ids),
                            MediaAsset.entity_type == "meal_log",
                            MediaAsset.entity_id == meal_log.id,
                        )
                        .order_by(MediaAsset.id.asc())
                        .with_for_update()
                        .execution_options(populate_existing=True)
                    )
                )
                if probed_media_ids
                else set()
            )
        else:
            plan_cond = (
                or_(
                    FoodPlanItem.meal_log_id == meal_log.id,
                    FoodPlanItem.id == discovered_plan_id,
                )
                if discovered_plan_id
                else (FoodPlanItem.meal_log_id == meal_log.id)
            )
            locked_plans = list(
                db.scalars(
                    select(FoodPlanItem)
                    .where(FoodPlanItem.family_id == family_id, plan_cond)
                    .order_by(FoodPlanItem.id.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            locked_cooks = list(
                db.scalars(
                    select(RecipeCookLog)
                    .where(
                        RecipeCookLog.family_id == family_id,
                        or_(
                            RecipeCookLog.id == cook_log_id,
                            RecipeCookLog.meal_log_id == meal_log.id,
                        ),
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

        for plan in locked_plans:
            if plan.food_id in locked_foods:
                set_committed_value(plan, "food", locked_foods[plan.food_id])
            if discovered_plan_id and plan.id == discovered_plan_id:
                target_plan_item = plan
            elif plan.meal_log_id == meal_log.id:
                other_plans.append(plan)

        for candidate_cook in locked_cooks:
            if candidate_cook.id == cook_log_id:
                cook_log = candidate_cook
            elif candidate_cook.meal_log_id == meal_log.id:
                other_cook_logs.append(candidate_cook)
    else:
        if discovered_plan_id:
            target_plan_item = db.scalar(
                select(FoodPlanItem)
                .with_hint(FoodPlanItem, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    FoodPlanItem.family_id == family_id,
                    FoodPlanItem.id == discovered_plan_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if target_plan_item is not None and target_plan_item.food_id in locked_foods:
                set_committed_value(target_plan_item, "food", locked_foods[target_plan_item.food_id])
        cook_log = db.scalar(
            select(RecipeCookLog)
            .with_hint(RecipeCookLog, "FORCE INDEX (PRIMARY)", "mysql")
            .where(
                RecipeCookLog.family_id == family_id,
                RecipeCookLog.id == cook_log_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    if cook_log is None:
        raise RecipeCookRevertNotFoundError()

    # Phase 3: Authorize BEFORE idempotent REVERTED replay.
    if cook_log.created_by != actor_user_id and resolved_role != UserRole.OWNER:
        raise RecipeCookRevertPermissionError()

    if cook_log.status == RecipeCookLogStatus.REVERTED.value:
        return _replay_reverted_response(cook_log)

    if cook_log.status != RecipeCookLogStatus.APPLIED.value:
        raise RecipeCookRevertError(
            RECIPE_COOK_NOT_REVERTIBLE_CODE,
            "该做菜记录当前不可撤销",
            status_code=409,
        )

    deadline = _as_utc(cook_log.revertible_until)
    if deadline is None:
        raise RecipeCookRevertError(
            RECIPE_COOK_NOT_REVERTIBLE_CODE,
            "历史做菜记录不支持撤销",
            status_code=409,
        )
    if current > deadline:
        raise RecipeCookRevertError(
            RECIPE_COOK_EXPIRED_CODE,
            "撤销时限已过，无法撤销",
            status_code=409,
        )

    # Re-verify locked references did not change between discovery and locking.
    if (
        cook_log.inventory_operation_id != discovered_inv_op_id
        or cook_log.meal_log_id != discovered_meal_log_id
        or cook_log.food_plan_item_id != discovered_plan_id
    ):
        raise RecipeCookRevertError(
            RECIPE_COOK_TARGET_CHANGED_CODE,
            "做菜记录状态刚发生变化，请刷新后重试",
            status_code=409,
        )

    # Phase 4: Pristine target & plan checks BEFORE any mutation.
    _assert_pristine_cook_target(
        cook_log=cook_log,
        meal_log=meal_log,
        other_plans=other_plans,
        other_cook_logs=other_cook_logs,
        current_media_ids=current_media_ids,
    )

    if cook_log.food_plan_item_id:
        if (
            target_plan_item is None
            or target_plan_item.status != "cooked"
            or target_plan_item.meal_log_id != cook_log.meal_log_id
            or target_plan_item.food_id not in locked_foods
        ):
            raise RecipeCookRevertError(
                RECIPE_COOK_PLAN_CHANGED_CODE,
                "本次做菜关联的菜单计划已变化，无法撤销",
                status_code=409,
            )

    # Phase 5: Atomic single-transaction rollback.
    reverted_inventory_operation_id: str | None = None
    if cook_log.inventory_operation_id:
        if locked_inv_op is None:
            raise RecipeCookRevertError(
                RECIPE_COOK_INVENTORY_CHANGED_CODE,
                "关联库存操作已不存在，无法撤销本次做菜记录",
                status_code=409,
            )
        try:
            revert_inventory_operation(
                db,
                family_id=family_id,
                user_id=actor_user_id,
                user_role=resolved_role,
                operation_id=cook_log.inventory_operation_id,
                now=current,
                allow_recipe_cook_revert=True,
                prelocked_operation=locked_inv_op,
            )
            reverted_inventory_operation_id = cook_log.inventory_operation_id
        except InventoryOperationPermissionError as exc:
            raise RecipeCookRevertPermissionError(str(exc)) from exc
        except InventoryOperationNotFoundError as exc:
            raise RecipeCookRevertError(
                RECIPE_COOK_INVENTORY_CHANGED_CODE,
                "关联库存操作已不存在，无法撤销本次做菜记录",
                status_code=409,
            ) from exc
        except InventoryConflictError as exc:
            if exc.code == "operation_expired":
                mapped_code = RECIPE_COOK_EXPIRED_CODE
            elif exc.code == "operation_not_revertible":
                mapped_code = RECIPE_COOK_NOT_REVERTIBLE_CODE
            else:
                mapped_code = RECIPE_COOK_INVENTORY_CHANGED_CODE
            raise RecipeCookRevertError(
                mapped_code,
                exc.message or "关联库存已变化，无法撤销本次做菜记录",
                status_code=409,
            ) from exc

    restored_food_plan_item_id: str | None = None
    if target_plan_item is not None:
        try:
            restore_plan_items_to_planned(
                db,
                family_id=family_id,
                user_id=actor_user_id,
                plan_items=[target_plan_item],
                foods_by_id=locked_foods,
                fresh_snapshot_after_food_lock=fresh_snapshot_after_food_lock,
            )
            restored_food_plan_item_id = target_plan_item.id
        except FoodPlanConflict as exc:
            error_code = (
                RECIPE_COOK_RETRYABLE_CONFLICT_CODE
                if exc.code == "food_plan_targets_changed"
                else RECIPE_COOK_PLAN_CHANGED_CODE
            )
            raise RecipeCookRevertError(
                error_code,
                exc.message,
                status_code=409,
            ) from exc

    deleted_meal_log_id: str | None = None
    updated_meal_log_id: str | None = None
    assert meal_log is not None  # verified in _assert_pristine_cook_target
    target_kind = str(cook_log.meal_log_target_kind or "")
    if target_kind == "new":
        deleted_meal_log_id = meal_log.id
        replace_media_assets(
            db,
            family_id=family_id,
            media_ids=[],
            entity_type="meal_log",
            entity_id=meal_log.id,
        )
        db.delete(meal_log)
        db.flush()
    else:
        updated_meal_log_id = meal_log.id
        target_entry = next(
            (entry for entry in list(meal_log.food_entries) if entry.id == cook_log.created_meal_entry_id),
            None,
        )
        if target_entry is None:
            raise RecipeCookRevertError(
                RECIPE_COOK_TARGET_CHANGED_CODE,
                "本次做菜生成的餐食菜品已不存在，无法撤销",
                status_code=409,
            )
        db.delete(target_entry)
        meal_log.food_entries.remove(target_entry)
        bump_meal_log_collection(meal_log, user_id=actor_user_id)
        db.flush()

    # Update cook_log status & audit metadata (preserve synced selfMade Food).
    reverted_at = current.replace(microsecond=0)
    response = RevertRecipeCookLogResponse(
        cook_log_id=cook_log.id,
        recipe_id=cook_log.recipe_id,
        status=RecipeCookLogStatus.REVERTED.value,
        reverted_at=reverted_at,
        reverted_inventory_operation_id=reverted_inventory_operation_id,
        deleted_meal_log_id=deleted_meal_log_id,
        updated_meal_log_id=updated_meal_log_id,
        restored_food_plan_item_id=restored_food_plan_item_id,
        replayed=False,
    )
    cook_log.status = RecipeCookLogStatus.REVERTED.value
    cook_log.meal_log_id = None
    cook_log.reverted_at = reverted_at
    cook_log.reverted_by = actor_user_id
    cook_log.updated_by = actor_user_id
    cook_log.revert_result_json = jsonable_encoder(response.model_dump(mode="json"))

    recipe_title = locked_recipe.title if locked_recipe is not None else "菜谱"
    if locked_recipe is not None:
        enqueue_search_index_job(
            db,
            family_id=family_id,
            user_id=actor_user_id,
            entity_type="recipe",
            entity_id=locked_recipe.id,
            target_name=locked_recipe.title,
        )
    for food in locked_foods.values():
        if food.recipe_id == cook_log.recipe_id:
            enqueue_search_index_job(
                db,
                family_id=family_id,
                user_id=actor_user_id,
                entity_type="food",
                entity_id=food.id,
                target_name=food.name,
            )

    log_activity(
        db,
        family_id=family_id,
        actor_id=actor_user_id,
        action=ActivityAction.REVERT,
        entity_type="RecipeCookLog",
        entity_id=cook_log.id,
        summary=f"撤销了 {recipe_title} 的做菜记录",
        highlight=ActivityHighlight(
            kind=ActivityHighlightKind.MEAL,
            summary=f"撤销了 {recipe_title} 的做菜记录",
        ),
    )
    db.flush()
    return response
