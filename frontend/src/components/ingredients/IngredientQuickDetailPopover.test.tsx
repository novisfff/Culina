import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { Ingredient, InventoryItem } from '../../api/types';
import { IngredientQuickDetailPopover } from './IngredientQuickDetailPopover';
import type { IngredientSummaryViewModel } from './workspaceTypes';

function makeIngredient(overrides: Partial<Ingredient> = {}): Ingredient {
  return {
    id: 'ing-1',
    family_id: 'fam-1',
    name: '番茄',
    category: '蔬菜',
    default_unit: '个',
    unit_conversions: [],
    quantity_tracking_mode: 'track_quantity',
    default_storage: '冷藏',
    default_expiry_mode: 'days',
    default_expiry_days: 5,
    default_low_stock_threshold: 2,
    notes: '炒蛋和炖汤主力',
    image: null,
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
    row_version: 1,
    ...overrides,
  };
}

function makeInventoryItem(overrides: Partial<InventoryItem> = {}): InventoryItem {
  return {
    id: 'inv-1',
    family_id: 'fam-1',
    ingredient_id: 'ing-1',
    ingredient_name: '番茄',
    quantity: 4,
    consumed_quantity: 0,
    disposed_quantity: 0,
    remaining_quantity: 4,
    unit: '个',
    entered_quantity: 4,
    entered_unit: '个',
    status: 'fresh',
    purchase_date: '2026-12-20',
    expiry_date: '2099-12-30',
    storage_location: '冷藏',
    notes: '',
    low_stock_threshold: 2,
    created_at: '2026-12-20T00:00:00Z',
    updated_at: '2026-12-20T00:00:00Z',
    row_version: 1,
    ...overrides,
  };
}

function makeSummary(overrides: Partial<IngredientSummaryViewModel> = {}): IngredientSummaryViewModel {
  return {
    ingredient: makeIngredient(),
    inventoryItems: [],
    availableInventoryItems: [],
    inventoryState: null,
    alerts: [],
    quantitySummaries: [],
    hasMultipleUnits: false,
    primaryStorage: '冷藏',
    storageLocations: ['冷藏'],
    recipeReferences: [],
    latestPurchaseDate: '2026-12-20',
    latestUpdatedAt: '2026-12-20T00:00:00Z',
    confirmationStatus: 'current',
    confirmationLabel: '近期已确认',
    confirmationTone: 'current',
    lastConfirmedAt: '2026-12-20T00:00:00Z',
    ...overrides,
  };
}

function makeCallbacks() {
  return {
    onClose: vi.fn(),
    onRestock: vi.fn(),
    onConsume: vi.fn(),
    onAddShopping: vi.fn(),
    onHandleAlert: vi.fn(),
    onDetail: vi.fn(),
  };
}

describe('IngredientQuickDetailPopover', () => {
  it('renders priority expiry action plus restock, shopping, and detail when expired with no available stock', () => {
    const expiredItem = makeInventoryItem({ expiry_date: '2020-01-01', status: 'expiring' });
    const summary = makeSummary({
      inventoryItems: [expiredItem],
      availableInventoryItems: [],
      alerts: [
        {
          id: 'alert-1',
          ingredientId: 'ing-1',
          ingredientName: '番茄',
          title: '冷藏区 1 批已过期',
          detail: '2020-01-01 已过期',
          tone: 'danger',
          kind: 'expiry',
          severity: 'expired',
          storageLocation: '冷藏',
        },
      ],
    });
    const callbacks = makeCallbacks();
    const anchor = document.createElement('button');
    document.body.appendChild(anchor);

    render(<IngredientQuickDetailPopover summary={summary} anchorElement={anchor} {...callbacks} />);

    expect(screen.getByText('1 批已过期，优先处理')).toBeTruthy();
    expect(screen.getByText('冷藏区 1 批已过期')).toBeTruthy();
    expect(screen.getByText('2020-01-01 已过期')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '记录用量' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '处理过期' }));
    expect(callbacks.onClose).toHaveBeenCalledTimes(1);
    expect(callbacks.onHandleAlert).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: '补充库存' }));
    expect(callbacks.onRestock).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: '加入待买' }));
    expect(callbacks.onAddShopping).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: '查看完整详情' }));
    expect(callbacks.onDetail).toHaveBeenCalledTimes(1);

    anchor.remove();
  });

  it('renders all 4 quick actions when alerted with available stock', () => {
    const freshItem = makeInventoryItem({ remaining_quantity: 2 });
    const summary = makeSummary({
      inventoryItems: [freshItem],
      availableInventoryItems: [freshItem],
      quantitySummaries: [{ unit: '个', total: 2, label: '2 个' }],
      alerts: [
        {
          id: 'alert-low',
          ingredientId: 'ing-1',
          ingredientName: '番茄',
          title: '库存偏低',
          detail: '低于提醒值 3 个',
          tone: 'warning',
          kind: 'lowStock',
          storageLocation: '冷藏',
        },
      ],
    });
    const callbacks = makeCallbacks();

    render(<IngredientQuickDetailPopover summary={summary} anchorElement={null} {...callbacks} />);

    expect(screen.getByRole('button', { name: '处理提醒' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '记录用量' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '补充库存' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '加入待买' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '记录用量' }));
    expect(callbacks.onClose).toHaveBeenCalledTimes(1);
    expect(callbacks.onConsume).toHaveBeenCalledTimes(1);
  });

  it('renders stable tone banner, recipes overflow, and 3 quick actions for healthy stock', () => {
    const freshItem = makeInventoryItem({ remaining_quantity: 5 });
    const summary = makeSummary({
      inventoryItems: [freshItem],
      availableInventoryItems: [freshItem],
      quantitySummaries: [{ unit: '个', total: 5, label: '5 个' }],
      recipeReferences: [
        { id: 'r-1', title: '番茄炒蛋' },
        { id: 'r-2', title: '罗宋汤' },
        { id: 'r-3', title: '牛腩炖番茄' },
      ],
    });
    const callbacks = makeCallbacks();

    render(<IngredientQuickDetailPopover summary={summary} anchorElement={null} {...callbacks} />);

    const banner = document.body.querySelector('.ingredient-quick-detail-status-banner');
    expect(banner?.classList.contains('tone-stable')).toBe(true);
    expect(screen.getByText('库存正常')).toBeTruthy();
    expect(screen.getByText('番茄炒蛋')).toBeTruthy();
    expect(screen.getByText('罗宋汤')).toBeTruthy();
    expect(screen.getByText('+1')).toBeTruthy();
    expect(screen.getByRole('button', { name: '记录用量' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '补充库存' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '加入待买清单' })).toBeTruthy();
  });

  it('omits consume action and renders presence mode tag for presence-only ingredients', () => {
    const presenceIngredient = makeIngredient({
      name: '生抽',
      category: '调料',
      quantity_tracking_mode: 'not_track_quantity',
      default_storage: '常温',
      notes: '',
    });
    const summary = makeSummary({
      ingredient: presenceIngredient,
      primaryStorage: '常温',
      inventoryItems: [],
      quantitySummaries: [{ unit: '份', total: 1, label: '有库存' }],
      inventoryState: {
        id: 'state-1',
        family_id: 'fam-1',
        ingredient_id: 'ing-1',
        storage_location: '常温',
        availability_level: 'sufficient',
        inventory_status: 'fresh',
        purchase_date: '2026-12-20',
        expiry_date: null,
        notes: '',
        expiry_alert_snoozed_until: null,
        expiry_reviewed_at: null,
        expiry_reviewed_by: null,
        last_confirmed_at: '2026-12-20T00:00:00Z',
        last_confirmed_by: null,
        last_confirmation_source: null,
        created_at: '2026-12-20T00:00:00Z',
        updated_at: '2026-12-20T00:00:00Z',
        row_version: 1,
      },
    });
    const callbacks = makeCallbacks();

    render(<IngredientQuickDetailPopover summary={summary} anchorElement={null} {...callbacks} />);

    expect(screen.getByText('仅记有无')).toBeTruthy();
    expect(screen.getByText('有库存 · 状态正常')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '记录用量' })).toBeNull();
    expect(screen.getByRole('button', { name: '更新库存' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '加入待买' })).toBeTruthy();
    expect(document.body.querySelector('.ingredient-quick-detail-context')).toBeNull();
  });
});
