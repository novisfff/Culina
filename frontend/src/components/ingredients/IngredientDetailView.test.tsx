import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { IngredientSummaryViewModel } from './workspaceModel';
import { IngredientDetailView } from './IngredientDetailView';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe('IngredientDetailView', () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  it('labels an overdue remaining batch as expired even when its stored condition is fresh', () => {
    const selectedIngredient: IngredientSummaryViewModel = {
      ingredient: {
        id: 'ingredient-milk',
        family_id: 'family-1',
        name: '牛奶',
        category: '蛋奶',
        default_unit: '袋',
        unit_conversions: [],
        quantity_tracking_mode: 'track_quantity',
        default_storage: '冷藏',
        default_expiry_mode: 'days',
        default_expiry_days: 3,
        default_low_stock_threshold: null,
        notes: '',
        image: null,
        created_at: '2026-03-01T00:00:00Z',
        updated_at: '2026-03-01T00:00:00Z',
      },
      inventoryItems: [{
        id: 'inventory-expired',
        family_id: 'family-1',
        ingredient_id: 'ingredient-milk',
        ingredient_name: '牛奶',
        quantity: 1,
        remaining_quantity: 1,
        unit: '袋',
        status: 'fresh',
        purchase_date: '2020-01-01',
        expiry_date: '2020-01-04',
        storage_location: '冷藏',
        notes: '',
        low_stock_threshold: 0,
        created_at: '2020-01-01T00:00:00Z',
        updated_at: '2020-01-01T00:00:00Z',
        row_version: 1,
      }],
      availableInventoryItems: [],
      inventoryState: null,
      alerts: [{
        id: 'alert-expired-milk',
        ingredientId: 'ingredient-milk',
        ingredientName: '牛奶',
        title: '牛奶需要处理',
        detail: '1 批已过期',
        tone: 'danger',
        kind: 'expiry',
        severity: 'expired',
        storageLocation: '冷藏',
      }],
      quantitySummaries: [{ unit: '袋', total: 1, label: '1袋' }],
      hasMultipleUnits: false,
      primaryStorage: '冷藏',
      storageLocations: ['冷藏'],
      recipeReferences: [],
      latestPurchaseDate: '2020-01-01',
      latestUpdatedAt: '2026-03-01T00:00:00Z',
      confirmationStatus: 'never_confirmed',
      confirmationLabel: '从未确认',
      confirmationTone: 'neutral',
      lastConfirmedAt: null,
    };

    act(() => {
      root.render(
        <IngredientDetailView
          activePanelBackLabel="返回档案"
          detailStorageLabel="冷藏"
          detailMetricItems={[]}
          selectedIngredient={selectedIngredient}
          recipes={[]}
          goBackToWorkspace={() => undefined}
          openInventoryOverlay={() => undefined}
          openConsumeOverlay={() => undefined}
          openShoppingOverlay={() => undefined}
          openEditView={() => undefined}
          renderIcon={() => null}
          formatExpiryRuleLabel={() => '买后 3 天到期'}
          formatLowStockRuleLabel={() => '未设置低库存提醒'}
        />
      );
    });

    const expiredBatchCard = container.querySelector('.inventory-card-rich.tone-expired');
    expect(expiredBatchCard?.textContent).toContain('已过期');
    expect(expiredBatchCard?.textContent).not.toContain('新鲜');
    expect(container.querySelector('.ingredient-detail-alert-banner.tone-danger')).not.toBeNull();
    expect(container.querySelector('.ingredient-detail-alert-pill.tone-danger')).not.toBeNull();
    expect(expiredBatchCard).not.toBeNull();
    expect(container.querySelector('.badge-tone-expired')).not.toBeNull();
  });

  it('triggers expiry handling from alert banner and expired batch card, and switches presence availability', async () => {
    const onHandleAlert = vi.fn();
    const onUpdatePresenceAvailability = vi.fn(async () => undefined);
    const presenceSummary: IngredientSummaryViewModel = {
      ingredient: {
        id: 'ingredient-salt',
        family_id: 'family-1',
        name: '生抽',
        category: '调味料',
        default_unit: '瓶',
        unit_conversions: [],
        quantity_tracking_mode: 'not_track_quantity',
        default_storage: '常温',
        default_expiry_mode: 'none',
        default_expiry_days: null,
        default_low_stock_threshold: null,
        notes: '',
        image: null,
        created_at: '2026-03-01T00:00:00Z',
        updated_at: '2026-03-01T00:00:00Z',
        row_version: 2,
      },
      inventoryItems: [{
        id: 'inventory-expired-salt',
        family_id: 'family-1',
        ingredient_id: 'ingredient-salt',
        ingredient_name: '生抽',
        quantity: 1,
        remaining_quantity: 1,
        unit: '瓶',
        status: 'fresh',
        purchase_date: '2020-01-01',
        expiry_date: '2020-01-04',
        storage_location: '常温',
        notes: '',
        low_stock_threshold: 0,
        created_at: '2020-01-01T00:00:00Z',
        updated_at: '2020-01-01T00:00:00Z',
        row_version: 1,
      }],
      availableInventoryItems: [],
      inventoryState: {
        id: 'state-1',
        family_id: 'family-1',
        ingredient_id: 'ingredient-salt',
        availability_level: 'sufficient',
        inventory_status: 'fresh',
        purchase_date: '2026-03-01',
        expiry_date: null,
        storage_location: '常温',
        notes: '',
        last_confirmed_at: null,
        last_confirmed_by: null,
        last_confirmation_source: null,
        expiry_alert_snoozed_until: null,
        expiry_reviewed_at: null,
        expiry_reviewed_by: null,
        created_at: '2026-03-01T00:00:00Z',
        updated_at: '2026-03-01T00:00:00Z',
        row_version: 1,
      },
      alerts: [{
        id: 'alert-expired-salt',
        ingredientId: 'ingredient-salt',
        ingredientName: '生抽',
        title: '生抽需要处理',
        detail: '1 批已过期',
        tone: 'danger',
        kind: 'expiry',
        severity: 'expired',
        storageLocation: '常温',
      }],
      quantitySummaries: [],
      hasMultipleUnits: false,
      primaryStorage: '常温',
      storageLocations: ['常温'],
      recipeReferences: [],
      latestPurchaseDate: '2026-03-01',
      latestUpdatedAt: '2026-03-01T00:00:00Z',
      confirmationStatus: 'never_confirmed',
      confirmationLabel: '从未确认',
      confirmationTone: 'neutral',
      lastConfirmedAt: null,
    };

    await act(async () => {
      root.render(
        <IngredientDetailView
          activePanelBackLabel="返回食材库"
          detailStorageLabel="常温"
          detailMetricItems={[]}
          selectedIngredient={presenceSummary}
          recipes={[]}
          inMobileDrawer
          goBackToWorkspace={() => undefined}
          openInventoryOverlay={() => undefined}
          openConsumeOverlay={() => undefined}
          openShoppingOverlay={() => undefined}
          openEditView={() => undefined}
          onHandleAlert={onHandleAlert}
          onUpdatePresenceAvailability={onUpdatePresenceAvailability}
          renderIcon={() => null}
          formatExpiryRuleLabel={() => '不设到期'}
          formatLowStockRuleLabel={() => '仅记有无'}
        />
      );
    });

    expect(container.querySelector('.ingredient-detail-back')).toBeNull();
    const bannerBtn = container.querySelector<HTMLButtonElement>('.ingredient-detail-alert-action');
    const batchBtn = container.querySelector<HTMLButtonElement>('.inventory-card-handle-expiry-btn');
    expect(bannerBtn).not.toBeNull();
    expect(batchBtn).not.toBeNull();

    await act(async () => {
      bannerBtn!.click();
      batchBtn!.click();
    });
    expect(onHandleAlert).toHaveBeenCalledTimes(2);
    expect(onHandleAlert).toHaveBeenCalledWith('ingredient-salt');

    const lowChip = Array.from(container.querySelectorAll<HTMLButtonElement>('.ingredient-detail-presence-switcher [role="radio"]'))
      .find((el) => el.textContent?.includes('少量'));
    expect(lowChip).toBeDefined();
    await act(async () => {
      lowChip!.click();
    });
    expect(onUpdatePresenceAvailability).toHaveBeenCalledWith('low');

    // Clicking the already-selected presence availability chip should not fire a duplicate write
    const sufficientChip = Array.from(container.querySelectorAll<HTMLButtonElement>('.ingredient-detail-presence-switcher [role="radio"]'))
      .find((el) => el.textContent?.includes('充足'));
    await act(async () => {
      sufficientChip!.click();
    });
    expect(onUpdatePresenceAvailability).toHaveBeenCalledTimes(1);
  });

  it('keeps unconfirmed presence switcher unselected and aligns batch expiry action with actionable status', async () => {
    const onHandleAlert = vi.fn();
    const today = new Date();
    const inThreeDays = new Date(today.getTime() + 3 * 24 * 60 * 60 * 1000).toISOString().slice(0, 10);
    const nextYear = new Date(today.getTime() + 365 * 24 * 60 * 60 * 1000).toISOString().slice(0, 10);
    const summary: IngredientSummaryViewModel = {
      ingredient: {
        id: 'ingredient-pepper',
        family_id: 'family-1',
        name: '黑胡椒',
        category: '调味料',
        default_unit: '瓶',
        unit_conversions: [],
        quantity_tracking_mode: 'not_track_quantity',
        default_storage: '常温',
        default_expiry_mode: 'none',
        default_expiry_days: null,
        default_low_stock_threshold: null,
        notes: '',
        image: null,
        created_at: '2026-03-01T00:00:00Z',
        updated_at: '2026-03-01T00:00:00Z',
        row_version: 1,
      },
      inventoryItems: [
        {
          id: 'inv-upcoming-fresh',
          family_id: 'family-1',
          ingredient_id: 'ingredient-pepper',
          ingredient_name: '黑胡椒',
          quantity: 1,
          remaining_quantity: 1,
          unit: '瓶',
          status: 'fresh',
          purchase_date: '2026-03-01',
          expiry_date: inThreeDays,
          storage_location: '常温',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-03-01T00:00:00Z',
          updated_at: '2026-03-01T00:00:00Z',
          row_version: 1,
        },
        {
          id: 'inv-snoozed-expiring',
          family_id: 'family-1',
          ingredient_id: 'ingredient-pepper',
          ingredient_name: '黑胡椒',
          quantity: 1,
          remaining_quantity: 1,
          unit: '瓶',
          status: 'expiring',
          purchase_date: '2026-03-01',
          expiry_date: inThreeDays,
          expiry_alert_snoozed_until: nextYear,
          storage_location: '常温',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-03-01T00:00:00Z',
          updated_at: '2026-03-01T00:00:00Z',
          row_version: 1,
        },
      ],
      availableInventoryItems: [],
      inventoryState: null,
      alerts: [],
      quantitySummaries: [],
      hasMultipleUnits: false,
      primaryStorage: '常温',
      storageLocations: ['常温'],
      recipeReferences: [],
      latestPurchaseDate: null,
      latestUpdatedAt: '2026-03-01T00:00:00Z',
      confirmationStatus: 'never_confirmed',
      confirmationLabel: '从未确认',
      confirmationTone: 'neutral',
      lastConfirmedAt: null,
    };

    await act(async () => {
      root.render(
        <IngredientDetailView
          activePanelBackLabel="返回食材库"
          detailStorageLabel="常温"
          detailMetricItems={[]}
          selectedIngredient={summary}
          recipes={[]}
          goBackToWorkspace={() => undefined}
          openInventoryOverlay={() => undefined}
          openConsumeOverlay={() => undefined}
          openShoppingOverlay={() => undefined}
          openEditView={() => undefined}
          onHandleAlert={onHandleAlert}
          onUpdatePresenceAvailability={vi.fn(async () => undefined)}
          renderIcon={() => null}
          formatExpiryRuleLabel={() => '不设到期'}
          formatLowStockRuleLabel={() => '仅记有无'}
        />
      );
    });

    // Unconfirmed state must not highlight 用完
    const checkedRadios = container.querySelectorAll('.ingredient-detail-presence-switcher [role="radio"][aria-checked="true"]');
    expect(checkedRadios.length).toBe(0);

    // Only the non-snoozed upcoming batch shows 处理到期批次 (not the snoozed one)
    const expiryBtns = container.querySelectorAll('.inventory-card-handle-expiry-btn');
    expect(expiryBtns.length).toBe(1);
  });

  it('renders desktop hero spotlight, recipe ingredient usage, and mobile drawer sticky footer without duplicating notes', async () => {
    const { IngredientWorkspaceMobileDetailPopover } = await import('./IngredientWorkspaceMobileDetailPopover');
    const summary: IngredientSummaryViewModel = {
      ingredient: {
        id: 'ing-orleans',
        family_id: 'family-1',
        name: '奥尔良腌料',
        category: '调料',
        default_unit: '袋',
        unit_conversions: [],
        quantity_tracking_mode: 'not_track_quantity',
        default_storage: '常温',
        default_expiry_mode: 'none',
        default_expiry_days: null,
        default_low_stock_threshold: null,
        notes: '家用任意品牌均可',
        image: null,
        created_at: '2026-12-01T00:00:00Z',
        updated_at: '2026-12-16T00:00:00Z',
        row_version: 1,
      },
      inventoryItems: [],
      availableInventoryItems: [],
      inventoryState: null,
      alerts: [],
      quantitySummaries: [],
      hasMultipleUnits: false,
      primaryStorage: '常温',
      storageLocations: ['常温'],
      recipeReferences: [{ id: 'rec-wings', title: '空气炸锅奥尔良烤鸡翅' }],
      latestPurchaseDate: null,
      latestUpdatedAt: '2026-12-16T00:00:00Z',
      confirmationStatus: 'never_confirmed',
      confirmationLabel: '从未确认',
      confirmationTone: 'neutral',
      lastConfirmedAt: null,
    };
    const recipes = [
      {
        id: 'rec-wings',
        family_id: 'family-1',
        title: '空气炸锅奥尔良烤鸡翅',
        servings: 2,
        prep_minutes: 25,
        difficulty: 'easy' as const,
        ingredient_items: [
          { id: 'ri-1', ingredient_id: 'ing-orleans', ingredient_name: '奥尔良腌料', quantity: 35, unit: 'g', note: '' },
        ],
        steps: [],
        tips: '',
        images: [],
        cook_logs: [],
        row_version: 1,
        created_at: '2026-12-01T00:00:00Z',
        updated_at: '2026-12-01T00:00:00Z',
      },
    ];
    const baseProps = {
      activePanelBackLabel: '返回食材库',
      detailStorageLabel: '常温',
      detailMetricItems: [],
      selectedIngredient: summary,
      recipes,
      goBackToWorkspace: () => undefined,
      openInventoryOverlay: () => undefined,
      openConsumeOverlay: () => undefined,
      openShoppingOverlay: () => undefined,
      openEditView: () => undefined,
      onUpdatePresenceAvailability: vi.fn(async () => undefined),
      renderIcon: () => null,
      formatExpiryRuleLabel: () => '默认不设置到期日',
      formatLowStockRuleLabel: () => '未开启',
    };

    act(() => {
      root.render(<IngredientDetailView {...baseProps} />);
    });
    expect(container.querySelector('.ingd-spotlight-value.tone-neutral')?.textContent).toBe('未确认');
    expect(container.querySelector('.ingd-recipe-amount')?.textContent).toBe('用料 35 g');
    expect(container.textContent).toContain('25 分钟 · 2 人份');

    act(() => {
      root.render(
        <IngredientWorkspaceMobileDetailPopover
          detailViewProps={baseProps}
          onClose={() => undefined}
        />,
      );
    });
    const drawer = document.body.querySelector('.ingredient-detail-drawer');
    expect(drawer).not.toBeNull();
    // Notes should appear exactly once (inside the snapshot card, not duplicated in drawer header)
    expect((drawer?.textContent?.match(/家用任意品牌均可/g) ?? []).length).toBe(1);
    const footerBtns = drawer?.querySelectorAll('.ingd-mobile-footer > button');
    expect(footerBtns?.length).toBe(2);
    expect(footerBtns?.[0]?.textContent).toContain('加入采购');
    expect(footerBtns?.[1]?.textContent).toContain('更新库存');
  });
});
