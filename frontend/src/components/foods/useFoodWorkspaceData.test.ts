import { describe, expect, it } from 'vitest';
import { renderHook } from '@testing-library/react';
import type { Food, Ingredient, Recipe } from '../../api/types/food';
import type { IngredientInventoryState } from '../../api/types/inventory';
import { buildFoodWorkspaceData, useFoodWorkspaceData } from './useFoodWorkspaceData';

describe('buildFoodWorkspaceData', () => {
  it('filters food cards while preserving stable usage and reset projections', () => {
    const foods = [
      { id: 'food-1', name: '番茄炒蛋', type: 'selfMade', suitable_meal_types: ['dinner'], scene_tags: [], images: [], routine_note: '', notes: '', scene: '', source_name: '', purchase_source: '', stock_quantity: null, stock_unit: '', storage_location: '', expiry_date: null, favorite: false } as unknown as Food,
      { id: 'food-2', name: '米饭', type: 'instant', suitable_meal_types: ['lunch'], scene_tags: [], images: [], routine_note: '', notes: '', scene: '', source_name: '', purchase_source: '', stock_quantity: null, stock_unit: '', storage_location: '', expiry_date: null, favorite: false } as unknown as Food,
    ];
    const result = buildFoodWorkspaceData({
      foods,
      searchAwareFoods: foods,
      recipes: [],
      ingredients: [],
      inventoryItems: [],
      mealLogs: [],
      appliedFoodSearch: '番茄',
      matchedFoodIds: [],
      typeFilter: 'all',
      mealFilter: 'all',
      lensFilter: 'all',
      sceneFilter: 'all',
      governanceIssueFilter: 'all',
    });

    expect(result.filteredFoods.map((food) => food.id)).toEqual(['food-1']);
    expect(result.foodUsageCards).toHaveLength(2);
    expect(result.foodCardResetKey).toBe('番茄|all|all|all|all|all');
  });

  it('keeps recipeCards memoized across inventoryStates changes and recomputes when server recipe availability updates', () => {
    const ingredient = {
      id: 'ing-1',
      family_id: 'family-1',
      name: '鸡蛋',
      category: '蛋奶',
      default_unit: '个',
      shelf_life_days: 14,
      storage_location: '冷藏',
      notes: '',
      images: [],
      row_version: 1,
      created_at: '2026-07-01T00:00:00Z',
      updated_at: '2026-07-01T00:00:00Z',
    } as unknown as Ingredient;
    const missingRecipe = {
      id: 'recipe-1',
      family_id: 'family-1',
      title: '番茄炒蛋',
      servings: 2,
      prep_minutes: 10,
      difficulty: 'easy',
      ingredient_items: [
        { id: 'ri-1', ingredient_id: 'ing-1', ingredient_name: '鸡蛋', quantity: 2, unit: '个', note: '' },
      ],
      steps: [],
      tips: '',
      scene_tags: [],
      images: [],
      cook_logs: [],
      availability: {
        recipe_id: 'recipe-1',
        availability: 'missing',
        availability_score: 0,
        ready_count: 0,
        total_count: 1,
        shortages: [
          {
            recipe_ingredient_id: 'ri-1',
            ingredient_id: 'ing-1',
            ingredient_name: '鸡蛋',
            required_quantity: 2,
            available_quantity: 0,
            missing_quantity: 2,
            unit: '个',
            shortage_type: 'quantity',
          },
        ],
      },
      row_version: 1,
      created_at: '2026-07-01T00:00:00Z',
      updated_at: '2026-07-01T00:00:00Z',
    } as unknown as Recipe;
    const readyRecipe = {
      ...missingRecipe,
      availability: {
        recipe_id: 'recipe-1',
        availability: 'ready',
        availability_score: 1,
        ready_count: 1,
        total_count: 1,
        shortages: [],
      },
    } as unknown as Recipe;
    const food = {
      id: 'food-1',
      name: '番茄炒蛋',
      type: 'selfMade',
      recipe_id: 'recipe-1',
      suitable_meal_types: ['dinner'],
      scene_tags: [],
      images: [],
      routine_note: '',
      notes: '',
      scene: '',
      source_name: '',
      purchase_source: '',
      stock_quantity: null,
      stock_unit: '',
      storage_location: '',
      expiry_date: null,
      favorite: false,
    } as unknown as Food;
    const foods = [food];
    const ingredients = [ingredient];
    const emptyState: IngredientInventoryState[] = [];
    const stockedState: IngredientInventoryState[] = [
      {
        ingredient_id: 'ing-1',
        available_quantity: 4,
        available_unit: '个',
        status: 'in_stock',
      } as unknown as IngredientInventoryState,
    ];
    const initialRecipes = [missingRecipe];
    const updatedRecipes = [readyRecipe];
    const emptyItems: never[] = [];
    const emptyLogs: never[] = [];
    const emptyMatched: never[] = [];

    const { result, rerender } = renderHook(
      ({ inventoryStates, recipes }: { inventoryStates: IngredientInventoryState[]; recipes: Recipe[] }) =>
        useFoodWorkspaceData({
          foods,
          searchAwareFoods: foods,
          recipes,
          ingredients,
          inventoryItems: emptyItems,
          inventoryStates,
          mealLogs: emptyLogs,
          appliedFoodSearch: '',
          matchedFoodIds: emptyMatched,
          typeFilter: 'all',
          mealFilter: 'all',
          lensFilter: 'all',
          sceneFilter: 'all',
          governanceIssueFilter: 'all',
        }),
      { initialProps: { inventoryStates: emptyState, recipes: initialRecipes } },
    );

    const firstCards = result.current.recipeCards;
    expect(firstCards[0]?.availability).toBe('missing');

    rerender({ inventoryStates: stockedState, recipes: initialRecipes });
    expect(result.current.recipeCards).toBe(firstCards);

    rerender({ inventoryStates: stockedState, recipes: updatedRecipes });
    expect(result.current.recipeCards).not.toBe(firstCards);
    expect(result.current.recipeCards[0]?.availability).toBe('ready');
  });
});
