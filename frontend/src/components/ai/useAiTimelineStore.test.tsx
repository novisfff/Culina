import React, { act } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { queryKeys, scopeFamilyQueryKey } from '../../api/queryKeys';
import type { AiConversationReplay, AiMessage, AiResultCard, AiTimelineEvent } from '../../api/types';
import { cleanupTestDomAndMocks, flushAsync, renderWithQuery } from '../../test/renderWithQuery';
import { createPendingConversationKey } from './AiConversationHistory';
import { useAiTimelineStore } from './useAiTimelineStore';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

afterEach(() => {
  cleanupTestDomAndMocks();
});

function assistantMessage(overrides: Partial<AiMessage> = {}): AiMessage {
  return {
    id: 'msg-assistant-1',
    conversation_id: 'conv-1',
    role: 'assistant',
    content: '',
    content_type: 'parts',
    parts: [],
    run_id: 'run-1',
    status: 'running',
    metadata: {},
    created_at: '2026-05-30T00:00:00Z',
    timeline_position: 1,
    snapshot_sequence: 1,
    ...overrides,
  };
}

function makeEvent(
  sequence: number,
  event_type: AiTimelineEvent['event_type'],
  payload: Record<string, unknown>,
  overrides: Partial<AiTimelineEvent> = {},
): AiTimelineEvent {
  return {
    event_id: `evt-${sequence}`,
    conversation_id: 'conv-1',
    run_id: 'run-1',
    message_id: 'msg-assistant-1',
    sequence,
    event_type,
    operation: event_type === 'part.delta' ? 'delta' : event_type === 'part.replaced' ? 'replace' : event_type === 'run.terminal' ? 'terminal' : 'append',
    payload,
    ...(event_type === 'run.terminal' ? { is_terminal: true } : {}),
    ...overrides,
  };
}

async function mountStore(options: {
  familyId?: string | null;
  onTimelineEventSideEffect?: (event: AiTimelineEvent) => void;
  onReplayFallbackRefetch?: (conversationId: string) => void;
} = {}) {
  let latestStore!: ReturnType<typeof useAiTimelineStore>;
  let renderCount = 0;

  function Harness() {
    renderCount += 1;
    const queryClient = useQueryClient();
    latestStore = useAiTimelineStore({
      queryClient,
      familyId: options.familyId,
      onTimelineEventSideEffect: options.onTimelineEventSideEffect,
      onReplayFallbackRefetch: options.onReplayFallbackRefetch,
    });
    return null;
  }

  const rendered = await renderWithQuery(<Harness />);
  return {
    get store() {
      return latestStore;
    },
    get renderCount() {
      return renderCount;
    },
    queryClient: rendered.queryClient,
    unmount: rendered.unmount,
  };
}

describe('useAiTimelineStore', () => {
  it('commits the first delta immediately and coalesces rapid deltas in the same animation frame', async () => {
    const rafCallbacks: FrameRequestCallback[] = [];
    let nextRafId = 1;
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb) => {
      rafCallbacks.push(cb);
      return nextRafId++;
    });
    vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => undefined);

    const mounted = await mountStore();
    act(() => {
      mounted.store.applyTimelineEvent(makeEvent(1, 'message.created', { message: assistantMessage() }));
      mounted.store.applyTimelineEvent(makeEvent(2, 'part.appended', { part: { id: 'text-1', type: 'text', text: '' } }, { part_id: 'text-1' }));
    });
    const rendersBeforeDeltas = mounted.renderCount;

    act(() => {
      // First delta in frame commits immediately on leading edge.
      mounted.store.applyTimelineEvent(makeEvent(3, 'part.delta', { delta: '你' }, { part_id: 'text-1' }));
    });
    expect(mounted.store.selectMessages('conv-1', 'conv-1', [])[0]?.parts[0]?.text).toBe('你');
    const rendersAfterLeading = mounted.renderCount;
    expect(rendersAfterLeading).toBeGreaterThan(rendersBeforeDeltas);

    act(() => {
      // Rapid deltas within the same frame stay buffered until rAF fires.
      mounted.store.applyTimelineEvent(makeEvent(4, 'part.delta', { delta: '好' }, { part_id: 'text-1' }));
      mounted.store.applyTimelineEvent(makeEvent(5, 'part.delta', { delta: '，世界' }, { part_id: 'text-1' }));
      mounted.store.applyTimelineEvent(makeEvent(6, 'part.delta', { delta: '！' }, { part_id: 'text-1' }));
    });
    // React state has not re-rendered for the 3 buffered deltas yet.
    expect(mounted.renderCount).toBe(rendersAfterLeading);
    expect(mounted.store.selectMessages('conv-1', 'conv-1', [])[0]?.parts[0]?.text).toBe('你');
    expect(rafCallbacks).toHaveLength(1);

    act(() => {
      rafCallbacks.shift()?.(16);
    });
    expect(mounted.renderCount).toBe(rendersAfterLeading + 1);
    expect(mounted.store.selectMessages('conv-1', 'conv-1', [])[0]?.parts[0]?.text).toBe('你好，世界！');
    mounted.unmount();
  });

  it('flushes buffered deltas synchronously before applying a non-delta structural event', async () => {
    const rafCallbacks: FrameRequestCallback[] = [];
    const cancelSpy = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => undefined);
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb) => {
      rafCallbacks.push(cb);
      return rafCallbacks.length;
    });

    const mounted = await mountStore();
    act(() => {
      mounted.store.applyTimelineEvent(makeEvent(1, 'message.created', { message: assistantMessage() }));
      mounted.store.applyTimelineEvent(makeEvent(2, 'part.appended', { part: { id: 'text-1', type: 'text', text: '' } }, { part_id: 'text-1' }));
      mounted.store.applyTimelineEvent(makeEvent(3, 'part.delta', { delta: '前段' }, { part_id: 'text-1' }));
    });
    expect(mounted.store.selectMessages('conv-1', 'conv-1', [])[0]?.parts[0]?.text).toBe('前段');

    act(() => {
      mounted.store.applyTimelineEvent(makeEvent(4, 'part.delta', { delta: '补充' }, { part_id: 'text-1' }));
    });
    expect(mounted.store.selectMessages('conv-1', 'conv-1', [])[0]?.parts[0]?.text).toBe('前段');

    act(() => {
      mounted.store.applyTimelineEvent(makeEvent(5, 'run.terminal', { status: 'completed' }));
    });

    expect(cancelSpy).toHaveBeenCalled();
    const msg = mounted.store.selectMessages('conv-1', 'conv-1', [])[0];
    expect(msg?.parts[0]?.text).toBe('前段补充');
    expect(msg?.status).toBe('completed');
    mounted.unmount();
  });

  it('replays gaps via getAiConversationEvents, runs side-effects, and never resurrects removed conversations', async () => {
    const sideEffectIds: string[] = [];
    const replayEvents: AiTimelineEvent[] = [
      makeEvent(2, 'part.appended', { part: { id: 'text-1', type: 'text', text: '补齐前文' } }, { part_id: 'text-1' }),
    ];
    let resolveReplay: ((value: AiConversationReplay) => void) | null = null;
    vi.spyOn(api, 'getAiConversationEvents').mockImplementation(() => new Promise<AiConversationReplay>((resolve) => {
      resolveReplay = resolve;
    }));

    const mounted = await mountStore({
      onTimelineEventSideEffect: (event) => sideEffectIds.push(event.event_id),
    });
    act(() => {
      mounted.store.applyTimelineEvent(makeEvent(1, 'message.created', { message: assistantMessage() }));
      // Skip seq 2 -> triggers gap replay.
      mounted.store.applyTimelineEvent(makeEvent(3, 'part.delta', { delta: '和后文' }, { part_id: 'text-1' }));
    });
    expect(api.getAiConversationEvents).toHaveBeenCalledWith('conv-1', 1);

    await act(async () => {
      resolveReplay?.({
        conversation_id: 'conv-1',
        from_sequence: 1,
        to_sequence: 2,
        events: replayEvents,
      });
    });
    await flushAsync();

    expect(sideEffectIds).toContain('evt-2');
    expect(mounted.store.selectMessages('conv-1', 'conv-1', [])[0]?.parts[0]?.text).toBe('补齐前文和后文');

    // Now test that removing a conversation while replay is in flight does not resurrect it.
    let resolveSecondReplay: ((value: AiConversationReplay) => void) | null = null;
    vi.spyOn(api, 'getAiConversationEvents').mockImplementationOnce(() => new Promise<AiConversationReplay>((resolve) => {
      resolveSecondReplay = resolve;
    }));
    act(() => {
      mounted.store.applyTimelineEvent(makeEvent(6, 'part.delta', { delta: '不会复活' }, { part_id: 'text-1' }));
      mounted.store.removeConversation('conv-1');
    });
    await act(async () => {
      resolveSecondReplay?.({
        conversation_id: 'conv-1',
        from_sequence: 3,
        to_sequence: 5,
        events: [makeEvent(4, 'part.delta', { delta: 'x' }, { part_id: 'text-1' })],
      });
    });
    await flushAsync();

    expect(mounted.store.timelineByConversationId['conv-1']).toBeUndefined();
    expect(mounted.store.selectMessages('conv-1', 'conv-1', [])).toEqual([]);
    mounted.unmount();
  });

  it('rejects lagging snapshots, deduplicates optimistic messages, migrates pending scope, and blocks post-migration resurrection', async () => {
    const mounted = await mountStore();
    const pendingKey = createPendingConversationKey('agent_run-1');
    const optimisticUser: AiMessage = {
      id: 'local-user-1',
      conversation_id: pendingKey,
      role: 'user',
      content: '今晚吃什么',
      content_type: 'text',
      parts: [{ id: 'p-u', type: 'text', text: '今晚吃什么' }],
      status: 'completed',
      metadata: {},
      client_message_id: 'client-msg-1',
      created_at: '2026-05-30T00:00:00Z',
    };

    act(() => {
      mounted.store.addOptimisticUserMessage(pendingKey, optimisticUser);
    });
    expect(mounted.store.selectMessages(pendingKey, null, [])).toHaveLength(1);

    act(() => {
      mounted.store.applyTimelineEvent(
        makeEvent(1, 'message.created', {
          message: {
            ...optimisticUser,
            id: 'server-user-1',
            conversation_id: 'conv-real',
          },
        }, { conversation_id: 'conv-real', message_id: 'server-user-1', run_id: null }),
        pendingKey,
      );
      mounted.store.applyTimelineEvent(
        makeEvent(2, 'message.created', {
          message: assistantMessage({ id: 'server-asst-1', conversation_id: 'conv-real' }),
        }, { conversation_id: 'conv-real', message_id: 'server-asst-1' }),
        pendingKey,
      );
    });
    // Before migration, pendingKey mirrors the live canonical timeline.
    expect(mounted.store.selectMessages(pendingKey, null, []).map((m) => m.id)).toEqual(['server-user-1', 'server-asst-1']);

    act(() => {
      mounted.store.migratePendingScope(pendingKey, 'conv-real');
    });

    // Optimistic user message is deduplicated against server user message by client_message_id.
    const migrated = mounted.store.selectMessages('conv-real', 'conv-real', []);
    expect(migrated.map((m) => m.id)).toEqual(['server-user-1', 'server-asst-1']);
    expect(mounted.store.timelineByConversationId[pendingKey]).toBeUndefined();

    // A late event carrying the migrated pendingKey must NOT resurrect pendingKey in the store.
    act(() => {
      mounted.store.applyTimelineEvent(
        makeEvent(3, 'part.appended', { part: { id: 'p-late', type: 'text', text: '晚到片段' } }, { conversation_id: 'conv-real', message_id: 'server-asst-1', part_id: 'p-late' }),
        pendingKey,
      );
    });
    expect(mounted.store.timelineByConversationId[pendingKey]).toBeUndefined();
    expect(mounted.store.selectMessages('conv-real', 'conv-real', [])[1]?.parts[0]?.text).toBe('晚到片段');

    // Lagging snapshot with lower sequence is rejected.
    act(() => {
      const result = mounted.store.hydrateSnapshot('conv-real', {
        conversation_id: 'conv-real',
        snapshot_sequence: 1,
        messages: [migrated[0]!],
      }, 1);
      expect(result).toBeNull();
    });
    expect(mounted.store.selectMessages('conv-real', 'conv-real', [])).toHaveLength(2);
    expect(mounted.store.getCursor('conv-real')).toEqual({ lastSequence: 3, lastEventId: 'evt-3' });
    mounted.unmount();
  });

  it('advances lastSequence and unseals terminalMessageIds on replaceMessage when pending approval is attached', async () => {
    const mounted = await mountStore();
    act(() => {
      mounted.store.hydrateSnapshot('conv-1', {
        conversation_id: 'conv-1',
        snapshot_sequence: 4,
        messages: [
          assistantMessage({ id: 'msg-1', run_id: 'run-1', status: 'completed', snapshot_sequence: 4 }),
        ],
      }, 4);
    });
    expect(mounted.store.timelineByConversationId['conv-1']?.terminalMessageIds.has('msg-1')).toBe(true);

    // Quick draft creation attaches a pending approval with higher snapshot_sequence.
    act(() => {
      mounted.store.replaceMessage(assistantMessage({
        id: 'msg-1',
        run_id: 'run-1',
        status: 'completed',
        snapshot_sequence: 7,
        parts: [
          {
            id: 'approval-part-1',
            type: 'approval_request',
            approval: {
              id: 'approval-quick-1',
              conversation_id: 'conv-1',
              message_id: 'msg-1',
              run_id: 'run-1',
              draft_id: 'draft-1',
              draft_version: 1,
              draft_schema_version: 'inventory.v1',
              approval_type: 'inventory.dispose',
              status: 'pending',
              title: '确认丢弃',
              instruction: '',
              approve_label: '确认',
              reject_label: '取消',
              require_reject_comment: false,
              field_schema: [],
              initial_values: {},
              submitted_values: {},
              decision: null,
              comment: null,
              resolved_at: null,
              expires_at: null,
              created_at: '2026-05-30T00:00:00Z',
            },
          },
        ],
      }));
    });
    expect(mounted.store.getCursor('conv-1')).toEqual({ lastSequence: 7, lastEventId: null });
    expect(mounted.store.timelineByConversationId['conv-1']?.terminalMessageIds.has('msg-1')).toBe(false);

    // Subsequent canonical event at sequence 8 applies cleanly without integrity error.
    act(() => {
      mounted.store.applyTimelineEvent(
        makeEvent(8, 'part.appended', { part: { id: 'after-quick-draft', type: 'text', text: '已确认处理。' } }, { message_id: 'msg-1', part_id: 'after-quick-draft' }),
      );
    });
    expect(mounted.store.selectMessages('conv-1', 'conv-1', [])[0]?.parts.at(-1)?.text).toBe('已确认处理。');
    mounted.unmount();
  });

  it('updates both real and pending scopes on applyRunCancelled without blocking trailing cancellation events', async () => {
    const mounted = await mountStore();
    const pendingKey = createPendingConversationKey('run-cancel-1');
    act(() => {
      mounted.store.applyTimelineEvent(
        makeEvent(1, 'message.created', { message: assistantMessage({ id: 'msg-cancel-1', conversation_id: 'conv-cancel', run_id: 'run-cancel-1' }) }, { conversation_id: 'conv-cancel', run_id: 'run-cancel-1', message_id: 'msg-cancel-1' }),
        pendingKey,
      );
    });

    let cancelResult: { matchedRealConversationId: string | null } = { matchedRealConversationId: null };
    act(() => {
      cancelResult = mounted.store.applyRunCancelled('run-cancel-1', pendingKey, [{
        id: 'cancel-evt-1',
        run_id: 'run-cancel-1',
        type: 'cancel',
        internal_code: 'user_cancel',
        user_message: '已取消这次任务',
        status: 'cancelled',
        created_at: '2026-05-30T00:00:01Z',
      }]);
    });
    expect(cancelResult.matchedRealConversationId).toBe('conv-cancel');
    expect(mounted.store.selectMessages(pendingKey, null, [])[0]?.status).toBe('cancelled');
    expect(mounted.store.selectMessages('conv-cancel', 'conv-cancel', [])[0]?.status).toBe('cancelled');
    expect(mounted.store.timelineByConversationId['conv-cancel']?.activeRunId).toBeNull();

    // Trailing finalize_run_cancellation part.appended + run.terminal still apply cleanly.
    act(() => {
      mounted.store.applyTimelineEvent(
        makeEvent(2, 'part.appended', { part: { id: 'cancelled-text:run-cancel-1', type: 'text', text: '已停止生成。' } }, { conversation_id: 'conv-cancel', run_id: 'run-cancel-1', message_id: 'msg-cancel-1', part_id: 'cancelled-text:run-cancel-1' }),
      );
      mounted.store.applyTimelineEvent(
        makeEvent(3, 'run.terminal', { status: 'cancelled' }, { conversation_id: 'conv-cancel', run_id: 'run-cancel-1', message_id: 'msg-cancel-1' }),
      );
    });
    expect(mounted.store.selectMessages('conv-cancel', 'conv-cancel', [])[0]?.parts.some((p) => p.text === '已停止生成。')).toBe(true);
    mounted.unmount();
  });

  it('orders side effects during gap replay, falls back on integrity errors, and marks running canonical messages failed on send failure', async () => {
    const sideEffectOrder: string[] = [];
    const fallbackIds: string[] = [];
    vi.spyOn(api, 'getAiConversationEvents').mockResolvedValueOnce({
      conversation_id: 'conv-1',
      from_sequence: 1,
      to_sequence: 2,
      events: [
        makeEvent(2, 'part.appended', { part: { id: 'tool-1', type: 'run_activity', activity: { id: 'a-1', run_id: 'run-1', type: 'tool', internal_code: 'inventory.read', user_message: '查询库存', status: 'completed', created_at: '2026-05-30T00:00:01Z' } } }, { part_id: 'tool-1' }),
      ],
    });

    const mounted = await mountStore({
      onTimelineEventSideEffect: (event) => sideEffectOrder.push(`${event.sequence}:${event.event_type}`),
      onReplayFallbackRefetch: (conversationId) => fallbackIds.push(conversationId),
    });

    act(() => {
      mounted.store.applyTimelineEvent(makeEvent(1, 'message.created', { message: assistantMessage() }));
      // Duplicate seq 1 must NOT re-fire side effect.
      mounted.store.applyTimelineEvent(makeEvent(1, 'message.created', { message: assistantMessage() }));
      // Out-of-order seq 3 triggers gap replay for seq 2; seq 2 side effect must fire BEFORE seq 3!
      mounted.store.applyTimelineEvent(makeEvent(3, 'run.terminal', { status: 'completed' }));
    });
    await flushAsync();

    expect(sideEffectOrder).toEqual(['1:message.created', '2:part.appended', '3:run.terminal']);

    // Integrity error (unknown part id, no sequence gap) must trigger fallback refetch instead of silent drop.
    act(() => {
      mounted.store.hydrateSnapshot('conv-2', {
        conversation_id: 'conv-2',
        snapshot_sequence: 1,
        messages: [assistantMessage({ id: 'msg-2', conversation_id: 'conv-2', run_id: 'run-2', status: 'running' })],
      }, 1);
      mounted.store.applyTimelineEvent(
        makeEvent(2, 'part.delta', { delta: 'bad' }, { conversation_id: 'conv-2', run_id: 'run-2', message_id: 'msg-2', part_id: 'missing-part' }),
      );
    });
    expect(fallbackIds).toEqual(['conv-2']);

    // Mid-stream ApiError after message.created marks the running canonical assistant failed & clears activeRunId.
    act(() => {
      mounted.store.recordSendFailureMessage('conv-2', 'run-2', 'AI 处理失败：请求超时');
    });
    const failedMsg = mounted.store.selectMessages('conv-2', 'conv-2', [])[0];
    expect(failedMsg?.status).toBe('failed');
    expect(failedMsg?.content).toContain('请求超时');
    expect(mounted.store.timelineByConversationId['conv-2']?.activeRunId).toBeNull();
    mounted.unmount();
  });

  it('replaces messages and result cards in place and suppresses local failures once canonical assistant exists', async () => {
    const mounted = await mountStore();
    const initialCard: AiResultCard = {
      id: 'card-op-1',
      type: 'operation_result',
      title: '已收藏',
      data: { result_status: 'completed', operation_status: 'completed' },
    };
    const revertedCard: AiResultCard = {
      id: 'card-op-1',
      type: 'operation_result',
      title: '已撤销',
      data: { result_status: 'reverted', operation_status: 'reverted' },
    };

    act(() => {
      mounted.store.recordSendFailureMessage('conv-1', 'run-pre', '网络错误');
    });
    expect(mounted.store.selectMessages('conv-1', 'conv-1', [])).toHaveLength(1);
    expect(mounted.store.selectMessages('conv-1', 'conv-1', [])[0]?.status).toBe('failed');

    act(() => {
      mounted.store.hydrateSnapshot('conv-1', {
        conversation_id: 'conv-1',
        snapshot_sequence: 3,
        messages: [
          assistantMessage({
            id: 'msg-1',
            run_id: 'run-pre',
            status: 'completed',
            parts: [{ id: 'part-card', type: 'result_card', card: initialCard }],
          }),
        ],
      }, 3);
    });
    // Local failure is suppressed once canonical message for run-pre arrives.
    expect(mounted.store.selectMessages('conv-1', 'conv-1', [])).toHaveLength(1);
    expect(mounted.store.selectMessages('conv-1', 'conv-1', [])[0]?.id).toBe('msg-1');

    act(() => {
      mounted.store.replaceResultCard('conv-1', revertedCard, 'msg-1');
    });
    expect(mounted.store.selectMessages('conv-1', 'conv-1', [])[0]?.parts[0]?.card?.title).toBe('已撤销');

    act(() => {
      mounted.store.replaceMessage(assistantMessage({ id: 'msg-1', content: '已更新', status: 'completed', parts: [{ id: 't-1', type: 'text', text: '已更新' }] }));
    });
    expect(mounted.store.selectMessages('conv-1', 'conv-1', [])[0]?.content).toBe('已更新');
    mounted.unmount();
  });

  it('reads family-scoped aiMessages cache for getCursor and live-event seeding', async () => {
    const mounted = await mountStore({ familyId: 'fam-9' });
    mounted.queryClient.setQueryData(
      scopeFamilyQueryKey('fam-9', queryKeys.aiMessages('conv-scoped')),
      {
        conversation_id: 'conv-scoped',
        snapshot_sequence: 7,
        messages: [
          assistantMessage({
            id: 'msg-prev',
            conversation_id: 'conv-scoped',
            status: 'completed',
            content: '历史消息',
            parts: [{ id: 'p-prev', type: 'text', text: '历史消息' }],
            timeline_position: 1,
            snapshot_sequence: 7,
          }),
        ],
      },
    );

    expect(mounted.store.getCursor('conv-scoped')).toEqual({ lastSequence: 7, lastEventId: null });

    act(() => {
      mounted.store.applyTimelineEvent(
        makeEvent(8, 'message.created', {
          message: assistantMessage({
            id: 'msg-new',
            conversation_id: 'conv-scoped',
            status: 'running',
            timeline_position: 2,
            snapshot_sequence: 8,
          }),
        }, { conversation_id: 'conv-scoped', message_id: 'msg-new' }),
      );
    });
    const visible = mounted.store.selectMessages('conv-scoped', 'conv-scoped', []);
    expect(visible.map((item) => item.id)).toEqual(['msg-prev', 'msg-new']);
    mounted.unmount();
  });
});
