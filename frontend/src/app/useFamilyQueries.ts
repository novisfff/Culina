import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import { queryKeys } from '../api/queryKeys';
import { scopeFamilyQueryKey, useFamilyIdScope } from '../api/useFamilyScopedQueryKey';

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
