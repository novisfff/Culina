import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import { queryKeys, scopeFamilyQueryKey } from '../api/queryKeys';
import type { AiConversation } from '../api/types';
import { useFamilyIdScope } from '../auth/AuthContext';

const RUNNING_CONVERSATION_STATUSES = new Set(['pending', 'running', 'cancelling']);
const WAITING_CONVERSATION_STATUSES = new Set(['waiting_approval', 'waiting_input']);

export const AI_CONVERSATIONS_RUNNING_POLL_MS = 4000;
export const AI_CONVERSATIONS_WAITING_POLL_MS = 8000;
export const AI_CONVERSATIONS_IDLE_POLL_MS = 15000;

export function resolveAiConversationsRefetchInterval(
  conversations: AiConversation[] | undefined,
  active: boolean,
): number | false {
  if (!active) return false;
  if (!conversations || conversations.length === 0) {
    return AI_CONVERSATIONS_IDLE_POLL_MS;
  }
  const hasRunning = conversations.some((item) => {
    const status = (item.last_run_status ?? '').toLowerCase();
    if (RUNNING_CONVERSATION_STATUSES.has(status)) return true;
    if (WAITING_CONVERSATION_STATUSES.has(status)) return false;
    return typeof item.context?.activeRunId === 'string' && item.context.activeRunId.length > 0 && status !== 'completed' && status !== 'failed' && status !== 'cancelled';
  });
  if (hasRunning) return AI_CONVERSATIONS_RUNNING_POLL_MS;
  const hasWaiting = conversations.some((item) =>
    WAITING_CONVERSATION_STATUSES.has((item.last_run_status ?? '').toLowerCase()),
  );
  return hasWaiting ? AI_CONVERSATIONS_WAITING_POLL_MS : AI_CONVERSATIONS_IDLE_POLL_MS;
}

export function useAiQueries({
  isAuthenticated,
  enabled,
  familyId,
}: {
  isAuthenticated: boolean;
  enabled: boolean;
  familyId?: string | null;
}) {
  const familyScope = useFamilyIdScope(familyId?.trim() || undefined);
  const active = isAuthenticated && enabled;
  return {
    aiConversationsQuery: useQuery({
      queryKey: scopeFamilyQueryKey(familyScope, queryKeys.aiConversations),
      queryFn: ({ signal }) => api.getAiConversations(signal ? { signal } : undefined),
      enabled: active,
      refetchInterval: (query) => resolveAiConversationsRefetchInterval(query.state.data, active),
      refetchIntervalInBackground: false,
    }),
  };
}
