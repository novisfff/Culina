import { useCallback, useRef, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api, isApiError } from '../../../api/client';
import { queryKeys, scopeFamilyQueryKey } from '../../../api/queryKeys';
import type { AiConversation, AiConversationVisibility, AiThinkingTier } from '../../../api/types';

export type AiConversationMutationOwner = 'ai-conversation';

export type UseAiConversationMutationsOptions = {
  familyScope: string | null | undefined;
  conversations: AiConversation[];
  activeConversationId: string | null;
  onActiveConversationDeleted: (nextConversationId: string | null) => void;
  onConversationDeletedCleanup: (conversationId: string) => void;
  onClearThinkingTierScope: (conversationId: string) => void;
  onFeedback: (message: string) => void;
};

export function useAiConversationMutations({
  familyScope,
  conversations,
  activeConversationId,
  onActiveConversationDeleted,
  onConversationDeletedCleanup,
  onClearThinkingTierScope,
  onFeedback,
}: UseAiConversationMutationsOptions) {
  const queryClient = useQueryClient();
  const [deletingConversationId, setDeletingConversationId] = useState<string | null>(null);
  const [pendingDeleteConversation, setPendingDeleteConversation] = useState<AiConversation | null>(null);

  const latestRef = useRef({
    familyScope,
    conversations,
    activeConversationId,
    onActiveConversationDeleted,
    onConversationDeletedCleanup,
    onClearThinkingTierScope,
    onFeedback,
  });
  latestRef.current = {
    familyScope,
    conversations,
    activeConversationId,
    onActiveConversationDeleted,
    onConversationDeletedCleanup,
    onClearThinkingTierScope,
    onFeedback,
  };

  const deleteConversationMutation = useMutation({
    mutationFn: api.deleteAiConversation,
    onSuccess: async (_, conversationId) => {
      const latest = latestRef.current;
      const remainingConversations = latest.conversations.filter((conversation) => conversation.id !== conversationId);
      if (conversationId === latest.activeConversationId) {
        const nextConversation = remainingConversations[0] ?? null;
        latest.onActiveConversationDeleted(nextConversation?.id ?? null);
      }
      latest.onConversationDeletedCleanup(conversationId);
      await queryClient.invalidateQueries({ queryKey: queryKeys.aiConversations });
      queryClient.removeQueries({ queryKey: queryKeys.aiMessages(conversationId) });
      queryClient.removeQueries({ queryKey: queryKeys.aiConversationRevertibleOperations(conversationId) });
      setPendingDeleteConversation(null);
    },
    onError: (error) => {
      setPendingDeleteConversation(null);
      latestRef.current.onFeedback(
        isApiError(error) && error.status === 409
          ? '会话正在生成回复，请先等待完成或取消当前任务'
          : error instanceof Error ? error.message : '删除会话失败',
      );
    },
    onSettled: () => setDeletingConversationId(null),
  });

  const visibilityMutation = useMutation({
    mutationFn: ({ conversationId, visibility }: { conversationId: string; visibility: AiConversationVisibility }) =>
      api.updateAiConversationVisibility(conversationId, visibility),
    onSuccess: (updated) => {
      queryClient.setQueryData<AiConversation[]>(
        scopeFamilyQueryKey(latestRef.current.familyScope, queryKeys.aiConversations),
        (items = []) => items.map((item) => (item.id === updated.id ? updated : item)),
      );
    },
    onError: (error) => {
      latestRef.current.onFeedback(
        isApiError(error) && error.status === 409
          ? '会话正在生成回复，请先等待完成或取消当前任务'
          : error instanceof Error ? error.message : '更新公开状态失败',
      );
    },
  });

  const thinkingTierMutation = useMutation({
    mutationFn: ({ conversationId, tier }: { conversationId: string; tier: AiThinkingTier }) =>
      api.updateAiConversationThinkingTier(conversationId, tier),
    onMutate: async () => {
      await queryClient.cancelQueries({ queryKey: queryKeys.aiConversations });
    },
    onSuccess: (updated) => {
      queryClient.setQueryData<AiConversation[]>(
        scopeFamilyQueryKey(latestRef.current.familyScope, queryKeys.aiConversations),
        (items = []) => (
          items.some((item) => item.id === updated.id)
            ? items.map((item) => (item.id === updated.id ? updated : item))
            : [updated, ...items]
        ),
      );
      latestRef.current.onClearThinkingTierScope(updated.id);
    },
    onError: (error, variables) => {
      latestRef.current.onClearThinkingTierScope(variables.conversationId);
      latestRef.current.onFeedback(
        isApiError(error) && error.status === 409
          ? '会话正在生成回复，请先等待完成或取消当前任务'
          : error instanceof Error ? error.message : '更新思考强度失败',
      );
    },
  });

  const requestDeleteConversation = useCallback((conversation: AiConversation) => {
    if (deleteConversationMutation.isPending) return;
    setPendingDeleteConversation(conversation);
  }, [deleteConversationMutation.isPending]);

  const cancelDeleteConversation = useCallback(() => {
    setPendingDeleteConversation(null);
  }, []);

  const confirmDeleteConversation = useCallback(() => {
    if (!pendingDeleteConversation || deleteConversationMutation.isPending) return;
    const conversation = pendingDeleteConversation;
    setDeletingConversationId(conversation.id);
    deleteConversationMutation.mutate(conversation.id);
  }, [deleteConversationMutation, pendingDeleteConversation]);

  const changeConversationVisibility = useCallback(
    (conversation: AiConversation, visibility: AiConversationVisibility) => {
      if (visibilityMutation.isPending) return;
      visibilityMutation.mutate({ conversationId: conversation.id, visibility });
    },
    [visibilityMutation],
  );

  const updateThinkingTier = useCallback(
    (conversationId: string, tier: AiThinkingTier) => {
      thinkingTierMutation.mutate({ conversationId, tier });
    },
    [thinkingTierMutation],
  );

  const updatingConversationId = visibilityMutation.isPending
    ? visibilityMutation.variables?.conversationId ?? null
    : deletingConversationId;

  return {
    pendingDeleteConversation,
    isDeletingConversation: deleteConversationMutation.isPending,
    isUpdatingThinkingTier: thinkingTierMutation.isPending,
    updatingConversationId,
    requestDeleteConversation,
    cancelDeleteConversation,
    confirmDeleteConversation,
    changeConversationVisibility,
    updateThinkingTier,
  };
}
