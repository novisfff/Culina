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
  onRevertCook?: () => Promise<void> | void;
} = {}) {
  const onClose = vi.fn();
  const onFinishAndReturn = vi.fn();
  const onViewMeal = vi.fn();
  const onUpdateSession = vi.fn();
  const view = attachRoot();
  act(() => {
    root?.render(
      <RecipeCookFinishDialog
        recipeTitle="番茄炒蛋"
        cookPreview={{ recipe_id: 'r1', preview_items: [], shortages: [] }}
        cookPreviewError={null}
        isCookPreviewLoading={false}
        session={buildSession()}
        isCooking={options.isCooking}
        isRevertingCook={options.isRevertingCook}
        revertError={options.revertError}
        submitDisabled={false}
        statusMessage={options.statusMessage}
        success={options.success}
        onUpdateSession={onUpdateSession}
        onClose={onClose}
        onSubmit={vi.fn()}
        onFinishAndReturn={onFinishAndReturn}
        onViewMeal={onViewMeal}
        onRevertCook={options.onRevertCook}
      />,
    );
  });
  return { onClose, onFinishAndReturn, onUpdateSession, onViewMeal, view };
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

    act(() => view.querySelector<HTMLDivElement>('.workspace-overlay-backdrop')?.click());
    act(() => view.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.click());
    act(() => laterButton?.click());

    expect(onClose).not.toHaveBeenCalled();
  });

  it('has no MealLog opt-out in the finish dialog', () => {
    const { view } = renderDialog();

    expect(view.querySelector('input[type="checkbox"]')).toBeNull();
    expect(view.textContent).not.toMatch(/同步生成餐食记录/);

    // Navigate to meal step and summary via next buttons.
    act(() => findButton(view, '下一步')?.click());
    expect(view.textContent).toContain('完成后会自动记入用餐记录');
    act(() => findButton(view, '下一步')?.click());
    act(() => findButton(view, '下一步')?.click());
    expect(view.textContent).toContain('将生成 1 条餐食记录');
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

    act(() => findButton(view, '下一步')?.click());
    act(() => findButton(view, '下一步')?.click());

    const ratingSlider = view.querySelector<HTMLElement>('[role="slider"][aria-label="满意度"]');
    expect(ratingSlider).not.toBeNull();
    expect(ratingSlider?.getAttribute('aria-valuetext')).toBe('不评分');

    act(() => {
      ratingSlider?.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
    });

    expect(onUpdateSession).toHaveBeenCalledWith({ rating: '0.5' });
  });
});
