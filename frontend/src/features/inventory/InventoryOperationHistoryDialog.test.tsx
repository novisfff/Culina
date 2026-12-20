// @vitest-environment jsdom

import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type {
  InventoryOperationDetail,
  InventoryOperationSummary,
} from '../../api/types';
import { InventoryOperationHistoryDialog } from './InventoryOperationHistoryDialog';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;
const originalMatchMedia = window.matchMedia;

function setViewportMobile(mobile: boolean) {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    configurable: true,
    value: vi.fn((query: string) => ({
      matches: query.includes('max-width: 767px') ? mobile : false,
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  });
}

function makeSummary(
  overrides: Partial<InventoryOperationSummary> = {},
): InventoryOperationSummary {
  return {
    operation_id: 'op-1',
    operation_type: 'shopping_intake',
    status: 'applied',
    applied_at: '2026-07-11T08:01:00.000Z',
    revertible_until: '2026-07-11T08:16:00.000Z',
    can_revert: true,
    actor_display_name: '小明',
    summary: {
      title: '本次购买已记录',
      description: '完成 2 项',
      confirmed_count: 0,
      adjusted_count: 0,
      completed_count: 2,
      partial_count: 0,
    },
    ...overrides,
  };
}

const detail: InventoryOperationDetail = {
  ...makeSummary(),
  lines: [
    {
      sequence: 1,
      entity_type: 'inventory_item',
      change_type: 'create',
      title: '牛奶',
      description: '新增 6 盒',
    },
    {
      sequence: 2,
      entity_type: 'shopping_list_item',
      change_type: 'update',
      title: '牛奶采购项',
      description: '标记为已买',
    },
  ],
};

function renderDialog(
  props: Partial<Parameters<typeof InventoryOperationHistoryDialog>[0]> = {},
) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  const operations = props.operations ?? [
    makeSummary(),
    makeSummary({
      operation_id: 'op-2',
      operation_type: 'reconciliation',
      applied_at: '2026-07-10T08:01:00.000Z',
      actor_display_name: '小红',
      summary: {
        title: '本次盘点已完成',
        description: '确认 1 项',
        confirmed_count: 1,
        adjusted_count: 0,
        completed_count: 1,
        partial_count: 0,
      },
      can_revert: false,
    }),
  ];
  const defaults: Parameters<typeof InventoryOperationHistoryDialog>[0] = {
    open: true,
    operations,
    loading: false,
    busy: false,
    errorMessage: null,
    selectedOperationId: 'op-1',
    detail,
    detailLoading: false,
    detailError: null,
    conflictMessage: null,
    now: () => Date.parse('2026-07-11T08:05:00.000Z'),
    onClose: vi.fn(),
    onSelectOperation: vi.fn(),
    onLoadDetail: vi.fn(),
    onRevert: vi.fn(),
    onRetry: vi.fn(),
    ...props,
  };
  act(() => {
    root!.render(<InventoryOperationHistoryDialog {...defaults} />);
  });
  return defaults;
}

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    configurable: true,
    value: originalMatchMedia,
  });
});

describe('InventoryOperationHistoryDialog', () => {
  it('renders newest 20 list grouped by date, structured detail lines, and no redundant close footer on desktop', () => {
    const many = Array.from({ length: 22 }, (_, index) =>
      makeSummary({
        operation_id: `op-${index + 1}`,
        summary: {
          title: `操作 ${index + 1}`,
          description: `描述 ${index + 1}`,
          confirmed_count: 0,
          adjusted_count: 0,
          completed_count: 1,
          partial_count: 0,
        },
      }),
    );
    renderDialog({
      operations: many,
      selectedOperationId: 'op-1',
      detail: {
        ...detail,
        operation_id: 'op-1',
        summary: many[0].summary,
      },
    });
    expect(container!.textContent).toContain('最近 20 次');
    expect(container!.textContent).toContain('今天');
    expect(container!.textContent).toContain('操作 1');
    expect(container!.textContent).toContain('操作 20');
    expect(container!.textContent).not.toContain('操作 22');
    expect(container!.textContent).toContain('牛奶');
    expect(container!.textContent).toContain('库存批次');
    expect(container!.textContent).toContain('新增 6 盒');
    expect(container!.textContent).toContain('牛奶采购项');
    expect(container!.textContent).toContain('采购清单');
    expect(container!.querySelector('.workspace-overlay-footer')).toBeNull();
  });

  it('auto-selects the newest operation on desktop when none is selected', () => {
    const props = renderDialog({
      selectedOperationId: null,
      detail: null,
    });
    expect(props.onSelectOperation).toHaveBeenCalledWith('op-1');
    expect(props.onLoadDetail).toHaveBeenCalledWith('op-1');
  });

  it('filters operations by revertible and reverted status with filter-empty recovery', () => {
    renderDialog({
      operations: [
        makeSummary({ operation_id: 'op-1', can_revert: true }),
        makeSummary({
          operation_id: 'op-2',
          status: 'applied',
          can_revert: false,
          summary: {
            title: '已过窗口盘点',
            description: '确认 1 项',
            confirmed_count: 1,
            adjusted_count: 0,
            completed_count: 1,
            partial_count: 0,
          },
        }),
      ],
      selectedOperationId: 'op-1',
    });

    const revertedPill = Array.from(container!.querySelectorAll('.inventory-operation-history-filter-pill')).find((btn) =>
      btn.textContent?.includes('已撤销'),
    );
    act(() => {
      revertedPill!.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    expect(container!.textContent).toContain('当前筛选下没有记录');

    const resetBtn = Array.from(container!.querySelectorAll('button')).find((btn) =>
      btn.textContent === '查看全部',
    );
    act(() => {
      resetBtn!.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    expect(container!.textContent).toContain('已过窗口盘点');
  });

  it('requires explicit two-step danger confirmation and focuses cancel first', () => {
    const props = renderDialog({
      operations: [
        makeSummary({ can_revert: true, actor_display_name: '我自己' }),
      ],
      selectedOperationId: 'op-1',
    });

    const revert = Array.from(container!.querySelectorAll('button')).find((button) =>
      button.textContent?.includes('撤销本次变更'),
    );
    expect(revert).toBeTruthy();
    act(() => {
      revert!.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    expect(props.onRevert).not.toHaveBeenCalled();
    expect(container!.textContent).toContain('恢复这次变更涉及的全部内容');
    expect(container!.textContent).toContain('共 2 项改动');

    const cancel = Array.from(container!.querySelectorAll('button')).find((button) =>
      button.textContent === '取消',
    );
    expect(document.activeElement).toBe(cancel);

    act(() => {
      cancel!.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    expect(props.onRevert).not.toHaveBeenCalled();
    expect(container!.textContent).toContain('撤销本次变更');

    const revertAgain = Array.from(container!.querySelectorAll('button')).find((button) =>
      button.textContent?.includes('撤销本次变更'),
    );
    act(() => {
      revertAgain!.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    const confirm = Array.from(container!.querySelectorAll('button')).find((button) =>
      button.textContent === '确认撤销',
    );
    act(() => {
      confirm!.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    expect(props.onRevert).toHaveBeenCalledWith('op-1');
  });

  it('hides revert for ineligible operations and keeps conflict notice open with retry', () => {
    const props = renderDialog({
      operations: [
        makeSummary({
          can_revert: false,
          status: 'reverted',
          summary: {
            title: '本次购买已记录',
            description: '已撤销',
            confirmed_count: 0,
            adjusted_count: 0,
            completed_count: 2,
            partial_count: 0,
          },
        }),
      ],
      selectedOperationId: 'op-1',
      detail: {
        ...detail,
        status: 'reverted',
        can_revert: false,
      },
      conflictMessage: '撤销窗口已过，无法撤销本次操作',
    });
    expect(container!.textContent).toContain('已撤销');
    const revertButtons = Array.from(container!.querySelectorAll('button')).filter((button) =>
      button.textContent?.includes('撤销本次变更') || button.textContent === '确认撤销',
    );
    expect(revertButtons).toHaveLength(0);
    expect(container!.textContent).toContain('暂时无法撤销');
    expect(container!.textContent).toContain('撤销窗口已过');
    expect(props.onClose).not.toHaveBeenCalled();

    const retry = Array.from(container!.querySelectorAll('button')).find((button) =>
      button.textContent === '重新检查',
    );
    act(() => {
      retry!.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    expect(props.onRetry).toHaveBeenCalledTimes(1);
  });

  it('loads selected detail and supports immediate result undo path', () => {
    const props = renderDialog({
      selectedOperationId: null,
      detail: null,
      initialOperationId: 'op-1',
    });
    expect(props.onSelectOperation).toHaveBeenCalledWith('op-1');
    expect(props.onLoadDetail).toHaveBeenCalledWith('op-1');

    const second = Array.from(container!.querySelectorAll('button')).find((button) =>
      button.textContent?.includes('本次盘点已完成'),
    );
    act(() => {
      second!.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    expect(props.onSelectOperation).toHaveBeenCalledWith('op-2');
    expect(props.onLoadDetail).toHaveBeenCalledWith('op-2');
  });

  it('uses mobile list-to-detail drill-down with sticky revert footer and direct detail entry', () => {
    setViewportMobile(true);
    const props = renderDialog({
      selectedOperationId: 'op-1',
      initialOperationId: null,
    });

    // Starts on list screen with no footer and visible date groups
    expect(container!.querySelector('.inventory-operation-history-mobile-list-shell')).not.toBeNull();
    expect(container!.querySelector('.workspace-overlay-footer')).toBeNull();
    expect(container!.textContent).toContain('今天');
    expect(container!.textContent).toContain('昨天');

    // Tap first row to drill into detail screen
    const firstRow = Array.from(container!.querySelectorAll('.inventory-operation-history-row'))[0];
    act(() => {
      firstRow!.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    expect(props.onSelectOperation).toHaveBeenCalledWith('op-1');
    expect(container!.querySelector('.inventory-operation-history-modal')).toHaveClass('is-mobile-detail');
    expect(container!.querySelector('.inventory-operation-history-back-btn')?.textContent).toContain('变更记录');
    expect(container!.querySelector('.workspace-overlay-footer')).not.toBeNull();

    // Two-step revert in sticky footer
    const trigger = container!.querySelector('.inventory-operation-history-mobile-revert-trigger');
    act(() => {
      trigger!.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    const confirm = Array.from(container!.querySelectorAll('.workspace-overlay-footer button')).find((btn) =>
      btn.textContent === '确认撤销',
    );
    act(() => {
      confirm!.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    expect(props.onRevert).toHaveBeenCalledWith('op-1');

    // Navigate back to list
    const backBtn = container!.querySelector('.inventory-operation-history-back-btn');
    act(() => {
      backBtn!.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    expect(container!.querySelector('.inventory-operation-history-mobile-list-shell')).not.toBeNull();

    // Direct entry with initialOperationId lands on mobile detail screen
    act(() => root?.unmount());
    container?.remove();
    renderDialog({
      selectedOperationId: 'op-1',
      initialOperationId: 'op-1',
    });
    expect(container!.querySelector('.inventory-operation-history-modal')).toHaveClass('is-mobile-detail');
  });

  it('renders loading, compact empty, full error, and detail error states cleanly', () => {
    renderDialog({ loading: true, operations: [] });
    expect(container!.textContent).toContain('正在加载变更记录');
    expect(container!.querySelector('.inventory-operation-history-modal')).toHaveClass('is-compact');

    act(() => root?.unmount());
    container?.remove();
    renderDialog({ loading: false, operations: [], selectedOperationId: null, detail: null });
    const emptyModal = container!.querySelector('.inventory-operation-history-modal');
    expect(emptyModal).toHaveClass('is-compact', 'is-empty');
    expect(container!.querySelector('.inventory-operation-history-empty')).not.toBeNull();
    expect(container!.textContent).toContain('还没有库存变更记录');
    expect(container!.querySelector('.workspace-overlay-footer')).toBeNull();

    act(() => root?.unmount());
    container?.remove();
    const fullErrorProps = renderDialog({
      loading: false,
      operations: [],
      selectedOperationId: null,
      detail: null,
      errorMessage: '加载操作记录失败',
    });
    expect(container!.textContent).toContain('加载操作记录失败');
    const retryFull = Array.from(container!.querySelectorAll('button')).find((btn) =>
      btn.textContent === '重试加载',
    );
    act(() => {
      retryFull!.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    expect(fullErrorProps.onRetry).toHaveBeenCalledTimes(1);

    act(() => root?.unmount());
    container?.remove();
    renderDialog({
      errorMessage: '后台刷新失败',
      detailError: '详情加载失败',
    });
    expect(container!.textContent).toContain('后台刷新失败');
    expect(container!.textContent).toContain('详情加载失败');
  });

  it('shows operation progress while reverting a history entry and locks close button', () => {
    renderDialog({ busy: true });

    const progress = container!.querySelector('.ui-operation-loading-overlay');
    expect(progress?.textContent).toContain('正在撤销库存变更');
    expect(progress?.getAttribute('aria-busy')).toBe('true');
    expect(container!.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.disabled).toBe(true);
  });

  it('explains whole-cook revert entry for recipe_cook operations within window and expired copy past deadline', () => {
    const fixedNow = Date.parse('2026-07-11T08:05:00.000Z');
    const inWindowSummary = makeSummary({
      operation_id: 'op-cook-1',
      operation_type: 'recipe_cook',
      status: 'applied',
      revertible_until: new Date(fixedNow + 30 * 60 * 1000).toISOString(),
      can_revert: false,
      summary: {
        title: '做菜扣减库存',
        description: '番茄炒蛋扣减 2 项库存',
        confirmed_count: 0,
        adjusted_count: 2,
        completed_count: 0,
        partial_count: 0,
      },
    });
    renderDialog({
      operations: [inWindowSummary],
      selectedOperationId: 'op-cook-1',
      detail: { ...detail, ...inWindowSummary, lines: [] },
      now: () => fixedNow,
    });

    expect(container!.textContent).toContain('请前往菜谱页撤销整条做菜记录');
    expect(container!.textContent).not.toContain('已超过可撤销时间');

    act(() => root?.unmount());
    container?.remove();
    const expiredSummary = makeSummary({
      ...inWindowSummary,
      operation_id: 'op-cook-expired',
      revertible_until: new Date(fixedNow - 60 * 1000).toISOString(),
    });
    renderDialog({
      operations: [expiredSummary],
      selectedOperationId: 'op-cook-expired',
      detail: { ...detail, ...expiredSummary, lines: [] },
      now: () => fixedNow,
    });
    expect(container!.textContent).toContain('该扣减来自菜谱做菜记录，已超过可撤销时间');
    expect(container!.textContent).not.toContain('请前往菜谱页撤销');
  });
});
