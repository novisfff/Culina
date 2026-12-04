import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useIsMutating, useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import { queryKeys, scopeFamilyQueryKey } from '../api/queryKeys';
import { useFamilyIdScope } from '../auth/AuthContext';
import { readShoppingPaginationMeta, type ShoppingPaginationMeta } from '../api/request';
import type { ShoppingListItem } from '../api/types';
import {
  COLLABORATIVE_REFRESH_INTERVAL_MS,
  useIsCollaborativeRefreshPaused,
} from './collaborativeRefreshState';

const DONE_SHOPPING_PAGE_SIZE = 50;

export function buildShoppingBasePageFingerprint(args: {
  isAuthenticated: boolean;
  familyScope: string | null;
  items: readonly ShoppingListItem[] | undefined;
  meta: ShoppingPaginationMeta | undefined;
}): string {
  if (!args.isAuthenticated) {
    return `signed-out:${args.familyScope ?? ''}`;
  }
  if (!args.items) {
    return `empty:${args.familyScope ?? ''}`;
  }
  const metaPart = args.meta
    ? `${args.meta.total}|${args.meta.hasMore ? 1 : 0}|${args.meta.doneTotal}|${args.meta.doneHasMore ? 1 : 0}`
    : 'nometa';
  const itemsPart = args.items
    .map(
      (item) =>
        `${item.id}:${item.row_version ?? ''}:${item.done ? 1 : 0}:${item.updated_at ?? ''}:${item.title}:${item.quantity ?? ''}:${item.unit ?? ''}:${item.display_label ?? ''}:${item.reason ?? ''}`,
    )
    .join('\u001e');
  return `ready:${args.familyScope ?? ''}|${metaPart}|${itemsPart}`;
}

export function useIngredientQueries(args: {
  isAuthenticated: boolean;
  enabled: boolean;
  needsInventory: boolean;
  needsShopping: boolean;
  includeOperations: boolean;
  collaborativeRefresh?: boolean;
  familyId?: string | null;
}) {
  const familyScope = useFamilyIdScope(args.familyId);
  const isShoppingRefreshPaused = useIsCollaborativeRefreshPaused('shopping');
  const isShoppingMutating = useIsMutating({ mutationKey: queryKeys.shoppingList }) > 0;
  const [extraDoneShoppingItems, setExtraDoneShoppingItems] = useState<ShoppingListItem[]>([]);
  const [extraDoneShoppingMeta, setExtraDoneShoppingMeta] = useState<ShoppingPaginationMeta | null>(null);
  const [nextDoneShoppingOffset, setNextDoneShoppingOffset] = useState<number | null>(null);
  const [isLoadingMoreDoneShopping, setIsLoadingMoreDoneShopping] = useState(false);
  const [loadMoreDoneShoppingError, setLoadMoreDoneShoppingError] = useState<string | null>(null);
  const shoppingGenerationRef = useRef(0);
  const loadingMoreDoneRef = useRef(false);

  const shouldPollShopping =
    args.isAuthenticated
    && args.needsShopping
    && Boolean(args.collaborativeRefresh)
    && !isShoppingRefreshPaused
    && !isShoppingMutating
    && !isLoadingMoreDoneShopping;

  const ingredientsQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.ingredients),
    queryFn: () => api.getIngredients(),
    enabled: args.isAuthenticated && args.enabled,
  });
  const inventoryQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.inventory),
    queryFn: () => api.getInventory(),
    enabled: args.isAuthenticated && args.needsInventory,
  });
  const inventoryStatesQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.inventoryStates),
    queryFn: () => api.listInventoryStates(),
    enabled: args.isAuthenticated && args.needsInventory,
  });
  const shoppingQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.shoppingList),
    queryFn: () => api.getShoppingList(),
    enabled: args.isAuthenticated && args.needsShopping,
    structuralSharing: false,
    refetchInterval: shouldPollShopping ? COLLABORATIVE_REFRESH_INTERVAL_MS : false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: shouldPollShopping,
  });
  const inventoryOperationsQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.inventoryOperationList(20)),
    queryFn: () => api.listInventoryOperations({ limit: 20 }),
    enabled: args.isAuthenticated && args.includeOperations,
  });

  const baseShoppingMeta = readShoppingPaginationMeta(shoppingQuery.data);
  const basePageFingerprint = useMemo(
    () =>
      buildShoppingBasePageFingerprint({
        isAuthenticated: args.isAuthenticated,
        familyScope,
        items: shoppingQuery.data,
        meta: baseShoppingMeta,
      }),
    [args.isAuthenticated, baseShoppingMeta, familyScope, shoppingQuery.data],
  );
  const lastFingerprintRef = useRef(basePageFingerprint);

  useEffect(() => {
    if (lastFingerprintRef.current === basePageFingerprint) {
      return;
    }
    lastFingerprintRef.current = basePageFingerprint;
    shoppingGenerationRef.current += 1;
    loadingMoreDoneRef.current = false;
    setExtraDoneShoppingItems([]);
    setExtraDoneShoppingMeta(null);
    setNextDoneShoppingOffset(null);
    setIsLoadingMoreDoneShopping(false);
    setLoadMoreDoneShoppingError(null);
  }, [basePageFingerprint]);

  const baseShoppingItems = shoppingQuery.data ?? [];
  const baseDoneCount = useMemo(
    () => baseShoppingItems.filter((item) => item.done).length,
    [baseShoppingItems],
  );
  const shoppingItems = useMemo(() => {
    if (extraDoneShoppingItems.length === 0) {
      return baseShoppingItems;
    }
    const seen = new Set(baseShoppingItems.map((item) => item.id));
    return [...baseShoppingItems, ...extraDoneShoppingItems.filter((item) => !seen.has(item.id))];
  }, [baseShoppingItems, extraDoneShoppingItems]);

  const loadedDoneCount = useMemo(
    () => shoppingItems.filter((item) => item.done).length,
    [shoppingItems],
  );
  const doneShoppingTotalCount = Math.max(
    loadedDoneCount,
    extraDoneShoppingMeta?.doneTotal ?? baseShoppingMeta?.doneTotal ?? loadedDoneCount,
  );
  const hasMoreDoneShopping = extraDoneShoppingMeta
    ? extraDoneShoppingMeta.doneHasMore
    : (baseShoppingMeta?.doneHasMore ?? false);

  const loadMoreDoneShopping = useCallback(async () => {
    if (!args.isAuthenticated || !hasMoreDoneShopping || loadingMoreDoneRef.current) {
      return;
    }
    const generation = shoppingGenerationRef.current;
    const requestedOffset = nextDoneShoppingOffset ?? baseDoneCount;
    loadingMoreDoneRef.current = true;
    setIsLoadingMoreDoneShopping(true);
    setLoadMoreDoneShoppingError(null);
    try {
      const page = await api.getShoppingListPage({
        status: 'done',
        done_limit: DONE_SHOPPING_PAGE_SIZE,
        done_offset: requestedOffset,
      });
      if (shoppingGenerationRef.current !== generation) {
        return;
      }
      setExtraDoneShoppingItems((current) => {
        const seen = new Set([
          ...baseShoppingItems.map((item) => item.id),
          ...current.map((item) => item.id),
        ]);
        const appended = page.items.filter((item) => !seen.has(item.id));
        return appended.length > 0 ? [...current, ...appended] : current;
      });
      setNextDoneShoppingOffset(requestedOffset + page.items.length);
      setExtraDoneShoppingMeta({
        total: page.total,
        hasMore: page.hasMore && page.items.length > 0,
        doneTotal: page.doneTotal,
        doneHasMore: page.doneHasMore && page.items.length > 0,
      });
    } catch (reason) {
      if (shoppingGenerationRef.current !== generation) {
        return;
      }
      setLoadMoreDoneShoppingError(
        reason instanceof Error ? reason.message : '加载更多已完成采购失败，请重试',
      );
    } finally {
      if (shoppingGenerationRef.current === generation) {
        loadingMoreDoneRef.current = false;
        setIsLoadingMoreDoneShopping(false);
      }
    }
  }, [args.isAuthenticated, baseDoneCount, baseShoppingItems, hasMoreDoneShopping, nextDoneShoppingOffset]);

  return {
    ingredientsQuery,
    inventoryQuery,
    inventoryStatesQuery,
    shoppingQuery,
    shoppingItems,
    doneShoppingTotalCount,
    hasMoreDoneShopping,
    isLoadingMoreDoneShopping,
    loadMoreDoneShoppingError,
    loadMoreDoneShopping,
    inventoryOperationsQuery,
  };
}
