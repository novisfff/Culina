import { describe, expect, it, vi } from 'vitest';
import { useAppCookNavigation } from './useAppCookNavigation';

describe('useAppCookNavigation', () => {
  it('routes ambiguous recipe relations to the recipe target instead of picking a food', () => {
    const navigate = vi.fn();
    const controller = useAppCookNavigation({ foods: [], recipes: [], foodPlanItems: [], foodPlanDetail: null, navigate });
    controller.startRecipeCook('recipe-1');
    expect(navigate).toHaveBeenCalledWith({ workspace: 'eat', view: 'recipe', recipeId: 'recipe-1' });
  });

  it('routes plan cook to plan detail when plan item row_version is invalid even if updated_at exists', () => {
    const navigate = vi.fn();
    const controller = useAppCookNavigation({
      foods: [{ id: 'food-1', type: 'selfMade', recipe_id: 'recipe-1' } as never],
      recipes: [{ id: 'recipe-1', servings: 2 } as never],
      foodPlanItems: [
        {
          id: 'plan-1',
          plan_date: '2026-07-15',
          meal_type: 'dinner',
          updated_at: '2026-07-15T10:00:00Z',
          row_version: 0,
        } as never,
      ],
      foodPlanDetail: null,
      navigate,
    });
    controller.startRecipeCook('recipe-1', 'plan-1');
    expect(navigate).toHaveBeenCalledWith({ workspace: 'eat', view: 'plan', foodPlanItemId: 'plan-1' });
  });

  it('enters cook with integer planItemRowVersion when plan item row_version is valid', () => {
    const navigate = vi.fn();
    const controller = useAppCookNavigation({
      foods: [{ id: 'food-1', type: 'selfMade', recipe_id: 'recipe-1' } as never],
      recipes: [{ id: 'recipe-1', servings: 3 } as never],
      foodPlanItems: [
        {
          id: 'plan-1',
          plan_date: '2026-07-15',
          meal_type: 'dinner',
          updated_at: '2026-07-15T10:00:00Z',
          row_version: 4,
        } as never,
      ],
      foodPlanDetail: null,
      navigate,
    });
    controller.startRecipeCook('recipe-1', 'plan-1');
    expect(navigate).toHaveBeenCalledWith({
      workspace: 'eat',
      view: 'cook',
      foodId: 'food-1',
      recipeId: 'recipe-1',
      launchContext: {
        date: '2026-07-15',
        mealType: 'dinner',
        servings: 3,
        source: { kind: 'plan', foodPlanItemId: 'plan-1', planItemRowVersion: 4 },
      },
    });
  });
});
