import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, api } from '../../../api/client';
import type { AiChatResponse, AiTimelineEvent } from '../../../api/types/ai';
import type { StreamMutationContext } from './aiStreamSupport';
import { useAiConversationStreams } from './useAiConversationStreams';

function createResponse(runId = 'run-1'): AiChatResponse {
  return {
    conversation_id: 'conv-1',
    message: {
      id: 'msg-1',
      conversation_id: 'conv-1',
      role: 'assistant',
      content: '已完成',
      content_type: 'parts',
      parts: [{ id: 'part-text-1', type: 'text', text: '已完成' }],
      run_id: runId,
      status: 'completed',
      metadata: {},
      created_at: '2026-12-08T00:00:00Z',
    },
    run: {
      id: runId,
      agent_key: 'workspace_orchestrator',
      intent: 'general_chat',
      status: 'completed',
      model: 'fake-model',
      created_at: '2026-12-08T00:00:00Z',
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

async function catchInsideAct(task: () => Promise<unknown>): Promise<unknown> {
  let caught: unknown = null;
  await act(async () => {
    try {
      await task();
    } catch (error) {
      caught = error;
    }
  });
  return caught;
}

async function mountStreams(initialContext: StreamMutationContext) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  let latest!: ReturnType<typeof useAiConversationStreams>;
  function Harness({ ctx }: { ctx: StreamMutationContext }) {
    latest = useAiConversationStreams(ctx);
    return null;
  }
  const root = createRoot(container);
  await act(async () => {
    root.render(<Harness ctx={initialContext} />);
  });
  return {
    get current() {
      return latest;
    },
    rerender: async (nextContext: StreamMutationContext) => {
      await act(async () => {
        root.render(<Harness ctx={nextContext} />);
      });
    },
    unmount: async () => {
      await act(async () => {
        root.unmount();
      });
      container.remove();
    },
  };
}

describe('runAiTimelineStream & useAiConversationStreams', () => {
  beforeEach(() => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });

  afterEach(() => {
    vi.restoreAllMocks();
    document.body.innerHTML = '';
  });

  it('keeps stream callbacks referentially stable across parent context re-renders', async () => {
    const firstCtx = createContext();
    const hook = await mountStreams(firstCtx);
    const { startChat, startApproval, startHumanInput, startRetryRun } = hook.current;

    await hook.rerender({ ...firstCtx });

    expect(hook.current.startChat).toBe(startChat);
    expect(hook.current.startApproval).toBe(startApproval);
    expect(hook.current.startHumanInput).toBe(startHumanInput);
    expect(hook.current.startRetryRun).toBe(startRetryRun);
    await hook.unmount();
  });

  it('refreshes only conversation state (never broad business caches) when chat fails', async () => {
    const context = createContext();
    vi.spyOn(api, 'streamChatAi').mockRejectedValue(
      new ApiError({ status: 500, detail: '模型超时', path: '/api/ai/chat/stream', payload: {} }),
    );
    const hook = await mountStreams(context);

    const caught = await catchInsideAct(() =>
      hook.current.startChat({
        message: '今晚吃什么',
        conversationKey: 'conv-1',
        conversation_id: 'conv-1',
        client_run_id: 'run-chat-fail',
      }),
    );

    expect(caught).toBeInstanceOf(ApiError);
    expect((caught as Error).message).toBe('模型超时');
    expect(context.refreshConversationState).toHaveBeenCalledTimes(1);
    expect(context.refreshAfterApprovalSettled).not.toHaveBeenCalled();
    expect(context.markStreamingAssistantStopped).toHaveBeenCalledTimes(1);
    await hook.unmount();
  });

  it('clears inaccessible conversation on 404 but keeps conversation on 403', async () => {
    const context = createContext();
    vi.spyOn(api, 'streamChatAi').mockRejectedValueOnce(
      new ApiError({ status: 403, detail: '无操作权限', path: '/api/ai/chat/stream', payload: {} }),
    );
    const hook = await mountStreams(context);

    const forbiddenErr = await catchInsideAct(() =>
      hook.current.startChat({
        message: '测试',
        conversationKey: 'conv-shared',
        conversation_id: 'conv-shared',
        client_run_id: 'run-403',
      }),
    );
    expect((forbiddenErr as Error).message).toBe('无操作权限');
    expect(context.clearInaccessibleConversation).not.toHaveBeenCalled();

    vi.spyOn(api, 'streamChatAi').mockRejectedValueOnce(
      new ApiError({ status: 404, detail: '会话不存在', path: '/api/ai/chat/stream', payload: {} }),
    );
    const notFoundErr = await catchInsideAct(() =>
      hook.current.startChat({
        message: '测试',
        conversationKey: 'conv-gone',
        conversation_id: 'conv-gone',
        client_run_id: 'run-404',
      }),
    );
    expect((notFoundErr as Error).message).toBe('会话不存在');
    expect(context.clearInaccessibleConversation).toHaveBeenCalledWith('conv-gone');
    await hook.unmount();
  });

  it('does not trigger broad app-wide invalidation on normal approval success or rejection', async () => {
    const context = createContext();
    const response = createResponse('run-approval-1');
    vi.spyOn(api, 'streamAiApprovalDecision').mockResolvedValue(response);
    const hook = await mountStreams(context);

    await act(async () => {
      await hook.current.startApproval({
        approval: {
          id: 'appr-1',
          conversation_id: 'conv-1',
          run_id: 'run-approval-1',
          draft_version: 1,
        } as never,
        decision: 'approved',
        values: {},
      });
    });

    expect(context.applyChatResponse).toHaveBeenCalledTimes(1);
    expect(context.refreshAfterApprovalSettled).not.toHaveBeenCalled();
    expect(context.refreshConversationState).not.toHaveBeenCalled();

    // Rejection failure also avoids broad business invalidation.
    vi.spyOn(api, 'streamAiApprovalDecision').mockRejectedValueOnce(
      new ApiError({ status: 500, detail: '拒绝失败', path: '/api/ai/approvals', payload: {} }),
    );
    const rejectErr = await catchInsideAct(() =>
      hook.current.startApproval({
        approval: {
          id: 'appr-2',
          conversation_id: 'conv-1',
          run_id: 'run-approval-2',
          draft_version: 1,
        } as never,
        decision: 'rejected',
        values: {},
      }),
    );
    expect((rejectErr as Error).message).toBe('拒绝失败');
    expect(context.refreshAfterApprovalSettled).not.toHaveBeenCalled();
    expect(context.refreshConversationState).toHaveBeenCalledTimes(1);
    await hook.unmount();
  });

  it('calls broad fallback refresh exactly once when an approved write fails before operation_result arrives', async () => {
    const context = createContext();
    vi.spyOn(api, 'streamAiApprovalDecision').mockRejectedValue(
      new ApiError({ status: 502, detail: '网关断开', path: '/api/ai/approvals', payload: {} }),
    );
    const hook = await mountStreams(context);

    const err = await catchInsideAct(() =>
      hook.current.startApproval({
        approval: {
          id: 'appr-uncertain',
          conversation_id: 'conv-1',
          run_id: 'run-uncertain',
          draft_version: 1,
        } as never,
        decision: 'approved',
        values: {},
      }),
    );

    expect((err as Error).message).toBe('网关断开');
    expect(context.refreshAfterApprovalSettled).toHaveBeenCalledTimes(1);
    expect(context.refreshConversationState).not.toHaveBeenCalled();
    await hook.unmount();
  });

  it('propagates 409 changeset commit conflict without clearing caches or marking assistant stopped', async () => {
    const context = createContext();
    vi.spyOn(api, 'streamAiApprovalDecision').mockRejectedValue(
      new ApiError({
        status: 409,
        detail: '组合方案单冲突',
        path: '/api/ai/approvals',
        payload: {
          detail: {
            code: 'changeset_commit_conflict',
            message: '组合方案单冲突',
            changesetId: 'cs-1',
            changesetVersion: 2,
            conflicts: [],
          },
        },
      }),
    );
    const hook = await mountStreams(context);

    const conflictErr = await catchInsideAct(() =>
      hook.current.startApproval({
        approval: {
          id: 'appr-conflict',
          conversation_id: 'conv-1',
          run_id: 'run-conflict',
          draft_version: 1,
          changeset_id: 'cs-1',
          changeset_version: 2,
        } as never,
        decision: 'approved',
        values: {},
      }),
    );

    expect((conflictErr as Error).message).toBe('组合方案单冲突');
    expect(context.refreshAfterApprovalSettled).not.toHaveBeenCalled();
    expect(context.refreshConversationState).not.toHaveBeenCalled();
    expect(context.markStreamingAssistantStopped).not.toHaveBeenCalled();
    await hook.unmount();
  });

  it('hands off approval mid-stream drop to Live-Tail without extra refreshes', async () => {
    const context = createContext();
    vi.spyOn(api, 'streamAiApprovalDecision').mockImplementation(async (_convId, _apprId, _payload, handlers) => {
      const event: AiTimelineEvent = {
        event_id: 'evt-appr-1',
        conversation_id: 'conv-1',
        run_id: 'run-handoff',
        message_id: 'msg-1',
        sequence: 5,
        event_type: 'message.status',
        operation: 'replace',
        payload: { status: 'running' },
        is_terminal: false,
      };
      handlers?.onTimelineEvent?.(event);
      throw new TypeError('network dropped');
    });
    const hook = await mountStreams(context);

    await act(async () => {
      await hook.current.startApproval({
        approval: {
          id: 'appr-handoff',
          conversation_id: 'conv-1',
          run_id: 'run-handoff',
          draft_version: 1,
        } as never,
        decision: 'approved',
        values: {},
      });
    });

    expect(context.handoffStreamToLiveTail).toHaveBeenCalledWith('conv-1', 'conv-1', 'run-handoff');
    expect(context.refreshAfterApprovalSettled).not.toHaveBeenCalled();
    expect(context.refreshConversationState).not.toHaveBeenCalled();
    await hook.unmount();
  });

  it('still refreshes conversation state (never broad caches) on trailing ApiError after local operation_result arrived', async () => {
    const context = createContext();
    vi.spyOn(api, 'streamAiApprovalDecision').mockImplementation(async (_convId, _apprId, _payload, handlers) => {
      const cardEvent: AiTimelineEvent = {
        event_id: 'evt-op-card-1',
        conversation_id: 'conv-1',
        run_id: 'run-trailing-err',
        message_id: 'msg-1',
        sequence: 6,
        event_type: 'part.appended',
        operation: 'append',
        payload: {
          part: {
            id: 'part-op-1',
            type: 'result_card',
            card: {
              id: 'card-op-1',
              type: 'operation_result',
              title: '已加入清单',
              data: {
                approvalId: 'appr-trailing',
                result_status: 'completed',
                operation_status: 'completed',
              },
            },
          },
        },
        is_terminal: false,
      };
      handlers?.onTimelineEvent?.(cardEvent);
      throw new ApiError({ status: 500, detail: '后续总结模型超时', path: '/api/ai/approvals', payload: {} });
    });
    const hook = await mountStreams(context);

    await act(async () => {
      await hook.current.startApproval({
        approval: {
          id: 'appr-trailing',
          conversation_id: 'conv-1',
          run_id: 'run-trailing-err',
          draft_version: 1,
        } as never,
        decision: 'approved',
        values: {},
      });
    });

    expect(context.refreshConversationState).toHaveBeenCalledWith('conv-1', 'run-trailing-err');
    expect(context.refreshAfterApprovalSettled).not.toHaveBeenCalled();
    expect(context.markStreamingAssistantStopped).not.toHaveBeenCalled();
    await hook.unmount();
  });
});
