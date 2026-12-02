// @vitest-environment jsdom
import { renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { Ingredient, InventoryItem } from '../api/types';
import {
  buildAppHomeViewModel,
  useAppHomeViewModel,
  type UseAppHomeViewModelArgs,
} from './useAppHomeViewModel';

const tomato: Ingredient = {
  id: 'ingredient-tomato',
  family_id: 'family-1',
  name: '番茄',
  category: '蔬菜',
  default_unit: '个',
  unit_conversions: [],
  default_storage: '冷藏',
  default_expiry_mode: 'days',
  default_expiry_days: 3,
  default_low_stock_threshold: null,
  notes: '',
  image: null,
  created_at: '2026-07-01T00:00:00.000Z',
  updated_at: '2026-07-01T00:00:00.000Z',
};

const inventoryItem: InventoryItem = {
  id: 'inventory-tomato',
  family_id: 'family-1',
  ingredient_id: tomato.id,
  ingredient_name: tomato.name,
  quantity: 2,
  remaining_quantity: 2,
  unit: '个',
  status: 'fresh',
  purchase_date: '2026-07-10',
  expiry_date: '2026-07-12',
  storage_location: '冷藏',
  notes: '',
  low_stock_threshold: 1,
  created_at: '2026-07-10T00:00:00.000Z',
  updated_at: '2026-07-10T00:00:00.000Z',
  row_version: 1,
};

function buildHomeArgs(overrides: Partial<UseAppHomeViewModelArgs> = {}): UseAppHomeViewModelArgs {
  return {
    user: null,
    membershipRole: 'Owner',
    family: null,
    members: [],
    memberEditMemberId: '',
    ingredients: [tomato],
    inventoryItems: [inventoryItem],
    shoppingItems: [],
    recipes: [],
    foods: [],
    foodPlanItems: [],
    foodRecommendations: null,
    mealLogs: [],
    activityHighlights: {
      data: undefined,
      isLoading: false,
      isError: false,
      isFetching: false,
    },
    selectedDashboardPlanDate: '2026-07-12',
    foodPlanWeekRange: { start: '2026-07-06', end: '2026-07-12' },
    homePlanDetailItemId: null,
    homePlanAddFoodId: null,
    homePlanAddFoodSearch: '',
    ...overrides,
  };
}

describe('useAppHomeViewModel', () => {
  it('shows unknown inventory counts without fabricating shortage actions', () => {
    const model = buildAppHomeViewModel(buildHomeArgs({
      inventoryItems: [],
      inventoryReadState: { hasInventoryData: false, hasShoppingData: false, canSuggest: false, hasError: true, isFetching: false },
    }));
    expect(model.dashboardStats.slice(0, 3).map((stat) => stat.value)).toEqual(['—', '—', '—']);
    expect(model.inventoryActionGroups).toEqual([]);
    expect(model.homeRequiredActions).toEqual([]);
  });

  it('preserves cached stock counts while suspending recommendations on refresh failure', () => {
    const model = buildAppHomeViewModel(buildHomeArgs({
      now: new Date('2026-07-12T03:30:00Z'),
      inventoryReadState: { hasInventoryData: true, hasShoppingData: true, canSuggest: false, hasError: true, isFetching: false },
    }));
    expect(model.dashboardStats.find((stat) => stat.label === '在库食材')?.value).toBe('1');
    expect(model.inventoryAlerts).toEqual([]);
    expect(model.homeRequiredActions).toEqual([]);
  });

  it('injects Asia/Shanghai businessDateKey even when device local calendar differs', () => {
    // 2026-07-11 23:30 America/New_York == 2026-07-12 11:30 Asia/Shanghai
    const now = new Date('2026-07-12T03:30:00.000Z');

    const model = buildAppHomeViewModel(buildHomeArgs({ now }));

    expect(model.businessDateKey).toBe('2026-07-12');
    expect(model.today).toBe('2026-07-12');
    expect(model.inventoryActionGroups).toHaveLength(1);
    expect(model.inventoryActionGroups[0]).toMatchObject({
      kind: 'expiry',
      ingredientId: tomato.id,
      // expiry 2026-07-12 with business date 2026-07-12 => today
      severity: 'expires_today',
    });
    expect(model.homeInventoryActionCount).toBe(1);
    expect(model.availableInventoryCount).toBe(1);
    expect(model.dashboardStats.find((stat) => stat.label === '需要处理的食材')?.value).toBe('1');
  });

  it('uses the server week count and never converts no-cache errors to zero', () => {
    const success = buildAppHomeViewModel(buildHomeArgs({
      activityHighlights: {
        data: { items: [], week_highlight_count: 0 },
        isLoading: false,
        isError: false,
        isFetching: false,
      },
    }));
    const failure = buildAppHomeViewModel(buildHomeArgs({
      activityHighlights: {
        data: undefined,
        isLoading: false,
        isError: true,
        isFetching: false,
      },
    }));
    expect(success.sidebarActivityLabel).toBe('本周协作 0 次');
    expect(failure.sidebarActivityLabel).toBe('本周协作暂未统计');
  });

  it('keeps stale week count when refresh fails after cache is present', () => {
    const model = buildAppHomeViewModel(buildHomeArgs({
      activityHighlights: {
        data: {
          items: [{
            id: 'highlight-1',
            kind: 'shopping',
            summary: '买了番茄',
            actor_id: 'user-1',
            actor_name: '小明',
            created_at: '2026-07-12T00:00:00.000Z',
          }],
          week_highlight_count: 7,
        },
        isLoading: false,
        isError: true,
        isFetching: false,
      },
    }));

    expect(model.sidebarActivityLabel).toBe('本周协作 7 次');
    expect(model.homeHighlightsViewModel.hasRefreshError).toBe(true);
  });

  it('short-circuits home-only derivations when another workspace tab is active while preserving shell fields', () => {
    const model = buildAppHomeViewModel(buildHomeArgs({
      isHomeActive: false,
      businessDateKey: '2026-07-12',
      activityHighlights: {
        data: { items: [], week_highlight_count: 4 },
        isLoading: false,
        isError: false,
        isFetching: false,
      },
    }));

    expect(model.sidebarFamilyName).toBe('Culina 家庭厨房');
    expect(model.sidebarActivityLabel).toBe('本周协作 4 次');
    expect(model.dashboardStats).toEqual([]);
    expect(model.dashboardPlanDays).toEqual([]);
    expect(model.inventoryActionGroups).toEqual([]);
    expect(model.homeRequiredActions).toEqual([]);
  });

  it('memoizes the derived view model across unchanged re-renders', () => {
    const args = buildHomeArgs({ businessDateKey: '2026-07-12' });
    const { result, rerender } = renderHook(
      (props: UseAppHomeViewModelArgs) => useAppHomeViewModel(props),
      { initialProps: args },
    );
    const first = result.current;
    rerender({ ...args });
    expect(result.current).toBe(first);
  });

  it('derives real loading, error, and placeholder states for recommendations and week plan', () => {
    const model = buildAppHomeViewModel(buildHomeArgs({
      businessDateKey: '2026-07-12',
      recommendationsQuery: { data: undefined, isLoading: false, isError: true, isFetching: false },
      foodPlanQuery: { hasData: true, isLoading: false, isError: false, isFetching: true, isPlaceholderData: true },
    }));

    expect(model.homeRecommendationsState).toEqual({
      phase: 'error',
      hasRefreshError: false,
      isRefreshing: false,
    });
    expect(model.homeWeekPlanState).toEqual({
      phase: 'ready',
      hasRefreshError: false,
      isRefreshing: true,
      isPlaceholderData: true,
    });
    expect(model.dashboardStats.find((stat) => stat.label === '本周已安排餐食')).toMatchObject({
      value: '—',
      unit: '',
      detail: '正在同步本周安排',
    });
  });

  it('avoids masking food plan load failure or stale refresh as 0 planned meals in the top stat strip', () => {
    const failed = buildAppHomeViewModel(buildHomeArgs({
      businessDateKey: '2026-07-12',
      foodPlanQuery: { hasData: false, isLoading: false, isError: true, isFetching: false, isPlaceholderData: false },
    }));
    expect(failed.dashboardStats.find((stat) => stat.label === '本周已安排餐食')).toMatchObject({
      value: '—',
      unit: '',
      detail: '数据暂未确认',
    });

    const stale = buildAppHomeViewModel(buildHomeArgs({
      businessDateKey: '2026-07-12',
      foodPlanQuery: { hasData: true, isLoading: false, isError: true, isFetching: false, isPlaceholderData: false },
    }));
    expect(stale.dashboardStats.find((stat) => stat.label === '本周已安排餐食')).toMatchObject({
      detail: '上次读取的数据',
    });
  });
});
