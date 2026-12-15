// @vitest-environment jsdom

import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Food, FoodPlanItem, Recipe } from '../../api/types';
import { FoodPlanDetailModal } from './FoodPlanDetailModal';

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

function buildPlanItem(): FoodPlanItem {
  return {
    id: 'plan-1',
    family_id: 'family-1',
    user_id: 'user-1',
    food_id: 'food-1',
    food_name: '番茄炒蛋',
    food_type: 'selfMade',
    recipe_id: null,
    recipe_title: '',
    plan_date: '2026-07-07',
    meal_type: 'dinner',
    note: '',
    status: 'planned',
    row_version: 1,
    created_at: '2026-07-07T00:00:00Z',
    updated_at: '2026-07-07T00:00:00Z',
  };
}

function buildFood(): Food {
  return {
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
    created_at: '2026-07-07T00:00:00Z',
    updated_at: '2026-07-07T00:00:00Z',
  };
}

function findButton(view: HTMLElement, text: string) {
  return Array.from(view.querySelectorAll<HTMLButtonElement>('button')).find((button) =>
    button.textContent?.includes(text),
  );
}

function renderModal(options: {
  food?: Food | null;
  recipes?: Recipe[];
  item?: FoodPlanItem;
  form?: { planDate: string; mealType: 'breakfast' | 'lunch' | 'dinner' | 'snack'; note: string; baseRowVersion: number };
  isCompleting?: boolean;
  isEditing?: boolean;
  isUpdatingPlan?: boolean;
  includeRecordEaten?: boolean;
  onDelete?: ReturnType<typeof vi.fn>;
} = {}) {
  const item = options.item ?? buildPlanItem();
  const onClose = vi.fn();
  const onComplete = vi.fn();
  const onRecordEaten = vi.fn();
  const onOpenMealRecord = vi.fn();
  const onReloadLatest = vi.fn();
  const onDelete = options.onDelete ?? vi.fn();
  const view = attachRoot();
  act(() => {
    root?.render(
      <FoodPlanDetailModal
        item={item}
        food={options.food === undefined ? null : options.food}
        recipes={options.recipes ?? []}
        form={options.form ?? { planDate: '2026-07-07', mealType: 'dinner', note: '', baseRowVersion: item.row_version }}
        isEditing={Boolean(options.isEditing)}
        isUpdatingPlan={options.isUpdatingPlan}
        isCompleting={options.isCompleting}
        onClose={onClose}
        onChangeForm={vi.fn()}
        onEditingChange={vi.fn()}
        onResetEdit={vi.fn()}
        onReloadLatest={onReloadLatest}
        onSubmit={vi.fn()}
        onComplete={onComplete}
        onRecordEaten={options.includeRecordEaten === false ? undefined : onRecordEaten}
        onOpenMealRecord={onOpenMealRecord}
        onDelete={onDelete}
        resolveAssetUrl={() => ''}
        overlayRootClassName="food-workspace-overlay-root"
      />,
    );
  });
  return { onClose, onComplete, onRecordEaten, onOpenMealRecord, onReloadLatest, onDelete, view };
}

describe('FoodPlanDetailModal', () => {
  it('uses the shared food overlay frame and closes when idle', () => {
    const { onClose, view } = renderModal();

    expect(view.querySelector('.workspace-overlay-root.food-workspace-overlay-root')).not.toBeNull();
    expect(view.querySelector('.food-plan-detail-modal')).not.toBeNull();
    expect(view.textContent).toContain('番茄炒蛋');

    act(() => view.querySelector<HTMLDivElement>('.workspace-overlay-backdrop')?.click());
    act(() => view.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.click());

    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it('keeps the modal open and locks actions while completing', () => {
    const { onClose, view } = renderModal({ isCompleting: true });

    expect(view.querySelector('[role="status"]')?.textContent).toContain('正在准备这餐');
    expect(view.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.disabled).toBe(true);
    expect(findButton(view, '处理中…')?.disabled).toBe(true);
    expect(findButton(view, '修改')?.disabled).toBe(true);
    expect(findButton(view, '删除')?.disabled).toBe(true);

    act(() => view.querySelector<HTMLDivElement>('.workspace-overlay-backdrop')?.click());
    act(() => view.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.click());

    expect(onClose).not.toHaveBeenCalled();
  });

  it('keeps exactly three view actions and calls the primary action record eaten', () => {
    const { view } = renderModal();
    const actionButtons = Array.from(
      view.querySelectorAll<HTMLButtonElement>('.workspace-overlay-footer-actions button'),
    );

    expect(actionButtons.map((button) => button.textContent?.trim())).toEqual([
      '记录这餐',
      '修改',
      '删除',
    ]);
    expect(findButton(view, '补充记录')).toBeUndefined();
    expect(view.querySelector('.recipe-plan-detail-actions.is-standard')).not.toBeNull();
  });

  it('opens the linked meal record and hides delete after a plan item was recorded', () => {
    const { view, onOpenMealRecord } = renderModal({
      item: { ...buildPlanItem(), status: 'cooked', meal_log_id: 'meal-1', completed_at: '2026-07-07T12:00:00Z' },
    });

    const actionButtons = Array.from(
      view.querySelectorAll<HTMLButtonElement>('.workspace-overlay-footer-actions button'),
    );
    expect(actionButtons.map((button) => button.textContent?.trim())).toEqual(['餐食记录']);
    expect(findButton(view, '修改')).toBeUndefined();
    expect(findButton(view, '删除')).toBeUndefined();
    expect(view.querySelector('.recipe-plan-detail-actions.is-recorded')).not.toBeNull();
    expect(view.textContent).toContain('已关联餐食记录');
    expect(view.textContent).toContain('记录于');
    expect(view.textContent).toContain('可查看这餐详情');
    expect(view.textContent).not.toContain('先撤销对应餐食记录');
    act(() => findButton(view, '餐食记录')?.click());
    expect(onOpenMealRecord).toHaveBeenCalledTimes(1);
  });

  it('lets an old cooked plan without a meal record be recorded', () => {
    const { view, onComplete } = renderModal({
      item: { ...buildPlanItem(), status: 'cooked', meal_log_id: null },
    });

    expect(findButton(view, '餐食记录')).toBeUndefined();
    expect(findButton(view, '记录这餐')?.disabled).toBe(false);
    act(() => findButton(view, '记录这餐')?.click());
    expect(onComplete).toHaveBeenCalledTimes(1);
  });

  it('keeps start cooking primary and offers direct record for a recipe plan', () => {
    const { view, onComplete, onRecordEaten } = renderModal({
      item: { ...buildPlanItem(), recipe_id: 'recipe-1', recipe_title: '番茄炒蛋' },
    });

    expect(findButton(view, '开始做')).toBeDefined();
    expect(findButton(view, '直接记录这餐')).toBeDefined();
    expect(view.querySelector('.recipe-plan-detail-actions.is-recipe')).not.toBeNull();
    act(() => findButton(view, '直接记录这餐')?.click());
    act(() => findButton(view, '开始做')?.click());
    expect(onRecordEaten).toHaveBeenCalledTimes(1);
    expect(onComplete).toHaveBeenCalledTimes(1);
  });

  it('renders an immersive placeholder and adaptive food facts when the cover is missing', () => {
    const { view } = renderModal({ food: buildFood() });

    expect(view.querySelector('.food-plan-detail-hero')).not.toBeNull();
    const placeholder = view.querySelector('.food-plan-detail-cover-fallback');
    expect(placeholder).not.toBeNull();
    expect(placeholder?.querySelector('strong')).toBeNull();
    expect(view.textContent).toContain('适合餐别');
    expect(view.textContent).toContain('午餐、晚餐');
    expect(view.textContent).toContain('关联菜谱');
  });

  it('locks edit fields while saving changes', () => {
    const { view } = renderModal({ isEditing: true, isUpdatingPlan: true });

    expect(view.querySelector('[role="status"]')?.textContent).toContain('正在保存餐食计划变更');
    expect(findButton(view, '取消修改')?.disabled).toBe(true);
    expect(view.querySelector<HTMLInputElement>('input.text-input')?.disabled).toBe(true);
    expect(Array.from(view.querySelectorAll<HTMLButtonElement>('.recipe-plan-date-strip button')).every((button) => button.disabled)).toBe(true);
    expect(Array.from(view.querySelectorAll<HTMLButtonElement>('.recipe-plan-meal-segment button')).every((button) => button.disabled)).toBe(true);
    expect(view.querySelector('.recipe-plan-detail-actions.is-editing')).not.toBeNull();
  });

  it('blocks stale edit submission when item version advanced and offers reload latest', () => {
    const { view, onReloadLatest } = renderModal({
      item: { ...buildPlanItem(), row_version: 2, note: '家人刚改的备注' },
      form: { planDate: '2026-07-07', mealType: 'lunch', note: '旧备注', baseRowVersion: 1 },
      isEditing: true,
    });

    expect(view.querySelector('.food-plan-detail-stale-notice')?.textContent).toContain('这项计划已被家人更新');
    expect(view.querySelector('.food-plan-detail-stale-notice')?.textContent).toContain('家人刚改的备注');
    expect(findButton(view, '保存修改')?.disabled).toBe(true);
    expect(findButton(view, '删除')?.disabled).toBe(true);
    expect(findButton(view, '取消修改')?.disabled).toBe(false);

    act(() => findButton(view, '载入最新计划')?.click());
    expect(onReloadLatest).toHaveBeenCalledTimes(1);
  });

  it('requires danger ConfirmDialog confirmation before deleting a plan item', () => {
    const onDelete = vi.fn();
    const { view } = renderModal({ onDelete });

    act(() => findButton(view, '删除')?.click());
    expect(onDelete).not.toHaveBeenCalled();
    expect(view.textContent).toContain('删除这条餐食安排');
    expect(view.textContent).toContain('番茄炒蛋');

    act(() => findButton(view, '取消')?.click());
    expect(onDelete).not.toHaveBeenCalled();

    act(() => findButton(view, '删除')?.click());
    act(() => findButton(view, '确认删除')?.click());
    expect(onDelete).toHaveBeenCalledTimes(1);
  });

  it('builds local edit date options around the item plan_date without UTC day shift', () => {
    const { view } = renderModal({
      item: { ...buildPlanItem(), plan_date: '2026-07-15' },
      form: { planDate: '2026-07-15', mealType: 'lunch', note: '', baseRowVersion: 1 },
      isEditing: true,
    });

    const dateButtons = Array.from(view.querySelectorAll<HTMLButtonElement>('.recipe-plan-date-strip button'));
    expect(dateButtons[0]?.textContent).toContain('周三7/15');
    expect(dateButtons[1]?.textContent).toContain('今天');
    expect(dateButtons[2]?.textContent).toContain('明天');
  });

  it('omits empty note placeholder and shows dedicated note card when note is present', () => {
    const emptyNote = renderModal({ item: { ...buildPlanItem(), note: '' } });
    expect(emptyNote.view.textContent).not.toContain('还没有备注');
    expect(emptyNote.view.querySelector('.food-plan-detail-note')).toBeNull();

    act(() => root?.unmount());
    container?.remove();
    root = null;
    container = null;

    const withNote = renderModal({ item: { ...buildPlanItem(), note: '少油、提前腌制 20 分钟' } });
    expect(withNote.view.querySelector('.food-plan-detail-note')?.textContent).toContain('少油、提前腌制 20 分钟');
  });

  it('marks direct-record recipe actions segmented and falls back cleanly when onRecordEaten is omitted', () => {
    const withDirect = renderModal({
      item: { ...buildPlanItem(), recipe_id: 'recipe-1', recipe_title: '番茄炒蛋' },
      food: { ...buildFood(), recipe_id: 'recipe-1' },
      recipes: [
        {
          id: 'recipe-1',
          family_id: 'family-1',
          title: '番茄炒蛋',
          servings: 2,
          prep_minutes: 15,
          difficulty: 'easy',
          ingredient_items: [],
          steps: [],
          tips: '',
          images: [],
          cook_logs: [],
          row_version: 1,
          created_at: '2026-07-07T00:00:00Z',
          updated_at: '2026-07-07T00:00:00Z',
        },
      ],
    });
    expect(withDirect.view.querySelector('.recipe-plan-detail-actions.is-recipe.has-direct-record')).not.toBeNull();
    expect(withDirect.view.querySelector('.food-plan-detail-manage-group.is-segmented')).not.toBeNull();
    expect(withDirect.view.querySelector('.food-plan-detail-facts')?.getAttribute('data-fact-count')).toBe('3');
    expect(withDirect.view.querySelector('.food-plan-detail-fact-pill.tone-success')?.textContent).toContain('已关联');
    expect(withDirect.view.textContent).toContain('约 15 分钟');

    act(() => root?.unmount());
    container?.remove();
    root = null;
    container = null;

    const withoutDirect = renderModal({
      item: { ...buildPlanItem(), recipe_id: 'recipe-1', recipe_title: '番茄炒蛋' },
      includeRecordEaten: false,
    });
    expect(withoutDirect.view.querySelector('.recipe-plan-detail-actions.is-recipe')).not.toBeNull();
    expect(withoutDirect.view.querySelector('.recipe-plan-detail-actions.has-direct-record')).toBeNull();
    expect(withoutDirect.view.querySelector('.food-plan-detail-manage-group.is-segmented')).toBeNull();
  });
});
