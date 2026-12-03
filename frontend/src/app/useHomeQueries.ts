import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import { queryKeys, scopeFamilyQueryKey } from '../api/queryKeys';
import { useFamilyIdScope } from '../auth/AuthContext';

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
