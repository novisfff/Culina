import { describe, expect, it, vi } from 'vitest';
import { submitFoodRecipeEditorAction } from './useFoodRecipeEditorActions';
import { defaultIngredientRows, defaultRecipeForm } from '../recipes/RecipeWorkspaceModel';

describe('submitFoodRecipeEditorAction', () => {
  it('does not save an empty recipe', async () => {
    const showNotice = vi.fn();
    const updateRecipe = vi.fn();
    await submitFoodRecipeEditorAction({ preventDefault: vi.fn() } as never, {
      form: { recipeId: '', name: '' },
      recipeForm: defaultRecipeForm(),
      ingredientRows: defaultIngredientRows(),
      ingredients: [],
      selectedRecipeId: null,
      updateRecipe,
      createRecipe: vi.fn(),
      showNotice,
      setForm: vi.fn(),
      setView: vi.fn(),
      view: 'create',
      isSelfMade: true,
      closeEditor: vi.fn(),
      resetImageState: vi.fn(),
    });
    expect(updateRecipe).not.toHaveBeenCalled();
    expect(showNotice).toHaveBeenCalledWith(expect.objectContaining({ tone: 'warning' }));
  });

  it('sends expected_row_version and forwards updated recipe snapshot on save', async () => {
    const updatedRecipe = {
      id: 'recipe-1',
      family_id: 'family-1',
      title: '番茄炒蛋',
      servings: 2,
      prep_minutes: 15,
      difficulty: 'easy' as const,
      ingredient_items: [],
      steps: [{ id: 's1', title: '步骤1', text: '炒熟' }],
      tips: '',
      scene_tags: [],
      images: [],
      cook_logs: [],
      row_version: 5,
      created_at: '2026-05-01T00:00:00Z',
      updated_at: '2026-05-02T00:00:00Z',
    };
    const updateRecipe = vi.fn().mockResolvedValue(updatedRecipe);
    const onRecipeSaved = vi.fn();
    await submitFoodRecipeEditorAction({ preventDefault: vi.fn() } as never, {
      form: { recipeId: 'recipe-1', name: '番茄炒蛋' },
      recipeForm: {
        ...defaultRecipeForm(),
        title: '番茄炒蛋',
        steps: [{ id: 's1', title: '炒蛋', text: '炒熟', icon: 'flame', summary: '', estimatedMinutes: '', tip: '', keyPoints: '' }],
      },
      ingredientRows: [{ id: 'row-1', ingredient_id: 'ing-1', ingredient_name: '鸡蛋', quantity: '2', unit: '个', note: '' }],
      ingredients: [],
      selectedRecipeId: 'recipe-1',
      selectedRecipeRowVersion: 4,
      onRecipeSaved,
      updateRecipe,
      createRecipe: vi.fn(),
      showNotice: vi.fn(),
      setForm: vi.fn(),
      setView: vi.fn(),
      view: 'edit',
      isSelfMade: true,
      closeEditor: vi.fn(),
      resetImageState: vi.fn(),
    });
    expect(updateRecipe).toHaveBeenCalledWith(
      'recipe-1',
      expect.objectContaining({
        title: '番茄炒蛋',
        expected_row_version: 4,
      }),
    );
    expect(onRecipeSaved).toHaveBeenCalledWith(updatedRecipe);
  });
});
