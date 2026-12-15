import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import { isApiError } from '../../api/request';
import {
  invalidateAfterFoodPlanChanged,
  invalidateAfterInventoryChanged,
  invalidateAfterMealCompositionChanged,
  invalidateAfterMealLogChanged,
  invalidateAfterMealLogDeleted,
  invalidateAfterMealRecorded,
  invalidateAfterMealRecordReverted,
} from '../../api/cacheInvalidation';
import { queryKeys } from '../../api/queryKeys';
import {
  extractConflictCurrentMealLog,
  removeMealLogFromCache,
  syncMealLogInCache,
} from './mealLogCacheSync';

export function useMealMutations() {
  const queryClient = useQueryClient();
  const refreshMealAndPlanOnConflict = async (reason: unknown) => {
    if (isApiError(reason) && reason.status === 409) {
      syncMealLogInCache(queryClient, extractConflictCurrentMealLog(reason));
      await Promise.all([
        invalidateAfterMealLogChanged(queryClient),
        invalidateAfterFoodPlanChanged(queryClient),
        queryClient.invalidateQueries({ queryKey: queryKeys.mealRecordOperations(true) }),
      ]);
    }
  };
  const refreshMealAndInventoryOnRevertConflict = async (reason: unknown) => {
    if (isApiError(reason) && reason.status === 409) {
      syncMealLogInCache(queryClient, extractConflictCurrentMealLog(reason));
      await Promise.all([
        invalidateAfterMealLogChanged(queryClient),
        invalidateAfterFoodPlanChanged(queryClient),
        invalidateAfterInventoryChanged(queryClient),
        queryClient.invalidateQueries({ queryKey: queryKeys.mealRecordOperations(true) }),
      ]);
    }
  };
  const updateMealMutation = useMutation({
    mutationFn: ({ mealLogId, payload }: { mealLogId: string; payload: Parameters<typeof api.updateMealLog>[1] }) =>
      api.updateMealLog(mealLogId, payload),
    retry: false,
    onSuccess: async (updatedMeal) => {
      syncMealLogInCache(queryClient, updatedMeal);
      return invalidateAfterMealLogChanged(queryClient);
    },
    onError: refreshMealAndPlanOnConflict,
  });
  const recordMealMutation = useMutation({
    mutationFn: api.recordMeal,
    retry: false,
    onSuccess: (response) => {
      syncMealLogInCache(queryClient, response?.meal_log);
      const createdFood = (response.created_foods?.length ?? 0) > 0;
      const deductedStock = Boolean(response.operation?.inventory_operation_id);
      void invalidateAfterMealRecorded(
        queryClient,
        deductedStock ? { createdFood, deductedStock } : { createdFood },
      ).catch(() => undefined);
    },
    onError: refreshMealAndPlanOnConflict,
  });
  const updateMealCompositionMutation = useMutation({
    mutationFn: ({ mealLogId, payload }: { mealLogId: string; payload: Parameters<typeof api.updateMealComposition>[1] }) =>
      api.updateMealComposition(mealLogId, payload),
    retry: false,
    onSuccess: async (updatedMeal) => {
      syncMealLogInCache(queryClient, updatedMeal);
      return invalidateAfterMealCompositionChanged(queryClient);
    },
    onError: refreshMealAndPlanOnConflict,
  });
  const revertMealRecordMutation = useMutation({
    mutationFn: api.revertMealRecordOperation,
    retry: false,
    onSuccess: async (response) => {
      if (response?.meal_log) {
        syncMealLogInCache(queryClient, response.meal_log);
      }
      const removedFood = (response.removed_food_ids?.length ?? 0) > 0;
      const revertedStock = Boolean(response.reverted_inventory_operation_id);
      return invalidateAfterMealRecordReverted(
        queryClient,
        revertedStock ? { removedFood, revertedStock } : { removedFood },
      );
    },
    onError: refreshMealAndInventoryOnRevertConflict,
  });
  const deleteMealMutation = useMutation({
    mutationFn: ({ mealLogId, expectedRowVersion }: { mealLogId: string; expectedRowVersion: number }) =>
      api.deleteMealLog(mealLogId, expectedRowVersion),
    retry: false,
    onSuccess: async (_data, variables) => {
      removeMealLogFromCache(queryClient, variables.mealLogId);
      return invalidateAfterMealLogDeleted(queryClient);
    },
    onError: refreshMealAndPlanOnConflict,
  });
  return {
    updateMealMutation,
    recordMealMutation,
    updateMealCompositionMutation,
    revertMealRecordMutation,
    deleteMealMutation,
  };
}
