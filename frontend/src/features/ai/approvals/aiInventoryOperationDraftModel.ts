import type {
  AiInventoryBatchOption,
  AiInventoryOperationAction,
  AiInventoryOperationDraft,
  AiInventoryOperationDraftItem,
  InventoryStatus,
  MediaAsset,
} from '../../../api/types';
import { asDraftArray, asNumber, asText, isDraftRecord } from './aiDraftValueUtils';

const INVENTORY_ACTIONS: AiInventoryOperationAction[] = ['consume', 'dispose'];
const INVENTORY_STATUSES: InventoryStatus[] = ['fresh', 'opened', 'frozen', 'expiring'];

export type InventoryOperationDraftItemViewModel = Omit<AiInventoryOperationDraftItem, 'action' | 'batchOptions' | 'quantity' | 'status'> & {
  action: AiInventoryOperationAction | '';
  batchOptions: AiInventoryBatchOption[];
  quantity: number | '' | null;
  status?: InventoryStatus | '';
  defaultUnit?: string;
  defaultStorage?: string;
  storageLocationOptions: string[];
  ingredientStorageLocations: string[];
};

export type InventoryOperationDraftViewModel = Omit<AiInventoryOperationDraft, 'operations'> & {
  operations: InventoryOperationDraftItemViewModel[];
};

export type InventoryOperationDraftItemPatch = Partial<InventoryOperationDraftItemViewModel>;

function isInventoryAction(value: string): value is AiInventoryOperationAction {
  return INVENTORY_ACTIONS.includes(value as AiInventoryOperationAction);
}

function isInventoryStatus(value: string): value is InventoryStatus {
  return INVENTORY_STATUSES.includes(value as InventoryStatus);
}

function optionalText(value: unknown) {
  const text = asText(value).trim();
  return text || undefined;
}

function nullableText(value: unknown) {
  const text = asText(value).trim();
  return text || null;
}

function optionalNumber(value: unknown) {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function optionalVersion(value: unknown) {
  const version = optionalNumber(value);
  return version !== null && Number.isInteger(version) && version > 0 ? version : undefined;
}

function textList(value: unknown) {
  return Array.isArray(value) ? value.map((item) => asText(item).trim()).filter(Boolean) : [];
}

function batchOptionsFromUnknown(value: unknown): AiInventoryBatchOption[] {
  return asDraftArray(value)
    .map((item) => {
      const rowVersion = optionalVersion(item.rowVersion ?? item.row_version);
      return {
        id: asText(item.id),
        label: asText(item.label),
        remainingQuantity: asNumber(item.remainingQuantity, 0),
        unit: asText(item.unit),
        expiryDate: nullableText(item.expiryDate),
        ...(rowVersion !== undefined ? { rowVersion } : {}),
      };
    })
    .filter((item) => item.id);
}

function mediaFromUnknown(value: unknown) {
  return isDraftRecord(value) ? value as unknown as MediaAsset : null;
}

export function inventoryOperationItemDisplayName(item: Pick<InventoryOperationDraftItemViewModel, 'targetType' | 'foodName' | 'ingredientName'>) {
  if (item.targetType === 'food') {
    return item.foodName?.trim() || item.ingredientName?.trim() || '成品食物';
  }
  return item.ingredientName?.trim() || item.foodName?.trim() || '食材';
}

export function inventoryOperationDraftFromRecord(draft: Record<string, unknown>): InventoryOperationDraftViewModel {
  return {
    draftType: 'inventory_operation',
    schemaVersion: 'inventory_operation.v1',
    source: isDraftRecord(draft.source) ? draft.source : undefined,
    operations: asDraftArray(draft.operations).map((item) => {
      const actionText = asText(item.action);
      const statusText = asText(item.status);
      const rawTargetType = asText(item.targetType ?? item.target_type).trim().toLowerCase();
      const foodId = nullableText(item.foodId ?? item.food_id);
      const ingredientId = nullableText(item.ingredientId ?? item.ingredient_id);
      const isFood = rawTargetType === 'food' || (!rawTargetType && Boolean(foodId));
      const foodName = nullableText(item.foodName ?? item.food_name);
      const ingredientName = nullableText(item.ingredientName ?? item.ingredient_name);
      return {
        action: isInventoryAction(actionText) ? actionText : '',
        targetType: isFood ? 'food' : 'ingredient',
        ingredientId: isFood ? null : (ingredientId ?? ''),
        ingredientName: isFood ? null : (ingredientName ?? '食材'),
        foodId: isFood ? foodId : null,
        foodName: isFood ? (foodName ?? '成品食物') : null,
        quantityTrackingMode: asText(item.quantityTrackingMode ?? item.quantity_tracking_mode) === 'not_track_quantity'
          ? 'not_track_quantity'
          : 'track_quantity',
        expectedIngredientRowVersion: isFood
          ? null
          : optionalVersion(item.expectedIngredientRowVersion ?? item.expected_ingredient_row_version),
        expectedFoodRowVersion: isFood
          ? (optionalVersion(item.expectedFoodRowVersion ?? item.expected_food_row_version) ?? null)
          : null,
        stateId: nullableText(item.stateId ?? item.state_id),
        expectedStateRowVersion: optionalVersion(item.expectedStateRowVersion ?? item.expected_state_row_version) ?? null,
        inventoryItemId: nullableText(item.inventoryItemId ?? item.inventory_item_id),
        expectedInventoryItemRowVersion: optionalVersion(
          item.expectedInventoryItemRowVersion ?? item.expected_inventory_item_row_version,
        ) ?? null,
        availabilityLevel: ['present_unknown', 'low', 'sufficient'].includes(
          asText(item.availabilityLevel ?? item.availability_level),
        )
          ? asText(item.availabilityLevel ?? item.availability_level) as 'present_unknown' | 'low' | 'sufficient'
          : null,
        quantity: item.quantity === null ? null : asNumber(item.quantity, 0),
        unit: asText(item.unit),
        purchaseDate: nullableText(item.purchaseDate ?? item.purchase_date),
        expiryDate: nullableText(item.expiryDate ?? item.expiry_date),
        storageLocation: nullableText(item.storageLocation ?? item.storage_location),
        status: isInventoryStatus(statusText) ? statusText : '',
        notes: asText(item.notes),
        lowStockThreshold: optionalNumber(item.lowStockThreshold ?? item.low_stock_threshold),
        reason: asText(item.reason),
        sourceQuantity: optionalNumber(item.sourceQuantity ?? item.source_quantity),
        sourceUnit: nullableText(item.sourceUnit ?? item.source_unit),
        conversionRatioToDefault: optionalNumber(item.conversionRatioToDefault ?? item.conversion_ratio_to_default),
        conversionNote: nullableText(item.conversionNote ?? item.conversion_note),
        image: mediaFromUnknown(item.image),
        remainingQuantity: optionalNumber(item.remainingQuantity ?? item.remaining_quantity),
        batchOptions: batchOptionsFromUnknown(item.batchOptions ?? item.batch_options),
        defaultUnit: optionalText(item.defaultUnit ?? item.default_unit),
        defaultStorage: optionalText(item.defaultStorage ?? item.default_storage),
        storageLocationOptions: textList(item.storageLocationOptions ?? item.storage_locations),
        ingredientStorageLocations: textList(item.ingredientStorageLocations ?? item.ingredient_storage_locations),
      };
    }),
  };
}

export function validateInventoryOperationDraftForSubmit(draft: InventoryOperationDraftViewModel) {
  if (draft.operations.length === 0) return '请至少保留一项库存变更';
  for (const item of draft.operations) {
    const itemName = inventoryOperationItemDisplayName(item);
    if (!item.action) {
      return `${itemName} 的库存变更方式无法识别，请重新选择`;
    }
    if (typeof item.quantity !== 'number' || !Number.isFinite(item.quantity) || item.quantity <= 0) {
      return `${itemName} 的变更数量需要大于 0`;
    }
    if (!item.unit.trim()) {
      return `${itemName} 的单位不能为空`;
    }
    if (item.action === 'dispose' && !item.reason.trim()) {
      return '丢弃库存必须填写原因';
    }
    if (item.action === 'consume' && item.inventoryItemId) {
      const hasBatch = item.batchOptions.some((option) => option.id === item.inventoryItemId);
      if (!hasBatch) {
        return `请从库存列表中选择要处理的${itemName}库存`;
      }
    }
  }
  return '';
}
