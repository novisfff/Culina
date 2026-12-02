import type { Food } from '../../api/types/food';
import type {
  Ingredient,
  IngredientInventoryState,
  InventoryItem,
  ShoppingListItem,
} from '../../api/types/inventory';
import { calendarDaysBetweenDateKeys } from '../../lib/date';
import {
  convertQuantityToDefaultUnit,
  getIngredientAvailableQuantityInDefault,
  getInventoryRemainingQuantity,
} from '../../lib/ingredientUnits';
import { tracksIngredientQuantity } from '../../lib/ingredientTracking';

export type InventoryActionTargetType = 'ingredient' | 'food';

const STOCK_MANAGED_FOOD_TYPES = new Set<Food['type']>(['readyMade', 'instant', 'packaged']);

export function isStockManagedFood(food: Pick<Food, 'type'>): boolean {
  return STOCK_MANAGED_FOOD_TYPES.has(food.type);
}

export function isIngredientInventoryItem(
  item: Pick<InventoryItem, 'target_type' | 'ingredient_id'>
): item is InventoryItem & { ingredient_id: string } {
  return item.target_type !== 'food' && Boolean(item.ingredient_id);
}

export function isFoodInventoryItem(
  item: Pick<InventoryItem, 'target_type' | 'food_id'>
): item is InventoryItem & { food_id: string } {
  return item.target_type === 'food' && Boolean(item.food_id);
}

export type InventoryExpiryTarget =
  | { targetKind: 'inventory_item'; inventoryItemId: string; expectedRowVersion: number }
  | {
      targetKind: 'ingredient_inventory_state';
      ingredientId: string;
      stateId: string;
      expectedRowVersion: number;
    };

export type InventoryActionBatch = {
  inventoryItemId: string;
  rowVersion: number;
  remainingQuantity: number;
  unit: string;
  storageLocation: string;
  purchaseDate: string;
  expiryDate: string;
  daysLeft: number;
  expiryAlertSnoozedUntil: string | null;
  expiryReviewedAt: string | null;
  expiryReviewedBy: string | null;
  target: InventoryExpiryTarget;
  presenceOnly?: boolean;
};

export type ExpiryInventoryActionGroup = {
  kind: 'expiry';
  id: string;
  targetType?: InventoryActionTargetType;
  ingredientId: string;
  ingredientName: string;
  foodId?: string | null;
  targetName?: string;
  severity: 'expired' | 'expires_today' | 'expires_soon' | 'expires_later';
  batches: InventoryActionBatch[];
  expiredBatchCount: number;
  todayBatchCount: number;
  soonBatchCount: number;
  laterBatchCount: number;
  totalBatchCount: number;
  quantityLabels: string[];
  storageLocations: string[];
  earliestExpiryDate: string | null;
  earliestDaysLeft: number | null;
  title: string;
  detail: string;
  primaryAction: 'manage_expiry';
  targetKind: InventoryExpiryTarget['targetKind'];
};

export type LowStockInventoryActionGroup = {
  kind: 'low_stock';
  id: string;
  targetType?: InventoryActionTargetType;
  ingredientId: string;
  ingredientName: string;
  foodId?: string | null;
  targetName?: string;
  availableQuantity: number;
  unit: string;
  threshold: number;
  title: string;
  detail: string;
  primaryAction: 'add_shopping';
};

export type InventoryActionGroup = ExpiryInventoryActionGroup | LowStockInventoryActionGroup;

export function getActionGroupTargetType(
  group: Pick<InventoryActionGroup, 'targetType' | 'foodId'>
): InventoryActionTargetType {
  return group.targetType === 'food' || Boolean(group.foodId) ? 'food' : 'ingredient';
}

export function getActionGroupTargetId(
  group: Pick<InventoryActionGroup, 'targetType' | 'foodId' | 'ingredientId'>
): string {
  return getActionGroupTargetType(group) === 'food' ? (group.foodId ?? '') : group.ingredientId;
}

export function getActionGroupTargetName(
  group: Pick<InventoryActionGroup, 'targetName' | 'ingredientName'>
): string {
  return group.targetName ?? group.ingredientName;
}

export function getActionGroupTargetKey(
  group: Pick<InventoryActionGroup, 'targetType' | 'foodId' | 'ingredientId'>
): string {
  return `${getActionGroupTargetType(group)}:${getActionGroupTargetId(group)}`;
}

const SEVERITY_ORDER: Record<ExpiryInventoryActionGroup['severity'] | 'low_stock', number> = {
  expired: 0,
  expires_today: 1,
  expires_soon: 2,
  low_stock: 3,
  expires_later: 4,
};

function normalizeName(value: string) {
  return value.trim();
}

function formatQuantityValue(value: number) {
  return String(Number(value.toFixed(2))).replace(/\.0+$/, '');
}

function buildQuantityLabels(batches: Array<{ remainingQuantity: number; unit: string; presenceOnly?: boolean }>) {
  if (batches.some((batch) => batch.presenceOnly)) {
    return ['只记录是否有库存'];
  }
  const totals = new Map<string, number>();
  const order: string[] = [];
  for (const batch of batches) {
    if (!totals.has(batch.unit)) {
      order.push(batch.unit);
    }
    totals.set(batch.unit, (totals.get(batch.unit) ?? 0) + batch.remainingQuantity);
  }
  return order.map((unit) => `${formatQuantityValue(totals.get(unit) ?? 0)} ${unit}`);
}

function isActionableSnoozeState(snoozedUntil: string | null | undefined, referenceDate: string) {
  if (!snoozedUntil) {
    return true;
  }
  return snoozedUntil.slice(0, 10) <= referenceDate;
}

export function isActionableInventoryBatch(item: InventoryItem, referenceDate: string) {
  if (getInventoryRemainingQuantity(item) <= 0) {
    return false;
  }
  if (!item.expiry_date) {
    return false;
  }
  const daysLeft = calendarDaysBetweenDateKeys(item.expiry_date.slice(0, 10), referenceDate);
  if (daysLeft > 7) {
    return false;
  }
  return isActionableSnoozeState(item.expiry_alert_snoozed_until, referenceDate);
}

export function isActionableInventoryState(state: IngredientInventoryState, referenceDate: string) {
  if (state.availability_level === 'absent') {
    return false;
  }
  if (!state.expiry_date) {
    return false;
  }
  const daysLeft = calendarDaysBetweenDateKeys(state.expiry_date.slice(0, 10), referenceDate);
  if (daysLeft > 7) {
    return false;
  }
  return isActionableSnoozeState(state.expiry_alert_snoozed_until, referenceDate);
}

export function getExpirySeverity(daysLeft: number): ExpiryInventoryActionGroup['severity'] | null {
  if (daysLeft < 0) return 'expired';
  if (daysLeft === 0) return 'expires_today';
  if (daysLeft <= 3) return 'expires_soon';
  if (daysLeft <= 7) return 'expires_later';
  return null;
}

function severityRankForGroup(group: InventoryActionGroup) {
  if (group.kind === 'low_stock') {
    return SEVERITY_ORDER.low_stock;
  }
  return SEVERITY_ORDER[group.severity];
}

function compareActionGroups(left: InventoryActionGroup, right: InventoryActionGroup) {
  const severityDiff = severityRankForGroup(left) - severityRankForGroup(right);
  if (severityDiff !== 0) {
    return severityDiff;
  }

  const leftDate =
    left.kind === 'expiry' ? left.earliestExpiryDate ?? '\uffff' : '\uffff';
  const rightDate =
    right.kind === 'expiry' ? right.earliestExpiryDate ?? '\uffff' : '\uffff';
  const dateDiff = leftDate.localeCompare(rightDate);
  if (dateDiff !== 0) {
    return dateDiff;
  }

  const nameDiff = getActionGroupTargetName(left).localeCompare(getActionGroupTargetName(right), 'zh-CN');
  if (nameDiff !== 0) {
    return nameDiff;
  }

  return getActionGroupTargetKey(left).localeCompare(getActionGroupTargetKey(right));
}

function hasPendingIngredientShopping(
  ingredient: Ingredient,
  shoppingItems: ShoppingListItem[]
) {
  return shoppingItems.some((item) => {
    if (item.done) {
      return false;
    }
    if (item.target_type && item.target_type !== 'ingredient') {
      return false;
    }
    if (item.food_id) {
      return false;
    }
    if (item.ingredient_id) {
      return item.ingredient_id === ingredient.id;
    }
    return normalizeName(item.title) === normalizeName(ingredient.name);
  });
}

function hasPendingFoodShopping(
  food: Food,
  shoppingItems: ShoppingListItem[]
) {
  return shoppingItems.some((item) => {
    if (item.done) {
      return false;
    }
    if (item.food_id) {
      return item.food_id === food.id;
    }
    if (item.ingredient_id) {
      return false;
    }
    // Explicit free_text shopping entries are unbound and must not hide bound foods by name.
    if (item.target_type === 'free_text') {
      return false;
    }
    if (item.target_type && item.target_type !== 'food') {
      return false;
    }
    return normalizeName(item.title) === normalizeName(food.name);
  });
}

function sumPositiveNonExpiredAvailableQuantity(
  ingredient: Ingredient,
  inventoryItems: InventoryItem[],
  referenceDate: string
) {
  // Convert unlike units into the ingredient default unit before threshold compare.
  return getIngredientAvailableQuantityInDefault(
    ingredient,
    inventoryItems.filter((item) => isIngredientInventoryItem(item) && item.ingredient_id === ingredient.id),
    { excludeExpiredAt: referenceDate },
  );
}

function sumPositiveNonExpiredFoodAvailableQuantity(
  food: Food,
  inventoryItems: InventoryItem[],
  referenceDate: string
): { unit: string; quantity: number; comparable: boolean } {
  const foodBatches = inventoryItems.filter((item) => isFoodInventoryItem(item) && item.food_id === food.id);
  const canonicalUnit = (food.default_unit || food.stock_unit || foodBatches[0]?.unit || '').trim();
  // During the M2-02C -> M2-03 upgrade window, stale untouched M2 backfill rows are hidden
  // by GET /api/inventory while GET /api/foods still exposes authoritative legacy stock_quantity.
  // When no batches are present at all, fall back to non-expired legacy stock_quantity,
  // converting legacy stock_unit into canonical default_unit before comparing against threshold.
  if (foodBatches.length === 0) {
    const legacyQty =
      typeof food.stock_quantity === 'number' && Number.isFinite(food.stock_quantity) && food.stock_quantity > 0
        ? food.stock_quantity
        : 0;
    const isLegacyExpired = Boolean(food.expiry_date && food.expiry_date.slice(0, 10) < referenceDate);
    if (isLegacyExpired || legacyQty === 0) {
      return {
        unit: canonicalUnit,
        quantity: 0,
        comparable: true,
      };
    }
    const legacyUnit = (food.stock_unit || canonicalUnit).trim();
    if (legacyUnit && canonicalUnit && legacyUnit !== canonicalUnit) {
      const converted = convertQuantityToDefaultUnit(
        {
          default_unit: canonicalUnit,
          unit_conversions: food.unit_conversions ?? [],
        },
        legacyQty,
        legacyUnit,
      );
      if (converted === null) {
        return {
          unit: legacyUnit,
          quantity: Number(legacyQty.toFixed(2)),
          comparable: false,
        };
      }
      return {
        unit: canonicalUnit,
        quantity: converted,
        comparable: true,
      };
    }
    return {
      unit: canonicalUnit,
      quantity: Number(legacyQty.toFixed(2)),
      comparable: true,
    };
  }
  return {
    unit: canonicalUnit,
    quantity: getIngredientAvailableQuantityInDefault(
      {
        default_unit: canonicalUnit,
        unit_conversions: food.unit_conversions ?? [],
      },
      foodBatches,
      { excludeExpiredAt: referenceDate },
    ),
    comparable: true,
  };
}

function buildExpiryDetail(args: {
  ingredientName: string;
  severity: ExpiryInventoryActionGroup['severity'];
  expiredBatchCount: number;
  todayBatchCount: number;
  soonBatchCount: number;
  laterBatchCount: number;
  quantityLabels: string[];
  storageLocations: string[];
  mixed: boolean;
  presenceOnly: boolean;
}) {
  const {
    severity,
    expiredBatchCount,
    todayBatchCount,
    soonBatchCount,
    laterBatchCount,
    quantityLabels,
    storageLocations,
    mixed,
    presenceOnly,
  } = args;

  if (presenceOnly) {
    const storagePart = storageLocations[0] ?? '';
    if (!mixed && severity === 'expires_today') {
      return ['只记录是否有库存', storagePart].filter(Boolean).join(' · ');
    }
    if (expiredBatchCount > 0) {
      return ['只记录是否有库存', '已过期', storagePart].filter(Boolean).join(' · ');
    }
    if (todayBatchCount > 0) {
      return ['只记录是否有库存', '今天到期', storagePart].filter(Boolean).join(' · ');
    }
    if (soonBatchCount > 0) {
      return ['只记录是否有库存', '3 天内到期', storagePart].filter(Boolean).join(' · ');
    }
    return ['只记录是否有库存', '7 天内到期', storagePart].filter(Boolean).join(' · ');
  }

  if (!mixed && severity === 'expires_today') {
    const quantityPart = quantityLabels.join('、') || '';
    const storagePart = storageLocations[0] ?? '';
    return [quantityPart, storagePart].filter(Boolean).join(' · ');
  }

  const parts: string[] = [];
  if (expiredBatchCount > 0) {
    parts.push(`${expiredBatchCount} 项库存已过期`);
  }
  if (todayBatchCount > 0) {
    parts.push(`${todayBatchCount} 项库存今天到期`);
  }
  if (soonBatchCount > 0) {
    parts.push(`${soonBatchCount} 项库存将在 3 天内到期`);
  }
  if (laterBatchCount > 0) {
    parts.push(`${laterBatchCount} 项库存将在 7 天内到期`);
  }
  return parts.join('，');
}

function buildExpiryGroupForTarget(args: {
  id: string;
  targetType: InventoryActionTargetType;
  ingredientId: string;
  foodId: string | null;
  targetName: string;
  batches: InventoryActionBatch[];
  targetKind: InventoryExpiryTarget['targetKind'];
}): ExpiryInventoryActionGroup {
  const { id, targetType, ingredientId, foodId, targetName, batches, targetKind } = args;
  const expiredBatchCount = batches.filter((batch) => batch.daysLeft < 0).length;
  const todayBatchCount = batches.filter((batch) => batch.daysLeft === 0).length;
  const soonBatchCount = batches.filter((batch) => batch.daysLeft >= 1 && batch.daysLeft <= 3).length;
  const laterBatchCount = batches.filter((batch) => batch.daysLeft >= 4 && batch.daysLeft <= 7).length;
  const severity: ExpiryInventoryActionGroup['severity'] =
    expiredBatchCount > 0
      ? 'expired'
      : todayBatchCount > 0
        ? 'expires_today'
        : soonBatchCount > 0
          ? 'expires_soon'
          : 'expires_later';
  const mixed =
    [expiredBatchCount > 0, todayBatchCount > 0, soonBatchCount > 0, laterBatchCount > 0].filter(Boolean).length > 1;
  const presenceOnly = targetKind === 'ingredient_inventory_state';
  const quantityLabels = buildQuantityLabels(batches);
  const storageLocations = [...new Set(batches.map((batch) => batch.storageLocation).filter(Boolean))];
  const earliest = [...batches].sort(
    (left, right) => left.expiryDate.localeCompare(right.expiryDate) || left.daysLeft - right.daysLeft
  )[0];
  const title =
    !mixed && severity === 'expires_today'
      ? `${targetName}今天到期`
      : `${targetName}需要处理`;
  const detail = buildExpiryDetail({
    ingredientName: targetName,
    severity,
    expiredBatchCount,
    todayBatchCount,
    soonBatchCount,
    laterBatchCount,
    quantityLabels,
    storageLocations,
    mixed: mixed || severity !== 'expires_today',
    presenceOnly,
  });

  return {
    kind: 'expiry',
    id,
    ...(targetType === 'food' ? { targetType: 'food' as const, foodId, targetName } : {}),
    ingredientId,
    ingredientName: targetName,
    severity,
    batches: [...batches].sort(
      (left, right) =>
        left.daysLeft - right.daysLeft ||
        left.expiryDate.localeCompare(right.expiryDate) ||
        left.inventoryItemId.localeCompare(right.inventoryItemId)
    ),
    expiredBatchCount,
    todayBatchCount,
    soonBatchCount,
    laterBatchCount,
    totalBatchCount: batches.length,
    quantityLabels,
    storageLocations,
    earliestExpiryDate: earliest?.expiryDate ?? null,
    earliestDaysLeft: earliest?.daysLeft ?? null,
    title,
    detail,
    primaryAction: 'manage_expiry',
    targetKind,
  };
}

function buildExpiryGroup(
  ingredient: Ingredient,
  batches: InventoryActionBatch[],
  targetKind: InventoryExpiryTarget['targetKind']
): ExpiryInventoryActionGroup {
  return buildExpiryGroupForTarget({
    id: `expiry:${ingredient.id}`,
    targetType: 'ingredient',
    ingredientId: ingredient.id,
    foodId: null,
    targetName: ingredient.name,
    batches,
    targetKind,
  });
}

function buildFoodExpiryGroup(
  food: Food,
  batches: InventoryActionBatch[],
): ExpiryInventoryActionGroup {
  return buildExpiryGroupForTarget({
    id: `expiry:food:${food.id}`,
    targetType: 'food',
    ingredientId: '',
    foodId: food.id,
    targetName: food.name,
    batches,
    targetKind: 'inventory_item',
  });
}

function formatLowStockDetail(availableQuantity: number, unit: string, threshold: number) {
  const thresholdPhrase =
    availableQuantity < threshold
      ? `低于提醒值 ${formatQuantityValue(threshold)} ${unit}`
      : `已达提醒值 ${formatQuantityValue(threshold)} ${unit}`;
  return `当前 ${formatQuantityValue(availableQuantity)} ${unit}，${thresholdPhrase}`;
}

function buildLowStockGroup(
  ingredient: Ingredient,
  availableQuantity: number,
  threshold: number
): LowStockInventoryActionGroup {
  const unit = ingredient.default_unit || '';
  return {
    kind: 'low_stock',
    id: `low_stock:${ingredient.id}`,
    ingredientId: ingredient.id,
    ingredientName: ingredient.name,
    availableQuantity,
    unit,
    threshold,
    title: `${ingredient.name}库存不足`,
    detail: formatLowStockDetail(availableQuantity, unit, threshold),
    primaryAction: 'add_shopping',
  };
}

function buildFoodLowStockGroup(
  food: Food,
  availableQuantity: number,
  unit: string,
  threshold: number,
): LowStockInventoryActionGroup {
  const resolvedUnit = unit || food.default_unit || food.stock_unit || '';
  return {
    kind: 'low_stock',
    id: `low_stock:food:${food.id}`,
    targetType: 'food',
    ingredientId: '',
    ingredientName: food.name,
    foodId: food.id,
    targetName: food.name,
    availableQuantity,
    unit: resolvedUnit,
    threshold,
    title: `${food.name}库存不足`,
    detail: formatLowStockDetail(availableQuantity, resolvedUnit, threshold),
    primaryAction: 'add_shopping',
  };
}

export function buildInventoryActionGroups(args: {
  inventoryItems: InventoryItem[];
  inventoryStates?: IngredientInventoryState[];
  ingredients: Ingredient[];
  foods?: Food[];
  shoppingItems: ShoppingListItem[];
  referenceDate: string;
  /** Keep 4-7d expires_later alongside low_stock (used for full catalog alert filters). */
  preserveExpiringAlongsideLowStock?: boolean;
}): InventoryActionGroup[] {
  const {
    inventoryItems,
    inventoryStates = [],
    ingredients,
    foods,
    shoppingItems,
    referenceDate,
    preserveExpiringAlongsideLowStock = false,
  } = args;
  const ingredientById = new Map(ingredients.map((ingredient) => [ingredient.id, ingredient]));
  const foodById = new Map((foods ?? []).map((food) => [food.id, food]));
  const batchesByIngredient = new Map<string, InventoryActionBatch[]>();
  const batchesByFood = new Map<string, InventoryActionBatch[]>();
  const stateTargetIngredientIds = new Set<string>();

  for (const item of inventoryItems) {
    if (!isActionableInventoryBatch(item, referenceDate)) {
      continue;
    }
    if (isFoodInventoryItem(item)) {
      if (!foods) {
        continue;
      }
      const food = foodById.get(item.food_id);
      if (!food || !isStockManagedFood(food)) {
        continue;
      }
      const expiryDate = item.expiry_date!.slice(0, 10);
      const daysLeft = calendarDaysBetweenDateKeys(expiryDate, referenceDate);
      const batch: InventoryActionBatch = {
        inventoryItemId: item.id,
        rowVersion: item.row_version,
        remainingQuantity: getInventoryRemainingQuantity(item),
        unit: item.unit,
        storageLocation: item.storage_location || food.default_storage || food.storage_location || '',
        purchaseDate: item.purchase_date,
        expiryDate,
        daysLeft,
        expiryAlertSnoozedUntil: item.expiry_alert_snoozed_until ?? null,
        expiryReviewedAt: item.expiry_reviewed_at ?? null,
        expiryReviewedBy: item.expiry_reviewed_by ?? null,
        target: {
          targetKind: 'inventory_item',
          inventoryItemId: item.id,
          expectedRowVersion: item.row_version,
        },
      };
      const current = batchesByFood.get(food.id) ?? [];
      current.push(batch);
      batchesByFood.set(food.id, current);
      continue;
    }
    if (!isIngredientInventoryItem(item)) {
      continue;
    }
    const ingredient = ingredientById.get(item.ingredient_id);
    if (!ingredient || !tracksIngredientQuantity(ingredient)) {
      // Presence placeholders must never invent batch expiry actions.
      continue;
    }
    const expiryDate = item.expiry_date!.slice(0, 10);
    const daysLeft = calendarDaysBetweenDateKeys(expiryDate, referenceDate);
    const batch: InventoryActionBatch = {
      inventoryItemId: item.id,
      rowVersion: item.row_version,
      remainingQuantity: getInventoryRemainingQuantity(item),
      unit: item.unit,
      storageLocation: item.storage_location || ingredient.default_storage || '',
      purchaseDate: item.purchase_date,
      expiryDate,
      daysLeft,
      expiryAlertSnoozedUntil: item.expiry_alert_snoozed_until ?? null,
      expiryReviewedAt: item.expiry_reviewed_at ?? null,
      expiryReviewedBy: item.expiry_reviewed_by ?? null,
      target: {
        targetKind: 'inventory_item',
        inventoryItemId: item.id,
        expectedRowVersion: item.row_version,
      },
    };
    const current = batchesByIngredient.get(ingredient.id) ?? [];
    current.push(batch);
    batchesByIngredient.set(ingredient.id, current);
  }

  for (const state of inventoryStates) {
    if (!isActionableInventoryState(state, referenceDate)) {
      continue;
    }
    const ingredient = ingredientById.get(state.ingredient_id);
    if (!ingredient || tracksIngredientQuantity(ingredient)) {
      continue;
    }
    const expiryDate = state.expiry_date!.slice(0, 10);
    const daysLeft = calendarDaysBetweenDateKeys(expiryDate, referenceDate);
    const batch: InventoryActionBatch = {
      // Stable selection id for dialog checkboxes only; never treat as InventoryItem id.
      inventoryItemId: `state:${state.id}`,
      rowVersion: state.row_version,
      remainingQuantity: 1,
      unit: '',
      storageLocation: state.storage_location || ingredient.default_storage || '常温',
      purchaseDate: state.purchase_date ?? '',
      expiryDate,
      daysLeft,
      expiryAlertSnoozedUntil: state.expiry_alert_snoozed_until ?? null,
      expiryReviewedAt: state.expiry_reviewed_at ?? null,
      expiryReviewedBy: state.expiry_reviewed_by ?? null,
      presenceOnly: true,
      target: {
        targetKind: 'ingredient_inventory_state',
        ingredientId: state.ingredient_id,
        stateId: state.id,
        expectedRowVersion: state.row_version,
      },
    };
    batchesByIngredient.set(ingredient.id, [batch]);
    stateTargetIngredientIds.add(ingredient.id);
  }

  const groups: InventoryActionGroup[] = [];
  const expiryGroupIndexByIngredientId = new Map<string, number>();
  const expiryGroupIndexByFoodId = new Map<string, number>();

  for (const [ingredientId, batches] of batchesByIngredient.entries()) {
    const ingredient = ingredientById.get(ingredientId);
    if (!ingredient || batches.length === 0) {
      continue;
    }
    const targetKind = stateTargetIngredientIds.has(ingredientId)
      ? 'ingredient_inventory_state'
      : 'inventory_item';
    expiryGroupIndexByIngredientId.set(ingredientId, groups.length);
    groups.push(buildExpiryGroup(ingredient, batches, targetKind));
  }

  for (const [foodId, batches] of batchesByFood.entries()) {
    const food = foodById.get(foodId);
    if (!food || batches.length === 0) {
      continue;
    }
    expiryGroupIndexByFoodId.set(foodId, groups.length);
    groups.push(buildFoodExpiryGroup(food, batches));
  }

  for (const ingredient of ingredients) {
    const existingIdx = expiryGroupIndexByIngredientId.get(ingredient.id);
    const existingGroup = existingIdx !== undefined ? groups[existingIdx] : undefined;
    if (existingGroup && existingGroup.kind === 'expiry' && existingGroup.severity !== 'expires_later') {
      continue;
    }
    if (!tracksIngredientQuantity(ingredient)) {
      continue;
    }
    if (ingredient.default_low_stock_threshold === null || ingredient.default_low_stock_threshold === undefined) {
      continue;
    }
    if (hasPendingIngredientShopping(ingredient, shoppingItems)) {
      continue;
    }
    const availableQuantity = sumPositiveNonExpiredAvailableQuantity(ingredient, inventoryItems, referenceDate);
    if (availableQuantity > ingredient.default_low_stock_threshold) {
      continue;
    }
    const lowStockGroup = buildLowStockGroup(ingredient, availableQuantity, ingredient.default_low_stock_threshold);
    if (existingIdx !== undefined && !preserveExpiringAlongsideLowStock) {
      // low_stock outranks expires_later (4-7d); replace so each target keeps one highest-severity group.
      groups[existingIdx] = lowStockGroup;
    } else {
      groups.push(lowStockGroup);
    }
  }

  for (const food of foods ?? []) {
    if (!isStockManagedFood(food)) {
      continue;
    }
    const existingIdx = expiryGroupIndexByFoodId.get(food.id);
    const existingGroup = existingIdx !== undefined ? groups[existingIdx] : undefined;
    if (existingGroup && existingGroup.kind === 'expiry' && existingGroup.severity !== 'expires_later') {
      continue;
    }
    if (
      food.default_low_stock_threshold === null ||
      food.default_low_stock_threshold === undefined ||
      food.default_low_stock_threshold < 0
    ) {
      continue;
    }
    if (hasPendingFoodShopping(food, shoppingItems)) {
      continue;
    }
    const {
      quantity: availableQuantity,
      unit,
      comparable,
    } = sumPositiveNonExpiredFoodAvailableQuantity(
      food,
      inventoryItems,
      referenceDate,
    );
    if (!comparable || availableQuantity > food.default_low_stock_threshold) {
      continue;
    }
    const lowStockGroup = buildFoodLowStockGroup(food, availableQuantity, unit, food.default_low_stock_threshold);
    if (existingIdx !== undefined && !preserveExpiringAlongsideLowStock) {
      // low_stock outranks expires_later (4-7d); replace so Home never drops both alerts.
      groups[existingIdx] = lowStockGroup;
    } else {
      groups.push(lowStockGroup);
    }
  }

  return groups.sort(compareActionGroups);
}

export function selectHomeEligibleInventoryActionGroups(groups: InventoryActionGroup[]) {
  return groups.filter((group) => group.kind === 'low_stock' || group.severity !== 'expires_later');
}

export function selectHomeInventoryActionGroups(groups: InventoryActionGroup[], limit = 3) {
  return selectHomeEligibleInventoryActionGroups(groups).slice(0, limit);
}

export function countUniqueAvailableIngredients(args: {
  inventoryItems: InventoryItem[];
  inventoryStates?: IngredientInventoryState[];
  referenceDate: string;
}) {
  const ids = new Set<string>();
  for (const item of args.inventoryItems) {
    if (!isIngredientInventoryItem(item)) {
      continue;
    }
    if (getInventoryRemainingQuantity(item) <= 0) {
      continue;
    }
    if (item.expiry_date && item.expiry_date.slice(0, 10) < args.referenceDate) {
      continue;
    }
    ids.add(item.ingredient_id);
  }
  for (const state of args.inventoryStates ?? []) {
    if (state.availability_level === 'absent') {
      continue;
    }
    if (state.expiry_date && state.expiry_date.slice(0, 10) < args.referenceDate) {
      continue;
    }
    ids.add(state.ingredient_id);
  }
  return ids.size;
}

export function ingredientHasInventoryAction(
  ingredientId: string,
  groups: InventoryActionGroup[]
) {
  return groups.some(
    (group) => getActionGroupTargetType(group) === 'ingredient' && group.ingredientId === ingredientId,
  );
}
