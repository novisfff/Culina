import {
  attachPaginationMeta,
  attachShoppingPaginationMeta,
  parsePaginationHeaders,
  parseShoppingPaginationHeaders,
  request,
  requestWithHeaders,
} from './request';
import type {
  ClearCompletedShoppingResponse,
  ConsumeInventoryResponse,
  CorrectInventoryExpiryDateRequest,
  DisposeExpiredInventoryRequest,
  DisposeInventoryResponse,
  DisposeExpiredInventoryResponse,
  Ingredient,
  IngredientDeletionCheck,
  IngredientTrackingModeTransitionRequest,
  InventoryOverview,
  InventoryOverviewScope,
  InventoryItem,
  ShoppingListItem,
  SnoozeExpiryAlertsRequest,
  SnoozeExpiryAlertsResponse,
} from './types';

export type InventoryQueryParams = {
  q?: string;
  include_exhausted?: boolean;
  limit?: number;
  offset?: number;
};

export type InventoryPage = {
  items: InventoryItem[];
  total: number;
  hasMore: boolean;
};

export type ShoppingListQueryParams = {
  status?: 'open' | 'done' | 'all';
  done_limit?: number;
  done_offset?: number;
};

export type ShoppingListPage = {
  items: ShoppingListItem[];
  total: number;
  hasMore: boolean;
  doneTotal: number;
  doneHasMore: boolean;
};

function buildInventoryPath(params: InventoryQueryParams = {}): string {
  const search = new URLSearchParams();
  if (params.q?.trim()) search.set('q', params.q.trim());
  if (params.include_exhausted) search.set('include_exhausted', 'true');
  if (params.limit !== undefined) search.set('limit', String(params.limit));
  if (params.offset !== undefined) search.set('offset', String(params.offset));
  const suffix = search.size > 0 ? `?${search.toString()}` : '';
  return `/api/inventory${suffix}`;
}

function buildShoppingListPath(params: ShoppingListQueryParams = {}): string {
  const search = new URLSearchParams();
  if (params.status && params.status !== 'all') search.set('status', params.status);
  if (params.done_limit !== undefined) search.set('done_limit', String(params.done_limit));
  if (params.done_offset !== undefined) search.set('done_offset', String(params.done_offset));
  const suffix = search.size > 0 ? `?${search.toString()}` : '';
  return `/api/shopping-list${suffix}`;
}

export type UpdateShoppingItemPayload = {
  expected_row_version: number;
  title?: string;
  quantity?: number | null;
  unit?: string | null;
  ingredient_id?: string | null;
  food_id?: string | null;
  quantity_mode?: ShoppingListItem['quantity_mode'];
  display_label?: string | null;
  reason?: string;
  done?: boolean;
};

export const ingredientsApi = {
  getIngredients: (params: { q?: string; include_archived?: boolean; limit?: number; offset?: number } = {}) => {
    const search = new URLSearchParams();
    if (params.q?.trim()) search.set('q', params.q.trim());
    if (params.include_archived) search.set('include_archived', 'true');
    if (params.limit !== undefined) search.set('limit', String(params.limit));
    if (params.offset !== undefined) search.set('offset', String(params.offset));
    const suffix = search.size > 0 ? `?${search.toString()}` : '';
    return request<Ingredient[]>(`/api/ingredients${suffix}`);
  },
  createIngredient: (payload: {
    name: string;
    category: string;
    default_unit: string;
    unit_conversions: Array<{ unit: string; ratio_to_default: number }>;
    quantity_tracking_mode?: Ingredient['quantity_tracking_mode'];
    default_storage: string;
    default_expiry_mode: string;
    default_expiry_days?: number | null;
    default_low_stock_threshold?: number | null;
    notes: string;
    media_ids: string[];
    pending_image_job_id?: string | null;
  }) =>
    request<Ingredient>('/api/ingredients', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateIngredient: (
    ingredientId: string,
    payload: {
      expected_row_version: number;
      name: string;
      category: string;
      default_unit: string;
      unit_conversions: Array<{ unit: string; ratio_to_default: number }>;
      quantity_tracking_mode?: Ingredient['quantity_tracking_mode'];
      default_storage: string;
      default_expiry_mode: string;
      default_expiry_days?: number | null;
      default_low_stock_threshold?: number | null;
      notes: string;
      media_ids: string[];
      pending_image_job_id?: string | null;
    }
  ) =>
    request<Ingredient>(`/api/ingredients/${ingredientId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  transitionIngredientTrackingMode: (ingredientId: string, payload: IngredientTrackingModeTransitionRequest) =>
    request<Ingredient>(`/api/ingredients/${ingredientId}/tracking-mode`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  archiveIngredient: (ingredientId: string, expectedRowVersion: number) =>
    request<Ingredient>(`/api/ingredients/${ingredientId}/archive`, {
      method: 'POST',
      body: JSON.stringify({ expected_row_version: expectedRowVersion }),
    }),
  restoreIngredient: (ingredientId: string, expectedRowVersion: number) =>
    request<Ingredient>(`/api/ingredients/${ingredientId}/restore`, {
      method: 'POST',
      body: JSON.stringify({ expected_row_version: expectedRowVersion }),
    }),
  getIngredientDeletionCheck: (ingredientId: string) =>
    request<IngredientDeletionCheck>(`/api/ingredients/${ingredientId}/deletion-check`),
  deleteIngredient: (ingredientId: string, expectedRowVersion: number) =>
    request<void>(
      `/api/ingredients/${ingredientId}?expected_row_version=${encodeURIComponent(String(expectedRowVersion))}`,
      {
        method: 'DELETE',
      },
    ),
  getInventoryPage: async (params: InventoryQueryParams = {}): Promise<InventoryPage> => {
    const { data, headers } = await requestWithHeaders<InventoryItem[]>(buildInventoryPath(params));
    const meta = parsePaginationHeaders(headers, data.length);
    attachPaginationMeta(data, meta);
    return { items: data, ...meta };
  },
  getInventory: async (params: InventoryQueryParams = {}): Promise<InventoryItem[]> => {
    const page = await ingredientsApi.getInventoryPage(params);
    return page.items;
  },
  getInventoryOverview: (params: { scope?: InventoryOverviewScope; q?: string } = {}) => {
    const search = new URLSearchParams();
    if (params.scope && params.scope !== 'all') search.set('scope', params.scope);
    if (params.q?.trim()) search.set('q', params.q.trim());
    const suffix = search.size > 0 ? `?${search.toString()}` : '';
    return request<InventoryOverview>(`/api/inventory/overview${suffix}`);
  },
  createInventory: (payload: {
    ingredient_id: string;
    quantity?: number | null;
    unit?: string | null;
    status: string;
    purchase_date: string;
    expiry_date?: string;
    storage_location: string;
    notes: string;
    low_stock_threshold?: number;
    client_request_id?: string;
  }) =>
    request<InventoryItem>('/api/inventory', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  consumeInventory: (payload: {
    ingredient_id: string;
    quantity?: number | null;
    unit?: string | null;
    client_request_id?: string;
  }) =>
    request<ConsumeInventoryResponse>('/api/inventory/consume', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  disposeExpiredInventory: (payload: DisposeExpiredInventoryRequest) =>
    request<DisposeExpiredInventoryResponse>('/api/inventory/dispose-expired', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  snoozeInventoryExpiryAlerts: (payload: SnoozeExpiryAlertsRequest) =>
    request<SnoozeExpiryAlertsResponse>('/api/inventory/snooze-expiry-alerts', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  correctInventoryExpiryDate: (inventoryItemId: string, payload: CorrectInventoryExpiryDateRequest) =>
    request<InventoryItem>(`/api/inventory/${inventoryItemId}/expiry-date`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  disposeInventory: (payload: {
    inventory_item_id: string;
    expected_row_version: number;
    quantity?: number;
    unit?: string;
    reason: string;
    client_request_id?: string;
  }) =>
    request<DisposeInventoryResponse>('/api/inventory/dispose', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getShoppingListPage: async (params: ShoppingListQueryParams = {}): Promise<ShoppingListPage> => {
    const { data, headers } = await requestWithHeaders<ShoppingListItem[]>(buildShoppingListPath(params));
    const fallbackDoneCount = data.filter((item) => item.done).length;
    const meta = parseShoppingPaginationHeaders(headers, data.length, fallbackDoneCount);
    attachShoppingPaginationMeta(data, meta);
    return { items: data, ...meta };
  },
  getShoppingList: async (params: ShoppingListQueryParams = {}): Promise<ShoppingListItem[]> => {
    const page = await ingredientsApi.getShoppingListPage(params);
    return page.items;
  },
  createShoppingItem: (payload: {
    title: string;
    quantity?: number | null;
    unit?: string | null;
    ingredient_id?: string | null;
    food_id?: string | null;
    quantity_mode?: ShoppingListItem['quantity_mode'];
    display_label?: string | null;
    reason: string;
  }) =>
    request<ShoppingListItem>('/api/shopping-list', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateShoppingItem: (itemId: string, payload: UpdateShoppingItemPayload) =>
    request<ShoppingListItem>(`/api/shopping-list/${itemId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  deleteShoppingItem: (itemId: string, expectedRowVersion: number) =>
    request<void>(`/api/shopping-list/${itemId}?expected_row_version=${expectedRowVersion}`, {
      method: 'DELETE',
    }),
  clearCompletedShopping: () =>
    request<ClearCompletedShoppingResponse>('/api/shopping-list/clear-completed', {
      method: 'POST',
    }),
};
