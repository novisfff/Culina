import { useCallback, useEffect, useRef, useState } from 'react';
import type { QueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import { queryKeys, scopeFamilyQueryKey } from '../../api/queryKeys';
import { useFamilyIdScope } from '../../auth/AuthContext';
import type {
  AiChatResponse,
  AiConversationSnapshot,
  AiMessage,
  AiMessagePart,
  AiResultCard,
  AiRunEvent,
  AiTimelineEvent,
} from '../../api/types';
import { isPendingConversationKey } from './AiConversationHistory';
import { hasSuccessfulOperationResult } from './aiWorkspaceHelpers';
import {
  applyAiTimelineEvent,
  createAiTimelineState,
  hasPendingInteractionPart,
  selectAiTimelineMessages,
  type AiTimelineState,
} from './aiTimelineReducer';
import type { AiLiveTailCursor } from './useAiConversationLiveTail';

type UseAiTimelineStoreArgs = {
  queryClient: QueryClient;
  familyId?: string | null;
  onTimelineEventSideEffect?: (event: AiTimelineEvent) => void;
  onReplayFallbackRefetch?: (conversationId: string) => void;
};

type ScheduledFrame = {
  id: number;
  kind: 'raf' | 'timeout';
};

function scheduleNextFrame(callback: () => void): ScheduledFrame {
  if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
    return { id: window.requestAnimationFrame(callback), kind: 'raf' };
  }
  return { id: window.setTimeout(callback, 16), kind: 'timeout' };
}

function cancelScheduledFrame(frame: ScheduledFrame | null) {
  if (!frame || typeof window === 'undefined') return;
  if (frame.kind === 'raf' && typeof window.cancelAnimationFrame === 'function') {
    window.cancelAnimationFrame(frame.id);
    return;
  }
  window.clearTimeout(frame.id);
}

function dedupeOptimisticUserMessages(
  canonicalMessages: AiMessage[],
  optimisticMessages: AiMessage[],
): AiMessage[] {
  if (optimisticMessages.length === 0) return [];
  const knownIds = new Set(canonicalMessages.map((item) => item.id));
  const knownClientIds = new Set(
    canonicalMessages
      .map((item) => item.client_message_id)
      .filter((id): id is string => Boolean(id)),
  );
  return optimisticMessages.filter((item) => {
    if (knownIds.has(item.id)) return false;
    if (item.client_message_id && knownClientIds.has(item.client_message_id)) return false;
    return true;
  });
}

export function useAiTimelineStore({
  queryClient,
  familyId,
  onTimelineEventSideEffect,
  onReplayFallbackRefetch,
}: UseAiTimelineStoreArgs) {
  const familyScope = useFamilyIdScope(familyId?.trim() || undefined);
  const [timelineByConversationId, setTimelineByConversationId] = useState<Record<string, AiTimelineState>>({});
  const timelineByConversationRef = useRef<Record<string, AiTimelineState>>({});
  const [optimisticUserMessagesByScope, setOptimisticUserMessagesByScope] = useState<Record<string, AiMessage[]>>({});
  const [localFailureMessagesByScope, setLocalFailureMessagesByScope] = useState<Record<string, AiMessage[]>>({});

  const replayingConversationsRef = useRef<Set<string>>(new Set());
  const migratedPendingScopesRef = useRef<Set<string>>(new Set());
  const dirtyConversationIdsRef = useRef<Set<string>>(new Set());
  const scheduledFrameRef = useRef<ScheduledFrame | null>(null);

  const onSideEffectRef = useRef(onTimelineEventSideEffect);
  onSideEffectRef.current = onTimelineEventSideEffect;
  const onReplayFallbackRef = useRef(onReplayFallbackRefetch);
  onReplayFallbackRef.current = onReplayFallbackRefetch;

  const commitDirtyConversations = useCallback(() => {
    const dirtyIds = Array.from(dirtyConversationIdsRef.current);
    dirtyConversationIdsRef.current.clear();
    if (dirtyIds.length === 0) return;
    setTimelineByConversationId((current) => {
      let changed = false;
      const next = { ...current };
      for (const id of dirtyIds) {
        const latest = timelineByConversationRef.current[id];
        if (latest) {
          if (next[id] !== latest) {
            next[id] = latest;
            changed = true;
          }
        } else if (id in next) {
          delete next[id];
          changed = true;
        }
      }
      return changed ? next : current;
    });
  }, []);

  const flushPendingDeltas = useCallback(() => {
    if (scheduledFrameRef.current) {
      cancelScheduledFrame(scheduledFrameRef.current);
      scheduledFrameRef.current = null;
    }
    commitDirtyConversations();
  }, [commitDirtyConversations]);

  useEffect(() => () => {
    if (scheduledFrameRef.current) {
      cancelScheduledFrame(scheduledFrameRef.current);
      scheduledFrameRef.current = null;
    }
    dirtyConversationIdsRef.current.clear();
  }, []);

  const writeTimelineStateSync = useCallback((conversationId: string, state: AiTimelineState) => {
    timelineByConversationRef.current = {
      ...timelineByConversationRef.current,
      [conversationId]: state,
    };
    dirtyConversationIdsRef.current.add(conversationId);
    flushPendingDeltas();
  }, [flushPendingDeltas]);

  const writeTimelineDelta = useCallback((conversationId: string, state: AiTimelineState) => {
    timelineByConversationRef.current = {
      ...timelineByConversationRef.current,
      [conversationId]: state,
    };
    dirtyConversationIdsRef.current.add(conversationId);
    if (!scheduledFrameRef.current) {
      // Leading-edge immediate commit keeps TTFT at 0ms while coalescing rapid
      // subsequent deltas within the same animation frame.
      commitDirtyConversations();
      scheduledFrameRef.current = scheduleNextFrame(() => {
        scheduledFrameRef.current = null;
        commitDirtyConversations();
      });
    }
  }, [commitDirtyConversations]);

  const seedMessagesForConversation = useCallback((conversationId: string): AiMessage[] => {
    const cached = queryClient.getQueryData<AiConversationSnapshot | AiMessage[]>(
      scopeFamilyQueryKey(familyScope, queryKeys.aiMessages(conversationId)),
    );
    if (Array.isArray(cached)) return cached;
    if (cached && typeof cached === 'object' && Array.isArray(cached.messages)) return cached.messages;
    return [];
  }, [familyScope, queryClient]);

  const hydrateSnapshot = useCallback((
    conversationId: string,
    snapshot: AiConversationSnapshot | AiMessage[],
    snapshotSequence: number,
  ): AiTimelineState | null => {
    const incoming = createAiTimelineState(
      Array.isArray(snapshot) ? snapshot : { ...snapshot, snapshot_sequence: snapshotSequence },
      conversationId,
    );
    const previous = timelineByConversationRef.current[conversationId];
    // Never regress a newer live SSE state back to a lagging snapshot.
    if (previous && incoming.lastSequence < previous.lastSequence) {
      return null;
    }
    const mergedIncoming = previous && incoming.lastSequence === previous.lastSequence && previous.lastEventId
      ? { ...incoming, lastEventId: previous.lastEventId }
      : incoming;
    writeTimelineStateSync(conversationId, mergedIncoming);
    setOptimisticUserMessagesByScope((current) => {
      const existing = current[conversationId];
      if (!existing?.length) return current;
      const remaining = dedupeOptimisticUserMessages(selectAiTimelineMessages(mergedIncoming), existing);
      if (remaining.length === existing.length) return current;
      const next = { ...current };
      if (remaining.length === 0) delete next[conversationId];
      else next[conversationId] = remaining;
      return next;
    });
    return mergedIncoming;
  }, [writeTimelineStateSync]);

  const applyTimelineEvent = useCallback((nextEvent: AiTimelineEvent, sourceConversationKey?: string) => {
    const conversationId = nextEvent.conversation_id;

    let state = timelineByConversationRef.current[conversationId];
    if (!state) {
      state = createAiTimelineState(seedMessagesForConversation(conversationId), conversationId);
      timelineByConversationRef.current = {
        ...timelineByConversationRef.current,
        [conversationId]: state,
      };
    }

    const canMirrorPendingScope = Boolean(
      sourceConversationKey
      && sourceConversationKey !== conversationId
      && isPendingConversationKey(sourceConversationKey)
      && !migratedPendingScopesRef.current.has(sourceConversationKey),
    );

    const result = applyAiTimelineEvent(state, nextEvent);
    if (!result.needsReplay) {
      if (result.state !== state) {
        onSideEffectRef.current?.(nextEvent);
      }
      const isDelta = nextEvent.event_type === 'part.delta';
      const commit = isDelta ? writeTimelineDelta : writeTimelineStateSync;
      commit(conversationId, result.state);
      if (canMirrorPendingScope && sourceConversationKey) {
        commit(sourceConversationKey, result.state);
      }
      if (nextEvent.event_type === 'message.created') {
        const canonicalMessages = selectAiTimelineMessages(result.state);
        setOptimisticUserMessagesByScope((current) => {
          let changed = false;
          const next = { ...current };
          for (const key of [conversationId, sourceConversationKey].filter((k): k is string => Boolean(k))) {
            const existing = next[key];
            if (!existing?.length) continue;
            const remaining = dedupeOptimisticUserMessages(canonicalMessages, existing);
            if (remaining.length !== existing.length) {
              if (remaining.length === 0) delete next[key];
              else next[key] = remaining;
              changed = true;
            }
          }
          return changed ? next : current;
        });
      }
      return;
    }

    const gap = result.state.gap;
    if (!gap) {
      // Reducer reported an integrity error without a sequence gap (e.g.
      // unknown part id or duplicate part id). Trigger a canonical snapshot
      // refetch to self-heal instead of silently dropping the stream state.
      onReplayFallbackRef.current?.(conversationId);
      return;
    }
    if (replayingConversationsRef.current.has(conversationId)) return;
    replayingConversationsRef.current.add(conversationId);
    void api.getAiConversationEvents(conversationId, state.lastSequence).then((replay) => {
      if (!(conversationId in timelineByConversationRef.current)) return;
      const current = timelineByConversationRef.current[conversationId];
      if (!current) return;
      let replayed = current;
      const sortedReplayEvents = [...replay.events].sort((a, b) => a.sequence - b.sequence);
      for (const replayedEvent of sortedReplayEvents) {
        const step = applyAiTimelineEvent(replayed, replayedEvent);
        if (!step.needsReplay && step.state !== replayed) {
          onSideEffectRef.current?.(replayedEvent);
        }
        replayed = step.state;
      }
      const applied = applyAiTimelineEvent(replayed, nextEvent);
      if (!applied.needsReplay && applied.state !== replayed) {
        onSideEffectRef.current?.(nextEvent);
      }
      writeTimelineStateSync(conversationId, applied.state);
      if (
        sourceConversationKey
        && sourceConversationKey !== conversationId
        && isPendingConversationKey(sourceConversationKey)
        && !migratedPendingScopesRef.current.has(sourceConversationKey)
      ) {
        writeTimelineStateSync(sourceConversationKey, applied.state);
      }
      if (applied.needsReplay) {
        onReplayFallbackRef.current?.(conversationId);
      }
    }).catch(() => {
      onReplayFallbackRef.current?.(conversationId);
    }).finally(() => {
      replayingConversationsRef.current.delete(conversationId);
    });
  }, [seedMessagesForConversation, writeTimelineDelta, writeTimelineStateSync]);

  const applyChatResponse = useCallback((response: AiChatResponse, sourceConversationKey?: string) => {
    if (response.timeline_events?.length) {
      [...response.timeline_events]
        .sort((a, b) => a.sequence - b.sequence)
        .forEach((event) => applyTimelineEvent(event, sourceConversationKey));
      return;
    }
    // Fallback when a response arrives without inline timeline_events (for example
    // in unit tests or recovery responses): upsert response.message directly.
    const conversationId = response.conversation_id;
    const existing = timelineByConversationRef.current[conversationId]
      ?? createAiTimelineState(seedMessagesForConversation(conversationId), conversationId);
    const messagesById = { ...existing.messagesById, [response.message.id]: response.message };
    const messageOrder = existing.messageOrder.includes(response.message.id)
      ? existing.messageOrder
      : [...existing.messageOrder, response.message.id];
    const isTerminalStatus = ['completed', 'failed', 'cancelled'].includes(response.message.status.toLowerCase());
    const terminalMessageIds = isTerminalStatus && response.message.role === 'assistant' && response.message.run_id
      ? new Set([...existing.terminalMessageIds, response.message.id])
      : existing.terminalMessageIds;
    const activeRunId = response.message.run_id && ['pending', 'running', 'cancelling'].includes(response.message.status.toLowerCase())
      ? response.message.run_id
      : existing.activeRunId === response.run.id
        ? null
        : existing.activeRunId;
    writeTimelineStateSync(conversationId, {
      ...existing,
      messagesById,
      messageOrder,
      activeRunId,
      terminalMessageIds,
    });
  }, [applyTimelineEvent, seedMessagesForConversation, writeTimelineStateSync]);

  const addOptimisticUserMessage = useCallback((scopeKey: string, message: AiMessage) => {
    setOptimisticUserMessagesByScope((current) => ({
      ...current,
      [scopeKey]: [...(current[scopeKey] ?? []), message],
    }));
    setLocalFailureMessagesByScope((current) => {
      if (!(scopeKey in current)) return current;
      const next = { ...current };
      delete next[scopeKey];
      return next;
    });
  }, []);

  const recordSendFailureMessage = useCallback((scopeKey: string, runId: string, text: string) => {
    let matchedAnyCanonical = false;
    for (const [key, state] of Object.entries(timelineByConversationRef.current)) {
      const matched = Object.values(state.messagesById).find(
        (message) => message.role === 'assistant' && message.run_id === runId,
      );
      if (!matched) continue;
      matchedAnyCanonical = true;
      const normalizedStatus = matched.status.toLowerCase();
      const isActive = ['pending', 'running', 'cancelling'].includes(normalizedStatus);
      if (!isActive || hasSuccessfulOperationResult(matched)) {
        continue;
      }
      const failurePartId = `local-failure-part-${runId}`;
      const hasFailurePart = matched.parts.some(
        (part) => part.id === failurePartId || (part.type === 'text' && part.text === text),
      );
      const nextParts: AiMessagePart[] = hasFailurePart
        ? matched.parts
        : [...matched.parts, { id: failurePartId, type: 'text', text }];
      const nextMessage: AiMessage = {
        ...matched,
        status: 'failed',
        content: matched.content ? `${matched.content}\n\n${text}` : text,
        content_type: 'parts',
        parts: nextParts,
      };
      writeTimelineStateSync(key, {
        ...state,
        messagesById: {
          ...state.messagesById,
          [matched.id]: nextMessage,
        },
        activeRunId: state.activeRunId === runId ? null : state.activeRunId,
      });
    }
    if (matchedAnyCanonical) return;
    const failureMessage: AiMessage = {
      id: `local-failure-${runId}`,
      conversation_id: scopeKey,
      role: 'assistant',
      content: text,
      content_type: 'parts',
      parts: [{ id: `local-failure-part-${runId}`, type: 'text', text }],
      run_id: runId,
      status: 'failed',
      metadata: { localOnlyFailure: true },
      created_at: new Date().toISOString(),
    };
    setLocalFailureMessagesByScope((current) => ({
      ...current,
      [scopeKey]: [
        ...(current[scopeKey] ?? []).filter((item) => item.run_id !== runId && item.id !== failureMessage.id),
        failureMessage,
      ],
    }));
  }, [writeTimelineStateSync]);

  const applyRunCancelled = useCallback((
    runId: string,
    fallbackScopeKey: string | null,
    events: AiRunEvent[],
  ): { matchedRealConversationId: string | null } => {
    const normalizedEvents = events.map((event) => ({ ...event, run_id: runId }));
    const activityParts: AiMessagePart[] = normalizedEvents.map((event) => ({
      id: `activity-${event.id}`,
      type: 'run_activity',
      activity: event,
    }));

    const matches: Array<{ scopeKey: string; messageId: string }> = [];
    let matchedRealConversationId: string | null = null;
    for (const [scopeKey, state] of Object.entries(timelineByConversationRef.current)) {
      const matched = Object.values(state.messagesById).find(
        (message) => message.role === 'assistant' && message.run_id === runId,
      );
      if (matched) {
        matches.push({ scopeKey, messageId: matched.id });
        if (!isPendingConversationKey(scopeKey)) {
          matchedRealConversationId = scopeKey;
        }
      }
    }

    if (matches.length > 0) {
      for (const { scopeKey, messageId } of matches) {
        const current = timelineByConversationRef.current[scopeKey];
        const existingMessage = current?.messagesById[messageId];
        if (!current || !existingMessage) continue;
        const existingActivityIds = new Set(
          existingMessage.parts
            .filter((part) => part.type === 'run_activity' && part.activity?.id)
            .map((part) => part.activity!.id),
        );
        const newParts = activityParts.filter(
          (part) => !part.activity?.id || !existingActivityIds.has(part.activity.id),
        );
        const nextMessage: AiMessage = {
          ...existingMessage,
          status: 'cancelled',
          parts: [...existingMessage.parts, ...newParts],
        };
        // Do NOT add messageId to terminalMessageIds here: backend
        // finalize_run_cancellation may still emit trailing parts before
        // run.terminal seals the message.
        writeTimelineStateSync(scopeKey, {
          ...current,
          messagesById: {
            ...current.messagesById,
            [messageId]: nextMessage,
          },
          activeRunId: current.activeRunId === runId ? null : current.activeRunId,
        });
      }
      return { matchedRealConversationId };
    }

    if (!fallbackScopeKey || activityParts.length === 0) {
      return { matchedRealConversationId: null };
    }
    const cancelledMessage: AiMessage = {
      id: `local-cancelled-${runId}`,
      conversation_id: fallbackScopeKey,
      role: 'assistant',
      content: '',
      content_type: 'parts',
      parts: activityParts,
      run_id: runId,
      status: 'cancelled',
      metadata: {},
      created_at: new Date().toISOString(),
    };
    setLocalFailureMessagesByScope((current) => ({
      ...current,
      [fallbackScopeKey]: [
        ...(current[fallbackScopeKey] ?? []).filter((item) => item.run_id !== runId && item.id !== cancelledMessage.id),
        cancelledMessage,
      ],
    }));
    return { matchedRealConversationId: null };
  }, [writeTimelineStateSync]);

  const replaceMessage = useCallback((updatedMessage: AiMessage) => {
    const conversationId = updatedMessage.conversation_id;
    const current = timelineByConversationRef.current[conversationId];
    if (!current || !(updatedMessage.id in current.messagesById)) return;
    const updatedSeq = Number(updatedMessage.snapshot_sequence ?? 0);
    const advancedSequence = updatedSeq > current.lastSequence;
    const nextLastSequence = advancedSequence ? updatedSeq : current.lastSequence;
    const normalizedStatus = updatedMessage.status.toLowerCase();
    const isTerminalStatus = ['completed', 'failed', 'cancelled'].includes(normalizedStatus);
    const shouldSealTerminal =
      isTerminalStatus
      && updatedMessage.role === 'assistant'
      && Boolean(updatedMessage.run_id)
      && !hasPendingInteractionPart(updatedMessage);
    const terminalMessageIds = new Set(current.terminalMessageIds);
    if (shouldSealTerminal) {
      terminalMessageIds.add(updatedMessage.id);
    } else {
      terminalMessageIds.delete(updatedMessage.id);
    }
    const nextActiveRunId =
      updatedMessage.role === 'assistant'
      && updatedMessage.run_id
      && ['pending', 'running', 'cancelling'].includes(normalizedStatus)
        ? updatedMessage.run_id
        : updatedMessage.run_id && current.activeRunId === updatedMessage.run_id
          ? null
          : current.activeRunId;
    writeTimelineStateSync(conversationId, {
      ...current,
      messagesById: {
        ...current.messagesById,
        [updatedMessage.id]: updatedMessage,
      },
      lastSequence: nextLastSequence,
      lastEventId: advancedSequence ? null : current.lastEventId,
      activeRunId: nextActiveRunId,
      terminalMessageIds,
    });
  }, [writeTimelineStateSync]);

  const replaceResultCard = useCallback((conversationId: string | null, card: AiResultCard, messageId: string) => {
    if (!conversationId) return;
    const current = timelineByConversationRef.current[conversationId];
    if (!current) return;
    let changed = false;
    const nextMessagesById: Record<string, AiMessage> = { ...current.messagesById };
    for (const [id, message] of Object.entries(current.messagesById)) {
      if (id !== messageId && !message.parts.some((part) => part.card?.id === card.id)) continue;
      let messageChanged = false;
      const parts = message.parts.map((part) => {
        if (part.type !== 'result_card' || part.card?.id !== card.id) return part;
        messageChanged = true;
        return { ...part, card };
      });
      if (messageChanged) {
        nextMessagesById[id] = { ...message, parts };
        changed = true;
      }
    }
    if (!changed) return;
    writeTimelineStateSync(conversationId, {
      ...current,
      messagesById: nextMessagesById,
    });
  }, [writeTimelineStateSync]);

  const migratePendingScope = useCallback((pendingKey: string, conversationId: string) => {
    if (!pendingKey || !conversationId || pendingKey === conversationId) return;
    if (isPendingConversationKey(pendingKey)) {
      migratedPendingScopesRef.current.add(pendingKey);
    }
    setOptimisticUserMessagesByScope((current) => {
      const pendingItems = current[pendingKey];
      if (!pendingItems?.length) return current;
      const canonical = timelineByConversationRef.current[conversationId];
      const canonicalMessages = canonical ? selectAiTimelineMessages(canonical) : [];
      const moved = dedupeOptimisticUserMessages(
        canonicalMessages,
        pendingItems.map((item) => ({ ...item, conversation_id: conversationId })),
      );
      const next = { ...current };
      delete next[pendingKey];
      if (moved.length > 0) {
        next[conversationId] = [
          ...(next[conversationId] ?? []).filter(
            (item) => !moved.some((m) => m.id === item.id || (m.client_message_id && m.client_message_id === item.client_message_id)),
          ),
          ...moved,
        ];
      }
      return next;
    });
    setLocalFailureMessagesByScope((current) => {
      if (!(pendingKey in current)) return current;
      const next = { ...current };
      delete next[pendingKey];
      return next;
    });
    if (isPendingConversationKey(pendingKey) && pendingKey in timelineByConversationRef.current) {
      const nextMap = { ...timelineByConversationRef.current };
      const pendingTimeline = nextMap[pendingKey];
      delete nextMap[pendingKey];
      if (pendingTimeline && !(conversationId in nextMap)) {
        nextMap[conversationId] = { ...pendingTimeline, conversationId };
        dirtyConversationIdsRef.current.add(conversationId);
      }
      timelineByConversationRef.current = nextMap;
      dirtyConversationIdsRef.current.add(pendingKey);
      flushPendingDeltas();
    }
  }, [flushPendingDeltas]);

  const removeConversation = useCallback((conversationId: string) => {
    migratedPendingScopesRef.current.delete(conversationId);
    if (conversationId in timelineByConversationRef.current) {
      const nextMap = { ...timelineByConversationRef.current };
      delete nextMap[conversationId];
      timelineByConversationRef.current = nextMap;
      dirtyConversationIdsRef.current.add(conversationId);
      flushPendingDeltas();
    }
    setOptimisticUserMessagesByScope((current) => {
      if (!(conversationId in current)) return current;
      const next = { ...current };
      delete next[conversationId];
      return next;
    });
    setLocalFailureMessagesByScope((current) => {
      if (!(conversationId in current)) return current;
      const next = { ...current };
      delete next[conversationId];
      return next;
    });
  }, [flushPendingDeltas]);

  const getCursor = useCallback((conversationId: string): AiLiveTailCursor => {
    const timeline = timelineByConversationRef.current[conversationId];
    if (timeline) {
      return {
        lastSequence: timeline.lastSequence,
        lastEventId: timeline.lastEventId,
      };
    }
    const cached = queryClient.getQueryData<AiConversationSnapshot | AiMessage[]>(
      scopeFamilyQueryKey(familyScope, queryKeys.aiMessages(conversationId)),
    );
    const snapshotSequence = cached && !Array.isArray(cached) ? Number(cached.snapshot_sequence || 0) : 0;
    return { lastSequence: snapshotSequence, lastEventId: null };
  }, [familyScope, queryClient]);

  const selectMessages = useCallback((
    scopeKey: string | null,
    activeConversationId: string | null,
    snapshotFallback: AiMessage[],
  ): AiMessage[] => {
    const timeline = activeConversationId
      ? timelineByConversationId[activeConversationId]
      : scopeKey
        ? timelineByConversationId[scopeKey]
        : undefined;
    const canonical = timeline ? selectAiTimelineMessages(timeline) : snapshotFallback;
    const optimistic = scopeKey ? optimisticUserMessagesByScope[scopeKey] ?? [] : [];
    const remainingOptimistic = dedupeOptimisticUserMessages(canonical, optimistic);
    const failures = scopeKey ? localFailureMessagesByScope[scopeKey] ?? [] : [];
    const visibleFailures = failures.filter(
      (failure) => !failure.run_id || !canonical.some((item) => item.role === 'assistant' && item.run_id === failure.run_id),
    );
    if (remainingOptimistic.length === 0 && visibleFailures.length === 0) {
      return canonical;
    }
    return [...canonical, ...remainingOptimistic, ...visibleFailures];
  }, [localFailureMessagesByScope, optimisticUserMessagesByScope, timelineByConversationId]);

  return {
    timelineByConversationId,
    timelineByConversationRef,
    optimisticUserMessagesByScope,
    hydrateSnapshot,
    applyTimelineEvent,
    applyChatResponse,
    addOptimisticUserMessage,
    recordSendFailureMessage,
    applyRunCancelled,
    replaceMessage,
    replaceResultCard,
    migratePendingScope,
    removeConversation,
    getCursor,
    selectMessages,
    flushPendingDeltas,
  };
}
