import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import { queryKeys } from '../../api/queryKeys';
import { isApiError } from '../../api/request';
import { invalidateAfterFoodPlanChanged, invalidateAfterFoodPlanCompleted, invalidateAfterFoodSceneChanged } from '../../api/cacheInvalidation';
import { syncMealLogInCache } from './mealLogCacheSync';

export function useFoodPlanMutations() {
  const queryClient = useQueryClient();
  const refreshFoodPlan = async () => invalidateAfterFoodPlanChanged(queryClient);
  const refreshOnConflict = async (reason: unknown) => {
    if (isApiError(reason) && reason.status === 409) {
      await invalidateAfterFoodPlanChanged(queryClient);
    }
  };
  const createFoodPlanItemMutation = useMutation({
    mutationKey: queryKeys.foodPlanRoot,
    mutationFn: api.createFoodPlanItem,
    retry: false,
    onSuccess: refreshFoodPlan,
    onError: refreshOnConflict,
  });
  const updateFoodPlanItemMutation = useMutation({
    mutationKey: queryKeys.foodPlanRoot,
    mutationFn: ({ itemId, payload }: { itemId: string; payload: Parameters<typeof api.updateFoodPlanItem>[1] }) =>
      api.updateFoodPlanItem(itemId, payload),
    retry: false,
    onSuccess: refreshFoodPlan,
    onError: refreshOnConflict,
  });
  const deleteFoodPlanItemMutation = useMutation({
    mutationKey: queryKeys.foodPlanRoot,
    mutationFn: ({ itemId, expectedRowVersion }: { itemId: string; expectedRowVersion: number }) =>
      api.deleteFoodPlanItem(itemId, expectedRowVersion),
    retry: false,
    onSuccess: refreshFoodPlan,
    onError: refreshOnConflict,
  });
  const createFoodSceneMutation = useMutation({ mutationFn: api.createFoodScene, onSuccess: async () => invalidateAfterFoodSceneChanged(queryClient) });
  const updateFoodSceneMutation = useMutation({ mutationFn: ({ sceneId, payload }: { sceneId: string; payload: Parameters<typeof api.updateFoodScene>[1] }) => api.updateFoodScene(sceneId, payload), onSuccess: async () => invalidateAfterFoodSceneChanged(queryClient) });
  const deleteFoodSceneMutation = useMutation({ mutationFn: api.deleteFoodScene, onSuccess: async () => invalidateAfterFoodSceneChanged(queryClient) });
  const completeFoodPlanItemMutation = useMutation({
    mutationKey: queryKeys.foodPlanRoot,
    mutationFn: ({ itemId, payload }: { itemId: string; payload: Parameters<typeof api.completeFoodPlanItem>[1] }) =>
      api.completeFoodPlanItem(itemId, payload),
    retry: false,
    onSuccess: async (mealLog, variables) => {
      syncMealLogInCache(queryClient, mealLog);
      const deductedStock = Boolean(
        variables.payload.deduct_food_stock || variables.payload.deduct_linked_ingredient,
      );
      return deductedStock
        ? invalidateAfterFoodPlanCompleted(queryClient, { deductedStock: true })
        : invalidateAfterFoodPlanCompleted(queryClient);
    },
    onError: refreshOnConflict,
  });
  return { createFoodPlanItemMutation, updateFoodPlanItemMutation, deleteFoodPlanItemMutation, createFoodSceneMutation, updateFoodSceneMutation, deleteFoodSceneMutation, completeFoodPlanItemMutation };
}
