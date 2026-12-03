import type { buildEatTaskBodies } from '../features/eat/EatTaskBodies';

type BodyArgs = Omit<Parameters<typeof buildEatTaskBodies>[0], 'resolvedTask'>;

type DataPort = Pick<BodyArgs, 'recipes' | 'foods' | 'ingredients' | 'inventoryItems' | 'inventoryStates' | 'mealLogs' | 'foodPlanItems' | 'members' | 'sessionScope' | 'isPhoneViewport'>;
type PendingPort = Pick<BodyArgs, 'isRecordingMeal' | 'isCompletingPlan' | 'isUpdatingPlan' | 'isCookingRecipe' | 'isRevertingCookLog' | 'isCreatingShopping' | 'isSavingFood' | 'isArchivingFood' | 'isUpdatingRecipe' | 'isArchivingRecipe' | 'isRecipesFallbackLoading' | 'isRecipesFallbackError' | 'isUpdatingMeal'>;
type ActionPort = Pick<BodyArgs, 'cookRecipe' | 'previewCookRecipe' | 'revertRecipeCookLog' | 'updateFoodPlanItem' | 'deleteFoodPlanItem' | 'createFoodPlanItem' | 'updateFood' | 'archiveFood' | 'restoreFood' | 'updateRecipe' | 'archiveRecipe' | 'restoreRecipe' | 'updateMealLog' | 'createShoppingItem' | 'recordMeal' | 'completeFoodPlanItem' | 'onRecordSuccess' | 'onClose' | 'onOpenLogs' | 'onNavigateRecipe' | 'onStartCook' | 'onStartCookWithFood' | 'onQuickAdd' | 'onCookCompleted' | 'onCookReverted' | 'onNotify' | 'onViewMealLog' | 'onCookResumePromptChange'>;

type Args = {
  data: DataPort;
  pending: PendingPort;
  actions: ActionPort;
};

/** Builds the typed adapter passed to Eat's task-body renderer. */
export function useAppEatTaskBodyArgs(args: Args): BodyArgs {
  return { ...args.data, ...args.pending, ...args.actions };
}
