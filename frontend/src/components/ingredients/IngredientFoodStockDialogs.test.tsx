import type { ComponentProps } from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { InventoryOverviewItem } from '../../api/types';
import { IngredientFoodStockDialogs } from './IngredientFoodStockDialogs';

function makeOverviewItem(overrides: Partial<InventoryOverviewItem> = {}): InventoryOverviewItem {
  return {
    id: 'food:food-1',
    source_type: 'food',
    source_id: 'food-1',
    title: '卤牛肉（成品）',
    category: '成品速食',
    storage_location: '冷藏',
    quantity: 3,
    unit: '份',
    quantity_label: '3 份',
    quantity_tracking_mode: 'track_quantity',
    status: 'fresh',
    tone: 'stable',
    expiry_date: '2027-01-20',
    days_until_expiry: 19,
    purchase_source: '盒马',
    image: null,
    row_version: 2,
    updated_at: '2027-01-01T00:00:00Z',
    primary_action: 'consume',
    search_text: '卤牛肉',
    ...overrides,
  };
}

function makeBaseProps(): ComponentProps<typeof IngredientFoodStockDialogs> {
  return {
    todayDate: '2027-01-01',
    inventoryFollowUp: null,
    foodStockDeductDialog: null,
    foodStockAdjustDialog: null,
    foodStockSubmitting: null,
    setInventoryFollowUp: vi.fn(),
    setFoodStockDeductDialog: vi.fn(),
    setFoodStockAdjustDialog: vi.fn(),
    setFoodStockRestockQuantity: vi.fn(),
    setFoodStockRestockExpiryDays: vi.fn(),
    setFoodStockRestockSource: vi.fn(),
    submitInventoryFollowUp: vi.fn(),
    submitFoodStockDeductDialog: vi.fn(),
    submitFoodStockAdjustDialog: vi.fn(),
  };
}

describe('IngredientFoodStockDialogs', () => {
  it('renders restock dialog without redundant storage summary card and supports quick presets', () => {
    const props = makeBaseProps();
    props.foodStockAdjustDialog = {
      item: makeOverviewItem(),
      quantity: '1',
      unit: '份',
      expiryDate: '',
      purchaseSource: '',
      error: null,
    };

    render(<IngredientFoodStockDialogs {...props} />);

    expect(screen.getByText('补充库存')).toBeTruthy();
    expect(screen.getByText('当前 3 份')).toBeTruthy();
    expect(screen.queryByText('补充后更新成品库存')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '+5 份' }));
    expect(props.setFoodStockRestockQuantity).toHaveBeenCalledWith('5');

    fireEvent.click(screen.getByRole('button', { name: /30 天/ }));
    expect(props.setFoodStockRestockExpiryDays).toHaveBeenCalledWith(30);

    fireEvent.click(screen.getByRole('button', { name: '盒马' }));
    expect(props.setFoodStockRestockSource).toHaveBeenCalledWith('盒马');
  });

  it('renders deduct dialog with unified stepper, fill-all shortcut, and dispose reason switch', () => {
    const props = makeBaseProps();
    const item = makeOverviewItem({ quantity: 3 });
    props.foodStockDeductDialog = {
      item,
      mode: 'consume',
      stockQuantity: '1',
      error: null,
    };

    render(<IngredientFoodStockDialogs {...props} />);

    expect(screen.queryByText('这次只从成品库存里扣掉数量')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '增加扣减数量' }));
    expect(props.setFoodStockDeductDialog).toHaveBeenCalledWith(
      expect.objectContaining({ stockQuantity: '2' }),
    );

    fireEvent.click(screen.getByRole('button', { name: '填入全部（3 份）' }));
    expect(props.setFoodStockDeductDialog).toHaveBeenCalledWith(
      expect.objectContaining({ stockQuantity: '3' }),
    );
  });

  it('renders post-meal follow-up dialog with success reassurance strip and stepper', () => {
    const props = makeBaseProps();
    props.inventoryFollowUp = {
      item: makeOverviewItem({ quantity: 4 }),
      stockQuantity: '1',
      error: null,
    };

    render(<IngredientFoodStockDialogs {...props} />);

    expect(screen.getByText('更新库存')).toBeTruthy();
    expect(screen.getByText('餐食已记下 · 跳过不会回滚本次餐食记录')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '增加扣减数量' }));
    expect(props.setInventoryFollowUp).toHaveBeenCalledWith(
      expect.objectContaining({ stockQuantity: '2' }),
    );
  });
});
