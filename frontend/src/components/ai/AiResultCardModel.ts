import { isAiCacheScope } from '../../api/aiCacheScopes';
import type {
  AiOperationResultEntity,
  AiOperationResultProjection,
  AiInventoryDisplayStatus,
  AiInventoryResultItem,
  AiResultCard,
  AiTodayRecommendationItem,
  MealType,
} from '../../api/types';
import type { AppNavigationTarget } from '../../app/appNavigationModel';
import { FOOD_TYPE_LABELS, MEAL_TYPE_LABELS } from '../../lib/ui';

export type AiNavigableEntityType =
  | 'food'
  | 'recipe'
  | 'meal_plan'
  | 'meal_log'
  | 'food_plan'
  | 'food_profile';

export type AiNavigableEntity = {
  type: AiNavigableEntityType | string;
  id: string;
};

/**
 * Map AI result entities onto semantic AppNavigationTarget values.
 * No tab setters — callers must navigate(target).
 */
export function targetForAiEntity(entity: AiNavigableEntity): AppNavigationTarget | null {
  switch (entity.type) {
    case 'food':
    case 'food_profile':
      return { workspace: 'eat', view: 'food', foodId: entity.id };
    case 'recipe':
      return { workspace: 'eat', view: 'recipe', recipeId: entity.id };
    case 'meal_plan':
    case 'food_plan':
      return { workspace: 'eat', view: 'plan', foodPlanItemId: entity.id };
    case 'meal_log':
      return { workspace: 'eat', view: 'history', mealLogId: entity.id };
    default:
      return null;
  }
}

export const AI_RESULT_PLACEHOLDER = '/assets/ai-food-ingredient-placeholder.png';

export function inventoryItems(card: AiResultCard): AiInventoryResultItem[] {
  return Array.isArray(card.data.items)
    ? card.data.items.filter((item): item is AiInventoryResultItem => 'id' in item && 'sourceType' in item)
    : [];
}

export function recommendationItems(card: AiResultCard): AiTodayRecommendationItem[] {
  return Array.isArray(card.data.recommendations) ? card.data.recommendations : [];
}

export function operationResultEntities(card: AiResultCard): AiOperationResultEntity[] {
  return Array.isArray(card.data.entities) ? card.data.entities : [];
}

const RESULT_STATUSES = new Set<AiOperationResultProjection['result_status']>(['completed', 'no_change', 'failed', 'reverted']);
const EXECUTION_MODES = new Set<AiOperationResultProjection['execution_mode']>(['manual_approval', 'policy_auto', 'policy_no_change']);
const OPERATION_STATUSES = new Set<NonNullable<AiOperationResultProjection['operation_status']>>(['pending', 'completed', 'failed', 'reverted']);
const REVERT_AVAILABILITIES = new Set<AiOperationResultProjection['revert_availability']>(['available', 'expired', 'unsupported', 'blocked', 'reverted']);

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === 'string';
}

function isOperationResultEntity(value: unknown): value is AiOperationResultEntity {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const entity = value as Record<string, unknown>;
  return typeof entity.id === 'string'
    && typeof entity.label === 'string'
    && (entity.entityType === undefined || isNullableString(entity.entityType))
    && (entity.operation === undefined || isNullableString(entity.operation))
    && (entity.operationLabel === undefined || isNullableString(entity.operationLabel))
    && (entity.updatedAt === undefined || isNullableString(entity.updatedAt));
}

function parsedFiniteTime(value: string | null) {
  if (!value) return null;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
}

export function operationResultProjection(card: AiResultCard): AiOperationResultProjection | null {
  if (card.type !== 'operation_result') return null;
  const data = card.data;
  if (
    typeof data.draft_id !== 'string'
    || !isNullableString(data.operation_id)
    || !RESULT_STATUSES.has(data.result_status as AiOperationResultProjection['result_status'])
    || !EXECUTION_MODES.has(data.execution_mode as AiOperationResultProjection['execution_mode'])
    || !(data.operation_status === null || OPERATION_STATUSES.has(data.operation_status as NonNullable<AiOperationResultProjection['operation_status']>))
    || typeof data.execution_explanation !== 'string'
    || !REVERT_AVAILABILITIES.has(data.revert_availability as AiOperationResultProjection['revert_availability'])
    || !isNullableString(data.revertible_until)
    || !isNullableString(data.revert_blocked_code)
    || typeof data.server_now !== 'string'
    || !Array.isArray(data.entities)
    || !data.entities.every(isOperationResultEntity)
    || !Array.isArray(data.cache_scopes)
    || !data.cache_scopes.every(isAiCacheScope)
  ) return null;
  const projection = data as unknown as AiOperationResultProjection;
  if (projection.revert_availability === 'available') {
    const serverNowMs = parsedFiniteTime(projection.server_now);
    const deadlineMs = parsedFiniteTime(projection.revertible_until);
    if (serverNowMs === null || deadlineMs === null || deadlineMs < serverNowMs) return null;
  }
  return projection;
}

export type AiOperationResultViewModel = {
  eyebrow: string;
  canRevert: boolean;
  statusText: string;
  deadlineText: string | null;
  locallyExpired: boolean;
  tone: 'success' | 'danger' | 'warning' | 'neutral';
};

const OPERATION_RESULT_EYEBROWS = {
  manual_approval: '已按你的确认执行',
  policy_auto: '已自动执行',
  policy_no_change: '已是目标状态',
} as const;

export function isHighImpactRevert(
  card: AiResultCard,
  projection: AiOperationResultProjection,
): boolean {
  const rawChangesetId = typeof card.data.changesetId === 'string'
    ? card.data.changesetId.trim()
    : typeof card.data.changeset_id === 'string'
      ? card.data.changeset_id.trim()
      : '';
  if (rawChangesetId) return true;
  if (projection.cache_scopes.includes('inventory')) return true;
  return projection.entities.some(
    (entity) => entity.operation === 'cook' || entity.entityType === 'recipe_cook',
  );
}

function relativeRevertDeadline(
  value: string | null,
  effectiveNowMs: number,
  timeZone = 'Asia/Shanghai',
) {
  const deadlineMs = parsedFiniteTime(value);
  if (deadlineMs === null || !Number.isFinite(effectiveNowMs)) return null;
  const hhmm = new Intl.DateTimeFormat('zh-CN', {
    timeZone,
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(new Date(deadlineMs));
  const remainingMs = Math.max(0, deadlineMs - effectiveNowMs);
  if (remainingMs < 60_000) {
    return `不足 1 分钟可撤销（至 ${hhmm}）`;
  }
  const remainingMinutes = Math.ceil(remainingMs / 60_000);
  return `剩余 ${remainingMinutes} 分钟可撤销（至 ${hhmm}）`;
}

function revertStatusText(projection: AiOperationResultProjection, locallyExpired: boolean) {
  if (locallyExpired || projection.revert_availability === 'expired') return '撤销时间已过，可前往页面修改';
  if (projection.revert_availability === 'unsupported') return '此操作需要前往页面修正';
  if (projection.revert_availability === 'reverted') return '操作已撤销';
  if (projection.revert_availability === 'blocked') {
    if (projection.revert_blocked_code === 'revert_target_changed') return '相关内容后来被修改，无法安全撤销';
    if (projection.revert_blocked_code === 'revert_dependency_exists') return '该内容已被后续操作使用';
    return '当前无法安全撤销';
  }
  return '';
}

export function operationResultViewModel(
  projection: AiOperationResultProjection,
  effectiveNowMs: number,
  options?: { timeZone?: string },
): AiOperationResultViewModel {
  if (projection.result_status === 'no_change') {
    return {
      eyebrow: '已是目标状态',
      canRevert: false,
      statusText: projection.execution_explanation,
      deadlineText: null,
      locallyExpired: false,
      tone: 'success',
    };
  }
  if (projection.result_status === 'failed') {
    return {
      eyebrow: '未完成操作',
      canRevert: false,
      statusText: '本次操作未完成',
      deadlineText: null,
      locallyExpired: false,
      tone: 'danger',
    };
  }
  if (projection.result_status === 'reverted') {
    return {
      eyebrow: '已撤销',
      canRevert: false,
      statusText: '操作已撤销',
      deadlineText: null,
      locallyExpired: false,
      tone: 'neutral',
    };
  }
  const serverNowMs = parsedFiniteTime(projection.server_now);
  const deadlineMs = parsedFiniteTime(projection.revertible_until);
  if (
    projection.revert_availability === 'available'
    && (
      serverNowMs === null
      || deadlineMs === null
      || deadlineMs < serverNowMs
      || !Number.isFinite(effectiveNowMs)
    )
  ) {
    return {
      eyebrow: OPERATION_RESULT_EYEBROWS[projection.execution_mode],
      canRevert: false,
      statusText: '撤销状态暂不可用，请刷新后重试',
      deadlineText: null,
      locallyExpired: false,
      tone: 'danger',
    };
  }
  const locallyExpired = deadlineMs !== null && effectiveNowMs > deadlineMs;
  // A revert window closing or being blocked is an expected lifecycle state,
  // not a failed operation. Keep the destructive tone reserved for an actual
  // execution failure (handled above).
  const tone: AiOperationResultViewModel['tone'] = locallyExpired
    || projection.revert_availability === 'expired'
    || projection.revert_availability === 'blocked'
    || projection.revert_availability === 'unsupported'
    || projection.revert_availability === 'reverted'
    ? 'neutral'
    : 'success';
  return {
    eyebrow: OPERATION_RESULT_EYEBROWS[projection.execution_mode],
    canRevert: Boolean(projection.operation_id)
      && projection.revert_availability === 'available'
      && !locallyExpired,
    statusText: revertStatusText(projection, locallyExpired),
    deadlineText: !locallyExpired && projection.revert_availability === 'available'
      ? relativeRevertDeadline(projection.revertible_until, effectiveNowMs, options?.timeZone)
      : null,
    locallyExpired,
    tone,
  };
}

const OPERATION_RESULT_ACTION_LABELS: Record<string, string> = {
  create: '新增',
  update: '更新',
  delete: '删除',
  set_status: '更新状态',
  set_done: '更新状态',
  set_favorite: '收藏',
  update_details: '补充详情',
  rate_food: '评分',
  cook: '做菜',
  restock: '补货',
  consume: '扣减库存',
  dispose: '丢弃',
  inventory_operation: '库存变更',
};

const MEAL_TYPE_TOKEN_MAP: Record<string, MealType> = {
  breakfast: 'breakfast',
  lunch: 'lunch',
  dinner: 'dinner',
  snack: 'snack',
};

const OPERATION_RESULT_ENTITY_FALLBACK_LABELS: Record<string, string> = {
  recipe: '菜谱',
  recipe_cook: '做菜记录',
  shopping_list: '待买内容',
  meal_plan: '餐食计划',
  meal_log: '餐食记录',
  food_profile: '食物',
  ingredient_profile: '食材',
  inventory_operation: '库存变更',
  family_memory: '家庭记忆',
};

const OPERATION_RESULT_ENTITY_TYPE_LABELS: Record<string, string> = {
  recipe: '菜谱',
  recipe_cook: '做菜记录',
  shopping_list: '待买清单',
  shopping_list_item: '待买清单',
  meal_plan: '餐食计划',
  food_plan: '餐食计划',
  food_plan_item: '餐食计划',
  meal_log: '餐食记录',
  food: '食物',
  food_profile: '食物',
  ingredient: '食材',
  ingredient_profile: '食材',
  inventory: '库存',
  inventory_item: '库存',
  inventory_operation: '库存变更',
  family_memory: '家庭记忆',
};

export function operationResultEntityTypeLabel(entity: AiOperationResultEntity): string {
  const raw = entity.entityType?.trim().toLowerCase() ?? '';
  if (!raw) return '';
  return OPERATION_RESULT_ENTITY_TYPE_LABELS[raw] ?? '';
}

export function formatResultTimestamp(value?: string | null): string {
  const trimmed = value?.trim() ?? '';
  if (!trimmed) return '';
  if (!trimmed.includes('T')) return trimmed;
  const parsed = Date.parse(trimmed);
  if (!Number.isFinite(parsed)) return trimmed;
  const parts = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).formatToParts(new Date(parsed));
  const byType = Object.fromEntries(parts.map((part) => [part.type, part.value]));
  if (byType.month && byType.day && byType.hour && byType.minute) {
    return `${byType.month}-${byType.day} ${byType.hour}:${byType.minute}`;
  }
  return trimmed;
}

function mealTypeDisplayText(value: string) {
  const normalized = value.trim().replace(/^MealType\./i, '').toLowerCase();
  const mealType = MEAL_TYPE_TOKEN_MAP[normalized];
  return mealType ? MEAL_TYPE_LABELS[mealType] : '';
}

export function localizeOperationResultText(value?: string | null) {
  if (!value) return '';
  return value.replace(
    /(^|[^A-Za-z0-9_])(?:MealType\.)?(BREAKFAST|LUNCH|DINNER|SNACK|breakfast|lunch|dinner|snack)(?=$|[^A-Za-z0-9_])/g,
    (match, prefix: string, mealType: string) => {
      const label = mealTypeDisplayText(mealType);
      return label ? `${prefix}${label}` : match;
    },
  );
}

/**
 * Normalize legacy inventory wording at the rendering boundary. API values and
 * operation enums stay unchanged; only copy shown in a result card is adapted
 * to the product language used elsewhere in the inventory workspace.
 */
export function localizeInventoryOperationText(value?: string | null) {
  if (!value) return '';
  // Apply legacy replacements in one pass.  A chained `入库` replacement can
  // match the `入库` substring inside the canonical copy `加入库存`, producing
  // broken text such as `加加入库存存` when a result is localized twice.
  const replacements: Record<string, string> = {
    '入库并完成采购项': '加入库存并完成待买内容',
    '直接入库': '直接加入库存',
    '已入库': '已加入库存',
    '录入库存': '加入库存',
    '库存记录': '库存',
    '采购项': '待买内容',
    '库存处理': '库存变更',
    '入库': '加入库存',
  };
  return value.replace(/入库并完成采购项|直接入库|已入库|录入库存|库存记录|采购项|库存处理|(?<!加)入库/g, (match) => replacements[match] ?? match);
}

export function operationResultEntityLabel(entity: AiOperationResultEntity) {
  const label = localizeInventoryOperationText(localizeOperationResultText(entity.label));
  return OPERATION_RESULT_ENTITY_FALLBACK_LABELS[label] ?? (label || '已处理内容');
}

export function operationResultOperationLabel(entity: AiOperationResultEntity) {
  const rawLabel = entity.operationLabel?.trim() || entity.operation?.trim() || '';
  if (!rawLabel) return '';
  const normalized = rawLabel.toLowerCase();
  return localizeInventoryOperationText(
    OPERATION_RESULT_ACTION_LABELS[rawLabel] ?? OPERATION_RESULT_ACTION_LABELS[normalized] ?? localizeOperationResultText(rawLabel),
  );
}

export function inventoryStatusText(status: AiInventoryDisplayStatus, daysUntilExpiry?: number | null) {
  if (status === 'expired') return daysUntilExpiry == null ? '已过期' : `已过期 ${Math.abs(daysUntilExpiry)} 天`;
  if (status === 'expiring') return daysUntilExpiry == null ? '临期' : daysUntilExpiry === 0 ? '今天到期' : `${daysUntilExpiry} 天后到期`;
  if (status === 'low_stock') return '库存偏低';
  return '库存充足';
}

export function inventoryExpiryText(item: AiInventoryResultItem) {
  if (!item.expiryDate) return '未填写到期日';
  return `到期日 ${item.expiryDate}`;
}

const RECIPE_DIFFICULTY_LABELS: Record<string, string> = {
  easy: '简单',
  medium: '适中',
  hard: '较难',
};

export function localizeDifficultyLabel(value?: string | null) {
  if (!value) return '';
  const normalized = value.trim().toLowerCase();
  return RECIPE_DIFFICULTY_LABELS[normalized] ?? value;
}

export function localizeFoodTypeLabel(value?: string | null) {
  if (!value) return '';
  return FOOD_TYPE_LABELS[value as keyof typeof FOOD_TYPE_LABELS] ?? value;
}

export function recommendationMeta(item: AiTodayRecommendationItem) {
  const values = item.entityType === 'recipe'
    ? [
        item.prepMinutes ? `${item.prepMinutes} 分钟` : '',
        item.servings ? `${item.servings} 人份` : '',
        localizeDifficultyLabel(item.difficulty),
      ]
    : [item.category || '', localizeFoodTypeLabel(item.foodType)];
  return values.filter(Boolean).join(' · ');
}

export function evidenceText(item: AiTodayRecommendationItem) {
  return item.evidence
    .map((evidence) => [evidence.label, evidence.detail].filter(Boolean).join(' · '))
    .filter(Boolean)
    .slice(0, 3);
}
