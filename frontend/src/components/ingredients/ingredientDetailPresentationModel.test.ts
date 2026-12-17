import { describe, expect, it } from 'vitest';
import type { Ingredient, InventoryItem, Recipe } from '../../api/types';
import type { IngredientSummaryViewModel } from './workspaceModel';
import {
  buildIngredientBatchViewModels,
  buildIngredientRuleRows,
  buildIngredientStockSpotlight,
  buildRelatedRecipeCards,
  getIngredientStorageTone,
} from './ingredientDetailPresentationModel';

function makeIngredient(overrides: Partial<Ingredient> = {}): Ingredient {
  return {
    id: 'ing-1',
    family_id: 'fam-1',
    name: '奥尔良腌料',
    category: '调料',
    default_unit: '袋',
    unit_conversions: [],
    quantity_tracking_mode: 'not_track_quantity',
    default_storage: '常温',
    default_expiry_mode: 'none',
    default_expiry_days: null,
    default_low_stock_threshold: null,
    notes: '',
    image: null,
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-16T00:00:00Z',
    ...overrides,
  };
}

function makeSummary(overrides: Partial<IngredientSummaryViewModel> = {}): IngredientSummaryViewModel {
  const ingredient = overrides.ingredient ?? makeIngredient();
  return {
    ingredient,
    inventoryItems: [],
    availableInventoryItems: [],
    inventoryState: null,
    alerts: [],
    quantitySummaries: [],
    hasMultipleUnits: false,
    primaryStorage: ingredient.default_storage || '常温',
    storageLocations: [ingredient.default_storage || '常温'],
    recipeReferences: [],
    latestPurchaseDate: null,
    latestUpdatedAt: ingredient.updated_at,
    confirmationStatus: 'never_confirmed',
    confirmationLabel: '从未确认',
    confirmationTone: 'neutral',
    lastConfirmedAt: null,
    ...overrides,
  };
}

describe('ingredientDetailPresentationModel', () => {
  it('uses neutral or danger semantics instead of green when out of stock or unconfirmed', () => {
    const unconfirmedSeasoning = buildIngredientStockSpotlight(makeSummary());
    expect(unconfirmedSeasoning.value).toBe('未确认');
    expect(unconfirmedSeasoning.tone).toBe('neutral');

    const absentSeasoning = buildIngredientStockSpotlight(
      makeSummary({
        inventoryState: {
          id: 'st-1',
          family_id: 'fam-1',
          ingredient_id: 'ing-1',
          availability_level: 'absent',
          inventory_status: 'fresh',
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
          row_version: 1,
          created_at: '2026-12-01T00:00:00Z',
          updated_at: '2026-12-01T00:00:00Z',
        },
      }),
    );
    expect(absentSeasoning.value).toBe('已用完');
    expect(absentSeasoning.tone).toBe('danger');

    const emptyTracked = buildIngredientStockSpotlight(
      makeSummary({
        ingredient: makeIngredient({
          name: '鸡翅中',
          quantity_tracking_mode: 'track_quantity',
          default_unit: 'g',
        }),
      }),
    );
    expect(emptyTracked.value).toBe('暂无库存');
    expect(emptyTracked.tone).toBe('neutral');
  });

  it('sorts batches by expiry urgency and computes remaining percentages accurately', () => {
    const ingredient = makeIngredient({
      id: 'ing-milk',
      name: '鲜牛奶',
      quantity_tracking_mode: 'track_quantity',
      default_unit: 'ml',
      default_storage: '冷藏',
    });
    const freshBatch: InventoryItem = {
      id: 'b-fresh',
      family_id: 'fam-1',
      ingredient_id: 'ing-milk',
      ingredient_name: '鲜牛奶',
      quantity: 1000,
      remaining_quantity: 800,
      consumed_quantity: 200,
      unit: 'ml',
      status: 'fresh',
      purchase_date: '2026-12-15',
      expiry_date: '2026-12-30',
      storage_location: '冷藏',
      notes: '',
      low_stock_threshold: 0,
      created_at: '2026-12-15T00:00:00Z',
      updated_at: '2026-12-15T00:00:00Z',
      row_version: 1,
    };
    const expiredBatch: InventoryItem = {
      ...freshBatch,
      id: 'b-expired',
      quantity: 1000,
      remaining_quantity: 500,
      consumed_quantity: 500,
      expiry_date: '2026-12-15',
    };
    const expiringBatch: InventoryItem = {
      ...freshBatch,
      id: 'b-expiring',
      quantity: 1000,
      remaining_quantity: 700,
      consumed_quantity: 300,
      expiry_date: '2026-12-19',
    };

    const batches = buildIngredientBatchViewModels(
      makeSummary({
        ingredient,
        inventoryItems: [freshBatch, expiringBatch, expiredBatch],
        availableInventoryItems: [freshBatch, expiringBatch],
      }),
      '2026-12-17',
    );

    expect(batches.map((b) => b.item.id)).toEqual(['b-expired', 'b-expiring', 'b-fresh']);
    expect(batches[0]!.tone).toBe('expired');
    expect(batches[0]!.statusLabel).toBe('已过期 2 天');
    expect(batches[0]!.percent).toBe(50);
    expect(batches[0]!.canConsume).toBe(false);
    expect(batches[1]!.tone).toBe('expiring');
    expect(batches[1]!.statusLabel).toBe('2 天后到期');
    expect(batches[1]!.percent).toBe(70);
    expect(batches[1]!.canConsume).toBe(true);
    expect(batches[2]!.tone).toBe('fresh');
    expect(batches[2]!.percent).toBe(80);
  });

  it('extracts matched ingredient quantity and prep time for related recipes', () => {
    const ingredient = makeIngredient({ id: 'ing-orleans', name: '奥尔良腌料', default_unit: '袋' });
    const recipes: Recipe[] = [
      {
        id: 'rec-1',
        family_id: 'fam-1',
        title: '空气炸锅奥尔良烤鸡翅',
        servings: 2,
        prep_minutes: 25,
        difficulty: 'easy',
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

    const cards = buildRelatedRecipeCards(
      makeSummary({
        ingredient,
        recipeReferences: [
          { id: 'rec-1', title: '空气炸锅奥尔良烤鸡翅' },
          { id: 'rec-missing', title: '嫩煎奥尔良鸡腿排' },
        ],
      }),
      recipes,
      (url) => url,
    );

    expect(cards[0]!.amountLabel).toBe('用料 35 g');
    expect(cards[0]!.metaLabel).toBe('25 分钟 · 2 人份');
    expect(cards[1]!.amountLabel).toBeNull();
    expect(cards[1]!.metaLabel).toBe('做菜时自动带出');
  });

  it('builds structured rule rows and maps storage tones', () => {
    const ingredient = makeIngredient({
      default_storage: '冷藏',
      default_unit: 'ml',
      quantity_tracking_mode: 'track_quantity',
      default_expiry_mode: 'days',
      default_expiry_days: 7,
      default_low_stock_threshold: 300,
      unit_conversions: [{ unit: '盒', ratio_to_default: 1000 }],
    });

    const rows = buildIngredientRuleRows(
      ingredient,
      () => '买后 7 天自动计算到期日',
      () => '低于 300 ml 时提醒',
    );
    expect(rows.map((r) => r.value)).toEqual(['冷藏', '买后 7 天', '低于 300 ml', '1 个换算']);
    expect(rows.every((r) => !r.muted)).toBe(true);
    expect(getIngredientStorageTone('冷藏')).toBe('fridge');
    expect(getIngredientStorageTone('冷冻')).toBe('frozen');
    expect(getIngredientStorageTone('常温')).toBe('room');
  });
});
