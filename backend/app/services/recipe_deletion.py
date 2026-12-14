from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import ActivityAction, InventoryTargetType
from app.models.domain import (
    Food,
    FoodPlanItem,
    InventoryItem,
    MealLogFood,
    Recipe,
    RecipeCookLog,
    ShoppingListItem,
)
from app.services.activity import log_activity
from app.services.food_inventory import lock_food_inventory_batches
from app.services.inventory_operation_locking import probe_committed_mysql_ids
from app.services.inventory_usage import remaining_quantity
from app.services.media import replace_media_assets
from app.services.recipe_versions import require_expected_recipe_version
from app.services.search.indexing import delete_search_document


class RecipeHasHistoryError(ValueError):
    def __init__(
        self,
        message: str = "这份做法已有菜单或餐食历史，暂时不能删除",
        *,
        code: str = "recipe_has_history",
    ) -> None:
        super().__init__(message)
        self.code = code


class FoodHasHistoryError(ValueError):
    code = "food_has_history"

    def __init__(self, message: str = "该食物已有菜单或餐食历史，暂时不能删除") -> None:
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class LockedRecipeDeletionTarget:
    recipe: Recipe
    foods_by_id: dict[str, Food]


def recipe_has_history_detail(exc: RecipeHasHistoryError) -> dict[str, str]:
    return {
        "code": exc.code,
        "message": str(exc),
    }


def food_has_history(db: Session, *, food_id: str) -> bool:
    """Return True when a food is referenced by meal logs, plans, or cook logs."""
    has_meal = (
        db.scalar(select(MealLogFood.id).where(MealLogFood.food_id == food_id).limit(1).with_for_update()) is not None
    )
    if has_meal:
        return True
    has_plan = (
        db.scalar(select(FoodPlanItem.id).where(FoodPlanItem.food_id == food_id).limit(1).with_for_update()) is not None
    )
    if has_plan:
        return True
    # Cook logs are recipe-scoped; foods created by cook completion may still be
    # referenced only via meal_log/plan, which are covered above.
    return False


def food_has_active_inventory(db: Session, *, food_id: str, family_id: str | None = None) -> bool:
    """Return True when a food still has active (remaining > 0) InventoryItem batches."""
    from app.services.food_inventory import lock_food_inventory_batches
    from app.services.inventory_usage import remaining_quantity

    resolved_family_id = family_id
    if resolved_family_id is None:
        resolved_family_id = db.scalar(select(Food.family_id).where(Food.id == food_id))
    if resolved_family_id is not None:
        batches = lock_food_inventory_batches(
            db,
            family_id=resolved_family_id,
            food_ids=[food_id],
        )
        if batches:
            return any(remaining_quantity(item) > 0 for item in batches)
    return False


def assert_food_deletable(db: Session, *, food_id: str, family_id: str | None = None) -> None:
    """Raise FoodHasHistoryError when deleting would cascade-destroy history or active stock.

    Checks InventoryItem BEFORE MealLogFood/FoodPlanItem to obey global lock order
    (Food -> InventoryItem -> MealLog -> FoodPlanItem).
    """
    if food_has_active_inventory(db, food_id=food_id, family_id=family_id):
        raise FoodHasHistoryError("该食物仍有在库库存批次，暂时不能删除")
    if food_has_history(db, food_id=food_id):
        raise FoodHasHistoryError()


def lock_recipe_deletion_target(
    db: Session,
    *,
    family_id: str,
    recipe_id: str,
    expected_row_version: int | None = None,
) -> LockedRecipeDeletionTarget:
    recipe = db.scalar(
        select(Recipe)
        .where(Recipe.family_id == family_id, Recipe.id == recipe_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if recipe is None:
        raise LookupError("Recipe not found")
    if expected_row_version is not None:
        require_expected_recipe_version(recipe, expected_row_version)

    # Recipe PK is locked FOR UPDATE, serializing ensure_food_for_recipe writers for
    # this recipe. Discover linked Food IDs across both the session and committed MySQL
    # state (avoiding stale selectinload snapshots and gap locks on uq_foods_recipe_id),
    # then lock those Food rows strictly by primary key.
    linked_food_ids_stmt = select(Food.id).where(
        Food.family_id == family_id,
        Food.recipe_id == recipe.id,
    )
    probed, probed_food_ids = probe_committed_mysql_ids(db, linked_food_ids_stmt)
    if probed:
        candidate_food_ids = sorted(
            {
                *(str(food_id) for food_id in db.scalars(linked_food_ids_stmt) if food_id),
                *probed_food_ids,
            }
        )
        locked_foods = (
            list(
                db.scalars(
                    select(Food)
                    .where(Food.family_id == family_id, Food.id.in_(candidate_food_ids))
                    .order_by(Food.id.asc())
                    .execution_options(populate_existing=True)
                    .with_for_update()
                )
            )
            if candidate_food_ids
            else []
        )
    else:
        locked_foods = list(
            db.scalars(
                select(Food)
                .where(Food.family_id == family_id, Food.recipe_id == recipe.id)
                .order_by(Food.id.asc())
                .execution_options(populate_existing=True)
                .with_for_update()
            )
        )
    foods_by_id = {food.id: food for food in locked_foods if food.recipe_id == recipe.id}
    food_ids = sorted(foods_by_id.keys())

    # The caller may already have a REPEATABLE READ snapshot from before a
    # competing writer committed. After Recipe -> Food parent locks, enforce
    # InventoryItem -> ShoppingListItem -> MealLogFood -> FoodPlanItem -> RecipeCookLog
    # in canonical global lock order so deleting a recipe cannot cascade away
    # active stock, open shopping items, or newly committed history.
    if food_ids:
        batches = lock_food_inventory_batches(
            db,
            family_id=family_id,
            food_ids=food_ids,
        )
        if any(remaining_quantity(batch) > 0 for batch in batches):
            raise RecipeHasHistoryError(
                "这份做法对应的食物仍有在库库存，请先用完或丢弃后再删除",
                code="recipe_has_active_inventory",
            )
        if batches:
            raise RecipeHasHistoryError(
                "这份做法对应的食物已有历史库存批次记录，建议改用归档隐藏",
                code="recipe_has_history",
            )

        shopping_id_stmt = select(ShoppingListItem.id).where(
            ShoppingListItem.family_id == family_id,
            ShoppingListItem.food_id.in_(food_ids),
        )
        probed_shop, probed_shop_ids = probe_committed_mysql_ids(db, shopping_id_stmt)
        if probed_shop:
            candidate_shop_ids = sorted(
                {
                    *(str(shop_id) for shop_id in db.scalars(shopping_id_stmt) if shop_id),
                    *probed_shop_ids,
                }
            )
            locked_shopping = (
                list(
                    db.scalars(
                        select(ShoppingListItem)
                        .with_hint(ShoppingListItem, "FORCE INDEX (PRIMARY)", "mysql")
                        .where(
                            ShoppingListItem.family_id == family_id,
                            ShoppingListItem.id.in_(candidate_shop_ids),
                        )
                        .order_by(ShoppingListItem.id.asc())
                        .execution_options(populate_existing=True)
                        .with_for_update()
                    )
                )
                if candidate_shop_ids
                else []
            )
        else:
            locked_shopping = list(
                db.scalars(
                    select(ShoppingListItem)
                    .where(
                        ShoppingListItem.family_id == family_id,
                        ShoppingListItem.food_id.in_(food_ids),
                    )
                    .order_by(ShoppingListItem.id.asc())
                    .execution_options(populate_existing=True)
                    .with_for_update()
                )
            )
        food_id_set = set(food_ids)
        relevant_shopping = [item for item in locked_shopping if item.food_id in food_id_set]
        if any(not item.done for item in relevant_shopping):
            raise RecipeHasHistoryError(
                "这份做法对应的食物仍有未完成的待买清单项，请先完成或移除后再删除",
                code="recipe_has_open_shopping",
            )
    else:
        relevant_shopping = []

    has_meal = bool(food_ids) and (
        db.scalar(select(MealLogFood.id).where(MealLogFood.food_id.in_(food_ids)).limit(1).with_for_update()) is not None
    )
    has_plan = bool(food_ids) and (
        db.scalar(select(FoodPlanItem.id).where(FoodPlanItem.food_id.in_(food_ids)).limit(1).with_for_update())
        is not None
    )
    has_cook = (
        db.scalar(
            select(RecipeCookLog.id)
            .where(
                RecipeCookLog.recipe_id == recipe.id,
                RecipeCookLog.status != "reverted",
            )
            .limit(1)
            .with_for_update()
        )
        is not None
    )
    if has_cook or has_meal or has_plan:
        raise RecipeHasHistoryError()

    for item in relevant_shopping:
        item.food_id = None

    return LockedRecipeDeletionTarget(recipe=recipe, foods_by_id=foods_by_id)


def delete_recipe_with_guard(
    db: Session,
    *,
    family_id: str,
    actor_id: str,
    recipe_id: str,
    expected_row_version: int | None = None,
    activity_summary: str | None = None,
) -> LockedRecipeDeletionTarget:
    """Lock Recipe→Food parents, recheck version/history refs, then delete media/search/entities.

    Commit ownership stays with the REST/AI transaction boundary.
    """
    locked = lock_recipe_deletion_target(
        db,
        family_id=family_id,
        recipe_id=recipe_id,
        expected_row_version=expected_row_version,
    )
    recipe = locked.recipe
    title = recipe.title
    food_ids = list(locked.foods_by_id.keys())

    for food_id in food_ids:
        replace_media_assets(
            db,
            family_id=family_id,
            media_ids=[],
            entity_type="food",
            entity_id=food_id,
        )
        db.delete(locked.foods_by_id[food_id])

    replace_media_assets(
        db,
        family_id=family_id,
        media_ids=[],
        entity_type="recipe",
        entity_id=recipe.id,
    )
    replace_media_assets(
        db,
        family_id=family_id,
        media_ids=[],
        entity_type="recipe_step",
        entity_id=recipe.id,
    )
    db.delete(recipe)

    log_activity(
        db,
        family_id=family_id,
        actor_id=actor_id,
        action=ActivityAction.DELETE,
        entity_type="Recipe",
        entity_id=recipe_id,
        summary=activity_summary or f"删除菜谱 {title}",
    )

    delete_search_document(
        db,
        family_id=family_id,
        entity_type="recipe",
        entity_id=recipe_id,
        delete_vector=True,
        user_id=actor_id,
    )
    for food_id in food_ids:
        delete_search_document(
            db,
            family_id=family_id,
            entity_type="food",
            entity_id=food_id,
            delete_vector=True,
            user_id=actor_id,
        )

    return locked
