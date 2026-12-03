import { api, isApiError } from '../api/client';
import { AppWorkspaceRouter } from './AppWorkspaceRouter';
import { AppAiWorkspaceRoute } from './AppAiWorkspaceRoute';
import { AppFoodWorkspaceRoute } from './AppFoodWorkspaceRoute';
import { AppIngredientWorkspaceRoute } from './AppIngredientWorkspaceRoute';
import { AppHomeWorkspaceRoute } from './AppHomeWorkspaceRoute';
import { AppEatWorkspaceRoute } from './AppEatWorkspaceRoute';
import { AppMealLogWorkspaceRoute } from './AppMealLogWorkspaceRoute';
import { AppFamilyWorkspaceRoute } from './AppFamilyWorkspaceRoute';
import { InventoryOperationBanner } from '../features/inventory/InventoryOperationBanner';
import { useAppEatTaskBodyArgs } from './useAppEatTaskBodyArgs';
import { useAppEatTaskResolutionArgs } from './useAppEatTaskResolutionArgs';
import { HomeInventoryFeedback } from '../features/home/HomeInventoryFeedback';
import type { HomeInventoryReadState } from '../features/home/homeInventoryReadState';
import { mealTypeFromBusinessInstant } from '../features/meals/MealComposerModel';

export function AppWorkspaceRouteComposition({ context, inventoryRevertPending, homeInventoryReadState, onRetryHomeInventory }: {
  context: any;
  inventoryRevertPending: boolean;
  homeInventoryReadState: HomeInventoryReadState;
  onRetryHomeInventory: () => void;
}) {
  const {
    navigation, recipes, foods, ingredients, inventoryItems, mealLogs, foodPlanItems, members,
    eatTaskRecipes, eatTaskFoods, eatTaskRecipesQuery, eatTaskFoodsQuery,
    foodPlanDetail, foodPlanDetailQuery, recipesQuery, foodsQuery, mealLogsQuery, needsMealLogDetailFallback, mealLogDetailQuery, mealLogDetail, mealLogsFetching,
    ingredientsQuery, inventoryQuery, inventoryStatesQuery, shoppingQuery,
    mealRecordResultState, cookRecipeMutation, recordMealMutation, completeFoodPlanItemMutation,
    updateFoodPlanItemMutation, deleteFoodPlanItemMutation, createFoodPlanItemMutation, createShoppingMutation,
    updateFoodMutation, updateRecipeMutation, createFoodMutation, toggleFavoriteMutation, createRecipeMutation,
    updateMealMutation, foodScenes, foodPlanWeekRange, foodPlanNavigationRequest, isPhoneViewport,
    handleLogout, inventoryStates, shoppingItems, doneShoppingTotalCount, hasMoreDoneShopping, isLoadingMoreDoneShopping, loadMoreDoneShoppingError, loadMoreDoneShopping,
    mealLogsTotalCount, hasMoreMealLogs, isLoadingMoreMealLogs, loadMoreMealLogsError, loadMoreMealLogs, mealInsights, mealInsightsQuery, aiConversations, aiConversationsQuery,
    dashboardPlanDays, previewCookRecipeMutation, revertRecipeCookLogMutation, businessDateKey, updateShoppingMutation,
    createFoodSceneMutation, updateFoodSceneMutation, deleteFoodSceneMutation, updateMealCompositionMutation,
    openOperationHistory, recentBannerOperation, handleRevertInventoryOperation,
    ingredientNavigationRequest, consumeIngredientNavigationRequest, createIngredientMutation,
    updateIngredientMutation, transitionIngredientTrackingModeMutation, archiveIngredientMutation, restoreIngredientMutation,
    archiveFoodMutation, restoreFoodMutation, archiveRecipeMutation, restoreRecipeMutation, createInventoryMutation,
    upsertInventoryStateMutation, snoozeStateExpiryAlertMutation, correctStateExpiryDateMutation,
    setInventoryStateAbsentMutation, consumeInventoryMutation, disposeExpiredInventoryMutation,
    snoozeInventoryExpiryAlertsMutation, correctInventoryExpiryDateMutation, deleteShoppingMutation,
    mobileNotificationCenter, inventoryAlerts, dashboardStats, desktopRecommendations, mobileRecommendations,
    dashboardRecommendationItems, homeRequiredActions, hasMoreHomeActions,
    foodRecommendations, homeRecommendationsState, homeWeekPlanState, homeHighlightsViewModel,
    selectedDashboardPlanDay, selectedPlanSummary, homeBusinessDateKey,
    recordMeal, loadMealCandidates, showNextDesktopRecommendations, showNextMobileRecommendation,
    startRecommendedRecipe, setSelectedDashboardPlanDate, openHomePlanAddDialog,
    openHomePlanAddEmptyDialog, openHomePlanDetail, handleOpenActionGroup,
    openIngredientsCatalog, openIngredientShopping, openFoodShopping, openIngredientCreate, openIngredientPriority, openShoppingIntake,
    openFamilyActivity, openFoodPlanWeek, retryHomeHighlights, retryHomeRecommendations, retryHomeFoodPlan, openReconciliation,
    foodPlanWeekNavigation, startRecipeCook, startCookWithFood, setCookResumePromptOpen, cookResumePromptOpen,
    user, membership, family, familyQuery, familyQueryError, currentUser, familyHeroImageUrl, familyStatCards,
    currentUserRecentLogs, familyOwnerMember, familyActivityQuery, familyActivityPhase, isOwner,
    editingMember, familyOverlayMode, inviteForm, profileForm, memberEditForm, passwordForm, familyForm,
    isCreatingMember, isUpdatingProfile, isUpdatingMember, isMutatingMemberLifecycle, isUpdatingPassword, isUpdatingFamily,
    inviteFormError, passwordFormError, familyFormError, profileFormError, memberEditFormError, memberLifecycleError, resetPasswordResult,
    profileImageControls, familyImageControls, sidebarFamilyName, sidebarMotto, sidebarLocation,
    sidebarMemberLabel, sidebarActivityLabel, resolveDashboardAssetUrl, setFamilyOverlayMode,
    setInviteForm, setProfileForm, setMemberEditForm, setPasswordForm, setFamilyForm, openMemberEdit,
    submitInvite, submitProfile, submitMemberEdit, disableMember, enableMember, removeMember, transferOwnership, resetMemberPassword,
    submitPassword, submitFamily,
    openGlobalSearch, globalSearchOpen, setGlobalSearchOpen, handleGlobalSearchSelect, showNotice,
  } = context;
  return (
        <AppWorkspaceRouter navigationState={navigation.state} routes={{

          home: (
          <AppHomeWorkspaceRoute
            isPhoneViewport={isPhoneViewport}
            inventoryFeedback={homeInventoryReadState.canSuggest ? undefined : <HomeInventoryFeedback state={homeInventoryReadState} onRetry={onRetryHomeInventory} />}
            sidebarFamilyName={sidebarFamilyName}
            sidebarMotto={sidebarMotto}
            sidebarLocation={sidebarLocation}
            sidebarMemberLabel={sidebarMemberLabel}
            sidebarActivityLabel={sidebarActivityLabel}
            inventoryAlerts={inventoryAlerts}
            notificationCenter={mobileNotificationCenter}
            dashboardStats={dashboardStats}
            desktopRecommendations={desktopRecommendations}
            mobileRecommendations={mobileRecommendations}
            recommendationCount={dashboardRecommendationItems.length}
            foodRecommendations={foodRecommendations}
            recommendationsState={homeRecommendationsState}
            weekPlanState={homeWeekPlanState}
            requiredActions={homeRequiredActions}
            hasMoreHomeActions={hasMoreHomeActions}
            compactPlanDays={dashboardPlanDays}
            selectedDashboardPlanDay={selectedDashboardPlanDay}
            selectedPlanSummary={selectedPlanSummary}
            homeHighlights={homeHighlightsViewModel}
            foods={foods}
            recipes={recipes}
            ingredients={ingredients}
            mealLogs={mealLogs}
            inventoryItems={inventoryItems}
            inventoryStates={inventoryStates}
            isQuickAdding={recordMealMutation.isPending}
            isCreatingFoodPlanItem={createFoodPlanItemMutation.isPending}
            resolveAssetUrl={resolveDashboardAssetUrl}
            businessDateKey={homeBusinessDateKey}
            recordMeal={(payload) => recordMealMutation.mutateAsync(payload)}
            loadMealCandidates={loadMealCandidates}
            onRecordSuccess={(response) => mealRecordResultState.publishRecordResult(response)}
            recordResult={mealRecordResultState.result}
            isRevertingRecord={mealRecordResultState.isReverting}
            isRatingRecord={mealRecordResultState.isRating}
            recordRevertError={mealRecordResultState.revertError}
            recordRateError={mealRecordResultState.rateError}
            onRevertRecord={() => void mealRecordResultState.revert()}
            onViewRecord={() => mealRecordResultState.viewMeal()}
            onRateRecord={(rating) => mealRecordResultState.rate(rating)}
            onDismissRecord={() => mealRecordResultState.dismiss()}
            onNavigate={navigation.navigate}
            onOpenGlobalSearch={() => setGlobalSearchOpen(true)}
            onNextDesktopRecommendations={showNextDesktopRecommendations}
            onNextMobileRecommendation={showNextMobileRecommendation}
            onStartRecommendedRecipe={startRecommendedRecipe}
            onSelectedPlanDateChange={setSelectedDashboardPlanDate}
            onHomePlanAddDialogOpen={openHomePlanAddDialog}
            onHomePlanAddEmptyDialogOpen={openHomePlanAddEmptyDialog}
            onHomePlanDetailOpen={openHomePlanDetail}
            onOpenActionGroup={handleOpenActionGroup}
            onOpenIngredientsCatalog={openIngredientsCatalog}
            onOpenIngredientShopping={openIngredientShopping}
            onOpenFoodShopping={openFoodShopping}
            onOpenIngredientCreate={openIngredientCreate}
            onOpenIngredientPriority={openIngredientPriority}
            onOpenShoppingIntake={() => openShoppingIntake()}
            onOpenFamilyActivity={openFamilyActivity}
            onOpenFullWeek={openFoodPlanWeek}
            onRetryHighlights={retryHomeHighlights}
            onRetryRecommendations={retryHomeRecommendations}
            onRetryFoodPlan={retryHomeFoodPlan}
            onOpenReconciliation={openReconciliation}
            onFoodPlanPreviousWeek={foodPlanWeekNavigation.previousWeek}
            onFoodPlanCurrentWeek={foodPlanWeekNavigation.currentWeek}
            onFoodPlanNextWeek={foodPlanWeekNavigation.nextWeek}
          />
        ),

        eat: (
            <AppEatWorkspaceRoute
              navigation={navigation}
              taskResolutionArgs={useAppEatTaskResolutionArgs({
                task: navigation.state.eat.task,
                recipes: eatTaskRecipes ?? recipes,
                foods: eatTaskFoods ?? foods,
                planDetail: foodPlanDetail,
                mealLogs,
                mealLogDetail,
                recipesQuery: eatTaskRecipesQuery ?? recipesQuery,
                foodsQuery: eatTaskFoodsQuery ?? foodsQuery,
                planDetailQuery: foodPlanDetailQuery,
                mealLogsQuery,
                mealLogDetailQuery: needsMealLogDetailFallback ? mealLogDetailQuery : undefined,
                mealLogsFetching: mealLogsQuery.isFetching,
              })}
              completionPending={
                cookRecipeMutation.isPending
                || recordMealMutation.isPending
                || completeFoodPlanItemMutation.isPending
                || updateFoodPlanItemMutation.isPending
                || deleteFoodPlanItemMutation.isPending
              }
              cookResumePromptOpen={cookResumePromptOpen}
              onRetryTask={() => {
                if (foodsQuery.isError) void foodsQuery.refetch();
                if (recipesQuery.isError) void recipesQuery.refetch();
                if (eatTaskFoodsQuery?.isError) void eatTaskFoodsQuery.refetch();
                if (eatTaskRecipesQuery?.isError) void eatTaskRecipesQuery.refetch();
                if (foodPlanDetailQuery.isError) void foodPlanDetailQuery.refetch();
                if (mealLogsQuery.isError) void mealLogsQuery.refetch();
                if (mealLogDetailQuery?.isError) void mealLogDetailQuery.refetch();
              }}
              taskBodyArgs={useAppEatTaskBodyArgs({
                data: {
                recipes: eatTaskRecipes ?? recipes,
                foods: eatTaskFoods ?? foods,
                ingredients,
                inventoryItems,
                inventoryStates,
                mealLogs,
                foodPlanItems,
                members,
                sessionScope:
                  user?.id && membership?.family_id
                    ? { userId: user.id, familyId: membership.family_id }
                    : null,
                },
                pending: {
                isRecordingMeal: recordMealMutation.isPending,
                isCompletingPlan: completeFoodPlanItemMutation.isPending,
                isUpdatingPlan:
                  createFoodPlanItemMutation.isPending
                  || updateFoodPlanItemMutation.isPending
                  || deleteFoodPlanItemMutation.isPending,
                isCookingRecipe: cookRecipeMutation.isPending,
                isRevertingCookLog: revertRecipeCookLogMutation?.isPending ?? false,
                isCreatingShopping: createShoppingMutation.isPending,
                isSavingFood: updateFoodMutation.isPending,
                isArchivingFood: Boolean(archiveFoodMutation?.isPending || restoreFoodMutation?.isPending),
                isUpdatingRecipe: updateRecipeMutation.isPending,
                isArchivingRecipe: Boolean(archiveRecipeMutation?.isPending || restoreRecipeMutation?.isPending),
                isRecipesFallbackLoading: Boolean(eatTaskRecipesQuery?.isLoading),
                isRecipesFallbackError: Boolean(eatTaskRecipesQuery?.isError),
                isUpdatingMeal: updateMealMutation.isPending,
                },
                actions: {
                cookRecipe: (recipeId, payload) =>
                  cookRecipeMutation.mutateAsync({ recipeId, payload }),
                previewCookRecipe: (recipeId, payload) =>
                  previewCookRecipeMutation.mutateAsync({ recipeId, payload }),
                revertRecipeCookLog: revertRecipeCookLogMutation
                  ? (cookLogId) => revertRecipeCookLogMutation.mutateAsync(cookLogId)
                  : undefined,
                updateFoodPlanItem: (itemId, payload) =>
                  updateFoodPlanItemMutation.mutateAsync({ itemId, payload }),
                deleteFoodPlanItem: (itemId, expectedRowVersion) =>
                  deleteFoodPlanItemMutation.mutateAsync({ itemId, expectedRowVersion }),
                createFoodPlanItem: (payload) => createFoodPlanItemMutation.mutateAsync(payload),
                updateFood: (foodId, payload) => updateFoodMutation.mutateAsync({ foodId, payload }),
                archiveFood: archiveFoodMutation
                  ? (foodId, expectedRowVersion) => archiveFoodMutation.mutateAsync({ foodId, expectedRowVersion })
                  : undefined,
                restoreFood: restoreFoodMutation
                  ? (foodId, expectedRowVersion) => restoreFoodMutation.mutateAsync({ foodId, expectedRowVersion })
                  : undefined,
                updateRecipe: (recipeId, payload) =>
                  updateRecipeMutation.mutateAsync({ recipeId, payload }),
                archiveRecipe: archiveRecipeMutation
                  ? (recipeId, expectedRowVersion) => archiveRecipeMutation.mutateAsync({ recipeId, expectedRowVersion })
                  : undefined,
                restoreRecipe: restoreRecipeMutation
                  ? (recipeId, expectedRowVersion) => restoreRecipeMutation.mutateAsync({ recipeId, expectedRowVersion })
                  : undefined,
                updateMealLog: (mealLogId, payload) =>
                  updateMealMutation.mutateAsync({ mealLogId, payload }),
                createShoppingItem: (payload) => createShoppingMutation.mutateAsync(payload),
                recordMeal: (payload) => recordMealMutation.mutateAsync(payload),
                completeFoodPlanItem: (itemId, payload) =>
                  completeFoodPlanItemMutation.mutateAsync({ itemId, payload }),
                onRecordSuccess: (response) => mealRecordResultState.publishRecordResult(response),
                onClose: navigation.closeTask,
                onOpenLogs: () => navigation.navigate({ workspace: 'eat', view: 'history' }),
                onNavigateRecipe: (recipeId, mode = 'view') =>
                  navigation.navigate({ workspace: 'eat', view: 'recipe', recipeId, mode }),
                onStartCook: startRecipeCook,
                onStartCookWithFood: startCookWithFood,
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
                onNotify: showNotice,
                onViewMealLog: (mealLogId) => {
                  navigation.navigate({ workspace: 'eat', view: 'history', mealLogId });
                },
                onCookResumePromptChange: setCookResumePromptOpen,
                },
              })}
              discoverContent={
                <AppFoodWorkspaceRoute
                  recipes={recipes}
                  ingredients={ingredients}
                  foods={foods}
                  inventoryItems={inventoryItems}
                  inventoryStates={inventoryStates}
                  mealLogs={mealLogs}
                  members={members}
                  foodScenes={foodScenes}
                  foodPlanItems={foodPlanItems}
                  foodPlanWeekRange={foodPlanWeekRange}
                  foodPlanNavigationRequest={foodPlanNavigationRequest}
                  isPhoneViewport={isPhoneViewport}
                  foodsLoading={foodsQuery.isLoading}
                  foodsError={foodsQuery.isError ? '食物列表暂时加载失败，请稍后重试。' : null}
                  onRetryFoods={() => {
                    void foodsQuery.refetch();
                  }}
                  notificationCenter={mobileNotificationCenter}
                  createFood={(payload) => createFoodMutation.mutateAsync(payload)}
                  updateFood={(foodId, payload) => updateFoodMutation.mutateAsync({ foodId, payload })}
                  updateFoodFavorite={(foodId, favorite, expectedRowVersion) =>
                    toggleFavoriteMutation.mutateAsync({ foodId, favorite, expectedRowVersion })
                  }
                  archiveFood={archiveFoodMutation ? (foodId, expectedRowVersion) => archiveFoodMutation.mutateAsync({ foodId, expectedRowVersion }) : undefined}
                  restoreFood={restoreFoodMutation ? (foodId, expectedRowVersion) => restoreFoodMutation.mutateAsync({ foodId, expectedRowVersion }) : undefined}
                  isArchivingFood={Boolean(archiveFoodMutation?.isPending || restoreFoodMutation?.isPending)}
                  createRecipe={(payload) => createRecipeMutation.mutateAsync(payload)}
                  updateRecipe={(recipeId, payload) => updateRecipeMutation.mutateAsync({ recipeId, payload })}
                  archiveRecipe={archiveRecipeMutation ? (recipeId, expectedRowVersion) => archiveRecipeMutation.mutateAsync({ recipeId, expectedRowVersion }) : undefined}
                  restoreRecipe={restoreRecipeMutation ? (recipeId, expectedRowVersion) => restoreRecipeMutation.mutateAsync({ recipeId, expectedRowVersion }) : undefined}
                  isArchivingRecipe={Boolean(archiveRecipeMutation?.isPending || restoreRecipeMutation?.isPending)}
                  recordMeal={(payload) => recordMealMutation.mutateAsync(payload)}
                  loadMealCandidates={loadMealCandidates}
                  onRecordSuccess={(response) => mealRecordResultState.publishRecordResult(response)}
                  recordResult={mealRecordResultState.result}
                  isRevertingRecord={mealRecordResultState.isReverting}
                  isRatingRecord={mealRecordResultState.isRating}
                  recordRevertError={mealRecordResultState.revertError}
                  recordRateError={mealRecordResultState.rateError}
                  onRevertRecord={() => void mealRecordResultState.revert()}
                  onViewRecord={() => mealRecordResultState.viewMeal()}
                  onRateRecord={(rating) => mealRecordResultState.rate(rating)}
                  onDismissRecord={() => mealRecordResultState.dismiss()}
                  completeFoodPlanItem={(itemId, payload) =>
                    completeFoodPlanItemMutation.mutateAsync({ itemId, payload })
                  }
                  updateMealLog={(mealLogId, payload) => updateMealMutation.mutateAsync({ mealLogId, payload })}
                  shoppingItems={shoppingItems}
                  createShoppingItem={(payload) => createShoppingMutation.mutateAsync(payload)}
                  updateShoppingItem={(itemId, payload) => updateShoppingMutation.mutateAsync({ itemId, payload })}
                  isCreatingShopping={createShoppingMutation.isPending}
                  createFoodPlanItem={(payload) => createFoodPlanItemMutation.mutateAsync(payload)}
                  updateFoodPlanItem={(itemId, payload) => updateFoodPlanItemMutation.mutateAsync({ itemId, payload })}
                  deleteFoodPlanItem={(itemId, expectedRowVersion) =>
                    deleteFoodPlanItemMutation.mutateAsync({ itemId, expectedRowVersion })
                  }
                  createFoodScene={(payload) => createFoodSceneMutation.mutateAsync(payload)}
                  updateFoodScene={(sceneId, payload) => updateFoodSceneMutation.mutateAsync({ sceneId, payload })}
                  deleteFoodScene={(sceneId) => deleteFoodSceneMutation.mutateAsync(sceneId)}
                  onStartRecipe={startRecipeCook}
                  navigate={navigation.navigate}
                  onOpenLogs={() => navigation.navigate({ workspace: 'eat', view: 'history' })}
                  onFoodPlanPreviousWeek={foodPlanWeekNavigation.previousWeek}
                  onFoodPlanCurrentWeek={foodPlanWeekNavigation.currentWeek}
                  onFoodPlanNextWeek={foodPlanWeekNavigation.nextWeek}
                  isSavingFood={createFoodMutation.isPending || updateFoodMutation.isPending}
                  isCreatingRecipe={createRecipeMutation.isPending}
                  isUpdatingRecipe={updateRecipeMutation.isPending}
                  isUpdatingFavorite={toggleFavoriteMutation.isPending}
                  isQuickAdding={recordMealMutation.isPending}
                  isCompletingPlan={completeFoodPlanItemMutation.isPending}
                  isUpdatingPlan={createFoodPlanItemMutation.isPending || updateFoodPlanItemMutation.isPending || deleteFoodPlanItemMutation.isPending}
                  isUpdatingScene={createFoodSceneMutation.isPending || updateFoodSceneMutation.isPending || deleteFoodSceneMutation.isPending}
                  isUpdatingMeal={updateMealMutation.isPending}
                />
              }
              historyContent={
                <AppMealLogWorkspaceRoute
                  isPhoneViewport={isPhoneViewport}
                  foodPlanItems={foodPlanItems}
                  members={members}
                  recentMeals={mealLogs}
                  totalMealCount={mealLogsTotalCount}
                  hasMoreMeals={hasMoreMealLogs}
                  isLoadingMoreMeals={isLoadingMoreMealLogs}
                  loadMoreMealsError={loadMoreMealLogsError}
                  onLoadMoreMeals={loadMoreMealLogs}
                  foods={foods}
                  isLoadingMeals={Boolean(mealLogsQuery?.isLoading)}
                  mealLogsError={Boolean(mealLogsQuery?.isError && mealLogsQuery?.data === undefined)}
                  onRetryMealLogs={() => {
                    void mealLogsQuery?.refetch();
                  }}
                  mealInsights={mealInsights}
                  mealInsightsStatus={
                    mealInsightsQuery.isError
                      ? 'error'
                      : mealInsightsQuery.isLoading || mealInsightsQuery.isPending
                        ? 'loading'
                        : mealInsightsQuery.isSuccess
                          ? 'success'
                          : 'idle'
                  }
                  onRetryMealInsights={() => {
                    void mealInsightsQuery.refetch();
                  }}
                  isUpdatingMeal={updateMealMutation.isPending}
                  notificationCenter={mobileNotificationCenter}
                  focusMealLogId={navigation.state.eat.task?.kind === 'meal-detail' ? navigation.state.eat.task.mealLogId : null}
                  updateMealLog={(mealLogId, payload) => updateMealMutation.mutateAsync({ mealLogId, payload })}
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
                  recordResult={mealRecordResultState.result}
                  isRevertingRecord={mealRecordResultState.isReverting}
                  isRatingRecord={mealRecordResultState.isRating}
                  recordRevertError={mealRecordResultState.revertError}
                  recordRateError={mealRecordResultState.rateError}
                  onRevertRecord={() => void mealRecordResultState.revert()}
                  onViewRecord={() => mealRecordResultState.viewMeal()}
                  onRateRecord={(rating) => mealRecordResultState.rate(rating)}
                  onDismissRecord={() => mealRecordResultState.dismiss()}
                  updateMealComposition={(mealLogId, payload) =>
                    updateMealCompositionMutation.mutateAsync({ mealLogId, payload })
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
              }
            />
        ),

        ingredients: (
            <AppIngredientWorkspaceRoute
              isPhoneViewport={isPhoneViewport}
              ingredients={ingredients}
              foods={foods}
              foodsReadError={Boolean(foodsQuery?.isError && foodsQuery?.data === undefined)}
              onRetryFoodsRead={() => {
                void foodsQuery?.refetch();
              }}
              ingredientsReadError={Boolean(ingredientsQuery?.isError)}
              inventoryReadError={Boolean(
                inventoryQuery?.isError || inventoryStatesQuery?.isError,
              )}
              shoppingReadError={Boolean(shoppingQuery?.isError)}
              onRetryWorkspaceRead={() => {
                if (ingredientsQuery?.isError) void ingredientsQuery.refetch();
                if (inventoryQuery?.isError) void inventoryQuery.refetch();
                if (inventoryStatesQuery?.isError) void inventoryStatesQuery.refetch();
                if (shoppingQuery?.isError) void shoppingQuery.refetch();
              }}
              inventoryItems={inventoryItems}
              inventoryStates={inventoryStates}
              shoppingItems={shoppingItems}
              doneShoppingTotalCount={doneShoppingTotalCount}
              hasMoreDoneShopping={hasMoreDoneShopping}
              isLoadingMoreDoneShopping={isLoadingMoreDoneShopping}
              loadMoreDoneShoppingError={loadMoreDoneShoppingError}
              onLoadMoreDoneShopping={loadMoreDoneShopping}
              recipes={recipes}
              recordMeal={(payload) => recordMealMutation.mutateAsync(payload)}
              loadMealCandidates={loadMealCandidates}
              onRecordSuccess={(response) => mealRecordResultState.publishRecordResult(response)}
              recordResult={mealRecordResultState.result}
              isRevertingRecord={mealRecordResultState.isReverting}
              isRatingRecord={mealRecordResultState.isRating}
              recordRevertError={mealRecordResultState.revertError}
              recordRateError={mealRecordResultState.rateError}
              onRevertRecord={() => void mealRecordResultState.revert()}
              onViewRecord={() => mealRecordResultState.viewMeal()}
              onRateRecord={(rating) => mealRecordResultState.rate(rating)}
              onDismissRecord={() => mealRecordResultState.dismiss()}
              isRecordingMeal={recordMealMutation.isPending}
              openShoppingIntake={openShoppingIntake}
              openReconciliation={openReconciliation}
              openOperationHistory={openOperationHistory}
              operationBanner={
                recentBannerOperation ? (
                  <InventoryOperationBanner
                    operation={recentBannerOperation}
                    busy={inventoryRevertPending}
                    onView={(operationId) => openOperationHistory(operationId)}
                    onRevert={(operationId) => {
                      void handleRevertInventoryOperation(operationId);
                    }}
                    onOpenHistory={() => openOperationHistory()}
                  />
                ) : null
              }
              notificationCenter={mobileNotificationCenter}
              navigationRequest={ingredientNavigationRequest}
              onNavigationRequestConsumed={consumeIngredientNavigationRequest}
              createIngredient={(payload) => createIngredientMutation.mutateAsync(payload)}
              updateIngredient={(ingredientId, payload) => updateIngredientMutation.mutateAsync({ ingredientId, payload })}
              transitionIngredientTrackingMode={(ingredientId, payload) => transitionIngredientTrackingModeMutation.mutateAsync({ ingredientId, payload })}
              archiveIngredient={archiveIngredientMutation ? (ingredientId, expectedRowVersion) => archiveIngredientMutation.mutateAsync({ ingredientId, expectedRowVersion }) : undefined}
              restoreIngredient={restoreIngredientMutation ? (ingredientId, expectedRowVersion) => restoreIngredientMutation.mutateAsync({ ingredientId, expectedRowVersion }) : undefined}
              isArchivingIngredient={Boolean(archiveIngredientMutation?.isPending || restoreIngredientMutation?.isPending)}
              createInventory={(payload) => createInventoryMutation.mutateAsync(payload)}
              upsertInventoryState={(ingredientId, payload) =>
                upsertInventoryStateMutation.mutateAsync({ ingredientId, payload })
              }
              snoozeStateExpiryAlert={(ingredientId, payload) =>
                snoozeStateExpiryAlertMutation.mutateAsync({ ingredientId, payload })
              }
              correctStateExpiryDate={(ingredientId, payload) =>
                correctStateExpiryDateMutation.mutateAsync({ ingredientId, payload })
              }
              setInventoryStateAbsent={(ingredientId, payload) =>
                setInventoryStateAbsentMutation.mutateAsync({ ingredientId, payload })
              }
              consumeInventory={(payload) => consumeInventoryMutation.mutateAsync(payload)}
              disposeExpiredInventory={(payload) => disposeExpiredInventoryMutation.mutateAsync(payload)}
              snoozeInventoryExpiryAlerts={(payload) => snoozeInventoryExpiryAlertsMutation.mutateAsync(payload)}
              correctInventoryExpiryDate={(inventoryItemId, payload) =>
                correctInventoryExpiryDateMutation.mutateAsync({ inventoryItemId, payload })
              }
              createShoppingItem={(payload) => createShoppingMutation.mutateAsync(payload)}
              updateShoppingItem={(payload) => updateShoppingMutation.mutateAsync(payload)}
              deleteShoppingItem={(itemId, expectedRowVersion) =>
                deleteShoppingMutation.mutateAsync({ itemId, expectedRowVersion })
              }
              isCreatingIngredient={createIngredientMutation.isPending}
              isUpdatingIngredient={updateIngredientMutation.isPending}
              isCreatingInventory={
                createInventoryMutation.isPending ||
                upsertInventoryStateMutation.isPending ||
                setInventoryStateAbsentMutation.isPending
              }
              isConsumingInventory={consumeInventoryMutation.isPending}
              isDisposingExpiredInventory={
                disposeExpiredInventoryMutation.isPending ||
                snoozeInventoryExpiryAlertsMutation.isPending ||
                correctInventoryExpiryDateMutation.isPending ||
                snoozeStateExpiryAlertMutation.isPending ||
                correctStateExpiryDateMutation.isPending ||
                setInventoryStateAbsentMutation.isPending
              }
              isCreatingShopping={createShoppingMutation.isPending}
              isUpdatingShopping={updateShoppingMutation.isPending || deleteShoppingMutation.isPending}
            />
        ),

        ai: (
            <AppAiWorkspaceRoute
              familyId={family?.id ?? ''}
              conversations={aiConversations}
              isLoading={aiConversationsQuery.isLoading}
              currentUser={user}
              isPhoneViewport={isPhoneViewport}
              createFoodPlanItem={(payload) => createFoodPlanItemMutation.mutateAsync(payload)}
              isCreatingFoodPlanItem={createFoodPlanItemMutation.isPending}
              onBackHome={() => navigation.navigate({ workspace: 'home' })}
              onNavigate={navigation.navigate}
            />
        ),

        family: (
          <AppFamilyWorkspaceRoute
            state={navigation.state}
            isOwner={isOwner}
            family={family ?? null}
            isFamilyLoading={familyQuery.isLoading}
            familyQueryError={familyQuery.error}
            onRetryFamily={() => {
              void familyQuery.refetch();
            }}
            members={members}
            currentUser={currentUser}
            membership={membership}
            familyHeroImageUrl={familyHeroImageUrl}
            familyStatCards={familyStatCards}
            currentUserRecentLogs={currentUserRecentLogs}
            familyOwnerMember={familyOwnerMember}
            activityQuery={familyActivityQuery}
            activityPhase={familyActivityPhase}
            isPhoneViewport={isPhoneViewport}
            notificationCenter={mobileNotificationCenter}
            overlayMode={familyOverlayMode}
            editingMember={editingMember}
            inviteForm={inviteForm}
            profileForm={profileForm}
            memberEditForm={memberEditForm}
            passwordForm={passwordForm}
            familyForm={familyForm}
            isCreatingMember={isCreatingMember}
            isUpdatingProfile={isUpdatingProfile}
            isUpdatingMember={isUpdatingMember}
            isMutatingMemberLifecycle={isMutatingMemberLifecycle}
            isUpdatingPassword={isUpdatingPassword}
            isUpdatingFamily={isUpdatingFamily}
            inviteFormError={inviteFormError}
            passwordFormError={passwordFormError}
            familyFormError={familyFormError}
            profileFormError={profileFormError}
            memberEditFormError={memberEditFormError}
            memberLifecycleError={memberLifecycleError}
            resetPasswordResult={resetPasswordResult}
            profileImageControls={profileImageControls}
            familyImageControls={familyImageControls}
            resolveAssetUrl={resolveDashboardAssetUrl}
            onOverlayChange={setFamilyOverlayMode}
            onNavigate={navigation.navigate}
            onMemberEdit={openMemberEdit}
            onInviteFormChange={setInviteForm}
            onProfileFormChange={setProfileForm}
            onMemberEditFormChange={setMemberEditForm}
            onPasswordFormChange={setPasswordForm}
            onFamilyFormChange={setFamilyForm}
            onInviteSubmit={submitInvite}
            onProfileSubmit={submitProfile}
            onMemberEditSubmit={submitMemberEdit}
            onDisableMember={disableMember}
            onEnableMember={enableMember}
            onRemoveMember={removeMember}
            onTransferOwnership={transferOwnership}
            onResetMemberPassword={resetMemberPassword}
            onPasswordSubmit={submitPassword}
            onFamilySubmit={submitFamily}
            onLogout={handleLogout}
          />
        ),

      }} />
  );
}
