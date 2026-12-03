import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { invalidateAfterFamilyMemoriesChanged } from '../../api/cacheInvalidation';
import { api, isApiError } from '../../api/client';
import { queryKeys } from '../../api/queryKeys';
import type { CreateFamilyMemoryPayload, UpdateFamilyMemoryPayload } from '../../api/types';

export function useFamilyMemoriesQuery(options: {
  familyId?: string | null;
  includeExpired?: boolean;
  enabled?: boolean;
}) {
  const familyId = options.familyId ?? '';
  const includeExpired = Boolean(options.includeExpired);
  return useQuery({
    queryKey: queryKeys.familyMemories(familyId, includeExpired),
    queryFn: () => api.getFamilyMemories({ include_expired: includeExpired }),
    enabled: Boolean(familyId) && (options.enabled ?? true),
    staleTime: 30_000,
  });
}

export function useFamilyMemoryMutations() {
  const queryClient = useQueryClient();

  const invalidateOnVersionConflict = (error: unknown) => {
    if (isApiError(error) && error.status === 409) {
      void invalidateAfterFamilyMemoriesChanged(queryClient);
    }
  };

  const createMutation = useMutation({
    mutationFn: (payload: CreateFamilyMemoryPayload) => api.createFamilyMemory(payload),
    onSuccess: () => invalidateAfterFamilyMemoriesChanged(queryClient),
  });

  const updateMutation = useMutation({
    mutationFn: (input: { memoryId: string; payload: UpdateFamilyMemoryPayload }) =>
      api.updateFamilyMemory(input.memoryId, input.payload),
    onSuccess: () => invalidateAfterFamilyMemoriesChanged(queryClient),
    onError: invalidateOnVersionConflict,
  });

  const deleteMutation = useMutation({
    mutationFn: (input: { memoryId: string; expectedRowVersion?: number }) =>
      api.deleteFamilyMemory(input.memoryId, input.expectedRowVersion),
    onSuccess: () => invalidateAfterFamilyMemoriesChanged(queryClient),
    onError: invalidateOnVersionConflict,
  });

  return {
    createMutation,
    updateMutation,
    deleteMutation,
    isMutating: createMutation.isPending || updateMutation.isPending || deleteMutation.isPending,
  };
}
