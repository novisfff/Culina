import { useCallback, useRef, useState } from 'react';
import { api, isApiError } from '../../api/client';
import type { AiChatResponse } from '../../api/types/ai';
import { isExpectedAiStreamAbort } from '../../lib/aiStreamAbort';
import { isPendingConversationKey } from './AiConversationHistory';
import {
  clearActiveStreamRun,
  handleInaccessibleStreamError,
  type StreamMutationContext,
} from './aiStreamSupport';
import type { RetryRunStreamPayload } from './useAiConversationStreams';

export function useAiRetryStream(context: StreamMutationContext) {
  const [retryingRunIds, setRetryingRunIds] = useState<Set<string>>(() => new Set());
  const retryingRunIdsRef = useRef<Set<string>>(new Set());

  const startRetryRun = useCallback(async (payload: RetryRunStreamPayload): Promise<AiChatResponse | null> => {
    if (retryingRunIdsRef.current.has(payload.runId)) {
      return null;
    }
    const nextRetrying = new Set(retryingRunIdsRef.current);
    nextRetrying.add(payload.runId);
    retryingRunIdsRef.current = nextRetrying;
    setRetryingRunIds(nextRetrying);

    const controller = new AbortController();
    context.chatAbortByRunIdRef.current[payload.client_run_id] = controller;
    context.setActiveStreamRunIdsByConversationKey((current) => ({
      ...current,
      [payload.conversationKey]: payload.client_run_id,
    }));
    context.startThinking(payload.client_run_id);

    let streamedConversationId: string | null =
      !isPendingConversationKey(payload.conversationKey)
        ? payload.conversationKey
        : null;
    let sawCanonicalTimelineEvent = false;
    let sawTerminalEvent = false;
    let streamedRunId: string | null = payload.client_run_id;

    try {
      const response = await api.streamRetryAiRun(
        payload.runId,
        {
          client_run_id: payload.client_run_id,
          thinking_tier: payload.thinking_tier,
        },
        {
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
            context.onTimelineEvent?.(event, payload.conversationKey);
          },
        },
      );
      context.applyChatResponse(response, payload.conversationKey, payload.client_run_id);
      return response;
    } catch (error) {
      if (isExpectedAiStreamAbort(error, controller.signal)) {
        await context.refreshAfterApprovalSettled();
        throw controller.signal.reason ?? error;
      }
      const targetConversationId = streamedConversationId ?? payload.conversationKey;
      if (handleInaccessibleStreamError(context, error, targetConversationId)) throw error;

      if (sawCanonicalTimelineEvent && streamedConversationId && !isApiError(error)) {
        if (sawTerminalEvent) {
          context.completeStreamFromTimeline(streamedConversationId, payload.conversationKey, streamedRunId);
          return null;
        }
        context.handoffStreamToLiveTail(streamedConversationId, payload.conversationKey, streamedRunId);
        return null;
      }

      let operationResultPersisted = context.hasSuccessfulOperationResultForRun(streamedRunId);
      try {
        await context.refreshAfterApprovalSettled();
        if (!operationResultPersisted) {
          operationResultPersisted = context.hasSuccessfulOperationResultForRun(streamedRunId);
        }
      } catch {
        // Keep the original retry failure intact if refresh fails.
      }
      context.stopThinking(payload.client_run_id);
      if (operationResultPersisted) {
        return null;
      }
      if (sawCanonicalTimelineEvent) {
        context.markStreamingAssistantStopped(
          payload.conversationKey,
          streamedRunId,
          `AI 处理失败：${context.streamFailureMessage(error)}`,
        );
      }
      throw error;
    } finally {
      context.stopThinking(payload.client_run_id);
      delete context.chatAbortByRunIdRef.current[payload.client_run_id];
      clearActiveStreamRun(context.setActiveStreamRunIdsByConversationKey, payload.conversationKey, payload.client_run_id);
      const updatedRetrying = new Set(retryingRunIdsRef.current);
      updatedRetrying.delete(payload.runId);
      retryingRunIdsRef.current = updatedRetrying;
      setRetryingRunIds(updatedRetrying);
    }
  }, [context]);

  return {
    startRetryRun,
    retryingRunIds,
  };
}
