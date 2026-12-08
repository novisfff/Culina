import { useCallback, useRef, useState } from 'react';
import { api } from '../../../api/client';
import type { AiChatResponse } from '../../../api/types/ai';
import { isPendingConversationKey } from '../workspace/AiConversationHistory';
import { runAiTimelineStream, type StreamMutationContext } from './aiStreamSupport';
import type { RetryRunStreamPayload } from './useAiConversationStreams';

export function useAiRetryStream(context: StreamMutationContext) {
  const contextRef = useRef(context);
  contextRef.current = context;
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

    try {
      return await runAiTimelineStream(() => contextRef.current, {
        conversationKey: payload.conversationKey,
        initialConversationId: !isPendingConversationKey(payload.conversationKey) ? payload.conversationKey : null,
        runId: payload.client_run_id,
        trackStreamedRunId: true,
        resolveApplyRunId: () => payload.client_run_id,
        startStream: (handlers) => api.streamRetryAiRun(
          payload.runId,
          {
            client_run_id: payload.client_run_id,
            thinking_tier: payload.thinking_tier,
          },
          handlers,
        ),
        checkPersistedOperationResult: true,
        resolveOnPersistedOperationResult: true,
        markFailureMode: 'if_canonical',
        preferAbortReason: true,
      });
    } finally {
      const updatedRetrying = new Set(retryingRunIdsRef.current);
      updatedRetrying.delete(payload.runId);
      retryingRunIdsRef.current = updatedRetrying;
      setRetryingRunIds(updatedRetrying);
    }
  }, []);

  return {
    startRetryRun,
    retryingRunIds,
  };
}
