// @vitest-environment node
import { describe, expect, it } from 'vitest';
import type { CookRecipeShortage, RecipeIngredient, RecipeStep } from '../../api/types/recipe';
import { normalizeStepIngredientKey, resolveCookStepIngredients } from './cookStepIngredients';

const recipeIngredients: RecipeIngredient[] = [
  {
    id: 'ri-1',
    ingredient_id: 'ing-egg',
    ingredient_name: '鸡蛋',
    quantity: 2,
    unit: '个',
    note: '',
  },
  {
    id: 'ri-2',
    ingredient_id: 'ing-onion',
    ingredient_name: '洋葱',
    quantity: 0.5,
    unit: '个',
    note: '',
  },
  {
    id: 'ri-3',
    ingredient_id: 'ing-ham',
    ingredient_name: '火腿肠',
    quantity: 1,
    unit: '根',
    note: '',
  },
  {
    id: 'ri-4',
    ingredient_id: 'ing-cilantro',
    ingredient_name: '香菜',
    quantity: 0.2,
    unit: '把',
    note: '',
  },
  {
    id: 'ri-5',
    ingredient_id: 'ing-garlic',
    ingredient_name: '大蒜',
    quantity: 2,
    unit: '瓣',
    note: '',
  },
];

const shortages: CookRecipeShortage[] = [
  {
    recipe_ingredient_id: 'ri-2',
    ingredient_id: 'ing-onion',
    ingredient_name: '洋葱',
    required_quantity: 0.5,
    available_quantity: 0,
    missing_quantity: 0.5,
    unit: '个',
  },
];

describe('cookStepIngredients', () => {
  it('normalizes ingredient keys cleanly across whitespace and parenthetical notes', () => {
    expect(normalizeStepIngredientKey(' 烤冷面（面饼） ')).toBe('烤冷面');
    expect(normalizeStepIngredientKey('Salt / 盐')).toBe('salt/盐');
  });

  it('prefers structured step_ingredients, scales quantities by servings, attaches shortages, and preserves free items', () => {
    const step: RecipeStep = {
      id: 'step-1',
      title: '处理配料',
      text: '把洋葱切丝、鸡蛋打散，可备少许清水防粘。',
      key_points: [],
      step_ingredients: [
        { ingredient_name: '洋葱', quantity: 0.25, unit: '个', note: '切丝' },
        { ingredient_name: '鸡蛋', quantity: 2, unit: '个', note: '打散' },
        { ingredient_name: '清水', quantity: 20, unit: 'ml', note: '防粘用' },
      ],
    };

    const resolved = resolveCookStepIngredients({
      step,
      recipeIngredients,
      servingsScale: 2,
      shortages,
    });

    expect(resolved).toHaveLength(3);
    expect(resolved[0]).toMatchObject({
      source: 'structured',
      ingredientName: '洋葱',
      recipeIngredientId: 'ri-2',
      ingredientId: 'ing-onion',
      quantity: 0.5,
      unit: '个',
      note: '切丝',
      shortage: expect.objectContaining({ ingredient_name: '洋葱', missing_quantity: 0.5 }),
    });
    expect(resolved[1]).toMatchObject({
      source: 'structured',
      ingredientName: '鸡蛋',
      recipeIngredientId: 'ri-1',
      quantity: 4,
      unit: '个',
      note: '打散',
      shortage: null,
    });
    expect(resolved[2]).toMatchObject({
      source: 'structured',
      ingredientName: '清水',
      recipeIngredientId: null,
      ingredientId: null,
      quantity: 40,
      unit: 'ml',
      note: '防粘用',
      shortage: null,
    });
  });

  it('falls back to recipe text matching for legacy recipes and ignores negated clauses', () => {
    const step: RecipeStep = {
      id: 'step-legacy',
      title: '炒香配菜',
      text: '下火腿和洋葱丝大火翻炒，加入蒜末提香，小孩吃可不放香菜。',
      key_points: [],
    };

    const resolved = resolveCookStepIngredients({
      step,
      recipeIngredients,
      servingsScale: 1.5,
      shortages,
    });

    const names = resolved.map((item) => item.ingredientName);
    expect(names).toContain('火腿肠');
    expect(names).toContain('洋葱');
    expect(names).toContain('大蒜');
    expect(names).not.toContain('香菜');

    const onion = resolved.find((item) => item.ingredientName === '洋葱');
    expect(onion).toMatchObject({
      source: 'matched',
      recipeIngredientId: 'ri-2',
      quantity: 0.75,
      unit: '个',
      shortage: expect.objectContaining({ ingredient_name: '洋葱' }),
    });
  });
});
