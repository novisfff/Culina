import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { aiChangesetCommitConflictFromError } from '../../../api/aiApi';
import type {
  AiApprovalRequest,
  AiChangesetBundle,
  AiChangesetCommitConflict,
  AiGeneratedRecipeDraft,
  Food,
  Ingredient,
} from '../../../api/types';
import { resolveMediaUrl } from '../../../lib/assets';
import { parseFoodStockQuantity } from '../../../lib/foodStockQuantity';
import {
  parseOptionalFoodThreshold,
  validateFoodDefaultUnitAgainstConversions,
} from '../../../components/foods/FoodWorkspaceModel';
import type { AiResourceKind, AiResourceOption, AiResourceOptionLoader } from './AiApprovalFields';
import { inventoryOperationDraftFromRecord, validateInventoryOperationDraftForSubmit } from './aiInventoryOperationDraftModel';
import { asDraftArray, asNumber, asText, draftNumberInputValue } from './aiDraftValueUtils';
import { validateInventoryIntakeDraftForSubmit } from './AiInventoryIntakeApproval';
import { validateIngredientTrackingTransitionForSubmit, validateMealCompositionCorrectionForSubmit } from './AiSpecializedApprovalEditors';
import { approvalStatusText } from './aiApprovalLabels';
import { foodProfileRecord, normalizeFoodProfileDraftForSubmit } from '../draft-ui/foodProfilePayloadNormalizer';
import { mealLogFoodsFromDraft, normalizeMealLogDraftForSubmit } from '../draft-ui/mealLogPayloadNormalizer';
import { AiDraftImpactNote } from '../draft-ui/AiDraftImpactNote';
import { dedupeDisplayParts } from '../timeline/AiResultCardModel';
import { AiDraftRenderer } from '../draft-ui/AiDraftRenderer';
import { AiDraftVisualBadge, draftTypeToIconKind, type AiDraftIconKind } from '../draft-ui/AiDraftVisualBadge';
import { AI_MEAL_TYPE_OPTIONS, aiMealTypeLabel } from '../draft-ui/mealTypeOptions';
import { validateFamilyMemoryDraftForSubmit } from '../draft-ui/views/AiFamilyMemoryDraftView';
import { recipeDraftFromRecord } from '../draft-ui/views/aiRecipeDraftViewModel';
import {
  applyLatestConflictState,
  buildChangesetSubmitValues,
  cloneChangesetBundle,
  deselectConflictingItems,
  getApprovalChangeset,
  isChangesetApproval,
  isRefToken,
  summarizeChangesetBundle,
  validateChangesetBundleForSubmit,
} from '../draft-ui/views/changesetApprovalModel';

export type { AiResourceOptionLoader } from './AiApprovalFields';
export { approvalStatusText } from './aiApprovalLabels';

const FOOD_TYPE_OPTIONS = [
  { value: 'selfMade', label: '家常菜' },
  { value: 'takeout', label: '外卖' },
  { value: 'diningOut', label: '外食' },
  { value: 'readyMade', label: '成品' },
  { value: 'instant', label: '速食' },
  { value: 'packaged', label: '包装食品' },
];
const READY_LIKE_FOOD_TYPES = new Set(['readyMade', 'instant', 'packaged']);
const INVENTORY_ACTION_OPTIONS = [
  { value: 'consume', label: '扣减库存' },
  { value: 'dispose', label: '丢弃' },
];
const SHOPPING_QUANTITY_MODE_OPTIONS = [
  { value: 'track_quantity', label: '记录数量' },
  { value: 'not_track_quantity', label: '只记录是否有库存' },
];
const FOOD_CATEGORY_PRESETS = ['主食', '饮品', '早餐', '便当', '零食', '甜品', '汤粥', '小吃', '外卖', '速食'];
const AI_RESOURCE_IMAGE_FALLBACK = '/assets/ai-food-ingredient-placeholder.png';
const EMPTY_FOODS: Food[] = [];
const EMPTY_INGREDIENTS: Ingredient[] = [];

function getApprovalDraft(approval: AiApprovalRequest): Record<string, unknown> {
  const value = approval.submitted_values.draft ?? approval.initial_values.draft ?? {};
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? value : {};
}

function cloneDraftRecord(value: Record<string, unknown>): Record<string, unknown> {
  return JSON.parse(JSON.stringify(value)) as Record<string, unknown>;
}

function getDraftType(approval: AiApprovalRequest, draft: Record<string, unknown>) {
  const explicit = typeof draft.draftType === 'string' ? draft.draftType : '';
  if (explicit) return explicit;
  if (approval.approval_type === 'recipe.cook') return 'recipe_cook';
  if (approval.approval_type.startsWith('recipe.')) return 'recipe';
  if (approval.approval_type.startsWith('meal_plan.')) return 'meal_plan';
  if (approval.approval_type.startsWith('shopping_list.')) return 'shopping_list';
  if (approval.approval_type.startsWith('inventory_intake.')) return 'inventory_intake';
  if (approval.approval_type.startsWith('meal_log.')) return 'meal_log';
  if (approval.approval_type.startsWith('food_profile.') || approval.approval_type.startsWith('food.')) return 'food_profile';
  if (approval.approval_type.startsWith('ingredient.')) return 'ingredient_profile';
  if (approval.approval_type.startsWith('inventory.')) return 'inventory_operation';
  if (approval.approval_type.startsWith('family_memory.')) return 'family_memory';
  return '';
}

function draftContainsDestructiveAction(value: unknown): boolean {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false;
  const draft = value as Record<string, unknown>;
  if (['delete', 'dispose'].includes(asText(draft.action))) return true;

  return ['operations', 'items', 'stepPreviews', 'steps'].some((key) => asDraftArray(draft[key]).some((item) => draftContainsDestructiveAction(item)));
}

function normalizeSearchText(value: string) {
  return value.trim().toLowerCase();
}

function foodTypeText(value: unknown) {
  switch (value) {
    case 'readyMade':
      return '现成食物';
    case 'selfMade':
      return '自制食物';
    case 'instant':
      return '速食';
    case 'packaged':
      return '包装食品';
    case 'takeout':
      return '外卖';
    case 'diningOut':
      return '外食';
    default:
      return typeof value === 'string' ? value : '';
  }
}

const mealTypeLabel = aiMealTypeLabel;

function validateRecipeDraftForSubmit(recipe: AiGeneratedRecipeDraft) {
  if (!recipe.title.trim()) return '菜谱名不能为空';
  if (typeof recipe.servings !== 'number' || !Number.isFinite(recipe.servings) || recipe.servings <= 0) {
    return '份量需要大于 0';
  }
  if (!Array.isArray(recipe.ingredient_items) || recipe.ingredient_items.length === 0) {
    return '菜谱至少需要 1 种食材';
  }
  const invalidIngredient = recipe.ingredient_items.find((item) => (
    !item.ingredient_id
    || (!isRefToken(item.ingredient_id) && !item.ingredient_name.trim())
  ));
  if (invalidIngredient) {
    return '请选择菜谱中的食材；找不到的食材请先添加';
  }
  const invalidQuantity = recipe.ingredient_items.find((item) => typeof item.quantity !== 'number' || !Number.isFinite(item.quantity) || item.quantity <= 0);
  if (invalidQuantity) {
    return '菜谱食材数量需要大于 0';
  }
  if (!Array.isArray(recipe.steps) || recipe.steps.length === 0) {
    return '菜谱至少需要 1 步';
  }
  const invalidStep = recipe.steps.find((step) => !step.title.trim() && !step.text.trim());
  if (invalidStep) {
    return '每一步至少需要填写标题或说明';
  }
  return '';
}

function validateRecipeOperationDraftForSubmit(draft: Record<string, unknown>) {
  const action = asText(draft.action);
  const payload = typeof draft.payload === 'object' && draft.payload !== null && !Array.isArray(draft.payload) ? (draft.payload as Record<string, unknown>) : {};
  const before = typeof draft.before === 'object' && draft.before !== null && !Array.isArray(draft.before) ? (draft.before as Record<string, unknown>) : {};
  if (!['create', 'update', 'delete'].includes(action)) return '这份菜谱变更无法识别，请重新生成后再试';
  if (action === 'delete') return '';
  return validateRecipeDraftForSubmit(recipeDraftFromRecord(payload, before));
}

function validateIngredientProfileDraftForSubmit(draft: Record<string, unknown>) {
  const operations = asDraftArray(draft.operations);
  if (operations.length === 0) return '食材档案至少需要 1 项操作';
  if (operations.length > 5) return '一次最多处理 5 项食材';
  if (operations.some((op) => asText(op.action) === 'transition_tracking_mode')) {
    if (operations.length > 1) return '切换库存管理方式仅支持单条食材操作';
    return validateIngredientTrackingTransitionForSubmit(draft);
  }
  for (const [index, operation] of operations.entries()) {
    const opAction = asText(operation.action);
    if (!['create', 'update'].includes(opAction)) {
      return operations.length > 1 ? `第 ${index + 1} 项食材操作无法识别` : '这份食材档案操作无法识别，请重新生成后再试';
    }
    const payload = typeof operation.payload === 'object' && operation.payload !== null && !Array.isArray(operation.payload) ? (operation.payload as Record<string, unknown>) : {};
    const error = validateIngredientProfilePayloadForSubmit(payload);
    if (error) return operations.length > 1 ? `第 ${index + 1} 项食材：${error}` : error;
  }
  return '';
}

function validateIngredientProfilePayloadForSubmit(payload: Record<string, unknown>) {
  if (!asText(payload.name).trim()) {
    return '食材名称不能为空';
  }
  if (!asText(payload.default_unit).trim()) {
    return '默认单位不能为空';
  }
  if (!asText(payload.default_storage).trim()) {
    return '默认存放位置不能为空';
  }
  if (asText(payload.default_expiry_mode, 'none') === 'days') {
    const days = payload.default_expiry_days;
    if (typeof days !== 'number' || !Number.isInteger(days) || days <= 0) {
      return '默认保质期天数需要填写大于 0 的整数';
    }
  }
  const threshold = payload.default_low_stock_threshold;
  if (threshold !== null && threshold !== undefined && threshold !== '') {
    if (typeof threshold !== 'number' || !Number.isFinite(threshold) || threshold <= 0) {
      return '低库存提醒值需要大于 0；如果不需要提醒，请留空';
    }
  }
  const conversions = asDraftArray(payload.unit_conversions);
  const invalidConversion = conversions.find((item) => {
    const unit = asText(item.unit).trim();
    const ratio = item.ratio_to_default;
    return !unit || typeof ratio !== 'number' || !Number.isFinite(ratio) || ratio <= 0;
  });
  if (invalidConversion) {
    return '请填写其他单位和大于 0 的换算数量';
  }
  return '';
}

type RecipeCookSchemaVersion = 'recipe_cook_operation.v2' | 'unknown';

function resolveRecipeCookSchemaVersion(approval: AiApprovalRequest, draft: Record<string, unknown>): RecipeCookSchemaVersion {
  const candidates = [asText(draft.schemaVersion), asText(approval.draft_schema_version)];
  for (const candidate of candidates) {
    if (candidate === 'recipe_cook_operation.v2') {
      return candidate;
    }
  }
  return 'unknown';
}

function validateRecipeCookDraftForSubmit(draft: Record<string, unknown>, schemaVersion: RecipeCookSchemaVersion) {
  if (schemaVersion !== 'recipe_cook_operation.v2') {
    return '这份做菜建议已过期，请刷新后重新确认';
  }
  const servings = draft.servings;
  if (typeof servings !== 'number' || !Number.isFinite(servings) || servings <= 0) {
    return '做菜份数需要大于 0';
  }
  if (!asText(draft.date).trim()) {
    return '做菜日期不能为空';
  }
  const mealType = asText(draft.mealType);
  if (!AI_MEAL_TYPE_OPTIONS.some((option) => option.value === mealType)) {
    return '请选择早餐、午餐、晚餐或加餐';
  }
  const shortages = asDraftArray(draft.shortages);
  const allowPartial = draft.allowPartialInventoryDeduction === true;
  if (shortages.length > 0 && !allowPartial) {
    return '这份做菜安排还缺食材，暂时不能确认；请先补充库存或调整份数，再重新生成安排';
  }
  const invalidPreviewItem = asDraftArray(draft.previewItems).find((item) => {
    const quantity = item.requested_quantity;
    return typeof quantity !== 'number' || !Number.isFinite(quantity) || quantity <= 0 || !asText(item.unit).trim();
  });
  if (invalidPreviewItem) {
    return '请补全库存扣减信息中的数量和单位';
  }
  return '';
}

function buildRecipeCookSubmitDraft(draft: Record<string, unknown>) {
  const nextDraft = cloneDraftRecord(draft);
  delete nextDraft.createMealLog;
  delete nextDraft.create_meal_log;
  nextDraft.schemaVersion = 'recipe_cook_operation.v2';
  return nextDraft;
}

function mealPlanItemRecord(value: Record<string, unknown>) {
  return {
    ...value,
    date: asText(value.date),
    mealType: asText(value.mealType, 'dinner'),
    title: asText(value.title) || asText(value.foodName) || asText(value.name),
    foodId: asText(value.foodId) || asText(value.food_id),
    reason: asText(value.reason),
  };
}

function validateMealPlanItemForSubmit(
  item: Record<string, unknown>,
  _foodOptions: readonly AiResourceOption[] = [],
) {
  const record = mealPlanItemRecord(item);
  if (!record.date.trim()) return '每项餐食安排都需要填写日期';
  if (!AI_MEAL_TYPE_OPTIONS.some((option) => option.value === record.mealType)) {
    return '请选择餐食安排的餐别';
  }
  if (!record.foodId.trim()) {
    return '请选择餐食安排中的食物；找不到的食物请先添加';
  }
  const invalidMissing = asDraftArray(item.missingIngredientItems ?? item.missing_ingredient_items).find((ingredient) => {
    const quantity = ingredient.quantity;
    return !asText(ingredient.name).trim() || typeof quantity !== 'number' || !Number.isFinite(quantity) || quantity <= 0 || !asText(ingredient.unit).trim();
  });
  if (invalidMissing) return '缺少的食材需要填写名称、数量和单位，数量必须大于 0';
  return '';
}

function validateMealPlanDraftForSubmit(
  draft: Record<string, unknown>,
  foodOptions: readonly AiResourceOption[] = [],
) {
  const operations = asDraftArray(draft.operations);
  if (operations.length === 0) return '餐食计划至少需要 1 项安排';
  for (const operation of operations) {
    const action = asText(operation.action);
    const payload = typeof operation.payload === 'object' && operation.payload !== null && !Array.isArray(operation.payload) ? (operation.payload as Record<string, unknown>) : {};
    if (action === 'create' || action === 'update') {
      const itemError = validateMealPlanItemForSubmit(payload, foodOptions);
      if (itemError) return itemError;
    } else if (action === 'set_status') {
      if (asText(payload.status) === 'cooked') return '请通过做菜完成或记录这餐来完成计划';
      if (!['planned', 'skipped'].includes(asText(payload.status))) {
        return '请选择计划状态';
      }
    } else if (action !== 'delete') {
      return '这项餐食计划无法识别，请重新生成';
    }
  }
  return '';
}

function shoppingListQuantityMode(value: Record<string, unknown>) {
  const mode = asText(value.quantityMode) || asText(value.quantity_mode);
  return mode === 'not_track_quantity' ? 'not_track_quantity' : 'track_quantity';
}

function shoppingListItemRecord(value: Record<string, unknown>) {
  const quantityMode = shoppingListQuantityMode(value);
  const quantity = draftNumberInputValue(value.quantity, 1);
  const unit = asText(value.unit, '份');
  const ingredientId = asText(value.ingredientId) || asText(value.ingredient_id);
  const foodId = asText(value.foodId) || asText(value.food_id);
  const title = !ingredientId && !foodId && typeof value.title === 'string'
    ? value.title
    : (asText(value.title) || asText(value.ingredientName) || asText(value.ingredient_name) || asText(value.name));
  return {
    ...value,
    title,
    ingredientId,
    foodId,
    quantityMode,
    quantity,
    unit,
    displayLabel: asText(value.displayLabel) || asText(value.display_label) || '需要补充',
    reason: asText(value.reason),
    done: Boolean(value.done),
  };
}

function validateShoppingListItemForSubmit(item: Record<string, unknown>) {
  const record = shoppingListItemRecord(item);
  if (record.ingredientId.trim() && record.foodId.trim()) {
    return '每项采购内容不能同时关联食材和成品';
  }
  if (!record.title.trim() && !isRefToken(record.ingredientId) && !isRefToken(record.foodId)) {
    return '请填写采购名称或选择采购食材';
  }
  if (!SHOPPING_QUANTITY_MODE_OPTIONS.some((option) => option.value === record.quantityMode)) {
    return '请选择采购数量的记录方式';
  }
  if (record.quantityMode === 'not_track_quantity') {
    return record.displayLabel.trim() ? '' : '请填写需要补充的内容';
  }
  if (typeof record.quantity !== 'number' || !Number.isFinite(record.quantity) || record.quantity <= 0) {
    return '采购数量需要大于 0';
  }
  if (!record.unit.trim()) return '请填写采购单位';
  return '';
}

function validateShoppingListDraftForSubmit(draft: Record<string, unknown>) {
  const operations = asDraftArray(draft.operations);
  if (operations.length === 0) return '采购清单至少需要 1 项内容';
  for (const operation of operations) {
    const action = asText(operation.action);
    const payload = typeof operation.payload === 'object' && operation.payload !== null && !Array.isArray(operation.payload) ? (operation.payload as Record<string, unknown>) : {};
    if (action === 'create' || action === 'update') {
      const itemError = validateShoppingListItemForSubmit(payload);
      if (itemError) return itemError;
    } else if (action === 'set_done') {
      if (typeof payload.done !== 'boolean') return '请选择采购状态';
    } else if (action !== 'delete') {
      return '这项采购清单变更无法识别，请重新生成';
    }
  }
  return '';
}

function validateFoodProfilePayloadForSubmit(
  payload: Record<string, unknown>,
  before: Record<string, unknown> = {},
) {
  const record = foodProfileRecord(payload, before);
  if (!record.name.trim()) return '食物名称不能为空';
  if (!FOOD_TYPE_OPTIONS.some((option) => option.value === record.type)) {
    return '请选择食物类型';
  }
  const invalidMealType = record.suitableMealTypes.find((mealType) => !AI_MEAL_TYPE_OPTIONS.some((option) => option.value === mealType));
  if (invalidMealType) return '请选择有效的餐别';
  if (record.defaultLowStockThreshold != null && record.defaultLowStockThreshold !== '') {
    const parsedThreshold = parseOptionalFoodThreshold(String(record.defaultLowStockThreshold));
    if (parsedThreshold.error) return parsedThreshold.error;
  }
  const unitError = validateFoodDefaultUnitAgainstConversions(record.defaultUnit, record.unitConversions);
  if (unitError) return unitError;
  return '';
}

function validateFoodProfileDraftForSubmit(draft: Record<string, unknown>) {
  const action = asText(draft.action);
  if (!['create', 'update', 'set_favorite'].includes(action)) {
    return '这份食物资料变更无法识别，请重新生成后再试';
  }
  const payload = typeof draft.payload === 'object' && draft.payload !== null && !Array.isArray(draft.payload) ? (draft.payload as Record<string, unknown>) : {};
  if (action === 'set_favorite') {
    return typeof payload.favorite === 'boolean' ? '' : '请选择是否收藏';
  }
  const before = typeof draft.before === 'object' && draft.before !== null && !Array.isArray(draft.before) ? (draft.before as Record<string, unknown>) : {};
  return validateFoodProfilePayloadForSubmit(payload, before);
}

function validateMealLogDraftForSubmit(
  draft: Record<string, unknown>,
  foodOptions: readonly AiResourceOption[] = [],
) {
  const action = asText(draft.action);
  if (action === 'update_composition') return validateMealCompositionCorrectionForSubmit(draft);
  if (action === 'rate_food') {
    const ratings = asDraftArray((draft.payload as Record<string, unknown> | undefined)?.foodEntryRatings);
    if (ratings.length === 0) return '餐食评分至少需要 1 项食物';
    const invalidRating = ratings.find((item) => {
      const rating = item.rating;
      if (rating === null || rating === undefined) return false;
      return typeof rating !== 'number' || !Number.isFinite(rating) || rating < 0.5 || rating > 5;
    });
    return invalidRating ? '评分需要在 0.5 到 5 分之间' : '';
  }
  if (action === 'update_details') return '';
  if (action !== 'create') return '这份餐食记录草稿无法识别，请重新生成';
  const record = typeof draft.payload === 'object' && draft.payload !== null && !Array.isArray(draft.payload) ? (draft.payload as Record<string, unknown>) : {};
  if (!asText(record.date).trim()) return '餐食日期不能为空';
  if (!AI_MEAL_TYPE_OPTIONS.some((option) => option.value === asText(record.mealType))) {
    return '请选择早餐、午餐、晚餐或加餐';
  }
  const foods = mealLogFoodsFromDraft(record.foods);
  if (foods.length === 0) return '餐食记录至少需要 1 项食物';
  const invalidFood = foods.find((food) => !asText(food.foodId).trim());
  if (invalidFood) return '请选择餐食记录中的食物；找不到的食物请先添加';
  const invalidServing = foods.find((food) => typeof food.servings !== 'number' || !Number.isFinite(food.servings) || food.servings <= 0);
  if (invalidServing) return '每项食物的份数需要大于 0';
  for (const food of foods) {
    if (!food.deductStock) continue;
    const isDeferredRefFood = isRefToken(food.foodId);
    const selectedFood = isDeferredRefFood
      ? null
      : (foodOptions.find((option) => option.id === food.foodId) ?? null);
    const displayFoodName = asText(food.name) || selectedFood?.label || (isDeferredRefFood ? '前置新建食物' : '该食物');
    const effectiveFoodType = food.foodType || selectedFood?.foodType || '';
    if (!isDeferredRefFood && effectiveFoodType && !READY_LIKE_FOOD_TYPES.has(effectiveFoodType)) {
      return '只有成品、速食或包装食品可以在记录餐食时扣减库存';
    }
    const effectiveStockUnit = food.stockUnit.trim() || selectedFood?.unit || '';
    const hasCurrentStock = food.stockCurrentQuantity.trim() !== '';
    // Only require client-side stockUnit when the food's stock snapshot is hydrated (single-card draft)
    // or explicitly resolved in foodOptions; deferred changeset concrete items resolve default unit server-side.
    if (!isDeferredRefFood && (hasCurrentStock || selectedFood !== null) && !effectiveStockUnit) {
      return `${displayFoodName}未设置库存单位，请先补充。`;
    }
    const currentQuantity = hasCurrentStock ? Number(food.stockCurrentQuantity) : Number.NaN;
    const parsed = parseFoodStockQuantity(
      food.stockQuantity,
      `${displayFoodName}扣减数量`,
      hasCurrentStock && Number.isFinite(currentQuantity) && currentQuantity > 0 ? currentQuantity : null,
    );
    if (parsed.error) return parsed.error;
    if (hasCurrentStock && parsed.quantity !== null && Number.isFinite(currentQuantity) && parsed.quantity > currentQuantity) {
      return `${displayFoodName}当前最多只能扣减 ${food.stockCurrentQuantity} ${effectiveStockUnit}`;
    }
  }
  return '';
}

interface AiApprovalFailureItem {
  operationId: string;
  action: string;
  targetId: string;
  summary: string;
  currentValue: {
    id: string;
    label: string;
    summary: string;
    payload?: Record<string, unknown> | null;
  } | null;
  recoveryHint: string;
}

interface AiApprovalFailureSummary {
  errorMessage: string;
  failedOperationIds: string[];
  failedOperationSummaries: AiApprovalFailureItem[];
  hasConflictHint: boolean;
}

function approvalFailureCopy(value: unknown, fallback: string): string {
  const text = asText(value).trim();
  if (!text) return '';
  // Backend failure payloads may contain operation ids, row versions, or other
  // implementation details. Keep those out of the user-facing approval card.
  return /操作\s*(?:ID|id)|ai[_-]op|row[_-]?version|operation[_-]?id|当前业务值|业务值|基线|版本冲突/.test(text) ? fallback : text;
}

// Approval metadata is generated by several backend workflows and older
// versions still use internal terms such as “入库” and “购物清单”.  Keep the
// API contract unchanged, but present one consistent vocabulary in the UI.
function localizeApprovalCopy(value: unknown): string {
  let text = asText(value);
  if (!text) return '';
  const replacements: Array<[string, string]> = [
    ['确认应用餐食计划变更', '确认调整餐食计划'],
    ['确认应用购物清单变更', '确认应用采购清单变更'],
    ['确认修改购物清单', '确认修改采购清单'],
    ['确认添加购物清单', '确认添加采购清单'],
    ['确认创建购物清单', '确认创建采购清单'],
    ['入库并完成采购项', '加入库存并完成待买内容'],
    ['仅完成采购项', '只记录已购买，不加入库存'],
    ['直接入库', '直接加入库存'],
    ['确认入库', '确认加入库存'],
    ['统一入库', '统一加入库存'],
    ['登记库存', '记录库存'],
    ['确认库存处理', '确认库存变更'],
    ['库存处理结果', '库存变更结果'],
    ['库存处理内容', '库存变更'],
    ['库存处理', '库存变更'],
    ['购物清单项目', '采购清单内容'],
    ['购物清单', '采购清单'],
    ['采购项', '待买内容'],
    ['菜单计划', '餐食计划'],
    ['食物资料', '食物信息'],
    ['食材档案', '食材信息'],
  ];
  for (const [from, to] of replacements) {
    text = text.split(from).join(to);
  }
  return text;
}

function getApprovalFailureSummary(approval: AiApprovalRequest): AiApprovalFailureSummary | null {
  const value = approval.failure_summary;
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return null;
  const rawErrorMessage = asText(value.errorMessage);
  const errorMessage = approvalFailureCopy(rawErrorMessage, '这项变更没有保存成功，请核对最新内容后重试。');
  const failedOperationIds = Array.isArray(value.failedOperationIds) ? value.failedOperationIds.map((item) => asText(item)).filter(Boolean) : [];
  const failedOperationSummaries = Array.isArray(value.failedOperationSummaries)
    ? value.failedOperationSummaries
        .filter((item): item is Record<string, unknown> => typeof item === 'object' && item !== null && !Array.isArray(item))
        .map((item) => ({
          operationId: asText(item.operationId),
          action: asText(item.action),
          targetId: asText(item.targetId),
          summary: asText(item.summary),
          currentValue:
            typeof item.currentValue === 'object' && item.currentValue !== null && !Array.isArray(item.currentValue)
              ? {
                  id: asText((item.currentValue as Record<string, unknown>).id),
                  label: asText((item.currentValue as Record<string, unknown>).label),
                  summary: asText((item.currentValue as Record<string, unknown>).summary),
                  payload:
                    typeof (item.currentValue as Record<string, unknown>).payload === 'object' && (item.currentValue as Record<string, unknown>).payload !== null && !Array.isArray((item.currentValue as Record<string, unknown>).payload)
                      ? ((item.currentValue as Record<string, unknown>).payload as Record<string, unknown>)
                      : null,
                }
              : null,
          recoveryHint: approvalFailureCopy(item.recoveryHint, '内容已更新，请按最新内容调整草稿后重试。'),
        }))
    : [];
  if (!errorMessage && failedOperationIds.length === 0 && failedOperationSummaries.length === 0) return null;
  return {
    errorMessage,
    failedOperationIds,
    failedOperationSummaries,
    hasConflictHint: /版本|冲突|基线|已变更|已更新/.test(rawErrorMessage),
  };
}

export type AiApprovalDecisionSubmit = (approval: AiApprovalRequest, decision: 'approved' | 'rejected', values: Record<string, unknown>, comment?: string) => Promise<void> | void;

export type AiApprovalQueuePosition = {
  index: number;
  total: number;
  isQueuedLocked: boolean;
};

export function ApprovalPanel({
  approval,
  foods = EMPTY_FOODS,
  ingredients = EMPTY_INGREDIENTS,
  resourceOptionLoader,
  onDecision,
  isLatest = true,
  canSubmit = true,
  submitDisabledReason,
  queuePosition,
  executionFailed = false,
}: {
  approval: AiApprovalRequest;
  foods?: Food[];
  ingredients?: Ingredient[];
  resourceOptionLoader?: AiResourceOptionLoader;
  onDecision: AiApprovalDecisionSubmit;
  isLatest?: boolean;
  canSubmit?: boolean;
  submitDisabledReason?: string;
  queuePosition?: AiApprovalQueuePosition;
  executionFailed?: boolean;
}) {
  const [structuredDraft, setStructuredDraft] = useState<Record<string, unknown>>(() => cloneDraftRecord(getApprovalDraft(approval)));
  const [changesetBundle, setChangesetBundle] = useState<AiChangesetBundle | null>(() => (
    isChangesetApproval(approval) ? cloneChangesetBundle(getApprovalChangeset(approval)) : null
  ));
  const [commitConflict, setCommitConflict] = useState<AiChangesetCommitConflict | null>(null);
  const [draftJson, setDraftJson] = useState(() => JSON.stringify(getApprovalDraft(approval), null, 2));
  const [comment, setComment] = useState(() => approval.comment ?? '');
  const [isCommentOpen, setIsCommentOpen] = useState(Boolean(approval.comment?.trim() || approval.require_reject_comment));
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [loadedResourceOptions, setLoadedResourceOptions] = useState<Record<AiResourceKind, AiResourceOption[]>>({
    food: [],
    ingredient: [],
  });

  const isQueuedLocked = Boolean(queuePosition?.isQueuedLocked);
  const [isExpanded, setIsExpanded] = useState(isLatest && approval.status === 'pending' && !isQueuedLocked);
  const bodyWrapperRef = useRef<HTMLDivElement | null>(null);
  const commentFieldRef = useRef<HTMLDivElement | null>(null);
  const shouldScrollCommentRef = useRef(false);

  useEffect(() => {
    setIsExpanded(isLatest && approval.status === 'pending' && !isQueuedLocked);
  }, [isLatest, approval.id, approval.status, isQueuedLocked]);

  useEffect(() => {
    if (!isCommentOpen || !shouldScrollCommentRef.current) return;
    shouldScrollCommentRef.current = false;
    commentFieldRef.current?.scrollIntoView?.({ block: 'nearest' });
  }, [isCommentOpen]);

  useEffect(() => {
    const wrapper = bodyWrapperRef.current;
    if (!wrapper) return;
    if (isExpanded) {
      wrapper.removeAttribute('inert');
    } else {
      wrapper.setAttribute('inert', '');
    }
  }, [isExpanded]);

  useEffect(() => {
    if (approval.status !== 'pending') {
      setCommitConflict(null);
      setComment(approval.comment ?? '');
      setIsCommentOpen(Boolean(approval.comment?.trim() || approval.require_reject_comment));
      if (isChangesetApproval(approval)) {
        setChangesetBundle(cloneChangesetBundle(getApprovalChangeset(approval)));
      } else {
        const nextDraft = cloneDraftRecord(getApprovalDraft(approval));
        setStructuredDraft(nextDraft);
        setDraftJson(JSON.stringify(nextDraft, null, 2));
      }
    }
  }, [approval]);

  const currentApproval = approval;
  const displayApprovalTitle = localizeApprovalCopy(currentApproval.title);
  const displayApprovalInstruction = localizeApprovalCopy(currentApproval.instruction) || '请核对下面的内容后再确认。';
  const displayApproveLabel = localizeApprovalCopy(currentApproval.approve_label);
  const displayRejectLabel = localizeApprovalCopy(currentApproval.reject_label);
  const pendingButLocked = currentApproval.status === 'pending' && !canSubmit;
  const readonly = currentApproval.status !== 'pending' || pendingButLocked;
  const changesetApproval = isChangesetApproval(currentApproval);
  const failureSummary = getApprovalFailureSummary(currentApproval);
  const approvalInstruction = approvalFailureCopy(displayApprovalInstruction, '请核对下面的内容后再确认。');
  const draftType = changesetApproval ? 'changeset_bundle' : getDraftType(currentApproval, structuredDraft);
  const recipeCookSchemaVersion = draftType === 'recipe_cook' ? resolveRecipeCookSchemaVersion(currentApproval, structuredDraft) : 'unknown';
  const recipeCookRequiresRegeneration = draftType === 'recipe_cook' && recipeCookSchemaVersion !== 'recipe_cook_operation.v2';
  const usesStructuredDraftEditor = ['recipe', 'recipe_cook', 'meal_plan', 'shopping_list', 'inventory_intake', 'meal_log', 'food_profile', 'ingredient_profile', 'inventory_operation', 'family_memory'].includes(draftType);
  const inventoryOperationDraft = useMemo(() => inventoryOperationDraftFromRecord(structuredDraft), [structuredDraft]);
  const isDestructiveConfirmation = !readonly && (
    (usesStructuredDraftEditor && draftContainsDestructiveAction(structuredDraft))
    || (changesetApproval && Boolean(changesetBundle?.items.some((item) => item.selected && draftContainsDestructiveAction(item.payload))))
  );
  const staticFoodOptions = useMemo<AiResourceOption[]>(
    () =>
      foods.map((food) => ({
        id: food.id,
        label: food.name,
        description: dedupeDisplayParts([food.category, foodTypeText(food.type)]),
        imageUrl: resolveMediaUrl(food.images?.[0], 'thumb') ?? AI_RESOURCE_IMAGE_FALLBACK,
        unit: food.stock_unit,
        foodType: food.type,
        stockQuantity: food.stock_quantity,
      })),
    [foods],
  );
  const staticIngredientOptions = useMemo<AiResourceOption[]>(
    () =>
      ingredients.map((ingredient) => ({
        id: ingredient.id,
        label: ingredient.name,
        description: [ingredient.category, ingredient.default_unit].filter(Boolean).join(' · '),
        imageUrl: resolveMediaUrl(ingredient.image, 'thumb') ?? AI_RESOURCE_IMAGE_FALLBACK,
        unit: ingredient.default_unit,
        quantityTrackingMode: ingredient.quantity_tracking_mode,
      })),
    [ingredients],
  );
  const foodOptions = useMemo(() => Array.from(new Map([...staticFoodOptions, ...loadedResourceOptions.food].map((option) => [option.id, option])).values()), [staticFoodOptions, loadedResourceOptions.food]);
  const ingredientOptions = useMemo(() => Array.from(new Map([...staticIngredientOptions, ...loadedResourceOptions.ingredient].map((option) => [option.id, option])).values()), [staticIngredientOptions, loadedResourceOptions.ingredient]);
  const foodCategoryOptions = useMemo(() => Array.from(new Set([...foods.map((food) => food.category).filter(Boolean), ...FOOD_CATEGORY_PRESETS])).map((category) => ({ value: category, label: category })), [foods]);
  const loadApprovalResourceOptions = useCallback<AiResourceOptionLoader>(
    async (kind, params) => {
      const staticOptions = kind === 'food' ? staticFoodOptions : staticIngredientOptions;
      const normalizedQuery = normalizeSearchText(params.query);
      const nextOptions = resourceOptionLoader
        ? await resourceOptionLoader(kind, params)
        : staticOptions.filter((option) => !normalizedQuery || normalizeSearchText(`${option.label} ${option.description ?? ''}`).includes(normalizedQuery)).slice(params.offset, params.offset + params.limit);
      setLoadedResourceOptions((current) => {
        const merged = new Map(current[kind].map((option) => [option.id, option]));
        nextOptions.forEach((option) => merged.set(option.id, option));
        return { ...current, [kind]: Array.from(merged.values()) };
      });
      return nextOptions;
    },
    [resourceOptionLoader, staticFoodOptions, staticIngredientOptions],
  );
  const validateChildDraftPayload = useCallback((childDraftType: string, payload: Record<string, unknown>) => {
    if (childDraftType === 'recipe') return validateRecipeOperationDraftForSubmit(payload);
    if (childDraftType === 'recipe_cook') {
      const schemaVersion = asText(payload.schemaVersion);
      const resolvedVersion = schemaVersion === 'recipe_cook_operation.v2'
        ? schemaVersion
        : 'unknown';
      return validateRecipeCookDraftForSubmit(payload, resolvedVersion);
    }
    if (childDraftType === 'inventory_operation') return validateInventoryOperationDraftForSubmit(inventoryOperationDraftFromRecord(payload));
    if (childDraftType === 'ingredient_profile') return validateIngredientProfileDraftForSubmit(payload);
    if (childDraftType === 'meal_log') return validateMealLogDraftForSubmit(payload, foodOptions);
    if (childDraftType === 'meal_plan') return validateMealPlanDraftForSubmit(payload, foodOptions);
    if (childDraftType === 'shopping_list') return validateShoppingListDraftForSubmit(payload);
    if (childDraftType === 'inventory_intake') return validateInventoryIntakeDraftForSubmit(payload);
    if (childDraftType === 'food_profile') return validateFoodProfileDraftForSubmit(payload);
    if (childDraftType === 'family_memory') return validateFamilyMemoryDraftForSubmit(payload);
    return '';
  }, [foodOptions]);

  const handleDeselectChangesetConflicts = useCallback(() => {
    if (!changesetBundle || !commitConflict) return;
    const conflictIds = new Set(commitConflict.conflicts.map((entry) => entry.draftId));
    setChangesetBundle((current) => (current ? deselectConflictingItems(current, conflictIds) : current));
    setCommitConflict(null);
    setError(null);
  }, [changesetBundle, commitConflict]);

  const handleApplyLatestChangesetConflictState = useCallback(() => {
    if (!changesetBundle || !commitConflict) return;
    setChangesetBundle((current) => (current ? applyLatestConflictState(current, commitConflict.conflicts) : current));
    setCommitConflict(null);
    setError(null);
  }, [changesetBundle, commitConflict]);

  const submitDecision = async (decision: 'approved' | 'rejected') => {
    if (isSubmitting) return;
    setError(null);
    setCommitConflict(null);
    if (pendingButLocked) {
      if (submitDisabledReason) {
        setError(submitDisabledReason);
      }
      return;
    }
    const isRejecting = decision === 'rejected';
    let values: Record<string, unknown>;
    if (isRejecting) {
      values = {};
    } else if (changesetApproval && changesetBundle) {
      const changesetError = validateChangesetBundleForSubmit(changesetBundle, validateChildDraftPayload);
      if (changesetError) {
        setError(changesetError);
        return;
      }
      values = buildChangesetSubmitValues(changesetBundle);
    } else if (usesStructuredDraftEditor) {
      if (draftType === 'recipe') {
        const recipeOperationError = validateRecipeOperationDraftForSubmit(structuredDraft);
        if (recipeOperationError) {
          setError(recipeOperationError);
          return;
        }
      }
      if (draftType === 'inventory_operation') {
        const inventoryError = validateInventoryOperationDraftForSubmit(inventoryOperationDraft);
        if (inventoryError) {
          setError(inventoryError);
          return;
        }
      }
      if (draftType === 'ingredient_profile') {
        const ingredientError = validateIngredientProfileDraftForSubmit(structuredDraft);
        if (ingredientError) {
          setError(ingredientError);
          return;
        }
      }
      if (draftType === 'recipe_cook') {
        const recipeCookError = validateRecipeCookDraftForSubmit(structuredDraft, recipeCookSchemaVersion);
        if (recipeCookError) {
          setError(recipeCookError);
          return;
        }
      }
      if (draftType === 'meal_log') {
        const mealLogError = validateMealLogDraftForSubmit(structuredDraft, foodOptions);
        if (mealLogError) {
          setError(mealLogError);
          return;
        }
      }
      if (draftType === 'meal_plan') {
        const mealPlanError = validateMealPlanDraftForSubmit(structuredDraft, foodOptions);
        if (mealPlanError) {
          setError(mealPlanError);
          return;
        }
      }
      if (draftType === 'shopping_list') {
        const shoppingListError = validateShoppingListDraftForSubmit(structuredDraft);
        if (shoppingListError) {
          setError(shoppingListError);
          return;
        }
      }
      if (draftType === 'inventory_intake') {
        const inventoryIntakeError = validateInventoryIntakeDraftForSubmit(structuredDraft);
        if (inventoryIntakeError) {
          setError(inventoryIntakeError);
          return;
        }
      }
      if (draftType === 'family_memory') {
        const memoryError = validateFamilyMemoryDraftForSubmit(structuredDraft);
        if (memoryError) {
          setError(memoryError);
          return;
        }
      }
      if (draftType === 'food_profile') {
        const foodProfileError = validateFoodProfileDraftForSubmit(structuredDraft);
        if (foodProfileError) {
          setError(foodProfileError);
          return;
        }
        values = { draft: normalizeFoodProfileDraftForSubmit(structuredDraft) };
      } else if (draftType === 'recipe_cook') {
        values = { draft: buildRecipeCookSubmitDraft(structuredDraft) };
      } else if (draftType === 'meal_log') {
        values = { draft: normalizeMealLogDraftForSubmit(structuredDraft) };
      } else {
        values = { draft: structuredDraft };
      }
    } else {
      try {
        const draft = JSON.parse(draftJson) as Record<string, unknown>;
        values = { draft };
      } catch {
        setError('待确认内容格式不正确，请重新生成后再试。');
        return;
      }
    }
    try {
      setIsSubmitting(true);
      await onDecision(currentApproval, decision, values, comment);
    } catch (reason) {
      const parsedConflict = aiChangesetCommitConflictFromError(reason);
      if (parsedConflict) {
        setCommitConflict(parsedConflict);
        setError(null);
      } else {
        setError(reason instanceof Error ? reason.message : '保存确认结果失败，请重试');
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  const briefSummary = useMemo(() => {
    if (changesetApproval && changesetBundle) {
      return summarizeChangesetBundle(changesetBundle);
    }
    if (usesStructuredDraftEditor) {
      if (draftType === 'meal_plan') {
        const operations = asDraftArray(structuredDraft.operations);
        if (operations.length === 0) return '还没有餐食安排';
        const isPureCreate = operations.every((op) => asText(op.action) === 'create');
        if (isPureCreate) {
          const payloads = operations.map((op) => (
            typeof op.payload === 'object' && op.payload !== null && !Array.isArray(op.payload)
              ? (op.payload as Record<string, unknown>)
              : {}
          ));
          const dates = Array.from(new Set(payloads.map((item) => asText(item.date)).filter(Boolean)));
          const mealTypes = Array.from(
            new Set(payloads.map((item) => mealTypeLabel(item.mealType)).filter(Boolean)),
          );
          const dateStr = dates.length > 1 ? `${dates.length} 天` : dates[0] || '';
          const mealStr = mealTypes.join('、');
          return `${operations.length} 项餐食安排${dateStr || mealStr ? `（${[dateStr, mealStr].filter(Boolean).join(' · ')}）` : ''}`;
        }
        const labels = operations.map((item) => {
          const action = asText(item.action);
          return action === 'create' ? '新增' : action === 'update' ? '修改' : action === 'set_status' ? '更新状态' : '删除';
        });
        return `${operations.length} 项餐食计划变更 · ${Array.from(new Set(labels)).join('、')}`;
      }
      if (draftType === 'shopping_list') {
        const operations = asDraftArray(structuredDraft.operations);
        if (operations.length > 0 && operations.every((op) => asText(op.action) === 'create')) {
          return `${operations.length} 项采购内容`;
        }
        if (operations.length > 0) {
          const labels = operations.map((item) => {
            const action = asText(item.action);
            return action === 'create' ? '新增' : action === 'update' ? '修改' : action === 'set_done' ? '更新状态' : '删除';
          });
          return `${operations.length} 项采购清单变更 · ${Array.from(new Set(labels)).join('、')}`;
        }
        return '0 项采购内容';
      }
      if (draftType === 'inventory_intake') {
        const items = asDraftArray(structuredDraft.items);
        const ignored = asDraftArray(structuredDraft.ignoredItems);
        const executable = items.filter((item) => asText(item.action) !== 'skip');
        return `${executable.length} 项内容将加入库存${ignored.length ? ` · ${ignored.length} 项已忽略` : ''}`;
      }
      if (draftType === 'meal_log') {
        const action = asText(structuredDraft.action, 'create');
        const payload = typeof structuredDraft.payload === 'object' && structuredDraft.payload !== null && !Array.isArray(structuredDraft.payload) ? (structuredDraft.payload as Record<string, unknown>) : {};
        if (action === 'create') {
          const date = asText(payload.date);
          const mealLabel = mealTypeLabel(payload.mealType);
          const foodsCount = asDraftArray(payload.foods).length;
          return `${[date, mealLabel].filter(Boolean).join(' ')} · ${foodsCount} 项食物`;
        }
        const before = typeof structuredDraft.before === 'object' && structuredDraft.before !== null && !Array.isArray(structuredDraft.before) ? (structuredDraft.before as Record<string, unknown>) : {};
        const actionLabel = action === 'update_details'
          ? '补充'
          : action === 'rate_food'
            ? '评分'
            : '纠正组成';
        return [actionLabel, asText(before.date), mealTypeLabel(before.mealType)].filter(Boolean).join(' · ');
      }
      if (draftType === 'recipe_cook') {
        const mealType = asText(structuredDraft.mealType);
        const mealLabel = mealTypeLabel(mealType) || mealType;
        const shortageList = asDraftArray(structuredDraft.shortages);
        const shortages = shortageList.length;
        const allowPartial = structuredDraft.allowPartialInventoryDeduction === true;
        const hasPartialAvailable = allowPartial && shortageList.some((item) => (
          Boolean(asText(item.ingredient_id).trim())
          && asText(item.shortage_type) !== 'presence'
          && asNumber(item.available_quantity, 0) > 0
        ));
        const stockCopy = shortages
          ? allowPartial
            ? hasPartialAvailable
              ? `按现有库存扣减（含 ${shortages} 项缺口）`
              : `跳过 ${shortages} 项缺料，扣减现有库存`
            : `缺少食材 ${shortages} 项`
          : '库存可做';
        return [asText(structuredDraft.title), `${asNumber(structuredDraft.servings, 1)} 份`, mealLabel, stockCopy].filter(Boolean).join(' · ');
      }
      if (draftType === 'food_profile') {
        const record = typeof structuredDraft.payload === 'object' && structuredDraft.payload !== null && !Array.isArray(structuredDraft.payload) ? (structuredDraft.payload as Record<string, unknown>) : {};
        const action = asText(structuredDraft.action, 'create');
        const name = asText(record.name) || asText((structuredDraft.before as Record<string, unknown> | undefined)?.name);
        if (action === 'create') {
          const type = asText(record.type);
          const typeLabel = FOOD_TYPE_OPTIONS.find((o) => o.value === type)?.label || foodTypeText(type);
          const category = asText(record.category);
          return dedupeDisplayParts([name, typeLabel, category]);
        }
        const actionLabel = action === 'update' ? '修改' : '收藏';
        return [actionLabel, name].filter(Boolean).join(' · ');
      }
      if (draftType === 'ingredient_profile') {
        const operations = asDraftArray(structuredDraft.operations);
        if (operations.length > 1) {
          const names = operations
            .map((op) => {
              const opPayload = typeof op.payload === 'object' && op.payload !== null && !Array.isArray(op.payload) ? (op.payload as Record<string, unknown>) : {};
              const opBefore = typeof op.before === 'object' && op.before !== null && !Array.isArray(op.before) ? (op.before as Record<string, unknown>) : {};
              return asText(opPayload.name) || asText(opBefore.name);
            })
            .filter(Boolean);
          return `${operations.length} 项食材${names.length ? ` · ${names.join('、')}` : ''}`;
        }
        const singleOp = operations[0] ?? {};
        const record = typeof singleOp.payload === 'object' && singleOp.payload !== null && !Array.isArray(singleOp.payload) ? (singleOp.payload as Record<string, unknown>) : {};
        const before = typeof singleOp.before === 'object' && singleOp.before !== null && !Array.isArray(singleOp.before) ? (singleOp.before as Record<string, unknown>) : {};
        const action = asText(singleOp.action, 'create');
        const name = asText(record.name) || asText(before.name);
        const category = asText(record.category) || asText(before.category);
        const unit = asText(record.default_unit) || asText(before.default_unit);
        const actionLabel = action === 'update'
          ? '修改'
          : action === 'transition_tracking_mode'
            ? '切换管理方式'
            : '新增';
        return [name, actionLabel, category, unit ? `单位：${unit}` : ''];
      }
      if (draftType === 'recipe') {
        const action = asText(structuredDraft.action, 'create');
        const payload = typeof structuredDraft.payload === 'object' && structuredDraft.payload !== null && !Array.isArray(structuredDraft.payload) ? (structuredDraft.payload as Record<string, unknown>) : {};
        const before = typeof structuredDraft.before === 'object' && structuredDraft.before !== null && !Array.isArray(structuredDraft.before) ? (structuredDraft.before as Record<string, unknown>) : {};
        const title = asText(payload.title) || asText(before.title);
        const actionLabel = action === 'update' ? '修改' : action === 'delete' ? '删除' : '新增';
        return [actionLabel, title].filter(Boolean).join(' · ');
      }
      if (draftType === 'inventory_operation') {
        const operations = inventoryOperationDraft.operations;
        const labels = operations.map((item) => INVENTORY_ACTION_OPTIONS.find((option) => option.value === item.action)?.label ?? '处理');
        return `${operations.length} 项库存变更 · ${Array.from(new Set(labels)).join('、')}`;
      }
      if (draftType === 'family_memory') {
        const action = asText(structuredDraft.action);
        const payload = typeof structuredDraft.payload === 'object' && structuredDraft.payload !== null && !Array.isArray(structuredDraft.payload) ? (structuredDraft.payload as Record<string, unknown>) : {};
        const before = typeof structuredDraft.before === 'object' && structuredDraft.before !== null && !Array.isArray(structuredDraft.before) ? (structuredDraft.before as Record<string, unknown>) : {};
        const summaryText = asText(structuredDraft.content) || asText(payload.content) || asText(before.content);
        const actionLabel = action === 'update' ? '更新' : action === 'delete' || action === 'archive' ? '停用' : '记住';
        return [actionLabel, summaryText].filter(Boolean).join(' · ');
      }
    }
    return '';
  }, [changesetApproval, changesetBundle, usesStructuredDraftEditor, draftType, structuredDraft, inventoryOperationDraft]);
  const briefSummaryParts = Array.isArray(briefSummary) ? briefSummary : briefSummary ? [briefSummary] : [];
  const isIngredientProfileBrief = draftType === 'ingredient_profile' && Array.isArray(briefSummary);
  const ingredientProfileBriefPartClasses = ['part-name', 'part-action', 'part-category', 'part-unit'];
  const headingTitleId = useId();
  const headingInstructionId = useId();
  const isApprovedButFailed = currentApproval.status === 'approved' && executionFailed;
  const statusBadgeClass = isQueuedLocked
    ? 'status-queued'
    : isApprovedButFailed
      ? 'status-failed'
      : `status-${currentApproval.status}`;
  const statusBadgeLabel = isQueuedLocked
    ? '排队中'
    : isApprovedButFailed
      ? '已确认 · 未写入'
      : (readonly ? approvalStatusText(currentApproval.status) : '待确认');
  const headInstructionText = isQueuedLocked && !isExpanded && submitDisabledReason
    ? submitDisabledReason
    : approvalInstruction;
  const ingredientOps = draftType === 'ingredient_profile' ? asDraftArray(structuredDraft.operations) : [];
  const headerIconKind: AiDraftIconKind = changesetApproval
    ? 'changeset'
    : draftType === 'ingredient_profile' && ingredientOps.length === 1 && asText(ingredientOps[0].action) === 'transition_tracking_mode'
      ? 'tracking_transition'
      : draftType === 'meal_log' && asText(structuredDraft.action) === 'update_composition'
        ? 'meal_composition'
        : draftTypeToIconKind(draftType);

  return (
    <section className={`ai-approval-panel${isExpanded ? ' is-expanded' : ' is-collapsed'}${isQueuedLocked ? ' is-queued-locked' : ''}`}>
      <div className="ai-approval-head-shell">
        <div className="ai-approval-head-copy">
          <div className="ai-approval-title-row">
            <div className="ai-approval-heading-line">
              {queuePosition && queuePosition.total > 1 ? (
                <span
                  className={`ai-approval-step-tag${isQueuedLocked ? ' is-queued' : currentApproval.status === 'pending' ? ' is-active' : ' is-done'}`}
                  aria-label={`第 ${queuePosition.index} 项，共 ${queuePosition.total} 项`}
                >
                  {`${queuePosition.index}/${queuePosition.total}`}
                </span>
              ) : (
                <AiDraftVisualBadge
                  icon={headerIconKind}
                  tone={headerIconKind === 'tracking_transition' ? 'warning' : 'accent'}
                  size="sm"
                />
              )}
              <h3 className="ai-approval-heading">
                <button
                  id={headingTitleId}
                  className="ai-approval-head"
                  type="button"
                  aria-expanded={isExpanded}
                  aria-describedby={headInstructionText ? headingInstructionId : undefined}
                  onClick={() => setIsExpanded((current) => !current)}
                >
                  {displayApprovalTitle}
                </button>
              </h3>
            </div>
            {briefSummaryParts.length > 0 && (
              <div className={`ai-approval-brief-badges${isIngredientProfileBrief ? ' draft-ingredient-profile' : ''}`}>
                {briefSummaryParts
                  .map((summaryPart, index) => ({ summaryPart, index }))
                  .filter(({ summaryPart }) => summaryPart)
                  .map(({ summaryPart, index }) => (
                    <span
                      className={['ai-approval-brief-badge', isIngredientProfileBrief ? 'ingredient-profile-part' : '', isIngredientProfileBrief ? ingredientProfileBriefPartClasses[index] : ''].filter(Boolean).join(' ')}
                      key={`${summaryPart}-${index}`}
                    >
                      {summaryPart}
                    </span>
                  ))}
              </div>
            )}
          </div>
          <p id={headingInstructionId} className={isQueuedLocked && !isExpanded ? 'ai-approval-locked-note' : undefined}>
            {headInstructionText}
          </p>
        </div>
        <div className="ai-approval-head-actions">
          <span className={`ai-approval-status ${statusBadgeClass}`}>{statusBadgeLabel}</span>
          <span className={`ai-approval-toggle-icon ${isExpanded ? 'is-expanded' : ''}`} aria-hidden="true">
            <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <polyline points="6 9 12 15 18 9"></polyline>
            </svg>
          </span>
        </div>
      </div>
      <div
        ref={bodyWrapperRef}
        className="ai-approval-body-wrapper"
        aria-hidden={!isExpanded || undefined}
      >
        <div className="ai-approval-body-content">
          {failureSummary && (
            <AiDraftImpactNote tone="danger" title="上次保存失败">
              <section className="ai-approval-failure-summary" aria-label="上次失败详情">
                <div className="ai-approval-failure-head">
                  <strong>{failureSummary.failedOperationSummaries.length > 0 ? `上次保存失败，以下 ${failureSummary.failedOperationSummaries.length} 项需要重新确认` : '上次保存失败，请先核对后再重试'}</strong>
                  {failureSummary.failedOperationIds.length > 0 && <span className="ai-approval-failure-badge">{failureSummary.failedOperationIds.length} 项失败</span>}
                </div>
                {failureSummary.errorMessage && <p className="ai-approval-failure-copy">{failureSummary.errorMessage}</p>}
                {failureSummary.hasConflictHint && <p className="ai-approval-failure-copy">检测到内容已被更新，建议先核对最新内容，再决定重试还是修改草稿。</p>}
                {failureSummary.failedOperationSummaries.length > 0 && (
                  <ul className="ai-approval-failure-list">
                    {failureSummary.failedOperationSummaries.map((item, index) => (
                      <li className="ai-approval-failure-item" key={item.operationId || `${item.summary}-${item.targetId}-${index}`}>
                        <div className="ai-approval-failure-item-main">
                          <strong>{item.summary || '这项变更'}</strong>
                        </div>
                        {item.currentValue && (
                          <div className="ai-approval-failure-current">
                            <strong>最新内容</strong>
                            <span>{item.currentValue.label || '当前内容'}</span>
                            {item.currentValue.summary && <p>{item.currentValue.summary}</p>}
                          </div>
                        )}
                        {item.recoveryHint && <p className="ai-approval-failure-recovery">{item.recoveryHint}</p>}
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </AiDraftImpactNote>
          )}
          {changesetApproval || usesStructuredDraftEditor ? (
            <AiDraftRenderer
              approval={currentApproval}
              draftType={draftType}
              changesetApproval={changesetApproval}
              changesetBundle={changesetBundle}
              commitConflict={commitConflict}
              structuredDraft={structuredDraft}
              readonly={readonly}
              foodOptions={foodOptions}
              foodCategoryOptions={foodCategoryOptions}
              ingredientOptions={ingredientOptions}
              ingredients={ingredients}
              recipeCookSchemaVersion={recipeCookSchemaVersion}
              recipeCookRequiresRegeneration={recipeCookRequiresRegeneration}
              onStructuredDraftChange={setStructuredDraft}
              onChangesetBundleChange={(next) => {
                setChangesetBundle(next);
                setError(null);
              }}
              onDeselectChangesetConflicts={handleDeselectChangesetConflicts}
              onApplyLatestChangesetConflictState={handleApplyLatestChangesetConflictState}
              onLoadResourceOptions={loadApprovalResourceOptions}
            />
          ) : (
            <div className="ai-recipe-editor">
              <label>
                待确认内容
                <textarea className="text-input" rows={12} value={draftJson} disabled={readonly} onChange={(event) => setDraftJson(event.target.value)} />
              </label>
            </div>
          )}
          {readonly ? (
            comment.trim() ? (
              <label className="ai-approval-comment-field">
                <span>确认备注</span>
                <input className="text-input" value={comment} disabled placeholder="可选，补充本次确认说明" onChange={(event) => setComment(event.target.value)} />
              </label>
            ) : null
          ) : isCommentOpen || comment.trim() ? (
            <div ref={commentFieldRef} className="ai-approval-comment-field">
              <div className="ai-approval-comment-field-head">
                <label htmlFor={`approval-comment-${currentApproval.id}`}>确认备注</label>
                {!comment.trim() && !currentApproval.require_reject_comment ? (
                  <button
                    type="button"
                    className="ai-approval-comment-collapse"
                    onClick={() => setIsCommentOpen(false)}
                  >
                    收起
                  </button>
                ) : null}
              </div>
              <input
                id={`approval-comment-${currentApproval.id}`}
                className="text-input"
                value={comment}
                placeholder="可选，补充本次确认说明"
                onChange={(event) => setComment(event.target.value)}
              />
            </div>
          ) : (
            <div className="ai-approval-comment-toggle-row">
              <button
                type="button"
                className="ai-approval-comment-toggle"
                onClick={() => {
                  shouldScrollCommentRef.current = true;
                  setIsCommentOpen(true);
                }}
              >
                <span>+ 添加确认备注（可选）</span>
              </button>
            </div>
          )}
        </div>
        {(pendingButLocked && submitDisabledReason) || error || !readonly ? (
          <div className="ai-approval-footer">
            {pendingButLocked && submitDisabledReason && <p className="ai-approval-submit-hint">{submitDisabledReason}</p>}
            {error && (
              <p className="form-error" role="alert">
                {error}
              </p>
            )}
            {!readonly && (
              <div className="ai-approval-actions">
                <button className="ghost-button" type="button" disabled={isSubmitting} onClick={() => submitDecision('rejected')}>
                  {displayRejectLabel}
                </button>
                <button className={`solid-button${isDestructiveConfirmation ? ' danger-button' : ''}`} type="button" disabled={isSubmitting || recipeCookRequiresRegeneration} onClick={() => submitDecision('approved')}>
                  {isSubmitting ? '正在提交…' : displayApproveLabel}
                </button>
              </div>
            )}
          </div>
        ) : null}
      </div>
    </section>
  );
}
