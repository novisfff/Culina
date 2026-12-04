import { useCallback } from 'react';
import { api, isApiError } from '../../api/client';
import type { AiChatResponse } from '../../api/types/ai';
import { isExpectedAiStreamAbort } from '../../lib/aiStreamAbort';
import { isPendingConversationKey } from './AiConversationHistory';
import {
  buildStreamProgressEvent,
  clearActiveStreamRun,
  handleInaccessibleStreamError,
  type StreamMutationContext,
} from './aiStreamSupport';
import type { ChatStreamPayload } from './useAiConversationStreams';

export function useAiChatStream(context: StreamMutationContext) {
  return useCallback(async (payload: ChatStreamPayload): Promise<AiChatResponse | null> => {
    const controller = new AbortController();
    context.chatAbortByRunIdRef.current[payload.client_run_id] = controller;
    context.setActiveStreamRunIdsByConversationKey((current) => ({
      ...current,
      [payload.conversationKey]: payload.client_run_id,
    }));
    context.startThinking(payload.client_run_id);
    const { conversationKey, ...requestPayload } = payload;
    let streamedConversationId: string | null =
      payload.conversation_id && !isPendingConversationKey(payload.conversation_id)
        ? payload.conversation_id
        : null;
    let sawCanonicalTimelineEvent = false;
    let sawTerminalEvent = false;
    let streamedRunId: string | null = payload.client_run_id;
    try {
      const response = await api.streamChatAi(requestPayload, {
        signal: controller.signal,
        onTimelineEvent: (event) => {
          sawCanonicalTimelineEvent = true;
          if (event.conversation_id && !isPendingConversationKey(event.conversation_id)) {
            streamedConversationId = event.conversation_id;
          }
          if (event.run_id) {
            streamedRunId = event.run_id;
          }
          if (event.is_terminal || event.event_type === 'run.terminal') {
            sawTerminalEvent = true;
          }
          context.onTimelineEvent?.(event, conversationKey);
        },
        onProgress: (event) => {
          const nextEvent = buildStreamProgressEvent(event, payload.client_run_id, 'stream');
          context.ensureStreamingAssistantMessage(nextEvent.run_id, conversationKey);
          context.updateThinkingForProgressEvent(nextEvent, payload.client_run_id);
          context.upsertStreamProgressEvent(nextEvent);
        },
        onMessagePart: (event) => context.applyStreamPart(event, conversationKey),
        onMessageDelta: (event) => context.applyStreamDelta(event, conversationKey),
      });
      context.applyChatResponse(response, conversationKey, payload.client_run_id);
      return response;
    } catch (error) {
      if (isExpectedAiStreamAbort(error, controller.signal)) {
        await context.refreshAfterApprovalSettled();
        throw error;
      }
      const targetConversationId = streamedConversationId ?? payload.conversation_id ?? conversationKey;
      if (handleInaccessibleStreamError(context, error, targetConversationId)) throw error;

      // Once canonical timeline events have arrived from the server, the run is
      // durably persisted. A transport drop (non-ApiError) should either settle
      // cleanly if run.terminal already arrived or hand off to Live-Tail SSE
      // rather than marking the message failed and restoring the user's draft.
      if (sawCanonicalTimelineEvent && streamedConversationId && !isApiError(error)) {
        if (sawTerminalEvent) {
          context.completeStreamFromTimeline(streamedConversationId, conversationKey, streamedRunId);
          return null;
        }
        context.handoffStreamToLiveTail(streamedConversationId, conversationKey, streamedRunId);
        return null;
      }

      let operationResultPersisted = context.hasSuccessfulOperationResultForRun(payload.client_run_id);
      try {
        await context.refreshAfterApprovalSettled();
        if (!operationResultPersisted) {
          operationResultPersisted = context.hasSuccessfulOperationResultForRun(payload.client_run_id);
        }
      } catch {
        // A failed refresh must not hide the original stream error.
      }
      context.stopThinking(payload.client_run_id);
      if (!operationResultPersisted) {
        context.markStreamingAssistantStopped(payload.client_run_id, `AI 处理失败：${context.streamFailureMessage(error)}`);
      }
      throw error;
    } finally {
      context.stopThinking(payload.client_run_id);
      delete context.chatAbortByRunIdRef.current[payload.client_run_id];
      clearActiveStreamRun(context.setActiveStreamRunIdsByConversationKey, conversationKey, payload.client_run_id);
      delete context.streamConversationTargetRef.current[conversationKey];
      delete context.streamConversationTargetRef.current[payload.client_run_id];
    }
  }, [context]);
}
