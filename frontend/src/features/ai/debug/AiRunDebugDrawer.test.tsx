import React from 'react';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../../api/client';
import type { AiRunLLMExchangeResponse, AiRunTraceTreeResponse } from '../../../api/types';
import { AiRunDebugDrawer, type AiDebugReasoningEntry } from './AiRunDebugDrawer';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const traceTree: AiRunTraceTreeResponse = {
  runId: 'run-debug-1',
  traceId: 'trace-debug-1',
  status: 'completed',
  tree: [
    {
      id: 'span-run',
      runId: 'run-debug-1',
      conversationId: 'conversation-1',
      traceId: 'trace-debug-1',
      spanId: 'span-run',
      parentSpanId: null,
      spanType: 'run',
      name: 'workspace_orchestrator',
      status: 'completed',
      roundIndex: null,
      attemptIndex: null,
      startedAt: '2026-06-28T00:00:00Z',
      endedAt: '2026-06-28T00:00:03Z',
      durationMs: 3000,
      inputSummary: { status: 'running', agentRounds: 1 },
      outputSummary: { status: 'completed', toolCallCount: 1, draftCount: 0 },
      errorCode: null,
      errorMessage: null,
      exceptionType: null,
      payload: {},
      children: [
        {
          id: 'span-tool',
          runId: 'run-debug-1',
          conversationId: 'conversation-1',
          traceId: 'trace-debug-1',
          spanId: 'span-tool',
          parentSpanId: 'span-run',
          spanType: 'tool_call',
          name: 'ingredient.search',
          status: 'completed',
          roundIndex: 1,
          attemptIndex: null,
          startedAt: '2026-06-28T00:00:01Z',
          endedAt: '2026-06-28T00:00:02Z',
          durationMs: 120,
          inputSummary: {
            inputKeys: ['query', 'limit'],
            sideEffect: 'read',
            permission: 'member',
            requiresConfirmation: false,
          },
          outputSummary: { status: 'completed', outputKeys: ['items'], cardCount: 0 },
          errorCode: null,
          errorMessage: null,
          exceptionType: null,
          payload: {},
          children: [],
        },
      ],
    },
  ],
};

const llmExchanges: AiRunLLMExchangeResponse = {
  runId: 'run-debug-1',
  traceId: 'trace-debug-1',
  exchanges: [
    {
      id: 'exchange-1',
      runId: 'run-debug-1',
      conversationId: 'conversation-1',
      traceId: 'trace-debug-1',
      spanId: 'span-tool',
      providerRound: 1,
      attemptIndex: 1,
      mode: 'tools',
      model: 'gpt-test',
      requestToolCount: 1,
      requestToolNames: ['ingredient.search'],
      responseToolCallCount: 1,
      responseToolCallNames: ['ingredient.search'],
      payloadIncluded: false,
      requestMessages: [],
      requestTools: [],
      requestOptions: {},
      requestOriginalDigest: 'request-original',
      requestOriginalBytes: 100,
      requestDigest: 'request',
      requestBytes: 80,
      requestTruncated: false,
      responseMessage: {},
      responseText: null,
      responseToolCalls: [],
      streamChunks: [],
      responseOriginalDigest: 'response-original',
      responseOriginalBytes: 100,
      responseDigest: 'response',
      responseBytes: 80,
      responseTruncated: false,
      inputTokens: 100,
      outputTokens: 20,
      totalTokens: 120,
      cachedTokens: 0,
      estimatedCostUsd: null,
      tokenUsage: { totalTokens: 120 },
      status: 'completed',
      errorCode: null,
      errorMessage: null,
      startedAt: '2026-06-28T00:00:00Z',
      endedAt: '2026-06-28T00:00:01Z',
      durationMs: 800,
    },
  ],
};

async function renderDrawer(props: { onClose?: () => void; reasoningEntries?: AiDebugReasoningEntry[] } = {}) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const onClose = props.onClose ?? vi.fn();
  let root: Root | null = null;
  await act(async () => {
    root = createRoot(container);
    root.render(
      <QueryClientProvider client={queryClient}>
        <AiRunDebugDrawer
          runId="run-debug-1"
          open
          onClose={onClose}
          reasoningEntries={props.reasoningEntries}
        />
      </QueryClientProvider>,
    );
  });
  await flushQueries();
  return {
    container: document.body,
    onClose,
    unmount: () => {
      act(() => {
        root?.unmount();
        container.remove();
      });
    },
  };
}

async function flushQueries(times = 2) {
  for (let index = 0; index < times; index += 1) {
    await act(async () => {
      await Promise.resolve();
      await new Promise((resolve) => window.setTimeout(resolve, 0));
    });
  }
}

async function waitForText(container: HTMLElement, text: string) {
  for (let index = 0; index < 20; index += 1) {
    if (container.textContent?.includes(text)) return;
    await flushQueries(1);
  }
  expect(container.textContent).toContain(text);
}

describe('AiRunDebugDrawer', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    document.body.innerHTML = '';
  });

  it('keeps tool and model details connected in the timeline', async () => {
    vi.spyOn(api, 'getAiRunTraceTree').mockResolvedValue(traceTree);
    const exchangesSpy = vi.spyOn(api, 'getAiRunLlmExchanges').mockResolvedValue(llmExchanges);
    const detailSpy = vi.spyOn(api, 'getAiRunLlmExchange').mockResolvedValue({
      ...llmExchanges.exchanges[0],
      payloadIncluded: true,
      requestMessages: [{ role: 'user', content: '番茄还有吗' }],
      requestTools: [{ type: 'function', function: { name: 'ingredient.search', parameters: { type: 'object' } } }],
      requestOptions: {},
      responseMessage: {},
      responseToolCalls: [{ name: 'ingredient.search', args: { query: '番茄', limit: 5 } }],
    });

    const rendered = await renderDrawer();

    expect(rendered.container.textContent).toContain('执行概览');
    expect(rendered.container.textContent).toContain('文本用量');
    expect(rendered.container.textContent).toContain('触发条件');
    expect(rendered.container.textContent).toContain('执行结果');
    expect(rendered.container.textContent).toContain('工具处理：搜索食材');
    expect(rendered.container.textContent).toContain('触发信息');
    expect(exchangesSpy).toHaveBeenCalledWith('run-debug-1', expect.objectContaining({ includePayload: false, signal: expect.any(AbortSignal) }));
    expect(detailSpy).not.toHaveBeenCalled();

    const modelSummary = Array.from(rendered.container.querySelectorAll('summary')).find((summary) => summary.textContent?.includes('模型处理 1 · 第 1 轮处理'));
    expect(modelSummary).toBeTruthy();
    await act(async () => {
      modelSummary?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    await flushQueries();

    expect(rendered.container.textContent).toContain('可用处理方式 1');
    expect(rendered.container.textContent).toContain('AI 生成的操作 1');
    expect(rendered.container.textContent).toContain('AI 生成的操作');
    expect(detailSpy).not.toHaveBeenCalled();

    const rawRequestSummary = Array.from(rendered.container.querySelectorAll('summary')).find((summary) => summary.textContent === '请求消息');
    expect(rawRequestSummary).toBeTruthy();
    await act(async () => {
      rawRequestSummary?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });
    await waitForText(rendered.container, '番茄还有吗');

    expect(detailSpy).toHaveBeenCalledWith('run-debug-1', 'exchange-1', { signal: expect.any(AbortSignal) });
    expect(rendered.container.textContent).toContain('番茄还有吗');
    expect(rendered.container.querySelector('.ai-debug-node-token-row')).toBeNull();

    rendered.unmount();
  });

  it('pins an alert summary above the timeline when a run step fails', async () => {
    const failedTree: AiRunTraceTreeResponse = {
      ...traceTree,
      status: 'failed',
      tree: [
        {
          ...traceTree.tree[0],
          status: 'failed',
          errorCode: 'tool_timeout',
          errorMessage: '读取采购清单超时',
        },
      ],
    };
    vi.spyOn(api, 'getAiRunTraceTree').mockResolvedValue(failedTree);
    vi.spyOn(api, 'getAiRunLlmExchanges').mockResolvedValue({ ...llmExchanges, exchanges: [] });

    const rendered = await renderDrawer();
    const errorPin = rendered.container.querySelector('.ai-debug-error-pin[role="alert"]');
    expect(errorPin).not.toBeNull();
    expect(errorPin?.textContent).toContain('发现 1 处异常');
    expect(errorPin?.textContent).toContain('读取采购清单超时');
    rendered.unmount();
  });

  it('uses the shared workspace overlay frame and closes from overlay controls', async () => {
    vi.spyOn(api, 'getAiRunTraceTree').mockResolvedValue(traceTree);
    vi.spyOn(api, 'getAiRunLlmExchanges').mockResolvedValue(llmExchanges);
    const onClose = vi.fn();

    const rendered = await renderDrawer({ onClose });

    expect(rendered.container.querySelector('.workspace-overlay-root.ai-debug-drawer-root')).not.toBeNull();
    await act(async () => {
      rendered.container.querySelector<HTMLDivElement>('.workspace-overlay-backdrop')?.click();
    });
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.click();
    });

    expect(onClose).toHaveBeenCalledTimes(2);
    rendered.unmount();
  });

  it('archives raw reasoning entries inside a collapsible debug panel and hides them on 403 permission error', async () => {
    vi.spyOn(api, 'getAiRunTraceTree').mockResolvedValue(traceTree);
    vi.spyOn(api, 'getAiRunLlmExchanges').mockResolvedValue(llmExchanges);

    const reasoningEntries: AiDebugReasoningEntry[] = [
      { id: 'r-1', text: 'Let me check ingredient-e5ae6aa95966 first.', status: 'done', durationMs: 2400 },
      { id: 'r-2', text: 'Now assembling draft payload.', status: 'done', durationMs: 1100 },
    ];
    const rendered = await renderDrawer({ reasoningEntries });

    const panel = rendered.container.querySelector<HTMLDetailsElement>('.ai-debug-reasoning-panel');
    expect(panel).not.toBeNull();
    expect(panel?.querySelector('.ai-debug-reasoning-summary')?.textContent).toContain('模型原始思考（2 段 · 已思考 3.5 秒）');
    expect(panel?.textContent).toContain('ingredient-e5ae6aa95966');
    expect(panel?.textContent).toContain('第 1 段思考');
    expect(panel?.textContent).toContain('第 2 段思考');
    rendered.unmount();

    // Non-owner 403 must NOT reveal archived reasoning entries.
    const forbidden = Object.assign(new Error('Forbidden'), { status: 403, name: 'ApiError' });
    vi.spyOn(api, 'getAiRunTraceTree').mockRejectedValue(forbidden);
    const forbiddenRendered = await renderDrawer({ reasoningEntries });
    expect(forbiddenRendered.container.querySelector('.ai-debug-reasoning-panel')).toBeNull();
    expect(forbiddenRendered.container.textContent).not.toContain('ingredient-e5ae6aa95966');
    forbiddenRendered.unmount();
  });

  it('displays localized auto-execution routing and multi-item policyReasonCodes without truncating', async () => {
    vi.spyOn(api, 'getAiRunTraceTree').mockResolvedValue({
      ...traceTree,
      tree: [
        {
          id: 'span-draft-publish',
          runId: 'run-debug-1',
          traceId: 'trace-debug-1',
          spanId: 'span-draft-publish',
          parentSpanId: null,
          spanType: 'draft_publish',
          name: 'shopping_list',
          status: 'waiting',
          durationMs: 42,
          startedAt: '2026-06-28T00:00:00Z',
          endedAt: '2026-06-28T00:00:00Z',
          inputSummary: { draftType: 'shopping_list', tool: 'shopping.create_draft' },
          // Simulate MySQL 8.4 JSON key ordering: sorted by (len(key), key), which
          // places `policyReasonCodes` (length 17) after shorter keys like `messageId`
          // and `approvalId`. Canonical SUMMARY_KEY_LABELS ordering must keep it visible.
          outputSummary: {
            draftId: 'ai_draft-1',
            messageId: 'ai_msg-1',
            policyKey: 'shopping_list.safe_write',
            approvalId: 'ai_approval-1',
            operationId: 'ai_op-1',
            routeStatus: 'waiting_approval',
            intentClarity: 'explicit_incomplete',
            executionRoute: 'manual_confirmation',
            policyReasonCodes: [
              'intent_not_explicit',
              'source_quote_mismatch',
              'resolution_source_untrusted',
              'batch_limit_exceeded',
            ],
          },
          payload: {},
          errorCode: null,
          errorMessage: null,
          children: [],
        },
      ],
    });
    vi.spyOn(api, 'getAiRunLlmExchanges').mockResolvedValue(llmExchanges);

    const rendered = await renderDrawer();
    const text = rendered.container.textContent ?? '';
    expect(text).toContain('等待人工确认');
    expect(text).toContain('人工确认');
    expect(text).toContain('购物清单安全操作');
    expect(text).toContain('明确指令但缺少参数');
    expect(text).toContain('意图清晰度未达标、原文引用未命中当前消息、实体来源不可信或受限、超出自动执行数量上限');
    rendered.unmount();
  });

  it('computes total duration across root spans instead of initialize, aligns error counts, and formats provider diagnostics', async () => {
    vi.spyOn(api, 'getAiRunTraceTree').mockResolvedValue({
      runId: 'run-debug-1',
      traceId: 'trace-debug-1',
      status: 'failed',
      tree: [
        {
          id: 'span-init',
          runId: 'run-debug-1',
          conversationId: 'conversation-1',
          traceId: 'trace-debug-1',
          spanId: 'span-init',
          parentSpanId: null,
          spanType: 'run',
          name: 'initialize',
          status: 'completed',
          roundIndex: null,
          attemptIndex: null,
          startedAt: '2026-12-09T01:40:52Z',
          endedAt: '2026-12-09T01:40:52Z',
          durationMs: 8,
          inputSummary: {},
          outputSummary: {},
          errorCode: null,
          errorMessage: null,
          exceptionType: null,
          payload: {},
          children: [],
        },
        {
          id: 'span-orch',
          runId: 'run-debug-1',
          conversationId: 'conversation-1',
          traceId: 'trace-debug-1',
          spanId: 'span-orch',
          parentSpanId: null,
          spanType: 'graph_node',
          name: 'orchestrator',
          status: 'failed',
          roundIndex: 1,
          attemptIndex: null,
          startedAt: '2026-12-09T01:40:52Z',
          endedAt: '2026-12-09T01:40:53Z',
          durationMs: 1044,
          inputSummary: { status: 'running', agentRounds: 0 },
          outputSummary: { status: 'failed', cardCount: 0, draftCount: 0, toolCallCount: 0 },
          errorCode: null,
          errorMessage: null,
          exceptionType: null,
          payload: {},
          children: [
            {
              id: 'span-round',
              runId: 'run-debug-1',
              conversationId: 'conversation-1',
              traceId: 'trace-debug-1',
              spanId: 'span-round',
              parentSpanId: 'span-orch',
              spanType: 'orchestrator_round',
              name: 'orchestrator',
              status: 'failed',
              roundIndex: 1,
              attemptIndex: null,
              startedAt: '2026-12-09T01:40:52Z',
              endedAt: '2026-12-09T01:40:53Z',
              durationMs: 939,
              inputSummary: {},
              outputSummary: { status: 'failed' },
              errorCode: 'orchestrator_failed',
              errorMessage: 'family_model_provider_response_invalid (reason=non_sse_invalid_json, http_status=200, content_type=text/html)',
              exceptionType: null,
              payload: {},
              children: [],
            },
          ],
        },
      ],
    });
    vi.spyOn(api, 'getAiRunLlmExchanges').mockResolvedValue({
      ...llmExchanges,
      exchanges: [
        {
          ...llmExchanges.exchanges[0],
          spanId: 'span-round',
          mode: 'stream',
          model: 'deepseek-v4.1-flash',
          status: 'failed',
          errorCode: 'provider_stream_failed',
          errorMessage: 'family_model_provider_response_invalid (reason=non_sse_invalid_json, http_status=200, content_type=text/html)',
          inputTokens: null,
          outputTokens: null,
          totalTokens: null,
          cachedTokens: null,
          tokenUsage: {},
          durationMs: 886,
        },
      ],
    });

    const rendered = await renderDrawer();
    const overview = rendered.container.querySelector('.ai-debug-overview');
    const errorPin = rendered.container.querySelector('.ai-debug-error-pin[role="alert"]');
    expect(overview?.textContent).toContain('总耗时 1.1s');
    expect(overview?.textContent).not.toContain('总耗时 8ms');
    expect(overview?.textContent).toContain('异常 3');
    expect(errorPin?.textContent).toContain('发现 3 处异常');
    expect(errorPin?.textContent).toContain('模型服务返回内容格式异常（上游返回了非 JSON 响应，HTTP 200，Content-Type: text/html）');
    expect(rendered.container.textContent).toContain('初始化处理');
    rendered.unmount();
  });

  it('localizes underscore tool names, permission/sideEffect/IO keys, and renders terminal-run historical waiting spans statically', async () => {
    vi.spyOn(api, 'getAiRunTraceTree').mockResolvedValue({
      runId: 'run-debug-1',
      traceId: 'trace-debug-1',
      status: 'completed',
      tree: [
        {
          id: 'span-run',
          runId: 'run-debug-1',
          conversationId: 'conversation-1',
          traceId: 'trace-debug-1',
          spanId: 'span-run',
          parentSpanId: null,
          spanType: 'run',
          name: 'workspace_orchestrator',
          status: 'completed',
          roundIndex: null,
          attemptIndex: null,
          startedAt: '2026-06-28T00:00:00Z',
          endedAt: '2026-06-28T00:00:02Z',
          durationMs: 2000,
          inputSummary: {},
          outputSummary: { status: 'completed' },
          errorCode: null,
          errorMessage: null,
          exceptionType: null,
          payload: {},
          children: [
            {
              id: 'span-tool-underscore',
              runId: 'run-debug-1',
              conversationId: 'conversation-1',
              traceId: 'trace-debug-1',
              spanId: 'span-tool-underscore',
              parentSpanId: 'span-run',
              spanType: 'tool_call',
              name: 'inventory_read',
              status: 'completed',
              roundIndex: 1,
              attemptIndex: null,
              startedAt: '2026-06-28T00:00:00Z',
              endedAt: '2026-06-28T00:00:01Z',
              durationMs: 120,
              inputSummary: {
                inputKeys: ['query', 'limit'],
                sideEffect: 'draft',
                permission: 'family:read',
                requiresConfirmation: false,
              },
              outputSummary: { status: 'completed', outputKeys: ['items'] },
              errorCode: null,
              errorMessage: null,
              exceptionType: null,
              payload: {},
              children: [],
            },
            {
              id: 'span-hist-waiting',
              runId: 'run-debug-1',
              conversationId: 'conversation-1',
              traceId: 'trace-debug-1',
              spanId: 'span-hist-waiting',
              parentSpanId: 'span-run',
              spanType: 'draft_publish',
              name: 'meal_plan_create_draft',
              status: 'waiting',
              roundIndex: 1,
              attemptIndex: null,
              startedAt: '2026-06-28T00:00:01Z',
              endedAt: '2026-06-28T00:00:02Z',
              durationMs: 50,
              inputSummary: {},
              outputSummary: { status: 'waiting' },
              errorCode: null,
              errorMessage: null,
              exceptionType: null,
              payload: {},
              children: [],
            },
          ],
        },
      ],
    });
    vi.spyOn(api, 'getAiRunLlmExchanges').mockResolvedValue({ ...llmExchanges, exchanges: [] });

    const rendered = await renderDrawer();
    const overview = rendered.container.querySelector('.ai-debug-overview');
    const text = rendered.container.textContent ?? '';

    const toolSummaryText = rendered.container.querySelector('.ai-debug-tool-run')?.textContent ?? '';
    const stepSummaryText = rendered.container.querySelector('.ai-debug-step-summary')?.textContent ?? '';
    expect(text).toContain('工具处理：查询家庭库存');
    expect(toolSummaryText).toContain('权限：读取家庭数据');
    expect(toolSummaryText).toContain('额外影响：生成草稿');
    expect(toolSummaryText).toContain('涉及输入：关键词、数量上限');
    expect(toolSummaryText).toContain('产生输出：条目列表');
    expect(toolSummaryText).not.toContain('family:read');
    expect(stepSummaryText).not.toContain('family:read');
    // Terminal run must exclude historical waiting spans from active overview count and label statically.
    expect(overview?.textContent).not.toContain('等待 1');
    expect(rendered.container.querySelector('.ai-debug-status-dot.is-historical-waiting')).not.toBeNull();
    expect(text).toContain('曾等待确认');
    rendered.unmount();
  });

  it('localizes approval_wait, approval_resume, human_input_wait, and changeset/operation span names', async () => {
    vi.spyOn(api, 'getAiRunTraceTree').mockResolvedValue({
      runId: 'run-debug-1',
      traceId: 'trace-debug-1',
      status: 'completed',
      tree: [
        {
          id: 'span-run',
          runId: 'run-debug-1',
          conversationId: 'conversation-1',
          traceId: 'trace-debug-1',
          spanId: 'span-run',
          parentSpanId: null,
          spanType: 'run',
          name: 'initialize',
          status: 'completed',
          roundIndex: null,
          attemptIndex: null,
          startedAt: '2026-06-28T00:00:00Z',
          endedAt: '2026-06-28T00:00:04Z',
          durationMs: 4000,
          inputSummary: {},
          outputSummary: {},
          errorCode: null,
          errorMessage: null,
          exceptionType: null,
          payload: {},
          children: [
            {
              id: 'span-aw',
              runId: 'run-debug-1',
              conversationId: 'conversation-1',
              traceId: 'trace-debug-1',
              spanId: 'span-aw',
              parentSpanId: 'span-run',
              spanType: 'approval_wait',
              name: 'changeset.generic_ref_dag',
              status: 'waiting',
              roundIndex: null,
              attemptIndex: null,
              startedAt: '2026-06-28T00:00:01Z',
              endedAt: '2026-06-28T00:00:02Z',
              durationMs: 1000,
              inputSummary: {},
              outputSummary: {},
              errorCode: null,
              errorMessage: null,
              exceptionType: null,
              payload: {},
              children: [],
            },
            {
              id: 'span-ar',
              runId: 'run-debug-1',
              conversationId: 'conversation-1',
              traceId: 'trace-debug-1',
              spanId: 'span-ar',
              parentSpanId: 'span-run',
              spanType: 'approval_resume',
              name: 'meal_log.create',
              status: 'completed',
              roundIndex: null,
              attemptIndex: null,
              startedAt: '2026-06-28T00:00:02Z',
              endedAt: '2026-06-28T00:00:03Z',
              durationMs: 1000,
              inputSummary: {},
              outputSummary: {},
              errorCode: null,
              errorMessage: null,
              exceptionType: null,
              payload: {},
              children: [],
            },
            {
              id: 'span-hi',
              runId: 'run-debug-1',
              conversationId: 'conversation-1',
              traceId: 'trace-debug-1',
              spanId: 'span-hi',
              parentSpanId: 'span-run',
              spanType: 'human_input_wait',
              name: 'human_input-6a0bcdf655f0',
              status: 'waiting',
              roundIndex: null,
              attemptIndex: null,
              startedAt: '2026-06-28T00:00:03Z',
              endedAt: '2026-06-28T00:00:04Z',
              durationMs: 1000,
              inputSummary: {},
              outputSummary: {},
              errorCode: null,
              errorMessage: null,
              exceptionType: null,
              payload: {},
              children: [],
            },
            {
              id: 'span-retry',
              runId: 'run-debug-1',
              conversationId: 'conversation-1',
              traceId: 'trace-debug-1',
              spanId: 'span-retry',
              parentSpanId: 'span-run',
              spanType: 'approval_wait',
              name: 'inventory_intake.apply.retry',
              status: 'waiting',
              roundIndex: null,
              attemptIndex: null,
              startedAt: '2026-06-28T00:00:04Z',
              endedAt: '2026-06-28T00:00:05Z',
              durationMs: 500,
              inputSummary: {},
              outputSummary: {},
              errorCode: null,
              errorMessage: null,
              exceptionType: null,
              payload: {},
              children: [],
            },
            {
              id: 'span-recorded',
              runId: 'run-debug-1',
              conversationId: 'conversation-1',
              traceId: 'trace-debug-1',
              spanId: 'span-recorded',
              parentSpanId: 'span-run',
              spanType: 'approval_resume',
              name: 'recorded_approval_decision',
              status: 'completed',
              roundIndex: null,
              attemptIndex: null,
              startedAt: '2026-06-28T00:00:05Z',
              endedAt: '2026-06-28T00:00:06Z',
              durationMs: 500,
              inputSummary: {},
              outputSummary: {},
              errorCode: null,
              errorMessage: null,
              exceptionType: null,
              payload: {},
              children: [],
            },
          ],
        },
      ],
    });
    vi.spyOn(api, 'getAiRunLlmExchanges').mockResolvedValue({ ...llmExchanges, exchanges: [] });

    const rendered = await renderDrawer();
    const text = rendered.container.textContent ?? '';
    expect(text).toContain('等待用户确认：组合方案单');
    expect(text).toContain('确认后继续：创建餐食记录');
    expect(text).toContain('等待用户确认：重试入库与库存更新');
    expect(text).toContain('确认后继续：记录确认结果');
    expect(text).toContain('等待补充信息');
    expect(text).not.toContain('changeset.generic_ref_dag');
    expect(text).not.toContain('meal_log.create');
    expect(text).not.toContain('inventory_intake.apply.retry');
    expect(text).not.toContain('recorded_approval_decision');
    expect(text).not.toContain('human_input-6a0bcdf655f0');
    rendered.unmount();
  });
});
