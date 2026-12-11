import React, { act } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createRoot, type Root } from 'react-dom/client';
import { aiApi } from '../../../api/aiApi';
import { ApiError } from '../../../api/request';
import type { AiOperationResultProjection, AiOperationRevertResponse, AiResultCard } from '../../../api/types';
import { isHighImpactRevert, operationResultProjection, operationResultViewModel } from './AiResultCardModel';
import { ResultCard, targetForAiEntity } from './AiResultCards';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

async function renderCard(
  card: AiResultCard,
  onAddToPlan?: Parameters<typeof ResultCard>[0]['onAddToPlan'],
  onInventoryAction?: Parameters<typeof ResultCard>[0]['onInventoryAction'],
  onPromptAction?: (prompt: string) => void,
  onNavigate?: Parameters<typeof ResultCard>[0]['onNavigate'],
  onResultCard?: Parameters<typeof ResultCard>[0]['onResultCard'],
) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root?.render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } })}>
        <ResultCard
          card={card}
          conversationId="conversation-1"
          onAddToPlan={onAddToPlan}
          onInventoryAction={onInventoryAction}
          onPromptAction={onPromptAction}
          onNavigate={onNavigate}
          onResultCard={onResultCard}
        />
      </QueryClientProvider>,
    );
  });
  return container;
}

function operationProjection(overrides: Partial<AiOperationResultProjection> = {}): AiOperationResultProjection {
  return {
    draft_id: 'draft-1',
    operation_id: 'operation-1',
    result_status: 'completed',
    execution_mode: 'policy_auto',
    operation_status: 'completed',
    execution_explanation: '已自动收藏番茄炒蛋。',
    revert_availability: 'available',
    revertible_until: '2026-08-24T15:42:00+08:00',
    revert_blocked_code: null,
    server_now: '2026-08-24T15:00:00+08:00',
    entities: [{ id: 'food-1', label: '食物', operation: 'food', operationLabel: '收藏' }],
    cache_scopes: ['food', 'ai_conversation'],
    ...overrides,
  };
}

function operationCard(overrides: Partial<AiOperationResultProjection> = {}): AiResultCard {
  return {
    id: 'operation-card-1',
    type: 'operation_result',
    title: '已收藏番茄炒蛋',
    data: operationProjection(overrides) as unknown as AiResultCard['data'],
  };
}

function revertedResponse(): AiOperationRevertResponse {
  const projection = operationProjection({
    result_status: 'reverted',
    operation_status: 'reverted',
    execution_explanation: '已撤销自动收藏。',
    revert_availability: 'reverted',
    server_now: '2026-08-24T15:01:00+08:00',
  });
  return {
    projection,
    result_card: { ...operationCard(), title: '收藏已撤销', data: projection as unknown as AiResultCard['data'] },
    cache_scopes: projection.cache_scopes,
    server_now: projection.server_now,
    replayed: false,
  };
}

function countText(value: string, target: string) {
  return value.split(target).length - 1;
}

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
  vi.useRealTimers();
  vi.restoreAllMocks();
  Object.defineProperty(window.navigator, 'onLine', { configurable: true, value: true });
});

describe('AI operation result state', () => {
  it.each([
    ['manual_approval', 'completed', '已按你的确认执行'],
    ['policy_auto', 'completed', '已自动执行'],
    ['policy_no_change', 'no_change', '已是目标状态'],
    ['policy_auto', 'failed', '未完成操作'],
    ['policy_auto', 'reverted', '已撤销'],
  ] as const)('renders the controlled eyebrow for %s/%s', async (executionMode, resultStatus, eyebrow) => {
    vi.setSystemTime(new Date('2026-08-24T15:00:00+08:00'));
    const view = await renderCard(operationCard({
      execution_mode: executionMode,
      result_status: resultStatus,
      operation_status: resultStatus === 'no_change' ? null : resultStatus,
      revert_availability: resultStatus === 'reverted' ? 'reverted' : resultStatus === 'completed' ? 'available' : 'unsupported',
    }));
    expect(view.textContent).toContain(eyebrow);
  });

  it('validates projection fields before controlled rendering', () => {
    expect(operationResultProjection(operationCard())).toEqual(operationProjection());
    expect(
      operationResultProjection(operationCard({ cache_scopes: ['recipe', 'food', 'ai_conversation'] })),
    ).toEqual(operationProjection({ cache_scopes: ['recipe', 'food', 'ai_conversation'] }));
    expect(operationResultProjection({ ...operationCard(), data: { ...operationProjection(), cache_scopes: ['not-a-scope'] } as unknown as AiResultCard['data'] })).toBeNull();
    expect(operationResultProjection({ ...operationCard(), type: 'inventory_summary' })).toBeNull();
  });

  it.each([
    ['missing deadline', { revertible_until: null }],
    ['invalid deadline', { revertible_until: 'not-a-date' }],
    ['invalid server clock', { server_now: 'not-a-date' }],
    ['deadline before server clock', {
      server_now: '2026-08-24T15:42:00+08:00',
      revertible_until: '2026-08-24T15:41:59+08:00',
    }],
  ] as const)('fails closed for an available projection with %s', async (_label, overrides) => {
    const card = operationCard(overrides as Partial<AiOperationResultProjection>);
    const view = await renderCard(card);

    expect(operationResultProjection(card)).toBeNull();
    expect(view.textContent).toContain('结果详情暂不可用，请刷新后重试。');
    expect(Array.from(view.querySelectorAll<HTMLButtonElement>('button')).some((button) => !button.disabled && button.textContent === '撤销')).toBe(false);
  });

  it('fails closed when the effective clock is not finite', () => {
    expect(operationResultViewModel(operationProjection(), Number.NaN)).toMatchObject({
      canRevert: false,
      statusText: '撤销状态暂不可用，请刷新后重试',
    });
  });

  it('keeps the inclusive deadline available and expires immediately just after it', () => {
    const projection = operationProjection();
    expect(operationResultViewModel(projection, Date.parse('2026-08-24T15:00:00+08:00'), { timeZone: 'Asia/Shanghai' })).toMatchObject({
      canRevert: true,
      deadlineText: '剩余 42 分钟可撤销（至 15:42）',
    });
    expect(operationResultViewModel(projection, Date.parse('2026-08-24T15:42:00+08:00'), { timeZone: 'Asia/Shanghai' })).toMatchObject({
      canRevert: true,
      deadlineText: '不足 1 分钟可撤销（至 15:42）',
    });
    expect(operationResultViewModel(projection, Date.parse('2026-08-24T15:42:00.001+08:00'), { timeZone: 'Asia/Shanghai' })).toMatchObject({
      canRevert: false,
      statusText: '撤销时间已过，可前往页面修改',
    });
  });

  it('uses a calm neutral tone for results that cannot be reverted', () => {
    expect(operationResultViewModel(operationProjection({
      revert_availability: 'blocked',
      revert_blocked_code: 'revert_target_changed',
    }), Date.parse('2026-08-24T15:00:00+08:00')).tone).toBe('neutral');
    expect(operationResultViewModel(operationProjection({
      revert_availability: 'expired',
    }), Date.parse('2026-08-24T16:00:00+08:00')).tone).toBe('neutral');
    expect(operationResultViewModel(operationProjection({
      revert_availability: 'unsupported',
      revertible_until: null,
    }), Date.parse('2026-08-24T15:00:00+08:00')).tone).toBe('neutral');
    expect(operationResultViewModel(operationProjection({
      result_status: 'failed',
      operation_status: 'failed',
    }), Date.parse('2026-08-24T15:00:00+08:00')).tone).toBe('danger');
  });

  it('keeps the available revert hint beside the revert action', async () => {
    vi.setSystemTime(new Date('2026-08-24T15:00:00+08:00'));
    const view = await renderCard(operationCard());
    const actions = view.querySelector('.ai-operation-result-actions');
    const note = actions?.querySelector('.ai-operation-result-revert-note.tone-success');

    expect(actions).not.toBeNull();
    expect(note?.textContent).toContain('剩余 42 分钟可撤销（至 15:42）');
    expect(view.querySelector('.ai-operation-result-status')).toBeNull();
  });

  it('renders an expired revert hint as compact neutral metadata', async () => {
    vi.setSystemTime(new Date('2026-08-24T16:00:00+08:00'));
    const view = await renderCard(operationCard({ revert_availability: 'expired' }));
    const note = view.querySelector('.ai-operation-result-revert-note.tone-neutral');

    expect(note?.textContent).toContain('撤销时间已过');
    expect(note?.parentElement).toHaveClass('ai-operation-result-meta');
    expect(view.querySelector('.ai-operation-result-revert-note.tone-danger')).toBeNull();
  });

  it.each([
    [{ result_status: 'no_change', execution_mode: 'policy_no_change', execution_explanation: '相关内容已经是你要求的状态。' }, '相关内容已经是你要求的状态。'],
    [{ result_status: 'failed', execution_explanation: '数据库暂时不可用。' }, '本次操作未完成'],
    [{ revert_availability: 'expired' }, '撤销时间已过，可前往页面修改'],
    [{ revert_availability: 'unsupported' }, '此操作需要前往页面修正'],
    [{ revert_availability: 'blocked', revert_blocked_code: 'revert_target_changed' }, '相关内容后来被修改，无法安全撤销'],
    [{ revert_availability: 'blocked', revert_blocked_code: 'revert_dependency_exists' }, '该内容已被后续操作使用'],
    [{ result_status: 'reverted', operation_status: 'reverted', revert_availability: 'reverted' }, '操作已撤销'],
  ] as const)('renders controlled terminal copy', async (overrides, copy) => {
    vi.setSystemTime(new Date('2026-08-24T15:00:00+08:00'));
    const view = await renderCard(operationCard(overrides as Partial<AiOperationResultProjection>));
    expect(view.textContent).toContain(copy);
    expect(Array.from(view.querySelectorAll('button')).some((button) => button.textContent === '撤销')).toBe(false);
  });

  it('reverts directly without a dialog or optimistic success and politely announces the HTTP replacement', async () => {
    vi.setSystemTime(new Date('2026-08-24T15:00:00+08:00'));
    let resolveRequest: ((value: AiOperationRevertResponse) => void) | null = null;
    const apiSpy = vi.spyOn(aiApi, 'revertAiOperation').mockReturnValue(new Promise((resolve) => { resolveRequest = resolve; }));
    const user = userEvent.setup();
    const view = await renderCard(operationCard());
    const button = Array.from(view.querySelectorAll<HTMLButtonElement>('button')).find((item) => item.textContent === '撤销') as HTMLButtonElement;

    await user.click(button);
    expect(view.querySelector('[role="dialog"]')).toBeNull();
    expect(view.textContent).toContain('已自动执行');
    expect(button.disabled).toBe(false);
    expect(button.getAttribute('aria-disabled')).toBe('true');
    expect(document.activeElement).toBe(button);
    expect(view.textContent).not.toContain('已撤销');
    await user.keyboard('{Enter}');
    await user.keyboard(' ');
    await user.click(button);
    expect(apiSpy).toHaveBeenCalledTimes(1);
    await act(async () => { resolveRequest?.(revertedResponse()); });

    expect(view.textContent).toContain('已撤销');
    expect(document.activeElement).toBe(button);
    expect(button.isConnected).toBe(true);
    expect(button.disabled).toBe(false);
    expect(button.getAttribute('aria-disabled')).toBe('true');
    expect(button.textContent).toBe('已撤销');
    await user.keyboard('{Enter}');
    await user.keyboard(' ');
    await user.click(button);
    expect(apiSpy).toHaveBeenCalledTimes(1);
    expect(Array.from(view.querySelectorAll<HTMLButtonElement>('button')).some((item) => (
      item.textContent === '撤销' && !item.disabled && item.getAttribute('aria-disabled') !== 'true'
    ))).toBe(false);
    const liveRegion = view.querySelector('[role="status"]');
    expect(liveRegion?.getAttribute('aria-live')).toBe('polite');
    expect(liveRegion?.textContent).toContain('操作已撤销');
  });

  it('disables offline revert without queuing a request', async () => {
    vi.setSystemTime(new Date('2026-08-24T15:00:00+08:00'));
    Object.defineProperty(window.navigator, 'onLine', { configurable: true, value: false });
    const apiSpy = vi.spyOn(aiApi, 'revertAiOperation');
    const view = await renderCard(operationCard());

    const button = Array.from(view.querySelectorAll<HTMLButtonElement>('button')).find((item) => item.textContent === '撤销');
    expect(button?.disabled).toBe(true);
    expect(view.textContent).toContain('联网后可重试撤销');
    expect(apiSpy).not.toHaveBeenCalled();
  });

  it('replaces an available card with the persisted blocked card from a permanent conflict', async () => {
    const blockedProjection = operationProjection({
      execution_explanation: '相关内容后来被修改，无法安全撤销。',
      revert_availability: 'blocked',
      revert_blocked_code: 'revert_target_changed',
      server_now: '2026-08-24T15:01:00+08:00',
    });
    const blockedResponse: AiOperationRevertResponse = {
      projection: blockedProjection,
      result_card: { ...operationCard(), data: blockedProjection as unknown as AiResultCard['data'] },
      cache_scopes: blockedProjection.cache_scopes,
      server_now: blockedProjection.server_now,
      replayed: false,
    };
    const apiSpy = vi.spyOn(aiApi, 'revertAiOperation').mockRejectedValue(new ApiError({
      status: 409,
      detail: '相关内容后来被修改，无法安全撤销',
      path: '/api/ai/operations/operation-1/revert',
      payload: { detail: { ...blockedResponse, code: 'revert_target_changed', message: '相关内容后来被修改，无法安全撤销' } },
    }));
    const view = await renderCard(operationCard());
    const revertButton = Array.from(view.querySelectorAll<HTMLButtonElement>('button')).find((button) => button.textContent === '撤销') as HTMLButtonElement;
    revertButton.focus();

    await act(async () => {
      revertButton.click();
    });

    expect(view.textContent).toContain('相关内容后来被修改，无法安全撤销');
    expect(document.activeElement).toBe(revertButton);
    expect(revertButton.isConnected).toBe(true);
    expect(revertButton.disabled).toBe(false);
    expect(revertButton.getAttribute('aria-disabled')).toBe('true');
    expect(revertButton.textContent).toBe('无法撤销');
    const user = userEvent.setup();
    await user.keyboard('{Enter}');
    await user.keyboard(' ');
    await user.click(revertButton);
    expect(apiSpy).toHaveBeenCalledTimes(1);
    expect(Array.from(view.querySelectorAll<HTMLButtonElement>('button')).some((item) => (
      item.textContent === '撤销' && !item.disabled && item.getAttribute('aria-disabled') !== 'true'
    ))).toBe(false);
    expect(view.querySelector('[role="status"]')?.textContent).toBe('相关内容后来被修改，无法安全撤销');
  });

  it('keeps the server-projected available card retryable after a temporary failure', async () => {
    vi.spyOn(aiApi, 'revertAiOperation').mockRejectedValue(new TypeError('network unavailable'));
    const view = await renderCard(operationCard());

    await act(async () => {
      Array.from(view.querySelectorAll<HTMLButtonElement>('button')).find((button) => button.textContent === '撤销')?.click();
    });

    const retryButton = Array.from(view.querySelectorAll<HTMLButtonElement>('button')).find((button) => button.textContent === '撤销');
    expect(retryButton?.disabled).toBe(false);
    expect(view.querySelector('[role="status"]')?.textContent).toBe('撤销失败，请重试');
    expect(view.textContent).toContain('已自动执行');
  });

  it('updates the server-aligned clock once per minute without resetting a delayed refresh window', async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-08-24T10:30:00+08:00'));
    const view = await renderCard(operationCard({
      server_now: '2026-08-24T10:30:00+08:00',
      revertible_until: '2026-08-24T11:00:00+08:00',
    }));
    expect(view.textContent).toContain('剩余 30 分钟可撤销（至 11:00）');
    expect(Array.from(view.querySelectorAll('button')).some((button) => button.textContent === '撤销')).toBe(true);

    // Advance into the final 60s window and verify exact boundary switch.
    await act(async () => { await vi.advanceTimersByTimeAsync(29 * 60_000 + 1); });
    expect(view.textContent).toContain('不足 1 分钟可撤销（至 11:00）');
    expect(Array.from(view.querySelectorAll('button')).some((button) => button.textContent === '撤销')).toBe(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(Array.from(view.querySelectorAll('button')).some((button) => button.textContent === '撤销')).toBe(false);
  });

  it('expires at the first millisecond after a non-minute-aligned deadline', async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-08-24T10:30:30.250+08:00'));
    const view = await renderCard(operationCard({
      server_now: '2026-08-24T10:30:30.250+08:00',
      revertible_until: '2026-08-24T11:00:00.000+08:00',
    }));

    await act(async () => { await vi.advanceTimersByTimeAsync(29 * 60_000 + 29_750); });
    expect(Array.from(view.querySelectorAll('button')).some((button) => button.textContent === '撤销')).toBe(true);

    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(Array.from(view.querySelectorAll('button')).some((button) => button.textContent === '撤销')).toBe(false);
    expect(view.textContent).toContain('撤销时间已过，可前往页面修改');
  });

  it('does not render a details action on an operation result', async () => {
    vi.setSystemTime(new Date('2026-08-24T15:00:00+08:00'));
    const view = await renderCard(operationCard(), undefined, undefined, undefined, () => undefined);
    expect(view.textContent).not.toContain('查看详情');
    expect(Array.from(view.querySelectorAll<HTMLButtonElement>('button')).some((button) => button.textContent === '查看详情')).toBe(false);
  });
});

describe('AI query result cards', () => {
  it('renders inventory entities with image, quantity, expiry and status', async () => {
    const view = await renderCard({
      id: 'inventory-card',
      type: 'inventory_summary',
      title: '库存概览',
      data: {
        queryFocus: 'overview',
        availableCount: 4,
        expiringCount: 1,
        lowStockCount: 1,
        items: [
          {
            id: 'inventory-tomato',
            sourceType: 'ingredient',
            ingredientId: 'ingredient-tomato',
            foodId: null,
            inventoryItemId: 'inventory-tomato',
            name: '番茄',
            image: null,
            quantity: '3',
            unit: '个',
            quantityTrackingMode: 'track_quantity',
            status: 'fresh',
            displayStatus: 'expiring',
            expiryDate: '2026-06-16',
            daysUntilExpiry: 2,
          },
        ],
      },
    });

    expect(view.querySelector('.ai-query-item-title strong')?.textContent).toBe('番茄');
    expect(view.textContent).toContain('3 个');
    expect(view.textContent).toContain('到期日 2026-06-16');
    expect(view.textContent).toContain('2 天后到期');
    const fallbackPlaceholder = view.querySelector<HTMLElement>('.ai-query-card-image.ai-query-card-placeholder');
    expect(fallbackPlaceholder).not.toBeNull();
    expect(fallbackPlaceholder?.classList.contains('cat-veg')).toBe(true);
    expect(fallbackPlaceholder?.getAttribute('aria-label')).toBe('番茄');
    expect(fallbackPlaceholder?.querySelector('svg')).not.toBeNull();
    expect(view.querySelector('img.ai-query-card-image')).toBeNull();
    expect(view.querySelector('.ai-query-card-image .media-placeholder')).toBeNull();
  });

  it('renders only the suggested inventory action and the persisted operation result', async () => {
    const actions: string[] = [];
    const view = await renderCard({
      id: 'inventory-action-card',
      type: 'inventory_summary',
      title: '库存概览',
      data: {
        queryFocus: 'expiring',
        availableCount: 1,
        expiringCount: 0,
        lowStockCount: 0,
        items: [
          {
            id: 'inventory-tomato',
            sourceType: 'ingredient',
            ingredientId: 'ingredient-tomato',
            foodId: null,
            inventoryItemId: 'inventory-tomato',
            name: '番茄',
            quantity: '2',
            unit: '个',
            quantityTrackingMode: 'track_quantity',
            status: 'fresh',
            displayStatus: 'available',
            suggestedAction: 'consume',
            lastOperation: {
              action: 'consume',
              quantity: 1,
              unit: '个',
              handledAt: '2026-06-14T10:00:00Z',
            },
          },
        ],
      },
    }, undefined, (_item, action) => actions.push(action));

    expect(view.textContent).toContain('已扣减库存 1 个');
    const buttons = Array.from(view.querySelectorAll<HTMLButtonElement>('.ai-query-inventory-actions button'));
    expect(buttons.map((button) => button.textContent)).toEqual(['扣减库存']);
    await act(async () => buttons[0]?.click());
    expect(actions).toEqual(['consume']);
  });

  it('allows depleted ingredient restock without exposing ingredient actions for Food rows', async () => {
    const actions: string[] = [];
    const view = await renderCard({
      id: 'depleted-inventory-card',
      type: 'inventory_summary',
      title: '低库存提醒',
      data: {
        queryFocus: 'low_stock',
        availableCount: 0,
        expiringCount: 0,
        expiredCount: 0,
        lowStockCount: 1,
        foodStockCount: 1,
        items: [
          {
            id: 'ingredient:ingredient-onion',
            sourceType: 'ingredient',
            ingredientId: 'ingredient-onion',
            foodId: null,
            inventoryItemId: null,
            name: '洋葱',
            quantity: '0',
            unit: '个',
            quantityTrackingMode: 'track_quantity',
            status: 'out_of_stock',
            displayStatus: 'low_stock',
            suggestedAction: 'restock',
          },
          {
            id: 'food:food-yogurt',
            sourceType: 'food',
            ingredientId: null,
            foodId: 'food-yogurt',
            inventoryItemId: null,
            name: '蓝莓酸奶',
            quantity: '1盒',
            unit: '盒',
            quantityTrackingMode: 'track_quantity',
            status: 'food_stock',
            displayStatus: 'expiring',
            suggestedAction: 'consume',
          },
        ],
      },
    }, undefined, (item, action) => actions.push(`${item.id}:${action}`));

    const buttons = Array.from(view.querySelectorAll<HTMLButtonElement>('.ai-query-inventory-actions button'));
    expect(buttons.map((button) => button.textContent)).toEqual(['补货']);
    await act(async () => buttons[0]?.click());
    expect(actions).toEqual(['ingredient:ingredient-onion:restock']);
  });

  it('does not expose processing actions for an overview query', async () => {
    const view = await renderCard({
      id: 'inventory-overview-card',
      type: 'inventory_summary',
      title: '库存概览',
      data: {
        queryFocus: 'overview',
        availableCount: 1,
        expiringCount: 1,
        lowStockCount: 0,
        items: [{
          id: 'inventory-tomato',
          sourceType: 'ingredient',
          ingredientId: 'ingredient-tomato',
          foodId: null,
          inventoryItemId: 'inventory-tomato',
          name: '番茄',
          quantity: '2',
          unit: '个',
          quantityTrackingMode: 'track_quantity',
          status: 'fresh',
          displayStatus: 'expiring',
          expiryDate: '2026-06-16',
        }],
      },
    }, undefined, () => undefined);

    expect(view.querySelector('.ai-query-inventory-actions')).toBeNull();
  });

  it('shows quiet no-action copy for sufficient stock rows and expired metric pill when expiredCount > 0', async () => {
    const view = await renderCard({
      id: 'inventory-graded-card',
      type: 'inventory_summary',
      title: '临期与常备食材',
      data: {
        queryFocus: 'overview',
        availableCount: 12,
        expiringCount: 2,
        lowStockCount: 1,
        expiredCount: 1,
        items: [
          {
            id: 'inventory-egg',
            sourceType: 'ingredient',
            ingredientId: 'ingredient-egg',
            foodId: null,
            inventoryItemId: 'inventory-egg',
            name: '鸡蛋',
            quantity: '8',
            unit: '个',
            quantityTrackingMode: 'track_quantity',
            status: 'fresh',
            displayStatus: 'available',
            expiryDate: '2026-12-18',
          },
        ],
      },
    });

    expect(view.querySelector('.ai-query-card-metrics .metric-expired')?.textContent).toContain('1');
    expect(view.querySelector('.ai-query-inventory-actions')).toBeNull();
    expect(view.querySelector('.ai-query-inventory-idle')?.textContent).toBe('无需处理');
  });

  it('renders verified recommendation details and evidence', async () => {
    let selectedName = '';
    const view = await renderCard({
      id: 'recommendation-card',
      type: 'today_recommendation',
      title: '今日吃什么',
      data: {
        recommendations: [
          {
            entityType: 'recipe',
            entityId: 'recipe-1',
            foodId: 'food-1',
            recipeId: 'recipe-1',
            name: '番茄鸡蛋面',
            image: null,
            prepMinutes: 20,
            servings: 2,
            difficulty: 'easy',
            reason: '优先消耗临期番茄。',
            evidence: [{ type: 'inventory', id: 'inventory-1', label: '番茄', detail: '3个' }],
          },
        ],
        contextSummary: {
          inventoryCount: 4,
          expiringCount: 1,
          recentMealCount: 2,
          recipeCount: 5,
        },
      },
    }, (item) => {
      selectedName = item.name;
    });

    expect(view.textContent).toContain('番茄鸡蛋面');
    expect(view.textContent).toContain('20 分钟 · 2 人份 · 简单');
    expect(view.textContent).toContain('优先消耗临期番茄。');
    expect(view.textContent).toContain('番茄 · 3个');
    const addButton = Array.from(view.querySelectorAll('button')).find((button) => button.textContent === '加入餐食计划');
    expect(addButton).toBeDefined();
    await act(async () => addButton?.click());
    expect(selectedName).toBe('番茄鸡蛋面');
    expect(view.querySelector('.ai-query-recommendation-list')).not.toBeNull();
  });

  it('shows a useful empty state instead of an empty shell', async () => {
    const view = await renderCard({
      id: 'empty-inventory-card',
      type: 'inventory_summary',
      title: '库存概览',
      data: { queryFocus: 'overview', availableCount: 0, expiringCount: 0, lowStockCount: 0, items: [] },
    });

    expect(view.textContent).toContain('当前没有可展示的库存');
    expect(view.querySelector('.ai-query-empty')).not.toBeNull();
  });

  it('renders the persisted menu selection instead of another add button', async () => {
    const view = await renderCard({
      id: 'selected-recommendation-card',
      type: 'today_recommendation',
      title: '明晚吃什么',
      data: {
        recommendations: [
          {
            entityType: 'food',
            entityId: 'food-1',
            foodId: 'food-1',
            name: '番茄炒蛋',
            image: null,
            reason: '适合明晚。',
            evidence: [],
            planSelection: {
              foodPlanItemId: 'plan-1',
              foodId: 'food-1',
              name: '番茄炒蛋',
              planDate: '2026-06-15',
              mealType: 'dinner',
              selectedAt: '2026-06-14T10:00:00Z',
            },
          },
        ],
        contextSummary: { inventoryCount: 1, expiringCount: 0, recentMealCount: 0, recipeCount: 0 },
      },
    });

    expect(view.textContent).toContain('已加入餐食计划');
    expect(view.textContent).toContain('2026-06-15 · 晚餐');
    expect(Array.from(view.querySelectorAll('button')).some((button) => button.textContent === '加入餐食计划')).toBe(false);
  });

  it('renders approval success results with affected entities and destination hint', async () => {
    const view = await renderCard({
      id: 'operation-result-card',
      type: 'operation_result',
      title: '已修改餐食计划',
      data: {
        ...operationProjection({
          execution_mode: 'manual_approval',
          execution_explanation: '已按你的确认修改餐食计划。',
          revert_availability: 'unsupported',
          revertible_until: null,
        }),
        actionSummary: '已修改餐食计划',
        entityCount: 1,
        entityCountLabel: '1 条计划',
        workspaceLabel: '菜单计划',
        workspaceHint: '可前往菜单计划查看',
        entities: [
          {
            id: 'plan-1',
            label: '2026-06-18 MealType.DINNER',
            operation: 'create',
            operationLabel: 'create',
            updatedAt: '2026-06-15T09:00:00Z',
          },
        ],
      },
    });

    expect(view.textContent).toContain('已按你的确认执行');
    expect(countText(view.textContent ?? '', '已修改餐食计划')).toBe(1);
    expect(view.textContent).toContain('涉及 1 条计划');
    expect(view.textContent).toContain('查看位置');
    expect(view.textContent).toContain('餐食计划');
    expect(view.textContent).toContain('2026-06-18 晚餐');
    expect(view.textContent).toContain('新增');
    expect(view.textContent).not.toContain('MealType.DINNER');
    expect(view.querySelector('.ai-query-reason')?.textContent).toBe('已按你的确认修改餐食计划。');
    expect(view.querySelector('.ai-operation-result-footer')).not.toBeNull();
  });

  it('does not repeat an execution explanation already shown as the action summary', async () => {
    const view = await renderCard({
      id: 'manual-operation-result-card',
      type: 'operation_result',
      title: '已收藏番茄炒蛋',
      data: {
        ...operationProjection({
          execution_mode: 'manual_approval',
          execution_explanation: '已按你的确认执行。',
          revert_availability: 'unsupported',
          revertible_until: null,
        }),
        actionSummary: '已按你的确认执行。',
        entityCount: 1,
        entityCountLabel: '1 项内容',
        workspaceLabel: '对应页面',
        workspaceHint: '可前往对应页面查看',
      },
    });

    const reasons = Array.from(view.querySelectorAll<HTMLElement>('.ai-query-reason'))
      .map((element) => element.textContent);
    expect(reasons).toEqual(['已按你的确认执行。']);
  });

  it('does not repeat an execution explanation when legacy punctuation differs', async () => {
    const view = await renderCard({
      id: 'legacy-punctuation-operation-result-card',
      type: 'operation_result',
      title: '已收藏番茄炒蛋',
      data: {
        ...operationProjection({
          execution_mode: 'manual_approval',
          execution_explanation: '已按你的确认执行。',
          revert_availability: 'unsupported',
          revertible_until: null,
        }),
        actionSummary: '已按你的确认执行',
        entityCount: 1,
        entityCountLabel: '1 项内容',
        workspaceLabel: '对应页面',
        workspaceHint: '可前往对应页面查看',
      },
    });

    const reasons = Array.from(view.querySelectorAll<HTMLElement>('.ai-query-reason'))
      .map((element) => element.textContent);
    expect(reasons).toEqual(['已按你的确认执行']);
  });

  it('renders inventory intake results as a meaningful completed checklist', async () => {
    const view = await renderCard({
      id: 'inventory-intake-result-card',
      type: 'operation_result',
      title: '已入库',
      data: {
        ...operationProjection({
          execution_mode: 'manual_approval',
          execution_explanation: '已按你的确认完成入库。',
          revert_availability: 'unsupported',
          revertible_until: null,
        }),
        actionSummary: '已入库',
        entityCount: 2,
        entityCountLabel: '2 项入库',
        workspaceLabel: '库存',
        workspaceHint: '可前往库存查看',
        entities: [
          {
            id: 'intake-milk',
            label: '牛奶 · 1 袋 · 冷藏',
            operation: 'stock_only',
            operationLabel: '直接入库',
          },
          {
            id: 'intake-eggs',
            label: '鸡蛋 · 12 个 · 冷藏',
            operation: 'stock_and_fulfill',
            operationLabel: '入库并完成采购项',
          },
        ],
      },
    });

    expect(view.textContent).toContain('牛奶 · 1 袋 · 冷藏');
    expect(view.textContent).toContain('直接加入库存');
    expect(view.textContent).toContain('鸡蛋 · 12 个 · 冷藏');
    expect(view.textContent).toContain('加入库存并完成待买内容');
    const states = view.querySelectorAll('.ai-operation-result-state');
    expect(states).toHaveLength(2);
    expect(Array.from(states).every((state) => state.getAttribute('aria-label') === '已完成')).toBe(true);
  });

  it('localizes legacy operation result entity fallback labels', async () => {
    const view = await renderCard({
      id: 'inventory-operation-result-card',
      type: 'operation_result',
      title: '已处理库存',
      data: {
        ...operationProjection({
          execution_mode: 'manual_approval',
          execution_explanation: '已按你的确认处理库存。',
          revert_availability: 'unsupported',
          revertible_until: null,
        }),
        entityCount: 1,
        entityCountLabel: '1 项库存变更',
        workspaceLabel: '库存页',
        workspaceHint: '可前往库存页查看',
        entities: [
          {
            id: 'inventory-1',
            label: 'inventory_operation',
            operation: 'restock',
            operationLabel: '补货',
          },
        ],
      },
    });

    expect(view.textContent).toContain('库存变更');
    expect(view.textContent).toContain('补货');
    expect(view.textContent).not.toContain('inventory_operation');
  });

  it('renders recipe shortages and sends a normal shopping prompt', async () => {
    const prompts: string[] = [];
    const view = await renderCard({
      id: 'recipe-shortage:recipe-1',
      type: 'recipe_shortage',
      title: '番茄香菜汤缺少 2 项食材',
      data: {
        recipeId: 'recipe-1',
        recipeTitle: '番茄香菜汤',
        actionPrompt: '把缺少的食材加入购物清单',
        shortages: [
          {
            ingredientId: 'ingredient-tomato',
            ingredientName: '番茄',
            shortageType: 'quantity',
            quantity: '2',
            unit: '个',
          },
          {
            ingredientId: 'ingredient-herb',
            ingredientName: '香菜',
            shortageType: 'presence',
          },
        ],
      },
    }, undefined, undefined, (prompt) => prompts.push(prompt));

    expect(view.textContent).toContain('番茄香菜汤');
    expect(view.textContent).toContain('番茄');
    expect(view.textContent).toContain('缺少 2 个');
    expect(view.textContent).toContain('香菜');
    expect(view.textContent).toContain('需要补充');
    expect(view.querySelectorAll('.ai-recipe-shortage-item .ai-draft-visual-badge.is-placeholder')).toHaveLength(2);
    const button = view.querySelector<HTMLButtonElement>('button');
    expect(button?.textContent).toContain('加入采购清单');
    await act(async () => button?.click());
    expect(prompts).toEqual(['把缺少的食材加入购物清单']);
  });

  it('maps AI entities without setting a tab directly', () => {
    expect(targetForAiEntity({ type: 'meal_log', id: 'meal-1' })).toEqual({
      workspace: 'eat',
      view: 'history',
      mealLogId: 'meal-1',
    });
    expect(targetForAiEntity({ type: 'food', id: 'food-1' })).toEqual({
      workspace: 'eat',
      view: 'food',
      foodId: 'food-1',
    });
    expect(targetForAiEntity({ type: 'recipe', id: 'recipe-1' })).toEqual({
      workspace: 'eat',
      view: 'recipe',
      recipeId: 'recipe-1',
    });
    expect(targetForAiEntity({ type: 'meal_plan', id: 'plan-1' })).toEqual({
      workspace: 'eat',
      view: 'plan',
      foodPlanItemId: 'plan-1',
    });
  });

  it('navigates recommendation entities via semantic targets', async () => {
    const targets: unknown[] = [];
    const view = await renderCard({
      id: 'recommendation-nav-card',
      type: 'today_recommendation',
      title: '今日吃什么',
      data: {
        recommendations: [
          {
            entityType: 'recipe',
            entityId: 'recipe-1',
            foodId: 'food-1',
            recipeId: 'recipe-1',
            name: '番茄鸡蛋面',
            image: null,
            reason: '适合今天。',
            evidence: [],
          },
        ],
        contextSummary: { inventoryCount: 1, expiringCount: 0, recentMealCount: 0, recipeCount: 1 },
      },
    }, undefined, undefined, undefined, (target) => targets.push(target));

    const openButton = Array.from(view.querySelectorAll('button')).find((button) => button.textContent?.includes('番茄鸡蛋面'));
    expect(openButton).toBeDefined();
    await act(async () => openButton?.click());
    expect(targets).toEqual([
      { workspace: 'eat', view: 'recipe', recipeId: 'recipe-1' },
    ]);
  });

  it('renders restock, consume, and dispose quick actions for food inventory cards', async () => {
    const actions: Array<{ id: string; action: string }> = [];
    const view = await renderCard(
      {
        id: 'card-food-quick',
        type: 'inventory_summary',
        title: '库存总览',
        data: {
          items: [
            {
              id: 'inv-food-1',
              sourceType: 'food',
              foodId: 'food-1',
              ingredientId: null,
              inventoryItemId: 'inv-food-1',
              name: '低温鲜奶',
              image: null,
              quantity: '2盒',
              unit: '盒',
              quantityTrackingMode: 'track_quantity',
              status: 'fresh',
              displayStatus: 'expiring',
              daysUntilExpiry: 2,
              suggestedAction: 'consume',
            },
            {
              id: 'inv-food-2',
              sourceType: 'food',
              foodId: 'food-2',
              ingredientId: null,
              inventoryItemId: 'inv-food-2',
              name: '过期酸奶',
              image: null,
              quantity: '1杯',
              unit: '杯',
              quantityTrackingMode: 'track_quantity',
              status: 'fresh',
              displayStatus: 'expired',
              daysUntilExpiry: -1,
              suggestedAction: 'dispose',
            },
            {
              id: 'food:food-3',
              sourceType: 'food',
              foodId: 'food-3',
              ingredientId: null,
              inventoryItemId: null,
              name: '即食鸡胸',
              image: null,
              quantity: '0',
              unit: '袋',
              quantityTrackingMode: 'track_quantity',
              status: 'out_of_stock',
              displayStatus: 'low_stock',
              daysUntilExpiry: null,
              suggestedAction: 'restock',
            },
          ],
        },
      },
      undefined,
      (item, action) => actions.push({ id: item.id, action }),
    );
    const buttons = Array.from(view.querySelectorAll('.ai-query-inventory-actions button'));
    expect(buttons).toHaveLength(3);
    for (const button of buttons) {
      expect((button as HTMLButtonElement).disabled).toBe(false);
      await act(async () => (button as HTMLButtonElement).click());
    }
    expect(actions).toEqual([
      { id: 'inv-food-1', action: 'consume' },
      { id: 'inv-food-2', action: 'dispose' },
      { id: 'food:food-3', action: 'restock' },
    ]);
  });

  it('shows remaining count hint when inventory summary card truncates more than 6 items', async () => {
    const items = Array.from({ length: 8 }, (_, index) => ({
      id: `ing-${index + 1}`,
      sourceType: 'ingredient' as const,
      foodId: null,
      ingredientId: `ing-${index + 1}`,
      inventoryItemId: `inv-${index + 1}`,
      name: `食材 ${index + 1}`,
      image: null,
      quantity: '2',
      unit: '份',
      quantityTrackingMode: 'track_quantity' as const,
      status: 'fresh',
      displayStatus: 'available' as const,
      daysUntilExpiry: 5,
    }));
    const view = await renderCard({
      id: 'inv-trunc',
      type: 'inventory_summary',
      title: '家庭库存',
      data: { availableCount: 8, expiringCount: 0, lowStockCount: 0, items },
    });
    expect(view.querySelectorAll('.ai-query-item')).toHaveLength(6);
    expect(view.textContent).toContain('还有 2 项库存未展开');
  });

  it('omits redundant 1-item suffixes on childOperations, shows entity types, and formats ISO updatedAt cleanly', async () => {
    const view = await renderCard({
      id: 'changeset-result-clean',
      type: 'operation_result',
      title: '白味噌豆腐汤 · 组合方案',
      data: {
        ...operationProjection({
          execution_mode: 'manual_approval',
          execution_explanation: '已按你的确认执行组合方案（共 3 组变更）。',
          revert_availability: 'unsupported',
          revertible_until: null,
        }),
        actionSummary: '已按你的确认执行组合方案（共 3 组变更）。',
        entityCount: 3,
        entityCountLabel: '3 项',
        workspaceLabel: '厨房工作台',
        workspaceHint: '已完成跨模块联动写入，可前往对应页面查看最新结果',
        childOperations: [
          { draftId: 'd1', operationId: 'o1', draftType: 'ingredient_profile', seq: 1, previewSummary: '创建食材 · 白味噌', entityCount: 1 },
          { draftId: 'd2', operationId: 'o2', draftType: 'meal_plan', seq: 2, previewSummary: '餐食计划', entityCount: 2 },
        ],
        entities: [
          { id: 'e1', label: '白味噌', entityType: 'ingredient_profile', operation: 'create', operationLabel: '新增', updatedAt: '2026-12-04T03:46:40.863891+00:00' },
          { id: 'e2', label: '白味噌豆腐汤', entityType: 'recipe' },
          { id: 'e3', label: '白味噌豆腐汤', entityType: 'meal_plan' },
        ],
      },
    });

    const chipTexts = Array.from(view.querySelectorAll('.ai-query-evidence span')).map((node) => node.textContent);
    expect(chipTexts).toEqual(['创建食材 · 白味噌', '餐食计划 · 2 项']);

    const rows = Array.from(view.querySelectorAll('.ai-operation-result-item')).map((node) => node.textContent);
    expect(rows[0]).toContain('食材 · 新增 · 更新于 12-04 11:46');
    expect(rows[0]).not.toContain('T03:46:40');
    expect(rows[1]).toContain('菜谱');
    expect(rows[2]).toContain('餐食计划');
  });

  it('clears stale danger tone and error text when card refreshes to reverted after operation_not_revertible', async () => {
    vi.spyOn(aiApi, 'revertAiOperation').mockRejectedValue(new ApiError({
      status: 409,
      detail: '该操作当前不可撤销',
      path: '/api/ai/operations/operation-1/revert',
      payload: { detail: { code: 'operation_not_revertible', message: '该操作当前不可撤销' } },
    }));
    const queryClient = new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } });
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);

    const renderWithCard = async (card: AiResultCard) => {
      await act(async () => {
        root?.render(
          <QueryClientProvider client={queryClient}>
            <ResultCard card={card} conversationId="conversation-1" />
          </QueryClientProvider>,
        );
      });
    };

    await renderWithCard(operationCard());
    const button = Array.from(container.querySelectorAll<HTMLButtonElement>('button')).find((item) => item.textContent === '撤销') as HTMLButtonElement;
    await act(async () => {
      button.click();
    });
    expect(container.querySelector('.ai-operation-result-revert-note.tone-danger')?.textContent).toContain('该操作当前不可撤销');

    await renderWithCard(operationCard({
      result_status: 'reverted',
      operation_status: 'reverted',
      revert_availability: 'reverted',
    }));
    expect(container.querySelector('.ai-operation-result-revert-note.tone-danger')).toBeNull();
    expect(container.querySelector('.ai-operation-result-announcement.tone-danger')).toBeNull();
    expect(container.querySelector('[role="status"]')?.textContent).toBe('操作已撤销');
  });

  it('classifies high-impact reverts accurately without flagging meal_log.rate_food', () => {
    const foodFav = operationProjection({ cache_scopes: ['food', 'ai_conversation'] });
    expect(isHighImpactRevert(operationCard(foodFav), foodFav)).toBe(false);

    const mealRate = operationProjection({
      cache_scopes: ['recipe', 'meal_log', 'ai_conversation'],
      entities: [{ id: 'meal-1', label: '番茄炒蛋', operation: 'rate_food', operationLabel: '评分' }],
    });
    expect(isHighImpactRevert(operationCard(mealRate), mealRate)).toBe(false);

    const invProj = operationProjection({ cache_scopes: ['inventory', 'ai_conversation'] });
    expect(isHighImpactRevert(operationCard(invProj), invProj)).toBe(true);

    const cookNoInv = operationProjection({
      cache_scopes: ['recipe', 'meal_log', 'ai_conversation'],
      entities: [{ id: 'cook-1', label: '做菜记录', entityType: 'recipe_cook', operation: 'cook' }],
    });
    expect(isHighImpactRevert(operationCard(cookNoInv), cookNoInv)).toBe(true);

    const changesetCard: AiResultCard = {
      ...operationCard(foodFav),
      data: { ...operationCard(foodFav).data, changesetId: 'cs-1' },
    };
    expect(isHighImpactRevert(changesetCard, foodFav)).toBe(true);
  });

  it('uses lightweight inline 2-step confirmation with 5s auto-reset for high-impact reverts', async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-08-24T15:00:00+08:00'));
    const apiSpy = vi.spyOn(aiApi, 'revertAiOperation').mockResolvedValue(revertedResponse());
    const highImpactCard = operationCard({
      cache_scopes: ['inventory', 'ai_conversation'],
      entities: [{ id: 'cook-1', label: '番茄炒蛋', entityType: 'recipe_cook', operation: 'cook' }],
    });
    const view = await renderCard(highImpactCard);

    // First click enters inline confirmation without sending request, moves focus
    // safely to 取消, and wires aria-describedby to the live warning note.
    const revertBtn = view.querySelector<HTMLButtonElement>('.ai-operation-revert-button')!;
    revertBtn.focus();
    await act(async () => { revertBtn.click(); });
    expect(apiSpy).not.toHaveBeenCalled();
    const confirmBtn = view.querySelector<HTMLButtonElement>('.ai-operation-revert-button.is-confirming-danger')!;
    const cancelBtn = view.querySelector<HTMLButtonElement>('.ai-operation-revert-cancel-button')!;
    expect(confirmBtn.textContent).toBe('确认撤销');
    expect(cancelBtn.textContent).toBe('取消');
    expect(document.activeElement).toBe(cancelBtn);
    const describedById = confirmBtn.getAttribute('aria-describedby');
    expect(describedById).toBeTruthy();
    const warningNote = describedById ? document.getElementById(describedById) : null;
    expect(warningNote?.getAttribute('role')).toBe('status');
    expect(warningNote?.textContent).toContain('涉及库存或多项变更，确认撤销？');

    // Clicking cancel resets immediately without calling API and restores focus to 撤销.
    await act(async () => { cancelBtn.click(); });
    expect(apiSpy).not.toHaveBeenCalled();
    const restoredBtn = view.querySelector<HTMLButtonElement>('.ai-operation-revert-button')!;
    expect(restoredBtn.textContent).toBe('撤销');
    expect(document.activeElement).toBe(restoredBtn);

    // Re-enter inline confirmation and verify 20s auto-reset restores focus when inside confirm group.
    await act(async () => { restoredBtn.click(); });
    expect(view.querySelector('.ai-operation-revert-button.is-confirming-danger')).not.toBeNull();
    expect(document.activeElement).toBe(view.querySelector('.ai-operation-revert-cancel-button'));
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    expect(view.querySelector('.ai-operation-revert-button.is-confirming-danger')).not.toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });
    expect(view.querySelector('.ai-operation-revert-button.is-confirming-danger')).toBeNull();
    const afterTimeoutBtn = view.querySelector<HTMLButtonElement>('.ai-operation-revert-button')!;
    expect(afterTimeoutBtn.textContent).toBe('撤销');
    expect(document.activeElement).toBe(afterTimeoutBtn);

    // Re-enter and click 确认撤销 -> dispatches API call.
    await act(async () => { afterTimeoutBtn.click(); });
    await act(async () => { view.querySelector<HTMLButtonElement>('.ai-operation-revert-button.is-confirming-danger')?.click(); });
    expect(apiSpy).toHaveBeenCalledTimes(1);
    expect(view.textContent).toContain('已撤销');
  });

  it('switches to 不足 1 分钟可撤销 when mounted at exactly 60_000ms remaining', async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-08-24T10:59:00.000+08:00'));
    const view = await renderCard(operationCard({
      server_now: '2026-08-24T10:59:00.000+08:00',
      revertible_until: '2026-08-24T11:00:00.000+08:00',
    }));
    expect(view.textContent).toContain('剩余 1 分钟可撤销（至 11:00）');

    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(view.textContent).toContain('不足 1 分钟可撤销（至 11:00）');
  });

  it('renders manual failed operation details and triggers AI fix prompt when original draft cannot be retried', async () => {
    vi.setSystemTime(new Date('2026-08-24T15:00:00+08:00'));
    const onPromptAction = vi.fn();
    const user = userEvent.setup();
    const failedCard: AiResultCard = {
      id: 'operation-card-failed-1',
      type: 'operation_result',
      title: '保存未完成',
      data: {
        ...operationProjection({
          execution_mode: 'manual_approval',
          result_status: 'failed',
          operation_status: 'failed',
          execution_explanation: '存放位置不能为空',
          revert_availability: 'unsupported',
          revertible_until: null,
          entities: [],
        }),
        errorCode: 'draft_commit_validation_failed',
        recoveryHint: '请先补充存放位置，再重新生成入库草稿。',
        canRetryOriginal: false,
        draftTitle: '确认加入库存',
        failureSummary: {
          errorMessage: '存放位置不能为空',
          recoveryHint: '请先补充存放位置，再重新生成入库草稿。',
          failedOperationIds: ['op-1'],
          failedOperationSummaries: [
            {
              operationId: 'op-1',
              action: 'direct_stock',
              summary: '空刻意面：存放位置不能为空',
              currentValue: {
                id: 'food-pasta',
                label: '空刻意面',
                summary: '默认存放位置为空',
              },
              recoveryHint: '请补充存放位置（如冷藏、冷冻或常温）',
            },
          ],
        },
      } as unknown as AiResultCard['data'],
    };

    const view = await renderCard(failedCard, undefined, undefined, onPromptAction);
    expect(view.textContent).toContain('保存未完成');
    expect(view.textContent).toContain('存放位置不能为空');
    expect(view.textContent).toContain('空刻意面：存放位置不能为空');
    expect(view.textContent).toContain('最新状态：空刻意面 · 默认存放位置为空');
    expect(view.textContent).toContain('请补充存放位置（如冷藏、冷冻或常温）');
    expect(view.textContent).toContain('请先补充存放位置，再重新生成加入库存草稿。');

    const fixButton = view.querySelector<HTMLButtonElement>('.ai-operation-fix-button');
    expect(fixButton).not.toBeNull();
    expect(fixButton?.textContent).toBe('让 AI 修正并重新生成');
    await user.click(fixButton!);
    expect(onPromptAction).toHaveBeenCalledTimes(1);
    const sentPrompt = onPromptAction.mock.calls[0]?.[0] as string;
    expect(sentPrompt).toContain('确认加入库存');
    expect(sentPrompt).toContain('存放位置不能为空');
    expect(sentPrompt).toContain('空刻意面');
  });

  it('hides the AI regenerate button when the failed operation can still retry the original draft', async () => {
    vi.setSystemTime(new Date('2026-08-24T15:00:00+08:00'));
    const onPromptAction = vi.fn();
    const retryableFailedCard: AiResultCard = {
      id: 'operation-card-retryable-1',
      type: 'operation_result',
      title: '保存未完成',
      data: {
        ...operationProjection({
          execution_mode: 'manual_approval',
          result_status: 'failed',
          operation_status: 'failed',
          execution_explanation: '数据库暂时繁忙，请重试原确认草稿',
          revert_availability: 'unsupported',
          revertible_until: null,
          entities: [],
        }),
        errorCode: 'draft_commit_transient_database_error',
        canRetryOriginal: true,
        draftTitle: '确认加入库存',
      } as unknown as AiResultCard['data'],
    };

    const view = await renderCard(retryableFailedCard, undefined, undefined, onPromptAction);
    expect(view.textContent).toContain('保存未完成');
    expect(view.querySelector('.ai-operation-fix-button')).toBeNull();
  });

  it('prevents inventory unit duplication, omits unit for presence items, and deduplicates food category/type labels', async () => {
    const invView = await renderCard({
      id: 'inventory-dedup-card',
      type: 'inventory_summary',
      title: '库存概览',
      data: {
        queryFocus: 'overview',
        availableCount: 4,
        expiringCount: 0,
        lowStockCount: 1,
        items: [
          {
            id: 'inv-salmon',
            sourceType: 'ingredient',
            ingredientId: 'ing-salmon',
            foodId: null,
            inventoryItemId: 'inv-salmon',
            name: '三文鱼',
            quantity: '250g',
            unit: 'g',
            quantityTrackingMode: 'track_quantity',
            status: 'fresh',
            displayStatus: 'available',
          },
          {
            id: 'inv-dumpling',
            sourceType: 'food',
            ingredientId: null,
            foodId: 'food-dumpling',
            inventoryItemId: 'inv-dumpling',
            name: '速冻水饺',
            quantity: '1 袋',
            unit: '袋',
            quantityTrackingMode: 'track_quantity',
            status: 'fresh',
            displayStatus: 'available',
          },
          {
            id: 'ingredient-state:salt',
            sourceType: 'ingredient',
            ingredientId: 'ing-salt',
            foodId: null,
            inventoryItemId: null,
            name: '海盐',
            quantity: '偏低',
            unit: '克',
            quantityTrackingMode: 'not_track_quantity',
            status: 'opened',
            displayStatus: 'low_stock',
          },
          {
            id: 'food:empty-milk',
            sourceType: 'food',
            ingredientId: null,
            foodId: 'food-milk',
            inventoryItemId: null,
            name: '鲜牛奶',
            quantity: '未入库',
            unit: '盒',
            quantityTrackingMode: 'track_quantity',
            status: 'food_stock',
            displayStatus: 'available',
          },
        ],
      },
    });

    expect(invView.textContent).toContain('250 g');
    expect(invView.textContent).not.toContain('250g g');
    expect(invView.textContent).not.toContain('250gg');
    expect(invView.textContent).toContain('1 袋');
    expect(invView.textContent).not.toContain('1 袋 袋');
    expect(invView.textContent).toContain('偏低 · 未填写到期日');
    expect(invView.textContent).not.toContain('偏低 克');
    expect(invView.textContent).toContain('未入库 · 未填写到期日');
    expect(invView.textContent).not.toContain('未入库 盒');

    const recView = await renderCard({
      id: 'rec-dedup-card',
      type: 'today_recommendation',
      title: '今天吃什么',
      data: {
        mealType: 'dinner',
        recommendations: [
          {
            entityType: 'food',
            entityId: 'food-tomato-egg',
            foodId: 'food-tomato-egg',
            name: '番茄炒蛋',
            category: '家常菜',
            foodType: 'selfMade',
            reason: '快手下饭',
            evidence: [{ type: 'inventory', label: '三文鱼', detail: '250gg · 保质期至 2026-12-20' }],
          },
        ],
      },
    });

    expect(recView.textContent).toContain('家常菜');
    expect(recView.textContent).not.toContain('家常菜 · 家常菜');
    expect(recView.textContent).toContain('三文鱼 · 250g');
    expect(recView.textContent).not.toContain('250gg');

    const compoundUnitView = await renderCard({
      id: 'inventory-compound-unit-card',
      type: 'inventory_summary',
      title: '库存概览',
      data: {
        queryFocus: 'overview',
        availableCount: 3,
        expiringCount: 0,
        lowStockCount: 0,
        items: [
          {
            id: 'inv-beef',
            sourceType: 'ingredient',
            ingredientId: 'ing-beef',
            foodId: null,
            inventoryItemId: 'inv-beef',
            name: '牛肉',
            quantity: '1kg',
            unit: 'g',
            quantityTrackingMode: 'track_quantity',
            status: 'fresh',
            displayStatus: 'available',
          },
          {
            id: 'inv-milk',
            sourceType: 'ingredient',
            ingredientId: 'ing-milk',
            foodId: null,
            inventoryItemId: 'inv-milk',
            name: '牛奶',
            quantity: '500ml',
            unit: 'l',
            quantityTrackingMode: 'track_quantity',
            status: 'fresh',
            displayStatus: 'available',
          },
          {
            id: 'inv-rice',
            sourceType: 'ingredient',
            ingredientId: 'ing-rice',
            foodId: null,
            inventoryItemId: 'inv-rice',
            name: '大米',
            quantity: '2千克',
            unit: '克',
            quantityTrackingMode: 'track_quantity',
            status: 'fresh',
            displayStatus: 'available',
          },
        ],
      },
    });

    expect(compoundUnitView.textContent).toContain('1kg · 未填写到期日');
    expect(compoundUnitView.textContent).not.toContain('1k g');
    expect(compoundUnitView.textContent).toContain('500ml · 未填写到期日');
    expect(compoundUnitView.textContent).not.toContain('500m l');
    expect(compoundUnitView.textContent).toContain('2千克 · 未填写到期日');
    expect(compoundUnitView.textContent).not.toContain('2千 克');
  });

  it('localizes update_composition action and hides duplicate status note on already-reverted cards with matching title', async () => {
    vi.setSystemTime(new Date('2026-08-24T15:00:00+08:00'));
    const card: AiResultCard = {
      id: 'op-reverted-dedup',
      type: 'operation_result',
      title: '操作已撤销',
      data: {
        ...operationProjection({
          result_status: 'reverted',
          operation_status: 'reverted',
          revert_availability: 'reverted',
        }),
        entities: [
          {
            id: 'meal-1',
            entityType: 'meal_log',
            label: '晚餐记录',
            operation: 'update_composition',
            updatedAt: '2026-08-24T07:00:00',
          },
        ],
      },
    };
    const view = await renderCard(card);
    expect(view.textContent).toContain('调整组成');
    expect(view.textContent).toContain('更新于 08-24 15:00');
    expect(view.querySelector('.ai-operation-result-revert-note')).toBeNull();
    expect(view.querySelector('.ai-operation-result-announcement.tone-success')).not.toBeNull();
  });
});
