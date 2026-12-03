import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import { isApiError } from '../../api/request';
import {
  invalidateAfterFoodPlanChanged,
  invalidateAfterRecipeChanged,
  invalidateAfterRecipeCooked,
  invalidateAfterRecipeCookReverted,
  invalidateAfterRecipeDeleted,
} from '../../api/cacheInvalidation';

export function useRecipeMutations() {
  const queryClient = useQueryClient();
  const refreshRecipeOnConflict = async (reason: unknown) => {
    if (isApiError(reason) && reason.status === 409) {
      await invalidateAfterRecipeChanged(queryClient);
    }
  };
  const refreshCookOnConflict = async (reason: unknown) => {
    if (isApiError(reason) && reason.status === 409) {
      await Promise.all([
        invalidateAfterRecipeChanged(queryClient),
        invalidateAfterFoodPlanChanged(queryClient),
      ]);
    }
  };
  const createRecipeMutation = useMutation({ mutationFn: api.createRecipe, onSuccess: async () => invalidateAfterRecipeChanged(queryClient) });
  const updateRecipeMutation = useMutation({
    mutationFn: ({ recipeId, payload }: { recipeId: string; payload: Parameters<typeof api.updateRecipe>[1] }) =>
      api.updateRecipe(recipeId, payload),
    retry: false,
    onSuccess: async () => invalidateAfterRecipeChanged(queryClient),
    onError: refreshRecipeOnConflict,
  });
  const deleteRecipeMutation = useMutation({
    mutationFn: ({ recipeId, expectedRowVersion }: { recipeId: string; expectedRowVersion: number }) =>
      api.deleteRecipe(recipeId, expectedRowVersion),
    retry: false,
    onSuccess: async () => invalidateAfterRecipeDeleted(queryClient),
    onError: refreshRecipeOnConflict,
  });
  const cookRecipeMutation = useMutation({
    mutationFn: ({ recipeId, payload }: { recipeId: string; payload: Parameters<typeof api.cookRecipe>[1] }) =>
      api.cookRecipe(recipeId, payload),
    retry: false,
    onSuccess: async () => invalidateAfterRecipeCooked(queryClient),
    onError: refreshCookOnConflict,
  });
  const previewCookRecipeMutation = useMutation({ mutationFn: ({ recipeId, payload }: { recipeId: string; payload: Parameters<typeof api.previewCookRecipe>[1] }) => api.previewCookRecipe(recipeId, payload) });
  const revertRecipeCookLogMutation = useMutation({
    mutationFn: (cookLogId: string) => api.revertRecipeCookLog(cookLogId),
    retry: false,
    onSuccess: async () => invalidateAfterRecipeCookReverted(queryClient),
    onError: async (reason) => {
      if (isApiError(reason) && reason.status === 409) {
        await invalidateAfterRecipeCookReverted(queryClient);
      }
    },
  });
  return {
    createRecipeMutation,
    updateRecipeMutation,
    deleteRecipeMutation,
    cookRecipeMutation,
    previewCookRecipeMutation,
    revertRecipeCookLogMutation,
  };
}
