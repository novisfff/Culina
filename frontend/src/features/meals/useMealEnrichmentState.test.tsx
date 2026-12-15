// @vitest-environment jsdom

import { act, renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/request';
import type { MealLog } from '../../api/types';
import { useMealEnrichmentState } from './useMealEnrichmentState';

function mealLog(overrides: Partial<MealLog> = {}): MealLog {
  return {
    id: 'meal-1',
    family_id: 'family-1',
    date: '2026-07-15',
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
    notes: '初始备注',
    mood: '',
    photos: [],
    row_version: 3,
    created_at: '2026-07-15T11:00:00.000Z',
    updated_at: '2026-07-15T11:00:00.000Z',
    ...overrides,
  };
}

describe('useMealEnrichmentState 409 recovery', () => {
  it('merges an immediately recorded food without clearing the unsaved meal draft', () => {
    const updateMealLog = vi.fn();
    const { result, rerender } = renderHook(
      ({ meal }) => useMealEnrichmentState({ meal, isUpdating: false, updateMealLog }),
      { initialProps: { meal: mealLog() } },
    );

    act(() => {
      result.current.setNotes('少油一点');
      result.current.updateEntryRating('entry-1', '4.5');
    });

    rerender({
      meal: mealLog({
        row_version: 4,
        food_entries: [
          ...mealLog().food_entries,
          { id: 'entry-2', food_id: 'food-2', food_name: '米饭', servings: 1, note: '', rating: null },
        ],
      }),
    });

    expect(result.current.notes).toBe('少油一点');
    expect(result.current.entryRatings).toEqual({ 'entry-1': '4.5', 'entry-2': '' });
    expect(result.current.expectedRowVersion).toBe(4);
  });

  it('preserves local draft notes/ratings on 409 and advances expected_row_version', async () => {
    const serverMeal = mealLog({
      notes: '服务器备注',
      row_version: 9,
      food_entries: [
        {
          id: 'entry-1',
          food_id: 'food-1',
          food_name: '番茄炒蛋',
          servings: 1,
          note: '',
          rating: 2,
        },
      ],
      participant_user_ids: ['user-2'],
    });
    const updateMealLog = vi.fn(async () => {
      throw new ApiError({
        status: 409,
        detail: '这餐已被其他人更新',
        path: '/api/meal-logs/meal-1',
        payload: {
          detail: {
            code: 'meal_log_stale',
            message: '这餐已被其他人更新',
            current: serverMeal,
            recovery_hint: 'refresh_and_review',
          },
        },
      });
    });
    const onStale = vi.fn();

    const { result } = renderHook(() =>
      useMealEnrichmentState({
        meal: mealLog(),
        isUpdating: false,
        updateMealLog,
        onStale,
      }),
    );

    act(() => {
      result.current.setNotes('我本地草稿备注');
      result.current.updateEntryRating('entry-1', '4.5');
    });

    await act(async () => {
      await result.current.save(false);
    });

    expect(result.current.notes).toBe('我本地草稿备注');
    expect(result.current.entryRatings['entry-1']).toBe('4.5');
    expect(result.current.participants).toEqual(['user-1']);
    expect(result.current.expectedRowVersion).toBe(9);
    expect(result.current.staleMessage).toContain('请查看最新内容后再保存');
    expect(onStale).toHaveBeenCalledWith(
      expect.objectContaining({
        message: expect.stringContaining('请查看最新内容后再保存'),
        current: expect.objectContaining({ row_version: 9 }),
      }),
    );
  });

  it('diffs ratings against latest 409 server current baseline on resubmit', async () => {
    const initialMeal = mealLog({
      row_version: 3,
      food_entries: [
        {
          id: 'entry-1',
          food_id: 'food-1',
          food_name: '番茄炒蛋',
          servings: 1,
          note: '',
          rating: 4,
        },
      ],
    });
    const serverClearedMeal = mealLog({
      row_version: 4,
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
    });
    const updateMealLog = vi.fn()
      .mockRejectedValueOnce(new ApiError({
        status: 409,
        detail: '这餐已被其他人更新',
        path: '/api/meal-logs/meal-1',
        payload: {
          detail: {
            code: 'meal_log_stale',
            message: '这餐已被其他人更新',
            current: serverClearedMeal,
            recovery_hint: 'refresh_and_review',
          },
        },
      }))
      .mockResolvedValueOnce(initialMeal);

    const { result } = renderHook(() =>
      useMealEnrichmentState({
        meal: initialMeal,
        isUpdating: false,
        updateMealLog,
      }),
    );

    act(() => {
      result.current.setNotes('保留我的 4 分并补充备注');
    });

    await act(async () => {
      await result.current.save(false);
    });
    expect(result.current.expectedRowVersion).toBe(4);

    // Resubmitting without parent re-rendering args.meal must diff against
    // serverClearedMeal (rating: null), so local rating 4 is sent cleanly.
    await act(async () => {
      await result.current.save(false);
    });
    expect(updateMealLog).toHaveBeenNthCalledWith(
      2,
      'meal-1',
      expect.objectContaining({
        expected_row_version: 4,
        mood: '4 分',
        food_entry_ratings: [{ id: 'entry-1', rating: 4 }],
      }),
    );
  });

  it('stores non-409 save errors without throwing and blocks concurrent double saves', async () => {
    let resolveFirst = () => {};
    const updateMealLog = vi
      .fn()
      .mockImplementationOnce(
        () =>
          new Promise<void>((resolve) => {
            resolveFirst = resolve;
          }),
      )
      .mockRejectedValueOnce(new Error('服务器暂时不可用'));

    const { result } = renderHook(() =>
      useMealEnrichmentState({
        meal: mealLog(),
        isUpdating: false,
        updateMealLog,
      }),
    );

    let firstPromise: Promise<void> | undefined;
    act(() => {
      firstPromise = result.current.save(false);
    });
    await act(async () => {
      await result.current.save(false);
    });
    expect(updateMealLog).toHaveBeenCalledTimes(1);

    await act(async () => {
      resolveFirst();
      await firstPromise;
    });

    await act(async () => {
      await result.current.save(false);
    });
    expect(result.current.saveError).toBe('服务器暂时不可用');

    act(() => {
      result.current.setNotes('调整备注后重试');
    });
    expect(result.current.saveError).toBeNull();
  });

  it('syncs untouched notes, ratings, participants, and photos when a fresher server version arrives while keeping dirty edits intact', () => {
    const updateMealLog = vi.fn();
    const { result, rerender } = renderHook(
      ({ meal }) => useMealEnrichmentState({ meal, isUpdating: false, updateMealLog }),
      { initialProps: { meal: mealLog({ row_version: 1, notes: '旧备注', participant_user_ids: ['user-1'], photos: [] }) } },
    );

    const serverPhoto = {
      id: 'photo-1',
      name: 'meal.jpg',
      url: '/media/meal.jpg',
      source: 'upload' as const,
      alt: '餐食照',
      created_at: '2026-07-15T12:00:00.000Z',
    };
    const refreshedMeal = mealLog({
      row_version: 2,
      notes: '最新备注',
      participant_user_ids: ['user-1', 'user-2'],
      photos: [serverPhoto],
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
    });

    // While untouched (pristine), all fields must sync to the newer server version.
    rerender({ meal: refreshedMeal });
    expect(result.current.notes).toBe('最新备注');
    expect(result.current.participants).toEqual(['user-1', 'user-2']);
    expect(result.current.entryRatings['entry-1']).toBe('4.5');
    expect(result.current.photos).toEqual([serverPhoto]);
    expect(result.current.expectedRowVersion).toBe(2);

    // Once user edits notes locally, a subsequent server update preserves dirty notes while syncing untouched participants.
    act(() => {
      result.current.setNotes('本地未保存备注');
    });
    rerender({
      meal: {
        ...refreshedMeal,
        row_version: 3,
        notes: '别人改的备注',
        participant_user_ids: ['user-1', 'user-2', 'user-3'],
      },
    });
    expect(result.current.notes).toBe('本地未保存备注');
    expect(result.current.participants).toEqual(['user-1', 'user-2', 'user-3']);
    expect(result.current.expectedRowVersion).toBe(3);
  });

  it('keeps 409 conflict warning and local draft when background refetch delivers the same conflict version', async () => {
    const serverMeal = mealLog({
      notes: '服务器备注',
      row_version: 9,
      food_entries: [
        {
          id: 'entry-1',
          food_id: 'food-1',
          food_name: '番茄炒蛋',
          servings: 1,
          note: '',
          rating: 2,
        },
      ],
      participant_user_ids: ['user-2'],
    });
    const updateMealLog = vi.fn(async () => {
      throw new ApiError({
        status: 409,
        detail: '这餐已被其他人更新',
        path: '/api/meal-logs/meal-1',
        payload: {
          detail: {
            code: 'meal_log_stale',
            message: '这餐已被其他人更新',
            current: serverMeal,
            recovery_hint: 'refresh_and_review',
          },
        },
      });
    });

    const { result, rerender } = renderHook(
      ({ meal }) => useMealEnrichmentState({ meal, isUpdating: false, updateMealLog }),
      { initialProps: { meal: mealLog({ row_version: 3, participant_user_ids: ['user-1'] }) } },
    );

    act(() => {
      result.current.setNotes('本地冲突草稿');
    });
    await act(async () => {
      await result.current.save(false);
    });
    expect(result.current.staleMessage).toContain('请查看最新内容后再保存');

    // Query invalidation on 409 refetches serverMeal (row_version 9); warning and draft must remain intact.
    rerender({ meal: serverMeal });
    expect(result.current.staleMessage).toContain('请查看最新内容后再保存');
    expect(result.current.notes).toBe('本地冲突草稿');
    expect(result.current.participants).toEqual(['user-1']);
    expect(result.current.expectedRowVersion).toBe(9);
  });
});
