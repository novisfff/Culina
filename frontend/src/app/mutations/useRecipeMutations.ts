import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import { isApiError } from '../../api/request';
import {
  invalidateAfterFoodPlanChanged,
  invalidateAfterRecipeArchived,
  invalidateAfterRecipeChanged,
  invalidateAfterRecipeCooked,
  invalidateAfterRecipeCookReverted,
  invalidateAfterRecipeDeleted,
} from '../../api/cacheInvalidation';

function extractApiErrorCode(reason: unknown): string | null {
  if (!isApiError(reason) || !reason.payload || typeof reason.payload !== 'object') {
    return null;
  }
  const payload = reason.payload as { detail?: unknown; code?: unknown };
  if (typeof payload.code === 'string' && payload.code.trim()) {
    return payload.code.trim();
  }
  if (payload.detail && typeof payload.detail === 'object') {
    const detail = payload.detail as { code?: unknown };
    if (typeof detail.code === 'string' && detail.code.trim()) {
      return detail.code.trim();
    }
  }
  return null;
}

export function useRecipeMutations() {
  const queryClient = useQueryClient();
  const refreshRecipeOnConflict = async (reason: unknown) => {
    if (isApiError(reason) && reason.status === 409) {
      await invalidateAfterRecipeChanged(queryClient);
    }
  };
  const refreshCookOnConflict = async (reason: unknown) => {
    if (isApiError(reason) && reason.status === 409) {
      if (extractApiErrorCode(reason) === 'recipe_cook_reverted') {
        await invalidateAfterRecipeCookReverted(queryClient);
        return;
      }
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
  const archiveRecipeMutation = useMutation({
    mutationFn: ({ recipeId, expectedRowVersion }: { recipeId: string; expectedRowVersion: number }) =>
      api.archiveRecipe(recipeId, expectedRowVersion),
    retry: false,
    onSuccess: async () => invalidateAfterRecipeArchived(queryClient),
    onError: async (reason) => {
      if (isApiError(reason) && reason.status === 409) {
        await invalidateAfterRecipeArchived(queryClient);
      }
    },
  });
  const restoreRecipeMutation = useMutation({
    mutationFn: ({ recipeId, expectedRowVersion }: { recipeId: string; expectedRowVersion: number }) =>
      api.restoreRecipe(recipeId, expectedRowVersion),
    retry: false,
    onSuccess: async () => invalidateAfterRecipeArchived(queryClient),
    onError: async (reason) => {
      if (isApiError(reason) && reason.status === 409) {
        await invalidateAfterRecipeArchived(queryClient);
      }
    },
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
    archiveRecipeMutation,
    restoreRecipeMutation,
    cookRecipeMutation,
    previewCookRecipeMutation,
    revertRecipeCookLogMutation,
  };
}
