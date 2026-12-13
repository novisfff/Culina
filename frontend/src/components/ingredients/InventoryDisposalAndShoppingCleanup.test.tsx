import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';
import { createElement, type FormEvent, type ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { ApiError } from '../../api/request';
import type { Food, InventoryOverviewItem } from '../../api/types';
import type { IngredientSummaryViewModel } from './workspaceModel';
import { IngredientConsumeOverlay } from './IngredientConsumeOverlay';
import { IngredientFoodStockDialogs } from './IngredientFoodStockDialogs';
import { IngredientFoodStockRecordController } from './IngredientFoodStockRecordController';
import { useIngredientFoodStockActions } from './useIngredientFoodStockActions';
import type { FoodStockDeductDialogState } from './useIngredientFoodStockState';

afterEach(() => {
  vi.restoreAllMocks();
});

function makeSummary(): IngredientSummaryViewModel {
  return {
    ingredient: {
      id: 'ing-1',
      family_id: 'fam-1',
      name: '鸡蛋',
      category: '蛋奶',
      default_unit: '个',
      quantity_tracking_mode: 'track_quantity',
      unit_conversions: [],
      default_storage: '冷藏',
      default_expiry_mode: 'days',
      default_expiry_days: 14,
      default_low_stock_threshold: 4,
      notes: '',
      image: null,
      row_version: 1,
      created_at: '2026-07-01T00:00:00Z',
      updated_at: '2026-07-01T00:00:00Z',
    },
    inventoryItems: [
      {
        id: 'batch-1',
        family_id: 'fam-1',
        ingredient_id: 'ing-1',
        ingredient_name: '鸡蛋',
        quantity: 6,
        remaining_quantity: 4,
        unit: '个',
        status: 'fresh',
        purchase_date: '2026-07-05',
        expiry_date: '2026-07-20',
        storage_location: '冷藏',
        notes: '',
        low_stock_threshold: 0,
        row_version: 3,
        created_at: '2026-07-05T00:00:00Z',
        updated_at: '2026-07-05T00:00:00Z',
      },
    ],
    availableInventoryItems: [
      {
        id: 'batch-1',
        family_id: 'fam-1',
        ingredient_id: 'ing-1',
        ingredient_name: '鸡蛋',
        quantity: 6,
        remaining_quantity: 4,
        unit: '个',
        status: 'fresh',
        purchase_date: '2026-07-05',
        expiry_date: '2026-07-20',
        storage_location: '冷藏',
        notes: '',
        low_stock_threshold: 0,
        row_version: 3,
        created_at: '2026-07-05T00:00:00Z',
        updated_at: '2026-07-05T00:00:00Z',
      },
    ],
    inventoryState: null,
    alerts: [],
    quantitySummaries: [{ unit: '个', total: 4, label: '4个' }],
    hasMultipleUnits: false,
    primaryStorage: '冷藏',
    storageLocations: ['冷藏'],
    recipeReferences: [],
    latestPurchaseDate: '2026-07-05',
    latestUpdatedAt: '2026-07-05T00:00:00Z',
    confirmationStatus: 'current',
    confirmationLabel: '已确认',
    confirmationTone: 'current',
    lastConfirmedAt: '2026-07-05T00:00:00Z',
  };
}

describe('Non-expired inventory disposal flows (Step 7)', () => {
  it('switches IngredientConsumeOverlay into dispose mode and submits batch disposal payload', () => {
    const onDisposeInventoryBatch = vi.fn(async () => undefined);
    render(
      <IngredientConsumeOverlay
        closeOverlay={vi.fn()}
        consumeForm={{ quantity: '1', unit: '个' }}
        selectedConsumeSummary={makeSummary()}
        selectedConsumeMeta={['蛋奶', '冷藏']}
        consumeUnitOptions={[{ unit: '个', available: 4 }]}
        selectedConsumeUnit={{ unit: '个', available: 4 }}
        consumeAvailableQuantity={4}
        consumeStep={1}
        consumeSuggestedQuantity={1}
        consumeQuantityValue={1}
        consumeRemainingQuantity={3}
        consumeIsAllState={false}
        consumeCanSubmit
        consumeRangeStyle={{}}
        consumeQuickValues={[]}
        consumeTotalRemainingLabel="4 个"
        updateConsumeUnit={vi.fn()}
        updateConsumeQuantity={vi.fn()}
        updateConsumeQuantityInput={vi.fn()}
        submitConsume={vi.fn(async () => undefined)}
        onDisposeInventoryBatch={onDisposeInventoryBatch}
      />,
    );

    expect(screen.getByText('快速记录用量')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('radio', { name: '丢弃损耗' }));

    expect(screen.getByText('登记丢弃损耗')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('radio', { name: '弄洒损耗' }));
    fireEvent.click(screen.getByRole('button', { name: '确认丢弃损耗' }));

    expect(onDisposeInventoryBatch).toHaveBeenCalledWith({
      inventory_item_id: 'batch-1',
      expected_row_version: 3,
      quantity: undefined,
      unit: '个',
      reason: '弄洒损耗',
    });
  });

  it('switches foodStockDeductDialog to dispose mode and updates state for disposal', () => {
    const setFoodStockDeductDialog = vi.fn();
    const initialDialog: FoodStockDeductDialogState = {
      item: {
        id: 'food:food-1',
        source_type: 'food',
        source_id: 'food-1',
        title: '即食鸡胸肉',
        category: '成品速食',
        storage_location: '冷藏',
        quantity: 3,
        unit: '袋',
        quantity_label: '3 袋',
        quantity_tracking_mode: 'track_quantity',
        status: 'fresh',
        tone: 'stable',
        expiry_date: '2026-07-20',
        days_until_expiry: 10,
        purchase_source: '盒马',
        image: null,
        row_version: 4,
        updated_at: '2026-07-10T00:00:00Z',
        primary_action: 'consume',
        search_text: '即食鸡胸肉',
      },
      stockQuantity: '1',
      error: null,
    };

    render(
      <IngredientFoodStockDialogs
        todayDate="2026-07-10"
        inventoryFollowUp={null}
        foodStockDeductDialog={initialDialog}
        foodStockAdjustDialog={null}
        foodStockSubmitting={null}
        setInventoryFollowUp={vi.fn()}
        setFoodStockDeductDialog={setFoodStockDeductDialog}
        setFoodStockAdjustDialog={vi.fn()}
        setFoodStockRestockQuantity={vi.fn()}
        setFoodStockRestockExpiryDays={vi.fn()}
        setFoodStockRestockSource={vi.fn()}
        submitInventoryFollowUp={vi.fn()}
        submitFoodStockDeductDialog={vi.fn()}
        submitFoodStockAdjustDialog={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByRole('radio', { name: '丢弃损耗' }));
    expect(setFoodStockDeductDialog).toHaveBeenCalledWith(
      expect.objectContaining({
        mode: 'dispose',
        disposeReason: '变质过期',
        stockQuantity: '3',
      }),
    );
  });

  it('opens ready-food stock dispose modal directly from MealQuickRecordView fallback action', () => {
    const setFoodStockDeductDialog = vi.fn();
    const onCloseQuickRecord = vi.fn();
    const overviewItem: InventoryOverviewItem = {
      id: 'food:food-1',
      source_type: 'food',
      source_id: 'food-1',
      title: '即食鸡胸肉',
      category: '成品速食',
      storage_location: '冷藏',
      quantity: 3,
      unit: '袋',
      quantity_label: '3 袋',
      quantity_tracking_mode: 'track_quantity',
      status: 'fresh',
      tone: 'stable',
      expiry_date: '2026-07-20',
      days_until_expiry: 10,
      purchase_source: '盒马',
      image: null,
      row_version: 4,
      updated_at: '2026-07-10T00:00:00Z',
      primary_action: 'consume',
      search_text: '即食鸡胸肉',
    };
    const food: Food = {
      id: 'food-1',
      family_id: 'fam-1',
      name: '即食鸡胸肉',
      type: 'readyMade',
      category: '成品速食',
      source_name: '盒马',
      purchase_source: '盒马',
      suitable_meal_types: ['lunch'],
      flavor_tags: [],
      scene_tags: [],
      scene: '',
      notes: '',
      routine_note: '',
      stock_unit: '袋',
      storage_location: '冷藏',
      favorite: false,
      row_version: 4,
      archived_at: null,
      images: [],
      created_at: '2026-07-01T00:00:00Z',
      updated_at: '2026-07-10T00:00:00Z',
    };

    render(
      <IngredientFoodStockRecordController
        recipes={[]}
        todayDate="2026-07-10"
        dateOptions={['2026-07-10']}
        state={{
          inventoryFollowUp: null,
          setInventoryFollowUp: vi.fn(),
          foodStockDeductDialog: null,
          setFoodStockDeductDialog,
          foodStockAdjustDialog: null,
          setFoodStockAdjustDialog: vi.fn(),
          foodStockSubmitting: null,
          setFoodStockSubmitting: vi.fn(),
          setFoodStockRestockQuantity: vi.fn(),
          setFoodStockRestockExpiryDays: vi.fn(),
          setFoodStockRestockSource: vi.fn(),
        }}
        quickRecord={{
          food,
          date: '2026-07-10',
          mealType: 'lunch',
          candidates: [],
          candidateMode: 'none',
          candidateResolution: { status: 'ready' },
          target: { kind: 'new' },
          selectedCandidateId: null,
          targetTouchedByUser: false,
          clientRequestId: 'req-quick-1',
          busy: false,
          error: null,
          meta: overviewItem,
        }}
        onCloseQuickRecord={onCloseQuickRecord}
        onChangeQuickRecordDate={vi.fn()}
        onChangeQuickRecordMealType={vi.fn()}
        onChangeQuickRecordTarget={vi.fn()}
        submitCompactFoodRecord={vi.fn()}
        submitInventoryFollowUp={vi.fn()}
        submitFoodStockDeductDialog={vi.fn()}
        submitFoodStockAdjustDialog={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: '丢弃损耗' }));
    expect(onCloseQuickRecord).toHaveBeenCalledTimes(1);
    expect(setFoodStockDeductDialog).toHaveBeenCalledWith({
      item: overviewItem,
      mode: 'dispose',
      disposeReason: '变质过期',
      stockQuantity: '3',
      error: null,
    });
  });

  it('sends reason (not note) to api.disposeFoodStock and closes/refreshes on 409', async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
    const disposeSpy = vi
      .spyOn(api, 'disposeFoodStock')
      .mockResolvedValueOnce({} as Food)
      .mockRejectedValueOnce(
        new ApiError({
          status: 409,
          detail: '库存已被更新',
          path: '/api/foods/food-1/stock/dispose',
          payload: { detail: { code: 'stale_version' } },
        }),
      );

    const setFoodStockDeductDialog = vi.fn();
    const showNotice = vi.fn();
    const dialogState: FoodStockDeductDialogState = {
      item: {
        id: 'food:food-1',
        source_type: 'food',
        source_id: 'food-1',
        title: '即食鸡胸肉',
        category: '成品速食',
        storage_location: '冷藏',
        quantity: 3,
        unit: '袋',
        quantity_label: '3 袋',
        quantity_tracking_mode: 'track_quantity',
        status: 'fresh',
        tone: 'stable',
        expiry_date: '2026-07-20',
        days_until_expiry: 10,
        purchase_source: '盒马',
        image: null,
        row_version: 4,
        updated_at: '2026-07-10T00:00:00Z',
        primary_action: 'consume',
        search_text: '即食鸡胸肉',
      },
      mode: 'dispose',
      disposeReason: '开封久了',
      stockQuantity: '2',
      error: null,
    };

    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client: queryClient }, children);

    const { result } = renderHook(
      () =>
        useIngredientFoodStockActions({
          foodStockSubmitting: null,
          setFoodStockSubmitting: vi.fn(),
          inventoryFollowUp: null,
          setInventoryFollowUp: vi.fn(),
          foodStockDeductDialog: dialogState,
          setFoodStockDeductDialog,
          foodStockAdjustDialog: null,
          setFoodStockAdjustDialog: vi.fn(),
          showNotice,
        }),
      { wrapper },
    );

    const fakeEvent = { preventDefault: vi.fn() } as unknown as FormEvent<HTMLFormElement>;
    await act(async () => {
      await result.current.submitFoodStockDeductDialog(fakeEvent);
    });

    expect(disposeSpy).toHaveBeenNthCalledWith(1, 'food-1', {
      expected_row_version: 4,
      quantity: 2,
      unit: '袋',
      reason: '开封久了',
    });
    expect(setFoodStockDeductDialog).toHaveBeenCalledWith(null);

    // 409 conflict invalidates queries, closes stale modal, and notifies user
    setFoodStockDeductDialog.mockClear();
    invalidateSpy.mockClear();
    await act(async () => {
      await result.current.submitFoodStockDeductDialog(fakeEvent);
    });
    expect(invalidateSpy).toHaveBeenCalled();
    expect(setFoodStockDeductDialog).toHaveBeenCalledWith(null);
    expect(showNotice).toHaveBeenLastCalledWith(
      expect.objectContaining({ tone: 'warning', title: '库存数据已更新' }),
    );
  });
});
