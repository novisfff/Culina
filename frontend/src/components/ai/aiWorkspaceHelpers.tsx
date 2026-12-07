import { isAiCacheScope } from '../../api/aiCacheScopes';
import type { AiCacheScope, AiChatResponse, AiConversationSnapshot, AiMessage, AiMessagePart, AiResultCard, AiRunEvent } from '../../api/types';

export function updateAiConversationSnapshot<T extends AiConversationSnapshot | AiMessage[] | undefined>(
  snapshot: T,
  updateMessages: (messages: AiMessage[]) => AiMessage[],
): T {
  if (!snapshot) return snapshot;
  if (Array.isArray(snapshot)) return updateMessages(snapshot) as T;
  if (!Array.isArray(snapshot.messages)) return snapshot;
  const messages = updateMessages(snapshot.messages);
  const snapshotSequence = Math.max(
    Number(snapshot.snapshot_sequence || 0),
    ...messages.map((message) => Number(message.snapshot_sequence ?? 0)),
  );
  return { ...snapshot, snapshot_sequence: snapshotSequence, messages } as T;
}

/**
 * Operation-result cards are the durable user-facing acknowledgement of an
 * approved write.  A stream can still report a transport/provider error after
 * this card has been persisted, so callers must be able to recognize the
 * successful card independently of the transient message/run status.
 */
export function isSuccessfulOperationResultCard(card: AiResultCard | null | undefined) {
  if (!card || card.type !== 'operation_result' || !card.data) return false;
  const data = card.data as Record<string, unknown>;
  const resultStatus = String(data.result_status ?? data.resultStatus ?? '').toLowerCase();
  const operationStatus = String(data.operation_status ?? data.operationStatus ?? '').toLowerCase();
  if (resultStatus === 'failed' || operationStatus === 'failed') return false;
  // ``result_status=completed`` can coexist with ``operation_status=pending``
  // while a write is still being committed. Do not let that transient card
  // suppress a genuine stream failure.
  if (operationStatus === 'pending') return false;
  if (resultStatus || operationStatus) {
    return resultStatus === 'completed'
      || resultStatus === 'no_change'
      || resultStatus === 'reverted'
      || operationStatus === 'completed'
      || operationStatus === 'reverted';
  }
  // Legacy trusted cards did not always include the canonical status fields.
  return true;
}

export function hasSuccessfulOperationResult(message: AiMessage | null | undefined) {
  return Boolean(message?.parts.some((part) => (
    part.type === 'result_card' && isSuccessfulOperationResultCard(part.card)
  )));
}

export function collectSettledOperationCardCacheScopes(card: AiResultCard | null | undefined): AiCacheScope[] {
  if (!card || card.type !== 'operation_result' || !isSuccessfulOperationResultCard(card)) return [];
  const data = card.data as Record<string, unknown>;
  const rawScopes = data.cache_scopes;
  if (!Array.isArray(rawScopes)) return [];
  const scopes = new Set<AiCacheScope>();
  for (const scope of rawScopes) {
    if (isAiCacheScope(scope)) scopes.add(scope);
  }
  return Array.from(scopes);
}

export function settledOperationResultInvalidationKey(
  card: AiResultCard,
  scopes: AiCacheScope[],
): string {
  const data = (card.data ?? {}) as Record<string, unknown>;
  const operationId = String(data.operation_id ?? data.operationId ?? '');
  const resultStatus = String(data.result_status ?? data.resultStatus ?? '');
  return `${card.id}:${operationId}:${resultStatus}:${scopes.join(',')}`;
}

export function collectSettledOperationCards(response: AiChatResponse): AiResultCard[] {
  const cards: AiResultCard[] = [];
  for (const part of response.message?.parts ?? []) {
    if (part.type === 'result_card' && part.card) cards.push(part.card);
  }
  for (const card of response.included?.result_cards ?? []) {
    if (card) cards.push(card);
  }
  for (const event of response.timeline_events ?? []) {
    const part = event.payload?.part;
    if (part && typeof part === 'object' && !Array.isArray(part) && (part as { type?: unknown }).type === 'result_card') {
      const card = (part as { card?: AiResultCard }).card;
      if (card) cards.push(card);
    }
  }
  return cards;
}

export function collectSettledOperationCacheScopes(response: AiChatResponse): AiCacheScope[] {
  const scopes = new Set<AiCacheScope>();
  for (const card of collectSettledOperationCards(response)) {
    for (const scope of collectSettledOperationCardCacheScopes(card)) {
      scopes.add(scope);
    }
  }
  return Array.from(scopes);
}

function comparableOperationResultText(value: unknown) {
  if (typeof value !== 'string') return '';
  return value
    .trim()
    .replace(/\s+/g, '')
    .replace(/[，。！？；：,.!?;:]+$/g, '');
}

/**
 * Operation-result cards are the canonical presentation for an approved
 * write. Older streams can also persist the same acknowledgement as one or
 * more text parts (often with different ids or punctuation), which makes the
 * confirmation appear twice. Remove only exact copies of text owned by a
 * successful operation card; ordinary short replies such as “好的。” remain
 * untouched.
 */
export function operationResultDisplayParts(parts: AiMessagePart[]) {
  const cardOwnedTexts = new Set<string>();
  for (const part of parts) {
    if (part.type !== 'result_card') continue;
    const card = part.card;
    if (!card || !isSuccessfulOperationResultCard(card)) continue;
    const data = card.data as Record<string, unknown>;
    for (const key of ['actionSummary', 'execution_explanation']) {
      const normalized = comparableOperationResultText(data[key]);
      if (normalized) cardOwnedTexts.add(normalized);
    }
  }
  if (cardOwnedTexts.size === 0) return parts;
  let changed = false;
  const nextParts = parts.filter((part) => {
    if (part.type !== 'text') return true;
    const normalized = comparableOperationResultText(part.text);
    if (!normalized || !cardOwnedTexts.has(normalized)) return true;
    changed = true;
    return false;
  });
  return changed ? nextParts : parts;
}

export function TrashIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path d="M3 6h18" />
      <path d="M8 6V4h8v2" />
      <path d="m19 6-1 14H6L5 6" />
      <path d="M10 11v6" />
      <path d="M14 11v6" />
    </svg>
  );
}

export function isPendingHumanInputPart(part: AiMessagePart) {
  if (part.type !== 'human_input_request' || !part.request) return false;
  return (part.status ?? 'pending') === 'pending';
}

export function hasOutputAfterHumanInputRequest(message: AiMessage, requestId: string) {
  let hasSeenRequest = false;
  for (const part of message.parts) {
    if (part.type === 'human_input_request' && part.request?.id === requestId) {
      hasSeenRequest = true;
      continue;
    }
    if (!hasSeenRequest) continue;
    if (part.type === 'text') {
      if (part.text?.trim()) return true;
      continue;
    }
    if (part.type === 'run_activity') return Boolean(part.activity);
    if (part.type === 'image') return Boolean(part.image);
    return Boolean(part.card || part.draft || part.approval || part.request);
  }
  return false;
}

export function extractRunActivitySkillName(event: AiRunEvent | undefined) {
  if (!event) return '任务规划';
  const match = event.user_message.match(/「(.+?)」技能/);
  const rawName = match?.[1] || event.user_message.replace(/(?:执行完成|等待补充信息|等待补充|等你补充)$/, '').trim() || event.user_message;
  const labels: Record<string, string> = {
    inventory_analysis: '库存查看',
    meal_plan: '餐食计划',
    shopping_list: '采购清单',
    meal_log: '餐食记录',
    food_profile: '食物信息',
    ingredient_profile: '食材信息',
    recipe_draft: '菜谱',
    recipe_cook: '做菜助手',
  };
  return labels[rawName] ?? rawName;
}

export function isDraftRunActivityEvent(event: AiRunEvent) {
  return event.internal_code.includes('.create_draft') || event.user_message.startsWith('生成「');
}

export function runActivityCollapseKey(event: AiRunEvent) {
  if (event.type === 'skill') return `skill:${extractRunActivitySkillName(event)}`;
  if (event.type === 'tool' || event.type === 'script') {
    return event.id ? `${event.type}:${event.id}` : `${event.type}:${event.internal_code || event.user_message}`;
  }
  return '';
}

export function runActivityStatusRank(status: string | null | undefined) {
  if (status === 'completed' || status === 'failed') return 3;
  if (status === 'running' || status === 'waiting') return 2;
  if (status === 'pending') return 1;
  return 0;
}

export function runActivityTimeValue(event: AiRunEvent) {
  const value = new Date(event.created_at).getTime();
  return Number.isNaN(value) ? 0 : value;
}

export function preferredRunActivityEvent(current: AiRunEvent, next: AiRunEvent) {
  const currentRank = runActivityStatusRank(current.status);
  const nextRank = runActivityStatusRank(next.status);
  if (nextRank !== currentRank) return nextRank > currentRank ? next : current;
  return runActivityTimeValue(next) >= runActivityTimeValue(current) ? next : current;
}

export function resolveMessageBubbleState(args: {
  message: AiMessage;
  latestAssistantMessageId: string | null;
  activeVisibleRunId: string | null;
  thinkingRunIds: Set<string>;
  thinkingMessageIds: Set<string>;
}) {
  const {
    message,
    latestAssistantMessageId,
    activeVisibleRunId,
    thinkingRunIds,
    thinkingMessageIds,
  } = args;

  const isThinking = Boolean(
    (message.run_id && thinkingRunIds.has(message.run_id))
    || thinkingMessageIds.has(message.id)
    || (
      message.role === 'assistant'
      && Boolean(activeVisibleRunId)
      && message.run_id === activeVisibleRunId
      && message.status === 'running'
      && message.parts[message.parts.length - 1]?.type === 'result_card'
    ),
  );

  const isLatestAssistant = message.role === 'assistant' && message.id === latestAssistantMessageId;

  const isAssistantResponseActive =
    message.role === 'assistant'
    && Boolean(message.run_id && message.run_id === activeVisibleRunId);

  return {
    isThinking,
    isLatestAssistant,
    isAssistantResponseActive,
  };
}
