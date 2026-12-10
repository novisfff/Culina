import React, { act } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createRoot, type Root } from 'react-dom/client';

import { AiInventoryIntakeApproval } from './AiInventoryIntakeApproval';
import type { InventoryIntakeDraft } from './aiInventoryIntakeDraftModel';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

function baseDraft(overrides: Record<string, unknown> = {}) {
  return {
    draftType: 'inventory_intake',
    schemaVersion: 'inventory_intake.v1',
    clientRequestId: 'ai-inventory-intake-ui',
    sourceType: 'receipt_image',
    sourceReference: { mediaId: 'media-1' },
    intakeDate: '2026-07-21',
    intakeDateSource: 'receipt',
    items: [
      {
        lineId: 'egg',
        sourceLineId: 'receipt-egg',
        sourceText: '鸡蛋 2个',
        sourceKind: 'shopping_item',
        action: 'stock_and_fulfill',
        shoppingItemId: 'shopping-egg',
        expectedShoppingItemRowVersion: 3,
        title: '鸡蛋',
        targetKind: 'exact_ingredient',
        targetId: 'ingredient-egg',
        expectedIngredientRowVersion: 7,
        plannedQuantity: '2',
        plannedUnit: '个',
        enteredQuantity: '2',
        enteredUnit: '个',
        packageConversion: null,
        storageLocation: '冷藏',
        expiryDate: '2026-07-28',
        inventoryStatus: 'fresh',
        notes: '',
        before: {},
      },
      {
        lineId: 'milk',
        sourceLineId: 'receipt-milk',
        sourceText: '牛奶 1盒',
        sourceKind: 'direct',
        action: 'stock_only',
        title: '牛奶',
        targetKind: 'food',
        targetId: 'food-milk',
        expectedFoodRowVersion: 2,
        enteredQuantity: '',
        enteredUnit: '盒',
        packageConversion: null,
        storageLocation: '冷藏',
        expiryDate: null,
        notes: '',
        before: {},
      },
    ],
    ignoredItems: [
      {
        sourceLineId: 'bags',
        sourceText: '垃圾袋 1个',
        displayName: '垃圾袋',
        reasonCode: 'non_inventory_item',
        reason: '非食品库存对象，本次不会入库',
      },
    ],
    summary: {},
    ...overrides,
  };
}

async function renderApproval(
  draft: Record<string, unknown>,
  onChange = vi.fn(),
  readonly = false,
  status = 'pending',
) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root?.render(
      <AiInventoryIntakeApproval
        draft={draft}
        readonly={readonly}
        status={status}
        onChange={onChange}
      />,
    );
  });
  return { container, onChange };
}

describe('AiInventoryIntakeApproval', () => {
  it('renders grouped shopping direct and ignored sections without submit button', async () => {
    const { container: node } = await renderApproval(baseDraft());
    expect(node.querySelector('[aria-label="确认库存更新内容"]')).not.toBeNull();
    expect(node.querySelector('.ai-draft-summary-card.ai-inventory-intake-summary-card')?.textContent).toContain('本次库存更新概览');
    expect(Array.from(node.querySelectorAll('.ai-draft-section h3')).map((heading) => heading.textContent)).toEqual(
      expect.arrayContaining(['采购清单内容', '直接加入库存']),
    );
    expect(node.querySelector('[role="note"][aria-label="还需要补充"]')).not.toBeNull();
    expect(node.textContent).toContain('采购清单内容');
    expect(node.textContent).toContain('直接加入库存');
    expect(node.textContent).toContain('已忽略');
    expect(node.textContent).toContain('鸡蛋');
    expect(node.textContent).toContain('牛奶');
    expect(node.textContent).toContain('垃圾袋');
    expect(node.textContent).toContain('这里只会加入库存，不会新增或完成采购清单内容');
    expect(node.textContent).toContain('无需确认');
    expect(node.textContent).not.toMatch(/还需确认/);
    expect(node.querySelector('button[type="submit"]')).toBeNull();
    expect(Array.from(node.querySelectorAll('button')).some((button) => /确认加入库存|提交/.test(button.textContent || ''))).toBe(false);
  });

  it('presents a compact overview and collapses ignored section by default', async () => {
    const { container: node } = await renderApproval(baseDraft());
    expect(node.querySelector('.ai-draft-summary-card.ai-inventory-intake-summary-card')).not.toBeNull();
    expect(node.querySelector('[aria-label="库存清单"]')).not.toBeNull();
    const ignored = node.querySelector('.ai-inventory-intake-ignored');
    expect(ignored).not.toBeNull();
    expect(ignored?.textContent).toContain('不会保存到库存');

    const toggle = ignored?.querySelector<HTMLButtonElement>('button.ai-inventory-intake-ignored-toggle');
    expect(toggle).not.toBeNull();
    expect(toggle?.getAttribute('aria-expanded')).toBe('false');

    await act(async () => {
      toggle?.click();
    });

    expect(toggle?.getAttribute('aria-expanded')).toBe('true');
    expect(ignored?.textContent).toContain('垃圾袋');
    expect(ignored?.textContent).toContain('非食品库存对象');
  });

  it('separates the editable intake date from the overview summary', async () => {
    const { container: node } = await renderApproval(baseDraft());

    const overview = node.querySelector('.ai-inventory-intake-overview');
    const dateConfig = node.querySelector('.ai-inventory-intake-date-config');

    expect(overview?.querySelector('input[type="date"]')).toBeNull();
    expect(dateConfig).not.toBeNull();
    expect(dateConfig?.textContent).toContain('调整记录日期');
    expect(dateConfig?.querySelector('.ai-inventory-intake-date-icon')).not.toBeNull();
    const dateTrigger = dateConfig?.querySelector<HTMLButtonElement>('.ui-date-picker-trigger');
    expect(dateTrigger?.getAttribute('aria-label')).toContain('记录日期');
    expect(dateTrigger?.textContent).toContain('2026年7月21日');
    expect(dateConfig?.querySelector('input[type="date"]')).toBeNull();
    expect(dateConfig?.querySelector('.ai-inventory-intake-source-badge')?.textContent).toBe('来自小票');
  });

  it('renders resolved intake as a compact summary without editor controls', async () => {
    const { container: node } = await renderApproval(baseDraft(), vi.fn(), true, 'approved');

    expect(node.querySelector('.ai-draft-resolved-summary.ai-inventory-intake-summary-card')?.textContent).toContain('库存已确认');
    expect(node.querySelector('input, select, textarea')).toBeNull();
  });

  it('labels complete and attention rows with actionable state copy', async () => {
    const { container: node } = await renderApproval(baseDraft());
    const eggToggle = Array.from(node.querySelectorAll('button[aria-expanded]'))
      .find((button) => button.textContent?.includes('鸡蛋'));
    const milkToggle = Array.from(node.querySelectorAll('button[aria-expanded]'))
      .find((button) => button.textContent?.includes('牛奶'));
    expect(eggToggle?.textContent).toContain('已就绪');
    expect(milkToggle?.textContent).toContain('需要补充');
  });

  it('starts incomplete rows expanded and complete rows collapsed', async () => {
    const { container: node } = await renderApproval(baseDraft());
    const eggToggle = Array.from(node.querySelectorAll('button[aria-expanded]'))
      .find((button) => button.textContent?.includes('鸡蛋')) as HTMLButtonElement;
    const milkToggle = Array.from(node.querySelectorAll('button[aria-expanded]'))
      .find((button) => button.textContent?.includes('牛奶')) as HTMLButtonElement;
    expect(eggToggle?.getAttribute('aria-expanded')).toBe('false');
    expect(milkToggle?.getAttribute('aria-expanded')).toBe('true');
    expect(milkToggle?.querySelector('.ai-inventory-intake-chevron-icon')).not.toBeNull();
    expect(node.querySelector('.ai-inventory-intake-source-text svg')).not.toBeNull();
    expect(node.querySelector('input[aria-label="牛奶实际数量"]')).not.toBeNull();
  });

  it('marks a food row missing storageLocation as needing attention and expands it automatically', async () => {
    const draftMissingFoodStorage = baseDraft({
      items: [
        {
          ...baseDraft().items[1],
          title: '空刻意面',
          enteredQuantity: '5',
          enteredUnit: '份',
          storageLocation: '',
        },
      ],
      ignoredItems: [],
    });
    const { container: node } = await renderApproval(draftMissingFoodStorage);
    const toggle = Array.from(node.querySelectorAll('button[aria-expanded]'))
      .find((button) => button.textContent?.includes('空刻意面')) as HTMLButtonElement;
    expect(toggle?.textContent).toContain('需要补充');
    expect(toggle?.textContent).not.toContain('已就绪');
    expect(toggle?.getAttribute('aria-expanded')).toBe('true');
    expect(node.querySelector('[role="note"][aria-label="还需要补充"]')).not.toBeNull();
  });

  it('patches quantity through onChange while preserving protected identity', async () => {
    const onChange = vi.fn();
    const { container: node } = await renderApproval(baseDraft(), onChange);
    const milkToggle = Array.from(node.querySelectorAll('button[aria-expanded]'))
      .find((button) => button.textContent?.includes('牛奶')) as HTMLButtonElement;
    expect(milkToggle).toBeTruthy();

    const quantityInput = node.querySelector('input[aria-label="牛奶实际数量"]') as HTMLInputElement;
    expect(quantityInput).toBeTruthy();
    await act(async () => {
      const valueSetter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
      valueSetter?.call(quantityInput, '1');
      quantityInput.dispatchEvent(new Event('input', { bubbles: true }));
      quantityInput.dispatchEvent(new Event('change', { bubbles: true }));
    });

    expect(onChange).toHaveBeenCalled();
    const next = onChange.mock.calls.at(-1)?.[0] as InventoryIntakeDraft;
    const milk = next.items.find((item) => item.lineId === 'milk');
    expect(milk?.enteredQuantity).toBe('1');
    expect(milk?.targetId).toBe('food-milk');
    expect(milk?.expectedFoodRowVersion).toBe(2);
    expect(milk?.sourceKind).toBe('direct');
  });

  it('groups package conversion as a secondary field set', async () => {
    const draft = baseDraft({
      items: [{
        ...baseDraft().items[1],
        enteredQuantity: '1',
        packageConversion: { ratio: '10', targetUnit: '个', evidence: '包装标注' },
      }],
      ignoredItems: [],
    });
    const { container: node } = await renderApproval(draft);
    const toggle = node.querySelector<HTMLButtonElement>('.ai-inventory-intake-row-toggle');
    await act(async () => toggle?.click());

    const conversion = node.querySelector('fieldset.ai-inventory-intake-conversion');
    expect(conversion?.querySelector('legend')?.textContent).toBe('包装换算');
  });

  it('keeps ignored rows read-only', async () => {
    const { container: node } = await renderApproval(baseDraft());
    const ignored = node.querySelector('.ai-inventory-intake-ignored');
    expect(ignored).not.toBeNull();
    expect(ignored?.querySelector('input, select, textarea')).toBeNull();
    expect(ignored?.textContent).toContain('非食品库存对象');
  });

  it('limits shopping rows to shopping-compatible actions', async () => {
    const incompleteShopping = baseDraft({
      items: [
        {
          lineId: 'egg',
          sourceLineId: 'receipt-egg',
          sourceText: '鸡蛋 2个',
          sourceKind: 'shopping_item',
          action: 'stock_and_fulfill',
          shoppingItemId: 'shopping-egg',
          expectedShoppingItemRowVersion: 3,
          title: '鸡蛋',
          targetKind: 'exact_ingredient',
          targetId: 'ingredient-egg',
          expectedIngredientRowVersion: 7,
          plannedQuantity: '2',
          plannedUnit: '个',
          enteredQuantity: '',
          enteredUnit: '个',
          storageLocation: '冷藏',
          notes: '',
          before: {},
        },
      ],
      ignoredItems: [],
    });
    const onChange = vi.fn();
    const { container: node } = await renderApproval(incompleteShopping, onChange);
    const actionField = Array.from(node.querySelectorAll<HTMLElement>('.ai-resource-field-choice'))
      .find((field) => field.textContent?.includes('处理方式'));
    const trigger = actionField?.querySelector<HTMLButtonElement>('button[aria-haspopup="listbox"]');
    await act(async () => {
      trigger?.click();
    });
    const labels = Array.from(document.querySelectorAll<HTMLButtonElement>('.ai-single-select-menu button'))
      .map((button) => button.textContent?.replace('✓', '').trim());
    expect(labels).toEqual(expect.arrayContaining(['完成购买并加入库存', '只记录已购买，不加入库存', '跳过这项']));
    expect(labels).not.toContain('直接加入库存');
    expect(node.querySelector('select')).toBeNull();
    const skipOption = Array.from(document.querySelectorAll<HTMLButtonElement>('.ai-single-select-menu button'))
      .find((button) => button.textContent?.includes('跳过这项'));
    await act(async () => {
      skipOption?.click();
    });
    const next = onChange.mock.calls.at(-1)?.[0] as InventoryIntakeDraft;
    expect(next.items[0]).toMatchObject({
      lineId: 'egg',
      action: 'skip',
      shoppingItemId: 'shopping-egg',
      expectedShoppingItemRowVersion: 3,
    });
  });
});
