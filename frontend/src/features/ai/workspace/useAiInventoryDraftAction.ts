import { useMutation, useQueryClient } from '@tanstack/react-query';
import type { Dispatch, SetStateAction } from 'react';
import { api } from '../../../api/client';
import { queryKeys, scopeFamilyQueryKey } from '../../../api/queryKeys';
import { useFamilyIdScope } from '../../../auth/AuthContext';
import type {
  AiConversationSnapshot,
  AiInventoryCardAction,
  AiInventoryResultItem,
  AiMessage,
  AiResultCard,
} from '../../../api/types';
import { updateAiConversationSnapshot } from './aiWorkspaceHelpers';

type InventoryDraftRequest = {
  item: AiInventoryResultItem;
  action: AiInventoryCardAction;
  card: AiResultCard;
  messageId: string;
  partId: string;
};

const ACTION_LABELS: Record<AiInventoryCardAction, string> = {
  restock: '补货',
  consume: '扣减库存',
  dispose: '丢弃',
};

export function useAiInventoryDraftAction({
  familyId,
  onMessageUpdated,
  setFeedback,
}: {
  familyId?: string | null;
  onMessageUpdated: (message: AiMessage) => void;
  setFeedback: Dispatch<SetStateAction<string>>;
}) {
  const familyScope = useFamilyIdScope(familyId?.trim() || undefined);
  const queryClient = useQueryClient();
  const mutation = useMutation({
    mutationFn: (payload: InventoryDraftRequest) => api.createAiInventoryOperationDraft(payload.messageId, {
      part_id: payload.partId,
      card_id: payload.card.id,
      item_id: payload.item.id,
      action: payload.action,
    }),
    onSuccess: async (updatedMessage, payload) => {
      queryClient.setQueryData<AiConversationSnapshot>(
        scopeFamilyQueryKey(familyScope, queryKeys.aiMessages(updatedMessage.conversation_id)),
        (snapshot) => updateAiConversationSnapshot(snapshot, (items) =>
          items.map((item) => (item.id === updatedMessage.id ? updatedMessage : item))),
      );
      onMessageUpdated(updatedMessage);
      await queryClient.invalidateQueries({ queryKey: queryKeys.aiConversations });
      setFeedback(`${payload.item.name}的${ACTION_LABELS[payload.action]}草稿已生成，请确认后执行`);
    },
    onError: (reason, payload) => {
      const message = reason instanceof Error && reason.message ? reason.message : '请稍后重试。';
      setFeedback(`${payload.item.name}的${ACTION_LABELS[payload.action]}草稿生成失败：${message}`);
    },
  });

  return {
    isPending: mutation.isPending,
    createDraft: (payload: InventoryDraftRequest) => {
      if (!mutation.isPending) mutation.mutate(payload);
    },
  };
}
