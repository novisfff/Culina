// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Ingredient, InventoryItem, InventoryOverviewItem } from '../../api/types';
import { IngredientInventoryCard } from './IngredientInventoryCard';
import { IngredientStorageOverviewCard } from './IngredientStorageOverviewCard';
import { IngredientWorkspaceIcon } from './IngredientWorkspaceIcon';
import {
  IngredientInventoryPanel,
  IngredientInventoryPanelContextProvider,
} from './IngredientWorkspacePanels';
import { buildIngredientInventoryViewModel } from './IngredientWorkspaceViewModel';
import type { InventoryEntryFilter, UnifiedInventoryQuickFilter } from './inventoryOverviewModel';
import type { InventoryStorageFocus, InventorySortMode } from './ingredientWorkspaceForms';
import { buildIngredientSummaries } from './workspaceModel';
import type { InventoryViewMode } from './workspaceTypes';

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date('2026-12-17T09:00:00Z'));
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

function makeIngredient(overrides: Partial<Ingredient> & { id: string; name: string }): Ingredient {
  return {
    family_id: 'family-1',
    category: '蔬菜',
    default_unit: '个',
    unit_conversions: [],
    default_storage: '冷藏',
    quantity_tracking_mode: 'track_quantity',
    default_expiry_mode: 'days',
    default_expiry_days: 7,
    default_low_stock_threshold: null,
    notes: '',
    image: null,
    created_at: '2026-12-01T08:00:00Z',
    updated_at: '2026-12-10T08:00:00Z',
    row_version: 1,
    archived_at: null,
    ...overrides,
  };
}

function makeInventoryItem(
  overrides: Partial<InventoryItem> & { id: string; ingredient_id: string; ingredient_name: string },
): InventoryItem {
  return {
    family_id: 'family-1',
    quantity: 2,
    unit: '个',
    status: 'fresh',
    purchase_date: '2026-12-15',
    expiry_date: '2026-12-22',
    storage_location: '冷藏',
    notes: '',
    low_stock_threshold: 0,
    created_at: '2026-12-15T08:00:00Z',
    updated_at: '2026-12-15T08:00:00Z',
    row_version: 1,
    ...overrides,
  };
}

function Harness(props: {
  initialEntryFilter?: InventoryEntryFilter;
  onConsume?: (id: string) => void;
  onRestock?: (id?: string) => void;
  onRecordFoodMeal?: (id: string) => void;
}) {
  const [entryFilter, setEntryFilter] = useState<InventoryEntryFilter>(
    props.initialEntryFilter ?? 'stocked',
  );
  const [quickFilter, setQuickFilter] = useState<UnifiedInventoryQuickFilter>('all');
  const [storageFocus, setStorageFocus] = useState<InventoryStorageFocus>('all');
  const [sortMode, setSortMode] = useState<InventorySortMode>('default');
  const [viewMode, setViewMode] = useState<InventoryViewMode>('grid');
  const [search, setSearch] = useState('');

  const ingredients: Ingredient[] = [
    makeIngredient({ id: 'ing-tomato', name: '西红柿', category: '蔬菜', default_storage: '冷藏', default_unit: '个' }),
    makeIngredient({ id: 'ing-ginger', name: '姜', category: '蔬菜', default_storage: '冷藏', default_unit: '块' }),
    makeIngredient({ id: 'ing-chicken', name: '鸡胸肉', category: '肉禽', default_storage: '冷冻', default_unit: 'g' }),
  ];
  const inventoryItems: InventoryItem[] = [
    makeInventoryItem({
      id: 'inv-tomato-1',
      ingredient_id: 'ing-tomato',
      ingredient_name: '西红柿',
      quantity: 4,
      unit: '个',
      storage_location: '冷藏',
      expiry_date: '2026-12-23',
    }),
  ];

  const summaries = buildIngredientSummaries({
    ingredients,
    inventoryItems,
    inventoryStates: [],
    recipes: [],
    referenceDate: '2026-12-17',
    shoppingItems: [],
  });

  const foodItem: InventoryOverviewItem = {
    id: 'food:food-dumpling',
    source_type: 'food',
    source_id: 'food-dumpling',
    title: '湾仔码头玉米水饺',
    category: '速冻主食',
    storage_location: '冷冻',
    quantity: 2,
    unit: '袋',
    quantity_label: '2 袋',
    quantity_tracking_mode: 'track_quantity',
    tone: 'stable',
    expiry_date: '2027-01-15',
    days_until_expiry: 29,
    purchase_source: '盒马',
    image: null,
    search_text: '湾仔码头玉米水饺 速冻主食 冷冻',
    updated_at: '2026-12-16T08:00:00Z',
    row_version: 1,
    primary_action: 'record_meal',
  };

  const projection = buildIngredientInventoryViewModel({
    summaries,
    quickFilter,
    search,
    storageFocus,
    sortMode,
    actionableIngredientIds: new Set(),
  });

  const matchingFood =
    storageFocus === 'all' || storageFocus === foodItem.storage_location ? [foodItem] : [];
  const filteredFood = entryFilter === 'pending' ? [] : matchingFood;

  return (
    <IngredientInventoryPanelContextProvider
      value={{
        inventorySourceFilter: quickFilter === 'food' ? 'food' : 'all',
        onInventorySourceFilterChange: () => undefined,
        inventoryEntryFilter: entryFilter,
        onInventoryEntryFilterChange: setEntryFilter,
        inventoryViewMode: viewMode,
        onInventoryViewModeChange: setViewMode,
        unifiedInventoryItems: filteredFood,
        unifiedInventoryEntryItems: [foodItem],
        unifiedInventoryGroups:
          filteredFood.length > 0
            ? [
                {
                  key: '冷冻',
                  label: '冷冻',
                  items: filteredFood,
                  ingredientCount: 0,
                  foodCount: filteredFood.length,
                  alertCount: 0,
                },
              ]
            : [],
        unifiedInventorySummary: {
          totalCount: filteredFood.length,
          ingredientCount: 0,
          foodCount: filteredFood.length,
          alertCount: 0,
          pendingCount: 0,
          stockedCount: filteredFood.length,
        },
        unifiedInventoryEntrySummary: {
          totalCount: 1,
          ingredientCount: 0,
          foodCount: 1,
          alertCount: 0,
          pendingCount: 0,
          stockedCount: 1,
        },
        onOpenFoodStock: () => undefined,
        onRecordFoodStockMeal: (id) => props.onRecordFoodMeal?.(id),
        onAddFoodShopping: () => undefined,
      }}
    >
      <IngredientInventoryPanel
        summariesCount={summaries.length}
        inventorySearch={search}
        inventoryQuickFilter={quickFilter}
        inventoryStorageFocus={storageFocus}
        inventorySortMode={sortMode}
        focusedInventorySummaries={projection.focusedInventorySummaries}
        inventoryStorageOverview={projection.inventoryStorageOverview}
        inventoryGroups={projection.inventoryGroups}
        onInventorySearchChange={setSearch}
        onInventoryQuickFilterChange={setQuickFilter}
        onInventoryStorageFocusChange={setStorageFocus}
        onInventorySortModeChange={setSortMode}
        onResetFilters={() => {
          setSearch('');
          setQuickFilter('all');
          setStorageFocus('all');
          setSortMode('default');
        }}
        onOpenInventoryOverlay={(id) => props.onRestock?.(id)}
        onOpenConsumeOverlay={(id) => props.onConsume?.(id)}
        onOpenShoppingForSummary={() => undefined}
        onOpenDetailView={() => undefined}
        onOpenDestroyExpiredOverlay={() => undefined}
        onOpenCreateView={() => undefined}
        IngredientWorkspaceIcon={({ name }) => <IngredientWorkspaceIcon name={name} />}
        InventoryStorageOverviewCard={IngredientStorageOverviewCard}
        InventoryIngredientCard={IngredientInventoryCard}
      />
    </IngredientInventoryPanelContextProvider>
  );
}

describe('Desktop IngredientInventoryPanel redesign', () => {
  it('defaults to stocked items, merges ready food counts into storage cards, and avoids empty copy repetition', () => {
    const view = render(<Harness />);

    // Default stocked view shows 西红柿 and 湾仔码头玉米水饺, hiding empty 姜 & 鸡胸肉.
    expect(screen.getByText('西红柿')).toBeTruthy();
    expect(screen.getByText('湾仔码头玉米水饺')).toBeTruthy();
    expect(screen.queryByText('姜')).toBeNull();
    expect(screen.queryByText('鸡胸肉')).toBeNull();

    // Storage cards report stocked counts accurately (冷藏: 1, 冷冻: 1 from ready food).
    const fridgeCard = screen.getByRole('button', { name: /冷藏/ });
    const frozenCard = screen.getByRole('button', { name: /冷冻/ });
    expect(fridgeCard.textContent).toContain('1种在库');
    expect(frozenCard.textContent).toContain('1种在库');

    // Switching to 待补充库存 switches storage metrics to pending mode and keeps empty card concise.
    fireEvent.click(screen.getByRole('radio', { name: /待补充库存/ }));
    expect(screen.getByText('姜')).toBeTruthy();
    expect(screen.getByText('鸡胸肉')).toBeTruthy();
    expect(view.container.textContent).toContain('暂无库存');
    expect(view.container.textContent).not.toContain('还没有库存，适合先补充第一批');
    expect(view.container.textContent).not.toContain('还没有库存，适合先补充一些常用量');
    expect(fridgeCard.textContent).toContain('1待补充');
  });

  it('splits stocked items above pending items in all view and toggles between grid and compact list views', () => {
    const onConsume = vi.fn();
    const onRecordFoodMeal = vi.fn();
    render(<Harness initialEntryFilter="all" onConsume={onConsume} onRecordFoodMeal={onRecordFoodMeal} />);

    // All view shows clear section split: 当前在库 before 待补充库存.
    expect(screen.getByText('当前在库')).toBeTruthy();
    expect(screen.getByText('待补充库存（暂无现货）')).toBeTruthy();

    // Switch to compact list view and verify table semantics + direct row actions.
    fireEvent.click(screen.getByRole('button', { name: '紧凑清单视图' }));
    expect(screen.getAllByRole('table', { name: '家庭库存清单' }).length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole('button', { name: '记录用量' }));
    expect(onConsume).toHaveBeenCalledWith('ing-tomato');

    fireEvent.click(screen.getByRole('button', { name: '扣减' }));
    expect(onRecordFoodMeal).toHaveBeenCalledWith('food-dumpling');

    // Clicking 冷冻 narrows items and exposes 显示全部位置 shortcut.
    fireEvent.click(screen.getByRole('button', { name: /冷冻/ }));
    expect(screen.getByRole('button', { name: '显示全部位置' })).toBeTruthy();
    expect(screen.queryByText('西红柿')).toBeNull();
    expect(screen.getByText('湾仔码头玉米水饺')).toBeTruthy();
  });
});
