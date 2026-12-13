import { useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import { queryKeys, scopeFamilyQueryKey } from '../../api/queryKeys';
import { useFamilyIdScope } from '../../auth/AuthContext';
import {
  invalidateAfterInventoryChanged,
  invalidateAfterInventoryOperation,
  invalidateAfterShoppingChanged,
} from '../../api/cacheInvalidation';
import type { Recipe } from '../../api/types';
import {
  getActionGroupTargetType,
  type ExpiryInventoryActionGroup,
  type LowStockInventoryActionGroup,
} from '../../features/inventory/inventoryActionModel';
import { buildIngredientPriorityActionGroups, buildIngredientSummaries } from './workspaceModel';
import { resolveExpiryInventoryActionGroup } from './useIngredientOverlayState';

export type IngredientInventoryActionRefreshResult = {
  expiryGroup: ExpiryInventoryActionGroup | null;
  lowStockGroup: LowStockInventoryActionGroup | null;
};

export function useIngredientInventoryOperationInvalidation() {
  const queryClient = useQueryClient();
  return () => invalidateAfterInventoryOperation(queryClient);
}

export function useIngredientShoppingInvalidation() {
  const queryClient = useQueryClient();
  return () => invalidateAfterShoppingChanged(queryClient);
}

export function useIngredientInventoryRefresh(args: {
  recipes: Recipe[];
  referenceDate: string;
}) {
  const queryClient = useQueryClient();
  const familyScope = useFamilyIdScope();
  return async (targetId: string): Promise<IngredientInventoryActionRefreshResult> => {
    await invalidateAfterInventoryChanged(queryClient);
    await queryClient.invalidateQueries({ queryKey: queryKeys.shoppingList });
    const [inventoryItems, inventoryStates, ingredients, foods, shoppingItems] = await Promise.all([
      queryClient.fetchQuery({ queryKey: scopeFamilyQueryKey(familyScope, queryKeys.inventory), queryFn: () => api.getInventory() }),
      queryClient.fetchQuery({ queryKey: scopeFamilyQueryKey(familyScope, queryKeys.inventoryStates), queryFn: () => api.listInventoryStates() }),
      queryClient.fetchQuery({ queryKey: scopeFamilyQueryKey(familyScope, queryKeys.ingredients), queryFn: () => api.getIngredients() }),
      queryClient.fetchQuery({ queryKey: scopeFamilyQueryKey(familyScope, queryKeys.foods), queryFn: () => api.getFoods() }),
      queryClient.fetchQuery({
        queryKey: scopeFamilyQueryKey(familyScope, queryKeys.shoppingList),
        queryFn: () => api.getShoppingList(),
        structuralSharing: false,
      }),
    ]);
    const groups = buildIngredientPriorityActionGroups({
      inventoryItems,
      ingredients,
      foods,
      shoppingItems,
      inventoryStates,
      referenceDate: args.referenceDate,
    });
    const summaries = buildIngredientSummaries({
      ingredients,
      inventoryItems,
      inventoryStates,
      recipes: args.recipes,
      referenceDate: args.referenceDate,
      shoppingItems,
    });
    const expiryGroup = resolveExpiryInventoryActionGroup({
      ingredientId: targetId,
      inventoryActionGroups: groups,
      summaries,
      referenceDate: args.referenceDate,
    });
    const foodIdFromKey = targetId.startsWith('expiry:food:') ? targetId.slice('expiry:food:'.length) : null;
    const lowStockGroup =
      groups.find((group): group is LowStockInventoryActionGroup => {
        if (group.kind !== 'low_stock') {
          return false;
        }
        if (foodIdFromKey !== null) {
          return getActionGroupTargetType(group) === 'food' && group.foodId === foodIdFromKey;
        }
        return (
          (getActionGroupTargetType(group) === 'ingredient' && group.ingredientId === targetId) ||
          (getActionGroupTargetType(group) === 'food' && group.foodId === targetId)
        );
      }) ?? null;
    return { expiryGroup, lowStockGroup };
  };
}
