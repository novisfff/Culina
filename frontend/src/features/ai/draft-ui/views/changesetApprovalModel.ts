import type {
  AiApprovalRequest,
  AiChangesetBundle,
  AiChangesetBundleItem,
  AiChangesetCommitConflict,
  AiChangesetCommitConflictItem,
  AiChangesetDiagnostic,
} from '../../../../api/types';
import { asText } from '../../approvals/aiDraftValueUtils';
import { normalizeFoodProfileDraftForSubmit } from '../foodProfilePayloadNormalizer';
import { normalizeMealLogDraftForSubmit } from '../mealLogPayloadNormalizer';
import type { AiDraftTone } from '../types';

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

const REF_TOKEN_PREFIX = '$ref:';

export type RefProducerSummary = {
  seq: number;
  label: string;
};

export function isRefToken(value: unknown): value is string {
  return typeof value === 'string' && value.trim().startsWith(REF_TOKEN_PREFIX);
}

export function extractRefKey(value: unknown): string | null {
  if (!isRefToken(value)) return null;
  const body = value.trim().slice(REF_TOKEN_PREFIX.length);
  const key = body.split('.')[0]?.trim();
  return key || null;
}

export function resolveRefProducerLabel(
  token: unknown,
  refProducerByKey?: ReadonlyMap<string, RefProducerSummary>,
  fallback = '前置新建项',
): string {
  const key = extractRefKey(token);
  if (key && refProducerByKey) {
    const producer = refProducerByKey.get(key);
    if (producer?.label?.trim()) {
      return producer.label.trim();
    }
  }
  return fallback;
}

export function extractPayloadRefKeys(payload: unknown): string[] {
  const keys: string[] = [];
  const seen = new Set<string>();
  const walk = (node: unknown) => {
    if (typeof node === 'string') {
      const trimmed = node.trim();
      if (trimmed.startsWith(REF_TOKEN_PREFIX)) {
        const body = trimmed.slice(REF_TOKEN_PREFIX.length);
        const key = body.split('.')[0]?.trim();
        if (key && !seen.has(key)) {
          seen.add(key);
          keys.push(key);
        }
      }
      return;
    }
    if (Array.isArray(node)) {
      for (const entry of node) walk(entry);
      return;
    }
    if (isRecord(node)) {
      for (const val of Object.values(node)) walk(val);
    }
  };
  walk(payload);
  return keys;
}

export function effectiveItemDependsOnRefs(item: AiChangesetBundleItem): string[] {
  const payloadRefs = extractPayloadRefKeys(item.payload);
  const explicit = item.explicitDependsOnRefs !== undefined
    ? item.explicitDependsOnRefs
    : (item.dependsOnRefs ?? []);
  return Array.from(new Set([...explicit, ...payloadRefs].map((key) => key.trim()).filter(Boolean)));
}

export function isChangesetApproval(approval: AiApprovalRequest): boolean {
  if (approval.changeset_id) return true;
  if (approval.approval_type.startsWith('changeset.')) return true;
  if (approval.field_schema.some((field) => field.name === 'changeset' || field.widget === 'changeset_bundle_editor')) {
    return true;
  }
  return isRecord(approval.initial_values?.changeset) || isRecord(approval.submitted_values?.changeset);
}

function normalizeDiagnostic(raw: unknown): AiChangesetDiagnostic | null {
  if (!isRecord(raw)) return null;
  const message = asText(raw.message).trim();
  if (!message) return null;
  const currentValue = isRecord(raw.currentValue)
    ? {
        id: typeof raw.currentValue.id === 'string' ? raw.currentValue.id : undefined,
        label: typeof raw.currentValue.label === 'string' ? raw.currentValue.label : undefined,
        summary: typeof raw.currentValue.summary === 'string' ? raw.currentValue.summary : undefined,
        row_version: typeof raw.currentValue.row_version === 'number' ? raw.currentValue.row_version : undefined,
        payload: isRecord(raw.currentValue.payload) ? raw.currentValue.payload : null,
      }
    : null;
  return {
    code: asText(raw.code, 'diagnostic'),
    severity: asText(raw.severity, 'warning'),
    message,
    targetId: typeof raw.targetId === 'string' ? raw.targetId : null,
    operationId: typeof raw.operationId === 'string' ? raw.operationId : null,
    expectedRowVersion: typeof raw.expectedRowVersion === 'number' ? raw.expectedRowVersion : null,
    currentRowVersion: typeof raw.currentRowVersion === 'number' ? raw.currentRowVersion : null,
    currentValue,
    recoveryHint: typeof raw.recoveryHint === 'string' ? raw.recoveryHint : null,
  };
}

function normalizeBundleItem(raw: unknown, index: number): AiChangesetBundleItem | null {
  if (!isRecord(raw)) return null;
  const draftId = asText(raw.draftId);
  const draftType = asText(raw.draftType);
  if (!draftId || !draftType) return null;
  const payload = isRecord(raw.payload) ? raw.payload : {};
  const rawDiagnostics = Array.isArray(raw.dryRunDiagnostics) ? raw.dryRunDiagnostics : [];
  const diagnostics = rawDiagnostics
    .map(normalizeDiagnostic)
    .filter((item): item is AiChangesetDiagnostic => item !== null);
  const rawTempRefKey = raw.tempRefKey;
  const tempRefKey = typeof rawTempRefKey === 'string' && rawTempRefKey.trim()
    ? rawTempRefKey.trim()
    : null;
  const rawDepends = Array.isArray(raw.dependsOnRefs) ? raw.dependsOnRefs : [];
  const dependsOnRefs = Array.from(
    new Set(
      rawDepends
        .filter((entry): entry is string => typeof entry === 'string')
        .map((entry) => entry.trim())
        .filter(Boolean),
    ),
  );
  const payloadRefKeys = extractPayloadRefKeys(payload);
  const rawExplicit = Array.isArray(raw.explicitDependsOnRefs) ? raw.explicitDependsOnRefs : null;
  const payloadRefSet = new Set(payloadRefKeys);
  const explicitDependsOnRefs = rawExplicit !== null
    ? Array.from(
        new Set(
          rawExplicit
            .filter((entry): entry is string => typeof entry === 'string')
            .map((entry) => entry.trim())
            .filter(Boolean),
        ),
      )
    : dependsOnRefs.filter((key) => !payloadRefSet.has(key));
  const effectiveDepends = Array.from(new Set([...explicitDependsOnRefs, ...payloadRefKeys]));
  return {
    draftId,
    draftVersion: typeof raw.draftVersion === 'number' ? raw.draftVersion : 1,
    seq: typeof raw.seq === 'number' ? raw.seq : index + 1,
    draftType,
    previewSummary: asText(raw.previewSummary),
    selected: raw.selected !== false,
    dryRunStatus: asText(raw.dryRunStatus) || 'valid',
    diagnostics,
    tempRefKey,
    dependsOnRefs: effectiveDepends,
    explicitDependsOnRefs,
    payload,
  };
}

export function getApprovalChangeset(approval: AiApprovalRequest): AiChangesetBundle {
  const source: Record<string, unknown> = isRecord(approval.submitted_values?.changeset)
    ? approval.submitted_values.changeset
    : isRecord(approval.initial_values?.changeset)
      ? approval.initial_values.changeset
      : {};
  const rawItems = Array.isArray(source.items) ? source.items : [];
  const items = rawItems
    .map((entry: unknown, index: number) => normalizeBundleItem(entry, index))
    .filter((entry): entry is AiChangesetBundleItem => entry !== null)
    .sort((a: AiChangesetBundleItem, b: AiChangesetBundleItem) => a.seq - b.seq);
  return {
    schemaVersion: asText(source.schemaVersion, 'changeset_bundle.v1'),
    changesetId: asText(source.changesetId) || approval.changeset_id || '',
    changesetVersion: typeof source.changesetVersion === 'number'
      ? source.changesetVersion
      : approval.changeset_version ?? 1,
    bundleKind: asText(source.bundleKind, 'plan_and_shopping'),
    summary: asText(source.summary),
    items,
  };
}

export function cloneChangesetBundle(bundle: AiChangesetBundle): AiChangesetBundle {
  return JSON.parse(JSON.stringify(bundle)) as AiChangesetBundle;
}

export function draftTypeDisplayLabel(draftType: string): string {
  switch (draftType) {
    case 'meal_plan':
      return '餐食计划';
    case 'shopping_list':
      return '采购清单';
    case 'recipe':
      return '菜谱';
    case 'recipe_cook':
      return '按菜谱做菜';
    case 'meal_log':
      return '餐食记录';
    case 'inventory_intake':
      return '加入库存';
    case 'inventory_operation':
      return '库存变更';
    case 'food_profile':
      return '食物信息';
    case 'ingredient_profile':
      return '食材信息';
    case 'family_memory':
      return '家庭记忆';
    default:
      return '方案条目';
  }
}

export function dryRunStatusMeta(
  status: string | undefined,
  hasConflict: boolean,
): { label: string; tone: AiDraftTone } {
  if (hasConflict || status === 'error') {
    return { label: '需处理冲突', tone: 'danger' };
  }
  if (status === 'warning') {
    return { label: '有提醒', tone: 'warning' };
  }
  if (status === 'valid') {
    return { label: '校验通过', tone: 'success' };
  }
  return { label: '待确认', tone: 'plan' };
}

export function summarizeChangesetBundle(bundle: AiChangesetBundle): string {
  const total = bundle.items.length;
  const selectedItems = bundle.items.filter((item) => item.selected);
  const labels = Array.from(new Set(selectedItems.map((item) => draftTypeDisplayLabel(item.draftType))));
  if (total === 0) return '组合方案单';
  const typesText = labels.length > 0 ? ` · ${labels.join('、')}` : '';
  return `已选 ${selectedItems.length}/${total} 组${typesText}`;
}

function collectTransitiveDownstreamDraftIds(
  items: readonly AiChangesetBundleItem[],
  seedDraftIds: ReadonlySet<string>,
): Set<string> {
  const result = new Set<string>(seedDraftIds);
  const itemsById = new Map(items.map((item) => [item.draftId, item]));
  const queue = Array.from(seedDraftIds);
  while (queue.length > 0) {
    const currentId = queue.shift()!;
    const current = itemsById.get(currentId);
    const producedKey = current?.tempRefKey?.trim();
    if (!producedKey) continue;
    for (const candidate of items) {
      if (result.has(candidate.draftId)) continue;
      if (effectiveItemDependsOnRefs(candidate).includes(producedKey)) {
        result.add(candidate.draftId);
        queue.push(candidate.draftId);
      }
    }
  }
  return result;
}

function collectTransitiveUpstreamDraftIds(
  items: readonly AiChangesetBundleItem[],
  seedDraftId: string,
): Set<string> {
  const result = new Set<string>([seedDraftId]);
  const itemsById = new Map(items.map((item) => [item.draftId, item]));
  const producerByRefKey = new Map<string, AiChangesetBundleItem>();
  for (const item of items) {
    const key = item.tempRefKey?.trim();
    if (key && !producerByRefKey.has(key)) {
      producerByRefKey.set(key, item);
    }
  }
  const queue = [seedDraftId];
  while (queue.length > 0) {
    const currentId = queue.shift()!;
    const current = itemsById.get(currentId);
    if (!current) continue;
    for (const depKey of effectiveItemDependsOnRefs(current)) {
      const producer = producerByRefKey.get(depKey);
      if (producer && !result.has(producer.draftId)) {
        result.add(producer.draftId);
        queue.push(producer.draftId);
      }
    }
  }
  return result;
}

export function updateBundleItemPayload(
  bundle: AiChangesetBundle,
  draftId: string,
  nextPayload: Record<string, unknown>,
): AiChangesetBundle {
  return {
    ...bundle,
    items: bundle.items.map((item) => {
      if (item.draftId !== draftId) return item;
      const baseExplicit = item.explicitDependsOnRefs !== undefined
        ? item.explicitDependsOnRefs
        : (() => {
            const oldPayloadRefs = new Set(extractPayloadRefKeys(item.payload));
            return (item.dependsOnRefs ?? []).filter((key) => !oldPayloadRefs.has(key));
          })();
      const updatedItem: AiChangesetBundleItem = {
        ...item,
        payload: nextPayload,
        explicitDependsOnRefs: baseExplicit,
      };
      return {
        ...updatedItem,
        dependsOnRefs: effectiveItemDependsOnRefs(updatedItem),
      };
    }),
  };
}

export function toggleBundleItemSelectionWithDependencies(
  bundle: AiChangesetBundle,
  draftId: string,
  selected: boolean,
): AiChangesetBundle {
  const affectedIds = selected
    ? collectTransitiveUpstreamDraftIds(bundle.items, draftId)
    : collectTransitiveDownstreamDraftIds(bundle.items, new Set([draftId]));
  return {
    ...bundle,
    items: bundle.items.map((item) => (
      affectedIds.has(item.draftId) ? { ...item, selected } : item
    )),
  };
}

export function deselectConflictingItems(
  bundle: AiChangesetBundle,
  conflictDraftIds: ReadonlySet<string>,
): AiChangesetBundle {
  const cascadedIds = collectTransitiveDownstreamDraftIds(bundle.items, conflictDraftIds);
  return {
    ...bundle,
    items: bundle.items.map((item) => (
      cascadedIds.has(item.draftId)
        ? { ...item, selected: false }
        : item
    )),
  };
}

function normalizeBeforePayloadPatch(raw: Record<string, unknown>): Record<string, unknown> {
  const next: Record<string, unknown> = { ...raw };
  if (typeof raw.plan_date === 'string' && !('date' in next)) {
    next.date = raw.plan_date;
  }
  if (typeof raw.meal_type === 'string' && !('mealType' in next)) {
    next.mealType = raw.meal_type;
  }
  if (typeof raw.food_name === 'string' && !('title' in next)) {
    next.title = raw.food_name;
  }
  return next;
}

function conflictHasApplicableLatestValue(entry: AiChangesetCommitConflictItem): boolean {
  return typeof entry.currentRowVersion === 'number'
    || typeof entry.currentValue?.row_version === 'number'
    || Boolean(entry.currentValue?.payload);
}

function patchPayloadWithConflict(
  payload: Record<string, unknown>,
  conflict: AiChangesetCommitConflictItem,
): Record<string, unknown> {
  const nextVersion = conflict.currentRowVersion ?? conflict.currentValue?.row_version;
  const nextPayload: Record<string, unknown> = JSON.parse(JSON.stringify(payload)) as Record<string, unknown>;
  const beforePatch = conflict.currentValue?.payload
    ? normalizeBeforePayloadPatch(conflict.currentValue.payload)
    : null;
  if (Array.isArray(nextPayload.operations)) {
    nextPayload.operations = nextPayload.operations.map((entry) => {
      if (!isRecord(entry)) return entry;
      const opTargetId = asText(entry.targetId) || asText(entry.target_id);
      const opId = asText(entry.operationId);
      const matchesTarget = Boolean(conflict.targetId && opTargetId === conflict.targetId)
        || Boolean(conflict.operationId && opId === conflict.operationId);
      if (!matchesTarget) return entry;
      const updated: Record<string, unknown> = { ...entry };
      if (typeof nextVersion === 'number' && Number.isFinite(nextVersion)) {
        updated.expectedRowVersion = nextVersion;
        if ('expected_row_version' in updated) {
          updated.expected_row_version = nextVersion;
        }
      }
      if (beforePatch) {
        updated.before = { ...(isRecord(updated.before) ? updated.before : {}), ...beforePatch };
      }
      return updated;
    });
    return nextPayload;
  }
  if (typeof nextVersion === 'number' && Number.isFinite(nextVersion)) {
    if ('expectedRowVersion' in nextPayload || 'expected_row_version' in nextPayload) {
      nextPayload.expectedRowVersion = nextVersion;
      if ('expected_row_version' in nextPayload) {
        nextPayload.expected_row_version = nextVersion;
      }
    }
  }
  if (beforePatch && isRecord(nextPayload.before)) {
    nextPayload.before = { ...nextPayload.before, ...beforePatch };
  }
  return nextPayload;
}

export function canApplyLatestConflictState(conflict: AiChangesetCommitConflict | null): boolean {
  if (!conflict) return false;
  return conflict.conflicts.some(conflictHasApplicableLatestValue);
}

export function applyLatestConflictState(
  bundle: AiChangesetBundle,
  conflicts: readonly AiChangesetCommitConflictItem[],
): AiChangesetBundle {
  const conflictsByDraftId = new Map<string, AiChangesetCommitConflictItem[]>();
  for (const entry of conflicts) {
    const list = conflictsByDraftId.get(entry.draftId) ?? [];
    list.push(entry);
    conflictsByDraftId.set(entry.draftId, list);
  }
  return {
    ...bundle,
    items: bundle.items.map((item) => {
      const itemConflicts = conflictsByDraftId.get(item.draftId);
      if (!itemConflicts || itemConflicts.length === 0) return item;
      const applicable = itemConflicts.filter(conflictHasApplicableLatestValue);
      if (applicable.length === 0) return item;
      let patchedPayload = item.payload;
      for (const entry of applicable) {
        patchedPayload = patchPayloadWithConflict(patchedPayload, entry);
      }
      const allResolved = applicable.length === itemConflicts.length;
      const resolvedCodes = new Set(applicable.map((entry) => entry.code));
      const remainingDiagnostics = allResolved
        ? (item.diagnostics ?? []).filter((diag) => diag.severity !== 'error')
        : (item.diagnostics ?? []).filter((diag) => diag.severity !== 'error' || !resolvedCodes.has(diag.code));
      return {
        ...item,
        dryRunStatus: allResolved ? 'valid' : item.dryRunStatus,
        diagnostics: remainingDiagnostics,
        payload: patchedPayload,
      };
    }),
  };
}

export function validateChangesetBundleForSubmit(
  bundle: AiChangesetBundle,
  validateChildDraft: (draftType: string, payload: Record<string, unknown>) => string,
): string {
  const selectedItems = bundle.items.filter((item) => item.selected);
  if (selectedItems.length === 0) {
    return '请至少勾选一项要执行的方案内容';
  }
  const producerByRefKey = new Map<string, AiChangesetBundleItem>();
  for (const item of bundle.items) {
    const key = item.tempRefKey?.trim();
    if (key && !producerByRefKey.has(key)) {
      producerByRefKey.set(key, item);
    }
  }
  for (const item of selectedItems) {
    for (const depKey of effectiveItemDependsOnRefs(item)) {
      const producer = producerByRefKey.get(depKey);
      if (producer && !producer.selected) {
        return `${draftTypeDisplayLabel(item.draftType)}依赖未勾选的前置项「#${depKey}」，请先勾选前置项或取消当前项`;
      }
    }
    const childError = validateChildDraft(item.draftType, item.payload);
    if (childError) {
      return `${draftTypeDisplayLabel(item.draftType)}：${childError}`;
    }
  }
  return '';
}

export function buildChangesetSubmitValues(bundle: AiChangesetBundle): { changeset: AiChangesetBundle } {
  return {
    changeset: {
      schemaVersion: bundle.schemaVersion || 'changeset_bundle.v1',
      changesetId: bundle.changesetId,
      changesetVersion: bundle.changesetVersion,
      bundleKind: bundle.bundleKind,
      ...(bundle.summary ? { summary: bundle.summary } : {}),
      items: bundle.items.map((item) => ({
        draftId: item.draftId,
        draftVersion: item.draftVersion,
        seq: item.seq,
        draftType: item.draftType,
        ...(item.previewSummary ? { previewSummary: item.previewSummary } : {}),
        selected: item.selected,
        ...(item.dryRunStatus ? { dryRunStatus: item.dryRunStatus } : {}),
        ...(item.diagnostics ? { dryRunDiagnostics: item.diagnostics } : {}),
        ...(item.tempRefKey ? { tempRefKey: item.tempRefKey } : {}),
        ...(item.dependsOnRefs && item.dependsOnRefs.length > 0 ? { dependsOnRefs: item.dependsOnRefs } : {}),
        payload: item.draftType === 'food_profile'
          ? normalizeFoodProfileDraftForSubmit(item.payload)
          : item.draftType === 'meal_log'
            ? normalizeMealLogDraftForSubmit(item.payload)
            : item.payload,
      })),
    },
  };
}
