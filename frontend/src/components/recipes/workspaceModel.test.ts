import { describe, expect, it } from 'vitest';
import type { Food, Ingredient, MealLog, Recipe } from '../../api/types';
import { buildRecipeCards } from './workspaceModel';

const tomato: Ingredient = {
  id: 'ingredient-tomato',
  family_id: 'family-1',
  name: '番茄',
  category: '蔬菜',
  default_unit: '个',
  unit_conversions: [],
  default_storage: '冷藏',
  default_expiry_mode: 'days',
  default_expiry_days: 5,
  notes: '',
  created_at: '2026-05-01T00:00:00Z',
  updated_at: '2026-05-01T00:00:00Z',
};

const scallion: Ingredient = {
  id: 'ingredient-scallion',
  family_id: 'family-1',
  name: '小葱',
  category: '调料',
  default_unit: 'g',
  unit_conversions: [{ unit: 'kg', ratio_to_default: 1000 }],
  default_storage: '冷藏',
  default_expiry_mode: 'none',
  notes: '',
  created_at: '2026-05-01T00:00:00Z',
  updated_at: '2026-05-01T00:00:00Z',
};

const salt: Ingredient = {
  id: 'ingredient-salt',
  family_id: 'family-1',
  name: '食盐',
  category: '调料',
  default_unit: 'g',
  unit_conversions: [],
  quantity_tracking_mode: 'not_track_quantity',
  default_storage: '常温',
  default_expiry_mode: 'none',
  notes: '',
  created_at: '2026-05-01T00:00:00Z',
  updated_at: '2026-05-01T00:00:00Z',
};

const foods: Food[] = [
  {
    id: 'food-ready',
    family_id: 'family-1',
    name: '快手番茄炒蛋',
    type: 'selfMade',
    category: '家常菜',
    flavor_tags: ['番茄'],
    suitable_meal_types: ['lunch', 'dinner'],
    source_name: '家里常做',
    purchase_source: '',
    scene: '',
    images: [],
    notes: '',
    routine_note: '',
    stock_quantity: null,
    stock_unit: '份',
    storage_location: '',
    favorite: true,
    recipe_id: 'recipe-ready',
    row_version: 1,
    created_at: '2026-05-01T00:00:00Z',
    updated_at: '2026-05-10T00:00:00Z',
  },
];

const mealLogs: MealLog[] = [
  {
    id: 'log-1',
    family_id: 'family-1',
    date: '2026-05-12',
    meal_type: 'dinner',
    food_entries: [{ id: 'e-1', food_id: 'food-ready', food_name: '快手番茄炒蛋', servings: 2, note: '', rating: null }],
    participant_user_ids: ['user-1'],
    notes: '',
    mood: '满意',
    photos: [],
    row_version: 1,
    created_at: '2026-05-12T18:00:00Z',
    updated_at: '2026-05-12T18:00:00Z',
  },
];

describe('recipe workspace model (server availability SSOT)', () => {
  it('projects ready, partial, and missing availability directly from backend recipe.availability', () => {
    const readyRecipe: Recipe = {
      id: 'recipe-ready',
      family_id: 'family-1',
      title: '快手番茄炒蛋',
      servings: 2,
      prep_minutes: 15,
      difficulty: 'easy',
      ingredient_items: [
        { id: 'ri-1', ingredient_id: tomato.id, ingredient_name: '番茄', quantity: 2, unit: '个', note: '' },
      ],
      steps: [{ id: 's-1', title: '炒制', text: '翻炒出锅' }],
      tips: '',
      scene_tags: ['快手菜'],
      images: [],
      cook_logs: [],
      availability: {
        recipe_id: 'recipe-ready',
        availability: 'ready',
        availability_score: 1,
        ready_count: 1,
        total_count: 1,
        shortages: [],
      },
      row_version: 1,
      created_at: '2026-05-01T00:00:00Z',
      updated_at: '2026-05-11T00:00:00Z',
    };
    const missingRecipe: Recipe = {
      ...readyRecipe,
      id: 'recipe-missing',
      title: '缺料面',
      ingredient_items: [
        { id: 'ri-2', ingredient_id: salt.id, ingredient_name: '食盐', quantity: 2, unit: 'g', note: '' },
      ],
      availability: {
        recipe_id: 'recipe-missing',
        availability: 'missing',
        availability_score: 0,
        ready_count: 0,
        total_count: 1,
        shortages: [
          {
            recipe_ingredient_id: 'ri-2',
            ingredient_id: salt.id,
            ingredient_name: '食盐',
            required_quantity: 2,
            available_quantity: 0,
            missing_quantity: 2,
            unit: 'g',
            shortage_type: 'presence',
          },
        ],
      },
    };

    const cards = buildRecipeCards([readyRecipe, missingRecipe], [tomato, salt], mealLogs, foods);
    const readyCard = cards.find((card) => card.recipe.id === 'recipe-ready');
    const missingCard = cards.find((card) => card.recipe.id === 'recipe-missing');

    expect(readyCard).toMatchObject({
      availability: 'ready',
      availabilityLabel: '可直接做',
      availabilityScore: 1,
      shortages: [],
      mealUsageCount: 1,
      lastUsedAt: '2026-05-12',
    });
    expect(readyCard?.ingredientAvailability[0]).toMatchObject({
      ready: true,
      missingQuantity: 0,
      ingredient: tomato,
    });

    expect(missingCard).toMatchObject({
      availability: 'missing',
      availabilityLabel: '库存不足',
      availabilityScore: 0,
    });
    expect(missingCard?.shortages[0]).toMatchObject({
      recipeIngredientId: 'ri-2',
      ingredientId: salt.id,
      shortageType: 'presence',
      missingQuantity: 2,
      unit: 'g',
    });
    expect(missingCard?.ingredientAvailability[0]).toMatchObject({
      ready: false,
      shortageType: 'presence',
      missingQuantity: 2,
    });
  });

  it('maps duplicate recipe ingredients 1-to-1 using recipe_ingredient_id', () => {
    const duplicateRecipe: Recipe = {
      id: 'recipe-dup',
      family_id: 'family-1',
      title: '葱油拌面',
      servings: 2,
      prep_minutes: 15,
      difficulty: 'easy',
      ingredient_items: [
        { id: 'ri-scallion-1', ingredient_id: scallion.id, ingredient_name: '小葱', quantity: 10, unit: 'g', note: '爆香' },
        { id: 'ri-scallion-2', ingredient_id: scallion.id, ingredient_name: '小葱', quantity: 5, unit: 'g', note: '撒面' },
      ],
      steps: [{ id: 's-1', title: '拌面', text: '泼油拌面' }],
      tips: '',
      scene_tags: [],
      images: [],
      cook_logs: [],
      availability: {
        recipe_id: 'recipe-dup',
        availability: 'partial',
        availability_score: 0.5,
        ready_count: 1,
        total_count: 2,
        shortages: [
          {
            recipe_ingredient_id: 'ri-scallion-2',
            ingredient_id: scallion.id,
            ingredient_name: '小葱',
            required_quantity: 5,
            available_quantity: 2,
            missing_quantity: 3,
            unit: 'g',
            shortage_type: 'quantity',
          },
        ],
      },
      row_version: 1,
      created_at: '2026-05-01T00:00:00Z',
      updated_at: '2026-05-11T00:00:00Z',
    };

    const [card] = buildRecipeCards([duplicateRecipe], [scallion], [], []);
    expect(card?.availability).toBe('partial');
    expect(card?.availabilityLabel).toBe('缺少 1 项');
    expect(card?.ingredientAvailability[0]).toMatchObject({
      ready: true,
      missingQuantity: 0,
    });
    expect(card?.ingredientAvailability[1]).toMatchObject({
      ready: false,
      availableQuantity: 2,
      missingQuantity: 3,
      unit: 'g',
    });
  });

  it('renders neutral fallback state when server availability is absent (e.g. archived recipe)', () => {
    const archivedRecipe: Recipe = {
      id: 'recipe-archived',
      family_id: 'family-1',
      title: '旧菜谱',
      servings: 2,
      prep_minutes: 10,
      difficulty: 'easy',
      ingredient_items: [
        { id: 'ri-1', ingredient_id: tomato.id, ingredient_name: '番茄', quantity: 2, unit: '个', note: '' },
      ],
      steps: [],
      tips: '',
      scene_tags: [],
      images: [],
      cook_logs: [],
      availability: null,
      archived_at: '2026-05-12T00:00:00Z',
      row_version: 2,
      created_at: '2026-05-01T00:00:00Z',
      updated_at: '2026-05-12T00:00:00Z',
    };

    const [card] = buildRecipeCards([archivedRecipe], [tomato], [], []);
    expect(card).toMatchObject({
      availability: 'missing',
      availabilityLabel: '暂无法判断',
      availabilityDetail: '库存状态待更新',
      availabilityScore: 0,
      shortages: [],
    });
    expect(card?.ingredientAvailability[0]?.ready).toBe(false);
  });
});
