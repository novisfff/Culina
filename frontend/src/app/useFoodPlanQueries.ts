import { useMemo } from 'react';
import { useIsMutating, useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import { keepPreviousDataForFamily, queryKeys, scopeFamilyQueryKey } from '../api/queryKeys';
import { useFamilyIdScope } from '../auth/AuthContext';
import {
  COLLABORATIVE_REFRESH_INTERVAL_MS,
  useIsCollaborativeRefreshPaused,
} from './collaborativeRefreshState';

type WeekRange = { start: string; end: string };
export function useFoodPlanQueries(args: {
  isAuthenticated: boolean;
  enabled: boolean;
  needsDetail: boolean;
  needsScenes: boolean;
  needsRecommendations: boolean;
  weekRange: WeekRange;
  planDetailId: string | null;
  collaborativeRefresh?: boolean;
  familyId?: string | null;
}) {
  const familyScope = useFamilyIdScope(args.familyId);
  const isFoodPlanRefreshPaused = useIsCollaborativeRefreshPaused('foodPlan');
  const isFoodPlanMutating = useIsMutating({ mutationKey: queryKeys.foodPlanRoot }) > 0;
  const shouldPollFoodPlan =
    args.isAuthenticated
    && args.enabled
    && Boolean(args.collaborativeRefresh)
    && !isFoodPlanRefreshPaused
    && !isFoodPlanMutating;
  const shouldPollFoodPlanDetail =
    shouldPollFoodPlan
    && args.needsDetail
    && Boolean(args.planDetailId);
  const keepFamilyPreviousData = useMemo(
    () => keepPreviousDataForFamily(familyScope),
    [familyScope],
  );
  const foodPlanQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.foodPlan(args.weekRange.start, args.weekRange.end)),
    queryFn: () => api.getFoodPlan(args.weekRange.start, args.weekRange.end),
    enabled: args.isAuthenticated && args.enabled,
    placeholderData: keepFamilyPreviousData,
    refetchInterval: shouldPollFoodPlan ? COLLABORATIVE_REFRESH_INTERVAL_MS : false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: shouldPollFoodPlan,
  });
  const foodPlanDetailQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.foodPlanDetail(args.planDetailId ?? '')),
    queryFn: () => api.getFoodPlanItem(args.planDetailId as string),
    enabled: args.isAuthenticated && args.needsDetail && Boolean(args.planDetailId),
    refetchInterval: shouldPollFoodPlanDetail ? COLLABORATIVE_REFRESH_INTERVAL_MS : false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: shouldPollFoodPlanDetail,
  });
  const foodScenesQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.foodScenes),
    queryFn: api.getFoodScenes,
    enabled: args.isAuthenticated && args.needsScenes,
  });
  const foodRecommendationsQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.foodRecommendations),
    queryFn: () => api.getFoodRecommendations({ limit: 12, now: new Date().toISOString() }),
    enabled: args.isAuthenticated && args.needsRecommendations,
  });
  return { foodPlanQuery, foodPlanDetailQuery, foodScenesQuery, foodRecommendationsQuery };
}
