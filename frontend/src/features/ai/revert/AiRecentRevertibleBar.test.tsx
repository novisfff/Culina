import React, { act } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createRoot, type Root } from 'react-dom/client';
import type { AiResultCard, AiRevertibleOperationItem } from '../../../api/types';
import { AiRecentRevertibleBar } from './AiRecentRevertibleBar';

const { revertAiOperationMock, revertAiChangesetMock, conflictFromErrorMock } = vi.hoisted(() => ({
  revertAiOperationMock: vi.fn(),
  revertAiChangesetMock: vi.fn(),
  conflictFromErrorMock: vi.fn<() => unknown>(() => null),
}));

vi.mock('../../../api/aiApi', () => ({
  aiApi: {
    revertAiOperation: revertAiOperationMock,
    revertAiChangeset: revertAiChangesetMock,
  },
  aiOperationRevertConflictFromError: conflictFromErrorMock,
}));

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date('2026-12-07T04:00:00.000Z'));
  revertAiOperationMock.mockReset();
  revertAiChangesetMock.mockReset();
  conflictFromErrorMock.mockReset();
  conflictFromErrorMock.mockReturnValue(null);
});

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
  vi.useRealTimers();
});

function sampleCard(id: string): AiResultCard {
  return {
    id,
    type: 'operation_result',
    title: '操作已撤销',
    data: {
      draft_id: 'draft-1',
      operation_id: 'op-1',
      result_status: 'reverted',
      execution_mode: 'policy_auto',
      operation_status: 'reverted',
      execution_explanation: '已撤销该操作。',
      revert_availability: 'reverted',
      revertible_until: '2026-12-07T04:40:00.000Z',
      revert_blocked_code: null,
      server_now: '2026-12-07T04:00:00.000Z',
      entities: [],
      cache_scopes: ['food', 'ai_conversation'],
    },
  };
}

function renderBar(items: AiRevertibleOperationItem[], onResultCard = vi.fn()) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => {
    root?.render(
      <QueryClientProvider client={queryClient}>
        <AiRecentRevertibleBar
          conversationId="conv-1"
          items={items}
          serverNow="2026-12-07T04:00:00.000Z"
          onResultCard={onResultCard}
        />
      </QueryClientProvider>,
    );
  });
  return { view: container, onResultCard };
}

describe('AiRecentRevertibleBar', () => {
  it('renders a compact bar for a single low-impact op and reverts directly via revertAiOperation', async () => {
    const card = sampleCard('operation-result:draft-fav');
    revertAiOperationMock.mockResolvedValue({
      result_card: card,
      cache_scopes: ['food', 'ai_conversation'],
    });
    const onResultCard = vi.fn();
    const { view } = renderBar(
      [
        {
          kind: 'operation',
          operation_id: 'op-fav-1',
          draft_id: 'draft-fav',
          changeset_id: null,
          title: '收藏「番茄炒蛋」',
          summary: '自动执行',
          execution_mode: 'policy_auto',
          completed_at: '2026-12-07T03:55:00.000Z',
          revertible_until: '2026-12-07T04:40:00.000Z',
          high_impact: false,
          item_count: 1,
          cache_scopes: ['food', 'ai_conversation'],
        },
      ],
      onResultCard,
    );

    expect(view.textContent).toContain('最近可撤销');
    expect(view.textContent).toContain('1 项');
    expect(view.textContent).toContain('收藏「番茄炒蛋」');
    expect(view.textContent).toContain('剩余 40 分钟');

    const btn = view.querySelector<HTMLButtonElement>('.ai-recent-revert-btn');
    expect(btn).not.toBeNull();

    await act(async () => {
      btn?.click();
    });

    expect(revertAiOperationMock).toHaveBeenCalledTimes(1);
    expect(revertAiOperationMock.mock.calls[0][0]).toBe('op-fav-1');
    expect(revertAiChangesetMock).not.toHaveBeenCalled();
    expect(onResultCard).toHaveBeenCalledWith(card);
    // Bar auto-hides once all items are reverted
    expect(view.querySelector('.ai-recent-revert-bar')).toBeNull();
  });

  it('expands multiple items, requires safe confirmation for high-impact changesets, and calls revertAiChangeset', async () => {
    const card = sampleCard('operation-result:cs-1');
    revertAiChangesetMock.mockResolvedValue({
      result_card: card,
      cache_scopes: ['meal_plan', 'shopping_list', 'ai_conversation'],
    });
    const { view } = renderBar([
      {
        kind: 'changeset',
        operation_id: 'op-cs-primary',
        draft_id: 'draft-cs-1',
        changeset_id: 'cs-1',
        title: '周末餐食与采购方案',
        summary: '组合方案 · 共 2 项变更',
        execution_mode: 'manual_approval',
        completed_at: '2026-12-07T03:58:00.000Z',
        revertible_until: '2026-12-07T04:30:00.000Z',
        high_impact: true,
        item_count: 2,
        cache_scopes: ['meal_plan', 'shopping_list', 'ai_conversation'],
      },
      {
        kind: 'operation',
        operation_id: 'op-fav-2',
        draft_id: 'draft-fav-2',
        changeset_id: null,
        title: '收藏「青椒肉丝」',
        summary: '自动执行',
        execution_mode: 'policy_auto',
        completed_at: '2026-12-07T03:50:00.000Z',
        revertible_until: '2026-12-07T04:50:00.000Z',
        high_impact: false,
        item_count: 1,
        cache_scopes: ['food', 'ai_conversation'],
      },
    ]);

    expect(view.textContent).toContain('2 项');
    expect(view.querySelector('.ai-recent-revert-list')).toBeNull();

    // Expand list
    const toggleBtn = view.querySelector<HTMLButtonElement>('.ai-recent-revert-toggle');
    act(() => toggleBtn?.click());
    expect(view.querySelector('.ai-recent-revert-list')).not.toBeNull();

    // First click on high-impact changeset enters inline confirmation and focuses Cancel (NOT Confirm)
    const rows = view.querySelectorAll('.ai-recent-revert-row');
    expect(rows).toHaveLength(2);
    const csTrigger = rows[0].querySelector<HTMLButtonElement>('.ai-recent-revert-btn');
    act(() => csTrigger?.click());

    const cancelBtn = rows[0].querySelector<HTMLButtonElement>('.ai-recent-revert-cancel-btn');
    const confirmBtn = rows[0].querySelector<HTMLButtonElement>('.ai-recent-revert-btn.is-confirming-danger');
    expect(cancelBtn).not.toBeNull();
    expect(confirmBtn).not.toBeNull();
    expect(document.activeElement).toBe(cancelBtn);
    expect(revertAiChangesetMock).not.toHaveBeenCalled();

    // Cancel restores focus to trigger
    act(() => cancelBtn?.click());
    expect(rows[0].querySelector('.ai-recent-revert-cancel-btn')).toBeNull();
    expect(document.activeElement).toBe(rows[0].querySelector('.ai-recent-revert-btn'));

    // Re-enter and confirm invokes revertAiChangeset (never revertAiOperation)
    act(() => rows[0].querySelector<HTMLButtonElement>('.ai-recent-revert-btn')?.click());
    await act(async () => {
      rows[0].querySelector<HTMLButtonElement>('.ai-recent-revert-btn.is-confirming-danger')?.click();
    });

    expect(revertAiChangesetMock).toHaveBeenCalledTimes(1);
    expect(revertAiChangesetMock.mock.calls[0][0]).toBe('cs-1');
    expect(revertAiOperationMock).not.toHaveBeenCalled();
  });

  it('automatically removes expired items past revertible_until', () => {
    const { view } = renderBar([
      {
        kind: 'operation',
        operation_id: 'op-expiring',
        draft_id: 'draft-expiring',
        changeset_id: null,
        title: '购物清单变更',
        summary: '自动执行',
        execution_mode: 'policy_auto',
        completed_at: '2026-12-07T03:00:30.000Z',
        revertible_until: '2026-12-07T04:00:30.000Z',
        high_impact: false,
        item_count: 1,
        cache_scopes: ['shopping_list', 'ai_conversation'],
      },
    ]);

    expect(view.textContent).toContain('不足 1 分钟');
    act(() => {
      vi.advanceTimersByTime(31_000);
    });
    expect(view.querySelector('.ai-recent-revert-bar')).toBeNull();
  });

  it('transitions from 1 minute to less-than-1-minute immediately at the exact 60s boundary', () => {
    const { view } = renderBar([
      {
        kind: 'operation',
        operation_id: 'op-boundary-60s',
        draft_id: 'draft-boundary-60s',
        changeset_id: null,
        title: '边界测试操作',
        summary: '自动执行',
        execution_mode: 'policy_auto',
        completed_at: '2026-12-07T03:01:00.000Z',
        revertible_until: '2026-12-07T04:01:00.000Z',
        high_impact: false,
        item_count: 1,
        cache_scopes: ['food', 'ai_conversation'],
      },
    ]);

    expect(view.textContent).toContain('剩余 1 分钟');
    act(() => {
      vi.advanceTimersByTime(60);
    });
    expect(view.textContent).toContain('不足 1 分钟');
  });

  it('retains an inline role="alert" notice on permanent conflict even after items refetch empty until dismissed', async () => {
    const conflictCard = sampleCard('operation-result:draft-conflict');
    conflictFromErrorMock.mockReturnValue({
      code: 'revert_target_changed',
      message: '原记录已被手动修改，无法自动撤销',
      result_card: conflictCard,
      cache_scopes: ['food', 'ai_conversation'],
    });
    revertAiOperationMock.mockRejectedValue(new Error('conflict'));

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    const onResultCard = vi.fn();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    const initialItem: AiRevertibleOperationItem = {
      kind: 'operation',
      operation_id: 'op-conflict-1',
      draft_id: 'draft-conflict',
      changeset_id: null,
      title: '收藏「番茄炒蛋」',
      summary: '自动执行',
      execution_mode: 'policy_auto',
      completed_at: '2026-12-07T03:55:00.000Z',
      revertible_until: '2026-12-07T04:40:00.000Z',
      high_impact: false,
      item_count: 1,
      cache_scopes: ['food', 'ai_conversation'],
    };
    act(() => {
      root?.render(
        <QueryClientProvider client={queryClient}>
          <AiRecentRevertibleBar
            conversationId="conv-1"
            items={[initialItem]}
            serverNow="2026-12-07T04:00:00.000Z"
            onResultCard={onResultCard}
          />
        </QueryClientProvider>,
      );
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('.ai-recent-revert-btn')?.click();
    });

    // Simulate server refetch returning empty items after permanent conflict
    act(() => {
      root?.render(
        <QueryClientProvider client={queryClient}>
          <AiRecentRevertibleBar
            conversationId="conv-1"
            items={[]}
            serverNow="2026-12-07T04:00:01.000Z"
            onResultCard={onResultCard}
          />
        </QueryClientProvider>,
      );
    });

    const alert = container.querySelector('[role="alert"]');
    expect(alert).not.toBeNull();
    expect(alert?.textContent).toContain('原记录已被手动修改，无法自动撤销');
    expect(onResultCard).toHaveBeenCalledWith(conflictCard);

    // Clicking dismiss hides the alert & unmounts the bar cleanly
    const dismissBtn = container.querySelector<HTMLButtonElement>('.ai-recent-revert-dismiss-btn');
    expect(dismissBtn).not.toBeNull();
    act(() => dismissBtn?.click());
    expect(container.querySelector('.ai-recent-revert-bar')).toBeNull();
  });

  it('parses naive UTC ISO serverNow and revertible_until consistently without timezone offset drift', () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    act(() => {
      root?.render(
        <QueryClientProvider client={queryClient}>
          <AiRecentRevertibleBar
            conversationId="conv-naive"
            items={[
              {
                kind: 'operation',
                operation_id: 'op-naive-1',
                draft_id: 'draft-naive-1',
                changeset_id: null,
                title: '加入库存：鸡蛋',
                summary: '手动确认',
                execution_mode: 'manual_approval',
                completed_at: '2026-12-07T03:55:00',
                revertible_until: '2026-12-07T04:40:00',
                high_impact: false,
                item_count: 1,
                cache_scopes: ['inventory', 'ai_conversation'],
              },
            ]}
            serverNow="2026-12-07T04:00:00"
            onResultCard={vi.fn()}
          />
        </QueryClientProvider>,
      );
    });
    expect(container.textContent).toContain('加入库存：鸡蛋');
    expect(container.textContent).toContain('剩余 40 分钟');
  });
});
