import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, api } from '../../../api/client';
import type { AiChatResponse, AiTimelineEvent } from '../../../api/types/ai';
import type { StreamMutationContext } from './aiStreamSupport';
import { useAiRetryStream } from './useAiRetryStream';

function createResponse(runId = 'agent_run-retried-1'): AiChatResponse {
  return {
    conversation_id: 'conv-1',
    message: {
      id: 'msg-retried-1',
      conversation_id: 'conv-1',
      role: 'assistant',
      content: '重试后的完整回复。',
      content_type: 'parts',
      parts: [{ id: 'part-1', type: 'text', text: '重试后的完整回复。' }],
      run_id: runId,
      status: 'completed',
      metadata: {},
      created_at: '2026-12-04T00:00:00Z',
    },
    run: {
      id: runId,
      agent_key: 'workspace_orchestrator',
      intent: 'general_chat',
      status: 'completed',
      model: 'fake-model',
      created_at: '2026-12-04T00:00:00Z',
    },
    events: [],
    included: { result_cards: [], drafts: [], approvals: [] },
  };
}

function createContext(): StreamMutationContext {
  return {
    onTimelineEvent: vi.fn(),
    activeStreamRunIdsByConversationKey: {},
    chatAbortByRunIdRef: { current: {} },
    setActiveStreamRunIdsByConversationKey: vi.fn(),
    startThinking: vi.fn(),
    stopThinking: vi.fn(),
    applyChatResponse: vi.fn(),
    completeStreamFromTimeline: vi.fn(),
    handoffStreamToLiveTail: vi.fn(),
    streamFailureMessage: (err) => (err instanceof Error ? err.message : '请求失败'),
    markStreamingAssistantStopped: vi.fn(),
    hasSuccessfulOperationResultForRun: vi.fn(() => false),
    clearInaccessibleConversation: vi.fn(),
    refreshConversationState: vi.fn().mockResolvedValue(undefined),
    refreshAfterApprovalSettled: vi.fn().mockResolvedValue(undefined),
    isApprovalDecisionSettledPart: vi.fn(() => false),
  };
}

async function mountHook(context: StreamMutationContext) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  let latest!: ReturnType<typeof useAiRetryStream>;
  function Harness() {
    latest = useAiRetryStream(context);
    return null;
  }
  const root = createRoot(container);
  await act(async () => {
    root.render(<Harness />);
  });
  return {
    get current() {
      return latest;
    },
    unmount: async () => {
      await act(async () => {
        root.unmount();
      });
      container.remove();
    },
  };
}

describe('useAiRetryStream', () => {
  beforeEach(() => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });

  afterEach(() => {
    vi.restoreAllMocks();
    document.body.innerHTML = '';
  });

  it('streams retry events, tracks retryingRunIds, prevents duplicate clicks, and applies terminal response', async () => {
    const context = createContext();
    let resolveStream!: (value: AiChatResponse) => void;
    const retrySpy = vi.spyOn(api, 'streamRetryAiRun').mockImplementation((_runId, _payload, handlers) => {
      const event: AiTimelineEvent = {
        event_id: 'evt-1',
        conversation_id: 'conv-1',
        run_id: 'agent_run-new-1',
        message_id: 'msg-retried-1',
        sequence: 10,
        event_type: 'message.created',
        operation: 'append',
        payload: {},
        is_terminal: false,
      };
      handlers?.onTimelineEvent?.(event);
      return new Promise<AiChatResponse>((resolve) => {
        resolveStream = resolve;
      });
    });

    const hook = await mountHook(context);
    let firstPromise!: Promise<AiChatResponse | null>;
    await act(async () => {
      firstPromise = hook.current.startRetryRun({
        runId: 'run-failed-1',
        conversationKey: 'conv-1',
        client_run_id: 'agent_run-new-1',
        thinking_tier: 'deep',
      });
    });

    expect(hook.current.retryingRunIds.has('run-failed-1')).toBe(true);
    expect(retrySpy).toHaveBeenCalledTimes(1);
    expect(retrySpy).toHaveBeenCalledWith(
      'run-failed-1',
      { client_run_id: 'agent_run-new-1', thinking_tier: 'deep' },
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );
    expect(context.onTimelineEvent).toHaveBeenCalledTimes(1);

    // Concurrent second click for the same failed runId is ignored.
    const duplicate = await hook.current.startRetryRun({
      runId: 'run-failed-1',
      conversationKey: 'conv-1',
      client_run_id: 'agent_run-new-2',
    });
    expect(duplicate).toBeNull();
    expect(retrySpy).toHaveBeenCalledTimes(1);

    const response = createResponse('agent_run-new-1');
    await act(async () => {
      resolveStream(response);
      await firstPromise;
    });

    expect(context.applyChatResponse).toHaveBeenCalledWith(response, 'conv-1', 'agent_run-new-1');
    expect(hook.current.retryingRunIds.has('run-failed-1')).toBe(false);
    await hook.unmount();
  });

  it('hands off mid-stream transport drops to Live-Tail once canonical timeline events have arrived', async () => {
    const context = createContext();
    vi.spyOn(api, 'streamRetryAiRun').mockImplementation(async (_runId, _payload, handlers) => {
      handlers?.onTimelineEvent?.({
        event_id: 'evt-1',
        conversation_id: 'conv-1',
        run_id: 'agent_run-new-drop',
        message_id: 'msg-retried-drop',
        sequence: 11,
        event_type: 'message.created',
        operation: 'append',
        payload: {},
        is_terminal: false,
      });
      throw new TypeError('network connection dropped');
    });

    const hook = await mountHook(context);
    const result = await act(async () =>
      hook.current.startRetryRun({
        runId: 'run-failed-2',
        conversationKey: 'conv-1',
        client_run_id: 'agent_run-new-drop',
      }),
    );

    expect(result).toBeNull();
    expect(context.handoffStreamToLiveTail).toHaveBeenCalledWith('conv-1', 'conv-1', 'agent_run-new-drop');
    expect(context.markStreamingAssistantStopped).not.toHaveBeenCalled();
    await hook.unmount();
  });

  it('refreshes state and rethrows without synthesizing a local failure bubble when retry rejects before persistence', async () => {
    const context = createContext();
    vi.spyOn(api, 'streamRetryAiRun').mockRejectedValue(
      new ApiError({
        status: 409,
        detail: '当前会话已有进行中的任务',
        path: '/api/ai/runs/run-failed-3/retry/stream',
        payload: { detail: '当前会话已有进行中的任务' },
      }),
    );

    const hook = await mountHook(context);
    await expect(
      act(async () => {
        await hook.current.startRetryRun({
          runId: 'run-failed-3',
          conversationKey: 'conv-1',
          client_run_id: 'agent_run-conflict',
        });
      }),
    ).rejects.toThrow('当前会话已有进行中的任务');

    expect(context.refreshConversationState).toHaveBeenCalledTimes(1);
    expect(context.refreshAfterApprovalSettled).not.toHaveBeenCalled();
    expect(context.markStreamingAssistantStopped).not.toHaveBeenCalled();
    expect(hook.current.retryingRunIds.has('run-failed-3')).toBe(false);
    await hook.unmount();
  });

  it('passes client_run_id to applyChatResponse even when backend draft_replay returns the original run id', async () => {
    const context = createContext();
    const replayedResponse = createResponse('run-original-draft-1');
    vi.spyOn(api, 'streamRetryAiRun').mockResolvedValue(replayedResponse);

    const hook = await mountHook(context);
    await act(async () => {
      await hook.current.startRetryRun({
        runId: 'run-original-draft-1',
        conversationKey: 'conv-1',
        client_run_id: 'agent_run-client-replay-1',
      });
    });

    expect(context.applyChatResponse).toHaveBeenCalledWith(
      replayedResponse,
      'conv-1',
      'agent_run-client-replay-1',
    );
    expect(hook.current.retryingRunIds.has('run-original-draft-1')).toBe(false);
    await hook.unmount();
  });

  it('resolves cleanly without rethrowing when a trailing stream error occurs after a persisted operation_result', async () => {
    const context = createContext();
    context.hasSuccessfulOperationResultForRun = vi.fn(() => true);
    vi.spyOn(api, 'streamRetryAiRun').mockRejectedValue(
      new ApiError({
        status: 500,
        detail: '流尾部断开',
        path: '/api/ai/runs/run-failed-4/retry/stream',
        payload: { detail: '流尾部断开' },
      }),
    );

    const hook = await mountHook(context);
    const result = await act(async () =>
      hook.current.startRetryRun({
        runId: 'run-failed-4',
        conversationKey: 'conv-1',
        client_run_id: 'agent_run-persisted-op',
      }),
    );

    expect(result).toBeNull();
    expect(context.markStreamingAssistantStopped).not.toHaveBeenCalled();
    expect(hook.current.retryingRunIds.has('run-failed-4')).toBe(false);
    await hook.unmount();
  });
});
