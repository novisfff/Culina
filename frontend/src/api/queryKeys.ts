import type { ModelUsageGroupBy, ModelUsageScope } from './types';

export type FamilyKeyScope = { readonly familyId: string };

const FAMILY_SEGMENT_ROOTS = new Set([
  'model-usage',
  'family-model-settings',
  'family-memories',
  'ai-status',
  'ai-auto-execution-preference',
  'activity-logs',
]);

/**
 * Appends a family isolation marker at the leaf while preserving every domain
 * prefix segment so TanStack Query `setQueryDefaults` and `invalidateQueries`
 * prefix matches continue to work seamlessly.
 */
export function scopeFamilyQueryKey<const T extends readonly unknown[]>(
  familyId: string | null | undefined,
  key: T,
): T | readonly [...T, FamilyKeyScope] {
  const normalized = familyId?.trim();
  if (!normalized) {
    return key;
  }
  const last = key[key.length - 1];
  if (last && typeof last === 'object' && 'familyId' in last) {
    return key;
  }
  return [...key, { familyId: normalized }] as const;
}

/**
 * Extracts the family ID encoded on a query key (via a `{ familyId }` leaf scope
 * marker or a family-segment root), or returns `null` when unscoped.
 */
export function extractQueryKeyFamilyId(queryKey: readonly unknown[]): string | null {
  for (const part of queryKey) {
    if (part && typeof part === 'object' && 'familyId' in part) {
      const candidate = (part as { familyId?: unknown }).familyId;
      if (typeof candidate === 'string' && candidate.trim()) {
        return candidate.trim();
      }
    }
  }
  const root = queryKey[0];
  const segmentFamily = queryKey[1];
  if (
    typeof root === 'string'
    && FAMILY_SEGMENT_ROOTS.has(root)
    && typeof segmentFamily === 'string'
    && segmentFamily.trim()
  ) {
    return segmentFamily.trim();
  }
  return null;
}

/**
 * Returns true if a query key explicitly encodes a different family than
 * `expectedFamilyId` (via a `{ familyId }` scope marker or family-segment root).
 */
export function isQueryKeyFromOtherFamily(
  queryKey: readonly unknown[],
  expectedFamilyId: string,
): boolean {
  const normalizedExpected = expectedFamilyId.trim();
  if (!normalizedExpected) {
    return false;
  }
  const keyFamily = extractQueryKeyFamilyId(queryKey);
  return Boolean(keyFamily && keyFamily !== normalizedExpected);
}

/**
 * Family-scoped replacement for TanStack Query's `keepPreviousData`.
 * Keeps previous data across filter/search/date transitions within the same family
 * while preventing mounted `QueryObserver` instances from leaking another family's
 * cached data across logout/login or direct family switches.
 */
export function keepPreviousDataForFamily(familyId: string | null | undefined) {
  const normalized = familyId?.trim() || null;
  return <T>(
    previousData: T | undefined,
    previousQuery?: { readonly queryKey: readonly unknown[] },
  ): T | undefined => {
    if (previousData === undefined || !previousQuery) {
      return undefined;
    }
    const previousFamily = extractQueryKeyFamilyId(previousQuery.queryKey);
    if (normalized === null) {
      return previousFamily === null ? previousData : undefined;
    }
    return previousFamily === normalized ? previousData : undefined;
  };
}

const inventoryOverviewRoot = ['inventory', 'overview'] as const;
const foodPlanRoot = ['food-plan'] as const;
const mealCandidatesRoot = ['meal-logs', 'candidates'] as const;
const modelUsageRoot = (familyId: string) => ['model-usage', familyId] as const;
const familyModelSettingsRoot = (familyId: string) => ['family-model-settings', familyId] as const;
const familyMemoriesRoot = ['family-memories'] as const;

export const queryKeys = {
  authMe: ['auth', 'me'] as const,
  family: ['family'] as const,
  familyMemoriesRoot,
  familyMemories: (familyId: string, includeExpired = false) =>
    [...familyMemoriesRoot, familyId, includeExpired ? 'with-expired' : 'active'] as const,
  members: ['members'] as const,
  ingredients: ['ingredients'] as const,
  ingredientsWithArchived: ['ingredients', 'with-archived'] as const,
  ingredientSearch: (query: string, includeArchived = false) =>
    includeArchived
      ? (['ingredients', 'search', query.trim(), 'with-archived'] as const)
      : (['ingredients', 'search', query.trim()] as const),
  ingredientPickerSearch: (query: string) => ['ingredients', 'picker-search', query.trim()] as const,
  inventory: ['inventory'] as const,
  inventoryStates: ['inventory', 'states'] as const,
  inventoryReconciliation: (scope: string, storageLocation?: string) =>
    ['inventory', 'reconciliation', scope, storageLocation ?? ''] as const,
  inventoryOperations: ['inventory', 'operations'] as const,
  inventoryOperationList: (limit = 20) => ['inventory', 'operations', 'list', limit] as const,
  inventoryOperationDetail: (operationId: string) =>
    ['inventory', 'operations', 'detail', operationId] as const,
  inventorySearch: (query: string) => ['inventory', 'search', query.trim()] as const,
  inventoryOverviewRoot,
  inventoryOverview: (scope = 'all', query = '') => [...inventoryOverviewRoot, scope, query.trim()] as const,
  shoppingList: ['shopping-list'] as const,
  recipes: ['recipes'] as const,
  recipesWithArchived: ['recipes', 'with-archived'] as const,
  recipeSearch: (query: string) => ['recipes', 'search', query.trim()] as const,
  recipePickerSearch: (query: string) => ['recipes', 'picker-search', query.trim()] as const,
  recipeDiscovery: ['recipe-discovery'] as const,
  recipeStats: ['recipe-stats'] as const,
  foodPlanRoot,
  foodPlan: (start: string, end: string, query = '') => ['food-plan', start, end, query.trim()] as const,
  foodPlanDetail: (itemId: string) => [...foodPlanRoot, 'detail', itemId] as const,
  foodScenes: ['food-scenes'] as const,
  foods: ['foods'] as const,
  foodsWithArchived: ['foods', 'with-archived'] as const,
  foodSearch: (query: string, includeArchived = false) =>
    includeArchived
      ? (['foods', 'search', query.trim(), 'with-archived'] as const)
      : (['foods', 'search', query.trim()] as const),
  foodPickerSearch: (query: string) => ['foods', 'picker-search', query.trim()] as const,
  foodRecommendations: ['food-recommendations'] as const,
  searchRoot: ['search'] as const,
  search: (query: string, scopes: readonly string[] = [], limit = 20, offset = 0) =>
    ['search', query.trim(), [...scopes].sort().join(','), limit, offset] as const,
  mealLogs: ['meal-logs'] as const,
  mealLogDetail: (mealLogId: string) => ['meal-logs', 'detail', mealLogId] as const,
  mealCandidatesRoot,
  mealCandidates: (date: string, mealType: string) =>
    [...mealCandidatesRoot, date, mealType] as const,
  mealRecordOperations: (active: boolean) =>
    ['meal-logs', 'record-operations', active] as const,
  mealInsights: ['meal-logs', 'insights'] as const,
  activityLogs: ['activity-logs'] as const,
  activityLogList: (params: {
    family_id?: string;
    start_date?: string;
    end_date?: string;
    actor_id?: string;
    action?: string;
    entity_type?: string;
    limit?: number;
    offset?: number;
  } = {}) =>
    [
      'activity-logs',
      params.family_id ?? '',
      params.start_date ?? '',
      params.end_date ?? '',
      params.actor_id ?? '',
      params.action ?? '',
      params.entity_type ?? '',
      params.limit ?? '',
      params.offset ?? 0,
    ] as const,
  activityHighlights: ['activity-highlights'] as const,
  activityHighlightList: (limit = 5) =>
    ['activity-highlights', 'list', limit] as const,
  aiStatus: (familyId: string) => ['ai-status', familyId] as const,
  aiAutoExecutionPreference: (familyId: string) => ['ai-auto-execution-preference', familyId] as const,
  mediaAccess: (mediaId: string) => ['media', 'access', mediaId] as const,
  aiImageJobs: ['ai-image-jobs'] as const,
  searchIndexJobs: ['search-index-jobs'] as const,
  aiQualityMetrics: ['ai-quality-metrics'] as const,
  aiConversations: ['ai-conversations'] as const,
  aiMessagesRoot: ['ai-messages'] as const,
  aiMessages: (conversationId: string | null) => ['ai-messages', conversationId] as const,
  aiConversationRevertibleOperationsRoot: ['ai-conversation-revertible-operations'] as const,
  aiConversationRevertibleOperations: (conversationId: string | null) =>
    ['ai-conversation-revertible-operations', conversationId] as const,
  aiRunTraceTree: (runId: string | null) => ['ai-run-trace-tree', runId] as const,
  aiRunLlmExchanges: (runId: string | null, includePayload = true) => ['ai-run-llm-exchanges', runId, includePayload] as const,
  aiRunLlmExchange: (runId: string | null, exchangeId: string | null) => ['ai-run-llm-exchange', runId, exchangeId] as const,
  modelUsageRoot,
  familyModelSettingsRoot,
  familyModelSettings: (familyId: string) => [...familyModelSettingsRoot(familyId), 'settings'] as const,
  familyModelSettingsDraft: (familyId: string) => [...familyModelSettingsRoot(familyId), 'draft'] as const,
  familyModelPriceVersions: (familyId: string) => [...familyModelSettingsRoot(familyId), 'prices'] as const,
  familyProviderModels: (familyId: string, profileId: string) =>
    [...familyModelSettingsRoot(familyId), 'providers', profileId, 'models'] as const,
  familySearchProfile: (familyId: string) => [...familyModelSettingsRoot(familyId), 'search'] as const,
  familySearchReplacement: (familyId: string, profileId: string) =>
    [...familyModelSettingsRoot(familyId), 'search', 'replacement', profileId] as const,
  familySearchReplacementCurrent: (familyId: string) =>
    [...familyModelSettingsRoot(familyId), 'search', 'replacement', 'current'] as const,
  modelUsageOverview: (familyId: string, scope: ModelUsageScope, period: string) =>
    [...modelUsageRoot(familyId), 'overview', scope, period] as const,
  modelUsageBreakdown: (familyId: string, scope: ModelUsageScope, period: string, groupBy: ModelUsageGroupBy) =>
    [...modelUsageRoot(familyId), 'breakdown', scope, period, groupBy] as const,
  modelUsageRequests: (familyId: string, scope: ModelUsageScope, dateFrom: string, dateTo: string) =>
    [...modelUsageRoot(familyId), 'requests', scope, dateFrom, dateTo] as const,
};
