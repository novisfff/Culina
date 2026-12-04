import type {
  Difficulty,
  Ingredient,
  MediaAsset,
  Recipe,
  RecipeAvailabilitySummary,
  RecipeIngredient,
} from '../../api/types/recipe';
import type { Food } from '../../api/types/food';
import type { MealLog } from '../../api/types/meal';

export type RecipeWorkspaceView = 'library' | 'cookable' | 'detail' | 'create' | 'edit' | 'cook';
export type RecipeAvailability = 'ready' | 'partial' | 'missing';
export type RecipeQuickFilter = 'all' | 'recommend' | 'ready' | 'missing' | 'common' | 'favorite' | 'quick';
export type RecipeSortMode = 'recommend' | 'updated' | 'time' | 'availability' | 'difficulty';

export type RecipeShortageViewModel = {
  recipeIngredientId?: string | null;
  ingredientId?: string | null;
  ingredientName: string;
  requiredQuantity: number;
  availableQuantity: number;
  missingQuantity: number;
  unit: string;
  shortageType?: 'quantity' | 'presence';
};

export type RecipeIngredientAvailability = {
  item: RecipeIngredient;
  ingredient: Ingredient | null;
  requiredQuantity: number;
  availableQuantity: number;
  missingQuantity: number;
  unit: string;
  shortageType?: 'quantity' | 'presence';
  ready: boolean;
};

export type RecipeCardViewModel = {
  recipe: Recipe;
  coverUrl?: string;
  coverAsset?: MediaAsset;
  availability: RecipeAvailability;
  availabilityKnown?: boolean;
  availabilityLabel: string;
  availabilityDetail: string;
  availabilityScore: number;
  shortages: RecipeShortageViewModel[];
  ingredientAvailability: RecipeIngredientAvailability[];
  ingredientPreview: string[];
  hiddenIngredientCount: number;
  linkedFood: Food | null;
  mealUsageCount: number;
  lastUsedAt: string | null;
  searchText: string;
  updatedAt: string;
};

export const DIFFICULTY_LABELS: Record<Difficulty, string> = {
  easy: '简单',
  medium: '中等',
  hard: '复杂',
};

function roundQuantity(value: number) {
  return Number(value.toFixed(2));
}

function formatQuantity(value: number) {
  return String(roundQuantity(value));
}

function getRecipeMealUsage(recipe: Recipe, foods: Food[], mealLogs: MealLog[]) {
  const linkedFoodIds = new Set(foods.filter((food) => food.recipe_id === recipe.id).map((food) => food.id));
  if (linkedFoodIds.size === 0) {
    return { count: 0, lastUsedAt: null };
  }
  const usedLogs = mealLogs.filter((log) => log.food_entries.some((entry) => linkedFoodIds.has(entry.food_id)));
  const lastUsedAt = usedLogs
    .map((log) => log.date)
    .sort((left, right) => right.localeCompare(left))[0] ?? null;
  return { count: usedLogs.length, lastUsedAt };
}

function normalizeShortageType(value: string | undefined): 'quantity' | 'presence' {
  return value === 'presence' ? 'presence' : 'quantity';
}

function projectServerAvailability(
  recipe: Recipe,
  ingredientById: ReadonlyMap<string, Ingredient>,
  serverAvailability: RecipeAvailabilitySummary | null | undefined,
): {
  availability: RecipeAvailability;
  availabilityKnown: boolean;
  availabilityLabel: string;
  availabilityDetail: string;
  availabilityScore: number;
  shortages: RecipeShortageViewModel[];
  ingredientAvailability: RecipeIngredientAvailability[];
} {
  if (!serverAvailability) {
    const ingredientAvailability: RecipeIngredientAvailability[] = recipe.ingredient_items.map((item) => ({
      item,
      ingredient: item.ingredient_id ? ingredientById.get(item.ingredient_id) ?? null : null,
      requiredQuantity: item.quantity,
      availableQuantity: 0,
      missingQuantity: 0,
      unit: item.unit,
      ready: false,
    }));
    return {
      availability: 'missing',
      availabilityKnown: false,
      availabilityLabel: '暂无法判断',
      availabilityDetail: '库存状态待更新',
      availabilityScore: 0,
      shortages: [],
      ingredientAvailability,
    };
  }

  const shortages: RecipeShortageViewModel[] = serverAvailability.shortages.map((shortage) => ({
    recipeIngredientId: shortage.recipe_ingredient_id ?? null,
    ingredientId: shortage.ingredient_id ?? null,
    ingredientName: shortage.ingredient_name,
    requiredQuantity: roundQuantity(shortage.required_quantity),
    availableQuantity: roundQuantity(shortage.available_quantity),
    missingQuantity: roundQuantity(shortage.missing_quantity),
    unit: shortage.unit,
    shortageType: normalizeShortageType(shortage.shortage_type),
  }));

  const shortageByRecipeIngredientId = new Map<string, { shortage: RecipeShortageViewModel; index: number }>();
  shortages.forEach((shortage, index) => {
    if (shortage.recipeIngredientId && !shortageByRecipeIngredientId.has(shortage.recipeIngredientId)) {
      shortageByRecipeIngredientId.set(shortage.recipeIngredientId, { shortage, index });
    }
  });
  const usedShortageIndices = new Set<number>();

  const ingredientAvailability: RecipeIngredientAvailability[] = recipe.ingredient_items.map((item) => {
    const ingredient = item.ingredient_id ? ingredientById.get(item.ingredient_id) ?? null : null;
    let matched: RecipeShortageViewModel | null = null;
    const direct = shortageByRecipeIngredientId.get(item.id);
    if (direct && !usedShortageIndices.has(direct.index)) {
      usedShortageIndices.add(direct.index);
      matched = direct.shortage;
    } else {
      const fallbackIndex = shortages.findIndex((shortage, index) => {
        if (usedShortageIndices.has(index) || shortage.recipeIngredientId) {
          return false;
        }
        if (item.ingredient_id && shortage.ingredientId) {
          return shortage.ingredientId === item.ingredient_id;
        }
        return !item.ingredient_id && !shortage.ingredientId && shortage.ingredientName === item.ingredient_name;
      });
      if (fallbackIndex >= 0) {
        usedShortageIndices.add(fallbackIndex);
        matched = shortages[fallbackIndex] ?? null;
      }
    }

    if (matched) {
      return {
        item,
        ingredient,
        requiredQuantity: matched.requiredQuantity,
        availableQuantity: matched.availableQuantity,
        missingQuantity: matched.missingQuantity,
        unit: matched.unit,
        shortageType: matched.shortageType,
        ready: false,
      };
    }

    return {
      item,
      ingredient,
      requiredQuantity: roundQuantity(item.quantity),
      availableQuantity: roundQuantity(item.quantity),
      missingQuantity: 0,
      unit: item.unit,
      ready: true,
    };
  });

  const availability: RecipeAvailability = serverAvailability.availability;
  const availabilityScore = serverAvailability.availability_score;
  const availabilityLabel =
    availability === 'ready'
      ? '可直接做'
      : availability === 'partial'
        ? `缺少 ${shortages.length} 项`
        : '库存不足';
  const availabilityDetail =
    availability === 'ready'
      ? '现有库存可以覆盖主要用料'
      : shortages.length > 0
        ? `${shortages.map((item) => item.ingredientName).slice(0, 2).join('、')} 需要补齐`
        : '库存信息待更新';

  return {
    availability,
    availabilityKnown: true,
    availabilityLabel,
    availabilityDetail,
    availabilityScore,
    shortages,
    ingredientAvailability,
  };
}

export function buildRecipeCards(
  recipes: Recipe[],
  ingredients: Ingredient[],
  mealLogs: MealLog[],
  foods: Food[],
): RecipeCardViewModel[] {
  const ingredientById = new Map(ingredients.map((entry) => [entry.id, entry]));
  return recipes.map((recipe) => {
    const projected = projectServerAvailability(recipe, ingredientById, recipe.availability);
    const { count, lastUsedAt } = getRecipeMealUsage(recipe, foods, mealLogs);
    const linkedFood = foods.find((food) => food.recipe_id === recipe.id) ?? null;
    const ingredientPreview = recipe.ingredient_items
      .slice(0, 4)
      .map((item) => `${item.ingredient_name} ${formatQuantity(item.quantity)} ${item.unit}`);

    return {
      recipe,
      coverUrl: recipe.images[0]?.url,
      coverAsset: recipe.images[0],
      availability: projected.availability,
      availabilityKnown: projected.availabilityKnown,
      availabilityLabel: projected.availabilityLabel,
      availabilityDetail: projected.availabilityDetail,
      availabilityScore: projected.availabilityScore,
      shortages: projected.shortages,
      ingredientAvailability: projected.ingredientAvailability,
      ingredientPreview,
      hiddenIngredientCount: Math.max(recipe.ingredient_items.length - 4, 0),
      linkedFood,
      mealUsageCount: count,
      lastUsedAt,
      searchText: [
        recipe.title,
        recipe.tips,
        recipe.ingredient_items.map((item) => `${item.ingredient_name} ${item.note}`).join(' '),
      ]
        .join(' ')
        .toLowerCase(),
      updatedAt: recipe.updated_at,
    };
  });
}
