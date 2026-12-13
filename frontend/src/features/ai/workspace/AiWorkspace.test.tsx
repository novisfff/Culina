import React, { act } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { aiApi } from '../../../api/aiApi';
import { api, ApiError } from '../../../api/client';
import { queryKeys, scopeFamilyQueryKey } from '../../../api/queryKeys';
import type { AiChatResponse, AiConversation, AiMessage, AiResultCard, AiRunCancellationResponse, AiRunEvent, AiTimelineEvent } from '../../../api/types';
import { cleanupTestDomAndMocks, flushAsync, renderWithQuery, waitForAsync } from '../../../test/renderWithQuery';
import { AiWorkspace } from './AiWorkspace';
import { approval, conversation, qualityMetrics, messagesSnapshot } from './aiWorkspaceTestFixtures';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function changeInput(input: HTMLInputElement | HTMLTextAreaElement, value: string) {
  act(() => {
    const prototype = input instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const valueSetter = Object.getOwnPropertyDescriptor(prototype, 'value')?.set;
    valueSetter?.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

function countText(value: string, target: string) {
  return value.split(target).length - 1;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function cancellationResponse(
  runId: string,
  outcome: AiRunCancellationResponse['outcome'],
): AiRunCancellationResponse {
  const cancelled = outcome !== 'cancel_requested';
  return {
    outcome,
    request: {
      run_id: runId,
      status: cancelled ? 'applied' : 'requested',
      requested_at: '2026-07-23T00:00:00Z',
      resolved_at: cancelled ? '2026-07-23T00:00:01Z' : null,
    },
    run: {
      id: runId,
      agent_key: 'workspace_orchestrator',
      intent: 'general_chat',
      status: cancelled ? 'cancelled' : 'cancelling',
      model: 'fake-model',
      created_at: '2026-07-23T00:00:00Z',
    },
    events: cancelled
      ? [{
        id: `cancel-event-${runId}`,
        run_id: runId,
        type: 'cancel',
        internal_code: 'user_cancel',
        user_message: '已取消这次任务',
        status: 'cancelled',
        created_at: '2026-07-23T00:00:01Z',
      }]
      : [],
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

async function renderActiveWorkspaceStream() {
  vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
  let streamSignal: AbortSignal | undefined;
  let runId = '';
  vi.spyOn(api, 'streamChatAi').mockImplementation((payload, handlers) => {
    runId = payload.client_run_id ?? '';
    streamSignal = handlers?.signal;
    return new Promise<AiChatResponse>((_resolve, reject) => {
      handlers?.signal?.addEventListener('abort', () => {
        reject(new DOMException('The operation was aborted', 'AbortError'));
      });
    });
  });
  const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
  await flushAsync();
  changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '安排三天晚餐');
  await act(async () => {
    rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
  });
  await flushAsync();
  return {
    rendered,
    get runId() { return runId; },
    get streamSignal() { return streamSignal; },
  };
}

afterEach(() => {
  cleanupTestDomAndMocks();
  window.localStorage.clear();
  setViewportWidth(1024);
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

function setViewportWidth(width: number) {
  Object.defineProperty(window, 'innerWidth', {
    configurable: true,
    writable: true,
    value: width,
  });
}

async function advanceTimers(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

describe('AiWorkspace pending approval restore', () => {
  it('defaults to collapsed history on iPad width even when desktop preference is expanded', async () => {
    setViewportWidth(1180);
    window.localStorage.setItem('ai_sidebar_collapsed', 'false');
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();

    expect(rendered.container.querySelector('.ai-workspace-shell')?.classList.contains('is-collapsed')).toBe(true);
    expect(rendered.container.querySelector('.ai-sidebar-trigger-btn')).not.toBeNull();
    rendered.unmount();
  });

  it('keeps desktop history expanded when the saved desktop preference is expanded', async () => {
    setViewportWidth(1440);
    window.localStorage.setItem('ai_sidebar_collapsed', 'false');
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();

    expect(rendered.container.querySelector('.ai-workspace-shell')?.classList.contains('is-collapsed')).toBe(false);
    expect(rendered.container.querySelector('.ai-side-panel')).not.toBeNull();
    rendered.unmount();
  });

  it('operates tablet history sidebar as an accessible overlay drawer with focus management, Escape, backdrop, and selection close', async () => {
    setViewportWidth(768);
    window.localStorage.setItem('ai_sidebar_collapsed', 'false');
    const originalMatchMedia = window.matchMedia;
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      writable: true,
      value: (query: string) => ({
        matches: query.includes('768px') && query.includes('1023px'),
        media: query,
        onchange: null,
        addEventListener: () => {},
        removeEventListener: () => {},
        addListener: () => {},
        removeListener: () => {},
        dispatchEvent: () => false,
      }),
    });
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));

    const conv1 = conversation({ id: 'conversation-1', title: '今晚吃什么' });
    const conv2 = conversation({ id: 'conversation-2', title: '周末采购清单' });

    try {
      const rendered = await renderWithQuery(<AiWorkspace conversations={[conv1, conv2]} isLoading={false} />);
      await flushAsync();

      const shell = rendered.container.querySelector('.ai-workspace-shell');
      const mainPanel = rendered.container.querySelector<HTMLElement>('.ai-main-panel');
      const sidePanel = rendered.container.querySelector<HTMLElement>('.ai-side-panel');
      expect(shell?.classList.contains('is-collapsed')).toBe(true);
      expect(rendered.container.querySelector('.ai-tablet-sidebar-backdrop')).toBeNull();
      expect(sidePanel?.getAttribute('role')).toBeNull();

      // Open drawer via trigger button -> dialog semantics, focus inside drawer, main panel inert/hidden, backdrop visible.
      const trigger = rendered.container.querySelector<HTMLButtonElement>('.ai-sidebar-trigger-btn');
      expect(trigger).not.toBeNull();
      await act(async () => {
        trigger?.click();
      });
      await flushAsync();

      expect(shell?.classList.contains('is-collapsed')).toBe(false);
      expect(sidePanel?.getAttribute('role')).toBe('dialog');
      expect(sidePanel?.getAttribute('aria-modal')).toBe('true');
      expect(mainPanel?.getAttribute('aria-hidden')).toBe('true');
      expect((mainPanel as HTMLElement & { inert?: boolean })?.inert).toBe(true);
      expect(rendered.container.querySelector('.ai-tablet-sidebar-backdrop')).not.toBeNull();
      expect(sidePanel?.contains(document.activeElement)).toBe(true);

      // Escape closes drawer and restores focus to trigger button.
      await act(async () => {
        window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      });
      await flushAsync();

      expect(shell?.classList.contains('is-collapsed')).toBe(true);
      expect(mainPanel?.getAttribute('aria-hidden')).toBeNull();
      expect((mainPanel as HTMLElement & { inert?: boolean })?.inert).toBe(false);
      expect(document.activeElement).toBe(rendered.container.querySelector('.ai-sidebar-trigger-btn'));

      // Reopen and close via backdrop click.
      await act(async () => {
        rendered.container.querySelector<HTMLButtonElement>('.ai-sidebar-trigger-btn')?.click();
      });
      await flushAsync();
      expect(shell?.classList.contains('is-collapsed')).toBe(false);
      await act(async () => {
        rendered.container.querySelector<HTMLElement>('.ai-tablet-sidebar-backdrop')?.click();
      });
      await flushAsync();
      expect(shell?.classList.contains('is-collapsed')).toBe(true);
      expect(document.activeElement).toBe(rendered.container.querySelector('.ai-sidebar-trigger-btn'));

      // Reopen and select another conversation -> auto-closes tablet drawer.
      await act(async () => {
        rendered.container.querySelector<HTMLButtonElement>('.ai-sidebar-trigger-btn')?.click();
      });
      await flushAsync();
      const secondConvButton = Array.from(
        rendered.container.querySelectorAll<HTMLButtonElement>('.ai-conversation-main'),
      ).find((button) => button.textContent?.includes('周末采购清单'));
      expect(secondConvButton).not.toBeNull();
      await act(async () => {
        secondConvButton?.click();
      });
      await flushAsync();
      expect(shell?.classList.contains('is-collapsed')).toBe(true);

      rendered.unmount();
    } finally {
      Object.defineProperty(window, 'matchMedia', {
        configurable: true,
        writable: true,
        value: originalMatchMedia,
      });
    }
  });

  it('unlocks an embedded pending approval when the restored message is still marked running', async () => {
    await act(async () => {
      await import('../entries/AiApprovalEntry');
    });
    const pending = approval({
      message_id: 'message-background-approval',
      run_id: 'run-background-approval',
    });
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([
      {
        id: 'message-background-approval',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '菜谱草稿已经生成，请确认。',
        content_type: 'parts',
        parts: [
          { id: 'text-background-approval', type: 'text', text: '菜谱草稿已经生成，请确认。' },
          { id: 'approval-background-approval', type: 'approval_request', approval: pending },
        ],
        run_id: 'run-background-approval',
        status: 'running',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
    ]));
    const rendered = await renderWithQuery(
      <AiWorkspace
        conversations={[
          {
            ...conversation(),
            context: { activeRunId: 'run-background-approval' },
            last_run_status: 'waiting_approval',
          },
        ]}
        isLoading={false}
      />,
    );
    await flushAsync();

    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    expect(desktopView.textContent).toContain('确认创建菜谱');
    expect(desktopView.textContent).not.toContain('确认入口正在准备，稍后即可确认。');
    expect(desktopView.querySelector('.ai-approval-actions .solid-button')).not.toBeNull();
    rendered.unmount();
  });

  it('pauses both composers but keeps the pending approval run cancellable', async () => {
    const pending = approval();
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([
      {
        id: 'message-1',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '菜谱草稿已经生成，请确认。',
        content_type: 'parts',
        parts: [
          { id: 'text-1', type: 'text', text: '菜谱草稿已经生成，请确认。' },
          { id: 'approval-part-1', type: 'approval_request', approval: pending },
        ],
        run_id: pending.run_id,
        status: 'waiting_approval',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
    ]));
    const streamSpy = vi.spyOn(api, 'streamChatAi').mockResolvedValue({
      conversation_id: 'conversation-1',
      message: {
        id: 'message-final',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '不应该发送',
        content_type: 'parts',
        parts: [{ id: 'part-final', type: 'text', text: '不应该发送' }],
        run_id: 'run-blocked',
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
      run: {
        id: 'run-blocked',
        agent_key: 'general_chat_agent',
        intent: 'general_chat',
        status: 'completed',
        model: 'rules',
        created_at: '2026-05-30T00:00:00Z',
      },
      events: [],
      included: { result_cards: [], drafts: [], approvals: [] },
    });
    const cancelSpy = vi.spyOn(aiApi, 'cancelAiRun').mockResolvedValue({
      outcome: 'cancelled',
      request: {
        run_id: 'run-1',
        status: 'applied',
        requested_at: '2026-05-30T00:00:00Z',
      },
      run: {
        id: 'run-1',
        agent_key: 'workspace_orchestrator',
        intent: 'workspace_orchestrator',
        status: 'cancelled',
        model: 'fake',
        created_at: '2026-05-30T00:00:00Z',
      },
      events: [
        {
          id: 'cancel-event',
          run_id: 'run-1',
          type: 'cancel',
          internal_code: 'user_cancel',
          user_message: '已取消这次任务',
          status: 'cancelled',
          created_at: '2026-05-30T00:00:00Z',
        },
      ],
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    const pauseMessage = '请先确认上面的草稿，确认后可以继续对话。';
    expect(rendered.container.textContent).not.toContain(pauseMessage);
    expect(
      Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-composer textarea'))
        .every((textarea) => textarea.placeholder === pauseMessage),
    ).toBe(true);
    expect(Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-composer textarea')).every((textarea) => textarea.disabled)).toBe(true);
    expect(Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-send-button')).every((button) => button.disabled)).toBe(true);
    expect(Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-send-button')).every((button) => button.getAttribute('aria-label') !== '中止生成')).toBe(true);
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();
    expect(streamSpy).not.toHaveBeenCalled();
    expect(cancelSpy).not.toHaveBeenCalled();
    rendered.unmount();
  });

  it('pauses both composers and blocks sending when AI is not configured', async () => {
    vi.spyOn(api, 'getAiStatus').mockResolvedValue({
      configured: false,
      enabled: false,
      supports_vision: false,
      status: 'not_configured',
      detail: '家庭 AI 服务尚未配置。',
      capabilities: {
        llm: 'unavailable',
        image_generation: 'unavailable',
        stt: 'unavailable',
        tts: 'unavailable',
        embedding: 'unavailable',
        rerank: 'unavailable',
      },
    });
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    const streamSpy = vi.spyOn(api, 'streamChatAi').mockResolvedValue({} as AiChatResponse);
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();

    expect(rendered.container.textContent).toContain('AI 未配置');
    expect(rendered.container.textContent).not.toContain('家庭 AI 服务尚未配置。');
    expect(
      Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-composer textarea'))
        .every((textarea) => textarea.placeholder === '该功能还没有由家庭主理人配置'),
    ).toBe(true);
    expect(Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-composer textarea')).every((textarea) => textarea.disabled)).toBe(true);
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();
    expect(streamSpy).not.toHaveBeenCalled();
    rendered.unmount();
  });

  it('describes a configured family with the primary chat capability disabled as not enabled', async () => {
    vi.spyOn(api, 'getAiStatus').mockResolvedValue({
      configured: true,
      enabled: false,
      supports_vision: false,
      status: 'disabled',
      detail: '家庭 AI 服务尚未启用。',
      capabilities: {
        llm: 'unavailable',
        image_generation: 'available',
        stt: 'unavailable',
        tts: 'unavailable',
        embedding: 'unavailable',
        rerank: 'unavailable',
      },
    });
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));

    const rendered = await renderWithQuery(
      <AiWorkspace familyId="family-a" conversations={[conversation()]} isLoading={false} />,
    );
    await flushAsync();

    expect(rendered.container.textContent).toContain('AI 未启用');
    expect(rendered.container.textContent).not.toContain('AI 未配置');
    expect(
      Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-composer textarea'))
        .every((textarea) => textarea.placeholder === '主对话模型未启用'),
    ).toBe(true);
    rendered.unmount();
  });

  it('does not claim AI is ready when the capability status cannot be loaded', async () => {
    vi.spyOn(api, 'getAiStatus').mockRejectedValue(new Error('status unavailable'));
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));

    const rendered = await renderWithQuery(
      <AiWorkspace familyId="family-a" conversations={[conversation()]} isLoading={false} />,
    );
    await flushAsync();

    expect(rendered.container.textContent).toContain('暂时无法确认 AI 状态');
    expect(rendered.container.textContent).not.toContain('AI 已就绪');
    expect(
      Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-composer textarea'))
        .every((textarea) => (
          textarea.disabled
          && textarea.placeholder === '暂时无法确认 AI 服务状态，请稍后重试'
        )),
    ).toBe(true);
    rendered.unmount();
  });

  it('does not pause composers for answered human input request parts', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([
      {
        id: 'message-human-input',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '你想安排几天晚餐？\n\n好的，我继续整理。',
        content_type: 'parts',
        parts: [
          { id: 'text-question', type: 'text', text: '你想安排几天晚餐？' },
          {
            id: 'human-input-part',
            type: 'human_input_request',
            status: 'completed',
            responded_at: '2026-05-30T00:01:00Z',
            request: {
              id: 'human-input-1',
              question: '你想安排几天晚餐？',
              inputMode: 'choice_or_text',
              options: [{ id: 'three-days', label: '三天' }],
              allowMultiple: false,
              required: true,
              reason: null,
              sourceSkills: ['meal_plan'],
              resumeHint: {},
            },
          },
          { id: 'text-resumed', type: 'text', text: '好的，我继续整理。' },
        ],
        run_id: 'run-1',
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
    ]));
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();

    expect(rendered.container.textContent).not.toContain('请先回答上面的问题，AI 会接着处理当前任务。');
    expect(Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-composer textarea')).every((textarea) => !textarea.disabled)).toBe(true);
    rendered.unmount();
  });

  it('keeps both composers on the cancellable pause button while human input is pending', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([
      {
        id: 'message-human-input',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '你想怎么处理缺少的青椒？',
        content_type: 'parts',
        parts: [
          { id: 'text-question', type: 'text', text: '你想怎么处理缺少的青椒？' },
          {
            id: 'human-input-part',
            type: 'human_input_request',
            status: 'pending',
            request: {
              id: 'human-input-1',
              question: '你想怎么处理缺少的青椒？',
              inputMode: 'choice_or_text',
              options: [{ id: 'restock', label: '先补青椒库存后再做' }],
              allowMultiple: false,
              required: true,
              reason: null,
              sourceSkills: ['recipe_draft'],
              resumeHint: {},
            },
          },
        ],
        run_id: 'run-human-input',
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
    ]));
    const cancelSpy = vi.spyOn(aiApi, 'cancelAiRun').mockResolvedValue({
      outcome: 'cancelled',
      request: {
        run_id: 'run-human-input',
        status: 'applied',
        requested_at: '2026-05-30T00:00:00Z',
      },
      run: {
        id: 'run-human-input',
        agent_key: 'workspace_orchestrator',
        intent: 'workspace_orchestrator',
        status: 'cancelled',
        model: 'fake',
        created_at: '2026-05-30T00:00:00Z',
      },
      events: [
        {
          id: 'cancel-event',
          run_id: 'run-human-input',
          type: 'cancel',
          internal_code: 'user_cancel',
          user_message: '已取消这次任务',
          status: 'cancelled',
          created_at: '2026-05-30T00:00:00Z',
        },
      ],
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await vi.waitFor(() => {
      expect(rendered.container.textContent).toContain('手动输入');
    });
    const pauseMessage = '请先回答上面的问题，AI 会接着处理当前任务。';
    expect(rendered.container.textContent).not.toContain(pauseMessage);
    expect(
      Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-composer textarea'))
        .every((textarea) => textarea.placeholder === pauseMessage),
    ).toBe(true);
    expect(Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-composer textarea')).every((textarea) => textarea.disabled)).toBe(true);
    expect(Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-send-button')).every((button) => button.disabled)).toBe(true);
    expect(Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-send-button')).every((button) => button.getAttribute('aria-label') !== '中止生成')).toBe(true);

    const cancelTaskButton = rendered.container.querySelector<HTMLButtonElement>('.ai-human-input-cancel-run');
    expect(cancelTaskButton?.textContent).toBe('取消本次任务');
    await act(async () => {
      cancelTaskButton?.click();
    });
    await flushAsync();

    expect(cancelSpy).toHaveBeenCalledWith('run-human-input', { signal: expect.any(AbortSignal) });
    rendered.unmount();
  });

  it('keeps the human input submission status in composer placeholders only', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([
      {
        id: 'message-human-input',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '你想怎么处理缺少的青椒？',
        content_type: 'parts',
        parts: [
          { id: 'text-question', type: 'text', text: '你想怎么处理缺少的青椒？' },
          {
            id: 'human-input-part',
            type: 'human_input_request',
            status: 'pending',
            request: {
              id: 'human-input-1',
              question: '你想怎么处理缺少的青椒？',
              inputMode: 'choice_or_text',
              options: [{ id: 'restock', label: '先补青椒库存后再做' }],
              allowMultiple: false,
              required: true,
              reason: null,
              sourceSkills: ['recipe_draft'],
              resumeHint: {},
            },
          },
        ],
        run_id: 'run-human-input',
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
    ]));
    vi.spyOn(api, 'streamAiHumanInputResponse').mockImplementation(() => new Promise<AiChatResponse>(() => undefined));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    vi.useFakeTimers();

    await act(async () => {
      desktopView.querySelector<HTMLButtonElement>('.ai-human-input-option')?.click();
      await Promise.resolve();
    });
    await advanceTimers(300);

    const submitStatus = '正在提交你的回答，AI 会接着处理当前任务。';
    expect(desktopView.textContent).not.toContain(submitStatus);
    expect(
      Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-composer textarea'))
        .every((textarea) => textarea.placeholder === submitStatus),
    ).toBe(true);
    expect(desktopView.querySelector('.ai-thinking-cue')?.textContent).toContain('正在思考');
    expect(rendered.container.querySelector('.ai-mobile-page')).toBeNull();
    expect(desktopView.textContent).not.toContain('另一个会话正在后台回复');
    rendered.unmount();
  });

  it('streams assistant text after submitting a human input answer', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([
      {
        id: 'message-human-input-stream',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '你想安排几天？',
        content_type: 'parts',
        parts: [
          { id: 'text-question', type: 'text', text: '你想安排几天？' },
          {
            id: 'human-input-part',
            type: 'human_input_request',
            status: 'pending',
            request: {
              id: 'human-input-stream',
              question: '你想安排几天？',
              inputMode: 'choice',
              options: [{ id: 'three-days', label: '三天' }],
              allowMultiple: false,
              required: true,
              reason: null,
              sourceSkills: ['meal_plan'],
              resumeHint: {},
            },
          },
        ],
        run_id: 'run-human-input-stream',
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
    ]));
    vi.spyOn(api, 'streamAiHumanInputResponse').mockImplementation((_conversationId, _requestId, _payload, handlers) => {
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'part.appended',
        { part: { id: 'part-after-human-input', type: 'text', text: '已按三天' } },
        { run_id: 'run-human-input-stream', message_id: 'message-human-input-stream', part_id: 'part-after-human-input' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.delta',
        { delta: '继续安排。' },
        { run_id: 'run-human-input-stream', message_id: 'message-human-input-stream', part_id: 'part-after-human-input' },
      ));
      return new Promise<AiChatResponse>(() => undefined);
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;

    await act(async () => {
      desktopView.querySelector<HTMLButtonElement>('.ai-human-input-option')?.click();
      await Promise.resolve();
    });
    await flushAsync();

    const assistantMessages = desktopView.querySelectorAll('.ai-message-assistant');
    expect(assistantMessages).toHaveLength(1);
    expect((assistantMessages[0] as HTMLElement).textContent).toContain('已按三天继续安排。');
    expect(desktopView.querySelector('.ai-thinking-cue')).toBeNull();
    rendered.unmount();
  });

  it('keeps thinking after a human input answer is submitted before the next output arrives', async () => {
    vi.useFakeTimers();
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([
      {
        id: 'message-human-input-resume',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '要把西红柿合并到哪一条采购项？',
        content_type: 'parts',
        parts: [
          { id: 'text-question', type: 'text', text: '要把西红柿合并到哪一条采购项？' },
          {
            id: 'human-input-part',
            type: 'human_input_request',
            status: 'pending',
            request: {
              id: 'human-input-resume',
              question: '要把西红柿合并到哪一条采购项？',
              inputMode: 'choice',
              options: [{ id: 'single', label: '单独新增“番茄 1 个”' }],
              allowMultiple: false,
              required: true,
              reason: null,
              sourceSkills: ['shopping_list'],
              resumeHint: {},
            },
          },
        ],
        run_id: null,
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
    ]));
    vi.spyOn(api, 'streamAiHumanInputResponse').mockImplementation(() => new Promise<AiChatResponse>(() => undefined));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await advanceTimers(0);
    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    await act(async () => {
      desktopView.querySelector<HTMLButtonElement>('.ai-human-input-option')?.click();
      await Promise.resolve();
    });
    await advanceTimers(300);

    const messageBody = desktopView.querySelector<HTMLElement>('.ai-message-assistant .ai-message-body') as HTMLElement;
    expect(messageBody.textContent).toContain('回答');
    expect(messageBody.textContent).toContain('单独新增“番茄 1 个”');
    expect(messageBody.querySelector('.ai-thinking-cue')?.textContent).toContain('正在思考');
    rendered.unmount();
  });

  it('resumes the composers after the pending approval is settled and refetched', async () => {
    const pending = approval();
    const approved = { ...pending, status: 'approved' as const, decision: 'approved' as const, submitted_values: pending.initial_values };
    const pendingMessage: AiMessage = {
      id: 'message-1',
      conversation_id: 'conversation-1',
      role: 'assistant',
      content: '菜谱草稿已经生成，请确认。',
      content_type: 'parts',
      parts: [
        { id: 'text-1', type: 'text', text: '菜谱草稿已经生成，请确认。' },
        { id: 'approval-part-1', type: 'approval_request', approval: pending },
      ],
      run_id: pending.run_id,
      status: 'waiting_approval',
      metadata: {},
      created_at: '2026-05-30T00:00:00Z',
    };
    const finalMessage: AiMessage = {
      id: 'message-1',
      conversation_id: 'conversation-1',
      role: 'assistant',
      content: '菜谱已经创建完成。',
      content_type: 'parts',
      parts: [
        { id: 'approval-part-1', type: 'approval_request', approval: approved },
        { id: 'text-final', type: 'text', text: '菜谱已经创建完成。' },
      ],
      run_id: pending.run_id,
      status: 'completed',
      metadata: {},
      created_at: '2026-05-30T00:00:00Z',
    };
    let decisionSettled = false;
    vi.spyOn(api, 'getAiMessages').mockImplementation(async () => messagesSnapshot([decisionSettled ? finalMessage : pendingMessage]));
    const streamDecisionSpy = vi.spyOn(api, 'streamAiApprovalDecision').mockImplementation(async () => {
      decisionSettled = true;
      return {
        conversation_id: 'conversation-1',
        message: finalMessage,
        run: {
          id: pending.run_id as string,
          agent_key: 'recipe_draft_agent',
          intent: 'recipe_draft',
          status: 'completed',
          model: 'rules',
          created_at: '2026-05-30T00:00:00Z',
        },
        events: [],
        included: { result_cards: [], drafts: [], approvals: [] },
      };
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    expect(Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-composer textarea')).every((textarea) => textarea.disabled)).toBe(true);
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(streamDecisionSpy).toHaveBeenCalledWith(
      'conversation-1',
      'approval-1',
      expect.objectContaining({
        decision: 'approved',
        draft_version: 1,
        values: expect.objectContaining({ draft: expect.any(Object) }),
      }),
      expect.any(Object),
    );
    expect(Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-composer textarea')).every((textarea) => !textarea.disabled)).toBe(true);
    rendered.unmount();
  });

  it('resumes the current composer when approval continuation has produced the final response', async () => {
    const pending = approval();
    const runId = pending.run_id as string;
    const approved = { ...pending, status: 'approved' as const, decision: 'approved' as const, submitted_values: pending.initial_values };
    const pendingMessage: AiMessage = {
      id: 'message-1',
      conversation_id: 'conversation-1',
      role: 'assistant',
      content: '菜谱草稿已经生成，请确认。',
      content_type: 'parts',
      parts: [
        { id: 'text-1', type: 'text', text: '菜谱草稿已经生成，请确认。' },
        { id: 'approval-part-1', type: 'approval_request', approval: pending },
      ],
      run_id: runId,
      status: 'waiting_approval',
      metadata: {},
      created_at: '2026-05-30T00:00:00Z',
    };
    const finalMessage: AiMessage = {
      id: 'message-1',
      conversation_id: 'conversation-1',
      role: 'assistant',
      content: '菜谱已经创建完成。',
      content_type: 'parts',
      parts: [
        { id: 'text-1', type: 'text', text: '菜谱草稿已经生成，请确认。' },
        { id: 'approval-part-1', type: 'approval_request', approval: approved },
        { id: 'text-final', type: 'text', text: '菜谱已经创建完成。' },
      ],
      run_id: runId,
      status: 'completed',
      metadata: {},
      created_at: '2026-05-30T00:00:00Z',
    };
    let decisionSettled = false;
    vi.spyOn(api, 'getAiMessages').mockImplementation(async () => messagesSnapshot([decisionSettled ? finalMessage : pendingMessage]));
    vi.spyOn(api, 'streamAiApprovalDecision').mockImplementation(async () => {
      decisionSettled = true;
      return {
        conversation_id: 'conversation-1',
        message: finalMessage,
        run: {
          id: runId,
          agent_key: 'recipe_draft_agent',
          intent: 'recipe_draft',
          status: 'completed',
          model: 'rules',
          created_at: '2026-05-30T00:00:00Z',
        },
        events: [],
        included: { result_cards: [], drafts: [], approvals: [] },
      };
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
      await Promise.resolve();
    });
    await flushAsync();

    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    expect(desktopView.textContent).toContain('菜谱已经创建完成。');
    expect(desktopView.textContent).not.toContain('另一个会话正在后台回复');
    expect(Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-composer textarea')).every((textarea) => !textarea.disabled)).toBe(true);
    expect(Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-send-button')).every((button) => button.getAttribute('aria-label') === '发送消息')).toBe(true);
    rendered.unmount();
  });

  it('stops the approval resume stream and shows an error when downstream AI fails', async () => {
    const pending = approval();
    const pendingMessage: AiMessage = {
      id: 'message-1',
      conversation_id: 'conversation-1',
      role: 'assistant',
      content: '菜谱草稿已经生成，请确认。',
      content_type: 'parts',
      parts: [
        { id: 'text-1', type: 'text', text: '菜谱草稿已经生成，请确认。' },
        { id: 'approval-part-1', type: 'approval_request', approval: pending },
      ],
      run_id: 'run-1',
      status: 'waiting_approval',
      metadata: {},
      created_at: '2026-05-30T00:00:00Z',
    };
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([pendingMessage]));
    vi.spyOn(api, 'streamAiApprovalDecision').mockRejectedValue(new Error('AI 服务暂时不可用，请稍后重试。'));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    await flushAsync();

    expect(rendered.container.textContent).toContain('AI 服务暂时不可用，请稍后重试。');
    expect(Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-composer textarea')).every((textarea) => textarea.disabled)).toBe(true);
    rendered.unmount();
  });

  it('does not append a stream failure after a successful operation result was received', async () => {
    const pending = approval();
    const approved = {
      ...pending,
      status: 'approved' as const,
      decision: 'approved' as const,
      submitted_values: pending.initial_values,
    };
    const pendingMessage: AiMessage = {
      id: 'message-1',
      conversation_id: 'conversation-1',
      role: 'assistant',
      content: '菜谱草稿已经生成，请确认。',
      content_type: 'parts',
      parts: [
        { id: 'text-1', type: 'text', text: '菜谱草稿已经生成，请确认。' },
        { id: 'approval-part-1', type: 'approval_request', approval: pending },
      ],
      run_id: 'run-1',
      status: 'waiting_approval',
      metadata: {},
      created_at: '2026-05-30T00:00:00Z',
    };
    const operationCard: AiResultCard = {
      id: 'operation-result-card-1',
      type: 'operation_result',
      title: '已收藏番茄炒蛋',
      data: {
        draft_id: pending.draft_id ?? 'draft-1',
        operation_id: 'operation-1',
        result_status: 'completed',
        execution_mode: 'manual_approval',
        operation_status: 'completed',
        execution_explanation: '已按你的确认执行。',
        revert_availability: 'unsupported',
        revertible_until: null,
        revert_blocked_code: null,
        server_now: '2026-05-30T00:00:00Z',
        entities: [{ id: 'food-1', label: '番茄炒蛋', operation: 'set_favorite', operationLabel: '收藏' }],
        cache_scopes: ['food', 'ai_conversation'],
        approvalId: pending.id,
        actionSummary: '已按你的确认执行。',
        entityCount: 1,
        entityCountLabel: '1 项内容',
        workspaceLabel: '食物库',
        workspaceHint: '可前往食物库查看',
      },
    };
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([pendingMessage]));
    vi.spyOn(api, 'streamAiApprovalDecision').mockImplementation(async (_conversationId, _approvalId, _payload, handlers) => {
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'part.replaced',
        { part: { id: 'approval-part-1', type: 'approval_request', approval: approved } },
        { message_id: pendingMessage.id, run_id: pendingMessage.run_id ?? 'run-1', part_id: 'approval-part-1' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        { part: { id: 'operation-result-part-1', type: 'result_card', card: operationCard } },
        { message_id: pendingMessage.id, run_id: pendingMessage.run_id ?? 'run-1', part_id: 'operation-result-part-1' },
      ));
      throw new Error('AI 工作台暂时无法完成这次请求，请稍后重试。');
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
      await Promise.resolve();
    });
    await flushAsync();
    await flushAsync();

    expect(rendered.container.textContent).toContain('已收藏番茄炒蛋');
    expect(rendered.container.textContent).not.toContain('AI 工作台暂时无法完成这次请求，请稍后重试。');
    expect(rendered.container.textContent).not.toContain('AI 处理失败');
    rendered.unmount();
  });

  it('renders a repeated approval acknowledgement only through the operation card', async () => {
    const message: AiMessage = {
      id: 'message-duplicate-acknowledgement',
      conversation_id: 'conversation-1',
      role: 'assistant',
      content: '已按你的确认执行。\n\n已按你的确认执行',
      content_type: 'parts',
      parts: [
        { id: 'approval-summary-a', type: 'text', text: '已按你的确认执行。' },
        { id: 'approval-summary-b', type: 'text', text: '已按你的确认执行' },
        {
          id: 'operation-result-part-duplicate-acknowledgement',
          type: 'result_card',
          card: {
            id: 'operation-result-card-duplicate-acknowledgement',
            type: 'operation_result',
            title: '已更新收藏状态',
            data: {
              draft_id: 'draft-duplicate-acknowledgement',
              operation_id: 'operation-duplicate-acknowledgement',
              result_status: 'completed',
              execution_mode: 'manual_approval',
              operation_status: 'completed',
              execution_explanation: '已按你的确认执行。',
              revert_availability: 'unsupported',
              revertible_until: null,
              revert_blocked_code: null,
              server_now: '2026-05-30T00:00:00Z',
              entities: [{ id: 'food-duplicate-acknowledgement', label: '板栗烧鸡', operation: 'set_favorite', operationLabel: '收藏' }],
              cache_scopes: ['food', 'ai_conversation'],
              actionSummary: '已按你的确认执行。',
              entityCount: 1,
              entityCountLabel: '1 项内容',
              workspaceLabel: '食物库',
              workspaceHint: '可前往食物库查看',
            },
          } as AiResultCard,
        },
      ],
      run_id: 'run-duplicate-acknowledgement',
      status: 'completed',
      metadata: {},
      created_at: '2026-05-30T00:00:00Z',
    };
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([message]));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();

    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    expect(desktopView.querySelectorAll('.ai-message-text-block')).toHaveLength(0);
    expect(desktopView.querySelectorAll('.ai-query-reason')).toHaveLength(1);
    expect(countText(desktopView.textContent ?? '', '已按你的确认执行。')).toBe(1);
    rendered.unmount();
  });

  it('continues approval resume output inside the original assistant message', async () => {
    const pending = approval();
    const approved = { ...pending, status: 'approved' as const, decision: 'approved' as const, submitted_values: pending.initial_values };
    const pendingMessage: AiMessage = {
      id: 'message-1',
      conversation_id: 'conversation-1',
      role: 'assistant',
      content: '菜谱草稿已经生成，请确认。',
      content_type: 'parts',
      parts: [
        { id: 'text-1', type: 'text', text: '菜谱草稿已经生成，请确认。' },
        { id: 'approval-part-1', type: 'approval_request', approval: pending },
      ],
      run_id: 'run-1',
      status: 'waiting_approval',
      metadata: {},
      created_at: '2026-05-30T00:00:00Z',
    };
    const finalMessage: AiMessage = {
      ...pendingMessage,
      content: '菜谱草稿已经生成，请确认。\n\n确认完成，我继续整理下一步。',
      parts: [
        { id: 'text-1', type: 'text', text: '菜谱草稿已经生成，请确认。' },
        { id: 'approval-part-1', type: 'approval_request', approval: approved },
        { id: 'resume-text-1', type: 'text', text: '确认完成，我继续整理下一步。' },
      ],
      status: 'completed',
    };
    let decisionSettled = false;
    vi.spyOn(api, 'getAiMessages').mockImplementation(async () => messagesSnapshot([decisionSettled ? finalMessage : pendingMessage]));
    vi.spyOn(api, 'streamAiApprovalDecision').mockImplementation(async (_conversationId, _approvalId, _payload, handlers) => {
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'part.replaced',
        { part: { id: 'approval-part-1', type: 'approval_request', approval: approved } },
        { part_id: 'approval-part-1' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.delta',
        { part_id: 'resume-text-1', part_type: 'text', delta: '确认完成，我继续整理下一步。' },
        { part_id: 'resume-text-1' },
      ));
      decisionSettled = true;
      return {
        conversation_id: 'conversation-1',
        message: finalMessage,
        run: {
          id: 'run-1',
          agent_key: 'workspace_orchestrator',
          intent: 'multi_skill',
          status: 'completed',
          model: 'rules',
          created_at: '2026-05-30T00:00:00Z',
        },
        events: [],
        included: { result_cards: [], drafts: [], approvals: [] },
      };
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    expect(rendered.container.querySelectorAll('.ai-desktop-view .ai-message-assistant')).toHaveLength(1);
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    const assistantMessages = rendered.container.querySelectorAll('.ai-desktop-view .ai-message-assistant');
    expect(assistantMessages).toHaveLength(1);
    expect(assistantMessages[0]?.textContent).toContain('确认创建菜谱');
    expect(assistantMessages[0]?.textContent).toContain('确认完成，我继续整理下一步。');
    rendered.unmount();
  });

  it('does not duplicate approval continuation when final stream response resolves after its event', async () => {
    const pending = approval();
    const approved = { ...pending, status: 'approved' as const, decision: 'approved' as const, submitted_values: pending.initial_values };
    const pendingMessage: AiMessage = {
      id: 'message-1',
      conversation_id: 'conversation-1',
      role: 'assistant',
      content: '菜谱草稿已经生成，请确认。',
      content_type: 'parts',
      parts: [
        { id: 'text-1', type: 'text', text: '菜谱草稿已经生成，请确认。' },
        { id: 'approval-part-1', type: 'approval_request', approval: pending },
      ],
      run_id: 'run-1',
      status: 'waiting_approval',
      metadata: {},
      created_at: '2026-05-30T00:00:00Z',
    };
    const finalMessage: AiMessage = {
      ...pendingMessage,
      content: '菜谱草稿已经生成，请确认。\n\n确认完成，我继续整理下一步。',
      parts: [
        { id: 'text-1', type: 'text', text: '菜谱草稿已经生成，请确认。' },
        { id: 'approval-part-1', type: 'approval_request', approval: approved },
        { id: 'resume-text-1', type: 'text', text: '确认完成，我继续整理下一步。' },
      ],
      status: 'completed',
    };
    let decisionSettled = false;
    vi.spyOn(api, 'getAiMessages').mockImplementation(async () => messagesSnapshot([decisionSettled ? finalMessage : pendingMessage]));
    const finalResponse: AiChatResponse = {
      conversation_id: 'conversation-1',
      message: finalMessage,
      run: {
        id: 'run-1',
        agent_key: 'workspace_orchestrator',
        intent: 'multi_skill',
        status: 'completed',
        model: 'rules',
        created_at: '2026-05-30T00:00:00Z',
      },
      events: [],
      included: { result_cards: [], drafts: [], approvals: [] },
    };
    vi.spyOn(api, 'streamAiApprovalDecision').mockImplementation(async (_conversationId, _approvalId, _payload, handlers) => {
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'part.replaced',
        { part: { id: 'approval-part-1', type: 'approval_request', approval: approved } },
        { part_id: 'approval-part-1' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.delta',
        { part_id: 'resume-text-1', part_type: 'text', delta: '确认完成，我继续整理下一步。' },
        { part_id: 'resume-text-1' },
      ));
      decisionSettled = true;
      handlers?.onResponse?.(finalResponse);
      return finalResponse;
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    const assistantMessages = rendered.container.querySelectorAll('.ai-desktop-view .ai-message-assistant');
    expect(assistantMessages).toHaveLength(1);
    const text = assistantMessages[0]?.textContent ?? '';
    expect(text.match(/确认完成，我继续整理下一步。/g) ?? []).toHaveLength(1);
    rendered.unmount();
  });

  it('keeps approval continuation text below the confirmed draft after final response settles', async () => {
    const pending = approval();
    const approved = { ...pending, status: 'approved' as const, decision: 'approved' as const, submitted_values: pending.initial_values };
    const operationResultPart: AiMessage['parts'][number] = {
      id: 'operation-result-part-1',
      type: 'result_card',
      card: {
        id: 'operation-result-card-1',
        type: 'operation_result',
        title: '已创建菜谱',
        data: {
          approvalId: pending.id,
          actionSummary: '白切鸡已写入菜谱库。',
          entityCount: 1,
          entityCountLabel: '1 个菜谱',
          workspaceLabel: '菜谱库',
        },
      } as AiResultCard,
    };
    const pendingMessage: AiMessage = {
      id: 'message-1',
      conversation_id: 'conversation-1',
      role: 'assistant',
      content: '我先根据图片整理第 1 份菜谱「白切鸡」草稿。',
      content_type: 'parts',
      parts: [
        { id: 'text-1', type: 'text', text: '我先根据图片整理第 1 份菜谱「白切鸡」草稿。' },
        {
          id: 'activity-before-approval',
          type: 'run_activity',
          activity: {
            id: 'progress-before-approval',
            run_id: 'run-1',
            type: 'script',
            internal_code: 'script.lint_recipe_draft',
            user_message: '调用脚本「lint_recipe_draft」',
            status: 'completed',
            created_at: '2026-05-30T00:00:00Z',
          },
        },
        { id: 'approval-part-1', type: 'approval_request', approval: pending },
      ],
      run_id: 'run-1',
      status: 'waiting_approval',
      metadata: {},
      created_at: '2026-05-30T00:00:00Z',
    };
    const finalMessage: AiMessage = {
      ...pendingMessage,
      content: '已创建「白切鸡」。接下来我继续根据图片整理第 2 份菜谱「榨菜咸肉烧丝瓜」草稿，一次仍只提交一份，待你确认后再继续下一道。',
      parts: [
        pendingMessage.parts[0],
        pendingMessage.parts[1],
        { id: 'approval-part-1', type: 'approval_request', approval: approved },
        operationResultPart,
        {
          id: 'resume-text-after-operation',
          type: 'text',
          text: '已创建「白切鸡」。接下来我继续根据图片整理第 2 份菜谱「榨菜咸肉烧丝瓜」草稿，一次仍只提交一份，待你确认后再继续下一道。',
        },
      ],
      status: 'completed',
    };
    let decisionSettled = false;
    vi.spyOn(api, 'getAiMessages').mockImplementation(async () => messagesSnapshot([decisionSettled ? finalMessage : pendingMessage]));
    const finalResponse: AiChatResponse = {
      conversation_id: 'conversation-1',
      message: finalMessage,
      run: {
        id: 'run-1',
        agent_key: 'workspace_orchestrator',
        intent: 'multi_skill',
        status: 'completed',
        model: 'rules',
        created_at: '2026-05-30T00:00:00Z',
      },
      events: [],
      included: { result_cards: [], drafts: [], approvals: [] },
    };
    vi.spyOn(api, 'streamAiApprovalDecision').mockImplementation(async (_conversationId, _approvalId, _payload, handlers) => {
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'part.replaced',
        { part: { id: 'approval-part-1', type: 'approval_request', approval: approved } },
        { part_id: 'approval-part-1' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        { part: operationResultPart },
        { part_id: operationResultPart.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        3,
        'part.delta',
        {
          part_id: 'resume-text-after-operation',
          part_type: 'text',
          delta: '已创建「白切鸡」。接下来我继续根据图片整理第 2 份菜谱「榨菜咸肉烧丝瓜」草稿，一次仍只提交一份，待你确认后再继续下一道。',
        },
        { part_id: 'resume-text-after-operation' },
      ));
      decisionSettled = true;
      return finalResponse;
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    const messageBody = rendered.container.querySelector<HTMLElement>('.ai-desktop-view .ai-message-assistant .ai-message-body') as HTMLElement;
    const continuationText = Array.from(messageBody.querySelectorAll<HTMLElement>('.ai-message-text-block'))
      .find((block) => block.textContent?.includes('接下来我继续根据图片整理第 2 份菜谱')) as HTMLElement;
    const operationCard = messageBody.querySelector<HTMLElement>('.ai-operation-result-card') as HTMLElement;
    expect(operationCard.textContent).toContain('已创建菜谱');
    expect(operationCard.compareDocumentPosition(continuationText) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    rendered.unmount();
  });

  it('keeps thinking below an approval operation result until the continuation emits content', async () => {
    vi.useFakeTimers();
    const pending = approval();
    const approved = { ...pending, status: 'approved' as const, decision: 'approved' as const, submitted_values: pending.initial_values };
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([
      {
        id: 'message-1',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '菜谱草稿已经生成，请确认。',
        content_type: 'parts',
        parts: [
          { id: 'text-1', type: 'text', text: '菜谱草稿已经生成，请确认。' },
          { id: 'approval-part-1', type: 'approval_request', approval: pending },
        ],
        run_id: 'run-1',
        status: 'waiting_approval',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
    ]));
    let streamHandlers: Parameters<typeof api.streamAiApprovalDecision>[3] | undefined;
    vi.spyOn(api, 'streamAiApprovalDecision').mockImplementation(async (_conversationId, _approvalId, _payload, handlers) => {
      streamHandlers = handlers;
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'part.replaced',
        { part: { id: 'approval-part-1', type: 'approval_request', approval: approved } },
        { part_id: 'approval-part-1' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        {
          part: {
            id: 'operation-result-part-1',
            type: 'result_card',
            card: {
              id: 'operation-result-card-1',
              type: 'operation_result',
              title: '已创建菜谱',
              data: {
                approvalId: pending.id,
                actionSummary: '番茄鸡蛋面已写入菜谱库。',
                entityCount: 1,
                entityCountLabel: '1 道菜谱',
                workspaceLabel: '菜谱库',
              },
            } as AiResultCard,
          },
        },
        { part_id: 'operation-result-part-1' },
      ));
      return new Promise<AiChatResponse>(() => undefined);
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await advanceTimers(0);
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-approval-actions .solid-button')?.click();
    });
    await advanceTimers(300);

    const desktopBody = rendered.container.querySelector<HTMLElement>('.ai-desktop-view .ai-message-assistant .ai-message-body') as HTMLElement;
    const operationCard = desktopBody.querySelector<HTMLElement>('.ai-operation-result-card') as HTMLElement;
    const thinkingCue = desktopBody.querySelector<HTMLElement>('.ai-thinking-cue') as HTMLElement;
    expect(operationCard?.textContent).toContain('已创建菜谱');
    expect(thinkingCue?.textContent).toContain('正在思考');
    expect(operationCard.compareDocumentPosition(thinkingCue) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(rendered.container.textContent).not.toContain('请先确认上面的草稿，确认后可以继续对话。');
    expect(Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-composer textarea')).every((textarea) => !textarea.disabled)).toBe(true);
    expect(Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-send-button')).every((button) => button.getAttribute('aria-label') === '中止生成')).toBe(true);

    await act(async () => {
      streamHandlers?.onTimelineEvent?.(timelineEvent(
        3,
        'part.appended',
        { part: { id: 'resume-text-after-operation', type: 'text', text: '' } },
        { part_id: 'resume-text-after-operation' },
      ));
      streamHandlers?.onTimelineEvent?.(timelineEvent(
        4,
        'part.delta',
        { delta: '接下来我继续处理下一道菜。' },
        { part_id: 'resume-text-after-operation' },
      ));
    });
    await advanceTimers(0);
    expect(rendered.container.textContent).toContain('接下来我继续处理下一道菜。');
    expect(rendered.container.querySelector('.ai-thinking-cue')).toBeNull();
    rendered.unmount();
  });

  it('keeps mobile approval continuation text and subsequent activity in canonical order', async () => {
    const pending = approval();
    const approved = { ...pending, status: 'approved' as const, decision: 'approved' as const, submitted_values: pending.initial_values };
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([
      {
        id: 'message-1',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '我会先整理第一份菜谱。',
        content_type: 'parts',
        parts: [
          { id: 'initial-text-part', type: 'text', text: '我会先整理第一份菜谱。' },
          {
            id: 'activity-before-approval',
            type: 'run_activity',
            activity: {
              id: 'progress-before-approval',
              run_id: 'run-1',
              type: 'script',
              internal_code: 'script.lint_recipe_draft',
              user_message: '调用脚本「lint_recipe_draft」',
              status: 'completed',
              created_at: '2026-05-30T00:00:00Z',
            },
          },
          { id: 'approval-part-1', type: 'approval_request', approval: pending },
        ],
        run_id: 'run-1',
        status: 'waiting_approval',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
    ]));
    let streamHandlers: Parameters<typeof api.streamAiApprovalDecision>[3] | undefined;
    vi.spyOn(api, 'streamAiApprovalDecision').mockImplementation(async (_conversationId, _approvalId, _payload, handlers) => {
      streamHandlers = handlers;
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'part.replaced',
        { part: { id: 'approval-part-1', type: 'approval_request', approval: approved } },
        { part_id: 'approval-part-1' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        {
          part: {
            id: 'operation-result-part-1',
            type: 'result_card',
            card: {
              id: 'operation-result-card-1',
              type: 'operation_result',
              title: '已创建菜谱',
              data: {
                approvalId: pending.id,
                actionSummary: '白切鸡已写入菜谱库。',
                entityCount: 1,
                entityCountLabel: '1 道菜谱',
                workspaceLabel: '菜谱库',
              },
            } as AiResultCard,
          },
        },
        { part_id: 'operation-result-part-1' },
      ));
      return new Promise<AiChatResponse>(() => undefined);
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} isPhoneViewport />);
    await flushAsync();
    const mobileView = rendered.container.querySelector('.ai-mobile-page') as HTMLElement;
    expect(rendered.container.querySelector('.ai-desktop-view')).toBeNull();
    await act(async () => {
      mobileView.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
      await Promise.resolve();
    });
    await flushAsync();

    await act(async () => {
      streamHandlers?.onTimelineEvent?.(timelineEvent(
        3,
        'part.appended',
        { part: { id: 'continuation-text-part', type: 'text', text: '已创建「白切鸡」。' } },
        { part_id: 'continuation-text-part' },
      ));
      streamHandlers?.onTimelineEvent?.(timelineEvent(
        4,
        'part.delta',
        { delta: '接下来我继续整理第二份菜。' },
        { part_id: 'continuation-text-part' },
      ));
    });
    await flushAsync();

    const mobileBody = mobileView.querySelector<HTMLElement>('.ai-message-assistant .ai-message-body') as HTMLElement;
    const operationCard = mobileBody.querySelector<HTMLElement>('.ai-operation-result-card') as HTMLElement;
    const textBlocks = Array.from(mobileBody.querySelectorAll<HTMLElement>('.ai-message-text-block'));
    const firstTextBlock = textBlocks.find((block) => block.textContent?.includes('我会先整理第一份菜谱')) as HTMLElement;
    const continuationTextBlock = textBlocks.find((block) => block.textContent?.includes('接下来我继续整理第二份菜')) as HTMLElement;
    expect(firstTextBlock.textContent).not.toContain('接下来我继续整理第二份菜');
    expect(operationCard.textContent).toContain('已创建菜谱');
    expect(operationCard.compareDocumentPosition(continuationTextBlock) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    vi.useFakeTimers();
    await act(async () => {
      streamHandlers?.onTimelineEvent?.(timelineEvent(
        5,
        'part.appended',
        {
          part: {
            id: 'activity-after-continuation',
            type: 'run_activity',
            activity: {
              id: 'progress-after-approval',
              run_id: 'run-1',
              type: 'script',
              internal_code: 'script.lint_recipe_draft',
              user_message: '调用脚本「lint_recipe_draft」',
              status: 'running',
              created_at: '2026-05-30T00:00:02Z',
            },
          },
        },
        { part_id: 'activity-after-continuation' },
      ));
    });
    await advanceTimers(0);

    const updatedMobileBody = mobileView.querySelector<HTMLElement>('.ai-message-assistant .ai-message-body') as HTMLElement;
    const updatedTextBlocks = Array.from(updatedMobileBody.querySelectorAll<HTMLElement>('.ai-message-text-block'));
    const updatedContinuationTextBlock = updatedTextBlocks.find((block) => block.textContent?.includes('接下来我继续整理第二份菜')) as HTMLElement;
    const scriptActivityRows = Array.from(updatedMobileBody.querySelectorAll<HTMLElement>('.ai-process-block'))
      .filter((activity) => activity.textContent?.includes('自动处理'));
    expect(scriptActivityRows.length).toBeGreaterThanOrEqual(1);
    const trailingScriptActivity = scriptActivityRows.at(-1) as HTMLElement;
    expect(updatedContinuationTextBlock.compareDocumentPosition(trailingScriptActivity) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    rendered.unmount();
  });

  it('renders assistant text parts as markdown', async () => {
    await act(async () => {
      await import('../timeline/MarkdownMessage');
    });
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([
      {
        id: 'message-1',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '**晚餐建议**\n\n- 番茄鸡蛋面\n\n记得用 `小火`。',
        content_type: 'parts',
        parts: [{ id: 'text-1', type: 'text', text: '**晚餐建议**\n\n- 番茄鸡蛋面\n\n记得用 `小火`。' }],
        run_id: null,
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
    ]));
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    await flushAsync();
    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    expect(desktopView.querySelector('.ai-message-markdown strong')?.textContent).toBe('晚餐建议');
    expect(desktopView.querySelector('.ai-message-markdown li')?.textContent).toBe('番茄鸡蛋面');
    expect(desktopView.querySelector('.ai-message-markdown code')?.textContent).toBe('小火');
    rendered.unmount();
  });

  it('renders an LLM fallback notice only from explicit stable message metadata', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([
      {
        id: 'message-fallback',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '已完成晚餐建议。',
        content_type: 'parts',
        parts: [{ id: 'text-fallback', type: 'text', text: '已完成晚餐建议。' }],
        run_id: 'run-fallback',
        status: 'completed',
        metadata: {
          modelUsageFallback: {
            used: true,
            reasonCode: 'model_usage_budget_exceeded',
          },
        },
        created_at: '2026-05-30T00:00:00Z',
      },
      {
        id: 'message-no-fallback',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '另一条正常回复。',
        content_type: 'parts',
        parts: [{ id: 'text-no-fallback', type: 'text', text: '另一条正常回复。' }],
        run_id: 'run-light-model-without-fallback-metadata',
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:01Z',
      },
    ]));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    await flushAsync();

    const fallbackNotice = '当前模型额度受限，已切换到可用模型继续完成回复。';
    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    expect(desktopView.textContent).toContain(fallbackNotice);
    expect(desktopView.querySelectorAll('.model-usage-degradation')).toHaveLength(1);
    expect(desktopView.textContent).not.toMatch(/¥|预算比例|家庭已用/);
    rendered.unmount();
  });

  it('restores collapsed run progress when reopening a conversation', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([
      {
        id: 'message-1',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '已安排好晚餐。',
        content_type: 'parts',
        parts: [
          { id: 'progress-skill-part', type: 'run_activity', activity: {
            id: 'progress-skill', run_id: 'run-1', type: 'skill', internal_code: 'meal_plan.start',
            user_message: '调用「餐食计划」技能', status: 'completed', created_at: '2026-05-30T00:00:00Z',
          } },
          { id: 'progress-tool-part', type: 'run_activity', activity: {
            id: 'progress-tool', run_id: 'run-1', type: 'tool', internal_code: 'inventory.read_available_items',
            user_message: '调用「可用库存」', status: 'completed', created_at: '2026-05-30T00:00:01Z',
          } },
          { id: 'text-1', type: 'text', text: '已安排好晚餐。' },
        ],
        run_id: 'run-1',
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
    ]));
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    await flushAsync();
    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    const processToggle = desktopView.querySelector<HTMLButtonElement>('.ai-process-toggle') as HTMLButtonElement;
    expect(processToggle.getAttribute('aria-expanded')).toBe('false');
    expect(processToggle.textContent).toContain('餐食计划');
    expect(processToggle.textContent).toContain('完成 2 步处理');
    await act(async () => {
      processToggle.click();
    });
    const processText = Array.from(desktopView.querySelectorAll<HTMLElement>('.ai-process-block')).map((item) => item.textContent).join('\n');
    expect(processText).toContain('餐食计划');
    expect(processText).toContain('调用「可用库存」');
    rendered.unmount();
  });

  it('shows a confirmation modal before deleting a conversation from history', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    const deleteSpy = vi.spyOn(api, 'deleteAiConversation').mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('[aria-label^="管理会话"]')?.click();
    });
    await flushAsync();
    await act(async () => {
      Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('[role="menuitem"]'))
        .find((button) => button.textContent?.includes('删除'))
        ?.click();
    });
    await flushAsync();
    expect(rendered.container.textContent).toContain('永久删除这条会话？');
    expect(rendered.container.textContent).toContain('帮我生成菜谱');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-delete-confirm-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(deleteSpy.mock.calls[0]?.[0]).toBe('conversation-1');
    rendered.unmount();
  });

  it('shows owner controls only on owned conversations', async () => {
    const owned = conversation({ visibility: 'private', is_owner: true });
    const shared = conversation({ id: 'conversation-shared', visibility: 'family', is_owner: false, owner_display_name: '家人' });
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    const rendered = await renderWithQuery(<AiWorkspace conversations={[owned, shared]} isLoading={false} />);
    await flushAsync();
    expect(rendered.container.textContent).toContain('家庭公开');
    expect(rendered.container.textContent).toContain('家人');
    expect(rendered.container.querySelectorAll('[aria-label^="管理会话"]')).toHaveLength(1);
    rendered.unmount();
  });

  it('closes the manage menu when another conversation is selected', async () => {
    const first = conversation({ id: 'conversation-1', title: '第一会话', prompt: '第一会话' });
    const second = conversation({ id: 'conversation-2', title: '第二会话', prompt: '第二会话' });
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    const rendered = await renderWithQuery(<AiWorkspace conversations={[first, second]} isLoading={false} />);
    await flushAsync();

    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    const manageButtons = Array.from(desktopView.querySelectorAll<HTMLButtonElement>('[aria-label^="管理会话"]'));
    expect(manageButtons).toHaveLength(2);

    await act(async () => {
      manageButtons[0]?.click();
    });
    await flushAsync();
    expect(manageButtons[0]?.getAttribute('aria-expanded')).toBe('true');
    expect(desktopView.querySelector('.ai-conversation-action-menu')).not.toBeNull();

    const secondMain = Array.from(desktopView.querySelectorAll<HTMLButtonElement>('.ai-conversation-main'))
      .find((button) => button.textContent?.includes('第二会话'));
    await act(async () => {
      secondMain?.click();
    });
    await flushAsync();

    expect(manageButtons[0]?.getAttribute('aria-expanded')).toBe('false');
    expect(desktopView.querySelector('.ai-conversation-action-menu')).toBeNull();
    rendered.unmount();
  });

  it('deduplicates rapid stop clicks for one run', async () => {
    const pendingCancellation = deferred<AiRunCancellationResponse>();
    const cancel = vi.fn(() => pendingCancellation.promise);
    vi.spyOn(api, 'cancelAiRun').mockImplementation(cancel);
    vi.spyOn(aiApi, 'cancelAiRun').mockImplementation(cancel);
    const active = await renderActiveWorkspaceStream();
    const stopButton = active.rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-send-button');

    act(() => {
      stopButton?.click();
      stopButton?.click();
    });

    expect(cancel).toHaveBeenCalledTimes(1);
    expect(active.streamSignal?.aborted).toBe(false);
    await act(async () => {
      pendingCancellation.resolve(cancellationResponse(active.runId, 'cancelled'));
      await pendingCancellation.promise;
    });
    await flushAsync();
    expect(active.streamSignal?.aborted).toBe(true);
    active.rendered.unmount();
  });

  it('shows cancelling for 202 and waits for backend cancelled status', async () => {
    const post = deferred<AiRunCancellationResponse>();
    const get = deferred<AiRunCancellationResponse>();
    const cancel = vi.fn(() => post.promise);
    vi.spyOn(api, 'cancelAiRun').mockImplementation(cancel);
    vi.spyOn(aiApi, 'cancelAiRun').mockImplementation(cancel);
    vi.spyOn(aiApi, 'getAiRunCancellation').mockReturnValue(get.promise);
    const active = await renderActiveWorkspaceStream();
    vi.useFakeTimers();

    act(() => {
      active.rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-send-button')?.click();
    });
    await act(async () => {
      post.resolve(cancellationResponse(active.runId, 'cancel_requested'));
      await Promise.resolve();
    });

    const stoppingButton = active.rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-send-button');
    expect(stoppingButton?.getAttribute('aria-label')).toContain('正在停止');
    expect(stoppingButton?.getAttribute('aria-busy')).toBe('true');
    expect(stoppingButton?.disabled).toBe(true);
    expect(active.rendered.container.textContent).not.toContain('已取消这次任务');
    expect(active.streamSignal?.aborted).toBe(true);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(250);
      get.resolve(cancellationResponse(active.runId, 'cancelled'));
      await Promise.resolve();
    });
    vi.useRealTimers();
    await flushAsync();
    expect(active.rendered.container.textContent).toContain('已取消这次任务');
    active.rendered.unmount();
  });

  it.each([404, 409, 500])('keeps the stream alive when cancel returns %s', async (status) => {
    const error = new ApiError({
      status,
      detail: `停止失败 ${status}`,
      path: '/api/ai/runs/run-failure/cancel',
      payload: {},
    });
    const cancel = vi.fn().mockRejectedValue(error);
    vi.spyOn(api, 'cancelAiRun').mockImplementation(cancel);
    vi.spyOn(aiApi, 'cancelAiRun').mockImplementation(cancel);
    const active = await renderActiveWorkspaceStream();

    await act(async () => {
      active.rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-send-button')?.click();
      await Promise.resolve();
    });
    await flushAsync();

    expect(active.streamSignal?.aborted).toBe(false);
    expect(active.rendered.container.querySelector('[role="alert"]')?.textContent).toContain(`停止失败 ${status}`);
    expect(active.rendered.container.textContent).not.toContain('已取消这次任务');
    expect(active.rendered.container.textContent).not.toContain('user_cancel');
    active.rendered.unmount();
  });

  it('does not render approval AbortError after accepted cancellation', async () => {
    const pending = approval();
    const pendingMessage: AiMessage = {
      id: pending.message_id as string,
      conversation_id: pending.conversation_id,
      role: 'assistant',
      content: '菜谱草稿已经生成，请确认。',
      content_type: 'parts',
      parts: [
        { id: 'approval-text', type: 'text', text: '菜谱草稿已经生成，请确认。' },
        { id: 'approval-part', type: 'approval_request', approval: pending },
      ],
      run_id: pending.run_id,
      status: 'waiting_approval',
      metadata: {},
      created_at: '2026-07-23T00:00:00Z',
    };
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([pendingMessage]));
    let approvalSignal: AbortSignal | undefined;
    vi.spyOn(api, 'streamAiApprovalDecision').mockImplementation((_conversationId, _approvalId, _payload, handlers) => {
      approvalSignal = handlers?.signal;
      return new Promise<AiChatResponse>((_resolve, reject) => {
        handlers?.signal?.addEventListener('abort', () => reject(new DOMException('The operation was aborted', 'AbortError')));
      });
    });
    vi.spyOn(aiApi, 'cancelAiRun').mockImplementation((runId) => Promise.resolve(cancellationResponse(runId, 'cancelled')));
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-approval-actions .solid-button')?.click();
      await Promise.resolve();
    });
    await flushAsync();
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-send-button')?.click();
      await Promise.resolve();
    });
    await flushAsync();

    expect(approvalSignal?.aborted).toBe(true);
    expect(rendered.container.textContent).not.toContain('AbortError');
    expect(rendered.container.textContent).not.toContain('The operation was aborted');
    expect(rendered.container.textContent).not.toContain('AI 处理失败');
    rendered.unmount();
  });

  it('does not render human input AbortError or a submitted answer after accepted cancellation', async () => {
    const requestPart: AiMessage['parts'][number] = {
      id: 'human-input-part-cancel',
      type: 'human_input_request',
      status: 'pending',
      request: {
        id: 'human-input-cancel',
        question: '你想安排几天？',
        inputMode: 'choice',
        options: [{ id: 'three-days', label: '三天' }],
        allowMultiple: false,
        required: true,
        reason: null,
        sourceSkills: ['meal_plan'],
        resumeHint: {},
      },
    };
    const pendingMessage: AiMessage = {
      id: 'message-human-input-cancel',
      conversation_id: 'conversation-1',
      role: 'assistant',
      content: '你想安排几天？',
      content_type: 'parts',
      parts: [{ id: 'human-input-text-cancel', type: 'text', text: '你想安排几天？' }, requestPart],
      run_id: 'run-human-input-cancel',
      status: 'waiting_input',
      metadata: {},
      created_at: '2026-07-23T00:00:00Z',
    };
    const cancelledMessage: AiMessage = {
      ...pendingMessage,
      status: 'cancelled',
      parts: pendingMessage.parts.map((part) => (
        part.type === 'human_input_request'
          ? { ...part, status: 'cancelled' as const }
          : part
      )),
    };
    let messageReads = 0;
    vi.spyOn(api, 'getAiMessages').mockImplementation(async () => {
      messageReads += 1;
      return messagesSnapshot(messageReads === 1 ? [pendingMessage] : [cancelledMessage]);
    });
    let inputSignal: AbortSignal | undefined;
    vi.spyOn(api, 'streamAiHumanInputResponse').mockImplementation((_conversationId, _requestId, _payload, handlers) => {
      inputSignal = handlers?.signal;
      return new Promise<AiChatResponse>((_resolve, reject) => {
        handlers?.signal?.addEventListener('abort', () => reject(new DOMException('The operation was aborted', 'AbortError')));
      });
    });
    vi.spyOn(aiApi, 'cancelAiRun').mockImplementation((runId) => Promise.resolve(cancellationResponse(runId, 'cancelled')));
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-human-input-option')?.click();
      await Promise.resolve();
    });
    await flushAsync();
    expect(rendered.container.querySelector('.ai-desktop-view .ai-human-input-answer-summary')?.textContent).toContain('三天');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-send-button')?.click();
      await Promise.resolve();
    });
    await flushAsync();
    await flushAsync();

    expect(inputSignal?.aborted).toBe(true);
    expect(rendered.container.textContent).not.toContain('AbortError');
    expect(rendered.container.textContent).not.toContain('The operation was aborted');
    expect(rendered.container.querySelector('.ai-desktop-view .ai-human-input-answer-summary')).toBeNull();
    rendered.unmount();
  });

  it('restores cancelled status from refreshed messages', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([{
      id: 'message-refreshed-cancelled',
      conversation_id: 'conversation-1',
      role: 'assistant',
      content: '你想安排几天？',
      content_type: 'parts',
      parts: [{
        id: 'human-input-refreshed-cancelled',
        type: 'human_input_request',
        status: 'cancelled',
        request: {
          id: 'request-refreshed-cancelled',
          question: '你想安排几天？',
          inputMode: 'choice',
          options: [{ id: 'three-days', label: '三天' }],
          allowMultiple: false,
          required: true,
          reason: null,
          sourceSkills: ['meal_plan'],
          resumeHint: {},
        },
      }],
      run_id: 'run-refreshed-cancelled',
      status: 'cancelled',
      metadata: {},
      created_at: '2026-07-23T00:00:00Z',
    }]));
    const rendered = await renderWithQuery(
      <AiWorkspace
        conversations={[conversation({ context: {}, last_run_status: 'cancelled' })]}
        isLoading={false}
      />,
    );
    await flushAsync();

    expect(rendered.container.textContent).toContain('这次处理已取消，回答未提交');
    expect(
      Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-desktop-view .ai-human-input-option'))
        .every((button) => button.disabled),
    ).toBe(true);
    expect(rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-send-button')?.getAttribute('aria-label')).toBe('发送消息');
    rendered.unmount();
  });

  it('cancels the server run for an in-flight streamed message', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let streamAborted = false;
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      const runId = payload.client_run_id ?? 'agent_run-client';
      const assistant = assistantMessageForRun('conversation-1', runId, 'message-cancel-stream');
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
            id: 'activity-progress-1',
            type: 'run_activity',
            activity: {
              id: 'progress-1',
              run_id: runId,
              type: 'skill',
              internal_code: 'meal_plan.start',
              user_message: '调用「餐食计划」技能',
              status: 'running',
              created_at: '2026-05-30T00:00:00Z',
            },
          },
        },
        { run_id: runId, message_id: assistant.id, part_id: 'activity-progress-1' },
      ));
      await new Promise<void>((_resolve, reject) => {
        handlers?.signal?.addEventListener('abort', () => {
          streamAborted = true;
          reject(new Error('BodyStreamBuffer was aborted'));
        });
      });
      throw new Error('stream unexpectedly resolved');
    });
    const cancelSpy = vi.spyOn(aiApi, 'cancelAiRun').mockResolvedValue({
      outcome: 'cancelled',
      request: {
        run_id: 'agent_run-client',
        status: 'applied',
        requested_at: '2026-05-30T00:00:00Z',
      },
      run: {
        id: 'agent_run-client',
        agent_key: 'workspace_orchestrator',
        intent: 'workspace_orchestrator',
        status: 'cancelled',
        model: 'fake',
        created_at: '2026-05-30T00:00:00Z',
      },
      events: [
        {
          id: 'cancel-event',
          run_id: 'agent_run-client',
          type: 'cancel',
          internal_code: 'user_cancel',
          user_message: '已取消这次任务',
          status: 'cancelled',
          created_at: '2026-05-30T00:00:00Z',
        },
      ],
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '安排三天晚餐');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();
    await flushAsync();
    expect(rendered.container.textContent).toContain('餐食计划');
    expect(rendered.container.textContent).not.toContain('等待工具调用');
    expect(rendered.container.querySelector('.ai-process-step.kind-tool')).toBeNull();
    expect(rendered.container.querySelector('.ai-stream-progress-strip')).toBeNull();
    expect(rendered.container.querySelector<HTMLButtonElement>('.ai-send-button')?.getAttribute('aria-label')).toBe('中止生成');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-send-button')?.click();
    });
    await flushAsync();
    expect(cancelSpy.mock.calls[0]?.[0]).toMatch(/^agent_run-/);
    expect(streamAborted).toBe(true);
    expect(rendered.container.textContent).toContain('已取消这次任务');
    expect(rendered.container.textContent).not.toContain('BodyStreamBuffer was aborted');
    rendered.unmount();
  });

  it('shows a local thinking cue until the first streamed delta or active tool progress', async () => {
    vi.useFakeTimers();
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let resolveStream: ((response: AiChatResponse) => void) | null = null;
    let streamHandlers: Parameters<typeof api.streamChatAi>[1] | undefined;
    let streamedRunId = 'agent_run-client';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      streamHandlers = handlers;
      return new Promise<AiChatResponse>((resolve) => {
        resolveStream = resolve;
      });
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await advanceTimers(0);
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '安排三天晚餐');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await advanceTimers(299);
    expect(rendered.container.querySelector('.ai-thinking-cue')).toBeNull();
    await advanceTimers(1);
    expect(rendered.container.querySelector('.ai-desktop-view .ai-thinking-cue')?.textContent).toContain('正在思考');
    expect(rendered.container.querySelector('.ai-mobile-page')).toBeNull();

    const assistant = assistantMessageForRun('conversation-1', streamedRunId, 'message-final-thinking');
    await act(async () => {
      streamHandlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { run_id: streamedRunId, message_id: assistant.id },
      ));
      streamHandlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        {
          part: {
            id: 'activity-progress-tool-running',
            type: 'run_activity',
            activity: {
              id: 'progress-tool-running',
              run_id: streamedRunId,
              type: 'tool',
              internal_code: 'inventory.read_available_items',
              user_message: '调用「可用库存」',
              status: 'running',
              created_at: '2026-05-30T00:00:00Z',
            },
          },
        },
        { run_id: streamedRunId, message_id: assistant.id, part_id: 'activity-progress-tool-running' },
      ));
    });
    await advanceTimers(0);
    expect(rendered.container.querySelector('.ai-thinking-cue')).toBeNull();
    expect(rendered.container.textContent).toContain('调用「可用库存」');

    await act(async () => {
      resolveStream?.({
        conversation_id: 'conversation-1',
        message: {
          id: 'message-final-thinking',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '已整理好建议。',
          content_type: 'parts',
          parts: [{ id: 'part-final-thinking', type: 'text', text: '已整理好建议。' }],
          run_id: streamedRunId,
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        },
        run: {
          id: streamedRunId,
          agent_key: 'workspace_orchestrator',
          intent: 'multi_skill',
          status: 'completed',
          model: 'rules',
          created_at: '2026-05-30T00:00:00Z',
        },
        events: [],
        included: { result_cards: [], drafts: [], approvals: [] },
      });
    });
    await advanceTimers(0);
    expect(rendered.container.textContent).toContain('已整理好建议。');
    expect(rendered.container.querySelector('.ai-thinking-cue')).toBeNull();
    rendered.unmount();
  });

  it('shows a thinking cue between a completed tool call and the next streamed content', async () => {
    vi.useFakeTimers();
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let streamHandlers: Parameters<typeof api.streamChatAi>[1] | undefined;
    let streamedRunId = 'agent_run-client';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      streamHandlers = handlers;
      return new Promise<AiChatResponse>(() => undefined);
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await advanceTimers(0);
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '看看库存再安排晚餐');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await advanceTimers(300);
    expect(rendered.container.querySelector('.ai-desktop-view .ai-thinking-cue')?.textContent).toContain('正在思考');

    const assistant = assistantMessageForRun('conversation-1', streamedRunId, 'message-tool-gap');
    const runningTool: AiRunEvent = {
      id: 'progress-tool-gap',
      run_id: streamedRunId,
      type: 'tool',
      internal_code: 'inventory.read_available_items',
      user_message: '调用「可用库存」',
      status: 'running',
      created_at: '2026-05-30T00:00:00Z',
    };
    await act(async () => {
      streamHandlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { run_id: streamedRunId, message_id: assistant.id },
      ));
      streamHandlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        { part: { id: 'activity-tool-gap', type: 'run_activity', activity: runningTool } },
        { run_id: streamedRunId, message_id: assistant.id, part_id: 'activity-tool-gap' },
      ));
    });
    await advanceTimers(0);
    expect(rendered.container.querySelector('.ai-thinking-cue')).toBeNull();
    expect(rendered.container.textContent).toContain('调用「可用库存」');

    await act(async () => {
      streamHandlers?.onTimelineEvent?.(timelineEvent(
        3,
        'part.replaced',
        {
          part: {
            id: 'activity-tool-gap',
            type: 'run_activity',
            activity: { ...runningTool, status: 'completed', created_at: '2026-05-30T00:00:01Z' },
          },
        },
        { run_id: streamedRunId, message_id: assistant.id, part_id: 'activity-tool-gap' },
      ));
    });
    await advanceTimers(299);
    expect(rendered.container.querySelector('.ai-thinking-cue')).toBeNull();
    await advanceTimers(1);
    expect(rendered.container.querySelector('.ai-desktop-view .ai-thinking-cue')?.textContent).toContain('正在思考');
    expect(rendered.container.querySelector('.ai-mobile-page')).toBeNull();

    await act(async () => {
      streamHandlers?.onTimelineEvent?.(timelineEvent(
        4,
        'part.appended',
        { part: { id: 'part-tool-gap', type: 'text', text: '' } },
        { run_id: streamedRunId, message_id: assistant.id, part_id: 'part-tool-gap' },
      ));
      streamHandlers?.onTimelineEvent?.(timelineEvent(
        5,
        'part.delta',
        { delta: '已经看过库存，今晚可以安排番茄鸡蛋面。' },
        { run_id: streamedRunId, message_id: assistant.id, part_id: 'part-tool-gap' },
      ));
    });
    await advanceTimers(0);
    expect(rendered.container.textContent).toContain('已经看过库存');
    expect(rendered.container.querySelector('.ai-thinking-cue')).toBeNull();
    rendered.unmount();
  });

  it('renders streamed progress in an assistant message before any text delta arrives', async () => {
    vi.useFakeTimers();
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let resolveStream: ((response: AiChatResponse) => void) | null = null;
    let streamedRunId = 'agent_run-client';
    const skillEvent = {
      id: 'progress-skill',
      run_id: 'agent_run-client',
      type: 'skill',
      internal_code: 'meal_plan.start',
      user_message: '调用「餐食计划」技能',
      status: 'running',
      created_at: '2026-05-30T00:00:00Z',
    } as const;
    const inventoryEvent = {
      id: 'progress-1',
      run_id: 'agent_run-client',
      type: 'tool',
      internal_code: 'inventory.read_available_items',
      user_message: '调用「可用库存」',
      status: 'completed',
      created_at: '2026-05-30T00:00:00Z',
    } as const;
    const draftEvent = {
      id: 'progress-2',
      run_id: 'agent_run-client',
      type: 'tool',
      internal_code: 'meal_plan.create_draft',
      user_message: '生成「餐食计划确认表单」',
      status: 'completed',
      created_at: '2026-05-30T00:00:00Z',
    } as const;
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      const conversationId = payload.conversation_id ?? 'conversation-1';
      const assistant = assistantMessageForRun(conversationId, streamedRunId, 'message-streaming-draft');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        2,
        'part.appended',
        { part: { id: 'activity-progress-skill', type: 'run_activity', activity: { ...skillEvent, run_id: streamedRunId } } },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'activity-progress-skill' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        3,
        'part.appended',
        { part: { id: 'activity-progress-1', type: 'run_activity', activity: { ...inventoryEvent, run_id: streamedRunId } } },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'activity-progress-1' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        4,
        'part.appended',
        { part: { id: 'part-streaming-draft', type: 'text', text: '我会先整理计划。' } },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'part-streaming-draft' },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        5,
        'part.appended',
        { part: { id: 'activity-progress-2', type: 'run_activity', activity: { ...draftEvent, run_id: streamedRunId } } },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id, part_id: 'activity-progress-2' },
      ));
      return new Promise<AiChatResponse>((resolve) => {
        resolveStream = resolve;
      });
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await advanceTimers(0);
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '安排三天晚餐');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await advanceTimers(0);
    await advanceTimers(0);
    const desktopView = rendered.container.querySelector('.ai-desktop-view') as HTMLElement;
    const activity = desktopView.querySelector('.ai-process-block') as HTMLElement;
    expect(rendered.container.querySelectorAll('.ai-desktop-view .ai-message-assistant')).toHaveLength(1);
    expect(activity.textContent).toContain('正在处理：');
    expect(activity.textContent).toContain('餐食计划');
    expect(activity.textContent).not.toContain('调用「餐食计划」技能');
    expect(desktopView.textContent).toContain('正在准备待确认草稿');
    const messageBody = desktopView.querySelector('.ai-message-assistant .ai-message-body') as HTMLElement;
    const markdown = messageBody.querySelector('.ai-message-markdown') as HTMLElement;
    const draftCue = messageBody.querySelector('.ai-draft-generating-cue') as HTMLElement;
    expect(markdown.textContent).toContain('我会先整理计划。');
    expect(activity.compareDocumentPosition(markdown) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(markdown.compareDocumentPosition(draftCue) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(desktopView.querySelector('.ai-run-progress-bar')).toBeNull();
    expect(desktopView.querySelector('.ai-run-tool-marquee')).toBeNull();
    let activityRows = Array.from(desktopView.querySelectorAll<HTMLElement>('.ai-process-body .ai-process-step'));
    expect(activityRows.map((row) => row.textContent)).toEqual([
      '正在处理：餐食计划',
      '已完成：调用「可用库存」',
      '阶段说明我会先整理计划。',
      '已生成「餐食计划确认表单」',
    ]);
    expect(activityRows[0]?.className).toContain('status-called');
    expect(activityRows[0]?.className).not.toContain('status-running');
    expect(activityRows[0]?.className).not.toContain('is-active');
    expect(activityRows[0]?.querySelector('.ai-process-step-icon.icon-skill')).not.toBeNull();
    await advanceTimers(1999);
    activityRows = Array.from(desktopView.querySelectorAll<HTMLElement>('.ai-process-body .ai-process-step'));
    expect(activityRows.map((row) => row.textContent)).toEqual([
      '正在处理：餐食计划',
      '已完成：调用「可用库存」',
      '阶段说明我会先整理计划。',
      '已生成「餐食计划确认表单」',
    ]);
    await advanceTimers(1);
    activityRows = Array.from(desktopView.querySelectorAll<HTMLElement>('.ai-process-body .ai-process-step'));
    expect(activityRows.map((row) => row.textContent)).toEqual([
      '正在处理：餐食计划',
      '已完成：调用「可用库存」',
      '阶段说明我会先整理计划。',
      '已生成「餐食计划确认表单」',
    ]);
    expect(activityRows[2]?.className).toContain('kind-narration');
    expect(activityRows[3]?.className).toContain('kind-draft');
    expect(activityRows[3]?.querySelector('.ai-process-step-icon.icon-draft')).not.toBeNull();
    expect(activityRows[1]?.className).toContain('kind-tool');
    expect(activityRows[1]?.querySelector('.ai-process-step-icon.icon-completed')).not.toBeNull();
    expect(desktopView.textContent).not.toContain('meal_plan.create_draft');
    expect(rendered.container.querySelector('.ai-stream-progress-strip')).toBeNull();
    expect(desktopView.querySelector('.ai-run-step-status')).toBeNull();
    expect(desktopView.querySelector('.ai-run-step-type')).toBeNull();
    expect(desktopView.textContent).not.toContain('复制执行日志');
    await act(async () => {
      resolveStream?.({
        conversation_id: 'conversation-1',
        message: {
          id: 'message-streaming-draft',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '已安排好晚餐。',
          content_type: 'parts',
          parts: [
            { id: 'activity-progress-skill', type: 'run_activity', activity: { ...skillEvent, run_id: streamedRunId } },
            { id: 'activity-progress-1', type: 'run_activity', activity: { ...inventoryEvent, run_id: streamedRunId } },
            { id: 'part-streaming-draft', type: 'text', text: '我会先整理计划。' },
            { id: 'activity-progress-2', type: 'run_activity', activity: { ...draftEvent, run_id: streamedRunId } },
            { id: 'part-final', type: 'text', text: '已安排好晚餐。' },
          ],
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
    await advanceTimers(0);
    expect(rendered.container.textContent).toContain('已安排好晚餐。');
    const settledToggles = Array.from(desktopView.querySelectorAll<HTMLButtonElement>('.ai-process-toggle'));
    expect(settledToggles).toHaveLength(1);
    expect(settledToggles[0]?.getAttribute('aria-expanded')).toBe('false');
    await act(async () => {
      settledToggles[0]?.click();
    });
    const settledActivityText = Array.from(desktopView.querySelectorAll<HTMLElement>('.ai-process-block')).map((item) => item.textContent).join('\n');
    expect(settledActivityText).toContain('已完成：');
    expect(settledActivityText).not.toContain('已完成：餐食计划');
    expect(settledActivityText).toContain('餐食计划');
    expect(settledActivityText).toContain('已完成：调用「可用库存」');
    expect(settledActivityText).toContain('我会先整理计划。');
    expect(settledActivityText).toContain('已生成「餐食计划确认表单」');
    expect(desktopView.textContent).not.toContain('正在准备待确认草稿');
    rendered.unmount();
  });

  it('keeps canonical events for a newly-created conversation instead of falling back to local append order', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      const conversationId = 'conversation-new';
      const runId = payload.client_run_id ?? 'run-new';
      const userMessage: AiMessage = {
        id: 'message-user-new',
        conversation_id: conversationId,
        role: 'user',
        content: '生成计划',
        content_type: 'text',
        parts: [],
        status: 'completed',
        metadata: {},
        client_message_id: payload.client_message_id,
        created_at: '2026-09-03T00:00:00Z',
        timeline_position: 1,
        snapshot_sequence: 1,
      };
      const assistantMessage: AiMessage = {
        id: 'message-assistant-new',
        conversation_id: conversationId,
        role: 'assistant',
        content: '',
        content_type: 'parts',
        parts: [],
        run_id: runId,
        status: 'running',
        metadata: {},
        created_at: '2026-09-03T00:00:00Z',
        timeline_position: 2,
        snapshot_sequence: 2,
      };
      const events: AiTimelineEvent[] = [
        { event_id: 'event-new-user', conversation_id: conversationId, run_id: null, message_id: userMessage.id, sequence: 1, event_type: 'message.created', operation: 'append', payload: { message: userMessage } },
        { event_id: 'event-new-assistant', conversation_id: conversationId, run_id: runId, message_id: assistantMessage.id, sequence: 2, event_type: 'message.created', operation: 'append', payload: { message: assistantMessage } },
        { event_id: 'event-new-before', conversation_id: conversationId, run_id: runId, message_id: assistantMessage.id, sequence: 3, event_type: 'part.appended', operation: 'append', part_id: 'text-before', payload: { part: { id: 'text-before', type: 'text', text: 'before' } } },
        { event_id: 'event-new-card', conversation_id: conversationId, run_id: runId, message_id: assistantMessage.id, sequence: 4, event_type: 'part.appended', operation: 'append', part_id: 'card', payload: { part: { id: 'card', type: 'result_card', card: { id: 'card-new', type: 'inventory_summary', title: 'result', data: { queryFocus: 'overview', availableCount: 0, expiringCount: 0, expiredCount: 0, lowStockCount: 0, foodStockCount: 0, items: [] } } } } },
        { event_id: 'event-new-after', conversation_id: conversationId, run_id: runId, message_id: assistantMessage.id, sequence: 5, event_type: 'part.appended', operation: 'append', part_id: 'text-after', payload: { part: { id: 'text-after', type: 'text', text: 'after' } } },
        { event_id: 'event-new-terminal', conversation_id: conversationId, run_id: runId, message_id: assistantMessage.id, sequence: 6, event_type: 'run.terminal', operation: 'terminal', is_terminal: true, payload: { status: 'completed', message: { ...assistantMessage, status: 'completed', content: 'before\\n\\nafter', content_type: 'parts', parts: [{ id: 'text-before', type: 'text', text: 'before' }, { id: 'card', type: 'result_card', card: { id: 'card-new', type: 'inventory_summary', title: 'result', data: { queryFocus: 'overview', availableCount: 0, expiringCount: 0, expiredCount: 0, lowStockCount: 0, items: [] } } }, { id: 'text-after', type: 'text', text: 'after' }] } } },
      ];
      events.forEach((event) => handlers?.onTimelineEvent?.(event));
      return {
        conversation_id: conversationId,
        message: { ...assistantMessage, status: 'completed', content: 'before\\n\\nafter', content_type: 'parts', parts: events[2]!.payload.part && events[3]!.payload.part && events[4]!.payload.part ? [events[2]!.payload.part, events[3]!.payload.part, events[4]!.payload.part] as AiMessage['parts'] : [] },
        run: { id: runId, agent_key: 'workspace_orchestrator', intent: 'general_chat', status: 'completed', model: 'fake', created_at: '2026-09-03T00:00:00Z' },
        events: [],
        timeline_events: events,
        included: { result_cards: [], drafts: [], approvals: [] },
      };
    });
    const rendered = await renderWithQuery(<AiWorkspace conversations={[]} isLoading={false} />);
    await flushAsync();
    changeInput(rendered.container.querySelector<HTMLTextAreaElement>('textarea.text-input') as HTMLTextAreaElement, '生成计划');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    const body = rendered.container.querySelector('.ai-desktop-view .ai-message-assistant .ai-message-body') as HTMLElement;
    expect(body.textContent?.indexOf('before')).toBeLessThan(body.textContent?.indexOf('result'));
    expect(body.textContent?.indexOf('result')).toBeLessThan(body.textContent?.indexOf('after'));
    expect(rendered.container.querySelectorAll('.ai-desktop-view .ai-message-assistant')).toHaveLength(1);
    rendered.unmount();
  });

  it('does not render inventory intake candidate product-loop buttons', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([
      {
        id: 'message-inventory-summary',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '库存摘要。',
        content_type: 'parts',
        parts: [
          {
            id: 'part-inventory-summary',
            type: 'result_card',
            card: {
              id: 'inventory-summary-card',
              type: 'inventory_summary',
              title: '库存摘要',
              data: {
                items: [],
                availableCount: 0,
                expiringCount: 0,
                expiredCount: 0,
                lowStockCount: 0,
              },
            },
          },
        ],
        run_id: 'run-inventory-summary',
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
    ]));
    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();

    expect(rendered.container.textContent || '').not.toContain('按选中项准备入库');
    expect(
      Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('button'))
        .some((button) => button.textContent?.includes('按选中项准备入库')),
    ).toBe(false);
    rendered.unmount();
  });

  it('invalidates business caches from settled operation_result cards when a chat response completes', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    vi.spyOn(api, 'streamChatAi').mockImplementation(async () => ({
      conversation_id: 'conversation-1',
      run: {
        id: 'run-auto-rate',
        agent_key: 'workspace_orchestrator',
        intent: 'meal_log',
        status: 'completed',
        model: 'test',
        created_at: '2026-05-30T00:00:00Z',
      },
      message: {
        id: 'message-auto-rate',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '已自动给番茄炒蛋打了 5 分。',
        content_type: 'parts',
        parts: [
          {
            id: 'part-op-result',
            type: 'result_card',
            card: {
              id: 'card-op-result',
              type: 'operation_result',
              title: '已更新餐食评分',
              data: {
                draft_id: 'draft-rate-1',
                operation_id: 'op-rate-1',
                result_status: 'completed',
                execution_mode: 'policy_auto',
                operation_status: 'completed',
                execution_explanation: '已自动更新餐食评分。',
                revert_availability: 'available',
                revertible_until: '2026-05-30T01:00:00Z',
                revert_blocked_code: null,
                server_now: '2026-05-30T00:00:01Z',
                entities: [{ id: 'meal-1', label: '餐食记录', operation: 'update' }],
                cache_scopes: ['meal_log', 'recipe', 'ai_conversation'],
              },
            } as AiResultCard,
          },
          { id: 'part-text', type: 'text', text: '已自动给番茄炒蛋打了 5 分。' },
        ],
        run_id: 'run-auto-rate',
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:01Z',
      },
      events: [],
      timeline_events: [],
      included: { result_cards: [], drafts: [], approvals: [] },
    }));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    const invalidateSpy = vi.spyOn(rendered.queryClient, 'invalidateQueries');
    changeInput(
      rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea.text-input') as HTMLTextAreaElement,
      '给今天午饭的番茄炒蛋打5分',
    );
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('.ai-desktop-view form.ai-composer')
        ?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    const invalidatedKeys = invalidateSpy.mock.calls.map((call) => call[0]?.queryKey);
    expect(invalidatedKeys).toContainEqual(queryKeys.mealLogs);
    expect(invalidatedKeys).toContainEqual(queryKeys.recipes);
    expect(invalidatedKeys).toContainEqual(queryKeys.recipeDiscovery);
    expect(invalidatedKeys).toContainEqual(queryKeys.recipeStats);
    expect(invalidatedKeys).toContainEqual(queryKeys.aiMessages('conversation-1'));
    rendered.unmount();
  });

  it('invalidates business caches even if SSE stream drops after a settled operation_result card arrives', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      const runId = payload.client_run_id ?? 'run-dropped-auto';
      const assistant = assistantMessageForRun('conversation-1', runId, 'message-dropped-auto');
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
            id: 'part-op-dropped',
            type: 'result_card',
            card: {
              id: 'card-op-dropped',
              type: 'operation_result',
              title: '已更新餐食评分',
              data: {
                draft_id: 'draft-drop-1',
                operation_id: 'op-drop-1',
                result_status: 'completed',
                execution_mode: 'policy_auto',
                operation_status: 'completed',
                execution_explanation: '已自动更新餐食评分。',
                revert_availability: 'available',
                revertible_until: '2026-05-30T01:00:00Z',
                revert_blocked_code: null,
                server_now: '2026-05-30T00:00:01Z',
                entities: [{ id: 'meal-1', label: '餐食记录', operation: 'update' }],
                cache_scopes: ['meal_log', 'recipe', 'ai_conversation'],
              },
            } as AiResultCard,
          },
        },
        { run_id: runId, message_id: assistant.id, part_id: 'part-op-dropped' },
      ));
      throw new Error('stream disconnected');
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    const invalidateSpy = vi.spyOn(rendered.queryClient, 'invalidateQueries');
    changeInput(
      rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea.text-input') as HTMLTextAreaElement,
      '给今天午饭打5分',
    );
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('.ai-desktop-view form.ai-composer')
        ?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    const invalidatedKeys = invalidateSpy.mock.calls.map((call) => call[0]?.queryKey);
    expect(invalidatedKeys).toContainEqual(queryKeys.mealLogs);
    expect(invalidatedKeys).toContainEqual(queryKeys.recipes);
    expect(invalidatedKeys).toContainEqual(queryKeys.recipeDiscovery);
    expect(invalidatedKeys).toContainEqual(queryKeys.recipeStats);
    rendered.unmount();
  });

  it('invalidates targeted business scopes when refreshConversationState recovers an auto-exec operation_result after an ApiError before SSE card delivery', async () => {
    let capturedRunId = '';
    let snapshotCall = 0;
    vi.spyOn(api, 'getAiMessages').mockImplementation(async () => {
      snapshotCall += 1;
      if (snapshotCall === 1 || !capturedRunId) {
        return messagesSnapshot([]);
      }
      return messagesSnapshot([
        {
          id: 'assistant-recovered-autoexec',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '已自动更新餐食评分。',
          content_type: 'parts',
          parts: [
            {
              id: 'part-op-recovered',
              type: 'result_card',
              card: {
                id: 'card-op-recovered',
                type: 'operation_result',
                title: '已更新餐食评分',
                data: {
                  draft_id: 'draft-rec-1',
                  operation_id: 'op-rec-1',
                  result_status: 'completed',
                  execution_mode: 'policy_auto',
                  operation_status: 'completed',
                  execution_explanation: '已自动更新餐食评分。',
                  revert_availability: 'available',
                  revertible_until: '2026-05-30T01:00:00Z',
                  revert_blocked_code: null,
                  server_now: '2026-05-30T00:00:01Z',
                  entities: [{ id: 'meal-1', label: '餐食记录', operation: 'update' }],
                  cache_scopes: ['meal_log', 'ai_conversation'],
                },
              } as AiResultCard,
            },
          ],
          run_id: capturedRunId,
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:01Z',
        },
      ]);
    });
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload) => {
      capturedRunId = payload.client_run_id ?? 'run-autoexec-rec';
      throw new ApiError({ status: 500, detail: '响应流中断', path: '/api/ai/chat/stream', payload: {} });
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    const invalidateSpy = vi.spyOn(rendered.queryClient, 'invalidateQueries');
    changeInput(
      rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea.text-input') as HTMLTextAreaElement,
      '给今天午饭打5分',
    );
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('.ai-desktop-view form.ai-composer')
        ?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    const invalidatedKeys = invalidateSpy.mock.calls.map((call) => call[0]?.queryKey);
    expect(invalidatedKeys).toContainEqual(queryKeys.mealLogs);
    expect(invalidatedKeys).not.toContainEqual(queryKeys.shoppingList);
    rendered.unmount();
  });

  it('restores draft text and shows danger feedback when sending a message fails', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    vi.spyOn(api, 'streamChatAi').mockRejectedValue(new Error('network failed'));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();

    const textarea = rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea.text-input') as HTMLTextAreaElement;
    changeInput(textarea, '帮我看看今晚吃什么');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('.ai-desktop-view form.ai-composer')
        ?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    expect(rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea.text-input')?.value).toBe('帮我看看今晚吃什么');
    const feedback = rendered.container.querySelector('.ai-plan-feedback.tone-danger');
    expect(feedback?.textContent).toContain('消息发送失败');
    rendered.unmount();
  });

  it('does not restore draft or show send failure when stream aborts with cancel_accepted reason', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (_payload, options) => {
      const reason = { type: 'cancel_accepted' as const, runId: 'run-cancelled-1' };
      return new Promise((_resolve, reject) => {
        if (options?.signal?.aborted) {
          reject(options.signal.reason ?? reason);
          return;
        }
        queueMicrotask(() => reject(reason));
      });
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();

    const textarea = rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea.text-input') as HTMLTextAreaElement;
    changeInput(textarea, '帮我做个计划');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('.ai-desktop-view form.ai-composer')
        ?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    expect(rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea.text-input')?.value).toBe('');
    expect(rendered.container.querySelector('.ai-plan-feedback.tone-danger')).toBeNull();
    rendered.unmount();
  });

  it('restores draft text when sending the first message in a new conversation fails immediately', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    vi.spyOn(api, 'streamChatAi').mockRejectedValue(new Error('gateway timeout'));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[]} isLoading={false} />);
    await flushAsync();

    const textarea = rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea.text-input') as HTMLTextAreaElement;
    changeInput(textarea, '新会话首条消息');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('.ai-desktop-view form.ai-composer')
        ?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    expect(rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea.text-input')?.value).toBe('新会话首条消息');
    expect(rendered.container.querySelector('.ai-plan-feedback.tone-danger')?.textContent).toContain('消息发送失败');
    rendered.unmount();
  });

  it('clears queued steer feedback and renders inline steer notice once steer run_activity arrives', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let emitTimeline: ((event: AiTimelineEvent) => void) | undefined;
    let streamedRunId = 'agent_run-steer-live';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      const conversationId = payload.conversation_id ?? 'conversation-1';
      emitTimeline = handlers?.onTimelineEvent;
      const assistant = assistantMessageForRun(conversationId, streamedRunId, 'message-steer-live');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { conversation_id: conversationId, run_id: streamedRunId, message_id: assistant.id },
      ));
      return new Promise<AiChatResponse>(() => undefined);
    });
    vi.spyOn(api, 'steerAiRun').mockResolvedValue({
      outcome: 'queued',
      steer: {
        id: 'steer-1',
        run_id: streamedRunId,
        conversation_id: 'conv-1',
        user_id: 'user-1',
        client_message_id: 'client-steer-1',
        content: '不要放香菜',
        status: 'queued',
        created_at: '2026-12-04T00:00:00Z',
      },
      run: {
        id: streamedRunId,
        agent_key: 'meal_plan_agent',
        intent: 'meal_plan',
        status: 'running',
        model: 'rules',
        created_at: '2026-12-04T00:00:00Z',
      },
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();

    const textarea = rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea.text-input') as HTMLTextAreaElement;
    changeInput(textarea, '安排今晚晚餐');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('.ai-desktop-view form.ai-composer')
        ?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    changeInput(textarea, '不要放香菜');
    expect(rendered.container.querySelector('.ai-desktop-view button[aria-label="加入待发送队列"]')).not.toBeNull();
    expect(rendered.container.querySelector('.ai-desktop-view button[aria-label="中止生成"]')).not.toBeNull();
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('.ai-desktop-view form.ai-composer')
        ?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();
    expect(textarea.value).toBe('');
    expect(rendered.container.querySelector('.ai-desktop-view .ai-composer-queue-tray')?.textContent).toContain('不要放香菜');
    expect(api.steerAiRun).not.toHaveBeenCalled();

    const steerBtn = rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-queue-steer-btn');
    expect(steerBtn?.textContent?.trim()).toBe('补充');
    await act(async () => {
      steerBtn?.click();
    });
    await flushAsync();
    expect(rendered.container.querySelector('.ai-composer-steer-note')?.textContent).toContain('补充指令已发送');
    expect(rendered.container.querySelector('.ai-desktop-view .ai-composer-queue-tray')).toBeNull();

    await act(async () => {
      emitTimeline?.(timelineEvent(
        2,
        'part.appended',
        {
          part: {
            id: 'part-steer-consumed',
            type: 'run_activity',
            activity: {
              id: 'evt-steer-consumed',
              run_id: streamedRunId,
              type: 'steer',
              internal_code: 'run.steer_consumed',
              user_message: '已接收 1 条补充说明，正在按最新要求继续',
              status: 'completed',
              created_at: '2026-12-04T00:00:02Z',
              payload: {
                count: 1,
                steers: [{ content: '不要放香菜' }],
              },
            },
          },
        },
        {
          conversation_id: 'conversation-1',
          run_id: streamedRunId,
          message_id: 'message-steer-live',
          part_id: 'part-steer-consumed',
        },
      ));
    });
    await flushAsync();

    expect(rendered.container.querySelector('.ai-composer-steer-note')).toBeNull();
    const steerNotice = rendered.container.querySelector<HTMLElement>('.ai-desktop-view .ai-steer-notice');
    expect(steerNotice?.textContent).toContain('已采纳运行中补充');
    expect(steerNotice?.textContent).toContain('「不要放香菜」');
    rendered.unmount();
  });

  it('clears queued steer feedback on a brand-new pending conversation when steer run_activity arrives with server conversation id', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let emitTimeline: ((event: AiTimelineEvent) => void) | undefined;
    let streamedRunId = 'agent_run-new-steer';
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      streamedRunId = payload.client_run_id ?? streamedRunId;
      emitTimeline = handlers?.onTimelineEvent;
      const serverConversationId = 'conversation-created-by-server';
      const assistant = assistantMessageForRun(serverConversationId, streamedRunId, 'message-new-steer');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { conversation_id: serverConversationId, run_id: streamedRunId, message_id: assistant.id },
      ));
      return new Promise<AiChatResponse>(() => undefined);
    });
    vi.spyOn(api, 'steerAiRun').mockResolvedValue({
      outcome: 'queued',
      steer: {
        id: 'steer-new-1',
        run_id: streamedRunId,
        conversation_id: 'conv-new-1',
        user_id: 'user-1',
        client_message_id: 'client-steer-new-1',
        content: '偏清淡',
        status: 'queued',
        created_at: '2026-12-04T00:00:00Z',
      },
      run: {
        id: streamedRunId,
        agent_key: 'meal_plan_agent',
        intent: 'meal_plan',
        status: 'running',
        model: 'rules',
        created_at: '2026-12-04T00:00:00Z',
      },
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[]} isLoading={false} />);
    await flushAsync();

    const textarea = rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea.text-input') as HTMLTextAreaElement;
    changeInput(textarea, '安排今晚晚餐');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('.ai-desktop-view form.ai-composer')
        ?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    changeInput(textarea, '偏清淡');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('.ai-desktop-view form.ai-composer')
        ?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();
    expect(rendered.container.querySelector('.ai-desktop-view .ai-composer-queue-tray')?.textContent).toContain('偏清淡');

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-queue-steer-btn')?.click();
    });
    await flushAsync();
    expect(rendered.container.querySelector('.ai-composer-steer-note')?.textContent).toContain('补充指令已发送');

    await act(async () => {
      emitTimeline?.(timelineEvent(
        2,
        'part.appended',
        {
          part: {
            id: 'part-new-steer-consumed',
            type: 'run_activity',
            activity: {
              id: 'evt-new-steer-consumed',
              run_id: streamedRunId,
              type: 'steer',
              internal_code: 'run.steer_consumed',
              user_message: '已接收 1 条补充说明，正在按最新要求继续',
              status: 'completed',
              created_at: '2026-12-04T00:00:02Z',
              payload: { count: 1, steers: [{ content: '偏清淡' }] },
            },
          },
        },
        {
          conversation_id: 'conversation-created-by-server',
          run_id: streamedRunId,
          message_id: 'message-new-steer',
          part_id: 'part-new-steer-consumed',
        },
      ));
    });
    await flushAsync();

    expect(rendered.container.querySelector('.ai-composer-steer-note')).toBeNull();
    expect(rendered.container.querySelector('.ai-desktop-view .ai-steer-notice')?.textContent).toContain('「偏清淡」');
    rendered.unmount();
  });

  it('supports editing, deleting with undo, and auto-dispatching queued messages when the active run completes', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    let resolveFirstRun!: (value: AiChatResponse) => void;
    let firstRunId = 'run-1';
    const sentMessages: string[] = [];
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      sentMessages.push(payload.message);
      const runId = payload.client_run_id ?? `run-${sentMessages.length}`;
      const conversationId = payload.conversation_id ?? 'conversation-1';
      if (sentMessages.length === 1) {
        firstRunId = runId;
        const assistant = assistantMessageForRun(conversationId, runId, 'message-first-run');
        handlers?.onTimelineEvent?.(timelineEvent(
          1,
          'message.created',
          { message: assistant },
          { conversation_id: conversationId, run_id: runId, message_id: assistant.id },
        ));
        return new Promise<AiChatResponse>((resolve) => {
          resolveFirstRun = resolve;
        });
      }
      return new Promise<AiChatResponse>(() => undefined);
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();

    const textarea = rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea.text-input') as HTMLTextAreaElement;
    const submitDesktop = async () => {
      await act(async () => {
        rendered.container.querySelector<HTMLFormElement>('.ai-desktop-view form.ai-composer')
          ?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      });
      await flushAsync();
    };

    changeInput(textarea, '今晚吃什么');
    await submitDesktop();

    changeInput(textarea, '先看看番茄够不够');
    await submitDesktop();
    changeInput(textarea, '顺便列采购清单');
    await submitDesktop();

    expect(sentMessages).toEqual(['今晚吃什么']);
    expect(rendered.container.querySelectorAll('.ai-desktop-view .ai-queue-row')).toHaveLength(2);

    // Inline edit item #1
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view button[aria-label^="编辑排队消息"]')?.click();
    });
    const editInput = rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea.ai-queue-edit-input') as HTMLTextAreaElement;
    changeInput(editInput, '先看看番茄和鸡蛋够不够');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-queue-edit-save')?.click();
    });
    await flushAsync();
    expect(rendered.container.querySelector('.ai-desktop-view .ai-composer-queue-tray')?.textContent).toContain('先看看番茄和鸡蛋够不够');

    // Delete item #2 then restore via Undo
    const deleteBtns = rendered.container.querySelectorAll<HTMLButtonElement>('.ai-desktop-view button[aria-label^="删除排队消息"]');
    await act(async () => {
      deleteBtns[1]?.click();
    });
    await flushAsync();
    expect(rendered.container.querySelectorAll('.ai-desktop-view .ai-queue-row')).toHaveLength(1);
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-queue-undo-btn')?.click();
    });
    await flushAsync();
    expect(rendered.container.querySelectorAll('.ai-desktop-view .ai-queue-row')).toHaveLength(2);

    // Complete first run -> edited item #1 auto-dispatches while item #2 stays queued
    await act(async () => {
      resolveFirstRun({
        conversation_id: 'conversation-1',
        run: {
          id: firstRunId,
          agent_key: 'meal_plan_agent',
          intent: 'meal_plan',
          status: 'completed',
          model: 'rules',
          created_at: '2026-12-05T00:00:00Z',
        },
        message: {
          id: 'message-first-run',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '今晚推荐番茄炒蛋。',
          content_type: 'parts',
          parts: [{ id: 'p-a1', type: 'text', text: '今晚推荐番茄炒蛋。' }],
          run_id: firstRunId,
          status: 'completed',
          metadata: {},
          created_at: '2026-12-05T00:00:01Z',
        },
        events: [],
        included: {
          result_cards: [],
          drafts: [],
          approvals: [],
        },
      });
    });
    await flushAsync();

    expect(sentMessages).toEqual(['今晚吃什么', '先看看番茄和鸡蛋够不够']);
    expect(rendered.container.querySelectorAll('.ai-desktop-view .ai-queue-row')).toHaveLength(1);
    expect(rendered.container.querySelector('.ai-desktop-view .ai-composer-queue-tray')?.textContent).toContain('顺便列采购清单');
    rendered.unmount();
  });

  it('retries the latest failed assistant message via streamRetryAiRun in place', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([
      {
        id: 'user-msg-1',
        conversation_id: 'conversation-1',
        role: 'user',
        content: '帮我安排晚餐',
        content_type: 'text',
        parts: [{ id: 'u-part-1', type: 'text', text: '帮我安排晚餐' }],
        run_id: null,
        status: 'completed',
        metadata: {},
        created_at: '2026-12-04T00:00:00Z',
      },
      {
        id: 'assistant-failed-1',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: 'AI 处理失败：模型请求超时',
        content_type: 'parts',
        parts: [{ id: 'a-part-1', type: 'text', text: 'AI 处理失败：模型请求超时' }],
        run_id: 'run-failed-retryable',
        status: 'failed',
        metadata: {},
        created_at: '2026-12-04T00:00:01Z',
      },
    ]));
    const retrySpy = vi.spyOn(api, 'streamRetryAiRun').mockImplementation(async (_runId, payload, handlers) => {
      const nextRunId = payload?.client_run_id ?? 'agent_run-retried';
      const assistant = assistantMessageForRun('conversation-1', nextRunId, 'assistant-retried-1');
      handlers?.onTimelineEvent?.(timelineEvent(
        10,
        'message.created',
        { message: assistant },
        { conversation_id: 'conversation-1', run_id: nextRunId, message_id: assistant.id },
      ));
      handlers?.onTimelineEvent?.(timelineEvent(
        11,
        'part.appended',
        { part: { id: 'retry-text-1', type: 'text', text: '重试成功：今晚推荐番茄滑蛋。' } },
        { conversation_id: 'conversation-1', run_id: nextRunId, message_id: assistant.id, part_id: 'retry-text-1' },
      ));
      return {
        conversation_id: 'conversation-1',
        message: {
          ...assistant,
          content: '重试成功：今晚推荐番茄滑蛋。',
          parts: [{ id: 'retry-text-1', type: 'text', text: '重试成功：今晚推荐番茄滑蛋。' }],
          status: 'completed',
        },
        run: {
          id: nextRunId,
          agent_key: 'workspace_orchestrator',
          intent: 'general_chat',
          status: 'completed',
          model: 'rules',
          created_at: '2026-12-04T00:00:02Z',
        },
        events: [],
        included: { result_cards: [], drafts: [], approvals: [] },
      };
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    await flushAsync();

    const retryButton = rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-message-retry-btn') as HTMLButtonElement;
    expect(retryButton).not.toBeNull();
    expect(retryButton.textContent).toContain('重试');

    await act(async () => {
      retryButton.click();
    });
    await flushAsync();

    expect(retrySpy).toHaveBeenCalledTimes(1);
    expect(retrySpy).toHaveBeenCalledWith(
      'run-failed-retryable',
      expect.objectContaining({ client_run_id: expect.stringMatching(/^agent_run-/) }),
      expect.any(Object),
    );
    expect(rendered.container.textContent).toContain('重试成功：今晚推荐番茄滑蛋。');
    expect(rendered.container.querySelector('.ai-desktop-view .ai-message-status-strip')).toBeNull();
    rendered.unmount();
  });

  it('does not restore duplicate draft text when a persisted server run fails mid-stream', async () => {
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (payload, handlers) => {
      const runId = payload.client_run_id ?? 'agent_run-persisted-fail';
      const assistant = assistantMessageForRun('conversation-1', runId, 'assistant-persisted-fail');
      handlers?.onTimelineEvent?.(timelineEvent(
        1,
        'message.created',
        { message: assistant },
        { conversation_id: 'conversation-1', run_id: runId, message_id: assistant.id },
      ));
      throw new ApiError({ status: 500, detail: '上游模型连接超时', path: '/api/ai/chat/stream', payload: { detail: '上游模型连接超时' } });
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();

    const textarea = rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea.text-input') as HTMLTextAreaElement;
    changeInput(textarea, '帮我规划本周晚餐');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('.ai-desktop-view form.ai-composer')
        ?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    expect(rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea.text-input')?.value).toBe('');
    expect(rendered.container.querySelector('.ai-desktop-view .ai-message-retry-btn')).not.toBeNull();
    rendered.unmount();
  });

  it('does not leak retry failure banner across conversations when user switches away while retry is in flight', async () => {
    const convA = conversation({ id: 'conversation-1', title: '会话 A' });
    const convB = conversation({ id: 'conversation-2', title: '会话 B' });
    vi.spyOn(api, 'getAiMessages').mockImplementation(async (conversationId) => (
      messagesSnapshot(
        conversationId === 'conversation-1'
          ? [
            {
              id: 'assistant-failed-a',
              conversation_id: 'conversation-1',
              role: 'assistant',
              content: '会话 A 失败',
              content_type: 'parts',
              parts: [{ id: 'part-a', type: 'text', text: '会话 A 失败' }],
              run_id: 'run-failed-a',
              status: 'failed',
              metadata: {},
              created_at: '2026-12-04T00:00:01Z',
            },
          ]
          : [],
        conversationId,
      )
    ));

    let rejectRetry!: (reason: unknown) => void;
    vi.spyOn(api, 'streamRetryAiRun').mockImplementation(() => new Promise<AiChatResponse>((_resolve, reject) => {
      rejectRetry = reject;
    }));

    const rendered = await renderWithQuery(<AiWorkspace conversations={[convA, convB]} isLoading={false} />);
    await flushAsync();
    await flushAsync();

    const retryButton = rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-message-retry-btn') as HTMLButtonElement;
    await act(async () => {
      retryButton.click();
    });

    const convBButton = Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-desktop-view .ai-conversation-main'))
      .find((button) => button.closest('.ai-conversation-item')?.getAttribute('data-conversation-id') === 'conversation-2');
    await act(async () => {
      convBButton?.click();
    });
    await flushAsync();

    await act(async () => {
      rejectRetry(new ApiError({
        status: 409,
        detail: '当前会话已有进行中的任务',
        path: '/api/ai/runs/run-failed-a/retry/stream',
        payload: { detail: '当前会话已有进行中的任务' },
      }));
    });
    await flushAsync();

    expect(rendered.container.querySelector('.ai-plan-feedback.tone-danger')).toBeNull();
    rendered.unmount();
  });

  it('keeps visible messages and renders a non-blocking refresh error banner when background refetch fails', async () => {
    const conv = conversation({ id: 'conv-refetch', last_run_status: 'completed' });
    let callCount = 0;
    vi.spyOn(api, 'getAiMessages').mockImplementation(async () => {
      callCount += 1;
      if (callCount === 1) {
        return {
          conversation_id: 'conv-refetch',
          snapshot_sequence: 1,
          messages: [
            {
              id: 'msg-visible-1',
              conversation_id: 'conv-refetch',
              role: 'assistant',
              content: '今晚建议吃清炒时蔬。',
              content_type: 'parts',
              parts: [{ id: 'part-visible-1', type: 'text', text: '今晚建议吃清炒时蔬。' }],
              status: 'completed',
              metadata: {},
              created_at: '2026-12-04T00:00:01Z',
            },
          ],
        };
      }
      throw new Error('网络暂时抖动');
    });

    const rendered = await renderWithQuery(<AiWorkspace familyId="family-1" conversations={[conv]} isLoading={false} />);
    await flushAsync();
    expect(rendered.container.textContent).toContain('今晚建议吃清炒时蔬。');

    await act(async () => {
      await rendered.queryClient.invalidateQueries({ queryKey: queryKeys.aiMessages('conv-refetch') });
    });
    await flushAsync();

    expect(rendered.container.textContent).toContain('今晚建议吃清炒时蔬。');
    expect(rendered.container.querySelector('.ai-message-refresh-error')?.textContent).toContain('历史消息刷新失败');
    expect(rendered.container.querySelector('.ai-message-load-error')).toBeNull();
    rendered.unmount();
  });

  it('updates family-scoped query caches consistently with non-empty familyId on visibility and thinking-tier changes', async () => {
    const conv = conversation({
      id: 'conv-scoped-1',
      family_id: 'fam-1',
      visibility: 'private',
      context: { thinking_tier: 'standard' },
    });
    vi.spyOn(api, 'getAiStatus').mockResolvedValue({
      configured: true,
      enabled: true,
      supports_vision: true,
      status: 'ready',
      detail: 'AI 已就绪',
      available_thinking_tiers: ['fast', 'standard', 'deep'],
      default_thinking_tier: 'standard',
      capabilities: {
        llm: 'available',
        embedding: 'available',
        rerank: 'available',
        image_generation: 'available',
        stt: 'available',
        tts: 'available',
      },
    });
    vi.spyOn(api, 'getAiMessages').mockResolvedValue({
      conversation_id: 'conv-scoped-1',
      snapshot_sequence: 3,
      messages: [],
    });
    vi.spyOn(api, 'updateAiConversationThinkingTier').mockResolvedValue({
      ...conv,
      context: { thinking_tier: 'deep' },
    });

    const rendered = await renderWithQuery(<AiWorkspace familyId="fam-1" conversations={[conv]} isLoading={false} />);
    rendered.queryClient.setQueryData(scopeFamilyQueryKey('fam-1', queryKeys.aiConversations), [conv]);
    await flushAsync();

    const scopedMessages = rendered.queryClient.getQueryData(
      scopeFamilyQueryKey('fam-1', queryKeys.aiMessages('conv-scoped-1')),
    );
    expect(scopedMessages).toMatchObject({ conversation_id: 'conv-scoped-1', snapshot_sequence: 3 });

    const trigger = rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-thinking-tier-trigger');
    expect(trigger).not.toBeNull();
    await act(async () => {
      trigger?.click();
    });
    await flushAsync();
    const deepOption = Array.from(document.querySelectorAll<HTMLButtonElement>('.ai-thinking-tier-option'))
      .find((item) => item.textContent?.includes('深度'));
    expect(deepOption).toBeTruthy();
    await act(async () => {
      deepOption?.click();
    });
    await flushAsync();

    const updatedScopedList = rendered.queryClient.getQueryData<AiConversation[]>(
      scopeFamilyQueryKey('fam-1', queryKeys.aiConversations),
    );
    expect(updatedScopedList?.[0]?.context?.thinking_tier).toBe('deep');
    rendered.unmount();
  });

  it('persists preferred thinking tier per familyId:userId across new conversations and validates against available tiers', async () => {
    window.localStorage.clear();
    try {
      const user = {
        id: 'user-pref-1',
        username: 'linran',
        display_name: '林然',
        avatar_seed: 'linran',
        role: 'owner' as const,
      };
      const conv = conversation({
        id: 'conv-pref-1',
        family_id: 'fam-pref-1',
        visibility: 'private',
        context: { thinking_tier: 'standard' },
      });
      const getAiStatusSpy = vi.spyOn(api, 'getAiStatus').mockResolvedValue({
        configured: true,
        enabled: true,
        supports_vision: true,
        status: 'ready',
        detail: 'AI 已就绪',
        available_thinking_tiers: ['fast', 'standard', 'deep'],
        default_thinking_tier: 'standard',
        capabilities: {
          llm: 'available',
          embedding: 'available',
          rerank: 'available',
          image_generation: 'available',
          stt: 'available',
          tts: 'available',
        },
      });
      vi.spyOn(api, 'getAiMessages').mockResolvedValue({
        conversation_id: 'conv-pref-1',
        snapshot_sequence: 1,
        messages: [],
      });
      vi.spyOn(api, 'updateAiConversationThinkingTier').mockResolvedValue({
        ...conv,
        context: { thinking_tier: 'fast' },
      });
      const streamSpy = vi.spyOn(api, 'streamChatAi').mockImplementation(async (_payload, handlers) => {
        const response: AiChatResponse = {
          conversation_id: 'conv-pref-new',
          message: {
            id: 'msg-pref-new',
            conversation_id: 'conv-pref-new',
            role: 'assistant',
            content: '好的',
            content_type: 'parts',
            parts: [{ id: 'p-1', type: 'text', text: '好的' }],
            run_id: 'run-pref-new',
            status: 'completed',
            metadata: {},
            created_at: '2026-12-11T08:00:00Z',
          },
          run: {
            id: 'run-pref-new',
            agent_key: 'workspace_orchestrator',
            intent: 'general_chat',
            status: 'completed',
            model: 'fast-model',
            created_at: '2026-12-11T08:00:00Z',
          },
          events: [],
          included: { result_cards: [], drafts: [], approvals: [] },
        };
        handlers?.onResponse?.(response);
        return response;
      });

      const rendered = await renderWithQuery(
        <AiWorkspace familyId="fam-pref-1" currentUser={user} conversations={[conv]} isLoading={false} />,
      );
      await flushAsync();

      const trigger = rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-thinking-tier-trigger');
      expect(trigger).not.toBeNull();
      await act(async () => {
        trigger?.click();
      });
      await flushAsync();
      const fastOption = Array.from(document.querySelectorAll<HTMLButtonElement>('.ai-thinking-tier-option'))
        .find((item) => item.textContent?.includes('快速'));
      expect(fastOption).toBeTruthy();
      await act(async () => {
        fastOption?.click();
      });
      await flushAsync();

      expect(window.localStorage.getItem('culina:ai-preferred-thinking-tier:fam-pref-1:user-pref-1')).toBe('fast');

      // Start a new conversation -> must keep 'fast' rather than resetting to 'standard'.
      const newBtn = Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-desktop-view button'))
        .find((btn) => btn.textContent?.includes('新会话'));
      expect(newBtn).toBeTruthy();
      await act(async () => {
        newBtn?.click();
      });
      await flushAsync();

      const triggerAfterNew = rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-thinking-tier-trigger');
      expect(triggerAfterNew?.textContent).toContain('快速');

      const textarea = rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view textarea');
      expect(textarea).not.toBeNull();
      await act(async () => {
        if (textarea) {
          changeInput(textarea, '查一下库存');
        }
      });
      const form = textarea?.closest('form');
      await act(async () => {
        form?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      });
      await flushAsync();
      expect(streamSpy).toHaveBeenCalledWith(
        expect.objectContaining({ thinking_tier: 'fast' }),
        expect.anything(),
      );
      rendered.unmount();

      // Another family must NOT inherit fam-pref-1's persisted preference.
      const otherFamily = await renderWithQuery(
        <AiWorkspace familyId="fam-pref-2" currentUser={user} conversations={[]} isLoading={false} />,
      );
      await flushAsync();
      const otherTrigger = otherFamily.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-thinking-tier-trigger');
      expect(otherTrigger?.textContent).toContain('标准');
      otherFamily.unmount();

      // If 'fast' is no longer in available_thinking_tiers for fam-pref-1, fall back to 'standard'.
      getAiStatusSpy.mockResolvedValue({
        configured: true,
        enabled: true,
        supports_vision: true,
        status: 'ready',
        detail: 'AI 已就绪',
        available_thinking_tiers: ['standard', 'deep'],
        default_thinking_tier: 'standard',
        capabilities: {
          llm: 'available',
          embedding: 'available',
          rerank: 'available',
          image_generation: 'available',
          stt: 'available',
          tts: 'available',
        },
      });
      const restricted = await renderWithQuery(
        <AiWorkspace familyId="fam-pref-1" currentUser={user} conversations={[]} isLoading={false} />,
      );
      await flushAsync();
      const restrictedTrigger = restricted.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-thinking-tier-trigger');
      expect(restrictedTrigger?.textContent).toContain('标准');
      restricted.unmount();
    } finally {
      window.localStorage.clear();
    }
  });

  it('syncs /ai/:conversationId route without pending-* leaks, preserves cold-start route target, prevents +new bounce, and handles 404', async () => {
    const conv1 = conversation({ id: 'conv-1', title: '第一会话', prompt: '第一会话' });
    const conv2 = conversation({ id: 'conv-2', title: '目标会话', prompt: '目标会话' });
    vi.spyOn(api, 'getAiMessages').mockImplementation(async (convId) => {
      if (convId === 'conv-missing') {
        throw new ApiError({ status: 404, detail: 'not found', path: `/api/ai/conversations/${convId}/messages`, payload: {} });
      }
      return messagesSnapshot([], convId);
    });
    const syncSpy = vi.fn();
    const pendingStream = deferred<AiChatResponse>();
    vi.spyOn(api, 'streamChatAi').mockReturnValue(pendingStream.promise);

    // Cold-start on conv-2 must keep conv-2 active even when conv-1 is first in conversations.
    const rendered = await renderWithQuery(
      <AiWorkspace
        conversations={[conv1, conv2]}
        isLoading={false}
        routeConversationId="conv-2"
        onSyncConversationUrl={syncSpy}
      />,
    );
    await flushAsync();
    expect(rendered.container.querySelector('.ai-desktop-view .ai-conversation-item.active')?.textContent).toContain('目标会话');

    // Clicking + 新会话 clears URL to null without snapping back to conv-2.
    const findNewChatButton = () => Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-desktop-view button'))
      .find((btn) => btn.textContent?.includes('新会话'));
    await act(async () => {
      findNewChatButton()?.click();
    });
    await flushAsync();
    expect(syncSpy).toHaveBeenCalledWith(null);

    // Sending in a new conversation creates pending-* locally, which must NEVER be synced to URL.
    syncSpy.mockClear();
    const textarea = rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view .ai-composer textarea') as HTMLTextAreaElement;
    changeInput(textarea, '晚上吃什么');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('.ai-desktop-view form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();
    expect(syncSpy).not.toHaveBeenCalled();

    // Clicking + 新会话 again while the pending stream is still in-flight, then letting the stream settle
    // must NOT pull the user back out of the new conversation.
    await act(async () => {
      findNewChatButton()?.click();
    });
    await flushAsync();
    await act(async () => {
      pendingStream.resolve({
        conversation_id: 'conv-created-3',
        message: {
          id: 'msg-created-3',
          conversation_id: 'conv-created-3',
          role: 'assistant',
          content: '推荐清蒸鲈鱼',
          content_type: 'parts',
          parts: [{ id: 'p-1', type: 'text', text: '推荐清蒸鲈鱼' }],
          run_id: 'run-created-3',
          status: 'completed',
          metadata: {},
          created_at: '2026-08-24T04:00:00Z',
        },
        run: {
          id: 'run-created-3',
          agent_key: 'assistant',
          intent: 'general_chat',
          status: 'completed',
          model: 'rules',
          created_at: '2026-08-24T04:00:00Z',
        },
        events: [],
        included: { result_cards: [], drafts: [], approvals: [] },
      });
    });
    await flushAsync();
    expect(rendered.container.querySelector('.ai-desktop-view .ai-conversation-item.active')).toBeNull();
    rendered.unmount();

    // Cold-start on a 404 route replaces URL cleanly and displays neutral notice.
    const missingSyncSpy = vi.fn();
    const missingRendered = await renderWithQuery(
      <AiWorkspace
        conversations={[]}
        isLoading={false}
        routeConversationId="conv-missing"
        onSyncConversationUrl={missingSyncSpy}
      />,
    );
    await flushAsync();
    expect(missingSyncSpy).toHaveBeenCalledWith(null);
    expect(missingRendered.container.textContent).toContain('该会话不存在或无权访问');
    missingRendered.unmount();
  });

  it('unlocks hydrated running messages containing pending approvals when no stream or server run is active', async () => {
    const pending = approval({ run_id: 'run-hydrated-stale' });
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([
      {
        id: 'msg-hydrated-running',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '草稿已准备好',
        content_type: 'parts',
        parts: [
          { id: 'text-hydrated', type: 'text', text: '草稿已准备好' },
          { id: 'approval-hydrated', type: 'approval_request', approval: pending },
        ],
        run_id: 'run-hydrated-stale',
        status: 'running',
        metadata: {},
        created_at: '2026-08-24T04:00:00Z',
      },
    ]));

    const rendered = await renderWithQuery(
      <AiWorkspace
        conversations={[conversation({ last_run_status: 'completed' })]}
        isLoading={false}
      />,
    );
    await flushAsync();
    await vi.waitFor(() => {
      expect(rendered.container.querySelector('.ai-desktop-view .ai-approval-actions .solid-button')).not.toBeNull();
    });
    expect(rendered.container.textContent).not.toContain('草稿生成中，完成后即可确认…');
    rendered.unmount();
  });

  it('invalidates revertible operations bar even when an operation_result card carries only ai_conversation cache scope', async () => {
    const revertibleSpy = vi.spyOn(api, 'getAiConversationRevertibleOperations').mockResolvedValue({
      server_now: '2026-08-24T04:00:00Z',
      items: [],
    });
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([]));
    vi.spyOn(api, 'streamChatAi').mockImplementation(async (_payload, handlers) => {
      const card: AiResultCard = {
        id: 'card-revertible-only-conv',
        type: 'operation_result',
        title: '已自动执行',
        data: {
          draft_id: 'draft-1',
          operation_id: 'op-1',
          result_status: 'completed',
          execution_mode: 'policy_auto',
          operation_status: 'completed',
          execution_explanation: '已完成',
          revert_availability: 'available',
          revertible_until: '2026-08-24T05:00:00Z',
          revert_blocked_code: null,
          server_now: '2026-08-24T04:00:00Z',
          entities: [],
          cache_scopes: ['ai_conversation'],
        },
      };
      handlers?.onTimelineEvent?.({
        event_id: 'evt-card-1',
        conversation_id: 'conversation-1',
        run_id: 'run-rev-scope',
        message_id: 'msg-rev-scope',
        sequence: 1,
        event_type: 'part.appended',
        operation: 'append',
        payload: {
          part: {
            id: 'part-card-1',
            type: 'result_card',
            card,
          },
        },
        is_terminal: false,
      });
      return {
        conversation_id: 'conversation-1',
        message: {
          id: 'msg-rev-scope',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '已完成',
          content_type: 'parts',
          parts: [{ id: 'part-card-1', type: 'result_card', card }],
          run_id: 'run-rev-scope',
          status: 'completed',
          metadata: {},
          created_at: '2026-08-24T04:00:00Z',
        },
        run: {
          id: 'run-rev-scope',
          agent_key: 'assistant',
          intent: 'general_chat',
          status: 'completed',
          model: 'rules',
          created_at: '2026-08-24T04:00:00Z',
        },
        events: [],
        included: { result_cards: [card], drafts: [], approvals: [] },
      };
    });

    const rendered = await renderWithQuery(<AiWorkspace conversations={[conversation()]} isLoading={false} />);
    await flushAsync();
    const initialCalls = revertibleSpy.mock.calls.length;

    const textarea = rendered.container.querySelector<HTMLTextAreaElement>('.ai-desktop-view .ai-composer textarea') as HTMLTextAreaElement;
    changeInput(textarea, '收藏番茄炒蛋');
    await act(async () => {
      rendered.container.querySelector<HTMLFormElement>('.ai-desktop-view form.ai-composer')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await flushAsync();

    expect(revertibleSpy.mock.calls.length).toBeGreaterThan(initialCalls);
    rendered.unmount();
  });

  it('keeps the first conversation selected and syncs URL cleanly under React.StrictMode mount', async () => {
    const conv1 = conversation({ id: 'conv-strict-1', title: '缓存首条会话', prompt: '缓存首条会话' });
    vi.spyOn(api, 'getAiMessages').mockResolvedValue(messagesSnapshot([], 'conv-strict-1'));
    const syncCalls: Array<string | null> = [];

    function StrictHarness() {
      const [routeConvId, setRouteConvId] = React.useState<string | null>(null);
      return (
        <React.StrictMode>
          <AiWorkspace
            conversations={[conv1]}
            isLoading={false}
            routeConversationId={routeConvId}
            onSyncConversationUrl={(nextId) => {
              syncCalls.push(nextId);
              setRouteConvId(nextId);
            }}
          />
        </React.StrictMode>
      );
    }

    const rendered = await renderWithQuery(<StrictHarness />);
    await flushAsync();
    expect(syncCalls).toEqual(['conv-strict-1']);
    expect(rendered.container.querySelector('.ai-desktop-view .ai-conversation-item.active')?.textContent).toContain('缓存首条会话');
    rendered.unmount();
  });
});
