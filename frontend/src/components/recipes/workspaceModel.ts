import type {
  Difficulty,
  Ingredient,
  InventoryItem,
  MediaAsset,
  Recipe,
  RecipeIngredient,
} from '../../api/types/recipe';
import type { IngredientInventoryState } from '../../api/types/inventory';
import type {
  Food,
  FoodPlanItem,
} from '../../api/types/food';
import type {
  MealLog,
} from '../../api/types/meal';
import { getIngredientAvailableQuantityInDefault, convertQuantityToDefaultUnit } from '../../lib/ingredientUnits';
import { tracksIngredientQuantity } from '../../lib/ingredientTracking';
import { isIngredientInventoryItem } from '../../features/inventory/inventoryActionModel';
import { addDateKeyDays, daysBetweenDateKeys, getWeekRange, parseDateKey, todayKey } from '../../lib/date';

export type RecipeWorkspaceView = 'library' | 'cookable' | 'detail' | 'create' | 'edit' | 'cook';
export type RecipeAvailability = 'ready' | 'partial' | 'missing';
export type RecipeQuickFilter = 'all' | 'recommend' | 'ready' | 'missing' | 'common' | 'favorite' | 'quick';
export type RecipeSortMode = 'recommend' | 'updated' | 'time' | 'availability' | 'difficulty';

export type RecipeShortageViewModel = {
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

export type RecipeWorkspaceMetrics = {
  total: number;
  ready: number;
  partial: number;
  missing: number;
  quick: number;
};

export type RecipeDiscoverySection = {
  title: string;
  description: string;
  cards: RecipeCardViewModel[];
};

export type RecipePlanDayViewModel = {
  date: string;
  label: string;
  items: FoodPlanItem[];
};

export type RecipeHomeViewModel = {
  recentlyCooked: RecipeCardViewModel[];
  weeklyTop: Array<{ card: RecipeCardViewModel; count: number }>;
  quickRecipes: RecipeCardViewModel[];
  favoriteCards: RecipeCardViewModel[];
  recommendedCards: RecipeCardViewModel[];
  popularCategories: Array<{ name: string; count: number }>;
  planDays: RecipePlanDayViewModel[];
  favoriteRecipeIds: Set<string>;
};

export const DIFFICULTY_LABELS: Record<Difficulty, string> = {
  easy: '简单',
  medium: '中等',
  hard: '复杂',
};

const DIFFICULTY_WEIGHT: Record<Difficulty, number> = {
  easy: 1,
  medium: 2,
  hard: 3,
};

const DAY_LABELS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

export { addDateKeyDays };

export function getRecipeWeekRange(dateKey = todayKey()) {
  return getWeekRange(dateKey);
}

function isDateInRange(dateKey: string, start: string, end: string) {
  return dateKey >= start && dateKey <= end;
}

function getRecipeIdForFood(foodId: string, foods: Food[]) {
  return foods.find((food) => food.id === foodId)?.recipe_id ?? null;
}

function getMealLogRecipeIds(log: MealLog, foods: Food[]) {
  return log.food_entries
    .map((entry) => getRecipeIdForFood(entry.food_id, foods))
    .filter((recipeId): recipeId is string => Boolean(recipeId));
}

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

function buildIngredientAvailability(
  recipe: Recipe,
  ingredients: Ingredient[],
  inventoryItems: InventoryItem[],
  inventoryStates: IngredientInventoryState[] = []
): RecipeIngredientAvailability[] {
  return recipe.ingredient_items.map((item) => {
    const ingredient = item.ingredient_id ? ingredients.find((entry) => entry.id === item.ingredient_id) ?? null : null;
    if (!ingredient) {
      return {
        item,
        ingredient: null,
        requiredQuantity: item.quantity,
        availableQuantity: 0,
        missingQuantity: item.quantity,
        unit: item.unit,
        ready: false,
      };
    }

    if (!tracksIngredientQuantity(ingredient)) {
      const today = todayKey();
      const presenceState = inventoryStates.find((state) => state.ingredient_id === ingredient.id);
      const hasPresence = presenceState
        ? presenceState.availability_level !== 'absent' && (!presenceState.expiry_date || presenceState.expiry_date >= today)
        : inventoryItems.some((inventory) => {
            if (!isIngredientInventoryItem(inventory) || inventory.ingredient_id !== ingredient.id) {
              return false;
            }
            if (inventory.expiry_date && inventory.expiry_date < today) {
              return false;
            }
            return inventory.quantity - (inventory.disposed_quantity ?? 0) > 0;
          });
      return {
        item,
        ingredient,
        requiredQuantity: item.quantity,
        availableQuantity: hasPresence ? item.quantity : 0,
        missingQuantity: hasPresence ? 0 : item.quantity,
        unit: item.unit,
        shortageType: hasPresence ? undefined : 'presence',
        ready: hasPresence,
      };
    }

    const requiredInDefault = convertQuantityToDefaultUnit(ingredient, item.quantity, item.unit);
    const availableInDefault = getIngredientAvailableQuantityInDefault(
      ingredient,
      inventoryItems.filter((inventory) => isIngredientInventoryItem(inventory) && inventory.ingredient_id === ingredient.id),
      { excludeExpiredAt: todayKey() }
    );
    if (requiredInDefault === null) {
      return {
        item,
        ingredient,
        requiredQuantity: item.quantity,
        availableQuantity: 0,
        missingQuantity: item.quantity,
        unit: item.unit,
        shortageType: 'quantity',
        ready: false,
      };
    }

    const missingInDefault = Math.max(requiredInDefault - availableInDefault, 0);
    return {
      item,
      ingredient,
      requiredQuantity: requiredInDefault,
      availableQuantity: roundQuantity(availableInDefault),
      missingQuantity: roundQuantity(missingInDefault),
      unit: ingredient.default_unit,
      shortageType: missingInDefault > 0 ? 'quantity' : undefined,
      ready: missingInDefault <= 0,
    };
  });
}

export function buildRecipeCards(
  recipes: Recipe[],
  ingredients: Ingredient[],
  inventoryItems: InventoryItem[],
  mealLogs: MealLog[],
  foods: Food[],
  inventoryStates: IngredientInventoryState[] = []
): RecipeCardViewModel[] {
  return recipes.map((recipe) => {
    const ingredientAvailability = buildIngredientAvailability(recipe, ingredients, inventoryItems, inventoryStates);
    const shortages = ingredientAvailability
      .filter((item) => !item.ready)
      .map((item) => ({
        ingredientId: item.item.ingredient_id,
        ingredientName: item.item.ingredient_name,
        requiredQuantity: item.requiredQuantity,
        availableQuantity: item.availableQuantity,
        missingQuantity: item.missingQuantity,
        unit: item.unit,
        shortageType: item.shortageType,
      }));
    const readyCount = ingredientAvailability.filter((item) => item.ready).length;
    const availabilityScore =
      ingredientAvailability.length === 0 ? 0 : readyCount / ingredientAvailability.length;
    const availability: RecipeAvailability =
      shortages.length === 0 ? 'ready' : availabilityScore >= 0.5 ? 'partial' : 'missing';
    const { count, lastUsedAt } = getRecipeMealUsage(recipe, foods, mealLogs);
    const linkedFood = foods.find((food) => food.recipe_id === recipe.id) ?? null;
    const ingredientPreview = recipe.ingredient_items
      .slice(0, 4)
      .map((item) => `${item.ingredient_name} ${formatQuantity(item.quantity)} ${item.unit}`);

    return {
      recipe,
      coverUrl: recipe.images[0]?.url,
      coverAsset: recipe.images[0],
      availability,
      availabilityLabel:
        availability === 'ready' ? '可直接做' : availability === 'partial' ? `缺少 ${shortages.length} 项` : '库存不足',
      availabilityDetail:
        availability === 'ready'
          ? '现有库存可以覆盖主要用料'
          : `${shortages.map((item) => item.ingredientName).slice(0, 2).join('、')} 需要补齐`,
      availabilityScore,
      shortages,
      ingredientAvailability,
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

export function buildRecipeMetrics(cards: RecipeCardViewModel[]): RecipeWorkspaceMetrics {
  return {
    total: cards.length,
    ready: cards.filter((card) => card.availability === 'ready').length,
    partial: cards.filter((card) => card.availability === 'partial').length,
    missing: cards.filter((card) => card.availability === 'missing').length,
    quick: cards.filter((card) => card.recipe.prep_minutes <= 20).length,
  };
}

export function getRecipeSceneFilters(cards: RecipeCardViewModel[]) {
  return [...new Set(cards.flatMap((card) => card.recipe.scene_tags ?? []).filter(Boolean))].sort((left, right) =>
    left.localeCompare(right, 'zh-CN')
  );
}

export function filterRecipeCards(
  cards: RecipeCardViewModel[],
  options: {
    search: string;
    quickFilter: RecipeQuickFilter;
    sceneFilter: string;
    difficultyFilter: 'all' | Difficulty;
    sortMode: RecipeSortMode;
    matchedRecipeIds?: readonly string[];
  }
) {
  const search = options.search.trim().toLowerCase();
  const matchedIdSet = new Set(options.matchedRecipeIds ?? []);
  const filtered = cards.filter((card) => {
    const searchMatch = !search || matchedIdSet.has(card.recipe.id) || card.searchText.includes(search);
    const quickMatch =
      options.quickFilter === 'all' ||
      options.quickFilter === 'recommend' ||
      (options.quickFilter === 'ready' && card.availability === 'ready') ||
      (options.quickFilter === 'missing' && card.availability !== 'ready') ||
      (options.quickFilter === 'common' &&
        (card.mealUsageCount > 0 || card.linkedFood?.favorite)) ||
      (options.quickFilter === 'favorite' && Boolean(card.linkedFood?.favorite)) ||
      (options.quickFilter === 'quick' && card.recipe.prep_minutes <= 20);
    const sceneMatch = options.sceneFilter === 'all';
    const difficultyMatch = options.difficultyFilter === 'all' || card.recipe.difficulty === options.difficultyFilter;
    return searchMatch && quickMatch && sceneMatch && difficultyMatch;
  });

  return [...filtered].sort((left, right) => {
    if (options.sortMode === 'recommend') {
      return 0;
    }
    if (options.sortMode === 'time') {
      return left.recipe.prep_minutes - right.recipe.prep_minutes || right.updatedAt.localeCompare(left.updatedAt);
    }
    if (options.sortMode === 'availability') {
      return right.availabilityScore - left.availabilityScore || right.updatedAt.localeCompare(left.updatedAt);
    }
    if (options.sortMode === 'difficulty') {
      return DIFFICULTY_WEIGHT[left.recipe.difficulty] - DIFFICULTY_WEIGHT[right.recipe.difficulty];
    }
    return right.updatedAt.localeCompare(left.updatedAt);
  });
}

export function buildRecipeHomeViewModel(
  cards: RecipeCardViewModel[],
  planItems: FoodPlanItem[],
  mealLogs: MealLog[],
  foods: Food[],
  dateKey = todayKey()
): RecipeHomeViewModel {
  const favoriteRecipeIds = new Set(cards.filter((card) => card.linkedFood?.favorite).map((card) => card.recipe.id));
  const cardByRecipeId = new Map(cards.map((card) => [card.recipe.id, card]));
  const { start, end } = getRecipeWeekRange(dateKey);

  const recentlyCooked: RecipeCardViewModel[] = [];
  const seenRecent = new Set<string>();
  [...mealLogs]
    .sort((left, right) => right.date.localeCompare(left.date) || right.created_at.localeCompare(left.created_at))
    .forEach((log) => {
      getMealLogRecipeIds(log, foods).forEach((recipeId) => {
        const card = cardByRecipeId.get(recipeId);
        if (card && !seenRecent.has(recipeId)) {
          seenRecent.add(recipeId);
          recentlyCooked.push(card);
        }
      });
    });

  const weeklyCount = new Map<string, number>();
  mealLogs
    .filter((log) => isDateInRange(log.date, start, end))
    .forEach((log) => {
      getMealLogRecipeIds(log, foods).forEach((recipeId) => {
        weeklyCount.set(recipeId, (weeklyCount.get(recipeId) ?? 0) + 1);
      });
    });

  const weeklyTop = [...weeklyCount.entries()]
    .map(([recipeId, count]) => ({ card: cardByRecipeId.get(recipeId), count }))
    .filter((item): item is { card: RecipeCardViewModel; count: number } => Boolean(item.card))
    .sort((left, right) => right.count - left.count || right.card.updatedAt.localeCompare(left.card.updatedAt))
    .slice(0, 3);

  const favoriteCards = cards
    .filter((card) => card.linkedFood?.favorite)
    .sort((left, right) => right.updatedAt.localeCompare(left.updatedAt));

  const quickRecipes = cards
    .filter((card) => card.recipe.prep_minutes <= 20)
    .sort((left, right) => left.recipe.prep_minutes - right.recipe.prep_minutes || right.updatedAt.localeCompare(left.updatedAt));

  const plannedSoonRecipeIds = new Set(
    planItems
      .filter((item) => item.status === 'planned' && item.plan_date >= dateKey && item.plan_date <= addDateKeyDays(dateKey, 2))
      .map((item) => item.recipe_id)
      .filter((recipeId): recipeId is string => Boolean(recipeId))
  );
  const getLastUsedDateKey = (card: RecipeCardViewModel) =>
    [card.lastUsedAt, ...card.recipe.cook_logs.map((log) => log.cook_date)]
      .filter((value): value is string => Boolean(value))
      .sort((left, right) => right.localeCompare(left))[0] ?? null;
  const getRatingBonus = (card: RecipeCardViewModel) => {
    const ratings = card.recipe.cook_logs.map((log) => log.rating).filter((rating): rating is number => typeof rating === 'number');
    if (ratings.length === 0) return 0;
    return (ratings.reduce((sum, rating) => sum + rating, 0) / ratings.length) * 8;
  };
  const recommendedCards = [...cards].sort((left, right) => {
    const score = (card: RecipeCardViewModel) => {
      const lastUsedDateKey = getLastUsedDateKey(card);
      const daysSinceUsed = lastUsedDateKey ? daysBetweenDateKeys(dateKey, lastUsedDateKey) : null;
      const recentPenalty =
        daysSinceUsed === null ? 0 : daysSinceUsed <= 0 ? 200 : daysSinceUsed <= 2 ? 80 : daysSinceUsed <= 7 ? 25 : 0;
      const availabilityBand = card.availability === 'ready' ? 40 : card.availability === 'partial' ? 15 : 0;
      return (
        (favoriteRecipeIds.has(card.recipe.id) ? 120 : 0) +
        card.availabilityScore * 100 +
        availabilityBand +
        Math.min(card.mealUsageCount * 15, 60) +
        (card.recipe.prep_minutes <= 20 ? 20 : card.recipe.prep_minutes <= 35 ? 10 : 0) +
        (card.recipe.difficulty === 'easy' ? 10 : card.recipe.difficulty === 'medium' ? 4 : 0) +
        getRatingBonus(card) -
        recentPenalty -
        (plannedSoonRecipeIds.has(card.recipe.id) ? 60 : 0)
      );
    };
    return score(right) - score(left) || right.updatedAt.localeCompare(left.updatedAt);
  });

  const categoryCounts = new Map<string, number>();
  cards.forEach((card) => {
    const tags = (card.recipe.scene_tags ?? []).length > 0 ? card.recipe.scene_tags ?? [] : ['家庭日常'];
    tags.forEach((tag) => categoryCounts.set(tag, (categoryCounts.get(tag) ?? 0) + 1));
  });
  const popularCategories = [...categoryCounts.entries()]
    .map(([name, count]) => ({ name, count }))
    .sort((left, right) => right.count - left.count || left.name.localeCompare(right.name, 'zh-CN'))
    .slice(0, 8);

  const planDays = Array.from({ length: 7 }, (_, index) => {
    const date = addDateKeyDays(start, index);
    const day = parseDateKey(date).getDay();
    return {
      date,
      label: DAY_LABELS[day],
      items: planItems.filter((item) => item.plan_date === date),
    };
  });

  return {
    recentlyCooked: recentlyCooked.slice(0, 4),
    weeklyTop,
    quickRecipes: quickRecipes.slice(0, 6),
    favoriteCards,
    recommendedCards,
    popularCategories,
    planDays,
    favoriteRecipeIds,
  };
}
