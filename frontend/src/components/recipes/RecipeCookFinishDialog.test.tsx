// @vitest-environment jsdom

import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { RecipeCookSessionState } from './RecipeWorkspaceModel';
import { RecipeCookFinishDialog } from './RecipeCookFinishDialog';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

function attachRoot() {
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
  return container;
}

function buildSession(): RecipeCookSessionState {
  return {
    currentStepIndex: 0,
    checkedIngredientIds: [],
    completedStepIds: [],
    timers: [],
    activeTimerId: '',
    servings: '2',
    date: '2026-07-07',
    mealType: 'dinner',
    planItemId: null,
    adjustments: '',
    resultNote: '',
    rating: '',
    aiAssistantMessages: [],
  };
}

function findButton(view: HTMLElement, text: string) {
  return Array.from(view.querySelectorAll<HTMLButtonElement>('button')).find((button) =>
    button.textContent?.includes(text),
  );
}

function renderDialog(options: {
  cookPreview?: {
    recipe_id: string;
    preview_items: Array<{
      ingredient_id: string;
      ingredient_name: string;
      requested_quantity: number;
      unit: string;
      quantity_tracking_mode?: 'track_quantity' | 'not_track_quantity';
      deduction_note?: string | null;
      batches: Array<{
        inventory_item_id: string;
        quantity: number;
        unit: string;
        purchase_date: string;
        expiry_date?: string | null;
        storage_location: string;
      }>;
    }>;
    shortages: Array<{
      recipe_ingredient_id?: string | null;
      ingredient_id?: string | null;
      ingredient_name: string;
      required_quantity: number;
      available_quantity: number;
      missing_quantity: number;
      unit: string;
      shortage_type?: 'quantity' | 'presence';
    }>;
  };
  isCooking?: boolean;
  isRevertingCook?: boolean;
  revertError?: string | null;
  statusMessage?: string | null;
  success?: {
    message: string;
    mealLogId: string;
    cookLogId?: string;
    revertibleUntil?: string | null;
    canRevert?: boolean;
  } | null;
  session?: Partial<RecipeCookSessionState>;
  mealCandidates?: Array<{
    meal_log_id: string;
    date: string;
    meal_type: 'breakfast' | 'lunch' | 'dinner' | 'snack';
    foods: Array<{ food_id?: string | null; name: string; quantity?: number; unit?: string }>;
    notes?: string;
    created_at?: string;
  }>;
  mealTarget?: { kind: 'new' } | { kind: 'existing'; meal_log_id: string; expected_row_version: number };
  onRevertCook?: () => Promise<void> | void;
} = {}) {
  const onClose = vi.fn();
  const onFinishAndReturn = vi.fn();
  const onViewMeal = vi.fn();
  const onUpdateSession = vi.fn();
  const onSubmit = vi.fn();
  const onSelectMealTarget = vi.fn();
  const view = attachRoot();
  act(() => {
    root?.render(
      <RecipeCookFinishDialog
        recipeTitle="番茄炒蛋"
        cookPreview={options.cookPreview ?? { recipe_id: 'r1', preview_items: [], shortages: [] }}
        cookPreviewError={null}
        isCookPreviewLoading={false}
        session={{ ...buildSession(), ...options.session }}
        isCooking={options.isCooking}
        isRevertingCook={options.isRevertingCook}
        revertError={options.revertError}
        submitDisabled={false}
        statusMessage={options.statusMessage}
        success={options.success}
        candidates={options.mealCandidates as any}
        target={options.mealTarget}
        onTargetChange={onSelectMealTarget}
        onUpdateSession={onUpdateSession}
        onClose={onClose}
        onSubmit={onSubmit}
        onFinishAndReturn={onFinishAndReturn}
        onViewMeal={onViewMeal}
        onRevertCook={options.onRevertCook}
      />,
    );
  });
  return { onClose, onFinishAndReturn, onSelectMealTarget, onSubmit, onUpdateSession, onViewMeal, view };
}

describe('RecipeCookFinishDialog', () => {
  it('uses the shared recipe overlay frame and closes when idle', () => {
    const { onClose, view } = renderDialog();

    expect(view.querySelector('.workspace-overlay-root.recipe-workspace-overlay-root')).not.toBeNull();
    expect(view.querySelector('.recipe-cook-finish-modal')).not.toBeNull();
    expect(view.querySelector('.workspace-overlay-footer .recipe-cook-finish-actions')).not.toBeNull();
    expect(view.textContent).toContain('完成烹饪：番茄炒蛋');

    act(() => view.querySelector<HTMLDivElement>('.workspace-overlay-backdrop')?.click());
    act(() => view.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.click());
    act(() => findButton(view, '稍后处理')?.click());

    expect(onClose).toHaveBeenCalledTimes(3);
  });

  it('keeps the dialog open while cooking is being submitted', () => {
    const { onClose, view } = renderDialog({ isCooking: true });
    const laterButton = findButton(view, '稍后处理');

    expect(laterButton?.disabled).toBe(true);
    expect(view.querySelector('.recipe-cook-finish-modal')?.getAttribute('data-workspace-overlay-busy')).toBe('true');

    act(() => view.querySelector<HTMLDivElement>('.workspace-overlay-backdrop')?.click());
    act(() => view.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.click());
    act(() => laterButton?.click());
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    });

    expect(onClose).not.toHaveBeenCalled();
  });

  it('uses a streamlined 2-step flow with truthful meal record copy and no MealLog opt-out', () => {
    const { view } = renderDialog();

    expect(view.querySelector('input[type="checkbox"]')).toBeNull();
    expect(view.textContent).not.toMatch(/同步生成餐食记录/);
    expect(view.querySelectorAll('.recipe-cook-finish-step')).toHaveLength(2);
    expect(view.textContent).toContain('完成后会自动记入用餐记录');
    expect(view.textContent).toContain('将新建 1 条餐食记录');
    expect(findButton(view, '确认完成')).toBeDefined();
    expect(findButton(view, '补充反馈')).toBeDefined();
  });

  it('displays merge copy truthfully when merging into an existing meal log candidate', () => {
    const { view } = renderDialog({
      mealCandidates: [
        {
          meal_log_id: 'meal-existing-1',
          date: '2026-07-07',
          meal_type: 'dinner',
          foods: [{ food_id: 'food-rice', name: '白米饭', quantity: 1, unit: '碗' }],
          notes: '',
          created_at: '2026-07-07T18:00:00Z',
        },
      ],
      mealTarget: { kind: 'existing', meal_log_id: 'meal-existing-1', expected_row_version: 1 },
    });

    expect(view.textContent).toContain('将合并至已有餐食记录');
    expect(view.textContent).toContain('白米饭');
    expect(view.textContent).not.toContain('将新建 1 条餐食记录');
  });

  it('shows inline alert validation and blocks submit when servings is empty or non-positive', () => {
    const { onSubmit, view } = renderDialog({ session: { servings: '0' } });

    act(() => {
      findButton(view, '确认完成')?.click();
    });

    expect(onSubmit).not.toHaveBeenCalled();
    expect(view.querySelector('[role="alert"]')?.textContent).toContain('本次份量需大于 0');
  });

  it('renders success actions for exact meal navigation', () => {
    const { onFinishAndReturn, onViewMeal, view } = renderDialog({
      success: {
        message: '已更新库存，并把番茄炒蛋记到今天的晚餐。',
        mealLogId: 'meal-1',
      },
    });

    expect(view.textContent).toContain('烹饪完成');
    expect(view.textContent).toContain('已更新库存，并把番茄炒蛋记到今天的晚餐。');
    act(() => findButton(view, '查看这餐')?.click());
    expect(onViewMeal).toHaveBeenCalledTimes(1);
    act(() => findButton(view, '完成并返回')?.click());
    expect(onFinishAndReturn).toHaveBeenCalledTimes(1);
  });

  it('renders revert action in success modal when revertible and disables actions while reverting', () => {
    const onRevertCook = vi.fn();
    const futureDeadline = new Date(Date.now() + 10 * 60 * 1000).toISOString();
    const { view } = renderDialog({
      success: {
        message: '已更新库存，并把番茄炒蛋记到今天的晚餐。',
        mealLogId: 'meal-1',
        cookLogId: 'cook-1',
        revertibleUntil: futureDeadline,
        canRevert: true,
      },
      onRevertCook,
    });

    const revertButton = findButton(view, '撤销本次做菜');
    expect(revertButton).not.toBeUndefined();
    act(() => revertButton?.click());
    expect(onRevertCook).toHaveBeenCalledTimes(1);

    act(() => root?.unmount());
    container?.remove();
    const pendingRender = renderDialog({
      isRevertingCook: true,
      revertError: '关联库存已被后续变更，无法撤销。',
      success: {
        message: '已更新库存，并把番茄炒蛋记到今天的晚餐。',
        mealLogId: 'meal-1',
        cookLogId: 'cook-1',
        revertibleUntil: futureDeadline,
        canRevert: true,
      },
      onRevertCook,
    });

    expect(findButton(pendingRender.view, '正在撤销…')?.disabled).toBe(true);
    expect(findButton(pendingRender.view, '查看这餐')?.disabled).toBe(true);
    expect(findButton(pendingRender.view, '完成并返回')?.disabled).toBe(true);
    expect(pendingRender.view.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.disabled).toBe(true);
    const alertEl = pendingRender.view.querySelector('[role="alert"]');
    expect(alertEl?.textContent).toContain('关联库存已被后续变更');
    expect(alertEl?.closest('[role="status"]')).toBeNull();

    // Missing or invalid revertibleUntil must fail closed (hide revert button).
    act(() => root?.unmount());
    container?.remove();
    const noDeadlineRender = renderDialog({
      success: {
        message: '已完成',
        mealLogId: 'meal-2',
        cookLogId: 'cook-2',
        revertibleUntil: null,
        canRevert: true,
      },
      onRevertCook,
    });
    expect(findButton(noDeadlineRender.view, '撤销本次做菜')).toBeUndefined();
  });

  it('announces incomplete status messages live', () => {
    const { view } = renderDialog({ statusMessage: '完成记录不完整，请重试' });
    const status = view.querySelector('[role="status"]');
    expect(status?.textContent).toContain('完成记录不完整，请重试');
  });

  it('uses the shared sliding star rating for optional satisfaction feedback', () => {
    const { onUpdateSession, view } = renderDialog();

    act(() => findButton(view, '补充反馈')?.click());

    const ratingSlider = view.querySelector<HTMLElement>('[role="slider"][aria-label="满意度"]');
    expect(ratingSlider).not.toBeNull();
    expect(ratingSlider?.getAttribute('aria-valuetext')).toBe('不评分');

    act(() => {
      ratingSlider?.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
    });

    expect(onUpdateSession).toHaveBeenCalledWith({ rating: '0.5' });
  });

  it('excludes not_track_quantity items from deduction counts and hides scaled placeholder quantities', () => {
    const { view } = renderDialog({
      cookPreview: {
        recipe_id: 'r1',
        preview_items: [
          {
            ingredient_id: 'ing-tofu',
            ingredient_name: '老豆腐',
            requested_quantity: 1,
            unit: '盒',
            quantity_tracking_mode: 'track_quantity',
            deduction_note: null,
            batches: [
              {
                inventory_item_id: 'inv-tofu-1',
                quantity: 1,
                unit: '盒',
                purchase_date: '2026-07-06',
                expiry_date: '2026-07-10',
                storage_location: '冷藏',
              },
            ],
          },
          {
            ingredient_id: 'ing-light-soy',
            ingredient_name: '生抽',
            requested_quantity: 0.67,
            unit: '瓶',
            quantity_tracking_mode: 'not_track_quantity',
            deduction_note: '仅确认有库存，未扣减数量',
            batches: [],
          },
          {
            ingredient_id: 'ing-dark-soy',
            ingredient_name: '老抽',
            requested_quantity: 0.67,
            unit: '瓶',
            quantity_tracking_mode: 'not_track_quantity',
            deduction_note: '仅确认有库存，未扣减数量',
            batches: [],
          },
        ],
        shortages: [],
      },
    });

    expect(view.textContent).toContain('扣减 1 项');
    expect(view.textContent).toContain('库存充足');
    expect(view.querySelectorAll('.recipe-cook-preview-row')).toHaveLength(1);
    expect(view.textContent).toContain('老豆腐');
    expect(view.textContent).toContain('-1 盒');
    expect(view.textContent).toContain('常备调料 · 不扣减库存');
    expect(view.textContent).toContain('2 项在库');
    expect(view.textContent).toContain('生抽');
    expect(view.textContent).toContain('老抽');
    expect(view.textContent).not.toContain('0.67 瓶');

    act(() => root?.unmount());
    container?.remove();
    const presenceOnlyView = renderDialog({
      cookPreview: {
        recipe_id: 'r1',
        preview_items: [
          {
            ingredient_id: 'ing-pepper',
            ingredient_name: '白胡椒粉',
            requested_quantity: 0.67,
            unit: '瓶',
            quantity_tracking_mode: 'not_track_quantity',
            deduction_note: '仅确认有库存，未扣减数量',
            batches: [],
          },
        ],
        shortages: [],
      },
    }).view;

    expect(presenceOnlyView.textContent).toContain('本次不扣减');
    expect(presenceOnlyView.textContent).toContain('本次无需扣减数量');
    expect(presenceOnlyView.textContent).toContain('1 项在库');
    expect(presenceOnlyView.textContent).not.toContain('扣减 1 项');
    expect(presenceOnlyView.textContent).not.toContain('0.67 瓶');
  });

  it('groups shortages into one calm warning card with per-item badges and shared rule copy', () => {
    const { view } = renderDialog({
      cookPreview: {
        recipe_id: 'r1',
        preview_items: [
          {
            ingredient_id: 'ing-egg',
            ingredient_name: '鸡蛋',
            requested_quantity: 2,
            unit: '个',
            quantity_tracking_mode: 'track_quantity',
            deduction_note: null,
            batches: [
              {
                inventory_item_id: 'inv-egg-1',
                quantity: 2,
                unit: '个',
                purchase_date: '2026-07-05',
                expiry_date: '2026-07-12',
                storage_location: '冷藏',
              },
            ],
          },
        ],
        shortages: [
          {
            ingredient_id: 'ing-tofu',
            ingredient_name: '老豆腐',
            required_quantity: 400,
            available_quantity: 66.67,
            missing_quantity: 333.33,
            unit: 'g',
            shortage_type: 'quantity',
          },
          {
            ingredient_id: 'ing-woodear',
            ingredient_name: '木耳',
            required_quantity: 6.67,
            available_quantity: 0,
            missing_quantity: 6.67,
            unit: 'g',
            shortage_type: 'quantity',
          },
          {
            ingredient_id: 'ing-peppercorn',
            ingredient_name: '花椒',
            required_quantity: 1,
            available_quantity: 0,
            missing_quantity: 1,
            unit: '瓶',
            shortage_type: 'presence',
          },
        ],
      },
    });

    expect(view.querySelector('.recipe-cook-finish-groups.has-shortages')).not.toBeNull();
    expect(view.querySelectorAll('.alert-card')).toHaveLength(0);
    expect(view.querySelectorAll('.recipe-cook-finish-group-shortages')).toHaveLength(1);
    expect(view.querySelectorAll('.recipe-cook-shortage-row')).toHaveLength(3);
    expect(view.textContent).toContain('3 项不足');
    expect(view.textContent).toContain('缺少食材提醒');
    expect(view.textContent?.match(/不影响完成烹饪/g)).toHaveLength(1);
    expect(view.textContent).toContain('现有 66.67 g，先扣现有库存');
    expect(view.textContent).toContain('缺 333.33 g');
    expect(view.textContent).toContain('暂无可用库存，本次跳过不扣');
    expect(view.textContent).toContain('缺 6.67 g');
    expect(view.textContent).toContain('家里暂无可用库存，本次跳过不扣');
    expect(view.textContent).toContain('需补充');
  });
});
