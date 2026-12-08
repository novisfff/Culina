import { useCallback, useRef } from 'react';
import { api } from '../../../api/client';
import type { AiChatResponse } from '../../../api/types/ai';
import { isPendingConversationKey } from '../workspace/AiConversationHistory';
import { runAiTimelineStream, type StreamMutationContext } from './aiStreamSupport';
import type { ChatStreamPayload } from './useAiConversationStreams';

const persistedRunStreamErrors = new WeakSet<object>();

export function markPersistedRunStreamError(error: unknown): void {
  if (error && (typeof error === 'object' || typeof error === 'function')) {
    persistedRunStreamErrors.add(error as object);
  }
}

export function isPersistedRunStreamError(error: unknown): boolean {
  return Boolean(
    error
    && (typeof error === 'object' || typeof error === 'function')
    && persistedRunStreamErrors.has(error as object),
  );
}

export function useAiChatStream(context: StreamMutationContext) {
  const contextRef = useRef(context);
  contextRef.current = context;

  return useCallback(async (payload: ChatStreamPayload): Promise<AiChatResponse | null> => {
    const { conversationKey, ...requestPayload } = payload;
    const initialConversationId =
      payload.conversation_id && !isPendingConversationKey(payload.conversation_id)
        ? payload.conversation_id
        : null;
    return runAiTimelineStream(() => contextRef.current, {
      conversationKey,
      initialConversationId,
      runId: payload.client_run_id,
      trackStreamedRunId: true,
      resolveApplyRunId: () => payload.client_run_id,
      startStream: (handlers) => api.streamChatAi(requestPayload, handlers),
      checkPersistedOperationResult: true,
      resolveOnPersistedOperationResult: false,
      markFailureMode: 'always',
      onCanonicalStreamError: markPersistedRunStreamError,
      preferAbortReason: true,
    });
  }, []);
}
