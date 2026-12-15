import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '../api/client';
import { queryKeys, scopeFamilyQueryKey } from '../api/queryKeys';
import { useFamilyIdScope } from '../auth/AuthContext';
import { isApiError, readPaginationMeta, type PaginationMeta } from '../api/request';
import type { MealLog } from '../api/types';

const MEAL_LOGS_PAGE_SIZE = 50;

export function useEatQueries(args: {
  isAuthenticated: boolean;
  needsRecipes: boolean;
  needsInsights: boolean;
  needsFoods: boolean;
  needsMealLogs: boolean;
  needsMealInsights: boolean;
  detailFoodId?: string | null;
  detailRecipeId?: string | null;
  detailMealLogId?: string | null;
  familyId?: string | null;
}) {
  const queryClient = useQueryClient();
  const familyScope = useFamilyIdScope(args.familyId);
  const recipesQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.recipes),
    queryFn: () => api.getRecipes(),
    enabled: args.isAuthenticated && args.needsRecipes,
  });
  const recipeDiscoveryQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.recipeDiscovery),
    queryFn: () => api.getRecipeDiscovery(8),
    enabled: args.isAuthenticated && args.needsInsights,
  });
  const recipeStatsQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.recipeStats),
    queryFn: () => api.getRecipeStats(undefined, undefined, 10),
    enabled: args.isAuthenticated && args.needsInsights,
  });
  const foodsQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.foods),
    queryFn: () => api.getFoods(),
    enabled: args.isAuthenticated && args.needsFoods,
  });
  const activeFoods = foodsQuery.data ?? [];
  const activeRecipes = recipesQuery.data ?? [];
  const needsArchivedFoodFallback = Boolean(
    args.isAuthenticated
    && foodsQuery.isSuccess
    && (
      (args.detailFoodId && !activeFoods.some((item) => item.id === args.detailFoodId))
      || (args.detailRecipeId && !activeFoods.some((item) => item.recipe_id === args.detailRecipeId))
    )
  );
  const needsArchivedRecipeFallback = Boolean(
    args.isAuthenticated
    && (
      (args.detailRecipeId && recipesQuery.isSuccess && !activeRecipes.some((item) => item.id === args.detailRecipeId))
      || (args.detailFoodId && foodsQuery.isSuccess && !activeFoods.some((item) => item.id === args.detailFoodId))
    )
  );
  const foodsWithArchivedQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.foodsWithArchived),
    queryFn: () => api.getFoods({ include_archived: true }),
    enabled: needsArchivedFoodFallback,
  });
  const recipesWithArchivedQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.recipesWithArchived),
    queryFn: () => api.getRecipes({ include_archived: true }),
    enabled: needsArchivedRecipeFallback,
  });
  const mealLogsQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.mealLogs),
    queryFn: () => api.getMealLogs(),
    enabled: args.isAuthenticated && args.needsMealLogs,
    structuralSharing: false,
  });
  const mealInsightsQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.mealInsights),
    queryFn: () => api.getMealInsights(),
    enabled: args.isAuthenticated && args.needsMealInsights,
  });

  const [extraMealLogs, setExtraMealLogs] = useState<MealLog[]>([]);
  const [extraMealLogsMeta, setExtraMealLogsMeta] = useState<PaginationMeta | null>(null);
  const [nextMealLogsOffset, setNextMealLogsOffset] = useState<number | null>(null);
  const [isLoadingMoreMealLogs, setIsLoadingMoreMealLogs] = useState(false);
  const [loadMoreMealLogsError, setLoadMoreMealLogsError] = useState<string | null>(null);
  const mealLogsGenerationRef = useRef(0);
  const loadingMoreMealLogsRef = useRef(false);

  useEffect(() => {
    mealLogsGenerationRef.current += 1;
    loadingMoreMealLogsRef.current = false;
    setExtraMealLogs([]);
    setExtraMealLogsMeta(null);
    setNextMealLogsOffset(null);
    setIsLoadingMoreMealLogs(false);
    setLoadMoreMealLogsError(null);
  }, [args.isAuthenticated, mealLogsQuery.data, mealLogsQuery.dataUpdatedAt]);

  const baseMealLogs = mealLogsQuery.data ?? [];
  const baseMealLogsMeta = readPaginationMeta(mealLogsQuery.data);
  const mealLogs = useMemo(() => {
    if (extraMealLogs.length === 0) {
      return baseMealLogs;
    }
    const seen = new Set(baseMealLogs.map((item) => item.id));
    return [...baseMealLogs, ...extraMealLogs.filter((item) => !seen.has(item.id))];
  }, [baseMealLogs, extraMealLogs]);

  const hasLiveMealLogInList = Boolean(
    args.needsMealLogs && mealLogs.some((item) => item.id === args.detailMealLogId),
  );
  const needsMealLogDetailFallback = Boolean(
    args.isAuthenticated
    && args.detailMealLogId
    && !hasLiveMealLogInList
    && (!args.needsMealLogs || mealLogsQuery.isSuccess || mealLogsQuery.isError)
  );
  const mealLogDetailQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.mealLogDetail(args.detailMealLogId ?? '')),
    queryFn: async () => {
      try {
        return await api.getMealLog(args.detailMealLogId!);
      } catch (reason) {
        if (isApiError(reason) && reason.status === 404) {
          return null;
        }
        throw reason;
      }
    },
    enabled: needsMealLogDetailFallback,
  });

  const mealLogsTotalCount = Math.max(
    mealLogs.length,
    extraMealLogsMeta?.total ?? baseMealLogsMeta?.total ?? mealLogs.length,
  );
  const hasMoreMealLogs = extraMealLogsMeta
    ? extraMealLogsMeta.hasMore
    : (baseMealLogsMeta?.hasMore ?? false);

  const loadMoreMealLogs = useCallback(async () => {
    if (!args.isAuthenticated || !hasMoreMealLogs || loadingMoreMealLogsRef.current) {
      return;
    }
    const generation = mealLogsGenerationRef.current;
    const requestedOffset = nextMealLogsOffset ?? baseMealLogs.length;
    loadingMoreMealLogsRef.current = true;
    setIsLoadingMoreMealLogs(true);
    setLoadMoreMealLogsError(null);
    try {
      const page = await api.getMealLogsPage({
        limit: MEAL_LOGS_PAGE_SIZE,
        offset: requestedOffset,
      });
      if (mealLogsGenerationRef.current !== generation) {
        return;
      }
      setExtraMealLogs((current) => {
        const seen = new Set([
          ...baseMealLogs.map((item) => item.id),
          ...current.map((item) => item.id),
        ]);
        const appended = page.items.filter((item) => !seen.has(item.id));
        return appended.length > 0 ? [...current, ...appended] : current;
      });
      setNextMealLogsOffset(requestedOffset + page.items.length);
      setExtraMealLogsMeta({
        total: page.total,
        hasMore: page.hasMore && page.items.length > 0,
      });
    } catch (reason) {
      if (mealLogsGenerationRef.current !== generation) {
        return;
      }
      setLoadMoreMealLogsError(
        reason instanceof Error ? reason.message : '加载更多用餐记录失败，请重试',
      );
    } finally {
      if (mealLogsGenerationRef.current === generation) {
        loadingMoreMealLogsRef.current = false;
        setIsLoadingMoreMealLogs(false);
      }
    }
  }, [args.isAuthenticated, baseMealLogs, hasMoreMealLogs, nextMealLogsOffset]);

  const resetMealLogDetail = useCallback(
    (mealLogId: string) => {
      queryClient.removeQueries({
        queryKey: scopeFamilyQueryKey(familyScope, queryKeys.mealLogDetail(mealLogId)),
        exact: true,
      });
    },
    [familyScope, queryClient],
  );

  return {
    recipesQuery,
    recipeDiscoveryQuery,
    recipeStatsQuery,
    foodsQuery,
    foodsWithArchivedQuery,
    recipesWithArchivedQuery,
    needsArchivedFoodFallback,
    needsArchivedRecipeFallback,
    mealLogsQuery,
    mealLogs,
    needsMealLogDetailFallback,
    mealLogDetailQuery,
    mealLogDetail: mealLogDetailQuery.data ?? null,
    resetMealLogDetail,
    mealLogsTotalCount,
    hasMoreMealLogs,
    isLoadingMoreMealLogs,
    loadMoreMealLogsError,
    loadMoreMealLogs,
    mealInsightsQuery,
  };
}
