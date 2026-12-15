// @vitest-environment jsdom

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, useEffect } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api, ApiError } from '../api/client';
import { queryKeys } from '../api/queryKeys';
import { attachPaginationMeta, attachShoppingPaginationMeta } from '../api/request';
import type { ActivityHighlightsResponse, ActivityLog, FoodPlanItem, MealLog, ShoppingListItem } from '../api/types';
import {
  initialNavigationState,
  type AppNavigationState,
} from './appNavigationModel';
import { useAppWorkspaceQueries, type HomeOverlayQueryNeeds } from './useAppWorkspaceQueries';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

type WorkspaceQueries = ReturnType<typeof useAppWorkspaceQueries>;

let root: Root | null = null;
let container: HTMLDivElement | null = null;
let latest: WorkspaceQueries | null = null;

function navigationForPrimary(
  primaryTab: AppNavigationState['primaryTab'],
): AppNavigationState {
  return {
    ...initialNavigationState,
    primaryTab,
  };
}

function WorkspaceQueriesHarness(props: {
  navigationState: AppNavigationState;
  homeOverlayNeeds?: HomeOverlayQueryNeeds;
  onState: (state: WorkspaceQueries) => void;
}) {
  const state = useAppWorkspaceQueries({
    navigationState: props.navigationState,
    isAuthenticated: true,
    foodPlanWeekRange: { start: '2026-07-06', end: '2026-07-12' },
    homeOverlayNeeds: props.homeOverlayNeeds,
  });
  useEffect(() => props.onState(state));
  return null;
}

function renderWorkspaceQueries(
  navigationState: AppNavigationState,
  homeOverlayNeeds?: HomeOverlayQueryNeeds,
) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
  act(() => {
    root?.render(
      <QueryClientProvider client={client}>
        <WorkspaceQueriesHarness
          navigationState={navigationState}
          homeOverlayNeeds={homeOverlayNeeds}
          onState={(state) => { latest = state; }}
        />
      </QueryClientProvider>
    );
  });
  return {
    client,
    current: () => {
      if (!latest) throw new Error('workspace query harness not ready');
      return latest;
    },
    rerender(nextNavigationState: AppNavigationState, nextHomeOverlayNeeds?: HomeOverlayQueryNeeds) {
      act(() => {
        root?.render(
          <QueryClientProvider client={client}>
            <WorkspaceQueriesHarness
              navigationState={nextNavigationState}
              homeOverlayNeeds={nextHomeOverlayNeeds}
              onState={(state) => { latest = state; }}
            />
          </QueryClientProvider>,
        );
      });
    },
    unmount() {
      act(() => root?.unmount());
      root = null;
      container?.remove();
      container = null;
      latest = null;
    },
  };
}

async function flushQueries() {
  await act(async () => {
    await Promise.resolve();
    await new Promise<void>((resolve) => window.setTimeout(resolve, 0));
  });
  await act(async () => {
    await Promise.resolve();
    await new Promise<void>((resolve) => window.setTimeout(resolve, 0));
  });
}

function stubHomeBootQueries() {
  vi.spyOn(api, 'getFamily').mockResolvedValue({
    id: 'family-1',
    name: 'Culina',
    motto: '',
    location: '',
    food_preferences: [],
    food_avoidances: [],
    created_at: '2026-07-01T00:00:00.000Z',
    updated_at: '2026-07-01T00:00:00.000Z',
  });
  vi.spyOn(api, 'getMembers').mockResolvedValue([]);
  vi.spyOn(api, 'getIngredients').mockResolvedValue([]);
  vi.spyOn(api, 'getInventory').mockResolvedValue([]);
  vi.spyOn(api, 'listInventoryStates').mockResolvedValue([]);
  vi.spyOn(api, 'getShoppingList').mockResolvedValue([]);
  vi.spyOn(api, 'getRecipes').mockResolvedValue([]);
  vi.spyOn(api, 'getFoodPlan').mockResolvedValue([]);
  vi.spyOn(api, 'getFoods').mockResolvedValue([]);
  vi.spyOn(api, 'getFoodRecommendations').mockResolvedValue({
    target_meal_type: 'dinner',
    target_date: '2026-07-12',
    items: [],
  });
  vi.spyOn(api, 'getMealLogs').mockResolvedValue([]);
  vi.spyOn(api, 'getActiveMealRecordOperations').mockResolvedValue([]);
  vi.spyOn(api, 'getMealInsights').mockResolvedValue([]);
  vi.spyOn(api, 'getActivityLogs').mockResolvedValue([]);
}

describe('useAppWorkspaceQueries', () => {
  it('distinguishes missing inventory, recovered empty data, and stale cached data', async () => {
    vi.spyOn(api, 'getActivityHighlights').mockResolvedValue({ items: [], week_highlight_count: 0 });
    vi.mocked(api.getInventory).mockRejectedValue(new Error('temporary failure'));
    const harness = renderWorkspaceQueries(navigationForPrimary('home'));
    await flushQueries();
    expect(harness.current().homeInventoryReadState).toMatchObject({
      hasInventoryData: false, hasShoppingData: true, canSuggest: false, hasError: true,
    });
    vi.mocked(api.getInventory).mockResolvedValue([]);
    await act(async () => { await harness.current().retryHomeInventory(); });
    await flushQueries();
    expect(harness.current().homeInventoryReadState).toMatchObject({
      hasInventoryData: true, canSuggest: true, hasError: false,
    });
    vi.mocked(api.getInventory).mockRejectedValue(new Error('refresh failed'));
    await act(async () => { await harness.current().inventoryQuery.refetch(); });
    await flushQueries();
    expect(harness.current().homeInventoryReadState).toMatchObject({
      hasInventoryData: true, canSuggest: false, hasError: true,
    });
  });

  it('includes foodsQuery in homeInventoryReadState and retryHomeInventory while preserving pure ingredient data', async () => {
    vi.spyOn(api, 'getActivityHighlights').mockResolvedValue({ items: [], week_highlight_count: 0 });
    vi.mocked(api.getFoods).mockRejectedValue(new Error('foods 503'));
    const harness = renderWorkspaceQueries(navigationForPrimary('home'));
    await flushQueries();
    expect(harness.current().homeInventoryReadState).toMatchObject({
      hasInventoryData: true,
      hasFoodsData: false,
      hasFoodsError: true,
      hasShoppingData: true,
      canSuggest: false,
      hasError: true,
    });
    vi.mocked(api.getFoods).mockResolvedValue([]);
    await act(async () => {
      await harness.current().retryHomeInventory();
    });
    await flushQueries();
    expect(harness.current().homeInventoryReadState).toMatchObject({
      hasInventoryData: true,
      hasFoodsData: true,
      hasFoodsError: false,
      canSuggest: true,
      hasError: false,
    });
  });

  beforeEach(() => {
    latest = null;
    stubHomeBootQueries();
  });

  afterEach(() => {
    act(() => {
      root?.unmount();
    });
    root = null;
    container?.remove();
    container = null;
    latest = null;
    vi.restoreAllMocks();
  });

  it('enables five highlights on home without adding them to boot loading', async () => {
    const highlights = vi
      .spyOn(api, 'getActivityHighlights')
      .mockImplementation(() => new Promise<ActivityHighlightsResponse>(() => undefined));
    const harness = renderWorkspaceQueries(navigationForPrimary('home'));
    await flushQueries();
    expect(highlights).toHaveBeenCalledWith(5);
    expect(harness.current().activityHighlightsQuery.isLoading).toBe(true);
    expect(harness.current().isBootLoading).toBe(false);
  });

  it('loads global shell facts on ingredients', async () => {
    const highlights = vi.spyOn(api, 'getActivityHighlights').mockResolvedValue({
      items: [],
      week_highlight_count: 0,
    });
    renderWorkspaceQueries(navigationForPrimary('ingredients'));
    await flushQueries();
    expect(api.getMembers).toHaveBeenCalledTimes(1);
    expect(highlights).toHaveBeenCalledWith(5);
  });

  it('requests highlights but never full activity logs on home', async () => {
    const highlights = vi.spyOn(api, 'getActivityHighlights').mockResolvedValue({
      items: [],
      week_highlight_count: 0,
    });
    const logs = vi.spyOn(api, 'getActivityLogs').mockResolvedValue([]);
    renderWorkspaceQueries(navigationForPrimary('home'));
    await flushQueries();
    expect(highlights).toHaveBeenCalledWith(5);
    expect(logs).not.toHaveBeenCalled();
  });

  it('requests full activity logs and the canonical week count on family', async () => {
    const highlights = vi.spyOn(api, 'getActivityHighlights').mockResolvedValue({
      items: [],
      week_highlight_count: 0,
    });
    const logs = vi.spyOn(api, 'getActivityLogs').mockResolvedValue([]);
    renderWorkspaceQueries(navigationForPrimary('family'));
    await flushQueries();
    expect(logs).toHaveBeenCalledWith();
    expect(highlights).toHaveBeenCalledWith(5);
  });

  it('keeps both activity queries out of boot loading', async () => {
    vi.spyOn(api, 'getActivityHighlights').mockImplementation(
      () => new Promise<ActivityHighlightsResponse>(() => undefined)
    );
    const home = renderWorkspaceQueries(navigationForPrimary('home'));
    await flushQueries();
    expect(home.current().isBootLoading).toBe(false);
    home.unmount();
    vi.spyOn(api, 'getActivityLogs').mockImplementation(
      () => new Promise<ActivityLog[]>(() => undefined)
    );
    const family = renderWorkspaceQueries(navigationForPrimary('family'));
    await flushQueries();
    expect(family.current().isBootLoading).toBe(false);
  });

  it('loads food plan detail for plan-detail without treating it as boot loading', async () => {
    const detail = vi
      .spyOn(api, 'getFoodPlanItem')
      .mockImplementation(() => new Promise<FoodPlanItem>(() => undefined));
    const harness = renderWorkspaceQueries({
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: {
        baseView: 'plan',
        discoverSection: 'all',
        task: {
          kind: 'plan-detail',
          foodPlanItemId: 'plan-1',
          returnTo: 'plan',
        },
      },
    });
    await flushQueries();
    expect(detail).toHaveBeenCalledWith('plan-1');
    expect(harness.current().foodPlanDetailQuery.isLoading).toBe(true);
    expect(harness.current().isBootLoading).toBe(false);
  });

  it('does not request food plan detail outside plan-detail / plan meal-create', async () => {
    const detail = vi.spyOn(api, 'getFoodPlanItem').mockResolvedValue({
      id: 'plan-1',
    } as FoodPlanItem);
    renderWorkspaceQueries({
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: {
        baseView: 'plan',
        discoverSection: 'all',
        task: null,
      },
    });
    await flushQueries();
    expect(detail).not.toHaveBeenCalled();
  });

  it.each([
    ['home', navigationForPrimary('home')],
    [
      'eat food discover',
      {
        ...initialNavigationState,
        primaryTab: 'eat' as const,
        eat: { baseView: 'discover' as const, discoverSection: 'all' as const, task: null },
      },
    ],
    [
      'eat history',
      {
        ...initialNavigationState,
        primaryTab: 'eat' as const,
        eat: { baseView: 'history' as const, discoverSection: 'all' as const, task: null },
      },
    ],
    ['ingredients', navigationForPrimary('ingredients')],
  ])('enables active meal record operations on %s', async (_label, navigationState) => {
    const operations = vi.spyOn(api, 'getActiveMealRecordOperations').mockResolvedValue([]);
    renderWorkspaceQueries(navigationState);
    await flushQueries();
    expect(operations).toHaveBeenCalledWith(true);
  });

  it.each([
    ['ai', navigationForPrimary('ai')],
    ['family', navigationForPrimary('family')],
  ])('disables active meal record operations on %s', async (_label, navigationState) => {
    const operations = vi.spyOn(api, 'getActiveMealRecordOperations').mockResolvedValue([]);
    renderWorkspaceQueries(navigationState);
    await flushQueries();
    expect(operations).not.toHaveBeenCalled();
  });

  it('requests meal insights only on eat history', async () => {
    const insights = vi.spyOn(api, 'getMealInsights').mockResolvedValue([]);
    renderWorkspaceQueries({
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: { baseView: 'history', discoverSection: 'all', task: null },
    });
    await flushQueries();
    expect(insights).toHaveBeenCalledTimes(1);
  });

  it('does not request meal insights on eat discover', async () => {
    const insights = vi.spyOn(api, 'getMealInsights').mockResolvedValue([]);
    renderWorkspaceQueries({
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: { baseView: 'discover', discoverSection: 'all', task: null },
    });
    await flushQueries();
    expect(insights).not.toHaveBeenCalled();
  });

  it('does not request meal insights on home', async () => {
    const insights = vi.spyOn(api, 'getMealInsights').mockResolvedValue([]);
    renderWorkspaceQueries(navigationForPrimary('home'));
    await flushQueries();
    expect(insights).not.toHaveBeenCalled();
  });

  it('excludes meal insights loading from isBootLoading', async () => {
    vi.spyOn(api, 'getMealInsights').mockImplementation(
      () => new Promise(() => undefined) as Promise<never>,
    );
    const harness = renderWorkspaceQueries({
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: { baseView: 'history', discoverSection: 'all', task: null },
    });
    await flushQueries();
    expect(harness.current().mealInsightsQuery.isLoading).toBe(true);
    expect(harness.current().isBootLoading).toBe(false);
  });

  it('renders home non-blockingly once shell queries resolve while keeping non-home workspace boot gating', async () => {
    vi.spyOn(api, 'getFoods').mockImplementation(
      () => new Promise(() => undefined) as Promise<never>,
    );
    const home = renderWorkspaceQueries(navigationForPrimary('home'));
    await flushQueries();
    expect(home.current().isShellBootLoading).toBe(false);
    expect(home.current().isBootLoading).toBe(false);
    home.unmount();

    const ingredients = renderWorkspaceQueries(navigationForPrimary('ingredients'));
    await flushQueries();
    expect(ingredients.current().isShellBootLoading).toBe(false);
    expect(ingredients.current().isBootLoading).toBe(true);
    ingredients.unmount();
  });

  it('skips recipes and mealLogs on home initial boot and fetches them on demand for home overlays', async () => {
    const recipesSpy = vi.spyOn(api, 'getRecipes').mockResolvedValue([]);
    const mealLogsSpy = vi.spyOn(api, 'getMealLogs').mockResolvedValue([]);
    const mealLogDetailSpy = vi.spyOn(api, 'getMealLog').mockResolvedValue({
      id: 'meal-99',
    } as MealLog);

    const home = renderWorkspaceQueries(navigationForPrimary('home'));
    await flushQueries();
    expect(recipesSpy).not.toHaveBeenCalled();
    expect(mealLogsSpy).not.toHaveBeenCalled();
    expect(mealLogDetailSpy).not.toHaveBeenCalled();
    home.unmount();

    const withOverlay = renderWorkspaceQueries(navigationForPrimary('home'), {
      needsRecipes: true,
      needsMealLogs: false,
      detailMealLogId: 'meal-99',
    });
    await flushQueries();
    expect(recipesSpy).toHaveBeenCalledTimes(1);
    expect(mealLogsSpy).not.toHaveBeenCalled();
    expect(mealLogDetailSpy).toHaveBeenCalledWith('meal-99');
    expect(withOverlay.current().mealLogDetail?.id).toBe('meal-99');
    withOverlay.unmount();
  });

  it('allows retrying mealLogDetail after resetMealLogDetail clears an errored or 404 entry', async () => {
    const mealLogDetailSpy = vi
      .spyOn(api, 'getMealLog')
      .mockRejectedValueOnce(new Error('网络超时'))
      .mockResolvedValueOnce({ id: 'meal-retry-1' } as MealLog);

    const harness = renderWorkspaceQueries(navigationForPrimary('home'), {
      detailMealLogId: 'meal-retry-1',
    });
    await flushQueries();
    expect(mealLogDetailSpy).toHaveBeenCalledTimes(1);
    expect(harness.current().mealLogDetailQuery.isError).toBe(true);

    act(() => {
      harness.current().resetMealLogDetail('meal-retry-1');
    });
    harness.rerender(navigationForPrimary('home'), { detailMealLogId: null });
    await flushQueries();

    harness.rerender(navigationForPrimary('home'), { detailMealLogId: 'meal-retry-1' });
    await flushQueries();
    expect(mealLogDetailSpy).toHaveBeenCalledTimes(2);
    expect(harness.current().mealLogDetail?.id).toBe('meal-retry-1');
    harness.unmount();
  });

  it('keeps home recommendations and food plan loading out of isBootLoading on home', async () => {
    vi.spyOn(api, 'getFoodRecommendations').mockImplementation(
      () => new Promise(() => undefined) as Promise<never>,
    );
    vi.spyOn(api, 'getFoodPlan').mockImplementation(
      () => new Promise(() => undefined) as Promise<never>,
    );
    const home = renderWorkspaceQueries(navigationForPrimary('home'));
    await flushQueries();
    expect(home.current().foodRecommendationsQuery.isLoading).toBe(true);
    expect(home.current().foodPlanQuery.isLoading).toBe(true);
    expect(home.current().isBootLoading).toBe(false);
    home.unmount();

    const eatPlan = renderWorkspaceQueries({
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: { baseView: 'plan', discoverSection: 'all', task: null },
    });
    await flushQueries();
    expect(eatPlan.current().foodPlanQuery.isLoading).toBe(true);
    expect(eatPlan.current().isBootLoading).toBe(true);
  });

  it('loads additional meal log pages, deduplicates, handles errors, and resets on refetch', async () => {
    const firstPage = attachPaginationMeta(
      [{ id: 'meal-1' } as MealLog, { id: 'meal-2' } as MealLog],
      { total: 4, hasMore: true },
    );
    vi.mocked(api.getMealLogs).mockResolvedValue(firstPage);
    const getMealLogsPage = vi
      .spyOn(api, 'getMealLogsPage')
      .mockRejectedValueOnce(new Error('网络波动'))
      .mockResolvedValueOnce({
        items: [{ id: 'meal-2' } as MealLog, { id: 'meal-3' } as MealLog, { id: 'meal-4' } as MealLog],
        total: 4,
        hasMore: false,
      });

    const harness = renderWorkspaceQueries({
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: { baseView: 'history', discoverSection: 'all', task: null },
    });
    await flushQueries();

    expect(harness.current().mealLogs.map((item) => item.id)).toEqual(['meal-1', 'meal-2']);
    expect(harness.current().mealLogsTotalCount).toBe(4);
    expect(harness.current().hasMoreMealLogs).toBe(true);

    // Failure surfaces inline error without dropping loaded items.
    await act(async () => {
      await harness.current().loadMoreMealLogs();
    });
    expect(harness.current().loadMoreMealLogsError).toBe('网络波动');
    expect(harness.current().hasMoreMealLogs).toBe(true);

    // Retry loads next page and deduplicates overlap.
    await act(async () => {
      await harness.current().loadMoreMealLogs();
    });
    expect(getMealLogsPage).toHaveBeenLastCalledWith({ limit: 50, offset: 2 });
    expect(harness.current().loadMoreMealLogsError).toBeNull();
    expect(harness.current().mealLogs.map((item) => item.id)).toEqual([
      'meal-1',
      'meal-2',
      'meal-3',
      'meal-4',
    ]);
    expect(harness.current().hasMoreMealLogs).toBe(false);

    // Refetching page 1 clears extra pages cleanly to avoid ghost deleted items.
    const refreshedPage = attachPaginationMeta(
      [{ id: 'meal-1' } as MealLog],
      { total: 1, hasMore: false },
    );
    vi.mocked(api.getMealLogs).mockResolvedValue(refreshedPage);
    await act(async () => {
      await harness.current().mealLogsQuery.refetch();
    });
    await flushQueries();
    expect(harness.current().mealLogs.map((item) => item.id)).toEqual(['meal-1']);
    expect(harness.current().mealLogsTotalCount).toBe(1);
    expect(harness.current().hasMoreMealLogs).toBe(false);
  });

  it('loads additional completed shopping items incrementally and resets on shopping refetch', async () => {
    const firstShopping = attachShoppingPaginationMeta(
      [
        { id: 'shop-open-1', done: false } as ShoppingListItem,
        { id: 'shop-done-1', done: true } as ShoppingListItem,
      ],
      { total: 4, hasMore: true, doneTotal: 3, doneHasMore: true },
    );
    vi.mocked(api.getShoppingList).mockResolvedValue(firstShopping);
    const getShoppingListPage = vi.spyOn(api, 'getShoppingListPage').mockResolvedValueOnce({
      items: [
        { id: 'shop-done-1', done: true } as ShoppingListItem,
        { id: 'shop-done-2', done: true } as ShoppingListItem,
        { id: 'shop-done-3', done: true } as ShoppingListItem,
      ],
      total: 3,
      hasMore: false,
      doneTotal: 3,
      doneHasMore: false,
    });

    const harness = renderWorkspaceQueries(navigationForPrimary('ingredients'));
    await flushQueries();

    expect(harness.current().shoppingItems.map((item) => item.id)).toEqual([
      'shop-open-1',
      'shop-done-1',
    ]);
    expect(harness.current().doneShoppingTotalCount).toBe(3);
    expect(harness.current().hasMoreDoneShopping).toBe(true);

    await act(async () => {
      await harness.current().loadMoreDoneShopping();
    });
    expect(getShoppingListPage).toHaveBeenCalledWith({
      status: 'done',
      done_limit: 50,
      done_offset: 1,
    });
    expect(harness.current().shoppingItems.map((item) => item.id)).toEqual([
      'shop-open-1',
      'shop-done-1',
      'shop-done-2',
      'shop-done-3',
    ]);
    expect(harness.current().hasMoreDoneShopping).toBe(false);
  });

  it('retains fresh pagination headers on deep-equal and partial-update refetches for meals and shopping', async () => {
    const mealInitial = attachPaginationMeta(
      [{ id: 'meal-1', notes: '原备注' } as MealLog],
      { total: 1, hasMore: false },
    );
    vi.mocked(api.getMealLogs).mockResolvedValueOnce(mealInitial);
    const shopInitial = attachShoppingPaginationMeta(
      [{ id: 'shop-1', done: true, title: '牛奶' } as ShoppingListItem],
      { total: 1, hasMore: false, doneTotal: 1, doneHasMore: false },
    );

    const harness = renderWorkspaceQueries({
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: { baseView: 'history', discoverSection: 'all', task: null },
    });
    await flushQueries();
    expect(harness.current().hasMoreMealLogs).toBe(false);
    expect(harness.current().mealLogsTotalCount).toBe(1);

    // 1. Deep-equal body with changed headers (e.g. older record added on page 2).
    const mealHeaderOnlyChange = attachPaginationMeta(
      [{ id: 'meal-1', notes: '原备注' } as MealLog],
      { total: 55, hasMore: true },
    );
    vi.mocked(api.getMealLogs).mockResolvedValueOnce(mealHeaderOnlyChange);
    await act(async () => {
      await harness.current().mealLogsQuery.refetch();
    });
    await flushQueries();
    expect(harness.current().hasMoreMealLogs).toBe(true);
    expect(harness.current().mealLogsTotalCount).toBe(55);

    // 2. Partial row content change must not strip WeakMap metadata via structuralSharing.
    const mealPartialChange = attachPaginationMeta(
      [{ id: 'meal-1', notes: '已修改备注' } as MealLog],
      { total: 56, hasMore: true },
    );
    vi.mocked(api.getMealLogs).mockResolvedValueOnce(mealPartialChange);
    await act(async () => {
      await harness.current().mealLogsQuery.refetch();
    });
    await flushQueries();
    expect(harness.current().mealLogs[0]?.notes).toBe('已修改备注');
    expect(harness.current().hasMoreMealLogs).toBe(true);
    expect(harness.current().mealLogsTotalCount).toBe(56);
    harness.unmount();

    // 3. Same check for shoppingQuery (header-only + partial-change refetch).
    vi.mocked(api.getShoppingList).mockResolvedValueOnce(shopInitial);
    const shopHarness = renderWorkspaceQueries(navigationForPrimary('ingredients'));
    await flushQueries();
    expect(shopHarness.current().hasMoreDoneShopping).toBe(false);

    vi.mocked(api.getShoppingList).mockResolvedValueOnce(
      attachShoppingPaginationMeta(
        [{ id: 'shop-1', done: true, title: '牛奶' } as ShoppingListItem],
        { total: 60, hasMore: true, doneTotal: 60, doneHasMore: true },
      ),
    );
    await act(async () => {
      await shopHarness.current().shoppingQuery.refetch();
    });
    await flushQueries();
    expect(shopHarness.current().hasMoreDoneShopping).toBe(true);
    expect(shopHarness.current().doneShoppingTotalCount).toBe(60);

    vi.mocked(api.getShoppingList).mockResolvedValueOnce(
      attachShoppingPaginationMeta(
        [{ id: 'shop-1', done: true, title: '全脂牛奶' } as ShoppingListItem],
        { total: 61, hasMore: true, doneTotal: 61, doneHasMore: true },
      ),
    );
    await act(async () => {
      await shopHarness.current().shoppingQuery.refetch();
    });
    await flushQueries();
    expect(shopHarness.current().shoppingItems[0]?.title).toBe('全脂牛奶');
    expect(shopHarness.current().hasMoreDoneShopping).toBe(true);
    expect(shopHarness.current().doneShoppingTotalCount).toBe(61);

    // 4. Direct queryClient.fetchQuery with structuralSharing: false (as used by refresh hooks)
    // must preserve WeakMap shopping pagination metadata too.
    vi.mocked(api.getShoppingList).mockResolvedValueOnce(
      attachShoppingPaginationMeta(
        [{ id: 'shop-1', done: true, title: '有机全脂牛奶' } as ShoppingListItem],
        { total: 75, hasMore: true, doneTotal: 75, doneHasMore: true },
      ),
    );
    await act(async () => {
      await shopHarness.client.fetchQuery({
        queryKey: queryKeys.shoppingList,
        queryFn: () => api.getShoppingList(),
        structuralSharing: false,
      });
    });
    await flushQueries();
    expect(shopHarness.current().shoppingItems[0]?.title).toBe('有机全脂牛奶');
    expect(shopHarness.current().hasMoreDoneShopping).toBe(true);
    expect(shopHarness.current().doneShoppingTotalCount).toBe(75);
  });

  it('guards concurrent load-more calls and drops stale page responses after page-1 refetch', async () => {
    vi.mocked(api.getMealLogs).mockResolvedValueOnce(
      attachPaginationMeta([{ id: 'meal-1' } as MealLog], { total: 4, hasMore: true }),
    );
    let resolvePendingPage!: (value: { items: MealLog[]; total: number; hasMore: boolean }) => void;
    const getMealLogsPage = vi.spyOn(api, 'getMealLogsPage').mockImplementationOnce(
      () => new Promise((resolve) => {
        resolvePendingPage = resolve;
      }),
    );

    const harness = renderWorkspaceQueries({
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: { baseView: 'history', discoverSection: 'all', task: null },
    });
    await flushQueries();

    // Concurrent double-click only dispatches one network request.
    let firstLoad!: Promise<void>;
    let secondLoad!: Promise<void>;
    act(() => {
      firstLoad = harness.current().loadMoreMealLogs();
      secondLoad = harness.current().loadMoreMealLogs();
    });
    expect(getMealLogsPage).toHaveBeenCalledTimes(1);

    // Page-1 refetch bumps generation before page 2 resolves.
    vi.mocked(api.getMealLogs).mockResolvedValueOnce(
      attachPaginationMeta([{ id: 'meal-fresh' } as MealLog], { total: 1, hasMore: false }),
    );
    await act(async () => {
      await harness.current().mealLogsQuery.refetch();
    });
    await flushQueries();

    // Late page-2 resolution must be ignored.
    await act(async () => {
      resolvePendingPage({
        items: [{ id: 'meal-stale-page2' } as MealLog],
        total: 4,
        hasMore: false,
      });
      await Promise.all([firstLoad, secondLoad]);
    });
    expect(harness.current().mealLogs.map((item) => item.id)).toEqual(['meal-fresh']);
    expect(harness.current().hasMoreMealLogs).toBe(false);
  });

  it('fetches older meal-detail fallback via api.getMealLog and treats 404 as null', async () => {
    vi.mocked(api.getMealLogs).mockResolvedValue(
      attachPaginationMeta([{ id: 'meal-1' } as MealLog], { total: 60, hasMore: true }),
    );
    const getMealLog = vi.spyOn(api, 'getMealLog').mockResolvedValueOnce({
      id: 'meal-55',
      notes: '第 55 顿饭',
    } as MealLog);

    const harness = renderWorkspaceQueries({
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: {
        baseView: 'history',
        discoverSection: 'all',
        task: { kind: 'meal-detail', mealLogId: 'meal-55', returnTo: 'history' },
      },
    });
    for (let attempt = 0; attempt < 5; attempt += 1) {
      await flushQueries();
      if (harness.current().mealLogDetail) break;
    }

    expect(getMealLog).toHaveBeenCalledWith('meal-55');
    expect(harness.current().needsMealLogDetailFallback).toBe(true);
    expect(harness.current().mealLogDetail).toMatchObject({ id: 'meal-55', notes: '第 55 顿饭' });
    harness.unmount();

    // 404 resolves cleanly to null without putting detail query into load-error state.
    getMealLog.mockRejectedValueOnce(
      new ApiError({
        status: 404,
        detail: 'Meal log not found',
        path: '/api/meal-logs/meal-gone',
        payload: { detail: 'Meal log not found' },
      }),
    );
    const missingHarness = renderWorkspaceQueries({
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: {
        baseView: 'history',
        discoverSection: 'all',
        task: { kind: 'meal-detail', mealLogId: 'meal-gone', returnTo: 'history' },
      },
    });
    for (let attempt = 0; attempt < 5; attempt += 1) {
      await flushQueries();
      if (missingHarness.current().mealLogDetailQuery.isSuccess) break;
    }

    expect(missingHarness.current().mealLogDetailQuery.isSuccess).toBe(true);
    expect(missingHarness.current().mealLogDetailQuery.isError).toBe(false);
    expect(missingHarness.current().mealLogDetail).toBeNull();
  });

  it('fetches authoritative mealLogDetail on home even when a disabled stale mealLogs list already contains that meal id', async () => {
    const staleMeal = {
      id: 'meal-1',
      family_id: 'family-1',
      notes: '旧备注',
      participant_user_ids: ['user-1'],
      row_version: 1,
    } as MealLog;
    const freshMeal = {
      ...staleMeal,
      notes: '新备注',
      participant_user_ids: ['user-1', 'user-2'],
      row_version: 2,
    } as MealLog;
    vi.spyOn(api, 'getMealLogs').mockResolvedValue(
      attachPaginationMeta([staleMeal], { total: 1, hasMore: false }),
    );
    const getMealLog = vi.spyOn(api, 'getMealLog').mockResolvedValue(freshMeal);

    // First visit Eat history so mealLogsQuery populates the shared cache.
    const harness = renderWorkspaceQueries({
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: { baseView: 'history', discoverSection: 'all', task: null },
    });
    await flushQueries();
    expect(harness.current().mealLogs[0]?.row_version).toBe(1);

    // Switch to Home (needsMealLogs=false) and open the same meal record from a completed plan.
    harness.rerender(navigationForPrimary('home'), {
      needsMealLogs: false,
      detailMealLogId: 'meal-1',
    });
    for (let attempt = 0; attempt < 5; attempt += 1) {
      await flushQueries();
      if (harness.current().mealLogDetail?.row_version === 2) break;
    }

    expect(harness.current().needsMealLogDetailFallback).toBe(true);
    expect(getMealLog).toHaveBeenCalledWith('meal-1');
    expect(harness.current().mealLogDetail).toEqual(freshMeal);
    harness.unmount();
  });
});
