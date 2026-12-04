import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  AI_DRAFT_CONTRACT_CAPABILITIES,
  AI_DRAFT_CONTRACTS_HEADER,
  AiStreamIncompleteError,
  aiApi,
  aiOperationRevertConflictFromError,
} from './aiApi';
import { ApiError } from './request';
import { setAccessToken, setAuthenticatedSession } from './request';
import type { AiChatResponse, AiConversationReplay, AiConversationSnapshot, AiTimelineEvent, LoginResponse } from './types';

function streamFrom(text: string) {
  return new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(new TextEncoder().encode(text));
      controller.close();
    },
  });
}

function sseBlock(event: string, data: unknown) {
  const dataLines = JSON.stringify(data, null, 2)
    .split('\n')
    .map((line) => `data: ${line}`)
    .join('\n');
  return `event: ${event}\n${dataLines}\n\n`;
}

const emptyChatResponse: AiChatResponse = {
  conversation_id: 'conversation-1',
  message: {
    id: 'message-1',
    conversation_id: 'conversation-1',
    role: 'assistant',
    content: '完成',
    content_type: 'parts',
    parts: [{ id: 'part-1', type: 'text', text: '完成' }],
    run_id: 'run-1',
    status: 'completed',
    metadata: {},
    created_at: '2026-05-30T00:00:00Z',
  },
  run: {
    id: 'run-1',
    agent_key: 'workspace_orchestrator',
    intent: 'workspace_orchestrator',
    status: 'completed',
    model: 'fake',
    created_at: '2026-05-30T00:00:00Z',
  },
  events: [],
  included: { result_cards: [], drafts: [], approvals: [] },
};

const refreshedSession: LoginResponse = {
  access_token: 'fresh-access-token',
  user: {
    id: 'user-a',
    username: 'owner',
    display_name: 'Owner',
    avatar_seed: 'Owner',
  },
  membership: {
    id: 'membership-a',
    family_id: 'family-a',
    user_id: 'user-a',
    role: 'Owner',
    status: 'active',
  },
  family: {
    id: 'family-a',
    name: '测试家庭',
    motto: '',
    location: '',
    food_preferences: [],
    food_avoidances: [],
    created_at: '2026-08-24T00:00:00Z',
    updated_at: '2026-08-24T00:00:00Z',
    ai_recommendations: [],
  },
};

const otherSession: LoginResponse = {
  ...refreshedSession,
  access_token: 'other-access-token',
  user: {
    ...refreshedSession.user,
    id: 'user-b',
    username: 'other-owner',
  },
  membership: {
    ...refreshedSession.membership,
    id: 'membership-b',
    family_id: 'family-b',
    user_id: 'user-b',
  },
  family: {
    ...refreshedSession.family,
    id: 'family-b',
    name: '另一个家庭',
  },
};

function jsonResponse(body: unknown = {}) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });
}

function operationProjection(overrides: Record<string, unknown> = {}) {
  return {
    draft_id: 'draft-1',
    operation_id: 'operation-1',
    result_status: 'completed',
    execution_mode: 'policy_auto',
    operation_status: 'completed',
    execution_explanation: '已完成',
    revert_availability: 'available',
    revertible_until: '2026-08-24T10:15:00Z',
    revert_blocked_code: null,
    server_now: '2026-08-24T10:00:00Z',
    entities: [{ id: 'food-1', label: '番茄' }],
    cache_scopes: ['food', 'ai_conversation'],
    ...overrides,
  };
}

function operationResultCard(projection = operationProjection()) {
  return {
    id: 'card-1',
    type: 'operation_result',
    title: '操作已完成',
    data: {
      ...projection,
      actionSummary: '已完成',
      entityCount: 1,
      entityCountLabel: '1 项',
      workspaceLabel: '食物',
      workspaceHint: '可前往食物查看',
    },
  };
}

function permanentConflictDetail() {
  const projection = operationProjection({
    revert_availability: 'blocked',
    revert_blocked_code: 'revert_target_changed',
  });
  return {
    code: 'revert_target_changed',
    message: '目标已变化',
    projection,
    result_card: operationResultCard(projection),
    cache_scopes: projection.cache_scopes,
    server_now: projection.server_now,
    replayed: false,
  };
}

function lastFetchHeaders(fetchSpy: { mock: { calls: unknown[][] } }) {
  const init = fetchSpy.mock.calls.at(-1)?.[1] as RequestInit | undefined;
  return new Headers(init?.headers);
}

async function invokeAiMethod(method: typeof CAPABILITY_METHODS[number]) {
  switch (method) {
    case 'getAiConversations':
      return aiApi.getAiConversations();
    case 'updateAiConversationVisibility':
      return aiApi.updateAiConversationVisibility('conversation-1', 'family');
    case 'updateAiConversationThinkingTier':
      return aiApi.updateAiConversationThinkingTier('conversation-1', 'deep');
    case 'chatAi':
      return aiApi.chatAi({ message: '你好' });
    case 'retryAiRun':
      return aiApi.retryAiRun('run-1');
    case 'getAiMessages':
      return aiApi.getAiMessages('conversation-1');
    case 'recordAiRecommendationSelection':
      return aiApi.recordAiRecommendationSelection('message-1', {
        part_id: 'part-1',
        card_id: 'card-1',
        entity_id: 'entity-1',
        food_plan_item_id: 'plan-1',
      });
    case 'createAiInventoryOperationDraft':
      return aiApi.createAiInventoryOperationDraft('message-1', {
        part_id: 'part-1',
        card_id: 'card-1',
        item_id: 'item-1',
        action: 'consume',
      });
    case 'getPendingAiApprovals':
      return aiApi.getPendingAiApprovals('conversation-1');
    case 'decideAiApproval':
      return aiApi.decideAiApproval('conversation-1', 'approval-1', {
        decision: 'approved',
        draft_version: 1,
        values: { draft: {} },
      });
    case 'respondAiHumanInput':
      return aiApi.respondAiHumanInput('conversation-1', 'human-input-1', {
        selected_option_ids: ['option-1'],
      });
    default: {
      const _exhaustive: never = method;
      throw new Error(`Unhandled method ${_exhaustive}`);
    }
  }
}

async function invokeAiStream(method: typeof STREAM_METHODS[number]) {
  switch (method) {
    case 'streamChatAi':
      return aiApi.streamChatAi({ message: '你好' });
    case 'streamAiApprovalDecision':
      return aiApi.streamAiApprovalDecision('conversation-1', 'approval-1', {
        decision: 'approved',
        draft_version: 1,
        values: { draft: {} },
      });
    case 'streamAiHumanInputResponse':
      return aiApi.streamAiHumanInputResponse('conversation-1', 'human-input-1', {
        selected_option_ids: ['option-1'],
      });
    default: {
      const _exhaustive: never = method;
      throw new Error(`Unhandled stream method ${_exhaustive}`);
    }
  }
}

const CAPABILITY_METHODS = [
  'getAiConversations',
  'updateAiConversationVisibility',
  'updateAiConversationThinkingTier',
  'chatAi',
  'retryAiRun',
  'getAiMessages',
  'recordAiRecommendationSelection',
  'createAiInventoryOperationDraft',
  'getPendingAiApprovals',
  'decideAiApproval',
  'respondAiHumanInput',
] as const;

const STREAM_METHODS = [
  'streamChatAi',
  'streamAiApprovalDecision',
  'streamAiHumanInputResponse',
] as const;

describe('aiApi', () => {
  afterEach(() => {
    setAccessToken(null);
    vi.restoreAllMocks();
  });

  it('refreshes and retries an unauthorized stream with cookies included', async () => {
    setAccessToken('expired-access-token');
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const path = String(input);
      if (path.endsWith('/api/auth/refresh')) {
        return jsonResponse(refreshedSession);
      }
      const authorization = new Headers(init?.headers).get('Authorization');
      if (authorization === 'Bearer expired-access-token') {
        return new Response(null, { status: 401 });
      }
      return new Response(streamFrom(sseBlock('response', emptyChatResponse)), { status: 200 });
    });

    await expect(aiApi.streamChatAi({ message: '你好' })).resolves.toEqual(emptyChatResponse);

    expect(fetchSpy.mock.calls).toHaveLength(3);
    expect(fetchSpy.mock.calls.every(([, init]) => init?.credentials === 'include')).toBe(true);
    expect(new Headers(fetchSpy.mock.calls[2]?.[1]?.headers).get('Authorization'))
      .toBe('Bearer fresh-access-token');
  });

  it('stops consuming a stream after the authenticated identity changes', async () => {
    let streamController: ReadableStreamDefaultController<Uint8Array> | undefined;
    const delayedStream = new ReadableStream<Uint8Array>({
      start(controller) {
        streamController = controller;
      },
    });
    setAuthenticatedSession(refreshedSession);
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(delayedStream, { status: 200 }),
    );

    const streamRequest = aiApi.streamChatAi({ message: '你好' });
    const rejection = expect(streamRequest).rejects.toThrow('认证身份已切换');
    await vi.waitFor(() => expect(fetchSpy).toHaveBeenCalledOnce());
    await Promise.resolve();
    await Promise.resolve();
    setAuthenticatedSession(otherSession);
    streamController?.enqueue(new TextEncoder().encode(sseBlock('response', emptyChatResponse)));
    streamController?.close();

    await rejection;
  });

  it('keeps consuming a stream when only the same identity access token rotates', async () => {
    let streamController: ReadableStreamDefaultController<Uint8Array> | undefined;
    const delayedStream = new ReadableStream<Uint8Array>({
      start(controller) {
        streamController = controller;
      },
    });
    setAuthenticatedSession(refreshedSession);
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(delayedStream, { status: 200 }),
    );

    const streamRequest = aiApi.streamChatAi({ message: '你好' });
    await vi.waitFor(() => expect(fetchSpy).toHaveBeenCalledOnce());
    await Promise.resolve();
    await Promise.resolve();
    setAuthenticatedSession({
      ...refreshedSession,
      access_token: 'rotated-access-token',
    });
    streamController?.enqueue(new TextEncoder().encode(sseBlock('response', emptyChatResponse)));
    streamController?.close();

    await expect(streamRequest).resolves.toEqual(emptyChatResponse);
  });

  it('test_cancel_ai_run_uses_post_path', async () => {
    const cancellation = {
      outcome: 'cancelled',
      request: {
        run_id: 'run-1',
        status: 'applied',
        requested_at: '2026-07-23T00:00:00Z',
        resolved_at: '2026-07-23T00:00:01Z',
      },
      run: { ...emptyChatResponse.run, status: 'cancelled' },
      events: [],
    };
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(jsonResponse(cancellation));

    await expect(aiApi.cancelAiRun('run-1')).resolves.toEqual(cancellation);

    expect(String(fetchSpy.mock.calls[0]?.[0])).toContain('/api/ai/runs/run-1/cancel');
    expect((fetchSpy.mock.calls[0]?.[1] as RequestInit | undefined)?.method).toBe('POST');
  });

  it('test_get_ai_run_cancellation_uses_get_path', async () => {
    const cancellation = {
      outcome: 'cancel_requested',
      request: {
        run_id: 'run-1',
        status: 'requested',
        requested_at: '2026-07-23T00:00:00Z',
        resolved_at: null,
      },
      run: { ...emptyChatResponse.run, status: 'cancelling' },
      events: [],
    };
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(jsonResponse(cancellation));

    await expect(aiApi.getAiRunCancellation('run-1')).resolves.toEqual(cancellation);

    expect(String(fetchSpy.mock.calls[0]?.[0])).toContain('/api/ai/runs/run-1/cancellation');
    expect((fetchSpy.mock.calls[0]?.[1] as RequestInit | undefined)?.method ?? 'GET').toBe('GET');
  });

  it('posts an idempotent operation revert request', async () => {
    const response = {
      projection: operationProjection({ result_status: 'reverted', operation_status: 'reverted' }),
      result_card: operationResultCard(),
      cache_scopes: ['food', 'ai_conversation'],
      server_now: '2026-08-24T10:00:00Z',
      replayed: false,
    };
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(jsonResponse(response));

    await expect(aiApi.revertAiOperation('operation/1', { client_request_id: 'request-1' }))
      .resolves.toEqual(response);

    expect(fetchSpy).toHaveBeenCalledWith(
      expect.stringContaining('/api/ai/operations/operation%2F1/revert'),
      expect.objectContaining({ method: 'POST', body: JSON.stringify({ client_request_id: 'request-1' }) }),
    );
  });

  it('accepts only complete permanent revert conflicts', () => {
    const blockedProjection = operationProjection({
      revert_availability: 'blocked',
      revert_blocked_code: 'revert_target_changed',
    });
    const detail = {
      code: 'revert_target_changed',
      message: '目标已变化',
      projection: blockedProjection,
      result_card: operationResultCard(blockedProjection),
      cache_scopes: blockedProjection.cache_scopes,
      server_now: blockedProjection.server_now,
      replayed: false,
    };
    const permanent = new ApiError({ status: 409, detail: '目标已变化', path: '/api/ai/operations/operation-1/revert', payload: { detail } });
    const recipeBlockedProjection = operationProjection({
      revert_availability: 'blocked',
      revert_blocked_code: 'revert_target_changed',
      cache_scopes: ['recipe', 'food', 'ai_conversation'],
    });
    const recipeDetail = {
      ...detail,
      projection: recipeBlockedProjection,
      result_card: operationResultCard(recipeBlockedProjection),
      cache_scopes: recipeBlockedProjection.cache_scopes,
    };
    const recipePermanent = new ApiError({ status: 409, detail: '目标已变化', path: '/api/ai/operations/operation-1/revert', payload: { detail: recipeDetail } });
    const unknownScopeProjection = {
      ...blockedProjection,
      cache_scopes: ['not-a-scope'],
    };
    const unknownScope = new ApiError({
      status: 409,
      detail: '目标已变化',
      path: '/api/ai/operations/operation-1/revert',
      payload: {
        detail: {
          ...detail,
          projection: unknownScopeProjection,
          result_card: {
            ...detail.result_card,
            data: unknownScopeProjection,
          },
          cache_scopes: ['not-a-scope'],
        },
      },
    });
    const incomplete = new ApiError({ status: 409, detail: '目标已变化', path: '/api/ai/operations/operation-1/revert', payload: { detail: { ...detail, projection: { draft_id: 'draft-1' } } } });
    const transient = new ApiError({ status: 503, detail: '稍后重试', path: '/api/ai/operations/operation-1/revert', payload: { detail } });
    const unsupportedCode = new ApiError({ status: 409, detail: '不可撤销', path: '/api/ai/operations/operation-1/revert', payload: { detail: { ...detail, code: 'operation_not_revertible' } } });

    expect(aiOperationRevertConflictFromError(permanent)).toEqual(detail);
    expect(aiOperationRevertConflictFromError(recipePermanent)).toEqual(recipeDetail);
    expect(aiOperationRevertConflictFromError(unknownScope)).toBeNull();
    expect(aiOperationRevertConflictFromError(incomplete)).toBeNull();
    expect(aiOperationRevertConflictFromError(transient)).toBeNull();
    expect(aiOperationRevertConflictFromError(unsupportedCode)).toBeNull();
  });

  it.each([
    ['result status', (detail: ReturnType<typeof permanentConflictDetail>) => ({
      ...detail,
      result_card: {
        ...detail.result_card,
        data: { ...detail.result_card.data, result_status: 'failed' },
      },
    })],
    ['entity list', (detail: ReturnType<typeof permanentConflictDetail>) => ({
      ...detail,
      result_card: {
        ...detail.result_card,
        data: { ...detail.result_card.data, entities: [{ id: 'food-1', label: '旧番茄' }] },
      },
    })],
    ['top-level scopes', (detail: ReturnType<typeof permanentConflictDetail>) => ({
      ...detail,
      cache_scopes: ['ai_conversation'],
    })],
    ['card scopes', (detail: ReturnType<typeof permanentConflictDetail>) => ({
      ...detail,
      result_card: {
        ...detail.result_card,
        data: { ...detail.result_card.data, cache_scopes: ['ai_conversation'] },
      },
    })],
    ['card server time', (detail: ReturnType<typeof permanentConflictDetail>) => ({
      ...detail,
      result_card: {
        ...detail.result_card,
        data: { ...detail.result_card.data, server_now: '2026-08-24T10:00:01Z' },
      },
    })],
    ['top-level server time', (detail: ReturnType<typeof permanentConflictDetail>) => ({
      ...detail,
      server_now: '2026-08-24T10:00:01Z',
    })],
    ['blocked code', (detail: ReturnType<typeof permanentConflictDetail>) => ({
      ...detail,
      code: 'revert_dependency_exists',
    })],
  ])('rejects permanent conflicts with mismatched canonical %s', (_label, mismatch) => {
    const detail = mismatch(permanentConflictDetail());
    const error = new ApiError({
      status: 409,
      detail: detail.message,
      path: '/api/ai/operations/operation-1/revert',
      payload: { detail },
    });

    expect(aiOperationRevertConflictFromError(error)).toBeNull();
  });

  it.each(CAPABILITY_METHODS)('%s sends both recipe-cook capabilities', async (method) => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(jsonResponse(method === 'chatAi' || method === 'retryAiRun' || method === 'respondAiHumanInput' ? emptyChatResponse : method === 'getAiConversations' ? [] : method === 'getAiMessages' ? [] : method === 'getPendingAiApprovals' ? [] : method === 'updateAiConversationVisibility' || method === 'updateAiConversationThinkingTier' ? {
      id: 'conversation-1',
      owner_user_id: 'user-1',
      owner_display_name: '小林',
      visibility: 'family',
      is_owner: true,
      context: { thinking_tier: 'deep' },
    } : method === 'recordAiRecommendationSelection' || method === 'createAiInventoryOperationDraft' ? emptyChatResponse.message : { status: 'ok' }));

    await invokeAiMethod(method);

    expect(lastFetchHeaders(fetchSpy).get(AI_DRAFT_CONTRACTS_HEADER))
      .toBe('recipe_cook_operation.v1,recipe_cook_operation.v2,changeset_bundle.v1');
  });

  it.each(STREAM_METHODS)('%s sends capability on every stream connection', async (method) => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(streamFrom(sseBlock('response', emptyChatResponse)), { status: 200 }),
    );

    await invokeAiStream(method);

    expect(lastFetchHeaders(fetchSpy).get(AI_DRAFT_CONTRACTS_HEADER))
      .toBe('recipe_cook_operation.v1,recipe_cook_operation.v2,changeset_bundle.v1');
  });

  it('parses streamed events with multi-line data fields', async () => {
    const response: AiChatResponse = {
      conversation_id: 'conversation-1',
      message: {
        id: 'message-1',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '完成',
        content_type: 'parts',
        parts: [{ id: 'part-1', type: 'text', text: '完成' }],
        run_id: 'run-1',
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
      run: {
        id: 'run-1',
        agent_key: 'general_chat_agent',
        intent: 'general_chat',
        status: 'completed',
        model: 'fake',
        created_at: '2026-05-30T00:00:00Z',
      },
      events: [],
      included: { result_cards: [], drafts: [], approvals: [] },
    };
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(streamFrom(sseBlock('response', response)), { status: 200 }));

    await expect(aiApi.streamChatAi({ message: '你好' })).resolves.toEqual(response);
  });

  it('delivers persisted operation results through the canonical timeline callback', async () => {
    const persistedPart = {
      message_id: 'message-1',
      conversation_id: 'conversation-1',
      run_id: 'run-1',
      part: {
        id: 'part-operation-1',
        type: 'result_card',
        card: operationResultCard(),
      },
    };
    const timelineEvent = {
      event_id: 'timeline-event-1', sequence: 1, conversation_id: 'conversation-1',
      event_type: 'part.appended', message_id: 'message-1', part_id: persistedPart.part.id,
      payload: { part: persistedPart.part }, is_terminal: false,
    };
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(
      streamFrom(`${sseBlock('timeline', timelineEvent)}${sseBlock('response', emptyChatResponse)}`),
      { status: 200 },
    ));
    const onTimelineEvent = vi.fn();

    await expect(aiApi.streamChatAi({ message: '收藏番茄' }, { onTimelineEvent })).resolves.toEqual(emptyChatResponse);

    expect(onTimelineEvent).toHaveBeenCalledWith(timelineEvent);
  });

  it('sends image attachments in streamed chat payloads', async () => {
    const response: AiChatResponse = {
      conversation_id: 'conversation-1',
      message: {
        id: 'message-1',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '我看到了这张图片。',
        content_type: 'parts',
        parts: [{ id: 'part-1', type: 'text', text: '我看到了这张图片。' }],
        run_id: 'run-1',
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
      run: {
        id: 'run-1',
        agent_key: 'workspace_orchestrator',
        intent: 'workspace_orchestrator',
        status: 'completed',
        model: 'fake',
        created_at: '2026-05-30T00:00:00Z',
      },
      events: [],
      included: { result_cards: [], drafts: [], approvals: [] },
    };
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(streamFrom(sseBlock('response', response)), { status: 200 }));

    await aiApi.streamChatAi({
      message: '',
      attachments: [{ type: 'image', media_id: 'media-image-1', client_attachment_id: 'local-image-1' }],
    });

    expect(JSON.parse(String(fetchSpy.mock.calls[0]?.[1]?.body))).toEqual({
      message: '',
      attachments: [{ type: 'image', media_id: 'media-image-1', client_attachment_id: 'local-image-1' }],
    });
  });

  it('fetches AI run observability endpoints', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith('/api/ai/runs/run-1/trace')) {
        return new Response(JSON.stringify({ runId: 'run-1', traceId: 'trace-1', status: 'completed', spans: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.endsWith('/api/ai/runs/run-1/trace/tree')) {
        return new Response(JSON.stringify({ runId: 'run-1', traceId: 'trace-1', status: 'completed', tree: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.endsWith('/api/ai/runs/run-1/llm-exchanges')) {
        return new Response(JSON.stringify({ runId: 'run-1', traceId: 'trace-1', exchanges: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.endsWith('/api/ai/runs/run-1/llm-exchanges?includePayload=false')) {
        return new Response(JSON.stringify({ runId: 'run-1', traceId: 'trace-1', exchanges: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.endsWith('/api/ai/runs/run-1/llm-exchanges/exchange-1')) {
        return new Response(JSON.stringify({
          id: 'exchange-1',
          runId: 'run-1',
          traceId: 'trace-1',
          spanId: 'span-1',
          providerRound: 1,
          attemptIndex: 1,
          mode: 'tools',
          model: 'fake',
          requestToolCount: 0,
          requestToolNames: [],
          responseToolCallCount: 0,
          responseToolCallNames: [],
          payloadIncluded: true,
          requestMessages: [],
          requestTools: [],
          requestOptions: {},
          requestOriginalDigest: '',
          requestOriginalBytes: 0,
          requestDigest: '',
          requestBytes: 0,
          requestTruncated: false,
          responseMessage: {},
          responseText: null,
          responseToolCalls: [],
          streamChunks: [],
          responseOriginalDigest: '',
          responseOriginalBytes: 0,
          responseDigest: '',
          responseBytes: 0,
          responseTruncated: false,
          tokenUsage: {},
          status: 'completed',
          startedAt: '2026-05-30T00:00:00Z',
          durationMs: 0,
        }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response('not found', { status: 404 });
    });

    await expect(aiApi.getAiRunTrace('run-1')).resolves.toEqual({ runId: 'run-1', traceId: 'trace-1', status: 'completed', spans: [] });
    await expect(aiApi.getAiRunTraceTree('run-1')).resolves.toEqual({ runId: 'run-1', traceId: 'trace-1', status: 'completed', tree: [] });
    await expect(aiApi.getAiRunLlmExchanges('run-1')).resolves.toEqual({ runId: 'run-1', traceId: 'trace-1', exchanges: [] });
    await expect(aiApi.getAiRunLlmExchanges('run-1', { includePayload: false })).resolves.toEqual({ runId: 'run-1', traceId: 'trace-1', exchanges: [] });
    await expect(aiApi.getAiRunLlmExchange('run-1', 'exchange-1')).resolves.toMatchObject({ id: 'exchange-1', payloadIncluded: true });
    expect(fetchSpy.mock.calls.map((call) => String(call[0]))).toEqual([
      expect.stringContaining('/api/ai/runs/run-1/trace'),
      expect.stringContaining('/api/ai/runs/run-1/trace/tree'),
      expect.stringContaining('/api/ai/runs/run-1/llm-exchanges'),
      expect.stringContaining('/api/ai/runs/run-1/llm-exchanges?includePayload=false'),
      expect.stringContaining('/api/ai/runs/run-1/llm-exchanges/exchange-1'),
    ]);
  });

  it('streams approval decisions through the shared SSE parser', async () => {
    const response: AiChatResponse = {
      conversation_id: 'conversation-1',
      message: {
        id: 'message-1',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '已继续处理。',
        content_type: 'parts',
        parts: [{ id: 'part-1', type: 'text', text: '已继续处理。' }],
        run_id: 'run-1',
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
      run: {
        id: 'run-1',
        agent_key: 'workspace_orchestrator',
        intent: 'multi_skill',
        status: 'completed',
        model: 'fake',
        created_at: '2026-05-30T00:00:00Z',
      },
      events: [],
      included: { result_cards: [], drafts: [], approvals: [] },
    };
    const progress = {
      id: 'event-1',
      run_id: 'run-1',
      type: 'tool',
      internal_code: 'shopping.create_draft',
      user_message: '生成「购物清单确认表单」',
      status: 'completed',
      created_at: '2026-05-30T00:00:00Z',
    };
    const part = { id: 'activity-event-1', type: 'run_activity' as const, activity: progress };
    const messagePart = { message_id: 'message-1', conversation_id: 'conversation-1', run_id: 'run-1', part };
    const delta = { message_id: 'message-1', conversation_id: 'conversation-1', run_id: 'run-1', part_id: 'part-1', delta: '已继续处理。' };
    const fetchSpy = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValue(new Response(streamFrom(`${sseBlock('message_part', messagePart)}${sseBlock('progress', progress)}${sseBlock('message_delta', delta)}${sseBlock('response', response)}`), { status: 200 }));
    const progressSpy = vi.fn();
    const partSpy = vi.fn();
    const timelineSpy = vi.fn();
    const deltaSpy = vi.fn();

    await expect(
      aiApi.streamAiApprovalDecision(
        'conversation-1',
        'approval-1',
        { decision: 'approved', draft_version: 1, values: { draft: {} } },
        { onProgress: progressSpy, onTimelineEvent: timelineSpy, onMessagePart: partSpy, onMessageDelta: deltaSpy },
      ),
    ).resolves.toEqual(response);
    expect(String(fetchSpy.mock.calls[0]?.[0])).toContain('/api/ai/conversations/conversation-1/approvals/approval-1/decision/stream');
    expect(partSpy).not.toHaveBeenCalled();
    expect(deltaSpy).not.toHaveBeenCalled();
    expect(progressSpy).toHaveBeenCalledWith(progress);
    expect(timelineSpy).not.toHaveBeenCalled();
  });

  it('parses streamed cooking assistant audio events', async () => {
    const response: AiChatResponse = {
      conversation_id: 'conversation-1',
      message: {
        id: 'message-1',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '收到。',
        content_type: 'parts',
        parts: [{ id: 'part-1', type: 'text', text: '收到。' }],
        run_id: 'run-1',
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
      run: {
        id: 'run-1',
        agent_key: 'workspace_orchestrator',
        intent: 'recipe_cook',
        status: 'completed',
        model: 'fake',
        created_at: '2026-05-30T00:00:00Z',
      },
      events: [],
      included: { result_cards: [], drafts: [], approvals: [] },
    };
    const audioStart = { content_type: 'audio/pcm', format: 'pcm16', sample_rate: 24000, channels: 1 };
    const audioDelta = { audio: 'ZmFrZS1hdWRpbw==', sequence: 1 };
    const audioDone = { sequence: 1 };
    const audioError = { message: '语音播报失败', code: 'model_usage_capability_limit_exceeded' };
    const audioTrace = { stage: 'tts_segment_commit', elapsed_ms: 120, segment_sequence: 1 };
    const messageDelta = { delta: '收' };
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(streamFrom(
      `${sseBlock('assistant_audio_start', audioStart)}${sseBlock('assistant_audio_trace', audioTrace)}${sseBlock('message_delta', messageDelta)}${sseBlock('assistant_audio_delta', audioDelta)}${sseBlock('assistant_audio_done', audioDone)}${sseBlock('assistant_audio_error', audioError)}${sseBlock('response', response)}`,
    ), { status: 200 }));
    const startSpy = vi.fn();
    const messageDeltaSpy = vi.fn();
    const deltaSpy = vi.fn();
    const doneSpy = vi.fn();
    const errorSpy = vi.fn();
    const traceSpy = vi.fn();

    await expect(
      aiApi.streamCookingAssistantVoiceAi(
        { message: '下一步', subject: { source: 'recipe_cook_page' } },
        {
          onAssistantAudioStart: startSpy,
          onMessageDelta: messageDeltaSpy,
          onAssistantAudioDelta: deltaSpy,
          onAssistantAudioDone: doneSpy,
          onAssistantAudioError: errorSpy,
          onAssistantAudioTrace: traceSpy,
          acceptUnsequencedMessageEvents: true,
        },
      ),
    ).resolves.toEqual(response);
    expect(startSpy).toHaveBeenCalledWith(audioStart);
    expect(traceSpy).toHaveBeenCalledWith(audioTrace);
    expect(messageDeltaSpy).toHaveBeenCalledWith(messageDelta);
    expect(deltaSpy).toHaveBeenCalledWith(audioDelta);
    expect(doneSpy).toHaveBeenCalledWith(audioDone);
    expect(errorSpy).toHaveBeenCalledWith(audioError);
  });


  it('patches AI conversation visibility', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({
      id: 'conversation-1',
      owner_user_id: 'user-1',
      owner_display_name: '小林',
      visibility: 'family',
      is_owner: true,
    }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
    await aiApi.updateAiConversationVisibility('conversation-1', 'family');
    expect(fetchSpy).toHaveBeenCalledWith(
      expect.stringContaining('/api/ai/conversations/conversation-1/visibility'),
      expect.objectContaining({ method: 'PATCH', body: JSON.stringify({ visibility: 'family' }) }),
    );
  });

  it('ignores unsequenced legacy message events in the shared SSE parser', async () => {
    const response: AiChatResponse = {
      conversation_id: 'conversation-1',
      message: {
        id: 'message-1',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '已按你的补充继续处理。',
        content_type: 'parts',
        parts: [{ id: 'part-1', type: 'text', text: '已按你的补充继续处理。' }],
        run_id: 'run-1',
        status: 'completed',
        metadata: {},
        created_at: '2026-05-30T00:00:00Z',
      },
      run: {
        id: 'run-1',
        agent_key: 'workspace_orchestrator',
        intent: 'workspace_orchestrator',
        status: 'completed',
        model: 'fake',
        created_at: '2026-05-30T00:00:00Z',
      },
      events: [],
      included: { result_cards: [], drafts: [], approvals: [] },
    };
    const progress = {
      id: 'event-1',
      run_id: 'run-1',
      type: 'tool',
      internal_code: 'inventory.read_available_items',
      user_message: '调用「可用库存」',
      status: 'completed',
      created_at: '2026-05-30T00:00:00Z',
    };
    const part = { id: 'activity-event-1', type: 'run_activity' as const, activity: progress };
    const messagePart = { message_id: 'message-1', conversation_id: 'conversation-1', run_id: 'run-1', part };
    const delta = { message_id: 'message-1', conversation_id: 'conversation-1', run_id: 'run-1', part_id: 'part-1', delta: '已按你的补充继续处理。' };
    const fetchSpy = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValue(new Response(streamFrom(`${sseBlock('message_part', messagePart)}${sseBlock('progress', progress)}${sseBlock('message_delta', delta)}${sseBlock('response', response)}`), { status: 200 }));
    const progressSpy = vi.fn();
    const partSpy = vi.fn();
    const deltaSpy = vi.fn();

    await expect(
      aiApi.streamAiHumanInputResponse(
        'conversation-1',
        'human-input-1',
        { selected_option_ids: ['three-days'], text: '三天' },
        { onProgress: progressSpy, onMessagePart: partSpy, onMessageDelta: deltaSpy },
      ),
    ).resolves.toEqual(response);
    expect(String(fetchSpy.mock.calls[0]?.[0])).toContain('/api/ai/conversations/conversation-1/human-input/human-input-1/response/stream');
    expect(partSpy).not.toHaveBeenCalled();
    expect(progressSpy).toHaveBeenCalledWith(progress);
    expect(deltaSpy).not.toHaveBeenCalled();
  });

  it('parses canonical timeline SSE ids and dispatches one timeline event', async () => {
    const timelineEvent: AiTimelineEvent = {
      event_id: 'timeline-2',
      conversation_id: 'conversation-1',
      run_id: 'run-1',
      message_id: 'message-1',
      sequence: 2,
      event_type: 'part.delta',
      operation: 'delta',
      part_id: 'text-1',
      payload: { delta: '后' },
      is_terminal: false,
    };
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(
      'id: timeline-2\nevent: timeline\ndata: {"event_id":"timeline-2","conversation_id":"conversation-1","run_id":"run-1","message_id":"message-1","sequence":2,"event_type":"part.delta","operation":"delta","part_id":"text-1","payload":{"delta":"后"}}\n\n'
      + sseBlock('response', emptyChatResponse),
      { status: 200 },
    ));
    const onTimelineEvent = vi.fn();
    const onMessagePart = vi.fn();
    const onMessageDelta = vi.fn();

    await aiApi.streamChatAi({ message: '你好' }, { onTimelineEvent, onMessagePart, onMessageDelta });

    expect(onTimelineEvent).toHaveBeenCalledWith(timelineEvent);
    expect(onMessagePart).not.toHaveBeenCalled();
    expect(onMessageDelta).not.toHaveBeenCalled();
  });

  it('reads snapshot and replay envelopes for canonical history recovery', async () => {
    const snapshot: AiConversationSnapshot = { conversation_id: 'conversation-1', snapshot_sequence: 4, messages: [] };
    const replay: AiConversationReplay = { conversation_id: 'conversation-1', from_sequence: 3, to_sequence: 4, events: [] };
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/events?after_sequence=3')) return jsonResponse(replay);
      return jsonResponse(snapshot);
    });

    await expect(aiApi.getAiMessages('conversation-1')).resolves.toEqual(snapshot);
    await expect(aiApi.getAiConversationEvents('conversation-1', 3)).resolves.toEqual(replay);
    expect(String(fetchSpy.mock.calls[0]?.[0])).toContain('/api/ai/conversations/conversation-1/messages');
    expect(String(fetchSpy.mock.calls[0]?.[0])).not.toContain('format=');
    expect(String(fetchSpy.mock.calls[1]?.[0])).toContain('/api/ai/conversations/conversation-1/events?after_sequence=3');
  });

  it('streams live-tail canonical timeline events with Last-Event-ID, contract headers, and keepalive handling', async () => {
    const deltaEvent: AiTimelineEvent = {
      event_id: 'evt-6',
      conversation_id: 'conversation-1',
      run_id: 'run-1',
      message_id: 'msg-1',
      sequence: 6,
      event_type: 'part.delta',
      operation: 'delta',
      part_id: 'text-1',
      payload: { delta: '流式恢复成功' },
      is_terminal: false,
    };
    const terminalEvent: AiTimelineEvent = {
      event_id: 'evt-7',
      conversation_id: 'conversation-1',
      run_id: 'run-1',
      message_id: 'msg-1',
      sequence: 7,
      event_type: 'run.terminal',
      operation: 'terminal',
      payload: { status: 'completed' },
      is_terminal: true,
    };
    const body = [
      ': keepalive\r\n\r\n',
      `id: evt-6\r\nevent: timeline\r\ndata: ${JSON.stringify(deltaEvent)}\r\n\r\n`,
      `id: evt-7\r\nevent: timeline\r\ndata: ${JSON.stringify(terminalEvent)}\r\n\r\n`,
    ].join('');
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(streamFrom(body), { status: 200 }));
    const received: AiTimelineEvent[] = [];
    const onOpen = vi.fn();

    const result = await aiApi.streamAiConversationEvents('conversation-1', {
      afterSequence: 5,
      lastEventId: 'evt-5',
      follow: true,
      onOpen,
      onTimelineEvent: (event) => received.push(event),
    });

    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(received).toEqual([deltaEvent, terminalEvent]);
    expect(result).toEqual({
      receivedCount: 2,
      lastSequence: 7,
      lastEventId: 'evt-7',
      receivedTerminal: true,
    });
    expect(String(fetchSpy.mock.calls[0]?.[0])).toContain('/api/ai/conversations/conversation-1/events/stream?after_sequence=5&follow=true');
    const headers = lastFetchHeaders(fetchSpy);
    expect(headers.get('Accept')).toBe('text/event-stream');
    expect(headers.get('Last-Event-ID')).toBe('evt-5');
    expect(headers.get(AI_DRAFT_CONTRACTS_HEADER)).toBe(AI_DRAFT_CONTRACT_CAPABILITIES.join(','));
  });

  it('surfaces SSE error frames from streamAiConversationEvents with exact HTTP status', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(
      streamFrom('event: error\ndata: {"detail":"会话不存在","status":404}\n\n'),
      { status: 200 },
    ));

    await expect(
      aiApi.streamAiConversationEvents('conversation-missing', { afterSequence: 0 }),
    ).rejects.toMatchObject({
      status: 404,
      detail: '会话不存在',
    });
  });

  it('throws AiStreamIncompleteError with timeline metadata when POST stream closes without response frame', async () => {
    const timelineEvent: AiTimelineEvent = {
      event_id: 'evt-9',
      conversation_id: 'conversation-1',
      run_id: 'run-9',
      message_id: 'msg-9',
      sequence: 9,
      event_type: 'run.terminal',
      operation: 'terminal',
      payload: { status: 'completed' },
      is_terminal: true,
    };
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(
      streamFrom(`id: evt-9\nevent: timeline\ndata: ${JSON.stringify(timelineEvent)}\n\n`),
      { status: 200 },
    ));

    let caught: unknown = null;
    try {
      await aiApi.streamChatAi({ message: '测试断流' });
    } catch (error) {
      caught = error;
    }

    expect(caught).toBeInstanceOf(AiStreamIncompleteError);
    expect(caught).toMatchObject({
      message: '流式响应缺少最终结果',
      conversationId: 'conversation-1',
      runId: 'run-9',
      lastSequence: 9,
      receivedTerminal: true,
    });
  });
});
