import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '../../api/client';
import { keepPreviousDataForFamily, queryKeys, scopeFamilyQueryKey } from '../../api/queryKeys';
import { useFamilyIdScope } from '../../auth/AuthContext';
import type { Ingredient, InventoryItem, InventoryOverviewItem } from '../../api/types';
import { useDebouncedSearchValue, useSearchCompositionState } from '../../hooks/useDebouncedValue';
import { isIngredientInventoryItem } from '../../features/inventory/inventoryActionModel';
import { buildUnifiedInventoryGroups, buildUnifiedInventorySummary, filterUnifiedInventoryItems, type InventoryEntryFilter } from './inventoryOverviewModel';
import type { InventoryQuickFilter, InventorySourceFilter } from './useIngredientWorkspaceState';
import type { InventoryStorageFocus } from './ingredientWorkspaceForms';

type Args = {
  catalogSearch: string;
  inventorySearch: string;
  inventorySourceFilter: InventorySourceFilter;
  inventoryEntryFilter: InventoryEntryFilter;
  inventoryQuickFilter: InventoryQuickFilter;
  inventoryStorageFocus: InventoryStorageFocus;
  enableInventoryOverview?: boolean;
  includeArchived?: boolean;
};

export function useArchivedIngredients(enabled: boolean) {
  const familyScope = useFamilyIdScope();
  const query = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.ingredientsWithArchived),
    queryFn: () => api.getIngredients({ include_archived: true }),
    enabled,
  });
  return {
    data: enabled ? query.data ?? null : null,
    isLoading: enabled && query.isPending,
    isError: enabled && query.isError,
    retry: () => {
      void query.refetch();
    },
  };
}

export function useIngredientWorkspaceSearch(args: Args) {
  const familyScope = useFamilyIdScope();
  const keepFamilyPreviousData = useMemo(
    () => keepPreviousDataForFamily(familyScope),
    [familyScope],
  );
  const includeArchived = Boolean(args.includeArchived);
  const normalizedCatalogSearch = args.catalogSearch.trim();
  const normalizedInventorySearch = args.inventorySearch.trim();
  const inventorySearchComposition = useSearchCompositionState();
  const catalogSearchComposition = useSearchCompositionState();
  const inventorySearchValue = useDebouncedSearchValue(args.inventorySearch, { isComposing: inventorySearchComposition.isComposing });
  const catalogSearchValue = useDebouncedSearchValue(args.catalogSearch, { isComposing: catalogSearchComposition.isComposing });
  const catalogSearchQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.ingredientSearch(catalogSearchValue, includeArchived)),
    queryFn: () =>
      api.getIngredients({
        q: catalogSearchValue,
        limit: 100,
        ...(includeArchived ? { include_archived: true } : {}),
      }),
    enabled: Boolean(catalogSearchValue),
    placeholderData: keepFamilyPreviousData,
  });
  const inventorySearchQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.inventorySearch(inventorySearchValue)),
    queryFn: () => api.getInventory({ q: inventorySearchValue }),
    enabled: Boolean(inventorySearchValue),
    placeholderData: keepFamilyPreviousData,
  });
  const inventoryOverviewQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.inventoryOverview(args.inventorySourceFilter, inventorySearchValue)),
    queryFn: () => api.getInventoryOverview({ scope: args.inventorySourceFilter, q: inventorySearchValue }),
    enabled: args.enableInventoryOverview ?? true,
    placeholderData: keepFamilyPreviousData,
  });
  const [appliedCatalogSearch, setAppliedCatalogSearch] = useState('');
  const [appliedCatalogResults, setAppliedCatalogResults] = useState<Ingredient[]>([]);
  const [appliedCatalogIncludeArchived, setAppliedCatalogIncludeArchived] = useState(false);
  const [appliedInventorySearch, setAppliedInventorySearch] = useState('');
  const [appliedInventoryResults, setAppliedInventoryResults] = useState<InventoryItem[]>([]);
  useEffect(() => {
    if (!normalizedCatalogSearch) {
      setAppliedCatalogSearch('');
      setAppliedCatalogResults([]);
      setAppliedCatalogIncludeArchived(includeArchived);
      return;
    }
    if (catalogSearchValue && catalogSearchQuery.isError) {
      setAppliedCatalogSearch(catalogSearchValue);
      setAppliedCatalogResults([]);
      setAppliedCatalogIncludeArchived(includeArchived);
      return;
    }
    if (catalogSearchValue && !catalogSearchQuery.isPlaceholderData && catalogSearchQuery.data) {
      setAppliedCatalogSearch(catalogSearchValue);
      setAppliedCatalogResults(catalogSearchQuery.data);
      setAppliedCatalogIncludeArchived(includeArchived);
    }
  }, [catalogSearchQuery.data, catalogSearchQuery.isError, catalogSearchQuery.isPlaceholderData, catalogSearchValue, includeArchived, normalizedCatalogSearch]);
  useEffect(() => {
    if (!normalizedInventorySearch) {
      setAppliedInventorySearch('');
      setAppliedInventoryResults([]);
      return;
    }
    if (inventorySearchValue && inventorySearchQuery.isError) {
      setAppliedInventorySearch(inventorySearchValue);
      setAppliedInventoryResults([]);
      return;
    }
    if (inventorySearchValue && !inventorySearchQuery.isPlaceholderData && inventorySearchQuery.data) {
      setAppliedInventorySearch(inventorySearchValue);
      setAppliedInventoryResults(inventorySearchQuery.data);
    }
  }, [inventorySearchQuery.data, inventorySearchQuery.isError, inventorySearchQuery.isPlaceholderData, inventorySearchValue, normalizedInventorySearch]);
  const inventorySearchMatchedIngredientIds = useMemo(
    () =>
      appliedInventorySearch
        ? Array.from(new Set(appliedInventoryResults.filter(isIngredientInventoryItem).map((item) => item.ingredient_id)))
        : [],
    [appliedInventoryResults, appliedInventorySearch],
  );
  const visibleAppliedCatalogResults = useMemo(
    () => (includeArchived ? appliedCatalogResults : appliedCatalogResults.filter((item) => !item.archived_at)),
    [appliedCatalogResults, includeArchived],
  );
  const catalogSearchMatchedIngredientIds = useMemo(
    () => (appliedCatalogSearch ? Array.from(new Set(visibleAppliedCatalogResults.map((item) => item.id))) : []),
    [visibleAppliedCatalogResults, appliedCatalogSearch],
  );
  const unifiedInventoryItems: InventoryOverviewItem[] = inventoryOverviewQuery.data?.items ?? [];
  const entryFilterBaseUnifiedInventoryItems = useMemo(() => filterUnifiedInventoryItems(unifiedInventoryItems, { source: args.inventorySourceFilter, entry: 'all', quick: args.inventoryQuickFilter, storage: args.inventoryStorageFocus, search: appliedInventorySearch }), [appliedInventorySearch, args.inventoryQuickFilter, args.inventorySourceFilter, args.inventoryStorageFocus, unifiedInventoryItems]);
  const filteredUnifiedInventoryItems = useMemo(() => filterUnifiedInventoryItems(entryFilterBaseUnifiedInventoryItems, { source: args.inventorySourceFilter, entry: args.inventoryEntryFilter, quick: args.inventoryQuickFilter, storage: args.inventoryStorageFocus, search: appliedInventorySearch }), [appliedInventorySearch, entryFilterBaseUnifiedInventoryItems, args.inventoryEntryFilter, args.inventoryQuickFilter, args.inventorySourceFilter, args.inventoryStorageFocus]);
  const unifiedInventoryGroups = useMemo(() => buildUnifiedInventoryGroups(filteredUnifiedInventoryItems), [filteredUnifiedInventoryItems]);
  const unifiedInventorySummary = useMemo(() => buildUnifiedInventorySummary(filteredUnifiedInventoryItems), [filteredUnifiedInventoryItems]);
  const unifiedInventoryEntrySummary = useMemo(() => buildUnifiedInventorySummary(entryFilterBaseUnifiedInventoryItems), [entryFilterBaseUnifiedInventoryItems]);
  const mobileFoodStockItems = useMemo(() => unifiedInventoryItems.filter((item) => item.source_type === 'food'), [unifiedInventoryItems]);
  const isCatalogSearchPendingDebounce = Boolean(normalizedCatalogSearch) && normalizedCatalogSearch !== catalogSearchValue;
  const isInventorySearchPendingDebounce = Boolean(normalizedInventorySearch) && normalizedInventorySearch !== inventorySearchValue;
  const catalogSearchError = Boolean(catalogSearchValue) && catalogSearchQuery.isError;
  const inventorySearchError = Boolean(inventorySearchValue) && inventorySearchQuery.isError;
  const inventoryOverviewError = Boolean(args.enableInventoryOverview ?? true) && inventoryOverviewQuery.isError;
  return {
    catalogSearchComposition, inventorySearchComposition, inventoryOverviewQuery,
    appliedCatalogSearch, appliedInventorySearch, catalogSearchMatchedIngredientIds, inventorySearchMatchedIngredientIds,
    unifiedInventoryItems, entryFilterBaseUnifiedInventoryItems,
    filteredUnifiedInventoryItems, unifiedInventoryGroups, unifiedInventorySummary, unifiedInventoryEntrySummary, mobileFoodStockItems,
    isCatalogSearchFetching: Boolean(normalizedCatalogSearch) && !catalogSearchComposition.isComposing && (isCatalogSearchPendingDebounce || (!catalogSearchError && appliedCatalogIncludeArchived !== includeArchived) || catalogSearchQuery.isFetching),
    isInventorySearchFetching: Boolean(normalizedInventorySearch) && !inventorySearchComposition.isComposing && (isInventorySearchPendingDebounce || inventorySearchQuery.isFetching),
    catalogSearchError,
    inventorySearchError,
    inventoryOverviewError,
    retryCatalogSearch: () => {
      void catalogSearchQuery.refetch();
    },
    retryInventorySearch: () => {
      void inventorySearchQuery.refetch();
    },
    retryInventoryOverview: () => {
      void inventoryOverviewQuery.refetch();
    },
  };
}
