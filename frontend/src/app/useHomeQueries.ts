import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import { queryKeys } from '../api/queryKeys';
import { scopeFamilyQueryKey, useFamilyIdScope } from '../api/useFamilyScopedQueryKey';

export function useHomeQueries({
  isAuthenticated,
  enabled,
  familyId,
}: {
  isAuthenticated: boolean;
  enabled: boolean;
  familyId?: string | null;
}) {
  const familyScope = useFamilyIdScope(familyId);
  return {
    activeMealRecordOperationsQuery: useQuery({
      queryKey: scopeFamilyQueryKey(familyScope, queryKeys.mealRecordOperations(true)),
      queryFn: () => api.getActiveMealRecordOperations(true),
      enabled: isAuthenticated && enabled,
    }),
  };
}
