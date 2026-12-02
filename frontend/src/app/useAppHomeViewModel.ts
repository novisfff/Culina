import { useMemo } from 'react';
import type {
  ActivityHighlightsResponse,
  FamilyDetail,
  Food,
  FoodPlanItem,
  FoodRecommendations,
  Ingredient,
  IngredientInventoryState,
  InventoryItem,
  MealLog,
  Member,
  Recipe,
  ShoppingListItem,
  UserSummary,
} from '../api/types';
import {
  buildInventoryActionGroups,
  countUniqueAvailableIngredients,
  type InventoryActionGroup,
} from '../features/inventory/inventoryActionModel';
import { businessDateKey } from '../lib/date';
import type { HomeInventoryReadState } from '../features/home/homeInventoryReadState';
import {
  buildHomeDashboardViewModel,
  buildHomeHighlightsViewModel,
  buildHomeRecommendationsState,
  buildHomeRequiredActions,
  buildHomeWeekPlanState,
  type DashboardPlanDay,
  type DashboardRecommendation,
  type DashboardStat,
  type HomeInventoryAlert,
  type HomeRequiredAction,
} from '../features/home/homeDashboardModel';

type HomeActivityHighlightsInput = {
  data?: ActivityHighlightsResponse;
  isLoading: boolean;
  isError: boolean;
  isFetching: boolean;
};

type HomeRecommendationsQueryInput = {
  data?: FoodRecommendations | null;
  isLoading: boolean;
  isError: boolean;
  isFetching: boolean;
};

type HomeFoodPlanQueryInput = {
  hasData: boolean;
  isLoading: boolean;
  isError: boolean;
  isFetching: boolean;
  isPlaceholderData?: boolean;
};

export type UseAppHomeViewModelArgs = {
  /** Skip heavy home-only derivations when another primary workspace is active. Defaults to true. */
  isHomeActive?: boolean;
  user: UserSummary | null;
  membershipRole?: string | null;
  family: FamilyDetail | null | undefined;
  members: Member[];
  memberEditMemberId: string;
  ingredients: Ingredient[];
  inventoryItems: InventoryItem[];
  inventoryStates?: IngredientInventoryState[];
  shoppingItems: ShoppingListItem[];
  recipes: Recipe[];
  foods: Food[];
  foodPlanItems: FoodPlanItem[];
  foodRecommendations: FoodRecommendations | null;
  recommendationsQuery?: HomeRecommendationsQueryInput;
  foodPlanQuery?: HomeFoodPlanQueryInput;
  mealLogs: MealLog[];
  activityHighlights: HomeActivityHighlightsInput;
  desktopRecommendationCursor?: number;
  mobileRecommendationCursor?: number;
  selectedDashboardPlanDate: string;
  foodPlanWeekRange: { start: string; end: string };
  homePlanDetailItemId: string | null;
  isHomePlanAddDialogOpen?: boolean;
  homePlanAddFoodId: string | null;
  homePlanAddFoodSearch: string;
  /** Optional prebuilt groups so App can share one projection with home state. */
  inventoryActionGroups?: InventoryActionGroup[];
  inventoryReadState?: HomeInventoryReadState;
  /** Stable Asia/Shanghai business date string (YYYY-MM-DD). */
  businessDateKey?: string;
  now?: Date;
};

const EMPTY_GROUPS: InventoryActionGroup[] = [];
const EMPTY_ALERTS: HomeInventoryAlert[] = [];
const EMPTY_STATS: DashboardStat[] = [];
const EMPTY_RECS: DashboardRecommendation[] = [];
const EMPTY_PLAN_DAYS: DashboardPlanDay[] = [];
const EMPTY_REQUIRED_ACTIONS: HomeRequiredAction[] = [];
const EMPTY_FOODS: Food[] = [];
const EMPTY_PLAN_ITEMS: FoodPlanItem[] = [];
const EMPTY_SHOPPING: ShoppingListItem[] = [];
const EMPTY_MEALS: MealLog[] = [];

/** Pure derivation for home and shell view models (callable outside React in unit tests). */
export function buildAppHomeViewModel(args: UseAppHomeViewModelArgs) {
  const isHomeActive = args.isHomeActive ?? true;
  const businessDate = args.businessDateKey ?? businessDateKey(args.now ?? new Date(), 'Asia/Shanghai');
  const today = businessDate;

  const currentUser = args.user;
  const isOwner = args.membershipRole === 'Owner';
  const aiRecommendationCount = (args.family?.ai_recommendations ?? []).length;
  const recentMeals = args.mealLogs.slice(0, 6);
  const editingMember = args.members.find((member) => member.id === args.memberEditMemberId);
  const homeHighlightsViewModel = buildHomeHighlightsViewModel(args.activityHighlights);
  const headerName = currentUser?.display_name ?? '家庭成员';
  const sidebarRoleLabel = args.membershipRole === 'Owner' ? '家庭主理人' : '成员';
  const sidebarFamilyName = args.family?.name ?? 'Culina 家庭厨房';
  const sidebarLocation = args.family?.location || '还没有填写位置';
  const sidebarMotto = args.family?.motto || '把食物、食材、记录和协作放在一个温暖的家庭厨房里。';
  const sidebarMemberLabel = `${args.members.length} 位成员`;
  const sidebarActivityLabel = homeHighlightsViewModel.weekCountLabel;
  const sidebarUserMeta = currentUser?.username ? `${sidebarRoleLabel} · ${currentUser.username}` : sidebarRoleLabel;
  const sidebarUserNote = args.family?.location
    ? `${args.family.location} · ${sidebarFamilyName}`
    : sidebarFamilyName;

  const homePlanDetailItem = args.homePlanDetailItemId
    ? args.foodPlanItems.find((item) => item.id === args.homePlanDetailItemId) ?? null
    : null;
  const homePlanDetailFood = homePlanDetailItem
    ? args.foods.find((food) => food.id === homePlanDetailItem.food_id) ?? null
    : null;
  const homePlanAddFood = args.homePlanAddFoodId
    ? args.foods.find((food) => food.id === args.homePlanAddFoodId) ?? null
    : null;

  const needsPlanAddOptions = isHomeActive || Boolean(args.isHomePlanAddDialogOpen);
  const homePlanAddFoodOptions = needsPlanAddOptions
    ? args.foods.filter((food) => {
        const query = args.homePlanAddFoodSearch.trim().toLowerCase();
        if (!query) return true;
        return [food.name, food.category, food.source_name, food.purchase_source, food.scene, food.notes, food.routine_note]
          .filter(Boolean)
          .join(' ')
          .toLowerCase()
          .includes(query);
      })
    : EMPTY_FOODS;

  const homeRecommendationsState = buildHomeRecommendationsState(
    args.recommendationsQuery ?? {
      data: args.foodRecommendations,
      isLoading: false,
      isError: false,
      isFetching: false,
    },
  );
  const homeWeekPlanState = buildHomeWeekPlanState(
    args.foodPlanQuery ?? {
      hasData: true,
      isLoading: false,
      isError: false,
      isFetching: false,
      isPlaceholderData: false,
    },
  );

  if (!isHomeActive) {
    return {
      homePlanDetailItem,
      homePlanDetailFood,
      homePlanAddFood,
      homePlanAddFoodOptions,
      currentUser,
      isOwner,
      inventoryActionGroups: EMPTY_GROUPS,
      inventoryAlerts: EMPTY_ALERTS,
      businessDateKey: businessDate,
      aiRecommendationCount,
      recentMeals,
      editingMember,
      headerName,
      sidebarRoleLabel,
      sidebarFamilyName,
      sidebarLocation,
      sidebarMotto,
      sidebarMemberLabel,
      sidebarActivityLabel,
      sidebarUserMeta,
      sidebarUserNote,
      today,
      availableInventoryCount: 0,
      homeEligibleInventoryActionGroups: EMPTY_GROUPS,
      homeInventoryActionGroups: EMPTY_GROUPS,
      homeInventoryActionCount: 0,
      hasLaterInventoryActionGroups: false,
      hasFullListInventoryActionGroups: false,
      activeFoodPlanItems: EMPTY_PLAN_ITEMS,
      pendingShoppingPreview: EMPTY_SHOPPING,
      pendingShoppingCount: 0,
      todaysMeals: EMPTY_MEALS,
      dashboardStats: EMPTY_STATS,
      dashboardRecommendationItems: EMPTY_RECS,
      desktopRecommendations: EMPTY_RECS,
      mobileRecommendations: EMPTY_RECS,
      canChangeDesktopRecommendations: false,
      canChangeMobileRecommendation: false,
      dashboardPlanDays: EMPTY_PLAN_DAYS,
      selectedDashboardPlanDay: undefined,
      selectedDashboardPlanDateLabel: '',
      homeHighlightsViewModel,
      homeRequiredActions: EMPTY_REQUIRED_ACTIONS,
      hasMoreHomeActions: false,
      homeRecommendationsState,
      homeWeekPlanState,
    };
  }

  const canSuggest = args.inventoryReadState?.canSuggest ?? true;
  const inventoryActionGroups = !canSuggest ? [] : args.inventoryActionGroups ?? buildInventoryActionGroups({
    inventoryItems: args.inventoryItems,
    inventoryStates: args.inventoryStates ?? [],
    ingredients: args.ingredients,
    foods: args.foods,
    shoppingItems: args.shoppingItems,
    referenceDate: businessDate,
  });
  const availableIngredientCount = countUniqueAvailableIngredients({
    inventoryItems: args.inventoryItems,
    inventoryStates: args.inventoryStates ?? [],
    referenceDate: businessDate,
  });

  const dashboardViewModel = buildHomeDashboardViewModel({
    inventoryItems: args.inventoryItems,
    inventoryActionGroups,
    availableIngredientCount,
    shoppingItems: args.shoppingItems,
    foodPlanItems: args.foodPlanItems,
    foodRecommendations: args.foodRecommendations,
    recipes: args.recipes,
    mealLogs: args.mealLogs,
    today,
    desktopRecommendationCursor: args.desktopRecommendationCursor,
    mobileRecommendationCursor: args.mobileRecommendationCursor,
    selectedDashboardPlanDate: args.selectedDashboardPlanDate,
    foodPlanWeekRange: args.foodPlanWeekRange,
  });
  const {
    actions: homeRequiredActions,
    hasMoreHomeActions,
  } = buildHomeRequiredActions({
    inventoryGroups: dashboardViewModel.homeEligibleInventoryActionGroups,
    pendingShoppingCount: canSuggest ? dashboardViewModel.pendingShoppingCount : 0,
  });

  const inventoryAlerts: HomeInventoryAlert[] = dashboardViewModel.homeEligibleInventoryActionGroups.map((group) => ({
    id: group.id,
    title: group.title,
    detail: group.detail,
    tone: group.kind === 'low_stock' ? ('warning' as const) : ('danger' as const),
  }));

  return {
    homePlanDetailItem,
    homePlanDetailFood,
    homePlanAddFood,
    homePlanAddFoodOptions,
    currentUser,
    isOwner,
    inventoryActionGroups,
    inventoryAlerts,
    businessDateKey: businessDate,
    aiRecommendationCount,
    recentMeals,
    editingMember,
    headerName,
    sidebarRoleLabel,
    sidebarFamilyName,
    sidebarLocation,
    sidebarMotto,
    sidebarMemberLabel,
    sidebarActivityLabel,
    sidebarUserMeta,
    sidebarUserNote,
    today,
    ...dashboardViewModel,
    dashboardStats: dashboardViewModel.dashboardStats.map((stat) => {
      if (stat.label === '本周已安排餐食') {
        if (homeWeekPlanState.phase === 'loading' || homeWeekPlanState.isPlaceholderData) {
          return { ...stat, value: '—', unit: '', detail: '正在同步本周安排' };
        }
        if (homeWeekPlanState.phase === 'error') {
          return { ...stat, value: '—', unit: '', detail: '数据暂未确认' };
        }
        if (homeWeekPlanState.hasRefreshError) {
          return { ...stat, detail: '上次读取的数据' };
        }
        return stat;
      }
      const state = args.inventoryReadState;
      if (!state) return stat;
      const available = stat.label === '待采购' ? state.hasShoppingData
        : stat.label === '在库食材' ? state.hasInventoryData
        : stat.label === '需要处理的食材' ? state.canSuggest : true;
      if (!available) return { ...stat, value: '—', unit: '', detail: '数据暂未确认' };
      if (state.hasError && (stat.label === '在库食材' || stat.label === '待采购')) {
        return { ...stat, detail: '上次读取的数据' };
      }
      return stat;
    }),
    homeHighlightsViewModel,
    homeRequiredActions,
    hasMoreHomeActions,
    homeRecommendationsState,
    homeWeekPlanState,
  };
}

export function useAppHomeViewModel(args: UseAppHomeViewModelArgs) {
  const {
    isHomeActive = true,
    user,
    membershipRole,
    family,
    members,
    memberEditMemberId,
    ingredients,
    inventoryItems,
    inventoryStates,
    shoppingItems,
    recipes,
    foods,
    foodPlanItems,
    foodRecommendations,
    recommendationsQuery,
    foodPlanQuery,
    mealLogs,
    activityHighlights,
    desktopRecommendationCursor,
    mobileRecommendationCursor,
    selectedDashboardPlanDate,
    foodPlanWeekRange,
    homePlanDetailItemId,
    isHomePlanAddDialogOpen,
    homePlanAddFoodId,
    homePlanAddFoodSearch,
    inventoryActionGroups,
    inventoryReadState,
    businessDateKey: injectedBusinessDateKey,
    now,
  } = args;

  const resolvedBusinessDateKey = injectedBusinessDateKey ?? businessDateKey(now ?? new Date(), 'Asia/Shanghai');

  return useMemo(
    () =>
      buildAppHomeViewModel({
        isHomeActive,
        user,
        membershipRole,
        family,
        members,
        memberEditMemberId,
        ingredients,
        inventoryItems,
        inventoryStates,
        shoppingItems,
        recipes,
        foods,
        foodPlanItems,
        foodRecommendations,
        recommendationsQuery,
        foodPlanQuery,
        mealLogs,
        activityHighlights,
        desktopRecommendationCursor,
        mobileRecommendationCursor,
        selectedDashboardPlanDate,
        foodPlanWeekRange,
        homePlanDetailItemId,
        isHomePlanAddDialogOpen,
        homePlanAddFoodId,
        homePlanAddFoodSearch,
        inventoryActionGroups,
        inventoryReadState,
        businessDateKey: resolvedBusinessDateKey,
      }),
    [
      isHomeActive,
      user,
      membershipRole,
      family,
      members,
      memberEditMemberId,
      ingredients,
      inventoryItems,
      inventoryStates,
      shoppingItems,
      recipes,
      foods,
      foodPlanItems,
      foodRecommendations,
      recommendationsQuery?.data,
      recommendationsQuery?.isLoading,
      recommendationsQuery?.isError,
      recommendationsQuery?.isFetching,
      foodPlanQuery?.hasData,
      foodPlanQuery?.isLoading,
      foodPlanQuery?.isError,
      foodPlanQuery?.isFetching,
      foodPlanQuery?.isPlaceholderData,
      mealLogs,
      activityHighlights.data,
      activityHighlights.isLoading,
      activityHighlights.isError,
      activityHighlights.isFetching,
      desktopRecommendationCursor,
      mobileRecommendationCursor,
      selectedDashboardPlanDate,
      foodPlanWeekRange.start,
      foodPlanWeekRange.end,
      homePlanDetailItemId,
      isHomePlanAddDialogOpen,
      homePlanAddFoodId,
      homePlanAddFoodSearch,
      inventoryActionGroups,
      inventoryReadState?.hasInventoryData,
      inventoryReadState?.hasShoppingData,
      inventoryReadState?.canSuggest,
      inventoryReadState?.hasError,
      inventoryReadState?.isFetching,
      resolvedBusinessDateKey,
    ],
  );
}
