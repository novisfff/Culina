import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { isApiError } from '../../api/request';
import { useOptionalAuthScope } from '../../auth/AuthContext';
import type {
  Food,
  MealLog,
  MealLogRecordOperationSummary,
  MediaAsset,
  RecordMealResponse,
  RevertMealRecordResponse,
  UpdateMealLogPayload,
} from '../../api/types/meal';

export type MealRecordResultSource = 'immediate' | 'restored';
export type MealRecordRevertBlockedReason = 'changed' | 'expired';

export type MealRecordResultFood = {
  food_id: string;
  name: string;
  food_type?: string;
  cover?: MediaAsset | null;
};

export type MealRecordResult = {
  source: MealRecordResultSource;
  operationId: string;
  mealLogId: string;
  foods: MealRecordResultFood[];
  previewMedia: MediaAsset | null;
  revertibleUntil: string;
  canRevert: boolean;
  revertBlockedReason?: MealRecordRevertBlockedReason | null;
  mealLog: MealLog | null;
  rowVersion: number | null;
  canRate: boolean;
  /** Entry ids created by this op; used to rate only this-op foods. */
  effectEntryIds?: string[] | null;
  outcome?: RecordMealResponse['outcome'] | null;
};

export type UseMealRecordResultStateArgs = {
  activeOperations: MealLogRecordOperationSummary[];
  foods?: Food[];
  revertOperation: (operationId: string) => Promise<RevertMealRecordResponse>;
  rateMeal?: (mealLogId: string, payload: UpdateMealLogPayload) => Promise<MealLog>;
  onViewMeal?: (mealLogId: string) => void;
  sessionScopeKey?: string | null;
};

function effectEntryIdsFromResponse(response: RecordMealResponse): string[] | null {
  const ids = response.operation.created_entry_ids;
  if (!Array.isArray(ids) || ids.length === 0) return null;
  return ids.map(String).filter((id) => id.trim());
}

function foodsFromMealLog(
  mealLog: MealLog,
  effectEntryIds?: string[] | null,
  createdFoods: RecordMealResponse['created_foods'] = [],
  availableFoods: Food[] = [],
): MealRecordResultFood[] {
  const entries =
    effectEntryIds && effectEntryIds.length > 0
      ? mealLog.food_entries.filter((entry) => effectEntryIds.includes(entry.id))
      : mealLog.food_entries;
  const createdById = new Map(createdFoods.map((food) => [food.id, food]));
  const availableById = new Map(availableFoods.map((food) => [food.id, food]));
  return entries.map((entry) => {
    const food = createdById.get(entry.food_id) ?? availableById.get(entry.food_id);
    return {
      food_id: entry.food_id,
      name: entry.food_name,
      food_type: food?.type,
      cover: food?.images?.[0] ?? null,
    };
  });
}

function foodsFromSummary(summary: MealLogRecordOperationSummary): MealRecordResultFood[] {
  return summary.foods.map((food) => ({
    food_id: food.food_id,
    name: food.name,
    food_type: food.food_type,
    cover: food.cover ?? null,
  }));
}

function previewFromResponse(
  response: RecordMealResponse,
  foods: MealRecordResultFood[],
): MediaAsset | null {
  // Prefer meal photos; fall back to this-op Food covers (minor improvement).
  return response.meal_log.photos[0] ?? foods.find((food) => food.cover)?.cover ?? null;
}

function resultFromResponse(response: RecordMealResponse, availableFoods: Food[] = []): MealRecordResult {
  const effectEntryIds = effectEntryIdsFromResponse(response);
  const foods = foodsFromMealLog(
    response.meal_log,
    effectEntryIds,
    response.created_foods ?? [],
    availableFoods,
  );
  // Rate only when we can scope to this-op entries. Appended without effect ids must not rate whole meal.
  const canRate =
    response.outcome === 'created' ||
    (response.outcome === 'appended' && Boolean(effectEntryIds?.length));
  return {
    source: 'immediate',
    operationId: response.operation.id,
    mealLogId: response.meal_log.id,
    foods,
    previewMedia: previewFromResponse(response, foods),
    revertibleUntil: response.operation.revertible_until,
    canRevert: response.operation.can_revert,
    mealLog: response.meal_log,
    rowVersion: response.meal_log.row_version,
    canRate,
    effectEntryIds,
    outcome: response.outcome,
  };
}

function resultFromSummary(summary: MealLogRecordOperationSummary): MealRecordResult {
  return {
    source: 'restored',
    operationId: summary.id,
    mealLogId: summary.meal_log_id,
    foods: foodsFromSummary(summary),
    previewMedia: summary.preview_media ?? null,
    revertibleUntil: summary.revertible_until,
    canRevert: summary.can_revert,
    mealLog: null,
    rowVersion: null,
    canRate: false,
    effectEntryIds: null,
    outcome: null,
  };
}

function pickNewestActive(
  operations: MealLogRecordOperationSummary[],
): MealLogRecordOperationSummary | null {
  if (operations.length === 0) return null;
  return [...operations].sort((left, right) =>
    right.revertible_until.localeCompare(left.revertible_until),
  )[0] ?? null;
}

function messageFromReason(reason: unknown, fallback: string): string {
  if (reason instanceof Error && reason.message.trim()) {
    return reason.message;
  }
  return fallback;
}

function blockedReasonFromConflict(reason: unknown): MealRecordRevertBlockedReason {
  if (isApiError(reason) && reason.payload && typeof reason.payload === 'object') {
    const detail = (reason.payload as { detail?: unknown }).detail;
    const code =
      detail && typeof detail === 'object' && typeof (detail as { code?: unknown }).code === 'string'
        ? (detail as { code: string }).code
        : null;
    if (code === 'meal_record_revert_expired' || code === 'operation_expired' || code === 'revert_expired') {
      return 'expired';
    }
  }
  return 'changed';
}

/**
 * App-level ordinary record result state.
 * Recipe cook / plan completion / AI approval have no publish API here.
 */
export function useMealRecordResultState(args: UseMealRecordResultStateArgs) {
  const authScope = useOptionalAuthScope();
  const effectiveScopeKey =
    args.sessionScopeKey !== undefined
      ? args.sessionScopeKey
      : authScope.userId || authScope.familyId
        ? `${authScope.userId ?? ''}:${authScope.familyId ?? ''}`
        : null;
  const lastScopeKeyRef = useRef(effectiveScopeKey);
  const scopeGenerationRef = useRef(0);
  const [immediate, setImmediate] = useState<MealRecordResult | null>(null);
  const [dismissedOperationIds, setDismissedOperationIds] = useState<string[]>([]);
  const [blockedOperations, setBlockedOperations] = useState<Record<string, MealRecordRevertBlockedReason>>({});
  const [isReverting, setIsReverting] = useState(false);
  const [isRating, setIsRating] = useState(false);
  const [revertError, setRevertError] = useState<string | null>(null);
  const [rateError, setRateError] = useState<string | null>(null);
  const immediateOperationIdRef = useRef<string | null>(null);
  const isRatingRef = useRef(false);

  useEffect(() => {
    if (lastScopeKeyRef.current === effectiveScopeKey) {
      return;
    }
    lastScopeKeyRef.current = effectiveScopeKey;
    scopeGenerationRef.current += 1;
    immediateOperationIdRef.current = null;
    isRatingRef.current = false;
    setImmediate(null);
    setDismissedOperationIds([]);
    setBlockedOperations({});
    setIsReverting(false);
    setIsRating(false);
    setRevertError(null);
    setRateError(null);
  }, [effectiveScopeKey]);

  const restored = useMemo(() => {
    const eligible = args.activeOperations.filter(
      (operation) => !dismissedOperationIds.includes(operation.id),
    );
    const newest = pickNewestActive(eligible);
    return newest ? resultFromSummary(newest) : null;
  }, [args.activeOperations, dismissedOperationIds]);

  // Prefer the just-returned full result; otherwise restore newest active summary.
  const result = useMemo(() => {
    const active =
      immediate && !dismissedOperationIds.includes(immediate.operationId) ? immediate : restored;
    if (!active) return null;
    const blockedReason = blockedOperations[active.operationId] ?? active.revertBlockedReason ?? null;
    if (!blockedReason) return active;
    return {
      ...active,
      canRevert: false,
      revertBlockedReason: blockedReason,
    };
  }, [blockedOperations, dismissedOperationIds, immediate, restored]);

  const publishRecordResult = useCallback((response: RecordMealResponse) => {
    const next = resultFromResponse(response, args.foods);
    immediateOperationIdRef.current = next.operationId;
    setImmediate(next);
    setDismissedOperationIds((current) => current.filter((id) => id !== next.operationId));
    setBlockedOperations((current) => {
      if (!(next.operationId in current)) return current;
      const copy = { ...current };
      delete copy[next.operationId];
      return copy;
    });
    setRevertError(null);
    setRateError(null);
  }, [args.foods]);

  const dismiss = useCallback(() => {
    const operationId = immediateOperationIdRef.current ?? result?.operationId ?? null;
    if (operationId) {
      setDismissedOperationIds((current) =>
        current.includes(operationId) ? current : [...current, operationId],
      );
    }
    setImmediate(null);
    immediateOperationIdRef.current = null;
    setRevertError(null);
    setRateError(null);
  }, [result?.operationId]);

  // Auto-dismiss immediate result once revertible_until has passed.
  useEffect(() => {
    if (!immediate) return;
    const deadlineMs = new Date(immediate.revertibleUntil).getTime();
    if (Number.isNaN(deadlineMs)) return;
    const delay = Math.max(0, deadlineMs - Date.now());
    const timer = window.setTimeout(() => {
      // Only dismiss if this immediate result is still showing.
      if (immediateOperationIdRef.current === immediate.operationId) {
        dismiss();
      }
    }, delay);
    return () => window.clearTimeout(timer);
  }, [dismiss, immediate]);

  const revert = useCallback(async () => {
    if (!result || isReverting) return;
    const operationId = result.operationId;
    const requestGeneration = scopeGenerationRef.current;
    setIsReverting(true);
    setRevertError(null);
    try {
      // Non-optimistic: keep the result/timeline until server 200.
      await args.revertOperation(operationId);
      if (scopeGenerationRef.current !== requestGeneration) return;
      setImmediate(null);
      immediateOperationIdRef.current = null;
      setDismissedOperationIds((current) =>
        current.includes(operationId) ? current : [...current, operationId],
      );
      setRevertError(null);
    } catch (reason) {
      if (scopeGenerationRef.current !== requestGeneration) return;
      if (isApiError(reason) && reason.status === 409) {
        const blockedReason = blockedReasonFromConflict(reason);
        setBlockedOperations((current) => ({
          ...current,
          [operationId]: blockedReason,
        }));
        setImmediate((current) =>
          current && current.operationId === operationId
            ? { ...current, canRevert: false, revertBlockedReason: blockedReason }
            : current,
        );
      }
      setRevertError(messageFromReason(reason, '撤销失败，请重试'));
    } finally {
      if (scopeGenerationRef.current === requestGeneration) {
        setIsReverting(false);
      }
    }
  }, [args, isReverting, result]);

  const viewMeal = useCallback(() => {
    if (!result) return;
    args.onViewMeal?.(result.mealLogId);
  }, [args, result]);

  const rate = useCallback(
    async (rating: number | null | undefined): Promise<boolean> => {
      if (isRatingRef.current) {
        return false;
      }
      if (rating == null || Number.isNaN(rating)) {
        // Leaving rating blank creates no state.
        return false;
      }
      if (!result?.canRate || !result.mealLog || result.rowVersion == null) {
        return false;
      }
      if (!args.rateMeal) return false;

      const mealLog = result.mealLog;
      // Rate only this-operation entries when scoped; never overwrite whole-meal entries.
      const rateableEntries =
        result.effectEntryIds && result.effectEntryIds.length > 0
          ? mealLog.food_entries.filter((entry) => result.effectEntryIds!.includes(entry.id))
          : mealLog.food_entries;
      if (rateableEntries.length === 0) {
        return false;
      }

      const requestGeneration = scopeGenerationRef.current;
      isRatingRef.current = true;
      setIsRating(true);
      setRateError(null);
      try {
        const updated = await args.rateMeal(mealLog.id, {
          expected_row_version: result.rowVersion,
          food_entry_ratings: rateableEntries.map((entry) => ({
            id: entry.id,
            rating,
          })),
        });
        if (scopeGenerationRef.current !== requestGeneration) {
          return false;
        }
        const versionAdvanced = updated.row_version !== result.rowVersion;
        if (versionAdvanced) {
          setBlockedOperations((current) => ({
            ...current,
            [result.operationId]: 'changed',
          }));
        }
        setImmediate((current) => {
          if (!current || current.operationId !== result.operationId) return current;
          const previousCoversByFoodId = new Map(
            current.foods
              .filter((item) => item.cover)
              .map((item) => [item.food_id, item.cover ?? null]),
          );
          const refreshedFoods = foodsFromMealLog(
            updated,
            current.effectEntryIds,
            [],
            args.foods ?? [],
          ).map((item) => ({
            ...item,
            cover: item.cover ?? previousCoversByFoodId.get(item.food_id) ?? null,
          }));
          return {
            ...current,
            mealLog: updated,
            rowVersion: updated.row_version,
            canRevert:
              current.rowVersion != null && updated.row_version !== current.rowVersion
                ? false
                : current.canRevert,
            revertBlockedReason:
              current.rowVersion != null && updated.row_version !== current.rowVersion
                ? 'changed'
                : current.revertBlockedReason,
            foods: refreshedFoods,
          };
        });
        return true;
      } catch (reason) {
        if (scopeGenerationRef.current !== requestGeneration) {
          return false;
        }
        setRateError(messageFromReason(reason, '评分失败，请重试'));
        return false;
      } finally {
        if (scopeGenerationRef.current === requestGeneration) {
          isRatingRef.current = false;
          setIsRating(false);
        }
      }
    },
    [args, result],
  );

  return {
    result,
    isReverting,
    isRating,
    revertError,
    rateError,
    publishRecordResult,
    dismiss,
    revert,
    viewMeal,
    rate,
  };
}
