import { isAiOperationResultProjection } from '../../../api/aiOperationProjection';
import type {
  AiOperationResultEntity,
  AiOperationResultProjection,
  AiInventoryDisplayStatus,
  AiInventoryResultItem,
  AiResultCard,
  AiTodayRecommendationItem,
  MealType,
} from '../../../api/types';
import type { AppNavigationTarget } from '../../../app/appNavigationModel';
import { parseUtcIsoTimestamp } from '../../../lib/date';
import { FOOD_TYPE_LABELS, MEAL_TYPE_LABELS } from '../../../lib/ui';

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

function parsedFiniteTime(value: string | null) {
  return parseUtcIsoTimestamp(value);
}

export function operationResultProjection(card: AiResultCard): AiOperationResultProjection | null {
  if (card.type !== 'operation_result') return null;
  if (!isAiOperationResultProjection(card.data)) return null;
  const projection = card.data;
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

export type AiOperationFailureSummaryItem = {
  operationId: string;
  summary: string;
  recoveryHint: string;
  currentValue: {
    label: string;
    summary: string;
  } | null;
};

export type AiOperationFailureDetails = {
  errorCode: string;
  errorMessage: string;
  recoveryHint: string;
  canRetryOriginal: boolean;
  draftTitle: string;
  failedOperationSummaries: AiOperationFailureSummaryItem[];
  fixPrompt: string;
};

function textField(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

export function operationResultFailureDetails(
  card: AiResultCard,
  projection: AiOperationResultProjection,
): AiOperationFailureDetails | null {
  if (projection.result_status !== 'failed') return null;
  const data = card.data as Record<string, unknown>;
  const rawFailure =
    data.failureSummary && typeof data.failureSummary === 'object' && !Array.isArray(data.failureSummary)
      ? (data.failureSummary as Record<string, unknown>)
      : null;
  const errorCode = textField(data.errorCode);
  const errorMessage = textField(rawFailure?.errorMessage) || textField(projection.execution_explanation);
  const recoveryHint = textField(rawFailure?.recoveryHint) || textField(data.recoveryHint);
  const canRetryOriginal = data.canRetryOriginal === true;
  const draftTitle = textField(data.draftTitle);
  const rawSummaries = Array.isArray(rawFailure?.failedOperationSummaries)
    ? rawFailure.failedOperationSummaries
    : [];
  const failedOperationSummaries: AiOperationFailureSummaryItem[] = rawSummaries
    .filter((entry): entry is Record<string, unknown> => Boolean(entry) && typeof entry === 'object' && !Array.isArray(entry))
    .map((entry) => {
      const rawCurrent =
        entry.currentValue && typeof entry.currentValue === 'object' && !Array.isArray(entry.currentValue)
          ? (entry.currentValue as Record<string, unknown>)
          : null;
      const currentLabel = textField(rawCurrent?.label);
      const currentSummary = textField(rawCurrent?.summary);
      return {
        operationId: textField(entry.operationId),
        summary: textField(entry.summary),
        recoveryHint: textField(entry.recoveryHint),
        currentValue: currentLabel || currentSummary
          ? { label: currentLabel, summary: currentSummary }
          : null,
      };
    })
    .filter((entry) => Boolean(entry.summary || entry.recoveryHint || entry.currentValue));

  const label = draftTitle || textField(card.title) || '上次草稿';
  const detailFragments = failedOperationSummaries
    .slice(0, 2)
    .map((entry) => entry.summary || entry.currentValue?.label || '')
    .filter((fragment) => Boolean(fragment) && fragment !== errorMessage);
  const detailClause = detailFragments.length > 0 ? `涉及：${detailFragments.join('；')}。` : '';
  const fixPrompt = errorMessage
    ? `上次「${label}」未能保存（原因：${errorMessage}）。${detailClause}请核对最新信息后修正并重新生成草稿。`
    : `上次「${label}」未能保存。${detailClause}请核对最新信息后修正并重新生成草稿。`;

  return {
    errorCode,
    errorMessage,
    recoveryHint,
    canRetryOriginal,
    draftTitle,
    failedOperationSummaries,
    fixPrompt,
  };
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
    const isManual = projection.execution_mode === 'manual_approval';
    return {
      eyebrow: isManual ? '保存未完成' : '未完成操作',
      canRevert: false,
      statusText: isManual ? '本次确认未写入，请修正后重新生成' : '本次操作未完成',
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
  update_composition: '调整组成',
  transition_tracking_mode: '切换管理方式',
  rate_food: '评分',
  cook: '做菜',
  restock: '补货',
  intake: '加入库存',
  consume: '扣减库存',
  dispose: '丢弃',
  archive: '停用',
  restore: '恢复',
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
  const parsed = parseUtcIsoTimestamp(trimmed);
  if (parsed === null) return trimmed;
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

export function dedupeDisplayParts(values: Array<string | null | undefined>, separator = ' · ') {
  const seen = new Set<string>();
  const result: string[] = [];
  for (const raw of values) {
    const trimmed = String(raw ?? '').trim();
    if (!trimmed || seen.has(trimmed)) continue;
    seen.add(trimmed);
    result.push(trimmed);
  }
  return result.join(separator);
}

function escapeRegExp(value: string) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

export function formatInventoryCardQuantity(
  quantity: string | number | null | undefined,
  unit?: string | null,
  quantityTrackingMode?: string | null,
) {
  const rawQuantity = String(quantity ?? '').trim();
  const rawUnit = String(unit ?? '').trim();
  if (!rawQuantity) return '';
  if (quantityTrackingMode === 'not_track_quantity' || !/\d/.test(rawQuantity)) {
    return rawQuantity;
  }
  if (!rawUnit) return rawQuantity;
  const numberWithUnitPattern = new RegExp(`^([+-]?\\d+(?:\\.\\d+)?)(?:\\s*${escapeRegExp(rawUnit)})+$`, 'i');
  const unitMatch = rawQuantity.match(numberWithUnitPattern);
  if (unitMatch) {
    return `${unitMatch[1]} ${rawUnit}`;
  }
  if (!/^[+-]?\d+(?:\.\d+)?$/.test(rawQuantity)) {
    return rawQuantity;
  }
  return `${rawQuantity} ${rawUnit}`;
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
  return dedupeDisplayParts(values);
}

const DUPLICATE_EVIDENCE_UNIT_PATTERN = /(\d+(?:\.\d+)?)\s*(kg|ml|g|l|千克|毫升|克|升|个|袋|盒|瓶|包|份|块|条|斤)\s*\2(?=\s|·|$)/gi;

function normalizeEvidenceDetail(detail?: string | null) {
  const trimmed = String(detail ?? '').trim();
  if (!trimmed) return '';
  return trimmed.replace(DUPLICATE_EVIDENCE_UNIT_PATTERN, '$1$2');
}

export function evidenceText(item: AiTodayRecommendationItem) {
  return item.evidence
    .map((evidence) => [evidence.label, normalizeEvidenceDetail(evidence.detail)].filter(Boolean).join(' · '))
    .filter(Boolean)
    .slice(0, 3);
}
