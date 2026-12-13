/** Entity deletion pre-check and cleanup contracts. */

export type EntityDeletionRecommendedAction = 'hard_delete' | 'archive' | 'blocked';

export interface FoodRecipeActiveBlockers {
  active_inventory_count: number;
  open_shopping_count: number;
  planned_meal_count: number;
}

export interface FoodRecipeHistoryReferences {
  meal_log_count: number;
  cook_log_count: number;
  food_plan_count: number;
  inventory_batch_count: number;
  completed_shopping_count: number;
}

export interface FoodRecipeDeletionCheck {
  can_hard_delete: boolean;
  can_archive: boolean;
  is_archived: boolean;
  managed_by_recipe_id: string | null;
  managed_recipe_row_version: number | null;
  active_blockers: FoodRecipeActiveBlockers;
  history_references: FoodRecipeHistoryReferences;
  recommended_action: EntityDeletionRecommendedAction;
  reason: string | null;
}

export interface IngredientActiveBlockers {
  active_inventory_count: number;
  present_state: boolean;
  open_shopping_count: number;
}

export interface IngredientHistoryReferences {
  recipe_count: number;
  linked_food_count: number;
  inventory_batch_count: number;
  completed_shopping_count: number;
}

export interface IngredientDeletionCheck {
  can_hard_delete: boolean;
  can_archive: boolean;
  is_archived: boolean;
  active_blockers: IngredientActiveBlockers;
  history_references: IngredientHistoryReferences;
  recommended_action: EntityDeletionRecommendedAction;
  reason: string | null;
}

export interface MealLogDeletionCheck {
  can_delete: boolean;
  has_active_revert_operation: boolean;
  revert_operation_id: string | null;
  revert_kind: 'meal_record' | 'recipe_cook' | null;
  revertible_until: string | null;
  linked_plan_count: number;
  linked_cook_log_count: number;
  photo_count: number;
  food_count: number;
}

export interface ClearCompletedShoppingResponse {
  deleted_count: number;
}
