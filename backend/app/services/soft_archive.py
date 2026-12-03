from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import ActivityAction, InventoryTargetType
from app.core.utils import utcnow
from app.models.domain import (
    Food,
    FoodPlanItem,
    Ingredient,
    IngredientInventoryState,
    InventoryItem,
    Recipe,
    ShoppingListItem,
)
from app.services.activity import log_activity
from app.services.food_inventory import lock_food_inventory_batches
from app.services.ingredient_inventory_state import state_is_physically_present
from app.services.inventory_operation_locking import probe_committed_mysql_ids
from app.services.inventory_usage import remaining_quantity, tracks_quantity
from app.services.inventory_versions import require_expected_version
from app.services.recipe_versions import require_expected_recipe_version
from app.services.search.indexing import delete_search_document
from app.services.search.jobs import (
    clear_search_document_deletion_fence,
    enqueue_search_index_job,
)


class SoftArchiveNotFoundError(LookupError):
    """Raised when the target Food/Ingredient/Recipe does not exist in the family."""


class SoftArchiveConflictError(ValueError):
    """Raised when archiving or restoring violates domain preconditions."""

    def __init__(self, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra


def soft_archive_conflict_detail(exc: SoftArchiveConflictError) -> dict[str, Any]:
    return {
        "code": exc.code,
        "message": exc.message,
        **exc.extra,
    }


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


def _lock_open_shopping_items_for_ingredient(
    db: Session,
    *,
    family_id: str,
    ingredient_id: str,
) -> list[ShoppingListItem]:
    id_stmt = select(ShoppingListItem.id).where(
        ShoppingListItem.family_id == family_id,
        ShoppingListItem.ingredient_id == ingredient_id,
        ShoppingListItem.done.is_(False),
    )
    fallback_stmt = (
        select(ShoppingListItem)
        .where(
            ShoppingListItem.family_id == family_id,
            ShoppingListItem.ingredient_id == ingredient_id,
            ShoppingListItem.done.is_(False),
        )
        .order_by(ShoppingListItem.id.asc())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    rows = _lock_pk_rows_by_discovered_ids(
        db,
        model=ShoppingListItem,
        family_id=family_id,
        id_stmt=id_stmt,
        fallback_stmt=fallback_stmt,
    )
    return [row for row in rows if row.ingredient_id == ingredient_id and not row.done]


def _lock_open_shopping_items_for_foods(
    db: Session,
    *,
    family_id: str,
    food_ids: list[str],
) -> list[ShoppingListItem]:
    if not food_ids:
        return []
    id_stmt = select(ShoppingListItem.id).where(
        ShoppingListItem.family_id == family_id,
        ShoppingListItem.food_id.in_(food_ids),
        ShoppingListItem.done.is_(False),
    )
    fallback_stmt = (
        select(ShoppingListItem)
        .where(
            ShoppingListItem.family_id == family_id,
            ShoppingListItem.food_id.in_(food_ids),
            ShoppingListItem.done.is_(False),
        )
        .order_by(ShoppingListItem.id.asc())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    food_id_set = set(food_ids)
    rows = _lock_pk_rows_by_discovered_ids(
        db,
        model=ShoppingListItem,
        family_id=family_id,
        id_stmt=id_stmt,
        fallback_stmt=fallback_stmt,
    )
    return [row for row in rows if row.food_id in food_id_set and not row.done]


def _lock_planned_items_for_foods(
    db: Session,
    *,
    family_id: str,
    food_ids: list[str],
) -> list[FoodPlanItem]:
    if not food_ids:
        return []
    id_stmt = select(FoodPlanItem.id).where(
        FoodPlanItem.family_id == family_id,
        FoodPlanItem.food_id.in_(food_ids),
        FoodPlanItem.status == "planned",
    )
    fallback_stmt = (
        select(FoodPlanItem)
        .where(
            FoodPlanItem.family_id == family_id,
            FoodPlanItem.food_id.in_(food_ids),
            FoodPlanItem.status == "planned",
        )
        .order_by(FoodPlanItem.id.asc())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    food_id_set = set(food_ids)
    rows = _lock_pk_rows_by_discovered_ids(
        db,
        model=FoodPlanItem,
        family_id=family_id,
        id_stmt=id_stmt,
        fallback_stmt=fallback_stmt,
    )
    return [row for row in rows if row.food_id in food_id_set and row.status == "planned"]


def archive_ingredient(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    ingredient_id: str,
    expected_row_version: int,
) -> Ingredient:
    """Archive an Ingredient after verifying no active stock or open shopping items. Never commits."""
    _reset_clean_read_snapshot(db)
    ingredient = db.scalar(
        select(Ingredient)
        .with_hint(Ingredient, "FORCE INDEX (PRIMARY)", "mysql")
        .where(Ingredient.family_id == family_id, Ingredient.id == ingredient_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if ingredient is None:
        raise SoftArchiveNotFoundError("Ingredient not found")

    require_expected_version(
        ingredient,
        expected_row_version,
        entity_type="ingredient",
        entity_id=ingredient.id,
    )
    if ingredient.archived_at is not None:
        raise SoftArchiveConflictError("already_archived", f"食材“{ingredient.name}”已归档")

    # Lock in canonical order: Ingredient -> IngredientInventoryState -> InventoryItem -> ShoppingListItem
    # Skip IngredientInventoryState locking for TRACK_QUANTITY ingredients to avoid an empty-range gap lock on MySQL.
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
    batches = _lock_pk_rows_by_discovered_ids(
        db,
        model=InventoryItem,
        family_id=family_id,
        id_stmt=batch_id_stmt,
        fallback_stmt=batch_fallback_stmt,
    )
    if tracks_quantity(ingredient):
        if any(
            batch.ingredient_id == ingredient.id and remaining_quantity(batch) > 0
            for batch in batches
        ):
            raise SoftArchiveConflictError(
                "ingredient_has_active_inventory",
                f"食材“{ingredient.name}”仍有在库库存，请先用完或处理后再归档",
            )
    elif state is not None and state_is_physically_present(state):
        raise SoftArchiveConflictError(
            "ingredient_has_active_inventory",
            f"食材“{ingredient.name}”当前标记为在库，请先标记为没有后再归档",
        )

    open_shopping = _lock_open_shopping_items_for_ingredient(
        db,
        family_id=family_id,
        ingredient_id=ingredient.id,
    )
    if open_shopping:
        raise SoftArchiveConflictError(
            "ingredient_has_open_shopping",
            f"食材“{ingredient.name}”仍有未完成的待买清单项，请先完成或移除后再归档",
        )

    now = utcnow()
    ingredient.archived_at = now
    ingredient.updated_by = actor_user_id
    ingredient.updated_at = now
    db.flush()

    log_activity(
        db,
        family_id=family_id,
        actor_id=actor_user_id,
        action=ActivityAction.ARCHIVE,
        entity_type="Ingredient",
        entity_id=ingredient.id,
        summary=f"归档食材 {ingredient.name}",
    )
    delete_search_document(
        db,
        family_id=family_id,
        entity_type="ingredient",
        entity_id=ingredient.id,
        delete_vector=True,
        user_id=actor_user_id,
    )
    return ingredient


def restore_ingredient(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    ingredient_id: str,
    expected_row_version: int,
) -> Ingredient:
    """Restore a soft-archived Ingredient and enqueue search re-indexing. Never commits."""
    _reset_clean_read_snapshot(db)
    ingredient = db.scalar(
        select(Ingredient)
        .with_hint(Ingredient, "FORCE INDEX (PRIMARY)", "mysql")
        .where(Ingredient.family_id == family_id, Ingredient.id == ingredient_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if ingredient is None:
        raise SoftArchiveNotFoundError("Ingredient not found")

    require_expected_version(
        ingredient,
        expected_row_version,
        entity_type="ingredient",
        entity_id=ingredient.id,
    )
    if ingredient.archived_at is None:
        raise SoftArchiveConflictError("not_archived", f"食材“{ingredient.name}”当前未归档")

    now = utcnow()
    ingredient.archived_at = None
    ingredient.updated_by = actor_user_id
    ingredient.updated_at = now
    db.flush()

    log_activity(
        db,
        family_id=family_id,
        actor_id=actor_user_id,
        action=ActivityAction.UPDATE,
        entity_type="Ingredient",
        entity_id=ingredient.id,
        summary=f"恢复食材 {ingredient.name}",
    )
    if not clear_search_document_deletion_fence(
        db,
        family_id=family_id,
        entity_type="ingredient",
        entity_id=ingredient.id,
    ):
        enqueue_search_index_job(
            db,
            family_id=family_id,
            user_id=actor_user_id,
            entity_type="ingredient",
            entity_id=ingredient.id,
            target_name=ingredient.name,
        )
    return ingredient


def archive_food(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    food_id: str,
    expected_row_version: int,
) -> Food:
    """Archive a non-synced Food after verifying no active stock, shopping, or plans. Never commits."""
    _reset_clean_read_snapshot(db)
    food = db.scalar(
        select(Food)
        .with_hint(Food, "FORCE INDEX (PRIMARY)", "mysql")
        .where(Food.family_id == family_id, Food.id == food_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if food is None:
        raise SoftArchiveNotFoundError("Food not found")

    require_expected_version(
        food,
        expected_row_version,
        entity_type="food",
        entity_id=food.id,
    )
    if food.recipe_id is not None:
        raise SoftArchiveConflictError(
            "synced_food_managed_by_recipe",
            "家常菜与菜谱联动管理，请前往对应菜谱详情页归档或恢复",
            recipe_id=food.recipe_id,
        )
    if food.archived_at is not None:
        raise SoftArchiveConflictError("already_archived", f"食物“{food.name}”已归档")

    # Lock in canonical order: Food -> InventoryItem -> ShoppingListItem -> FoodPlanItem
    batches = lock_food_inventory_batches(db, family_id=family_id, food_ids=[food.id])
    if any(remaining_quantity(batch) > 0 for batch in batches):
        raise SoftArchiveConflictError(
            "food_has_active_inventory",
            f"食物“{food.name}”仍有在库库存，请先用完或处理后再归档",
        )
    open_shopping = _lock_open_shopping_items_for_foods(db, family_id=family_id, food_ids=[food.id])
    if open_shopping:
        raise SoftArchiveConflictError(
            "food_has_open_shopping",
            f"食物“{food.name}”仍有未完成的待买清单项，请先完成或移除后再归档",
        )
    planned_items = _lock_planned_items_for_foods(db, family_id=family_id, food_ids=[food.id])
    if planned_items:
        raise SoftArchiveConflictError(
            "food_has_planned_items",
            f"食物“{food.name}”仍有未完成的菜单计划，请先完成或移除后再归档",
        )

    now = utcnow()
    food.archived_at = now
    food.updated_by = actor_user_id
    food.updated_at = now
    db.flush()

    log_activity(
        db,
        family_id=family_id,
        actor_id=actor_user_id,
        action=ActivityAction.ARCHIVE,
        entity_type="Food",
        entity_id=food.id,
        summary=f"归档食物 {food.name}",
    )
    delete_search_document(
        db,
        family_id=family_id,
        entity_type="food",
        entity_id=food.id,
        delete_vector=True,
        user_id=actor_user_id,
    )
    return food


def restore_food(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    food_id: str,
    expected_row_version: int,
) -> Food:
    """Restore a soft-archived non-synced Food and enqueue search re-indexing. Never commits."""
    _reset_clean_read_snapshot(db)
    food = db.scalar(
        select(Food)
        .with_hint(Food, "FORCE INDEX (PRIMARY)", "mysql")
        .where(Food.family_id == family_id, Food.id == food_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if food is None:
        raise SoftArchiveNotFoundError("Food not found")

    require_expected_version(
        food,
        expected_row_version,
        entity_type="food",
        entity_id=food.id,
    )
    if food.recipe_id is not None:
        raise SoftArchiveConflictError(
            "synced_food_managed_by_recipe",
            "家常菜与菜谱联动管理，请前往对应菜谱详情页归档或恢复",
            recipe_id=food.recipe_id,
        )
    if food.archived_at is None:
        raise SoftArchiveConflictError("not_archived", f"食物“{food.name}”当前未归档")

    now = utcnow()
    food.archived_at = None
    food.updated_by = actor_user_id
    food.updated_at = now
    db.flush()

    log_activity(
        db,
        family_id=family_id,
        actor_id=actor_user_id,
        action=ActivityAction.UPDATE,
        entity_type="Food",
        entity_id=food.id,
        summary=f"恢复食物 {food.name}",
    )
    if not clear_search_document_deletion_fence(
        db,
        family_id=family_id,
        entity_type="food",
        entity_id=food.id,
    ):
        enqueue_search_index_job(
            db,
            family_id=family_id,
            user_id=actor_user_id,
            entity_type="food",
            entity_id=food.id,
            target_name=food.name,
        )
    return food


def _lock_recipe_and_linked_foods(
    db: Session,
    *,
    family_id: str,
    recipe_id: str,
    expected_row_version: int,
) -> tuple[Recipe, list[Food]]:
    # Canonical lock order: Recipe -> Food
    recipe = db.scalar(
        select(Recipe)
        .with_hint(Recipe, "FORCE INDEX (PRIMARY)", "mysql")
        .where(Recipe.family_id == family_id, Recipe.id == recipe_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if recipe is None:
        raise SoftArchiveNotFoundError("Recipe not found")
    require_expected_recipe_version(recipe, expected_row_version)

    linked_food_id_stmt = select(Food.id).where(
        Food.family_id == family_id,
        Food.recipe_id == recipe.id,
    )
    linked_food_fallback = (
        select(Food)
        .where(Food.family_id == family_id, Food.recipe_id == recipe.id)
        .order_by(Food.id.asc())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    locked_foods = _lock_pk_rows_by_discovered_ids(
        db,
        model=Food,
        family_id=family_id,
        id_stmt=linked_food_id_stmt,
        fallback_stmt=linked_food_fallback,
    )
    linked_foods = [food for food in locked_foods if food.recipe_id == recipe.id]
    return recipe, linked_foods


def archive_recipe(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    recipe_id: str,
    expected_row_version: int,
) -> Recipe:
    """Archive a Recipe and atomically archive its exclusive synced selfMade Food. Never commits."""
    _reset_clean_read_snapshot(db)
    recipe, linked_foods = _lock_recipe_and_linked_foods(
        db,
        family_id=family_id,
        recipe_id=recipe_id,
        expected_row_version=expected_row_version,
    )
    if recipe.archived_at is not None:
        raise SoftArchiveConflictError("already_archived", f"菜谱“{recipe.title}”已归档")

    linked_food_ids = [food.id for food in linked_foods]
    if linked_food_ids:
        # Lock order: Recipe -> Food -> InventoryItem -> ShoppingListItem -> FoodPlanItem
        batches = lock_food_inventory_batches(db, family_id=family_id, food_ids=linked_food_ids)
        if any(remaining_quantity(batch) > 0 for batch in batches):
            raise SoftArchiveConflictError(
                "recipe_has_active_inventory",
                f"菜谱“{recipe.title}”对应的食物仍有在库库存，请先用完或处理后再归档",
            )
        open_shopping = _lock_open_shopping_items_for_foods(
            db,
            family_id=family_id,
            food_ids=linked_food_ids,
        )
        if open_shopping:
            raise SoftArchiveConflictError(
                "recipe_has_open_shopping",
                f"菜谱“{recipe.title}”对应的食物仍有未完成的待买清单项，请先完成或移除后再归档",
            )
        planned_items = _lock_planned_items_for_foods(
            db,
            family_id=family_id,
            food_ids=linked_food_ids,
        )
        if planned_items:
            raise SoftArchiveConflictError(
                "recipe_has_planned_items",
                f"菜谱“{recipe.title}”仍有未完成的菜单计划，请先完成或移除后再归档",
            )

    now = utcnow()
    recipe.archived_at = now
    recipe.updated_by = actor_user_id
    recipe.updated_at = now
    for food in linked_foods:
        food.archived_at = now
        food.updated_by = actor_user_id
        food.updated_at = now
    db.flush()

    log_activity(
        db,
        family_id=family_id,
        actor_id=actor_user_id,
        action=ActivityAction.ARCHIVE,
        entity_type="Recipe",
        entity_id=recipe.id,
        summary=f"归档菜谱 {recipe.title}",
    )
    delete_search_document(
        db,
        family_id=family_id,
        entity_type="recipe",
        entity_id=recipe.id,
        delete_vector=True,
        user_id=actor_user_id,
    )
    for food in linked_foods:
        delete_search_document(
            db,
            family_id=family_id,
            entity_type="food",
            entity_id=food.id,
            delete_vector=True,
            user_id=actor_user_id,
        )
    return recipe


def restore_recipe(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    recipe_id: str,
    expected_row_version: int,
) -> Recipe:
    """Restore a soft-archived Recipe and its synced selfMade Food, re-enqueueing search. Never commits."""
    _reset_clean_read_snapshot(db)
    recipe, linked_foods = _lock_recipe_and_linked_foods(
        db,
        family_id=family_id,
        recipe_id=recipe_id,
        expected_row_version=expected_row_version,
    )
    if recipe.archived_at is None:
        raise SoftArchiveConflictError("not_archived", f"菜谱“{recipe.title}”当前未归档")

    now = utcnow()
    recipe.archived_at = None
    recipe.updated_by = actor_user_id
    recipe.updated_at = now
    for food in linked_foods:
        food.archived_at = None
        food.updated_by = actor_user_id
        food.updated_at = now
    db.flush()

    log_activity(
        db,
        family_id=family_id,
        actor_id=actor_user_id,
        action=ActivityAction.UPDATE,
        entity_type="Recipe",
        entity_id=recipe.id,
        summary=f"恢复菜谱 {recipe.title}",
    )
    if not clear_search_document_deletion_fence(
        db,
        family_id=family_id,
        entity_type="recipe",
        entity_id=recipe.id,
    ):
        enqueue_search_index_job(
            db,
            family_id=family_id,
            user_id=actor_user_id,
            entity_type="recipe",
            entity_id=recipe.id,
            target_name=recipe.title,
        )
    for food in linked_foods:
        if not clear_search_document_deletion_fence(
            db,
            family_id=family_id,
            entity_type="food",
            entity_id=food.id,
        ):
            enqueue_search_index_job(
                db,
                family_id=family_id,
                user_id=actor_user_id,
                entity_type="food",
                entity_id=food.id,
                target_name=food.name,
            )
    return recipe
