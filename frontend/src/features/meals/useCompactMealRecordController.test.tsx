// @vitest-environment jsdom
import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/request';
import type { Food, MealLogCandidate, RecordMealResponse } from '../../api/types';
import {
  buildMealQuickRecordViewProps,
  createInitialCompactMealRecordState,
  useCompactMealRecordController,
} from './useCompactMealRecordController';

const riceFood: Food = {
  id: 'food-rice',
  family_id: 'fam-1',
  name: '米饭',
  type: 'instant',
  category: '主食',
  suitable_meal_types: ['lunch', 'dinner'],
  flavor_tags: [],
  scene_tags: [],
  images: [],
  routine_note: '',
  notes: '',
  scene: '',
  source_name: '',
  purchase_source: '',
  stock_quantity: 2,
  stock_unit: '盒',
  default_unit: '盒',
  default_storage: '常温',
  unit_conversions: [],
  storage_location: '常温',
  expiry_date: null,
  favorite: false,
  row_version: 1,
  created_at: '2026-08-01T00:00:00Z',
  updated_at: '2026-08-01T00:00:00Z',
};

function makeCandidate(overrides: Partial<MealLogCandidate> = {}): MealLogCandidate {
  return {
    meal_log_id: 'meal-1',
    date: '2026-08-30',
    meal_type: 'lunch',
    row_version: 2,
    foods: [{ food_id: 'food-egg', name: '番茄炒蛋', food_type: 'selfMade', cover: null }],
    photo_count: 0,
    created_at: '2026-08-30T04:00:00Z',
    ...overrides,
  };
}

function makeRecordResponse(): RecordMealResponse {
  return {
    outcome: 'created',
    meal_log: {
      id: 'meal-99',
      family_id: 'fam-1',
      date: '2026-08-30',
      meal_type: 'lunch',
      participant_user_ids: [],
      food_entries: [],
      notes: '',
      mood: '',
      photos: [],
      row_version: 1,
      created_at: '2026-08-30T04:00:00Z',
      updated_at: '2026-08-30T04:00:00Z',
    },
    created_foods: [],
    operation: {
      id: 'op-1',
      status: 'applied',
      revertible_until: '2026-08-30T05:00:00Z',
      can_revert: true,
    },
  };
}

describe('useCompactMealRecordController', () => {
  it('loads candidates, respects targetTouchedByUser, and passes meta to onSuccess', async () => {
    const candidate = makeCandidate();
    let resolveLoad!: (items: MealLogCandidate[]) => void;
    const loadMealCandidates = vi.fn(
      () =>
        new Promise<MealLogCandidate[]>((resolve) => {
          resolveLoad = resolve;
        }),
    );
    const response = makeRecordResponse();
    const recordMeal = vi.fn().mockResolvedValue(response);
    const onRecordSuccess = vi.fn();
    const onSuccess = vi.fn();

    const { result } = renderHook(() =>
      useCompactMealRecordController<{ sourceId: string }>({
        recipes: [],
        loadMealCandidates,
        recordMeal,
        onRecordSuccess,
        onSuccess,
      }),
    );

    act(() => {
      result.current.open({
        food: riceFood,
        date: '2026-08-30',
        mealType: 'lunch',
        meta: { sourceId: 'inv-food-1' },
      });
    });

    await waitFor(() => expect(loadMealCandidates).toHaveBeenCalledWith('2026-08-30', 'lunch'));

    // User manually chooses "new meal" before candidates resolve.
    act(() => {
      result.current.changeTarget({ kind: 'new' }, null);
    });

    await act(async () => {
      resolveLoad([candidate]);
    });

    await waitFor(() => {
      expect(result.current.record?.candidateResolution).toEqual({ status: 'ready' });
    });
    expect(result.current.record?.target).toEqual({ kind: 'new' });
    expect(result.current.record?.candidateMode).toBe('single');

    await act(async () => {
      await result.current.submit();
    });

    expect(recordMeal).toHaveBeenCalledOnce();
    expect(result.current.record).toBeNull();
    expect(onRecordSuccess).toHaveBeenCalledWith(response);
    expect(onSuccess).toHaveBeenCalledWith(
      response,
      expect.objectContaining({
        food: riceFood,
        meta: { sourceId: 'inv-food-1' },
      }),
    );
  });

  it('ignores stale candidate responses after changing date or closing', async () => {
    let resolveFirst!: (items: MealLogCandidate[]) => void;
    let resolveSecond!: (items: MealLogCandidate[]) => void;
    const loadMealCandidates = vi
      .fn()
      .mockImplementationOnce(
        () =>
          new Promise<MealLogCandidate[]>((resolve) => {
            resolveFirst = resolve;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise<MealLogCandidate[]>((resolve) => {
            resolveSecond = resolve;
          }),
      );

    const { result } = renderHook(() =>
      useCompactMealRecordController({
        recipes: [],
        loadMealCandidates,
        recordMeal: vi.fn(),
      }),
    );

    act(() => {
      result.current.open({ food: riceFood, date: '2026-08-30', mealType: 'lunch' });
    });
    await waitFor(() => expect(loadMealCandidates).toHaveBeenCalledTimes(1));

    act(() => {
      result.current.changeDate('2026-08-29');
    });
    await waitFor(() => expect(loadMealCandidates).toHaveBeenCalledTimes(2));

    // Late resolution from the previous date must be ignored.
    await act(async () => {
      resolveFirst([makeCandidate({ meal_log_id: 'stale-meal', date: '2026-08-30' })]);
    });
    expect(result.current.record?.date).toBe('2026-08-29');
    expect(result.current.record?.candidates).toEqual([]);

    const freshCandidate = makeCandidate({ meal_log_id: 'fresh-meal', date: '2026-08-29' });
    await act(async () => {
      resolveSecond([freshCandidate]);
    });

    await waitFor(() => {
      expect(result.current.record?.candidates).toEqual([freshCandidate]);
    });
    expect(result.current.record?.target).toEqual({
      kind: 'existing',
      meal_log_id: 'fresh-meal',
      expected_row_version: 2,
    });
  });

  it('recovers from 409 meal_log_stale by refreshing candidates and resetting target', async () => {
    const initialCandidate = makeCandidate({ meal_log_id: 'meal-1', row_version: 1 });
    const refreshedCandidate = makeCandidate({ meal_log_id: 'meal-1', row_version: 5 });
    const loadMealCandidates = vi
      .fn()
      .mockResolvedValueOnce([initialCandidate])
      .mockResolvedValueOnce([refreshedCandidate]);
    const recordMeal = vi.fn().mockRejectedValueOnce(
      new ApiError({
        status: 409,
        detail: 'stale',
        path: '/api/meal-logs/record',
        payload: { detail: { code: 'meal_log_stale', message: 'stale' } },
      }),
    );

    const { result } = renderHook(() =>
      useCompactMealRecordController({
        recipes: [],
        loadMealCandidates,
        recordMeal,
      }),
    );

    act(() => {
      result.current.open({ food: riceFood, date: '2026-08-30', mealType: 'lunch' });
    });
    await waitFor(() => expect(result.current.record?.candidateResolution).toEqual({ status: 'ready' }));

    await act(async () => {
      await result.current.submit();
    });

    expect(loadMealCandidates).toHaveBeenCalledTimes(2);
    expect(result.current.record?.busy).toBe(false);
    expect(result.current.record?.error).toBe('这顿饭刚被家人更新，请重新确认');
    expect(result.current.record?.target).toEqual({
      kind: 'existing',
      meal_log_id: 'meal-1',
      expected_row_version: 5,
    });
  });

  it('rotates clientRequestId on idempotency_key_reused and record_operation_reverted', async () => {
    const recordMeal = vi
      .fn()
      .mockRejectedValueOnce(
        new ApiError({
          status: 409,
          detail: 'reused',
          path: '/api/meal-logs/record',
          payload: { detail: { code: 'idempotency_key_reused' } },
        }),
      )
      .mockRejectedValueOnce(
        new ApiError({
          status: 409,
          detail: 'reverted',
          path: '/api/meal-logs/record',
          payload: { detail: { code: 'record_operation_reverted' } },
        }),
      );

    const { result } = renderHook(() =>
      useCompactMealRecordController({
        recipes: [],
        recordMeal,
      }),
    );

    act(() => {
      result.current.open({ food: riceFood, date: '2026-08-30', mealType: 'lunch' });
    });
    const firstId = result.current.record?.clientRequestId;

    await act(async () => {
      await result.current.submit();
    });
    const secondId = result.current.record?.clientRequestId;
    expect(secondId).not.toBe(firstId);
    expect(result.current.record?.error).toBe('记录内容已变化，请再试一次');

    await act(async () => {
      await result.current.submit();
    });
    const thirdId = result.current.record?.clientRequestId;
    expect(thirdId).not.toBe(secondId);
    expect(result.current.record?.error).toBe('上次记录已撤销，请再试一次');
  });

  it('supports externalCandidates, slotLocked, and builds MealQuickRecordView props consistently', () => {
    const candidate = makeCandidate();
    const initial = createInitialCompactMealRecordState({
      food: riceFood,
      date: '2026-08-30',
      mealType: 'lunch',
      initialResolution: { status: 'ready' },
    });

    const { result } = renderHook(() =>
      useCompactMealRecordController({
        recipes: [],
        recordMeal: vi.fn(),
        slotLocked: true,
        clearOnSuccess: false,
        initialRecord: initial,
        externalCandidates: {
          enabled: true,
          candidates: [candidate],
          resolution: { status: 'ready' },
          refetch: vi.fn().mockResolvedValue([candidate]),
        },
      }),
    );

    act(() => {
      result.current.changeDate('2026-08-29');
      result.current.changeMealType('dinner');
    });
    expect(result.current.record?.date).toBe('2026-08-30');
    expect(result.current.record?.mealType).toBe('lunch');

    const viewProps = buildMealQuickRecordViewProps({
      record: result.current.record!,
      recipes: [],
      dateOptions: ['2026-08-30'],
      overlayRootClassName: 'eat-task-body-overlay-root',
      slotLocked: true,
      onClose: vi.fn(),
      onDateChange: vi.fn(),
      onMealTypeChange: vi.fn(),
      onTargetChange: vi.fn(),
      onSubmit: vi.fn(),
    });
    expect(viewProps.prefilledFood.food_id).toBe('food-rice');
    expect(viewProps.slotLocked).toBe(true);
    expect(viewProps.submitDisabled).toBe(false);
    expect(viewProps.candidates).toEqual([candidate]);
  });

  it('re-derives Mode 2 externalCandidates after syncSlot or food switch on the same ready slot', async () => {
    const candidate = makeCandidate({ meal_log_id: 'meal-same-slot', row_version: 3 });
    const secondFood: Food = { ...riceFood, id: 'food-noodle', name: '阳春面' };
    const initial = createInitialCompactMealRecordState({
      food: riceFood,
      date: '2026-08-30',
      mealType: 'lunch',
      initialResolution: { status: 'ready' },
    });

    const { result } = renderHook(() =>
      useCompactMealRecordController({
        recipes: [],
        recordMeal: vi.fn(),
        slotLocked: true,
        clearOnSuccess: false,
        initialRecord: initial,
        externalCandidates: {
          enabled: true,
          candidates: [candidate],
          resolution: { status: 'ready' },
          refetch: vi.fn().mockResolvedValue([candidate]),
        },
      }),
    );

    await waitFor(() => expect(result.current.record?.candidateMode).toBe('single'));

    // Switching planItem or food on the exact same slot while externalCandidates stays ready
    // must still re-derive candidateMode & target instead of staying stuck on 'none' / 'new'.
    act(() => {
      result.current.syncSlot('2026-08-30', 'lunch');
    });
    await waitFor(() => {
      expect(result.current.record?.candidateMode).toBe('single');
      expect(result.current.record?.target).toEqual({
        kind: 'existing',
        meal_log_id: 'meal-same-slot',
        expected_row_version: 3,
      });
    });

    act(() => {
      result.current.open({ food: secondFood, date: '2026-08-30', mealType: 'lunch' });
    });
    await waitFor(() => {
      expect(result.current.record?.food.id).toBe('food-noodle');
      expect(result.current.record?.candidateMode).toBe('single');
      expect(result.current.record?.target).toEqual({
        kind: 'existing',
        meal_log_id: 'meal-same-slot',
        expected_row_version: 3,
      });
    });
  });

  it('guards slot/target changes while submitting and prevents superseded submit from deadlocking busy state', async () => {
    let rejectFirstSubmit!: (reason: unknown) => void;
    const recordMeal = vi.fn(
      () =>
        new Promise<RecordMealResponse>((_resolve, reject) => {
          rejectFirstSubmit = reject;
        }),
    );

    const { result } = renderHook(() =>
      useCompactMealRecordController({
        recipes: [],
        recordMeal,
      }),
    );

    act(() => {
      result.current.open({ food: riceFood, date: '2026-08-30', mealType: 'lunch' });
    });

    let submitPromise!: Promise<void>;
    act(() => {
      submitPromise = result.current.submit();
    });
    expect(result.current.record?.busy).toBe(true);

    // Slot and target changes must be ignored while submit is in flight.
    act(() => {
      result.current.changeDate('2026-08-29');
      result.current.changeMealType('dinner');
      result.current.changeTarget({ kind: 'existing', meal_log_id: 'meal-x', expected_row_version: 1 }, 'meal-x');
    });
    expect(result.current.record?.date).toBe('2026-08-30');
    expect(result.current.record?.mealType).toBe('lunch');
    expect(result.current.record?.target).toEqual({ kind: 'new' });

    // Superseding via syncSlot clears busy immediately and ignores late rejection from previous generation.
    act(() => {
      result.current.syncSlot('2026-08-31', 'dinner');
    });
    expect(result.current.record?.busy).toBe(false);
    expect(result.current.record?.date).toBe('2026-08-31');

    await act(async () => {
      rejectFirstSubmit(new Error('network failure'));
      await submitPromise;
    });
    expect(result.current.record?.busy).toBe(false);
    expect(result.current.record?.error).toBeNull();
    expect(result.current.record?.date).toBe('2026-08-31');
  });
});
