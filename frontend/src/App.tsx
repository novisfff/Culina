import { lazy, Suspense, useCallback, useEffect, useMemo, useState, type FormEvent } from 'react';
import { AppShell } from './app/AppShell';
import { type PrimaryTabKey } from './app/appNavigationModel';
import { usePauseCollaborativeRefresh } from './app/collaborativeRefreshState';
import { useAppGlobalSearchNavigation } from './app/useAppGlobalSearchNavigation';
import { useAppHomeHandlers } from './app/useAppHomeHandlers';
import { useAppFamilyViewModel } from './app/useAppFamilyViewModel';
import { useAppHomeViewModel } from './app/useAppHomeViewModel';
import { useAppMutations } from './app/useAppMutations';
import { useAppNavigationState } from './app/useAppNavigationState';
import { useAppWorkspaceQueries } from './app/useAppWorkspaceQueries';
import { useAppNavigationEffects } from './app/useAppNavigationEffects';
import { useAppHomeShoppingState } from './app/useAppHomeController';
import { useAppInventoryOperationHistory } from './app/useAppInventoryOperations';
import { useAppInventoryRevert } from './app/useAppInventoryRevert';
import type { InventoryOperationResult, MealLog, UpdateMealLogPayload } from './api/types';
import { useAuth } from './auth/AuthContext';
import { AuthRecoveryNotice } from './auth/AuthRecoveryNotice';
import { AuthStatusScreen, LoginScreen } from './components/LoginScreen';
import { PageLoadingState } from './components/ui-kit';
import { businessDateKey, getRollingPlanWindow } from './lib/date';
import {
  buildInventoryActionGroups,
  getActionGroupTargetName,
  getActionGroupTargetType,
  selectHomeEligibleInventoryActionGroups,
} from './features/inventory/inventoryActionModel';
import {
  todayKey,
} from './lib/ui';
import { useMealRecordResultState } from './features/meals/useMealRecordResultState';
import { useMealCandidateLoader } from './features/meals/useMealCandidateLoader';
import { ForcePasswordChangeModal } from './features/family/ForcePasswordChangeModal';
import { useFamilySettingsState } from './features/family/useFamilySettingsState';
import { useHomeDashboardState } from './features/home/useHomeDashboardState';
import { useHomeDashboardActions } from './features/home/useHomeDashboardActions';
import type { HomeMealEnrichmentOpenRequest } from './features/home/useHomeDashboardActions';
import {
  selectRecentBannerOperationWithOverride,
} from './features/inventory/InventoryOperationBanner';
import { useReconciliationController } from './features/inventory/useReconciliationController';
import { useInventoryOperationLoaders } from './features/inventory/useInventoryOperationLoaders';
import { useInventoryRefreshSources } from './features/inventory/useInventoryRefreshSources';
import { useShoppingIntakeController } from './features/inventory/useShoppingIntakeController';
import { useNotice } from './hooks/useNotice';
import { useAiImageJobMonitor } from './hooks/useAiImageJobMonitor';
import { useAppNotifications } from './hooks/useAppNotifications';
import { resolveAssetUrl } from './lib/assets';
import { resolveShoppingFormSubmission } from './components/ingredients/shoppingFormSubmission';
import { messageFromApiError, queryErrorMessage } from './app/appErrorModel';
import { useAppShellLayoutState } from './app/useAppShellLayoutState';
import { primaryTabToTarget } from './app/appRouteModel';
import { useAppCookNavigation } from './app/useAppCookNavigation';
import { useAppHomeInventoryActions } from './app/useAppHomeInventoryActions';
import { useAppPlanRecipeNavigation } from './app/useAppPlanRecipeNavigation';
import { useAppFoodPlanWeekNavigation } from './app/useAppFoodPlanWeekNavigation';
import { useAppInventoryMaintenanceDialogProps } from './app/useAppInventoryMaintenanceDialogProps';
import { useAppHomeDashboardDialogProps } from './app/useAppHomeDashboardDialogProps';
import { useAppOverlayComposition } from './app/useAppOverlayComposition';
const AppWorkspaceRouteComposition = lazy(() => import('./app/AppWorkspaceRouteComposition').then((module) => ({ default: module.AppWorkspaceRouteComposition })));
const AppOverlayHost = lazy(() => import('./app/AppOverlayHost').then((module) => ({ default: module.AppOverlayHost })));
function App() {
  const {
    isAuthenticated,
    isInitializing: authInitializing,
    isLoading: authLoading,
    recoveryError: authRecoveryError,
    isRecovering: isAuthRecovering,
    retrySession,
    user,
    membership,
    logout,
  } = useAuth();
  const { isPhoneViewport, sidebarCollapsed, setSidebarCollapsed } = useAppShellLayoutState();
  const navigation = useAppNavigationState();
  const planAnchorToday = todayKey();
  const [selectedRecipePlanDate, setSelectedRecipePlanDate] = useState(planAnchorToday);
  const foodPlanWeekRange = useMemo(
    () => getRollingPlanWindow(selectedRecipePlanDate, planAnchorToday),
    [selectedRecipePlanDate, planAnchorToday],
  );
  const mustChangePassword = Boolean(isAuthenticated && user?.must_change_password);
  const workspaceQueriesAuthenticated = isAuthenticated && !mustChangePassword;
  const sessionBootKey = workspaceQueriesAuthenticated
    ? `${user?.id ?? 'auth'}:${membership?.family_id ?? ''}`
    : null;
  const [bootedSessionKey, setBootedSessionKey] = useState<string | null>(null);
  const hasBooted = sessionBootKey !== null && bootedSessionKey === sessionBootKey;
  const [homeMealEnrichmentRequest, setHomeMealEnrichmentRequest] = useState<HomeMealEnrichmentOpenRequest | null>(null);
  const [homeDashboardOverlayNeeds, setHomeDashboardOverlayNeeds] = useState({
    needsRecipes: false,
    needsMealLogs: false,
  });
  const [homePlanOverlayNeedsRecipes, setHomePlanOverlayNeedsRecipes] = useState(false);
  const handleHomeOverlayDataNeedsChange = useCallback(
    (next: { needsRecipes: boolean; needsMealLogs: boolean }) => {
      setHomeDashboardOverlayNeeds((current) =>
        current.needsRecipes === next.needsRecipes && current.needsMealLogs === next.needsMealLogs
          ? current
          : next,
      );
    },
    [],
  );
  const homeEnrichmentFallbackMealLogId =
    navigation.state.primaryTab === 'home' && homeMealEnrichmentRequest && !homeMealEnrichmentRequest.mealLog
      ? (homeMealEnrichmentRequest.mealLogId ?? null)
      : null;
  const [cookResumePromptOpen, setCookResumePromptOpen] = useState(false);
  const { notice, showNotice, clearNotice } = useNotice();
  const aiImageJobMonitor = useAiImageJobMonitor(workspaceQueriesAuthenticated, {
    onNotice: showNotice,
    sessionScope: user?.id || membership?.family_id
      ? { userId: user?.id ?? null, familyId: membership?.family_id ?? null }
      : null,
  });
  useAppNavigationEffects({
    primaryTab: navigation.state.primaryTab,
    eatBaseView: navigation.state.eat.baseView,
    taskKind: navigation.state.eat.task?.kind,
    familyView: navigation.state.family.view,
  });
  useEffect(() => {
    if (!workspaceQueriesAuthenticated || !membership) return;
    if (
      membership.role !== 'Owner' &&
      navigation.state.primaryTab === 'family' &&
      navigation.state.family.view === 'aiServices'
    ) {
      navigation.navigate({ workspace: 'family', view: 'profile' }, null, { replace: true });
    }
  }, [
    membership,
    navigation.navigate,
    navigation.state.family.view,
    navigation.state.primaryTab,
    workspaceQueriesAuthenticated,
  ]);
  const workspaceQueries = useAppWorkspaceQueries({
    navigationState: navigation.state,
    isAuthenticated: workspaceQueriesAuthenticated,
    isOwner: membership?.role === 'Owner',
    familyId: membership?.family_id ?? null,
    foodPlanWeekRange,
    homeOverlayNeeds: {
      needsRecipes: homeDashboardOverlayNeeds.needsRecipes || homePlanOverlayNeedsRecipes,
      needsMealLogs: homeDashboardOverlayNeeds.needsMealLogs,
      detailMealLogId: homeEnrichmentFallbackMealLogId,
    },
  });
  const {
    inventoryOperationsQuery,
    foodPlanQuery,
    foodRecommendationsQuery,
    activityLogsQuery,
    activityHighlightsQuery,
    activeMealRecordOperations,
    isShellBootLoading,
    isBootLoading: isWorkspaceBootLoading,
    homeInventoryReadState,
    retryHomeInventory,
    members,
    ingredients,
    inventoryItems,
    inventoryStates,
    shoppingItems,
    inventoryOperations,
    recipes,
    foodPlanItems,
    foodPlanDetail,
    foods,
    foodRecommendations,
    mealLogs,
    needsMealLogDetailFallback,
    mealLogDetailQuery,
    mealLogDetail,
    resetMealLogDetail,
    family,
  } = workspaceQueries;
  const appNotifications = useAppNotifications({
    background: aiImageJobMonitor,
  });
  // One business date for home action projection; same key is injected again by useAppHomeViewModel.
  const homeBusinessDateKey = businessDateKey(new Date(), 'Asia/Shanghai');
  const homePreparedActionGroups = useMemo(
    () =>
      homeInventoryReadState.canSuggest ? buildInventoryActionGroups({
        inventoryItems,
        inventoryStates,
        ingredients,
        foods,
        shoppingItems,
        referenceDate: homeBusinessDateKey,
      }) : [],
    [foods, homeInventoryReadState.canSuggest, homeBusinessDateKey, ingredients, inventoryItems, inventoryStates, shoppingItems],
  );
  const homeEligibleInventoryActionGroupsForState = useMemo(
    () => selectHomeEligibleInventoryActionGroups(homePreparedActionGroups),
    [homePreparedActionGroups],
  );
  const {
    desktopRecommendationCursor,
    mobileRecommendationCursor,
    showNextDesktopRecommendations,
    showNextMobileRecommendation,
    selectedDashboardPlanDate,
    setSelectedDashboardPlanDate,
    homePlanDetailItemId,
    isHomePlanAddDialogOpen,
    homePlanAddFoodId,
    setHomePlanAddFoodId,
    homePlanAddFoodSearch,
    setHomePlanAddFoodSearch,
    homePlanAddForm,
    setHomePlanAddForm,
    homePlanDetailForm,
    setHomePlanDetailForm,
    isHomePlanDetailEditing,
    setIsHomePlanDetailEditing,
    selectedActionGroupId,
    completionSummary,
    nextGroupId,
    actionDialogBusy,
    actionDialogError,
    actionDialogConflict,
    setActionDialogBusy,
    setActionDialogError,
    setActionDialogConflict,
    openActionGroup,
    closeActionGroup,
    completeActionGroup,
    openNextActionGroup,
    dismissCompletionSummary,
    openHomePlanDetail,
    closeHomePlanDetail,
    resetHomePlanDetailForm,
    openHomePlanAddDialog,
    openHomePlanAddEmptyDialog,
    selectHomePlanAddFood,
    closeHomePlanAddDialog,
  } = useHomeDashboardState({
    foodPlanWeekRange,
    homeEligibleInventoryActionGroups: homeEligibleInventoryActionGroupsForState,
    businessDateKey: homeBusinessDateKey,
    recommendationCount: foodRecommendations?.items.length ?? 0,
    recommendationIdSignature: (foodRecommendations?.items ?? [])
      .map((item) => item.food.id)
      .join('|'),
  });
  const {
    ingredientNavigationRequest,
    setIngredientNavigationRequest,
    consumeIngredientNavigationRequest,
    ingredientNavigationRequestIdRef,
    foodPlanNavigationRequest,
    openFoodPlanWeek: requestFoodPlanWeek,
    globalSearchOpen,
    setGlobalSearchOpen,
    handleGlobalSearchSelect,
  } = useAppGlobalSearchNavigation({
    navigate: navigation.navigate,
  });
  const handlePrimaryTabChange = useCallback((tab: PrimaryTabKey) => {
    navigation.navigate(
      primaryTabToTarget(tab, navigation.state.eat.baseView, navigation.state.primaryTab === 'eat'),
    );
  }, [navigation]);
  const openFoodPlanWeek = useCallback((planDate: string) => {
    setSelectedRecipePlanDate(planDate);
    requestFoodPlanWeek(planDate);
  }, [requestFoodPlanWeek]);
  const foodPlanWeekNavigation = useAppFoodPlanWeekNavigation({
    weekRange: foodPlanWeekRange,
    today: planAnchorToday,
    setSelectedDate: setSelectedRecipePlanDate,
  });
  const { startRecipeCook, startCookWithFood } = useAppCookNavigation({
    foods,
    recipes,
    foodPlanItems,
    foodPlanDetail,
    navigate: navigation.navigate,
  });
  useEffect(() => {
    if (sessionBootKey === null) {
      setBootedSessionKey(null);
      return;
    }
    if (!authLoading && !isWorkspaceBootLoading) {
      setBootedSessionKey(sessionBootKey);
    }
  }, [sessionBootKey, authLoading, isWorkspaceBootLoading]);

  const mutations = useAppMutations();
  const {
    snoozeStateExpiryAlertMutation,
    correctStateExpiryDateMutation,
    setInventoryStateAbsentMutation,
    disposeExpiredInventoryMutation,
    snoozeInventoryExpiryAlertsMutation,
    correctInventoryExpiryDateMutation,
    createShoppingMutation,
    submitShoppingIntakeMutation,
    submitInventoryReconciliationMutation,
    revertInventoryOperationMutation,
    cookRecipeMutation,
    createFoodPlanItemMutation,
    updateFoodPlanItemMutation,
    deleteFoodPlanItemMutation,
    updateMealMutation,
    recordMealMutation,
    revertMealRecordMutation,
    completeFoodPlanItemMutation,
  } = mutations;

  const mealRecordResultState = useMealRecordResultState({
    activeOperations: activeMealRecordOperations,
    foods,
    sessionScopeKey: sessionBootKey,
    revertOperation: (operationId) => revertMealRecordMutation.mutateAsync(operationId),
    rateMeal: (mealLogId, payload) =>
      updateMealMutation.mutateAsync({ mealLogId, payload }),
    onViewMeal: (mealLogId) => {
      navigation.navigate({ workspace: 'eat', view: 'history', mealLogId });
    },
  });

  // Stable identity so compact record effects do not re-fetch/reset target on every App render.
  const loadMealCandidates = useMealCandidateLoader();
  const { fetchReconciliation, getOperationDetail } = useInventoryOperationLoaders();
  const inventoryRefreshSources = useInventoryRefreshSources();

  const shoppingIntakeState = useShoppingIntakeController({
    shoppingItems,
    ingredients,
    foods,
    inventoryStates,
    referenceDate: homeBusinessDateKey,
    submitShoppingIntake: (payload) => submitShoppingIntakeMutation.mutateAsync(payload),
    invalidateAfterInventoryOperation: inventoryRefreshSources.invalidateOperation,
    showNotice,
    refreshSources: inventoryRefreshSources.refreshSources,
  });

  const reconciliationController = useReconciliationController({
    familyId: family?.id ?? '',
    userId: user?.id ?? '',
    referenceDate: homeBusinessDateKey,
    fetchReconciliation,
    submitReconciliation: (payload) => submitInventoryReconciliationMutation.mutateAsync(payload),
    invalidateAfterInventoryOperation: inventoryRefreshSources.invalidateOperation,
    showNotice,
  });
  const { state: reconciliationState, actions: reconciliationActions } = reconciliationController;

  const homeShoppingState = useAppHomeShoppingState({
    ingredients,
    foods,
    createShopping: (payload) => createShoppingMutation.mutateAsync(payload as never),
  });
  usePauseCollaborativeRefresh(
    'shopping',
    workspaceQueriesAuthenticated && (shoppingIntakeState.open || homeShoppingState.open),
  );
  const openHomeIngredientShoppingDialog = useCallback(
    (ingredientId: string) => homeShoppingState.openForIngredient(ingredientId, showNotice),
    [homeShoppingState, showNotice],
  );
  const openHomeFoodShoppingDialog = useCallback(
    (foodId: string) => homeShoppingState.openForFood(foodId, showNotice),
    [homeShoppingState, showNotice],
  );
  const submitHomeShopping = useCallback(
    (event: FormEvent<HTMLFormElement>) => homeShoppingState.submit(event, showNotice),
    [homeShoppingState, showNotice],
  );

  function openReconciliation(args?: { scope?: 'suggested' | 'refrigerated' | 'frozen' | 'room_temperature' | 'all' }) {
    const scope = args?.scope ?? 'suggested';
    reconciliationController.openForScope(scope);
  }

  const [recentBannerOverride, setRecentBannerOverride] = useState<InventoryOperationResult | null>(null);

  const operationHistory = useAppInventoryOperationHistory({
    getDetail: getOperationDetail,
    errorMessage: (reason) => messageFromApiError(reason, '加载变更详情失败'),
    isRevertPending: revertInventoryOperationMutation.isPending,
  });

  const recentBannerOperation = useMemo(() => {
    return selectRecentBannerOperationWithOverride(inventoryOperations, recentBannerOverride, Date.now());
  }, [inventoryOperations, recentBannerOverride]);

  const openOperationHistory = operationHistory.openHistory;
  const closeOperationHistory = operationHistory.closeHistory;
  const loadOperationDetail = operationHistory.loadDetail;

  const handleRevertInventoryOperation = useAppInventoryRevert({
    mutate: (operationId) => revertInventoryOperationMutation.mutateAsync(operationId),
    operationHistory,
    shoppingResult: shoppingIntakeState.result,
    setShoppingResult: shoppingIntakeState.setResult,
    reconciliationResult: reconciliationState.result,
    setReconciliationResult: (result, familyId, userId) => reconciliationState.setResultAndClearDraft({ result, familyId, userId }),
    familyId: family?.id ?? '',
    userId: user?.id ?? '',
    getDetail: getOperationDetail,
    setRecentBannerOverride,
    showNotice,
    errorMessage: messageFromApiError,
  });

  const openShoppingIntake = (args?: { selectedItemId?: string }) => shoppingIntakeState.openShoppingIntake(args?.selectedItemId);

  const familySettings = useFamilySettingsState({
    user,
    membership,
    family,
    membershipRole: membership?.role,
    isOwner: membership?.role === 'Owner',
    showNotice,
  });
  const {
    setOverlayMode: setFamilyOverlayMode,
    memberEditForm,
  } = familySettings;

  const {
    openIngredientsCatalog,
    openIngredientCreate,
    openIngredientDetail,
    openIngredientShopping,
    openIngredientPriority,
    startRecommendedRecipe,
    startPlanRecipe: startPlanRecipeRaw,
    openFamilyActivity,
  } = useAppHomeHandlers({
    ingredientNavigationRequestIdRef,
    setIngredientNavigationRequest,
    navigate: navigation.navigate,
    openIngredientShoppingDialog: openHomeIngredientShoppingDialog,
    setFamilyOverlayMode,
  });

  // Prefer latest foodPlanDetail.row_version when cook originates from an open plan item.
  const startPlanRecipe = useAppPlanRecipeNavigation({
    foodPlanDetail,
    startPlanRecipe: startPlanRecipeRaw,
  });

  // Plan-detail task (including global search) focuses the week after detail fetch.
  useEffect(() => {
    const task = navigation.state.eat.task;
    if (task?.kind !== 'plan-detail' || !foodPlanDetail) return;
    if (foodPlanDetail.id !== task.foodPlanItemId) return;
    setSelectedRecipePlanDate(foodPlanDetail.plan_date);
  }, [foodPlanDetail, navigation.state.eat.task]);

  const homeViewModel = useAppHomeViewModel({
    isHomeActive: navigation.state.primaryTab === 'home',
    user,
    membershipRole: membership?.role,
    family,
    members,
    memberEditMemberId: memberEditForm.memberId,
    ingredients,
    inventoryItems,
    inventoryStates,
    shoppingItems,
    recipes,
    foods,
    foodPlanItems,
    foodRecommendations,
    recommendationsQuery: {
      data: foodRecommendationsQuery.data,
      isLoading: foodRecommendationsQuery.isLoading,
      isError: foodRecommendationsQuery.isError,
      isFetching: foodRecommendationsQuery.isFetching,
    },
    foodPlanQuery: {
      hasData: foodPlanQuery.data !== undefined,
      isLoading: foodPlanQuery.isLoading,
      isError: foodPlanQuery.isError,
      isFetching: foodPlanQuery.isFetching,
      isPlaceholderData: foodPlanQuery.isPlaceholderData,
    },
    mealLogs,
    activityHighlights: {
      data: activityHighlightsQuery.data,
      isLoading: activityHighlightsQuery.isLoading,
      isError: activityHighlightsQuery.isError,
      isFetching: activityHighlightsQuery.isFetching,
    },
    desktopRecommendationCursor,
    mobileRecommendationCursor,
    selectedDashboardPlanDate,
    foodPlanWeekRange,
    homePlanDetailItemId,
    isHomePlanAddDialogOpen,
    homePlanAddFoodId,
    homePlanAddFoodSearch,
    inventoryActionGroups: homePreparedActionGroups,
    inventoryReadState: homeInventoryReadState,
    businessDateKey: homeBusinessDateKey,
  });
  const {
    homePlanDetailItem,
    homePlanDetailFood,
    homePlanAddFood,
    homePlanAddFoodOptions,
    currentUser,
    isOwner,
    editingMember,
    headerName,
    sidebarFamilyName,
    sidebarLocation,
    sidebarMotto,
    sidebarMemberLabel,
    sidebarActivityLabel,
    sidebarUserMeta,
    sidebarUserNote,
    today,
    homeEligibleInventoryActionGroups,
    homeInventoryActionGroups,
    dashboardPlanDays,
    selectedDashboardPlanDay,
    selectedDashboardPlanDateLabel,
  } = homeViewModel;
  usePauseCollaborativeRefresh(
    'foodPlan',
    workspaceQueriesAuthenticated
      && navigation.state.primaryTab === 'home'
      && ((isHomePlanDetailEditing && Boolean(homePlanDetailItem)) || isHomePlanAddDialogOpen),
  );

  const familyActivityQuery = {
    data: activityLogsQuery.data,
    isLoading: activityLogsQuery.isLoading,
    isError: activityLogsQuery.isError,
    isFetching: activityLogsQuery.isFetching,
    refetch: () => {
      void activityLogsQuery.refetch();
    },
  };

  const familyViewModel = useAppFamilyViewModel({
    activityQuery: familyActivityQuery,
    user,
    membership,
    family,
    members,
    shoppingItems,
    mealLogs,
    foods,
    recipes,
    weekHighlightCount: activityHighlightsQuery.data?.week_highlight_count,
    businessDateKey: homeBusinessDateKey,
  });

  function retryHomeHighlights() {
    void activityHighlightsQuery.refetch();
  }

  function retryHomeRecommendations() {
    void foodRecommendationsQuery.refetch();
  }

  function retryHomeFoodPlan() {
    void foodPlanQuery.refetch();
  }

  const selectedPlanSummary = selectedDashboardPlanDay
    ? `${selectedDashboardPlanDateLabel} · ${selectedDashboardPlanDay.totalCount} 项餐食安排`
    : selectedDashboardPlanDateLabel;


  const selectedActionGroup =
    homeEligibleInventoryActionGroups.find((group) => group.id === selectedActionGroupId) ?? null;
  const nextActionGroup =
    nextGroupId
      ? homeEligibleInventoryActionGroups.find((group) => group.id === nextGroupId) ?? null
      : null;
  const nextGroupLabel = nextActionGroup ? getActionGroupTargetName(nextActionGroup) : null;

  function handleOpenActionGroup(group: (typeof homeInventoryActionGroups)[number]) {
    openActionGroup(group.id);
  }

  function resolveDashboardAssetUrl(url?: string) {
    return resolveAssetUrl(url, { passthroughPrefixes: ['/images/'] });
  }


  function handleOpenNextActionGroup() {
    const group = openNextActionGroup();
    if (group?.kind === 'low_stock') {
      if (getActionGroupTargetType(group) === 'food' && group.foodId) {
        openHomeFoodShoppingDialog(group.foodId);
        return;
      }
      openIngredientShopping(group.ingredientId);
    }
  }

  const refreshInventoryActions = useAppHomeInventoryActions({
    sources: inventoryRefreshSources,
    referenceDate: homeBusinessDateKey,
  });

  const {
    startHomePlanDetailCook,
    disposeSelectedInventoryBatches,
    snoozeSelectedInventoryAlerts,
    correctSelectedInventoryExpiryDate,
    submitHomePlanDetail,
    deleteHomePlanDetail,
    submitHomePlanAdd,
  } = useHomeDashboardActions({
    showNotice,
    selectedActionGroup,
    homePlanDetailItem,
    homePlanDetailForm,
    homePlanAddFood,
    homePlanAddForm,
    disposeExpiredInventory: (payload) => disposeExpiredInventoryMutation.mutateAsync(payload),
    snoozeInventoryExpiryAlerts: (payload) => snoozeInventoryExpiryAlertsMutation.mutateAsync(payload),
    correctInventoryExpiryDate: (inventoryItemId, payload) =>
      correctInventoryExpiryDateMutation.mutateAsync({ inventoryItemId, payload }),
    snoozeStateExpiryAlert: (ingredientId, payload) =>
      snoozeStateExpiryAlertMutation.mutateAsync({ ingredientId, payload }),
    correctStateExpiryDate: (ingredientId, payload) =>
      correctStateExpiryDateMutation.mutateAsync({ ingredientId, payload }),
    setInventoryStateAbsent: (ingredientId, payload) =>
      setInventoryStateAbsentMutation.mutateAsync({ ingredientId, payload }),
    refreshInventoryActions,
    completeActionGroup,
    closeActionGroup,
    setActionDialogBusy,
    setActionDialogError,
    setActionDialogConflict,
    updateFoodPlanItem: (itemId, payload) => updateFoodPlanItemMutation.mutateAsync({ itemId, payload }),
    deleteFoodPlanItem: (itemId, expectedRowVersion) =>
      deleteFoodPlanItemMutation.mutateAsync({ itemId, expectedRowVersion }),
    createFoodPlanItem: (payload) => createFoodPlanItemMutation.mutateAsync(payload),
    completeFoodPlanItem: (itemId, payload) =>
      completeFoodPlanItemMutation.mutateAsync({ itemId, payload }),
    closeHomePlanDetail,
    closeHomePlanAddDialog,
    setIsHomePlanDetailEditing,
    startPlanRecipe,
    openMealLogEnrichment: setHomeMealEnrichmentRequest,
    // Plan complete must never publish ordinary record undo.
    publishRecordResult: undefined,
  });

  useEffect(() => {
    setHomePlanOverlayNeedsRecipes(Boolean(homePlanDetailItemId || isHomePlanAddDialogOpen));
  }, [homePlanDetailItemId, isHomePlanAddDialogOpen]);

  useEffect(() => {
    if (navigation.state.primaryTab !== 'home' && homeMealEnrichmentRequest) {
      setHomeMealEnrichmentRequest(null);
    }
  }, [homeMealEnrichmentRequest, navigation.state.primaryTab]);

  useEffect(() => {
    if (!homeEnrichmentFallbackMealLogId || mealLogDetailQuery.isFetching) {
      return;
    }
    if (mealLogDetailQuery.isError) {
      showNotice({
        tone: 'danger',
        title: '加载用餐记录失败',
        message: messageFromApiError(mealLogDetailQuery.error, '暂时无法打开这餐记录，请稍后重试。'),
      });
      resetMealLogDetail(homeEnrichmentFallbackMealLogId);
      setHomeMealEnrichmentRequest(null);
      return;
    }
    if (mealLogDetailQuery.isSuccess && mealLogDetail === null) {
      showNotice({
        tone: 'warning',
        title: '这餐记录已不存在',
        message: '该用餐记录可能已被家庭成员删除。',
      });
      resetMealLogDetail(homeEnrichmentFallbackMealLogId);
      setHomeMealEnrichmentRequest(null);
    }
  }, [
    homeEnrichmentFallbackMealLogId,
    mealLogDetail,
    mealLogDetailQuery.error,
    mealLogDetailQuery.isError,
    mealLogDetailQuery.isFetching,
    mealLogDetailQuery.isSuccess,
    resetMealLogDetail,
    showNotice,
  ]);

  const homeMealEnrichmentMeal =
    navigation.state.primaryTab !== 'home'
      ? null
      : (homeMealEnrichmentRequest?.mealLog
        ?? (needsMealLogDetailFallback
          ? (homeEnrichmentFallbackMealLogId && mealLogDetail?.id === homeEnrichmentFallbackMealLogId
            ? mealLogDetail
            : null)
          : (mealLogs.find((meal) => meal.id === homeMealEnrichmentRequest?.mealLogId)
            ?? (homeEnrichmentFallbackMealLogId && mealLogDetail?.id === homeEnrichmentFallbackMealLogId
              ? mealLogDetail
              : null))));
  async function saveHomeMealEnrichment(meal: MealLog, payload: UpdateMealLogPayload) {
    // Plan complete already creates the meal via completeFoodPlanItem; enrichment only patches it.
    return updateMealMutation.mutateAsync({ mealLogId: meal.id, payload });
  }

  const {
    noticeToast,
    mobileNotificationCenter,
    appOverlayState,
  } = useAppOverlayComposition({
    notice,
    clearNotice,
    appNotifications,
    aiImageJobMonitor,
    globalSearchOpen,
    homeShoppingOpen: homeShoppingState.open,
    inventoryMaintenanceOpen: shoppingIntakeState.open || reconciliationState.open || operationHistory.open,
    inventoryBusy: shoppingIntakeState.busy || reconciliationState.busy || revertInventoryOperationMutation.isPending,
  });

  const inventoryMaintenanceDialogProps = useAppInventoryMaintenanceDialogProps({
    shoppingIntakeState,
    reconciliationController,
    operationHistory,
    inventoryOperations,
    inventoryOperationsQuery: {
      isLoading: inventoryOperationsQuery.isLoading,
      isFetching: inventoryOperationsQuery.isFetching,
      data: inventoryOperationsQuery.data,
      error: inventoryOperationsQuery.error,
      refetch: () => inventoryOperationsQuery.refetch(),
    },
    referenceDate: homeBusinessDateKey,
    familyId: family?.id ?? '',
    userId: user?.id ?? '',
    isRevertPending: revertInventoryOperationMutation.isPending,
    setRecentBannerOverride,
    handleRevertInventoryOperation,
    openOperationHistory,
    closeOperationHistory,
    loadOperationDetail,
  });

  const homeDashboardDialogProps = useAppHomeDashboardDialogProps({
    recipes: recipes,
    ingredients: ingredients,
    homePlanDetailItem: homePlanDetailItem,
    homePlanDetailFood: homePlanDetailFood,
    homePlanDetailForm: homePlanDetailForm,
    isHomePlanDetailEditing: isHomePlanDetailEditing,
    setHomePlanDetailForm: setHomePlanDetailForm,
    setIsHomePlanDetailEditing: setIsHomePlanDetailEditing,
    resetHomePlanDetailForm: resetHomePlanDetailForm,
    submitHomePlanDetail: submitHomePlanDetail,
    startHomePlanDetailCook: startHomePlanDetailCook,
    deleteHomePlanDetail: deleteHomePlanDetail,
    closeHomePlanDetail: closeHomePlanDetail,
    updateFoodPlanItemPending: updateFoodPlanItemMutation.isPending,
    deleteFoodPlanItemPending: deleteFoodPlanItemMutation.isPending,
    cookRecipePending: cookRecipeMutation.isPending,
    completeFoodPlanItemPending: completeFoodPlanItemMutation.isPending,
    homeMealEnrichmentMeal: homeMealEnrichmentMeal,
    homeMealEnrichmentMembers: members,
    foodPlanItems: foodPlanItems,
    foods: foods,
    recordMeal: (payload) => recordMealMutation.mutateAsync(payload),
    revertMealRecord: (operationId) => revertMealRecordMutation.mutateAsync(operationId),
    setHomeMealEnrichmentRequest,
    saveHomeMealEnrichment,
    showNotice,
    updateMealPending: updateMealMutation.isPending,
    isHomePlanAddDialogOpen: isHomePlanAddDialogOpen,
    homePlanAddFood: homePlanAddFood,
    homePlanAddFoodSearch: homePlanAddFoodSearch,
    setHomePlanAddFoodSearch: setHomePlanAddFoodSearch,
    homePlanAddFoodOptions: homePlanAddFoodOptions,
    selectHomePlanAddFood: selectHomePlanAddFood,
    setHomePlanAddFoodId: setHomePlanAddFoodId,
    homePlanAddForm: homePlanAddForm,
    setHomePlanAddForm: setHomePlanAddForm,
    dashboardPlanDays: dashboardPlanDays,
    submitHomePlanAdd: submitHomePlanAdd,
    closeHomePlanAddDialog: closeHomePlanAddDialog,
    createFoodPlanItemPending: createFoodPlanItemMutation.isPending,
    selectedActionGroup: selectedActionGroup,
    businessDateKey: today,
    actionDialogBusy: actionDialogBusy,
    actionDialogError: actionDialogError,
    actionDialogConflict: actionDialogConflict,
    closeActionGroup: closeActionGroup,
    disposeSelectedInventoryBatches: disposeSelectedInventoryBatches,
    snoozeSelectedInventoryAlerts: snoozeSelectedInventoryAlerts,
    correctSelectedInventoryExpiryDate: correctSelectedInventoryExpiryDate,
    completionSummary: completionSummary,
    nextGroupId: nextGroupId,
    nextGroupLabel: nextGroupLabel,
    openNextActionGroup: handleOpenNextActionGroup,
    dismissCompletionSummary: dismissCompletionSummary,
    onCompletionSecondaryAction: openIngredientShopping,
    onCompletionFoodSecondaryAction: openHomeFoodShoppingDialog,
    resolveAssetUrl: resolveDashboardAssetUrl,
  });

  const handleLogout = useCallback(() => {
    void logout().catch((reason) => {
      showNotice({
        tone: 'danger',
        title: '退出失败',
        message: reason instanceof Error ? reason.message : '暂时无法退出，请稍后重试。',
      });
    });
  }, [logout, showNotice]);

  if (authInitializing) {
    return (
      <AuthStatusScreen
        title="正在连接家庭厨房…"
        description="正在恢复登录状态…"
      />
    );
  }

  if (!isAuthenticated) {
    if (authRecoveryError) {
      return (
        <AuthStatusScreen title="暂时无法连接家庭厨房" description={authRecoveryError}>
          <button className="solid-button" type="button" disabled={isAuthRecovering} onClick={() => void retrySession()}>
            {isAuthRecovering ? '正在重试…' : '重试连接'}
          </button>
        </AuthStatusScreen>
      );
    }
    return <LoginScreen />;
  }

  if (mustChangePassword) {
    return (
      <ForcePasswordChangeModal
        currentUser={user}
        onLogout={logout}
      />
    );
  }

  const isInitialShellLoading = authLoading || (!hasBooted && isShellBootLoading);
  if (isInitialShellLoading) {
    return (
      <AuthStatusScreen
        title="正在连接家庭厨房…"
        description="家庭数据加载中…"
      />
    );
  }
  const isInitialWorkspaceLoading = !hasBooted && isWorkspaceBootLoading;

  return (
    <AppShell
      activeTab={navigation.state.primaryTab}
      isPhoneViewport={isPhoneViewport}
      sidebarCollapsed={sidebarCollapsed}
      familyName={sidebarFamilyName}
      familyMotto={sidebarMotto}
      familyLocation={sidebarLocation}
      familyMemberLabel={sidebarMemberLabel}
      familyActivityLabel={sidebarActivityLabel}
      userName={headerName}
      userSeed={currentUser?.avatar_seed ?? headerName}
      userImageUrl={currentUser?.avatar_image?.url}
      userMeta={sidebarUserMeta}
      userNote={sidebarUserNote}
      notice={noticeToast}
      notifications={appNotifications.items}
      notificationsLoading={appNotifications.isLoading}
      onDismissBackgroundTask={aiImageJobMonitor.dismissJob}
      onDismissCompletedBackgroundTasks={aiImageJobMonitor.dismissCompletedJobs}
      onRestoreDismissedBackgroundTasks={aiImageJobMonitor.restoreDismissedJobs}
      onRetryBackgroundTask={aiImageJobMonitor.retryJob}
      retryingBackgroundTaskId={aiImageJobMonitor.retryingJobId}
      onTabChange={handlePrimaryTabChange}
      onToggleSidebar={() => setSidebarCollapsed((current) => !current)}
      onOpenProfile={() => {
        navigation.navigate({ workspace: 'family', view: 'profile' });
        setFamilyOverlayMode('profile');
      }}
      onLogout={handleLogout}
    >
      {authRecoveryError && (
        <AuthRecoveryNotice error={authRecoveryError} busy={isAuthRecovering} onRetry={() => void retrySession()} />
      )}
      {isInitialWorkspaceLoading ? (
        <PageLoadingState
          title="家庭厨房"
          description="正在同步家庭数据，请稍候。"
          eyebrow="加载中"
          action={
            navigation.state.primaryTab === 'ai' ? (
              <button
                className="ghost-button"
                type="button"
                onClick={() => handlePrimaryTabChange('home')}
              >
                返回首页
              </button>
            ) : undefined
          }
        />
      ) : (
        <Suspense
          fallback={(
            <PageLoadingState
              title="家庭厨房"
              description="页面内容正在加载，请稍候。"
              eyebrow="正在准备"
              action={
                navigation.state.primaryTab === 'ai' ? (
                  <button
                    className="ghost-button"
                    type="button"
                    onClick={() => handlePrimaryTabChange('home')}
                  >
                    返回首页
                  </button>
                ) : undefined
              }
            />
          )}
        >
          <AppWorkspaceRouteComposition
            navigation={navigation}
            shell={{
              isPhoneViewport,
              mobileNotificationCenter,
              resolveDashboardAssetUrl,
              showNotice,
              openGlobalSearch: () => setGlobalSearchOpen(true),
              handleLogout,
            }}
            session={{
              user,
              membership,
              currentUser,
              isOwner,
            }}
            queries={workspaceQueries}
            mutations={mutations}
            mealRecord={{
              resultState: mealRecordResultState,
              loadMealCandidates,
            }}
            home={{
              viewModel: homeViewModel,
              selectedPlanSummary,
              homeBusinessDateKey,
              homeInventoryReadState,
              onRetryHomeInventory: () => void retryHomeInventory(),
              showNextDesktopRecommendations,
              showNextMobileRecommendation,
              startRecommendedRecipe,
              setSelectedDashboardPlanDate,
              openHomePlanAddDialog,
              openHomePlanAddEmptyDialog,
              openHomePlanDetail,
              handleOpenActionGroup,
              openIngredientsCatalog,
              openIngredientShopping,
              openFoodShopping: openHomeFoodShoppingDialog,
              openIngredientCreate,
              openIngredientPriority,
              openShoppingIntake,
              openFamilyActivity,
              openFoodPlanWeek,
              retryHomeHighlights,
              retryHomeRecommendations,
              retryHomeFoodPlan,
              openReconciliation,
              foodPlanWeekNavigation,
              onOverlayDataNeedsChange: handleHomeOverlayDataNeedsChange,
            }}
            eat={{
              foodPlanWeekRange,
              foodPlanNavigationRequest,
              foodPlanWeekNavigation,
              startRecipeCook,
              startCookWithFood,
              cookResumePromptOpen,
              setCookResumePromptOpen,
            }}
            ingredients={{
              ingredientNavigationRequest,
              consumeIngredientNavigationRequest,
              recentBannerOperation,
              inventoryRevertPending: revertInventoryOperationMutation.isPending,
              openShoppingIntake,
              openReconciliation,
              openOperationHistory,
              handleRevertInventoryOperation,
            }}
            family={{
              viewModel: familyViewModel,
              editingMember,
              familyActivityQuery,
              settings: familySettings,
            }}
          />
        </Suspense>
      )}

      <Suspense fallback={null}>
        <AppOverlayHost
          state={appOverlayState}
          global={{
            search: {
              open: globalSearchOpen,
              onClose: () => setGlobalSearchOpen(false),
              onSelect: handleGlobalSearchSelect,
            },
            shopping: {
              open: homeShoppingState.open,
              closeOverlay: () => {
                if (!createShoppingMutation.isPending) homeShoppingState.setOpen(false);
              },
              ingredients,
              foods,
              shoppingForm: homeShoppingState.form,
              setShoppingForm: homeShoppingState.setForm,
              submitShopping: submitHomeShopping,
              isCreatingShopping: createShoppingMutation.isPending,
            },
          }}
          home={homeDashboardDialogProps}
          inventory={inventoryMaintenanceDialogProps}
        />
      </Suspense>
    </AppShell>
  );
}

export default App;
