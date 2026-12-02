import { request } from './request';
import type {
  IngredientUnitConversion,
  InventoryOperationDetail,
  InventoryOperationResult,
  InventoryOperationSummary,
  InventoryReconciliationGroup,
  InventoryReconciliationRequest,
  InventoryReconciliationResponse,
  ReconciliationBatch,
  ShoppingIntakeRequest,
  ShoppingIntakeResult,
} from './types';

function parseApiNumber(value: unknown, fallback = 0): number {
  if (typeof value === 'number') {
    return Number.isFinite(value) ? value : fallback;
  }
  if (typeof value === 'string') {
    const trimmed = value.trim();
    if (!trimmed) return fallback;
    const parsed = Number(trimmed);
    return Number.isFinite(parsed) ? parsed : fallback;
  }
  return fallback;
}

function normalizeUnitConversions(
  conversions: IngredientUnitConversion[] | undefined,
): IngredientUnitConversion[] | undefined {
  if (!Array.isArray(conversions)) return conversions;
  return conversions.map((entry) => ({
    ...entry,
    ratio_to_default: parseApiNumber(entry.ratio_to_default, 1),
  }));
}

function normalizeReconciliationBatch(batch: ReconciliationBatch): ReconciliationBatch {
  return {
    ...batch,
    row_version: parseApiNumber(batch.row_version, 1),
    remaining_quantity: parseApiNumber(batch.remaining_quantity, 0),
  };
}

function normalizeReconciliationGroup(
  group: InventoryReconciliationGroup,
): InventoryReconciliationGroup {
  if (group.kind === 'exact_ingredient') {
    return {
      ...group,
      ingredient_row_version: parseApiNumber(group.ingredient_row_version, 1),
      unit_conversions: normalizeUnitConversions(group.unit_conversions),
      batches: Array.isArray(group.batches)
        ? group.batches.map(normalizeReconciliationBatch)
        : [],
    };
  }
  if (group.kind === 'food') {
    return {
      ...group,
      row_version: parseApiNumber(group.row_version, 1),
      stock_quantity: parseApiNumber(group.stock_quantity, 0),
      unit_conversions: normalizeUnitConversions(group.unit_conversions),
      batches: Array.isArray(group.batches)
        ? group.batches.map(normalizeReconciliationBatch)
        : group.batches,
    };
  }
  return {
    ...group,
    ingredient_row_version: parseApiNumber(group.ingredient_row_version, 1),
  };
}

export function normalizeInventoryReconciliationResponse(
  response: InventoryReconciliationResponse,
): InventoryReconciliationResponse {
  return {
    ...response,
    groups: Array.isArray(response.groups)
      ? response.groups.map(normalizeReconciliationGroup)
      : [],
  };
}

export type InventoryReconciliationScope =
  | 'suggested'
  | 'refrigerated'
  | 'frozen'
  | 'room_temperature'
  | 'all';

export const inventoryOperationsApi = {
  getInventoryReconciliation: async (params: {
    scope?: InventoryReconciliationScope;
    storage_location?: string | null;
  } = {}) => {
    const search = new URLSearchParams();
    if (params.scope) {
      search.set('scope', params.scope);
    }
    if (params.storage_location?.trim()) {
      search.set('storage_location', params.storage_location.trim());
    }
    const suffix = search.size > 0 ? `?${search.toString()}` : '';
    const response = await request<InventoryReconciliationResponse>(
      `/api/inventory/reconciliation${suffix}`,
    );
    return normalizeInventoryReconciliationResponse(response);
  },
  submitInventoryReconciliation: (payload: InventoryReconciliationRequest) =>
    request<InventoryOperationResult>('/api/inventory/reconciliations', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  submitShoppingIntake: (payload: ShoppingIntakeRequest) =>
    request<ShoppingIntakeResult>('/api/shopping-list/intakes', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  listInventoryOperations: (params: { limit?: number } = {}) => {
    const search = new URLSearchParams();
    if (params.limit !== undefined) {
      search.set('limit', String(params.limit));
    }
    const suffix = search.size > 0 ? `?${search.toString()}` : '';
    return request<InventoryOperationSummary[]>(`/api/inventory/operations${suffix}`);
  },
  getInventoryOperation: (operationId: string) =>
    request<InventoryOperationDetail>(`/api/inventory/operations/${operationId}`),
  revertInventoryOperation: (operationId: string) =>
    request<InventoryOperationResult>(`/api/inventory/operations/${operationId}/revert`, {
      method: 'POST',
    }),
};
