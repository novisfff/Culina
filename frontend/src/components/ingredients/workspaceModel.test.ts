import { describe, expect, it } from 'vitest';
import type { Food, Ingredient, InventoryItem, Recipe, ShoppingListItem } from '../../api/types';
import { formatDate } from '../../lib/ui';
import {
  buildShoppingCards,
  buildShoppingOverview,
  buildDisposableExpiredInventoryItems,
  buildIngredientAlerts,
  buildIngredientCategoryFilters,
  buildIngredientPriorityActionGroups,
  buildIngredientSummaries,
  buildInventoryBatchGroups,
  filterIngredientSummariesByCatalogStatus,
  getIngredientEditorCategoryPresets,
  buildInventoryCardPresentation,
  buildInventoryCardStatus,
  buildInventoryStorageOverview,
  buildPrioritySurfaceRows,
  buildSeasoningSummaries,
  buildShoppingCardGroups,
  buildStorageGroups,
  buildFoodConfirmation,
  confirmationStatusFromLastConfirmedAt,
  countDisposableExpiredInventoryItems,
  filterShoppingCards,
  filterIngredientSummariesForInventory,
  filterIngredientSummaries,
  getIngredientCategoryPreset,
  sortInventorySummariesByExpiry,
  CONFIRMATION_STATUS_LABELS,
  buildInventorySummaryLine,
  buildInventoryTotalLabel,
  buildCatalogCardStatus,
} from './workspaceModel';
import { filterMobileCatalogSummaries } from './useIngredientWorkspaceData';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ingredients: Ingredient[] = [
  {
    id: 'ingredient-tomato',
    family_id: 'family-1',
    name: '番茄',
    category: '蔬菜',
    default_unit: '个',
    unit_conversions: [],
    default_storage: '冷藏',
    default_expiry_mode: 'days',
    default_expiry_days: 3,
    default_low_stock_threshold: 3,
    notes: '适合番茄炒蛋',
    image: null,
    created_at: '2026-03-20T10:00:00Z',
    updated_at: '2026-03-20T10:00:00Z',
  },
  {
    id: 'ingredient-flour',
    family_id: 'family-1',
    name: '面粉',
    category: '干货',
    default_unit: 'g',
    unit_conversions: [
      { unit: '袋', ratio_to_default: 500 },
      { unit: 'kg', ratio_to_default: 1000 },
    ],
    default_storage: '常温',
    default_expiry_mode: 'none',
    default_expiry_days: null,
    default_low_stock_threshold: null,
    notes: '做面食会用到',
    image: null,
    created_at: '2026-03-20T10:00:00Z',
    updated_at: '2026-03-20T10:00:00Z',
  },
];

const inventoryItems: InventoryItem[] = [
  {
    id: 'inventory-1',
    family_id: 'family-1',
    ingredient_id: 'ingredient-tomato',
    ingredient_name: '番茄',
    quantity: 2,
    unit: '个',
    status: 'fresh',
    purchase_date: '2026-03-20',
    expiry_date: '2026-03-21',
    storage_location: '冷藏',
    notes: '需要优先吃掉',
    low_stock_threshold: 3,
    created_at: '2026-03-20T10:00:00Z',
    updated_at: '2026-03-20T11:00:00Z',
    row_version: 4,
  },
  {
    id: 'inventory-2',
    family_id: 'family-1',
    ingredient_id: 'ingredient-flour',
    ingredient_name: '面粉',
    quantity: 1,
    unit: '袋',
    status: 'fresh',
    purchase_date: '2026-03-20',
    expiry_date: null,
    storage_location: '常温',
    notes: '',
    low_stock_threshold: 0,
    created_at: '2026-03-20T10:00:00Z',
    updated_at: '2026-03-20T11:00:00Z',
    row_version: 1,
  },
  {
    id: 'inventory-3',
    family_id: 'family-1',
    ingredient_id: 'ingredient-flour',
    ingredient_name: '面粉',
    quantity: 2,
    unit: 'kg',
    status: 'opened',
    purchase_date: '2026-03-19',
    expiry_date: null,
    storage_location: '常温',
    notes: '散装分装',
    low_stock_threshold: 0,
    created_at: '2026-03-19T10:00:00Z',
    updated_at: '2026-03-20T09:00:00Z',
    row_version: 1,
  },
];

describe('ingredient catalog presentation model', () => {
  it('builds stable inventory and catalog labels from a summary', () => {
    const summary = {
      ingredient: ingredients[0],
      inventoryItems: [inventoryItems[0]],
      availableInventoryItems: [inventoryItems[0]],
      inventoryState: null,
      alerts: [],
      quantitySummaries: [{ unit: '个', total: 2, label: '2 个' }],
      hasMultipleUnits: false,
      primaryStorage: '冷藏',
      storageLocations: ['冷藏'],
      recipeReferences: [],
      latestPurchaseDate: '2026-03-20',
      latestUpdatedAt: '2026-03-20T11:00:00Z',
      confirmationStatus: 'current' as const,
      confirmationLabel: '刚确认过',
      confirmationTone: 'current' as const,
      lastConfirmedAt: '2026-03-20T11:00:00Z',
    };

    expect(buildInventorySummaryLine(summary)).toBe('2 个');
    expect(buildInventoryTotalLabel(summary)).toBe('2 个');
    expect(buildCatalogCardStatus(summary)).toMatchObject({
      label: '库存正常',
      tone: 'stable',
      stockLine: '库存 2 个 · 1 批',
    });
  });
});

const recipes: Recipe[] = [
  {
    id: 'recipe-1',
    family_id: 'family-1',
    title: '番茄炒蛋',
    servings: 2,
    prep_minutes: 12,
    difficulty: 'easy',
    ingredient_items: [
      {
        id: 'recipe-ingredient-1',
        ingredient_id: 'ingredient-tomato',
        ingredient_name: '番茄',
        quantity: 2,
        unit: '个',
        note: '',
      },
    ],
    steps: [{ id: 'step-1', title: '翻炒', text: '翻炒即可' }],
    tips: '',
    scene_tags: ['家常菜'],
    images: [],
    cook_logs: [],
    row_version: 1,
    created_at: '2026-03-20T10:00:00Z',
    updated_at: '2026-03-20T10:00:00Z',
  },
];

const shoppingItems: ShoppingListItem[] = [
  {
    id: 'shopping-tomato',
    family_id: 'family-1',
    title: '番茄 ',
    quantity: 4,
    unit: '个',
    reason: '补充本周家常菜库存',
    done: false,
    row_version: 1,
    created_at: '2026-03-20T10:00:00Z',
    updated_at: '2026-03-21T09:00:00Z',
  },
  {
    id: 'shopping-flour',
    family_id: 'family-1',
    title: '面粉',
    quantity: 1,
    unit: '袋',
    reason: '',
    done: false,
    row_version: 1,
    created_at: '2026-03-20T10:00:00Z',
    updated_at: '2026-03-20T09:00:00Z',
  },
  {
    id: 'shopping-cola',
    family_id: 'family-1',
    title: '可乐',
    quantity: 2,
    unit: '瓶',
    reason: '周末聚餐备用',
    done: false,
    row_version: 1,
    created_at: '2026-03-20T10:00:00Z',
    updated_at: '2026-03-22T09:00:00Z',
  },
  {
    id: 'shopping-sauce',
    family_id: 'family-1',
    title: '番茄酱',
    quantity: 1,
    unit: '瓶',
    reason: '给薯条蘸着吃',
    done: true,
    row_version: 1,
    created_at: '2026-03-20T10:00:00Z',
    updated_at: '2026-03-23T09:00:00Z',
  },
];

describe('ingredient workspace model', () => {
  it('keeps all matching mobile catalog summaries for paged mobile loading', () => {
    const manyIngredients = Array.from({ length: 9 }, (_, index): Ingredient => ({
      ...ingredients[0],
      id: `ingredient-mobile-${index + 1}`,
      name: `移动食材 ${index + 1}`,
      default_storage: index % 2 === 0 ? '冷藏' : '常温',
      created_at: `2026-03-20T10:0${index % 10}:00Z`,
      updated_at: `2026-03-20T10:0${index % 10}:00Z`,
    }));
    const summaries = buildIngredientSummaries({
      ingredients: manyIngredients,
      inventoryItems: [],
      recipes: [],
      referenceDate: '2026-03-20',
    });

    const mobileCatalogSummaries = filterMobileCatalogSummaries({
      summaries,
      catalogSearch: '',
      mobileIngredientFilter: 'all',
      mobileInventoryEntryFilter: 'all',
      mobileStorageFocus: 'all',
    });

    expect(mobileCatalogSummaries).toHaveLength(9);
  });

  it('filters mobile catalog summaries to seasoning ingredients', () => {
    const saltIngredient: Ingredient = {
      ...ingredients[1],
      id: 'ingredient-salt',
      name: '盐',
      category: '调料',
      quantity_tracking_mode: 'not_track_quantity',
    };
    const oysterSauceIngredient: Ingredient = {
      ...ingredients[1],
      id: 'ingredient-oyster-sauce',
      name: '蚝油',
      category: '酱料',
      quantity_tracking_mode: 'track_quantity',
    };
    const summaries = buildIngredientSummaries({
      ingredients: [ingredients[0], saltIngredient, oysterSauceIngredient],
      inventoryItems: [],
      recipes: [],
      referenceDate: '2026-03-20',
    });

    expect(
      filterMobileCatalogSummaries({
        summaries,
        catalogSearch: '',
        mobileIngredientFilter: 'seasoning',
        mobileInventoryEntryFilter: 'all',
        mobileStorageFocus: 'all',
      }).map((item) => item.ingredient.name)
    ).toEqual(['蚝油', '盐']);
  });

  it('keeps mobile quick filters separate from entry status filters', () => {
    const summaries = buildIngredientSummaries({
      ingredients,
      inventoryItems,
      recipes,
      referenceDate: '2026-03-20',
    });

    expect(
      filterMobileCatalogSummaries({
        summaries,
        catalogSearch: '',
        mobileIngredientFilter: 'alerted',
        mobileInventoryEntryFilter: 'all',
        mobileStorageFocus: 'all',
      }).map((item) => item.ingredient.name)
    ).toEqual(['番茄']);
    expect(
      filterMobileCatalogSummaries({
        summaries,
        catalogSearch: '',
        mobileIngredientFilter: 'expiring',
        mobileInventoryEntryFilter: 'all',
        mobileStorageFocus: 'all',
      }).map((item) => item.ingredient.name)
    ).toEqual(['番茄']);
    expect(
      filterMobileCatalogSummaries({
        summaries,
        catalogSearch: '',
        mobileIngredientFilter: 'all',
        mobileInventoryEntryFilter: 'stocked',
        mobileStorageFocus: 'all',
      }).map((item) => item.ingredient.name)
    ).toEqual(['番茄', '面粉']);
  });

  it('builds shared inventory action alerts and lets expiry win over low stock', () => {
    const alerts = buildIngredientAlerts(inventoryItems, ingredients, '2026-03-20');

    expect(alerts.some((item) => item.kind === 'expiry' && item.ingredientName === '番茄')).toBe(true);
    expect(alerts.some((item) => item.kind === 'lowStock' && item.ingredientName === '番茄')).toBe(false);
    expect(alerts.find((item) => item.kind === 'expiry' && item.ingredientName === '番茄')).toMatchObject({
      severity: 'expires_soon',
      tone: 'danger',
    });

    const yogurt: Ingredient = {
      ...ingredients[0]!,
      id: 'ingredient-yogurt',
      name: '酸奶',
      default_unit: '瓶',
      default_low_stock_threshold: 3,
      default_expiry_mode: 'none',
    };
    const yogurtInventory: InventoryItem = {
      id: 'inventory-yogurt',
      family_id: 'family-1',
      ingredient_id: yogurt.id,
      ingredient_name: yogurt.name,
      quantity: 1,
      remaining_quantity: 1,
      unit: '瓶',
      status: 'fresh',
      purchase_date: '2026-03-20',
      expiry_date: null,
      storage_location: '冷藏',
      notes: '',
      low_stock_threshold: 99,
      created_at: '2026-03-20T10:00:00Z',
      updated_at: '2026-03-20T10:00:00Z',
      row_version: 1,
    };
    const lowStockAlerts = buildIngredientAlerts([yogurtInventory], [yogurt], '2026-03-20');
    expect(lowStockAlerts).toEqual([
      expect.objectContaining({
        kind: 'lowStock',
        ingredientName: '酸奶',
        title: '酸奶库存不足',
      }),
    ]);
  });

  it('classifies catalog status filters by shared severity instead of title text', () => {
    const expiredIngredient: Ingredient = {
      ...ingredients[0]!,
      id: 'ingredient-expired',
      name: '过期菠菜',
      default_low_stock_threshold: null,
    };
    const expiringIngredient: Ingredient = {
      ...ingredients[0]!,
      id: 'ingredient-expiring',
      name: '临期牛奶',
      default_low_stock_threshold: null,
    };
    const stableIngredient: Ingredient = {
      ...ingredients[1]!,
      id: 'ingredient-stable',
      name: '稳定大米',
      default_low_stock_threshold: null,
    };
    const summaries = buildIngredientSummaries({
      ingredients: [expiredIngredient, expiringIngredient, stableIngredient],
      inventoryItems: [
        {
          id: 'inventory-expired-batch',
          family_id: 'family-1',
          ingredient_id: expiredIngredient.id,
          ingredient_name: expiredIngredient.name,
          quantity: 2,
          remaining_quantity: 2,
          unit: '把',
          status: 'fresh',
          purchase_date: '2026-03-10',
          expiry_date: '2026-03-18',
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-03-10T10:00:00Z',
          updated_at: '2026-03-10T10:00:00Z',
          row_version: 1,
        },
        {
          id: 'inventory-expiring-batch',
          family_id: 'family-1',
          ingredient_id: expiringIngredient.id,
          ingredient_name: expiringIngredient.name,
          quantity: 1,
          remaining_quantity: 1,
          unit: '盒',
          status: 'fresh',
          purchase_date: '2026-03-19',
          expiry_date: '2026-03-21',
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-03-19T10:00:00Z',
          updated_at: '2026-03-19T10:00:00Z',
          row_version: 1,
        },
        {
          id: 'inventory-stable-batch',
          family_id: 'family-1',
          ingredient_id: stableIngredient.id,
          ingredient_name: stableIngredient.name,
          quantity: 5,
          remaining_quantity: 5,
          unit: 'kg',
          status: 'fresh',
          purchase_date: '2026-03-01',
          expiry_date: null,
          storage_location: '常温',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-03-01T10:00:00Z',
          updated_at: '2026-03-01T10:00:00Z',
          row_version: 1,
        },
      ],
      recipes: [],
      referenceDate: '2026-03-20',
    });

    const expiredSummary = summaries.find((item) => item.ingredient.id === expiredIngredient.id)!;
    const expiringSummary = summaries.find((item) => item.ingredient.id === expiringIngredient.id)!;

    expect(expiredSummary.alerts[0]).toMatchObject({
      kind: 'expiry',
      severity: 'expired',
      title: '过期菠菜需要处理',
    });
    expect(expiringSummary.alerts[0]).toMatchObject({
      kind: 'expiry',
      severity: 'expires_soon',
      title: '临期牛奶需要处理',
    });
    // Shared titles no longer contain "已经过期"; filters must use severity metadata.
    expect(expiredSummary.alerts[0]?.title.includes('已经过期')).toBe(false);

    expect(filterIngredientSummariesByCatalogStatus(summaries, 'expired').map((item) => item.ingredient.name)).toEqual([
      '过期菠菜',
    ]);
    expect(filterIngredientSummariesByCatalogStatus(summaries, 'expiring').map((item) => item.ingredient.name)).toEqual([
      '临期牛奶',
    ]);
    expect(filterIngredientSummariesByCatalogStatus(summaries, 'stable').map((item) => item.ingredient.name)).toEqual([
      '稳定大米',
    ]);
  });

  it('filters the shared 需处理 catalog status from InventoryActionGroup alerts', () => {
    const tomato: Ingredient = {
      ...ingredients[0]!,
      id: 'ingredient-action-needed',
      name: '需处理番茄',
      default_low_stock_threshold: 5,
    };
    const stable: Ingredient = {
      ...ingredients[0]!,
      id: 'ingredient-stable-action',
      name: '稳定土豆',
      default_low_stock_threshold: null,
    };
    const summaries = buildIngredientSummaries({
      ingredients: [tomato, stable],
      inventoryItems: [
        {
          id: 'inventory-action-needed',
          family_id: 'family-1',
          ingredient_id: tomato.id,
          ingredient_name: tomato.name,
          quantity: 1,
          remaining_quantity: 1,
          unit: '个',
          status: 'fresh',
          purchase_date: '2026-03-18',
          expiry_date: '2026-03-19',
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-03-18T00:00:00Z',
          updated_at: '2026-03-18T00:00:00Z',
          row_version: 1,
        },
        {
          id: 'inventory-stable-action',
          family_id: 'family-1',
          ingredient_id: stable.id,
          ingredient_name: stable.name,
          quantity: 4,
          remaining_quantity: 4,
          unit: '个',
          status: 'fresh',
          purchase_date: '2026-03-18',
          expiry_date: '2026-04-18',
          storage_location: '常温',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-03-18T00:00:00Z',
          updated_at: '2026-03-18T00:00:00Z',
          row_version: 1,
        },
      ],
      recipes: [],
      referenceDate: '2026-03-20',
      shoppingItems: [],
    });

    expect(
      filterIngredientSummariesByCatalogStatus(summaries, 'actionNeeded').map((item) => item.ingredient.name),
    ).toEqual(['需处理番茄']);
  });


  it('declares priorityActionCount before workspaceMetrics to avoid TDZ crash', () => {
    const sourcePath = path.resolve(path.dirname(fileURLToPath(import.meta.url)), 'useIngredientWorkspaceData.ts');
    const source = readFileSync(sourcePath, 'utf8');
    const priorityDecl = source.indexOf('const priorityActionCount = inventoryActionGroups.length');
    const metricsDecl = source.indexOf('const workspaceMetrics = [');
    const metricsUsage = source.indexOf('${priorityActionCount}');

    expect(priorityDecl).toBeGreaterThan(-1);
    expect(metricsDecl).toBeGreaterThan(-1);
    expect(metricsUsage).toBeGreaterThan(-1);
    expect(priorityDecl).toBeLessThan(metricsDecl);
    expect(metricsDecl).toBeLessThan(metricsUsage);
  });

  it('keeps every pending shopping item reachable on mobile', () => {
    const sourcePath = path.resolve(path.dirname(fileURLToPath(import.meta.url)), 'useIngredientWorkspaceData.ts');
    const source = readFileSync(sourcePath, 'utf8');

    expect(source).not.toContain('pendingShoppingCards.slice(0, 4)');
  });

  it('shows presence status from State instead of fake quantities for not-tracked ingredients', () => {
    const saltIngredient: Ingredient = {
      id: 'ingredient-salt',
      family_id: 'family-1',
      name: '盐',
      category: '调料',
      default_unit: 'g',
      unit_conversions: [],
      quantity_tracking_mode: 'not_track_quantity',
      default_storage: '常温',
      default_expiry_mode: 'none',
      default_expiry_days: null,
      default_low_stock_threshold: 1,
      notes: '常备调料',
      image: null,
      created_at: '2026-03-20T10:00:00Z',
      updated_at: '2026-03-20T10:00:00Z',
    };
    // Legacy presence placeholder says available, but State is the only truth source.
    const saltInventory: InventoryItem = {
      id: 'inventory-salt-legacy',
      family_id: 'family-1',
      ingredient_id: 'ingredient-salt',
      ingredient_name: '盐',
      quantity: 1,
      consumed_quantity: 0,
      disposed_quantity: 0,
      remaining_quantity: 1,
      unit: 'g',
      status: 'fresh',
      purchase_date: '2026-03-18',
      expiry_date: null,
      storage_location: '冷藏',
      notes: 'legacy placeholder',
      low_stock_threshold: 0,
      created_at: '2026-03-18T10:00:00Z',
      updated_at: '2026-03-20T09:00:00Z',
      row_version: 1,
    };
    const saltState = {
      id: 'state-salt',
      family_id: 'family-1',
      ingredient_id: 'ingredient-salt',
      availability_level: 'sufficient' as const,
      inventory_status: 'fresh' as const,
      purchase_date: '2026-03-18',
      expiry_date: null,
      storage_location: '常温',
      notes: '',
      expiry_alert_snoozed_until: null,
      expiry_reviewed_at: null,
      expiry_reviewed_by: null,
      last_confirmed_at: null,
      last_confirmed_by: null,
      last_confirmation_source: null,
      row_version: 1,
      created_at: '2026-03-18T10:00:00Z',
      updated_at: '2026-03-20T09:00:00Z',
    };
    const saltShopping: ShoppingListItem = {
      id: 'shopping-salt',
      family_id: 'family-1',
      ingredient_id: 'ingredient-salt',
      title: '家里的盐',
      quantity: 1,
      unit: '份',
      quantity_mode: 'not_track_quantity',
      display_label: '需要补充',
      reason: '需要补充',
      done: false,
      row_version: 1,
      created_at: '2026-03-20T10:00:00Z',
      updated_at: '2026-03-22T10:00:00Z',
    };
    const summaries = buildIngredientSummaries({
      ingredients: [saltIngredient],
      inventoryItems: [saltInventory],
      inventoryStates: [saltState],
      recipes,
      referenceDate: '2026-03-20',
    });
    const salt = summaries.find((item) => item.ingredient.id === 'ingredient-salt');
    expect(salt?.quantitySummaries.map((item) => item.label)).toEqual(['有库存']);
    expect(salt?.primaryStorage).toBe('常温');
    expect(salt?.inventoryItems).toEqual([]);
    expect(salt?.availableInventoryItems).toEqual([]);

    const cards = buildShoppingCards([saltShopping], summaries);
    const saltCard = cards.find((item) => item.shoppingItem.id === 'shopping-salt');
    expect(saltCard?.linkedSummary?.ingredient.id).toBe('ingredient-salt');
    expect(saltCard?.headline).toBe('需要补充');
    expect(saltCard?.quantityLabel).toBe('需要补充');
    expect(saltCard?.inventoryLabel).toBe('有库存');
  });

  it('follows State when legacy presence InventoryItem disagrees', () => {
    const saltIngredient: Ingredient = {
      id: 'ingredient-salt',
      family_id: 'family-1',
      name: '盐',
      category: '调料',
      default_unit: 'g',
      unit_conversions: [],
      quantity_tracking_mode: 'not_track_quantity',
      default_storage: '常温',
      default_expiry_mode: 'none',
      default_expiry_days: null,
      default_low_stock_threshold: 1,
      notes: '',
      image: null,
      created_at: '2026-03-20T10:00:00Z',
      updated_at: '2026-03-20T10:00:00Z',
    };
    const legacyPresent: InventoryItem = {
      id: 'inventory-salt-legacy',
      family_id: 'family-1',
      ingredient_id: 'ingredient-salt',
      ingredient_name: '盐',
      quantity: 1,
      remaining_quantity: 1,
      unit: 'g',
      status: 'fresh',
      purchase_date: '2026-03-18',
      expiry_date: null,
      storage_location: '冷藏',
      notes: '',
      low_stock_threshold: 0,
      created_at: '2026-03-18T10:00:00Z',
      updated_at: '2026-03-20T09:00:00Z',
      row_version: 1,
    };
    const absentState = {
      id: 'state-salt-absent',
      family_id: 'family-1',
      ingredient_id: 'ingredient-salt',
      availability_level: 'absent' as const,
      inventory_status: 'fresh' as const,
      purchase_date: null,
      expiry_date: null,
      storage_location: null,
      notes: '',
      expiry_alert_snoozed_until: null,
      expiry_reviewed_at: null,
      expiry_reviewed_by: null,
      last_confirmed_at: null,
      last_confirmed_by: null,
      last_confirmation_source: null,
      row_version: 2,
      created_at: '2026-03-18T10:00:00Z',
      updated_at: '2026-03-20T09:00:00Z',
    };
    const summaries = buildIngredientSummaries({
      ingredients: [saltIngredient],
      inventoryItems: [legacyPresent],
      inventoryStates: [absentState],
      recipes: [],
      referenceDate: '2026-03-20',
    });
    const salt = summaries[0]!;
    expect(salt.quantitySummaries).toEqual([]);
    expect(salt.inventoryItems).toEqual([]);
    expect(salt.availableInventoryItems).toEqual([]);
    expect(buildInventoryCardStatus(salt).label).toBe('还没有可用库存');
    expect(buildInventoryCardPresentation(salt, '2026-03-20').headline).toBe('没有库存');
    expect(buildStorageGroups(summaries)[0]?.label).toBe('常温');
    // Phase 1 disagreement regression keeps State as the sole truth source while exposing confirmation labels.
    expect(salt.confirmationStatus).toBe('never_confirmed');
    expect(salt.confirmationLabel).toBe('未确认');
    expect(buildInventoryCardPresentation(salt, '2026-03-20').confirmationLabel).toBe('未确认');
  });

  it('projects never/current/stale confirmation labels from last_confirmed_at only', () => {
    expect(CONFIRMATION_STATUS_LABELS).toEqual({
      never_confirmed: '未确认',
      current: '刚确认过',
      stale: '建议再确认',
    });
    expect(
      confirmationStatusFromLastConfirmedAt(null, {
        referenceDate: '2026-07-12',
        staleAfterDays: 30,
      }),
    ).toBe('never_confirmed');
    expect(
      confirmationStatusFromLastConfirmedAt('2026-07-10T00:00:00.000Z', {
        referenceDate: '2026-07-12',
        staleAfterDays: 30,
      }),
    ).toBe('current');
    expect(
      confirmationStatusFromLastConfirmedAt('2026-06-01T00:00:00.000Z', {
        referenceDate: '2026-07-12',
        staleAfterDays: 30,
      }),
    ).toBe('stale');

    const presenceIngredient: Ingredient = {
      id: 'ingredient-oil',
      family_id: 'family-1',
      name: '食用油',
      category: '调料',
      default_unit: '瓶',
      unit_conversions: [],
      quantity_tracking_mode: 'not_track_quantity',
      default_storage: '常温',
      default_expiry_mode: 'none',
      default_expiry_days: null,
      default_low_stock_threshold: null,
      notes: '',
      image: null,
      created_at: '2026-03-20T10:00:00Z',
      updated_at: '2026-03-20T10:00:00Z',
    };
    const currentState = {
      id: 'state-oil-current',
      family_id: 'family-1',
      ingredient_id: 'ingredient-oil',
      availability_level: 'sufficient' as const,
      inventory_status: 'fresh' as const,
      purchase_date: '2026-07-01',
      expiry_date: null,
      storage_location: '常温',
      notes: '',
      expiry_alert_snoozed_until: null,
      expiry_reviewed_at: null,
      expiry_reviewed_by: null,
      last_confirmed_at: '2026-07-10T00:00:00.000Z',
      last_confirmed_by: 'user-1',
      last_confirmation_source: 'reconciliation' as const,
      row_version: 1,
      created_at: '2026-07-01T00:00:00.000Z',
      // updated_at is intentionally much newer and must not affect confirmation freshness.
      updated_at: '2026-07-12T09:00:00.000Z',
    };
    const summaries = buildIngredientSummaries({
      ingredients: [presenceIngredient],
      inventoryItems: [],
      inventoryStates: [currentState],
      recipes: [],
      referenceDate: '2026-07-12',
    });
    const oil = summaries[0]!;
    expect(oil.confirmationStatus).toBe('current');
    expect(oil.confirmationLabel).toBe('刚确认过');
    expect(oil.confirmationTone).toBe('current');
    expect(buildInventoryCardPresentation(oil, '2026-07-12')).toMatchObject({
      confirmationStatus: 'current',
      confirmationLabel: '刚确认过',
      confirmationTone: 'current',
    });

    const exactSummaries = buildIngredientSummaries({
      ingredients,
      inventoryItems: [
        {
          ...inventoryItems[0]!,
          last_confirmed_at: '2026-06-01T00:00:00.000Z',
        },
      ],
      recipes: [],
      referenceDate: '2026-07-12',
    });
    const tomato = exactSummaries.find((item) => item.ingredient.id === 'ingredient-tomato')!;
    expect(tomato.confirmationStatus).toBe('stale');
    expect(tomato.confirmationLabel).toBe('建议再确认');
    expect(buildInventoryCardPresentation(tomato, '2026-07-12').confirmationLabel).toBe('建议再确认');

    const foodConfirmation = buildFoodConfirmation({
      food: {
        inventory_last_confirmed_at: null,
        storage_location: '冷藏',
      },
      referenceDate: '2026-07-12',
    });
    expect(foodConfirmation.confirmationLabel).toBe('未确认');
  });

  it('projects low State without any current InventoryItem', () => {
    const oilIngredient: Ingredient = {
      id: 'ingredient-oil',
      family_id: 'family-1',
      name: '食用油',
      category: '调料',
      default_unit: '瓶',
      unit_conversions: [],
      quantity_tracking_mode: 'not_track_quantity',
      default_storage: '常温',
      default_expiry_mode: 'none',
      default_expiry_days: null,
      default_low_stock_threshold: null,
      notes: '',
      image: null,
      created_at: '2026-03-20T10:00:00Z',
      updated_at: '2026-03-20T10:00:00Z',
    };
    const lowState = {
      id: 'state-oil-low',
      family_id: 'family-1',
      ingredient_id: 'ingredient-oil',
      availability_level: 'low' as const,
      inventory_status: 'opened' as const,
      purchase_date: '2026-03-01',
      expiry_date: '2026-03-25',
      storage_location: '常温',
      notes: '',
      expiry_alert_snoozed_until: null,
      expiry_reviewed_at: null,
      expiry_reviewed_by: null,
      last_confirmed_at: null,
      last_confirmed_by: null,
      last_confirmation_source: null,
      row_version: 1,
      created_at: '2026-03-01T10:00:00Z',
      updated_at: '2026-03-20T09:00:00Z',
    };
    const summaries = buildIngredientSummaries({
      ingredients: [oilIngredient],
      inventoryItems: [],
      inventoryStates: [lowState],
      recipes: [],
      referenceDate: '2026-03-20',
    });
    const oil = summaries[0]!;
    expect(oil.quantitySummaries.map((item) => item.label)).toEqual(['少量']);
    expect(oil.inventoryItems).toEqual([]);
    expect(buildInventoryCardStatus(oil).label).toBe('库存偏低');
    expect(buildInventoryCardPresentation(oil, '2026-03-20')).toMatchObject({
      headline: '少量',
      expiryLabel: '距到期 5 天',
    });
    expect(buildSeasoningSummaries(summaries)[0]?.statusLabel).toBe('有库存');
  });

  it('builds seasoning summaries from seasoning categories and not-tracked ingredients', () => {
    const saltIngredient: Ingredient = {
      ...ingredients[1],
      id: 'ingredient-salt',
      name: '盐',
      category: '调料',
      default_unit: 'g',
      quantity_tracking_mode: 'not_track_quantity',
      default_low_stock_threshold: null,
    };
    const oysterSauceIngredient: Ingredient = {
      ...ingredients[1],
      id: 'ingredient-oyster-sauce',
      name: '蚝油',
      category: '酱料',
      default_unit: '瓶',
      quantity_tracking_mode: 'track_quantity',
    };
    const saltState = {
      id: 'state-salt-seasoning',
      family_id: 'family-1',
      ingredient_id: 'ingredient-salt',
      availability_level: 'sufficient' as const,
      inventory_status: 'fresh' as const,
      purchase_date: '2026-03-18',
      expiry_date: null,
      storage_location: '常温',
      notes: '',
      expiry_alert_snoozed_until: null,
      expiry_reviewed_at: null,
      expiry_reviewed_by: null,
      last_confirmed_at: null,
      last_confirmed_by: null,
      last_confirmation_source: null,
      row_version: 1,
      created_at: '2026-03-18T10:00:00Z',
      updated_at: '2026-03-20T09:00:00Z',
    };
    const summaries = buildIngredientSummaries({
      ingredients: [ingredients[0], saltIngredient, oysterSauceIngredient],
      inventoryItems: [inventoryItems[0]],
      inventoryStates: [saltState],
      recipes: [],
      referenceDate: '2026-03-20',
    });
    const seasoningSummaries = buildSeasoningSummaries(summaries);

    expect(seasoningSummaries.map((item) => [item.summary.ingredient.name, item.statusLabel])).toEqual([
      ['蚝油', '还没有库存记录'],
      ['盐', '有库存'],
    ]);
  });

  it('groups shopping cards into regular food and seasoning sections', () => {
    const soySauceIngredient: Ingredient = {
      ...ingredients[1],
      id: 'ingredient-soy-sauce',
      name: '酱油',
      category: '调料',
      default_unit: '瓶',
      quantity_tracking_mode: 'not_track_quantity',
    };
    const summaries = buildIngredientSummaries({
      ingredients: [ingredients[0], soySauceIngredient],
      inventoryItems: [inventoryItems[0]],
      recipes: [],
      referenceDate: '2026-03-20',
    });
    const cards = buildShoppingCards(
      [
        shoppingItems[0],
        {
          ...shoppingItems[1],
          id: 'shopping-soy-sauce',
          ingredient_id: 'ingredient-soy-sauce',
          title: '酱油',
          unit: '瓶',
          quantity_mode: 'not_track_quantity',
          display_label: '需要补充',
          reason: '需要补充',
        },
      ],
      summaries
    );
    const groups = buildShoppingCardGroups(cards);

    expect(groups.map((group) => [group.key, group.cards.map((card) => card.title)])).toEqual([
      ['regular', ['番茄']],
      ['seasoning', ['酱油']],
    ]);
  });

  it('excludes expired batches when checking aggregated low-stock alerts', () => {
    const yogurt: Ingredient = {
      ...ingredients[0]!,
      id: 'ingredient-yogurt',
      name: '酸奶',
      default_unit: '瓶',
      default_low_stock_threshold: 5,
    };
    const alerts = buildIngredientAlerts(
      [
        {
          id: 'inventory-yogurt-available',
          family_id: 'family-1',
          ingredient_id: yogurt.id,
          ingredient_name: yogurt.name,
          quantity: 2,
          remaining_quantity: 2,
          unit: '瓶',
          status: 'fresh',
          purchase_date: '2026-03-20',
          expiry_date: null,
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 99,
          created_at: '2026-03-20T10:00:00Z',
          updated_at: '2026-03-20T10:00:00Z',
          row_version: 1,
        },
        {
          id: 'inventory-yogurt-expired',
          family_id: 'family-1',
          ingredient_id: yogurt.id,
          ingredient_name: yogurt.name,
          quantity: 8,
          remaining_quantity: 8,
          unit: '瓶',
          status: 'fresh',
          purchase_date: '2026-03-15',
          expiry_date: '2026-03-18',
          storage_location: '冷藏',
          notes: '旧的一批',
          low_stock_threshold: 99,
          created_at: '2026-03-15T10:00:00Z',
          updated_at: '2026-03-15T10:00:00Z',
          row_version: 1,
          expiry_alert_snoozed_until: '2026-03-25',
        },
      ],
      [yogurt],
      '2026-03-20'
    );

    expect(alerts.some((item) => item.kind === 'lowStock' && item.ingredientName === '酸奶')).toBe(true);
    expect(alerts.some((item) => item.kind === 'expiry')).toBe(false);
  });

  it('aggregates multiple entered units into the default unit summary', () => {
    const summaries = buildIngredientSummaries({
      ingredients,
      inventoryItems,
      recipes,
      referenceDate: '2026-03-20',
    });
    const flour = summaries.find((item) => item.ingredient.id === 'ingredient-flour');

    expect(flour?.hasMultipleUnits).toBe(true);
    expect(flour?.quantitySummaries.map((item) => item.label)).toEqual(['2500 g']);
  });

  it('uses remaining quantity and hides exhausted batches from current summaries', () => {
    const summaries = buildIngredientSummaries({
      ingredients,
      inventoryItems: [
        {
          ...inventoryItems[0],
          quantity: 5,
          consumed_quantity: 4,
          remaining_quantity: 1,
        },
        {
          ...inventoryItems[1],
          quantity: 1,
          consumed_quantity: 1,
          remaining_quantity: 0,
        },
        inventoryItems[2],
      ],
      recipes,
      referenceDate: '2026-03-20',
    });

    const tomato = summaries.find((item) => item.ingredient.id === 'ingredient-tomato');
    const flour = summaries.find((item) => item.ingredient.id === 'ingredient-flour');

    expect(tomato?.quantitySummaries.map((item) => item.label)).toEqual(['1 个']);
    expect(flour?.inventoryItems.some((item) => item.id === 'inventory-2')).toBe(false);
  });

  it('keeps expired remaining batches visible but excludes them from consumable inventory', () => {
    const summaries = buildIngredientSummaries({
      ingredients: [ingredients[0]!],
      inventoryItems: [
        {
          ...inventoryItems[0]!,
          id: 'inventory-expired',
          expiry_date: '2026-03-18',
          quantity: 5,
          consumed_quantity: 1,
          remaining_quantity: 4,
        },
        {
          ...inventoryItems[0]!,
          id: 'inventory-available',
          expiry_date: '2026-03-21',
          quantity: 2,
          consumed_quantity: 0,
          remaining_quantity: 2,
        },
      ],
      recipes,
      referenceDate: '2026-03-20',
    });

    expect(summaries[0]?.inventoryItems.map((item) => item.id)).toEqual([
      'inventory-expired',
      'inventory-available',
    ]);
    expect(summaries[0]?.availableInventoryItems.map((item) => item.id)).toEqual(['inventory-available']);
    expect(summaries[0]?.quantitySummaries.map((item) => item.label)).toEqual(['2 个']);
  });

  it('groups ingredients by their primary storage location', () => {
    const summaries = buildIngredientSummaries({
      ingredients,
      inventoryItems,
      recipes,
      referenceDate: '2026-03-20',
    });
    const groups = buildStorageGroups(summaries);

    expect(groups.map((group) => group.label)).toEqual(['冷藏', '常温']);
    expect(groups[0]?.items[0]?.ingredient.name).toBe('番茄');
    expect(groups[1]?.items[0]?.ingredient.name).toBe('面粉');
  });

  it('builds inventory storage overview cards with aggregated counts and tone', () => {
    const summaries = buildIngredientSummaries({
      ingredients,
      inventoryItems,
      recipes,
      referenceDate: '2026-03-20',
    });
    const overview = buildInventoryStorageOverview(summaries);

    expect(overview.map((item) => item.label)).toEqual(['冷藏', '冷冻', '常温']);
    expect(overview[0]).toMatchObject({
      ingredientCount: 1,
      totalBatches: 1,
      alertCount: 1,
      tone: 'danger',
    });
    expect(overview[1]).toMatchObject({
      ingredientCount: 0,
      totalBatches: 0,
      alertCount: 0,
      tone: 'muted',
    });
    expect(overview[2]).toMatchObject({
      ingredientCount: 1,
      totalBatches: 2,
      alertCount: 0,
      tone: 'stable',
    });
  });

  it('classifies inventory card states for danger, warning, empty and stable inventory', () => {
    const baseSummaries = buildIngredientSummaries({
      ingredients,
      inventoryItems,
      recipes,
      referenceDate: '2026-03-20',
    });
    const tomato = baseSummaries.find((item) => item.ingredient.id === 'ingredient-tomato');
    const flour = baseSummaries.find((item) => item.ingredient.id === 'ingredient-flour');

    expect(buildInventoryCardStatus(tomato!)).toMatchObject({
      label: '临期或过期',
      tone: 'danger',
      priority: 3,
    });
    expect(buildInventoryCardStatus(flour!)).toMatchObject({
      label: '库存正常',
      tone: 'stable',
      priority: 0,
    });

    const lowStockSummaries = buildIngredientSummaries({
      ingredients: [
        {
          ...ingredients[1],
          id: 'ingredient-yogurt',
          name: '酸奶',
          category: '蛋奶',
          default_unit: '瓶',
          unit_conversions: [],
          default_storage: '冷藏',
          default_low_stock_threshold: 2,
        },
      ],
      inventoryItems: [
        {
          id: 'inventory-yogurt-1',
          family_id: 'family-1',
          ingredient_id: 'ingredient-yogurt',
          ingredient_name: '酸奶',
          quantity: 1,
          unit: '瓶',
          status: 'fresh',
          purchase_date: '2026-03-20',
          expiry_date: null,
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 2,
          created_at: '2026-03-20T10:00:00Z',
          updated_at: '2026-03-20T10:00:00Z',
          row_version: 1,
        },
      ],
      recipes: [],
      referenceDate: '2026-03-20',
    });

    expect(buildInventoryCardStatus(lowStockSummaries[0]!)).toMatchObject({
      label: '库存偏低',
      tone: 'warning',
      priority: 2,
    });

    const emptySummaries = buildIngredientSummaries({
      ingredients,
      inventoryItems: [],
      recipes,
      referenceDate: '2026-03-20',
    });

    expect(buildInventoryCardStatus(emptySummaries[0]!)).toMatchObject({
      label: '还没有可用库存',
      tone: 'empty',
    });
  });

  it('builds inventory card presentation copy for stable, warning and empty inventory', () => {
    const baseSummaries = buildIngredientSummaries({
      ingredients,
      inventoryItems,
      recipes,
      referenceDate: '2026-03-20',
    });
    const tomato = baseSummaries.find((item) => item.ingredient.id === 'ingredient-tomato');
    const flour = baseSummaries.find((item) => item.ingredient.id === 'ingredient-flour');
    const restockDate = formatDate('2026-03-20');
    const tomatoExpiryDate = formatDate('2026-03-21');

    expect(buildInventoryCardPresentation(flour!, '2026-03-20')).toMatchObject({
          headline: '2500 g',
      secondary: `最近补货 ${restockDate} · 没有设置保质期`,
      footerNote: `最近补货 ${restockDate}，库存正常。`,
      hasExpiryInfo: false,
      expiryLabel: null,
      expiryDateLabel: null,
      expiryTone: null,
    });
    expect(buildInventoryCardPresentation(tomato!, '2026-03-20')).toMatchObject({
      headline: '2 个',
      secondary: `最近补货 ${restockDate} · 最早 ${tomatoExpiryDate} 到期`,
      footerNote: expect.stringContaining('当前有 1 条提醒'),
      hasExpiryInfo: true,
      expiryLabel: '距到期 1 天',
      expiryDateLabel: tomatoExpiryDate,
      expiryTone: 'danger',
    });

    const emptySummaries = buildIngredientSummaries({
      ingredients,
      inventoryItems: [],
      recipes,
      referenceDate: '2026-03-20',
    });

    expect(buildInventoryCardPresentation(emptySummaries[0]!, '2026-03-20')).toMatchObject({
      headline: '还没有库存',
      secondary: '还没有库存，适合先补充第一批',
      footerNote: expect.stringContaining('当前有 1 条提醒'),
      hasExpiryInfo: false,
      expiryLabel: null,
      expiryDateLabel: null,
      expiryTone: null,
    });
  });

  it('sorts inventory summaries by expiry with undated inventory last', () => {
    const summaries = buildIngredientSummaries({
      ingredients,
      inventoryItems,
      recipes,
      referenceDate: '2026-03-20',
    });

    expect(sortInventorySummariesByExpiry(summaries).map((item) => item.ingredient.id)).toEqual([
      'ingredient-tomato',
      'ingredient-flour',
    ]);
  });

  it('keeps storage overview counts aligned with alerted inventory groups', () => {
    const summaries = buildIngredientSummaries({
      ingredients,
      inventoryItems,
      recipes,
      referenceDate: '2026-03-20',
    });
    const alertedSummaries = summaries.filter((item) => item.alerts.length > 0);
    const overview = buildInventoryStorageOverview(alertedSummaries);
    const groups = buildStorageGroups(alertedSummaries);
    const refrigeratedOverview = overview.find((item) => item.key === '冷藏');
    const refrigeratedGroup = groups.find((item) => item.key === '冷藏');

    expect(refrigeratedOverview).toMatchObject({
      ingredientCount: refrigeratedGroup?.items.length,
      totalBatches: refrigeratedGroup?.totalBatches,
      alertCount: refrigeratedGroup?.alertCount,
    });

    const customSummaries = buildIngredientSummaries({
      ingredients: [
        {
          ...ingredients[0],
          id: 'ingredient-custom-storage',
          name: '橄榄油',
          default_storage: '阴凉柜',
        },
      ],
      inventoryItems: [],
      recipes,
      referenceDate: '2026-03-20',
    });
    const customOverview = buildInventoryStorageOverview(customSummaries);
    expect(customOverview.find((item) => item.key === '阴凉柜')?.ingredientCount).toBe(1);
  });

  it('builds expiry badge copy for overdue, today and upcoming inventory', () => {
    const expiryIngredient: Ingredient = {
      ...ingredients[0],
      id: 'ingredient-expiry',
      name: '牛奶',
      default_unit: '盒',
      default_storage: '冷藏',
      default_low_stock_threshold: null,
    };

    const overdueSummaries = buildIngredientSummaries({
      ingredients: [expiryIngredient],
      inventoryItems: [
        {
          id: 'inventory-expiry-overdue',
          family_id: 'family-1',
          ingredient_id: 'ingredient-expiry',
          ingredient_name: '牛奶',
          quantity: 1,
          unit: '盒',
          status: 'fresh',
          purchase_date: '2026-03-18',
          expiry_date: '2026-03-18',
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-03-18T10:00:00Z',
          updated_at: '2026-03-20T10:00:00Z',
          row_version: 1,
        },
      ],
      recipes: [],
      referenceDate: '2026-03-20',
    });

    expect(buildInventoryCardPresentation(overdueSummaries[0]!, '2026-03-20')).toMatchObject({
      headline: '当前无可用库存',
      secondary: `最近补货 ${formatDate('2026-03-18')} · 当前无可用库存`,
      footerNote: '当前有 1 条提醒，请先处理过期库存。',
      hasExpiryInfo: true,
      expiryLabel: '已过期 2 天',
      expiryDateLabel: formatDate('2026-03-18'),
      expiryTone: 'danger',
    });

    const todaySummaries = buildIngredientSummaries({
      ingredients: [expiryIngredient],
      inventoryItems: [
        {
          id: 'inventory-expiry-today',
          family_id: 'family-1',
          ingredient_id: 'ingredient-expiry',
          ingredient_name: '牛奶',
          quantity: 1,
          unit: '盒',
          status: 'fresh',
          purchase_date: '2026-03-20',
          expiry_date: '2026-03-20',
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-03-20T10:00:00Z',
          updated_at: '2026-03-20T10:00:00Z',
          row_version: 1,
        },
      ],
      recipes: [],
      referenceDate: '2026-03-20',
    });

    const todayPresentation = buildInventoryCardPresentation(todaySummaries[0]!, '2026-03-20');
    expect(todayPresentation).toMatchObject({
      headline: '1 盒',
      secondary: `最近补货 ${formatDate('2026-03-20')} · 最早 ${formatDate('2026-03-20')} 到期`,
      footerNote: '当前有 1 条提醒，建议优先处理。',
      hasExpiryInfo: true,
      expiryLabel: '今天到期',
      expiryDateLabel: formatDate('2026-03-20'),
      expiryTone: 'danger',
    });
    expect(todayPresentation.footerNote).not.toContain('请先处理过期库存');

    const upcomingSummaries = buildIngredientSummaries({
      ingredients: [expiryIngredient],
      inventoryItems: [
        {
          id: 'inventory-expiry-upcoming',
          family_id: 'family-1',
          ingredient_id: 'ingredient-expiry',
          ingredient_name: '牛奶',
          quantity: 1,
          unit: '盒',
          status: 'fresh',
          purchase_date: '2026-03-20',
          expiry_date: '2026-03-23',
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-03-20T10:00:00Z',
          updated_at: '2026-03-20T10:00:00Z',
          row_version: 1,
        },
      ],
      recipes: [],
      referenceDate: '2026-03-20',
    });

    expect(buildInventoryCardPresentation(upcomingSummaries[0]!, '2026-03-20')).toMatchObject({
      headline: '1 盒',
      secondary: `最近补货 ${formatDate('2026-03-20')} · 最早 ${formatDate('2026-03-23')} 到期`,
      hasExpiryInfo: true,
      expiryLabel: '距到期 3 天',
      expiryDateLabel: formatDate('2026-03-23'),
      expiryTone: 'warning',
    });
  });

  it('builds disposable expired inventory items from overdue batches with remaining quantity only', () => {
    const summaries = buildIngredientSummaries({
      ingredients: [ingredients[0]!],
      inventoryItems: [
        {
          ...inventoryItems[0]!,
          id: 'inventory-expired-remaining',
          ingredient_id: 'ingredient-tomato',
          ingredient_name: '番茄',
          expiry_date: '2026-03-18',
          quantity: 5,
          consumed_quantity: 2,
          remaining_quantity: 3,
        },
        {
          ...inventoryItems[0]!,
          id: 'inventory-expired-empty',
          ingredient_id: 'ingredient-tomato',
          ingredient_name: '番茄',
          expiry_date: '2026-03-17',
          quantity: 2,
          consumed_quantity: 2,
          remaining_quantity: 0,
        },
        {
          ...inventoryItems[0]!,
          id: 'inventory-expiring-today',
          ingredient_id: 'ingredient-tomato',
          ingredient_name: '番茄',
          expiry_date: '2026-03-20',
          quantity: 1,
          consumed_quantity: 0,
          remaining_quantity: 1,
        },
        {
          ...inventoryItems[0]!,
          id: 'inventory-future',
          ingredient_id: 'ingredient-tomato',
          ingredient_name: '番茄',
          expiry_date: '2026-03-22',
          quantity: 1,
          consumed_quantity: 0,
          remaining_quantity: 1,
        },
        {
          ...inventoryItems[0]!,
          id: 'inventory-no-expiry',
          ingredient_id: 'ingredient-tomato',
          ingredient_name: '番茄',
          expiry_date: null,
          quantity: 1,
          consumed_quantity: 0,
          remaining_quantity: 1,
        },
      ],
      recipes: [],
      referenceDate: '2026-03-20',
    });

    expect(buildDisposableExpiredInventoryItems(summaries[0]!, '2026-03-20')).toEqual([
      expect.objectContaining({
        id: 'inventory-expired-remaining',
        remainingQuantity: 3,
        remainingLabel: '3 个',
        expiryDate: '2026-03-18',
        rowVersion: 4,
      }),
    ]);
    expect(countDisposableExpiredInventoryItems(summaries[0]!, '2026-03-20')).toBe(1);
  });

  it('shows core preset categories first and appends custom categories for filter chips', () => {
    const categoryFilters = buildIngredientCategoryFilters([
      ...ingredients,
      {
        ...ingredients[0],
        id: 'ingredient-sesame',
        name: '芝麻酱',
        category: '酱料',
      },
      {
        ...ingredients[0],
        id: 'ingredient-seaweed',
        name: '海苔',
        category: '海味',
      },
    ]);

    expect(categoryFilters).toEqual([
      '蔬菜',
      '肉类',
      '水产',
      '蛋奶',
      '调料',
      '水果',
      '主食',
      '豆制品',
      '干货',
      '其他',
      '酱料',
      '海味',
    ]);
    expect(getIngredientCategoryPreset('水产')).toMatchObject({
      label: '水产',
      defaultUnit: '块',
      defaultStorage: '冷冻',
    });
    expect(getIngredientCategoryPreset('其他')).toMatchObject({
      label: '其他',
      defaultUnit: '份',
      defaultStorage: '常温',
    });
  });

  it('shows seasoning in the editor category presets', () => {
    expect(getIngredientEditorCategoryPresets().map((item) => item.label)).toEqual([
      '蔬菜',
      '肉类',
      '水产',
      '蛋奶',
      '调料',
      '水果',
      '主食',
      '豆制品',
      '干货',
      '其他',
    ]);
    expect(getIngredientCategoryPreset('调料')).toMatchObject({
      label: '调料',
      defaultStorage: '常温',
      quantityTrackingMode: 'not_track_quantity',
      icon: 'seasoning',
    });
  });

  it('combines search and category filter for ingredient archives', () => {
    const summaries = buildIngredientSummaries({
      ingredients,
      inventoryItems,
      recipes,
      referenceDate: '2026-03-20',
    });

    expect(filterIngredientSummaries(summaries, '', '蔬菜').map((item) => item.ingredient.name)).toEqual(['番茄']);
    expect(filterIngredientSummaries(summaries, '面', '蔬菜')).toEqual([]);
    expect(filterIngredientSummaries(summaries, '面', '干货').map((item) => item.ingredient.name)).toEqual(['面粉']);
  });

  it('deduplicates 调味 into 调料 in category filters and matches both under 调料', () => {
    const saltIngredient: Ingredient = {
      ...ingredients[0]!,
      id: 'ingredient-salt',
      name: '海盐',
      category: '调味',
    };
    const filters = buildIngredientCategoryFilters([saltIngredient]);
    expect(filters).toContain('调料');
    expect(filters).not.toContain('调味');

    const summaries = buildIngredientSummaries({
      ingredients: [saltIngredient],
      inventoryItems: [],
      recipes: [],
      referenceDate: '2026-03-20',
    });
    expect(filterIngredientSummaries(summaries, '', '调料').map((item) => item.ingredient.name)).toEqual(['海盐']);
  });

  it('keeps semantic catalog matches that do not match local text', () => {
    const summaries = buildIngredientSummaries({
      ingredients,
      inventoryItems,
      recipes,
      referenceDate: '2026-03-20',
    });

    expect(filterIngredientSummaries(summaries, '西红柿', 'all')).toEqual([]);
    expect(filterIngredientSummaries(summaries, '西红柿', 'all', ['ingredient-tomato']).map((item) => item.ingredient.name)).toEqual(['番茄']);
  });

  it('uses backend catalog search order before default alert ordering', () => {
    const searchIngredients: Ingredient[] = [
      {
        ...ingredients[0]!,
        id: 'ingredient-alert',
        name: '番茄',
        notes: '',
      },
      {
        ...ingredients[1]!,
        id: 'ingredient-oil',
        name: '食用油',
        category: '调料',
        notes: '',
      },
      {
        ...ingredients[1]!,
        id: 'ingredient-soy-sauce',
        name: '酱油',
        category: '调料',
        notes: '',
      },
    ];
    const searchInventoryItems: InventoryItem[] = [
      {
        ...inventoryItems[0]!,
        id: 'inventory-alert',
        ingredient_id: 'ingredient-alert',
        ingredient_name: '番茄',
      },
    ];
    const summaries = buildIngredientSummaries({
      ingredients: searchIngredients,
      inventoryItems: searchInventoryItems,
      recipes: [],
      referenceDate: '2026-03-20',
    });

    expect(summaries.map((item) => item.ingredient.name)[0]).toBe('番茄');
    expect(
      filterIngredientSummaries(summaries, '油', 'all', [
        'ingredient-oil',
        'ingredient-soy-sauce',
        'ingredient-alert',
      ]).map((item) => item.ingredient.name)
    ).toEqual(['食用油', '酱油', '番茄']);
  });

  it('keeps semantic inventory matches that do not match local text', () => {
    const summaries = buildIngredientSummaries({
      ingredients,
      inventoryItems,
      recipes,
      referenceDate: '2026-03-20',
    });

    expect(filterIngredientSummariesForInventory(summaries, '西红柿')).toEqual([]);
    expect(
      filterIngredientSummariesForInventory(summaries, '西红柿', ['ingredient-tomato']).map(
        (item) => item.ingredient.name
      )
    ).toEqual(['番茄']);
  });

  it('builds shopping cards with exact archive matching and pending priority order', () => {
    const summaries = buildIngredientSummaries({
      ingredients,
      inventoryItems,
      recipes,
      referenceDate: '2026-03-20',
    });
    const cards = buildShoppingCards(shoppingItems.filter((item) => !item.done), summaries);

    expect(cards.map((card) => card.shoppingItem.id)).toEqual([
      'shopping-tomato',
      'shopping-flour',
      'shopping-cola',
    ]);
    expect(cards[0]).toMatchObject({
      title: '番茄',
      isLinked: true,
      hasAttention: true,
      sourceLabel: '关联食材',
      statusTone: 'danger',
      subline: '补充本周家常菜库存',
      contextTags: ['蔬菜', '冷藏', '库存 2 个'],
    });
    expect(cards[1]).toMatchObject({
      title: '面粉',
      isLinked: true,
      hasAttention: false,
      inventoryLabel: '2500 g',
    });
    expect(cards[2]).toMatchObject({
      title: '可乐',
      isLinked: false,
      sourceLabel: '其他采购',
      inventoryLabel: '还没有选择食材',
      contextTags: ['其他采购', '还没有选择食材', '买回后可补充库存'],
    });
  });

  it('does not describe linked ingredients without inventory records as stable', () => {
    const summaries = buildIngredientSummaries({
      ingredients: [ingredients[1]!],
      inventoryItems: [],
      recipes: [],
      referenceDate: '2026-03-20',
    });
    const cards = buildShoppingCards(
      [
        {
          ...shoppingItems[1]!,
          ingredient_id: 'ingredient-flour',
        },
      ],
      summaries
    );

    expect(cards[0]).toMatchObject({
      inventoryLabel: '还没有库存',
      statusLabel: '还没有可用库存',
      statusTone: 'muted',
    });
  });

  it('keeps a linked shopping card dangerous when only expired remaining batches exist', () => {
    const tomato = ingredients[0]!;
    const summaries = buildIngredientSummaries({
      ingredients: [tomato],
      inventoryItems: [
        {
          ...inventoryItems[0]!,
          id: 'inventory-expired-tomato',
          ingredient_id: tomato.id,
          ingredient_name: tomato.name,
          quantity: 2,
          remaining_quantity: 2,
          expiry_date: '2026-03-19',
        },
      ],
      recipes: [],
      referenceDate: '2026-03-20',
    });
    const cards = buildShoppingCards(
      [
        {
          ...shoppingItems[0]!,
          ingredient_id: tomato.id,
          title: tomato.name,
        },
      ],
      summaries,
    );

    expect(summaries[0]?.quantitySummaries).toEqual([]);
    expect(cards[0]).toMatchObject({
      inventoryLabel: '当前无可用库存',
      statusLabel: '临期或过期',
      statusTone: 'danger',
    });
  });

  it('builds food-linked shopping cards and makes them searchable by category and storage', () => {
    const summaries = buildIngredientSummaries({
      ingredients,
      inventoryItems,
      recipes,
      referenceDate: '2026-03-20',
    });
    const yogurt: Food = {
      id: 'food-yogurt',
      family_id: 'family-1',
      name: '希腊酸奶',
      type: 'readyMade',
      category: '乳品',
      flavor_tags: [],
      scene_tags: [],
      suitable_meal_types: ['breakfast'],
      source_name: '',
      purchase_source: '超市',
      scene: '',
      images: [],
      notes: '',
      routine_note: '',
      price: null,
      rating: null,
      repurchase: null,
      expiry_date: null,
      stock_quantity: 0,
      stock_unit: '盒',
      storage_location: '冷藏',
      favorite: false,
      recipe_id: null,
      row_version: 1,
      created_at: '2026-03-20T10:00:00Z',
      updated_at: '2026-03-20T10:00:00Z',
    };
    const item: ShoppingListItem = {
      id: 'shopping-yogurt',
      family_id: 'family-1',
      ingredient_id: null,
      food_id: yogurt.id,
      target_type: 'food',
      title: '希腊酸奶',
      quantity: 3,
      unit: '盒',
      quantity_mode: 'track_quantity',
      display_label: null,
      reason: '补充成品库存',
      done: false,
      row_version: 1,
      created_at: '2026-03-20T10:00:00Z',
      updated_at: '2026-03-20T10:00:00Z',
    };

    const cards = buildShoppingCards([item], summaries, { foods: [yogurt] });

    expect(cards[0]).toMatchObject({
      title: '希腊酸奶',
      isLinked: true,
      linkedFood: yogurt,
      sourceLabel: '成品速食',
      inventoryLabel: '还没有库存',
      contextTags: ['乳品', '冷藏', '库存 还没有库存'],
      statusLabel: '需要补充库存',
    });
    expect(filterShoppingCards(cards, '乳品', 'linked').map((card) => card.shoppingItem.id)).toEqual(['shopping-yogurt']);
    expect(filterShoppingCards(cards, '冷藏', 'linked').map((card) => card.shoppingItem.id)).toEqual(['shopping-yogurt']);
  });

  it('builds shopping overview counts and combines focus with search filtering', () => {
    const summaries = buildIngredientSummaries({
      ingredients,
      inventoryItems,
      recipes,
      referenceDate: '2026-03-20',
    });
    const cards = buildShoppingCards(shoppingItems.filter((item) => !item.done), summaries);
    const overview = buildShoppingOverview(cards);

    expect(overview).toEqual([
      expect.objectContaining({ key: 'all', count: 3 }),
      expect.objectContaining({ key: 'attention', count: 1 }),
      expect.objectContaining({ key: 'linked', count: 2 }),
      expect.objectContaining({ key: 'freeform', count: 1 }),
    ]);
    expect(filterShoppingCards(cards, '干货', 'linked').map((card) => card.shoppingItem.id)).toEqual([
      'shopping-flour',
    ]);
    expect(filterShoppingCards(cards, '周末', 'freeform').map((card) => card.shoppingItem.id)).toEqual([
      'shopping-cola',
    ]);
    expect(filterShoppingCards(cards, '番茄', 'attention').map((card) => card.shoppingItem.id)).toEqual([
      'shopping-tomato',
    ]);
  });


  it('builds full priority surface rows from InventoryActionGroup once per ingredient', () => {
    const tomato: Ingredient = {
      ...ingredients[0]!,
      id: 'ingredient-tomato-priority',
      name: '番茄',
      default_low_stock_threshold: null,
    };
    const milk: Ingredient = {
      ...ingredients[0]!,
      id: 'ingredient-milk-priority',
      name: '牛奶',
      default_unit: '盒',
      default_low_stock_threshold: null,
    };
    const yogurt: Ingredient = {
      ...ingredients[0]!,
      id: 'ingredient-yogurt-priority',
      name: '酸奶',
      default_unit: '瓶',
      default_low_stock_threshold: 3,
    };
    const groups = buildIngredientPriorityActionGroups({
      ingredients: [tomato, milk, yogurt],
      inventoryItems: [
        {
          id: 'inventory-tomato-a',
          family_id: 'family-1',
          ingredient_id: tomato.id,
          ingredient_name: tomato.name,
          quantity: 2,
          remaining_quantity: 2,
          unit: '个',
          status: 'fresh',
          purchase_date: '2026-03-10',
          expiry_date: '2026-03-18',
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-03-10T10:00:00Z',
          updated_at: '2026-03-10T10:00:00Z',
          row_version: 1,
        },
        {
          id: 'inventory-tomato-b',
          family_id: 'family-1',
          ingredient_id: tomato.id,
          ingredient_name: tomato.name,
          quantity: 1,
          remaining_quantity: 1,
          unit: '个',
          status: 'fresh',
          purchase_date: '2026-03-19',
          expiry_date: '2026-03-20',
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-03-19T10:00:00Z',
          updated_at: '2026-03-19T10:00:00Z',
          row_version: 1,
        },
        {
          id: 'inventory-milk-later',
          family_id: 'family-1',
          ingredient_id: milk.id,
          ingredient_name: milk.name,
          quantity: 1,
          remaining_quantity: 1,
          unit: '盒',
          status: 'fresh',
          purchase_date: '2026-03-20',
          expiry_date: '2026-03-26',
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-03-20T10:00:00Z',
          updated_at: '2026-03-20T10:00:00Z',
          row_version: 1,
        },
        {
          id: 'inventory-yogurt-low',
          family_id: 'family-1',
          ingredient_id: yogurt.id,
          ingredient_name: yogurt.name,
          quantity: 1,
          remaining_quantity: 1,
          unit: '瓶',
          status: 'fresh',
          purchase_date: '2026-03-20',
          expiry_date: null,
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 99,
          created_at: '2026-03-20T10:00:00Z',
          updated_at: '2026-03-20T10:00:00Z',
          row_version: 1,
        },
      ],
      shoppingItems: [],
      referenceDate: '2026-03-20',
    });

    const rows = buildPrioritySurfaceRows(groups);
    expect(rows.map((row) => row.group.ingredientName)).toEqual(['番茄', '酸奶', '牛奶']);
    expect(rows.every((row) => row.group.kind === 'expiry' || row.group.kind === 'low_stock')).toBe(true);
    expect(rows.find((row) => row.group.ingredientName === '番茄')?.group).toMatchObject({
      kind: 'expiry',
      severity: 'expired',
      totalBatchCount: 2,
      primaryAction: 'manage_expiry',
    });
    expect(rows.find((row) => row.group.ingredientName === '牛奶')?.group).toMatchObject({
      kind: 'expiry',
      severity: 'expires_later',
      primaryAction: 'manage_expiry',
    });
    expect(rows.find((row) => row.group.ingredientName === '酸奶')?.group).toMatchObject({
      kind: 'low_stock',
      primaryAction: 'add_shopping',
      ingredientId: yogurt.id,
    });
    // Full priority surface keeps 4-7 day groups; one row per ingredient.
    expect(rows.filter((row) => row.group.ingredientId === tomato.id)).toHaveLength(1);
    expect(JSON.stringify(rows)).not.toMatch(/Home[A-Z]/);
  });

  it('keeps snoozed batches out of priority and uses one alert per shared group', () => {
    const tomato: Ingredient = {
      ...ingredients[0]!,
      id: 'ingredient-tomato-snooze',
      name: '番茄',
      default_low_stock_threshold: null,
    };
    const alerts = buildIngredientAlerts(
      [
        {
          id: 'inventory-tomato-snoozed',
          family_id: 'family-1',
          ingredient_id: tomato.id,
          ingredient_name: tomato.name,
          quantity: 2,
          remaining_quantity: 2,
          unit: '个',
          status: 'fresh',
          purchase_date: '2026-03-10',
          expiry_date: '2026-03-18',
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-03-10T10:00:00Z',
          updated_at: '2026-03-10T10:00:00Z',
          row_version: 1,
          expiry_alert_snoozed_until: '2026-03-25',
        },
        {
          id: 'inventory-tomato-active',
          family_id: 'family-1',
          ingredient_id: tomato.id,
          ingredient_name: tomato.name,
          quantity: 1,
          remaining_quantity: 1,
          unit: '个',
          status: 'fresh',
          purchase_date: '2026-03-19',
          expiry_date: '2026-03-22',
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-03-19T10:00:00Z',
          updated_at: '2026-03-19T10:00:00Z',
          row_version: 1,
        },
      ],
      [tomato],
      '2026-03-20'
    );

    expect(alerts).toEqual([
      expect.objectContaining({
        kind: 'expiry',
        ingredientId: tomato.id,
        severity: 'expires_soon',
      }),
    ]);
    expect(alerts).toHaveLength(1);
  });

  it('keeps actionable card state even when the decorative date badge is neutral', () => {
    const milk: Ingredient = {
      ...ingredients[0]!,
      id: 'ingredient-milk-badge',
      name: '牛奶',
      default_unit: '盒',
      default_low_stock_threshold: null,
    };
    const summaries = buildIngredientSummaries({
      ingredients: [milk],
      inventoryItems: [
        {
          id: 'inventory-milk-badge',
          family_id: 'family-1',
          ingredient_id: milk.id,
          ingredient_name: milk.name,
          quantity: 1,
          remaining_quantity: 1,
          unit: '盒',
          status: 'fresh',
          purchase_date: '2026-03-20',
          expiry_date: '2026-03-27',
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-03-20T10:00:00Z',
          updated_at: '2026-03-20T10:00:00Z',
          row_version: 1,
        },
      ],
      recipes: [],
      referenceDate: '2026-03-20',
    });
    const summary = summaries[0]!;
    const status = buildInventoryCardStatus(summary);
    const presentation = buildInventoryCardPresentation(summary, '2026-03-20');

    expect(summary.alerts).toEqual([
      expect.objectContaining({ kind: 'expiry', severity: 'expires_later' }),
    ]);
    expect(status.tone).not.toBe('stable');
    expect(status.priority).toBeGreaterThan(0);
    // Decorative badge may be neutral/warning for day 7; it must not force calm status.
    expect(presentation.expiryTone === 'neutral' || presentation.expiryTone === 'warning').toBe(true);
    expect(status.tone === 'warning' || status.tone === 'danger').toBe(true);
  });

  it('maps low-stock priority rows to stable ingredient shopping bindings', () => {
    const yogurt: Ingredient = {
      ...ingredients[0]!,
      id: 'ingredient-yogurt-shop',
      name: '酸奶',
      default_unit: '瓶',
      default_low_stock_threshold: 3,
    };
    const groups = buildIngredientPriorityActionGroups({
      ingredients: [yogurt],
      inventoryItems: [
        {
          id: 'inventory-yogurt-shop',
          family_id: 'family-1',
          ingredient_id: yogurt.id,
          ingredient_name: yogurt.name,
          quantity: 1,
          remaining_quantity: 1,
          unit: '瓶',
          status: 'fresh',
          purchase_date: '2026-03-20',
          expiry_date: null,
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 99,
          created_at: '2026-03-20T10:00:00Z',
          updated_at: '2026-03-20T10:00:00Z',
          row_version: 1,
        },
      ],
      shoppingItems: [],
      referenceDate: '2026-03-20',
    });
    const rows = buildPrioritySurfaceRows(groups);
    expect(rows).toHaveLength(1);
    expect(rows[0]!.group).toMatchObject({
      kind: 'low_stock',
      ingredientId: yogurt.id,
      primaryAction: 'add_shopping',
    });
    expect(rows[0]!.shoppingBinding).toEqual({
      ingredientId: yogurt.id,
      ingredientName: yogurt.name,
      reason: '库存不足',
    });
  });

  it('uses the shared seven-day action window instead of the old two-day rule', () => {
    const milk: Ingredient = {
      ...ingredients[0]!,
      id: 'ingredient-milk',
      name: '牛奶',
      default_unit: '盒',
      default_low_stock_threshold: null,
    };
    const alerts = buildIngredientAlerts(
      [
        {
          id: 'inventory-milk-later',
          family_id: 'family-1',
          ingredient_id: milk.id,
          ingredient_name: milk.name,
          quantity: 1,
          remaining_quantity: 1,
          unit: '盒',
          status: 'fresh',
          purchase_date: '2026-03-20',
          expiry_date: '2026-03-26',
          storage_location: '冷藏',
          notes: '',
          low_stock_threshold: 0,
          created_at: '2026-03-20T10:00:00Z',
          updated_at: '2026-03-20T10:00:00Z',
          row_version: 1,
        },
      ],
      [milk],
      '2026-03-20'
    );

    expect(alerts).toEqual([
      expect.objectContaining({
        kind: 'expiry',
        ingredientName: '牛奶',
        severity: 'expires_later',
      }),
    ]);
  });

  it('isolates ingredient summaries, batch groups, and priority actions from food inventory batches', () => {
    const tomato = ingredients[0]!;
    const mixedInventory: InventoryItem[] = [
      {
        id: 'inv-tomato-1',
        family_id: 'family-1',
        target_type: 'ingredient',
        ingredient_id: tomato.id,
        ingredient_name: tomato.name,
        quantity: 3,
        remaining_quantity: 3,
        unit: tomato.default_unit,
        status: 'fresh',
        purchase_date: '2026-03-19',
        expiry_date: '2026-03-22',
        storage_location: '冷藏',
        notes: '',
        low_stock_threshold: 0,
        created_at: '2026-03-19T10:00:00Z',
        updated_at: '2026-03-19T10:00:00Z',
        row_version: 1,
      },
      {
        id: 'inv-food-milk-1',
        family_id: 'family-1',
        target_type: 'food',
        ingredient_id: null,
        ingredient_name: '',
        food_id: 'food-milk',
        food_name: '巴氏鲜牛奶',
        quantity: 2,
        remaining_quantity: 2,
        unit: '盒',
        status: 'fresh',
        purchase_date: '2026-03-18',
        expiry_date: '2026-03-19',
        storage_location: '冷藏',
        notes: '',
        low_stock_threshold: 0,
        created_at: '2026-03-18T10:00:00Z',
        updated_at: '2026-03-18T10:00:00Z',
        row_version: 1,
      },
    ];

    const summaries = buildIngredientSummaries({
      ingredients: [tomato],
      inventoryItems: mixedInventory,
      recipes: [],
      referenceDate: '2026-03-20',
    });
    expect(summaries).toHaveLength(1);
    expect(summaries[0]!.inventoryItems.map((item) => item.id)).toEqual(['inv-tomato-1']);

    const batchGroups = buildInventoryBatchGroups({
      ingredients: [tomato],
      inventoryItems: mixedInventory,
      referenceDate: '2026-03-20',
    });
    expect(batchGroups.flatMap((group) => group.items.map((item) => item.id))).toEqual(['inv-tomato-1']);

    const priorityGroups = buildIngredientPriorityActionGroups({
      ingredients: [tomato],
      inventoryItems: mixedInventory,
      referenceDate: '2026-03-20',
    });
    expect(priorityGroups.map((group) => group.id)).toEqual([`expiry:${tomato.id}`]);

    const unifiedPriorityGroups = buildIngredientPriorityActionGroups({
      ingredients: [tomato],
      foods: [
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
          created_at: '2026-03-18T10:00:00Z',
          updated_at: '2026-03-18T10:00:00Z',
        },
      ],
      inventoryItems: mixedInventory,
      referenceDate: '2026-03-20',
    });
    expect(unifiedPriorityGroups.map((group) => group.id)).toEqual(['expiry:food:food-milk', `expiry:${tomato.id}`]);
  });
});
