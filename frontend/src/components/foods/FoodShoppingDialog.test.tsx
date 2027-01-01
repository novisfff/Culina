import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Food } from '../../api/types';
import type { FoodShoppingDraft } from './FoodShoppingModel';
import { FoodShoppingDialog } from './FoodShoppingDialog';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const food = {
  id: 'food-milk',
  name: '盒装牛奶',
  type: 'readyMade',
  category: '饮品',
  stock_quantity: 0,
  stock_unit: '盒',
  images: [],
} as unknown as Food;

const draft: FoodShoppingDraft = {
  foodId: food.id,
  title: food.name,
  quantity: '1',
  unit: '盒',
  reason: '补充成品库存',
};

describe('FoodShoppingDialog', () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  it('keeps the food locked and details collapsed by default', () => {
    act(() => {
      root.render(
        <FoodShoppingDialog
          food={food}
          draft={draft}
          existingItem={null}
          onDraftChange={vi.fn()}
          onSubmit={vi.fn()}
          onClose={vi.fn()}
        />,
      );
    });

    expect(container.textContent).toContain('盒装牛奶');
    expect(container.textContent).toContain('当前库存 0 盒');
    expect(container.textContent).toContain('单位：盒');
    expect(container.querySelector('[aria-label="更换采购对象"]')).toBeNull();
    expect(container.querySelector('[name="food-shopping-unit"]')).toBeNull();
    expect(container.querySelector('[name="food-shopping-reason"]')).toBeNull();
  });

  it('expands only the current item details for unit and reason editing', () => {
    act(() => {
      root.render(
        <FoodShoppingDialog
          food={food}
          draft={draft}
          existingItem={null}
          onDraftChange={vi.fn()}
          onSubmit={vi.fn()}
          onClose={vi.fn()}
        />,
      );
    });

    const toggle = Array.from(container.querySelectorAll('button')).find((button) =>
      button.textContent?.includes('展开详情'),
    );
    act(() => toggle?.click());

    expect(container.querySelector('[name="food-shopping-unit"]')).not.toBeNull();
    expect(container.querySelector('[name="food-shopping-reason"]')).not.toBeNull();
    expect(toggle?.getAttribute('aria-expanded')).toBe('true');
  });

  it('supports quick quantity presets, unit presets, and existing-item notice', () => {
    const onDraftChange = vi.fn();
    act(() => {
      root.render(
        <FoodShoppingDialog
          food={food}
          draft={draft}
          existingItem={{
            id: 'shop-1',
            family_id: 'fam-1',
            title: '盒装牛奶',
            quantity: 2,
            unit: '盒',
            done: false,
            ingredient_id: null,
            food_id: food.id,
            quantity_mode: 'track_quantity',
            display_label: null,
            reason: '补充成品库存',
            created_at: '2026-12-01T00:00:00Z',
            updated_at: '2026-12-01T00:00:00Z',
            row_version: 1,
          }}
          onDraftChange={onDraftChange}
          onSubmit={vi.fn()}
          onClose={vi.fn()}
        />,
      );
    });

    expect(container.textContent).toContain('已在待买清单中（原计划 2 盒）');
    expect(container.textContent).toContain('确认更新');

    const presetBtn = Array.from(container.querySelectorAll('.food-shopping-quick-chip')).find(
      (btn) => btn.textContent?.trim() === '3',
    ) as HTMLButtonElement | undefined;
    expect(presetBtn).toBeDefined();
    act(() => presetBtn?.click());
    expect(onDraftChange).toHaveBeenCalledWith({ ...draft, quantity: '3' });

    const toggle = Array.from(container.querySelectorAll('button')).find((button) =>
      button.textContent?.includes('展开详情'),
    );
    act(() => toggle?.click());

    const unitBtn = Array.from(container.querySelectorAll('.food-shopping-unit-chip')).find(
      (btn) => btn.textContent?.trim() === '袋',
    ) as HTMLButtonElement | undefined;
    expect(unitBtn).toBeDefined();
    act(() => unitBtn?.click());
    expect(onDraftChange).toHaveBeenCalledWith({ ...draft, unit: '袋' });
  });
});
