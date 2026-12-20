import type {
  InventoryOperationChangeType,
  InventoryOperationEntityType,
  InventoryOperationResult,
  InventoryOperationSummary,
  InventoryOperationType,
} from '../../api/types/inventory';
import { addDateKeyDays, parseUtcIsoTimestamp, toDateKey } from '../../lib/date';
import { formatCountdown, isOperationStillRevertible } from './InventoryOperationBanner';

export const INVENTORY_HISTORY_MAX_ITEMS = 20;

export type InventoryHistoryFilter = 'all' | 'revertible' | 'reverted';

export type InventoryHistoryIconKey =
  | 'cart'
  | 'clipboard'
  | 'trash'
  | 'minus'
  | 'plus'
  | 'calendar'
  | 'cook'
  | 'sliders';

export type InventoryHistoryTone =
  | 'intake'
  | 'reconcile'
  | 'dispose'
  | 'consume'
  | 'cook'
  | 'reverted';

export type InventoryHistoryStatusKind =
  | 'revertible'
  | 'reverted'
  | 'cook_in_window'
  | 'applied';

export interface InventoryHistoryFilterCounts {
  all: number;
  revertible: number;
  reverted: number;
}

export interface InventoryHistoryDateGroup {
  key: string;
  label: string;
  operations: InventoryOperationSummary[];
}

export interface InventoryHistoryStatusPresentation {
  kind: InventoryHistoryStatusKind;
  listLabel: string;
  detailLabel: string;
  countdownLabel: string | null;
}

const WEEKDAY_LABELS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'] as const;

export function sliceRecentOperations(
  operations: InventoryOperationSummary[],
): InventoryOperationSummary[] {
  return operations.slice(0, INVENTORY_HISTORY_MAX_ITEMS);
}

export function getOperationRemainingMs(
  operation: Pick<InventoryOperationResult, 'revertible_until'> | null | undefined,
  nowMs: number,
): number {
  if (!operation) return 0;
  const deadlineMs = parseUtcIsoTimestamp(operation.revertible_until);
  if (deadlineMs === null) return 0;
  return Math.max(0, deadlineMs - nowMs);
}

export function isRecipeCookWithinWindow(
  operation: Pick<InventoryOperationResult, 'operation_type' | 'status' | 'revertible_until'> | null | undefined,
  nowMs: number,
): boolean {
  if (!operation) return false;
  if (operation.operation_type !== 'recipe_cook' || operation.status !== 'applied') {
    return false;
  }
  const deadlineMs = parseUtcIsoTimestamp(operation.revertible_until);
  return deadlineMs !== null && deadlineMs >= nowMs;
}

export function computeHistoryFilterCounts(
  operations: InventoryOperationSummary[],
  nowMs: number,
): InventoryHistoryFilterCounts {
  let revertible = 0;
  let reverted = 0;
  for (const operation of operations) {
    if (operation.status === 'reverted') {
      reverted += 1;
    } else if (isOperationStillRevertible(operation, nowMs)) {
      revertible += 1;
    }
  }
  return {
    all: operations.length,
    revertible,
    reverted,
  };
}

export function filterHistoryOperations(
  operations: InventoryOperationSummary[],
  filter: InventoryHistoryFilter,
  nowMs: number,
): InventoryOperationSummary[] {
  if (filter === 'revertible') {
    return operations.filter((operation) => isOperationStillRevertible(operation, nowMs));
  }
  if (filter === 'reverted') {
    return operations.filter((operation) => operation.status === 'reverted');
  }
  return operations;
}

export function getOperationHistoryStatus(
  operation: InventoryOperationResult,
  nowMs: number,
): InventoryHistoryStatusPresentation {
  if (operation.status === 'reverted') {
    return {
      kind: 'reverted',
      listLabel: '已撤销',
      detailLabel: '已撤销',
      countdownLabel: null,
    };
  }
  if (isOperationStillRevertible(operation, nowMs)) {
    const countdownLabel = formatCountdown(getOperationRemainingMs(operation, nowMs));
    return {
      kind: 'revertible',
      listLabel: `剩余 ${countdownLabel}`,
      detailLabel: '可撤销',
      countdownLabel,
    };
  }
  if (isRecipeCookWithinWindow(operation, nowMs)) {
    return {
      kind: 'cook_in_window',
      listLabel: '已生效',
      detailLabel: '已生效',
      countdownLabel: null,
    };
  }
  return {
    kind: 'applied',
    listLabel: '已生效',
    detailLabel: '已生效',
    countdownLabel: null,
  };
}

export function getOperationVisualMeta(
  operation: Pick<InventoryOperationResult, 'operation_type' | 'status'>,
): { iconKey: InventoryHistoryIconKey; tone: InventoryHistoryTone } {
  const iconKey = operationIconKey(operation.operation_type);
  if (operation.status === 'reverted') {
    return { iconKey, tone: 'reverted' };
  }
  switch (operation.operation_type) {
    case 'shopping_intake':
    case 'batch_create':
    case 'restock':
      return { iconKey, tone: 'intake' };
    case 'dispose':
      return { iconKey, tone: 'dispose' };
    case 'consume':
    case 'expiry_adjust':
      return { iconKey, tone: 'consume' };
    case 'recipe_cook':
      return { iconKey, tone: 'cook' };
    case 'reconciliation':
    case 'adjustment':
    default:
      return { iconKey, tone: 'reconcile' };
  }
}

function operationIconKey(operationType: InventoryOperationType): InventoryHistoryIconKey {
  switch (operationType) {
    case 'shopping_intake':
      return 'cart';
    case 'reconciliation':
      return 'clipboard';
    case 'dispose':
      return 'trash';
    case 'consume':
      return 'minus';
    case 'batch_create':
    case 'restock':
      return 'plus';
    case 'expiry_adjust':
      return 'calendar';
    case 'recipe_cook':
      return 'cook';
    case 'adjustment':
    default:
      return 'sliders';
  }
}

export function getEntityTypeLabel(entityType: InventoryOperationEntityType | string): string {
  switch (entityType) {
    case 'inventory_item':
      return '库存批次';
    case 'shopping_list_item':
      return '采购清单';
    case 'non_tracked_ingredient_state':
      return '常备调料';
    case 'food':
      return '成品库存';
    case 'ingredient':
      return '食材档案';
    default:
      return '库存项';
  }
}

export function getChangeTypeMeta(
  changeType: InventoryOperationChangeType | string,
): { label: string; tone: 'create' | 'update' | 'delete' } {
  if (changeType === 'create') {
    return { label: '新增', tone: 'create' };
  }
  if (changeType === 'delete') {
    return { label: '删除', tone: 'delete' };
  }
  return { label: '更新', tone: 'update' };
}

export function formatOperationShortTime(iso: string): string {
  const timestamp = parseUtcIsoTimestamp(iso);
  if (timestamp === null) {
    return iso;
  }
  const date = new Date(timestamp);
  const hours = String(date.getHours()).padStart(2, '0');
  const minutes = String(date.getMinutes()).padStart(2, '0');
  return `${hours}:${minutes}`;
}

export function formatOperationDateGroupLabel(
  dateKey: string,
  todayDateKey: string,
  yesterdayDateKey: string,
  date: Date,
): string {
  if (dateKey === todayDateKey) return '今天';
  if (dateKey === yesterdayDateKey) return '昨天';
  const month = date.getMonth() + 1;
  const day = date.getDate();
  const weekday = WEEKDAY_LABELS[date.getDay()] ?? '';
  return `${month}月${day}日 ${weekday}`.trim();
}

export function groupOperationsByDate(
  operations: InventoryOperationSummary[],
  nowMs: number,
): InventoryHistoryDateGroup[] {
  const todayDateKey = toDateKey(new Date(nowMs));
  const yesterdayDateKey = addDateKeyDays(todayDateKey, -1);
  const groups = new Map<string, InventoryHistoryDateGroup>();

  for (const operation of operations) {
    const timestamp = parseUtcIsoTimestamp(operation.applied_at);
    if (timestamp === null) {
      const existing = groups.get('unknown');
      if (existing) {
        existing.operations.push(operation);
      } else {
        groups.set('unknown', { key: 'unknown', label: '更早记录', operations: [operation] });
      }
      continue;
    }
    const date = new Date(timestamp);
    const key = toDateKey(date);
    const existing = groups.get(key);
    if (existing) {
      existing.operations.push(operation);
    } else {
      groups.set(key, {
        key,
        label: formatOperationDateGroupLabel(key, todayDateKey, yesterdayDateKey, date),
        operations: [operation],
      });
    }
  }

  return Array.from(groups.values());
}

export function buildRevertConfirmCopy(
  title: string,
  lineCount: number,
): { desktop: string; mobile: string } {
  if (lineCount > 0) {
    return {
      desktop: `确认要撤销「${title}」吗？撤销会恢复这次变更涉及的全部内容（共 ${lineCount} 项改动）。`,
      mobile: `撤销会恢复这次变更涉及的全部内容（共 ${lineCount} 项改动）`,
    };
  }
  return {
    desktop: `确认要撤销「${title}」吗？撤销会恢复这次变更涉及的全部内容。`,
    mobile: '撤销会恢复这次变更涉及的全部内容',
  };
}
