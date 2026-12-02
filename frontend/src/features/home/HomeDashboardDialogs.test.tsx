// @vitest-environment jsdom

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import type { Food, FoodPlanItem, MealLog, UpdateFoodPlanItemPayload } from '../../api/types';
import { HomeDashboardDialogs } from './HomeDashboardDialogs';
import { useHomeDashboardActions } from './useHomeDashboardActions';
import { useHomeDashboardState } from './useHomeDashboardState';

afterEach(() => {
  vi.restoreAllMocks();
});

const baseFood: Food = {
  id: 'food-1',
  family_id: 'family-1',
  name: '番茄炒蛋',
  type: 'selfMade',
  category: '家常菜',
  flavor_tags: [],
  suitable_meal_types: ['lunch', 'dinner'],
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
  row_version: 1,
  created_at: '2026-07-06T00:00:00Z',
  updated_at: '2026-07-06T00:00:00Z',
};

function makePlanItem(overrides: Partial<FoodPlanItem> = {}): FoodPlanItem {
  return {
    id: 'plan-home-1',
    family_id: 'family-1',
    user_id: 'user-1',
    food_id: baseFood.id,
    food_name: baseFood.name,
    food_type: baseFood.type,
    recipe_id: null,
    recipe_title: '',
    plan_date: '2026-07-10',
    meal_type: 'dinner',
    note: '旧备注',
    status: 'planned',
    row_version: 1,
    created_at: '2026-07-06T00:00:00Z',
    updated_at: '2026-07-06T00:00:00Z',
    ...overrides,
  };
}

function HomePlanHarness(props: {
  item: FoodPlanItem;
  updateFoodPlanItem: (itemId: string, payload: UpdateFoodPlanItemPayload) => Promise<unknown>;
  deleteFoodPlanItem?: (itemId: string, expectedRowVersion: number) => Promise<unknown>;
  completeFoodPlanItem?: (itemId: string, payload: unknown) => Promise<MealLog>;
}) {
  const state = useHomeDashboardState({
    foodPlanWeekRange: { start: '2026-07-06', end: '2026-07-12' },
    businessDateKey: '2026-07-06',
  });
  const activeItem = state.homePlanDetailItemId === props.item.id ? props.item : null;
  const actions = useHomeDashboardActions({
    showNotice: vi.fn(),
    selectedActionGroup: null,
    homePlanDetailItem: activeItem,
    homePlanDetailForm: state.homePlanDetailForm,
    homePlanAddFood: null,
    homePlanAddForm: state.homePlanAddForm,
    disposeExpiredInventory: vi.fn(async () => undefined),
    snoozeInventoryExpiryAlerts: vi.fn(async () => undefined),
    correctInventoryExpiryDate: vi.fn(async () => undefined),
    snoozeStateExpiryAlert: vi.fn(async () => undefined),
    correctStateExpiryDate: vi.fn(async () => undefined),
    setInventoryStateAbsent: vi.fn(async () => undefined),
    refreshInventoryActions: vi.fn(async () => []),
    completeActionGroup: vi.fn(),
    closeActionGroup: vi.fn(),
    setActionDialogBusy: vi.fn(),
    setActionDialogError: vi.fn(),
    setActionDialogConflict: vi.fn(),
    updateFoodPlanItem: props.updateFoodPlanItem,
    deleteFoodPlanItem: props.deleteFoodPlanItem ?? vi.fn(async () => undefined),
    createFoodPlanItem: vi.fn(async () => undefined),
    completeFoodPlanItem: props.completeFoodPlanItem ?? vi.fn(async () => {
      throw new Error('unused');
    }),
    closeHomePlanDetail: state.closeHomePlanDetail,
    closeHomePlanAddDialog: state.closeHomePlanAddDialog,
    setIsHomePlanDetailEditing: state.setIsHomePlanDetailEditing,
    startPlanRecipe: vi.fn(),
    openMealLogEnrichment: vi.fn(),
  });

  return (
    <>
      <button type="button" onClick={() => state.openHomePlanDetail(props.item)}>
        打开计划
      </button>
      <HomeDashboardDialogs
        recipes={[]}
        ingredients={[]}
        homePlanDetailItem={activeItem}
        homePlanDetailFood={baseFood}
        homePlanDetailForm={state.homePlanDetailForm}
        isHomePlanDetailEditing={state.isHomePlanDetailEditing}
        setHomePlanDetailForm={state.setHomePlanDetailForm}
        setIsHomePlanDetailEditing={state.setIsHomePlanDetailEditing}
        resetHomePlanDetailForm={state.resetHomePlanDetailForm}
        submitHomePlanDetail={actions.submitHomePlanDetail}
        startHomePlanDetailCook={actions.startHomePlanDetailCook}
        openHomeMealRecord={vi.fn()}
        deleteHomePlanDetail={actions.deleteHomePlanDetail}
        closeHomePlanDetail={state.closeHomePlanDetail}
        isUpdatingHomePlanDetail={false}
        isCompletingHomePlanDetail={false}
        homeMealEnrichmentMeal={null}
        homeMealEnrichmentMembers={[]}
        foodPlanItems={[props.item]}
        foods={[baseFood]}
        recordMeal={vi.fn()}
        revertMealRecord={vi.fn()}
        onHomeMealEnrichmentMealChanged={vi.fn()}
        closeHomeMealEnrichment={vi.fn()}
        updateMealLog={vi.fn()}
        onInvalidMealEnrichmentSave={vi.fn()}
        isUpdatingMeal={false}
        isHomePlanAddDialogOpen={false}
        homePlanAddFood={null}
        homePlanAddFoodSearch=""
        setHomePlanAddFoodSearch={vi.fn()}
        homePlanAddFoodOptions={[baseFood]}
        selectHomePlanAddFood={vi.fn()}
        setHomePlanAddFoodId={vi.fn()}
        homePlanAddForm={state.homePlanAddForm}
        setHomePlanAddForm={state.setHomePlanAddForm}
        dashboardPlanDays={[]}
        submitHomePlanAdd={actions.submitHomePlanAdd}
        closeHomePlanAddDialog={state.closeHomePlanAddDialog}
        isCreatingFoodPlanItem={false}
        selectedActionGroup={null}
        businessDateKey="2026-07-06"
        actionDialogBusy={false}
        actionDialogError={null}
        actionDialogConflict="none"
        closeActionGroup={vi.fn()}
        disposeSelectedInventoryBatches={vi.fn(async () => undefined)}
        snoozeSelectedInventoryAlerts={vi.fn(async () => undefined)}
        correctSelectedInventoryExpiryDate={vi.fn(async () => undefined)}
        completionSummary={null}
        nextGroupId={null}
        nextGroupLabel={null}
        openNextActionGroup={vi.fn()}
        dismissCompletionSummary={vi.fn()}
        onCompletionSecondaryAction={vi.fn()}
        resolveAssetUrl={(url) => url}
      />
    </>
  );
}

describe('HomeDashboardDialogs food plan OCC refresh sync', () => {
  it('syncs non-editing form after server refresh so clicking edit starts from latest fields', async () => {
    const v1 = makePlanItem({ plan_date: '2026-07-10', meal_type: 'dinner', note: '原备注', row_version: 1 });
    const v2 = makePlanItem({ plan_date: '2026-07-11', meal_type: 'lunch', note: '改成明天午饭', row_version: 2 });
    const updateFoodPlanItem = vi.fn(async () => ({ ...v2, note: '加点葱花', row_version: 3 }));
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    const { rerender } = render(
      <QueryClientProvider client={queryClient}>
        <HomePlanHarness item={v1} updateFoodPlanItem={updateFoodPlanItem} />
      </QueryClientProvider>,
    );

    await userEvent.click(screen.getByRole('button', { name: '打开计划' }));
    expect(screen.getByText('餐食计划详情')).toBeInTheDocument();

    // Server item updates while modal stays in view mode.
    rerender(
      <QueryClientProvider client={queryClient}>
        <HomePlanHarness item={v2} updateFoodPlanItem={updateFoodPlanItem} />
      </QueryClientProvider>,
    );

    await userEvent.click(screen.getByRole('button', { name: '修改' }));
    expect(screen.getByDisplayValue('改成明天午饭')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '午餐' })).toHaveAttribute('aria-pressed', 'true');

    await userEvent.click(screen.getByRole('button', { name: '保存修改' }));
    await waitFor(() => {
      expect(updateFoodPlanItem).toHaveBeenCalledWith(v1.id, {
        plan_date: '2026-07-11',
        meal_type: 'lunch',
        note: '改成明天午饭',
        expected_row_version: 2,
      });
    });
  });

  it('prevents editing stale draft from overwriting concurrent family note update on Home', async () => {
    const v1 = makePlanItem({ meal_type: 'dinner', note: '旧备注', row_version: 1 });
    const v2 = makePlanItem({ meal_type: 'dinner', note: '家人新备注', row_version: 2 });
    const updateFoodPlanItem = vi.fn(async () => ({ ...v2, meal_type: 'lunch', row_version: 3 }));
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    const { rerender } = render(
      <QueryClientProvider client={queryClient}>
        <HomePlanHarness item={v1} updateFoodPlanItem={updateFoodPlanItem} />
      </QueryClientProvider>,
    );

    await userEvent.click(screen.getByRole('button', { name: '打开计划' }));
    await userEvent.click(screen.getByRole('button', { name: '修改' }));
    await userEvent.click(screen.getByRole('button', { name: '午餐' }));

    // Family member updates note to v2 and query refreshes while user is editing v1.
    rerender(
      <QueryClientProvider client={queryClient}>
        <HomePlanHarness item={v2} updateFoodPlanItem={updateFoodPlanItem} />
      </QueryClientProvider>,
    );

    expect(screen.getByRole('status')).toHaveTextContent('这项计划已被家人更新');
    expect(screen.getByRole('status')).toHaveTextContent('家人新备注');
    expect(screen.getByRole('button', { name: '保存修改' })).toBeDisabled();

    // Reload latest, re-apply meal type change, and submit preserving family note.
    await userEvent.click(screen.getByRole('button', { name: '载入最新计划' }));
    expect(screen.getByDisplayValue('家人新备注')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '午餐' }));
    await userEvent.click(screen.getByRole('button', { name: '保存修改' }));

    await waitFor(() => {
      expect(updateFoodPlanItem).toHaveBeenCalledWith(v1.id, {
        plan_date: '2026-07-10',
        meal_type: 'lunch',
        note: '家人新备注',
        expected_row_version: 2,
      });
    });
  });

  it('gates plan completion until meal candidates resolve and supports retry on failure', async () => {
    const deferred: { reject?: (reason: Error) => void; resolveRetry?: (value: never[]) => void } = {};
    const getCandidatesSpy = vi
      .spyOn(api, 'getMealCandidates')
      .mockImplementationOnce(
        () =>
          new Promise((_, reject) => {
            deferred.reject = reject;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            deferred.resolveRetry = resolve;
          }),
      );
    const completeFoodPlanItem = vi.fn(async () => ({
      id: 'meal-done-1',
      family_id: 'family-1',
      date: '2026-07-10',
      meal_type: 'dinner' as const,
      food_entries: [],
      participant_user_ids: [],
      notes: '',
      mood: '',
      photos: [],
      row_version: 1,
      created_at: '2026-07-10T12:00:00Z',
      updated_at: '2026-07-10T12:00:00Z',
    }));
    const item = makePlanItem({ recipe_id: null });
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    render(
      <QueryClientProvider client={queryClient}>
        <HomePlanHarness
          item={item}
          updateFoodPlanItem={vi.fn(async () => undefined)}
          completeFoodPlanItem={completeFoodPlanItem}
        />
      </QueryClientProvider>,
    );

    await userEvent.click(screen.getByRole('button', { name: '打开计划' }));
    expect(screen.getByText('正在核对当天餐次已有记录…')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '记录这餐' })).toBeDisabled();
    expect(completeFoodPlanItem).not.toHaveBeenCalled();

    deferred.reject?.(new Error('候选餐食服务暂不可用'));
    expect(await screen.findByRole('alert')).toHaveTextContent('候选餐食服务暂不可用');
    expect(screen.getByRole('button', { name: '记录这餐' })).toBeDisabled();

    await userEvent.click(screen.getByRole('button', { name: '重试加载候选记录' }));
    // While refetch is in flight, transition back into loading state instead of leaving retry clickable.
    expect(await screen.findByText('正在核对当天餐次已有记录…')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重试加载候选记录' })).toBeNull();
    expect(screen.getByRole('button', { name: '记录这餐' })).toBeDisabled();

    deferred.resolveRetry?.([]);
    await waitFor(() => {
      expect(screen.getByRole('button', { name: '记录这餐' })).toBeEnabled();
    });
    expect(getCandidatesSpy).toHaveBeenCalledTimes(2);

    await userEvent.click(screen.getByRole('button', { name: '记录这餐' }));
    await waitFor(() => {
      expect(completeFoodPlanItem).toHaveBeenCalledWith(item.id, {
        expected_food_plan_item_row_version: 1,
      });
    });
  });
});
