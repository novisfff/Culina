import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import { queryKeys } from '../api/queryKeys';
import { scopeFamilyQueryKey, useFamilyIdScope } from '../api/useFamilyScopedQueryKey';

export function useAppShellQueries({
  isAuthenticated,
  familyId,
}: {
  isAuthenticated: boolean;
  familyId?: string | null;
}) {
  const familyScope = useFamilyIdScope(familyId);
  const familyQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.family),
    queryFn: api.getFamily,
    enabled: isAuthenticated,
  });
  const membersQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.members),
    queryFn: () => api.getMembers(),
    enabled: isAuthenticated,
  });
  const activityHighlightsQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.activityHighlightList(5)),
    queryFn: () => api.getActivityHighlights(5),
    enabled: isAuthenticated,
  });
  return { familyQuery, membersQuery, activityHighlightsQuery };
}
