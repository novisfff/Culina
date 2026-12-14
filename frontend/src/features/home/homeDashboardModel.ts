import type {
  ActivityHighlight,
  ActivityHighlightsResponse,
  FoodPlanItem,
  FoodRecommendations,
  InventoryItem,
  MealLog,
  MealType,
  Recipe,
  ShoppingListItem,
} from '../../api/types';
import type { DashboardIconName } from '../../app/shellIcons';
import {
  selectHomeEligibleInventoryActionGroups,
  selectHomeInventoryActionGroups,
  type InventoryActionGroup,
} from '../inventory/inventoryActionModel';
import {
  addDateKeyDays,
  calendarDaysBetweenDateKeys,
  isInNextCalendarWeek,
  isRollingNextWeekBoundary,
  parseDateKey,
} from '../../lib/date';
import { isFoodPlanRecorded } from '../../lib/foodPlan';
import { formatDate, getFoodCover } from '../../lib/ui';

export const DASHBOARD_PLAN_MEAL_TYPES: MealType[] = ['breakfast', 'lunch', 'dinner', 'snack'];

export type HomeInventoryAlert = {
  id: string;
  title: string;
  detail: string;
  tone: 'warning' | 'danger';
};

export type HomeRecommendationsState = {
  phase: 'loading' | 'empty' | 'ready' | 'error';
  hasRefreshError: boolean;
  isRefreshing: boolean;
};

export type HomeWeekPlanState = {
  phase: 'loading' | 'ready' | 'error';
  hasRefreshError: boolean;
  isRefreshing: boolean;
  isPlaceholderData: boolean;
};

export type DashboardStat = {
  label: string;
  value: string;
  unit: string;
  detail: string;
  icon: DashboardIconName;
  tone: string;
};

export type DashboardRecommendation = {
  recommendation: FoodRecommendations['items'][number];
  coverUrl?: string;
};

export type DashboardPlanMeal = {
  mealType: MealType;
  items: FoodPlanItem[];
};

export type DashboardPlanDay = {
  date: string;
  weekday: string;
  dayLabel: string;
  mealItems: DashboardPlanMeal[];
  plannedMealCount: number;
  totalCount: number;
  isToday: boolean;
  isSelected: boolean;
  isYesterday?: boolean;
  isPast?: boolean;
  isNextWeek?: boolean;
  isWeekBoundary?: boolean;
};

export type DashboardPlanProgress = {
  totalCount: number;
  recordedCount: number;
  pendingCount: number;
  label: string;
  state: 'empty' | 'planned' | 'partial' | 'complete';
};

export function getDashboardPlanProgress(items: readonly FoodPlanItem[]): DashboardPlanProgress {
  const visibleItems = items.filter((item) => item.status !== 'skipped');
  const totalCount = visibleItems.length;
  const recordedCount = visibleItems.filter(isFoodPlanRecorded).length;
  const pendingCount = totalCount - recordedCount;
  if (totalCount === 0) {
    return { totalCount, recordedCount, pendingCount, label: '当天还没有安排餐食', state: 'empty' };
  }
  if (recordedCount === 0) {
    return { totalCount, recordedCount, pendingCount, label: `${totalCount} 项安排`, state: 'planned' };
  }
  if (pendingCount === 0) {
    return { totalCount, recordedCount, pendingCount, label: `${totalCount} 项已记录`, state: 'complete' };
  }
  return {
    totalCount,
    recordedCount,
    pendingCount,
    label: `已记录 ${recordedCount} / ${totalCount}`,
    state: 'partial',
  };
}

export type HomeRequiredAction =
  | { kind: 'inventory'; group: InventoryActionGroup }
  | { kind: 'shopping'; pendingCount: number };

export type HomeHighlightsViewModel = {
  items: ActivityHighlight[];
  phase: 'loading' | 'empty' | 'ready' | 'error';
  hasRefreshError: boolean;
  isRefreshing: boolean;
  weekCountLabel: string;
};

export function selectCircularWindow<T>(
  items: readonly T[],
  cursor: number,
  pageSize: number,
): T[] {
  if (items.length === 0 || pageSize <= 0) return [];
  const count = Math.min(items.length, pageSize);
  const normalizedCursor = ((cursor % items.length) + items.length) % items.length;
  return Array.from({ length: count }, (_, index) => items[(normalizedCursor + index) % items.length]);
}

export function advanceRecommendationCursor(cursor: number, sourceLength: number, step: number) {
  return sourceLength === 0 ? 0 : (cursor + step) % sourceLength;
}

export function buildHomeRequiredActions(input: {
  inventoryGroups: InventoryActionGroup[];
  pendingShoppingCount: number;
}): {
  actions: HomeRequiredAction[];
  hasMoreHomeActions: boolean;
} {
  const urgent = input.inventoryGroups
    .filter((group) => group.kind === 'expiry')
    .map((group) => ({ kind: 'inventory' as const, group }));
  const shopping =
    input.pendingShoppingCount > 0
      ? [{ kind: 'shopping' as const, pendingCount: input.pendingShoppingCount }]
      : [];
  const lowStock = input.inventoryGroups
    .filter((group) => group.kind === 'low_stock')
    .map((group) => ({ kind: 'inventory' as const, group }));
  const candidates = [...urgent, ...shopping, ...lowStock];
  return {
    actions: candidates.slice(0, 3),
    hasMoreHomeActions: candidates.length > 3,
  };
}

export function buildHomeHighlightsViewModel(input: {
  data?: ActivityHighlightsResponse;
  isLoading: boolean;
  isError: boolean;
  isFetching: boolean;
}): HomeHighlightsViewModel {
  if (input.data) {
    return {
      items: input.data.items,
      phase: input.data.items.length === 0 ? 'empty' : 'ready',
      hasRefreshError: input.isError,
      isRefreshing: input.isFetching,
      weekCountLabel: `本周协作 ${input.data.week_highlight_count} 次`,
    };
  }
  return {
    items: [],
    phase: input.isError ? 'error' : 'loading',
    hasRefreshError: false,
    isRefreshing: input.isFetching,
    weekCountLabel: '本周协作暂未统计',
  };
}

export function resolveHomeHighlightActor(actorName: string | null | undefined) {
  return actorName?.trim() || '家庭成员';
}

const HOME_HIGHLIGHT_ICONS: Record<string, DashboardIconName> = {
  shopping: 'cart',
  inventory: 'leaf',
  meal_plan: 'calendar',
  meal: 'pot',
  family: 'family',
};

export function homeHighlightIcon(kind: string): DashboardIconName {
  return HOME_HIGHLIGHT_ICONS[kind] ?? 'family';
}

export function buildHomeRecommendationsState(input: {
  data?: FoodRecommendations | null;
  isLoading: boolean;
  isError: boolean;
  isFetching: boolean;
}): HomeRecommendationsState {
  if (input.data) {
    return {
      phase: input.data.items.length === 0 ? 'empty' : 'ready',
      hasRefreshError: input.isError,
      isRefreshing: input.isFetching,
    };
  }
  return {
    phase: input.isError ? 'error' : input.isLoading || input.isFetching ? 'loading' : 'empty',
    hasRefreshError: false,
    isRefreshing: input.isFetching,
  };
}

export function buildHomeWeekPlanState(input: {
  hasData: boolean;
  isLoading: boolean;
  isError: boolean;
  isFetching: boolean;
  isPlaceholderData?: boolean;
}): HomeWeekPlanState {
  if (input.hasData) {
    return {
      phase: 'ready',
      hasRefreshError: input.isError,
      isRefreshing: input.isFetching,
      isPlaceholderData: Boolean(input.isPlaceholderData),
    };
  }
  return {
    phase: input.isError ? 'error' : input.isLoading || input.isFetching ? 'loading' : 'ready',
    hasRefreshError: false,
    isRefreshing: input.isFetching,
    isPlaceholderData: Boolean(input.isPlaceholderData),
  };
}

export function formatDashboardPlanRange(range: { start: string; end: string }) {
  const format = (dateKey: string) => {
    const [, month, day] = dateKey.split('-');
    return `${Number(month)}月${Number(day)}日`;
  };
  return `${format(range.start)} - ${format(range.end)}`;
}

export function buildHomeDashboardViewModel(input: {
  inventoryItems: InventoryItem[];
  inventoryActionGroups: InventoryActionGroup[];
  availableIngredientCount: number;
  shoppingItems: ShoppingListItem[];
  foodPlanItems: FoodPlanItem[];
  foodRecommendations?: FoodRecommendations | null;
  recipes: Recipe[];
  mealLogs: MealLog[];
  today: string;
  desktopRecommendationCursor?: number;
  mobileRecommendationCursor?: number;
  selectedDashboardPlanDate: string;
  foodPlanWeekRange: { start: string; end: string };
}) {
  const homeEligibleInventoryActionGroups = selectHomeEligibleInventoryActionGroups(input.inventoryActionGroups);
  const homeInventoryActionGroups = selectHomeInventoryActionGroups(input.inventoryActionGroups, 3);
  const homeInventoryActionCount = homeEligibleInventoryActionGroups.length;
  const hasLaterInventoryActionGroups = input.inventoryActionGroups.some(
    (group) => group.kind === 'expiry' && group.severity === 'expires_later'
  );
  const hasFullListInventoryActionGroups = input.inventoryActionGroups.length > homeInventoryActionGroups.length;
  const availableInventoryCount = input.availableIngredientCount;
  const activeFoodPlanItems = input.foodPlanItems.filter((item) => item.status !== 'skipped');
  const scheduledMealCount = new Set(
    activeFoodPlanItems.map((item) => `${item.plan_date}:${item.meal_type}`),
  ).size;
  const pendingShoppingPreview = input.shoppingItems.filter((item) => !item.done);
  const pendingShoppingCount = pendingShoppingPreview.length;
  const todaysMeals = input.mealLogs.filter((item) => item.date === input.today);
  const dashboardStats: DashboardStat[] = [
    {
      label: '在库食材',
      value: `${availableInventoryCount}`,
      unit: '种',
      detail: '库存充足',
      icon: 'leaf',
      tone: 'green',
    },
    {
      label: '需要处理的食材',
      value: `${homeInventoryActionCount}`,
      unit: '种',
      detail: '过期、临期或需要补货',
      icon: 'bell',
      tone: 'coral',
    },
    {
      label: '待采购',
      value: `${pendingShoppingCount}`,
      unit: '项',
      detail: pendingShoppingCount > 0 ? '建议尽快补齐' : '清单已完成',
      icon: 'cart',
      tone: 'yellow',
    },
    {
      label: '本周已安排餐食',
      value: `${scheduledMealCount}`,
      unit: '顿',
      detail: '按家庭节奏规划',
      icon: 'pot',
      tone: 'violet',
    },
  ];
  const dashboardRecommendationItems = (input.foodRecommendations?.items ?? []).map((item) => ({
    recommendation: item,
    coverUrl: getFoodCover(item.food, input.recipes),
  }));
  const desktopRecommendations = selectCircularWindow(
    dashboardRecommendationItems,
    input.desktopRecommendationCursor ?? 0,
    3,
  );
  const mobileRecommendations = selectCircularWindow(
    dashboardRecommendationItems,
    input.mobileRecommendationCursor ?? 0,
    1,
  );
  const weekdayChars = ['日', '一', '二', '三', '四', '五', '六'];
  const dashboardPlanDays: DashboardPlanDay[] = Array.from({ length: 7 }, (_, index) => {
    const date = addDateKeyDays(input.foodPlanWeekRange.start, index);
    const dayItems = activeFoodPlanItems.filter((entry) => entry.plan_date === date);
    const mealItems = DASHBOARD_PLAN_MEAL_TYPES.map((mealType) => {
      const items = dayItems.filter((item) => item.meal_type === mealType);
      return { mealType, items };
    });
    const plannedMealCount = mealItems.filter((entry) => entry.items.length > 0).length;
    const diffFromToday = calendarDaysBetweenDateKeys(date, input.today);
    return {
      date,
      weekday: weekdayChars[parseDateKey(date).getDay()] ?? '一',
      dayLabel: formatDate(date).replace('周', ''),
      mealItems,
      plannedMealCount,
      totalCount: dayItems.length,
      isToday: date === input.today,
      isSelected: date === input.selectedDashboardPlanDate,
      isYesterday: diffFromToday === -1,
      isPast: diffFromToday < 0,
      isNextWeek: isInNextCalendarWeek(date, input.today),
      isWeekBoundary: isRollingNextWeekBoundary(date, index, input.today),
    };
  });
  const selectedDashboardPlanDay =
    dashboardPlanDays.find((day) => day.date === input.selectedDashboardPlanDate) ?? dashboardPlanDays[0];
  const selectedDashboardPlanDateLabel = selectedDashboardPlanDay
    ? `${selectedDashboardPlanDay.isToday ? '今天' : `周${selectedDashboardPlanDay.weekday}`} · ${selectedDashboardPlanDay.dayLabel}`
    : '';
  return {
    availableInventoryCount,
    homeEligibleInventoryActionGroups,
    homeInventoryActionGroups,
    homeInventoryActionCount,
    hasLaterInventoryActionGroups,
    hasFullListInventoryActionGroups,
    activeFoodPlanItems,
    pendingShoppingPreview,
    pendingShoppingCount,
    todaysMeals,
    dashboardStats,
    dashboardRecommendationItems,
    desktopRecommendations,
    mobileRecommendations,
    canChangeDesktopRecommendations: dashboardRecommendationItems.length > 3,
    canChangeMobileRecommendation: dashboardRecommendationItems.length > 1,
    dashboardPlanDays,
    selectedDashboardPlanDay,
    selectedDashboardPlanDateLabel,
  };
}
