// @vitest-environment jsdom

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/request';
import type { VersionedInventoryItemRef } from '../../api/types';
import type { ExpiryInventoryActionGroup, InventoryActionBatch } from './inventoryActionModel';
import { InventoryActionDialog } from './InventoryActionDialog';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

const REFERENCE_DATE = '2026-07-11';

function batch(overrides: Partial<InventoryActionBatch> & Pick<InventoryActionBatch, 'inventoryItemId' | 'daysLeft' | 'expiryDate'>): InventoryActionBatch {
  return {
    inventoryItemId: overrides.inventoryItemId,
    rowVersion: overrides.rowVersion ?? 1,
    remainingQuantity: overrides.remainingQuantity ?? 1,
    unit: overrides.unit ?? '个',
    storageLocation: overrides.storageLocation ?? '冷藏',
    purchaseDate: overrides.purchaseDate ?? '2026-07-01',
    expiryDate: overrides.expiryDate,
    daysLeft: overrides.daysLeft,
    expiryAlertSnoozedUntil: overrides.expiryAlertSnoozedUntil ?? null,
    expiryReviewedAt: overrides.expiryReviewedAt ?? null,
    expiryReviewedBy: overrides.expiryReviewedBy ?? null,
    presenceOnly: overrides.presenceOnly,
    target: overrides.target ?? {
      targetKind: 'inventory_item',
      inventoryItemId: overrides.inventoryItemId,
      expectedRowVersion: overrides.rowVersion ?? 1,
    },
  };
}

const mixedGroup: ExpiryInventoryActionGroup = {
  kind: 'expiry',
  id: 'expiry:ingredient-tomato',
  ingredientId: 'ingredient-tomato',
  ingredientName: '番茄',
  severity: 'expired',
  batches: [
    batch({
      inventoryItemId: 'expired-a',
      daysLeft: -2,
      expiryDate: '2026-07-09',
      remainingQuantity: 2,
      unit: '盒',
      expiryReviewedAt: '2026-07-08T10:00:00Z',
      expiryReviewedBy: 'user-linran',
      expiryAlertSnoozedUntil: '2026-07-10',
    }),
    batch({
      inventoryItemId: 'expired-b',
      daysLeft: -1,
      expiryDate: '2026-07-10',
      remainingQuantity: 1,
      unit: '盒',
    }),
    batch({
      inventoryItemId: 'upcoming-a',
      daysLeft: 2,
      expiryDate: '2026-07-13',
      remainingQuantity: 500,
      unit: '克',
    }),
    batch({
      inventoryItemId: 'upcoming-b',
      daysLeft: 5,
      expiryDate: '2026-07-16',
      remainingQuantity: 1,
      unit: '袋',
    }),
  ],
  expiredBatchCount: 2,
  todayBatchCount: 0,
  soonBatchCount: 1,
  laterBatchCount: 1,
  totalBatchCount: 4,
  quantityLabels: ['3 盒', '500 克', '1 袋'],
  storageLocations: ['冷藏'],
  earliestExpiryDate: '2026-07-09',
  earliestDaysLeft: -2,
  title: '番茄需要处理',
  detail: '2 批已过期，1 批 3 天内到期，1 批 7 天内到期',
  primaryAction: 'manage_expiry',
  targetKind: 'inventory_item',
};

const upcomingOnlyGroup: ExpiryInventoryActionGroup = {
  ...mixedGroup,
  id: 'expiry:ingredient-milk',
  ingredientId: 'ingredient-milk',
  ingredientName: '牛奶',
  severity: 'expires_soon',
  batches: [
    batch({
      inventoryItemId: 'milk-a',
      daysLeft: 1,
      expiryDate: '2026-07-12',
      remainingQuantity: 2,
      unit: '盒',
    }),
    batch({
      inventoryItemId: 'milk-b',
      daysLeft: 3,
      expiryDate: '2026-07-14',
      remainingQuantity: 1,
      unit: '盒',
    }),
  ],
  expiredBatchCount: 0,
  todayBatchCount: 0,
  soonBatchCount: 2,
  laterBatchCount: 0,
  totalBatchCount: 2,
  quantityLabels: ['3 盒'],
  earliestExpiryDate: '2026-07-12',
  earliestDaysLeft: 1,
  title: '牛奶需要处理',
  detail: '2 批 3 天内到期',
};

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

type RenderOptions = {
  group?: ExpiryInventoryActionGroup;
  busy?: boolean;
  errorMessage?: string | null;
  conflictState?: 'none' | 'review_again';
  onDispose?: (items: VersionedInventoryItemRef[]) => Promise<void>;
  onSnooze?: (args: {
    action: 'retain_expired' | 'snooze_upcoming';
    items: VersionedInventoryItemRef[];
    snoozedUntil: string;
  }) => Promise<void>;
  onCorrectExpiry?: (args: {
    inventoryItemId: string;
    expectedRowVersion: number;
    expiryDate: string;
  }) => Promise<void>;
};

function renderDialog(options: RenderOptions = {}) {
  const onClose = vi.fn();
  const onDispose = options.onDispose ?? vi.fn(async () => undefined);
  const onSnooze = options.onSnooze ?? vi.fn(async () => undefined);
  const onCorrectExpiry = options.onCorrectExpiry ?? vi.fn(async () => undefined);
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
  const renderWith = (next: RenderOptions) => {
    act(() => {
      root?.render(
        <InventoryActionDialog
          open
          group={next.group ?? options.group ?? mixedGroup}
          referenceDate={REFERENCE_DATE}
          busy={next.busy ?? options.busy ?? false}
          errorMessage={next.errorMessage === undefined ? (options.errorMessage ?? null) : next.errorMessage}
          conflictState={next.conflictState ?? options.conflictState ?? 'none'}
          onClose={onClose}
          onDispose={next.onDispose ?? onDispose}
          onSnooze={next.onSnooze ?? onSnooze}
          onCorrectExpiry={next.onCorrectExpiry ?? onCorrectExpiry}
        />,
      );
    });
  };
  renderWith(options);
  return { onClose, onDispose, onSnooze, onCorrectExpiry, view: container, rerender: renderWith };
}

function selectedIds(view: HTMLElement) {
  return [...view.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')]
    .filter((input) => input.checked && !input.disabled)
    .map((input) => input.value)
    .sort();
}


function navigatePickerToMonth(targetYear: number, targetMonth: number) {
  const targetOrdinal = targetYear * 12 + targetMonth;
  for (let i = 0; i < 24; i += 1) {
    const label = document.body.querySelector('.ui-date-picker-month-head strong')?.textContent ?? '';
    const match = /(\d{4})年(\d{1,2})月/.exec(label);
    if (!match) break;
    const currentOrdinal = Number(match[1]) * 12 + Number(match[2]);
    if (currentOrdinal === targetOrdinal) return;
    const btnLabel = currentOrdinal > targetOrdinal ? '上个月' : '下个月';
    act(() => {
      document.body.querySelector<HTMLButtonElement>(`button[aria-label="${btnLabel}"]`)?.click();
    });
  }
}

function clickButton(view: HTMLElement, label: string) {
  const button = [...view.querySelectorAll('button')].find((node) => node.textContent?.includes(label));
  expect(button, `button "${label}"`).toBeTruthy();
  act(() => button?.click());
  return button as HTMLButtonElement;
}

describe('InventoryActionDialog', () => {
  it('keeps mobile batch rows compact without turning correction into a text link', () => {
    const styles = readFileSync(resolve(__dirname, '../../styles/10-inventory-actions.css'), 'utf8');
    const mobileStyles = styles.slice(styles.indexOf('@media (max-width: 767px)'));

    expect(mobileStyles).toContain(`.inventory-action-batch-list {
    gap: 6px;
  }`);
    expect(mobileStyles).toContain(`.inventory-action-batch-row {
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 6px 8px;
    padding: 10px;
    align-items: center;
  }`);
    expect(mobileStyles).toContain(`.inventory-action-correct-button {
    align-self: center;`);
  });

  it('uses the shared modal, footer, action button, and status badge foundations', () => {
    const { view } = renderDialog();

    const modal = view.querySelector('.workspace-modal');
    expect(modal).not.toBeNull();
    expect(modal?.classList.contains('inventory-action-modal')).toBe(false);
    expect(modal?.querySelector(':scope > .workspace-overlay-body > .inventory-action-scroll')).toBeNull();
    expect(modal?.querySelector(':scope > .workspace-overlay-footer .inventory-action-footer-summary')).toBeNull();
    expect(modal?.querySelector(':scope > .workspace-overlay-footer > .workspace-overlay-footer-info')).not.toBeNull();

    const intentGroup = view.querySelector('[role="radiogroup"][aria-label="库存变更方式"]');
    const intentButton = [...(intentGroup?.querySelectorAll('button') ?? [])].find((node) =>
      node.textContent?.includes('暂时保留'),
    );
    const disposeOption = [...(intentGroup?.querySelectorAll('button') ?? [])].find((node) =>
      node.textContent?.trim() === '丢弃',
    );
    const correctButton = [...view.querySelectorAll('button')].find((node) =>
      node.textContent?.includes('修正日期'),
    );
    expect(intentGroup).not.toBeNull();
    expect(intentButton?.classList.contains('ui-option-chip')).toBe(true);
    expect(disposeOption?.getAttribute('aria-checked')).toBe('true');
    expect(correctButton?.classList.contains('ghost-button')).toBe(true);
    expect(view.querySelector('.ui-status-badge.tone-danger')).not.toBeNull();
    expect(view.querySelector<HTMLInputElement>('input.inventory-action-checkbox')?.ariaLabel).toContain('选择');
  });

  it('separates expired and upcoming batches and defaults to expired selection', () => {
    const { view } = renderDialog();

    expect(view.textContent).toContain('已过期库存');
    expect(view.textContent).toContain('即将到期库存');
    expect(selectedIds(view)).toEqual(['expired-a', 'expired-b']);
  });

  it('selects all upcoming rows when the group has no expired batches', () => {
    const { view } = renderDialog({ group: upcomingOnlyGroup });
    expect(selectedIds(view)).toEqual(['milk-a', 'milk-b']);
  });

  it('resets selection when switching disposal, temporary retention, and future snooze', () => {
    const { view } = renderDialog();

    clickButton(view, '丢弃');
    expect(selectedIds(view)).toEqual(['expired-a', 'expired-b']);

    clickButton(view, '暂时保留');
    expect(selectedIds(view)).toEqual(['expired-a', 'expired-b']);

    clickButton(view, '稍后提醒');
    expect(selectedIds(view)).toEqual(['upcoming-a', 'upcoming-b']);

    clickButton(view, '丢弃');
    expect(selectedIds(view)).toEqual(['expired-a', 'expired-b']);
  });

  it('blocks selecting unexpired rows for disposal and temporary retention', () => {
    const { view } = renderDialog();

    clickButton(view, '丢弃');
    const upcomingCheckbox = view.querySelector<HTMLInputElement>('input[value="upcoming-a"]');
    expect(upcomingCheckbox?.disabled).toBe(true);

    clickButton(view, '暂时保留');
    expect(view.querySelector<HTMLInputElement>('input[value="upcoming-a"]')?.disabled).toBe(true);
  });

  it('blocks selecting expired rows for future snooze', () => {
    const { view } = renderDialog();
    clickButton(view, '稍后提醒');
    expect(view.querySelector<HTMLInputElement>('input[value="expired-a"]')?.disabled).toBe(true);
    expect(selectedIds(view)).toEqual(['upcoming-a', 'upcoming-b']);
  });

  it('edits exactly one row for date correction and submits its row version', async () => {
    const onCorrectExpiry = vi.fn(async () => undefined);
    const { view } = renderDialog({ onCorrectExpiry });

    const correctButtons = [...view.querySelectorAll('button')].filter((node) =>
      node.textContent?.includes('修正日期'),
    );
    expect(correctButtons).toHaveLength(4);
    act(() => correctButtons[0]?.click());

    expect(view.textContent).toMatch(/更正.+到期日/);
    const dateTrigger = view.querySelector<HTMLButtonElement>('button[data-field-key="corrected-expiry-date"]');
    expect(dateTrigger).not.toBeNull();
    act(() => {
      dateTrigger?.click();
    });
    const targetDay = document.body.querySelector<HTMLButtonElement>('button[data-date-key="2026-07-20"]');
    expect(targetDay).not.toBeNull();
    act(() => {
      targetDay?.click();
    });

    await act(async () => {
      clickButton(view, '保存更正');
    });

    expect(onCorrectExpiry).toHaveBeenCalledWith({
      inventoryItemId: 'expired-a',
      expectedRowVersion: 1,
      expiryDate: '2026-07-20',
    });
  });

  it('shows disposal confirmation with ingredient, batch count, and summed quantities by unit', async () => {
    const onDispose = vi.fn(async () => undefined);
    const { view } = renderDialog({ onDispose });

    clickButton(view, '丢弃所选库存');

    expect(view.textContent).toContain('确认丢弃');
    expect(view.textContent).toContain('番茄');
    expect(view.textContent).toMatch(/2\s*个批次|2\s*批/);
    const footer = view.querySelector('.workspace-overlay-footer-info');
    expect(footer?.textContent).toContain('3 盒');
    expect(footer?.textContent).not.toContain('500 克');
    expect(view.querySelector('.inventory-action-batch-section')?.textContent).not.toContain('即将到期批次');
    expect(view.querySelector('.inventory-action-batch-list')?.textContent ?? '').not.toContain('500 克');

    await act(async () => {
      clickButton(view, '确认丢弃');
    });

    expect(onDispose).toHaveBeenCalledWith([
      { inventory_item_id: 'expired-a', expected_row_version: 1 },
      { inventory_item_id: 'expired-b', expected_row_version: 1 },
    ]);
  });

  it('offers tomorrow, three-days-later, and custom reminder presets with UTC-safe bounds', async () => {
    const onSnooze = vi.fn(async () => undefined);
    const { view } = renderDialog({ onSnooze });

    clickButton(view, '暂时保留');
    expect(view.textContent).toContain('明天');
    expect(view.textContent).toContain('3 天后');
    expect(view.textContent).toContain('自定义日期');
    expect(view.textContent).toContain('原到期日');

    clickButton(view, '自定义日期');
    const customTrigger = view.querySelector<HTMLButtonElement>('button[data-field-key="custom-snooze-date"]');
    expect(customTrigger).not.toBeNull();
    act(() => {
      customTrigger?.click();
    });
    navigatePickerToMonth(2026, 7);
    expect(document.body.querySelector<HTMLButtonElement>('button[data-date-key="2026-07-11"]')?.disabled).toBe(true);
    expect(document.body.querySelector<HTMLButtonElement>('button[data-date-key="2026-07-12"]')?.disabled).toBe(false);
    navigatePickerToMonth(2026, 8);
    expect(document.body.querySelector<HTMLButtonElement>('button[data-date-key="2026-08-10"]')?.disabled).toBe(false);
    expect(document.body.querySelector<HTMLButtonElement>('button[data-date-key="2026-08-11"]')?.disabled).toBe(true);
    act(() => {
      customTrigger?.click();
    });

    clickButton(view, '明天');
    await act(async () => {
      clickButton(view, '确认暂时保留');
    });

    expect(onSnooze).toHaveBeenCalledWith({
      action: 'retain_expired',
      items: [
        { inventory_item_id: 'expired-a', expected_row_version: 1 },
        { inventory_item_id: 'expired-b', expected_row_version: 1 },
      ],
      snoozedUntil: '2026-07-12',
    });
  });

  it('enforces custom date bounds before submission', async () => {
    const onSnooze = vi.fn(async () => undefined);
    const { view } = renderDialog({ onSnooze });

    clickButton(view, '暂时保留');
    clickButton(view, '自定义日期');
    const customTrigger = view.querySelector<HTMLButtonElement>('button[data-field-key="custom-snooze-date"]');
    expect(customTrigger).not.toBeNull();
    act(() => {
      customTrigger?.click();
    });
    navigatePickerToMonth(2026, 7);

    const todayBtn = document.body.querySelector<HTMLButtonElement>(`button[data-date-key="${REFERENCE_DATE}"]`);
    expect(todayBtn?.disabled).toBe(true);
    act(() => {
      todayBtn?.click();
    });

    const validBtn = document.body.querySelector<HTMLButtonElement>('button[data-date-key="2026-07-20"]');
    expect(validBtn?.disabled).toBe(false);
    act(() => {
      validBtn?.click();
    });
    await act(async () => {
      clickButton(view, '确认暂时保留');
    });
    expect(onSnooze).toHaveBeenCalledWith(
      expect.objectContaining({
        action: 'retain_expired',
        snoozedUntil: '2026-07-20',
      }),
    );
  });

  it('keeps unlike units separate in selection summary', () => {
    const { view } = renderDialog();
    clickButton(view, '稍后提醒');
    expect(view.textContent).toContain('500 克');
    expect(view.textContent).toContain('1 袋');
    expect(view.textContent).not.toMatch(/501/);
  });

  it('shows neutral prior review copy without raw reviewer IDs', () => {
    const { view } = renderDialog();
    expect(view.textContent).toContain('已选择暂时保留');
    expect(view.textContent).toMatch(/再次提醒|原到期日/);
    expect(view.textContent).not.toContain('user-linran');
  });

  it('clears selection on conflict/review-again and only submits explicitly re-selected batches', async () => {
    const onDispose = vi.fn(async () => {
      throw new ApiError({
        status: 409,
        detail: '库存状态已变化',
        path: '/api/inventory/dispose-expired',
        payload: { detail: '库存状态已变化' },
      });
    });
    const { onClose, view } = renderDialog({
      onDispose,
      conflictState: 'review_again',
      errorMessage: '家人刚刚改动了这批库存，请重新确认后再提交。',
    });

    expect(view.textContent).toContain('重新确认');
    expect(view.textContent).toContain('家人刚刚改动了这批库存');
    expect(view.querySelector('.workspace-overlay-root')).not.toBeNull();

    // Must start with zero batches checked so conflict recovery never silently widens disposal scope.
    const checkboxes = Array.from(view.querySelectorAll<HTMLInputElement>('input[type="checkbox"]'));
    expect(checkboxes.length).toBeGreaterThanOrEqual(2);
    expect(checkboxes.every((box) => !box.checked)).toBe(true);
    const primaryBeforeSelect = Array.from(view.querySelectorAll<HTMLButtonElement>('button')).find((btn) =>
      btn.textContent?.includes('丢弃所选库存'),
    );
    expect(primaryBeforeSelect?.disabled).toBe(true);

    // Explicitly re-check only the first expired batch and submit.
    await act(async () => {
      checkboxes[0]!.click();
    });
    clickButton(view, '丢弃所选库存');
    await act(async () => {
      clickButton(view, '确认丢弃');
    });

    expect(onDispose).toHaveBeenCalledWith([{ inventory_item_id: 'expired-a', expected_row_version: 1 }]);
    expect(onClose).not.toHaveBeenCalled();
    expect(view.querySelector('.workspace-overlay-root')).not.toBeNull();
  });

  it('disables close and duplicate submission while busy without trapping focus', () => {
    const { onClose, view } = renderDialog({ busy: true });

    expect(view.querySelector('[role="status"]')?.textContent).toContain('正在更新库存');
    act(() => view.querySelector<HTMLDivElement>('.workspace-overlay-backdrop')?.click());
    act(() => view.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.click());
    act(() => view.querySelector<HTMLButtonElement>('button.ui-form-actions-secondary')?.click());

    expect(onClose).not.toHaveBeenCalled();
    expect(view.querySelector<HTMLButtonElement>('button.ui-form-actions-primary')?.disabled).toBe(true);
    expect(view.querySelector('[aria-modal="true"][data-focus-trap="true"]')).toBeNull();
    expect(document.activeElement === document.body || view.contains(document.activeElement)).toBe(true);
  });

  it('renders presence-only State row and absent confirmation copy', async () => {
    const presenceGroup: ExpiryInventoryActionGroup = {
      kind: 'expiry',
      id: 'expiry:ingredient-salt',
      ingredientId: 'ingredient-salt',
      ingredientName: '盐',
      severity: 'expired',
      batches: [
        batch({
          inventoryItemId: 'state:inventory-state-salt',
          daysLeft: -2,
          expiryDate: '2026-07-09',
          remainingQuantity: 1,
          unit: '',
          storageLocation: '常温',
          presenceOnly: true,
          target: {
            targetKind: 'ingredient_inventory_state',
            ingredientId: 'ingredient-salt',
            stateId: 'inventory-state-salt',
            expectedRowVersion: 2,
          },
        }),
      ],
      expiredBatchCount: 1,
      todayBatchCount: 0,
      soonBatchCount: 0,
      laterBatchCount: 0,
      totalBatchCount: 1,
      quantityLabels: ['只记录整体有无'],
      storageLocations: ['常温'],
      earliestExpiryDate: '2026-07-09',
      earliestDaysLeft: -2,
      title: '盐需要处理',
      detail: '只记录整体有无 · 已过期 · 常温',
      primaryAction: 'manage_expiry',
      targetKind: 'ingredient_inventory_state',
    };
    const onDispose = vi.fn(async () => undefined);
    renderDialog({ group: presenceGroup, onDispose });
    expect(container?.textContent).toContain('只记录是否有库存');
    expect(container?.textContent).toContain('确认没有库存');
    const disposeButton = container?.querySelector<HTMLButtonElement>(
      'button.ui-form-actions-primary',
    );
    expect(disposeButton).toBeTruthy();
    await act(async () => {
      disposeButton?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    expect(container?.textContent).toContain('会把盐标记为没有库存');
  });

  it('renders food expiry group with 正在更新的成品 eyebrow and submits versioned food batches', async () => {
    const foodGroup: ExpiryInventoryActionGroup = {
      kind: 'expiry',
      id: 'expiry:food:food-milk',
      targetType: 'food',
      ingredientId: '',
      ingredientName: '巴氏鲜牛奶',
      foodId: 'food-milk',
      targetName: '巴氏鲜牛奶',
      severity: 'expired',
      batches: [
        batch({
          inventoryItemId: 'inv-food-milk-1',
          rowVersion: 3,
          daysLeft: -1,
          expiryDate: '2026-07-10',
          remainingQuantity: 2,
          unit: '盒',
          storageLocation: '冷藏',
        }),
      ],
      expiredBatchCount: 1,
      todayBatchCount: 0,
      soonBatchCount: 0,
      laterBatchCount: 0,
      totalBatchCount: 1,
      quantityLabels: ['2 盒'],
      storageLocations: ['冷藏'],
      earliestExpiryDate: '2026-07-10',
      earliestDaysLeft: -1,
      title: '巴氏鲜牛奶需要处理',
      detail: '1 项库存已过期',
      primaryAction: 'manage_expiry',
      targetKind: 'inventory_item',
    };
    const onDispose = vi.fn(async () => undefined);
    renderDialog({ group: foodGroup, onDispose });
    expect(container?.textContent).toContain('正在更新的成品');
    expect(container?.textContent).toContain('巴氏鲜牛奶');
    const primary = container?.querySelector<HTMLButtonElement>('button.ui-form-actions-primary');
    await act(async () => {
      primary?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    const confirm = container?.querySelector<HTMLButtonElement>('button.ui-form-actions-primary');
    await act(async () => {
      confirm?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    expect(onDispose).toHaveBeenCalledWith([{ inventory_item_id: 'inv-food-milk-1', expected_row_version: 3 }]);
  });

  it('preserves unchecked batches on ordinary background refresh and revokes confirmation when a selected batch version changes', async () => {
    const makeTwoExpiredGroup = (versionA = 1, versionB = 1): ExpiryInventoryActionGroup => ({
      kind: 'expiry',
      id: 'expiry:food:food-yogurt',
      targetType: 'food',
      ingredientId: '',
      ingredientName: '无糖酸奶',
      foodId: 'food-yogurt',
      targetName: '无糖酸奶',
      severity: 'expired',
      batches: [
        batch({
          inventoryItemId: 'expired-a',
          rowVersion: versionA,
          daysLeft: -2,
          expiryDate: '2026-07-09',
          remainingQuantity: 1,
          unit: '盒',
          storageLocation: '冷藏',
        }),
        batch({
          inventoryItemId: 'expired-b',
          rowVersion: versionB,
          daysLeft: -1,
          expiryDate: '2026-07-10',
          remainingQuantity: 1,
          unit: '盒',
          storageLocation: '冷藏',
        }),
      ],
      expiredBatchCount: 2,
      todayBatchCount: 0,
      soonBatchCount: 0,
      laterBatchCount: 0,
      totalBatchCount: 2,
      quantityLabels: ['2 盒'],
      storageLocations: ['冷藏'],
      earliestExpiryDate: '2026-07-09',
      earliestDaysLeft: -2,
      title: '无糖酸奶需要处理',
      detail: '2 项库存已过期',
      primaryAction: 'manage_expiry',
      targetKind: 'inventory_item',
    });

    const onDispose = vi.fn(async () => undefined);
    const { view, rerender } = renderDialog({ group: makeTwoExpiredGroup(1, 1), onDispose });

    // Uncheck batch B so only batch A remains selected.
    const boxes = Array.from(view.querySelectorAll<HTMLInputElement>('input[type="checkbox"]'));
    expect(boxes.map((b) => b.checked)).toEqual([true, true]);
    await act(async () => {
      boxes[1]!.click();
    });
    expect(
      Array.from(view.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')).map((b) => b.checked),
    ).toEqual([true, false]);

    // Simulate an ordinary background refetch creating a fresh group object with identical batch versions.
    rerender({ group: makeTwoExpiredGroup(1, 1) });
    expect(
      Array.from(view.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')).map((b) => b.checked),
    ).toEqual([true, false]);

    // Submitting must only include batch A, never silently re-selecting batch B.
    clickButton(view, '丢弃所选库存');
    await act(async () => {
      clickButton(view, '确认丢弃');
    });
    expect(onDispose).toHaveBeenCalledTimes(1);
    expect(onDispose).toHaveBeenCalledWith([{ inventory_item_id: 'expired-a', expected_row_version: 1 }]);

    // Now test selected-batch mutation during confirmation: revokes confirm, drops mutated A, keeps B unchecked.
    rerender({ group: makeTwoExpiredGroup(2, 1) });
    expect(view.textContent).toContain('所选批次刚刚有更新');
    expect(
      Array.from(view.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')).map((b) => b.checked),
    ).toEqual([false, false]);
  });

  it('uses medium modal chrome, omits zero status counts, tracks intent tint, and supports bulk toggle', () => {
    const expiredOnlyGroup: ExpiryInventoryActionGroup = {
      ...mixedGroup,
      batches: [
        batch({ inventoryItemId: 'expired-a', rowVersion: 1, daysLeft: -3, expiryDate: '2026-07-08', remainingQuantity: 2, unit: '个' }),
        batch({ inventoryItemId: 'expired-b', rowVersion: 2, daysLeft: -1, expiryDate: '2026-07-10', remainingQuantity: 1, unit: '盒' }),
      ],
      expiredBatchCount: 2,
      todayBatchCount: 0,
      soonBatchCount: 0,
      laterBatchCount: 0,
      totalBatchCount: 2,
      detail: '2 项库存已过期',
    };

    const { view } = renderDialog({ group: expiredOnlyGroup });
    const modal = view.querySelector('.workspace-modal');
    expect(modal?.classList.contains('workspace-modal-medium')).toBe(true);
    expect(modal?.classList.contains('workspace-modal-wide')).toBe(false);
    expect(modal?.querySelector('.workspace-overlay-close')).not.toBeNull();
    expect(view.querySelector('.inventory-action-summary-card')).toBeNull();

    const statusStrip = view.querySelector('.inventory-action-status-strip');
    expect(statusStrip?.textContent).toContain('2 批已过期');
    expect(statusStrip?.textContent).not.toContain('即将到期');
    expect(statusStrip?.textContent).toContain('已选 2/2');

    const content = view.querySelector('.inventory-action-content');
    expect(content?.getAttribute('data-intent')).toBe('dispose');

    const bulkToggle = view.querySelector<HTMLButtonElement>('.inventory-action-bulk-toggle');
    expect(bulkToggle?.textContent?.trim()).toBe('取消全选');
    act(() => {
      bulkToggle?.click();
    });
    expect(selectedIds(view)).toEqual([]);
    expect(view.querySelector('.inventory-action-bulk-toggle')?.textContent?.trim()).toBe('全部勾选');
    act(() => {
      view.querySelector<HTMLButtonElement>('.inventory-action-bulk-toggle')?.click();
    });
    expect(selectedIds(view)).toEqual(['expired-a', 'expired-b']);

    clickButton(view, '暂时保留');
    expect(content?.getAttribute('data-intent')).toBe('retain');
  });
});
