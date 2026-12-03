// @vitest-environment jsdom

import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/request';
import type {
  Food,
  MealLog,
  MealLogRecordOperationSummary,
  RecordMealResponse,
  RevertMealRecordResponse,
  UpdateMealLogPayload,
} from '../../api/types';
import { useMealRecordResultState } from './useMealRecordResultState';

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
    notes: '',
    mood: '',
    photos: [],
    row_version: 3,
    created_at: '2026-07-15T11:00:00.000Z',
    updated_at: '2026-07-15T11:00:00.000Z',
    ...overrides,
  };
}

function food(id: string, name: string, imageId: string): Food {
  return {
    id,
    family_id: 'family-1',
    name,
    type: 'selfMade',
    category: '家常菜',
    flavor_tags: [],
    suitable_meal_types: ['dinner'],
    source_name: '',
    purchase_source: '',
    scene: '',
    images: [{
      id: imageId,
      name: imageId,
      url: `/media/${imageId}.jpg`,
      source: 'upload',
      alt: name,
      created_at: '2026-07-15T10:00:00Z',
    }],
    notes: '',
    routine_note: '',
    stock_unit: '份',
    storage_location: '',
    favorite: false,
    recipe_id: null,
    row_version: 1,
    created_at: '2026-07-15T10:00:00Z',
    updated_at: '2026-07-15T10:00:00Z',
  };
}

function recordResponse(overrides: Partial<RecordMealResponse> = {}): RecordMealResponse {
  return {
    meal_log: mealLog(),
    created_foods: [],
    outcome: 'created',
    operation: {
      id: 'op-1',
      status: 'applied',
      revertible_until: new Date(Date.now() + 15 * 60 * 1000).toISOString(),
      can_revert: true,
    },
    ...overrides,
  };
}

function summary(
  overrides: Partial<MealLogRecordOperationSummary> = {},
): MealLogRecordOperationSummary {
  return {
    id: 'op-restored',
    meal_log_id: 'meal-restored',
    foods: [
      {
        food_id: 'food-2',
        name: '青菜',
        food_type: 'selfMade',
        cover: null,
      },
    ],
    preview_media: null,
    revertible_until: '2026-07-15T12:00:00.000Z',
    can_revert: true,
    ...overrides,
  };
}

describe('useMealRecordResultState', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('publishes immediate ordinary record with full MealLog row version for optional rating', () => {
    const { result } = renderHook(() =>
      useMealRecordResultState({
        activeOperations: [],
        revertOperation: vi.fn(async () => ({ status: 'reverted' as const, meal_log: null, removed_food_ids: [], replayed: false })),
        rateMeal: vi.fn(async () => mealLog()),
        onViewMeal: vi.fn(),
      }),
    );

    act(() => {
      result.current.publishRecordResult(recordResponse());
    });

    expect(result.current.result).toMatchObject({
      source: 'immediate',
      operationId: 'op-1',
      mealLogId: 'meal-1',
      canRevert: true,
      canRate: true,
      rowVersion: 3,
    });
    expect(result.current.result?.mealLog?.row_version).toBe(3);
    expect(result.current.result?.foods[0]?.name).toBe('番茄炒蛋');
  });

  it('fills existing food covers from the loaded food catalog for the result mosaic', () => {
    const response = recordResponse({
      meal_log: mealLog({
        food_entries: [
          { id: 'entry-1', food_id: 'food-1', food_name: '番茄炒蛋', servings: 1, note: '', rating: null },
          { id: 'entry-2', food_id: 'food-2', food_name: '米饭', servings: 1, note: '', rating: null },
        ],
      }),
      operation: {
        id: 'op-1',
        status: 'applied',
        revertible_until: new Date(Date.now() + 15 * 60 * 1000).toISOString(),
        can_revert: true,
        created_entry_ids: ['entry-1', 'entry-2'],
      },
    });
    const { result } = renderHook(() =>
      useMealRecordResultState({
        activeOperations: [],
        foods: [food('food-1', '番茄炒蛋', 'cover-1'), food('food-2', '米饭', 'cover-2')],
        revertOperation: vi.fn(async () => ({
          status: 'reverted' as const,
          meal_log: null,
          removed_food_ids: [],
          replayed: false,
        })),
      }),
    );

    act(() => result.current.publishRecordResult(response));

    expect(result.current.result?.foods.map((item) => item.cover?.id)).toEqual(['cover-1', 'cover-2']);
  });

  it('restores the newest active operation on refresh with undo/view even without rating data', () => {
    const older = summary({
      id: 'op-older',
      meal_log_id: 'meal-older',
      revertible_until: '2026-07-15T11:30:00.000Z',
    });
    const newer = summary({
      id: 'op-newer',
      meal_log_id: 'meal-newer',
      foods: [{ food_id: 'food-9', name: '红烧肉', food_type: 'selfMade' }],
      revertible_until: '2026-07-15T12:30:00.000Z',
    });

    const { result, rerender } = renderHook(
      ({ activeOperations }) =>
        useMealRecordResultState({
          activeOperations,
          revertOperation: vi.fn(async () => ({
            status: 'reverted' as const,
            meal_log: null,
            removed_food_ids: [],
            replayed: false,
          })),
          onViewMeal: vi.fn(),
        }),
      { initialProps: { activeOperations: [] as MealLogRecordOperationSummary[] } },
    );

    expect(result.current.result).toBeNull();

    rerender({ activeOperations: [older, newer] });
    expect(result.current.result).toMatchObject({
      source: 'restored',
      operationId: 'op-newer',
      mealLogId: 'meal-newer',
      canRevert: true,
      canRate: false,
      mealLog: null,
      rowVersion: null,
    });
    expect(result.current.result?.foods[0]?.name).toBe('红烧肉');

    act(() => {
      result.current.viewMeal();
    });
  });

  it('prefers the just-returned full result over restored summaries', () => {
    const { result, rerender } = renderHook(
      ({ activeOperations }) =>
        useMealRecordResultState({
          activeOperations,
          revertOperation: vi.fn(async () => ({
            status: 'reverted' as const,
            meal_log: null,
            removed_food_ids: [],
            replayed: false,
          })),
        }),
      {
        initialProps: {
          activeOperations: [summary({ id: 'op-restored', meal_log_id: 'meal-restored' })],
        },
      },
    );

    act(() => {
      result.current.publishRecordResult(recordResponse());
    });
    expect(result.current.result?.operationId).toBe('op-1');
    expect(result.current.result?.source).toBe('immediate');

    rerender({
      activeOperations: [
        summary({ id: 'op-restored', meal_log_id: 'meal-restored' }),
        summary({
          id: 'op-1',
          meal_log_id: 'meal-1',
          foods: [{ food_id: 'food-1', name: '番茄炒蛋', food_type: 'selfMade' }],
        }),
      ],
    });
    expect(result.current.result?.source).toBe('immediate');
    expect(result.current.result?.mealLog?.row_version).toBe(3);
  });

  it('reverts with server operation id non-optimistically and keeps result on failure', async () => {
    const revertOperation = vi
      .fn(async (_operationId: string): Promise<RevertMealRecordResponse> => ({
        status: 'reverted' as const,
        meal_log: null,
        removed_food_ids: ['food-1'],
        replayed: false,
      }))
      .mockRejectedValueOnce(new Error('network'))
      .mockResolvedValueOnce({
        status: 'reverted' as const,
        meal_log: null,
        removed_food_ids: ['food-1'],
        replayed: false,
      });

    const { result } = renderHook(() =>
      useMealRecordResultState({
        activeOperations: [],
        revertOperation,
      }),
    );

    act(() => {
      result.current.publishRecordResult(recordResponse());
    });

    await act(async () => {
      await result.current.revert();
    });
    expect(revertOperation).toHaveBeenCalledWith('op-1');
    expect(result.current.result).not.toBeNull();
    expect(result.current.result?.operationId).toBe('op-1');
    expect(result.current.revertError).toBeTruthy();
    expect(result.current.isReverting).toBe(false);

    await act(async () => {
      await result.current.revert();
    });
    expect(revertOperation).toHaveBeenCalledTimes(2);
    expect(revertOperation.mock.calls[1]![0]).toBe('op-1');
    expect(result.current.result).toBeNull();
    expect(result.current.revertError).toBeNull();
  });

  it('rates only when full MealLog with row_version is present; blank rating is a no-op', async () => {
    const rateMeal = vi.fn(async (_id: string, _payload: UpdateMealLogPayload) => mealLog({ row_version: 4 }));
    const { result } = renderHook(() =>
      useMealRecordResultState({
        activeOperations: [summary()],
        revertOperation: vi.fn(async () => ({
          status: 'reverted' as const,
          meal_log: null,
          removed_food_ids: [],
          replayed: false,
        })),
        rateMeal,
      }),
    );

    expect(result.current.result?.canRate).toBe(false);
    await act(async () => {
      await result.current.rate(4.5);
    });
    expect(rateMeal).not.toHaveBeenCalled();

    act(() => {
      result.current.publishRecordResult(recordResponse());
    });
    expect(result.current.result?.canRate).toBe(true);

    await act(async () => {
      await result.current.rate(undefined);
    });
    expect(rateMeal).not.toHaveBeenCalled();

    await act(async () => {
      await result.current.rate(4.5);
    });
    expect(rateMeal).toHaveBeenCalledWith('meal-1', {
      expected_row_version: 3,
      food_entry_ratings: [{ id: 'entry-1', rating: 4.5 }],
    });
  });

  it('rates only this-op entries on append and disables rate when append cannot be scoped', async () => {
    const rateMeal = vi.fn(async (_id: string, _payload: UpdateMealLogPayload) => mealLog({ row_version: 5 }));
    const { result } = renderHook(() =>
      useMealRecordResultState({
        activeOperations: [],
        revertOperation: vi.fn(async () => ({
          status: 'reverted' as const,
          meal_log: null,
          removed_food_ids: [],
          replayed: false,
        })),
        rateMeal,
      }),
    );

    const multiEntryMeal = mealLog({
      food_entries: [
        {
          id: 'entry-old',
          food_id: 'food-old',
          food_name: '旧菜',
          servings: 1,
          note: '',
          rating: null,
        },
        {
          id: 'entry-new',
          food_id: 'food-new',
          food_name: '新菜',
          servings: 1,
          note: '',
          rating: null,
        },
      ],
      row_version: 4,
    });

    act(() => {
      result.current.publishRecordResult(
        recordResponse({
          meal_log: multiEntryMeal,
          outcome: 'appended',
          operation: {
            id: 'op-append',
            status: 'applied',
            revertible_until: '2026-07-15T11:15:00.000Z',
            can_revert: true,
            created_entry_ids: ['entry-new'],
          },
        }),
      );
    });

    expect(result.current.result?.canRate).toBe(true);
    expect(result.current.result?.foods.map((food) => food.food_id)).toEqual(['food-new']);

    await act(async () => {
      await result.current.rate(5);
    });
    expect(rateMeal).toHaveBeenCalledWith('meal-1', {
      expected_row_version: 4,
      food_entry_ratings: [{ id: 'entry-new', rating: 5 }],
    });

    act(() => {
      result.current.publishRecordResult(
        recordResponse({
          meal_log: multiEntryMeal,
          outcome: 'appended',
          operation: {
            id: 'op-append-unscoped',
            status: 'applied',
            revertible_until: '2026-07-15T11:15:00.000Z',
            can_revert: true,
          },
        }),
      );
    });
    expect(result.current.result?.canRate).toBe(false);
  });

  it('exposes only ordinary record publish API; cook/plan/AI have no publish methods', () => {
    const { result } = renderHook(() =>
      useMealRecordResultState({
        activeOperations: [],
        revertOperation: vi.fn(async () => ({
          status: 'reverted' as const,
          meal_log: null,
          removed_food_ids: [],
          replayed: false,
        })),
      }),
    );

    expect(typeof result.current.publishRecordResult).toBe('function');
    expect(result.current).not.toHaveProperty('publishCookResult');
    expect(result.current).not.toHaveProperty('publishPlanResult');
    expect(result.current).not.toHaveProperty('publishAiResult');
    expect(result.current).not.toHaveProperty('publishRecipeResult');
  });

  it('navigates view using meal_log_id from immediate or restored result', () => {
    const onViewMeal = vi.fn();
    const { result, rerender } = renderHook(
      ({ activeOperations }) =>
        useMealRecordResultState({
          activeOperations,
          revertOperation: vi.fn(async () => ({
            status: 'reverted' as const,
            meal_log: null,
            removed_food_ids: [],
            replayed: false,
          })),
          onViewMeal,
        }),
      { initialProps: { activeOperations: [] as MealLogRecordOperationSummary[] } },
    );

    act(() => {
      result.current.publishRecordResult(recordResponse());
    });
    act(() => {
      result.current.viewMeal();
    });
    expect(onViewMeal).toHaveBeenCalledWith('meal-1');

    act(() => {
      result.current.dismiss();
    });
    rerender({ activeOperations: [summary({ meal_log_id: 'meal-restored' })] });
    act(() => {
      result.current.viewMeal();
    });
    expect(onViewMeal).toHaveBeenCalledWith('meal-restored');
  });

  it('auto-dismisses immediate result after revertible_until', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-07-15T11:00:00.000Z'));
    const { result } = renderHook(() =>
      useMealRecordResultState({
        activeOperations: [],
        revertOperation: vi.fn(async () => ({}) as never),
      }),
    );

    act(() => {
      result.current.publishRecordResult(
        recordResponse({
          operation: {
            id: 'op-auto',
            status: 'applied',
            revertible_until: '2026-07-15T11:00:05.000Z',
            can_revert: true,
          },
        }),
      );
    });
    expect(result.current.result?.operationId).toBe('op-auto');

    act(() => {
      vi.advanceTimersByTime(5000);
    });
    expect(result.current.result).toBeNull();
  });

  it('disables canRevert after quick rating advances meal row_version or revert receives 409 conflict', async () => {
    const rateMeal = vi.fn(async (_mealLogId: string, _payload: UpdateMealLogPayload) =>
      mealLog({ row_version: 4 }),
    );
    const revertOperation = vi.fn(async () => {
      throw new ApiError({
        status: 409,
        detail: '餐食记录已变化，无法撤销',
        path: '/api/meal-logs/record-operations/op-conflict/revert',
        payload: {
          detail: {
            code: 'meal_record_target_changed',
            message: '餐食记录已变化，无法撤销',
          },
        },
      });
    });

    const { result } = renderHook(() =>
      useMealRecordResultState({
        activeOperations: [],
        revertOperation,
        rateMeal,
      }),
    );

    act(() => {
      result.current.publishRecordResult(recordResponse());
    });
    expect(result.current.result?.canRevert).toBe(true);

    await act(async () => {
      await result.current.rate(5);
    });
    expect(result.current.result?.rowVersion).toBe(4);
    expect(result.current.result?.canRevert).toBe(false);

    // Publish another result and simulate 409 conflict on revert.
    act(() => {
      result.current.publishRecordResult(
        recordResponse({
          operation: {
            id: 'op-conflict',
            status: 'applied',
            revertible_until: new Date(Date.now() + 60 * 60 * 1000).toISOString(),
            can_revert: true,
          },
        }),
      );
    });
    expect(result.current.result?.canRevert).toBe(true);

    await act(async () => {
      await result.current.revert();
    });
    expect(result.current.revertError).toBe('餐食记录已变化，无法撤销');
    expect(result.current.result?.canRevert).toBe(false);
    expect(result.current.result?.revertBlockedReason).toBe('changed');
  });

  it('disables canRevert on restored active summary when revert receives 409 conflict', async () => {
    const revertOperation = vi.fn(async () => {
      throw new ApiError({
        status: 409,
        detail: '关联库存已变化，无法撤销',
        path: '/api/meal-logs/record-operations/op-restored-conflict/revert',
        payload: {
          detail: {
            code: 'operation_modified_after_apply',
            message: '关联库存已变化，无法撤销',
          },
        },
      });
    });

    const { result } = renderHook(() =>
      useMealRecordResultState({
        activeOperations: [
          summary({
            id: 'op-restored-conflict',
            revertible_until: new Date(Date.now() + 60 * 60 * 1000).toISOString(),
            can_revert: true,
          }),
        ],
        revertOperation,
      }),
    );

    expect(result.current.result?.source).toBe('restored');
    expect(result.current.result?.canRevert).toBe(true);

    await act(async () => {
      await result.current.revert();
    });
    expect(result.current.result?.canRevert).toBe(false);
    expect(result.current.result?.revertBlockedReason).toBe('changed');
  });

  it('guards concurrent rating submissions and preserves food covers after rating', async () => {
    let resolveRate = (_meal: MealLog) => {};
    const rateMeal = vi.fn(
      () =>
        new Promise<MealLog>((resolve) => {
          resolveRate = resolve;
        }),
    );
    const { result } = renderHook(() =>
      useMealRecordResultState({
        activeOperations: [],
        foods: [food('food-1', '番茄炒蛋', 'cover-1')],
        revertOperation: vi.fn(async () => ({
          status: 'reverted' as const,
          meal_log: null,
          removed_food_ids: [],
          replayed: false,
        })),
        rateMeal,
      }),
    );

    act(() => {
      result.current.publishRecordResult(recordResponse());
    });
    expect(result.current.result?.foods[0]?.cover?.id).toBe('cover-1');

    let first: Promise<boolean> | undefined;
    act(() => {
      first = result.current.rate(4);
    });
    let secondResult: boolean | undefined;
    await act(async () => {
      secondResult = await result.current.rate(5);
    });
    expect(secondResult).toBe(false);
    expect(rateMeal).toHaveBeenCalledTimes(1);

    await act(async () => {
      resolveRate(
        mealLog({
          row_version: 4,
          food_entries: [
            { id: 'entry-1', food_id: 'food-1', food_name: '番茄炒蛋', servings: 1, note: '', rating: 4 },
          ],
        }),
      );
      await first;
    });

    expect(result.current.isRating).toBe(false);
    expect(result.current.result?.rowVersion).toBe(4);
    expect(result.current.result?.foods[0]?.cover?.id).toBe('cover-1');
  });

  it('clears immediate, dismissed, and blocked state when sessionScopeKey changes or clears', async () => {
    const revertOperation = vi.fn(async () => {
      throw new ApiError({
        status: 409,
        detail: '餐食记录已变化，无法撤销',
        path: '/api/meal-logs/record-operations/op-1/revert',
        payload: { detail: '餐食记录已变化，无法撤销' },
      });
    });

    const { result, rerender } = renderHook(
      ({ scopeKey, activeOperations }: { scopeKey: string | null; activeOperations: MealLogRecordOperationSummary[] }) =>
        useMealRecordResultState({
          activeOperations,
          revertOperation,
          sessionScopeKey: scopeKey,
        }),
      {
        initialProps: {
          scopeKey: 'user-a:family-a' as string | null,
          activeOperations: [] as MealLogRecordOperationSummary[],
        },
      },
    );

    act(() => {
      result.current.publishRecordResult(recordResponse());
    });
    await act(async () => {
      await result.current.revert();
    });
    expect(result.current.result?.operationId).toBe('op-1');
    expect(result.current.result?.canRevert).toBe(false);
    expect(result.current.revertError).toBe('餐食记录已变化，无法撤销');

    // Switching to another user/family wipes immediate result, error, and blocked state.
    rerender({
      scopeKey: 'user-b:family-b',
      activeOperations: [summary({ id: 'op-1', can_revert: true })],
    });
    expect(result.current.revertError).toBeNull();
    expect(result.current.result?.source).toBe('restored');
    expect(result.current.result?.canRevert).toBe(true);

    // Logging out (null scope + empty operations) leaves no residual bar.
    rerender({
      scopeKey: null,
      activeOperations: [],
    });
    expect(result.current.result).toBeNull();
  });

  it('ignores in-flight revert and rate completions after sessionScopeKey changes', async () => {
    let rejectRevertA: ((reason: unknown) => void) | undefined;
    let resolveRateA: ((meal: MealLog) => void) | undefined;
    const revertOperation = vi.fn(
      () =>
        new Promise<RevertMealRecordResponse>((_resolve, reject) => {
          rejectRevertA = reject;
        }),
    );
    const rateMeal = vi.fn(
      () =>
        new Promise<MealLog>((resolve) => {
          resolveRateA = resolve;
        }),
    );

    const { result, rerender } = renderHook(
      ({ scopeKey, activeOperations }: { scopeKey: string | null; activeOperations: MealLogRecordOperationSummary[] }) =>
        useMealRecordResultState({
          activeOperations,
          revertOperation,
          rateMeal,
          sessionScopeKey: scopeKey,
        }),
      {
        initialProps: {
          scopeKey: 'user-a:family-a' as string | null,
          activeOperations: [] as MealLogRecordOperationSummary[],
        },
      },
    );

    // Start in-flight revert in Family A, then switch to Family B before it rejects with 409.
    act(() => {
      result.current.publishRecordResult(recordResponse());
    });
    let revertPromise: Promise<void> | undefined;
    act(() => {
      revertPromise = result.current.revert();
    });
    expect(result.current.isReverting).toBe(true);

    rerender({
      scopeKey: 'user-b:family-b',
      activeOperations: [summary({ id: 'op-1', can_revert: true })],
    });
    expect(result.current.isReverting).toBe(false);

    await act(async () => {
      rejectRevertA?.(
        new ApiError({
          status: 409,
          detail: 'Family A 冲突',
          path: '/api/meal-logs/record-operations/op-1/revert',
          payload: { detail: 'Family A 冲突' },
        }),
      );
      await revertPromise;
    });
    expect(result.current.revertError).toBeNull();
    expect(result.current.result?.canRevert).toBe(true);

    // Start in-flight rate in Family B, switch to Family C, then resolve Family B's rate.
    act(() => {
      result.current.publishRecordResult(recordResponse({ operation: { id: 'op-b', status: 'applied', revertible_until: new Date(Date.now() + 60_000).toISOString(), can_revert: true } }));
    });
    let ratePromise: Promise<boolean> | undefined;
    act(() => {
      ratePromise = result.current.rate(5);
    });
    expect(result.current.isRating).toBe(true);

    rerender({
      scopeKey: 'user-c:family-c',
      activeOperations: [summary({ id: 'op-b', can_revert: true })],
    });
    expect(result.current.isRating).toBe(false);

    let rateReturn: boolean | undefined;
    await act(async () => {
      resolveRateA?.(mealLog({ row_version: 99 }));
      rateReturn = await ratePromise;
    });
    expect(rateReturn).toBe(false);
    expect(result.current.rateError).toBeNull();
    expect(result.current.result?.canRevert).toBe(true);
  });
});
