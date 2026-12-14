import { useQuery } from '@tanstack/react-query';
import { useEffect, useMemo, useState } from 'react';
import { api } from '../../../api/client';
import { queryKeys } from '../../../api/queryKeys';
import type {
  Food,
  FoodPlanItem,
  Ingredient,
  InventoryItem,
  Recipe,
  ShoppingListItem,
} from '../../../api/types/food';
import type { MealLog } from '../../../api/types/meal';
import type {
  CookRecipePreviewRequest,
  CookRecipePreviewResponse,
  CookRecipeRequest,
  CookRecipeResponse,
} from '../../../api/types/recipe';
import type { CookLaunchContext } from '../../../app/appNavigationModel';
import { useTaskBackGuard } from '../../../lib/historyBackStack';
import { FoodWorkspaceNotice } from '../../../components/foods/FoodWorkspaceNotice';
import { RecipeCookFinishDialog } from '../../../components/recipes/RecipeCookFinishDialog';
import { RecipeShoppingDialog } from '../../../components/recipes/RecipeShoppingDialog';
import { RecipeTaskSurface } from '../../../components/recipes/RecipeTaskSurface';
import { resolveIngredientImageUrl } from '../../../components/recipes/RecipeWorkspaceModel';
import { SHOPPING_UNIT_OPTIONS } from '../../../components/recipes/RecipeWorkspaceOptions';
import { useRecipeCookState } from '../../../components/recipes/useRecipeCookState';
import { useRecipeShoppingState } from '../../../components/recipes/useRecipeShoppingState';
import { buildRecipeCards, type RecipeWorkspaceView } from '../../../components/recipes/workspaceModel';
import { ConfirmDialog, StateBlock, WorkspaceModal, WorkspaceOverlayFrame } from '../../../components/ui-kit';
import { useNotice } from '../../../hooks/useNotice';

export function EatCookTaskBody(props: {
  food: Food;
  recipe: Recipe;
  launchContext: CookLaunchContext;
  recipes: Recipe[];
  foods: Food[];
  ingredients: Ingredient[];
  inventoryItems: InventoryItem[];
  inventoryStates?: import('../../../api/types/inventory').IngredientInventoryState[];
  mealLogs: MealLog[];
  foodPlanItems?: FoodPlanItem[];
  isCookingRecipe?: boolean;
  isRevertingCookLog?: boolean;
  isCreatingShopping?: boolean;
  cookRecipe: (recipeId: string, payload: CookRecipeRequest) => Promise<CookRecipeResponse>;
  previewCookRecipe: (recipeId: string, payload: CookRecipePreviewRequest) => Promise<CookRecipePreviewResponse>;
  revertRecipeCookLog?: (cookLogId: string) => Promise<import('../../../api/types/recipe').RevertRecipeCookLogResponse>;
  createShoppingItem: (payload: {
    title: string;
    quantity?: number | null;
    unit?: string | null;
    ingredient_id: string;
    quantity_mode?: ShoppingListItem['quantity_mode'];
    display_label?: string | null;
    reason: string;
  }) => Promise<ShoppingListItem>;
  onClose: () => void;
  onCompleted: () => void;
  onReverted?: (recipeId: string) => void;
  onNotify?: (notice: { tone: 'success' | 'warning' | 'danger'; title: string; message: string }) => void;
  onViewMealLog?: (mealLogId: string) => void;
  onResumePromptChange?: (open: boolean) => void;
  /** Authenticated user+family scope for v3 cook session persistence. */
  sessionScope?: { userId: string; familyId: string } | null;
  isPhoneViewport?: boolean;
}) {
  const cards = useMemo(
    () => buildRecipeCards(props.recipes, props.ingredients, props.mealLogs, props.foods),
    [props.foods, props.ingredients, props.mealLogs, props.recipes],
  );
  const selectedCard = cards.find((card) => card.recipe.id === props.recipe.id) ?? null;
  const planItemId =
    props.launchContext.source.kind === 'plan' ? props.launchContext.source.foodPlanItemId : null;
  const familyId = props.sessionScope?.familyId || props.recipe.family_id || props.food.family_id || '';
  const aiStatusQuery = useQuery({
    queryKey: queryKeys.aiStatus(familyId || 'default'),
    queryFn: () => api.getAiStatus(),
    enabled: Boolean(familyId),
    staleTime: 60_000,
    retry: false,
  });
  const ttsAvailable = aiStatusQuery.data ? aiStatusQuery.data.capabilities?.tts === 'available' : true;
  const sttAvailable = aiStatusQuery.data ? aiStatusQuery.data.capabilities?.stt === 'available' : true;

  const [view, setView] = useState<RecipeWorkspaceView>('cook');
  const [, setSelectedRecipeId] = useState<string | null>(props.recipe.id);
  const [launchSeeded, setLaunchSeeded] = useState(false);
  // Only auto-start cook once; cards refresh must not re-open the session.
  const [startRecipeId, setStartRecipeId] = useState<string | null>(props.recipe.id);
  const [leaveConfirmOpen, setLeaveConfirmOpen] = useState(false);
  const { notice, showNotice, clearNotice } = useNotice();
  const notifyCook = (nextNotice: { tone: 'success' | 'warning' | 'danger'; title: string; message: string }) => {
    if (props.onNotify) {
      props.onNotify(nextNotice);
      return;
    }
    showNotice(nextNotice);
  };

  const shopping = useRecipeShoppingState({
    ingredients: props.ingredients,
    createShoppingItem: props.createShoppingItem,
    showRecipeNotice: notifyCook,
  });

  const cookState = useRecipeCookState({
    cards,
    selectedCard,
    view,
    setView,
    setSelectedRecipeId,
    startRecipeId,
    startFoodPlanItemId: planItemId,
    startRecipeReturnTarget: null,
    onStartRecipeHandled: () => {
      setStartRecipeId(null);
    },
    previewCookRecipe: props.previewCookRecipe,
    cookRecipe: props.cookRecipe,
    revertRecipeCookLog: props.revertRecipeCookLog,
    isCookingRecipe: props.isCookingRecipe,
    isRevertingCookLog: props.isRevertingCookLog,
    showRecipeNotice: notifyCook,
    sessionScope: props.sessionScope ?? null,
    launchContext: props.launchContext,
    foodPlanItems: props.foodPlanItems,
    foodId: props.food.id,
    ownershipVerified: true,
    onViewMealLog: props.onViewMealLog,
    onCookFinished: props.onCompleted,
    onCookReverted: props.onReverted ?? (() => props.onClose()),
  });

  useEffect(() => {
    if (!cookState.cookSession || launchSeeded) return;
    // Restored v3 sessions keep their date/meal/servings/request ID.
    if (props.sessionScope && cookState.wasCookSessionRestored) {
      setLaunchSeeded(true);
      return;
    }
    cookState.updateCookSession({
      date: props.launchContext.date,
      mealType: props.launchContext.mealType,
      servings: String(props.launchContext.servings),
      planItemId,
    });
    setLaunchSeeded(true);
  }, [cookState, cookState.cookSession, cookState.wasCookSessionRestored, launchSeeded, planItemId, props.launchContext, props.sessionScope]);

  useEffect(() => {
    props.onResumePromptChange?.(Boolean(cookState.cookResumePrompt));
    return () => props.onResumePromptChange?.(false);
  }, [cookState.cookResumePrompt, props.onResumePromptChange]);

  const hasRunningCookTimer = Boolean(cookState.cookSession?.timers.some((timer) => timer.running));
  useTaskBackGuard(
    props.isCookingRecipe || hasRunningCookTimer
      ? () => {
          if (props.isCookingRecipe) return true;
          if (hasRunningCookTimer) {
            setLeaveConfirmOpen(true);
            return true;
          }
          return false;
        }
      : null,
  );

  if (cookState.cookResumePrompt) {
    return (
      <ConfirmDialog
        open
        portal
        historyBackEntry={false}
        title="继续上次的做菜进度？"
        description="这道菜在当前餐次有最近保存的进度。你可以接着做，也可以重新开始。"
        confirmLabel="继续上次进度"
        cancelLabel="重新开始"
        closeLabel="关闭"
        rootClassName="eat-task-body-overlay-root eat-cook-confirm-root"
        modalClassName="eat-cook-confirm-modal"
        onClose={() => {
          cookState.dismissCookResumePrompt();
          props.onClose();
        }}
        onConfirm={cookState.continueSavedCook}
        onCancel={cookState.restartSavedCook}
      />
    );
  }

  if (!cookState.activeCookCard || !cookState.cookSession) {
    return (
      <WorkspaceOverlayFrame
        portal
        rootClassName="eat-task-body-overlay-root"
        historyBackEntry={false}
        onClose={props.onClose}
      >
        <WorkspaceModal title={props.recipe.title || '做菜'} description="烹饪流程准备中" onClose={props.onClose}>
          <StateBlock status="loading" title="正在打开烹饪" description="请稍候。" />
        </WorkspaceModal>
      </WorkspaceOverlayFrame>
    );
  }

  return (
    <div className="eat-cook-task-body recipe-task-surface-cook" data-testid="eat-cook-task-body">
      <FoodWorkspaceNotice notice={notice} onClose={clearNotice} />
      <RecipeTaskSurface
        mode="cook"
        recipe={cookState.activeCookCard.recipe}
        food={props.food}
        launchContext={props.launchContext}
        onCompleted={() => props.onCompleted()}
        onClose={props.onClose}
        cook={{
          isPhoneViewport: props.isPhoneViewport,
          activeCookCard: cookState.activeCookCard,
          ingredients: props.ingredients,
          foodCover: props.food.images?.[0] ?? null,
          cookSession: cookState.cookSession,
          cookSteps: cookState.cookSteps,
          currentCookStep: cookState.currentCookStep,
          currentStepSuggestedSeconds: cookState.currentStepSuggestedSeconds,
          cookTimerDisplaySeconds: cookState.cookTimerDisplaySeconds,
          cookTimerDurationSeconds: cookState.cookTimerDurationSeconds,
          cookTimerProgress: cookState.cookTimerProgress,
          cookProgressPercent: cookState.cookProgressPercent,
          wasCookSessionRestored: cookState.wasCookSessionRestored,
          cookPreview: cookState.cookPreview,
          isCreatingShopping: shopping.isSubmittingShopping || props.isCreatingShopping,
          isCookTimerCustomOpen: cookState.isCookTimerCustomOpen,
          cookTimerJustStarted: cookState.cookTimerJustStarted,
          cookTimerPicker: cookState.cookTimerPicker,
          cookTimerMinuteWheelRef: cookState.cookTimerMinuteWheelRef,
          cookTimerSecondWheelRef: cookState.cookTimerSecondWheelRef,
          setCookTimerPicker: cookState.setCookTimerPicker,
          setIsCookTimerCustomOpen: cookState.setIsCookTimerCustomOpen,
          onUpdateServings: (nextServings) => cookState.updateCookSession({ servings: String(nextServings) }),
          exitCookMode: () => {
            cookState.exitCookMode('source');
            props.onClose();
          },
          cookBackLabel: '关闭',
          cookBackTarget: 'source',
          cookExitTarget: 'source',
          jumpToCookStep: cookState.jumpToCookStep,
          moveCookStep: cookState.moveCookStep,
          completeCurrentCookStepAndContinue: cookState.completeCurrentCookStepAndContinue,
          resetActiveCookSession: cookState.resetActiveCookSession,
          openCookFinishDialog: () => cookState.setIsCookFinishOpen(true),
          openShoppingDialog: () => {
            if (!cookState.activeCookCard) return;
            const liveShortages = cookState.cookPreview?.shortages
              ? cookState.cookPreview.shortages.map((item) => ({
                  recipeIngredientId: item.recipe_ingredient_id ?? null,
                  ingredientId: item.ingredient_id ?? null,
                  ingredientName: item.ingredient_name,
                  requiredQuantity: item.required_quantity,
                  availableQuantity: item.available_quantity,
                  missingQuantity: item.missing_quantity,
                  unit: item.unit,
                  shortageType:
                    item.shortage_type === 'presence'
                      ? ('presence' as const)
                      : item.shortage_type === 'quantity'
                        ? ('quantity' as const)
                        : undefined,
                }))
              : (() => {
                  const baseServings = cookState.activeCookCard.recipe.servings > 0 ? cookState.activeCookCard.recipe.servings : 1;
                  const parsedServings = Number(cookState.cookSession?.servings);
                  const scale = Number.isFinite(parsedServings) && parsedServings > 0 ? parsedServings / baseServings : 1;
                  return (cookState.activeCookCard.shortages ?? [])
                    .map((item) => {
                      if (item.shortageType === 'presence') return item;
                      const requiredQuantity = Number((item.requiredQuantity * scale).toFixed(4));
                      const missingQuantity = Math.max(0, Number((requiredQuantity - item.availableQuantity).toFixed(4)));
                      return { ...item, requiredQuantity, missingQuantity };
                    })
                    .filter((item) => item.shortageType === 'presence' || item.missingQuantity > 0);
                })();
            shopping.openShoppingDialog(
              { ...cookState.activeCookCard, shortages: liveShortages },
              () => undefined,
            );
          },
          confirmCustomCookTimer: cookState.confirmCustomCookTimer,
          openCustomCookTimer: cookState.openCustomCookTimer,
          selectCookTimerDuration: cookState.selectCookTimerDuration,
          resetCookTimer: cookState.resetCookTimer,
          toggleCookTimer: cookState.toggleCookTimer,
          addCookTimerSeconds: cookState.addCookTimerSeconds,
          toggleCookIngredient: cookState.toggleCookIngredient,
          toggleCookSubstep: cookState.toggleCookSubstep,
          startInlineStepTimer: cookState.startInlineStepTimer,
          timers: cookState.timers,
          activeTimerId: cookState.activeTimerId,
          addTimer: cookState.addTimer,
          deleteTimer: cookState.deleteTimer,
          selectTimer: cookState.selectTimer,
          toggleTimerById: cookState.toggleTimerById,
          startTimerById: cookState.startTimerById,
          pauseTimerById: cookState.pauseTimerById,
          resetTimerById: cookState.resetTimerById,
          addTimerSecondsById: cookState.addTimerSecondsById,
          setTimerById: cookState.setTimerById,
          quickToggleStepTimer: cookState.quickToggleStepTimer,
          setCookAssistantMessages: cookState.setCookAssistantMessages,
          ttsAvailable,
          sttAvailable,
        }}
      />

      {cookState.isCookFinishOpen && cookState.activeCookCard && cookState.cookSession ? (
        <RecipeCookFinishDialog
          recipeTitle={cookState.activeCookCard.recipe.title}
          recipeCover={cookState.activeCookCard.recipe.images[0] ?? props.food.images?.[0] ?? null}
          cookPreview={cookState.cookPreview}
          cookPreviewError={cookState.cookPreviewError}
          isCookPreviewLoading={cookState.isCookPreviewLoading}
          session={cookState.cookSession}
          isCooking={props.isCookingRecipe}
          isRevertingCook={cookState.isRevertingCookCompletion}
          revertError={cookState.cookRevertError}
          submitDisabled={cookState.cookSubmitDisabled}
          statusMessage={cookState.cookFinishStatusMessage}
          success={
            cookState.cookCompletionResult
              ? {
                  message: cookState.cookCompletionResult.message,
                  mealLogId: cookState.cookCompletionResult.mealLogId,
                  cookLogId: cookState.cookCompletionResult.cookLogId,
                  revertibleUntil: cookState.cookCompletionResult.revertibleUntil,
                  canRevert: cookState.cookCompletionResult.canRevert,
                }
              : null
          }
          candidates={cookState.cookCandidates}
          candidateMode={cookState.cookCandidateMode}
          selectedCandidateId={cookState.cookSelectedCandidateId}
          target={cookState.cookTarget}
          targetNeedsReconfirm={cookState.cookTargetNeedsReconfirm}
          onTargetChange={cookState.setCookMealTarget}
          onUpdateSession={cookState.updateCookSession}
          onClose={() => cookState.setIsCookFinishOpen(false)}
          onSubmit={cookState.submitCookRecipe}
          onFinishAndReturn={() => cookState.dismissCookCompletion()}
          onViewMeal={() => cookState.dismissCookCompletion({ viewMeal: true })}
          onRevertCook={props.revertRecipeCookLog ? () => cookState.revertCookCompletion() : undefined}
        />
      ) : null}

      {shopping.shoppingDialogCard ? (
        <RecipeShoppingDialog
          card={shopping.shoppingDialogCard}
          ingredients={props.ingredients}
          drafts={shopping.shoppingDrafts}
          customForm={shopping.shoppingCustomForm}
          isIngredientPickerOpen={shopping.isShoppingIngredientPickerOpen}
          isCreatingShopping={shopping.isSubmittingShopping || props.isCreatingShopping}
          submitError={shopping.shoppingSubmitError}
          unitOptions={SHOPPING_UNIT_OPTIONS}
          resolveIngredientImageUrl={resolveIngredientImageUrl}
          onClose={shopping.closeShoppingDialog}
          onUpdateDraft={shopping.updateShoppingDraft}
          onAdjustDraftQuantity={shopping.adjustShoppingDraftQuantity}
          onRemoveDraft={shopping.removeShoppingDraft}
          onAddRecipeIngredient={shopping.addRecipeIngredientToShoppingDraft}
          onChangeCustomForm={shopping.setShoppingCustomForm}
          onSetIngredientPickerOpen={shopping.setIsShoppingIngredientPickerOpen}
          onSelectIngredientOption={shopping.selectShoppingIngredientOption}
          onAdjustCustomQuantity={shopping.adjustCustomShoppingQuantity}
          onAddCustomDraft={shopping.addCustomShoppingDraft}
          onSubmit={() => {
            void shopping.submitShoppingDrafts();
          }}
        />
      ) : null}

      <ConfirmDialog
        open={leaveConfirmOpen}
        portal
        title="计时器正在运行，确定离开做菜页？"
        description="离开后计时器会暂停，已完成的步骤与勾选项会自动保留，稍后可继续。"
        confirmLabel="确认离开"
        cancelLabel="继续做菜"
        rootClassName="eat-task-body-overlay-root eat-cook-confirm-root"
        modalClassName="eat-cook-confirm-modal"
        onClose={() => setLeaveConfirmOpen(false)}
        onCancel={() => setLeaveConfirmOpen(false)}
        onConfirm={() => {
          setLeaveConfirmOpen(false);
          cookState.exitCookMode('source');
          props.onClose();
        }}
      />
    </div>
  );
}
