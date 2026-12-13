from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class FoodRecipeActiveBlockersOut(BaseModel):
    active_inventory_count: int = 0
    open_shopping_count: int = 0
    planned_meal_count: int = 0


class FoodRecipeHistoryReferencesOut(BaseModel):
    meal_log_count: int = 0
    cook_log_count: int = 0
    food_plan_count: int = 0
    inventory_batch_count: int = 0
    completed_shopping_count: int = 0


class FoodRecipeDeletionCheckOut(BaseModel):
    can_hard_delete: bool
    can_archive: bool
    is_archived: bool = False
    managed_by_recipe_id: str | None = None
    managed_recipe_row_version: int | None = None
    active_blockers: FoodRecipeActiveBlockersOut
    history_references: FoodRecipeHistoryReferencesOut
    recommended_action: Literal["hard_delete", "archive", "blocked"]
    reason: str | None = None


class IngredientActiveBlockersOut(BaseModel):
    active_inventory_count: int = 0
    present_state: bool = False
    open_shopping_count: int = 0


class IngredientHistoryReferencesOut(BaseModel):
    recipe_count: int = 0
    linked_food_count: int = 0
    inventory_batch_count: int = 0
    completed_shopping_count: int = 0


class IngredientDeletionCheckOut(BaseModel):
    can_hard_delete: bool
    can_archive: bool
    is_archived: bool = False
    active_blockers: IngredientActiveBlockersOut
    history_references: IngredientHistoryReferencesOut
    recommended_action: Literal["hard_delete", "archive", "blocked"]
    reason: str | None = None


class MealLogDeletionCheckOut(BaseModel):
    can_delete: bool = True
    has_active_revert_operation: bool = False
    revert_operation_id: str | None = None
    revert_kind: Literal["meal_record", "recipe_cook"] | None = None
    revertible_until: datetime | None = None
    linked_plan_count: int = 0
    linked_cook_log_count: int = 0
    photo_count: int = 0
    food_count: int = 0


class ClearCompletedShoppingResponse(BaseModel):
    deleted_count: int = 0
