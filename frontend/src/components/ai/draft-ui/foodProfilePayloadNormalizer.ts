import { parseOptionalFoodThreshold } from '../../foods/FoodWorkspaceModel';
import { asText } from '../aiDraftValueUtils';
import { normalizeAiDraftTagValues } from './AiDraftTagInput';

export const LEGACY_FOOD_STOCK_DRAFT_KEYS = [
  'stock_quantity',
  'stockQuantity',
  'stock_unit',
  'stockUnit',
  'expiry_date',
  'expiryDate',
  'storage_location',
  'storageLocation',
] as const;

function hasOwn(value: Record<string, unknown>, key: string) {
  return Object.prototype.hasOwnProperty.call(value, key);
}

export function foodProfileRecord(value: Record<string, unknown>, fallback: Record<string, unknown> = {}) {
  const type = asText(value.type) || asText(fallback.type) || 'readyMade';
  const defaultUnit = hasOwn(value, 'default_unit') || hasOwn(value, 'defaultUnit')
    ? asText(value.default_unit ?? value.defaultUnit).trim()
    : hasOwn(value, 'stock_unit') || hasOwn(value, 'stockUnit')
      ? asText(value.stock_unit ?? value.stockUnit).trim()
      : hasOwn(fallback, 'default_unit') || hasOwn(fallback, 'defaultUnit')
        ? asText(fallback.default_unit ?? fallback.defaultUnit).trim()
        : (asText(fallback.stock_unit) || asText(fallback.stockUnit)).trim();
  const defaultStorage = hasOwn(value, 'default_storage') || hasOwn(value, 'defaultStorage')
    ? asText(value.default_storage ?? value.defaultStorage).trim()
    : hasOwn(value, 'storage_location') || hasOwn(value, 'storageLocation')
      ? asText(value.storage_location ?? value.storageLocation).trim()
      : hasOwn(fallback, 'default_storage') || hasOwn(fallback, 'defaultStorage')
        ? asText(fallback.default_storage ?? fallback.defaultStorage).trim()
        : (asText(fallback.storage_location) || asText(fallback.storageLocation)).trim();
  const defaultLowStockThreshold = hasOwn(value, 'default_low_stock_threshold') || hasOwn(value, 'defaultLowStockThreshold')
    ? (value.default_low_stock_threshold ?? value.defaultLowStockThreshold ?? null)
    : (fallback.default_low_stock_threshold ?? fallback.defaultLowStockThreshold ?? null);
  const rawConversions = hasOwn(value, 'unit_conversions') || hasOwn(value, 'unitConversions')
    ? (value.unit_conversions ?? value.unitConversions)
    : (fallback.unit_conversions ?? fallback.unitConversions);
  const unitConversions = Array.isArray(rawConversions)
    ? rawConversions
        .filter((entry): entry is Record<string, unknown> => typeof entry === 'object' && entry !== null && !Array.isArray(entry))
        .map((entry) => ({
          unit: asText(entry.unit).trim(),
          ratio_to_default: Number(entry.ratio_to_default ?? entry.ratioToDefault),
        }))
        .filter((entry) => Boolean(entry.unit) && Number.isFinite(entry.ratio_to_default) && entry.ratio_to_default > 0)
    : [];
  return {
    ...fallback,
    ...value,
    name: asText(value.name) || asText(fallback.name),
    type,
    category: asText(value.category) || asText(fallback.category),
    suitableMealTypes: normalizeAiDraftTagValues(value.suitable_meal_types ?? value.suitableMealTypes ?? fallback.suitable_meal_types ?? fallback.suitableMealTypes),
    flavorTags: normalizeAiDraftTagValues(value.flavor_tags ?? value.flavorTags ?? fallback.flavor_tags ?? fallback.flavorTags),
    sourceName: asText(value.source_name) || asText(value.sourceName) || asText(fallback.source_name) || asText(fallback.sourceName),
    notes: asText(value.notes) || asText(fallback.notes),
    defaultUnit,
    defaultStorage,
    defaultLowStockThreshold,
    unitConversions,
    favorite: Boolean(value.favorite ?? fallback.favorite),
  };
}

export function normalizeFoodProfilePayload(payload: Record<string, unknown>) {
  const record = foodProfileRecord(payload);
  const cleaned: Record<string, unknown> = { ...payload };
  for (const legacyKey of LEGACY_FOOD_STOCK_DRAFT_KEYS) {
    delete cleaned[legacyKey];
  }
  delete cleaned.defaultUnit;
  delete cleaned.defaultStorage;
  delete cleaned.defaultLowStockThreshold;

  const hasUnitInput = hasOwn(payload, 'default_unit') || hasOwn(payload, 'defaultUnit') || Boolean(asText(payload.stock_unit) || asText(payload.stockUnit));
  const hasStorageInput = hasOwn(payload, 'default_storage') || hasOwn(payload, 'defaultStorage') || Boolean(asText(payload.storage_location) || asText(payload.storageLocation));
  const hasThresholdInput = hasOwn(payload, 'default_low_stock_threshold') || hasOwn(payload, 'defaultLowStockThreshold');
  const normalizedThreshold = hasThresholdInput
    ? (record.defaultLowStockThreshold == null || record.defaultLowStockThreshold === ''
        ? null
        : parseOptionalFoodThreshold(String(record.defaultLowStockThreshold)).value)
    : undefined;

  return {
    ...cleaned,
    name: record.name,
    type: record.type,
    category: record.category,
    suitable_meal_types: record.suitableMealTypes,
    flavor_tags: record.flavorTags,
    source_name: record.sourceName,
    notes: record.notes,
    ...(hasUnitInput ? { default_unit: record.defaultUnit } : {}),
    ...(hasStorageInput ? { default_storage: record.defaultStorage } : {}),
    ...(hasThresholdInput ? { default_low_stock_threshold: normalizedThreshold } : {}),
  };
}

export function normalizeFoodProfileDraftForSubmit(draft: Record<string, unknown>): Record<string, unknown> {
  const action = asText(draft.action);
  if (action === 'set_favorite') {
    return draft;
  }
  if (action && typeof draft.payload === 'object' && draft.payload !== null && !Array.isArray(draft.payload)) {
    return {
      ...draft,
      payload: normalizeFoodProfilePayload(draft.payload as Record<string, unknown>),
    };
  }
  return normalizeFoodProfilePayload(draft);
}
