import { Suspense, type ReactNode } from 'react';
import { api, isApiError } from '../api/client';
import type { InventoryOperationResult, MembershipSummary, UserSummary } from '../api/types';
import { businessDateKey } from '../lib/date';
import { AppWorkspaceRouter } from './AppWorkspaceRouter';
import { AppEatMealTaskBody } from './AppWorkspaceEntries';
import { AppAiWorkspaceRoute } from './AppAiWorkspaceRoute';
import { AppFoodWorkspaceRoute } from './AppFoodWorkspaceRoute';
import { AppIngredientWorkspaceRoute } from './AppIngredientWorkspaceRoute';
import { AppHomeWorkspaceRoute, type AppHomeWorkspaceRouteProps } from './AppHomeWorkspaceRoute';
import { AppEatWorkspaceRoute } from './AppEatWorkspaceRoute';
import { AppMealLogWorkspaceRoute } from './AppMealLogWorkspaceRoute';
import { AppFamilyWorkspaceRoute } from './AppFamilyWorkspaceRoute';
import { InventoryOperationBanner } from '../features/inventory/InventoryOperationBanner';
import { useAppEatTaskBodyArgs } from './useAppEatTaskBodyArgs';
import { useAppEatTaskResolutionArgs } from './useAppEatTaskResolutionArgs';
import { HomeInventoryFeedback } from '../features/home/HomeInventoryFeedback';
import type { HomeInventoryReadState } from '../features/home/homeInventoryReadState';
import { mealTypeFromBusinessInstant } from '../features/meals/MealComposerModel';
import type { AppNavigationService } from './useAppNavigationState';
import type { useAppWorkspaceQueries } from './useAppWorkspaceQueries';
import type { useAppMutations } from './useAppMutations';
import type { useAppHomeViewModel } from './useAppHomeViewModel';
import type { useAppFamilyViewModel } from './useAppFamilyViewModel';
import type { useAppFoodPlanWeekNavigation } from './useAppFoodPlanWeekNavigation';
import type { FoodPlanNavigationRequest, IngredientNavigationRequest } from './useAppGlobalSearchNavigation';
import type { useFamilySettingsState } from '../features/family/useFamilySettingsState';
import type { FamilyActivityQueryState } from '../features/family/FamilyActivityViewerModel';
import type { useMealRecordResultState } from '../features/meals/useMealRecordResultState';
import type { useMealCandidateLoader } from '../features/meals/useMealCandidateLoader';
import type { NoticeState } from '../hooks/useNotice';

export type AppWorkspaceQueriesPort = ReturnType<typeof useAppWorkspaceQueries>;
export type AppWorkspaceMutationsPort = ReturnType<typeof useAppMutations>;
export type AppHomeViewModelPort = ReturnType<typeof useAppHomeViewModel>;
export type AppFamilyViewModelPort = ReturnType<typeof useAppFamilyViewModel>;
export type AppFamilySettingsPort = ReturnType<typeof useFamilySettingsState>;
export type AppMealRecordResultPort = ReturnType<typeof useMealRecordResultState>;
export type AppMealCandidateLoaderPort = ReturnType<typeof useMealCandidateLoader>;
export type AppFoodPlanWeekNavigationPort = ReturnType<typeof useAppFoodPlanWeekNavigation>;

export type AppWorkspaceShellPort = {
  isPhoneViewport: boolean;
  mobileNotificationCenter: ReactNode;
  resolveDashboardAssetUrl: (url?: string) => string | undefined;
  showNotice: (notice: NoticeState) => void;
  openGlobalSearch: () => void;
  handleLogout: () => void;
};

export type AppWorkspaceSessionPort = {
  user: UserSummary | null;
  membership: MembershipSummary | null;
  currentUser: AppHomeViewModelPort['currentUser'];
  isOwner: boolean;
};

export type AppWorkspaceHomePort = {
  viewModel: AppHomeViewModelPort;
  selectedPlanSummary: string;
  homeBusinessDateKey: string;
  homeInventoryReadState: HomeInventoryReadState;
  onRetryHomeInventory: () => void;
  showNextDesktopRecommendations: () => void;
  showNextMobileRecommendation: () => void;
  startRecommendedRecipe: AppHomeWorkspaceRouteProps['onStartRecommendedRecipe'];
  setSelectedDashboardPlanDate: (date: string) => void;
  openHomePlanAddDialog: AppHomeWorkspaceRouteProps['onHomePlanAddDialogOpen'];
  openHomePlanAddEmptyDialog: AppHomeWorkspaceRouteProps['onHomePlanAddEmptyDialogOpen'];
  openHomePlanDetail: AppHomeWorkspaceRouteProps['onHomePlanDetailOpen'];
  handleOpenActionGroup: AppHomeWorkspaceRouteProps['onOpenActionGroup'];
  openIngredientsCatalog: () => void;
  openIngredientShopping: (ingredientId: string) => void;
  openFoodShopping: (foodId: string) => void;
  openIngredientCreate: () => void;
  openIngredientPriority: () => void;
  openShoppingIntake: (args?: { selectedItemId?: string }) => void;
  openFamilyActivity: () => void;
  openFoodPlanWeek: (planDate: string) => void;
  retryHomeHighlights: () => void;
  retryHomeRecommendations: () => void;
  retryHomeFoodPlan: () => void;
  openReconciliation: (args?: { scope?: 'suggested' | 'refrigerated' | 'frozen' | 'room_temperature' | 'all' }) => void;
  foodPlanWeekNavigation: AppFoodPlanWeekNavigationPort;
  onOverlayDataNeedsChange?: (needs: { needsRecipes: boolean; needsMealLogs: boolean }) => void;
};

export type AppWorkspaceEatPort = {
  foodPlanWeekRange: { start: string; end: string };
  foodPlanNavigationRequest: FoodPlanNavigationRequest | null;
  foodPlanWeekNavigation: AppFoodPlanWeekNavigationPort;
  startRecipeCook: (recipeId: string, foodPlanItemId?: string) => void;
  startCookWithFood: (foodId: string, recipeId: string) => void;
  cookResumePromptOpen: boolean;
  setCookResumePromptOpen: (open: boolean) => void;
};

export type AppWorkspaceIngredientPort = {
  ingredientNavigationRequest: IngredientNavigationRequest | null;
  consumeIngredientNavigationRequest: (requestId: number) => void;
  recentBannerOperation: InventoryOperationResult | null;
  inventoryRevertPending: boolean;
  openShoppingIntake: (args?: { selectedItemId?: string }) => void;
  openReconciliation: (args?: { scope?: 'suggested' | 'refrigerated' | 'frozen' | 'room_temperature' | 'all' }) => void;
  openOperationHistory: (operationId?: string) => void;
  handleRevertInventoryOperation: (operationId: string) => Promise<void>;
};

export type AppWorkspaceFamilyPort = {
  viewModel: AppFamilyViewModelPort;
  editingMember: AppHomeViewModelPort['editingMember'];
  familyActivityQuery: FamilyActivityQueryState;
  settings: AppFamilySettingsPort;
};

export type AppWorkspaceMealRecordPort = {
  resultState: AppMealRecordResultPort;
  loadMealCandidates: AppMealCandidateLoaderPort;
};

export type AppWorkspaceRouteCompositionProps = {
  navigation: AppNavigationService;
  shell: AppWorkspaceShellPort;
  session: AppWorkspaceSessionPort;
  queries: AppWorkspaceQueriesPort;
  mutations: AppWorkspaceMutationsPort;
  mealRecord: AppWorkspaceMealRecordPort;
  home: AppWorkspaceHomePort;
  eat: AppWorkspaceEatPort;
  ingredients: AppWorkspaceIngredientPort;
  family: AppWorkspaceFamilyPort;
};

function HomeRouteComposer({
  navigation,
  shell,
  queries,
  mutations,
  mealRecord,
  home,
}: Pick<
  AppWorkspaceRouteCompositionProps,
  'navigation' | 'shell' | 'queries' | 'mutations' | 'mealRecord' | 'home'
>) {
  const { viewModel } = home;
  const { resultState } = mealRecord;

  return (
    <AppHomeWorkspaceRoute
      isPhoneViewport={shell.isPhoneViewport}
      inventoryFeedback={
        home.homeInventoryReadState.canSuggest
          ? undefined
          : <HomeInventoryFeedback state={home.homeInventoryReadState} onRetry={home.onRetryHomeInventory} />
      }
      sidebarFamilyName={viewModel.sidebarFamilyName}
      sidebarMotto={viewModel.sidebarMotto}
      sidebarLocation={viewModel.sidebarLocation}
      sidebarMemberLabel={viewModel.sidebarMemberLabel}
      sidebarActivityLabel={viewModel.sidebarActivityLabel}
      inventoryAlerts={viewModel.inventoryAlerts}
      notificationCenter={shell.mobileNotificationCenter}
      dashboardStats={viewModel.dashboardStats}
      desktopRecommendations={viewModel.desktopRecommendations}
      mobileRecommendations={viewModel.mobileRecommendations}
      recommendationCount={viewModel.dashboardRecommendationItems.length}
      foodRecommendations={queries.foodRecommendations}
      recommendationsState={viewModel.homeRecommendationsState}
      weekPlanState={viewModel.homeWeekPlanState}
      requiredActions={viewModel.homeRequiredActions}
      hasMoreHomeActions={viewModel.hasMoreHomeActions}
      compactPlanDays={viewModel.dashboardPlanDays}
      selectedDashboardPlanDay={viewModel.selectedDashboardPlanDay}
      selectedPlanSummary={home.selectedPlanSummary}
      homeHighlights={viewModel.homeHighlightsViewModel}
      foods={queries.foods}
      recipes={queries.recipes}
      ingredients={queries.ingredients}
      mealLogs={queries.mealLogs}
      inventoryItems={queries.inventoryItems}
      inventoryStates={queries.inventoryStates}
      isQuickAdding={mutations.recordMealMutation.isPending}
      isCreatingFoodPlanItem={mutations.createFoodPlanItemMutation.isPending}
      resolveAssetUrl={shell.resolveDashboardAssetUrl}
      businessDateKey={home.homeBusinessDateKey}
      recordMeal={(payload) => mutations.recordMealMutation.mutateAsync(payload)}
      loadMealCandidates={mealRecord.loadMealCandidates}
      onRecordSuccess={(response) => resultState.publishRecordResult(response)}
      recordResult={resultState.result}
      isRevertingRecord={resultState.isReverting}
      isRatingRecord={resultState.isRating}
      recordRevertError={resultState.revertError}
      recordRateError={resultState.rateError}
      onRevertRecord={() => void resultState.revert()}
      onViewRecord={() => resultState.viewMeal()}
      onRateRecord={(rating) => resultState.rate(rating)}
      onDismissRecord={() => resultState.dismiss()}
      revertRecipeCookLog={(cookLogId) => mutations.revertRecipeCookLogMutation.mutateAsync(cookLogId)}
      isRevertingCookLog={mutations.revertRecipeCookLogMutation.isPending}
      onNavigate={navigation.navigate}
      onOpenGlobalSearch={shell.openGlobalSearch}
      onNextDesktopRecommendations={home.showNextDesktopRecommendations}
      onNextMobileRecommendation={home.showNextMobileRecommendation}
      onStartRecommendedRecipe={home.startRecommendedRecipe}
      onSelectedPlanDateChange={home.setSelectedDashboardPlanDate}
      onHomePlanAddDialogOpen={home.openHomePlanAddDialog}
      onHomePlanAddEmptyDialogOpen={home.openHomePlanAddEmptyDialog}
      onHomePlanDetailOpen={home.openHomePlanDetail}
      onOpenActionGroup={home.handleOpenActionGroup}
      onOpenIngredientsCatalog={home.openIngredientsCatalog}
      onOpenIngredientShopping={home.openIngredientShopping}
      onOpenFoodShopping={home.openFoodShopping}
      onOpenIngredientCreate={home.openIngredientCreate}
      onOpenIngredientPriority={home.openIngredientPriority}
      onOpenShoppingIntake={() => home.openShoppingIntake()}
      onOpenFamilyActivity={home.openFamilyActivity}
      onOpenFullWeek={home.openFoodPlanWeek}
      onRetryHighlights={home.retryHomeHighlights}
      onRetryRecommendations={home.retryHomeRecommendations}
      onRetryFoodPlan={home.retryHomeFoodPlan}
      onOpenReconciliation={home.openReconciliation}
      onFoodPlanPreviousWeek={home.foodPlanWeekNavigation.previousWeek}
      onFoodPlanCurrentWeek={home.foodPlanWeekNavigation.currentWeek}
      onFoodPlanNextWeek={home.foodPlanWeekNavigation.nextWeek}
      onOverlayDataNeedsChange={home.onOverlayDataNeedsChange}
    />
  );
}

function EatRouteComposer({
  navigation,
  shell,
  session,
  queries,
  mutations,
  mealRecord,
  eat,
}: Pick<
  AppWorkspaceRouteCompositionProps,
  'navigation' | 'shell' | 'session' | 'queries' | 'mutations' | 'mealRecord' | 'eat'
>) {
  const { resultState } = mealRecord;
  const taskResolutionArgs = useAppEatTaskResolutionArgs({
    task: navigation.state.eat.task,
    recipes: queries.eatTaskRecipes,
    foods: queries.eatTaskFoods,
    planDetail: queries.foodPlanDetail,
    mealLogs: queries.mealLogs,
    mealLogDetail: queries.mealLogDetail,
    recipesQuery: queries.eatTaskRecipesQuery,
    foodsQuery: queries.eatTaskFoodsQuery,
    planDetailQuery: queries.foodPlanDetailQuery,
    mealLogsQuery: queries.mealLogsQuery,
    mealLogDetailQuery: queries.needsMealLogDetailFallback ? queries.mealLogDetailQuery : undefined,
    mealLogsFetching: queries.mealLogsQuery.isFetching,
  });

  const taskBodyArgs = useAppEatTaskBodyArgs({
    data: {
      recipes: queries.eatTaskRecipes,
      foods: queries.eatTaskFoods,
      ingredients: queries.ingredients,
      inventoryItems: queries.inventoryItems,
      inventoryStates: queries.inventoryStates,
      mealLogs: queries.mealLogs,
      foodPlanItems: queries.foodPlanItems,
      members: queries.members,
      isPhoneViewport: shell.isPhoneViewport,
      sessionScope:
        session.user?.id && session.membership?.family_id
          ? { userId: session.user.id, familyId: session.membership.family_id }
          : null,
    },
    pending: {
      isRecordingMeal: mutations.recordMealMutation.isPending,
      isCompletingPlan: mutations.completeFoodPlanItemMutation.isPending,
      isUpdatingPlan:
        mutations.createFoodPlanItemMutation.isPending
        || mutations.updateFoodPlanItemMutation.isPending
        || mutations.deleteFoodPlanItemMutation.isPending,
      isCookingRecipe: mutations.cookRecipeMutation.isPending,
      isRevertingCookLog: mutations.revertRecipeCookLogMutation.isPending,
      isCreatingShopping: mutations.createShoppingMutation.isPending,
      isSavingFood: mutations.updateFoodMutation.isPending,
      isArchivingFood: mutations.archiveFoodMutation.isPending || mutations.restoreFoodMutation.isPending,
      isDeletingFood: mutations.deleteFoodMutation.isPending,
      isUpdatingRecipe: mutations.updateRecipeMutation.isPending,
      isArchivingRecipe: mutations.archiveRecipeMutation.isPending || mutations.restoreRecipeMutation.isPending,
      isDeletingRecipe: mutations.deleteRecipeMutation.isPending,
      isRecipesFallbackLoading: queries.eatTaskRecipesQuery.isLoading,
      isRecipesFallbackError: queries.eatTaskRecipesQuery.isError,
      isUpdatingMeal: mutations.updateMealMutation.isPending,
      isDeletingMeal: mutations.deleteMealMutation.isPending,
    },
    actions: {
      cookRecipe: (recipeId, payload) =>
        mutations.cookRecipeMutation.mutateAsync({ recipeId, payload }),
      previewCookRecipe: (recipeId, payload) =>
        mutations.previewCookRecipeMutation.mutateAsync({ recipeId, payload }),
      revertRecipeCookLog: (cookLogId) =>
        mutations.revertRecipeCookLogMutation.mutateAsync(cookLogId),
      updateFoodPlanItem: (itemId, payload) =>
        mutations.updateFoodPlanItemMutation.mutateAsync({ itemId, payload }),
      deleteFoodPlanItem: (itemId, expectedRowVersion) =>
        mutations.deleteFoodPlanItemMutation.mutateAsync({ itemId, expectedRowVersion }),
      createFoodPlanItem: (payload) => mutations.createFoodPlanItemMutation.mutateAsync(payload),
      updateFood: (foodId, payload) => mutations.updateFoodMutation.mutateAsync({ foodId, payload }),
      archiveFood: (foodId, expectedRowVersion) =>
        mutations.archiveFoodMutation.mutateAsync({ foodId, expectedRowVersion }),
      restoreFood: (foodId, expectedRowVersion) =>
        mutations.restoreFoodMutation.mutateAsync({ foodId, expectedRowVersion }),
      deleteFood: (foodId, expectedRowVersion) =>
        mutations.deleteFoodMutation.mutateAsync({ foodId, expectedRowVersion }),
      updateRecipe: (recipeId, payload) =>
        mutations.updateRecipeMutation.mutateAsync({ recipeId, payload }),
      archiveRecipe: (recipeId, expectedRowVersion) =>
        mutations.archiveRecipeMutation.mutateAsync({ recipeId, expectedRowVersion }),
      restoreRecipe: (recipeId, expectedRowVersion) =>
        mutations.restoreRecipeMutation.mutateAsync({ recipeId, expectedRowVersion }),
      deleteRecipe: (recipeId, expectedRowVersion) =>
        mutations.deleteRecipeMutation.mutateAsync({ recipeId, expectedRowVersion }),
      updateMealLog: (mealLogId, payload) =>
        mutations.updateMealMutation.mutateAsync({ mealLogId, payload }),
      deleteMealLog: (mealLogId, expectedRowVersion) =>
        mutations.deleteMealMutation.mutateAsync({ mealLogId, expectedRowVersion }),
      updateMealComposition: (mealLogId, payload) =>
        mutations.updateMealCompositionMutation.mutateAsync({ mealLogId, payload }),
      revertMealRecordOperation: (operationId) =>
        mutations.revertMealRecordMutation.mutateAsync(operationId),
      createShoppingItem: (payload) => mutations.createShoppingMutation.mutateAsync(payload),
      recordMeal: (payload) => mutations.recordMealMutation.mutateAsync(payload),
      completeFoodPlanItem: (itemId, payload) =>
        mutations.completeFoodPlanItemMutation.mutateAsync({ itemId, payload }),
      onRecordSuccess: (response) => resultState.publishRecordResult(response),
      onClose: navigation.closeTask,
      onOpenLogs: () => navigation.navigate({ workspace: 'eat', view: 'history' }),
      onNavigateRecipe: (recipeId, mode = 'view') =>
        navigation.navigate({ workspace: 'eat', view: 'recipe', recipeId, mode }),
      onStartCook: eat.startRecipeCook,
      onStartCookWithFood: eat.startCookWithFood,
      onQuickAdd: (food, mealType) => {
        navigation.navigate({
          workspace: 'eat',
          view: 'meal-create',
          source: { kind: 'direct' },
          foodId: food.id,
          date: businessDateKey(new Date(), 'Asia/Shanghai'),
          mealType,
        });
      },
      onCookCompleted: () => {
        navigation.navigate({ workspace: 'eat', view: 'history' });
      },
      onCookReverted: () => {
        navigation.closeTask();
      },
      onMealDeleted: (mealLogId) => {
        if (resultState.result?.mealLogId === mealLogId) {
          resultState.dismiss();
        }
      },
      onNotify: shell.showNotice,
      onViewMealLog: (mealLogId) => {
        navigation.navigate({ workspace: 'eat', view: 'history', mealLogId });
      },
      onCookResumePromptChange: eat.setCookResumePromptOpen,
    },
  });

  const isHistoryBaseView = navigation.state.eat.baseView === 'history';
  const needsDiscoverContent = !isHistoryBaseView || eat.cookResumePromptOpen;
  const needsHistoryContent = isHistoryBaseView;
  const mealDetailTask =
    navigation.state.eat.task?.kind === 'meal-detail' ? navigation.state.eat.task : null;
  const activeMealDetailLog = mealDetailTask
    ? (queries.mealLogs.find((meal) => meal.id === mealDetailTask.mealLogId)
      ?? (queries.mealLogDetail?.id === mealDetailTask.mealLogId
        ? queries.mealLogDetail
        : null))
    : null;

  return (
    <AppEatWorkspaceRoute
      navigation={navigation}
      taskResolutionArgs={taskResolutionArgs}
      completionPending={
        mutations.cookRecipeMutation.isPending
        || mutations.recordMealMutation.isPending
        || mutations.completeFoodPlanItemMutation.isPending
        || mutations.updateFoodPlanItemMutation.isPending
        || mutations.deleteFoodPlanItemMutation.isPending
      }
      cookResumePromptOpen={eat.cookResumePromptOpen}
      onRetryTask={() => {
        if (queries.foodsQuery.isError) void queries.foodsQuery.refetch();
        if (queries.recipesQuery.isError) void queries.recipesQuery.refetch();
        if (queries.eatTaskFoodsQuery !== queries.foodsQuery && queries.eatTaskFoodsQuery.isError) {
          void queries.eatTaskFoodsQuery.refetch();
        }
        if (queries.eatTaskRecipesQuery !== queries.recipesQuery && queries.eatTaskRecipesQuery.isError) {
          void queries.eatTaskRecipesQuery.refetch();
        }
        if (queries.foodPlanDetailQuery.isError) void queries.foodPlanDetailQuery.refetch();
        if (queries.mealLogsQuery.isError) void queries.mealLogsQuery.refetch();
        if (queries.mealLogDetailQuery.isError) void queries.mealLogDetailQuery.refetch();
      }}
      taskBodyArgs={taskBodyArgs}
      mealTaskContent={
        activeMealDetailLog ? (
          <Suspense fallback={null}>
            <AppEatMealTaskBody
              mealLog={activeMealDetailLog}
              foodPlanItems={taskBodyArgs.foodPlanItems}
              foods={taskBodyArgs.foods}
              members={taskBodyArgs.members}
              isUpdatingMeal={taskBodyArgs.isUpdatingMeal}
              isDeletingMeal={taskBodyArgs.isDeletingMeal}
              updateMealLog={taskBodyArgs.updateMealLog}
              deleteMealLog={taskBodyArgs.deleteMealLog}
              updateMealComposition={taskBodyArgs.updateMealComposition}
              revertMealRecordOperation={taskBodyArgs.revertMealRecordOperation}
              revertRecipeCookLog={taskBodyArgs.revertRecipeCookLog}
              onMealDeleted={taskBodyArgs.onMealDeleted}
              onNotify={taskBodyArgs.onNotify}
              onClose={taskBodyArgs.onClose}
            />
          </Suspense>
        ) : undefined
      }
      discoverContent={
        needsDiscoverContent ? (
          <AppFoodWorkspaceRoute
            recipes={queries.recipes}
            ingredients={queries.ingredients}
            foods={queries.foods}
            inventoryItems={queries.inventoryItems}
            inventoryStates={queries.inventoryStates}
            mealLogs={queries.mealLogs}
            members={queries.members}
            foodScenes={queries.foodScenes}
            foodPlanItems={queries.foodPlanItems}
            foodPlanWeekRange={eat.foodPlanWeekRange}
            foodPlanNavigationRequest={eat.foodPlanNavigationRequest}
            isPhoneViewport={shell.isPhoneViewport}
            foodsLoading={queries.foodsQuery.isLoading}
            foodsError={queries.foodsQuery.isError ? '食物列表暂时加载失败，请稍后重试。' : null}
            onRetryFoods={() => {
              void queries.foodsQuery.refetch();
            }}
            notificationCenter={shell.mobileNotificationCenter}
            createFood={(payload) => mutations.createFoodMutation.mutateAsync(payload)}
            updateFood={(foodId, payload) => mutations.updateFoodMutation.mutateAsync({ foodId, payload })}
            updateFoodFavorite={(foodId, favorite, expectedRowVersion) =>
              mutations.toggleFavoriteMutation.mutateAsync({ foodId, favorite, expectedRowVersion })
            }
            archiveFood={(foodId, expectedRowVersion) =>
              mutations.archiveFoodMutation.mutateAsync({ foodId, expectedRowVersion })
            }
            restoreFood={(foodId, expectedRowVersion) =>
              mutations.restoreFoodMutation.mutateAsync({ foodId, expectedRowVersion })
            }
            deleteFood={(foodId, expectedRowVersion) =>
              mutations.deleteFoodMutation.mutateAsync({ foodId, expectedRowVersion })
            }
            isArchivingFood={mutations.archiveFoodMutation.isPending || mutations.restoreFoodMutation.isPending}
            isDeletingFood={mutations.deleteFoodMutation.isPending}
            createRecipe={(payload) => mutations.createRecipeMutation.mutateAsync(payload)}
            updateRecipe={(recipeId, payload) => mutations.updateRecipeMutation.mutateAsync({ recipeId, payload })}
            archiveRecipe={(recipeId, expectedRowVersion) =>
              mutations.archiveRecipeMutation.mutateAsync({ recipeId, expectedRowVersion })
            }
            restoreRecipe={(recipeId, expectedRowVersion) =>
              mutations.restoreRecipeMutation.mutateAsync({ recipeId, expectedRowVersion })
            }
            deleteRecipe={(recipeId, expectedRowVersion) =>
              mutations.deleteRecipeMutation.mutateAsync({ recipeId, expectedRowVersion })
            }
            revertRecipeCookLog={(cookLogId) => mutations.revertRecipeCookLogMutation.mutateAsync(cookLogId)}
            isArchivingRecipe={mutations.archiveRecipeMutation.isPending || mutations.restoreRecipeMutation.isPending}
            isDeletingRecipe={mutations.deleteRecipeMutation.isPending}
            isRevertingCookLog={mutations.revertRecipeCookLogMutation.isPending}
            recordMeal={(payload) => mutations.recordMealMutation.mutateAsync(payload)}
            loadMealCandidates={mealRecord.loadMealCandidates}
            onRecordSuccess={(response) => resultState.publishRecordResult(response)}
            recordResult={resultState.result}
            isRevertingRecord={resultState.isReverting}
            isRatingRecord={resultState.isRating}
            recordRevertError={resultState.revertError}
            recordRateError={resultState.rateError}
            onRevertRecord={() => void resultState.revert()}
            onViewRecord={() => resultState.viewMeal()}
            onRateRecord={(rating) => resultState.rate(rating)}
            onDismissRecord={() => resultState.dismiss()}
            completeFoodPlanItem={(itemId, payload) =>
              mutations.completeFoodPlanItemMutation.mutateAsync({ itemId, payload })
            }
            updateMealLog={(mealLogId, payload) => mutations.updateMealMutation.mutateAsync({ mealLogId, payload })}
            shoppingItems={queries.shoppingItems}
            createShoppingItem={(payload) => mutations.createShoppingMutation.mutateAsync(payload)}
            updateShoppingItem={(itemId, payload) => mutations.updateShoppingMutation.mutateAsync({ itemId, payload })}
            isCreatingShopping={mutations.createShoppingMutation.isPending}
            createFoodPlanItem={(payload) => mutations.createFoodPlanItemMutation.mutateAsync(payload)}
            updateFoodPlanItem={(itemId, payload) => mutations.updateFoodPlanItemMutation.mutateAsync({ itemId, payload })}
            deleteFoodPlanItem={(itemId, expectedRowVersion) =>
              mutations.deleteFoodPlanItemMutation.mutateAsync({ itemId, expectedRowVersion })
            }
            createFoodScene={(payload) => mutations.createFoodSceneMutation.mutateAsync(payload)}
            updateFoodScene={(sceneId, payload) => mutations.updateFoodSceneMutation.mutateAsync({ sceneId, payload })}
            deleteFoodScene={(sceneId) => mutations.deleteFoodSceneMutation.mutateAsync(sceneId)}
            onStartRecipe={eat.startRecipeCook}
            navigate={navigation.navigate}
            onOpenLogs={() => navigation.navigate({ workspace: 'eat', view: 'history' })}
            onFoodPlanPreviousWeek={eat.foodPlanWeekNavigation.previousWeek}
            onFoodPlanCurrentWeek={eat.foodPlanWeekNavigation.currentWeek}
            onFoodPlanNextWeek={eat.foodPlanWeekNavigation.nextWeek}
            isSavingFood={mutations.createFoodMutation.isPending || mutations.updateFoodMutation.isPending}
            isCreatingRecipe={mutations.createRecipeMutation.isPending}
            isUpdatingRecipe={mutations.updateRecipeMutation.isPending}
            isUpdatingFavorite={mutations.toggleFavoriteMutation.isPending}
            isQuickAdding={mutations.recordMealMutation.isPending}
            isCompletingPlan={mutations.completeFoodPlanItemMutation.isPending}
            isUpdatingPlan={
              mutations.createFoodPlanItemMutation.isPending
              || mutations.updateFoodPlanItemMutation.isPending
              || mutations.deleteFoodPlanItemMutation.isPending
            }
            isUpdatingScene={
              mutations.createFoodSceneMutation.isPending
              || mutations.updateFoodSceneMutation.isPending
              || mutations.deleteFoodSceneMutation.isPending
            }
            isUpdatingMeal={mutations.updateMealMutation.isPending}
          />
        ) : undefined
      }
      historyContent={
        needsHistoryContent ? (
          <AppMealLogWorkspaceRoute
            isPhoneViewport={shell.isPhoneViewport}
            foodPlanItems={queries.foodPlanItems}
            members={queries.members}
            recentMeals={queries.mealLogs}
            totalMealCount={queries.mealLogsTotalCount}
            hasMoreMeals={queries.hasMoreMealLogs}
            isLoadingMoreMeals={queries.isLoadingMoreMealLogs}
            loadMoreMealsError={queries.loadMoreMealLogsError}
            onLoadMoreMeals={queries.loadMoreMealLogs}
            foods={queries.foods}
            isLoadingMeals={queries.mealLogsQuery.isLoading}
            mealLogsError={queries.mealLogsQuery.isError && queries.mealLogsQuery.data === undefined}
            onRetryMealLogs={() => {
              void queries.mealLogsQuery.refetch();
            }}
            mealInsights={queries.mealInsights}
            mealInsightsStatus={
              queries.mealInsightsQuery.isError
                ? 'error'
                : queries.mealInsightsQuery.isLoading || queries.mealInsightsQuery.isPending
                  ? 'loading'
                  : queries.mealInsightsQuery.isSuccess
                    ? 'success'
                    : 'idle'
            }
            onRetryMealInsights={() => {
              void queries.mealInsightsQuery.refetch();
            }}
            isUpdatingMeal={mutations.updateMealMutation.isPending}
            isDeletingMeal={mutations.deleteMealMutation.isPending}
            notificationCenter={shell.mobileNotificationCenter}
            focusMealLogId={navigation.state.eat.task?.kind === 'meal-detail' ? navigation.state.eat.task.mealLogId : null}
            updateMealLog={(mealLogId, payload) => mutations.updateMealMutation.mutateAsync({ mealLogId, payload })}
            deleteMealLog={(mealLogId, expectedRowVersion) =>
              mutations.deleteMealMutation.mutateAsync({ mealLogId, expectedRowVersion })
            }
            revertMealRecordOperation={(operationId) =>
              mutations.revertMealRecordMutation.mutateAsync(operationId)
            }
            revertRecipeCookLog={(cookLogId) =>
              mutations.revertRecipeCookLogMutation.mutateAsync(cookLogId)
            }
            onNotify={shell.showNotice}
            onBackHome={() => navigation.navigate({ workspace: 'home' })}
            onBackToEat={() => navigation.navigate({ workspace: 'eat', view: 'discover' })}
            onRecordMeal={() =>
              navigation.navigate({
                workspace: 'eat',
                view: 'meal-create',
                source: { kind: 'direct' },
                date: businessDateKey(new Date(), 'Asia/Shanghai'),
                mealType: mealTypeFromBusinessInstant(),
              })
            }
            recordResult={resultState.result}
            isRevertingRecord={resultState.isReverting}
            isRatingRecord={resultState.isRating}
            recordRevertError={resultState.revertError}
            recordRateError={resultState.rateError}
            onRevertRecord={() => void resultState.revert()}
            onViewRecord={() => resultState.viewMeal()}
            onRateRecord={(rating) => resultState.rate(rating)}
            onDismissRecord={() => resultState.dismiss()}
            updateMealComposition={(mealLogId, payload) =>
              mutations.updateMealCompositionMutation.mutateAsync({ mealLogId, payload })
            }
            refetchMealLog={async (mealLogId) => {
              try {
                return await api.getMealLog(mealLogId);
              } catch (reason) {
                if (isApiError(reason) && reason.status === 404) {
                  return null;
                }
                throw reason;
              }
            }}
          />
        ) : undefined
      }
    />
  );
}

function IngredientRouteComposer({
  shell,
  queries,
  mutations,
  mealRecord,
  ingredients,
}: Pick<
  AppWorkspaceRouteCompositionProps,
  'shell' | 'queries' | 'mutations' | 'mealRecord' | 'ingredients'
>) {
  const { resultState } = mealRecord;

  return (
    <AppIngredientWorkspaceRoute
      isPhoneViewport={shell.isPhoneViewport}
      ingredients={queries.ingredients}
      foods={queries.foods}
      foodsReadError={queries.foodsQuery.isError && queries.foodsQuery.data === undefined}
      onRetryFoodsRead={() => {
        void queries.foodsQuery.refetch();
      }}
      ingredientsReadError={queries.ingredientsQuery.isError}
      inventoryReadError={queries.inventoryQuery.isError || queries.inventoryStatesQuery.isError}
      shoppingReadError={queries.shoppingQuery.isError}
      onRetryWorkspaceRead={() => {
        if (queries.ingredientsQuery.isError) void queries.ingredientsQuery.refetch();
        if (queries.inventoryQuery.isError) void queries.inventoryQuery.refetch();
        if (queries.inventoryStatesQuery.isError) void queries.inventoryStatesQuery.refetch();
        if (queries.shoppingQuery.isError) void queries.shoppingQuery.refetch();
      }}
      inventoryItems={queries.inventoryItems}
      inventoryStates={queries.inventoryStates}
      shoppingItems={queries.shoppingItems}
      doneShoppingTotalCount={queries.doneShoppingTotalCount}
      hasMoreDoneShopping={queries.hasMoreDoneShopping}
      isLoadingMoreDoneShopping={queries.isLoadingMoreDoneShopping}
      loadMoreDoneShoppingError={queries.loadMoreDoneShoppingError}
      onLoadMoreDoneShopping={queries.loadMoreDoneShopping}
      recipes={queries.recipes}
      recordMeal={(payload) => mutations.recordMealMutation.mutateAsync(payload)}
      loadMealCandidates={mealRecord.loadMealCandidates}
      onRecordSuccess={(response) => resultState.publishRecordResult(response)}
      recordResult={resultState.result}
      isRevertingRecord={resultState.isReverting}
      isRatingRecord={resultState.isRating}
      recordRevertError={resultState.revertError}
      recordRateError={resultState.rateError}
      onRevertRecord={() => void resultState.revert()}
      onViewRecord={() => resultState.viewMeal()}
      onRateRecord={(rating) => resultState.rate(rating)}
      onDismissRecord={() => resultState.dismiss()}
      isRecordingMeal={mutations.recordMealMutation.isPending}
      openShoppingIntake={ingredients.openShoppingIntake}
      openReconciliation={ingredients.openReconciliation}
      openOperationHistory={ingredients.openOperationHistory}
      operationBanner={
        ingredients.recentBannerOperation ? (
          <InventoryOperationBanner
            operation={ingredients.recentBannerOperation}
            busy={ingredients.inventoryRevertPending}
            onView={(operationId) => ingredients.openOperationHistory(operationId)}
            onRevert={(operationId) => {
              void ingredients.handleRevertInventoryOperation(operationId);
            }}
            onOpenHistory={() => ingredients.openOperationHistory()}
          />
        ) : null
      }
      notificationCenter={shell.mobileNotificationCenter}
      navigationRequest={ingredients.ingredientNavigationRequest}
      onNavigationRequestConsumed={ingredients.consumeIngredientNavigationRequest}
      createIngredient={(payload) => mutations.createIngredientMutation.mutateAsync(payload)}
      updateIngredient={(ingredientId, payload) =>
        mutations.updateIngredientMutation.mutateAsync({ ingredientId, payload })
      }
      transitionIngredientTrackingMode={(ingredientId, payload) =>
        mutations.transitionIngredientTrackingModeMutation.mutateAsync({ ingredientId, payload })
      }
      archiveIngredient={(ingredientId, expectedRowVersion) =>
        mutations.archiveIngredientMutation.mutateAsync({ ingredientId, expectedRowVersion })
      }
      restoreIngredient={(ingredientId, expectedRowVersion) =>
        mutations.restoreIngredientMutation.mutateAsync({ ingredientId, expectedRowVersion })
      }
      deleteIngredient={(ingredientId, expectedRowVersion) =>
        mutations.deleteIngredientMutation.mutateAsync({ ingredientId, expectedRowVersion })
      }
      isArchivingIngredient={
        mutations.archiveIngredientMutation.isPending || mutations.restoreIngredientMutation.isPending
      }
      isDeletingIngredient={mutations.deleteIngredientMutation.isPending}
      createInventory={(payload) => mutations.createInventoryMutation.mutateAsync(payload)}
      upsertInventoryState={(ingredientId, payload) =>
        mutations.upsertInventoryStateMutation.mutateAsync({ ingredientId, payload })
      }
      snoozeStateExpiryAlert={(ingredientId, payload) =>
        mutations.snoozeStateExpiryAlertMutation.mutateAsync({ ingredientId, payload })
      }
      correctStateExpiryDate={(ingredientId, payload) =>
        mutations.correctStateExpiryDateMutation.mutateAsync({ ingredientId, payload })
      }
      setInventoryStateAbsent={(ingredientId, payload) =>
        mutations.setInventoryStateAbsentMutation.mutateAsync({ ingredientId, payload })
      }
      consumeInventory={(payload) => mutations.consumeInventoryMutation.mutateAsync(payload)}
      disposeInventory={(payload) => mutations.disposeInventoryMutation.mutateAsync(payload)}
      disposeExpiredInventory={(payload) => mutations.disposeExpiredInventoryMutation.mutateAsync(payload)}
      snoozeInventoryExpiryAlerts={(payload) => mutations.snoozeInventoryExpiryAlertsMutation.mutateAsync(payload)}
      correctInventoryExpiryDate={(inventoryItemId, payload) =>
        mutations.correctInventoryExpiryDateMutation.mutateAsync({ inventoryItemId, payload })
      }
      createShoppingItem={(payload) => mutations.createShoppingMutation.mutateAsync(payload)}
      updateShoppingItem={(payload) => mutations.updateShoppingMutation.mutateAsync(payload)}
      deleteShoppingItem={(itemId, expectedRowVersion) =>
        mutations.deleteShoppingMutation.mutateAsync({ itemId, expectedRowVersion })
      }
      clearCompletedShopping={() => mutations.clearCompletedShoppingMutation.mutateAsync()}
      isCreatingIngredient={mutations.createIngredientMutation.isPending}
      isUpdatingIngredient={mutations.updateIngredientMutation.isPending}
      isCreatingInventory={
        mutations.createInventoryMutation.isPending
        || mutations.upsertInventoryStateMutation.isPending
        || mutations.setInventoryStateAbsentMutation.isPending
      }
      isConsumingInventory={mutations.consumeInventoryMutation.isPending}
      isDisposingInventory={mutations.disposeInventoryMutation.isPending}
      isDisposingExpiredInventory={
        mutations.disposeExpiredInventoryMutation.isPending
        || mutations.snoozeInventoryExpiryAlertsMutation.isPending
        || mutations.correctInventoryExpiryDateMutation.isPending
        || mutations.snoozeStateExpiryAlertMutation.isPending
        || mutations.correctStateExpiryDateMutation.isPending
        || mutations.setInventoryStateAbsentMutation.isPending
      }
      isCreatingShopping={mutations.createShoppingMutation.isPending}
      isUpdatingShopping={
        mutations.updateShoppingMutation.isPending || mutations.deleteShoppingMutation.isPending
      }
      isDeletingShopping={mutations.deleteShoppingMutation.isPending}
      isClearingCompletedShopping={mutations.clearCompletedShoppingMutation.isPending}
    />
  );
}

function AiRouteComposer({
  navigation,
  shell,
  session,
  queries,
  mutations,
}: Pick<AppWorkspaceRouteCompositionProps, 'navigation' | 'shell' | 'session' | 'queries' | 'mutations'>) {
  return (
    <AppAiWorkspaceRoute
      familyId={queries.family?.id ?? session.membership?.family_id ?? ''}
      conversations={queries.aiConversations}
      isLoading={queries.aiConversationsQuery.isLoading}
      currentUser={session.user}
      isPhoneViewport={shell.isPhoneViewport}
      routeConversationId={navigation.state.ai.conversationId}
      onSyncConversationUrl={(conversationId) => {
        navigation.navigate(
          { workspace: 'ai', view: 'conversation', conversationId },
          null,
          { replace: true },
        );
      }}
      createFoodPlanItem={(payload) => mutations.createFoodPlanItemMutation.mutateAsync(payload)}
      isCreatingFoodPlanItem={mutations.createFoodPlanItemMutation.isPending}
      onBackHome={() => navigation.navigate({ workspace: 'home' })}
      onNavigate={navigation.navigate}
    />
  );
}

function FamilyRouteComposer({
  navigation,
  shell,
  session,
  queries,
  family,
}: Pick<AppWorkspaceRouteCompositionProps, 'navigation' | 'shell' | 'session' | 'queries' | 'family'>) {
  const { settings, viewModel } = family;

  return (
    <AppFamilyWorkspaceRoute
      state={navigation.state}
      isOwner={session.isOwner}
      family={queries.family ?? null}
      isFamilyLoading={queries.familyQuery.isLoading}
      familyQueryError={queries.familyQuery.error}
      onRetryFamily={() => {
        void queries.familyQuery.refetch();
      }}
      members={queries.members}
      currentUser={session.currentUser}
      membership={session.membership}
      familyHeroImageUrl={viewModel.familyHeroImageUrl}
      familyStatCards={viewModel.familyStatCards}
      currentUserRecentLogs={viewModel.currentUserRecentLogs}
      familyOwnerMember={viewModel.familyOwnerMember}
      activityQuery={family.familyActivityQuery}
      activityPhase={viewModel.activityPhase}
      isPhoneViewport={shell.isPhoneViewport}
      notificationCenter={shell.mobileNotificationCenter}
      overlayMode={settings.overlayMode}
      editingMember={family.editingMember}
      inviteForm={settings.inviteForm}
      profileForm={settings.profileForm}
      memberEditForm={settings.memberEditForm}
      passwordForm={settings.passwordForm}
      familyForm={settings.familyForm}
      isCreatingMember={settings.isCreatingMember}
      isUpdatingProfile={settings.isUpdatingProfile}
      isUpdatingMember={settings.isUpdatingMember}
      isMutatingMemberLifecycle={settings.isMutatingMemberLifecycle}
      isUpdatingPassword={settings.isUpdatingPassword}
      isUpdatingFamily={settings.isUpdatingFamily}
      inviteFormError={settings.inviteFormError}
      passwordFormError={settings.passwordFormError}
      familyFormError={settings.familyFormError}
      profileFormError={settings.profileFormError}
      memberEditFormError={settings.memberEditFormError}
      memberLifecycleError={settings.memberLifecycleError}
      resetPasswordResult={settings.resetPasswordResult}
      profileImageControls={settings.profileImageControls}
      familyImageControls={settings.familyImageControls}
      resolveAssetUrl={shell.resolveDashboardAssetUrl}
      onOverlayChange={settings.setOverlayMode}
      onNavigate={navigation.navigate}
      onMemberEdit={settings.openMemberEdit}
      onInviteFormChange={settings.setInviteForm}
      onProfileFormChange={settings.setProfileForm}
      onMemberEditFormChange={settings.setMemberEditForm}
      onPasswordFormChange={settings.setPasswordForm}
      onFamilyFormChange={settings.setFamilyForm}
      onInviteSubmit={settings.submitInvite}
      onProfileSubmit={settings.submitProfile}
      onMemberEditSubmit={settings.submitMemberEdit}
      onDisableMember={settings.disableMember}
      onEnableMember={settings.enableMember}
      onRemoveMember={settings.removeMember}
      onTransferOwnership={settings.transferOwnership}
      onResetMemberPassword={settings.resetMemberPassword}
      onPasswordSubmit={settings.submitPassword}
      onFamilySubmit={settings.submitFamily}
      onLogout={shell.handleLogout}
    />
  );
}

export function AppWorkspaceRouteComposition(props: AppWorkspaceRouteCompositionProps) {
  return (
    <AppWorkspaceRouter
      navigationState={props.navigation.state}
      render={(route) => {
        switch (route.workspace) {
          case 'home':
            return (
              <HomeRouteComposer
                navigation={props.navigation}
                shell={props.shell}
                queries={props.queries}
                mutations={props.mutations}
                mealRecord={props.mealRecord}
                home={props.home}
              />
            );
          case 'eat':
            return (
              <EatRouteComposer
                navigation={props.navigation}
                shell={props.shell}
                session={props.session}
                queries={props.queries}
                mutations={props.mutations}
                mealRecord={props.mealRecord}
                eat={props.eat}
              />
            );
          case 'ingredients':
            return (
              <IngredientRouteComposer
                shell={props.shell}
                queries={props.queries}
                mutations={props.mutations}
                mealRecord={props.mealRecord}
                ingredients={props.ingredients}
              />
            );
          case 'ai':
            return (
              <AiRouteComposer
                navigation={props.navigation}
                shell={props.shell}
                session={props.session}
                queries={props.queries}
                mutations={props.mutations}
              />
            );
          case 'family':
            return (
              <FamilyRouteComposer
                navigation={props.navigation}
                shell={props.shell}
                session={props.session}
                queries={props.queries}
                family={props.family}
              />
            );
        }
      }}
    />
  );
}
