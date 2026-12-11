import React, { act } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { aiApi } from '../../../api/aiApi';
import { api, ApiError } from '../../../api/client';
import { queryKeys } from '../../../api/queryKeys';
import type { AiChatResponse, AiConversation, AiConversationSnapshot, AiMessage, AiOperationResultProjection, AiOperationRevertResponse, AiResultCard, AiTaskDraft, AiTimelineEvent } from '../../../api/types';
import { cleanupTestDomAndMocks, flushAsync, renderWithQuery, waitForAsync } from '../../../test/renderWithQuery';
import { AiWorkspace } from './AiWorkspace';
import { approval, conversation, mealPlanApproval, qualityMetrics, messagesSnapshot } from './aiWorkspaceTestFixtures';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function changeInput(input: HTMLInputElement | HTMLTextAreaElement, value: string) {
  act(() => {
    const prototype = input instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const valueSetter = Object.getOwnPropertyDescriptor(prototype, 'value')?.set;
    valueSetter?.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

afterEach(() => {
  cleanupTestDomAndMocks();
});

beforeEach(() => {
  vi.spyOn(api, 'getAiStatus').mockResolvedValue({
    configured: true,
    enabled: true,
    supports_vision: true,
    status: 'ready',
    detail: 'AI 已就绪。',
    capabilities: {
      llm: 'available',
      image_generation: 'available',
      stt: 'available',
      tts: 'available',
      embedding: 'available',
      rerank: 'available',
    },
  });
  vi.spyOn(api, 'getAiQualityMetrics').mockResolvedValue(qualityMetrics());
  vi.spyOn(api, 'getFoods').mockResolvedValue([]);
  vi.spyOn(api, 'getIngredients').mockResolvedValue([]);
});

async function advanceTimers(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

function operationProjection(overrides: Partial<AiOperationResultProjection> = {}): AiOperationResultProjection {
  return {
    draft_id: 'draft-live-operation',
    operation_id: 'operation-live-1',
    result_status: 'completed',
    execution_mode: 'policy_auto',
    operation_status: 'completed',
    execution_explanation: '已自动收藏番茄炒蛋。',
    revert_availability: 'available',
    revertible_until: '2026-08-24T16:00:00+08:00',
    revert_blocked_code: null,
    server_now: '2026-08-24T15:30:00+08:00',
    entities: [{ id: 'food-1', label: '食物', operation: 'food', operationLabel: '收藏' }],
    cache_scopes: ['food', 'ai_conversation'],
    ...overrides,
  };
}

function operationResultMessage(projection = operationProjection()): AiMessage {
  return {
    id: 'message-live-operation',
    conversation_id: 'conversation-1',
    role: 'assistant',
    content: '',
    content_type: 'parts',
    parts: [{
      id: 'part-live-operation',
      type: 'result_card',
      card: { id: 'card-live-operation', type: 'operation_result', title: '已收藏番茄炒蛋', data: projection as unknown as AiResultCard['data'] },
    }],
    run_id: 'run-live-operation',
    status: 'completed',
    metadata: {},
    created_at: '2026-08-24T15:30:00+08:00',
  };
}

function assistantMessageForRun(
  conversationId: string,
  runId: string,
  messageId = `message-${runId}`,
  overrides: Partial<AiMessage> = {},
): AiMessage {
  return {
    id: messageId,
    conversation_id: conversationId,
    role: 'assistant',
    content: '',
    content_type: 'parts',
    parts: [],
    run_id: runId,
    status: 'running',
    metadata: {},
    created_at: '2026-05-30T00:00:00Z',
    ...overrides,
  };
}

function timelineEvent(
  sequence: number,
  event_type: AiTimelineEvent['event_type'],
  payload: Record<string, unknown>,
  overrides: Partial<AiTimelineEvent> = {},
): AiTimelineEvent {
  const operation: AiTimelineEvent['operation'] =
    event_type === 'part.delta'
      ? 'delta'
      : event_type === 'part.replaced'
        ? 'replace'
        : event_type === 'message.status'
          ? 'status'
          : event_type === 'run.terminal'
            ? 'terminal'
            : 'append';
  return {
    event_id: `event-${sequence}`,
    conversation_id: 'conversation-1',
    run_id: 'run-1',
    message_id: 'message-1',
    sequence,
    event_type,
    operation,
    payload,
    ...(event_type === 'run.terminal' ? { is_terminal: true } : {}),
    ...overrides,
  };
}

describe('AiWorkspace live sync and conversation migration', () => {
  it('replaces the matching local and query message part after the revert HTTP response', async () => {
    const initialMessage = operationResultMessage();
    vi.spyOn(api, 'getAiMessages')
      .mockResolvedValueOnce({ conversation_id: 'conversation-1', snapshot_sequence: 1, messages: [initialMessage] })
      .mockImplementation(() => new Promise(() => undefined));
    const revertedProjection = operationProjection({
      result_status: 'reverted',
      operation_status: 'reverted',
      execution_explanation: '已撤销自动收藏。',
      revert_availability: 'reverted',
      server_now: '2026-08-24T15:31:00+08:00',
    });
    const response: AiOperationRevertResponse = {
      projection: revertedProjection,
      result_card: { id: 'card-live-operation', type: 'operation_result', title: '收藏已撤销', data: revertedProjection as unknown as AiResultCard['data'] },
      cache_scopes: ['food', 'ai_conversation'],
      server_now: revertedProjection.server_now,
      replayed: false,
    };
    vi.spyOn(aiApi, 'revertAiOperation').mockResolvedValue(response);
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} isPhoneViewport />);
    await flushAsync();

    await act(async () => {
      Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-mobile-page button')).find((button) => button.textContent === '撤销')?.click();
    });
    await flushAsync();

    const cached = rendered.queryClient.getQueryData<AiConversationSnapshot>(queryKeys.aiMessages('conversation-1'));
    expect(cached?.messages[0]?.parts[0]?.card?.data.result_status).toBe('reverted');
    expect((rendered.container.querySelector('.ai-mobile-page') as HTMLElement).textContent).toContain('已撤销');
    await rendered.rerender(<AiWorkspace conversations={[conversation()]} isLoading={false} isPhoneViewport={false} />);
    expect((rendered.container.querySelector('.ai-desktop-view') as HTMLElement).textContent).toContain('已撤销');
    expect(cached?.messages[0]?.parts).toHaveLength(1);
    rendered.unmount();
  });

  it('shares pending and request identity across desktop and mobile instances through a viewport switch', async () => {
    const initialMessage = operationResultMessage();
    vi.spyOn(api, 'getAiMessages')
      .mockResolvedValueOnce(messagesSnapshot([initialMessage]))
      .mockImplementation(() => new Promise(() => undefined));
    const revertedProjection = operationProjection({
      result_status: 'reverted',
      operation_status: 'reverted',
      execution_explanation: '已撤销自动收藏。',
      revert_availability: 'reverted',
      server_now: '2026-08-24T15:31:00+08:00',
    });
    const response: AiOperationRevertResponse = {
      projection: revertedProjection,
      result_card: { id: 'card-live-operation', type: 'operation_result', title: '收藏已撤销', data: revertedProjection as unknown as AiResultCard['data'] },
      cache_scopes: ['food', 'ai_conversation'],
      server_now: revertedProjection.server_now,
      replayed: false,
    };
    let rejectFirst: ((reason?: unknown) => void) | null = null;
    let resolveRetry: ((value: AiOperationRevertResponse) => void) | null = null;
    const requestIds: string[] = [];
    vi.spyOn(aiApi, 'revertAiOperation')
      .mockImplementationOnce((_operationId, payload) => {
        requestIds.push(payload.client_request_id);
        return new Promise((_resolve, reject) => { rejectFirst = reject; });
      })
      .mockImplementationOnce((_operationId, payload) => {
        requestIds.push(payload.client_request_id);
        return new Promise((resolve) => { resolveRetry = resolve; });
      });
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1440 });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} isPhoneViewport={false} />);
    await flushAsync();
    const desktopButton = rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-operation-revert-button') as HTMLButtonElement;
    expect(rendered.container.querySelector('.ai-mobile-page')).toBeNull();

    await act(async () => { desktopButton.click(); });
    expect(desktopButton.disabled).toBe(false);
    expect(desktopButton.getAttribute('aria-disabled')).toBe('true');
    expect(desktopButton.textContent).toBe('撤销中…');
    expect(requestIds).toHaveLength(1);

    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 375 });
    await rendered.rerender(<AiWorkspace conversations={[conversation()]} isLoading={false} isPhoneViewport />);
    const mobileButton = rendered.container.querySelector<HTMLButtonElement>('.ai-mobile-page .ai-operation-revert-button') as HTMLButtonElement;
    expect(rendered.container.querySelector('.ai-desktop-view')).toBeNull();
    expect(mobileButton.disabled).toBe(false);
    expect(mobileButton.getAttribute('aria-disabled')).toBe('true');
    expect(mobileButton.textContent).toBe('撤销中…');
    await act(async () => { mobileButton.click(); });
    expect(requestIds).toHaveLength(1);

    await act(async () => { rejectFirst?.(new TypeError('network unavailable')); });
    await flushAsync();
    expect(mobileButton.disabled).toBe(false);
    expect(mobileButton.getAttribute('aria-disabled')).toBeNull();

    await act(async () => { mobileButton.click(); });
    expect(requestIds).toHaveLength(2);
    expect(requestIds[1]).toBe(requestIds[0]);
    expect(mobileButton.disabled).toBe(false);
    expect(mobileButton.getAttribute('aria-disabled')).toBe('true');

    await act(async () => { resolveRetry?.(response); });
    await flushAsync();
    expect(mobileButton.isConnected).toBe(true);
    expect(mobileButton.textContent).toBe('已撤销');
    expect(mobileButton.disabled).toBe(false);
    expect(mobileButton.getAttribute('aria-disabled')).toBe('true');

    await rendered.rerender(<AiWorkspace conversations={[conversation()]} isLoading={false} isPhoneViewport={false} />);
    const restoredDesktopButton = rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-operation-revert-button') as HTMLButtonElement;
    expect(restoredDesktopButton.textContent).toBe('已撤销');
    expect(restoredDesktopButton.getAttribute('aria-disabled')).toBe('true');
    rendered.unmount();
  });

  it('replaces an active-chat operation result through the canonical timeline stream path', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let emitReplacement: (() => void) | null = null;
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      const runId = payload.client_run_id ?? 'run-live-operation';
      const assistant = assistantMessageForRun('conversation-1', runId, 'message-live-operation');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { run_id: runId, message_id: assistant.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        {
          part: {
            id: 'part-live-operation',
            type: 'result_card',
            card: {
              id: 'card-live-operation',
              type: 'operation_result',
              title: '已收藏番茄炒蛋',
              data: operationProjection() as unknown as AiResultCard['data'],
            },
          },
        },
        { run_id: runId, message_id: assistant.id, part_id: 'part-live-operation' },
      ));
      emitReplacement = () => handlers?.onTimelineEvent?.(timelineEvent(
        3,
        'part.replaced',
        {
          part: {
            id: 'part-live-operation',
            type: 'result_card',
            card: {
              id: 'card-live-operation',
              type: 'operation_result',
              title: '收藏已撤销',
              data: operationProjection({
                result_status: 'reverted',
                operation_status: 'reverted',
                execution_explanation: '已撤销自动收藏。',
                revert_availability: 'reverted',
                server_now: '2026-08-24T15:31:00+08:00',
              }) as unknown as AiResultCard['data'],
            },
          },
        },
        { run_id: runId, message_id: assistant.id, part_id: 'part-live-operation' },
      ));
      return new Promise<AiChatResponse>(() => undefined);
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '收藏番茄炒蛋');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();
    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    expect(desktopView.textContent).toContain('已自动执行');
    expect(Array.from(desktopView.querySelectorAll('button')).some((button) => button.textContent === '撤销')).toBe(true);

    await act(async () => { emitReplacement?.(); });
    await flushAsync();

    expect(desktopView.querySelectorAll('.ai-operation-result-card')).toHaveLength(1);
    expect(desktopView.textContent).toContain('已撤销');
    expect(Array.from(desktopView.querySelectorAll('button')).some((button) => button.textContent === '撤销')).toBe(false);
    rendered.unmount();
  });

  it('hydrates the response-level server clock from refreshed messages instead of resetting the persisted window', async () => {
    const revertSpy = vi.spyOn(aiApi, 'revertAiOperation');
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([operationResultMessage(operationProjection({
      server_now: '2026-08-24T10:30:00+08:00',
      revertible_until: '2026-08-24T11:00:00+08:00',
    }))]));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();

    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    expect(desktopView.textContent).toContain('剩余 30 分钟可撤销（至 11:00）');
    expect(Array.from(desktopView.querySelectorAll('button')).some((button) => button.textContent === '撤销')).toBe(true);
    expect(revertSpy).not.toHaveBeenCalled();
    rendered.unmount();
  });

  it('keeps streamed local messages visible while the new conversation history query loads', async () => {
    vi.spyOn(api, 'getAiMessages').mockImplementation(() => new Promise(() => undefined));
    let streamedRunId = 'agent_run-client';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      return {
        conversation_id: 'conversation-new',
        message: {
          id: 'message-final-new',
          conversation_id: 'conversation-new',
          role: 'assistant',
          content: '已生成确认表单。',
          content_type: 'parts',
          parts: [{ id: 'part-final-new', type: 'text', text: '已生成确认表单。' }],
          run_id: streamedRunId,
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        },
        run: {
          id: streamedRunId,
          agent_key: 'meal_plan_agent',
          intent: 'meal_plan',
          status: 'completed',
          model: 'rules',
          created_at: '2026-05-30T00:00:00Z',
        },
        events: [],
        included: { result_cards: [], drafts: [], approvals: [] },
      };
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '安排三天晚餐');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();
    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    expect(desktopView.textContent).toContain('已生成确认表单。');
    expect(desktopView.textContent).not.toContain('正在加载消息...');
    rendered.unmount();
  });

  it('merges a pending local conversation into the server conversation before the stream settles', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let streamedRunId = 'agent_run-client';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      const assistant = assistantMessageForRun('conversation-server-new', streamedRunId, 'message-live-new');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { conversation_id: 'conversation-server-new', run_id: streamedRunId, message_id: assistant.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        { part: { id: 'part-live-new', type: 'text', text: '你好，我正在整理。' } },
        { conversation_id: 'conversation-server-new', run_id: streamedRunId, message_id: assistant.id, part_id: 'part-live-new' },
      ));
      return new Promise<AiChatResponse>(() => undefined);
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '你好');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();
    expect(rendered.container.querySelectorAll('.ai-desktop-view .ai-conversation-item')).toHaveLength(1);

    const serverConversation: AiConversation = {
      ...conversation(),
      id: 'conversation-server-new',
      prompt: '你好',
      title: '你好',
      response: '你好，我正在整理。',
      summary: '你好，我正在整理。',
      context: { activeRunId: streamedRunId },
      last_run_status: 'running',
      last_message_at: '2026-05-30T00:02:00Z',
    };
    await rendered.rerender(<AiWorkspace conversations={[serverConversation]} isLoading={false} />);
    await flushAsync();

    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    const historyItems = Array.from(desktopView.querySelectorAll('.ai-conversation-item'));
    expect(historyItems).toHaveLength(1);
    expect(historyItems[0].textContent).toContain('你好');
    expect(historyItems[0].className).toContain('active');
    expect(historyItems[0].className).toContain('is-running');
    expect(desktopView.textContent).toContain('你好，我正在整理。');
    expect(desktopView.textContent).not.toContain('另一个会话正在后台回复');
    expect(desktopView.querySelector<HTMLButtonElement>('.ai-send-button')?.getAttribute('aria-label')).toBe('中止生成');
    rendered.unmount();
  });

  it('keeps appending streamed text after a pending conversation migrates to the server id', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let emitSecondDelta: (() => void) | null = null;
    let streamedRunId = 'agent_run-client';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      const assistant = assistantMessageForRun('conversation-server-new', streamedRunId, 'message-live-new');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { conversation_id: 'conversation-server-new', run_id: streamedRunId, message_id: assistant.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        { part: { id: 'part-live-new', type: 'text', text: '配' } },
        { conversation_id: 'conversation-server-new', run_id: streamedRunId, message_id: assistant.id, part_id: 'part-live-new' },
      ));
      emitSecondDelta = () => {
        handlers?.onTimelineEvent?.(timelineEvent(
          3,
          'part.delta',
          { delta: '菜建议已经整理好了。' },
          { conversation_id: 'conversation-server-new', run_id: streamedRunId, message_id: assistant.id, part_id: 'part-live-new' },
        ));
      };
      return new Promise<AiChatResponse>(() => undefined);
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '配菜');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();
    expect((rendered.container.querySelector('.ai-desktop-view') as HTMLElement).textContent).toContain('配');

    const serverConversation: AiConversation = {
      ...conversation(),
      id: 'conversation-server-new',
      prompt: '配菜',
      title: '配菜',
      response: '配',
      summary: '配',
      context: { activeRunId: streamedRunId },
      last_run_status: 'running',
      last_message_at: '2026-05-30T00:02:00Z',
    };
    await rendered.rerender(<AiWorkspace conversations={[serverConversation]} isLoading={false} />);
    await flushAsync();
    await flushAsync();

    await act(async () => {
      emitSecondDelta?.();
    });
    await flushAsync();

    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    expect(desktopView.textContent).toContain('配菜建议已经整理好了。');
    rendered.unmount();
  });

  it('replaces the migrated live assistant message when the final response arrives', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let emitSecondDelta: (() => void) | null = null;
    let resolveStream: ((response: AiChatResponse) => void) | null = null;
    let streamedRunId = 'agent_run-client';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      const assistant = assistantMessageForRun('conversation-server-new', streamedRunId, 'message-final-new');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { conversation_id: 'conversation-server-new', run_id: streamedRunId, message_id: assistant.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        { part: { id: 'part-live-new', type: 'text', text: '你好，' } },
        { conversation_id: 'conversation-server-new', run_id: streamedRunId, message_id: assistant.id, part_id: 'part-live-new' },
      ));
      emitSecondDelta = () => {
        handlers?.onTimelineEvent?.(timelineEvent(
          3,
          'part.delta',
          { delta: '我是 Culina 的厨房助手。' },
          { conversation_id: 'conversation-server-new', run_id: streamedRunId, message_id: assistant.id, part_id: 'part-live-new' },
        ));
      };
      return new Promise<AiChatResponse>((resolve) => {
        resolveStream = resolve;
      });
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '你好');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    const serverConversation: AiConversation = {
      ...conversation(),
      id: 'conversation-server-new',
      prompt: '你好',
      title: '你好',
      response: '你好，',
      summary: '你好，',
      context: { activeRunId: streamedRunId },
      last_run_status: 'running',
      last_message_at: '2026-05-30T00:02:00Z',
    };
    await rendered.rerender(<AiWorkspace conversations={[serverConversation]} isLoading={false} />);
    await flushAsync();
    await act(async () => {
      emitSecondDelta?.();
    });
    await flushAsync();

    await act(async () => {
      resolveStream?.({
        conversation_id: 'conversation-server-new',
        message: {
          id: 'message-final-new',
          conversation_id: 'conversation-server-new',
          role: 'assistant',
          content: '你好，我是 Culina 的厨房助手。',
          content_type: 'parts',
          parts: [{ id: 'part-final-new', type: 'text', text: '你好，我是 Culina 的厨房助手。' }],
          run_id: streamedRunId,
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:02:01Z',
        },
        run: {
          id: streamedRunId,
          agent_key: 'general_chat_agent',
          intent: 'general_chat',
          status: 'completed',
          model: 'rules',
          created_at: '2026-05-30T00:02:00Z',
        },
        events: [],
        included: { result_cards: [], drafts: [], approvals: [] },
      });
    });
    await flushAsync();

    const assistantMessages = rendered.container.querySelectorAll('.ai-desktop-view .ai-message-assistant');
    expect(assistantMessages).toHaveLength(1);
    expect((assistantMessages[0] as HTMLElement).textContent).toContain('你好，我是 Culina 的厨房助手。');
    rendered.unmount();
  });

  it('keeps streamed replies attached to the original conversation after switching history', async () => {
    const otherConversation: AiConversation = {
      ...conversation(),
      id: 'conversation-2',
      prompt: '第二个会话',
      title: '第二个会话',
      last_message_at: '2026-05-30T00:01:00Z',
    };
    vi.spyOn(api, 'getAiMessages').mockImplementation(async (conversationId) => {
      if (conversationId === 'conversation-2') {
        return messagesSnapshot([
          {
            id: 'message-conversation-2',
            conversation_id: 'conversation-2',
            role: 'assistant',
            content: '这是第二个会话的历史消息。',
            content_type: 'parts',
            parts: [{ id: 'part-conversation-2', type: 'text', text: '这是第二个会话的历史消息。' }],
            run_id: 'run-conversation-2',
            status: 'completed',
            metadata: {},
            created_at: '2026-05-30T00:01:00Z',
          },
        ], conversationId);
      }
      return messagesSnapshot([], conversationId);
    });
    let emitDelta: (() => void) | null = null;
    let resolveStream: ((response: AiChatResponse) => void) | null = null;
    let streamedRunId = 'agent_run-client';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      const assistant = assistantMessageForRun('conversation-1', streamedRunId, 'message-final-original');
      emitDelta = () => {
        handlers?.onTimelineEvent?.(timelineEvent(
          1,
          'message.created',
          { message: assistant },
          { run_id: streamedRunId, message_id: assistant.id },
        ));
        handlers?.onTimelineEvent?.(timelineEvent(
          2,
          'part.appended',
          { part: { id: 'part-streaming-original', type: 'text', text: '这是第一个会话的后台回复。' } },
          { run_id: streamedRunId, message_id: assistant.id, part_id: 'part-streaming-original' },
        ));
      };
      return new Promise<AiChatResponse>((resolve) => {
        resolveStream = resolve;
      });
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation(), otherConversation]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '安排三天晚餐');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    const desktopHistoryButtons = () => Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-desktop-view .ai-conversation-main'));
    await act(async () => {
      desktopHistoryButtons().find((button) => button.textContent?.includes('第二个会话'))?.click();
    });
    await flushAsync();
    await act(async () => {
      emitDelta?.();
    });
    await flushAsync();

    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    expect(desktopView.textContent).toContain('这是第二个会话的历史消息。');
    expect(desktopView.textContent).not.toContain('这是第一个会话的后台回复。');
    expect(desktopView.querySelector('.ai-conversation-item.is-running .ai-history-spinner')).not.toBeNull();

    await act(async () => {
      desktopHistoryButtons().find((button) => button.textContent?.includes('帮我生成菜谱'))?.click();
    });
    await flushAsync();
    expect(desktopView.textContent).toContain('这是第一个会话的后台回复。');

    await act(async () => {
      resolveStream?.({
        conversation_id: 'conversation-1',
        message: {
          id: 'message-final-original',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '这是第一个会话的后台回复。',
          content_type: 'parts',
          parts: [{ id: 'part-final-original', type: 'text', text: '这是第一个会话的后台回复。' }],
          run_id: streamedRunId,
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        },
        run: {
          id: streamedRunId,
          agent_key: 'meal_plan_agent',
          intent: 'meal_plan',
          status: 'completed',
          model: 'rules',
          created_at: '2026-05-30T00:00:00Z',
        },
        events: [],
        included: { result_cards: [], drafts: [], approvals: [] },
      });
    });
    await flushAsync();
    rendered.unmount();
  });

  it('shows a remote live reply for the same running conversation', async () => {
    const runningConversation: AiConversation = {
      ...conversation(),
      context: { activeRunId: 'run-live-remote' },
      last_run_status: 'running',
    };
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([
      {
        id: 'message-user-live',
        conversation_id: 'conversation-1',
        role: 'user',
        content: '今晚吃什么？',
        content_type: 'parts',
        parts: [{ id: 'part-user-live', type: 'text', text: '今晚吃什么？' }],
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
      {
        id: 'message-assistant-live',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '我正在看库存，先考虑临期番茄。',
        content_type: 'parts',
        parts: [{ id: 'part-assistant-live', type: 'text', text: '我正在看库存，先考虑临期番茄。' }],
        run_id: 'run-live-remote',
        status: 'running',
        metadata: { liveStreaming: true },
        created_at: '2026-05-30T00:00:01Z',
      },
    ]));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[runningConversation]} isLoading={false} />);
    await flushAsync();

    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    expect(desktopView.textContent).toContain('我正在看库存，先考虑临期番茄。');
    expect(desktopView.querySelector('.ai-conversation-item.is-running .ai-history-spinner')).not.toBeNull();
    expect(desktopView.querySelector<HTMLButtonElement>('.ai-send-button')?.getAttribute('aria-label')).toBe('中止生成');
    rendered.unmount();
  });

  it('keeps server draft and result cards when a newer snapshot hydrates for the same run', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let streamedRunId = '';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? 'run-local-copy';
      const assistant = assistantMessageForRun('conversation-1', streamedRunId, 'message-server-structural');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { run_id: streamedRunId, message_id: assistant.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        { part: { id: 'text-server-structural', type: 'text', text: '我先整理菜谱草稿。' } },
        { run_id: streamedRunId, message_id: assistant.id, part_id: 'text-server-structural' },
      ));
      return new Promise<AiChatResponse>(() => undefined);
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '帮我做一道番茄菜');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    const pending = approval({
      id: 'approval-server-structural',
      message_id: 'message-server-structural',
      run_id: streamedRunId,
      draft_id: 'draft-server-structural',
    });
    const draft: AiTaskDraft = {
      id: 'draft-server-structural',
      conversation_id: 'conversation-1',
      message_id: 'message-server-structural',
      run_id: streamedRunId,
      draft_type: 'recipe',
      payload: (pending.initial_values.draft as Record<string, unknown> | undefined) ?? {},
      preview_summary: '番茄菜谱草稿',
      status: 'pending',
      version: 1,
      schema_version: 'recipe_operation.v1',
      validation_errors: [],
      created_at: '2026-05-30T00:00:00Z',
      updated_at: '2026-05-30T00:00:00Z',
    };
    rendered.queryClient.setQueryData<AiConversationSnapshot>(queryKeys.aiMessages('conversation-1'), {
      conversation_id: 'conversation-1',
      snapshot_sequence: 5,
      messages: [
        {
          id: 'message-server-structural',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '我先整理菜谱草稿。',
          content_type: 'parts',
          parts: [
            { id: 'text-server-structural', type: 'text', text: '我先整理菜谱草稿。' },
            { id: 'draft-part-server-structural', type: 'draft', draft },
            { id: 'approval-part-server-structural', type: 'approval_request', approval: pending },
            {
              id: 'result-part-server-structural',
              type: 'result_card',
              card: {
                id: 'result-card-server-structural',
                type: 'operation_result',
                title: '已创建菜谱',
                data: {
                  ...operationProjection({
                    draft_id: 'draft-server-structural',
                    operation_id: 'operation-server-structural',
                    execution_mode: 'manual_approval',
                    execution_explanation: '已按你的确认创建菜谱。',
                    revert_availability: 'unsupported',
                    revertible_until: null,
                  }),
                  actionSummary: '番茄菜谱已写入菜谱库。',
                  entityCount: 1,
                  entityCountLabel: '1 道菜谱',
                  workspaceLabel: '菜谱库',
                },
              } as AiResultCard,
            },
          ],
          run_id: streamedRunId,
          status: 'waiting_approval',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        },
      ],
    });
    await flushAsync();

    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    await vi.waitFor(() => {
      expect(desktopView.textContent).toContain('确认创建菜谱');
    });
    expect(desktopView.textContent).toContain('已创建菜谱');
    await rendered.rerender(<AiWorkspace conversations={[conversation()]} isLoading={false} isPhoneViewport />);
    const mobileView = rendered.container.querySelector('.ai-mobile-page') as HTMLElement;
    expect(mobileView.textContent).toContain('确认创建菜谱');
    expect(mobileView.textContent).toContain('已创建菜谱');
    rendered.unmount();
  });

  it('does not pause an idle conversation because another remote conversation is running', async () => {
    const idleConversation = conversation();
    const runningConversation: AiConversation = {
      ...conversation(),
      id: 'conversation-running-remote',
      prompt: '后台会话',
      title: '后台会话',
      context: { activeRunId: 'run-remote-other' },
      last_run_status: 'running',
      last_message_at: '2026-05-30T00:02:00Z',
    };
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[idleConversation, runningConversation]} isLoading={false} />);
    await flushAsync();

    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    expect(desktopView.querySelector('.ai-conversation-item.is-running .ai-history-spinner')).not.toBeNull();
    const input = desktopView.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement;
    expect(input.disabled).toBe(false);
    changeInput(input, '当前会话继续问一个问题');
    await flushAsync();
    const sendButton = desktopView.querySelector<HTMLButtonElement>('.ai-send-button') as HTMLButtonElement;
    expect(sendButton.getAttribute('aria-label')).toBe('发送消息');
    expect(sendButton.disabled).toBe(false);
    expect(desktopView.textContent).not.toContain('另一个会话正在后台回复');
    rendered.unmount();
  });

  it('marks waiting conversations with the confirmation icon in history', async () => {
    const waitingApprovalConversation: AiConversation = {
      ...conversation(),
      id: 'conversation-waiting-approval',
      title: '等待确认餐食计划',
      prompt: '安排三天晚餐',
      last_run_status: 'waiting_approval',
      last_message_at: '2026-05-30T00:02:00Z',
    };
    const waitingInputConversation: AiConversation = {
      ...conversation(),
      id: 'conversation-waiting-input',
      title: '等待补充信息',
      prompt: '帮我调整购物清单',
      last_run_status: 'waiting_input',
      last_message_at: '2026-05-30T00:01:00Z',
    };
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));

    const rendered = await renderWithQuery(
      <AiWorkspace conversations={[waitingApprovalConversation, waitingInputConversation]} isLoading={false} />,
    );
    await flushAsync();

    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    expect(desktopView.querySelectorAll('.ai-conversation-item.is-waiting .ai-history-waiting-icon')).toHaveLength(2);
    expect(desktopView.querySelectorAll('.ai-conversation-item.is-waiting .ai-history-spinner')).toHaveLength(0);
    expect(desktopView.querySelectorAll('.ai-conversation-item.is-running')).toHaveLength(0);
    expect(desktopView.textContent).toContain('等待确认餐食计划');
    expect(desktopView.textContent).toContain('等待补充信息');
    rendered.unmount();
  });

  it('does not mark a completed conversation as running when activeRunId is stale', async () => {
    const completedConversationWithStaleRun: AiConversation = {
      ...conversation(),
      id: 'conversation-completed-stale-run',
      title: '帮我新增一个食材',
      prompt: '帮我新增一个食材',
      response: '已完成处理。',
      summary: '已完成处理。',
      context: { activeRunId: 'agent_run-stale-completed' },
      last_run_status: 'completed',
      last_message_at: '2026-05-30T00:02:00Z',
    };
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[completedConversationWithStaleRun]} isLoading={false} />);
    await flushAsync();

    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    expect(desktopView.querySelectorAll('.ai-conversation-item.is-running')).toHaveLength(0);
    expect(desktopView.querySelectorAll('.ai-history-spinner')).toHaveLength(0);
    rendered.unmount();
  });

  it('shows embedded approvals immediately when the streamed response settles', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let resolveStream: ((response: AiChatResponse) => void) | null = null;
    let streamedRunId = 'agent_run-client';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      const assistant = assistantMessageForRun('conversation-1', streamedRunId, 'message-final');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { run_id: streamedRunId, message_id: assistant.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        {
          part: {
            id: 'activity-progress-skill',
            type: 'run_activity',
            activity: {
              id: 'progress-skill',
              run_id: streamedRunId,
              type: 'skill',
              internal_code: 'meal_plan.start',
              user_message: '调用「餐食计划」技能',
              status: 'running',
              created_at: '2026-05-30T00:00:00Z',
            },
          },
        },
        { run_id: streamedRunId, message_id: assistant.id, part_id: 'activity-progress-skill' },
      ));
      return new Promise<AiChatResponse>((resolve) => {
        resolveStream = resolve;
      });
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '安排三天晚餐');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();
    expect(rendered.container.textContent).not.toContain('确认创建菜谱');
    const settledApproval = approval({
      id: 'approval-streamed',
      message_id: 'message-final',
      run_id: streamedRunId,
      title: '确认创建菜谱',
    });
    await act(async () => {
      resolveStream?.({
        conversation_id: 'conversation-1',
        message: {
          id: 'message-final',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '已生成确认表单。',
          content_type: 'parts',
          parts: [
            { id: 'part-final', type: 'text', text: '已生成确认表单。' },
            { id: 'approval-part-streamed', type: 'approval_request', approval: settledApproval },
          ],
          run_id: streamedRunId,
          status: 'waiting_approval',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        },
        run: {
          id: streamedRunId,
          agent_key: 'meal_plan_agent',
          intent: 'meal_plan',
          status: 'waiting_approval',
          model: 'rules',
          created_at: '2026-05-30T00:00:00Z',
        },
        events: [],
        included: {
          result_cards: [],
          drafts: [],
          approvals: [settledApproval],
        },
      });
    });
    await flushAsync();
    expect(rendered.container.textContent).toContain('已生成确认表单。');
    await vi.waitFor(() => {
      expect(rendered.container.textContent).toContain('确认创建菜谱');
    });
    rendered.unmount();
  });

  it('keeps streamed approvals locked until the draft stream settles', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let resolveStream: ((response: AiChatResponse) => void) | null = null;
    let streamedRunId = 'agent_run-client';
    const pending = approval({
      id: 'approval-streamed-before-final',
      message_id: 'message-streamed-before-final',
      run_id: streamedRunId,
      title: '确认创建菜谱',
    });
    const streamDecisionSpy = vi.spyOn(api, 'streamAiApprovalDecision').mockResolvedValue({
      conversation_id: 'conversation-1',
      message: {
        id: 'message-streamed-before-final',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '已创建菜谱。',
        content_type: 'parts',
        parts: [
          {
            id: 'approval-part-streamed-before-final',
            type: 'approval_request',
            approval: { ...pending, status: 'approved', decision: 'approved', submitted_values: pending.initial_values },
          },
          { id: 'text-after-approval', type: 'text', text: '已创建菜谱。' },
        ],
        run_id: streamedRunId,
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
      run: {
        id: streamedRunId,
        agent_key: 'recipe_draft_agent',
        intent: 'recipe_draft',
        status: 'completed',
        model: 'rules',
        created_at: '2026-05-30T00:00:00Z',
      },
      events: [],
      included: { result_cards: [], drafts: [], approvals: [] },
    });
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      pending.run_id = streamedRunId;
      const assistant = assistantMessageForRun('conversation-1', streamedRunId, 'message-streamed-before-final');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { run_id: streamedRunId, message_id: assistant.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        { part: { id: 'text-before-approval', type: 'text', text: '已生成确认表单。' } },
        { run_id: streamedRunId, message_id: assistant.id, part_id: 'text-before-approval' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        3,
        'part.appended',
        {
          part: {
            id: 'approval-part-streamed-before-final',
            type: 'approval_request',
            approval: pending,
          },
        },
        { run_id: streamedRunId, message_id: assistant.id, part_id: 'approval-part-streamed-before-final' },
      ));
      return new Promise<AiChatResponse>((resolve) => {
        resolveStream = resolve;
      });
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '生成番茄菜谱');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    await vi.waitFor(() => {
      expect(desktopView.textContent).toContain('确认创建菜谱');
    });
    expect(desktopView.textContent).toContain('草稿生成中，完成后即可确认…');
    expect(desktopView.querySelector('.ai-approval-actions .solid-button')).toBeNull();
    expect(desktopView.querySelector('.ai-conversation-item.is-waiting .ai-history-waiting-icon')).not.toBeNull();
    expect(desktopView.querySelector('.ai-conversation-item.is-waiting .ai-history-spinner')).toBeNull();
    expect(streamDecisionSpy).not.toHaveBeenCalled();

    await act(async () => {
      resolveStream?.({
        conversation_id: 'conversation-1',
        message: {
          id: 'message-streamed-before-final',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '已生成确认表单。',
          content_type: 'parts',
          parts: [
            { id: 'text-before-approval', type: 'text', text: '已生成确认表单。' },
            { id: 'approval-part-streamed-before-final', type: 'approval_request', approval: pending },
          ],
          run_id: streamedRunId,
          status: 'waiting_approval',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        },
        run: {
          id: streamedRunId,
          agent_key: 'recipe_draft_agent',
          intent: 'recipe_draft',
          status: 'waiting_approval',
          model: 'rules',
          created_at: '2026-05-30T00:00:00Z',
        },
        events: [],
        included: { result_cards: [], drafts: [], approvals: [pending] },
      });
    });
    await flushAsync();

    expect(desktopView.textContent).not.toContain('确认入口正在准备，稍后即可确认。');
    await act(async () => {
      desktopView.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(streamDecisionSpy).toHaveBeenCalled();
    rendered.unmount();
  });

  it('keeps streamed draft approval parts when the final response includes activity parts', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let resolveStream: ((response: AiChatResponse) => void) | null = null;
    let streamedRunId = 'agent_run-client';
    let builtDraft: AiTaskDraft | null = null;
    let builtApproval: ReturnType<typeof mealPlanApproval> | null = null;
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      const conversationId = payload.conversation_id ?? 'conversation-1';
      const assistant = assistantMessageForRun(conversationId, streamedRunId, 'message-progressive');
      const draft: AiTaskDraft = {
        id: 'draft-progressive-meal',
        conversation_id: conversationId,
        message_id: 'message-progressive',
        run_id: streamedRunId,
        draft_type: 'meal_plan',
        payload: {
          draftType: 'meal_plan',
          schemaVersion: 'meal_plan_operation.v1',
          operations: [{ operationId: 'op-progressive-1', action: 'create', payload: { date: '2026-06-10', mealType: 'dinner', title: '番茄炒蛋' } }],
        },
        preview_summary: '2026-06-10 晚餐：番茄炒蛋',
        status: 'pending',
        version: 1,
        schema_version: 'meal_plan_operation.v1',
        validation_errors: [],
        created_at: '2026-05-30T00:00:00Z',
        updated_at: '2026-05-30T00:00:00Z',
      };
      builtDraft = draft;
      builtApproval = {
        ...mealPlanApproval(),
        id: 'approval-progressive-meal',
        message_id: 'message-progressive',
        run_id: streamedRunId,
        draft_id: draft.id,
      };
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        { part: { id: 'draft-part-progressive-meal', type: 'draft', draft } },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'draft-part-progressive-meal' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        3,
        'part.appended',
        {
          part: {
            id: 'approval-part-progressive-meal',
            type: 'approval_request',
            approval: builtApproval,
          },
        },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'approval-part-progressive-meal' },
      ));
      return new Promise<AiChatResponse>((resolve) => {
        resolveStream = resolve;
      });
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '安排三天晚餐');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();
    await vi.waitFor(() => {
      expect(rendered.container.textContent).toContain('确认创建餐食计划');
    });
    await act(async () => {
      resolveStream?.({
        conversation_id: 'conversation-1',
        message: {
          id: 'message-progressive',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '我已生成第一版餐食计划草稿。',
          content_type: 'parts',
          parts: [
            {
              id: 'activity-progressive-final',
              type: 'run_activity',
              activity: {
                id: 'event-progressive-final',
                run_id: streamedRunId,
                type: 'tool',
                internal_code: 'meal_plan.create_draft',
                user_message: '生成「餐食计划草稿」',
                status: 'completed',
                created_at: '2026-05-30T00:00:00Z',
              },
            },
            ...(builtDraft ? [{ id: 'draft-part-progressive-meal', type: 'draft' as const, draft: builtDraft }] : []),
            ...(builtApproval ? [{ id: 'approval-part-progressive-meal', type: 'approval_request' as const, approval: builtApproval }] : []),
            { id: 'part-final-progressive', type: 'text', text: '我已生成第一版餐食计划草稿。' },
          ],
          run_id: streamedRunId,
          status: 'waiting_approval',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        },
        run: {
          id: streamedRunId,
          agent_key: 'meal_plan_agent',
          intent: 'meal_plan',
          status: 'waiting_approval',
          model: 'rules',
          created_at: '2026-05-30T00:00:00Z',
        },
        events: [],
        included: { result_cards: [], drafts: [], approvals: [] },
      });
    });
    await flushAsync();
    expect(rendered.container.querySelectorAll('.ai-desktop-view .ai-message-assistant')).toHaveLength(1);
    expect(rendered.container.textContent).toContain('我已生成第一版餐食计划草稿。');
    expect(rendered.container.textContent).toContain('确认创建餐食计划');
    expect(rendered.container.querySelectorAll('.ai-desktop-view .ai-approval-panel')).toHaveLength(1);
    rendered.unmount();
  });

  it('shows feedback when inventory operation draft creation fails', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([
      {
        id: 'message-inventory',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '',
        content_type: 'parts',
        parts: [
          {
            id: 'part-inventory',
            type: 'result_card',
            card: {
              id: 'card-inventory',
              type: 'inventory_summary',
              title: '临期库存',
              data: {
                queryFocus: 'expiring',
                availableCount: 1,
                expiringCount: 1,
                expiredCount: 0,
                lowStockCount: 0,
                foodStockCount: 0,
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
                    displayStatus: 'expiring',
                    expiryDate: '2026-06-16',
                    suggestedAction: 'dispose',
                  },
                ],
              },
            },
          },
        ],
        run_id: 'run-inventory',
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
    ]));
    vi.spyOn(api, 'createAiInventoryOperationDraft').mockRejectedValue(new Error('库存批次已变化'));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    const disposeButton = Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('button')).find((button) => button.textContent === '丢弃');
    await act(async () => disposeButton?.click());
    await flushAsync();

    expect(rendered.container.textContent).toContain('番茄的丢弃草稿生成失败：库存批次已变化');
    rendered.unmount();
  });

  it('renders streamed assistant text before the final response arrives', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let resolveStream: ((response: AiChatResponse) => void) | null = null;
    let streamedRunId = 'agent_run-client';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      const conversationId = payload.conversation_id ?? 'conversation-1';
      const assistant = assistantMessageForRun(conversationId, streamedRunId, 'message-final');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        { part: { id: 'part-streaming', type: 'text', text: '先推荐番茄鸡蛋面' } },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'part-streaming' },
      ));
      return new Promise<AiChatResponse>((resolve) => {
        resolveStream = resolve;
      });
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '今日吃什么？');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();
    expect(rendered.container.textContent).toContain('先推荐番茄鸡蛋面');
    await act(async () => {
      resolveStream?.({
        conversation_id: 'conversation-1',
        message: {
          id: 'message-final',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '先推荐番茄鸡蛋面',
          content_type: 'parts',
          parts: [{ id: 'part-final', type: 'text', text: '先推荐番茄鸡蛋面' }],
          run_id: streamedRunId,
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        },
        run: {
          id: streamedRunId,
          agent_key: 'meal_plan_agent',
          intent: 'meal_plan',
          status: 'completed',
          model: 'rules',
          created_at: '2026-05-30T00:00:00Z',
        },
        events: [],
        included: { result_cards: [], drafts: [], approvals: [] },
      });
    });
    await flushAsync();
    rendered.unmount();
  });

  it('deduplicates a completed remote reply against a local live stream copy with the same run id', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let streamedRunId = 'agent_run-client';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      const conversationId = payload.conversation_id ?? 'conversation-1';
      const assistant = assistantMessageForRun(conversationId, streamedRunId, 'message-final-race');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        { part: { id: 'part-live-race', type: 'text', text: '建议今晚做番茄鸡蛋面。' } },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'part-live-race' },
      ));
      return new Promise<AiChatResponse>(() => undefined);
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '今晚吃什么？');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    await act(async () => {
      rendered.queryClient.setQueryData<AiConversationSnapshot>(queryKeys.aiMessages('conversation-1'), {
        conversation_id: 'conversation-1',
        snapshot_sequence: 3,
        messages: [
          {
            id: 'message-final-race',
            conversation_id: 'conversation-1',
            role: 'assistant',
            content: '建议今晚做番茄鸡蛋面。',
            content_type: 'parts',
            parts: [{ id: 'part-final-race', type: 'text', text: '建议今晚做番茄鸡蛋面。' }],
            run_id: streamedRunId,
            status: 'completed',
            metadata: {},
            created_at: '2026-05-30T00:00:01Z',
          },
        ],
      });
    });
    await flushAsync();

    const assistantMessages = rendered.container.querySelectorAll('.ai-desktop-view .ai-message-assistant');
    expect(assistantMessages).toHaveLength(1);
    expect((assistantMessages[0] as HTMLElement).textContent).toContain('建议今晚做番茄鸡蛋面。');
    rendered.unmount();
  });

  it('deduplicates a running remote live reply against a local stream copy with the same run id', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let streamedRunId = 'agent_run-client';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      const conversationId = payload.conversation_id ?? 'conversation-1';
      const assistant = assistantMessageForRun(conversationId, streamedRunId, 'message-live-running');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        { part: { id: 'part-live-running', type: 'text', text: '我正在生成食材档案草稿。' } },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'part-live-running' },
      ));
      return new Promise<AiChatResponse>(() => undefined);
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '创建秋葵食材档案');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    await act(async () => {
      rendered.queryClient.setQueryData<AiConversationSnapshot>(queryKeys.aiMessages('conversation-1'), {
        conversation_id: 'conversation-1',
        snapshot_sequence: 3,
        messages: [
          {
            id: 'message-live-running',
            conversation_id: 'conversation-1',
            role: 'assistant',
            content: '我正在生成食材档案草稿。',
            content_type: 'parts',
            parts: [{ id: 'part-live-running', type: 'text', text: '我正在生成食材档案草稿。' }],
            run_id: streamedRunId,
            status: 'running',
            metadata: { liveStreaming: true },
            created_at: '2026-05-30T00:00:01Z',
          },
        ],
      });
    });
    await flushAsync();

    const assistantMessages = rendered.container.querySelectorAll('.ai-desktop-view .ai-message-assistant');
    expect(assistantMessages).toHaveLength(1);
    expect((assistantMessages[0] as HTMLElement).textContent).toContain('我正在生成食材档案草稿。');
    rendered.unmount();
  });

  it('starts streamed assistant text on a new paragraph after progress events', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let resolveStream: ((response: AiChatResponse) => void) | null = null;
    let streamedRunId = 'agent_run-client';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      const conversationId = payload.conversation_id ?? 'conversation-1';
      const assistant = assistantMessageForRun(conversationId, streamedRunId, 'message-final');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        { part: { id: 'part-streaming', type: 'text', text: '我先查一下库存。' } },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'part-streaming' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        3,
        'part.appended',
        {
          part: {
            id: 'activity-progress-tool',
            type: 'run_activity',
            activity: {
              id: 'progress-tool',
              run_id: streamedRunId,
              type: 'tool',
              internal_code: 'inventory.read_available_items',
              user_message: '调用「可用库存」',
              status: 'completed',
              created_at: '2026-05-30T00:00:00Z',
            },
          },
        },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'activity-progress-tool' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        4,
        'part.appended',
        { part: { id: 'part-streaming-after-progress', type: 'text', text: '库存看完了，' } },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'part-streaming-after-progress' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        5,
        'part.delta',
        { delta: '推荐番茄鸡蛋面。' },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'part-streaming-after-progress' },
      ));
      return new Promise<AiChatResponse>((resolve) => {
        resolveStream = resolve;
      });
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '今日吃什么？');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();
    const messageBody = rendered.container.querySelector('.ai-desktop-view .ai-message-assistant .ai-message-body') as HTMLElement;
    const markdownBlocks = Array.from(messageBody.querySelectorAll<HTMLElement>('.ai-message-markdown'));
    const paragraphs = markdownBlocks.flatMap((block) => Array.from(block.querySelectorAll('p')).map((item) => item.textContent));
    expect(paragraphs).toEqual(['我先查一下库存。', '库存看完了，推荐番茄鸡蛋面。']);
    const activity = messageBody.querySelector('.ai-process-block') as HTMLElement;
    expect(markdownBlocks[0]?.compareDocumentPosition(activity) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(activity.compareDocumentPosition(markdownBlocks[1] as HTMLElement) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    await act(async () => {
      resolveStream?.({
        conversation_id: 'conversation-1',
        message: {
          id: 'message-final',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '我先查一下库存。\n\n库存看完了，推荐番茄鸡蛋面。',
          content_type: 'parts',
          parts: [{ id: 'part-final', type: 'text', text: '我先查一下库存。\n\n库存看完了，推荐番茄鸡蛋面。' }],
          run_id: streamedRunId,
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        },
        run: {
          id: streamedRunId,
          agent_key: 'meal_plan_agent',
          intent: 'meal_plan',
          status: 'completed',
          model: 'rules',
          created_at: '2026-05-30T00:00:00Z',
        },
        events: [],
        included: { result_cards: [], drafts: [], approvals: [] },
      });
    });
    await flushAsync();
    rendered.unmount();
  });

  it('keeps streamed text after progress events below the inline activity', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let resolveStream: ((response: AiChatResponse) => void) | null = null;
    let streamedRunId = 'agent_run-client';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      const conversationId = payload.conversation_id ?? 'conversation-1';
      const assistant = assistantMessageForRun(conversationId, streamedRunId, 'message-final-fragment');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        { part: { id: 'part-streaming-fragment', type: 'text', text: '我查' } },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'part-streaming-fragment' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        3,
        'part.appended',
        {
          part: {
            id: 'activity-progress-tool-fragment',
            type: 'run_activity',
            activity: {
              id: 'progress-tool-fragment',
              run_id: streamedRunId,
              type: 'tool',
              internal_code: 'inventory.read_available_items',
              user_message: '调用「可用库存」',
              status: 'completed',
              created_at: '2026-05-30T00:00:00Z',
            },
          },
        },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'activity-progress-tool-fragment' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        4,
        'part.appended',
        { part: { id: 'part-streaming-fragment-after-progress', type: 'text', text: '到当前显示已过期的有 3 项。' } },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'part-streaming-fragment-after-progress' },
      ));
      return new Promise<AiChatResponse>((resolve) => {
        resolveStream = resolve;
      });
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '检查过期库存');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();
    const messageBody = rendered.container.querySelector('.ai-desktop-view .ai-message-assistant .ai-message-body') as HTMLElement;
    const markdownBlocks = Array.from(messageBody.querySelectorAll<HTMLElement>('.ai-message-markdown'));
    const paragraphs = markdownBlocks.flatMap((block) => Array.from(block.querySelectorAll('p')).map((item) => item.textContent));
    expect(paragraphs).toEqual(['我查', '到当前显示已过期的有 3 项。']);
    const activity = messageBody.querySelector('.ai-process-block') as HTMLElement;
    expect(markdownBlocks[0]?.compareDocumentPosition(activity) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(activity.compareDocumentPosition(markdownBlocks[1] as HTMLElement) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    await act(async () => {
      resolveStream?.({
        conversation_id: 'conversation-1',
        message: {
          id: 'message-final-fragment',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '我查到当前显示已过期的有 3 项。',
          content_type: 'parts',
          parts: [{ id: 'part-final-fragment', type: 'text', text: '我查到当前显示已过期的有 3 项。' }],
          run_id: streamedRunId,
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        },
        run: {
          id: streamedRunId,
          agent_key: 'inventory_analysis_agent',
          intent: 'inventory_analysis',
          status: 'completed',
          model: 'rules',
          created_at: '2026-05-30T00:00:00Z',
        },
        events: [],
        included: { result_cards: [], drafts: [], approvals: [] },
      });
    });
    await flushAsync();
    rendered.unmount();
  });

  it('keeps canonical streaming part order when a lagging remote snapshot arrives with a lower sequence', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let streamedRunId = 'agent_run-client';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      const conversationId = payload.conversation_id ?? 'conversation-1';
      const assistant = assistantMessageForRun(conversationId, streamedRunId, 'message-live-order');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        { part: { id: 'part-live-order-text', type: 'text', text: '我先把“白切鸡”整理成菜谱草稿。' } },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'part-live-order-text' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        3,
        'part.appended',
        {
          part: {
            id: 'activity-script-running-new',
            type: 'run_activity',
            activity: {
              id: 'script-running-new',
              run_id: streamedRunId,
              type: 'script',
              internal_code: 'script.lint_recipe_draft',
              user_message: '调用脚本「lint_recipe_draft」',
              status: 'running',
              created_at: '2026-05-30T00:00:02Z',
            },
          },
        },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'activity-script-running-new' },
      ));
      return new Promise<AiChatResponse>(() => undefined);
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '生成白切鸡菜谱');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    await act(async () => {
      rendered.queryClient.setQueryData<AiConversationSnapshot>(queryKeys.aiMessages('conversation-1'), {
        conversation_id: 'conversation-1',
        snapshot_sequence: 1,
        messages: [
          {
            id: 'message-remote-live-order',
            conversation_id: 'conversation-1',
            role: 'assistant',
            content: '我先把“白切鸡”整理成菜谱草稿。',
            content_type: 'parts',
            parts: [
              {
                id: 'activity-script-completed-old',
                type: 'run_activity',
                activity: {
                  id: 'script-running-new',
                  run_id: streamedRunId,
                  type: 'script',
                  internal_code: 'script.lint_recipe_draft',
                  user_message: '脚本「lint_recipe_draft」执行完成',
                  status: 'completed',
                  created_at: '2026-05-30T00:00:03Z',
                },
              },
              { id: 'part-remote-live-order-text', type: 'text', text: '我先把“白切鸡”整理成菜谱草稿。' },
            ],
            run_id: streamedRunId,
            status: 'running',
            metadata: { liveStreaming: true },
            created_at: '2026-05-30T00:00:01Z',
          },
        ],
      });
    });
    await flushAsync();

    const messageBody = rendered.container.querySelector('.ai-desktop-view .ai-message-assistant .ai-message-body') as HTMLElement;
    const textBlock = Array.from(messageBody.querySelectorAll<HTMLElement>('.ai-message-markdown'))
      .find((block) => block.textContent?.includes('我先把“白切鸡”整理成菜谱草稿')) as HTMLElement;
    const scriptActivities = Array.from(messageBody.querySelectorAll<HTMLElement>('.ai-process-block'))
      .filter((activity) => activity.textContent?.includes('自动处理'));
    expect(scriptActivities).toHaveLength(1);
    expect(textBlock.compareDocumentPosition(scriptActivities[0] as HTMLElement) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    rendered.unmount();
  });

  async function sendInConversation(
    rendered: Awaited<ReturnType<typeof renderWithQuery>>,
    conversationId: string,
    message: string,
  ) {
    const historyButton = Array.from(
      rendered.container.querySelectorAll<HTMLButtonElement>('.ai-desktop-view .ai-conversation-main'),
    ).find((button) => button.closest('.ai-conversation-item')?.getAttribute('data-conversation-id') === conversationId);
    await act(async () => historyButton?.click());
    const textarea = rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea.text-input');
    if (!textarea) throw new Error(`missing composer for ${conversationId}`);
    changeInput(textarea, message);
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('.ai-desktop-view form.ai-composer')
        ?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();
  }

  function concurrentResponse(conversationId: string, text: string): AiChatResponse {
    return {
      conversation_id: conversationId,
      message: {
        id: `message-${conversationId}`,
        conversation_id: conversationId,
        role: 'assistant',
        content: text,
        content_type: 'parts',
        parts: [{ id: `part-${conversationId}`, type: 'text', text }],
        run_id: `run-${conversationId}`,
        status: 'completed',
        metadata: {},
        created_at: '2026-07-11T12:00:00Z',
      },
      run: {
        id: `run-${conversationId}`,
        agent_key: 'workspace_orchestrator',
        intent: 'general_chat',
        status: 'completed',
        model: 'fake-model',
        created_at: '2026-07-11T12:00:00Z',
      },
      events: [],
      included: { result_cards: [], drafts: [], approvals: [] },
    };
  }

  async function resolveConversationStream(
    pending: Map<string, (response: AiChatResponse) => void>,
    conversationId: string,
    text: string,
  ) {
    await act(async () => pending.get(conversationId)?.(concurrentResponse(conversationId, text)));
    await flushAsync();
  }

  it('sends and completes two different conversations concurrently', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    const pending = new Map<string, (response: AiChatResponse) => void>();
    vi.spyOn(api, 'streamChatAi').mockImplementation((payload) => new Promise((resolve) => {
      pending.set(payload.conversation_id as string, resolve);
    }));
    const rendered = await renderWithQuery(
      <AiWorkspace
        conversations={[conversation({ id: 'conversation-a' }), conversation({ id: 'conversation-b' })]}
        isLoading={false}
      />,
    );
    await sendInConversation(rendered, 'conversation-a', '问题 A');
    await sendInConversation(rendered, 'conversation-b', '问题 B');
    expect(api.streamChatAi).toHaveBeenCalledTimes(2);
    expect(rendered.container.querySelectorAll('.ai-conversation-item.is-running')).toHaveLength(2);
    await resolveConversationStream(pending, 'conversation-b', '回答 B');
    expect(rendered.container.querySelectorAll('.ai-conversation-item.is-running')).toHaveLength(1);
    await resolveConversationStream(pending, 'conversation-a', '回答 A');
    expect(rendered.container.querySelectorAll('.ai-conversation-item.is-running')).toHaveLength(0);
    rendered.unmount();
  });

  it('keeps cancellation state isolated between two conversations', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    const signals = new Map<string, AbortSignal>();
    const pending = new Map<string, (response: AiChatResponse) => void>();
    vi.spyOn(api, 'streamChatAi').mockImplementation((payload, handlers) => new Promise((resolve, reject) => {
      const conversationId = payload.conversation_id as string;
      if (handlers?.signal) {
        signals.set(conversationId, handlers.signal);
        handlers.signal.addEventListener('abort', () => {
          reject(new Error('BodyStreamBuffer was aborted'));
        });
      }
      pending.set(conversationId, resolve);
    }));
    vi.spyOn(aiApi, 'cancelAiRun').mockResolvedValue({
      outcome: 'cancelled',
      request: {
        run_id: 'run-cancelled',
        status: 'applied',
        requested_at: '2026-05-30T00:00:00Z',
      },
      run: {
        id: 'run-cancelled',
        agent_key: 'workspace_orchestrator',
        intent: 'workspace_orchestrator',
        status: 'cancelled',
        model: 'fake',
        created_at: '2026-05-30T00:00:00Z',
      },
      events: [],
    });

    const rendered = await renderWithQuery(
      <AiWorkspace
        conversations={[conversation({ id: 'conversation-a' }), conversation({ id: 'conversation-b' })]}
        isLoading={false}
      />,
    );
    await sendInConversation(rendered, 'conversation-a', '问题 A');
    await sendInConversation(rendered, 'conversation-b', '问题 B');
    expect(api.streamChatAi).toHaveBeenCalledTimes(2);
    expect(rendered.container.querySelectorAll('.ai-conversation-item.is-running')).toHaveLength(2);

    await act(async () => {
      const historyButton = Array.from(
        rendered.container.querySelectorAll<HTMLButtonElement>('.ai-desktop-view .ai-conversation-main'),
      ).find((button) => button.closest('.ai-conversation-item')?.getAttribute('data-conversation-id') === 'conversation-a');
      historyButton?.click();
    });
    await flushAsync();
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-send-button')?.click();
    });
    await flushAsync();

    expect(signals.get('conversation-a')?.aborted).toBe(true);
    expect(signals.get('conversation-b')?.aborted).toBe(false);
    expect(rendered.container.querySelectorAll('.ai-conversation-item.is-running')).toHaveLength(1);

    await resolveConversationStream(pending, 'conversation-b', '回答 B');
    expect(rendered.container.querySelectorAll('.ai-conversation-item.is-running')).toHaveLength(0);
    rendered.unmount();
  });

  it('does not treat another conversation\'s submitting approval as active while streaming', async () => {
    const pendingB = approval({
      id: 'approval-b',
      conversation_id: 'conversation-b',
      message_id: 'message-b-approval',
      run_id: 'run-b-approval',
      title: '确认创建菜谱 B',
    });
    vi.spyOn(api, 'getAiMessages').mockImplementation(async (conversationId) => {
      if (conversationId === 'conversation-b') {
        return messagesSnapshot([
          {
            id: 'message-b-approval',
            conversation_id: 'conversation-b',
            role: 'assistant',
            content: '菜谱草稿 B 已生成，请确认。',
            content_type: 'parts',
            parts: [
              { id: 'text-b', type: 'text', text: '菜谱草稿 B 已生成，请确认。' },
              { id: 'approval-part-b', type: 'approval_request', approval: pendingB },
            ],
            run_id: 'run-b-approval',
            status: 'waiting_approval',
            metadata: {},
            created_at: '2026-07-11T12:00:00Z',
          },
        ], conversationId);
      }
      return messagesSnapshot([], conversationId);
    });
    vi.spyOn(api, 'streamChatAi').mockImplementation(() => new Promise(() => undefined));
    vi.spyOn(api, 'streamAiApprovalDecision').mockImplementation(() => new Promise(() => undefined));

    const rendered = await renderWithQuery(
      <AiWorkspace
        conversations={[
          conversation({ id: 'conversation-a', title: '会话 A', prompt: '会话 A' }),
          conversation({
            id: 'conversation-b',
            title: '会话 B',
            prompt: '会话 B',
            last_run_status: 'waiting_approval',
          }),
        ]}
        isLoading={false}
      />,
    );
    await flushAsync();

    // Start submitting B's approval.
    await act(async () => {
      const historyButton = Array.from(
        rendered.container.querySelectorAll<HTMLButtonElement>('.ai-desktop-view .ai-conversation-main'),
      ).find((button) => button.closest('.ai-conversation-item')?.getAttribute('data-conversation-id') === 'conversation-b');
      historyButton?.click();
    });
    await flushAsync();
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(api.streamAiApprovalDecision).toHaveBeenCalled();
    const submitStatus = '正在提交确认结果，AI 会接着处理当前任务。';
    expect(rendered.container.textContent).not.toContain(submitStatus);
    expect(
      Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-composer textarea'))
        .every((textarea) => textarea.placeholder === submitStatus),
    ).toBe(true);

    // Switch to A and start a stream. A must not inherit B's submitting approval UI.
    await sendInConversation(rendered, 'conversation-a', '问题 A');
    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    expect(desktopView.textContent).not.toContain('正在提交确认结果，AI 会接着处理当前任务。');
    expect(desktopView.querySelector<HTMLButtonElement>('.ai-send-button')?.getAttribute('aria-label')).toBe('中止生成');
    rendered.unmount();
  });

  it('marks the local assistant failed when startChat rejects with a non-abort error', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    vi.spyOn(api, 'streamChatAi').mockRejectedValue(new Error('AI 服务暂时不可用，请稍后重试。'));

    const rendered = await renderWithQuery(
      <AiWorkspace conversations={[conversation({ id: 'conversation-a' })]} isLoading={false} />,
    );
    await sendInConversation(rendered, 'conversation-a', '问题 A');
    await flushAsync();

    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    expect(desktopView.textContent).toContain('AI 处理失败：AI 服务暂时不可用，请稍后重试。');
    expect(desktopView.querySelectorAll('.ai-conversation-item.is-running')).toHaveLength(0);
    expect(desktopView.querySelector<HTMLButtonElement>('.ai-send-button')?.getAttribute('aria-label')).toBe('发送消息');
    rendered.unmount();
  });

  it('clears only an unpublished shared conversation after a 404', async () => {
    const shared = conversation({ id: 'shared', visibility: 'family', is_owner: false, owner_display_name: '家人' });
    const mine = conversation({ id: 'mine', visibility: 'private', is_owner: true });
    vi.spyOn(api, 'getAiMessages').mockImplementation(async (conversationId) => {
      if (conversationId === 'shared') {
        throw new ApiError({ status: 404, detail: '会话不存在', path: `/api/ai/conversations/${conversationId}/messages`, payload: {} });
      }
      return messagesSnapshot([], conversationId);
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[shared, mine]} isLoading={false} />);
    await flushAsync();
    expect(rendered.container.textContent).toContain('该会话不存在或无权访问');
    expect(rendered.container.querySelector('.ai-conversation-item.active')?.textContent).toContain('帮我生成菜谱');
    expect(rendered.queryClient.getQueryData(queryKeys.aiMessages('shared'))).toBeUndefined();
    rendered.unmount();
  });

  it('aborts an in-flight stream when conversation access is revoked via 404', async () => {
    const shared = conversation({
      id: 'shared',
      visibility: 'family',
      is_owner: false,
      owner_display_name: '家人',
      title: '共享会话',
      prompt: '共享会话',
    });
    const mine = conversation({ id: 'mine', visibility: 'private', is_owner: true });
    let sharedMessageCalls = 0;
    let streamSignal: AbortSignal | undefined;
    vi.spyOn(api, 'getAiMessages').mockImplementation(async (conversationId) => {
      if (conversationId === 'shared') {
        sharedMessageCalls += 1;
        if (sharedMessageCalls > 1) {
          throw new ApiError({
            status: 404,
            detail: '会话不存在',
            path: `/api/ai/conversations/${conversationId}/messages`,
            payload: {},
          });
        }
      }
      return messagesSnapshot([], conversationId);
    });
    vi.spyOn(api, 'streamChatAi').mockImplementation((_payload, handlers) => new Promise((_resolve, reject) => {
      streamSignal = handlers?.signal;
      handlers?.signal?.addEventListener('abort', () => {
        reject(new Error('BodyStreamBuffer was aborted'));
      });
    }));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[shared, mine]} isLoading={false} />);
    await flushAsync();
    await sendInConversation(rendered, 'shared', '继续处理共享会话');
    expect(streamSignal).toBeDefined();
    expect(streamSignal?.aborted).toBe(false);

    await act(async () => {
      await rendered.queryClient.invalidateQueries({ queryKey: queryKeys.aiMessages('shared') });
    });
    await flushAsync();

    expect(streamSignal?.aborted).toBe(true);
    expect(rendered.container.textContent).toContain('该会话不存在或无权访问');
    expect(rendered.queryClient.getQueryData(queryKeys.aiMessages('shared'))).toBeUndefined();
    rendered.unmount();
  });

  it('attaches Live-Tail SSE from snapshot_sequence for an active running conversation', async () => {
    const runningConversation: AiConversation = {
      ...conversation(),
      id: 'conv-live-tail',
      last_run_status: 'running',
      context: { activeRunId: 'run-live-tail' },
    };
    vi.spyOn(api, 'getAiMessages').mockResolvedValue({
      conversation_id: 'conv-live-tail',
      snapshot_sequence: 3,
      messages: [
        {
          id: 'msg-user-1',
          conversation_id: 'conv-live-tail',
          role: 'user',
          content: '帮我安排晚餐',
          content_type: 'text',
          parts: [{ id: 'u-1', type: 'text', text: '帮我安排晚餐' }],
          status: 'completed',
          metadata: {},
          timeline_position: 1,
          snapshot_sequence: 1,
          created_at: '2026-05-30T00:00:00Z',
        },
        {
          id: 'msg-assistant-1',
          conversation_id: 'conv-live-tail',
          role: 'assistant',
          content: '我先看看',
          content_type: 'parts',
          parts: [{ id: 'text-1', type: 'text', text: '我先看看' }],
          run_id: 'run-live-tail',
          status: 'running',
          metadata: {},
          timeline_position: 2,
          snapshot_sequence: 3,
          created_at: '2026-05-30T00:00:01Z',
        },
      ],
    });
    const tailSpy = vi.spyOn(api, 'streamAiConversationEvents').mockImplementation(async (_conversationId, options) => {
      options?.onOpen?.();
      options?.onTimelineEvent?.({
        event_id: 'evt-4',
        conversation_id: 'conv-live-tail',
        run_id: 'run-live-tail',
        message_id: 'msg-assistant-1',
        sequence: 4,
        event_type: 'part.delta',
        operation: 'delta',
        part_id: 'text-1',
        payload: { delta: '冰箱里的番茄和鸡蛋。' },
        is_terminal: false,
      });
      options?.onTimelineEvent?.({
        event_id: 'evt-5',
        conversation_id: 'conv-live-tail',
        run_id: 'run-live-tail',
        message_id: 'msg-assistant-1',
        sequence: 5,
        event_type: 'run.terminal',
        operation: 'terminal',
        payload: { status: 'completed' },
        is_terminal: true,
      });
      return {
        receivedCount: 2,
        lastSequence: 5,
        lastEventId: 'evt-5',
        receivedTerminal: true,
      };
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[runningConversation]} isLoading={false} />);
    await flushAsync();
    await flushAsync();

    expect(tailSpy).toHaveBeenCalledWith(
      'conv-live-tail',
      expect.objectContaining({ afterSequence: 3, follow: true }),
    );
    expect(rendered.container.textContent).toContain('我先看看冰箱里的番茄和鸡蛋。');
    rendered.unmount();
  });

  it('hands off a mid-stream POST disconnect to Live-Tail SSE without marking failed or restoring draft', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue({
      conversation_id: 'conv-handoff',
      snapshot_sequence: 0,
      messages: [],
    });
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      const runId = payload.client_run_id ?? 'run-handoff';
      handlers?.onTimelineEvent?.({
        event_id: 'evt-1',
        conversation_id: 'conv-handoff',
        run_id: runId,
        message_id: 'msg-user-handoff',
        sequence: 1,
        event_type: 'message.created',
        operation: 'create',
        payload: {
          message: {
            id: 'msg-user-handoff',
            conversation_id: 'conv-handoff',
            role: 'user',
            content: '今晚想吃点清淡的',
            content_type: 'text',
            parts: [{ id: 'p-u', type: 'text', text: '今晚想吃点清淡的' }],
            status: 'completed',
            metadata: {},
            client_message_id: payload.client_message_id,
            timeline_position: 1,
            created_at: '2026-05-30T00:00:00Z',
          },
        },
        is_terminal: false,
      });
      handlers?.onTimelineEvent?.({
        event_id: 'evt-2',
        conversation_id: 'conv-handoff',
        run_id: runId,
        message_id: 'msg-assistant-handoff',
        sequence: 2,
        event_type: 'message.created',
        operation: 'create',
        payload: {
          message: {
            id: 'msg-assistant-handoff',
            conversation_id: 'conv-handoff',
            role: 'assistant',
            content: '',
            content_type: 'parts',
            parts: [],
            run_id: runId,
            status: 'running',
            metadata: {},
            timeline_position: 2,
            created_at: '2026-05-30T00:00:01Z',
          },
        },
        is_terminal: false,
      });
      handlers?.onTimelineEvent?.({
        event_id: 'evt-3',
        conversation_id: 'conv-handoff',
        run_id: runId,
        message_id: 'msg-assistant-handoff',
        sequence: 3,
        event_type: 'part.appended',
        operation: 'append',
        part_id: 'text-handoff',
        payload: {
          part: { id: 'text-handoff', type: 'text', text: '可以做一份' },
        },
        is_terminal: false,
      });
      throw new TypeError('network connection lost');
    });

    const tailSpy = vi.spyOn(api, 'streamAiConversationEvents').mockImplementation(async (_conversationId, options) => {
      options?.onOpen?.();
      options?.onTimelineEvent?.({
        event_id: 'evt-4',
        conversation_id: 'conv-handoff',
        run_id: 'run-handoff',
        message_id: 'msg-assistant-handoff',
        sequence: 4,
        event_type: 'part.delta',
        operation: 'delta',
        part_id: 'text-handoff',
        payload: { delta: '冬瓜虾仁汤。' },
        is_terminal: false,
      });
      options?.onTimelineEvent?.({
        event_id: 'evt-5',
        conversation_id: 'conv-handoff',
        run_id: 'run-handoff',
        message_id: 'msg-assistant-handoff',
        sequence: 5,
        event_type: 'run.terminal',
        operation: 'terminal',
        payload: { status: 'completed' },
        is_terminal: true,
      });
      return {
        receivedCount: 2,
        lastSequence: 5,
        lastEventId: 'evt-5',
        receivedTerminal: true,
      };
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[]} isLoading={false} />);
    await flushAsync();

    const textarea = rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea.text-input') as HTMLTextAreaElement;
    changeInput(textarea, '今晚想吃点清淡的');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('.ai-desktop-view form.ai-composer')
        ?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();
    await flushAsync();

    expect(tailSpy).toHaveBeenCalledWith(
      'conv-handoff',
      expect.objectContaining({
        afterSequence: 3,
        lastEventId: 'evt-3',
        follow: true,
      }),
    );
    expect(rendered.container.textContent).toContain('可以做一份冬瓜虾仁汤。');
    expect(rendered.container.textContent).not.toContain('消息发送失败');
    expect(rendered.container.textContent).not.toContain('AI 处理失败');
    expect(textarea.value).toBe('');
    rendered.unmount();
  });

  it('clears busy state and refreshes caches when Live-Tail pauses at waiting_approval and settles cleanly', async () => {
    const runningConversation: AiConversation = {
      ...conversation(),
      id: 'conv-wait-pause',
      last_run_status: 'running',
      context: { activeRunId: 'run-wait-pause' },
    };
    const getMessagesSpy = vi.spyOn(api, 'getAiMessages').mockResolvedValue({
      conversation_id: 'conv-wait-pause',
      snapshot_sequence: 2,
      messages: [
        {
          id: 'msg-assistant-wait',
          conversation_id: 'conv-wait-pause',
          role: 'assistant',
          content: '我准备好了草稿',
          content_type: 'parts',
          parts: [{ id: 'text-wait', type: 'text', text: '我准备好了草稿' }],
          run_id: 'run-wait-pause',
          status: 'running',
          metadata: {},
          timeline_position: 2,
          snapshot_sequence: 2,
          created_at: '2026-05-30T00:00:01Z',
        },
      ],
    });
    vi.spyOn(api, 'streamAiConversationEvents').mockImplementation(async (_conversationId, options) => {
      options?.onOpen?.();
      options?.onTimelineEvent?.({
        event_id: 'evt-3',
        conversation_id: 'conv-wait-pause',
        run_id: 'run-wait-pause',
        message_id: 'msg-assistant-wait',
        sequence: 3,
        event_type: 'message.status',
        operation: 'status',
        payload: { status: 'waiting_approval' },
        is_terminal: false,
      });
      return {
        receivedCount: 1,
        lastSequence: 3,
        lastEventId: 'evt-3',
        receivedTerminal: false,
      };
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[runningConversation]} isLoading={false} />);
    await flushAsync();
    await flushAsync();

    // Settled Live-Tail refreshes the canonical messages snapshot cache.
    expect(getMessagesSpy.mock.calls.length).toBeGreaterThanOrEqual(2);

    // Rerender with updated conversation status from aiConversations refresh: send button must not remain stuck on abort.
    const waitingConversation: AiConversation = {
      ...runningConversation,
      last_run_status: 'waiting_approval',
    };
    await act(async () => {
      rendered.rerender(<AiWorkspace conversations={[waitingConversation]} isLoading={false} />);
    });
    await flushAsync();
    expect(rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-send-button')?.getAttribute('aria-label')).not.toBe('中止生成');
    rendered.unmount();
  });

  it('refreshes messages when another device transitions a waiting conversation directly to completed', async () => {
    const waitingConversation: AiConversation = {
      ...conversation(),
      id: 'conv-cross-device',
      last_run_status: 'waiting_approval',
      last_message_at: '2026-05-30T00:01:00Z',
    };
    const getMessagesSpy = vi.spyOn(api, 'getAiMessages').mockResolvedValue({
      conversation_id: 'conv-cross-device',
      snapshot_sequence: 4,
      messages: [],
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[waitingConversation]} isLoading={false} />);
    await flushAsync();
    const initialMessageCalls = getMessagesSpy.mock.calls.length;

    const completedConversation: AiConversation = {
      ...waitingConversation,
      last_run_status: 'completed',
      last_message_at: '2026-05-30T00:02:00Z',
    };
    await act(async () => {
      rendered.rerender(<AiWorkspace conversations={[completedConversation]} isLoading={false} />);
    });
    await flushAsync();

    expect(getMessagesSpy.mock.calls.length).toBeGreaterThan(initialMessageCalls);
    rendered.unmount();
  });

  it('keeps a newly-created pending conversation visible in history after user message.created deduplicates optimistic input', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      const runId = payload.client_run_id ?? 'run-new-sidebar';
      const userMsg: AiMessage = {
        id: 'server-user-sidebar',
        conversation_id: 'conv-server-sidebar',
        role: 'user',
        content: '帮我安排周末菜谱',
        content_type: 'text',
        parts: [{ id: 'u-p', type: 'text', text: '帮我安排周末菜谱' }],
        status: 'completed',
        metadata: {},
        client_message_id: payload.client_message_id,
        created_at: '2026-05-30T00:00:00Z',
        timeline_position: 1,
      };
      const assistant = assistantMessageForRun('conv-server-sidebar', runId, 'server-asst-sidebar', { timeline_position: 2 });
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: userMsg },
        { conversation_id: 'conv-server-sidebar', run_id: null, message_id: userMsg.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'message.created',
        { message: assistant },
        { conversation_id: 'conv-server-sidebar', run_id: runId, message_id: assistant.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        3,
        'part.appended',
        { part: { id: 'p-1', type: 'text', text: '好的，我先看看库存。' } },
        { conversation_id: 'conv-server-sidebar', run_id: runId, message_id: assistant.id, part_id: 'p-1' },
      ));
      return new Promise<AiChatResponse>(() => undefined);
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '帮我安排周末菜谱');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    const historyItems = Array.from(desktopView.querySelectorAll('.ai-conversation-item'));
    expect(historyItems).toHaveLength(1);
    expect(historyItems[0]?.textContent).toContain('帮我安排周末菜谱');
    expect(desktopView.textContent).toContain('好的，我先看看库存。');
    rendered.unmount();
  });

  it('cancels a newly-created pending conversation cleanly and migrates it to the real conversation scope', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let streamedRunId = '';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? 'run-new-cancel';
      const assistant = assistantMessageForRun('conv-new-cancel', streamedRunId, 'msg-asst-cancel');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { conversation_id: 'conv-new-cancel', run_id: streamedRunId, message_id: assistant.id },
      ));
      return new Promise<AiChatResponse>((_resolve, reject) => {
        handlers?.signal?.addEventListener('abort', () => {
          reject(new Error('BodyStreamBuffer was aborted'));
        });
      });
    });
    vi.spyOn(aiApi, 'cancelAiRun').mockImplementation(async (runId) => ({
      outcome: 'cancelled',
      request: { run_id: runId, status: 'applied', requested_at: '2026-05-30T00:00:01Z' },
      run: {
        id: runId,
        agent_key: 'workspace_orchestrator',
        intent: 'general_chat',
        status: 'cancelled',
        model: 'fake',
        created_at: '2026-05-30T00:00:00Z',
      },
      events: [{
        id: 'evt-cancel-new',
        run_id: runId,
        type: 'cancel',
        internal_code: 'user_cancel',
        user_message: '已取消这次任务',
        status: 'cancelled',
        created_at: '2026-05-30T00:00:01Z',
      }],
    }));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '取消测试');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-send-button')?.click();
    });
    await flushAsync();

    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    expect(desktopView.textContent).toContain('已取消这次任务');
    expect(desktopView.querySelector<HTMLButtonElement>('.ai-send-button')?.getAttribute('aria-label')).toBe('发送消息');
    expect(desktopView.textContent).not.toContain('消息发送失败');
    rendered.unmount();
  });
});
