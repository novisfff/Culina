import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Food, Recipe } from '../api/types';
import { initialNavigationState, type AppNavigationState } from './appNavigationModel';
import {
  AppWorkspaceRouteComposition,
  type AppWorkspaceRouteCompositionProps,
} from './AppWorkspaceRouteComposition';

const homeRouteSpy = vi.fn();
const eatRouteSpy = vi.fn();
const foodRouteSpy = vi.fn();
const mealLogRouteSpy = vi.fn();
const ingredientRouteSpy = vi.fn();
const aiRouteSpy = vi.fn();
const familyRouteSpy = vi.fn();

vi.mock('./AppHomeWorkspaceRoute', () => ({
  AppHomeWorkspaceRoute: (props: Record<string, unknown>) => {
    homeRouteSpy(props);
    return <div data-testid="mock-home-route">home</div>;
  },
}));

vi.mock('./AppEatWorkspaceRoute', () => ({
  AppEatWorkspaceRoute: (props: Record<string, unknown>) => {
    eatRouteSpy(props);
    return (
      <div data-testid="mock-eat-route">
        {props.discoverContent as React.ReactNode}
        {props.historyContent as React.ReactNode}
      </div>
    );
  },
}));

vi.mock('./AppFoodWorkspaceRoute', () => ({
  AppFoodWorkspaceRoute: (props: Record<string, unknown>) => {
    foodRouteSpy(props);
    return <div data-testid="mock-food-route">discover</div>;
  },
}));

vi.mock('./AppMealLogWorkspaceRoute', () => ({
  AppMealLogWorkspaceRoute: (props: Record<string, unknown>) => {
    mealLogRouteSpy(props);
    return <div data-testid="mock-history-route">history</div>;
  },
}));

vi.mock('./AppIngredientWorkspaceRoute', () => ({
  AppIngredientWorkspaceRoute: (props: Record<string, unknown>) => {
    ingredientRouteSpy(props);
    return <div data-testid="mock-ingredient-route">ingredients</div>;
  },
}));

vi.mock('./AppAiWorkspaceRoute', () => ({
  AppAiWorkspaceRoute: (props: Record<string, unknown>) => {
    aiRouteSpy(props);
    return <div data-testid="mock-ai-route">ai</div>;
  },
}));

vi.mock('./AppFamilyWorkspaceRoute', () => ({
  AppFamilyWorkspaceRoute: (props: Record<string, unknown>) => {
    familyRouteSpy(props);
    return <div data-testid="mock-family-route">family</div>;
  },
}));

function makeQuery(overrides: Record<string, unknown> = {}) {
  return {
    data: [],
    isLoading: false,
    isPending: false,
    isFetching: false,
    isError: false,
    isSuccess: true,
    error: null,
    refetch: vi.fn(async () => undefined),
    ...overrides,
  };
}

function makeMutation() {
  return {
    isPending: false,
    mutateAsync: vi.fn(async () => undefined),
  };
}

function makeProps(
  navigationState: AppNavigationState,
  overrides: {
    isPhoneViewport?: boolean;
    cookResumePromptOpen?: boolean;
    activeFoods?: Food[];
    archivedFoods?: Food[];
    activeRecipes?: Recipe[];
    archivedRecipes?: Recipe[];
  } = {},
): AppWorkspaceRouteCompositionProps {
  const activeFoods = overrides.activeFoods ?? [];
  const archivedFoods = overrides.archivedFoods ?? activeFoods;
  const activeRecipes = overrides.activeRecipes ?? [];
  const archivedRecipes = overrides.archivedRecipes ?? activeRecipes;

  const queries = {
    familyQuery: makeQuery({ data: { id: 'fam-1', name: '测试家庭' } }),
    membersQuery: makeQuery(),
    ingredientsQuery: makeQuery(),
    inventoryQuery: makeQuery(),
    inventoryStatesQuery: makeQuery(),
    shoppingQuery: makeQuery(),
    inventoryOperationsQuery: makeQuery(),
    recipesQuery: makeQuery({ data: activeRecipes }),
    foodsQuery: makeQuery({ data: activeFoods }),
    eatTaskFoods: archivedFoods,
    eatTaskRecipes: archivedRecipes,
    eatTaskFoodsQuery: makeQuery({ data: archivedFoods }),
    eatTaskRecipesQuery: makeQuery({ data: archivedRecipes }),
    foodPlanQuery: makeQuery(),
    foodPlanDetailQuery: makeQuery({ data: null }),
    foodScenesQuery: makeQuery(),
    foodRecommendationsQuery: makeQuery({ data: null }),
    mealLogsQuery: makeQuery(),
    needsMealLogDetailFallback: false,
    mealLogDetailQuery: makeQuery({ data: null }),
    mealLogDetail: null,
    mealInsightsQuery: makeQuery(),
    activityLogsQuery: makeQuery(),
    activityHighlightsQuery: makeQuery({ data: null }),
    aiConversationsQuery: makeQuery(),
    members: [],
    ingredients: [],
    inventoryItems: [],
    inventoryStates: [],
    shoppingItems: [],
    doneShoppingTotalCount: 0,
    hasMoreDoneShopping: false,
    isLoadingMoreDoneShopping: false,
    loadMoreDoneShoppingError: null,
    loadMoreDoneShopping: vi.fn(async () => undefined),
    inventoryOperations: [],
    recipes: activeRecipes,
    foodPlanItems: [],
    foodPlanDetail: null,
    foodScenes: [],
    foods: activeFoods,
    foodRecommendations: null,
    mealLogs: [],
    mealLogsTotalCount: 0,
    hasMoreMealLogs: false,
    isLoadingMoreMealLogs: false,
    loadMoreMealLogsError: null,
    loadMoreMealLogs: vi.fn(async () => undefined),
    mealInsights: [],
    aiConversations: [],
    family: { id: 'fam-1', name: '测试家庭' },
  } as unknown as AppWorkspaceRouteCompositionProps['queries'];

  const mutations = {
    createIngredientMutation: makeMutation(),
    updateIngredientMutation: makeMutation(),
    transitionIngredientTrackingModeMutation: makeMutation(),
    archiveIngredientMutation: makeMutation(),
    restoreIngredientMutation: makeMutation(),
    deleteIngredientMutation: makeMutation(),
    createInventoryMutation: makeMutation(),
    upsertInventoryStateMutation: makeMutation(),
    snoozeStateExpiryAlertMutation: makeMutation(),
    correctStateExpiryDateMutation: makeMutation(),
    setInventoryStateAbsentMutation: makeMutation(),
    consumeInventoryMutation: makeMutation(),
    disposeInventoryMutation: makeMutation(),
    disposeExpiredInventoryMutation: makeMutation(),
    snoozeInventoryExpiryAlertsMutation: makeMutation(),
    correctInventoryExpiryDateMutation: makeMutation(),
    createShoppingMutation: makeMutation(),
    updateShoppingMutation: makeMutation(),
    deleteShoppingMutation: makeMutation(),
    clearCompletedShoppingMutation: makeMutation(),
    submitShoppingIntakeMutation: makeMutation(),
    submitInventoryReconciliationMutation: makeMutation(),
    revertInventoryOperationMutation: makeMutation(),
    createRecipeMutation: makeMutation(),
    updateRecipeMutation: makeMutation(),
    deleteRecipeMutation: makeMutation(),
    archiveRecipeMutation: makeMutation(),
    restoreRecipeMutation: makeMutation(),
    cookRecipeMutation: makeMutation(),
    previewCookRecipeMutation: makeMutation(),
    revertRecipeCookLogMutation: makeMutation(),
    createFoodPlanItemMutation: makeMutation(),
    updateFoodPlanItemMutation: makeMutation(),
    deleteFoodPlanItemMutation: makeMutation(),
    createFoodSceneMutation: makeMutation(),
    updateFoodSceneMutation: makeMutation(),
    deleteFoodSceneMutation: makeMutation(),
    createFoodMutation: makeMutation(),
    updateFoodMutation: makeMutation(),
    toggleFavoriteMutation: makeMutation(),
    archiveFoodMutation: makeMutation(),
    restoreFoodMutation: makeMutation(),
    deleteFoodMutation: makeMutation(),
    updateMealMutation: makeMutation(),
    recordMealMutation: makeMutation(),
    updateMealCompositionMutation: makeMutation(),
    revertMealRecordMutation: makeMutation(),
    deleteMealMutation: makeMutation(),
    completeFoodPlanItemMutation: makeMutation(),
  } as unknown as AppWorkspaceRouteCompositionProps['mutations'];

  return {
    navigation: {
      state: navigationState,
      navigate: vi.fn(),
      closeTask: vi.fn(),
      registerBaseViewFocusTarget: vi.fn(),
      registerTaskHeading: vi.fn(),
    } as unknown as AppWorkspaceRouteCompositionProps['navigation'],
    shell: {
      isPhoneViewport: overrides.isPhoneViewport ?? false,
      mobileNotificationCenter: null,
      resolveDashboardAssetUrl: (url) => url,
      showNotice: vi.fn(),
      openGlobalSearch: vi.fn(),
      handleLogout: vi.fn(),
    },
    session: {
      user: { id: 'user-1', name: '小李', username: 'li', must_change_password: false } as unknown as AppWorkspaceRouteCompositionProps['session']['user'],
      membership: { family_id: 'fam-1', role: 'Owner' } as unknown as AppWorkspaceRouteCompositionProps['session']['membership'],
      currentUser: null,
      isOwner: true,
    },
    queries,
    mutations,
    mealRecord: {
      resultState: {
        result: null,
        isReverting: false,
        isRating: false,
        revertError: null,
        rateError: null,
        publishRecordResult: vi.fn(),
        revert: vi.fn(async () => undefined),
        viewMeal: vi.fn(),
        rate: vi.fn(async () => undefined),
        dismiss: vi.fn(),
      } as unknown as AppWorkspaceRouteCompositionProps['mealRecord']['resultState'],
      loadMealCandidates: vi.fn(async () => ({ items: [] })) as unknown as AppWorkspaceRouteCompositionProps['mealRecord']['loadMealCandidates'],
    },
    home: {
      viewModel: {
        sidebarFamilyName: '测试家庭',
        sidebarMotto: '',
        sidebarLocation: '',
        sidebarMemberLabel: '2 人',
        sidebarActivityLabel: '',
        inventoryAlerts: [],
        dashboardStats: {},
        desktopRecommendations: [],
        mobileRecommendations: [],
        dashboardRecommendationItems: [],
        homeRecommendationsState: { status: 'empty' },
        homeWeekPlanState: { status: 'empty' },
        homeRequiredActions: [],
        hasMoreHomeActions: false,
        dashboardPlanDays: [],
        selectedDashboardPlanDay: null,
        homeHighlightsViewModel: {},
      } as unknown as AppWorkspaceRouteCompositionProps['home']['viewModel'],
      selectedPlanSummary: '',
      homeBusinessDateKey: '2026-12-03',
      homeInventoryReadState: { canSuggest: true, status: 'ready' } as unknown as AppWorkspaceRouteCompositionProps['home']['homeInventoryReadState'],
      onRetryHomeInventory: vi.fn(),
      showNextDesktopRecommendations: vi.fn(),
      showNextMobileRecommendation: vi.fn(),
      startRecommendedRecipe: vi.fn(),
      setSelectedDashboardPlanDate: vi.fn(),
      openHomePlanAddDialog: vi.fn(),
      openHomePlanAddEmptyDialog: vi.fn(),
      openHomePlanDetail: vi.fn(),
      handleOpenActionGroup: vi.fn(),
      openIngredientsCatalog: vi.fn(),
      openIngredientShopping: vi.fn(),
      openFoodShopping: vi.fn(),
      openIngredientCreate: vi.fn(),
      openIngredientPriority: vi.fn(),
      openShoppingIntake: vi.fn(),
      openFamilyActivity: vi.fn(),
      openFoodPlanWeek: vi.fn(),
      retryHomeHighlights: vi.fn(),
      retryHomeRecommendations: vi.fn(),
      retryHomeFoodPlan: vi.fn(),
      openReconciliation: vi.fn(),
      foodPlanWeekNavigation: {
        previousWeek: vi.fn(),
        currentWeek: vi.fn(),
        nextWeek: vi.fn(),
      },
    },
    eat: {
      foodPlanWeekRange: { start: '2026-12-01', end: '2026-12-07' },
      foodPlanNavigationRequest: null,
      foodPlanWeekNavigation: {
        previousWeek: vi.fn(),
        currentWeek: vi.fn(),
        nextWeek: vi.fn(),
      },
      startRecipeCook: vi.fn(),
      startCookWithFood: vi.fn(),
      cookResumePromptOpen: overrides.cookResumePromptOpen ?? false,
      setCookResumePromptOpen: vi.fn(),
    },
    ingredients: {
      ingredientNavigationRequest: null,
      consumeIngredientNavigationRequest: vi.fn(),
      recentBannerOperation: null,
      inventoryRevertPending: false,
      openShoppingIntake: vi.fn(),
      openReconciliation: vi.fn(),
      openOperationHistory: vi.fn(),
      handleRevertInventoryOperation: vi.fn(async () => undefined),
    },
    family: {
      viewModel: {
        familyHeroImageUrl: undefined,
        familyStatCards: [],
        currentUserRecentLogs: null,
        familyOwnerMember: undefined,
        activityPhase: 'empty',
      } as unknown as AppWorkspaceRouteCompositionProps['family']['viewModel'],
      editingMember: undefined,
      familyActivityQuery: makeQuery() as unknown as AppWorkspaceRouteCompositionProps['family']['familyActivityQuery'],
      settings: {} as unknown as AppWorkspaceRouteCompositionProps['family']['settings'],
    },
  };
}

describe('AppWorkspaceRouteComposition', () => {
  beforeEach(() => {
    homeRouteSpy.mockClear();
    eatRouteSpy.mockClear();
    foodRouteSpy.mockClear();
    mealLogRouteSpy.mockClear();
    ingredientRouteSpy.mockClear();
    aiRouteSpy.mockClear();
    familyRouteSpy.mockClear();
  });

  it('mounts only the active workspace composer when on home', () => {
    render(
      <AppWorkspaceRouteComposition
        {...makeProps({ ...initialNavigationState, primaryTab: 'home' })}
      />,
    );

    expect(screen.getByTestId('mock-home-route')).toBeInTheDocument();
    expect(homeRouteSpy).toHaveBeenCalledTimes(1);
    expect(eatRouteSpy).not.toHaveBeenCalled();
    expect(foodRouteSpy).not.toHaveBeenCalled();
    expect(mealLogRouteSpy).not.toHaveBeenCalled();
    expect(ingredientRouteSpy).not.toHaveBeenCalled();
    expect(aiRouteSpy).not.toHaveBeenCalled();
    expect(familyRouteSpy).not.toHaveBeenCalled();
  });

  it('mounts only the active Eat base view and forwards archived eatTask foods/recipes and viewport state', () => {
    const archivedFood = { id: 'food-archived-1', name: '旧红烧肉', is_archived: true } as unknown as Food;
    const archivedRecipe = { id: 'recipe-archived-1', title: '旧红烧肉做法', is_archived: true } as unknown as Recipe;

    const { rerender } = render(
      <AppWorkspaceRouteComposition
        {...makeProps(
          {
            ...initialNavigationState,
            primaryTab: 'eat',
            eat: {
              ...initialNavigationState.eat,
              baseView: 'discover',
              task: { kind: 'food-detail', foodId: 'food-archived-1', returnTo: 'discover' },
            },
          },
          {
            isPhoneViewport: true,
            activeFoods: [],
            archivedFoods: [archivedFood],
            activeRecipes: [],
            archivedRecipes: [archivedRecipe],
          },
        )}
      />,
    );

    expect(screen.getByTestId('mock-eat-route')).toBeInTheDocument();
    expect(screen.getByTestId('mock-food-route')).toBeInTheDocument();
    expect(screen.queryByTestId('mock-history-route')).not.toBeInTheDocument();
    expect(homeRouteSpy).not.toHaveBeenCalled();

    const eatProps = eatRouteSpy.mock.calls[0]?.[0] as {
      taskResolutionArgs: { foods: Food[]; recipes: Recipe[] };
      taskBodyArgs: { foods: Food[]; recipes: Recipe[]; isPhoneViewport?: boolean };
      historyContent: unknown;
    };
    expect(eatProps.taskResolutionArgs.foods).toEqual([archivedFood]);
    expect(eatProps.taskResolutionArgs.recipes).toEqual([archivedRecipe]);
    expect(eatProps.taskBodyArgs.foods).toEqual([archivedFood]);
    expect(eatProps.taskBodyArgs.recipes).toEqual([archivedRecipe]);
    expect(eatProps.taskBodyArgs.isPhoneViewport).toBe(true);
    expect(eatProps.historyContent).toBeUndefined();

    foodRouteSpy.mockClear();
    mealLogRouteSpy.mockClear();

    rerender(
      <AppWorkspaceRouteComposition
        {...makeProps({
          ...initialNavigationState,
          primaryTab: 'eat',
          eat: {
            ...initialNavigationState.eat,
            baseView: 'history',
            task: null,
          },
        })}
      />,
    );

    expect(screen.getByTestId('mock-history-route')).toBeInTheDocument();
    expect(screen.queryByTestId('mock-food-route')).not.toBeInTheDocument();
    expect(foodRouteSpy).not.toHaveBeenCalled();
    expect(mealLogRouteSpy).toHaveBeenCalledTimes(1);
  });

  it('keeps discoverContent available during cook resume prompt on history baseView and deduplicates onRetryTask', () => {
    const sharedFoodsQuery = makeQuery({ isError: true });
    const sharedRecipesQuery = makeQuery({ isError: true });
    const props = makeProps(
      {
        ...initialNavigationState,
        primaryTab: 'eat',
        eat: {
          ...initialNavigationState.eat,
          baseView: 'history',
          task: null,
        },
      },
      { cookResumePromptOpen: true },
    );
    props.queries = {
      ...props.queries,
      foodsQuery: sharedFoodsQuery as unknown as AppWorkspaceRouteCompositionProps['queries']['foodsQuery'],
      eatTaskFoodsQuery: sharedFoodsQuery as unknown as AppWorkspaceRouteCompositionProps['queries']['eatTaskFoodsQuery'],
      recipesQuery: sharedRecipesQuery as unknown as AppWorkspaceRouteCompositionProps['queries']['recipesQuery'],
      eatTaskRecipesQuery: sharedRecipesQuery as unknown as AppWorkspaceRouteCompositionProps['queries']['eatTaskRecipesQuery'],
    };

    render(<AppWorkspaceRouteComposition {...props} />);

    expect(screen.getByTestId('mock-food-route')).toBeInTheDocument();
    expect(screen.getByTestId('mock-history-route')).toBeInTheDocument();

    const eatProps = eatRouteSpy.mock.calls[0]?.[0] as { onRetryTask: () => void };
    eatProps.onRetryTask();
    expect(sharedFoodsQuery.refetch).toHaveBeenCalledTimes(1);
    expect(sharedRecipesQuery.refetch).toHaveBeenCalledTimes(1);
  });

  it('passes lazy mealTaskContent only when eat meal-detail resolves a meal log', () => {
    const mealLog = {
      id: 'meal-1',
      meal_type: 'lunch',
      eaten_at: '2026-12-16T12:00:00Z',
      food_entries: [],
      participant_user_ids: [],
      photos: [],
      notes: '',
      row_version: 1,
    };
    const props = makeProps({
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: {
        ...initialNavigationState.eat,
        baseView: 'discover',
        task: { kind: 'meal-detail', mealLogId: 'meal-1', returnTo: 'discover' },
      },
    });
    props.queries = {
      ...props.queries,
      mealLogs: [mealLog] as unknown as AppWorkspaceRouteCompositionProps['queries']['mealLogs'],
    };

    const { rerender } = render(<AppWorkspaceRouteComposition {...props} />);
    const withMealProps = eatRouteSpy.mock.calls[0]?.[0] as { mealTaskContent?: unknown };
    expect(withMealProps.mealTaskContent).toBeDefined();

    eatRouteSpy.mockClear();
    rerender(
      <AppWorkspaceRouteComposition
        {...makeProps({
          ...initialNavigationState,
          primaryTab: 'eat',
          eat: {
            ...initialNavigationState.eat,
            baseView: 'discover',
            task: null,
          },
        })}
      />,
    );
    const withoutMealProps = eatRouteSpy.mock.calls[0]?.[0] as { mealTaskContent?: unknown };
    expect(withoutMealProps.mealTaskContent).toBeUndefined();
  });
});
