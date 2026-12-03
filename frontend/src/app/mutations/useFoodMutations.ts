import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import { invalidateAfterFoodArchived, invalidateAfterFoodChanged } from '../../api/cacheInvalidation';
import { isApiError } from '../../api/request';

export function useFoodMutations() {
  const queryClient = useQueryClient();
  const onSuccess = async () => invalidateAfterFoodChanged(queryClient);
  const onArchiveSuccess = async () => invalidateAfterFoodArchived(queryClient);
  const onArchiveError = async (reason: unknown) => {
    if (isApiError(reason) && reason.status === 409) {
      await invalidateAfterFoodArchived(queryClient);
    }
  };
  const createFoodMutation = useMutation({ mutationFn: api.createFood, onSuccess });
  const updateFoodMutation = useMutation({ mutationFn: ({ foodId, payload }: { foodId: string; payload: Parameters<typeof api.updateFood>[1] }) => api.updateFood(foodId, payload), onSuccess });
  const toggleFavoriteMutation = useMutation({ mutationFn: ({ foodId, favorite, expectedRowVersion }: { foodId: string; favorite: boolean; expectedRowVersion: number }) => api.updateFoodFavorite(foodId, favorite, expectedRowVersion), onSuccess });
  const archiveFoodMutation = useMutation({
    mutationFn: ({ foodId, expectedRowVersion }: { foodId: string; expectedRowVersion: number }) => api.archiveFood(foodId, expectedRowVersion),
    retry: false,
    onSuccess: onArchiveSuccess,
    onError: onArchiveError,
  });
  const restoreFoodMutation = useMutation({
    mutationFn: ({ foodId, expectedRowVersion }: { foodId: string; expectedRowVersion: number }) => api.restoreFood(foodId, expectedRowVersion),
    retry: false,
    onSuccess: onArchiveSuccess,
    onError: onArchiveError,
  });
  return { createFoodMutation, updateFoodMutation, toggleFavoriteMutation, archiveFoodMutation, restoreFoodMutation };
}
