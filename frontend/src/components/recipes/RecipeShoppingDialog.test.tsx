// @vitest-environment jsdom

import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Ingredient, RecipeIngredient } from '../../api/types';
import { buildShoppingPayloadsFromDrafts, type RecipeShoppingDraftItem } from './RecipeWorkspaceModel';
import { RecipeShoppingDialog } from './RecipeShoppingDialog';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock('../../hooks/useIngredientResourceSearch', () => ({
  useIngredientResourceSearch: () => ({
    ingredients: [buildIngredient()],
    isSearching: false,
    isFetchingNextPage: false,
    hasMore: false,
    fetchNextPage: vi.fn(),
    findIngredientById: (ingredientId: string) => (ingredientId === 'ingredient-1' ? buildIngredient() : null),
    findIngredientByName: (ingredientName: string) => (ingredientName === '番茄' ? buildIngredient() : null),
    onCompositionStart: vi.fn(),
    onCompositionEnd: vi.fn(),
  }),
}));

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

function buildIngredient(overrides: Partial<Ingredient> = {}): Ingredient {
  return {
    id: 'ingredient-1',
    family_id: 'family-1',
    name: '番茄',
    category: '蔬菜',
    default_unit: '个',
    unit_conversions: [],
    quantity_tracking_mode: 'track_quantity',
    default_storage: '冷藏',
    default_expiry_mode: 'none',
    notes: '',
    image: null,
    created_at: '2026-07-07T00:00:00Z',
    updated_at: '2026-07-07T00:00:00Z',
    ...overrides,
  };
}

function buildRecipeIngredient(overrides: Partial<RecipeIngredient> = {}): RecipeIngredient {
  return {
    id: 'recipe-ingredient-1',
    ingredient_id: 'ingredient-1',
    ingredient_name: '番茄',
    quantity: 2,
    unit: '个',
    note: '',
    ...overrides,
  };
}

function buildDraft(overrides: Partial<RecipeShoppingDraftItem> = {}): RecipeShoppingDraftItem {
  return {
    id: 'draft-1',
    ingredientId: 'ingredient-1',
    title: '番茄',
    quantity: '2',
    unit: '个',
    reason: '来自菜谱：番茄炒蛋',
    source: 'existing',
    requirement: 'required',
    recipeIngredientId: 'recipe-ingredient-1',
    ...overrides,
  };
}

function buildCard(overrides: Record<string, unknown> = {}) {
  return {
    recipe: {
      id: 'recipe-1',
      title: '番茄炒蛋',
      ingredient_items: [buildRecipeIngredient()],
    },
    shortages: [],
    ingredientAvailability: [],
    ...overrides,
  } as any;
}

function findButton(view: HTMLElement, text: string) {
  return Array.from(view.querySelectorAll<HTMLButtonElement>('button')).find((button) =>
    button.textContent?.includes(text),
  );
}

function renderDialog(options: {
  card?: any;
  ingredients?: Ingredient[];
  isCreatingShopping?: boolean;
  isIngredientPickerOpen?: boolean;
  submitError?: string | null;
  customIngredientId?: string | null;
  drafts?: RecipeShoppingDraftItem[];
} = {}) {
  const onClose = vi.fn();
  const onAddCustomDraft = vi.fn();
  const onAddRecipeIngredient = vi.fn();
  const onRemoveDraft = vi.fn();
  const onUpdateDraft = vi.fn();
  const onAdjustDraftQuantity = vi.fn();
  const onSetIngredientPickerOpen = vi.fn();
  const view = attachRoot();
  act(() => {
    root?.render(
      <RecipeShoppingDialog
        card={options.card ?? buildCard()}
        ingredients={options.ingredients ?? [buildIngredient()]}
        drafts={options.drafts ?? [buildDraft()]}
        customForm={{
          ingredientId: options.customIngredientId ?? null,
          title: options.customIngredientId ? '番茄' : '',
          quantity: '1',
          unit: '个',
        }}
        isIngredientPickerOpen={options.isIngredientPickerOpen ?? false}
        isCreatingShopping={options.isCreatingShopping}
        submitError={options.submitError}
        unitOptions={['个', '份', 'g']}
        resolveIngredientImageUrl={() => 'data:image/svg+xml,generated-placeholder'}
        onClose={onClose}
        onUpdateDraft={onUpdateDraft}
        onAdjustDraftQuantity={onAdjustDraftQuantity}
        onRemoveDraft={onRemoveDraft}
        onAddRecipeIngredient={onAddRecipeIngredient}
        onChangeCustomForm={vi.fn()}
        onSetIngredientPickerOpen={onSetIngredientPickerOpen}
        onSelectIngredientOption={vi.fn()}
        onAdjustCustomQuantity={vi.fn()}
        onAddCustomDraft={onAddCustomDraft}
        onSubmit={vi.fn()}
      />,
    );
  });
  return {
    onAddCustomDraft,
    onAddRecipeIngredient,
    onAdjustDraftQuantity,
    onClose,
    onRemoveDraft,
    onSetIngredientPickerOpen,
    onUpdateDraft,
    view,
  };
}

describe('RecipeShoppingDialog', () => {
  it('shows partial submission failures inside the dialog', () => {
    const { view } = renderDialog({ submitError: '已加入 1 项，1 项未成功。请重试剩余项目。' });

    expect(view.querySelector('[role="alert"]')?.textContent).toContain('已加入 1 项，1 项未成功');
    expect(findButton(view, '重试剩余项')?.disabled).toBe(false);
  });

  it('uses the shared recipe overlay frame and closes when idle', () => {
    const { onClose, view } = renderDialog();

    expect(view.querySelector('.workspace-overlay-root.recipe-workspace-overlay-root')).not.toBeNull();
    expect(view.querySelector('.recipe-shopping-modal')).not.toBeNull();
    expect(view.querySelector('.workspace-overlay-footer .recipe-shopping-actions')).not.toBeNull();
    expect(view.textContent).toContain('加入采购清单');

    act(() => view.querySelector<HTMLDivElement>('.workspace-overlay-backdrop')?.click());
    act(() => view.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.click());
    act(() => findButton(view, '取消')?.click());

    expect(onClose).toHaveBeenCalledTimes(3);
  });

  it('uses the shared empty-image placeholder when an ingredient has no photo', () => {
    const { view } = renderDialog();
    const itemMedia = view.querySelector('.recipe-shopping-item-media');

    expect(itemMedia?.querySelector('.media-placeholder.state-empty')).not.toBeNull();
    expect(itemMedia?.querySelector('img')).toBeNull();
  });

  it('keeps the sticky footer summary concise', () => {
    const { view } = renderDialog();
    const summary = view.querySelector('.recipe-shopping-footer-summary');

    expect(summary?.textContent).toContain('已选择 1 项');
    expect(summary?.textContent).not.toContain('将加入采购清单');
  });

  it('keeps the dialog open and locks shopping edits while submitting', () => {
    const { onClose, view } = renderDialog({ isCreatingShopping: true });

    expect(findButton(view, '取消')?.disabled).toBe(true);
    expect(view.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.disabled).toBe(true);
    expect(view.querySelector('.recipe-shopping-modal')?.getAttribute('data-workspace-overlay-busy')).toBe('true');
    expect(view.querySelector<HTMLButtonElement>('.recipe-shopping-check-btn')?.disabled).toBe(true);
    expect(findButton(view, '加入')?.disabled).toBe(true);
    expect(view.querySelector<HTMLInputElement>('.recipe-shopping-item-row input[aria-label="数量"]')?.disabled).toBe(true);
    expect(Array.from(view.querySelectorAll<HTMLButtonElement>('.ui-quantity-unit-select button')).every((button) => button.disabled)).toBe(true);

    act(() => view.querySelector<HTMLDivElement>('.workspace-overlay-backdrop')?.click());
    act(() => view.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.click());
    act(() => findButton(view, '取消')?.click());

    expect(onClose).not.toHaveBeenCalled();
  });

  it('keeps custom shopping additions bound to a selected ingredient', () => {
    const emptySelection = renderDialog({ drafts: [] });

    expect(findButton(emptySelection.view, '加入')?.disabled).toBe(true);

    act(() => root?.unmount());
    emptySelection.view.remove();
    root = null;
    container = null;

    const selectedIngredient = renderDialog({ customIngredientId: 'ingredient-1', drafts: [] });
    const addButton = findButton(selectedIngredient.view, '加入');

    expect(addButton?.disabled).toBe(false);
    act(() => addButton?.click());
    expect(selectedIngredient.onAddCustomDraft).toHaveBeenCalledTimes(1);
  });

  it('lets the user edit a recipe ingredient shopping quantity inline without duplicating rows', () => {
    const { onUpdateDraft, view } = renderDialog();
    expect(view.querySelectorAll('.recipe-shopping-item-row')).toHaveLength(1);
    const quantityInput = view.querySelector<HTMLInputElement>('.recipe-shopping-item-row input[aria-label="数量"]');

    act(() => {
      const valueSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
      valueSetter?.call(quantityInput, '3');
      quantityInput?.dispatchEvent(new Event('input', { bubbles: true }));
      quantityInput?.dispatchEvent(new Event('change', { bubbles: true }));
    });

    expect(onUpdateDraft).toHaveBeenCalledWith('draft-1', { quantity: '3' });
  });

  it('disables submit when drafts do not contain real ingredient ids', () => {
    const invalidDraft = { ...buildDraft(), ingredientId: null };
    const { view } = renderDialog({ drafts: [invalidDraft] });

    expect(findButton(view, '确认加入')?.disabled).toBe(true);
    expect(view.textContent).toContain('已选择 0 项');
  });

  it('respects isIngredientPickerOpen so the custom ingredient list does not obscure controls when closed', () => {
    const closed = renderDialog({ isIngredientPickerOpen: false });
    expect(document.querySelector('[role="listbox"]')).toBeNull();

    const searchInput = closed.view.querySelector<HTMLInputElement>('.recipe-shopping-custom-section input[type="search"]');
    act(() => {
      searchInput?.focus();
    });
    expect(closed.onSetIngredientPickerOpen).toHaveBeenCalledWith(true);

    act(() => root?.unmount());
    closed.view.remove();
    root = null;
    container = null;

    renderDialog({ isIngredientPickerOpen: true });
    expect(document.querySelector('.ui-searchable-resource-select-list[role="listbox"]')).not.toBeNull();
  });

  it('exposes accessible checkbox semantics and toggles recipe ingredients in place', () => {
    const unchecked = renderDialog({ drafts: [] });
    const uncheckedBox = unchecked.view.querySelector<HTMLButtonElement>('.recipe-shopping-check-btn');
    expect(uncheckedBox?.getAttribute('role')).toBe('checkbox');
    expect(uncheckedBox?.getAttribute('aria-checked')).toBe('false');
    expect(uncheckedBox?.getAttribute('aria-label')).toBe('将番茄加入采购清单');
    act(() => uncheckedBox?.click());
    expect(unchecked.onAddRecipeIngredient).toHaveBeenCalledTimes(1);

    act(() => root?.unmount());
    unchecked.view.remove();
    root = null;
    container = null;

    const checked = renderDialog();
    const checkedBox = checked.view.querySelector<HTMLButtonElement>('.recipe-shopping-check-btn');
    expect(checkedBox?.getAttribute('aria-checked')).toBe('true');
    expect(checkedBox?.getAttribute('aria-label')).toBe('番茄已加入采购清单，点击取消勾选');
    act(() => checkedBox?.click());
    expect(checked.onRemoveDraft).toHaveBeenCalledWith('draft-1');
  });

  it('groups shortages and ready ingredients cleanly, supports presence-only seasonings without fake quantities, and offers quick selection presets', () => {
    const chiveItem = buildRecipeIngredient({ id: 'ri-chive', ingredient_id: 'ing-chive', ingredient_name: '韭菜', quantity: 300, unit: 'g' });
    const pasteItem = buildRecipeIngredient({ id: 'ri-paste', ingredient_id: 'ing-paste', ingredient_name: '黄豆酱', quantity: 1, unit: '瓶' });
    const oilItem = buildRecipeIngredient({ id: 'ri-oil', ingredient_id: 'ing-oil', ingredient_name: '食用油', quantity: 1, unit: '瓶' });

    const ingredients = [
      buildIngredient({ id: 'ing-chive', name: '韭菜', default_unit: 'g', quantity_tracking_mode: 'track_quantity' }),
      buildIngredient({ id: 'ing-paste', name: '黄豆酱', default_unit: '瓶', quantity_tracking_mode: 'not_track_quantity' }),
      buildIngredient({ id: 'ing-oil', name: '食用油', default_unit: '瓶', quantity_tracking_mode: 'not_track_quantity' }),
      buildIngredient({ id: 'ing-ginger', name: '生姜', default_unit: '块', quantity_tracking_mode: 'track_quantity' }),
    ];

    const card = buildCard({
      recipe: {
        id: 'recipe-chive',
        title: '酱炒韭菜鸡蛋',
        ingredient_items: [chiveItem, pasteItem, oilItem],
      },
      availabilityKnown: true,
      ingredientAvailability: [
        { item: chiveItem, ready: false, availableQuantity: 0, missingQuantity: 300, unit: 'g', shortageType: 'quantity' },
        { item: pasteItem, ready: false, availableQuantity: 0, missingQuantity: 1, unit: '瓶', shortageType: 'presence' },
        { item: oilItem, ready: true, availableQuantity: 1, missingQuantity: 0, unit: '瓶', shortageType: null },
      ],
    });

    const drafts: RecipeShoppingDraftItem[] = [
      buildDraft({ id: 'd-chive', ingredientId: 'ing-chive', recipeIngredientId: 'ri-chive', title: '韭菜', quantity: '300', unit: 'g', source: 'shortage' }),
      buildDraft({ id: 'd-paste', ingredientId: 'ing-paste', recipeIngredientId: 'ri-paste', title: '黄豆酱', quantity: '', unit: '', quantityMode: 'not_track_quantity', displayLabel: '', source: 'shortage' }),
      buildDraft({ id: 'd-extra', ingredientId: 'ing-ginger', recipeIngredientId: undefined, title: '生姜', quantity: '1', unit: '块', source: 'custom' }),
    ];

    const { onAddRecipeIngredient, onRemoveDraft, view } = renderDialog({ card, ingredients, drafts });

    // Single-pass unified list: 3 recipe rows total, zero duplicate candidate list.
    expect(view.querySelectorAll('.recipe-shopping-item-row')).toHaveLength(3);
    expect(view.textContent).toContain('建议补买（库存不足）');
    expect(view.textContent).toContain('家里已备齐（可按需勾选）');
    expect(view.textContent).toContain('缺 300 g');
    expect(view.textContent).toContain('家中暂无');
    expect(view.textContent).toContain('已备齐');

    // Presence-only row shows optional note input rather than numeric quantity input.
    const presenceInput = view.querySelector<HTMLInputElement>('input[aria-label="黄豆酱补充备注"]');
    expect(presenceInput).not.toBeNull();
    expect(presenceInput?.placeholder).toBe('补充备注（选填）');

    // Blank presence displayLabel still normalizes to '需要补充' in payload.
    const payloads = buildShoppingPayloadsFromDrafts(drafts);
    const pastePayload = payloads.find((p) => p.ingredient_id === 'ing-paste');
    expect(pastePayload).toMatchObject({
      quantity_mode: 'not_track_quantity',
      quantity: null,
      unit: null,
      display_label: '需要补充',
    });

    // Extra custom item sits cleanly in extra list.
    expect(view.querySelectorAll('.recipe-shopping-extra-item')).toHaveLength(1);
    expect(view.textContent).toContain('生姜');

    // Quick preset: 全选 adds unchecked oilItem; 清空 removes recipe drafts only.
    act(() => findButton(view, '全选 3')?.click());
    expect(onAddRecipeIngredient).toHaveBeenCalledWith(oilItem);

    act(() => findButton(view, '清空')?.click());
    expect(onRemoveDraft).toHaveBeenCalledWith('d-chive');
    expect(onRemoveDraft).toHaveBeenCalledWith('d-paste');
    expect(onRemoveDraft).not.toHaveBeenCalledWith('d-extra');
  });
});
