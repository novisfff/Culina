import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook } from '@testing-library/react';
import { createElement, type ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { ApiError } from '../../api/request';
import type { Food, FoodRecipeDeletionCheck } from '../../api/types';
import { useSmartEntityDeletion } from './useSmartEntityDeletion';

function makeFood(overrides: Partial<Food> = {}): Food {
  return {
    id: 'food-1',
    family_id: 'fam-1',
    name: '清炒西兰花',
    type: 'selfMade',
    category: '素菜',
    source_name: '',
    purchase_source: '',
    suitable_meal_types: ['dinner'],
    flavor_tags: [],
    scene_tags: [],
    scene: '',
    notes: '',
    routine_note: '',
    stock_unit: '份',
    storage_location: '',
    favorite: false,
    row_version: 3,
    archived_at: null,
    images: [],
    created_at: '2026-07-01T08:00:00Z',
    updated_at: '2026-07-02T08:00:00Z',
    ...overrides,
  };
}

function makeCleanCheck(overrides: Partial<FoodRecipeDeletionCheck> = {}): FoodRecipeDeletionCheck {
  return {
    can_hard_delete: true,
    can_archive: true,
    is_archived: false,
    recommended_action: 'hard_delete',
    reason: null,
    managed_by_recipe_id: null,
    managed_recipe_row_version: null,
    active_blockers: {
      active_inventory_count: 0,
      open_shopping_count: 0,
      planned_meal_count: 0,
    },
    history_references: {
      meal_log_count: 0,
      cook_log_count: 0,
      food_plan_count: 0,
      inventory_batch_count: 0,
      completed_shopping_count: 0,
    },
    ...overrides,
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('useSmartEntityDeletion', () => {
  it('routes self-made food hard delete to deleteRecipe with managed_recipe_row_version', async () => {
    vi.spyOn(api, 'getFoodDeletionCheck').mockResolvedValue(
      makeCleanCheck({
        managed_by_recipe_id: 'rec-9',
        managed_recipe_row_version: 7,
      }),
    );
    const deleteRecipe = vi.fn().mockResolvedValue(undefined);
    const onSuccess = vi.fn();

    const { result } = renderHook(() => useSmartEntityDeletion());
    await act(async () => {
      await result.current.openCheck({
        kind: 'food',
        food: makeFood({ recipe_id: 'rec-9' }),
      });
    });

    expect(result.current.open).toBe(true);
    expect(result.current.linkedRecipeNotice).toBe(true);

    await act(async () => {
      await result.current.confirmHardDelete({ deleteRecipe, onSuccess });
    });

    expect(deleteRecipe).toHaveBeenCalledWith('rec-9', 7);
    expect(onSuccess).toHaveBeenCalledWith('hard_deleted', expect.objectContaining({ kind: 'food' }));
    expect(result.current.open).toBe(false);
  });

  it('sets isStaleConflict and invalidates queries on 409 version conflict', async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
    vi.spyOn(api, 'getFoodDeletionCheck').mockResolvedValue(makeCleanCheck());

    const deleteFood = vi
      .fn()
      .mockRejectedValue(
        new ApiError({
          status: 409,
          detail: '食物刚被更新，请刷新后重试',
          path: '/api/foods/food-1',
          payload: { detail: { code: 'stale_version' } },
        }),
      );

    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client: queryClient }, children);

    const { result } = renderHook(() => useSmartEntityDeletion(), { wrapper });
    await act(async () => {
      await result.current.openCheck({ kind: 'food', food: makeFood() });
    });

    await act(async () => {
      await result.current.confirmHardDelete({ deleteFood });
    });

    expect(result.current.isStaleConflict).toBe(true);
    expect(result.current.actionError).toContain('食物刚被更新');
    expect(invalidateSpy).toHaveBeenCalled();
  });

  it('ignores stale out-of-order deletion-check responses when switching targets rapidly', async () => {
    let resolveFirst!: (value: FoodRecipeDeletionCheck) => void;
    const firstPromise = new Promise<FoodRecipeDeletionCheck>((resolve) => {
      resolveFirst = resolve;
    });
    const secondCheck = makeCleanCheck({ recommended_action: 'archive', can_hard_delete: false });

    vi.spyOn(api, 'getFoodDeletionCheck')
      .mockReturnValueOnce(firstPromise)
      .mockResolvedValueOnce(secondCheck);

    const { result } = renderHook(() => useSmartEntityDeletion());
    let firstCall!: Promise<void>;
    act(() => {
      firstCall = result.current.openCheck({ kind: 'food', food: makeFood({ id: 'food-a', name: '菜A' }) });
    });
    await act(async () => {
      await result.current.openCheck({ kind: 'food', food: makeFood({ id: 'food-b', name: '菜B' }) });
    });
    await act(async () => {
      resolveFirst(makeCleanCheck());
      await firstCall;
    });

    expect(result.current.entityName).toBe('菜B');
    expect(result.current.check?.recommended_action).toBe('archive');
  });
});
