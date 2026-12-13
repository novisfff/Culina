import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import {
  invalidateAfterIngredientArchived,
  invalidateAfterIngredientChanged,
  invalidateAfterIngredientDeleted,
  invalidateAfterInventoryOperation,
} from '../../api/cacheInvalidation';
import { isApiError } from '../../api/request';

export function useIngredientMutations() {
  const queryClient = useQueryClient();
  const onChangeError = async (reason: unknown) => {
    if (isApiError(reason) && reason.status === 409) {
      await invalidateAfterIngredientChanged(queryClient);
    }
  };
  const onTransitionError = async (reason: unknown) => {
    if (isApiError(reason) && reason.status === 409) {
      await invalidateAfterInventoryOperation(queryClient);
    }
  };
  const onArchiveSuccess = async () => invalidateAfterIngredientArchived(queryClient);
  const onArchiveError = async (reason: unknown) => {
    if (isApiError(reason) && reason.status === 409) {
      await invalidateAfterIngredientArchived(queryClient);
    }
  };
  const createIngredientMutation = useMutation({ mutationFn: api.createIngredient, onSuccess: async () => invalidateAfterIngredientChanged(queryClient) });
  const updateIngredientMutation = useMutation({
    mutationFn: ({ ingredientId, payload }: { ingredientId: string; payload: Parameters<typeof api.updateIngredient>[1] }) => api.updateIngredient(ingredientId, payload),
    retry: false,
    onSuccess: async () => invalidateAfterIngredientChanged(queryClient),
    onError: onChangeError,
  });
  const transitionIngredientTrackingModeMutation = useMutation({
    mutationFn: ({ ingredientId, payload }: { ingredientId: string; payload: Parameters<typeof api.transitionIngredientTrackingMode>[1] }) => api.transitionIngredientTrackingMode(ingredientId, payload),
    retry: false,
    // Intentionally no onSuccess invalidation: the editor invalidates only after its dual-write settles.
    onError: onTransitionError,
  });
  const archiveIngredientMutation = useMutation({
    mutationFn: ({ ingredientId, expectedRowVersion }: { ingredientId: string; expectedRowVersion: number }) =>
      api.archiveIngredient(ingredientId, expectedRowVersion),
    retry: false,
    onSuccess: onArchiveSuccess,
    onError: onArchiveError,
  });
  const restoreIngredientMutation = useMutation({
    mutationFn: ({ ingredientId, expectedRowVersion }: { ingredientId: string; expectedRowVersion: number }) =>
      api.restoreIngredient(ingredientId, expectedRowVersion),
    retry: false,
    onSuccess: onArchiveSuccess,
    onError: onArchiveError,
  });
  const deleteIngredientMutation = useMutation({
    mutationFn: ({ ingredientId, expectedRowVersion }: { ingredientId: string; expectedRowVersion: number }) =>
      api.deleteIngredient(ingredientId, expectedRowVersion),
    retry: false,
    onSuccess: async () => invalidateAfterIngredientDeleted(queryClient),
    onError: async (reason: unknown) => {
      if (isApiError(reason) && reason.status === 409) {
        await invalidateAfterIngredientDeleted(queryClient);
      }
    },
  });
  return {
    createIngredientMutation,
    updateIngredientMutation,
    transitionIngredientTrackingModeMutation,
    archiveIngredientMutation,
    restoreIngredientMutation,
    deleteIngredientMutation,
  };
}
