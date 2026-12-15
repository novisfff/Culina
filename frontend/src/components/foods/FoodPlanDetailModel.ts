import type { Food, Recipe } from '../../api/types/food';
import { todayKey } from '../../lib/date';
import { FOOD_TYPE_LABELS, MEAL_TYPE_LABELS, formatDate } from '../../lib/ui';
import {
  formatFoodStockQuantity,
  getRepurchaseLabel,
  isOutsideFood,
  isReadyLikeFood,
  normalizeFoodType,
} from './FoodWorkspaceHelpers';
import type { FoodIconName } from './FoodWorkspacePrimitives';

export type FoodPlanDetailFact = {
  label: string;
  value: string;
};

export type FoodPlanDetailFactTone = 'success' | 'warning' | 'danger';

export type FoodPlanDetailFactView = FoodPlanDetailFact & {
  icon: FoodIconName;
  badgeTone?: FoodPlanDetailFactTone;
  subvalue?: string;
  muted?: boolean;
};

function getExpiryDaysFrom(food: Food, today: string): number | null {
  if (!food.expiry_date) return null;
  const targetTime = new Date(`${food.expiry_date}T00:00:00`).getTime();
  const todayTime = new Date(`${today}T00:00:00`).getTime();
  return Math.round((targetTime - todayTime) / 86_400_000);
}

function describeExpiryFrom(food: Food, today: string): string {
  const days = getExpiryDaysFrom(food, today);
  if (days === null) return '未填写到期日';
  if (days < 0) return `已过期 ${Math.abs(days)} 天`;
  if (days === 0) return '今天到期';
  if (days <= 7) return `${days} 天后到期`;
  return formatDate(food.expiry_date!);
}

function getExpiryToneFrom(food: Food, today: string): FoodPlanDetailFactTone | undefined {
  const days = getExpiryDaysFrom(food, today);
  if (days === null) return undefined;
  if (days < 0) return 'danger';
  if (days <= 7) return 'warning';
  return undefined;
}

function formatPrice(price: number | null | undefined): string {
  if (price == null) return '还没有记录';
  return `¥${Number.isInteger(price) ? price : price.toFixed(2)}`;
}

export function getFoodPlanDetailFacts(
  food: Food | null,
  today: string = todayKey(),
): FoodPlanDetailFact[] {
  if (!food) return [];

  const normalizedType = normalizeFoodType(food);
  const category = food.category.trim() || FOOD_TYPE_LABELS[normalizedType];

  if (normalizedType === 'selfMade') {
    return [
      { label: '分类', value: category },
      {
        label: '适合餐别',
        value: food.suitable_meal_types.map((mealType) => MEAL_TYPE_LABELS[mealType]).join('、') || '未设置',
      },
      { label: '关联菜谱', value: food.recipe_id ? '已关联' : '还没有关联' },
    ];
  }

  if (isOutsideFood(food)) {
    return [
      { label: '分类', value: category },
      {
        label: normalizedType === 'takeout' ? '店铺' : '餐厅',
        value: food.source_name || food.purchase_source || (normalizedType === 'takeout' ? '未填写店铺' : '未填写餐厅'),
      },
      { label: '价格', value: formatPrice(food.price) },
      { label: '还想再吃吗', value: getRepurchaseLabel(food) },
    ];
  }

  if (isReadyLikeFood(food)) {
    return [
      { label: '分类', value: category },
      { label: '库存', value: formatFoodStockQuantity(food) },
      { label: '存放位置', value: food.storage_location || '未填写存放位置' },
      { label: '到期日', value: describeExpiryFrom(food, today) },
    ];
  }

  return [
    { label: '类型', value: FOOD_TYPE_LABELS[normalizedType] },
    { label: '分类', value: category },
  ];
}

export function getFoodPlanDetailFactViews(
  food: Food | null,
  recipes: Recipe[] = [],
  today: string = todayKey(),
): FoodPlanDetailFactView[] {
  if (!food) return [];

  const normalizedType = normalizeFoodType(food);
  const category = food.category.trim() || FOOD_TYPE_LABELS[normalizedType];

  if (normalizedType === 'selfMade') {
    const mealTypesLabel = food.suitable_meal_types.map((mealType) => MEAL_TYPE_LABELS[mealType]).join('、');
    const linkedRecipe = food.recipe_id
      ? recipes.find((recipe) => recipe.id === food.recipe_id)
      : undefined;
    const prepMinutes = linkedRecipe && linkedRecipe.prep_minutes > 0 ? linkedRecipe.prep_minutes : null;

    return [
      { icon: 'list', label: '分类', value: category },
      {
        icon: 'clock',
        label: '适合餐别',
        value: mealTypesLabel || '未设置',
        muted: !mealTypesLabel,
      },
      {
        icon: 'bookOpen',
        label: '关联菜谱',
        value: food.recipe_id ? '已关联' : '还没有关联',
        badgeTone: food.recipe_id ? 'success' : undefined,
        subvalue: prepMinutes ? `约 ${prepMinutes} 分钟` : undefined,
        muted: !food.recipe_id,
      },
    ];
  }

  if (isOutsideFood(food)) {
    const sourceText = food.source_name || food.purchase_source;
    const repurchaseLabel = getRepurchaseLabel(food);
    return [
      { icon: 'list', label: '分类', value: category },
      {
        icon: 'pin',
        label: normalizedType === 'takeout' ? '店铺' : '餐厅',
        value: sourceText || (normalizedType === 'takeout' ? '未填写店铺' : '未填写餐厅'),
        muted: !sourceText,
      },
      {
        icon: 'receipt',
        label: '价格',
        value: formatPrice(food.price),
        muted: food.price == null,
      },
      {
        icon: 'heart',
        label: '还想再吃吗',
        value: repurchaseLabel,
        muted: food.repurchase == null,
      },
    ];
  }

  if (isReadyLikeFood(food)) {
    const stockText = formatFoodStockQuantity(food);
    return [
      { icon: 'list', label: '分类', value: category },
      { icon: 'package', label: '库存', value: stockText },
      {
        icon: 'pin',
        label: '存放位置',
        value: food.storage_location || '未填写存放位置',
        muted: !food.storage_location,
      },
      {
        icon: 'calendar',
        label: '到期日',
        value: describeExpiryFrom(food, today),
        badgeTone: getExpiryToneFrom(food, today),
        muted: !food.expiry_date,
      },
    ];
  }

  return [
    { icon: 'tag', label: '类型', value: FOOD_TYPE_LABELS[normalizedType] },
    { icon: 'list', label: '分类', value: category },
  ];
}
