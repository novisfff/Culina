import { afterEach, describe, expect, it, vi } from 'vitest';
import { inventoryOperationsApi } from './inventoryOperationsApi';
import { ApiError, isApiError, setAccessToken } from './request';

afterEach(() => {
  vi.unstubAllGlobals();
  setAccessToken(null);
});

function mockJsonFetch(payload: unknown = {}, status = 200) {
  const fetchSpy = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) =>
    new Response(JSON.stringify(payload), {
      status,
      statusText: status === 200 ? 'OK' : 'Error',
      headers: { 'Content-Type': 'application/json' },
    }),
  );
  vi.stubGlobal('fetch', fetchSpy);
  return fetchSpy;
}

describe('inventoryOperationsApi', () => {
  it('loads reconciliation scopes and optional storage location', async () => {
    const fetchSpy = mockJsonFetch({ groups: [] });
    await inventoryOperationsApi.getInventoryReconciliation({
      scope: 'refrigerated',
      storage_location: '冷藏',
    });
    expect(String(fetchSpy.mock.calls[0]?.[0])).toContain('/api/inventory/reconciliation');
    expect(String(fetchSpy.mock.calls[0]?.[0])).toContain('scope=refrigerated');
    expect(String(fetchSpy.mock.calls[0]?.[0])).toContain('%E5%86%B7%E8%97%8F');
  });

  it('normalizes decimal string quantities from reconciliation responses into numbers', async () => {
    mockJsonFetch({
      business_date: '2026-07-12',
      business_timezone: 'Asia/Shanghai',
      generated_at: '2026-07-12T08:00:00Z',
      summary: { total_groups: 1, never_confirmed: 0, stale: 0, expired_physical_batches: 0 },
      groups: [
        {
          kind: 'food',
          food_id: 'food-milk',
          food_name: '低温鲜奶',
          row_version: '2',
          stock_quantity: '5.00',
          stock_unit: '盒',
          expiry_date: '2026-07-20',
          storage_location: '冷藏',
          confirmation_status: 'current',
          last_confirmed_at: null,
          batches: [
            {
              inventory_item_id: 'b-1',
              row_version: '1',
              remaining_quantity: '2.00',
              unit: '盒',
              status: 'fresh',
              purchase_date: '2026-07-10',
              expiry_date: '2026-07-15',
              storage_location: '冷藏',
              notes: '',
              confirmation_status: 'current',
              last_confirmed_at: null,
            },
            {
              inventory_item_id: 'b-2',
              row_version: '1',
              remaining_quantity: '3.00',
              unit: '盒',
              status: 'fresh',
              purchase_date: '2026-07-11',
              expiry_date: '2026-07-20',
              storage_location: '冷藏',
              notes: '',
              confirmation_status: 'current',
              last_confirmed_at: null,
            },
          ],
        },
      ],
    });
    const result = await inventoryOperationsApi.getInventoryReconciliation({ scope: 'all' });
    const foodGroup = result.groups[0];
    expect(foodGroup.kind).toBe('food');
    if (foodGroup.kind === 'food') {
      expect(foodGroup.stock_quantity).toBe(5);
      expect(foodGroup.batches?.[0].remaining_quantity).toBe(2);
      expect(foodGroup.batches?.[1].remaining_quantity).toBe(3);
    }
  });

  it('submits reconciliation payload', async () => {
    const payload = {
      client_request_id: 'recon-1',
      scope: 'suggested' as const,
      storage_location: null,
      groups: [
        {
          kind: 'food' as const,
          food_id: 'food-1',
          expected_row_version: 2,
          action: 'confirm' as const,
          stock_quantity: null,
          stock_unit: null,
          expiry_date: null,
          storage_location: null,
        },
      ],
    };
    const fetchSpy = mockJsonFetch({
      operation_id: 'op-1',
      operation_type: 'reconciliation',
      status: 'applied',
    });
    await inventoryOperationsApi.submitInventoryReconciliation(payload);
    expect(String(fetchSpy.mock.calls[0]?.[0])).toContain('/api/inventory/reconciliations');
    expect(fetchSpy.mock.calls[0]?.[1]).toMatchObject({ method: 'POST' });
    expect(JSON.parse(String(fetchSpy.mock.calls[0]?.[1]?.body))).toEqual(payload);
  });

  it('submits shopping intake payload', async () => {
    const payload = {
      client_request_id: 'intake-1',
      purchase_date: '2026-07-12',
      items: [
        {
          shopping_item_id: 'shop-1',
          expected_shopping_item_row_version: 1,
          action: 'complete_without_inventory' as const,
          target_kind: 'none' as const,
          target_id: null,
        },
      ],
    };
    const fetchSpy = mockJsonFetch({
      operation_id: 'op-2',
      operation_type: 'shopping_intake',
      status: 'applied',
      items: [],
    });
    await inventoryOperationsApi.submitShoppingIntake(payload);
    expect(String(fetchSpy.mock.calls[0]?.[0])).toContain('/api/shopping-list/intakes');
    expect(fetchSpy.mock.calls[0]?.[1]).toMatchObject({ method: 'POST' });
    expect(JSON.parse(String(fetchSpy.mock.calls[0]?.[1]?.body))).toEqual(payload);
  });

  it('lists, loads detail, and reverts inventory operations', async () => {
    const listSpy = mockJsonFetch([
      {
        operation_id: 'op-1',
        operation_type: 'shopping_intake',
        status: 'applied',
        actor_display_name: '小明',
        can_revert: true,
      },
    ]);
    const listed = await inventoryOperationsApi.listInventoryOperations({ limit: 20 });
    expect(String(listSpy.mock.calls[0]?.[0])).toContain('/api/inventory/operations');
    expect(String(listSpy.mock.calls[0]?.[0])).toContain('limit=20');
    expect(listed[0]).toMatchObject({
      operation_id: 'op-1',
      actor_display_name: '小明',
      can_revert: true,
    });

    const detailSpy = mockJsonFetch({
      operation_id: 'op-1',
      actor_display_name: '小明',
      lines: [
        {
          sequence: 1,
          entity_type: 'inventory_item',
          change_type: 'create',
          title: '牛奶',
          description: '新增 6 盒',
        },
      ],
    });
    const detail = await inventoryOperationsApi.getInventoryOperation('op-1');
    expect(String(detailSpy.mock.calls[0]?.[0])).toContain('/api/inventory/operations/op-1');
    expect(detail.lines[0]).toMatchObject({ title: '牛奶', change_type: 'create' });

    const revertSpy = mockJsonFetch({ operation_id: 'op-1', status: 'reverted', can_revert: false });
    const reverted = await inventoryOperationsApi.revertInventoryOperation('op-1');
    expect(String(revertSpy.mock.calls[0]?.[0])).toContain('/api/inventory/operations/op-1/revert');
    expect(revertSpy.mock.calls[0]?.[1]).toMatchObject({ method: 'POST' });
    expect(reverted).toMatchObject({ status: 'reverted', can_revert: false });
  });

  it('preserves structured 409 conflict detail for intake', async () => {
    mockJsonFetch(
      {
        detail: {
          code: 'stale_version',
          message: '采购项已被其他成员更新，请刷新后重试',
          conflicts: [
            {
              entity_type: 'shopping_list_item',
              entity_id: 'shop-1',
              expected_row_version: 1,
              current_row_version: 3,
            },
          ],
        },
      },
      409,
    );
    await inventoryOperationsApi
      .submitShoppingIntake({
        client_request_id: 'intake-stale',
        purchase_date: '2026-07-12',
        items: [
          {
            shopping_item_id: 'shop-1',
            expected_shopping_item_row_version: 1,
            action: 'complete_without_inventory',
            target_kind: 'none',
            target_id: null,
          },
        ],
      })
      .catch((reason) => {
        expect(reason).toBeInstanceOf(ApiError);
        expect(isApiError(reason)).toBe(true);
        expect(reason.status).toBe(409);
        expect(reason.payload).toMatchObject({
          detail: expect.objectContaining({ code: 'stale_version' }),
        });
      });
  });

  it('preserves structured 409 conflict detail for revert', async () => {
    mockJsonFetch(
      {
        detail: {
          code: 'operation_expired',
          message: '撤销窗口已过，无法撤销本次操作',
          conflicts: [],
          field_errors: [],
        },
      },
      409,
    );
    await inventoryOperationsApi.revertInventoryOperation('op-expired').catch((reason) => {
      expect(reason).toBeInstanceOf(ApiError);
      expect(isApiError(reason)).toBe(true);
      expect(reason.status).toBe(409);
      expect(reason.payload).toMatchObject({
        detail: expect.objectContaining({ code: 'operation_expired' }),
      });
    });
  });

  it('preserves structured 422 validation detail for reconciliation', async () => {
    mockJsonFetch(
      {
        detail: {
          code: 'duplicate_request_item',
          message: '请求中包含重复目标',
          field_errors: [{ path: 'groups.0.ingredient_id', message: '重复' }],
        },
      },
      422,
    );
    await inventoryOperationsApi
      .submitInventoryReconciliation({
        client_request_id: 'recon-invalid',
        scope: 'all',
        storage_location: null,
        groups: [
          {
            kind: 'presence_ingredient',
            ingredient_id: 'ingredient-1',
            state_id: null,
            expected_ingredient_row_version: 1,
            expected_state_row_version: null,
            availability_level: 'low',
            inventory_status: 'fresh',
            purchase_date: null,
            expiry_date: null,
            storage_location: '常温',
            notes: '',
          },
        ],
      })
      .catch((reason) => {
        expect(reason).toBeInstanceOf(ApiError);
        expect(isApiError(reason)).toBe(true);
        expect(reason.status).toBe(422);
        expect(reason.payload).toMatchObject({
          detail: expect.objectContaining({ code: 'duplicate_request_item' }),
        });
      });
  });
});
