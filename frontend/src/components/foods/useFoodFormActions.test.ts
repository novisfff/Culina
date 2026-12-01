import { describe, expect, it, vi } from 'vitest';
import type { Food, Recipe } from '../../api/types';
import { foodToForm } from './FoodWorkspaceModel';
import { submitFoodFormAction } from './useFoodFormActions';
import { buildFormFromRecipe, defaultIngredientRows, defaultRecipeForm } from '../recipes/RecipeWorkspaceModel';

describe('submitFoodFormAction', () => {
  it('blocks an invalid ready-food stock quantity before calling the food mutation', async () => {
    const showNotice = vi.fn();
    const submitFood = vi.fn();
    await submitFoodFormAction({
      event: { preventDefault: vi.fn() } as never,
      canSubmit: true,
      form: { type: 'readyMade', stockQuantity: 'not-a-number', recipeId: '', name: '面包' } as never,
      isReadyLike: true,
      isSelfMade: false,
      recipeForm: defaultRecipeForm(),
      ingredientRows: defaultIngredientRows(),
      ingredients: [], recipes: [], selectedRecipeId: null,
      submitFood, updateRecipe: vi.fn(), createRecipe: vi.fn(),
      setView: vi.fn(), resetFoodImage: vi.fn(), resetRecipeImage: vi.fn(), showNotice,
    });
    expect(submitFood).not.toHaveBeenCalled();
    expect(showNotice).toHaveBeenCalledWith(expect.objectContaining({ title: '库存数量格式不对' }));
  });

  it('preserves recipe scene_tags from buildFormFromRecipe when editing a self-made food note', async () => {
    const recipe: Recipe = {
      id: 'recipe-1',
      family_id: 'family-1',
      title: '番茄炒蛋',
      servings: 2,
      prep_minutes: 15,
      difficulty: 'easy',
      ingredient_items: [
        {
          id: 'ri-1',
          ingredient_id: 'ing-tomato',
          ingredient_name: '番茄',
          quantity: 2,
          unit: '个',
          note: '',
        },
      ],
      steps: [{ id: 'step-1', title: '炒蛋', text: '先炒鸡蛋' }],
      tips: '少油',
      scene_tags: ['工作日晚餐', '快手菜'],
      images: [],
      cook_logs: [],
      row_version: 4,
      created_at: '2026-05-01T00:00:00Z',
      updated_at: '2026-05-01T00:00:00Z',
    };
    const food: Food = {
      id: 'food-1',
      family_id: 'family-1',
      name: '番茄炒蛋',
      type: 'selfMade',
      category: '家常菜',
      flavor_tags: [],
      scene_tags: ['工作日晚餐', '快手菜'],
      suitable_meal_types: ['dinner'],
      source_name: '家庭厨房',
      purchase_source: '家庭厨房',
      scene: '日常',
      images: [],
      notes: '原备注',
      routine_note: '',
      favorite: false,
      recipe_id: recipe.id,
      stock_unit: '',
      storage_location: '',
      row_version: 1,
      created_at: '2026-05-01T00:00:00Z',
      updated_at: '2026-05-01T00:00:00Z',
    };

    const { form: recipeForm, ingredients: ingredientRows } = buildFormFromRecipe(recipe);
    expect(recipeForm.sceneTags).toBe('工作日晚餐、快手菜');

    const foodForm = { ...foodToForm(food), notes: '只改食物备注' };
    const updateRecipe = vi.fn().mockResolvedValue(recipe);
    const submitFood = vi.fn().mockResolvedValue(undefined);
    const showNotice = vi.fn();

    await submitFoodFormAction({
      event: { preventDefault: vi.fn() } as never,
      canSubmit: true,
      form: foodForm,
      isReadyLike: false,
      isSelfMade: true,
      recipeForm,
      ingredientRows,
      ingredients: [],
      recipes: [recipe],
      selectedRecipeId: recipe.id,
      submitFood,
      updateRecipe,
      createRecipe: vi.fn(),
      setView: vi.fn(),
      resetFoodImage: vi.fn(),
      resetRecipeImage: vi.fn(),
      showNotice,
    });

    expect(updateRecipe).toHaveBeenCalledWith(
      recipe.id,
      expect.objectContaining({
        title: '番茄炒蛋',
        scene_tags: ['工作日晚餐', '快手菜'],
        expected_row_version: 4,
      }),
    );
    expect(submitFood).toHaveBeenCalledWith(
      expect.anything(),
      true,
      expect.objectContaining({
        recipe_id: recipe.id,
        notes: '只改食物备注',
        scene_tags: ['工作日晚餐', '快手菜'],
      }),
    );
  });

  it('ignores mismatched selectedRecipeRowVersion and forwards updated recipe snapshot even if submitFood fails', async () => {
    const targetRecipe: Recipe = {
      id: 'recipe-b',
      family_id: 'family-1',
      title: '青椒炒蛋',
      servings: 2,
      prep_minutes: 10,
      difficulty: 'easy',
      ingredient_items: [
        { id: 'ri-2', ingredient_id: 'ing-egg', ingredient_name: '鸡蛋', quantity: 2, unit: '个', note: '' },
      ],
      steps: [{ id: 's-1', title: '炒蛋', text: '翻炒' }],
      tips: '',
      scene_tags: [],
      images: [],
      cook_logs: [],
      row_version: 7,
      created_at: '2026-05-01T00:00:00Z',
      updated_at: '2026-05-01T00:00:00Z',
    };
    const food: Food = {
      id: 'food-b',
      family_id: 'family-1',
      name: '青椒炒蛋',
      type: 'selfMade',
      category: '家常菜',
      flavor_tags: [],
      scene_tags: [],
      suitable_meal_types: ['dinner'],
      source_name: '家庭厨房',
      purchase_source: '家庭厨房',
      scene: '日常',
      images: [],
      notes: '',
      routine_note: '',
      favorite: false,
      recipe_id: targetRecipe.id,
      stock_unit: '',
      storage_location: '',
      row_version: 1,
      created_at: '2026-05-01T00:00:00Z',
      updated_at: '2026-05-01T00:00:00Z',
    };
    const { form: recipeForm, ingredients: ingredientRows } = buildFormFromRecipe(targetRecipe);
    const updatedRecipe = { ...targetRecipe, row_version: 8 };
    const updateRecipe = vi.fn().mockResolvedValue(updatedRecipe);
    const onRecipeSaved = vi.fn();
    const submitFood = vi.fn().mockRejectedValue(new Error('食物版本已过期'));
    const showNotice = vi.fn();

    await submitFoodFormAction({
      event: { preventDefault: vi.fn() } as never,
      canSubmit: true,
      form: foodToForm(food),
      isReadyLike: false,
      isSelfMade: true,
      recipeForm,
      ingredientRows,
      ingredients: [],
      recipes: [targetRecipe],
      selectedRecipeId: 'recipe-other',
      selectedRecipeRowVersion: 1,
      onRecipeSaved,
      submitFood,
      updateRecipe,
      createRecipe: vi.fn(),
      setView: vi.fn(),
      resetFoodImage: vi.fn(),
      resetRecipeImage: vi.fn(),
      showNotice,
    });

    expect(updateRecipe).toHaveBeenCalledWith(
      targetRecipe.id,
      expect.objectContaining({ expected_row_version: 7 }),
    );
    expect(onRecipeSaved).toHaveBeenCalledWith(updatedRecipe);
    expect(showNotice).toHaveBeenCalledWith(expect.objectContaining({ tone: 'danger', title: '保存菜谱失败' }));
  });
});
