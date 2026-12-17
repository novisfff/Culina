import type { Ingredient, InventoryItem, Recipe } from '../../api/types';
import { isActionableInventoryBatch } from '../../features/inventory/inventoryActionModel';
import { calendarDaysBetweenDateKeys } from '../../lib/date';
import { tracksIngredientQuantity } from '../../lib/ingredientTracking';
import {
  convertQuantityToDefaultUnit,
  getInventoryConsumedQuantity,
  getInventoryRemainingQuantity,
} from '../../lib/ingredientUnits';
import { formatDate, formatRelativeDays, INVENTORY_STATUS_LABELS } from '../../lib/ui';
import { formatNumericString } from './ingredientWorkspaceForms';
import type { IngredientSummaryViewModel } from './workspaceModel';

export type IngredientSpotlightTone = 'success' | 'warning' | 'danger' | 'neutral';
export type IngredientStorageTone = 'fridge' | 'frozen' | 'room';
export type PresenceQuickAvailability = 'sufficient' | 'low' | 'absent';

export type IngredientStockSpotlightViewModel = {
  eyebrow: string;
  value: string;
  tone: IngredientSpotlightTone;
  pill: string;
  pillTone: IngredientSpotlightTone;
  sub: string;
};

export type IngredientBatchPresentationTone = 'expired' | 'expiring' | 'fresh' | InventoryItem['status'];

export type IngredientBatchViewModel = {
  item: InventoryItem;
  tone: IngredientBatchPresentationTone;
  statusLabel: string;
  badgeTone: IngredientSpotlightTone;
  canConsume: boolean;
  canHandleExpiry: boolean;
  remainingLabel: string;
  originLabel: string;
  percent: number;
  metaLine: string;
};

export type IngredientRuleRowViewModel = {
  key: string;
  icon: 'inventory' | 'calendar' | 'bell' | 'swap';
  tone: '' | 'accent' | 'success' | 'warning';
  label: string;
  detail: string;
  value: string;
  muted: boolean;
};

export type IngredientRelatedRecipeViewModel = {
  id: string;
  title: string;
  imageUrl?: string;
  amountLabel: string | null;
  metaLabel: string;
};

export function resolvePresenceQuickValue(
  summary: IngredientSummaryViewModel,
): PresenceQuickAvailability | '' {
  const level = summary.inventoryState?.availability_level;
  if (level === 'sufficient' || level === 'low' || level === 'absent') {
    return level;
  }
  return '';
}

export function getIngredientStorageTone(storage: string | null | undefined): IngredientStorageTone {
  const normalized = (storage ?? '').trim();
  if (normalized.includes('冷冻')) return 'frozen';
  if (normalized.includes('冷藏')) return 'fridge';
  return 'room';
}

export function buildIngredientStockSpotlight(
  summary: IngredientSummaryViewModel,
): IngredientStockSpotlightViewModel {
  const { ingredient, alerts, availableInventoryItems, inventoryItems, quantitySummaries } = summary;
  const isArchived = Boolean(ingredient.archived_at);
  if (isArchived) {
    return {
      eyebrow: '档案状态',
      value: '已归档',
      tone: 'neutral',
      pill: '已隐藏',
      pillTone: 'neutral',
      sub: '不参与库存提醒与采购建议，可随时恢复',
    };
  }

  const tracksQuantity = tracksIngredientQuantity(ingredient);
  const expiredAlertCount = alerts.filter((alert) => alert.severity === 'expired').length;
  const hasDangerAlert = alerts.some((alert) => alert.tone === 'danger');
  const hasWarningAlert = alerts.some((alert) => alert.tone === 'warning');

  if (!tracksQuantity) {
    const level = summary.inventoryState?.availability_level;
    if (level === 'sufficient' || level === 'present_unknown') {
      return {
        eyebrow: '当前库存状态',
        value: '充足',
        tone: hasDangerAlert ? 'danger' : 'success',
        pill: hasDangerAlert ? '需处理提醒' : '库存正常',
        pillTone: hasDangerAlert ? 'danger' : 'success',
        sub: hasDangerAlert
          ? alerts[0]?.detail || '有库存提醒需要处理'
          : '家里够用 · 点下方状态卡可随时调整',
      };
    }
    if (level === 'low') {
      return {
        eyebrow: '当前库存状态',
        value: '少量',
        tone: 'warning',
        pill: '建议补货',
        pillTone: 'warning',
        sub: '快用完了 · 可直接加入采购清单',
      };
    }
    if (level === 'absent') {
      return {
        eyebrow: '当前库存状态',
        value: '已用完',
        tone: 'danger',
        pill: '家里没有',
        pillTone: 'danger',
        sub: '点击「加入采购清单」下次顺手买回',
      };
    }
    return {
      eyebrow: '当前库存状态',
      value: '未确认',
      tone: hasDangerAlert ? 'danger' : 'neutral',
      pill: hasDangerAlert ? '需处理提醒' : '按有无记录',
      pillTone: hasDangerAlert ? 'danger' : 'neutral',
      sub: '点一下下方状态，即可同步家里有没有',
    };
  }

  const totalBatches = inventoryItems.length;
  const activeBatches = availableInventoryItems.length;
  const expiredBatches = Math.max(0, totalBatches - activeBatches);
  const quantityLabel =
    quantitySummaries.length > 0
      ? quantitySummaries.slice(0, 2).map((item) => item.label).join(' · ')
      : null;

  if (activeBatches === 0) {
    if (totalBatches > 0 && hasDangerAlert) {
      return {
        eyebrow: '当前可用库存',
        value: '无可用',
        tone: 'danger',
        pill: `${expiredBatches} 批已过期`,
        pillTone: 'danger',
        sub: '请先处理过期批次，或补充新的库存',
      };
    }
    return {
      eyebrow: '当前可用库存',
      value: '暂无库存',
      tone: 'neutral',
      pill: '待补货',
      pillTone: 'neutral',
      sub: '买回后点击「补货」记录数量与保质期',
    };
  }

  if (hasDangerAlert) {
    return {
      eyebrow: '当前可用库存',
      value: quantityLabel ?? `${activeBatches} 批`,
      tone: 'warning',
      pill: expiredAlertCount > 0 ? `${expiredBatches || expiredAlertCount} 批已过期` : '需优先处理',
      pillTone: 'danger',
      sub: `共 ${totalBatches} 批记录（${activeBatches} 批可用 · ${expiredBatches || alerts.length} 批需处理）`,
    };
  }

  if (hasWarningAlert) {
    const firstAlert = alerts[0];
    return {
      eyebrow: '当前可用库存',
      value: quantityLabel ?? `${activeBatches} 批`,
      tone: 'warning',
      pill: firstAlert?.kind === 'expiry' ? '即将到期' : '库存偏低',
      pillTone: 'warning',
      sub: firstAlert?.detail || `共 ${activeBatches} 批可用，建议优先消耗或补货`,
    };
  }

  return {
    eyebrow: '当前可用库存',
    value: quantityLabel ?? `${activeBatches} 批`,
    tone: 'success',
    pill: '库存正常',
    pillTone: 'success',
    sub: summary.latestPurchaseDate
      ? `共 ${activeBatches} 批可用 · 最近补货 ${formatDate(summary.latestPurchaseDate)}`
      : `共 ${activeBatches} 批可用，可正常使用`,
  };
}

export function buildIngredientBatchViewModels(
  summary: IngredientSummaryViewModel,
  referenceDate: string,
): IngredientBatchViewModel[] {
  const { ingredient } = summary;
  const tracksQuantity = tracksIngredientQuantity(ingredient);
  const defaultUnit = ingredient.default_unit || '个';

  const mapped = summary.inventoryItems.map((item) => {
    const rawRemaining = getInventoryRemainingQuantity(item);
    const rawConsumed = getInventoryConsumedQuantity(item);
    const remainingConverted =
      convertQuantityToDefaultUnit(ingredient, rawRemaining, item.unit) ?? rawRemaining;
    const totalConverted =
      convertQuantityToDefaultUnit(ingredient, item.quantity, item.unit) ?? item.quantity;
    const consumedConverted =
      convertQuantityToDefaultUnit(ingredient, rawConsumed, item.unit) ?? rawConsumed;
    const unit = ingredient.default_unit || item.unit || defaultUnit;

    let tone: IngredientBatchPresentationTone =
      item.status === 'expiring' ? 'fresh' : item.status;
    let statusLabel: string =
      item.status === 'expiring'
        ? INVENTORY_STATUS_LABELS.fresh
        : INVENTORY_STATUS_LABELS[item.status];
    let badgeTone: IngredientSpotlightTone = 'success';
    let canHandleExpiry = isActionableInventoryBatch(item, referenceDate);
    let sortRank = 2;

    if (item.expiry_date) {
      const daysLeft = calendarDaysBetweenDateKeys(item.expiry_date.slice(0, 10), referenceDate);
      if (daysLeft < 0) {
        tone = 'expired';
        statusLabel = `已过期 ${Math.abs(daysLeft)} 天`;
        badgeTone = 'danger';
        canHandleExpiry = rawRemaining > 0;
        sortRank = 0;
      } else if (daysLeft === 0) {
        tone = 'expiring';
        statusLabel = '今天到期';
        badgeTone = 'warning';
        canHandleExpiry = isActionableInventoryBatch(item, referenceDate);
        sortRank = 1;
      } else if (daysLeft <= 7) {
        tone = 'expiring';
        statusLabel = `${daysLeft} 天后到期`;
        badgeTone = 'warning';
        canHandleExpiry = isActionableInventoryBatch(item, referenceDate);
        sortRank = 1;
      }
    }

    const percent =
      totalConverted > 0
        ? Math.max(0, Math.min(100, Math.round((remainingConverted / totalConverted) * 100)))
        : 0;

    const enteredSuffix =
      item.entered_quantity !== null &&
      item.entered_quantity !== undefined &&
      item.entered_unit &&
      (Math.abs(item.entered_quantity - item.quantity) > 0.0001 || item.entered_unit !== item.unit)
        ? `（加入时 ${formatNumericString(item.entered_quantity)} ${item.entered_unit}）`
        : '';

    const originLabel =
      rawConsumed > 0
        ? `共 ${formatNumericString(totalConverted)} ${unit}（已用 ${formatNumericString(consumedConverted)} ${unit}）${enteredSuffix}`
        : `共 ${formatNumericString(totalConverted)} ${unit}${enteredSuffix}`;

    const metaParts = [`购于 ${formatDate(item.purchase_date)}`];
    if (item.expiry_date) {
      metaParts.push(`${formatDate(item.expiry_date)} 到期（${formatRelativeDays(item.expiry_date)}）`);
    }
    if (item.notes?.trim()) {
      metaParts.push(item.notes.trim());
    }

    return {
      sortRank,
      expiryKey: item.expiry_date ?? '9999-12-31',
      model: {
        item,
        tone,
        statusLabel,
        badgeTone,
        canConsume: tone !== 'expired' && tracksQuantity && rawRemaining > 0,
        canHandleExpiry,
        remainingLabel: `${formatNumericString(remainingConverted)} ${unit}`,
        originLabel,
        percent,
        metaLine: metaParts.join(' · '),
      },
    };
  });

  mapped.sort(
    (left, right) =>
      left.sortRank - right.sortRank || left.expiryKey.localeCompare(right.expiryKey),
  );
  return mapped.map((entry) => entry.model);
}

export function buildIngredientRuleRows(
  ingredient: Ingredient,
  formatExpiryRuleLabel: (ingredient: Ingredient) => string,
  formatLowStockRuleLabel: (ingredient: Ingredient) => string,
): IngredientRuleRowViewModel[] {
  const tracksQuantity = tracksIngredientQuantity(ingredient);
  const storage = ingredient.default_storage || '常温';
  const defaultUnit = ingredient.default_unit || '个';
  const hasExpiryRule = ingredient.default_expiry_mode !== 'none';
  const hasLowStockRule =
    ingredient.default_low_stock_threshold !== null &&
    ingredient.default_low_stock_threshold !== undefined;
  const hasConversions = ingredient.unit_conversions.length > 0;

  const expiryValue =
    ingredient.default_expiry_mode === 'days' && ingredient.default_expiry_days
      ? `买后 ${ingredient.default_expiry_days} 天`
      : ingredient.default_expiry_mode === 'manual_date'
        ? '手动填写'
        : '不设到期';

  const lowStockValue = hasLowStockRule
    ? `低于 ${formatNumericString(ingredient.default_low_stock_threshold ?? 0)} ${defaultUnit}`
    : '未开启';

  const conversionDetail = hasConversions
    ? ingredient.unit_conversions
        .map((item) => `1 ${item.unit} = ${formatNumericString(item.ratio_to_default)} ${defaultUnit}`)
        .join(' · ')
    : `默认单位为 ${defaultUnit}，无需额外换算`;

  return [
    {
      key: 'storage',
      icon: 'inventory',
      tone: getIngredientStorageTone(storage) === 'room' ? '' : 'success',
      label: '默认存放位置',
      detail: '补充库存时自动带出存放位置',
      value: storage,
      muted: false,
    },
    {
      key: 'expiry',
      icon: 'calendar',
      tone: hasExpiryRule ? 'accent' : '',
      label: '默认保质期',
      detail: formatExpiryRuleLabel(ingredient),
      value: expiryValue,
      muted: !hasExpiryRule,
    },
    {
      key: 'low-stock',
      icon: 'bell',
      tone: hasLowStockRule ? 'warning' : '',
      label: '低库存提醒',
      detail: tracksQuantity ? formatLowStockRuleLabel(ingredient) : '常备调料按状态手动切换',
      value: lowStockValue,
      muted: !hasLowStockRule,
    },
    {
      key: 'unit',
      icon: 'swap',
      tone: 'success',
      label: hasConversions ? '单位与换算' : '默认单位与换算',
      detail: conversionDetail,
      value: hasConversions ? `${ingredient.unit_conversions.length} 个换算` : defaultUnit,
      muted: false,
    },
  ];
}

export function buildRelatedRecipeCards(
  summary: IngredientSummaryViewModel,
  recipes: Recipe[],
  resolveAssetUrl: (url?: string) => string | undefined,
): IngredientRelatedRecipeViewModel[] {
  const { ingredient } = summary;
  const normalizedName = ingredient.name.trim();

  return summary.recipeReferences.map((ref) => {
    const linked = recipes.find((recipe) => recipe.id === ref.id) ?? null;
    const matchedItem = linked?.ingredient_items?.find(
      (item) =>
        (item.ingredient_id && item.ingredient_id === ingredient.id) ||
        item.ingredient_name.trim() === normalizedName,
    );

    const amountLabel = matchedItem
      ? matchedItem.quantity > 0
        ? `用料 ${formatNumericString(matchedItem.quantity)} ${matchedItem.unit || ingredient.default_unit || ''}`.trim()
        : matchedItem.note?.trim() || '按需调味'
      : null;

    const metaParts: string[] = [];
    if (linked?.prep_minutes && linked.prep_minutes > 0) {
      metaParts.push(`${linked.prep_minutes} 分钟`);
    }
    if (linked?.servings && linked.servings > 0) {
      metaParts.push(`${linked.servings} 人份`);
    }
    if (metaParts.length === 0) {
      metaParts.push(
        linked?.ingredient_items?.length
          ? `共 ${linked.ingredient_items.length} 种食材`
          : '做菜时自动带出',
      );
    }

    return {
      id: ref.id,
      title: ref.title,
      imageUrl: resolveAssetUrl(linked?.images?.[0]?.url),
      amountLabel,
      metaLabel: metaParts.join(' · '),
    };
  });
}
