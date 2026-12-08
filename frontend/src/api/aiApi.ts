import { isAiCacheScope } from './aiCacheScopes';
import {
  API_BASE_URL,
  ApiError,
  assertAuthorizedResponseIdentity,
  authorizedFetch,
  isApiError,
  request,
} from './request';
import type {
  AiAutoExecutionPreference,
  AiChangesetCommitConflict,
  AiChangesetCommitConflictItem,
  AiChangesetRevertResponse,
  AiChatAttachment,
  AiChatResponse,
  AiRevertibleOperationsResponse,
  AiRunEvent,
  AiRunSteerResponse,
  AiConversation,
  AiConversationReplay,
  AiConversationSnapshot,
  AiConversationVisibility,
  AiMessage,
  AiMessagePart,
  AiOperationResultEntity,
  AiOperationResultProjection,
  AiOperationRevertConflict,
  AiOperationRevertResponse,
  AiQualityMetrics,
  AiRunCancellationResponse,
  AiRunLLMExchange,
  AiRunLLMExchangeResponse,
  AiStatus,
  AiThinkingTier,
  AiRunTraceResponse,
  AiRunTraceTreeResponse,
  AiTimelineEvent,
  GenerateRecipeDraftPayload,
  GenerateRecipeDraftResponse,
} from './types';

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === 'string';
}

function isOperationResultStatus(value: unknown): value is AiOperationResultProjection['result_status'] {
  return value === 'completed' || value === 'no_change' || value === 'failed' || value === 'reverted';
}

function isOperationExecutionMode(value: unknown): value is AiOperationResultProjection['execution_mode'] {
  return value === 'manual_approval' || value === 'policy_auto' || value === 'policy_no_change';
}

function isOperationStatus(value: unknown): value is NonNullable<AiOperationResultProjection['operation_status']> {
  return value === 'pending' || value === 'completed' || value === 'failed' || value === 'reverted';
}

function isRevertAvailability(value: unknown): value is AiOperationResultProjection['revert_availability'] {
  return value === 'available'
    || value === 'expired'
    || value === 'unsupported'
    || value === 'blocked'
    || value === 'reverted';
}

function isPermanentRevertConflictCode(value: unknown): value is AiOperationRevertConflict['code'] {
  return value === 'revert_target_changed'
    || value === 'revert_dependency_exists'
    || value === 'revert_adapter_version_unsupported';
}

function isAiOperationResultEntity(value: unknown): value is AiOperationResultEntity {
  if (!isRecord(value) || typeof value.id !== 'string' || typeof value.label !== 'string') return false;
  return (
    (value.entityType === undefined || isNullableString(value.entityType))
    &&
    (value.operation === undefined || isNullableString(value.operation))
    && (value.operationLabel === undefined || isNullableString(value.operationLabel))
    && (value.updatedAt === undefined || isNullableString(value.updatedAt))
  );
}

function isAiOperationResultProjection(value: unknown): value is AiOperationResultProjection {
  if (!isRecord(value)) return false;
  return (
    typeof value.draft_id === 'string'
    && isNullableString(value.operation_id)
    && isOperationResultStatus(value.result_status)
    && isOperationExecutionMode(value.execution_mode)
    && (value.operation_status === null || isOperationStatus(value.operation_status))
    && typeof value.execution_explanation === 'string'
    && isRevertAvailability(value.revert_availability)
    && isNullableString(value.revertible_until)
    && isNullableString(value.revert_blocked_code)
    && typeof value.server_now === 'string'
    && Array.isArray(value.entities)
    && value.entities.every(isAiOperationResultEntity)
    && Array.isArray(value.cache_scopes)
    && value.cache_scopes.every(isAiCacheScope)
  );
}

function isOperationResultCard(value: unknown): value is AiOperationRevertResponse['result_card'] & {
  type: 'operation_result';
  data: AiOperationResultProjection;
} {
  return isRecord(value)
    && typeof value.id === 'string'
    && value.type === 'operation_result'
    && typeof value.title === 'string'
    && isAiOperationResultProjection(value.data);
}

function hasSameAiCacheScopes(
  first: readonly AiOperationResultProjection['cache_scopes'][number][],
  second: readonly AiOperationResultProjection['cache_scopes'][number][],
) {
  return first.length === second.length && first.every((scope, index) => scope === second[index]);
}

function hasSameOperationResultEntities(
  first: readonly AiOperationResultEntity[],
  second: readonly AiOperationResultEntity[],
) {
  return first.length === second.length && first.every((entity, index) => {
    const other = second[index];
    return other !== undefined
      && entity.id === other.id
      && entity.label === other.label
      && entity.operation === other.operation
      && entity.operationLabel === other.operationLabel
      && entity.updatedAt === other.updatedAt;
  });
}

function hasSameAiOperationResultProjection(
  first: AiOperationResultProjection,
  second: AiOperationResultProjection,
) {
  return first.draft_id === second.draft_id
    && first.operation_id === second.operation_id
    && first.result_status === second.result_status
    && first.execution_mode === second.execution_mode
    && first.operation_status === second.operation_status
    && first.execution_explanation === second.execution_explanation
    && first.revert_availability === second.revert_availability
    && first.revertible_until === second.revertible_until
    && first.revert_blocked_code === second.revert_blocked_code
    && first.server_now === second.server_now
    && hasSameOperationResultEntities(first.entities, second.entities)
    && hasSameAiCacheScopes(first.cache_scopes, second.cache_scopes);
}

export function aiOperationRevertConflictFromError(error: unknown): AiOperationRevertConflict | null {
  if (!isApiError(error) || error.status !== 409 || !isRecord(error.payload) || !isRecord(error.payload.detail)) {
    return null;
  }
  const detail = error.payload.detail;
  if (
    !isPermanentRevertConflictCode(detail.code)
    || typeof detail.message !== 'string'
    || !isAiOperationResultProjection(detail.projection)
    || !isOperationResultCard(detail.result_card)
    || !Array.isArray(detail.cache_scopes)
    || !detail.cache_scopes.every(isAiCacheScope)
    || typeof detail.server_now !== 'string'
    || typeof detail.replayed !== 'boolean'
    || !hasSameAiOperationResultProjection(detail.projection, detail.result_card.data)
    || !hasSameAiCacheScopes(detail.cache_scopes, detail.projection.cache_scopes)
    || detail.server_now !== detail.projection.server_now
    || detail.projection.revert_availability !== 'blocked'
    || detail.projection.revert_blocked_code !== detail.code
  ) {
    return null;
  }
  return {
    code: detail.code,
    message: detail.message,
    projection: detail.projection,
    result_card: detail.result_card,
    cache_scopes: detail.cache_scopes,
    server_now: detail.server_now,
    replayed: detail.replayed,
  };
}

function parseChangesetCommitConflictItem(value: unknown): AiChangesetCommitConflictItem | null {
  if (!isRecord(value)) return null;
  const draftId = typeof value.draftId === 'string' ? value.draftId : '';
  const draftType = typeof value.draftType === 'string' ? value.draftType : '';
  const code = typeof value.code === 'string' ? value.code : 'changeset_conflict';
  const message = typeof value.message === 'string' ? value.message : '';
  if (!draftId || !message) return null;
  const currentValue = isRecord(value.currentValue)
    ? {
        id: typeof value.currentValue.id === 'string' ? value.currentValue.id : undefined,
        label: typeof value.currentValue.label === 'string' ? value.currentValue.label : undefined,
        summary: typeof value.currentValue.summary === 'string' ? value.currentValue.summary : undefined,
        row_version: typeof value.currentValue.row_version === 'number' ? value.currentValue.row_version : undefined,
        payload: isRecord(value.currentValue.payload) ? value.currentValue.payload : null,
      }
    : null;
  return {
    draftId,
    draftType,
    seq: typeof value.seq === 'number' ? value.seq : undefined,
    code,
    message,
    targetId: typeof value.targetId === 'string' ? value.targetId : undefined,
    operationId: typeof value.operationId === 'string' ? value.operationId : undefined,
    expectedRowVersion: typeof value.expectedRowVersion === 'number' ? value.expectedRowVersion : undefined,
    currentRowVersion: typeof value.currentRowVersion === 'number' ? value.currentRowVersion : undefined,
    currentValue,
    recoveryHint: typeof value.recoveryHint === 'string' ? value.recoveryHint : undefined,
  };
}

export function aiChangesetCommitConflictFromError(error: unknown): AiChangesetCommitConflict | null {
  if (!isApiError(error) || error.status !== 409 || !isRecord(error.payload)) {
    return null;
  }
  const candidate = isRecord(error.payload.detail) ? error.payload.detail : error.payload;
  if (candidate.code !== 'changeset_commit_conflict' || !Array.isArray(candidate.conflicts)) {
    return null;
  }
  const conflicts = candidate.conflicts
    .map(parseChangesetCommitConflictItem)
    .filter((item): item is AiChangesetCommitConflictItem => item !== null);
  const rawChangesetId = candidate.changesetId ?? candidate.changeset_id;
  const rawChangesetVersion = candidate.changesetVersion ?? candidate.changeset_version;
  return {
    code: 'changeset_commit_conflict',
    message: typeof candidate.message === 'string' && candidate.message.trim()
      ? candidate.message
      : '部分条目状态已变化，未写入任何数据。',
    changesetId: typeof rawChangesetId === 'string' ? rawChangesetId : '',
    changesetVersion: typeof rawChangesetVersion === 'number' ? rawChangesetVersion : 1,
    conflicts,
  };
}

export const AI_DRAFT_CONTRACT_CAPABILITIES = [
  'recipe_cook_operation.v1',
  'recipe_cook_operation.v2',
  'changeset_bundle.v1',
] as const;

export const AI_DRAFT_CONTRACTS_HEADER = 'X-Culina-AI-Draft-Contracts';

export function aiContractHeaders(init?: HeadersInit) {
  const headers = new Headers(init);
  headers.set(AI_DRAFT_CONTRACTS_HEADER, AI_DRAFT_CONTRACT_CAPABILITIES.join(','));
  return headers;
}

function aiRequest<T>(path: string, init: RequestInit = {}) {
  return request<T>(path, { ...init, headers: aiContractHeaders(init.headers) });
}

type AiChatPayload = {
  message: string;
  conversation_id?: string;
  client_message_id?: string;
  client_run_id?: string;
  quick_task?: string;
  subject?: Record<string, unknown>;
  attachments?: AiChatAttachment[];
  thinking_tier?: AiThinkingTier;
  persist_history?: boolean;
};
export type AssistantAudioStartEvent = {
  content_type: string;
  format: 'pcm16' | string;
  sample_rate: number;
  channels: number;
  provider?: string;
  model?: string;
};
export type AssistantAudioDeltaEvent = {
  audio: string;
  sequence: number;
};
export type AssistantAudioDoneEvent = {
  sequence: number;
};
export type AssistantAudioErrorEvent = {
  message: string;
  code?: string | null;
};
export type AssistantAudioTraceEvent = {
  stage: string;
  elapsed_ms?: number;
  [key: string]: unknown;
};
export type AiChatStreamHandlers = {
  signal?: AbortSignal;
  onTimelineEvent?: (event: AiTimelineEvent) => void;
  onResponse?: (response: AiChatResponse) => void;
};

// Ephemeral cooking-assistant streams (persist_history: false) do not persist a
// conversation timeline and use their own lightweight streaming callbacks.
export type AiEphemeralStreamHandlers = AiChatStreamHandlers & {
  onProgress?: (event: AiRunEvent | { type: string; internal_code: string; user_message: string; status: AiRunEvent['status'] }) => void;
  onMessageDelta?: (event: { message_id?: string; conversation_id?: string; run_id?: string; part_id?: string; delta: string }) => void;
  onMessagePart?: (event: { message_id?: string; conversation_id?: string; run_id?: string; part: AiMessagePart }) => void;
  onAssistantAudioStart?: (event: AssistantAudioStartEvent) => void;
  onAssistantAudioDelta?: (event: AssistantAudioDeltaEvent) => void;
  onAssistantAudioDone?: (event: AssistantAudioDoneEvent) => void;
  onAssistantAudioError?: (event: AssistantAudioErrorEvent) => void;
  onAssistantAudioTrace?: (event: AssistantAudioTraceEvent) => void;
};
type AiApprovalDecisionPayload = {
  decision: 'approved' | 'rejected';
  draft_version?: number;
  changeset_version?: number;
  values: Record<string, unknown>;
  comment?: string;
};
type AiHumanInputResponsePayload = {
  selected_option_ids?: string[];
  text?: string;
};

export class AiStreamIncompleteError extends Error {
  conversationId: string | null;
  runId: string | null;
  lastSequence: number;
  receivedTerminal: boolean;

  constructor(args: {
    conversationId?: string | null;
    runId?: string | null;
    lastSequence?: number;
    receivedTerminal?: boolean;
    message?: string;
  } = {}) {
    super(args.message ?? '流式响应缺少最终结果');
    this.name = 'AiStreamIncompleteError';
    this.conversationId = args.conversationId ?? null;
    this.runId = args.runId ?? null;
    this.lastSequence = args.lastSequence ?? 0;
    this.receivedTerminal = Boolean(args.receivedTerminal);
  }
}

export type AiTimelineStreamOptions = {
  afterSequence?: number;
  lastEventId?: string | null;
  follow?: boolean;
  limit?: number;
  signal?: AbortSignal;
  onTimelineEvent?: (event: AiTimelineEvent) => void;
  onOpen?: () => void;
  onKeepalive?: () => void;
};

export type AiTimelineStreamResult = {
  receivedCount: number;
  lastSequence: number;
  lastEventId: string | null;
  receivedTerminal: boolean;
};

type ParsedSseFrame = {
  eventId: string;
  event: string;
  dataText: string;
};

async function throwHttpStreamError(response: Response, url: string, fallback: string): Promise<never> {
  let errorPayload: unknown = null;
  try {
    errorPayload = await response.json();
  } catch {
    errorPayload = null;
  }
  const detail = isRecord(errorPayload)
    ? typeof errorPayload.detail === 'string'
      ? errorPayload.detail
      : isRecord(errorPayload.detail) && typeof errorPayload.detail.message === 'string'
        ? errorPayload.detail.message
        : response.statusText || fallback
    : response.statusText || fallback;
  throw new ApiError({
    status: response.status,
    detail,
    path: url,
    payload: errorPayload,
  });
}

function parseSseFrame(block: string): ParsedSseFrame | null {
  const lines = block.split('\n');
  let eventId = '';
  let event = 'message';
  const dataLines: string[] = [];
  for (const line of lines) {
    if (!line || line.startsWith(':')) continue;
    if (line.startsWith('id:')) {
      eventId = line.slice(3).trim();
    } else if (line.startsWith('event:')) {
      event = line.slice(6).trim();
    } else if (line.startsWith('data:')) {
      dataLines.push(line.replace(/^data: ?/, ''));
    }
  }
  if (dataLines.length === 0) return null;
  return {
    eventId,
    event,
    dataText: dataLines.join('\n'),
  };
}

function extractTimelineEventFromSse(event: string, data: unknown, eventId: string): AiTimelineEvent | null {
  const record = isRecord(data) ? data : null;
  const timelinePayload = record?.timeline_event ?? (event === 'timeline' ? data : null);
  if (!timelinePayload || !isRecord(timelinePayload)) return null;
  const timelineEvent = {
    ...timelinePayload,
    event_id: typeof timelinePayload.event_id === 'string' && timelinePayload.event_id
      ? timelinePayload.event_id
      : eventId,
    is_terminal: Boolean(timelinePayload.is_terminal),
  } as AiTimelineEvent;
  if (!timelineEvent.event_id || typeof timelineEvent.sequence !== 'number') return null;
  return timelineEvent;
}

function throwSseErrorFrame(url: string, data: unknown, fallback: string): never {
  const errorPayload = data && typeof data === 'object' ? data as { detail?: unknown; status?: unknown } : {};
  const detailMessage = typeof errorPayload.detail === 'string'
    ? errorPayload.detail
    : isRecord(errorPayload.detail) && typeof errorPayload.detail.message === 'string'
      ? errorPayload.detail.message
      : fallback;
  throw new ApiError({
    status: Number(errorPayload.status) || 500,
    detail: detailMessage,
    path: url,
    payload: data,
  });
}

function isSseCommentBlock(block: string): boolean {
  const lines = block.split('\n').filter((line) => line.length > 0);
  return lines.length > 0 && lines.every((line) => line.startsWith(':'));
}

async function readSseFrames(
  response: Response,
  onFrame: (frame: ParsedSseFrame) => void,
  fallbackErrorMessage: string,
  onComment?: () => void,
): Promise<void> {
  if (!response.body) {
    throw new Error(response.statusText || fallbackErrorMessage);
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let streamCompleted = false;
  try {
    while (true) {
      const { done, value } = await reader.read();
      assertAuthorizedResponseIdentity(response);
      buffer += decoder.decode(value ?? new Uint8Array(), { stream: !done });
      buffer = buffer.replace(/\r\n/g, '\n');
      const blocks = buffer.split('\n\n');
      buffer = blocks.pop() ?? '';
      for (const block of blocks) {
        const trimmed = block.trim();
        if (!trimmed) continue;
        const frame = parseSseFrame(block);
        if (frame) {
          onFrame(frame);
        } else if (isSseCommentBlock(block)) {
          onComment?.();
        }
      }
      if (done) {
        streamCompleted = true;
        break;
      }
    }
    const trailing = buffer.replace(/\r/g, '\n').trim();
    if (trailing) {
      const normalizedTrailing = buffer.replace(/\r/g, '\n');
      const frame = parseSseFrame(normalizedTrailing);
      if (frame) {
        onFrame(frame);
      } else if (isSseCommentBlock(normalizedTrailing)) {
        onComment?.();
      }
    }
    assertAuthorizedResponseIdentity(response);
  } finally {
    if (!streamCompleted) {
      try {
        await reader.cancel();
      } catch {
        // Ignore cancellation errors on already closed or aborted streams.
      }
    }
    try {
      reader.releaseLock();
    } catch {
      // Ignore lock release errors after cancellation.
    }
  }
}

async function streamAiResponse(
  url: string,
  payload: unknown,
  handlers: AiEphemeralStreamHandlers = {},
  options: { allowEphemeralEvents?: boolean } = {},
): Promise<AiChatResponse> {
  // Rebuild capability headers on every stream connect/reconnect so capability never
  // freezes to a response-derived value from a prior connection.
  const headers = aiContractHeaders({ 'Content-Type': 'application/json' });
  const response = await authorizedFetch(url, {
    method: 'POST',
    headers,
    body: JSON.stringify(payload),
    signal: handlers.signal,
  });
  if (!response.ok) {
    await throwHttpStreamError(response, url, '流式请求失败');
  }
  const allowEphemeral = Boolean(options.allowEphemeralEvents);
  let finalResponse: AiChatResponse | null = null;
  let lastTimelineConversationId: string | null = null;
  let lastTimelineRunId: string | null = null;
  let lastTimelineSequence = 0;
  let receivedTerminal = false;
  await readSseFrames(response, (frame) => {
    const data = JSON.parse(frame.dataText) as unknown;
    const timelineEvent = extractTimelineEventFromSse(frame.event, data, frame.eventId);
    if (timelineEvent) {
      lastTimelineConversationId = timelineEvent.conversation_id || lastTimelineConversationId;
      lastTimelineRunId = timelineEvent.run_id ?? lastTimelineRunId;
      lastTimelineSequence = Math.max(lastTimelineSequence, timelineEvent.sequence);
      if (timelineEvent.is_terminal || timelineEvent.event_type === 'run.terminal') {
        receivedTerminal = true;
      }
      handlers.onTimelineEvent?.(timelineEvent);
    }
    if (frame.event === 'response') {
      finalResponse = data as AiChatResponse;
      handlers.onResponse?.(finalResponse);
    } else if (frame.event === 'error') {
      throwSseErrorFrame(url, data, '流式请求失败');
    } else if (allowEphemeral) {
      if (frame.event === 'progress') {
        handlers.onProgress?.(data as AiRunEvent);
      } else if (frame.event === 'message_part') {
        handlers.onMessagePart?.(data as { message_id?: string; conversation_id?: string; run_id?: string; part: AiMessagePart });
      } else if (frame.event === 'message_delta') {
        handlers.onMessageDelta?.(data as { message_id?: string; conversation_id?: string; run_id?: string; part_id?: string; delta: string });
      } else if (frame.event === 'assistant_audio_start') {
        handlers.onAssistantAudioStart?.(data as AssistantAudioStartEvent);
      } else if (frame.event === 'assistant_audio_delta') {
        handlers.onAssistantAudioDelta?.(data as AssistantAudioDeltaEvent);
      } else if (frame.event === 'assistant_audio_done') {
        handlers.onAssistantAudioDone?.(data as AssistantAudioDoneEvent);
      } else if (frame.event === 'assistant_audio_error') {
        handlers.onAssistantAudioError?.(data as AssistantAudioErrorEvent);
      } else if (frame.event === 'assistant_audio_trace') {
        handlers.onAssistantAudioTrace?.(data as AssistantAudioTraceEvent);
      }
    }
  }, '流式请求失败');
  if (!finalResponse) {
    throw new AiStreamIncompleteError({
      conversationId: lastTimelineConversationId,
      runId: lastTimelineRunId,
      lastSequence: lastTimelineSequence,
      receivedTerminal,
    });
  }
  return finalResponse;
}

async function streamAiConversationEvents(
  conversationId: string,
  options: AiTimelineStreamOptions = {},
): Promise<AiTimelineStreamResult> {
  const afterSequence = Math.max(0, Math.floor(options.afterSequence ?? 0));
  const params = new URLSearchParams({
    after_sequence: String(afterSequence),
    follow: options.follow === false ? 'false' : 'true',
  });
  if (typeof options.limit === 'number' && Number.isFinite(options.limit) && options.limit > 0) {
    params.set('limit', String(Math.floor(options.limit)));
  }
  const url = `${API_BASE_URL}/api/ai/conversations/${encodeURIComponent(conversationId)}/events/stream?${params.toString()}`;
  const headerInit: Record<string, string> = { Accept: 'text/event-stream' };
  if (options.lastEventId) {
    headerInit['Last-Event-ID'] = options.lastEventId;
  }
  const headers = aiContractHeaders(headerInit);
  const response = await authorizedFetch(url, {
    method: 'GET',
    headers,
    signal: options.signal,
  });
  if (!response.ok) {
    await throwHttpStreamError(response, url, '实时事件流连接失败');
  }
  if (!response.body) {
    throw new Error(response.statusText || '实时事件流连接失败');
  }
  options.onOpen?.();

  let receivedCount = 0;
  let lastSequence = afterSequence;
  let lastEventId = options.lastEventId ?? null;
  let receivedTerminal = false;

  await readSseFrames(response, (frame) => {
    const data = JSON.parse(frame.dataText) as unknown;
    if (frame.event === 'error') {
      throwSseErrorFrame(url, data, '实时事件流中断');
    }
    const timelineEvent = extractTimelineEventFromSse(frame.event, data, frame.eventId);
    if (!timelineEvent) return;
    receivedCount += 1;
    lastSequence = Math.max(lastSequence, timelineEvent.sequence);
    lastEventId = timelineEvent.event_id;
    if (timelineEvent.is_terminal || timelineEvent.event_type === 'run.terminal') {
      receivedTerminal = true;
    }
    options.onTimelineEvent?.(timelineEvent);
  }, '实时事件流连接失败', options.onKeepalive);

  return {
    receivedCount,
    lastSequence,
    lastEventId,
    receivedTerminal,
  };
}

async function streamChatAi(payload: AiChatPayload, handlers: AiChatStreamHandlers = {}): Promise<AiChatResponse> {
  return streamAiResponse(`${API_BASE_URL}/api/ai/chat/stream`, payload, handlers);
}

export interface AiRetryRunStreamPayload {
  client_run_id?: string;
  thinking_tier?: AiThinkingTier;
}

async function streamRetryAiRun(
  runId: string,
  payload: AiRetryRunStreamPayload = {},
  handlers: AiChatStreamHandlers = {},
): Promise<AiChatResponse> {
  return streamAiResponse(
    `${API_BASE_URL}/api/ai/runs/${encodeURIComponent(runId)}/retry/stream`,
    payload,
    handlers,
  );
}

async function streamCookingAssistantChatAi(payload: AiChatPayload, handlers: AiEphemeralStreamHandlers = {}): Promise<AiChatResponse> {
  return streamAiResponse(`${API_BASE_URL}/api/ai/chat/stream`, payload, handlers, { allowEphemeralEvents: true });
}

async function streamCookingAssistantVoiceAi(payload: AiChatPayload, handlers: AiEphemeralStreamHandlers = {}): Promise<AiChatResponse> {
  return streamAiResponse(`${API_BASE_URL}/api/ai/audio/cooking/assistant/stream`, payload, handlers, { allowEphemeralEvents: true });
}

export const aiApi = {
  getAiStatus: () => aiRequest<AiStatus>('/api/ai/status'),
  revertAiOperation: (operationId: string, payload: { client_request_id: string }) =>
    aiRequest<AiOperationRevertResponse>(
      `/api/ai/operations/${encodeURIComponent(operationId)}/revert`,
      { method: 'POST', body: JSON.stringify(payload) },
    ),
  revertAiChangeset: (changesetId: string, payload: { client_request_id: string }) =>
    aiRequest<AiChangesetRevertResponse>(
      `/api/ai/changesets/${encodeURIComponent(changesetId)}/revert`,
      { method: 'POST', body: JSON.stringify(payload) },
    ),
  steerAiRun: (runId: string, payload: { content: string; client_message_id: string }) =>
    aiRequest<AiRunSteerResponse>(
      `/api/ai/runs/${encodeURIComponent(runId)}/steer`,
      { method: 'POST', body: JSON.stringify(payload) },
    ),
  getAiQualityMetrics: (options?: { signal?: AbortSignal }) =>
    aiRequest<AiQualityMetrics>('/api/ai/quality-metrics?limit=50', options?.signal ? { signal: options.signal } : undefined),
  getAiAutoExecutionPreference: (options?: { signal?: AbortSignal }) =>
    aiRequest<AiAutoExecutionPreference>('/api/ai/auto-execution/preference', options?.signal ? { signal: options.signal } : undefined),
  updateAiAutoExecutionPreference: (payload: { enabled: boolean }) =>
    aiRequest<AiAutoExecutionPreference>('/api/ai/auto-execution/preference', {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  getAiConversationRevertibleOperations: (conversationId: string, options?: { signal?: AbortSignal }) =>
    aiRequest<AiRevertibleOperationsResponse>(
      `/api/ai/conversations/${encodeURIComponent(conversationId)}/revertible-operations`,
      options?.signal ? { signal: options.signal } : undefined,
    ),
  getAiConversations: (options?: { signal?: AbortSignal }) =>
    aiRequest<AiConversation[]>('/api/ai/conversations', options?.signal ? { signal: options.signal } : undefined),
  deleteAiConversation: (conversationId: string) =>
    aiRequest<void>(`/api/ai/conversations/${conversationId}`, {
      method: 'DELETE',
    }),
  updateAiConversationVisibility: (conversationId: string, visibility: AiConversationVisibility) =>
    aiRequest<AiConversation>(`/api/ai/conversations/${conversationId}/visibility`, {
      method: 'PATCH',
      body: JSON.stringify({ visibility }),
    }),
  updateAiConversationThinkingTier: (conversationId: string, thinkingTier: AiThinkingTier) =>
    aiRequest<AiConversation>(`/api/ai/conversations/${conversationId}/thinking-tier`, {
      method: 'PATCH',
      body: JSON.stringify({ thinking_tier: thinkingTier }),
    }),
  streamChatAi,
  streamCookingAssistantChatAi,
  streamCookingAssistantVoiceAi,
  cancelAiRun: (runId: string, options?: { signal?: AbortSignal }) =>
    aiRequest<AiRunCancellationResponse>(`/api/ai/runs/${runId}/cancel`, {
      method: 'POST',
      ...(options?.signal ? { signal: options.signal } : {}),
    }),
  getAiRunCancellation: (runId: string, options?: { signal?: AbortSignal }) =>
    aiRequest<AiRunCancellationResponse>(
      `/api/ai/runs/${runId}/cancellation`,
      options?.signal ? { signal: options.signal } : undefined,
    ),
  streamRetryAiRun,
  getAiMessages: (conversationId: string, options?: { signal?: AbortSignal }) =>
    aiRequest<AiConversationSnapshot | AiMessage[]>(
      `/api/ai/conversations/${conversationId}/messages`,
      options?.signal ? { signal: options.signal } : undefined,
    ),
  getAiConversationEvents: (conversationId: string, afterSequence = 0) =>
    aiRequest<AiConversationReplay>(
      `/api/ai/conversations/${conversationId}/events?after_sequence=${encodeURIComponent(String(Math.max(0, afterSequence)))}`,
    ),
  streamAiConversationEvents,
  recordAiRecommendationSelection: (
    messageId: string,
    payload: { part_id: string; card_id: string; entity_id: string; food_plan_item_id: string },
  ) =>
    aiRequest<AiMessage>(`/api/ai/messages/${messageId}/recommendation-selection`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  createAiInventoryOperationDraft: (
    messageId: string,
    payload: { part_id: string; card_id: string; item_id: string; action: 'restock' | 'consume' | 'dispose' },
  ) =>
    aiRequest<AiMessage>(`/api/ai/messages/${messageId}/inventory-operation-draft`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getAiRunTrace: (runId: string) =>
    aiRequest<AiRunTraceResponse>(`/api/ai/runs/${runId}/trace`),
  getAiRunTraceTree: (runId: string, options?: { signal?: AbortSignal }) =>
    aiRequest<AiRunTraceTreeResponse>(
      `/api/ai/runs/${runId}/trace/tree`,
      options?.signal ? { signal: options.signal } : undefined,
    ),
  getAiRunLlmExchanges: (runId: string, options: { includePayload?: boolean; signal?: AbortSignal } = {}) => {
    const includePayload = options.includePayload ?? true;
    const query = includePayload ? '' : '?includePayload=false';
    return aiRequest<AiRunLLMExchangeResponse>(
      `/api/ai/runs/${runId}/llm-exchanges${query}`,
      options.signal ? { signal: options.signal } : undefined,
    );
  },
  getAiRunLlmExchange: (runId: string, exchangeId: string, options?: { signal?: AbortSignal }) =>
    aiRequest<AiRunLLMExchange>(
      `/api/ai/runs/${runId}/llm-exchanges/${exchangeId}`,
      options?.signal ? { signal: options.signal } : undefined,
    ),
  streamAiApprovalDecision: (
    conversationId: string,
    approvalId: string,
    payload: AiApprovalDecisionPayload,
    handlers: AiChatStreamHandlers = {},
  ) => streamAiResponse(`${API_BASE_URL}/api/ai/conversations/${conversationId}/approvals/${approvalId}/decision/stream`, payload, handlers),
  streamAiHumanInputResponse: (
    conversationId: string,
    requestId: string,
    payload: AiHumanInputResponsePayload,
    handlers: AiChatStreamHandlers = {},
  ) => streamAiResponse(`${API_BASE_URL}/api/ai/conversations/${conversationId}/human-input/${requestId}/response/stream`, payload, handlers),
  generateRecipeDraft: (payload: GenerateRecipeDraftPayload) =>
    aiRequest<GenerateRecipeDraftResponse>('/api/ai/recipes/draft', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
};
