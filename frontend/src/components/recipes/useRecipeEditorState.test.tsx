import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { Ingredient } from '../../api/types/recipe';
import { useRecipeEditorState } from './useRecipeEditorState';

function makeIngredient(id: string, name: string, defaultUnit: string): Ingredient {
  return {
    id,
    family_id: 'fam-1',
    name,
    category: '蔬菜菌菇',
    default_unit: defaultUnit,
    unit_conversions: [],
    quantity_tracking_mode: 'track_quantity',
    default_storage: '冷藏',
    default_expiry_mode: 'relative_days',
    default_expiry_days: 7,
    low_stock_threshold: null,
    archived: false,
    media: [],
  } as unknown as Ingredient;
}

const INGREDIENTS: Ingredient[] = [
  makeIngredient('ing-tomato', '番茄', '个'),
  makeIngredient('ing-pepper', '青椒', '个'),
  makeIngredient('ing-noodle', '烤冷面（面饼）', '张'),
];

describe('useRecipeEditorState stepIngredients sync', () => {
  it('deduplicates stepIngredients when renaming one ingredient onto an already-selected ingredient', () => {
    const { result } = renderHook(() => useRecipeEditorState({ ingredients: INGREDIENTS }));

    act(() => {
      result.current.setIngredientRows([
        { id: 'r1', ingredient_id: 'ing-tomato', ingredient_name: '番茄', quantity: '2', unit: '个', note: '' },
        { id: 'r2', ingredient_id: 'ing-pepper', ingredient_name: '青椒', quantity: '1', unit: '个', note: '' },
      ]);
      result.current.setForm((cur) => ({
        ...cur,
        steps: [
          {
            ...cur.steps[0],
            stepIngredients: [
              { id: 'si-1', ingredient_name: '番茄', quantity: '1', unit: '个', note: '切块' },
              { id: 'si-2', ingredient_name: '青椒', quantity: '', unit: '', note: '' },
            ],
          },
        ],
      }));
    });

    act(() => {
      result.current.selectIngredientRow('r2', INGREDIENTS[0]);
    });

    const stepIngredients = result.current.form.steps[0].stepIngredients ?? [];
    expect(stepIngredients).toHaveLength(1);
    expect(stepIngredients[0]).toEqual({ id: 'si-1', ingredient_name: '番茄', quantity: '1', unit: '个', note: '切块' });
  });

  it('preserves stepIngredients when another row still holds the same ingredient name', () => {
    const { result } = renderHook(() => useRecipeEditorState({ ingredients: INGREDIENTS }));

    act(() => {
      result.current.setIngredientRows([
        { id: 'r1', ingredient_id: 'ing-tomato', ingredient_name: '番茄', quantity: '1', unit: '个', note: '' },
        { id: 'r2', ingredient_id: 'ing-tomato', ingredient_name: '番茄', quantity: '1', unit: '个', note: '' },
      ]);
      result.current.setForm((cur) => ({
        ...cur,
        steps: [
          {
            ...cur.steps[0],
            stepIngredients: [{ id: 'si-1', ingredient_name: '番茄', quantity: '', unit: '', note: '' }],
          },
        ],
      }));
    });

    act(() => {
      result.current.selectIngredientRow('r2', INGREDIENTS[1]);
    });

    expect(result.current.form.steps[0].stepIngredients).toEqual([
      { id: 'si-1', ingredient_name: '番茄', quantity: '', unit: '', note: '' },
    ]);
  });

  it('normalizes parenthetical ingredient names and handles batched rename then remove safely', () => {
    const { result } = renderHook(() => useRecipeEditorState({ ingredients: INGREDIENTS }));

    act(() => {
      result.current.setIngredientRows([
        { id: 'r1', ingredient_id: 'ing-noodle', ingredient_name: '烤冷面（面饼）', quantity: '2', unit: '张', note: '' },
        { id: 'r2', ingredient_id: 'ing-pepper', ingredient_name: '青椒', quantity: '1', unit: '个', note: '' },
      ]);
      result.current.setForm((cur) => ({
        ...cur,
        steps: [
          {
            ...cur.steps[0],
            stepIngredients: [{ id: 'si-1', ingredient_name: '烤冷面', quantity: '', unit: '', note: '' }],
          },
        ],
      }));
    });

    // Batched rename then remove in a single act()
    act(() => {
      result.current.selectIngredientRow('r1', INGREDIENTS[0]);
      result.current.removeIngredientRow('r1');
    });

    expect(result.current.form.steps[0].stepIngredients).toEqual([]);
  });
});
