import { useCallback } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import { invalidateAfterInventoryChanged, invalidateAfterInventoryOperation } from '../../api/cacheInvalidation';
import { queryKeys } from '../../api/queryKeys';
import { scopeFamilyQueryKey, useFamilyIdScope } from '../../api/useFamilyScopedQueryKey';

export function useInventoryRefreshSources() {
  const queryClient = useQueryClient();
  const familyScope = useFamilyIdScope();

  const refreshSources = useCallback(async () => {
    const latest = await Promise.all([
      queryClient.fetchQuery({
        queryKey: scopeFamilyQueryKey(familyScope, queryKeys.shoppingList),
        queryFn: () => api.getShoppingList(),
        structuralSharing: false,
      }),
      queryClient.fetchQuery({ queryKey: scopeFamilyQueryKey(familyScope, queryKeys.ingredients), queryFn: () => api.getIngredients() }),
      queryClient.fetchQuery({ queryKey: scopeFamilyQueryKey(familyScope, queryKeys.foods), queryFn: () => api.getFoods() }),
      queryClient.fetchQuery({ queryKey: scopeFamilyQueryKey(familyScope, queryKeys.inventoryStates), queryFn: () => api.listInventoryStates() }),
      queryClient.fetchQuery({ queryKey: scopeFamilyQueryKey(familyScope, queryKeys.inventory), queryFn: () => api.getInventory() }),
    ]);
    return {
      shoppingItems: latest[0],
      ingredients: latest[1],
      foods: latest[2],
      inventoryStates: latest[3],
    };
  }, [familyScope, queryClient]);

  const fetchInventory = useCallback(
    () => queryClient.fetchQuery({ queryKey: scopeFamilyQueryKey(familyScope, queryKeys.inventory), queryFn: () => api.getInventory() }),
    [familyScope, queryClient],
  );
  const fetchStates = useCallback(
    () => queryClient.fetchQuery({ queryKey: scopeFamilyQueryKey(familyScope, queryKeys.inventoryStates), queryFn: () => api.listInventoryStates() }),
    [familyScope, queryClient],
  );
  const fetchIngredients = useCallback(
    () => queryClient.fetchQuery({ queryKey: scopeFamilyQueryKey(familyScope, queryKeys.ingredients), queryFn: () => api.getIngredients() }),
    [familyScope, queryClient],
  );
  const fetchFoods = useCallback(
    () => queryClient.fetchQuery({ queryKey: scopeFamilyQueryKey(familyScope, queryKeys.foods), queryFn: () => api.getFoods() }),
    [familyScope, queryClient],
  );
  const fetchShopping = useCallback(
    () =>
      queryClient.fetchQuery({
        queryKey: scopeFamilyQueryKey(familyScope, queryKeys.shoppingList),
        queryFn: () => api.getShoppingList(),
        structuralSharing: false,
      }),
    [familyScope, queryClient],
  );
  const invalidateShopping = useCallback(
    () => queryClient.invalidateQueries({ queryKey: queryKeys.shoppingList }),
    [queryClient],
  );
  const invalidateChanged = useCallback(
    () => invalidateAfterInventoryChanged(queryClient),
    [queryClient],
  );
  const invalidateOperation = useCallback(
    () => invalidateAfterInventoryOperation(queryClient),
    [queryClient],
  );

  return {
    refreshSources,
    fetchInventory,
    fetchStates,
    fetchIngredients,
    fetchFoods,
    fetchShopping,
    invalidateShopping,
    invalidateChanged,
    invalidateOperation,
  };
}
