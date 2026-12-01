import { beforeEach, describe, expect, it, vi } from 'vitest';
import { recipesApi } from './recipesApi';

const mockRequest = vi.fn();

vi.mock('./request', () => ({
  request: (...args: unknown[]) => mockRequest(...args),
}));

describe('recipesApi', () => {
  beforeEach(() => {
    mockRequest.mockReset();
  });

  it('sends expected_row_version on updateRecipe PATCH', async () => {
    mockRequest.mockResolvedValueOnce({ id: 'recipe-1', row_version: 3 });
    const payload = {
      title: '番茄炒蛋',
      servings: 2,
      prep_minutes: 10,
      difficulty: 'easy' as const,
      ingredient_items: [{ ingredient_id: 'ing-1', ingredient_name: '鸡蛋', quantity: 2, unit: '个', note: '' }],
      steps: [{ title: '炒蛋', text: '炒熟' }],
      tips: '',
      media_ids: [],
      expected_row_version: 2,
    };

    await recipesApi.updateRecipe('recipe-1', payload);

    expect(mockRequest).toHaveBeenCalledWith('/api/recipes/recipe-1', {
      method: 'PATCH',
      body: JSON.stringify(payload),
    });
  });

  it('sends expected_row_version query parameter on deleteRecipe DELETE', async () => {
    mockRequest.mockResolvedValueOnce(undefined);

    await recipesApi.deleteRecipe('recipe-1', 4);

    expect(mockRequest).toHaveBeenCalledWith('/api/recipes/recipe-1?expected_row_version=4', {
      method: 'DELETE',
    });
  });

  it('sends expected_food_plan_item_row_version on cookRecipe POST', async () => {
    mockRequest.mockResolvedValueOnce({
      recipe_id: 'recipe-1',
      consumed_items: [],
      shortages: [],
      meal_log_id: 'meal-1',
      cook_log_id: 'cook-1',
    });
    const payload = {
      servings: 2,
      date: '2026-07-15',
      meal_type: 'dinner' as const,
      completion_request_id: 'cook-req-1',
      food_plan_item_id: 'plan-1',
      expected_food_plan_item_row_version: 3,
    };

    await recipesApi.cookRecipe('recipe-1', payload);

    expect(mockRequest).toHaveBeenCalledWith('/api/recipes/recipe-1/cook', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  });
});
