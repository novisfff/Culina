import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook } from '@testing-library/react';
import { createElement, type ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { ApiError } from '../../api/request';
import type { MealLog, MealLogDeletionCheck } from '../../api/types';
import { useMealLogDeletion } from './useMealLogDeletion';

function makeMeal(overrides: Partial<MealLog> = {}): MealLog {
  return {
    id: 'meal-9',
    family_id: 'fam-1',
    date: '2026-07-15',
    meal_type: 'dinner',
    food_entries: [
      { id: 'e-1', food_id: 'f-1', food_name: '番茄炒蛋', servings: 1, note: '', rating: null },
    ],
    participant_user_ids: [],
    notes: '',
    mood: '',
    photos: [],
    row_version: 4,
    created_at: '2026-07-15T11:30:00Z',
    updated_at: '2026-07-15T11:30:00Z',
    ...overrides,
  };
}

function makeCheck(overrides: Partial<MealLogDeletionCheck> = {}): MealLogDeletionCheck {
  return {
    can_delete: true,
    has_active_revert_operation: true,
    revert_operation_id: 'op-1',
    revert_kind: 'meal_record',
    revertible_until: '2026-07-15T12:30:00Z',
    linked_plan_count: 1,
    linked_cook_log_count: 0,
    photo_count: 0,
    food_count: 1,
    ...overrides,
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('useMealLogDeletion', () => {
  it('tracks distinct submittingAction during delete and calls onSuccess with deleted meal', async () => {
    vi.spyOn(api, 'getMealLogDeletionCheck').mockResolvedValue(makeCheck());
    let resolveDelete!: () => void;
    const deleteMealLog = vi.fn().mockImplementation(
      () => new Promise<void>((resolve) => { resolveDelete = resolve; }),
    );
    const onSuccess = vi.fn();

    const { result } = renderHook(() => useMealLogDeletion());
    await act(async () => {
      await result.current.openCheck(makeMeal());
    });

    let deleteCall!: Promise<void>;
    act(() => {
      deleteCall = result.current.confirmDelete({ deleteMealLog, onSuccess });
    });

    expect(result.current.isSubmitting).toBe(true);
    expect(result.current.submittingAction).toBe('delete');

    await act(async () => {
      resolveDelete();
      await deleteCall;
    });

    expect(deleteMealLog).toHaveBeenCalledWith('meal-9', 4);
    expect(onSuccess).toHaveBeenCalledWith('deleted', expect.objectContaining({ id: 'meal-9' }));
    expect(result.current.submittingAction).toBeNull();
    expect(result.current.open).toBe(false);
  });

  it('tracks revert submittingAction and calls revertMealRecordOperation', async () => {
    vi.spyOn(api, 'getMealLogDeletionCheck').mockResolvedValue(makeCheck());
    const revertMealRecordOperation = vi.fn().mockResolvedValue({});
    const onSuccess = vi.fn();

    const { result } = renderHook(() => useMealLogDeletion());
    await act(async () => {
      await result.current.openCheck(makeMeal());
    });

    await act(async () => {
      await result.current.revertInstead('meal_record', 'op-1', {
        revertMealRecordOperation,
        onSuccess,
      });
    });

    expect(revertMealRecordOperation).toHaveBeenCalledWith('op-1');
    expect(onSuccess).toHaveBeenCalledWith('reverted', expect.objectContaining({ id: 'meal-9' }));
  });

  it('sets isStaleConflict and invalidates meal queries on 409 conflict', async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
    vi.spyOn(api, 'getMealLogDeletionCheck').mockResolvedValue(makeCheck());
    const deleteMealLog = vi
      .fn()
      .mockRejectedValue(
        new ApiError({
          status: 409,
          detail: '餐食记录版本冲突',
          path: '/api/meal-logs/meal-9',
          payload: { detail: { code: 'meal_log_stale' } },
        }),
      );

    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client: queryClient }, children);

    const { result } = renderHook(() => useMealLogDeletion(), { wrapper });
    await act(async () => {
      await result.current.openCheck(makeMeal());
    });
    await act(async () => {
      await result.current.confirmDelete({ deleteMealLog });
    });

    expect(result.current.isStaleConflict).toBe(true);
    expect(result.current.actionError).toContain('餐食记录版本冲突');
    expect(invalidateSpy).toHaveBeenCalled();
  });
});
