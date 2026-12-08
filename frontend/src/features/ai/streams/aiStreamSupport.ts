import type { Dispatch, MutableRefObject, SetStateAction } from 'react';
import { isApiError } from '../../../api/client';
import type { AiChatResponse, AiMessagePart, AiTimelineEvent } from '../../../api/types/ai';
import { isExpectedAiStreamAbort } from '../../../lib/aiStreamAbort';
import { isPendingConversationKey } from '../workspace/AiConversationHistory';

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
  /** Lightweight conversation-only refresh (aiMessages + aiConversations + revertibles + settled business scopes for runId). */
  refreshConversationState: (conversationId?: string | null, runId?: string | null) => Promise<void>;
  /** Broad app-wide fallback invalidation reserved for uncertain approved-write failures. */
  refreshAfterApprovalSettled: () => Promise<void>;
  isApprovalDecisionSettledPart: (part: AiMessagePart, approvalId: string) => boolean;
};

export type AiTimelineStreamRunnerOptions = {
  conversationKey: string;
  initialConversationId?: string | null;
  runId: string | null | undefined;
  trackStreamedRunId?: boolean;
  resolveApplyRunId?: (response: AiChatResponse, initialRunId: string | null) => string;
  startStream: (handlers: {
    signal: AbortSignal;
    onTimelineEvent: (event: AiTimelineEvent) => void;
  }) => Promise<AiChatResponse>;
  onTimelineEvent?: (event: AiTimelineEvent) => void;
  shouldPropagateErrorDirectly?: (error: unknown) => boolean;
  checkPersistedOperationResult?: boolean;
  hasLocalPersistedOperationResult?: () => boolean;
  resolveOnPersistedOperationResult?: boolean;
  markFailureMode?: 'always' | 'if_canonical';
  onCanonicalStreamError?: (error: unknown) => void;
  preferAbortReason?: boolean;
  useBroadRefreshOnUncertainError?: boolean;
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

async function runBestEffortRefresh(
  context: StreamMutationContext,
  options: { useBroad: boolean; conversationId: string | null; runId?: string | null },
) {
  try {
    if (options.useBroad) {
      await context.refreshAfterApprovalSettled();
    } else {
      await context.refreshConversationState(options.conversationId, options.runId);
    }
  } catch {
    // A failed refresh must never mask the primary stream error or abort.
  }
}

/**
 * Unified SSE timeline stream executor shared by chat, approval, human-input, and retry flows.
 * Centralizes AbortController registration, Live-Tail handoff, 404 cleanup, persisted-write
 * verification, single-pass error recovery, and decoupled cache refresh.
 */
export async function runAiTimelineStream(
  getContext: () => StreamMutationContext,
  options: AiTimelineStreamRunnerOptions,
): Promise<AiChatResponse | null> {
  const {
    conversationKey,
    initialConversationId = null,
    runId = null,
    trackStreamedRunId = false,
    resolveApplyRunId,
    startStream,
    onTimelineEvent,
    shouldPropagateErrorDirectly,
    checkPersistedOperationResult = false,
    hasLocalPersistedOperationResult,
    resolveOnPersistedOperationResult = false,
    markFailureMode = 'always',
    onCanonicalStreamError,
    preferAbortReason = false,
    useBroadRefreshOnUncertainError = false,
  } = options;

  const controller = new AbortController();
  const initialContext = getContext();
  if (runId) {
    initialContext.chatAbortByRunIdRef.current = {
      ...initialContext.chatAbortByRunIdRef.current,
      [runId]: controller,
    };
    initialContext.setActiveStreamRunIdsByConversationKey((current) => ({
      ...current,
      [conversationKey]: runId,
    }));
    initialContext.startThinking(runId);
  }

  let streamedConversationId: string | null =
    initialConversationId && !isPendingConversationKey(initialConversationId)
      ? initialConversationId
      : null;
  let streamedRunId: string | null = runId ?? null;
  let sawCanonicalTimelineEvent = false;
  let sawTerminalEvent = false;

  try {
    const response = await startStream({
      signal: controller.signal,
      onTimelineEvent: (event) => {
        sawCanonicalTimelineEvent = true;
        if (event.conversation_id && !isPendingConversationKey(event.conversation_id)) {
          streamedConversationId = event.conversation_id;
        }
        if (trackStreamedRunId && event.run_id) {
          streamedRunId = event.run_id;
        }
        if (event.is_terminal || event.event_type === 'run.terminal') {
          sawTerminalEvent = true;
        }
        getContext().onTimelineEvent?.(event, conversationKey);
        onTimelineEvent?.(event);
      },
    });
    const ctx = getContext();
    const applyRunId = resolveApplyRunId
      ? resolveApplyRunId(response, runId)
      : (runId ?? response.run.id);
    ctx.applyChatResponse(response, conversationKey, applyRunId);
    return response;
  } catch (error) {
    const ctx = getContext();
    const effectiveRunId = trackStreamedRunId ? streamedRunId : (runId ?? null);
    const targetConversationId = streamedConversationId ?? initialConversationId ?? conversationKey;

    if (isExpectedAiStreamAbort(error, controller.signal)) {
      const alreadyPersisted = Boolean(
        checkPersistedOperationResult
        && (hasLocalPersistedOperationResult?.() || ctx.hasSuccessfulOperationResultForRun(effectiveRunId)),
      );
      await runBestEffortRefresh(ctx, {
        useBroad: useBroadRefreshOnUncertainError && !alreadyPersisted,
        conversationId: streamedConversationId,
        runId: effectiveRunId,
      });
      const latestCtx = getContext();
      const persistedAfterRefresh = alreadyPersisted
        || Boolean(checkPersistedOperationResult && latestCtx.hasSuccessfulOperationResultForRun(effectiveRunId));
      if (persistedAfterRefresh && resolveOnPersistedOperationResult) {
        return null;
      }
      throw preferAbortReason ? (controller.signal.reason ?? error) : error;
    }

    if (shouldPropagateErrorDirectly?.(error)) {
      ctx.stopThinking(runId);
      throw error;
    }

    const initiallyPersisted = Boolean(
      checkPersistedOperationResult
      && (hasLocalPersistedOperationResult?.() || ctx.hasSuccessfulOperationResultForRun(effectiveRunId)),
    );

    if (!initiallyPersisted && handleInaccessibleStreamError(ctx, error, targetConversationId)) {
      throw error;
    }

    // Once canonical timeline events have arrived from the server, the run is
    // durably persisted. A transport drop (non-ApiError) should settle cleanly
    // if run.terminal already arrived or hand off to Live-Tail SSE rather than
    // marking the message failed and restoring the user's draft.
    if (sawCanonicalTimelineEvent && streamedConversationId && !isApiError(error)) {
      if (sawTerminalEvent) {
        ctx.completeStreamFromTimeline(streamedConversationId, conversationKey, effectiveRunId);
        return null;
      }
      ctx.handoffStreamToLiveTail(streamedConversationId, conversationKey, effectiveRunId);
      return null;
    }

    let operationResultPersisted = initiallyPersisted;
    if (checkPersistedOperationResult) {
      await runBestEffortRefresh(ctx, {
        useBroad: useBroadRefreshOnUncertainError && !operationResultPersisted,
        conversationId: streamedConversationId,
        runId: effectiveRunId,
      });
      const latestCtx = getContext();
      if (!operationResultPersisted) {
        operationResultPersisted = latestCtx.hasSuccessfulOperationResultForRun(effectiveRunId);
      }
    }

    if (operationResultPersisted && resolveOnPersistedOperationResult) {
      return null;
    }

    const latestCtx = getContext();
    latestCtx.stopThinking(runId);
    const shouldMarkStopped = !operationResultPersisted
      && (markFailureMode === 'always' || sawCanonicalTimelineEvent);
    if (shouldMarkStopped) {
      latestCtx.markStreamingAssistantStopped(
        conversationKey,
        effectiveRunId,
        `AI 处理失败：${latestCtx.streamFailureMessage(error)}`,
      );
    }
    if (sawCanonicalTimelineEvent) {
      onCanonicalStreamError?.(error);
    }
    throw error;
  } finally {
    const ctx = getContext();
    if (runId) {
      ctx.stopThinking(runId);
      removeRunController(ctx.chatAbortByRunIdRef, runId);
      clearActiveStreamRun(ctx.setActiveStreamRunIdsByConversationKey, conversationKey, runId);
    }
  }
}
