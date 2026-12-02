import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import { isApiError } from '../../api/request';
import {
  invalidateAfterFoodPlanChanged,
  invalidateAfterMealCompositionChanged,
  invalidateAfterMealLogChanged,
  invalidateAfterMealRecorded,
  invalidateAfterMealRecordReverted,
} from '../../api/cacheInvalidation';

export function useMealMutations() {
  const queryClient = useQueryClient();
  const refreshMealAndPlanOnConflict = async (reason: unknown) => {
    if (isApiError(reason) && reason.status === 409) {
      await Promise.all([
        invalidateAfterMealLogChanged(queryClient),
        invalidateAfterFoodPlanChanged(queryClient),
      ]);
    }
  };
  const updateMealMutation = useMutation({
    mutationFn: ({ mealLogId, payload }: { mealLogId: string; payload: Parameters<typeof api.updateMealLog>[1] }) =>
      api.updateMealLog(mealLogId, payload),
    retry: false,
    onSuccess: async () => invalidateAfterMealLogChanged(queryClient),
    onError: refreshMealAndPlanOnConflict,
  });
  const recordMealMutation = useMutation({
    mutationFn: api.recordMeal,
    retry: false,
    onSuccess: (response) => {
      void invalidateAfterMealRecorded(queryClient, { createdFood: (response.created_foods?.length ?? 0) > 0 }).catch(() => undefined);
    },
    onError: refreshMealAndPlanOnConflict,
  });
  const updateMealCompositionMutation = useMutation({
    mutationFn: ({ mealLogId, payload }: { mealLogId: string; payload: Parameters<typeof api.updateMealComposition>[1] }) =>
      api.updateMealComposition(mealLogId, payload),
    retry: false,
    onSuccess: async () => invalidateAfterMealCompositionChanged(queryClient),
    onError: refreshMealAndPlanOnConflict,
  });
  const revertMealRecordMutation = useMutation({ mutationFn: api.revertMealRecordOperation, retry: false, onSuccess: async (response) => invalidateAfterMealRecordReverted(queryClient, { removedFood: (response.removed_food_ids?.length ?? 0) > 0 }) });
  return { updateMealMutation, recordMealMutation, updateMealCompositionMutation, revertMealRecordMutation };
}
