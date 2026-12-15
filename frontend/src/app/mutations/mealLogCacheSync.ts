import type { QueryClient } from '@tanstack/react-query';
import { isQueryKeyFromOtherFamily, queryKeys, scopeFamilyQueryKey } from '../../api/queryKeys';
import { attachPaginationMeta, isApiError, readPaginationMeta } from '../../api/request';
import type { MealLog } from '../../api/types';

function isMealLogsListQueryKey(queryKey: readonly unknown[]): boolean {
  if (queryKey[0] !== queryKeys.mealLogs[0]) {
    return false;
  }
  if (queryKey.length === 1) {
    return true;
  }
  if (queryKey.length === 2) {
    const scope = queryKey[1];
    return typeof scope === 'object' && scope !== null && 'familyId' in scope;
  }
  return false;
}

function isMealOlderThan(candidate: MealLog, existing: MealLog): boolean {
  return (
    candidate.row_version < existing.row_version
    || (candidate.row_version === existing.row_version && candidate.updated_at < existing.updated_at)
  );
}

/**
 * Syncs an authoritative server MealLog into matching same-family list and detail
 * caches so disabled queries (e.g. `mealLogsQuery` on Home) never reopen stale data
 * before their next active refetch.
 */
export function syncMealLogInCache(queryClient: QueryClient, meal: MealLog | null | undefined): void {
  if (!meal || typeof meal.id !== 'string' || !meal.id.trim()) {
    return;
  }
  const familyId = meal.family_id?.trim() || null;
  const matchesFamily = (queryKey: readonly unknown[]) =>
    !familyId || !isQueryKeyFromOtherFamily(queryKey, familyId);

  for (const [queryKey, cached] of queryClient.getQueriesData<MealLog[]>({
    queryKey: queryKeys.mealLogs,
  })) {
    if (!isMealLogsListQueryKey(queryKey) || !matchesFamily(queryKey) || !Array.isArray(cached)) {
      continue;
    }
    const index = cached.findIndex((item) => item.id === meal.id);
    if (index < 0) {
      continue;
    }
    const existing = cached[index];
    if (existing && isMealOlderThan(meal, existing)) {
      continue;
    }
    const next = [...cached];
    next[index] = meal;
    const paginationMeta = readPaginationMeta(cached);
    if (paginationMeta) {
      attachPaginationMeta(next, paginationMeta);
    }
    const stored = queryClient.setQueryData(queryKey, next);
    if (paginationMeta && stored && typeof stored === 'object') {
      attachPaginationMeta(stored, paginationMeta);
    }
  }

  const detailRoot = queryKeys.mealLogDetail(meal.id);
  const existingDetailEntries = queryClient.getQueriesData<MealLog | null>({
    queryKey: detailRoot,
  });
  let updatedAnyDetail = false;
  for (const [queryKey, cached] of existingDetailEntries) {
    if (!matchesFamily(queryKey)) {
      continue;
    }
    updatedAnyDetail = true;
    if (cached && isMealOlderThan(meal, cached)) {
      continue;
    }
    queryClient.setQueryData(queryKey, meal);
  }
  if (!updatedAnyDetail && familyId) {
    queryClient.setQueryData(scopeFamilyQueryKey(familyId, detailRoot), meal);
  }
}

/**
 * Removes a deleted MealLog from cached lists and marks its detail cache as absent
 * so disabled queries on other tabs cannot resurrect deleted records.
 */
export function removeMealLogFromCache(queryClient: QueryClient, mealLogId: string): void {
  const normalizedId = mealLogId.trim();
  if (!normalizedId) {
    return;
  }

  for (const [queryKey, cached] of queryClient.getQueriesData<MealLog[]>({
    queryKey: queryKeys.mealLogs,
  })) {
    if (!isMealLogsListQueryKey(queryKey) || !Array.isArray(cached)) {
      continue;
    }
    const next = cached.filter((item) => item.id !== normalizedId);
    if (next.length === cached.length) {
      continue;
    }
    const paginationMeta = readPaginationMeta(cached);
    const nextMeta = paginationMeta
      ? {
          ...paginationMeta,
          total: Math.max(0, paginationMeta.total - (cached.length - next.length)),
        }
      : null;
    if (nextMeta) {
      attachPaginationMeta(next, nextMeta);
    }
    const stored = queryClient.setQueryData(queryKey, next);
    if (nextMeta && stored && typeof stored === 'object') {
      attachPaginationMeta(stored, nextMeta);
    }
  }

  for (const [queryKey] of queryClient.getQueriesData<MealLog | null>({
    queryKey: queryKeys.mealLogDetail(normalizedId),
  })) {
    queryClient.setQueryData(queryKey, null);
  }
}

/** Extracts an authoritative `current` MealLog from a 409 OCC conflict payload when present. */
export function extractConflictCurrentMealLog(reason: unknown): MealLog | null {
  if (!isApiError(reason) || reason.status !== 409) {
    return null;
  }
  const payload = reason.payload;
  if (!payload || typeof payload !== 'object') {
    return null;
  }
  const detail = (payload as { detail?: unknown }).detail;
  if (!detail || typeof detail !== 'object') {
    return null;
  }
  const current = (detail as { current?: unknown }).current;
  if (!current || typeof current !== 'object' || typeof (current as { id?: unknown }).id !== 'string') {
    return null;
  }
  return current as MealLog;
}
