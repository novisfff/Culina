import type { ReactNode } from 'react';
import type {
  Food,
  FoodPlanItem,
  Ingredient,
  InventoryItem,
  MealType,
  Member,
  Recipe,
  ShoppingListItem,
  UpdateFoodPayload,
  UpdateFoodPlanItemPayload,
} from '../../api/types/food';
import type { IngredientInventoryState } from '../../api/types/inventory';
import type {
  CompleteFoodPlanItemPayload,
  MealLog,
  RecordMealPayload,
  RecordMealResponse,
  UpdateMealCompositionPayload,
  UpdateMealLogPayload,
} from '../../api/types/meal';
import type {
  CookRecipePreviewRequest,
  CookRecipePreviewResponse,
  CookRecipeRequest,
  CookRecipeResponse,
  UpdateRecipePayload,
} from '../../api/types/recipe';
import type { ResolvedEatTask } from './EatWorkspaceViewModel';

import { EatFoodTaskBody } from './taskBodies/EatFoodTaskBody';
export { EatFoodTaskBody } from './taskBodies/EatFoodTaskBody';
import { EatPlanTaskBody } from './taskBodies/EatPlanTaskBody';
export { EatPlanTaskBody } from './taskBodies/EatPlanTaskBody';
import { EatRecipeTaskBody } from './taskBodies/EatRecipeTaskBody';
export { EatRecipeTaskBody } from './taskBodies/EatRecipeTaskBody';
import { EatCookTaskBody } from './taskBodies/EatCookTaskBody';
export { EatCookTaskBody } from './taskBodies/EatCookTaskBody';
import { EatMealTaskBody, EatMealCreateTaskBody } from './taskBodies/EatMealTaskBodies';
export { EatMealTaskBody, EatMealCreateTaskBody } from './taskBodies/EatMealTaskBodies';
export function buildEatTaskBodies(args: {
  resolvedTask: ResolvedEatTask;
  recipes: Recipe[];
  foods: Food[];
  ingredients: Ingredient[];
  inventoryItems: InventoryItem[];
  inventoryStates?: IngredientInventoryState[];
  mealLogs: MealLog[];
  foodPlanItems: FoodPlanItem[];
  members: Member[];
  isRecordingMeal?: boolean;
  isCompletingPlan?: boolean;
  isUpdatingPlan?: boolean;
  isCookingRecipe?: boolean;
  isRevertingCookLog?: boolean;
  isCreatingShopping?: boolean;
  isSavingFood?: boolean;
  isArchivingFood?: boolean;
  isDeletingFood?: boolean;
  isUpdatingRecipe?: boolean;
  isArchivingRecipe?: boolean;
  isDeletingRecipe?: boolean;
  isRecipesFallbackLoading?: boolean;
  isRecipesFallbackError?: boolean;
  isUpdatingMeal?: boolean;
  isDeletingMeal?: boolean;
  cookRecipe: (recipeId: string, payload: CookRecipeRequest) => Promise<CookRecipeResponse>;
  previewCookRecipe: (recipeId: string, payload: CookRecipePreviewRequest) => Promise<CookRecipePreviewResponse>;
  revertRecipeCookLog?: (cookLogId: string) => Promise<import('../../api/types/recipe').RevertRecipeCookLogResponse>;
  updateFoodPlanItem: (
    itemId: string,
    payload: UpdateFoodPlanItemPayload,
  ) => Promise<unknown>;
  deleteFoodPlanItem: (itemId: string, expectedRowVersion: number) => Promise<unknown>;
  createFoodPlanItem: (payload: {
    food_id: string;
    plan_date: string;
    meal_type: MealType;
    note: string;
  }) => Promise<unknown>;
  updateFood: (foodId: string, payload: UpdateFoodPayload) => Promise<unknown>;
  archiveFood?: (foodId: string, expectedRowVersion: number) => Promise<unknown>;
  restoreFood?: (foodId: string, expectedRowVersion: number) => Promise<unknown>;
  deleteFood?: (foodId: string, expectedRowVersion: number) => Promise<unknown>;
  updateRecipe: (recipeId: string, payload: UpdateRecipePayload) => Promise<unknown>;
  archiveRecipe?: (recipeId: string, expectedRowVersion: number) => Promise<unknown>;
  restoreRecipe?: (recipeId: string, expectedRowVersion: number) => Promise<unknown>;
  deleteRecipe?: (recipeId: string, expectedRowVersion: number) => Promise<unknown>;
  updateMealLog: (mealLogId: string, payload: UpdateMealLogPayload) => Promise<unknown>;
  deleteMealLog?: (mealLogId: string, expectedRowVersion: number) => Promise<unknown>;
  updateMealComposition?: (mealLogId: string, payload: UpdateMealCompositionPayload) => Promise<MealLog>;
  revertMealRecordOperation?: (operationId: string) => Promise<unknown>;
  createShoppingItem: (payload: {
    title: string;
    quantity?: number | null;
    unit?: string | null;
    ingredient_id: string;
    quantity_mode?: ShoppingListItem['quantity_mode'];
    display_label?: string | null;
    reason: string;
  }) => Promise<ShoppingListItem>;
  recordMeal: (payload: RecordMealPayload) => Promise<RecordMealResponse>;
  completeFoodPlanItem: (itemId: string, payload: CompleteFoodPlanItemPayload) => Promise<MealLog>;
  onRecordSuccess?: (response: RecordMealResponse) => void;
  onClose: () => void;
  onOpenLogs: () => void;
  onNavigateRecipe: (recipeId: string, mode?: 'view' | 'edit') => void;
  onStartCook: (recipeId: string, foodPlanItemId?: string) => void;
  onStartCookWithFood: (foodId: string, recipeId: string) => void;
  onQuickAdd: (food: Food, mealType: MealType) => void;
  onCookCompleted: () => void;
  onCookReverted?: (recipeId: string) => void;
  onMealDeleted?: (mealLogId: string) => void;
  onNotify?: (notice: { tone: 'success' | 'warning' | 'danger'; title: string; message: string }) => void;
  onViewMealLog?: (mealLogId: string) => void;
  onCookResumePromptChange?: (open: boolean) => void;
  sessionScope?: { userId: string; familyId: string } | null;
  isPhoneViewport?: boolean;
}): {
  foodTaskContent?: ReactNode;
  recipeTaskContent?: ReactNode;
  cookTaskContent?: ReactNode;
  planTaskContent?: ReactNode;
  mealTaskContent?: ReactNode;
  mealCreateContent?: ReactNode;
} {
  const resolved = args.resolvedTask;

  if (resolved.kind === 'food') {
    return {
      foodTaskContent: (
        <EatFoodTaskBody
          food={resolved.food}
          recipes={args.recipes}
          ingredients={args.ingredients}
          inventoryItems={args.inventoryItems}
          inventoryStates={args.inventoryStates}
          mealLogs={args.mealLogs}
          foods={args.foods}
          isQuickAdding={args.isRecordingMeal}
          isSavingFood={args.isSavingFood}
          isArchivingFood={args.isArchivingFood}
          isDeletingFood={args.isDeletingFood}
          isArchivingRecipe={args.isArchivingRecipe}
          isDeletingRecipe={args.isDeletingRecipe}
          isRevertingCookLog={args.isRevertingCookLog}
          isRecipesFallbackLoading={args.isRecipesFallbackLoading}
          isRecipesFallbackError={args.isRecipesFallbackError}
          isUpdatingPlan={args.isUpdatingPlan}
          updateFood={args.updateFood}
          archiveFood={args.archiveFood}
          restoreFood={args.restoreFood}
          deleteFood={args.deleteFood}
          archiveRecipe={args.archiveRecipe}
          restoreRecipe={args.restoreRecipe}
          deleteRecipe={args.deleteRecipe}
          revertRecipeCookLog={args.revertRecipeCookLog}
          onNotify={args.onNotify}
          createFoodPlanItem={args.createFoodPlanItem}
          onClose={args.onClose}
          onEditRecipe={(food) => {
            if (food.recipe_id) args.onNavigateRecipe(food.recipe_id, 'edit');
          }}
          onOpenLogs={args.onOpenLogs}
          onStartCook={(recipeId) => args.onStartCook(recipeId)}
          onQuickAdd={args.onQuickAdd}
        />
      ),
    };
  }

  if (resolved.kind === 'ready-recipe') {
    return {
      recipeTaskContent: (
        <EatRecipeTaskBody
          foodId={resolved.foodId}
          recipeId={resolved.recipeId}
          mode={resolved.mode}
          recipes={args.recipes}
          foods={args.foods}
          ingredients={args.ingredients}
          inventoryItems={args.inventoryItems}
          inventoryStates={args.inventoryStates}
          mealLogs={args.mealLogs}
          members={args.members}
          isUpdatingRecipe={args.isUpdatingRecipe}
          isArchivingRecipe={args.isArchivingRecipe}
          isDeletingRecipe={args.isDeletingRecipe}
          isRevertingCookLog={args.isRevertingCookLog}
          updateRecipe={args.updateRecipe}
          archiveRecipe={args.archiveRecipe}
          restoreRecipe={args.restoreRecipe}
          deleteRecipe={args.deleteRecipe}
          revertRecipeCookLog={args.revertRecipeCookLog}
          onNotify={args.onNotify}
          onClose={args.onClose}
          onCook={(foodId, recipeId) => args.onStartCookWithFood(foodId, recipeId)}
          onEdit={(recipeId) => args.onNavigateRecipe(recipeId, 'edit')}
        />
      ),
    };
  }

  if (resolved.kind === 'plan') {
    const food = args.foods.find((item) => item.id === resolved.item.food_id) ?? null;
    return {
      planTaskContent: (
        <EatPlanTaskBody
          item={resolved.item}
          food={food}
          recipes={args.recipes}
          isUpdatingPlan={args.isUpdatingPlan}
          isCompleting={args.isCompletingPlan || args.isCookingRecipe}
          isUpdatingMeal={args.isUpdatingMeal}
          members={args.members}
          onClose={args.onClose}
          onUpdate={args.updateFoodPlanItem}
          onDelete={args.deleteFoodPlanItem}
          onOpenMealRecord={
            args.onViewMealLog && resolved.item.meal_log_id
              ? () => {
                  const mealLogId = resolved.item.meal_log_id;
                  if (mealLogId) args.onViewMealLog?.(mealLogId);
                }
              : undefined
          }
          onComplete={async (item, target) => {
            // Recipe plan opens cook; non-recipe uses completeFoodPlanItem.
            // Never publishes ordinary record undo (caller may open enrichment).
            const payload: CompleteFoodPlanItemPayload = {
              expected_food_plan_item_row_version: item.row_version,
              ...(target?.target_meal_log_id
                ? {
                    target_meal_log_id: target.target_meal_log_id,
                    expected_meal_log_row_version: target.expected_meal_log_row_version ?? null,
                  }
                : {}),
            };
            return args.completeFoodPlanItem(item.id, payload);
          }}
          updateMealLog={args.updateMealLog}
          onStartCook={args.onStartCook}
        />
      ),
    };
  }

  if (resolved.kind === 'cook') {
    return {
      cookTaskContent: (
        <EatCookTaskBody
          food={resolved.food}
          recipe={resolved.recipe}
          launchContext={resolved.launchContext}
          recipes={args.recipes}
          foods={args.foods}
          ingredients={args.ingredients}
          inventoryItems={args.inventoryItems}
          inventoryStates={args.inventoryStates}
          mealLogs={args.mealLogs}
          foodPlanItems={args.foodPlanItems}
          isCookingRecipe={args.isCookingRecipe}
          isRevertingCookLog={args.isRevertingCookLog}
          isCreatingShopping={args.isCreatingShopping}
          cookRecipe={args.cookRecipe}
          previewCookRecipe={args.previewCookRecipe}
          revertRecipeCookLog={args.revertRecipeCookLog}
          createShoppingItem={args.createShoppingItem}
          onClose={args.onClose}
          onCompleted={args.onCookCompleted}
          onReverted={args.onCookReverted}
          onNotify={args.onNotify}
          onViewMealLog={args.onViewMealLog}
          onResumePromptChange={args.onCookResumePromptChange}
          sessionScope={args.sessionScope ?? null}
          isPhoneViewport={args.isPhoneViewport}
        />
      ),
    };
  }

  if (resolved.kind === 'meal') {
    return {
      mealTaskContent: (
        <EatMealTaskBody
          mealLog={resolved.mealLog}
          foodPlanItems={args.foodPlanItems}
          foods={args.foods}
          members={args.members}
          isUpdatingMeal={args.isUpdatingMeal}
          isDeletingMeal={args.isDeletingMeal}
          updateMealLog={args.updateMealLog}
          deleteMealLog={args.deleteMealLog}
          updateMealComposition={args.updateMealComposition}
          revertMealRecordOperation={args.revertMealRecordOperation}
          revertRecipeCookLog={args.revertRecipeCookLog}
          onMealDeleted={args.onMealDeleted}
          onNotify={args.onNotify}
          onClose={args.onClose}
        />
      ),
    };
  }

  if (resolved.kind === 'meal-create') {
    const foodId = resolved.task.foodId ?? resolved.planItem?.food_id;
    const food = foodId ? args.foods.find((item) => item.id === foodId) ?? null : null;
    return {
      mealCreateContent: (
        <EatMealCreateTaskBody
          food={food}
          planItem={resolved.planItem}
          date={resolved.task.date}
          mealType={resolved.task.mealType}
          recipes={args.recipes}
          foods={args.foods}
          foodPlanItems={args.foodPlanItems}
          isSubmitting={args.isRecordingMeal}
          isCompletingPlan={args.isCompletingPlan}
          recordMeal={args.recordMeal}
          completeFoodPlanItem={args.completeFoodPlanItem}
          onRecordSuccess={args.onRecordSuccess}
          onStartCook={args.onStartCook}
          onClose={args.onClose}
        />
      ),
    };
  }

  return {};
}
