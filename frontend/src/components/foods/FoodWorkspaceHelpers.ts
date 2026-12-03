import type { Food, FoodType, Ingredient, InventoryItem, MealType, Recipe } from '../../api/types/food';
import type { IngredientInventoryState } from '../../api/types/inventory';
import type { MealLog } from '../../api/types/meal';
import { todayKey } from '../../lib/date';
import { formatFoodStockAmount } from '../../lib/foodStockQuantity';
import { MEAL_TYPE_LABELS, formatDate, getFoodCover } from '../../lib/ui';
import {
  buildFoodConfirmation,
  type InventoryConfirmationTone,
} from '../ingredients/workspaceModel';
import { buildRecipeCards, type RecipeCardViewModel } from '../recipes/workspaceModel';
import { FOOD_GOVERNANCE_ISSUE_OPTIONS, type FoodGovernanceIssue, type FoodWorkspaceLens } from './FoodWorkspaceOptions';
import { normalizeFormFoodType } from './FoodWorkspaceModel';

export type NormalizedFoodType = Exclude<FoodType, 'packaged'>;

export type FoodRelationViewModel = {
  linkedRecipeCard: RecipeCardViewModel | null;
  usage: { count: number; last: string | null };
  lastMealLog: MealLog | null;
  relationFacts: Array<{ label: string; value: string }>;
  shortagePreview: string[];
  summary: string;
  detail: string;
};

export type FoodCookingSummary = {
  linkedRecipeCard: RecipeCardViewModel | null;
  title: string;
  availabilityLabel: string;
  availabilityDetail: string;
  metaLabel: string;
  shortagePreview: string[];
  isReady: boolean;
};

export function getDaysUntil(dateValue?: string | null) {
  if (!dateValue) return null;
  const target = new Date(`${dateValue}T00:00:00`).getTime();
  const today = new Date(`${todayKey()}T00:00:00`).getTime();
  return Math.round((target - today) / 86_400_000);
}

export function getDaysSince(dateValue: string, todayValue = todayKey()) {
  const target = new Date(`${dateValue}T00:00:00`).getTime();
  const today = new Date(`${todayValue}T00:00:00`).getTime();
  return Math.round((today - target) / 86_400_000);
}

export function describeExpiry(food: Food) {
  const days = getDaysUntil(food.expiry_date);
  if (days == null) return null;
  if (days < 0) return `已过期 ${Math.abs(days)} 天`;
  if (days === 0) return '今天到期';
  if (days <= 7) return `${days} 天后到期`;
  return `${formatDate(food.expiry_date ?? '')} 到期`;
}

export function normalizeFoodType(food: Food): NormalizedFoodType {
  return food.type === 'packaged' ? 'readyMade' : food.type;
}

export function isReadyLikeFood(food: Food) {
  const normalizedType = normalizeFoodType(food);
  return normalizedType === 'readyMade' || normalizedType === 'instant';
}

export function isOutsideFood(food: Food) {
  const normalizedType = normalizeFoodType(food);
  return normalizedType === 'takeout' || normalizedType === 'diningOut';
}

export function getFoodSceneTags(food: Food) {
  return food.scene_tags ?? [];
}

export function isFoodExpiring(food: Food) {
  return isReadyLikeFood(food) && (getDaysUntil(food.expiry_date) ?? 99) <= 7;
}

export function getFoodGovernanceIssues(food: Food, recipes: Recipe[] = []): FoodGovernanceIssue[] {
  const issues: FoodGovernanceIssue[] = [];
  if (!getFoodCover(food, recipes)) issues.push('image');
  if (food.suitable_meal_types.length === 0) issues.push('meal');
  if (!food.routine_note.trim() && !food.notes.trim() && !food.scene.trim() && getFoodSceneTags(food).length === 0) issues.push('note');
  if (normalizeFoodType(food) !== 'selfMade' && !food.source_name.trim() && !food.purchase_source.trim()) issues.push('source');
  const defaultUnit = (food.default_unit ?? food.stock_unit ?? '').trim();
  const defaultStorage = (food.default_storage ?? food.storage_location ?? '').trim();
  if (isReadyLikeFood(food) && (!defaultUnit || !defaultStorage)) issues.push('stock');
  return issues;
}

export function getFoodGovernanceIssueLabels(food: Food, recipes: Recipe[] = []) {
  const priorities = new Map(FOOD_GOVERNANCE_ISSUE_OPTIONS.map((item, index) => [item.value, index]));
  const labels = new Map(FOOD_GOVERNANCE_ISSUE_OPTIONS.map((item) => [item.value, item.label]));
  return [...getFoodGovernanceIssues(food, recipes)]
    .sort((left, right) => (priorities.get(left) ?? 0) - (priorities.get(right) ?? 0))
    .map((issue) => labels.get(issue) ?? issue);
}

export function isFoodMissingDecisionInfo(food: Food, recipes: Recipe[] = []) {
  return getFoodGovernanceIssues(food, recipes).length > 0;
}

export function getFoodStatus(food: Food, usage: ReturnType<typeof getMealUsage>, expiry: string | null, recipes: Recipe[] = []) {
  if (isFoodExpiring(food)) {
    const days = getDaysUntil(food.expiry_date);
    if (days != null && days < 0) {
      return { label: expiry ?? '已过期', detail: '已过期，建议尽快处理', tone: 'danger' };
    }
    return { label: expiry ?? '临期', detail: '建议优先处理', tone: 'warning' };
  }
  if (isFoodMissingDecisionInfo(food, recipes)) {
    return { label: '需要完善', detail: '需要补充信息', tone: 'attention' };
  }
  if (food.favorite || usage.count >= 2) {
    return { label: '常吃', detail: usage.count > 0 ? `${usage.count} 次` : '已收藏', tone: 'good' };
  }
  if (usage.count === 0) {
    return { label: '新食物', detail: '还没有用餐记录', tone: 'quiet' };
  }
  return { label: '已记录', detail: `${usage.count} 次`, tone: 'neutral' };
}

/** Three-state inventory confirmation freshness for Food aggregate stock. */
export type FoodInventoryConfirmationView = {
  confirmationStatus: 'never_confirmed' | 'current' | 'stale';
  confirmationLabel: string;
  confirmationTone: InventoryConfirmationTone;
  lastConfirmedAt: string | null;
};

export function getFoodInventoryConfirmation(
  food: Food,
  referenceDate: string,
): FoodInventoryConfirmationView {
  return buildFoodConfirmation({ food, referenceDate });
}

export function getMealUsage(food: Food, mealLogs: MealLog[]) {
  const logs = mealLogs.filter((log) => log.food_entries.some((entry) => entry.food_id === food.id));
  const sortedDates = logs.map((log) => log.date).sort((a, b) => b.localeCompare(a));
  return {
    count: logs.length,
    last: sortedDates[0] ?? null,
  };
}

export function getDefaultMealType(food: Food): MealType {
  if (food.suitable_meal_types.includes('dinner')) return 'dinner';
  if (food.suitable_meal_types.includes('lunch')) return 'lunch';
  return food.suitable_meal_types[0] ?? 'dinner';
}

export function getFoodPriority(food: Food, mealLogs: MealLog[], lensFilter: FoodWorkspaceLens, recipes: Recipe[] = []) {
  const usage = getMealUsage(food, mealLogs);
  const daysUntilExpiry = getDaysUntil(food.expiry_date);
  const expiryScore = isFoodExpiring(food) ? 500 - Math.max(daysUntilExpiry ?? 0, -30) : 0;
  const missingScore = isFoodMissingDecisionInfo(food, recipes) ? 120 : 0;
  const favoriteScore = food.favorite ? 80 : 0;
  const usageScore = usage.count * 12;
  const recentScore = usage.last ? Number(usage.last.replace(/-/g, '')) / 10_000_000 : 0;
  const lensBoost = lensFilter === 'expiring'
    ? expiryScore * 2
    : lensFilter === 'needsInfo'
      ? missingScore * 2
      : lensFilter === 'favorite'
        ? favoriteScore + usageScore
        : 0;
  return lensBoost + expiryScore + missingScore + favoriteScore + usageScore + recentScore;
}

export function getQuickDefaultMealType(food: Food, suggestedMealType: MealType): MealType {
  if (food.suitable_meal_types.includes(suggestedMealType)) return suggestedMealType;
  if (food.suitable_meal_types.length === 0) return suggestedMealType;
  return getDefaultMealType(food);
}

export function getFoodEditorProfile(foodType: FoodType) {
  const normalizedType = normalizeFormFoodType(foodType);
  if (normalizedType === 'selfMade') {
    return { title: '家常菜核心信息', description: '重点确认菜谱与用料、适合餐别和家庭备注。' };
  }
  if (normalizedType === 'takeout' || normalizedType === 'diningOut') {
    return {
      title: normalizedType === 'takeout' ? '外卖下次选择参考' : '外食下次选择参考',
      description: '补上店铺/餐厅、价格、评分和下次是否还想吃，之后更容易做决定。',
    };
  }
  return {
    title: '成品与速食默认配置',
    description: '设置购买渠道、默认单位、默认存放位置和低库存提醒；实际库存数量与到期批次统一在库存页管理。',
  };
}

export function getPrimaryFoodActionLabel(food: Food) {
  const normalizedType = normalizeFoodType(food);
  if (normalizedType === 'takeout' || normalizedType === 'diningOut') return '再吃一次';
  if (normalizedType === 'readyMade' || normalizedType === 'instant') return '记录这顿';
  return '记录这顿';
}

export function getSecondaryFoodActionLabel(_food: Food) {
  return '编辑食物';
}

export function getRepurchaseLabel(food: Food) {
  if (food.repurchase == null) return '还没有选择';
  return food.repurchase ? '想再吃' : '近期不想再吃';
}

export function getFoodFactRows(food: Food, usage: ReturnType<typeof getMealUsage>, expiry: string | null) {
  const normalizedType = normalizeFoodType(food);
  const mealText = food.suitable_meal_types.map((meal) => MEAL_TYPE_LABELS[meal]).join('、') || '未设置';
  if (normalizedType === 'selfMade') {
    return [
      { label: '菜谱', value: food.recipe_id ? '已完善' : '需要完善' },
      { label: '吃过次数', value: usage.count > 0 ? `${usage.count} 次` : '还没有记录' },
      { label: '餐别', value: mealText },
    ];
  }
  if (isOutsideFood(food)) {
    return [
      { label: normalizedType === 'takeout' ? '店铺' : '餐厅', value: food.source_name || food.purchase_source || '还没有记录' },
      { label: '价格', value: food.price == null ? '还没有记录' : `¥${food.price}` },
      { label: '还想再吃吗', value: getRepurchaseLabel(food) },
    ];
  }
  return [
    { label: '库存', value: formatFoodStockQuantity(food) },
      { label: '存放位置', value: food.storage_location || '常温' },
    { label: '到期日', value: expiry ?? '未填写到期日' },
    { label: '购买渠道', value: food.purchase_source || food.source_name || '未填写购买渠道' },
  ];
}

export function getFoodMealHistory(food: Food, mealLogs: MealLog[]) {
  return mealLogs
    .filter((log) => log.food_entries.some((entry) => entry.food_id === food.id))
    .slice()
    .sort((a, b) => b.date.localeCompare(a.date) || b.created_at.localeCompare(a.created_at))
    .slice(0, 5)
    .map((log) => ({
      log,
      entry: log.food_entries.find((entry) => entry.food_id === food.id),
    }));
}

export function getLastMealLogForFood(food: Food, mealLogs: MealLog[]) {
  return mealLogs
    .filter((log) => log.food_entries.some((entry) => entry.food_id === food.id))
    .slice()
    .sort((a, b) => b.date.localeCompare(a.date) || b.created_at.localeCompare(a.created_at))[0] ?? null;
}

export function buildFoodRelationViewModelFromRecipeCards(
  food: Food,
  recipeCards: RecipeCardViewModel[],
  mealLogs: MealLog[]
): FoodRelationViewModel {
  const usage = getMealUsage(food, mealLogs);
  const lastMealLog = getLastMealLogForFood(food, mealLogs);
  const normalizedType = normalizeFoodType(food);
  const linkedRecipeCard = food.recipe_id ? recipeCards.find((card) => card.recipe.id === food.recipe_id) ?? null : null;
  const recordValue = usage.count > 0 ? `${usage.count} 次` : '还没有记录';
  const lastValue = lastMealLog ? formatDate(lastMealLog.date) : '还没有记录';

  if (normalizedType === 'selfMade') {
    const shortagePreview = linkedRecipeCard?.shortages
      .slice(0, 3)
      .map((item) => `${item.ingredientName} ${item.missingQuantity} ${item.unit}`) ?? [];
    return {
      linkedRecipeCard,
      usage,
      lastMealLog,
      relationFacts: [
        { label: '菜谱', value: linkedRecipeCard?.recipe.title ?? '需要完善' },
        { label: '可做情况', value: linkedRecipeCard?.availabilityLabel ?? '暂时无法判断' },
        { label: '餐食记录', value: recordValue },
        { label: '最近一次', value: lastValue },
      ],
      shortagePreview,
      summary: linkedRecipeCard ? `${linkedRecipeCard.recipe.title} · ${linkedRecipeCard.availabilityLabel}` : '还没有菜谱',
      detail: linkedRecipeCard
        ? shortagePreview.length > 0
          ? `缺少 ${shortagePreview.join('、')}`
          : linkedRecipeCard.availabilityDetail
        : '补充菜谱与用料后可以判断缺哪些食材。',
    };
  }
  if (isOutsideFood(food)) {
    return {
      linkedRecipeCard: null,
      usage,
      lastMealLog,
      relationFacts: [
        { label: '餐食记录', value: recordValue },
        { label: '最近一次', value: lastValue },
        { label: '评分与再吃意愿', value: food.rating == null ? getRepurchaseLabel(food) : `${food.rating} 分 · ${getRepurchaseLabel(food)}` },
      ],
      shortagePreview: [],
      summary: `${usage.count > 0 ? `共 ${recordValue}` : '还没有记录'} · ${lastMealLog ? `上次 ${lastValue}` : '还没有记录'}`,
      detail: `${food.source_name || food.purchase_source || '未填写来源'} · ${getRepurchaseLabel(food)}`,
    };
  }

  const stockValue = formatFoodStockQuantity(food);
  return {
    linkedRecipeCard: null,
    usage,
    lastMealLog,
    relationFacts: [
      { label: '库存剩余', value: stockValue },
      { label: '到期日', value: describeExpiry(food) ?? '未填写到期日' },
      { label: '餐食记录', value: recordValue },
      { label: '最近一次', value: lastValue },
    ],
    shortagePreview: [],
    summary: `${stockValue} · 库存 · ${usage.count > 0 ? `吃过 ${usage.count} 次` : '还没有记录'}`,
    detail: food.stock_quantity == null
      ? '还没有库存，补充后更方便安排备用餐。'
      : `${food.purchase_source || food.source_name || '未填写购买渠道'} · ${describeExpiry(food) ?? '未填写到期日'}`,
  };
}

export function formatFoodStockQuantity(food: Pick<Food, 'stock_quantity' | 'stock_unit'>) {
  return formatFoodStockAmount(food.stock_quantity, food.stock_unit);
}

export function buildFoodCookingSummaryFromRecipeCards(
  food: Food,
  recipeCards: RecipeCardViewModel[]
): FoodCookingSummary | null {
  if (normalizeFoodType(food) !== 'selfMade' || !food.recipe_id) return null;
  const linkedRecipeCard = recipeCards.find((card) => card.recipe.id === food.recipe_id) ?? null;
  const recipe = linkedRecipeCard?.recipe ?? null;
  if (!recipe) return null;
  const shortagePreview = linkedRecipeCard?.shortages
    .slice(0, 3)
    .map((item) => `${item.ingredientName} ${item.missingQuantity} ${item.unit}`) ?? [];
  const metaLabel = `${recipe.ingredient_items.length} 种食材 · ${recipe.steps.length} 步`;
  return {
    linkedRecipeCard,
    title: recipe.title,
    availabilityLabel: linkedRecipeCard?.availabilityLabel ?? metaLabel,
    availabilityDetail: linkedRecipeCard?.availabilityDetail || recipe.tips || '这份家常菜谱已与食物信息关联。',
    metaLabel,
    shortagePreview,
    isReady: Boolean(linkedRecipeCard && linkedRecipeCard.shortages.length === 0),
  };
}

export function buildFoodRelationViewModel(
  food: Food,
  recipes: Recipe[],
  ingredients: Ingredient[],
  inventoryItems: InventoryItem[],
  mealLogs: MealLog[],
  foods: Food[],
  inventoryStates: IngredientInventoryState[] = []
): FoodRelationViewModel {
  return buildFoodRelationViewModelFromRecipeCards(
    food,
    buildRecipeCards(recipes, ingredients, inventoryItems, mealLogs, foods, inventoryStates),
    mealLogs
  );
}

export function getFoodAudienceText(food: Food, mealLogs: MealLog[]) {
  const history = getFoodMealHistory(food, mealLogs);
  const participantCount = Math.max(...history.map(({ log }) => log.participant_user_ids.length), 0);
  if (participantCount > 0) return `最近记录里最多 ${participantCount} 位成员一起吃`;
  if (food.suitable_meal_types.includes('snack')) return '适合临时加餐或小份分享';
  return '适合家庭成员共同安排';
}
