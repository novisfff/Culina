import { useMemo } from 'react';
import type { AiChatAttachment, AiChatResponse, AiHumanInputRequest, AiMessage, AiThinkingTier } from '../../../api/types';
import type { AiApprovalDecisionSubmit } from '../timeline/AiConversationThread';
import { useAiHumanInputStream } from './useAiHumanInputStream';
import { useAiApprovalStream } from './useAiApprovalStream';
import type { StreamMutationContext } from './aiStreamSupport';
import { useAiChatStream } from './useAiChatStream';
import { useAiRetryStream } from './useAiRetryStream';

export type ChatStreamPayload = {
  message: string;
  conversationKey: string;
  conversation_id?: string;
  client_message_id?: string;
  client_run_id: string;
  quick_task?: string;
  subject?: Record<string, unknown>;
  attachments?: AiChatAttachment[];
  thinking_tier?: AiThinkingTier;
};

export type RetryRunStreamPayload = {
  runId: string;
  conversationKey: string;
  client_run_id: string;
  thinking_tier?: AiThinkingTier;
};

export type ApprovalStreamPayload = {
  approval: Parameters<AiApprovalDecisionSubmit>[0];
  decision: 'approved' | 'rejected';
  values: Record<string, unknown>;
  comment?: string;
};

export type HumanInputStreamPayload = {
  message: AiMessage;
  request: AiHumanInputRequest;
  response: { selected_option_ids?: string[]; text?: string };
};

export type AiConversationStreams = {
  startChat: (payload: ChatStreamPayload) => Promise<AiChatResponse | null>;
  startRetryRun: (payload: RetryRunStreamPayload) => Promise<AiChatResponse | null>;
  startApproval: (payload: ApprovalStreamPayload) => Promise<void>;
  startHumanInput: (payload: HumanInputStreamPayload) => Promise<AiChatResponse | null>;
  retryingRunIds: Set<string>;
  submittingApprovalIds: Set<string>;
  submittingHumanInputRequestIds: Set<string>;
  submittingHumanInputByRequestId: Record<string, { messageId: string; conversationId: string; runId: string | null }>;
};

export function useAiConversationStreams(context: StreamMutationContext): AiConversationStreams {
  const approval = useAiApprovalStream(context);
  const humanInput = useAiHumanInputStream(context);
  const startChat = useAiChatStream(context);
  const retry = useAiRetryStream(context);

  return useMemo(() => ({
    startChat,
    startRetryRun: retry.startRetryRun,
    startApproval: approval.startApproval,
    startHumanInput: humanInput.startHumanInput,
    retryingRunIds: retry.retryingRunIds,
    submittingApprovalIds: approval.submittingApprovalIds,
    submittingHumanInputRequestIds: humanInput.submittingRequestIds,
    submittingHumanInputByRequestId: humanInput.submittingByRequestId,
  }), [
    approval.startApproval,
    approval.submittingApprovalIds,
    humanInput.startHumanInput,
    humanInput.submittingByRequestId,
    humanInput.submittingRequestIds,
    retry.retryingRunIds,
    retry.startRetryRun,
    startChat,
  ]);
}
