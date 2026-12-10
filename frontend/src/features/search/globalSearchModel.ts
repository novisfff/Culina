import type { Food, FoodPlanItem } from '../../api/types/food';
import type { Ingredient } from '../../api/types/inventory';
import type { Recipe } from '../../api/types/recipe';
import type { SearchEntityType, SearchResultItem } from '../../api/types/search';
import { readJsonStorage, removeStorage, writeJsonStorage } from '../../lib/storage';
import { FOOD_TYPE_LABELS, MEAL_TYPE_LABELS } from '../../lib/ui';
import { toInlineSummaryText } from '../../lib/noteText';

export type GlobalSearchResultTone = 'ingredient' | 'food' | 'recipe' | 'meal_plan';
export type GlobalSearchScopeKey = 'all' | SearchEntityType;

export type GlobalSearchScopeOption = {
  key: GlobalSearchScopeKey;
  label: string;
  fullLabel: string;
  scopes: SearchEntityType[];
  placeholder: string;
  emptyHint: string;
  icon?: 'leaf' | 'pot' | 'list' | 'calendar';
  tone?: GlobalSearchResultTone;
};

export const GLOBAL_SEARCH_ALL_SCOPES: SearchEntityType[] = ['ingredient', 'food', 'recipe', 'meal_plan'];

export const GLOBAL_SEARCH_SCOPE_OPTIONS: readonly GlobalSearchScopeOption[] = [
  {
    key: 'all',
    label: '全部',
    fullLabel: '全部内容',
    scopes: GLOBAL_SEARCH_ALL_SCOPES,
    placeholder: '搜索食材、食物、菜谱或计划',
    emptyHint: '支持按名称、主食材、存放位置或餐次备注检索',
  },
  {
    key: 'ingredient',
    label: '食材',
    fullLabel: '食材库存',
    scopes: ['ingredient'],
    placeholder: '搜食材名称、分类或存放位置…',
    emptyHint: '在食材库存中按名称、分类或存放位置查找',
    icon: 'leaf',
    tone: 'ingredient',
  },
  {
    key: 'food',
    label: '食物',
    fullLabel: '食物库',
    scopes: ['food'],
    placeholder: '搜常吃食物、外卖或成品速食…',
    emptyHint: '在食物库中按菜品名、口味或来源查找',
    icon: 'pot',
    tone: 'food',
  },
  {
    key: 'recipe',
    label: '菜谱',
    fullLabel: '家常菜谱',
    scopes: ['recipe'],
    placeholder: '搜菜名、主食材或做法小贴士…',
    emptyHint: '在家常菜谱中按菜名、主食材或做法查找',
    icon: 'list',
    tone: 'recipe',
  },
  {
    key: 'meal_plan',
    label: '计划',
    fullLabel: '餐食计划',
    scopes: ['meal_plan'],
    placeholder: '搜本周安排、日期或餐次备注…',
    emptyHint: '在餐食计划中按日期、餐次或备注查找',
    icon: 'calendar',
    tone: 'meal_plan',
  },
];

export function getGlobalSearchScopeOption(scope: GlobalSearchScopeKey): GlobalSearchScopeOption {
  return GLOBAL_SEARCH_SCOPE_OPTIONS.find((item) => item.key === scope) ?? GLOBAL_SEARCH_SCOPE_OPTIONS[0];
}

export const GLOBAL_SEARCH_RECENT_LIMIT = 6;
const GLOBAL_SEARCH_RECENT_PREFIX = 'culina-global-search-recent:';

export function buildGlobalSearchRecentStorageKey(familyId: string | null | undefined): string {
  const normalized = familyId?.trim();
  return `${GLOBAL_SEARCH_RECENT_PREFIX}${normalized || 'default'}`;
}

function normalizeRecentTerms(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const seen = new Set<string>();
  const normalized: string[] = [];
  for (const entry of value) {
    if (typeof entry !== 'string') continue;
    const trimmed = entry.trim();
    if (!trimmed) continue;
    const dedupeKey = trimmed.toLowerCase();
    if (seen.has(dedupeKey)) continue;
    seen.add(dedupeKey);
    normalized.push(trimmed);
    if (normalized.length >= GLOBAL_SEARCH_RECENT_LIMIT) break;
  }
  return normalized;
}

export function readRecentGlobalSearches(familyId: string | null | undefined): string[] {
  const key = buildGlobalSearchRecentStorageKey(familyId);
  return normalizeRecentTerms(readJsonStorage<unknown>(key, []));
}

export function pushRecentGlobalSearch(familyId: string | null | undefined, term: string): string[] {
  const trimmed = term.trim();
  const current = readRecentGlobalSearches(familyId);
  if (!trimmed) return current;
  const next = normalizeRecentTerms([trimmed, ...current]);
  writeJsonStorage(buildGlobalSearchRecentStorageKey(familyId), next);
  return next;
}

export function clearRecentGlobalSearches(familyId: string | null | undefined): string[] {
  removeStorage(buildGlobalSearchRecentStorageKey(familyId));
  return [];
}

export type HighlightSegment = {
  text: string;
  highlighted: boolean;
};

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

export function splitHighlightedText(text: string, query: string): HighlightSegment[] {
  if (!text) return [];
  const trimmed = query.trim();
  if (!trimmed) return [{ text, highlighted: false }];
  const pattern = new RegExp(`(${escapeRegExp(trimmed)})`, 'gi');
  const parts = text.split(pattern).filter((part) => part.length > 0);
  const lowerQuery = trimmed.toLowerCase();
  return parts.map((part) => ({
    text: part,
    highlighted: part.toLowerCase() === lowerQuery,
  }));
}

export type GlobalSearchResultView = {
  id: string;
  entityType: SearchEntityType;
  entityId: string;
  title: string;
  description: string;
  meta: string;
  typeLabel: string;
  tone: GlobalSearchResultTone;
  icon: 'leaf' | 'pot' | 'list' | 'calendar';
  imageUrl?: string;
  matchReasons: string[];
  item: SearchResultItem;
};

const TYPE_LABELS: Record<SearchEntityType, string> = {
  ingredient: '食材',
  food: '食物',
  recipe: '菜谱',
  meal_plan: '餐食计划',
};

const FOOD_PLAN_STATUS_LABELS: Record<string, string> = {
  planned: '待安排',
  cooked: '已完成',
  skipped: '已跳过',
};

function compactParts(parts: Array<string | number | null | undefined>) {
  return parts
    .map((part) => (typeof part === 'number' ? String(part) : part?.trim()))
    .filter(Boolean)
    .join(' · ');
}

function buildIngredientView(item: SearchResultItem): GlobalSearchResultView {
  const ingredient = item.entity as Ingredient;
  return {
    id: `${item.entity_type}:${item.entity_id}`,
    entityType: item.entity_type,
    entityId: item.entity_id,
    title: ingredient.name,
    description: compactParts([ingredient.category, ingredient.default_storage, ingredient.notes]) || '食材信息',
    meta: compactParts([ingredient.default_unit, ingredient.default_expiry_days ? `${ingredient.default_expiry_days} 天保质` : null]),
    typeLabel: TYPE_LABELS.ingredient,
    tone: 'ingredient',
    icon: 'leaf',
    imageUrl: ingredient.image?.url,
    matchReasons: item.match_reason.slice(0, 2),
    item,
  };
}

function buildFoodView(item: SearchResultItem): GlobalSearchResultView {
  const food = item.entity as Food;
  return {
    id: `${item.entity_type}:${item.entity_id}`,
    entityType: item.entity_type,
    entityId: item.entity_id,
    title: food.name,
    description:
      compactParts([
        FOOD_TYPE_LABELS[food.type],
        food.category,
        food.scene_tags?.[0],
        toInlineSummaryText(food.routine_note || food.notes),
      ]) || '食物信息',
    meta: compactParts(food.suitable_meal_types.slice(0, 2).map((mealType) => MEAL_TYPE_LABELS[mealType])),
    typeLabel: TYPE_LABELS.food,
    tone: 'food',
    icon: 'pot',
    imageUrl: food.images[0]?.url,
    matchReasons: item.match_reason.slice(0, 2),
    item,
  };
}

function buildRecipeView(item: SearchResultItem): GlobalSearchResultView {
  const recipe = item.entity as Recipe;
  return {
    id: `${item.entity_type}:${item.entity_id}`,
    entityType: item.entity_type,
    entityId: item.entity_id,
    title: recipe.title,
    description:
      compactParts([
        `${recipe.servings} 人份`,
        recipe.prep_minutes ? `${recipe.prep_minutes} 分钟` : null,
        recipe.scene_tags?.[0],
        recipe.tips,
      ]) || '菜谱信息',
    meta: compactParts(recipe.ingredient_items.slice(0, 3).map((entry) => entry.ingredient_name)),
    typeLabel: TYPE_LABELS.recipe,
    tone: 'recipe',
    icon: 'list',
    imageUrl: recipe.images[0]?.url,
    matchReasons: item.match_reason.slice(0, 2),
    item,
  };
}

function buildMealPlanView(item: SearchResultItem): GlobalSearchResultView {
  const plan = item.entity as FoodPlanItem;
  const mealLabel = MEAL_TYPE_LABELS[plan.meal_type] ?? plan.meal_type;
  const statusLabel = FOOD_PLAN_STATUS_LABELS[plan.status] ?? plan.status;
  return {
    id: `${item.entity_type}:${item.entity_id}`,
    entityType: item.entity_type,
    entityId: item.entity_id,
    title: plan.food_name || plan.recipe_title || plan.note || '餐食计划',
    description: compactParts([plan.plan_date, mealLabel, statusLabel, plan.note]) || '餐食计划',
    meta: compactParts([plan.recipe_title, FOOD_TYPE_LABELS[plan.food_type as keyof typeof FOOD_TYPE_LABELS]]),
    typeLabel: TYPE_LABELS.meal_plan,
    tone: 'meal_plan',
    icon: 'calendar',
    matchReasons: item.match_reason.slice(0, 2),
    item,
  };
}

export function buildGlobalSearchResultView(item: SearchResultItem): GlobalSearchResultView {
  if (item.entity_type === 'ingredient') return buildIngredientView(item);
  if (item.entity_type === 'food') return buildFoodView(item);
  if (item.entity_type === 'meal_plan') return buildMealPlanView(item);
  return buildRecipeView(item);
}
