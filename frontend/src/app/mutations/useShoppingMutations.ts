import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import { invalidateAfterShoppingChanged } from '../../api/cacheInvalidation';
import { queryKeys } from '../../api/queryKeys';
import { isApiError } from '../../api/request';

export function useShoppingMutations() {
  const queryClient = useQueryClient();
  const refreshShopping = async () => invalidateAfterShoppingChanged(queryClient);
  const refreshOnConflict = async (reason: unknown) => {
    if (isApiError(reason) && reason.status === 409) {
      await invalidateAfterShoppingChanged(queryClient);
    }
  };
  const createShoppingMutation = useMutation({
    mutationKey: queryKeys.shoppingList,
    mutationFn: api.createShoppingItem,
    onSuccess: refreshShopping,
  });
  const updateShoppingMutation = useMutation({
    mutationKey: queryKeys.shoppingList,
    mutationFn: ({ itemId, payload }: { itemId: string; payload: Parameters<typeof api.updateShoppingItem>[1] }) => api.updateShoppingItem(itemId, payload),
    retry: false,
    onSuccess: refreshShopping,
    onError: refreshOnConflict,
  });
  const deleteShoppingMutation = useMutation({
    mutationKey: queryKeys.shoppingList,
    mutationFn: ({ itemId, expectedRowVersion }: { itemId: string; expectedRowVersion: number }) => api.deleteShoppingItem(itemId, expectedRowVersion),
    retry: false,
    onSuccess: refreshShopping,
    onError: refreshOnConflict,
  });
  const clearCompletedShoppingMutation = useMutation({
    mutationKey: queryKeys.shoppingList,
    mutationFn: () => api.clearCompletedShopping(),
    retry: false,
    onSuccess: refreshShopping,
  });
  return {
    createShoppingMutation,
    updateShoppingMutation,
    deleteShoppingMutation,
    clearCompletedShoppingMutation,
  };
}
