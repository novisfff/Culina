import { describe, expect, it } from 'vitest';
import type { InventoryOperationSummary } from '../../api/types/inventory';
import {
  buildRevertConfirmCopy,
  computeHistoryFilterCounts,
  filterHistoryOperations,
  formatOperationShortTime,
  getChangeTypeMeta,
  getEntityTypeLabel,
  getOperationHistoryStatus,
  getOperationVisualMeta,
  groupOperationsByDate,
  isRecipeCookWithinWindow,
  sliceRecentOperations,
} from './inventoryOperationHistoryModel';

function makeOp(overrides: Partial<InventoryOperationSummary> = {}): InventoryOperationSummary {
  return {
    operation_id: 'op-1',
    operation_type: 'shopping_intake',
    status: 'applied',
    applied_at: '2026-12-18T10:00:00.000Z',
    revertible_until: '2026-12-18T11:00:00.000Z',
    can_revert: true,
    actor_display_name: '小明',
    summary: {
      title: '登记本次购买',
      description: '完成 2 项',
      confirmed_count: 0,
      adjusted_count: 0,
      completed_count: 2,
      partial_count: 0,
    },
    ...overrides,
  };
}

describe('inventoryOperationHistoryModel', () => {
  const nowMs = Date.parse('2026-12-18T10:15:30.000Z');

  it('caps recent operations to newest 20 items', () => {
    const ops = Array.from({ length: 24 }, (_, idx) => makeOp({ operation_id: `op-${idx + 1}` }));
    const sliced = sliceRecentOperations(ops);
    expect(sliced).toHaveLength(20);
    expect(sliced[0].operation_id).toBe('op-1');
    expect(sliced[19].operation_id).toBe('op-20');
  });

  it('computes accurate filter counts and filters operations by status and revertibility', () => {
    const revertible = makeOp({ operation_id: 'op-revertible' });
    const expired = makeOp({
      operation_id: 'op-expired',
      revertible_until: '2026-12-18T09:00:00.000Z',
    });
    const reverted = makeOp({
      operation_id: 'op-reverted',
      status: 'reverted',
      can_revert: false,
    });
    const ops = [revertible, expired, reverted];

    expect(computeHistoryFilterCounts(ops, nowMs)).toEqual({
      all: 3,
      revertible: 1,
      reverted: 1,
    });
    expect(filterHistoryOperations(ops, 'all', nowMs).map((o) => o.operation_id)).toEqual([
      'op-revertible',
      'op-expired',
      'op-reverted',
    ]);
    expect(filterHistoryOperations(ops, 'revertible', nowMs).map((o) => o.operation_id)).toEqual([
      'op-revertible',
    ]);
    expect(filterHistoryOperations(ops, 'reverted', nowMs).map((o) => o.operation_id)).toEqual([
      'op-reverted',
    ]);
  });

  it('formats live countdown for revertible operations and distinguishes recipe_cook window deterministically', () => {
    const revertibleStatus = getOperationHistoryStatus(makeOp(), nowMs);
    expect(revertibleStatus).toEqual({
      kind: 'revertible',
      listLabel: '剩余 44:30',
      detailLabel: '可撤销',
      countdownLabel: '44:30',
    });

    const cookInWindow = makeOp({
      operation_type: 'recipe_cook',
      can_revert: false,
      revertible_until: '2026-12-18T10:45:00.000Z',
    });
    expect(isRecipeCookWithinWindow(cookInWindow, nowMs)).toBe(true);
    expect(getOperationHistoryStatus(cookInWindow, nowMs).kind).toBe('cook_in_window');

    const cookExpired = makeOp({
      operation_type: 'recipe_cook',
      can_revert: false,
      revertible_until: '2026-12-18T10:10:00.000Z',
    });
    expect(isRecipeCookWithinWindow(cookExpired, nowMs)).toBe(false);
    expect(getOperationHistoryStatus(cookExpired, nowMs).kind).toBe('applied');
  });

  it('groups operations into 今天, 昨天, and M月D日 周X buckets preserving order', () => {
    const todayOp = makeOp({ operation_id: 'op-today', applied_at: '2026-12-18T08:30:00.000Z' });
    const yesterdayOp = makeOp({ operation_id: 'op-yesterday', applied_at: '2026-12-17T08:30:00.000Z' });
    const earlierOp = makeOp({ operation_id: 'op-earlier', applied_at: '2026-12-15T08:30:00.000Z' });

    const groups = groupOperationsByDate([todayOp, yesterdayOp, earlierOp], nowMs);
    expect(groups.map((g) => g.label)).toEqual(['今天', '昨天', '12月15日 周二']);
    expect(groups[0].operations.map((o) => o.operation_id)).toEqual(['op-today']);
    expect(groups[1].operations.map((o) => o.operation_id)).toEqual(['op-yesterday']);
    expect(groups[2].operations.map((o) => o.operation_id)).toEqual(['op-earlier']);
  });

  it('maps entity types, change badges, operation icons/tones, short time, and revert confirm copy', () => {
    expect(getEntityTypeLabel('inventory_item')).toBe('库存批次');
    expect(getEntityTypeLabel('shopping_list_item')).toBe('采购清单');
    expect(getEntityTypeLabel('non_tracked_ingredient_state')).toBe('常备调料');
    expect(getEntityTypeLabel('food')).toBe('成品库存');
    expect(getEntityTypeLabel('ingredient')).toBe('食材档案');

    expect(getChangeTypeMeta('create')).toEqual({ label: '新增', tone: 'create' });
    expect(getChangeTypeMeta('update')).toEqual({ label: '更新', tone: 'update' });
    expect(getChangeTypeMeta('delete')).toEqual({ label: '删除', tone: 'delete' });

    expect(getOperationVisualMeta({ operation_type: 'shopping_intake', status: 'applied' })).toEqual({
      iconKey: 'cart',
      tone: 'intake',
    });
    expect(getOperationVisualMeta({ operation_type: 'dispose', status: 'applied' })).toEqual({
      iconKey: 'trash',
      tone: 'dispose',
    });
    expect(getOperationVisualMeta({ operation_type: 'recipe_cook', status: 'applied' })).toEqual({
      iconKey: 'cook',
      tone: 'cook',
    });
    expect(getOperationVisualMeta({ operation_type: 'dispose', status: 'reverted' })).toEqual({
      iconKey: 'trash',
      tone: 'reverted',
    });

    expect(formatOperationShortTime('invalid-date')).toBe('invalid-date');
    expect(formatOperationShortTime('2026-12-18T10:05:00.000Z')).toMatch(/^\d{2}:\d{2}$/);

    const withLines = buildRevertConfirmCopy('登记本次购买', 4);
    expect(withLines.desktop).toContain('4 项改动');
    expect(withLines.mobile).toContain('4 项改动');
    const withoutLines = buildRevertConfirmCopy('登记本次购买', 0);
    expect(withoutLines.desktop).toContain('恢复这次变更涉及的全部内容');
    expect(withoutLines.desktop).not.toContain('0 项');
  });
});
