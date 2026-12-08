import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../../api/request';
import * as requestModule from '../../../api/request';
import { api } from '../../../api/client';
import type { AiTimelineEvent } from '../../../api/types';
import { useAiConversationLiveTail, type AiLiveSyncStatus, type AiLiveTailCursor } from './useAiConversationLiveTail';

type HookSnapshot = {
  liveSyncStatus: AiLiveSyncStatus;
  isLiveTailStreaming: boolean;
  shouldUseFallbackPolling: boolean;
  retryNow: () => void;
};

function renderLiveTailHook(initialProps: Parameters<typeof useAiConversationLiveTail>[0]) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  let latest: HookSnapshot | null = null;

  function Harness(props: Parameters<typeof useAiConversationLiveTail>[0]) {
    latest = useAiConversationLiveTail(props);
    return null;
  }

  act(() => {
    root.render(<Harness {...initialProps} />);
  });

  return {
    get current(): HookSnapshot {
      if (!latest) throw new Error('Hook did not render');
      return latest;
    },
    rerender(nextProps: Parameters<typeof useAiConversationLiveTail>[0]) {
      act(() => {
        root.render(<Harness {...nextProps} />);
      });
    },
    unmount() {
      act(() => {
        root.unmount();
      });
      container.remove();
    },
  };
}

async function flushMicrotasks() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

describe('useAiConversationLiveTail', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('tails from cursor, streams timeline events, and does not tight-loop after clean EOF', async () => {
    let cursor: AiLiveTailCursor = { lastSequence: 5, lastEventId: 'evt-5' };
    const receivedEvents: AiTimelineEvent[] = [];
    const onStreamSettled = vi.fn();
    let resolveStream: ((value: { receivedCount: number; lastSequence: number; lastEventId: string | null; receivedTerminal: boolean }) => void) | null = null;
    const streamSpy = vi.spyOn(api, 'streamAiConversationEvents').mockImplementation((_conversationId, options) => {
      options?.onOpen?.();
      options?.onTimelineEvent?.({
        event_id: 'evt-6',
        conversation_id: 'conv-1',
        run_id: 'run-1',
        message_id: 'msg-1',
        sequence: 6,
        event_type: 'part.delta',
        operation: 'delta',
        part_id: 'text-1',
        payload: { delta: '你好' },
        is_terminal: false,
      });
      return new Promise((resolve) => {
        resolveStream = resolve;
      });
    });

    const hook = renderLiveTailHook({
      conversationId: 'conv-1',
      activeRunId: 'run-1',
      shouldTail: true,
      handoffToken: 0,
      getCursor: () => cursor,
      onTimelineEvent: (event) => {
        receivedEvents.push(event);
        cursor = { lastSequence: event.sequence, lastEventId: event.event_id };
      },
      onStreamSettled,
    });
    await flushMicrotasks();

    expect(streamSpy).toHaveBeenCalledTimes(1);
    expect(streamSpy).toHaveBeenCalledWith(
      'conv-1',
      expect.objectContaining({
        afterSequence: 5,
        lastEventId: 'evt-5',
        follow: true,
      }),
    );
    expect(hook.current.liveSyncStatus).toBe('streaming');
    expect(receivedEvents).toHaveLength(1);

    await act(async () => {
      resolveStream?.({
        receivedCount: 1,
        lastSequence: 6,
        lastEventId: 'evt-6',
        receivedTerminal: true,
      });
      await Promise.resolve();
    });

    expect(hook.current.liveSyncStatus).toBe('idle');
    expect(onStreamSettled).toHaveBeenCalledWith('conv-1', {
      receivedCount: 1,
      lastSequence: 6,
      lastEventId: 'evt-6',
      receivedTerminal: true,
    });

    // Re-rendering with the same stale activeRunId must NOT reopen in a tight EOF loop.
    hook.rerender({
      conversationId: 'conv-1',
      activeRunId: 'run-1',
      shouldTail: true,
      handoffToken: 0,
      getCursor: () => cursor,
      onTimelineEvent: (event) => receivedEvents.push(event),
      onStreamSettled,
    });
    await flushMicrotasks();
    expect(streamSpy).toHaveBeenCalledTimes(1);

    // When a brand-new run starts on the same conversation, tailing resumes from latest cursor.
    hook.rerender({
      conversationId: 'conv-1',
      activeRunId: 'run-2',
      shouldTail: true,
      handoffToken: 0,
      getCursor: () => cursor,
      onTimelineEvent: (event) => receivedEvents.push(event),
      onStreamSettled,
    });
    await flushMicrotasks();
    expect(streamSpy).toHaveBeenCalledTimes(2);
    expect(streamSpy).toHaveBeenLastCalledWith(
      'conv-1',
      expect.objectContaining({ afterSequence: 6, lastEventId: 'evt-6' }),
    );

    hook.unmount();
  });

  it('backs off on transient failures, escalates to fallback polling, and reconnects immediately on visibilitychange', async () => {
    let callCount = 0;
    const streamSpy = vi.spyOn(api, 'streamAiConversationEvents').mockImplementation((_conversationId, options) => {
      callCount += 1;
      if (callCount <= 4) {
        return Promise.reject(new TypeError('network down'));
      }
      options?.onOpen?.();
      return new Promise(() => undefined);
    });

    const hook = renderLiveTailHook({
      conversationId: 'conv-1',
      activeRunId: 'run-1',
      shouldTail: true,
      handoffToken: 0,
      getCursor: () => ({ lastSequence: 2, lastEventId: 'evt-2' }),
      onTimelineEvent: vi.fn(),
    });
    await flushMicrotasks();
    expect(callCount).toBe(1);
    expect(hook.current.liveSyncStatus).toBe('reconnecting');
    expect(hook.current.shouldUseFallbackPolling).toBe(false);

    // 1st backoff: 1000ms
    await act(async () => {
      vi.advanceTimersByTime(1000);
      await Promise.resolve();
    });
    expect(callCount).toBe(2);
    expect(hook.current.liveSyncStatus).toBe('reconnecting');

    // 2nd backoff: 2000ms
    await act(async () => {
      vi.advanceTimersByTime(2000);
      await Promise.resolve();
    });
    expect(callCount).toBe(3);
    expect(hook.current.liveSyncStatus).toBe('reconnecting');

    // 3rd backoff: 4000ms -> 4th failure enters fallback mode
    await act(async () => {
      vi.advanceTimersByTime(4000);
      await Promise.resolve();
    });
    expect(callCount).toBe(4);
    expect(hook.current.liveSyncStatus).toBe('fallback');
    expect(hook.current.shouldUseFallbackPolling).toBe(true);

    // Returning to foreground cancels pending 8000ms backoff and reconnects immediately.
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      value: 'visible',
    });
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'));
      await Promise.resolve();
    });
    expect(streamSpy).toHaveBeenCalledTimes(5);
    expect(hook.current.liveSyncStatus).toBe('streaming');
    expect(hook.current.shouldUseFallbackPolling).toBe(false);

    hook.unmount();
  });

  it('preserves exponential backoff and fallback escalation when HTTP 200 onOpen is immediately followed by an in-stream error', async () => {
    let callCount = 0;
    vi.spyOn(api, 'streamAiConversationEvents').mockImplementation((_conversationId, options) => {
      callCount += 1;
      options?.onOpen?.();
      if (callCount <= 4) {
        return Promise.reject(new ApiError({
          status: 500,
          detail: 'db error',
          path: '/api/ai/conversations/conv-1/events/stream',
          payload: {},
        }));
      }
      options?.onKeepalive?.();
      return new Promise(() => undefined);
    });

    const hook = renderLiveTailHook({
      conversationId: 'conv-1',
      activeRunId: 'run-1',
      shouldTail: true,
      handoffToken: 0,
      getCursor: () => ({ lastSequence: 2, lastEventId: 'evt-2' }),
      onTimelineEvent: vi.fn(),
    });
    await flushMicrotasks();
    expect(callCount).toBe(1);
    expect(hook.current.liveSyncStatus).toBe('reconnecting');

    await act(async () => { vi.advanceTimersByTime(1000); await Promise.resolve(); });
    expect(callCount).toBe(2);
    await act(async () => { vi.advanceTimersByTime(2000); await Promise.resolve(); });
    expect(callCount).toBe(3);
    await act(async () => { vi.advanceTimersByTime(4000); await Promise.resolve(); });
    expect(callCount).toBe(4);
    expect(hook.current.liveSyncStatus).toBe('fallback');
    expect(hook.current.shouldUseFallbackPolling).toBe(true);

    // 4th backoff is 8000ms -> keepalive proves liveness and resets status to streaming
    await act(async () => { vi.advanceTimersByTime(8000); await Promise.resolve(); });
    expect(callCount).toBe(5);
    expect(hook.current.liveSyncStatus).toBe('streaming');
    expect(hook.current.shouldUseFallbackPolling).toBe(false);

    hook.unmount();
  });

  it('refreshes auth session once on in-stream 401 and stops cleanly on 403 or repeated 401', async () => {
    const onStreamStopped = vi.fn();
    const refreshSpy = vi.spyOn(requestModule, 'refreshAuthSession').mockResolvedValue({
      access_token: 'fresh-token',
    } as never);
    let attempts = 0;
    const streamSpy = vi.spyOn(api, 'streamAiConversationEvents').mockImplementation((_conversationId, options) => {
      attempts += 1;
      if (attempts === 1) {
        return Promise.reject(new ApiError({
          status: 401,
          detail: '登录已失效',
          path: '/api/ai/conversations/conv-401/events/stream',
          payload: {},
        }));
      }
      options?.onOpen?.();
      options?.onKeepalive?.();
      return new Promise(() => undefined);
    });

    const hook401 = renderLiveTailHook({
      conversationId: 'conv-401',
      activeRunId: 'run-1',
      shouldTail: true,
      handoffToken: 0,
      getCursor: () => ({ lastSequence: 3, lastEventId: 'evt-3' }),
      onTimelineEvent: vi.fn(),
      onStreamStopped,
    });
    await flushMicrotasks();

    expect(refreshSpy).toHaveBeenCalledTimes(1);
    expect(streamSpy).toHaveBeenCalledTimes(2);
    expect(hook401.current.liveSyncStatus).toBe('streaming');
    expect(onStreamStopped).not.toHaveBeenCalled();
    hook401.unmount();

    // 403 stops immediately without retry or refresh
    const stream403Spy = vi.spyOn(api, 'streamAiConversationEvents').mockRejectedValueOnce(
      new ApiError({ status: 403, detail: '无权限', path: '/api/ai/conversations/conv-403/events/stream', payload: {} }),
    );
    const hook403 = renderLiveTailHook({
      conversationId: 'conv-403',
      activeRunId: 'run-2',
      shouldTail: true,
      handoffToken: 0,
      getCursor: () => ({ lastSequence: 0, lastEventId: null }),
      onTimelineEvent: vi.fn(),
      onStreamStopped,
    });
    await flushMicrotasks();
    await act(async () => { vi.advanceTimersByTime(10_000); });
    expect(stream403Spy).toHaveBeenCalledTimes(1);
    expect(onStreamStopped).toHaveBeenCalledWith('conv-403');
    hook403.unmount();
  });

  it('stops without retrying on 404 and aborts active stream on unmount', async () => {
    const onInaccessible = vi.fn();
    const streamSpy = vi.spyOn(api, 'streamAiConversationEvents').mockRejectedValueOnce(
      new ApiError({ status: 404, detail: '会话不存在', path: '/api/ai/conversations/conv-404/events/stream', payload: {} }),
    );

    const hook404 = renderLiveTailHook({
      conversationId: 'conv-404',
      activeRunId: 'run-1',
      shouldTail: true,
      handoffToken: 0,
      getCursor: () => ({ lastSequence: 0, lastEventId: null }),
      onTimelineEvent: vi.fn(),
      onInaccessibleConversation: onInaccessible,
    });
    await flushMicrotasks();
    expect(onInaccessible).toHaveBeenCalledWith('conv-404');
    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });
    expect(streamSpy).toHaveBeenCalledTimes(1);
    hook404.unmount();

    let capturedSignal: AbortSignal | undefined;
    streamSpy.mockImplementationOnce((_conversationId, options) => {
      capturedSignal = options?.signal;
      options?.onOpen?.();
      return new Promise(() => undefined);
    });

    const hookAbort = renderLiveTailHook({
      conversationId: 'conv-2',
      activeRunId: 'run-2',
      shouldTail: true,
      handoffToken: 0,
      getCursor: () => ({ lastSequence: 1, lastEventId: 'evt-1' }),
      onTimelineEvent: vi.fn(),
    });
    await flushMicrotasks();
    expect(capturedSignal?.aborted).toBe(false);
    hookAbort.unmount();
    expect(capturedSignal?.aborted).toBe(true);
  });

  it('drains trailing async SSE events to EOF without aborting when shouldTail flips false mid-stream', async () => {
    const receivedEvents: AiTimelineEvent[] = [];
    const onStreamSettled = vi.fn();
    let emitEvent: ((event: AiTimelineEvent) => void) | null = null;
    let resolveStream: ((value: { receivedCount: number; lastSequence: number; lastEventId: string | null; receivedTerminal: boolean }) => void) | null = null;
    let capturedSignal: AbortSignal | undefined;

    vi.spyOn(api, 'streamAiConversationEvents').mockImplementation((_conversationId, options) => {
      capturedSignal = options?.signal;
      emitEvent = (event) => options?.onTimelineEvent?.(event);
      options?.onOpen?.();
      return new Promise((resolve) => {
        resolveStream = resolve;
      });
    });

    const hook = renderLiveTailHook({
      conversationId: 'conv-drain',
      activeRunId: 'run-drain',
      shouldTail: true,
      hasLocalPostStream: false,
      handoffToken: 1,
      getCursor: () => ({ lastSequence: 2, lastEventId: 'evt-2' }),
      onTimelineEvent: (event) => receivedEvents.push(event),
      onStreamSettled,
    });
    await flushMicrotasks();

    // Chunk 1 delivers message.status=completed, causing caller to flip shouldTail to false before chunk 2 arrives.
    act(() => {
      emitEvent?.({
        event_id: 'evt-3',
        conversation_id: 'conv-drain',
        run_id: 'run-drain',
        message_id: 'msg-1',
        sequence: 3,
        event_type: 'message.status',
        operation: 'status',
        payload: { status: 'completed' },
        is_terminal: false,
      });
    });
    hook.rerender({
      conversationId: 'conv-drain',
      activeRunId: null,
      shouldTail: false,
      hasLocalPostStream: false,
      handoffToken: 1,
      getCursor: () => ({ lastSequence: 3, lastEventId: 'evt-3' }),
      onTimelineEvent: (event) => receivedEvents.push(event),
      onStreamSettled,
    });
    await flushMicrotasks();

    // Stream must NOT be aborted while draining same-conversation trailing events.
    expect(capturedSignal?.aborted).toBe(false);

    // Chunk 2 delivers run.terminal and closes EOF cleanly.
    await act(async () => {
      emitEvent?.({
        event_id: 'evt-4',
        conversation_id: 'conv-drain',
        run_id: 'run-drain',
        message_id: 'msg-1',
        sequence: 4,
        event_type: 'run.terminal',
        operation: 'terminal',
        payload: { status: 'completed' },
        is_terminal: true,
      });
      resolveStream?.({
        receivedCount: 2,
        lastSequence: 4,
        lastEventId: 'evt-4',
        receivedTerminal: true,
      });
      await Promise.resolve();
    });

    expect(receivedEvents.map((item) => item.event_type)).toEqual(['message.status', 'run.terminal']);
    expect(onStreamSettled).toHaveBeenCalledTimes(1);
    expect(hook.current.liveSyncStatus).toBe('idle');
    hook.unmount();
  });
});
