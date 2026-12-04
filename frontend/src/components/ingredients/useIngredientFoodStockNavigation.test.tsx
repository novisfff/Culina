import { renderHook, act } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { useIngredientFoodStockNavigation } from './useIngredientFoodStockNavigation';

describe('useIngredientFoodStockNavigation', () => {
  it('reports a warning instead of opening a stock editor for an unloaded item', () => {
    const showNotice = vi.fn();
    const { result } = renderHook(() => useIngredientFoodStockNavigation({
      unifiedInventoryItems: [], foods: [], readyFoodOptions: [], lookupFood: vi.fn(),
      setFoodStockAdjustDialog: vi.fn(), setFoodStockDeductDialog: vi.fn(), openCompactMealRecord: vi.fn(),
      mealBusinessDate: '2026-08-30', showNotice, openShoppingOverlay: vi.fn(),
    }));

    act(() => result.current.handleOpenFoodStockFromInventory('missing-food'));
    expect(showNotice).toHaveBeenCalledWith(expect.objectContaining({ tone: 'warning' }));
  });

  it('uses the clicked multi-batch overview row for restock prefill and totals available stock for FEFO deduction', () => {
    const setFoodStockAdjustDialog = vi.fn();
    const setFoodStockDeductDialog = vi.fn();
    const batch1 = {
      id: 'food:inv-1',
      source_type: 'food',
      source_id: 'food-milk',
      row_version: 3,
      inventory_item_id: 'inv-1',
      title: '鲜奶',
      category: '乳制品',
      image: null,
      quantity: 1,
      unit: '盒',
      quantity_label: '1盒',
      quantity_tracking_mode: 'track_quantity',
      status: 'fresh',
      tone: 'warning',
      expiry_date: '2026-12-04',
      days_until_expiry: 2,
      storage_location: '冷藏',
      purchase_source: '盒马',
      updated_at: '2026-12-02T00:00:00Z',
      primary_action: 'record_meal',
    } as const;
    const batch2 = {
      ...batch1,
      id: 'food:inv-2',
      inventory_item_id: 'inv-2',
      quantity: 6,
      quantity_label: '6盒',
      tone: 'stable',
      expiry_date: '2026-12-20',
      days_until_expiry: 18,
    } as const;

    const { result } = renderHook(() => useIngredientFoodStockNavigation({
      unifiedInventoryItems: [batch1 as never, batch2 as never],
      foods: [],
      readyFoodOptions: [],
      lookupFood: vi.fn(),
      setFoodStockAdjustDialog,
      setFoodStockDeductDialog,
      openCompactMealRecord: vi.fn(),
      mealBusinessDate: '2026-12-02',
      showNotice: vi.fn(),
      openShoppingOverlay: vi.fn(),
    }));

    act(() => result.current.handleOpenFoodStockFromInventory('food-milk', batch2 as never));
    expect(setFoodStockAdjustDialog).toHaveBeenCalledWith(
      expect.objectContaining({
        item: batch2,
        expiryDate: '2026-12-20',
      }),
    );

    act(() => result.current.handleRecordFoodStockMeal('food-milk', batch2 as never));
    expect(setFoodStockDeductDialog).toHaveBeenCalledWith(
      expect.objectContaining({
        item: expect.objectContaining({
          id: 'food:inv-2',
          quantity: 7,
          unit: '盒',
          quantity_label: '7盒',
        }),
      }),
    );
  });

  it('keeps food stock unit aligned with aggregated total quantity when batch unit differs from food stock_unit', () => {
    const openCompactMealRecord = vi.fn();
    const legacyBatchRow = {
      id: 'food:inv-legacy',
      source_type: 'food',
      source_id: 'food-pack',
      row_version: 2,
      inventory_item_id: 'inv-legacy',
      title: '苏打饼干',
      category: '零食',
      image: null,
      quantity: 5,
      unit: '盒',
      quantity_label: '5盒',
      quantity_tracking_mode: 'track_quantity',
      status: 'fresh',
      tone: 'stable',
      expiry_date: '2026-12-20',
      days_until_expiry: 18,
      storage_location: '常温',
      purchase_source: '山姆',
      updated_at: '2026-12-02T00:00:00Z',
      primary_action: 'record_meal',
    } as const;
    const food = {
      id: 'food-pack',
      family_id: 'fam-1',
      name: '苏打饼干',
      type: 'packaged',
      category: '零食',
      stock_quantity: 10,
      stock_unit: '包',
      default_unit: '包',
      row_version: 2,
    } as const;

    const { result } = renderHook(() => useIngredientFoodStockNavigation({
      unifiedInventoryItems: [legacyBatchRow as never],
      foods: [food as never],
      readyFoodOptions: [food as never],
      lookupFood: vi.fn(),
      setFoodStockAdjustDialog: vi.fn(),
      setFoodStockDeductDialog: vi.fn(),
      openCompactMealRecord,
      mealBusinessDate: '2026-12-02',
      showNotice: vi.fn(),
      openShoppingOverlay: vi.fn(),
    }));

    act(() => result.current.handleRecordFoodStockMeal('food-pack', legacyBatchRow as never));
    expect(openCompactMealRecord).toHaveBeenCalledWith(
      expect.objectContaining({
        meta: expect.objectContaining({
          quantity: 10,
          unit: '包',
          quantity_label: '10包',
        }),
      }),
    );
  });
});
