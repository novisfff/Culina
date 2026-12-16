import { act, fireEvent, render, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import type { Ingredient, InventoryItem } from '../../api/types';
import { IngredientWorkspace } from './IngredientWorkspace';
import { buildIngredientWorkspaceViewModel } from './IngredientWorkspaceViewModel';

function makeIngredient(overrides: Partial<Ingredient> & Pick<Ingredient, 'id' | 'name'>): Ingredient {
  return {
    family_id: 'family-1',
    category: '肉蛋',
    default_unit: '克',
    unit_conversions: [{ unit: '只', ratio_to_default: 1000 }],
    quantity_tracking_mode: 'track_quantity',
    default_storage: '冷藏',
    default_expiry_mode: 'days',
    default_expiry_days: 2,
    default_low_stock_threshold: null,
    notes: '',
    image: null,
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
    row_version: 1,
    ...overrides,
  };
}

function makeInventoryItem(overrides: Partial<InventoryItem> & Pick<InventoryItem, 'id' | 'ingredient_id' | 'ingredient_name'>): InventoryItem {
  return {
    family_id: 'family-1',
    quantity: 1000,
    consumed_quantity: 0,
    disposed_quantity: 0,
    remaining_quantity: 1000,
    unit: '克',
    entered_quantity: 1,
    entered_unit: '只',
    status: 'fresh',
    purchase_date: '2026-12-01',
    expiry_date: '2099-12-03',
    storage_location: '冷藏',
    notes: '',
    low_stock_threshold: 0,
    created_at: '2026-12-01T01:00:00Z',
    updated_at: '2026-12-01T01:00:00Z',
    row_version: 1,
    ...overrides,
  };
}

function makeWorkspaceProps(args: { ingredients: Ingredient[]; inventoryItems: InventoryItem[] }) {
  return {
    ingredients: args.ingredients,
    foods: [],
    inventoryItems: args.inventoryItems,
    inventoryStates: [],
    recipes: [],
    shoppingItems: [],
    createIngredient: vi.fn(),
    updateIngredient: vi.fn(),
    createInventory: vi.fn(),
    upsertInventoryState: vi.fn(),
    consumeInventory: vi.fn(),
    disposeExpiredInventory: vi.fn(),
    snoozeInventoryExpiryAlerts: vi.fn(),
    correctInventoryExpiryDate: vi.fn(),
    createShoppingItem: vi.fn(),
    updateShoppingItem: vi.fn(),
    deleteShoppingItem: vi.fn(),
  };
}

describe('Ingredient workspace view model', () => {
  it('returns an empty safe projection when selected id is absent', () => {
    const model = buildIngredientWorkspaceViewModel({ ingredients: [], inventoryItems: [], inventoryStates: [], shoppingItems: [], recipes: [], foods: [], referenceDate: '2026-08-28' });
    expect(model.selected).toBeNull();
    expect(model.storageGroups).toEqual([]);
  });
});

describe('IngredientWorkspace search isolation and reload stability', () => {
  beforeEach(() => {
    window.localStorage.clear();
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    vi.spyOn(api, 'getInventoryOverview').mockResolvedValue({
      scope: 'all',
      query: '',
      summary: {
        total_count: 0,
        ingredient_count: 0,
        food_count: 0,
        alert_count: 0,
        expiring_count: 0,
        empty_count: 0,
      },
      items: [],
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    window.localStorage.clear();
  });

  it('keeps newly registered batches on detail refresh even when legacy localStorage holds stale search text', async () => {
    const chicken = makeIngredient({ id: 'ing-chicken', name: '三黄鸡' });
    const milk = makeIngredient({ id: 'ing-milk', name: '牛奶', default_unit: '盒', unit_conversions: [] });
    const chickenBatch = makeInventoryItem({
      id: 'inv-chicken-1',
      ingredient_id: chicken.id,
      ingredient_name: chicken.name,
    });
    const milkBatch = makeInventoryItem({
      id: 'inv-milk-1',
      ingredient_id: milk.id,
      ingredient_name: milk.name,
      quantity: 2,
      remaining_quantity: 2,
      unit: '盒',
      entered_quantity: 2,
      entered_unit: '盒',
    });

    window.localStorage.setItem(
      'culina-ingredient-workspace-state-v1',
      JSON.stringify({
        workspaceView: 'detail',
        activePanel: 'catalog',
        selectedIngredientId: chicken.id,
        inventorySearch: '牛奶',
        catalogSearch: '牛奶',
      }),
    );

    const getInventorySpy = vi.spyOn(api, 'getInventory').mockResolvedValue([milkBatch]);
    const getIngredientsSpy = vi.spyOn(api, 'getIngredients').mockResolvedValue([milk]);
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    const view = render(
      <QueryClientProvider client={queryClient}>
        <IngredientWorkspace {...makeWorkspaceProps({ ingredients: [chicken, milk], inventoryItems: [chickenBatch, milkBatch] })} />
      </QueryClientProvider>,
    );

    await act(async () => {
      await new Promise((resolve) => window.setTimeout(resolve, 400));
    });

    expect(getInventorySpy).not.toHaveBeenCalled();
    expect(getIngredientsSpy).not.toHaveBeenCalled();
    expect(view.container.textContent).toContain('三黄鸡');
    expect(view.container.textContent).toContain('共 1 批库存（1 批可用）');
    expect(view.container.textContent).toContain('剩余 1000 克');
    expect(view.container.textContent).toContain('加入时 1 只');
  });

  it('does not strip another ingredient batches in detail view after an in-session inventory search resolves', async () => {
    const chicken = makeIngredient({ id: 'ing-chicken', name: '三黄鸡' });
    const milk = makeIngredient({ id: 'ing-milk', name: '牛奶', default_unit: '盒', unit_conversions: [] });
    const chickenBatch = makeInventoryItem({
      id: 'inv-chicken-1',
      ingredient_id: chicken.id,
      ingredient_name: chicken.name,
    });
    const milkBatch = makeInventoryItem({
      id: 'inv-milk-1',
      ingredient_id: milk.id,
      ingredient_name: milk.name,
      quantity: 2,
      remaining_quantity: 2,
      unit: '盒',
      entered_quantity: 2,
      entered_unit: '盒',
    });

    window.localStorage.setItem(
      'culina-ingredient-workspace-state-v1',
      JSON.stringify({
        workspaceView: 'hub',
        activePanel: 'inventory',
        selectedIngredientId: chicken.id,
      }),
    );

    let resolveInventorySearch!: (items: InventoryItem[]) => void;
    const getInventorySpy = vi.spyOn(api, 'getInventory').mockImplementation(
      () => new Promise<InventoryItem[]>((resolve) => {
        resolveInventorySearch = resolve;
      }),
    );
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    const view = render(
      <QueryClientProvider client={queryClient}>
        <IngredientWorkspace {...makeWorkspaceProps({ ingredients: [chicken, milk], inventoryItems: [chickenBatch, milkBatch] })} />
      </QueryClientProvider>,
    );

    // Search for 牛奶 in the desktop inventory panel, then open 三黄鸡 detail before the remote search settles.
    const searchInput = view.container.querySelector(
      '.ingredients-inventory-search-input-shell input',
    ) as HTMLInputElement | null;
    expect(searchInput).not.toBeNull();
    fireEvent.change(searchInput!, { target: { value: '牛奶' } });

    await waitFor(() => {
      expect(getInventorySpy).toHaveBeenCalledWith({ q: '牛奶' });
    });

    const catalogTabButton = Array.from(
      view.container.querySelectorAll('.ingredients-panel-subnav-row button'),
    ).find((button) => button.textContent?.includes('食材库'));
    expect(catalogTabButton).toBeDefined();
    fireEvent.click(catalogTabButton!);
    expect(view.container.textContent).toContain('三黄鸡');

    // Open 三黄鸡 full detail while the slow remote inventory search is still pending.
    fireEvent.click(view.getByLabelText('查看 三黄鸡 详情'));

    expect(view.container.textContent).toContain('共 1 批库存（1 批可用）');
    expect(view.container.textContent).toContain('剩余 1000 克');

    // Now the delayed remote inventory search returns ONLY milk's batch.
    await act(async () => {
      resolveInventorySearch([milkBatch]);
      await Promise.resolve();
    });

    // Canonical workspace data must remain intact: 三黄鸡 still shows its 1000 克 batch.
    expect(view.container.textContent).toContain('三黄鸡');
    expect(view.container.textContent).toContain('共 1 批库存（1 批可用）');
    expect(view.container.textContent).toContain('剩余 1000 克');
    expect(view.container.textContent).toContain('加入时 1 只');
  });

  it('stops the search spinner and exposes retryable alert when catalog search fails', async () => {
    const chicken = makeIngredient({ id: 'ing-chicken', name: '三黄鸡' });
    vi.spyOn(api, 'getIngredients').mockRejectedValue(new Error('network error'));
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    const view = render(
      <QueryClientProvider client={queryClient}>
        <IngredientWorkspace {...makeWorkspaceProps({ ingredients: [chicken], inventoryItems: [] })} />
      </QueryClientProvider>,
    );

    const searchInput = view.container.querySelector('.ingredients-catalog-search-input-shell input') as HTMLInputElement;
    fireEvent.change(searchInput, { target: { value: '番茄' } });

    await waitFor(() => {
      expect(view.container.textContent).toContain('搜索食材失败');
    });
    expect(view.container.querySelector('.ingredients-catalog-search-input-shell .ui-search-spinner')).toBeNull();
    // Local fallback filter must apply the typed keyword instead of showing unfiltered results
    expect(view.container.querySelector('.ingredient-work-card')).toBeNull();
  });

  it('opens desktop quick restock picker cleanly and sends null metadata when marking presence item absent', async () => {
    const salt = makeIngredient({
      id: 'ing-salt',
      name: '海盐',
      category: '调味',
      default_unit: '袋',
      quantity_tracking_mode: 'not_track_quantity',
      default_storage: '常温',
      unit_conversions: [],
      row_version: 2,
    });
    const upsertInventoryState = vi.fn().mockResolvedValue({ id: 'state-salt', row_version: 2 });
    const setInventoryStateAbsent = vi.fn().mockResolvedValue({ id: 'state-salt', row_version: 2 });
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    window.localStorage.setItem(
      'culina-ingredient-workspace-state-v1',
      JSON.stringify({
        workspaceView: 'hub',
        activePanel: 'inventory',
        selectedIngredientId: salt.id,
      }),
    );

    const view = render(
      <QueryClientProvider client={queryClient}>
        <IngredientWorkspace
          {...makeWorkspaceProps({
            ingredients: [salt],
            inventoryItems: [],
          })}
          inventoryStates={[
            {
              id: 'state-salt',
              family_id: 'family-1',
              ingredient_id: salt.id,
              availability_level: 'sufficient',
              inventory_status: 'fresh',
              purchase_date: '2026-01-01',
              expiry_date: '2026-01-10',
              storage_location: '常温',
              notes: '厨房柜子',
              expiry_alert_snoozed_until: null,
              expiry_reviewed_at: null,
              expiry_reviewed_by: null,
              last_confirmed_at: null,
              last_confirmed_by: null,
              last_confirmation_source: null,
              created_at: '2026-01-01T00:00:00Z',
              updated_at: '2026-01-01T00:00:00Z',
              row_version: 1,
            },
          ]}
          upsertInventoryState={upsertInventoryState}
          setInventoryStateAbsent={setInventoryStateAbsent}
        />
      </QueryClientProvider>,
    );

    // 1. Desktop 快速加入库存 must open ingredient picker (not broken by MouseEvent arg)
    const quickRestockBtn = Array.from(view.container.querySelectorAll<HTMLButtonElement>('button')).find((b) =>
      b.textContent?.trim() === '快速加入库存',
    );
    expect(quickRestockBtn).toBeDefined();
    fireEvent.click(quickRestockBtn!);
    expect(document.body.textContent).toContain('最近常补');
    fireEvent.keyDown(document, { key: 'Escape' });

    // 2. Open 海盐 detail and mark 用完 -> must clear purchase_date, expiry_date, storage_location to null
    const catalogTab = Array.from(view.container.querySelectorAll<HTMLButtonElement>('.ingredients-panel-subnav-row button')).find((b) =>
      b.textContent?.includes('食材库'),
    );
    fireEvent.click(catalogTab!);
    fireEvent.click(view.getByLabelText('查看 海盐 详情'));

    const absentChip = Array.from(view.container.querySelectorAll<HTMLButtonElement>('.ingredient-detail-presence-switcher [role="radio"]')).find((b) =>
      b.textContent?.includes('用完'),
    );
    expect(absentChip).toBeDefined();
    await act(async () => {
      absentChip!.click();
    });
    expect(upsertInventoryState).toHaveBeenCalledWith(
      'ing-salt',
      expect.objectContaining({
        availability_level: 'absent',
        purchase_date: null,
        expiry_date: null,
        storage_location: null,
      }),
    );

    // 3. Handle presence-only expiry alert -> must route to setInventoryStateAbsent, NOT disposeExpiredInventory
    const handleAlertBtn = view.container.querySelector<HTMLButtonElement>('.ingredient-detail-alert-action');
    expect(handleAlertBtn).not.toBeNull();
    fireEvent.click(handleAlertBtn!);
    const confirmAbsentStepBtn = document.body.querySelector<HTMLButtonElement>('.ui-form-actions-primary');
    expect(confirmAbsentStepBtn?.textContent).toContain('确认没有库存');
    fireEvent.click(confirmAbsentStepBtn!);
    const finalConfirmBtn = document.body.querySelector<HTMLButtonElement>('.ui-form-actions-primary');
    expect(finalConfirmBtn?.textContent).toContain('确认没有库存');
    await act(async () => {
      finalConfirmBtn!.click();
    });
    expect(setInventoryStateAbsent).toHaveBeenCalledWith('ing-salt', {
      state_id: 'state-salt',
      expected_row_version: 1,
    });
  });

  it('renders single mobile tree with vertical inventory list and shopping delete ConfirmDialog', async () => {
    const chicken = makeIngredient({ id: 'ing-chicken', name: '三黄鸡' });
    const baseProps = makeWorkspaceProps({ ingredients: [chicken], inventoryItems: [] });
    const deleteShoppingItem = vi.fn().mockResolvedValue(undefined);
    const updateShoppingItem = vi.fn().mockResolvedValue({ id: 's-1', done: true });
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    const view = render(
      <QueryClientProvider client={queryClient}>
        <IngredientWorkspace
          {...baseProps}
          isPhoneViewport={true}
          shoppingItems={[
            {
              id: 's-1',
              family_id: 'family-1',
              title: '鸡蛋',
              quantity: 6,
              unit: '个',
              done: false,
              reason: '快吃完了',
              ingredient_id: null,
              food_id: null,
              quantity_mode: 'exact',
              display_label: null,
              created_at: '2026-12-01T00:00:00Z',
              updated_at: '2026-12-01T00:00:00Z',
              row_version: 3,
            } as never,
            {
              id: 's-2',
              family_id: 'family-1',
              title: '鲜奶',
              quantity: 1,
              unit: '盒',
              done: true,
              reason: '补货',
              ingredient_id: null,
              food_id: null,
              quantity_mode: 'exact',
              display_label: null,
              created_at: '2026-12-01T00:00:00Z',
              updated_at: '2026-12-01T00:00:00Z',
              row_version: 2,
            } as never,
          ]}
          updateShoppingItem={updateShoppingItem}
          deleteShoppingItem={deleteShoppingItem}
        />
      </QueryClientProvider>,
    );

    // Single-tree mobile rendering: desktop view is not mounted at all
    expect(view.container.querySelector('.ingredients-desktop-view')).toBeNull();
    // Vertical library list instead of horizontal scroller on default 家里库存 tab
    expect(view.container.querySelector('.mobile-ingredient-library-list')).not.toBeNull();
    expect(view.container.querySelector('.mobile-ingredient-library-scroller')).toBeNull();
    expect(view.container.querySelector('#mobile-ingredient-shopping')).toBeNull();

    // Tapping top 待买 metric card switches directly to the dedicated 待买清单 tab
    const shoppingMetricBtn = view.container.querySelector<HTMLButtonElement>('.mobile-ingredient-metrics .metric-btn.tone-shopping');
    expect(shoppingMetricBtn).not.toBeNull();
    fireEvent.click(shoppingMetricBtn!);

    expect(view.container.querySelector('#mobile-ingredient-shopping')).not.toBeNull();
    expect(view.container.querySelector('#mobile-ingredient-tab-shopping')?.getAttribute('aria-selected')).toBe('true');

    // Collapsible completed shopping history
    const historyToggle = view.container.querySelector<HTMLButtonElement>('.mobile-ingredient-shopping-history-toggle');
    expect(historyToggle?.textContent).toContain('已购买记录（1 项）');

    // Open mobile shopping drawer via trigger button (not nested interactive article)
    const trigger = view.container.querySelector<HTMLButtonElement>('.mobile-ingredient-shopping-card-trigger');
    expect(trigger).not.toBeNull();
    fireEvent.click(trigger!);

    // Level-1 mobile shopping drawer has no raw danger button; delete lives one level deeper inside Edit
    expect(view.container.querySelector('.mobile-ingredient-shopping-drawer-actions button.danger')).toBeNull();
    const editBtn = Array.from(view.container.querySelectorAll<HTMLButtonElement>('.mobile-ingredient-shopping-drawer-actions button')).find((b) =>
      b.textContent?.trim() === '修改',
    );
    expect(editBtn).toBeDefined();
    fireEvent.click(editBtn!);

    const deleteTrigger = Array.from(document.body.querySelectorAll<HTMLButtonElement>('button')).find((b) =>
      b.textContent?.trim() === '删除采购项',
    );
    expect(deleteTrigger).toBeDefined();
    fireEvent.click(deleteTrigger!);

    // ConfirmDialog appears instead of immediate delete
    expect(deleteShoppingItem).not.toHaveBeenCalled();
    expect(document.body.textContent).toContain('确认删除采购项');
    const confirmDeleteBtn = Array.from(document.body.querySelectorAll<HTMLButtonElement>('button')).find((b) =>
      b.textContent?.trim() === '确认删除',
    );
    expect(confirmDeleteBtn).toBeDefined();
    await act(async () => {
      confirmDeleteBtn!.click();
    });
    expect(deleteShoppingItem).toHaveBeenCalledWith('s-1', 3);
  });

  it('shows done shopping total badge and load-more control on desktop and mobile', async () => {
    const doneItem = {
      id: 's-done-1',
      family_id: 'family-1',
      title: '鲜奶',
      quantity: 1,
      unit: '盒',
      done: true,
      reason: '补货',
      ingredient_id: null,
      food_id: null,
      quantity_mode: 'exact',
      display_label: null,
      created_at: '2026-12-01T00:00:00Z',
      updated_at: '2026-12-01T00:00:00Z',
      row_version: 2,
    } as never;

    const onLoadMoreDesktop = vi.fn();
    const queryClientDesktop = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const desktopView = render(
      <QueryClientProvider client={queryClientDesktop}>
        <IngredientWorkspace
          {...makeWorkspaceProps({ ingredients: [], inventoryItems: [] })}
          isPhoneViewport={false}
          shoppingItems={[doneItem]}
          doneShoppingTotalCount={88}
          hasMoreDoneShopping={true}
          onLoadMoreDoneShopping={onLoadMoreDesktop}
        />
      </QueryClientProvider>,
    );

    const shoppingTabBtn = Array.from(desktopView.container.querySelectorAll<HTMLButtonElement>('button')).find((b) =>
      b.textContent?.trim() === '采购',
    );
    expect(shoppingTabBtn).toBeDefined();
    fireEvent.click(shoppingTabBtn!);
    expect(desktopView.container.textContent).toContain('88 项');
    const toggleDesktopBtn = Array.from(desktopView.container.querySelectorAll<HTMLButtonElement>('button')).find((b) =>
      b.textContent?.includes('查看已购买'),
    );
    expect(toggleDesktopBtn).toBeDefined();
    fireEvent.click(toggleDesktopBtn!);
    const loadMoreDesktopBtn = Array.from(desktopView.container.querySelectorAll<HTMLButtonElement>('button')).find((b) =>
      b.textContent?.trim() === '加载更多已完成采购',
    );
    expect(loadMoreDesktopBtn).toBeDefined();
    fireEvent.click(loadMoreDesktopBtn!);
    expect(onLoadMoreDesktop).toHaveBeenCalledTimes(1);
    desktopView.unmount();

    const onLoadMoreMobile = vi.fn();
    const queryClientMobile = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const mobileView = render(
      <QueryClientProvider client={queryClientMobile}>
        <IngredientWorkspace
          {...makeWorkspaceProps({ ingredients: [], inventoryItems: [] })}
          isPhoneViewport={true}
          shoppingItems={[doneItem]}
          doneShoppingTotalCount={88}
          hasMoreDoneShopping={true}
          onLoadMoreDoneShopping={onLoadMoreMobile}
        />
      </QueryClientProvider>,
    );

    const mobileShoppingTab = mobileView.container.querySelector<HTMLButtonElement>('#mobile-ingredient-tab-shopping');
    expect(mobileShoppingTab).not.toBeNull();
    fireEvent.click(mobileShoppingTab!);

    const historyToggle = mobileView.container.querySelector<HTMLButtonElement>('.mobile-ingredient-shopping-history-toggle');
    expect(historyToggle?.textContent).toContain('已购买记录（88 项）');
    fireEvent.click(historyToggle!);
    const loadMoreMobileBtn = Array.from(mobileView.container.querySelectorAll<HTMLButtonElement>('button')).find((b) =>
      b.textContent?.trim() === '加载更多已完成采购',
    );
    expect(loadMoreMobileBtn).toBeDefined();
    fireEvent.click(loadMoreMobileBtn!);
    expect(onLoadMoreMobile).toHaveBeenCalledTimes(1);
  });

  it('supports mobile shopping search, group filtering, empty state, and two-way tab switching', () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = render(
      <QueryClientProvider client={queryClient}>
        <IngredientWorkspace
          {...makeWorkspaceProps({
            ingredients: [
              {
                id: 'ing-chicken',
                family_id: 'family-1',
                name: '鸡翅中',
                category: '肉禽',
                default_storage: '冷冻',
                default_unit: 'g',
                min_stock: 500,
                shelf_life_days: 30,
                notes: '',
                archived_at: null,
                created_at: '2026-12-01T00:00:00Z',
                updated_at: '2026-12-01T00:00:00Z',
                row_version: 1,
              } as never,
              {
                id: 'ing-oyster',
                family_id: 'family-1',
                name: '蚝油',
                category: '调料',
                default_storage: '常温',
                default_unit: '瓶',
                min_stock: 1,
                shelf_life_days: 180,
                notes: '',
                archived_at: null,
                created_at: '2026-12-01T00:00:00Z',
                updated_at: '2026-12-01T00:00:00Z',
                row_version: 1,
              } as never,
            ],
            inventoryItems: [],
          })}
          isPhoneViewport={true}
          shoppingItems={[
            {
              id: 's-chicken',
              family_id: 'family-1',
              title: '鸡翅中',
              quantity: 500,
              unit: 'g',
              done: false,
              reason: '干煎鸡翅需要',
              ingredient_id: 'ing-chicken',
              food_id: null,
              quantity_mode: 'exact',
              display_label: null,
              created_at: '2026-12-01T00:00:00Z',
              updated_at: '2026-12-01T00:00:00Z',
              row_version: 1,
            } as never,
            {
              id: 's-oyster',
              family_id: 'family-1',
              title: '蚝油',
              quantity: 1,
              unit: '瓶',
              done: false,
              reason: '常备调料补货',
              ingredient_id: 'ing-oyster',
              food_id: null,
              quantity_mode: 'exact',
              display_label: null,
              created_at: '2026-12-01T00:00:00Z',
              updated_at: '2026-12-01T00:00:00Z',
              row_version: 1,
            } as never,
          ]}
        />
      </QueryClientProvider>,
    );

    const shoppingTab = view.container.querySelector<HTMLButtonElement>('#mobile-ingredient-tab-shopping')!;
    const inventoryTab = view.container.querySelector<HTMLButtonElement>('#mobile-ingredient-tab-inventory')!;
    fireEvent.click(shoppingTab);

    expect(view.container.querySelector('.mobile-shopping-hero-card')?.textContent).toContain('共 2 项待买');
    expect(view.container.textContent).toContain('鸡翅中');
    expect(view.container.textContent).toContain('蚝油');

    // Filter to 调料常备
    const seasoningFilterBtn = Array.from(view.container.querySelectorAll<HTMLButtonElement>('.mobile-shopping-filter-pill')).find((b) =>
      b.textContent?.includes('调料常备'),
    );
    expect(seasoningFilterBtn).toBeDefined();
    fireEvent.click(seasoningFilterBtn!);
    expect(view.container.textContent).toContain('蚝油');
    expect(view.container.textContent).not.toContain('鸡翅中');

    // Search within 待买清单
    fireEvent.click(seasoningFilterBtn!);
    const searchInput = view.container.querySelector<HTMLInputElement>('#mobile-shopping-search')!;
    fireEvent.change(searchInput, { target: { value: '干煎鸡翅' } });
    expect(view.container.textContent).toContain('鸡翅中');
    expect(view.container.textContent).not.toContain('蚝油');

    // Switch back to 家里库存
    fireEvent.click(inventoryTab);
    expect(inventoryTab.getAttribute('aria-selected')).toBe('true');
    expect(view.container.querySelector('.mobile-ingredient-library-list')).not.toBeNull();
    view.unmount();

    // Empty shopping list renders calm empty card without duplicate hero banner
    const emptyClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const emptyView = render(
      <QueryClientProvider client={emptyClient}>
        <IngredientWorkspace
          {...makeWorkspaceProps({ ingredients: [], inventoryItems: [] })}
          isPhoneViewport={true}
          shoppingItems={[]}
        />
      </QueryClientProvider>,
    );
    fireEvent.click(emptyView.container.querySelector<HTMLButtonElement>('#mobile-ingredient-tab-shopping')!);
    expect(emptyView.container.querySelector('.mobile-shopping-hero-card')).toBeNull();
    expect(emptyView.container.querySelector('.mobile-shopping-empty-card')?.textContent).toContain('当前没有待买内容');
    const goInventoryBtn = Array.from(emptyView.container.querySelectorAll<HTMLButtonElement>('.mobile-shopping-empty-actions button')).find((b) =>
      b.textContent?.trim() === '去看家里库存',
    );
    expect(goInventoryBtn).toBeDefined();
    fireEvent.click(goInventoryBtn!);
    expect(emptyView.container.querySelector('#mobile-ingredient-tab-inventory')?.getAttribute('aria-selected')).toBe('true');
  });

  it('scrolls down to the mobile inventory list when tapping stocked or alert summary metrics', () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const scrollIntoView = vi.fn();
    const originalScrollIntoView = Element.prototype.scrollIntoView;
    const rafSpy = vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb) => {
      cb(0);
      return 1;
    });
    Object.defineProperty(Element.prototype, 'scrollIntoView', {
      configurable: true,
      value: scrollIntoView,
    });

    try {
      const view = render(
        <QueryClientProvider client={queryClient}>
          <IngredientWorkspace
            {...makeWorkspaceProps({
              ingredients: [
                {
                  id: 'ing-1',
                  family_id: 'family-1',
                  name: '番茄',
                  category: '蔬菜',
                  default_storage: '冷藏',
                  default_unit: '个',
                  tracking_mode: 'quantity',
                  low_stock_threshold: 2,
                  image: null,
                  is_archived: false,
                  row_version: 1,
                } as never,
              ],
              inventoryItems: [
                {
                  id: 'inv-1',
                  family_id: 'family-1',
                  ingredient_id: 'ing-1',
                  quantity: 1,
                  unit: '个',
                  storage_location: '冷藏',
                  expiry_date: '2026-07-01',
                  status: 'available',
                  row_version: 1,
                } as never,
              ],
            })}
            isPhoneViewport={true}
          />
        </QueryClientProvider>,
      );

      const stockedBtn = view.container.querySelector<HTMLButtonElement>('.mobile-ingredient-metrics .metric-btn.tone-stocked');
      const alertBtn = view.container.querySelector<HTMLButtonElement>('.mobile-ingredient-metrics .metric-btn.tone-alert');
      expect(stockedBtn).not.toBeNull();
      expect(alertBtn).not.toBeNull();

      fireEvent.click(stockedBtn!);
      expect(scrollIntoView).toHaveBeenCalledTimes(1);
      expect(scrollIntoView.mock.instances[0]).toBe(view.container.querySelector('#mobile-ingredient-inventory-filter'));
      expect(scrollIntoView).toHaveBeenLastCalledWith({ block: 'start', behavior: 'smooth' });

      fireEvent.click(alertBtn!);
      expect(scrollIntoView).toHaveBeenCalledTimes(2);
      expect(scrollIntoView.mock.instances[1]).toBe(view.container.querySelector('#mobile-ingredient-library'));
      expect(scrollIntoView).toHaveBeenLastCalledWith({ block: 'start', behavior: 'smooth' });

      const coldStorageBtn = Array.from(
        view.container.querySelectorAll<HTMLButtonElement>('.mobile-ingredient-storage-row button'),
      ).find((button) => button.textContent?.includes('冷藏'));
      expect(coldStorageBtn).toBeDefined();

      fireEvent.click(coldStorageBtn!);
      expect(scrollIntoView).toHaveBeenCalledTimes(3);
      expect(scrollIntoView.mock.instances[2]).toBe(view.container.querySelector('#mobile-ingredient-library'));
      expect(scrollIntoView).toHaveBeenLastCalledWith({ block: 'start', behavior: 'smooth' });

      // Tapping the already-active storage tile deselects it without scrolling away.
      fireEvent.click(coldStorageBtn!);
      expect(scrollIntoView).toHaveBeenCalledTimes(3);
    } finally {
      rafSpy.mockRestore();
      if (originalScrollIntoView === undefined) {
        delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
      } else {
        Object.defineProperty(Element.prototype, 'scrollIntoView', {
          configurable: true,
          value: originalScrollIntoView,
        });
      }
    }
  });
});
