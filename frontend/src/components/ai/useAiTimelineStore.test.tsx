import React, { act } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import type { AiConversationReplay, AiMessage, AiResultCard, AiTimelineEvent } from '../../api/types';
import { cleanupTestDomAndMocks, flushAsync, renderWithQuery } from '../../test/renderWithQuery';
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

  it('rejects lagging snapshots, deduplicates optimistic messages, and migrates pending scope', async () => {
    const mounted = await mountStore();
    const pendingKey = 'pending-agent_run-1';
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
      mounted.store.migratePendingScope(pendingKey, 'conv-real');
    });

    // Optimistic user message is deduplicated against server user message by client_message_id.
    const migrated = mounted.store.selectMessages('conv-real', 'conv-real', []);
    expect(migrated.map((m) => m.id)).toEqual(['server-user-1', 'server-asst-1']);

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
    expect(mounted.store.getCursor('conv-real')).toEqual({ lastSequence: 2, lastEventId: 'evt-2' });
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
});
