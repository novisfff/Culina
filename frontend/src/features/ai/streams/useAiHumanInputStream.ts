import { useCallback, useRef, useState } from 'react';
import { api } from '../../../api/client';
import type { AiChatResponse } from '../../../api/types/ai';
import { isPendingConversationKey } from '../workspace/AiConversationHistory';
import { runAiTimelineStream, type StreamMutationContext } from './aiStreamSupport';
import type { HumanInputStreamPayload } from './useAiConversationStreams';

export function useAiHumanInputStream(context: StreamMutationContext) {
  const contextRef = useRef(context);
  contextRef.current = context;
  const [submittingRequestIds, setSubmittingRequestIds] = useState<Set<string>>(() => new Set());
  const submittingRequestIdsRef = useRef<Set<string>>(new Set());
  const [submittingByRequestId, setSubmittingByRequestId] = useState<
    Record<string, { messageId: string; conversationId: string; runId: string | null }>
  >({});

  const startHumanInput = useCallback(async (payload: HumanInputStreamPayload): Promise<AiChatResponse | null> => {
    const conversationKey = payload.message.conversation_id;
    const runId = payload.message.run_id;
    const requestId = payload.request.id;
    if (submittingRequestIdsRef.current.has(requestId)) {
      return null;
    }
    const nextSubmitting = new Set(submittingRequestIdsRef.current);
    nextSubmitting.add(requestId);
    submittingRequestIdsRef.current = nextSubmitting;
    setSubmittingRequestIds(nextSubmitting);
    setSubmittingByRequestId((current) => ({
      ...current,
      [requestId]: { messageId: payload.message.id, conversationId: conversationKey, runId: runId ?? null },
    }));

    try {
      return await runAiTimelineStream(() => contextRef.current, {
        conversationKey,
        initialConversationId: !isPendingConversationKey(conversationKey) ? conversationKey : null,
        runId,
        trackStreamedRunId: false,
        resolveApplyRunId: (response) => runId ?? response.run.id,
        startStream: (handlers) => api.streamAiHumanInputResponse(conversationKey, requestId, payload.response, handlers),
        checkPersistedOperationResult: false,
        markFailureMode: 'always',
        preferAbortReason: false,
      });
    } finally {
      const updatedSubmitting = new Set(submittingRequestIdsRef.current);
      updatedSubmitting.delete(requestId);
      submittingRequestIdsRef.current = updatedSubmitting;
      setSubmittingRequestIds(updatedSubmitting);
      setSubmittingByRequestId((current) => {
        const next = { ...current };
        delete next[requestId];
        return next;
      });
    }
  }, []);

  return { startHumanInput, submittingRequestIds, submittingByRequestId };
}
