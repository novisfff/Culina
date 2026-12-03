// @vitest-environment jsdom

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { queryKeys } from '../../api/queryKeys';
import { ApiError } from '../../api/request';
import { useFoodMutations } from './useFoodMutations';
import { useIngredientMutations } from './useIngredientMutations';
import { useInventoryMutations } from './useInventoryMutations';
import { useShoppingMutations } from './useShoppingMutations';

function conflictError(path: string) {
  return new ApiError({
    status: 409,
    detail: '数据已更新，请刷新后重试',
    path,
    payload: { detail: '数据已更新，请刷新后重试' },
  });
}

function serverError(path: string) {
  return new ApiError({
    status: 500,
    detail: 'internal error',
    path,
    payload: { detail: 'internal error' },
  });
}

function createHarness() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: 2 },
    },
  });
  const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries').mockResolvedValue(undefined);
  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  const invalidatedKeys = () =>
    invalidateSpy.mock.calls.map(([args]) => (args as { queryKey?: unknown } | undefined)?.queryKey);
  return { queryClient, invalidateSpy, invalidatedKeys, wrapper };
}

describe('app mutations 409 conflict refresh & retry: false', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('refreshes shopping cache on 409 without retrying update or delete, and skips refresh on 500', async () => {
    const updateSpy = vi
      .spyOn(api, 'updateShoppingItem')
      .mockRejectedValueOnce(conflictError('/api/shopping-list/item-1'))
      .mockRejectedValueOnce(serverError('/api/shopping-list/item-1'));
    const deleteSpy = vi
      .spyOn(api, 'deleteShoppingItem')
      .mockRejectedValueOnce(conflictError('/api/shopping-list/item-2'));
    const { invalidatedKeys, invalidateSpy, wrapper, queryClient } = createHarness();

    const { result } = renderHook(() => useShoppingMutations(), { wrapper });

    await expect(
      result.current.updateShoppingMutation.mutateAsync({
        itemId: 'item-1',
        payload: { done: true, expected_row_version: 1 },
      }),
    ).rejects.toThrow('数据已更新，请刷新后重试');
    expect(updateSpy).toHaveBeenCalledTimes(1);
    expect(invalidatedKeys()).toContainEqual(queryKeys.shoppingList);

    invalidateSpy.mockClear();
    await expect(
      result.current.updateShoppingMutation.mutateAsync({
        itemId: 'item-1',
        payload: { done: false, expected_row_version: 2 },
      }),
    ).rejects.toThrow('internal error');
    expect(updateSpy).toHaveBeenCalledTimes(2);
    expect(invalidateSpy).not.toHaveBeenCalled();

    await expect(
      result.current.deleteShoppingMutation.mutateAsync({ itemId: 'item-2', expectedRowVersion: 1 }),
    ).rejects.toThrow('数据已更新，请刷新后重试');
    expect(deleteSpy).toHaveBeenCalledTimes(1);
    expect(invalidatedKeys()).toContainEqual(queryKeys.shoppingList);

    queryClient.clear();
  });

  it('refreshes food cache on 409 without retrying updateFood or toggleFavorite', async () => {
    const updateSpy = vi
      .spyOn(api, 'updateFood')
      .mockRejectedValueOnce(conflictError('/api/foods/food-1'));
    const favoriteSpy = vi
      .spyOn(api, 'updateFoodFavorite')
      .mockRejectedValueOnce(conflictError('/api/foods/food-1/favorite'));
    const { invalidatedKeys, invalidateSpy, wrapper, queryClient } = createHarness();

    const { result } = renderHook(() => useFoodMutations(), { wrapper });

    await expect(
      result.current.updateFoodMutation.mutateAsync({
        foodId: 'food-1',
        payload: {
          expected_row_version: 1,
          name: '番茄炒蛋',
          type: 'selfMade',
          category: '家常菜',
          flavor_tags: [],
          suitable_meal_types: ['dinner'],
          source_name: '',
          purchase_source: '',
          scene: '',
          images: [],
          notes: '',
          routine_note: '',
          stock_unit: '份',
          storage_location: '',
          favorite: false,
          recipe_id: null,
        } as unknown as Parameters<typeof api.updateFood>[1],
      }),
    ).rejects.toThrow('数据已更新，请刷新后重试');
    expect(updateSpy).toHaveBeenCalledTimes(1);
    expect(invalidatedKeys()).toContainEqual(queryKeys.foods);
    expect(invalidatedKeys()).toContainEqual(queryKeys.foodPlanRoot);

    invalidateSpy.mockClear();
    await expect(
      result.current.toggleFavoriteMutation.mutateAsync({
        foodId: 'food-1',
        favorite: true,
        expectedRowVersion: 1,
      }),
    ).rejects.toThrow('数据已更新，请刷新后重试');
    expect(favoriteSpy).toHaveBeenCalledTimes(1);
    expect(invalidatedKeys()).toContainEqual(queryKeys.foods);

    queryClient.clear();
  });

  it('refreshes ingredient and inventory caches on 409 without retrying updateIngredient or transition', async () => {
    const updateSpy = vi
      .spyOn(api, 'updateIngredient')
      .mockRejectedValueOnce(conflictError('/api/ingredients/ing-1'));
    const transitionSpy = vi
      .spyOn(api, 'transitionIngredientTrackingMode')
      .mockRejectedValueOnce(conflictError('/api/ingredients/ing-1/tracking-mode'));
    const { invalidatedKeys, invalidateSpy, wrapper, queryClient } = createHarness();

    const { result } = renderHook(() => useIngredientMutations(), { wrapper });

    await expect(
      result.current.updateIngredientMutation.mutateAsync({
        ingredientId: 'ing-1',
        payload: {
          expected_row_version: 1,
          name: '番茄',
          category: '蔬菜',
          default_unit: '个',
          unit_conversions: [],
          default_storage: '冷藏',
          default_expiry_mode: 'none',
          media_ids: [],
          notes: '',
        },
      }),
    ).rejects.toThrow('数据已更新，请刷新后重试');
    expect(updateSpy).toHaveBeenCalledTimes(1);
    expect(invalidatedKeys()).toContainEqual(queryKeys.ingredients);
    expect(invalidatedKeys()).toContainEqual(queryKeys.inventoryStates);

    invalidateSpy.mockClear();
    await expect(
      result.current.transitionIngredientTrackingModeMutation.mutateAsync({
        ingredientId: 'ing-1',
        payload: {
          expected_ingredient_row_version: 1,
          target_mode: 'not_track_quantity',
        },
      }),
    ).rejects.toThrow('数据已更新，请刷新后重试');
    expect(transitionSpy).toHaveBeenCalledTimes(1);
    expect(invalidatedKeys()).toContainEqual(queryKeys.inventoryOperations);

    queryClient.clear();
  });

  it('refreshes inventory caches on 409 without retrying lot, state, or operation revert writes', async () => {
    const consumeSpy = vi
      .spyOn(api, 'consumeInventory')
      .mockRejectedValueOnce(conflictError('/api/inventory/consume'));
    const upsertStateSpy = vi
      .spyOn(api, 'upsertInventoryState')
      .mockRejectedValueOnce(conflictError('/api/inventory/states/ing-1'));
    const revertOpSpy = vi
      .spyOn(api, 'revertInventoryOperation')
      .mockRejectedValueOnce(conflictError('/api/inventory/operations/op-1/revert'));
    const { invalidatedKeys, invalidateSpy, wrapper, queryClient } = createHarness();

    const { result } = renderHook(() => useInventoryMutations(), { wrapper });

    await expect(
      result.current.consumeInventoryMutation.mutateAsync({
        ingredient_id: 'ing-1',
        quantity: 1,
        unit: '个',
      }),
    ).rejects.toThrow('数据已更新，请刷新后重试');
    expect(consumeSpy).toHaveBeenCalledTimes(1);
    expect(invalidatedKeys()).toContainEqual(queryKeys.inventory);
    expect(invalidatedKeys()).toContainEqual(queryKeys.recipes);

    invalidateSpy.mockClear();
    await expect(
      result.current.upsertInventoryStateMutation.mutateAsync({
        ingredientId: 'ing-1',
        payload: {
          expected_ingredient_row_version: 1,
          availability_level: 'sufficient',
          inventory_status: 'fresh',
        },
      }),
    ).rejects.toThrow('数据已更新，请刷新后重试');
    expect(upsertStateSpy).toHaveBeenCalledTimes(1);
    expect(invalidatedKeys()).toContainEqual(queryKeys.inventoryStates);
    expect(invalidatedKeys()).toContainEqual(queryKeys.inventoryOperations);

    invalidateSpy.mockClear();
    await expect(
      result.current.revertInventoryOperationMutation.mutateAsync('op-1'),
    ).rejects.toThrow('数据已更新，请刷新后重试');
    expect(revertOpSpy).toHaveBeenCalledTimes(1);
    expect(invalidatedKeys()).toContainEqual(queryKeys.inventoryOperations);
    expect(invalidatedKeys()).toContainEqual(queryKeys.aiConversations);

    queryClient.clear();
  });
});
