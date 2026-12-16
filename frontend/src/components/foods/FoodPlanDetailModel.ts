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

function formatExpiryFrom(
  expiryDate: string | null | undefined,
  today: string,
): { value: string; badgeTone?: FoodPlanDetailFactTone } {
  if (!expiryDate) return { value: '未填写到期日' };
  const days = Math.round(
    (new Date(`${expiryDate}T00:00:00`).getTime() - new Date(`${today}T00:00:00`).getTime()) / 86_400_000,
  );
  if (days < 0) return { value: `已过期 ${Math.abs(days)} 天`, badgeTone: 'danger' };
  if (days === 0) return { value: '今天到期', badgeTone: 'warning' };
  if (days <= 7) return { value: `${days} 天后到期`, badgeTone: 'warning' };
  return { value: formatDate(expiryDate) };
}

function formatPrice(price: number | null | undefined): string {
  if (price == null) return '还没有记录';
  return `¥${Number.isInteger(price) ? price : price.toFixed(2)}`;
}

export function getFoodPlanDetailFacts(
  food: Food | null,
  today: string = todayKey(),
): FoodPlanDetailFact[] {
  return getFoodPlanDetailFactViews(food, [], today).map(({ label, value }) => ({ label, value }));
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
    const isTakeout = normalizedType === 'takeout';
    const sourceText = food.source_name || food.purchase_source;
    return [
      { icon: 'list', label: '分类', value: category },
      {
        icon: 'pin',
        label: isTakeout ? '店铺' : '餐厅',
        value: sourceText || (isTakeout ? '未填写店铺' : '未填写餐厅'),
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
        value: getRepurchaseLabel(food),
        muted: food.repurchase == null,
      },
    ];
  }

  if (isReadyLikeFood(food)) {
    const expiry = formatExpiryFrom(food.expiry_date, today);
    return [
      { icon: 'list', label: '分类', value: category },
      { icon: 'package', label: '库存', value: formatFoodStockQuantity(food) },
      {
        icon: 'pin',
        label: '存放位置',
        value: food.storage_location || '未填写存放位置',
        muted: !food.storage_location,
      },
      {
        icon: 'calendar',
        label: '到期日',
        ...expiry,
        muted: !food.expiry_date,
      },
    ];
  }

  return [
    { icon: 'tag', label: '类型', value: FOOD_TYPE_LABELS[normalizedType] },
    { icon: 'list', label: '分类', value: category },
  ];
}
