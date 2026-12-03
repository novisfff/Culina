// @vitest-environment jsdom

import { act, useEffect } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { CompleteFoodPlanItemPayload, Food, FoodPlanItem, MealLog } from '../../api/types';
import type { FoodPlanNavigationRequest } from '../../app/useAppGlobalSearchNavigation';
import { useFoodPlanState } from './useFoodPlanState';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

type PlanState = ReturnType<typeof useFoodPlanState>;

const planFood: Food = {
  id: 'food-1',
  family_id: 'family-1',
  name: '番茄炒蛋',
  type: 'selfMade',
  category: '家常',
  flavor_tags: [],
  scene_tags: [],
  suitable_meal_types: ['dinner'],
  source_name: '',
  purchase_source: '',
  scene: '',
  images: [],
  notes: '',
  routine_note: '',
  price: null,
  rating: null,
  repurchase: null,
  expiry_date: null,
  stock_quantity: null,
  stock_unit: '',
  storage_location: '',
  favorite: false,
  recipe_id: null,
  row_version: 1,
  created_at: '2026-06-01T00:00:00.000Z',
  updated_at: '2026-06-01T00:00:00.000Z',
};

const planItem: FoodPlanItem = {
  id: 'plan-1',
  family_id: 'family-1',
  user_id: 'user-1',
  food_id: planFood.id,
  food_name: planFood.name,
  food_type: planFood.type,
  recipe_id: null,
  recipe_title: '',
  plan_date: '2026-07-15',
  meal_type: 'dinner',
  note: '',
  status: 'planned',
  row_version: 3,
  created_at: '2026-06-01T00:00:00.000Z',
  updated_at: '2026-06-01T00:00:00.000Z',
};

type PlanStateInput = Parameters<typeof useFoodPlanState>[0];

function makeCreatedMeal(overrides: Partial<MealLog> = {}): MealLog {
  return {
    id: 'meal-1',
    family_id: 'family-1',
    date: '2026-07-15',
    meal_type: 'dinner',
    food_entries: [],
    participant_user_ids: [],
    notes: '',
    mood: '',
    photos: [],
    row_version: 1,
    created_at: '2026-07-15T00:00:00.000Z',
    updated_at: '2026-07-15T00:00:00.000Z',
    ...overrides,
  };
}

function buildPlanStateInput(overrides: Partial<PlanStateInput> = {}): PlanStateInput {
  return {
    foods: [planFood],
    foodPlanItems: [planItem],
    foodPlanWeekRange: { start: '2026-07-13', end: '2026-07-19' },
    navigationRequest: null,
    onNavigateToWeek: vi.fn(),
    showNotice: vi.fn(),
    setFeedback: vi.fn(),
    getDefaultMealType: vi.fn(() => 'dinner' as const),
    createFoodPlanItem: vi.fn(async () => planItem),
    updateFoodPlanItem: vi.fn(async () => planItem),
    deleteFoodPlanItem: vi.fn(async () => undefined),
    completeFoodPlanItem: vi.fn(async () => makeCreatedMeal()),
    onStartRecipe: vi.fn(),
    ...overrides,
  };
}

function Harness({
  input,
  onState,
}: {
  input: PlanStateInput;
  onState: (state: PlanState) => void;
}) {
  const state = useFoodPlanState(input);
  useEffect(() => {
    onState(state);
  });
  return (
    <div>
      <span data-testid="detail">{state.activePlanDetailItem?.id ?? ''}</span>
    </div>
  );
}

let latestPlanState: PlanState | null = null;

function renderPlanState(overrides: Partial<PlanStateInput> = {}) {
  const input = buildPlanStateInput(overrides);
  act(() => {
    root?.render(
      <Harness
        input={input}
        onState={(state) => {
          latestPlanState = state;
        }}
      />,
    );
  });
  return latestPlanState;
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date('2026-07-17T12:00:00.000Z'));
  latestPlanState = null;
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => {
    root?.unmount();
  });
  root = null;
  container?.remove();
  container = null;
  latestPlanState = null;
  vi.useRealTimers();
});

describe('useFoodPlanState navigation', () => {
  it('uses the dialog date window instead of the currently displayed menu week', () => {
    const state = renderPlanState()!;

    expect(state.planDateOptions).toEqual([
      '2026-07-16',
      '2026-07-17',
      '2026-07-18',
      '2026-07-19',
      '2026-07-20',
      '2026-07-21',
      '2026-07-22',
    ]);
  });

  it('defaults the general add action to today when the displayed week is different', () => {
    let state = renderPlanState({
      foodPlanWeekRange: { start: '2026-07-20', end: '2026-07-26' },
    })!;

    act(() => state.openPlanDialog());
    state = latestPlanState!;

    expect(state.planForm.planDate).toBe('2026-07-17');
  });

  it('opens the existing plan dialog with Pad date and meal defaults', () => {
    let state = renderPlanState()!;

    act(() => {
      (state.openPlanDialog as unknown as (
        food: Food | undefined,
        defaults: { planDate: string; mealType: 'lunch' },
      ) => void)(undefined, { planDate: '2026-07-18', mealType: 'lunch' });
    });
    state = latestPlanState!;

    expect(state.isPlanDialogOpen).toBe(true);
    expect(state.planForm.planDate).toBe('2026-07-18');
    expect(state.planForm.mealType).toBe('lunch');
  });

  it('preserves explicit next-week plan dates when opening from a switched week view', () => {
    let state = renderPlanState({
      foodPlanWeekRange: { start: '2026-07-20', end: '2026-07-26' },
    })!;

    act(() => {
      state.openPlanDialog(undefined, { planDate: '2026-07-25', mealType: 'dinner' });
    });
    state = latestPlanState!;

    expect(state.isPlanDialogOpen).toBe(true);
    expect(state.planForm.planDate).toBe('2026-07-25');
    expect(state.planForm.mealType).toBe('dinner');
  });

  it('handles week navigation without opening plan detail', () => {
    const onNavigateToWeek = vi.fn();
    let state = renderPlanState({
      navigationRequest: { target: 'week', planDate: '2026-07-15', requestId: 9 },
      onNavigateToWeek,
    });
    expect(onNavigateToWeek).toHaveBeenCalledWith('2026-07-15');
    state = latestPlanState!;
    expect(state.activePlanDetailItem).toBeNull();
  });

  it('still opens the exact item for target item navigation', () => {
    const onNavigateToWeek = vi.fn();
    let state = renderPlanState({
      navigationRequest: {
        target: 'item',
        itemId: planItem.id,
        planDate: '2026-07-15',
        requestId: 3,
      },
      onNavigateToWeek,
    });
    state = latestPlanState!;
    expect(state.activePlanDetailItem?.id).toBe(planItem.id);
    expect(onNavigateToWeek).not.toHaveBeenCalled();
  });

  it('handles the same requestId once and accepts a later week request', () => {
    const onNavigateToWeek = vi.fn();
    const firstRequest: FoodPlanNavigationRequest = {
      target: 'week',
      planDate: '2026-07-15',
      requestId: 4,
    };
    renderPlanState({
      navigationRequest: firstRequest,
      onNavigateToWeek,
    });
    expect(onNavigateToWeek).toHaveBeenCalledTimes(1);

    renderPlanState({
      navigationRequest: firstRequest,
      onNavigateToWeek,
    });
    expect(onNavigateToWeek).toHaveBeenCalledTimes(1);

    renderPlanState({
      navigationRequest: {
        target: 'week',
        planDate: '2026-07-16',
        requestId: 5,
      },
      onNavigateToWeek,
    });
    expect(onNavigateToWeek).toHaveBeenCalledTimes(2);
    expect(onNavigateToWeek).toHaveBeenLastCalledWith('2026-07-16');
  });
});

describe('useFoodPlanState completion', () => {
  it('completes non-recipe plan items via completeFoodPlanItem with base timestamp', async () => {
    const createdMeal = makeCreatedMeal({ id: 'meal-created' });
    const completeFoodPlanItem = vi.fn(async (_itemId: string, _payload: CompleteFoodPlanItemPayload) => createdMeal);
    const onMealRecorded = vi.fn();
    const publishRecordResult = vi.fn();
    const state = renderPlanState({
      completeFoodPlanItem,
      onMealRecorded,
      publishRecordResult,
    })!;

    await act(async () => {
      await state.completePlanItem(planItem);
    });

    expect(completeFoodPlanItem).toHaveBeenCalledWith(planItem.id, {
      expected_food_plan_item_row_version: planItem.row_version,
    });
    expect(onMealRecorded).toHaveBeenCalledWith(createdMeal, planItem);
    expect(publishRecordResult).not.toHaveBeenCalled();
  });

  it('passes selected candidate target to completeFoodPlanItem and never publishes undo', async () => {
    const createdMeal = makeCreatedMeal({ id: 'meal-append' });
    const completeFoodPlanItem = vi.fn(async () => createdMeal);
    const publishRecordResult = vi.fn();
    const onMealRecorded = vi.fn();
    const state = renderPlanState({
      completeFoodPlanItem,
      onMealRecorded,
      publishRecordResult,
    })!;

    await act(async () => {
      await state.completePlanItem(planItem, {
        target_meal_log_id: 'meal-existing',
        expected_meal_log_row_version: 3,
      });
    });

    expect(completeFoodPlanItem).toHaveBeenCalledWith(planItem.id, {
      expected_food_plan_item_row_version: planItem.row_version,
      target_meal_log_id: 'meal-existing',
      expected_meal_log_row_version: 3,
    });
    expect(onMealRecorded).toHaveBeenCalledWith(createdMeal, planItem);
    expect(publishRecordResult).not.toHaveBeenCalled();
  });

  it('treats replayed stored MealLog as success', async () => {
    const replayedMeal = makeCreatedMeal({ id: 'meal-replayed' });
    const completeFoodPlanItem = vi.fn(async () => replayedMeal);
    const onMealRecorded = vi.fn();
    const state = renderPlanState({
      completeFoodPlanItem,
      onMealRecorded,
    })!;

    await act(async () => {
      await state.completePlanItem(planItem);
    });

    expect(onMealRecorded).toHaveBeenCalledWith(replayedMeal, planItem);
  });

  it('starts recipe cook for recipe plan items without completeFoodPlanItem', async () => {
    const recipeItem: FoodPlanItem = { ...planItem, id: 'plan-recipe', recipe_id: 'recipe-1' };
    const completeFoodPlanItem = vi.fn();
    const onStartRecipe = vi.fn();
    const state = renderPlanState({
      foodPlanItems: [recipeItem],
      completeFoodPlanItem,
      onStartRecipe,
    })!;

    await act(async () => {
      await state.completePlanItem(recipeItem);
    });

    expect(onStartRecipe).toHaveBeenCalledWith('recipe-1', 'plan-recipe');
    expect(completeFoodPlanItem).not.toHaveBeenCalled();
  });

  it('forwards expected_row_version when updating and deleting a plan detail item', async () => {
    const updateFoodPlanItem = vi.fn(async () => ({ ...planItem, row_version: 4 }));
    const deleteFoodPlanItem = vi.fn(async () => undefined);
    renderPlanState({
      updateFoodPlanItem,
      deleteFoodPlanItem,
    });

    act(() => {
      latestPlanState!.openPlanDetail(planItem);
    });
    act(() => {
      latestPlanState!.setPlanDetailForm({
        planDate: '2026-07-18',
        mealType: 'lunch',
        note: '  少放盐  ',
        baseRowVersion: planItem.row_version,
      });
    });

    await act(async () => {
      await latestPlanState!.submitPlanDetail({
        preventDefault: vi.fn(),
      } as unknown as Parameters<PlanState['submitPlanDetail']>[0]);
    });

    expect(updateFoodPlanItem).toHaveBeenCalledWith(planItem.id, {
      plan_date: '2026-07-18',
      meal_type: 'lunch',
      note: '少放盐',
      expected_row_version: 3,
    });

    await act(async () => {
      await latestPlanState!.deletePlanDetail(planItem);
    });

    expect(deleteFoodPlanItem).toHaveBeenCalledWith(planItem.id, 3);
  });

  it('syncs non-editing detail form on server refresh before entering edit mode', async () => {
    const updateFoodPlanItem = vi.fn(async () => ({ ...planItem, row_version: 5 }));
    const v1: FoodPlanItem = { ...planItem, plan_date: '2026-07-18', meal_type: 'dinner', note: '原备注', row_version: 1 };
    const v2: FoodPlanItem = { ...v1, plan_date: '2026-07-19', meal_type: 'lunch', note: '改成明天午饭', row_version: 2 };
    renderPlanState({ foodPlanItems: [v1], updateFoodPlanItem });

    act(() => {
      latestPlanState!.openPlanDetail(v1);
    });
    expect(latestPlanState!.planDetailForm).toMatchObject({
      planDate: '2026-07-18',
      mealType: 'dinner',
      note: '原备注',
      baseRowVersion: 1,
    });

    // Server item refreshes while modal is open in view mode (isEditing === false).
    renderPlanState({ foodPlanItems: [v2], updateFoodPlanItem });
    act(() => {
      latestPlanState!.setIsPlanDetailEditing(true);
    });
    expect(latestPlanState!.planDetailForm).toEqual({
      planDate: '2026-07-19',
      mealType: 'lunch',
      note: '改成明天午饭',
      baseRowVersion: 2,
    });
  });

  it('keeps draft baseRowVersion pinned during concurrent refresh so sibling note edits are preserved', async () => {
    const updateFoodPlanItem = vi.fn(async () => ({ ...planItem, row_version: 3 }));
    const v1: FoodPlanItem = { ...planItem, plan_date: '2026-07-18', meal_type: 'dinner', note: '旧备注', row_version: 1 };
    const v2: FoodPlanItem = { ...v1, note: '家人新备注', row_version: 2 };
    renderPlanState({ foodPlanItems: [v1], updateFoodPlanItem });

    act(() => {
      latestPlanState!.openPlanDetail(v1);
    });
    act(() => {
      latestPlanState!.setIsPlanDetailEditing(true);
    });
    act(() => {
      latestPlanState!.setPlanDetailForm({
        ...latestPlanState!.planDetailForm,
        mealType: 'lunch',
      });
    });

    // Family member saves a new note (v2) and React Query refreshes foodPlanItems while editing.
    renderPlanState({ foodPlanItems: [v2], updateFoodPlanItem });

    // Submitting without reloading MUST still send baseRowVersion=1 (not 2), preventing silent clobber.
    await act(async () => {
      await latestPlanState!.submitPlanDetail({
        preventDefault: vi.fn(),
      } as unknown as Parameters<PlanState['submitPlanDetail']>[0]);
    });
    expect(updateFoodPlanItem).toHaveBeenLastCalledWith(v1.id, {
      plan_date: '2026-07-18',
      meal_type: 'lunch',
      note: '旧备注',
      expected_row_version: 1,
    });

    // After reloading latest into edit mode and re-applying mealType='lunch', the family note is preserved at v2.
    act(() => {
      latestPlanState!.setIsPlanDetailEditing(true);
      latestPlanState!.reloadPlanDetailForm();
    });
    expect(latestPlanState!.planDetailForm).toEqual({
      planDate: '2026-07-18',
      mealType: 'dinner',
      note: '家人新备注',
      baseRowVersion: 2,
    });
    act(() => {
      latestPlanState!.setPlanDetailForm({
        ...latestPlanState!.planDetailForm,
        mealType: 'lunch',
      });
    });
    await act(async () => {
      await latestPlanState!.submitPlanDetail({
        preventDefault: vi.fn(),
      } as unknown as Parameters<PlanState['submitPlanDetail']>[0]);
    });
    expect(updateFoodPlanItem).toHaveBeenLastCalledWith(v1.id, {
      plan_date: '2026-07-18',
      meal_type: 'lunch',
      note: '家人新备注',
      expected_row_version: 2,
    });
  });
});
