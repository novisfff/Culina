from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.enums import (
    ActivityAction,
    InventoryTargetType,
    MealLogRecordStatus,
    MealType,
)
from app.core.utils import utcnow
from app.models.domain import (
    Food,
    FoodPlanItem,
    Ingredient,
    IngredientInventoryState,
    InventoryItem,
    MealLog,
    MealLogFood,
    MealLogRecordOperation,
    MediaAsset,
    Recipe,
    RecipeCookLog,
    RecipeIngredient,
    ShoppingListItem,
)
from app.schemas.deletion import (
    FoodRecipeActiveBlockersOut,
    FoodRecipeDeletionCheckOut,
    FoodRecipeHistoryReferencesOut,
    IngredientActiveBlockersOut,
    IngredientDeletionCheckOut,
    IngredientHistoryReferencesOut,
    MealLogDeletionCheckOut,
)
from app.services.activity import log_activity
from app.services.food_inventory import lock_food_inventory_batches
from app.services.food_plan_writes import (
    FoodPlanConflict,
    _find_duplicate_planned_item_id,
)
from app.services.ingredient_inventory_state import state_is_physically_present
from app.services.inventory_operation_locking import (
    InventoryTargetNotFoundError,
    probe_committed_mysql_ids,
)
from app.services.inventory_usage import remaining_quantity, tracks_quantity
from app.services.inventory_versions import require_expected_version
from app.services.meal_log_versions import (
    MEAL_LOG_STALE_RECOVERY_HINT,
    MEAL_LOG_TARGETS_CHANGED_CODE,
    MEAL_LOG_TARGETS_CHANGED_MESSAGE,
    MealLogConflictError,
    lock_meal_log_entries_by_pk,
    lock_meal_log_write_targets,
    require_meal_log_version,
)
from app.services.search.indexing import delete_search_document
from app.services.search.jobs import enqueue_search_index_job

MEAL_TYPE_LABELS = {
    "breakfast": "早餐",
    "lunch": "午餐",
    "dinner": "晚餐",
    "snack": "加餐/夜宵",
}


class EntityDeletionNotFoundError(LookupError):
    """Raised when the target entity does not exist in the current family."""


class EntityDeletionConflictError(ValueError):
    """Raised when hard-deleting violates active blockers or history guards."""

    def __init__(self, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra


def entity_deletion_conflict_detail(exc: EntityDeletionConflictError) -> dict[str, Any]:
    return {
        "code": exc.code,
        "message": exc.message,
        **exc.extra,
    }


def _as_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _reset_clean_read_snapshot(db: Session) -> None:
    if (
        not db.in_nested_transaction()
        and db.in_transaction()
        and not db.new
        and not db.dirty
        and not db.deleted
    ):
        db.rollback()


def _lock_pk_rows_by_discovered_ids(
    db: Session,
    *,
    model: Any,
    family_id: str,
    id_stmt: Any,
    fallback_stmt: Any,
) -> list[Any]:
    probed, probed_ids = probe_committed_mysql_ids(db, id_stmt)
    if probed:
        candidate_ids = sorted(
            {
                *(str(row_id) for row_id in db.scalars(id_stmt) if row_id),
                *probed_ids,
            }
        )
        if not candidate_ids:
            return []
        return list(
            db.scalars(
                select(model)
                .with_hint(model, "FORCE INDEX (PRIMARY)", "mysql")
                .where(model.family_id == family_id, model.id.in_(candidate_ids))
                .order_by(model.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
    return list(db.scalars(fallback_stmt))


def _detach_entity_media_assets_locked(
    db: Session,
    *,
    family_id: str,
    entity_type: str,
    entity_id: str,
) -> list[MediaAsset]:
    """Discover and PK-lock all MediaAssets attached to an entity before detaching.

    Using committed-ID probing + PK FOR UPDATE avoids missing concurrently bound
    media under MySQL REPEATABLE READ snapshots opened before locking the entity.
    """
    media_id_stmt = select(MediaAsset.id).where(
        MediaAsset.family_id == family_id,
        MediaAsset.entity_type == entity_type,
        MediaAsset.entity_id == entity_id,
    )
    media_fallback_stmt = (
        select(MediaAsset)
        .where(
            MediaAsset.family_id == family_id,
            MediaAsset.entity_type == entity_type,
            MediaAsset.entity_id == entity_id,
        )
        .order_by(MediaAsset.id.asc())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    attached_assets = [
        asset
        for asset in _lock_pk_rows_by_discovered_ids(
            db,
            model=MediaAsset,
            family_id=family_id,
            id_stmt=media_id_stmt,
            fallback_stmt=media_fallback_stmt,
        )
        if asset.entity_type == entity_type and asset.entity_id == entity_id
    ]
    detached_at = utcnow()
    for asset in attached_assets:
        asset.entity_type = None
        asset.entity_id = None
        asset.detached_at = detached_at
    return attached_assets


def _format_food_recipe_blocker_reason(
    *,
    label: str,
    active_inventory_count: int,
    open_shopping_count: int,
    planned_meal_count: int,
) -> str:
    parts: list[str] = []
    if active_inventory_count > 0:
        parts.append(f"{active_inventory_count} 批在库库存")
    if open_shopping_count > 0:
        parts.append(f"{open_shopping_count} 条待购清单")
    if planned_meal_count > 0:
        parts.append(f"{planned_meal_count} 条待完成餐食计划")
    return f"{label}仍有{'、'.join(parts)}，请先处理后再删除或归档"


def _format_food_recipe_history_reason(
    *,
    label: str,
    meal_log_count: int,
    cook_log_count: int,
    food_plan_count: int,
    inventory_batch_count: int,
    is_archived: bool,
) -> str:
    parts: list[str] = []
    if meal_log_count > 0:
        parts.append(f"{meal_log_count} 次餐食记录")
    if cook_log_count > 0:
        parts.append(f"{cook_log_count} 次做菜记录")
    if food_plan_count > 0:
        parts.append(f"{food_plan_count} 条餐食计划")
    if inventory_batch_count > 0:
        parts.append(f"{inventory_batch_count} 条历史库存批次")
    joined = "、".join(parts) if parts else "历史记录"
    if is_archived:
        return f"{label}已归档隐藏，因仍有{joined}引用暂不可彻底删除"
    return f"{label}已有{joined}，为保留家庭饮食历史建议改用归档隐藏"


def _check_food_ids_summary(
    db: Session,
    *,
    family_id: str,
    food_ids: list[str],
    cook_log_count: int,
    is_archived: bool,
    label: str,
    managed_by_recipe_id: str | None = None,
    managed_recipe_row_version: int | None = None,
) -> FoodRecipeDeletionCheckOut:
    if food_ids:
        batches = list(
            db.scalars(
                select(InventoryItem).where(
                    InventoryItem.family_id == family_id,
                    InventoryItem.target_type == InventoryTargetType.FOOD.value,
                    InventoryItem.food_id.in_(food_ids),
                )
            )
        )
        inventory_batch_count = len(batches)
        active_inventory_count = sum(1 for item in batches if remaining_quantity(item) > 0)

        open_shopping_count = int(
            db.scalar(
                select(func.count(ShoppingListItem.id)).where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.food_id.in_(food_ids),
                    ShoppingListItem.done.is_(False),
                )
            )
            or 0
        )
        completed_shopping_count = int(
            db.scalar(
                select(func.count(ShoppingListItem.id)).where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.food_id.in_(food_ids),
                    ShoppingListItem.done.is_(True),
                )
            )
            or 0
        )
        planned_meal_count = int(
            db.scalar(
                select(func.count(FoodPlanItem.id)).where(
                    FoodPlanItem.family_id == family_id,
                    FoodPlanItem.food_id.in_(food_ids),
                    FoodPlanItem.status == "planned",
                )
            )
            or 0
        )
        food_plan_count = int(
            db.scalar(
                select(func.count(FoodPlanItem.id)).where(
                    FoodPlanItem.family_id == family_id,
                    FoodPlanItem.food_id.in_(food_ids),
                )
            )
            or 0
        )
        meal_log_count = int(
            db.scalar(
                select(func.count(func.distinct(MealLogFood.meal_log_id)))
                .join(MealLog, MealLog.id == MealLogFood.meal_log_id)
                .where(
                    MealLog.family_id == family_id,
                    MealLogFood.food_id.in_(food_ids),
                )
            )
            or 0
        )
    else:
        inventory_batch_count = 0
        active_inventory_count = 0
        open_shopping_count = 0
        completed_shopping_count = 0
        planned_meal_count = 0
        food_plan_count = 0
        meal_log_count = 0

    has_active_blocker = active_inventory_count > 0 or open_shopping_count > 0 or planned_meal_count > 0
    has_history = meal_log_count > 0 or cook_log_count > 0 or food_plan_count > 0 or inventory_batch_count > 0
    can_hard_delete = not has_active_blocker and not has_history
    can_archive = (not is_archived) and (not has_active_blocker)

    if has_active_blocker:
        recommended_action = "blocked"
        reason = _format_food_recipe_blocker_reason(
            label=label,
            active_inventory_count=active_inventory_count,
            open_shopping_count=open_shopping_count,
            planned_meal_count=planned_meal_count,
        )
    elif can_hard_delete:
        recommended_action = "hard_delete"
        reason = None
    elif is_archived:
        recommended_action = "blocked"
        reason = _format_food_recipe_history_reason(
            label=label,
            meal_log_count=meal_log_count,
            cook_log_count=cook_log_count,
            food_plan_count=food_plan_count,
            inventory_batch_count=inventory_batch_count,
            is_archived=True,
        )
    else:
        recommended_action = "archive"
        reason = _format_food_recipe_history_reason(
            label=label,
            meal_log_count=meal_log_count,
            cook_log_count=cook_log_count,
            food_plan_count=food_plan_count,
            inventory_batch_count=inventory_batch_count,
            is_archived=False,
        )

    return FoodRecipeDeletionCheckOut(
        can_hard_delete=can_hard_delete,
        can_archive=can_archive,
        is_archived=is_archived,
        managed_by_recipe_id=managed_by_recipe_id,
        managed_recipe_row_version=managed_recipe_row_version,
        active_blockers=FoodRecipeActiveBlockersOut(
            active_inventory_count=active_inventory_count,
            open_shopping_count=open_shopping_count,
            planned_meal_count=planned_meal_count,
        ),
        history_references=FoodRecipeHistoryReferencesOut(
            meal_log_count=meal_log_count,
            cook_log_count=cook_log_count,
            food_plan_count=food_plan_count,
            inventory_batch_count=inventory_batch_count,
            completed_shopping_count=completed_shopping_count,
        ),
        recommended_action=recommended_action,
        reason=reason,
    )


def check_recipe_deletion(
    db: Session,
    *,
    family_id: str,
    recipe_id: str,
) -> FoodRecipeDeletionCheckOut:
    recipe = db.scalar(
        select(Recipe).where(Recipe.family_id == family_id, Recipe.id == recipe_id)
    )
    if recipe is None:
        raise EntityDeletionNotFoundError("Recipe not found")
    linked_food_ids = list(
        db.scalars(
            select(Food.id).where(Food.family_id == family_id, Food.recipe_id == recipe.id)
        )
    )
    cook_log_count = int(
        db.scalar(
            select(func.count(RecipeCookLog.id)).where(
                RecipeCookLog.family_id == family_id,
                RecipeCookLog.recipe_id == recipe.id,
                RecipeCookLog.status != "reverted",
            )
        )
        or 0
    )
    return _check_food_ids_summary(
        db,
        family_id=family_id,
        food_ids=linked_food_ids,
        cook_log_count=cook_log_count,
        is_archived=recipe.archived_at is not None,
        label=f"菜谱“{recipe.title}”",
        managed_by_recipe_id=recipe.id,
        managed_recipe_row_version=int(recipe.row_version or 1),
    )


def check_food_deletion(
    db: Session,
    *,
    family_id: str,
    food_id: str,
) -> FoodRecipeDeletionCheckOut:
    food = db.scalar(
        select(Food).where(Food.family_id == family_id, Food.id == food_id)
    )
    if food is None:
        raise EntityDeletionNotFoundError("Food not found")
    if food.recipe_id is not None:
        return check_recipe_deletion(db, family_id=family_id, recipe_id=food.recipe_id)
    return _check_food_ids_summary(
        db,
        family_id=family_id,
        food_ids=[food.id],
        cook_log_count=0,
        is_archived=food.archived_at is not None,
        label=f"食物“{food.name}”",
        managed_by_recipe_id=None,
        managed_recipe_row_version=None,
    )


def delete_food_with_guard(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    food_id: str,
    expected_row_version: int,
) -> None:
    """Hard-delete a standalone Food with strict lock order and history/stock guards. Never commits."""
    _reset_clean_read_snapshot(db)
    food = db.scalar(
        select(Food)
        .with_hint(Food, "FORCE INDEX (PRIMARY)", "mysql")
        .where(Food.family_id == family_id, Food.id == food_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if food is None:
        raise EntityDeletionNotFoundError("Food not found")

    require_expected_version(
        food,
        expected_row_version,
        entity_type="food",
        entity_id=food.id,
    )
    if food.recipe_id is not None:
        raise EntityDeletionConflictError(
            "synced_food_managed_by_recipe",
            "家常菜与菜谱联动管理，请通过关联菜谱删除",
            recipe_id=food.recipe_id,
        )

    # Canonical global lock order: Food -> InventoryItem -> ShoppingListItem -> MealLogFood -> FoodPlanItem
    batches = lock_food_inventory_batches(db, family_id=family_id, food_ids=[food.id])
    if any(remaining_quantity(batch) > 0 for batch in batches):
        raise EntityDeletionConflictError(
            "food_has_active_inventory",
            f"食物“{food.name}”仍有在库库存，请先用完或丢弃后再删除",
        )
    if batches:
        raise EntityDeletionConflictError(
            "food_has_history",
            f"食物“{food.name}”已有历史库存批次记录，建议改用归档隐藏",
            inventory_batch_count=len(batches),
        )

    shopping_id_stmt = select(ShoppingListItem.id).where(
        ShoppingListItem.family_id == family_id,
        ShoppingListItem.food_id == food.id,
    )
    shopping_fallback_stmt = (
        select(ShoppingListItem)
        .where(
            ShoppingListItem.family_id == family_id,
            ShoppingListItem.food_id == food.id,
        )
        .order_by(ShoppingListItem.id.asc())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    shopping_items = [
        item
        for item in _lock_pk_rows_by_discovered_ids(
            db,
            model=ShoppingListItem,
            family_id=family_id,
            id_stmt=shopping_id_stmt,
            fallback_stmt=shopping_fallback_stmt,
        )
        if item.food_id == food.id
    ]
    if any(not item.done for item in shopping_items):
        raise EntityDeletionConflictError(
            "food_has_open_shopping",
            f"食物“{food.name}”仍有未完成的待买清单项，请先完成或移除后再删除",
        )

    has_meal = (
        db.scalar(
            select(MealLogFood.id)
            .where(MealLogFood.food_id == food.id)
            .limit(1)
            .with_for_update()
        )
        is not None
    )
    if has_meal:
        raise EntityDeletionConflictError(
            "food_has_history",
            f"食物“{food.name}”已有餐食记录，建议改用归档隐藏",
        )

    plan_items = list(
        db.scalars(
            select(FoodPlanItem)
            .where(
                FoodPlanItem.family_id == family_id,
                FoodPlanItem.food_id == food.id,
            )
            .order_by(FoodPlanItem.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    if any(plan.status == "planned" for plan in plan_items):
        raise EntityDeletionConflictError(
            "food_has_planned_items",
            f"食物“{food.name}”仍有未完成的餐食计划，请先完成或移除后再删除",
        )
    if plan_items:
        raise EntityDeletionConflictError(
            "food_has_history",
            f"食物“{food.name}”已有餐食计划历史，建议改用归档隐藏",
        )

    # Detach completed shopping history items explicitly (SQLite & MySQL consistent).
    for item in shopping_items:
        item.food_id = None

    food_name = food.name
    _detach_entity_media_assets_locked(
        db,
        family_id=family_id,
        entity_type="food",
        entity_id=food.id,
    )
    db.flush()
    db.delete(food)
    db.flush()

    log_activity(
        db,
        family_id=family_id,
        actor_id=actor_user_id,
        action=ActivityAction.DELETE,
        entity_type="Food",
        entity_id=food_id,
        summary=f"删除食物 {food_name}",
    )
    delete_search_document(
        db,
        family_id=family_id,
        entity_type="food",
        entity_id=food_id,
        delete_vector=True,
        user_id=actor_user_id,
    )


def check_ingredient_deletion(
    db: Session,
    *,
    family_id: str,
    ingredient_id: str,
) -> IngredientDeletionCheckOut:
    ingredient = db.scalar(
        select(Ingredient).where(Ingredient.family_id == family_id, Ingredient.id == ingredient_id)
    )
    if ingredient is None:
        raise EntityDeletionNotFoundError("Ingredient not found")

    batches = list(
        db.scalars(
            select(InventoryItem).where(
                InventoryItem.family_id == family_id,
                InventoryItem.target_type == InventoryTargetType.INGREDIENT.value,
                InventoryItem.ingredient_id == ingredient.id,
            )
        )
    )
    inventory_batch_count = len(batches)
    active_inventory_count = (
        sum(1 for item in batches if remaining_quantity(item) > 0)
        if tracks_quantity(ingredient)
        else 0
    )

    present_state = False
    if not tracks_quantity(ingredient):
        state = db.scalar(
            select(IngredientInventoryState).where(
                IngredientInventoryState.family_id == family_id,
                IngredientInventoryState.ingredient_id == ingredient.id,
            )
        )
        present_state = state is not None and state_is_physically_present(state)

    open_shopping_count = int(
        db.scalar(
            select(func.count(ShoppingListItem.id)).where(
                ShoppingListItem.family_id == family_id,
                ShoppingListItem.ingredient_id == ingredient.id,
                ShoppingListItem.done.is_(False),
            )
        )
        or 0
    )
    completed_shopping_count = int(
        db.scalar(
            select(func.count(ShoppingListItem.id)).where(
                ShoppingListItem.family_id == family_id,
                ShoppingListItem.ingredient_id == ingredient.id,
                ShoppingListItem.done.is_(True),
            )
        )
        or 0
    )
    recipe_count = int(
        db.scalar(
            select(func.count(func.distinct(RecipeIngredient.recipe_id)))
            .join(Recipe, Recipe.id == RecipeIngredient.recipe_id)
            .where(
                Recipe.family_id == family_id,
                RecipeIngredient.ingredient_id == ingredient.id,
            )
        )
        or 0
    )
    linked_food_count = int(
        db.scalar(
            select(func.count(Food.id)).where(
                Food.family_id == family_id,
                Food.linked_ingredient_id == ingredient.id,
            )
        )
        or 0
    )

    is_archived = ingredient.archived_at is not None
    has_active_blocker = active_inventory_count > 0 or present_state or open_shopping_count > 0
    has_history = recipe_count > 0 or linked_food_count > 0 or inventory_batch_count > 0
    can_hard_delete = not has_active_blocker and not has_history
    can_archive = (not is_archived) and (not has_active_blocker)

    if has_active_blocker:
        recommended_action = "blocked"
        parts: list[str] = []
        if active_inventory_count > 0:
            parts.append(f"{active_inventory_count} 批在库库存")
        if present_state:
            parts.append("在库状态")
        if open_shopping_count > 0:
            parts.append(f"{open_shopping_count} 条待购清单")
        reason = f"食材“{ingredient.name}”仍有{'、'.join(parts)}，请先处理后再删除或归档"
    elif can_hard_delete:
        recommended_action = "hard_delete"
        reason = None
    else:
        parts = []
        if recipe_count > 0:
            parts.append(f"{recipe_count} 道菜谱配料")
        if linked_food_count > 0:
            parts.append(f"{linked_food_count} 个关联食物")
        if inventory_batch_count > 0:
            parts.append(f"{inventory_batch_count} 条历史库存批次")
        joined = "、".join(parts) if parts else "历史记录"
        if is_archived:
            recommended_action = "blocked"
            reason = f"食材“{ingredient.name}”已归档隐藏，因仍被{joined}引用暂不可彻底删除"
        else:
            recommended_action = "archive"
            reason = f"食材“{ingredient.name}”仍被{joined}引用，建议改用归档隐藏"

    return IngredientDeletionCheckOut(
        can_hard_delete=can_hard_delete,
        can_archive=can_archive,
        is_archived=is_archived,
        active_blockers=IngredientActiveBlockersOut(
            active_inventory_count=active_inventory_count,
            present_state=present_state,
            open_shopping_count=open_shopping_count,
        ),
        history_references=IngredientHistoryReferencesOut(
            recipe_count=recipe_count,
            linked_food_count=linked_food_count,
            inventory_batch_count=inventory_batch_count,
            completed_shopping_count=completed_shopping_count,
        ),
        recommended_action=recommended_action,
        reason=reason,
    )


def delete_ingredient_with_guard(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    ingredient_id: str,
    expected_row_version: int,
) -> None:
    """Hard-delete an Ingredient after verifying no stock, shopping, recipe, or food refs. Never commits."""
    _reset_clean_read_snapshot(db)
    ingredient = db.scalar(
        select(Ingredient)
        .with_hint(Ingredient, "FORCE INDEX (PRIMARY)", "mysql")
        .where(Ingredient.family_id == family_id, Ingredient.id == ingredient_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if ingredient is None:
        raise EntityDeletionNotFoundError("Ingredient not found")

    require_expected_version(
        ingredient,
        expected_row_version,
        entity_type="ingredient",
        entity_id=ingredient.id,
    )

    # Canonical global lock order:
    # Ingredient -> Food -> IngredientInventoryState -> InventoryItem -> ShoppingListItem -> RecipeIngredient
    linked_food_id_stmt = select(Food.id).where(
        Food.family_id == family_id,
        Food.linked_ingredient_id == ingredient.id,
    )
    linked_food_fallback_stmt = (
        select(Food)
        .where(
            Food.family_id == family_id,
            Food.linked_ingredient_id == ingredient.id,
        )
        .order_by(Food.id.asc())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    linked_foods = [
        food_row
        for food_row in _lock_pk_rows_by_discovered_ids(
            db,
            model=Food,
            family_id=family_id,
            id_stmt=linked_food_id_stmt,
            fallback_stmt=linked_food_fallback_stmt,
        )
        if food_row.linked_ingredient_id == ingredient.id
    ]
    if linked_foods:
        raise EntityDeletionConflictError(
            "ingredient_in_use",
            f"食材“{ingredient.name}”已被食物关联，建议改用归档隐藏",
        )

    state = (
        None
        if tracks_quantity(ingredient)
        else db.scalar(
            select(IngredientInventoryState)
            .where(
                IngredientInventoryState.family_id == family_id,
                IngredientInventoryState.ingredient_id == ingredient.id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    if state is not None and state_is_physically_present(state):
        raise EntityDeletionConflictError(
            "ingredient_has_active_inventory",
            f"食材“{ingredient.name}”当前标记为在库，请先标记为没有后再删除",
        )

    batch_id_stmt = select(InventoryItem.id).where(
        InventoryItem.family_id == family_id,
        InventoryItem.target_type == InventoryTargetType.INGREDIENT.value,
        InventoryItem.ingredient_id == ingredient.id,
    )
    batch_fallback_stmt = (
        select(InventoryItem)
        .where(
            InventoryItem.family_id == family_id,
            InventoryItem.target_type == InventoryTargetType.INGREDIENT.value,
            InventoryItem.ingredient_id == ingredient.id,
        )
        .order_by(InventoryItem.id.asc())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    batches = [
        batch
        for batch in _lock_pk_rows_by_discovered_ids(
            db,
            model=InventoryItem,
            family_id=family_id,
            id_stmt=batch_id_stmt,
            fallback_stmt=batch_fallback_stmt,
        )
        if batch.ingredient_id == ingredient.id
    ]
    if tracks_quantity(ingredient) and any(remaining_quantity(batch) > 0 for batch in batches):
        raise EntityDeletionConflictError(
            "ingredient_has_active_inventory",
            f"食材“{ingredient.name}”仍有在库库存，请先用完或丢弃后再删除",
        )
    if batches:
        raise EntityDeletionConflictError(
            "ingredient_in_use",
            f"食材“{ingredient.name}”存在历史库存批次记录，建议改用归档隐藏",
            inventory_batch_count=len(batches),
        )

    shopping_id_stmt = select(ShoppingListItem.id).where(
        ShoppingListItem.family_id == family_id,
        ShoppingListItem.ingredient_id == ingredient.id,
    )
    shopping_fallback_stmt = (
        select(ShoppingListItem)
        .where(
            ShoppingListItem.family_id == family_id,
            ShoppingListItem.ingredient_id == ingredient.id,
        )
        .order_by(ShoppingListItem.id.asc())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    shopping_items = [
        item
        for item in _lock_pk_rows_by_discovered_ids(
            db,
            model=ShoppingListItem,
            family_id=family_id,
            id_stmt=shopping_id_stmt,
            fallback_stmt=shopping_fallback_stmt,
        )
        if item.ingredient_id == ingredient.id
    ]
    if any(not item.done for item in shopping_items):
        raise EntityDeletionConflictError(
            "ingredient_has_open_shopping",
            f"食材“{ingredient.name}”仍有未完成的待买清单项，请先完成或移除后再删除",
        )

    # Lock only RecipeIngredient rows by PK (never JOIN Recipe FOR UPDATE) to avoid
    # AB-BA deadlocks with update_recipe (Recipe FOR UPDATE -> Ingredient FOR SHARE).
    # Holding Ingredient FOR UPDATE already serializes recipe writers attaching this ingredient.
    recipe_ing_id_stmt = select(RecipeIngredient.id).where(
        RecipeIngredient.ingredient_id == ingredient.id,
    )
    probed_ri, probed_ri_ids = probe_committed_mysql_ids(db, recipe_ing_id_stmt)
    if probed_ri:
        candidate_ri_ids = sorted(
            {
                *(str(row_id) for row_id in db.scalars(recipe_ing_id_stmt) if row_id),
                *probed_ri_ids,
            }
        )
        locked_recipe_ingredients = (
            list(
                db.scalars(
                    select(RecipeIngredient)
                    .with_hint(RecipeIngredient, "FORCE INDEX (PRIMARY)", "mysql")
                    .where(RecipeIngredient.id.in_(candidate_ri_ids))
                    .order_by(RecipeIngredient.id.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            if candidate_ri_ids
            else []
        )
    else:
        locked_recipe_ingredients = list(
            db.scalars(
                select(RecipeIngredient)
                .where(RecipeIngredient.ingredient_id == ingredient.id)
                .order_by(RecipeIngredient.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
    has_recipe_ref = any(row.ingredient_id == ingredient.id for row in locked_recipe_ingredients)
    if has_recipe_ref:
        raise EntityDeletionConflictError(
            "ingredient_in_use",
            f"食材“{ingredient.name}”已被菜谱配料引用，建议改用归档隐藏",
        )

    for item in shopping_items:
        item.ingredient_id = None

    ingredient_name = ingredient.name
    _detach_entity_media_assets_locked(
        db,
        family_id=family_id,
        entity_type="ingredient",
        entity_id=ingredient.id,
    )
    db.flush()
    db.delete(ingredient)
    db.flush()

    log_activity(
        db,
        family_id=family_id,
        actor_id=actor_user_id,
        action=ActivityAction.DELETE,
        entity_type="Ingredient",
        entity_id=ingredient_id,
        summary=f"删除食材 {ingredient_name}",
    )
    delete_search_document(
        db,
        family_id=family_id,
        entity_type="ingredient",
        entity_id=ingredient_id,
        delete_vector=True,
        user_id=actor_user_id,
    )


def _actor_can_revert(
    created_by: str | None,
    *,
    actor_user_id: str | None,
    user_role: object | None,
) -> bool:
    if actor_user_id is None:
        return True
    role_value = user_role.value if hasattr(user_role, "value") else str(user_role or "")
    return created_by == actor_user_id or role_value == "owner"


def check_meal_log_deletion(
    db: Session,
    *,
    family_id: str,
    meal_log_id: str,
    actor_user_id: str | None = None,
    user_role: object | None = None,
    now: datetime | None = None,
) -> MealLogDeletionCheckOut:
    meal_log = db.scalar(
        select(MealLog)
        .where(MealLog.family_id == family_id, MealLog.id == meal_log_id)
        .options(selectinload(MealLog.food_entries))
    )
    if meal_log is None:
        raise EntityDeletionNotFoundError("餐食记录不存在或不属于当前家庭")

    current_now = _as_aware(now or utcnow())
    current_meal_version = int(meal_log.row_version)
    entry_ids = {entry.id for entry in meal_log.food_entries}

    linked_plan_count = int(
        db.scalar(
            select(func.count(FoodPlanItem.id)).where(
                FoodPlanItem.family_id == family_id,
                FoodPlanItem.meal_log_id == meal_log.id,
            )
        )
        or 0
    )
    cook_logs = list(
        db.scalars(
            select(RecipeCookLog)
            .where(
                RecipeCookLog.family_id == family_id,
                RecipeCookLog.meal_log_id == meal_log.id,
                RecipeCookLog.status != "reverted",
            )
            .order_by(RecipeCookLog.created_at.desc(), RecipeCookLog.id.desc())
        )
    )
    linked_cook_log_count = len(cook_logs)
    photo_count = int(
        db.scalar(
            select(func.count(MediaAsset.id)).where(
                MediaAsset.family_id == family_id,
                MediaAsset.entity_type == "meal_log",
                MediaAsset.entity_id == meal_log.id,
            )
        )
        or 0
    )

    revert_operation_id: str | None = None
    revert_kind: str | None = None
    revertible_until: datetime | None = None

    record_ops = list(
        db.scalars(
            select(MealLogRecordOperation)
            .where(
                MealLogRecordOperation.family_id == family_id,
                MealLogRecordOperation.meal_log_id == meal_log.id,
                MealLogRecordOperation.status == MealLogRecordStatus.APPLIED,
            )
            .order_by(MealLogRecordOperation.applied_at.desc(), MealLogRecordOperation.id.desc())
        )
    )
    for op in record_ops:
        if op.revertible_until is None or _as_aware(op.revertible_until) <= current_now:
            continue
        if not _actor_can_revert(op.created_by, actor_user_id=actor_user_id, user_role=user_role):
            continue
        saved_result = op.result_json if isinstance(op.result_json, dict) else {}
        saved_meal = saved_result.get("meal_log") if isinstance(saved_result.get("meal_log"), dict) else None
        if saved_meal is not None and saved_meal.get("row_version") is not None:
            if int(saved_meal["row_version"]) != current_meal_version:
                continue
        revert_operation_id = op.id
        revert_kind = "meal_record"
        revertible_until = op.revertible_until
        break

    if revert_operation_id is None:
        for cook_log in cook_logs:
            if (
                cook_log.status != "applied"
                or cook_log.revertible_until is None
                or _as_aware(cook_log.revertible_until) <= current_now
            ):
                continue
            if not _actor_can_revert(cook_log.created_by, actor_user_id=actor_user_id, user_role=user_role):
                continue
            target_kind = str(cook_log.meal_log_target_kind or "").strip()
            if target_kind not in {"new", "existing"} or not cook_log.created_meal_entry_id:
                continue
            if cook_log.created_meal_entry_id not in entry_ids:
                continue
            if target_kind == "new" and len(entry_ids) != 1:
                continue
            envelope = cook_log.completion_result_json
            refs = envelope.get("post_state_refs") if isinstance(envelope, dict) else None
            if not isinstance(refs, dict) or refs.get("meal_log_row_version") is None:
                continue
            if int(refs["meal_log_row_version"]) != current_meal_version:
                continue
            revert_operation_id = cook_log.id
            revert_kind = "recipe_cook"
            revertible_until = cook_log.revertible_until
            break

    return MealLogDeletionCheckOut(
        can_delete=True,
        has_active_revert_operation=revert_operation_id is not None,
        revert_operation_id=revert_operation_id,
        revert_kind=revert_kind,  # type: ignore[arg-type]
        revertible_until=revertible_until,
        linked_plan_count=linked_plan_count,
        linked_cook_log_count=linked_cook_log_count,
        photo_count=photo_count,
        food_count=len(meal_log.food_entries),
    )


def delete_meal_log_with_guard(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    meal_log_id: str,
    expected_row_version: int,
) -> None:
    """Hard-delete a MealLog, reset linked FoodPlanItems to planned, detach RecipeCookLogs & media. Never commits."""
    _reset_clean_read_snapshot(db)

    # Discover linked plan food IDs unlocked so Food locks precede MealLog lock in global order.
    plan_food_ids = [
        str(fid)
        for fid in db.scalars(
            select(FoodPlanItem.food_id).where(
                FoodPlanItem.family_id == family_id,
                FoodPlanItem.meal_log_id == meal_log_id,
            )
        )
        if fid
    ]
    # Canonical global lock order: Food -> MealLog -> MealLogFood -> FoodPlanItem -> RecipeCookLog -> MediaAsset
    try:
        locked = lock_meal_log_write_targets(
            db,
            family_id=family_id,
            meal_log_id=meal_log_id,
            additional_food_ids=plan_food_ids,
        )
    except InventoryTargetNotFoundError as exc:
        raise MealLogConflictError(
            MEAL_LOG_TARGETS_CHANGED_CODE,
            MEAL_LOG_TARGETS_CHANGED_MESSAGE,
            recovery_hint=MEAL_LOG_STALE_RECOVERY_HINT,
        ) from exc
    meal_log = locked.meal_log
    require_meal_log_version(meal_log, expected_row_version)

    entries = lock_meal_log_entries_by_pk(db, meal_log_id=meal_log.id)
    food_names = [
        locked.foods_by_id[entry.food_id].name
        for entry in entries
        if entry.food_id in locked.foods_by_id
    ]

    plan_id_stmt = select(FoodPlanItem.id).where(
        FoodPlanItem.family_id == family_id,
        FoodPlanItem.meal_log_id == meal_log.id,
    )
    plan_fallback_stmt = (
        select(FoodPlanItem)
        .where(
            FoodPlanItem.family_id == family_id,
            FoodPlanItem.meal_log_id == meal_log.id,
        )
        .order_by(FoodPlanItem.id.asc())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    linked_plans = [
        plan
        for plan in _lock_pk_rows_by_discovered_ids(
            db,
            model=FoodPlanItem,
            family_id=family_id,
            id_stmt=plan_id_stmt,
            fallback_stmt=plan_fallback_stmt,
        )
        if plan.meal_log_id == meal_log.id
    ]

    # Re-verify every linked plan's Food was locked in parent-first order.
    if any(plan.food_id not in locked.foods_by_id for plan in linked_plans):
        raise MealLogConflictError(
            MEAL_LOG_TARGETS_CHANGED_CODE,
            MEAL_LOG_TARGETS_CHANGED_MESSAGE,
            recovery_hint=MEAL_LOG_STALE_RECOVERY_HINT,
        )

    # Restore linked plans to "planned" only when the Food is active and the
    # (plan_date, meal_type, food_id) slot has no other "planned" item (OPEN-001).
    # Otherwise detach safely as "skipped" so deleting a meal never violates
    # archived-food or slot-uniqueness invariants.
    plan_target_statuses: dict[str, str] = {}
    seen_planned_slots: set[tuple[date, MealType, str]] = set()
    for plan in linked_plans:
        plan_food = locked.foods_by_id[plan.food_id]
        meal_type_enum = (
            plan.meal_type
            if isinstance(plan.meal_type, MealType)
            else MealType(str(plan.meal_type))
        )
        slot_key = (plan.plan_date, meal_type_enum, plan.food_id)
        if plan_food.archived_at is not None or slot_key in seen_planned_slots:
            plan_target_statuses[plan.id] = "skipped"
            continue
        try:
            duplicate_id = _find_duplicate_planned_item_id(
                db,
                family_id=family_id,
                plan_date=plan.plan_date,
                meal_type=meal_type_enum,
                food_id=plan.food_id,
                exclude_item_id=plan.id,
                fresh_snapshot_after_food_lock=False,
            )
        except FoodPlanConflict as exc:
            raise MealLogConflictError(
                MEAL_LOG_TARGETS_CHANGED_CODE,
                MEAL_LOG_TARGETS_CHANGED_MESSAGE,
                recovery_hint=MEAL_LOG_STALE_RECOVERY_HINT,
            ) from exc
        if duplicate_id is not None:
            plan_target_statuses[plan.id] = "skipped"
        else:
            plan_target_statuses[plan.id] = "planned"
            seen_planned_slots.add(slot_key)

    cook_id_stmt = select(RecipeCookLog.id).where(
        RecipeCookLog.family_id == family_id,
        RecipeCookLog.meal_log_id == meal_log.id,
    )
    cook_fallback_stmt = (
        select(RecipeCookLog)
        .where(
            RecipeCookLog.family_id == family_id,
            RecipeCookLog.meal_log_id == meal_log.id,
        )
        .order_by(RecipeCookLog.id.asc())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    linked_cook_logs = [
        cook
        for cook in _lock_pk_rows_by_discovered_ids(
            db,
            model=RecipeCookLog,
            family_id=family_id,
            id_stmt=cook_id_stmt,
            fallback_stmt=cook_fallback_stmt,
        )
        if cook.meal_log_id == meal_log.id
    ]

    now = utcnow()
    for plan in linked_plans:
        plan.meal_log_id = None
        plan.completed_at = None
        plan.status = plan_target_statuses.get(plan.id, "skipped")
        plan.updated_by = actor_user_id
        plan.updated_at = now

    for cook_log in linked_cook_logs:
        cook_log.meal_log_id = None
        cook_log.created_meal_entry_id = None
        cook_log.revertible_until = None
        cook_log.updated_by = actor_user_id
        cook_log.updated_at = now

    meal_date_str = meal_log.date.isoformat()
    meal_type_val = meal_log.meal_type.value if hasattr(meal_log.meal_type, "value") else str(meal_log.meal_type)
    meal_label = MEAL_TYPE_LABELS.get(meal_type_val, meal_type_val)

    _detach_entity_media_assets_locked(
        db,
        family_id=family_id,
        entity_type="meal_log",
        entity_id=meal_log.id,
    )
    db.flush()

    db.delete(meal_log)
    db.flush()

    for plan in linked_plans:
        plan_food = locked.foods_by_id.get(plan.food_id)
        target_name = plan_food.name if plan_food is not None else "食物"
        enqueue_search_index_job(
            db,
            family_id=family_id,
            user_id=actor_user_id,
            entity_type="meal_plan",
            entity_id=plan.id,
            target_name=target_name,
        )

    names_preview = "、".join(food_names[:3])
    if len(food_names) > 3:
        names_preview = f"{names_preview}等{len(food_names)}道"
    summary = (
        f"删除 {meal_date_str} {meal_label} 记录（{names_preview}）"
        if names_preview
        else f"删除 {meal_date_str} {meal_label} 记录"
    )
    log_activity(
        db,
        family_id=family_id,
        actor_id=actor_user_id,
        action=ActivityAction.DELETE,
        entity_type="MealLog",
        entity_id=meal_log_id,
        summary=summary,
    )
