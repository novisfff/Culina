import type { buildEatTaskBodies } from '../features/eat/EatTaskBodies';

type BodyArgs = Omit<Parameters<typeof buildEatTaskBodies>[0], 'resolvedTask'>;

type DataPort = Pick<BodyArgs, 'recipes' | 'foods' | 'ingredients' | 'inventoryItems' | 'inventoryStates' | 'mealLogs' | 'foodPlanItems' | 'members' | 'sessionScope' | 'isPhoneViewport'>;
type PendingPort = Pick<BodyArgs, 'isRecordingMeal' | 'isCompletingPlan' | 'isUpdatingPlan' | 'isCookingRecipe' | 'isRevertingCookLog' | 'isCreatingShopping' | 'isSavingFood' | 'isArchivingFood' | 'isDeletingFood' | 'isUpdatingRecipe' | 'isArchivingRecipe' | 'isDeletingRecipe' | 'isRecipesFallbackLoading' | 'isRecipesFallbackError' | 'isUpdatingMeal' | 'isDeletingMeal'>;
type ActionPort = Pick<BodyArgs, 'cookRecipe' | 'previewCookRecipe' | 'revertRecipeCookLog' | 'updateFoodPlanItem' | 'deleteFoodPlanItem' | 'createFoodPlanItem' | 'updateFood' | 'archiveFood' | 'restoreFood' | 'deleteFood' | 'updateRecipe' | 'archiveRecipe' | 'restoreRecipe' | 'deleteRecipe' | 'updateMealLog' | 'deleteMealLog' | 'updateMealComposition' | 'revertMealRecordOperation' | 'createShoppingItem' | 'recordMeal' | 'completeFoodPlanItem' | 'onRecordSuccess' | 'onClose' | 'onOpenLogs' | 'onNavigateRecipe' | 'onStartCook' | 'onStartCookWithFood' | 'onQuickAdd' | 'onCookCompleted' | 'onCookReverted' | 'onMealDeleted' | 'onNotify' | 'onViewMealLog' | 'onCookResumePromptChange'>;

type Args = {
  data: DataPort;
  pending: PendingPort;
  actions: ActionPort;
};

/** Builds the typed adapter passed to Eat's task-body renderer. */
export function useAppEatTaskBodyArgs(args: Args): BodyArgs {
  return { ...args.data, ...args.pending, ...args.actions };
}
