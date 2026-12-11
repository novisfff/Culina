import type { ImageInputValue, IngredientUnitConversion } from '../../api/types';
import type { Food, FoodPayload, FoodPlanItem, FoodType, MealType, Recipe } from '../../api/types/food';
import type { AppNavigationTarget, CookLaunchContext } from '../../app/appNavigationModel';
import type { AiRenderPayload } from '../../lib/aiImages';
import { FOOD_TYPE_LABELS, emptyImages, getFoodCover, splitTags } from '../../lib/ui';
import { resolveAssetUrl } from '../../lib/assets';
import type { NormalizedFoodType } from './FoodWorkspaceHelpers';
import {
  normalizeFoodType,
  isReadyLikeFood,
  isOutsideFood,
  getPrimaryFoodActionLabel,
  formatFoodStockQuantity,
} from './FoodWorkspaceHelpers';

export function getFoodPlanDateParts(dateKey: string) {
  const [year, month, day] = dateKey.split('-').map(Number);
  const date = new Date(year, (month || 1) - 1, day || 1);
  return {
    day: String(day || 1),
    month: String(month || 1),
    weekday: new Intl.DateTimeFormat('zh-CN', { weekday: 'short' }).format(date),
  };
}

export function resolveFoodAssetUrl(url: string) {
  return resolveAssetUrl(url) ?? url;
}

export function getSuggestedMealTypeForHour(hour = new Date().getHours()): MealType {
  if (hour < 10) return 'breakfast';
  if (hour < 15) return 'lunch';
  if (hour < 22) return 'dinner';
  return 'snack';
}

export function normalizeFormFoodType(foodType: FoodType): NormalizedFoodType {
  return foodType === 'packaged' ? 'readyMade' : foodType;
}

export function isReadyLikeType(foodType: FoodType) {
  const normalizedType = normalizeFormFoodType(foodType);
  return normalizedType === 'readyMade' || normalizedType === 'instant';
}

export function isOutsideType(foodType: FoodType) {
  const normalizedType = normalizeFormFoodType(foodType);
  return normalizedType === 'takeout' || normalizedType === 'diningOut';
}

export function getFoodCardPrimaryActionLabel(food: Food) {
  if (normalizeFoodType(food) === 'selfMade' && food.recipe_id) return '开始做';
  return getPrimaryFoodActionLabel(food);
}

export function isFoodShoppingEligible(food: Food) {
  return isReadyLikeFood(food) || (normalizeFoodType(food) === 'selfMade' && Boolean(food.recipe_id));
}

export function formatFoodStock(food: Food) {
  return formatFoodStockQuantity(food);
}

/** Direct Cook navigation target from a user-confirmed quick-meal dialog. */
export function buildDirectCookTarget(args: {
  foodId: string;
  recipeId: string;
  date: string;
  mealType: MealType;
  servings: number;
}): Extract<AppNavigationTarget, { workspace: 'eat'; view: 'cook' }> {
  return {
    workspace: 'eat',
    view: 'cook',
    foodId: args.foodId,
    recipeId: args.recipeId,
    launchContext: {
      date: args.date,
      mealType: args.mealType,
      servings: args.servings,
      source: { kind: 'direct' },
    },
  };
}

/** Plan Cook launch context from a loaded plan-item detail + recipe servings. */
export function buildPlanCookLaunchContext(
  item: Pick<FoodPlanItem, 'id' | 'plan_date' | 'meal_type' | 'row_version'>,
  recipe: Pick<Recipe, 'servings'>,
): CookLaunchContext {
  return {
    date: item.plan_date,
    mealType: item.meal_type,
    servings: recipe.servings > 0 ? recipe.servings : 1,
    source: {
      kind: 'plan',
      foodPlanItemId: item.id,
      planItemRowVersion: item.row_version,
    },
  };
}

export type FoodFormState = {
  name: string;
  type: FoodType;
  category: string;
  sceneTags: string;
  suitableMealTypes: MealType[];
  sourceName: string;
  purchaseSource: string;
  scene: string;
  notes: string;
  routineNote: string;
  price: string;
  rating: string;
  repurchase: 'unknown' | 'yes' | 'no';
  defaultUnit: string;
  defaultStorage: string;
  defaultLowStockThreshold: string;
  linkedIngredientId: string;
  unitConversions: IngredientUnitConversion[];
  favorite: boolean;
  recipeId: string;
  images: ImageInputValue;
};

function isReadyLikeFoodType(type: FoodType) {
  return type === 'readyMade' || type === 'instant' || type === 'packaged';
}

function normalizeNumber(value: string): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : null;
}

function roundDecimalHalfUp2(raw: string): number | null {
  const match = raw.match(/^\+?(\d+)(?:\.(\d+))?$/);
  if (!match) {
    const parsed = Number(raw);
    if (!Number.isFinite(parsed) || parsed <= 0 || parsed > 99999999.99) return null;
    // Normalize scientific notation or leading-dot decimals via fixed precision string.
    const fixed = parsed.toFixed(6);
    if (!/^\d+(?:\.\d+)?$/.test(fixed)) return null;
    return roundDecimalHalfUp2(fixed);
  }
  const intPart = match[1];
  const fracPart = match[2] ?? '';
  const padded = `${fracPart}000`;
  const twoDigits = padded.slice(0, 2);
  const thirdDigit = Number(padded[2]);
  let scaled = BigInt(intPart) * 100n + BigInt(twoDigits);
  if (thirdDigit >= 5) {
    scaled += 1n;
  }
  if (scaled <= 0n || scaled > 9999999999n) return null;
  const whole = scaled / 100n;
  const cents = String(scaled % 100n).padStart(2, '0');
  return Number(`${whole}.${cents}`);
}

export function parseOptionalFoodThreshold(value: string): { value: number | null; error: string | null } {
  const trimmed = value.trim();
  if (!trimmed) return { value: null, error: null };
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed) || parsed <= 0) {
    return { value: null, error: '默认低库存提醒值必须大于 0。' };
  }
  if (parsed > 99999999.99) {
    return { value: null, error: '默认低库存提醒值需在 0.01 到 99999999.99 之间。' };
  }
  const normalizedInput = trimmed.startsWith('.') ? `0${trimmed}` : trimmed;
  const quantized = roundDecimalHalfUp2(normalizedInput);
  if (quantized == null || quantized <= 0 || quantized > 99999999.99) {
    return { value: null, error: '默认低库存提醒值需在 0.01 到 99999999.99 之间。' };
  }
  return { value: quantized, error: null };
}

export function validateFoodDefaultUnitAgainstConversions(
  defaultUnit: string,
  unitConversions: IngredientUnitConversion[] = [],
): string | null {
  if (unitConversions.length === 0) return null;
  const trimmedUnit = defaultUnit.trim();
  if (!trimmedUnit) {
    return '已配置单位换算，默认单位不能为空。';
  }
  const conflicting = unitConversions.find((entry) => entry.unit.trim() === trimmedUnit);
  if (conflicting) {
    return `默认单位「${trimmedUnit}」不能与现有换算单位重复。`;
  }
  return null;
}

export function makeBlankFoodForm(type: FoodType = 'takeout'): FoodFormState {
  return {
    name: '',
    type,
    category: '',
    sceneTags: '',
    suitableMealTypes: ['lunch', 'dinner'],
    sourceName: '',
    purchaseSource: '',
    scene: '',
    notes: '',
    routineNote: '',
    price: '',
    rating: '',
    repurchase: 'unknown',
    defaultUnit: '',
    defaultStorage: isReadyLikeFoodType(type) ? '常温' : '',
    defaultLowStockThreshold: '',
    linkedIngredientId: '',
    unitConversions: [],
    favorite: false,
    recipeId: '',
    images: emptyImages(),
  };
}

export function foodToForm(food: Food): FoodFormState {
  const sceneTags = food.scene_tags ?? [];
  return {
    name: food.name,
    type: food.type === 'packaged' ? 'readyMade' : food.type,
    category: food.category,
    sceneTags: (sceneTags.length > 0 ? sceneTags : [...food.flavor_tags, food.scene].filter(Boolean)).join('、'),
    suitableMealTypes: food.suitable_meal_types.length > 0 ? food.suitable_meal_types : ['lunch', 'dinner'],
    sourceName: food.source_name,
    purchaseSource: food.purchase_source,
    scene: food.scene,
    notes: food.notes,
    routineNote: food.routine_note,
    price: food.price == null ? '' : String(food.price),
    rating: food.rating == null ? '' : String(food.rating),
    repurchase: food.repurchase == null ? 'unknown' : food.repurchase ? 'yes' : 'no',
    defaultUnit: (food.default_unit ?? food.stock_unit ?? '').trim(),
    defaultStorage: (food.default_storage ?? food.storage_location ?? '').trim(),
    defaultLowStockThreshold: food.default_low_stock_threshold == null ? '' : String(food.default_low_stock_threshold),
    linkedIngredientId: food.linked_ingredient_id ?? '',
    unitConversions: food.unit_conversions ? [...food.unit_conversions] : [],
    favorite: food.favorite,
    recipeId: food.recipe_id ?? '',
    images: food.images[0] ? { generatedAsset: food.images[0] } : emptyImages(),
  };
}

export function getFoodImagePayload(form: FoodFormState, recipes: Recipe[]): AiRenderPayload {
  const linkedRecipe = recipes.find((recipe) => recipe.id === form.recipeId);
  return {
    entity_type: 'food',
    title: form.name.trim() || linkedRecipe?.title || form.sourceName.trim() || '家庭食物',
    category: form.category.trim(),
    notes: [form.notes.trim(), form.routineNote.trim()].filter(Boolean).join('；'),
    tags: splitTags(form.sceneTags),
    scene: splitTags(form.sceneTags).join(' / ') || form.scene.trim(),
    ingredient_names: linkedRecipe?.ingredient_items.map((item) => item.ingredient_name).filter(Boolean) ?? [],
  };
}

export function buildFoodSceneImagePayload(scene: { name: string; description: string; imagePrompt: string }): AiRenderPayload {
  const title = scene.name.trim() || '家庭食物场景';
  const prompt = scene.imagePrompt.trim();
  const description = scene.description.trim();
  return {
    entity_type: 'food_scene',
    title,
    category: '食物场景',
    scene: title,
    tags: [title, ...splitTags(description)].filter(Boolean),
    notes: [
      prompt ? `用户画面描述：${prompt}` : '',
      description ? `场景说明：${description}` : '',
      '这是食物库场景入口封面，重点表达家庭饮食场景和食物气质，不生成海报文字，不生成品牌包装。',
      '画面保持 Culina 的半写实家庭厨房静物摄影风格，浅色、通透、温暖，有自然食物或厨房环境细节。',
    ]
      .filter(Boolean)
      .join('\n'),
  };
}

export function getFoodFormCompletionItems(form: FoodFormState, editingFood: Food | null, recipes: Recipe[] = []) {
  const hasImage = Boolean(form.images.generatedAsset || form.images.referenceAsset || (editingFood && getFoodCover(editingFood, recipes)));
  const items = [
    { label: form.type === 'selfMade' ? '菜谱与用料' : '食物名称', done: form.type === 'selfMade' ? Boolean(form.recipeId) : Boolean(form.name.trim()) },
    { label: '适合餐别', done: form.suitableMealTypes.length > 0 },
    { label: '食物图片', done: hasImage },
    { label: '场景/备注', done: Boolean(form.routineNote.trim() || form.notes.trim() || splitTags(form.sceneTags).length > 0 || form.scene.trim()) },
  ];
  if (form.type === 'takeout' || form.type === 'diningOut') {
    items.push(
      { label: form.type === 'takeout' ? '店铺' : '餐厅', done: Boolean(form.sourceName.trim() || form.purchaseSource.trim()) },
      { label: '价格/评分', done: Boolean(form.price.trim() || form.rating.trim()) },
      { label: '还想再吃吗', done: form.repurchase !== 'unknown' }
    );
  }
  if (form.type === 'readyMade' || form.type === 'instant' || form.type === 'packaged') {
    items.push(
      { label: '购买渠道', done: Boolean(form.purchaseSource.trim() || form.sourceName.trim()) },
      { label: '默认单位', done: Boolean(form.defaultUnit.trim()) },
      { label: '默认存放位置', done: Boolean(form.defaultStorage.trim()) },
    );
  }
  return items;
}

export function buildFoodPayloadFromForm(form: FoodFormState, _recipes: Recipe[], mediaIds: string[], pendingImageJobId?: string | null): FoodPayload {
  const isSelfMade = form.type === 'selfMade';
  const parsedThreshold = isSelfMade ? null : parseOptionalFoodThreshold(form.defaultLowStockThreshold).value;
  return {
    name: form.name.trim(),
    type: form.type,
    category: form.category.trim() || FOOD_TYPE_LABELS[form.type],
    flavor_tags: [],
    scene_tags: splitTags(form.sceneTags),
    suitable_meal_types: form.suitableMealTypes,
    source_name: form.sourceName.trim(),
    purchase_source: form.purchaseSource.trim() || form.sourceName.trim(),
    scene: form.scene.trim(),
    notes: form.notes.trim(),
    routine_note: form.routineNote.trim(),
    price: normalizeNumber(form.price),
    rating: normalizeNumber(form.rating),
    repurchase: form.repurchase === 'unknown' ? null : form.repurchase === 'yes',
    default_unit: isSelfMade ? '' : form.defaultUnit.trim(),
    default_storage: isSelfMade ? '' : form.defaultStorage.trim(),
    default_low_stock_threshold: parsedThreshold,
    ...(isSelfMade
      ? {}
      : {
          linked_ingredient_id: form.linkedIngredientId.trim() || null,
          unit_conversions: form.unitConversions,
        }),
    favorite: form.favorite,
    recipe_id: form.recipeId || null,
    media_ids: mediaIds,
    ...(pendingImageJobId ? { pending_image_job_id: pendingImageJobId } : {}),
  };
}
