// @vitest-environment jsdom

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { queryKeys, scopeFamilyQueryKey } from '../../api/queryKeys';
import { ApiError, attachPaginationMeta, readPaginationMeta } from '../../api/request';
import type { MealLog } from '../../api/types';
import { useMealMutations } from './useMealMutations';

function makeMealLog(overrides: Partial<MealLog> = {}): MealLog {
  return {
    id: 'meal-1',
    family_id: 'family-a',
    date: '2026-12-14',
    meal_type: 'dinner',
    food_entries: [
      {
        id: 'entry-1',
        food_id: 'food-1',
        food_name: '番茄炒蛋',
        servings: 1,
        note: '',
        rating: null,
      },
    ],
    participant_user_ids: ['user-1'],
    notes: '旧备注',
    mood: '',
    photos: [],
    row_version: 1,
    created_at: '2026-12-14T11:00:00Z',
    updated_at: '2026-12-14T11:00:00Z',
    ...overrides,
  };
}

function createHarness() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  return { queryClient, wrapper };
}

describe('useMealMutations cache sync for disabled queries', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('syncs updated rating and participants into disabled same-family list and detail caches while preserving pagination meta', async () => {
    const { queryClient, wrapper } = createHarness();
    const familyAListKey = scopeFamilyQueryKey('family-a', queryKeys.mealLogs);
    const familyBListKey = scopeFamilyQueryKey('family-b', queryKeys.mealLogs);
    const familyADetailKey = scopeFamilyQueryKey('family-a', queryKeys.mealLogDetail('meal-1'));

    const initialList = attachPaginationMeta([makeMealLog()], { total: 12, hasMore: false });
    const otherFamilyList = [makeMealLog({ family_id: 'family-b', notes: '别家记录' })];
    queryClient.setQueryData(familyAListKey, initialList);
    queryClient.setQueryData(familyBListKey, otherFamilyList);

    const updatedMeal = makeMealLog({
      row_version: 2,
      notes: '少盐更好吃',
      mood: '4.5 分',
      participant_user_ids: ['user-1', 'user-2'],
      food_entries: [
        {
          id: 'entry-1',
          food_id: 'food-1',
          food_name: '番茄炒蛋',
          servings: 1,
          note: '',
          rating: 4.5,
        },
      ],
      updated_at: '2026-12-14T12:00:00Z',
    });
    vi.spyOn(api, 'updateMealLog').mockResolvedValueOnce(updatedMeal);

    const { result } = renderHook(() => useMealMutations(), { wrapper });
    await result.current.updateMealMutation.mutateAsync({
      mealLogId: 'meal-1',
      payload: {
        expected_row_version: 1,
        participant_user_ids: ['user-1', 'user-2'],
        notes: '少盐更好吃',
        mood: '4.5 分',
        food_entry_ratings: [{ id: 'entry-1', rating: 4.5 }],
        media_ids: [],
      },
    });

    const cachedList = queryClient.getQueryData<MealLog[]>(familyAListKey);
    expect(cachedList?.[0]).toEqual(updatedMeal);
    expect(readPaginationMeta(cachedList)).toEqual({ total: 12, hasMore: false });
    expect(queryClient.getQueryData<MealLog>(familyADetailKey)).toEqual(updatedMeal);
    expect(queryClient.getQueryData<MealLog[]>(familyBListKey)?.[0]?.notes).toBe('别家记录');

    queryClient.clear();
  });

  it('syncs composition updates, 409 conflict current payloads, and removals into disabled caches', async () => {
    const { queryClient, wrapper } = createHarness();
    const listKey = scopeFamilyQueryKey('family-a', queryKeys.mealLogs);
    const detailKey = scopeFamilyQueryKey('family-a', queryKeys.mealLogDetail('meal-1'));

    queryClient.setQueryData(listKey, attachPaginationMeta([makeMealLog()], { total: 3, hasMore: false }));
    queryClient.setQueryData(detailKey, makeMealLog());

    const composedMeal = makeMealLog({
      row_version: 2,
      food_entries: [
        { id: 'entry-1', food_id: 'food-1', food_name: '番茄炒蛋', servings: 1, note: '加葱花', rating: 4 },
      ],
      updated_at: '2026-12-14T12:05:00Z',
    });
    vi.spyOn(api, 'updateMealComposition').mockResolvedValueOnce(composedMeal);

    const { result } = renderHook(() => useMealMutations(), { wrapper });
    await result.current.updateMealCompositionMutation.mutateAsync({
      mealLogId: 'meal-1',
      payload: {
        expected_row_version: 1,
        food_entries: [{ id: 'entry-1', food_id: 'food-1', servings: 1, note: '加葱花' }],
      },
    });
    expect(queryClient.getQueryData<MealLog[]>(listKey)?.[0]?.row_version).toBe(2);
    expect(queryClient.getQueryData<MealLog>(detailKey)?.row_version).toBe(2);

    const serverLatest = makeMealLog({
      row_version: 4,
      participant_user_ids: ['user-1', 'user-3'],
      updated_at: '2026-12-14T12:10:00Z',
    });
    vi.spyOn(api, 'updateMealLog').mockRejectedValueOnce(
      new ApiError({
        status: 409,
        detail: '这顿饭刚被家人更新',
        path: '/api/meal-logs/meal-1',
        payload: {
          detail: {
            code: 'meal_log_stale',
            message: '这顿饭刚被家人更新',
            current: serverLatest,
            recovery_hint: 'refresh_and_review',
          },
        },
      }),
    );

    await expect(
      result.current.updateMealMutation.mutateAsync({
        mealLogId: 'meal-1',
        payload: { expected_row_version: 2, notes: '过期草稿' },
      }),
    ).rejects.toThrow('这顿饭刚被家人更新');
    expect(queryClient.getQueryData<MealLog[]>(listKey)?.[0]).toEqual(serverLatest);
    expect(queryClient.getQueryData<MealLog>(detailKey)).toEqual(serverLatest);

    vi.spyOn(api, 'deleteMealLog').mockResolvedValueOnce(undefined);
    await result.current.deleteMealMutation.mutateAsync({
      mealLogId: 'meal-1',
      expectedRowVersion: 4,
    });
    const listAfterDelete = queryClient.getQueryData<MealLog[]>(listKey);
    expect(listAfterDelete).toEqual([]);
    expect(readPaginationMeta(listAfterDelete)).toEqual({ total: 2, hasMore: false });
    expect(queryClient.getQueryData<MealLog | null>(detailKey)).toBeNull();

    queryClient.clear();
  });
});
