import { useCallback, useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '../../api/client';
import { keepPreviousDataForFamily, queryKeys, scopeFamilyQueryKey } from '../../api/queryKeys';
import { useFamilyIdScope } from '../../auth/AuthContext';
import type { Food } from '../../api/types/food';
import { useDebouncedSearchValue, useSearchCompositionState } from '../../hooks/useDebouncedValue';

export function useArchivedFoodLibrary(enabled: boolean) {
  const familyScope = useFamilyIdScope();
  const foodsWithArchivedQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.foodsWithArchived),
    queryFn: () => api.getFoods({ include_archived: true }),
    enabled,
  });
  const recipesWithArchivedQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.recipesWithArchived),
    queryFn: () => api.getRecipes({ include_archived: true }),
    enabled,
  });
  const retry = useCallback(() => {
    if (foodsWithArchivedQuery.isError) void foodsWithArchivedQuery.refetch();
    if (recipesWithArchivedQuery.isError) void recipesWithArchivedQuery.refetch();
  }, [foodsWithArchivedQuery, recipesWithArchivedQuery]);
  return {
    foodsWithArchived: enabled ? foodsWithArchivedQuery.data ?? null : null,
    recipesWithArchived: enabled ? recipesWithArchivedQuery.data ?? null : null,
    isRecipesLoading: enabled && recipesWithArchivedQuery.isPending,
    isError: enabled && (foodsWithArchivedQuery.isError || recipesWithArchivedQuery.isError),
    retry,
  };
}

export function useFoodWorkspaceSearch(search: string, includeArchived = false) {
  const familyScope = useFamilyIdScope();
  const keepFamilyPreviousData = useMemo(
    () => keepPreviousDataForFamily(familyScope),
    [familyScope],
  );
  const normalizedSearch = search.trim();
  const composition = useSearchCompositionState();
  const debouncedSearch = useDebouncedSearchValue(search, { isComposing: composition.isComposing });
  const query = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.foodSearch(debouncedSearch, includeArchived)),
    queryFn: () =>
      api.getFoods({
        q: debouncedSearch,
        limit: 100,
        ...(includeArchived ? { include_archived: true } : {}),
      }),
    enabled: Boolean(debouncedSearch),
    placeholderData: keepFamilyPreviousData,
  });
  const [appliedSearch, setAppliedSearch] = useState('');
  const [appliedResults, setAppliedResults] = useState<Food[]>([]);
  const [appliedIncludeArchived, setAppliedIncludeArchived] = useState(false);

  useEffect(() => {
    if (!normalizedSearch) {
      setAppliedSearch('');
      setAppliedResults([]);
      setAppliedIncludeArchived(includeArchived);
      return;
    }
    if (debouncedSearch && !query.isPlaceholderData && query.data) {
      setAppliedSearch(debouncedSearch);
      setAppliedResults(query.data);
      setAppliedIncludeArchived(includeArchived);
    }
  }, [debouncedSearch, includeArchived, normalizedSearch, query.data, query.isPlaceholderData]);

  const visibleAppliedResults = useMemo(
    () => (includeArchived ? appliedResults : appliedResults.filter((food) => !food.archived_at)),
    [appliedResults, includeArchived],
  );

  const matchedFoodIds = useMemo(
    () => (appliedSearch ? Array.from(new Set(visibleAppliedResults.map((food) => food.id))) : []),
    [visibleAppliedResults, appliedSearch],
  );

  const hasCurrentSearchError = Boolean(
    normalizedSearch && debouncedSearch === normalizedSearch && query.isError && !query.isFetching,
  );
  const errorMessage = hasCurrentSearchError
    ? (query.error instanceof Error && query.error.message.trim()
      ? query.error.message
      : '搜索食物暂时失败，请稍后重试。')
    : null;
  const retry = useCallback(() => {
    if (!debouncedSearch) return;
    void query.refetch();
  }, [debouncedSearch, query]);

  return {
    appliedSearch,
    appliedResults: visibleAppliedResults,
    matchedFoodIds,
    searchAwareFoods: appliedSearch ? visibleAppliedResults : null,
    composition: {
      onCompositionStart: composition.onCompositionStart,
      onCompositionEnd: composition.onCompositionEnd,
    },
    isFetching: Boolean(normalizedSearch)
      && !composition.isComposing
      && !hasCurrentSearchError
      && (appliedSearch !== normalizedSearch || appliedIncludeArchived !== includeArchived || query.isFetching),
    isError: hasCurrentSearchError,
    errorMessage,
    retry,
  };
}
