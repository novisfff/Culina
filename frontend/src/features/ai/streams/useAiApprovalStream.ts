import { useCallback, useRef, useState } from 'react';
import { aiChangesetCommitConflictFromError } from '../../../api/aiApi';
import { api } from '../../../api/client';
import { isPendingConversationKey } from '../workspace/AiConversationHistory';
import { isSuccessfulOperationResultCard } from '../workspace/aiWorkspaceHelpers';
import { runAiTimelineStream, type StreamMutationContext } from './aiStreamSupport';
import type { ApprovalStreamPayload } from './useAiConversationStreams';

function isSuccessfulApprovalResultPart(part: { type?: unknown; card?: unknown }, approvalId: string) {
  if (part.type !== 'result_card' || !part.card || typeof part.card !== 'object') return false;
  const card = part.card as { type?: unknown; data?: Record<string, unknown> };
  const approval = card.data?.approvalId ?? card.data?.approval_id;
  return String(approval ?? '') === approvalId && isSuccessfulOperationResultCard(card as never);
}

function responseHasSuccessfulApprovalResult(
  response: { message?: { parts?: Array<{ type?: unknown; card?: unknown }> }; included?: { result_cards?: Array<unknown> } },
  approvalId: string,
) {
  if (response.message?.parts?.some((part) => isSuccessfulApprovalResultPart(part, approvalId))) return true;
  return response.included?.result_cards?.some((card) => {
    if (!card || typeof card !== 'object') return false;
    const value = card as { data?: Record<string, unknown> };
    const approval = value.data?.approvalId ?? value.data?.approval_id;
    return String(approval ?? '') === approvalId && isSuccessfulOperationResultCard(card as never);
  }) ?? false;
}

export function useAiApprovalStream(context: StreamMutationContext) {
  const contextRef = useRef(context);
  contextRef.current = context;
  const [submittingApprovalIds, setSubmittingApprovalIds] = useState<Set<string>>(() => new Set());
  const submittingApprovalIdsRef = useRef<Set<string>>(new Set());

  const startApproval = useCallback(async (payload: ApprovalStreamPayload) => {
    const ctx = contextRef.current;
    const conversationKey = payload.approval.conversation_id;
    const runId = payload.approval.run_id;
    const approvalId = payload.approval.id;
    if (submittingApprovalIdsRef.current.has(approvalId)) {
      return;
    }
    if (runId && ctx.activeStreamRunIdsByConversationKey[conversationKey] === runId) {
      throw new Error('当前确认结果已经在处理中，请稍后查看结果。');
    }

    const nextSubmitting = new Set(submittingApprovalIdsRef.current);
    nextSubmitting.add(approvalId);
    submittingApprovalIdsRef.current = nextSubmitting;
    setSubmittingApprovalIds(nextSubmitting);

    let settleResult: (() => void) | null = null;
    let rejectResult: ((error: unknown) => void) | null = null;
    let settled = false;
    const decisionResultVisible = new Promise<void>((resolve, reject) => {
      settleResult = resolve;
      rejectResult = reject;
    });
    const settle = () => {
      if (settled) return;
      settled = true;
      settleResult?.();
    };
    const reject = (error: unknown) => {
      if (settled) return;
      settled = true;
      rejectResult?.(error);
    };

    const decisionPayload = {
      decision: payload.decision,
      draft_version: payload.approval.draft_version ?? 1,
      ...(payload.approval.changeset_id ? { changeset_version: payload.approval.changeset_version ?? 1 } : {}),
      values: payload.values,
      comment: payload.comment,
    };

    let successfulOperationResultReceived = false;
    try {
      void runAiTimelineStream(() => contextRef.current, {
        conversationKey,
        initialConversationId: !isPendingConversationKey(conversationKey) ? conversationKey : null,
        runId,
        trackStreamedRunId: false,
        resolveApplyRunId: (response) => runId ?? response.run.id,
        startStream: (handlers) => api.streamAiApprovalDecision(conversationKey, approvalId, decisionPayload, {
          ...handlers,
          onResponse: (response) => {
            if (responseHasSuccessfulApprovalResult(response, approvalId)) {
              successfulOperationResultReceived = true;
            }
          },
        }),
        onTimelineEvent: (event) => {
          const part = event.payload?.part;
          if (part && typeof part === 'object' && !Array.isArray(part)) {
            if (isSuccessfulApprovalResultPart(part as { type?: unknown; card?: unknown }, approvalId)) {
              successfulOperationResultReceived = true;
            }
            if (contextRef.current.isApprovalDecisionSettledPart(part as never, approvalId)) {
              settle();
            }
          }
        },
        shouldPropagateErrorDirectly: (error) => aiChangesetCommitConflictFromError(error) !== null,
        checkPersistedOperationResult: true,
        hasLocalPersistedOperationResult: () => successfulOperationResultReceived,
        resolveOnPersistedOperationResult: true,
        markFailureMode: 'always',
        preferAbortReason: false,
        useBroadRefreshOnUncertainError: payload.decision === 'approved',
      }).then(() => {
        settle();
      }).catch((error) => {
        reject(error);
      });
      await decisionResultVisible;
    } finally {
      const updatedSubmitting = new Set(submittingApprovalIdsRef.current);
      updatedSubmitting.delete(approvalId);
      submittingApprovalIdsRef.current = updatedSubmitting;
      setSubmittingApprovalIds(updatedSubmitting);
    }
  }, []);

  return { startApproval, submittingApprovalIds };
}
