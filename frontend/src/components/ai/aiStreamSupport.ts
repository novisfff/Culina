import type { Dispatch, MutableRefObject, SetStateAction } from 'react';
import { isApiError } from '../../api/client';
import type { AiChatResponse, AiMessagePart, AiTimelineEvent } from '../../api/types/ai';

export type StreamMutationContext = {
  onTimelineEvent?: (event: AiTimelineEvent, conversationKey?: string) => void;
  activeStreamRunIdsByConversationKey: Record<string, string>;
  chatAbortByRunIdRef: MutableRefObject<Record<string, AbortController>>;
  setActiveStreamRunIdsByConversationKey: Dispatch<SetStateAction<Record<string, string>>>;
  startThinking: (runId: string | null | undefined) => void;
  stopThinking: (runId: string | null | undefined) => void;
  applyChatResponse: (response: AiChatResponse, conversationKey: string, runId: string) => void;
  completeStreamFromTimeline: (conversationId: string, sourceConversationKey: string, runId: string | null) => void;
  handoffStreamToLiveTail: (conversationId: string, sourceConversationKey: string, runId: string | null) => void;
  streamFailureMessage: (error: unknown) => string;
  markStreamingAssistantStopped: (conversationKey: string, runId: string | null, text?: string) => void;
  hasSuccessfulOperationResultForRun: (runId: string | null | undefined) => boolean;
  clearInaccessibleConversation: (conversationId: string) => void;
  refreshAfterApprovalSettled: () => Promise<void>;
  isApprovalDecisionSettledPart: (part: AiMessagePart, approvalId: string) => boolean;
};

export function removeRunController(ref: MutableRefObject<Record<string, AbortController>>, runId: string) {
  const { [runId]: _removed, ...remainingControllers } = ref.current;
  ref.current = remainingControllers;
}

export function clearActiveStreamRun(
  setActiveStreamRunIdsByConversationKey: Dispatch<SetStateAction<Record<string, string>>>,
  conversationKey: string,
  runId: string,
) {
  setActiveStreamRunIdsByConversationKey((current) => {
    let changed = false;
    const next = { ...current };
    for (const [key, activeRunId] of Object.entries(current)) {
      if (activeRunId === runId || (key === conversationKey && activeRunId === runId)) {
        delete next[key];
        changed = true;
      }
    }
    return changed ? next : current;
  });
}

export function handleInaccessibleStreamError(
  context: Pick<StreamMutationContext, 'clearInaccessibleConversation'>,
  error: unknown,
  conversationId: string | null | undefined,
) {
  if (!conversationId || !isApiError(error) || error.status !== 404) return false;
  context.clearInaccessibleConversation(conversationId);
  return true;
}
