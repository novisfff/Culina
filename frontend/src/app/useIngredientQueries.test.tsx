// @vitest-environment jsdom

import { focusManager, QueryClient, QueryClientProvider, useMutation } from '@tanstack/react-query';
import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import { queryKeys } from '../api/queryKeys';
import { attachShoppingPaginationMeta, type ShoppingPaginationMeta } from '../api/request';
import type { ShoppingListItem } from '../api/types';
import {
  acquireCollaborativeRefreshPause,
  COLLABORATIVE_REFRESH_INTERVAL_MS,
} from './collaborativeRefreshState';
import { useIngredientQueries } from './useIngredientQueries';

function makeShoppingItem(overrides: Partial<ShoppingListItem> = {}): ShoppingListItem {
  return {
    id: 'shop-1',
    family_id: 'family-a',
    ingredient_id: null,
    food_id: null,
    target_type: 'free_text',
    title: '番茄',
    quantity: 2,
    unit: '个',
    quantity_mode: 'track_quantity',
    display_label: null,
    reason: '做菜',
    done: false,
    row_version: 1,
    created_at: '2026-06-01T00:00:00Z',
    updated_at: '2026-06-01T00:00:00Z',
    ...overrides,
  };
}

function withMeta(items: ShoppingListItem[], meta: ShoppingPaginationMeta): ShoppingListItem[] {
  return attachShoppingPaginationMeta(items.map((item) => ({ ...item })), meta);
}

describe('useIngredientQueries collaborative refresh & fingerprint guard', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('preserves extraDoneShoppingItems across unchanged 15s refetches and resets when data or family changes', async () => {
    vi.useFakeTimers();
    const baseMeta: ShoppingPaginationMeta = {
      total: 3,
      hasMore: true,
      doneTotal: 2,
      doneHasMore: true,
    };
    const baseOpen = makeShoppingItem({ id: 'open-1', title: '番茄', done: false, row_version: 1 });
    const baseDone1 = makeShoppingItem({ id: 'done-1', title: '鸡蛋', done: true, row_version: 1 });
    const extraDone2 = makeShoppingItem({ id: 'done-2', title: '牛奶', done: true, row_version: 1 });

    let currentItems = [baseOpen, baseDone1];
    let currentMeta = baseMeta;
    const getShoppingSpy = vi.spyOn(api, 'getShoppingList').mockImplementation(async () =>
      withMeta(currentItems, currentMeta),
    );
    const getPageSpy = vi.spyOn(api, 'getShoppingListPage').mockResolvedValue({
      items: [extraDone2],
      total: 2,
      hasMore: false,
      doneTotal: 2,
      doneHasMore: false,
    });

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );

    const { result, rerender, unmount } = renderHook(
      ({ familyId, collaborativeRefresh }: { familyId: string; collaborativeRefresh: boolean }) =>
        useIngredientQueries({
          isAuthenticated: true,
          enabled: false,
          needsInventory: false,
          needsShopping: true,
          includeOperations: false,
          collaborativeRefresh,
          familyId,
        }),
      { wrapper, initialProps: { familyId: 'family-a', collaborativeRefresh: true } },
    );

    await act(async () => {
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(getShoppingSpy).toHaveBeenCalledTimes(1);
    expect(result.current.shoppingItems.map((i) => i.id)).toEqual(['open-1', 'done-1']);
    expect(result.current.hasMoreDoneShopping).toBe(true);

    // Expand done shopping history.
    await act(async () => {
      await result.current.loadMoreDoneShopping();
    });
    expect(getPageSpy).toHaveBeenCalledTimes(1);
    expect(result.current.shoppingItems.map((i) => i.id)).toEqual(['open-1', 'done-1', 'done-2']);
    expect(result.current.hasMoreDoneShopping).toBe(false);

    // Advance 15s: collaborative poll fires and returns fresh array with identical content.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(COLLABORATIVE_REFRESH_INTERVAL_MS + 50);
    });
    expect(getShoppingSpy).toHaveBeenCalledTimes(2);
    // Expanded done item must NOT be wiped by unchanged refetch!
    expect(result.current.shoppingItems.map((i) => i.id)).toEqual(['open-1', 'done-1', 'done-2']);
    expect(result.current.hasMoreDoneShopping).toBe(false);

    // Now another family member edits an item (row_version bumps to 2).
    currentItems = [
      makeShoppingItem({ id: 'open-1', title: '有机番茄', done: false, row_version: 2 }),
      baseDone1,
    ];
    await act(async () => {
      await vi.advanceTimersByTimeAsync(COLLABORATIVE_REFRESH_INTERVAL_MS + 50);
    });
    expect(getShoppingSpy).toHaveBeenCalledTimes(3);
    // Content changed -> pagination resets safely so stale offsets are not retained.
    expect(result.current.shoppingItems.map((i) => i.id)).toEqual(['open-1', 'done-1']);
    expect(result.current.shoppingItems[0]?.title).toBe('有机番茄');
    expect(result.current.hasMoreDoneShopping).toBe(true);

    // Switching family resets expanded pagination cleanly.
    await act(async () => {
      await result.current.loadMoreDoneShopping();
    });
    expect(result.current.shoppingItems.map((i) => i.id)).toEqual(['open-1', 'done-1', 'done-2']);

    currentItems = [makeShoppingItem({ id: 'fam-b-1', family_id: 'family-b', title: '黄瓜', done: false })];
    currentMeta = { total: 1, hasMore: false, doneTotal: 0, doneHasMore: false };
    rerender({ familyId: 'family-b', collaborativeRefresh: true });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(result.current.shoppingItems.map((i) => i.id)).toEqual(['fam-b-1']);

    unmount();
    queryClient.clear();
  });

  it('pauses 15s collaborative polling while editing dialog is open or a shopping mutation is pending', async () => {
    vi.useFakeTimers();
    const getShoppingSpy = vi.spyOn(api, 'getShoppingList').mockResolvedValue([makeShoppingItem()]);
    let resolveMutation: (() => void) | undefined;

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );

    const { result, unmount } = renderHook(
      () => ({
        queries: useIngredientQueries({
          isAuthenticated: true,
          enabled: false,
          needsInventory: false,
          needsShopping: true,
          includeOperations: false,
          collaborativeRefresh: true,
          familyId: 'family-a',
        }),
        shoppingMutation: useMutation({
          mutationKey: queryKeys.shoppingList,
          mutationFn: () =>
            new Promise<void>((resolve) => {
              resolveMutation = resolve;
            }),
        }),
      }),
      { wrapper },
    );

    await act(async () => {
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(getShoppingSpy).toHaveBeenCalledTimes(1);

    // Editing pause token blocks 15s polling and window-focus refetches.
    const releasePause = acquireCollaborativeRefreshPause('shopping');
    try {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(COLLABORATIVE_REFRESH_INTERVAL_MS * 2);
      });
      expect(getShoppingSpy).toHaveBeenCalledTimes(1);

      await act(async () => {
        focusManager.setFocused(false);
        focusManager.setFocused(true);
        await vi.advanceTimersByTimeAsync(50);
      });
      expect(getShoppingSpy).toHaveBeenCalledTimes(1);
    } finally {
      act(() => {
        releasePause();
      });
    }
    await act(async () => {
      await vi.advanceTimersByTimeAsync(COLLABORATIVE_REFRESH_INTERVAL_MS + 50);
    });
    expect(getShoppingSpy).toHaveBeenCalledTimes(2);

    // Window focus refetches when active and unpaused.
    await act(async () => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(getShoppingSpy).toHaveBeenCalledTimes(3);

    // Pending shopping mutation blocks 15s polling until it settles.
    let mutationPromise: Promise<void> | undefined;
    await act(async () => {
      mutationPromise = result.current.shoppingMutation.mutateAsync();
      await vi.advanceTimersByTimeAsync(1);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(COLLABORATIVE_REFRESH_INTERVAL_MS * 2);
    });
    expect(getShoppingSpy).toHaveBeenCalledTimes(3);

    await act(async () => {
      resolveMutation?.();
      await mutationPromise;
      await vi.advanceTimersByTimeAsync(1);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(COLLABORATIVE_REFRESH_INTERVAL_MS + 50);
    });
    expect(getShoppingSpy).toHaveBeenCalledTimes(4);

    unmount();
    queryClient.clear();
  });

  it('pauses polling while loadMoreDoneShopping is in flight and survives an overlapping unchanged base-page refetch', async () => {
    vi.useFakeTimers();
    const baseMeta: ShoppingPaginationMeta = {
      total: 3,
      hasMore: true,
      doneTotal: 2,
      doneHasMore: true,
    };
    const baseItems = [
      makeShoppingItem({ id: 'open-1', title: '番茄', done: false, row_version: 1 }),
      makeShoppingItem({ id: 'done-1', title: '鸡蛋', done: true, row_version: 1 }),
    ];
    const extraDone = makeShoppingItem({ id: 'done-2', title: '牛奶', done: true, row_version: 1 });
    const getShoppingSpy = vi
      .spyOn(api, 'getShoppingList')
      .mockImplementation(async () => withMeta(baseItems, baseMeta));
    let resolvePage: ((page: Awaited<ReturnType<typeof api.getShoppingListPage>>) => void) | undefined;
    vi.spyOn(api, 'getShoppingListPage').mockImplementation(
      () =>
        new Promise((resolve) => {
          resolvePage = resolve;
        }),
    );

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );

    const { result, unmount } = renderHook(
      () =>
        useIngredientQueries({
          isAuthenticated: true,
          enabled: false,
          needsInventory: false,
          needsShopping: true,
          includeOperations: false,
          collaborativeRefresh: true,
          familyId: 'family-a',
        }),
      { wrapper },
    );

    await act(async () => {
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(getShoppingSpy).toHaveBeenCalledTimes(1);

    // Start loadMoreDoneShopping and keep it pending.
    let loadMorePromise: Promise<void> | undefined;
    act(() => {
      loadMorePromise = result.current.loadMoreDoneShopping();
    });
    expect(result.current.isLoadingMoreDoneShopping).toBe(true);

    // 15s polling pauses while loadMoreDoneShopping is in flight.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(COLLABORATIVE_REFRESH_INTERVAL_MS * 2);
    });
    expect(getShoppingSpy).toHaveBeenCalledTimes(1);

    // Even if an overlapping manual/invalidation base-page refetch delivers unchanged data,
    // loadMoreDoneShopping is NOT cancelled and appends page 2 cleanly.
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: queryKeys.shoppingList });
    });
    expect(getShoppingSpy).toHaveBeenCalledTimes(2);

    await act(async () => {
      resolvePage?.({
        items: [extraDone],
        total: 2,
        hasMore: false,
        doneTotal: 2,
        doneHasMore: false,
      });
      await loadMorePromise;
    });
    expect(result.current.isLoadingMoreDoneShopping).toBe(false);
    expect(result.current.shoppingItems.map((i) => i.id)).toEqual(['open-1', 'done-1', 'done-2']);

    unmount();
    queryClient.clear();
  });
});
