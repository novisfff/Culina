import { describe, expect, it, vi } from 'vitest';
import { refreshHomeInventoryActions } from './useHomeInventoryRefresh';

describe('refreshHomeInventoryActions', () => {
  it('invalidates canonical data before rebuilding actions from fresh responses', async () => {
    const order: string[] = [];
    const result = await refreshHomeInventoryActions({
      invalidateChanged: async () => { order.push('changed'); },
      invalidateShopping: async () => { order.push('shopping'); },
      fetchInventory: async () => [],
      fetchStates: async () => [],
      fetchIngredients: async () => [],
      fetchShopping: async () => [],
      referenceDate: '2026-08-29',
    });
    expect(order).toEqual(['changed', 'shopping']);
    expect(result).toEqual([]);
  });

  it('fetches foods and includes actionable food expiry groups when fetchFoods is provided', async () => {
    const result = await refreshHomeInventoryActions({
      invalidateChanged: async () => undefined,
      invalidateShopping: async () => undefined,
      fetchInventory: async () => [
        {
          id: 'inv-food-1',
          family_id: 'family-1',
          target_type: 'food',
          ingredient_id: null,
          ingredient_name: '',
          food_id: 'food-milk',
          food_name: '巴氏鲜牛奶',
          quantity: 1,
          remaining_quantity: 1,
          unit: '盒',
          status: 'fresh',
          purchase_date: '2026-08-20',
          expiry_date: '2026-08-28',
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-08-20T00:00:00Z',
          updated_at: '2026-08-20T00:00:00Z',
          row_version: 1,
        },
      ],
      fetchStates: async () => [],
      fetchIngredients: async () => [],
      fetchFoods: async () => [
        {
          id: 'food-milk',
          family_id: 'family-1',
          name: '巴氏鲜牛奶',
          type: 'readyMade',
          category: '饮品',
          flavor_tags: [],
          suitable_meal_types: ['breakfast'],
          source_name: '',
          purchase_source: '',
          scene: '',
          images: [],
          notes: '',
          routine_note: '',
          stock_unit: '盒',
          storage_location: '冷藏',
          default_unit: '盒',
          default_storage: '冷藏',
          favorite: false,
          row_version: 1,
          created_at: '2026-08-20T00:00:00Z',
          updated_at: '2026-08-20T00:00:00Z',
        },
      ],
      fetchShopping: async () => [],
      referenceDate: '2026-08-29',
    });

    expect(result).toHaveLength(1);
    expect(result[0]).toMatchObject({
      kind: 'expiry',
      id: 'expiry:food:food-milk',
      targetType: 'food',
      foodId: 'food-milk',
      targetName: '巴氏鲜牛奶',
    });
  });

  it('propagates a fetch failure instead of returning stale actions', async () => {
    const fetchInventory = vi.fn().mockRejectedValue(new Error('offline'));
    await expect(refreshHomeInventoryActions({
      invalidateChanged: async () => undefined,
      invalidateShopping: async () => undefined,
      fetchInventory,
      fetchStates: async () => [],
      fetchIngredients: async () => [],
      fetchShopping: async () => [],
      referenceDate: '2026-08-29',
    })).rejects.toThrow('offline');
  });
});
