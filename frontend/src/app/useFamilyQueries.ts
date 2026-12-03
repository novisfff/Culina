import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import { queryKeys, scopeFamilyQueryKey } from '../api/queryKeys';
import { useFamilyIdScope } from '../auth/AuthContext';

export function useFamilyQueries({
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
    activityLogsQuery: useQuery({
      queryKey: scopeFamilyQueryKey(familyScope, queryKeys.activityLogs),
      queryFn: () => api.getActivityLogs(),
      enabled: isAuthenticated && enabled,
    }),
  };
}
