import { createContext, createElement, useContext, useMemo, useRef, useState, type ReactNode } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { aiApi, aiOperationRevertConflictFromError } from '../../api/aiApi';
import { invalidateAfterAiOperationSettled } from '../../api/cacheInvalidation';
import { isApiError } from '../../api/request';
import type { AiCacheScope, AiResultCard } from '../../api/types';

type RevertOperationInput = {
  operationId: string;
  changesetId?: string | null;
  conversationId: string;
  onResultCard: (card: AiResultCard) => void;
};

type RevertOperationState = {
  phase: 'pending' | 'temporary_error' | 'succeeded' | 'permanent_conflict';
  announcement: string;
  resultCard: AiResultCard | null;
};

function revertTargetKey(operationId: string, changesetId?: string | null) {
  return changesetId ? `changeset:${changesetId}` : operationId;
}

function extractChangesetRevertError(error: unknown): { permanent: boolean; message: string } | null {
  if (!isApiError(error) || error.status !== 409) return null;
  const payload = error.payload;
  const detail = payload && typeof payload === 'object' && !Array.isArray(payload) && 'detail' in payload
    ? (payload as { detail?: unknown }).detail
    : payload;
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const record = detail as { code?: unknown; message?: unknown };
    const code = typeof record.code === 'string' ? record.code : '';
    const message = typeof record.message === 'string' && record.message.trim() ? record.message.trim() : '';
    if (message) {
      const permanent = code === 'revert_expired'
        || code === 'operation_not_revertible'
        || code === 'revert_target_changed'
        || code === 'revert_dependency_exists'
        || code === 'revert_adapter_version_unsupported';
      return { permanent, message };
    }
  }
  return null;
}

export type AiOperationRevertController = {
  states: ReadonlyMap<string, RevertOperationState>;
  mutate: (input: RevertOperationInput) => void;
};

const AiOperationRevertContext = createContext<AiOperationRevertController | null>(null);

function useAiOperationRevertController(): AiOperationRevertController {
  const queryClient = useQueryClient();
  const requestIds = useRef(new Map<string, string>());
  const pendingOperations = useRef(new Set<string>());
  const [states, setStates] = useState<Map<string, RevertOperationState>>(() => new Map());
  const mutation = useMutation({
    networkMode: 'always',
    mutationFn: async (input: RevertOperationInput): Promise<{ result_card: AiResultCard | null; cache_scopes: AiCacheScope[] }> => {
      const targetKey = revertTargetKey(input.operationId, input.changesetId);
      const requestId = requestIds.current.get(targetKey) ?? crypto.randomUUID();
      requestIds.current.set(targetKey, requestId);
      if (!navigator.onLine) throw new TypeError('offline');
      if (input.changesetId) {
        const res = await aiApi.revertAiChangeset(input.changesetId, { client_request_id: requestId });
        return { result_card: res.result_card, cache_scopes: res.cache_scopes };
      }
      const res = await aiApi.revertAiOperation(input.operationId, { client_request_id: requestId });
      return { result_card: res.result_card, cache_scopes: res.cache_scopes };
    },
    onMutate: (input) => {
      const targetKey = revertTargetKey(input.operationId, input.changesetId);
      setStates((current) => new Map(current).set(targetKey, {
        phase: 'pending',
        announcement: '',
        resultCard: current.get(targetKey)?.resultCard ?? null,
      }));
    },
    onSuccess: async (response, input) => {
      const targetKey = revertTargetKey(input.operationId, input.changesetId);
      pendingOperations.current.delete(targetKey);
      requestIds.current.delete(targetKey);
      setStates((current) => new Map(current).set(targetKey, {
        phase: 'succeeded',
        announcement: input.changesetId ? '组合方案已全部撤销' : '操作已撤销',
        resultCard: response.result_card ?? current.get(targetKey)?.resultCard ?? null,
      }));
      if (response.result_card) {
        input.onResultCard(response.result_card);
      }
      await invalidateAfterAiOperationSettled(queryClient, {
        conversationId: input.conversationId,
        cacheScopes: response.cache_scopes,
      });
    },
    onError: async (error, input) => {
      const targetKey = revertTargetKey(input.operationId, input.changesetId);
      pendingOperations.current.delete(targetKey);
      const conflict = aiOperationRevertConflictFromError(error);
      if (!conflict) {
        const changesetError = input.changesetId ? extractChangesetRevertError(error) : null;
        if (changesetError?.permanent) {
          requestIds.current.delete(targetKey);
          setStates((current) => new Map(current).set(targetKey, {
            phase: 'permanent_conflict',
            announcement: changesetError.message,
            resultCard: current.get(targetKey)?.resultCard ?? null,
          }));
          return;
        }
        setStates((current) => new Map(current).set(targetKey, {
          phase: 'temporary_error',
          announcement: changesetError?.message || '撤销失败，请重试',
          resultCard: current.get(targetKey)?.resultCard ?? null,
        }));
        return;
      }
      requestIds.current.delete(targetKey);
      setStates((current) => new Map(current).set(targetKey, {
        phase: 'permanent_conflict',
        announcement: conflict.message,
        resultCard: conflict.result_card,
      }));
      input.onResultCard(conflict.result_card);
      await invalidateAfterAiOperationSettled(queryClient, {
        conversationId: input.conversationId,
        cacheScopes: conflict.cache_scopes,
      });
    },
  });

  return useMemo(() => ({
    states,
    mutate: (input: RevertOperationInput) => {
      const targetKey = revertTargetKey(input.operationId, input.changesetId);
      if (pendingOperations.current.has(targetKey)) return;
      pendingOperations.current.add(targetKey);
      mutation.mutate(input);
    },
  }), [mutation.mutate, states]);
}

export function AiOperationRevertProvider({ children }: { children: ReactNode }) {
  const controller = useAiOperationRevertController();
  return createElement(AiOperationRevertContext.Provider, { value: controller }, children);
}

export function useAiOperationRevertWithController(
  controller: AiOperationRevertController,
  input: {
    operationId?: string;
    changesetId?: string | null;
    conversationId: string;
    onResultCard: (card: AiResultCard) => void;
  },
) {
  const [localOperationId, setLocalOperationId] = useState(input.operationId ?? '');
  const operationId = input.operationId ?? localOperationId;
  const targetKey = revertTargetKey(operationId, input.changesetId);
  const state = controller.states.get(targetKey);

  return {
    mutate: (nextOperationId: string) => {
      setLocalOperationId(nextOperationId);
      controller.mutate({
        operationId: nextOperationId,
        changesetId: input.changesetId,
        conversationId: input.conversationId,
        onResultCard: input.onResultCard,
      });
    },
    isPending: state?.phase === 'pending',
    isPaused: false,
    isError: state?.phase === 'temporary_error' || state?.phase === 'permanent_conflict',
    isPermanentConflict: state?.phase === 'permanent_conflict',
    announcement: state?.announcement ?? '',
    resultCard: state?.resultCard ?? null,
    hasAttempted: Boolean(state),
  };
}

export function AiOperationRevertBoundary({
  children,
}: {
  children: (controller: AiOperationRevertController) => ReactNode;
}): ReactNode {
  const sharedController = useContext(AiOperationRevertContext);
  if (sharedController) return children(sharedController);
  return createElement(
    AiOperationRevertProvider,
    null,
    createElement(AiOperationRevertBoundary, { children }),
  );
}

export function useAiOperationRevert(input: {
  operationId?: string;
  conversationId: string;
  onResultCard: (card: AiResultCard) => void;
}) {
  return useAiOperationRevertWithController(useAiOperationRevertController(), input);
}
