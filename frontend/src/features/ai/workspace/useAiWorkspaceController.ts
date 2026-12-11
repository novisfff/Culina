import { useCallback, useEffect, useMemo, useRef, useState, type ClipboardEvent, type DragEvent, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { invalidateAfterAiApprovalSettled, invalidateAfterAiMessageSent, invalidateAfterAiOperationSettled } from '../../../api/cacheInvalidation';
import { api, isApiError } from '../../../api/client';
import { queryKeys, scopeFamilyQueryKey } from '../../../api/queryKeys';
import type { AiTimelineStreamResult } from '../../../api/aiApi';
import type {
  AiChatAttachment,
  AiChatResponse,
  AiConversation,
  AiConversationSnapshot,
  AiInventoryCardAction,
  AiInventoryResultItem,
  AiMessage,
  AiMessagePart,
  AiProductLoopPrompt,
  AiResultCard,
  AiRunEvent,
  AiThinkingTier,
  AiTodayRecommendationItem,
  AiTimelineEvent,
  CreateFoodPlanItemPayload,
  FoodPlanItem,
  UserSummary,
} from '../../../api/types';
import type { AppNavigationTarget } from '../../../app/appNavigationModel';
import { useFamilyIdScope } from '../../../auth/AuthContext';
import { useAiRunCancellation } from '../../../hooks/useAiRunCancellation';
import { abortAiStream, isAiStreamAbortReason } from '../../../lib/aiStreamAbort';
import { resolveMediaUrl } from '../../../lib/assets';
import { aiPreferredThinkingTierKey, readStringStorage, writeStringStorage } from '../../../lib/storage';
import { FOOD_TYPE_LABELS } from '../../../lib/ui';
import type { AiDebugReasoningEntry } from '../debug/AiRunDebugDrawer';
import { loadAiMarkdown } from '../entries';
import { isPersistedRunStreamError } from '../streams/useAiChatStream';
import { useAiConversationStreams } from '../streams/useAiConversationStreams';
import type { AiApprovalDecisionSubmit, AiHumanInputResponseSubmit, AiResourceOptionLoader } from '../timeline/AiConversationThread';
import { dedupeDisplayParts } from '../timeline/AiResultCardModel';
import { useAiConversationLiveSync } from '../timeline/useAiConversationLiveSync';
import { useAiConversationLiveTail } from '../timeline/useAiConversationLiveTail';
import { useAiTimelineStore } from '../timeline/useAiTimelineStore';
import type { AiQueueUndoNotice } from './AiComposerQueueTray';
import {
  createPendingConversationKey,
  getConversationTitleFromMessages,
  isPendingConversationKey,
} from './AiConversationHistory';
import type { AiRecommendationPlanRequest } from './AiRecommendationPlanDialog';
import type { AiWelcomeSuggestionAction } from './AiWorkspaceOptions';
import {
  collectSettledOperationCardCacheScopes,
  collectSettledOperationCards,
  hasOutputAfterHumanInputRequest,
  hasSuccessfulOperationResult,
  isPendingHumanInputPart,
  settledOperationResultInvalidationKey,
  updateAiConversationSnapshot,
} from './aiWorkspaceHelpers';
import type {
  AiWorkspaceComposerSlice,
  AiWorkspaceHistorySlice,
  AiWorkspaceStatusSlice,
  AiWorkspaceThreadSlice,
} from './aiWorkspaceSlices';
import { useAiAttachmentState } from './useAiAttachmentState';
import { NEW_AI_CONVERSATION_SCOPE, useAiConversationComposerState } from './useAiConversationComposerState';
import { useAiConversationMutations } from './useAiConversationMutations';
import { useAiInventoryDraftAction } from './useAiInventoryDraftAction';
import { useAiQueuedMessages, type AiQueuedMessage, type AiRemovedQueuedMessage } from './useAiQueuedMessages';
import { useAiSidebarState } from './useAiSidebarState';
import { useAiThinkingState } from './useAiThinkingState';

export type AiWorkspaceProps = {
  familyId?: string;
  conversations: AiConversation[];
  isLoading: boolean;
  currentUser?: UserSummary | null;
  isPhoneViewport?: boolean;
  routeConversationId?: string | null;
  onSyncConversationUrl?: (conversationId: string | null) => void;
  onBackHome?: () => void;
  createFoodPlanItem?: (payload: CreateFoodPlanItemPayload) => Promise<FoodPlanItem>;
  isCreatingFoodPlanItem?: boolean;
  onNavigate?: (target: AppNavigationTarget) => void;
};

const AI_PHONE_VIEWPORT_QUERY = '(max-width: 767px)';
const EMPTY_STRING_SET = new Set<string>();

function parseStoredThinkingTier(value: string): AiThinkingTier | null {
  return value === 'fast' || value === 'standard' || value === 'deep' ? value : null;
}

export type AiPlanFeedbackState = {
  message: string;
  tone: 'success' | 'warning' | 'danger';
};

function inferPlanFeedbackTone(message: string): AiPlanFeedbackState['tone'] {
  if (/失败|不可用|错误|无法/.test(message)) return 'danger';
  if (/取消公开|不存在|无权访问|等待|草稿已生成/.test(message)) return 'warning';
  return 'success';
}

function usePhoneViewportFallback(controlledValue: boolean | undefined) {
  const [matched, setMatched] = useState(() => {
    if (controlledValue !== undefined) return controlledValue;
    return typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia(AI_PHONE_VIEWPORT_QUERY).matches
      : false;
  });

  useEffect(() => {
    if (controlledValue !== undefined) {
      setMatched(controlledValue);
      return undefined;
    }
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mediaQuery = window.matchMedia(AI_PHONE_VIEWPORT_QUERY);
    const update = () => setMatched(mediaQuery.matches);
    update();
    mediaQuery.addEventListener('change', update);
    return () => mediaQuery.removeEventListener('change', update);
  }, [controlledValue]);

  return controlledValue ?? matched;
}

function getLocalPendingRunId(conversationKey: string) {
  return conversationKey.replace(/^pending-conversation-/, '');
}

function isActiveStreamProgressStatus(status: AiRunEvent['status']) {
  return status === 'pending' || status === 'running' || status === 'waiting';
}

function isUnfinishedConversationStatus(status: string | null | undefined) {
  return ['pending', 'running', 'cancelling', 'waiting_approval', 'waiting_input'].includes((status ?? '').toLowerCase());
}

function isCompletedToolProgress(event: AiRunEvent) {
  return event.status === 'completed' && (event.type === 'tool' || event.type === 'script');
}

function shouldStopThinkingForPart(part: AiMessagePart) {
  if (part.type === 'draft' || part.type === 'reasoning') return true;
  if (part.type === 'approval_request') return part.approval?.status === 'pending';
  if (part.type === 'text') return Boolean(part.text?.trim());
  if (part.type === 'human_input_request') return isPendingHumanInputPart(part);
  return part.type === 'run_activity' && part.activity ? isActiveStreamProgressStatus(part.activity.status) : false;
}

function shouldStartThinkingAfterPart(part: AiMessagePart) {
  return part.type === 'run_activity' && part.activity ? isCompletedToolProgress(part.activity) : false;
}

function isApprovalDecisionSettledPart(part: AiMessagePart, approvalId: string) {
  if (part.type === 'approval_request' && part.approval?.id === approvalId) {
    return part.approval.status !== 'pending';
  }
  if (part.type !== 'result_card' || part.card?.type !== 'operation_result') return false;
  const data = part.card.data;
  if (!data || typeof data !== 'object' || (!('approvalId' in data) && !('approval_id' in data))) return false;
  const record = data as { approvalId?: unknown; approval_id?: unknown };
  return String(record.approvalId ?? record.approval_id ?? '') === approvalId;
}

function mergeVoiceTranscript(current: string, text: string) {
  const transcript = text.trim();
  if (!transcript) return current;
  return current.trim() ? `${current.trimEnd()} ${transcript}` : transcript;
}

function imageFilesFromList(files: FileList | File[]) {
  return Array.from(files).filter((file) => file.type.startsWith('image/'));
}

export function useAiWorkspaceController({
  familyId = '',
  conversations,
  isLoading,
  currentUser = null,
  isPhoneViewport,
  routeConversationId,
  onSyncConversationUrl,
  onBackHome,
  createFoodPlanItem,
  isCreatingFoodPlanItem = false,
  onNavigate,
}: AiWorkspaceProps) {
  const familyScope = useFamilyIdScope(familyId?.trim() || undefined);
  const resolvedFamilyId = familyScope ?? '';
  const effectiveIsPhoneViewport = usePhoneViewportFallback(isPhoneViewport);
  const queryClient = useQueryClient();
  const normalizedRouteConversationId = routeConversationId?.trim() || null;
  const [activeConversationKey, setActiveConversationKey] = useState<string | null>(
    () => normalizedRouteConversationId ?? conversations[0]?.id ?? null,
  );
  const activeConversationKeyRef = useRef<string | null>(activeConversationKey);
  activeConversationKeyRef.current = activeConversationKey;
  const prevRouteConversationIdRef = useRef<string | null>(normalizedRouteConversationId);
  const lastSyncedUrlConversationIdRef = useRef<string | null>(normalizedRouteConversationId);
  const onSyncConversationUrlRef = useRef(onSyncConversationUrl);
  onSyncConversationUrlRef.current = onSyncConversationUrl;
  const [isStartingNewConversation, setIsStartingNewConversation] = useState(false);
  const composerScopeKey = activeConversationKey ?? NEW_AI_CONVERSATION_SCOPE;
  const {
    draft,
    setDraft,
    selectScope: selectComposerScope,
    moveScope: moveComposerScope,
    clearScope: clearComposerScope,
  } = useAiConversationComposerState(composerScopeKey);
  const {
    items: queuedMessages,
    selectScope: selectQueueScope,
    enqueue: enqueueQueuedMessage,
    updateItem: updateQueuedMessage,
    removeItem: removeQueuedMessage,
    restoreRemoved: restoreRemovedQueuedMessage,
    shiftFirst: shiftFirstQueuedMessage,
    prependItem: prependQueuedMessage,
    moveScope: moveQueueScope,
    clearScope: clearQueueScope,
  } = useAiQueuedMessages(composerScopeKey);
  const [steeringQueueItemId, setSteeringQueueItemId] = useState<string | null>(null);
  const steeringQueueItemIdRef = useRef<string | null>(null);
  const [removedQueueUndo, setRemovedQueueUndo] = useState<AiRemovedQueuedMessage | null>(null);
  const removedQueueUndoTimerRef = useRef<number | null>(null);
  const [isEditingQueuedMessage, setIsEditingQueuedMessage] = useState(false);
  const cancelledScopesRef = useRef<Set<string>>(new Set());
  const prevBusyByScopeRef = useRef<Record<string, boolean>>({});
  const autoDispatchingScopeRef = useRef<string | null>(null);
  const draftRef = useRef('');
  const submitAfterVoiceRecognitionRef = useRef(false);
  const [voiceInputStatusByComposer, setVoiceInputStatusByComposer] = useState<{
    desktop: 'idle' | 'recording' | 'recognizing';
    mobile: 'idle' | 'recording' | 'recognizing';
  }>({ desktop: 'idle', mobile: 'idle' });
  const voiceInputStatus = voiceInputStatusByComposer.desktop !== 'idle' ? voiceInputStatusByComposer.desktop : voiceInputStatusByComposer.mobile;
  const attachmentState = useAiAttachmentState(composerScopeKey);
  const moveAttachmentScope = attachmentState.moveScope;
  const clearAttachmentScope = attachmentState.clearScope;
  const [cancellationTargetRunId, setCancellationTargetRunId] = useState<string | null>(null);
  const [handedOffLiveTail, setHandedOffLiveTail] = useState<{
    conversationId: string;
    runId: string | null;
    handoffSequence: number;
    baselineStatus: string | null;
    baselineLastMessageAt: string | null;
  } | null>(null);
  const [handoffTokensByConversationId, setHandoffTokensByConversationId] = useState<Record<string, number>>({});
  const [useLiveTailFallbackPolling, setUseLiveTailFallbackPolling] = useState(false);
  const [activeStreamRunIdsByConversationKey, setActiveStreamRunIdsByConversationKey] = useState<Record<string, string>>({});
  const chatAbortByRunIdRef = useRef<Record<string, AbortController>>({});
  const clearingInaccessibleConversationRef = useRef<string | null>(null);
  const { thinkingRunIds, startThinking, stopThinking } = useAiThinkingState();
  const invalidatedOperationCacheKeysRef = useRef<Set<string>>(new Set());
  const invalidatedRevertibleCardKeysRef = useRef<Set<string>>(new Set());
  const invalidateSettledOperationBusinessScopes = useCallback((
    conversationId: string,
    card: AiResultCard | null | undefined,
  ) => {
    if (!card) return;
    if (conversationId && card.type === 'operation_result') {
      const data = card.data as Record<string, unknown> | undefined;
      const revertibleKey = `${conversationId}:${card.id}:${String(data?.result_status ?? '')}:${String(data?.revert_availability ?? '')}`;
      if (!invalidatedRevertibleCardKeysRef.current.has(revertibleKey)) {
        invalidatedRevertibleCardKeysRef.current.add(revertibleKey);
        void queryClient.invalidateQueries({
          queryKey: queryKeys.aiConversationRevertibleOperations(conversationId),
        });
      }
    }
    const businessScopes = collectSettledOperationCardCacheScopes(card).filter(
      (scope) => scope !== 'ai_conversation',
    );
    if (businessScopes.length === 0) return;
    const key = settledOperationResultInvalidationKey(card, businessScopes);
    if (invalidatedOperationCacheKeysRef.current.has(key)) return;
    invalidatedOperationCacheKeysRef.current.add(key);
    void invalidateAfterAiOperationSettled(queryClient, {
      conversationId,
      cacheScopes: businessScopes,
    });
  }, [queryClient]);
  const [isSteering, setIsSteering] = useState(false);
  const [steerFeedback, setSteerFeedback] = useState('');
  const [steerError, setSteerError] = useState('');
  const steerFeedbackTimerRef = useRef<number | null>(null);
  useEffect(() => {
    void loadAiMarkdown().catch(() => undefined);
  }, []);
  const clearSteerFeedback = useCallback(() => {
    if (steerFeedbackTimerRef.current !== null) {
      window.clearTimeout(steerFeedbackTimerRef.current);
      steerFeedbackTimerRef.current = null;
    }
    setSteerFeedback('');
  }, []);
  const clearRemovedQueueUndo = useCallback(() => {
    if (removedQueueUndoTimerRef.current !== null) {
      window.clearTimeout(removedQueueUndoTimerRef.current);
      removedQueueUndoTimerRef.current = null;
    }
    setRemovedQueueUndo(null);
  }, []);
  useEffect(() => () => {
    if (steerFeedbackTimerRef.current !== null) {
      window.clearTimeout(steerFeedbackTimerRef.current);
      steerFeedbackTimerRef.current = null;
    }
    if (removedQueueUndoTimerRef.current !== null) {
      window.clearTimeout(removedQueueUndoTimerRef.current);
      removedQueueUndoTimerRef.current = null;
    }
  }, []);
  useEffect(() => {
    clearSteerFeedback();
    setSteerError('');
    setIsEditingQueuedMessage(false);
  }, [activeConversationKey, clearSteerFeedback]);
  const handleTimelineEventSideEffect = useCallback((event: AiTimelineEvent) => {
    const conversationId = event.conversation_id;
    const eventPart = event.payload?.part;
    if (eventPart && typeof eventPart === 'object' && !Array.isArray(eventPart)) {
      const part = eventPart as AiMessagePart;
      if (part.type === 'result_card') {
        invalidateSettledOperationBusinessScopes(conversationId, part.card);
      }
      const currentKey = activeConversationKeyRef.current;
      const matchesActiveConversation = Boolean(
        currentKey
        && (
          conversationId === currentKey
          || (
            isPendingConversationKey(currentKey)
            && Boolean(event.run_id)
            && getLocalPendingRunId(currentKey) === event.run_id
          )
        ),
      );
      if (
        part.type === 'run_activity'
        && part.activity
        && (part.activity.type === 'steer' || part.activity.internal_code === 'run.steer_consumed')
        && matchesActiveConversation
      ) {
        clearSteerFeedback();
      }
      if (event.run_id && (event.event_type === 'part.appended' || event.event_type === 'part.replaced')) {
        if (shouldStopThinkingForPart(part)) {
          stopThinking(event.run_id);
        } else if (shouldStartThinkingAfterPart(part)) {
          startThinking(event.run_id);
        }
      }
    }
    if (event.run_id && (event.event_type === 'part.delta' || event.event_type === 'run.terminal')) {
      stopThinking(event.run_id);
    }
    const statusPayload = event.event_type === 'message.status' && typeof event.payload?.status === 'string'
      ? event.payload.status.toLowerCase()
      : '';
    const isSettledStatusEvent = Boolean(
      statusPayload && !['pending', 'running', 'cancelling'].includes(statusPayload),
    );
    if (event.event_type === 'run.terminal' || event.is_terminal || isSettledStatusEvent) {
      if (event.run_id) {
        stopThinking(event.run_id);
      }
      setHandedOffLiveTail((current) => (
        current && current.conversationId === conversationId ? null : current
      ));
    }
  }, [clearSteerFeedback, invalidateSettledOperationBusinessScopes, startThinking, stopThinking]);
  const handleReplayFallbackRefetch = useCallback((conversationId: string) => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.aiMessages(conversationId) });
  }, [queryClient]);
  const timelineStore = useAiTimelineStore({
    queryClient,
    familyId: familyScope,
    onTimelineEventSideEffect: handleTimelineEventSideEffect,
    onReplayFallbackRefetch: handleReplayFallbackRefetch,
  });
  const {
    hydrateSnapshot: hydrateTimelineSnapshot,
    applyTimelineEvent,
    migratePendingScope: migrateTimelinePendingScope,
    selectMessages: selectTimelineMessages,
    getCursor: getTimelineCursor,
    optimisticUserMessagesByScope,
    timelineByConversationId,
  } = timelineStore;
  const [recommendationPlanRequest, setRecommendationPlanRequest] = useState<AiRecommendationPlanRequest | null>(null);
  const [planFeedback, setPlanFeedbackState] = useState<AiPlanFeedbackState | null>(null);
  const setPlanFeedback = useCallback((next: string | ((prev: string) => string), explicitTone?: AiPlanFeedbackState['tone']) => {
    setPlanFeedbackState((current) => {
      const nextMessage = typeof next === 'function' ? next(current?.message ?? '') : next;
      if (!nextMessage.trim()) return null;
      return {
        message: nextMessage,
        tone: explicitTone ?? inferPlanFeedbackTone(nextMessage),
      };
    });
  }, []);
  useEffect(() => {
    if (planFeedback?.tone !== 'success') return undefined;
    const timer = window.setTimeout(() => {
      setPlanFeedbackState((current) => (current === planFeedback ? null : current));
    }, 4000);
    return () => window.clearTimeout(timer);
  }, [planFeedback]);
  const [isQualityModalOpen, setIsQualityModalOpen] = useState(false);
  const [isMemoriesModalOpen, setIsMemoriesModalOpen] = useState(false);
  const [debugRunId, setDebugRunId] = useState<string | null>(null);
  const inventoryDraftAction = useAiInventoryDraftAction({
    familyId: familyScope,
    onMessageUpdated: timelineStore.replaceMessage,
    setFeedback: setPlanFeedback,
  });
  const { isSidebarCollapsed, toggleSidebar } = useAiSidebarState();
  const desktopVoiceButtonRef = useRef<HTMLButtonElement>(null);
  const mobileVoiceButtonRef = useRef<HTMLButtonElement>(null);
  const activeConversationId = isPendingConversationKey(activeConversationKey) ? null : activeConversationKey;
  const localPendingConversations = useMemo<AiConversation[]>(() => {
    const pendingKeys = Array.from(new Set([
      ...Object.keys(optimisticUserMessagesByScope),
      ...Object.keys(timelineByConversationId),
    ])).filter((key) => isPendingConversationKey(key));
    return pendingKeys.map((key) => {
      const messages = selectTimelineMessages(key, null, []);
      return {
        id: key,
        family_id: 'local',
        owner_user_id: currentUser?.id ?? 'local-user',
        owner_display_name: currentUser?.display_name ?? '我',
        visibility: 'private' as const,
        is_owner: true,
        prompt: getConversationTitleFromMessages(messages),
        response: 'AI 正在回复',
        created_at: messages[0]?.created_at ?? new Date().toISOString(),
        created_by: currentUser?.id ?? null,
        context: {},
        title: getConversationTitleFromMessages(messages),
        summary: 'AI 正在回复',
        status: 'active',
        last_message_at: messages[messages.length - 1]?.created_at ?? messages[0]?.created_at ?? new Date().toISOString(),
        last_run_status: 'running',
      };
    });
  }, [currentUser?.display_name, currentUser?.id, optimisticUserMessagesByScope, selectTimelineMessages, timelineByConversationId]);
  const historyConversations = useMemo(
    () => [...localPendingConversations, ...conversations],
    [conversations, localPendingConversations],
  );
  useEffect(() => {
    draftRef.current = draft;
  }, [draft]);
  useEffect(() => {
    selectComposerScope(composerScopeKey);
    selectQueueScope(composerScopeKey);
  }, [composerScopeKey, selectComposerScope, selectQueueScope]);

  function handleMainVoiceTranscript(text: string, context?: { interaction: 'tap' | 'hold' }): boolean {
    const nextDraft = mergeVoiceTranscript(draftRef.current, text);
    const shouldSubmit = context?.interaction === 'hold' || submitAfterVoiceRecognitionRef.current;
    submitAfterVoiceRecognitionRef.current = false;
    if (shouldSubmit) {
      void submitComposerMessage(nextDraft);
      return true;
    }
    setDraft(nextDraft);
    return false;
  }

  const [thinkingTierByScope, setThinkingTierByScope] = useState<Record<string, AiThinkingTier>>({});
  const moveThinkingTierScope = useCallback((fromScope: string, toScope: string) => {
    if (!fromScope || !toScope || fromScope === toScope) return;
    setThinkingTierByScope((current) => {
      const value = current[fromScope];
      if (!value) return current;
      const next = { ...current, [toScope]: value };
      delete next[fromScope];
      return next;
    });
  }, []);
  const clearThinkingTierScope = useCallback((scope: string) => {
    if (!scope) return;
    setThinkingTierByScope((current) => {
      if (!(scope in current)) return current;
      const next = { ...current };
      delete next[scope];
      return next;
    });
  }, []);
  const [isMobileHistoryOpen, setIsMobileHistoryOpen] = useState(false);
  useEffect(() => {
    setVoiceInputStatusByComposer((current) => (
      current.desktop === 'idle' && current.mobile === 'idle'
        ? current
        : { desktop: 'idle', mobile: 'idle' }
    ));
    submitAfterVoiceRecognitionRef.current = false;
    if (!effectiveIsPhoneViewport) {
      setIsMobileHistoryOpen(false);
    }
  }, [effectiveIsPhoneViewport]);
  useEffect(() => {
    const serverConversationByRunId = new Map<string, AiConversation>();
    for (const conversation of conversations) {
      const activeRunId =
        isUnfinishedConversationStatus(conversation.last_run_status) && typeof conversation.context?.activeRunId === 'string'
          ? conversation.context.activeRunId
          : null;
      if (activeRunId) {
        serverConversationByRunId.set(activeRunId, conversation);
      }
    }
    if (serverConversationByRunId.size === 0) return;

    const pendingKeys = Array.from(new Set([
      ...Object.keys(optimisticUserMessagesByScope),
      ...Object.keys(timelineByConversationId),
      ...Object.keys(activeStreamRunIdsByConversationKey),
    ])).filter((key) => isPendingConversationKey(key));
    const migrations = pendingKeys
      .map((conversationKey) => {
        const runId = activeStreamRunIdsByConversationKey[conversationKey] ?? getLocalPendingRunId(conversationKey);
        const conversation = serverConversationByRunId.get(runId);
        return conversation ? { pendingKey: conversationKey, conversationId: conversation.id, runId } : null;
      })
      .filter((item): item is { pendingKey: string; conversationId: string; runId: string } => Boolean(item));
    if (migrations.length === 0) return;

    setActiveStreamRunIdsByConversationKey((current) => {
      let changed = false;
      const next = { ...current };
      for (const migration of migrations) {
        const runId = next[migration.pendingKey] ?? migration.runId;
        delete next[migration.pendingKey];
        next[migration.conversationId] = runId;
        changed = true;
      }
      return changed ? next : current;
    });
    setActiveConversationKey((current) => {
      const matched = migrations.find((migration) => migration.pendingKey === current);
      return matched ? matched.conversationId : current;
    });
    for (const migration of migrations) {
      migrateTimelinePendingScope(migration.pendingKey, migration.conversationId);
      moveComposerScope(migration.pendingKey, migration.conversationId);
      moveQueueScope(migration.pendingKey, migration.conversationId);
      moveAttachmentScope(migration.pendingKey, migration.conversationId);
      moveThinkingTierScope(migration.pendingKey, migration.conversationId);
    }
  }, [activeStreamRunIdsByConversationKey, conversations, migrateTimelinePendingScope, moveAttachmentScope, moveComposerScope, moveQueueScope, moveThinkingTierScope, optimisticUserMessagesByScope, timelineByConversationId]);

  function clearInaccessibleConversation(conversationId: string) {
    if (clearingInaccessibleConversationRef.current === conversationId) return;
    clearingInaccessibleConversationRef.current = conversationId;
    const inaccessibleRunId = activeStreamRunIdsByConversationKey[conversationId];
    queryClient.removeQueries({ queryKey: queryKeys.aiMessages(conversationId) });
    queryClient.removeQueries({ queryKey: queryKeys.aiConversationRevertibleOperations(conversationId) });
    timelineStore.removeConversation(conversationId);
    setHandedOffLiveTail((current) => (current?.conversationId === conversationId ? null : current));
    clearComposerScope(conversationId);
    clearQueueScope(conversationId);
    clearAttachmentScope(conversationId);
    clearThinkingTierScope(conversationId);
    setActiveStreamRunIdsByConversationKey((current) => {
      const next = { ...current };
      delete next[conversationId];
      return next;
    });
    if (inaccessibleRunId) {
      stopThinking(inaccessibleRunId);
      const controller = chatAbortByRunIdRef.current[inaccessibleRunId];
      if (controller) {
        abortAiStream(controller, { type: 'conversation_inaccessible', conversationId });
      }
      delete chatAbortByRunIdRef.current[inaccessibleRunId];
    }
    const fallbackConversation = conversations.find((item) => item.id !== conversationId) ?? null;
    const nextConversationId = fallbackConversation?.id ?? null;
    activeConversationKeyRef.current = nextConversationId;
    setActiveConversationKey(nextConversationId);
    setIsStartingNewConversation(nextConversationId === null);
    if (onSyncConversationUrlRef.current && lastSyncedUrlConversationIdRef.current !== nextConversationId) {
      lastSyncedUrlConversationIdRef.current = nextConversationId;
      onSyncConversationUrlRef.current(nextConversationId);
    }
    setPlanFeedback('该会话不存在或无权访问', 'warning');
    window.setTimeout(() => {
      if (clearingInaccessibleConversationRef.current === conversationId) {
        clearingInaccessibleConversationRef.current = null;
      }
    }, 0);
  }

  const {
    serverActiveRunId: conversationServerActiveRunId,
    isActiveConversationServerRunning: isConversationListServerRunning,
    runningConversationKeys,
    waitingConversationKeys,
  } = useAiConversationLiveSync({
    activeConversationKey,
    activeConversationId,
    conversations,
    historyConversations,
    activeStreamRunIdsByConversationKey,
    isLoadingConversations: isLoading,
    onInaccessibleConversation: clearInaccessibleConversation,
  });
  useEffect(() => {
    if (normalizedRouteConversationId === prevRouteConversationIdRef.current) {
      return;
    }
    prevRouteConversationIdRef.current = normalizedRouteConversationId;
    if (normalizedRouteConversationId === lastSyncedUrlConversationIdRef.current) {
      return;
    }
    lastSyncedUrlConversationIdRef.current = normalizedRouteConversationId;
    if (normalizedRouteConversationId) {
      if (activeConversationKeyRef.current !== normalizedRouteConversationId) {
        activeConversationKeyRef.current = normalizedRouteConversationId;
        setActiveConversationKey(normalizedRouteConversationId);
        setIsStartingNewConversation(false);
      }
    } else if (activeConversationKeyRef.current && !isPendingConversationKey(activeConversationKeyRef.current)) {
      activeConversationKeyRef.current = null;
      setActiveConversationKey(null);
      setIsStartingNewConversation(true);
    }
  }, [normalizedRouteConversationId]);
  useEffect(() => {
    if (!onSyncConversationUrlRef.current) return;
    if (activeConversationKey && isPendingConversationKey(activeConversationKey)) {
      return;
    }
    const targetUrlConversationId = activeConversationId ?? null;
    if (targetUrlConversationId === lastSyncedUrlConversationIdRef.current) {
      return;
    }
    lastSyncedUrlConversationIdRef.current = targetUrlConversationId;
    onSyncConversationUrlRef.current(targetUrlConversationId);
  }, [activeConversationId, activeConversationKey]);
  useEffect(() => {
    if (!activeConversationKey && !isStartingNewConversation && !normalizedRouteConversationId && conversations[0]) {
      activeConversationKeyRef.current = conversations[0].id;
      setActiveConversationKey(conversations[0].id);
    }
  }, [activeConversationKey, conversations, isStartingNewConversation, normalizedRouteConversationId]);
  const messagesQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.aiMessages(activeConversationId)),
    queryFn: ({ signal }) => api.getAiMessages(activeConversationId as string, signal ? { signal } : undefined),
    enabled: Boolean(activeConversationId),
    refetchInterval: useLiveTailFallbackPolling ? 5000 : false,
    refetchIntervalInBackground: false,
  });
  const remoteSnapshotMessages = useMemo<AiMessage[]>(() => (
    messagesQuery.data?.messages ?? []
  ), [messagesQuery.data]);
  const remoteSnapshotSequence = useMemo(() => (
    Number(messagesQuery.data?.snapshot_sequence || 0)
  ), [messagesQuery.data]);
  useEffect(() => {
    if (!activeConversationId || messagesQuery.isError || !messagesQuery.data) return;
    const mergedIncoming = hydrateTimelineSnapshot(
      activeConversationId,
      messagesQuery.data,
      remoteSnapshotSequence,
    );
    if (!mergedIncoming) return;
    setHandedOffLiveTail((current) => {
      if (!current || current.conversationId !== activeConversationId) return current;
      const matchedMessage = current.runId
        ? Object.values(mergedIncoming.messagesById).find(
            (message) => message.role === 'assistant' && message.run_id === current.runId,
          )
        : undefined;
      const isRunSettledInSnapshot = Boolean(
        (matchedMessage && !['pending', 'running', 'cancelling'].includes(matchedMessage.status.toLowerCase()))
        || (mergedIncoming.lastSequence > current.handoffSequence && mergedIncoming.activeRunId === null),
      );
      return isRunSettledInSnapshot ? null : current;
    });
  }, [activeConversationId, hydrateTimelineSnapshot, messagesQuery.data, messagesQuery.isError, remoteSnapshotSequence]);
  const aiStatusQuery = useQuery({
    queryKey: queryKeys.aiStatus(resolvedFamilyId),
    queryFn: api.getAiStatus,
  });
  const aiQualityMetricsQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.aiQualityMetrics),
    queryFn: ({ signal }) => api.getAiQualityMetrics(signal ? { signal } : undefined),
    enabled: isQualityModalOpen,
    staleTime: 60_000,
  });
  const autoExecutionPreferenceQuery = useQuery({
    queryKey: queryKeys.aiAutoExecutionPreference(resolvedFamilyId),
    queryFn: ({ signal }) => api.getAiAutoExecutionPreference(signal ? { signal } : undefined),
    enabled: isQualityModalOpen && Boolean(resolvedFamilyId),
    staleTime: 60_000,
  });
  const [autoExecutionPrefError, setAutoExecutionPrefError] = useState('');
  const autoExecutionPreferenceMutation = useMutation({
    mutationFn: (nextEnabled: boolean) => api.updateAiAutoExecutionPreference({ enabled: nextEnabled }),
    onMutate: () => {
      setAutoExecutionPrefError('');
    },
    onSuccess: (data) => {
      queryClient.setQueryData(queryKeys.aiAutoExecutionPreference(resolvedFamilyId), data);
    },
    onError: (error) => {
      setAutoExecutionPrefError(error instanceof Error ? error.message : '保存设置失败，请稍后重试');
    },
  });
  const recentRevertibleQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.aiConversationRevertibleOperations(activeConversationId)),
    queryFn: ({ signal }) => api.getAiConversationRevertibleOperations(activeConversationId as string, signal ? { signal } : undefined),
    enabled: Boolean(activeConversationId),
    staleTime: 15_000,
  });
  const activeConversationRecordForRunning = activeConversationId
    ? conversations.find((item) => item.id === activeConversationId) ?? null
    : null;
  const isConversationWaitingForUser =
    activeConversationRecordForRunning?.last_run_status === 'waiting_approval'
    || activeConversationRecordForRunning?.last_run_status === 'waiting_input';
  const activeCanonicalTimeline = activeConversationId ? timelineByConversationId[activeConversationId] : undefined;
  const isHandedOffToActiveConversation = Boolean(
    activeConversationId && handedOffLiveTail?.conversationId === activeConversationId,
  );
  const hasHydratedPendingInteractionOnly = Boolean(
    activeCanonicalTimeline?.activeRunId
    && !isConversationListServerRunning
    && !isHandedOffToActiveConversation
    && Object.values(activeCanonicalTimeline.messagesById).some((message) => (
      message.role === 'assistant'
      && message.run_id === activeCanonicalTimeline.activeRunId
      && message.parts.some((part) => (
        (part.type === 'approval_request' && part.approval?.status === 'pending')
        || isPendingHumanInputPart(part)
      ))
    )),
  );
  const activeCanonicalRunId = !isConversationWaitingForUser && !hasHydratedPendingInteractionOnly
    ? (activeCanonicalTimeline?.activeRunId ?? null)
    : null;
  const serverActiveRunId =
    conversationServerActiveRunId
    ?? activeCanonicalRunId
    ?? (isHandedOffToActiveConversation ? handedOffLiveTail?.runId ?? null : null);
  const isActiveConversationServerRunning = Boolean(
    isConversationListServerRunning
    || isHandedOffToActiveConversation
    || Boolean(activeCanonicalRunId),
  );
  useEffect(() => {
    if (!activeConversationId || !messagesQuery.isError) return;
    if (isApiError(messagesQuery.error) && messagesQuery.error.status === 404) {
      clearInaccessibleConversation(activeConversationId);
    }
  }, [activeConversationId, messagesQuery.error, messagesQuery.isError]);
  const activeStreamRunId = activeConversationKey ? activeStreamRunIdsByConversationKey[activeConversationKey] ?? null : null;
  const activeVisibleRunId = activeStreamRunId ?? (isActiveConversationServerRunning ? serverActiveRunId : null);
  const hasInitialSnapshotOrTimeline = Boolean(
    activeConversationId
    && (
      Boolean(timelineStore.timelineByConversationId[activeConversationId])
      || !messagesQuery.isLoading
    ),
  );
  const hasLocalPostStreamForActive = Boolean(
    activeConversationId && activeStreamRunIdsByConversationKey[activeConversationId],
  );
  const shouldTailActiveConversation = Boolean(
    activeConversationId
    && hasInitialSnapshotOrTimeline
    && !hasLocalPostStreamForActive
    && isActiveConversationServerRunning,
  );
  const handleLiveTailSettled = useCallback((conversationId: string, _result: AiTimelineStreamResult) => {
    setHandedOffLiveTail((current) => (current?.conversationId === conversationId ? null : current));
    void queryClient.invalidateQueries({ queryKey: queryKeys.aiConversations });
    void queryClient.invalidateQueries({ queryKey: queryKeys.aiMessages(conversationId) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.aiConversationRevertibleOperations(conversationId) });
  }, [queryClient]);
  const handleLiveTailStopped = useCallback((conversationId: string) => {
    setHandedOffLiveTail((current) => (current?.conversationId === conversationId ? null : current));
  }, []);
  const handleVisibilityResync = useCallback((conversationId: string) => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.aiConversations });
    void queryClient.invalidateQueries({ queryKey: queryKeys.aiMessages(conversationId) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.aiConversationRevertibleOperations(conversationId) });
  }, [queryClient]);
  const liveTail = useAiConversationLiveTail({
    conversationId: activeConversationId,
    activeRunId: serverActiveRunId,
    shouldTail: shouldTailActiveConversation,
    hasLocalPostStream: hasLocalPostStreamForActive,
    handoffToken: activeConversationId ? (handoffTokensByConversationId[activeConversationId] ?? 0) : 0,
    getCursor: getTimelineCursor,
    onTimelineEvent: applyTimelineEvent,
    onStreamSettled: handleLiveTailSettled,
    onStreamStopped: handleLiveTailStopped,
    onInaccessibleConversation: clearInaccessibleConversation,
    onVisibilityResync: handleVisibilityResync,
  });
  const isPendingApprovalStreamLocked = Boolean(
    activeStreamRunId
    || isActiveConversationServerRunning
    || liveTail.isLiveTailStreaming
    || isHandedOffToActiveConversation,
  );
  const displayedMessages = useMemo(() => {
    const rawItems = selectTimelineMessages(activeConversationKey, activeConversationId, remoteSnapshotMessages);
    const items = !isPendingApprovalStreamLocked
      ? rawItems.map((message) => {
          if (message.role !== 'assistant' || (message.status !== 'running' && message.status !== 'pending')) {
            return message;
          }
          if (message.parts.some((part) => part.type === 'approval_request' && part.approval?.status === 'pending')) {
            return { ...message, status: 'waiting_approval' };
          }
          if (message.parts.some(isPendingHumanInputPart)) {
            return { ...message, status: 'waiting_input' };
          }
          return message;
        })
      : rawItems;
    if (
      activeVisibleRunId
      && !items.some((message) => message.role === 'assistant' && message.run_id === activeVisibleRunId)
    ) {
      return [
        ...items,
        {
          id: `pending-assistant-${activeVisibleRunId}`,
          conversation_id: activeConversationId ?? activeConversationKey ?? 'pending',
          role: 'assistant' as const,
          content: '',
          content_type: 'parts' as const,
          parts: [],
          run_id: activeVisibleRunId,
          status: 'running',
          metadata: {},
          created_at: new Date().toISOString(),
        },
      ];
    }
    return items;
  }, [activeConversationId, activeConversationKey, activeVisibleRunId, isPendingApprovalStreamLocked, remoteSnapshotMessages, selectTimelineMessages]);
  const hasPendingApproval = useMemo(
    () => displayedMessages.some((message) => message.parts.some((part) => part.approval?.status === 'pending')),
    [displayedMessages],
  );
  const hasPendingHumanInput = useMemo(
    () => displayedMessages.some((message) => message.parts.some(isPendingHumanInputPart)),
    [displayedMessages],
  );
  const activeApprovalRunId = useMemo(() => {
    for (const message of displayedMessages) {
      const approval = message.parts.find((part) => part.approval?.status === 'pending' && part.approval.run_id)?.approval;
      if (approval?.run_id) return approval.run_id;
    }
    return null;
  }, [displayedMessages]);
  const activeHumanInputRunId = useMemo(() => {
    for (const message of displayedMessages) {
      if (message.run_id && message.parts.some(isPendingHumanInputPart)) return message.run_id;
    }
    return null;
  }, [displayedMessages]);
  const debugReasoningEntries = useMemo<AiDebugReasoningEntry[]>(() => {
    if (!debugRunId) return [];
    const entries: AiDebugReasoningEntry[] = [];
    for (const message of displayedMessages) {
      if (message.run_id !== debugRunId) continue;
      for (const part of message.parts) {
        if (part.type !== 'reasoning') continue;
        const text = (part.text ?? '').trim();
        if (!text) continue;
        entries.push({
          id: part.id || `reasoning-${entries.length + 1}`,
          text,
          status: part.status ?? null,
          durationMs: typeof part.duration_ms === 'number' ? part.duration_ms : null,
        });
      }
    }
    return entries;
  }, [debugRunId, displayedMessages]);
  const isAiUnavailable = aiStatusQuery.data?.enabled === false;
  const isAiStatusUnknown = aiStatusQuery.isError;
  const llmCapabilityState = aiStatusQuery.data?.capabilities.llm;
  const isComposerPaused = hasPendingApproval || hasPendingHumanInput || isAiUnavailable || isAiStatusUnknown;
  const composerPauseMessage = isAiStatusUnknown
    ? '暂时无法确认 AI 服务状态，请稍后重试'
    : isAiUnavailable
      ? aiStatusQuery.data?.configured === false
        ? '该功能还没有由家庭主理人配置'
        : llmCapabilityState === 'provisioning'
          ? '主对话模型正在准备中'
          : llmCapabilityState === 'budget_blocked'
            ? '主对话模型已达到用量限制'
            : llmCapabilityState === 'failed' || aiStatusQuery.data?.status === 'degraded'
              ? aiStatusQuery.data?.detail || '主对话模型暂时不可用'
              : '主对话模型未启用'
      : hasPendingApproval
        ? '请先确认上面的草稿，确认后可以继续对话。'
        : hasPendingHumanInput
          ? '请先回答上面的问题，AI 会接着处理当前任务。'
          : undefined;
  const aiStatusLabel = aiStatusQuery.isLoading
    ? 'AI 检查中'
    : isAiStatusUnknown
      ? '暂时无法确认 AI 状态'
      : !isAiUnavailable
        ? 'AI 已就绪'
        : aiStatusQuery.data?.configured === false
          ? 'AI 未配置'
          : llmCapabilityState === 'provisioning'
            ? 'AI 准备中'
            : llmCapabilityState === 'budget_blocked'
              ? 'AI 用量受限'
              : llmCapabilityState === 'failed' || aiStatusQuery.data?.status === 'degraded'
                ? 'AI 暂不可用'
                : 'AI 未启用';
  const loadResourceOptions = useCallback<AiResourceOptionLoader>(async (kind, params) => {
    if (kind === 'food') {
      const items = await api.getFoods({ q: params.query, limit: params.limit, offset: params.offset });
      return items.map((food) => ({
        id: food.id,
        label: food.name,
        description: dedupeDisplayParts([food.category, FOOD_TYPE_LABELS[food.type] ?? food.type]),
        imageUrl: resolveMediaUrl(food.images?.[0], 'thumb') ?? '/assets/ai-food-ingredient-placeholder.png',
        unit: food.stock_unit,
        foodType: food.type,
        stockQuantity: food.stock_quantity,
      }));
    }
    const items = await api.getIngredients({ q: params.query, limit: params.limit, offset: params.offset });
    return items.map((ingredient) => ({
      id: ingredient.id,
      label: ingredient.name,
      description: [ingredient.category, ingredient.default_unit].filter(Boolean).join(' · '),
      imageUrl: resolveMediaUrl(ingredient.image, 'thumb') ?? '/assets/ai-food-ingredient-placeholder.png',
      unit: ingredient.default_unit,
      quantityTrackingMode: ingredient.quantity_tracking_mode,
    }));
  }, []);

  useEffect(() => {
    setUseLiveTailFallbackPolling(liveTail.shouldUseFallbackPolling);
  }, [liveTail.shouldUseFallbackPolling]);
  useEffect(() => {
    if (!handedOffLiveTail) return;
    const record = conversations.find((item) => item.id === handedOffLiveTail.conversationId) ?? null;
    if (!record) return;
    const normalizedStatus = (record.last_run_status ?? '').toLowerCase();
    const isSettledStatus = Boolean(
      normalizedStatus && !['pending', 'running', 'cancelling'].includes(normalizedStatus),
    );
    const progressedAfterHandoff =
      record.last_run_status !== handedOffLiveTail.baselineStatus
      || record.last_message_at !== handedOffLiveTail.baselineLastMessageAt;
    if (isSettledStatus && progressedAfterHandoff) {
      setHandedOffLiveTail((current) => (
        current?.conversationId === record.id ? null : current
      ));
    }
  }, [conversations, handedOffLiveTail]);
  const lastObservedConversationMetaRef = useRef<{
    id: string;
    lastRunStatus: string | null | undefined;
    lastMessageAt: string | null | undefined;
  } | null>(null);
  useEffect(() => {
    if (!activeConversationId) {
      lastObservedConversationMetaRef.current = null;
      return;
    }
    const record = conversations.find((item) => item.id === activeConversationId) ?? null;
    if (!record) return;
    const previous = lastObservedConversationMetaRef.current;
    lastObservedConversationMetaRef.current = {
      id: record.id,
      lastRunStatus: record.last_run_status,
      lastMessageAt: record.last_message_at,
    };
    if (!previous || previous.id !== record.id) return;
    const statusChanged = previous.lastRunStatus !== record.last_run_status;
    const messageTimeChanged = previous.lastMessageAt !== record.last_message_at;
    if (!statusChanged && !messageTimeChanged) return;
    const normalizedStatus = (record.last_run_status ?? '').toLowerCase();
    if (
      normalizedStatus
      && !['pending', 'running', 'cancelling'].includes(normalizedStatus)
    ) {
      setHandedOffLiveTail((current) => (current?.conversationId === record.id ? null : current));
    }
    if (!hasLocalPostStreamForActive && !liveTail.isLiveTailStreaming) {
      void queryClient.invalidateQueries({ queryKey: queryKeys.aiMessages(record.id) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.aiConversationRevertibleOperations(record.id) });
    }
  }, [activeConversationId, conversations, hasLocalPostStreamForActive, liveTail.isLiveTailStreaming, queryClient]);

  function migratePendingConversationScope(sourceConversationKey: string, conversationId: string) {
    const isViewingSourceScope = activeConversationKeyRef.current === sourceConversationKey;
    setActiveConversationKey((current) => (current === sourceConversationKey ? conversationId : current));
    if (isViewingSourceScope) {
      activeConversationKeyRef.current = conversationId;
      setIsStartingNewConversation(false);
    }
    if (sourceConversationKey === conversationId) return;
    moveComposerScope(sourceConversationKey, conversationId);
    moveQueueScope(sourceConversationKey, conversationId);
    moveAttachmentScope(sourceConversationKey, conversationId);
    moveThinkingTierScope(sourceConversationKey, conversationId);
    timelineStore.migratePendingScope(sourceConversationKey, conversationId);
  }
  function applyChatResponse(response: AiChatResponse, conversationKey: string, runId: string) {
    stopThinking(runId);
    stopThinking(response.run.id);
    timelineStore.applyChatResponse(response, conversationKey);
    migratePendingConversationScope(conversationKey, response.conversation_id);
    setActiveStreamRunIdsByConversationKey((current) => {
      const next = { ...current };
      let changed = false;
      for (const [key, activeRunId] of Object.entries(current)) {
        if (activeRunId === runId || activeRunId === response.run.id) {
          delete next[key];
          changed = true;
        }
      }
      return changed ? next : current;
    });
    for (const card of collectSettledOperationCards(response)) {
      invalidateSettledOperationBusinessScopes(response.conversation_id, card);
    }
    void invalidateAfterAiMessageSent(queryClient, response.conversation_id);
  }
  function completeStreamFromTimeline(conversationId: string, sourceConversationKey: string, runId: string | null) {
    if (runId) {
      stopThinking(runId);
    }
    migratePendingConversationScope(sourceConversationKey, conversationId);
    setHandedOffLiveTail((current) => (current?.conversationId === conversationId ? null : current));
    void invalidateAfterAiMessageSent(queryClient, conversationId);
  }
  function handoffStreamToLiveTail(conversationId: string, sourceConversationKey: string, runId: string | null) {
    if (runId) {
      stopThinking(runId);
    }
    migratePendingConversationScope(sourceConversationKey, conversationId);
    const handoffSequence = timelineStore.timelineByConversationRef.current[conversationId]?.lastSequence ?? 0;
    const baselineRecord = conversations.find((item) => item.id === conversationId) ?? null;
    setHandedOffLiveTail({
      conversationId,
      runId,
      handoffSequence,
      baselineStatus: baselineRecord?.last_run_status ?? null,
      baselineLastMessageAt: baselineRecord?.last_message_at ?? null,
    });
    setHandoffTokensByConversationId((current) => ({
      ...current,
      [conversationId]: (current[conversationId] ?? 0) + 1,
    }));
    void queryClient.invalidateQueries({ queryKey: queryKeys.aiConversations });
  }
  function markStreamingAssistantStopped(conversationKey: string, runId: string | null, text = '已取消这次任务。') {
    if (!runId) return;
    stopThinking(runId);
    timelineStore.recordSendFailureMessage(conversationKey, runId, text);
    void refreshConversationState(conversationKey, runId);
  }
  function hasSuccessfulOperationResultForRun(runId: string | null | undefined) {
    if (!runId) return false;
    const cachedMessages = queryClient.getQueryCache()
      .findAll({ queryKey: queryKeys.aiMessagesRoot })
      .flatMap((query) => {
        const data = query.state.data;
        if (data && typeof data === 'object' && 'messages' in data && Array.isArray((data as AiConversationSnapshot).messages)) {
          return (data as AiConversationSnapshot).messages;
        }
        return [];
      });
    const timelineMessages = Object.values(timelineStore.timelineByConversationRef.current)
      .flatMap((state) => Object.values(state.messagesById));
    const candidates = [
      ...displayedMessages,
      ...timelineMessages,
      ...cachedMessages,
    ];
    const seen = new Set<string>();
    return candidates.some((message) => {
      if (message.run_id !== runId || seen.has(message.id)) return false;
      seen.add(message.id);
      return hasSuccessfulOperationResult(message);
    });
  }
  const hasSuccessfulOperationResultForRunRef = useRef(hasSuccessfulOperationResultForRun);
  hasSuccessfulOperationResultForRunRef.current = hasSuccessfulOperationResultForRun;
  function streamFailureMessage(error: unknown) {
    return error instanceof Error && error.message.trim() ? error.message : 'AI 处理失败，请稍后重试。';
  }
  const runCancellation = useAiRunCancellation({
    onConfirmed: (runId, response) => {
      const { matchedRealConversationId } = timelineStore.applyRunCancelled(
        runId,
        activeConversationKeyRef.current,
        response.events,
      );
      if (matchedRealConversationId) {
        const pendingKeysForRun = new Set<string>(
          Object.entries(timelineStore.timelineByConversationRef.current)
            .filter(([key, state]) => (
              isPendingConversationKey(key)
              && Object.values(state.messagesById).some(
                (message) => message.role === 'assistant' && message.run_id === runId,
              )
            ))
            .map(([key]) => key),
        );
        for (const [key, activeRun] of Object.entries(activeStreamRunIdsByConversationKey)) {
          if (isPendingConversationKey(key) && activeRun === runId) {
            pendingKeysForRun.add(key);
          }
        }
        if (
          activeConversationKeyRef.current
          && isPendingConversationKey(activeConversationKeyRef.current)
          && getLocalPendingRunId(activeConversationKeyRef.current) === runId
        ) {
          pendingKeysForRun.add(activeConversationKeyRef.current);
        }
        for (const pendingKey of pendingKeysForRun) {
          migratePendingConversationScope(pendingKey, matchedRealConversationId);
        }
        void queryClient.invalidateQueries({ queryKey: queryKeys.aiMessages(matchedRealConversationId) });
      }
      stopThinking(runId);
      setHandedOffLiveTail((current) => (
        current && (current.runId === runId || current.conversationId === activeConversationId) ? null : current
      ));
      delete chatAbortByRunIdRef.current[runId];
      void refreshConversationState(matchedRealConversationId, runId);
    },
    onConflict: (runId) => {
      void refreshConversationState(activeConversationId, runId);
    },
  });
  const {
    startChat,
    startRetryRun,
    startApproval,
    startHumanInput,
    retryingRunIds,
    submittingApprovalIds,
    submittingHumanInputByRequestId,
  } = useAiConversationStreams({
    onTimelineEvent: timelineStore.applyTimelineEvent,
    activeStreamRunIdsByConversationKey,
    chatAbortByRunIdRef,
    setActiveStreamRunIdsByConversationKey,
    startThinking,
    stopThinking,
    applyChatResponse,
    completeStreamFromTimeline,
    handoffStreamToLiveTail,
    streamFailureMessage,
    markStreamingAssistantStopped,
    hasSuccessfulOperationResultForRun,
    clearInaccessibleConversation,
    refreshConversationState,
    refreshAfterApprovalSettled,
    isApprovalDecisionSettledPart,
  });

  const conversationMutations = useAiConversationMutations({
    familyScope,
    conversations,
    activeConversationId,
    onActiveConversationDeleted: (nextConversationId) => {
      setActiveConversationKey(nextConversationId);
      setIsStartingNewConversation(!nextConversationId);
    },
    onConversationDeletedCleanup: (conversationId) => {
      timelineStore.removeConversation(conversationId);
      clearComposerScope(conversationId);
      clearQueueScope(conversationId);
      clearAttachmentScope(conversationId);
      clearThinkingTierScope(conversationId);
      setHandedOffLiveTail((current) => (current?.conversationId === conversationId ? null : current));
    },
    onClearThinkingTierScope: clearThinkingTierScope,
    onFeedback: setPlanFeedback,
  });

  const availableThinkingTiers = useMemo<AiThinkingTier[]>(() => {
    const raw = aiStatusQuery.data?.available_thinking_tiers;
    return Array.isArray(raw) ? raw : [];
  }, [aiStatusQuery.data?.available_thinking_tiers]);
  const defaultThinkingTier: AiThinkingTier = aiStatusQuery.data?.default_thinking_tier ?? 'standard';
  const preferredThinkingTierStorageKey = useMemo(() => {
    const trimmedUserId = currentUser?.id?.trim() ?? '';
    return resolvedFamilyId && trimmedUserId
      ? aiPreferredThinkingTierKey(resolvedFamilyId, trimmedUserId)
      : null;
  }, [currentUser?.id, resolvedFamilyId]);
  const [preferredThinkingTier, setPreferredThinkingTier] = useState<AiThinkingTier | null>(() => {
    if (!preferredThinkingTierStorageKey) return null;
    return parseStoredThinkingTier(readStringStorage(preferredThinkingTierStorageKey, ''));
  });
  useEffect(() => {
    if (!preferredThinkingTierStorageKey) {
      setPreferredThinkingTier(null);
      return;
    }
    setPreferredThinkingTier(parseStoredThinkingTier(readStringStorage(preferredThinkingTierStorageKey, '')));
  }, [preferredThinkingTierStorageKey]);
  const activeConversationRecord = useMemo(
    () => (activeConversationId ? conversations.find((item) => item.id === activeConversationId) ?? null : null),
    [activeConversationId, conversations],
  );
  const thinkingTierScope = activeConversationKey ?? NEW_AI_CONVERSATION_SCOPE;
  const activeThinkingTier = useMemo<AiThinkingTier>(() => {
    const rawSaved = activeConversationRecord?.context?.thinking_tier;
    const savedOnConversation: AiThinkingTier | null =
      rawSaved === 'fast' || rawSaved === 'standard' || rawSaved === 'deep' ? rawSaved : null;
    const preferred =
      thinkingTierByScope[thinkingTierScope]
      ?? savedOnConversation
      ?? (activeConversationId ? null : preferredThinkingTier)
      ?? defaultThinkingTier;
    if (availableThinkingTiers.length === 0) return preferred;
    if (availableThinkingTiers.includes(preferred)) return preferred;
    return availableThinkingTiers.includes('standard') ? 'standard' : availableThinkingTiers[0];
  }, [
    activeConversationId,
    activeConversationRecord?.context?.thinking_tier,
    availableThinkingTiers,
    defaultThinkingTier,
    preferredThinkingTier,
    thinkingTierByScope,
    thinkingTierScope,
  ]);
  useEffect(() => {
    if (conversationMutations.isUpdatingThinkingTier) return;
    setThinkingTierByScope((current) => {
      let changed = false;
      const next = { ...current };
      for (const conversation of conversations) {
        const localTier = next[conversation.id];
        if (!localTier) continue;
        if (conversation.context?.thinking_tier === localTier) {
          delete next[conversation.id];
          changed = true;
        }
      }
      return changed ? next : current;
    });
  }, [conversations, conversationMutations.isUpdatingThinkingTier]);
  const handleChangeThinkingTier = useCallback((tier: AiThinkingTier) => {
    const scope = activeConversationKeyRef.current ?? NEW_AI_CONVERSATION_SCOPE;
    setThinkingTierByScope((current) => ({ ...current, [scope]: tier }));
    setPreferredThinkingTier(tier);
    if (preferredThinkingTierStorageKey) {
      writeStringStorage(preferredThinkingTierStorageKey, tier);
    }
    if (activeConversationId) {
      conversationMutations.updateThinkingTier(activeConversationId, tier);
    }
  }, [activeConversationId, conversationMutations, preferredThinkingTierStorageKey]);

  const isCurrentConversationBusy = Boolean(
    activeConversationKey
    && (
      activeStreamRunIdsByConversationKey[activeConversationKey]
      || isActiveConversationServerRunning
      || activeApprovalRunId
      || activeHumanInputRunId
    ),
  );
  const activeLocalBusyRunIds = useMemo(() => {
    const ids = [
      activeStreamRunId,
      isActiveConversationServerRunning ? serverActiveRunId : null,
      activeApprovalRunId,
      activeHumanInputRunId,
    ].filter((runId): runId is string => Boolean(runId));
    return ids.length === 0 ? EMPTY_STRING_SET : new Set(ids);
  }, [
    activeApprovalRunId,
    activeHumanInputRunId,
    activeStreamRunId,
    isActiveConversationServerRunning,
    serverActiveRunId,
  ]);
  const activeSubmittingHumanInput = useMemo(() => {
    if (!activeConversationKey) return null;
    for (const [requestId, meta] of Object.entries(submittingHumanInputByRequestId)) {
      if (
        meta.conversationId === activeConversationKey
        || (meta.runId && activeLocalBusyRunIds.has(meta.runId))
      ) {
        return { requestId, ...meta };
      }
    }
    return null;
  }, [activeConversationKey, activeLocalBusyRunIds, submittingHumanInputByRequestId]);
  const isSubmittingActiveHumanInput = Boolean(activeSubmittingHumanInput);
  const humanInputMutationMessageId = activeSubmittingHumanInput?.messageId ?? null;
  const humanInputMutationRequestId = activeSubmittingHumanInput?.requestId ?? null;
  const submittingApprovalId = useMemo(() => {
    if (!activeConversationKey || submittingApprovalIds.size === 0) return null;
    for (const approvalId of submittingApprovalIds) {
      const approval = displayedMessages
        .flatMap((message) => message.parts)
        .map((part) => part.approval)
        .find((item) => item?.id === approvalId);
      if (!approval) continue;
      if (
        approval.conversation_id === activeConversationKey
        || (approval.run_id && (
          approval.run_id === activeStreamRunId
          || approval.run_id === activeApprovalRunId
          || activeLocalBusyRunIds.has(approval.run_id)
        ))
      ) {
        return approvalId;
      }
    }
    return null;
  }, [
    activeApprovalRunId,
    activeConversationKey,
    activeLocalBusyRunIds,
    activeStreamRunId,
    displayedMessages,
    submittingApprovalIds,
  ]);
  const isSubmittingActiveApproval = Boolean(submittingApprovalId);
  const effectiveRunningConversationKeys = useMemo(() => {
    if (!handedOffLiveTail?.conversationId) return runningConversationKeys;
    const keys = new Set(runningConversationKeys);
    keys.add(handedOffLiveTail.conversationId);
    return keys;
  }, [handedOffLiveTail?.conversationId, runningConversationKeys]);
  const liveSyncNotice = liveTail.liveSyncStatus === 'reconnecting'
    ? '连接中断，正在恢复实时进度…'
    : liveTail.liveSyncStatus === 'fallback'
      ? '实时连接不稳定，正在自动同步最新进度…'
      : '';
  const effectiveWaitingConversationKeys = useMemo(() => {
    const keys = new Set(waitingConversationKeys);
    if (!activeConversationKey) return keys;
    if (isSubmittingActiveApproval || isSubmittingActiveHumanInput) {
      keys.delete(activeConversationKey);
      return keys;
    }
    if (hasPendingApproval || hasPendingHumanInput) {
      keys.add(activeConversationKey);
    }
    return keys;
  }, [
    activeConversationKey,
    hasPendingApproval,
    hasPendingHumanInput,
    isSubmittingActiveApproval,
    isSubmittingActiveHumanInput,
    waitingConversationKeys,
  ]);
  const activeCancellableRunId = activeStreamRunId ?? activeApprovalRunId ?? activeHumanInputRunId ?? (isActiveConversationServerRunning ? serverActiveRunId : null);
  const cancellationTargetState = cancellationTargetRunId
    ? runCancellation.getCancellationState(cancellationTargetRunId)
    : { phase: 'idle' as const, error: '' };
  const shouldRetainCancellationTarget = cancellationTargetState.phase === 'requesting' || cancellationTargetState.phase === 'cancelling';
  const cancellationRunId = activeCancellableRunId ?? (shouldRetainCancellationTarget ? cancellationTargetRunId : null);
  const cancellationState = cancellationRunId
    ? cancellationRunId === cancellationTargetRunId
      ? cancellationTargetState
      : runCancellation.getCancellationState(cancellationRunId)
    : { phase: 'idle' as const, error: '' };
  const isCancellationInFlight = cancellationState.phase === 'requesting' || cancellationState.phase === 'cancelling';
  const cancellationError = cancellationState.phase === 'failed' ? cancellationState.error : '';
  const isAssistantBusy = isCurrentConversationBusy || isCancellationInFlight;
  const canCancelActiveGeneration = Boolean(
    activeStreamRunId
    || isActiveConversationServerRunning
    || isSubmittingActiveApproval
    || isSubmittingActiveHumanInput
    || isCancellationInFlight,
  );
  const activeSteerableRunId = isAssistantBusy
    && !isCancellationInFlight
    && !isComposerPaused
    && !isSubmittingActiveApproval
    && !isSubmittingActiveHumanInput
    ? activeVisibleRunId
    : null;
  const canSteerActiveRun = Boolean(activeSteerableRunId);

  const thinkingMessageIds = useMemo(() => {
    if (!isSubmittingActiveHumanInput || !humanInputMutationMessageId || !humanInputMutationRequestId) {
      return EMPTY_STRING_SET;
    }
    const message = displayedMessages.find((item) => item.id === humanInputMutationMessageId);
    if (!message || hasOutputAfterHumanInputRequest(message, humanInputMutationRequestId)) {
      return EMPTY_STRING_SET;
    }
    return new Set([humanInputMutationMessageId]);
  }, [
    displayedMessages,
    humanInputMutationMessageId,
    humanInputMutationRequestId,
    isSubmittingActiveHumanInput,
  ]);
  const effectiveComposerPauseMessage = isSubmittingActiveHumanInput
    ? '正在提交你的回答，AI 会接着处理当前任务。'
    : isSubmittingActiveApproval
      ? '正在提交确认结果，AI 会接着处理当前任务。'
      : composerPauseMessage;
  const readyAttachments = attachmentState.readyAttachments;
  const hasAnyAttachments = attachmentState.attachments.length > 0;
  const isVisionUnavailableForAttachments = hasAnyAttachments && aiStatusQuery.data?.enabled === true && aiStatusQuery.data.supports_vision === false;
  const isAttachmentSendBlocked = attachmentState.hasUploadingAttachment || attachmentState.hasFailedAttachment || isVisionUnavailableForAttachments;

  function addAttachmentFiles(files: File[]) {
    if (isComposerPaused || isAssistantBusy) return;
    attachmentState.uploadFiles(imageFilesFromList(files));
  }

  const handleComposerPaste = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    const files = imageFilesFromList(event.clipboardData.files);
    if (files.length === 0) return;
    event.preventDefault();
    addAttachmentFiles(files);
  };

  const handleComposerDrop = (event: DragEvent<HTMLFormElement>) => {
    const files = imageFilesFromList(event.dataTransfer.files);
    if (files.length === 0) return;
    event.preventDefault();
    addAttachmentFiles(files);
  };

  function startNewConversation() {
    activeConversationKeyRef.current = null;
    setActiveConversationKey(null);
    setIsStartingNewConversation(true);
    setIsMobileHistoryOpen(false);
    setThinkingTierByScope((current) => {
      if (!(NEW_AI_CONVERSATION_SCOPE in current)) return current;
      const next = { ...current };
      delete next[NEW_AI_CONVERSATION_SCOPE];
      return next;
    });
  }
  function selectConversation(conversationKey: string) {
    activeConversationKeyRef.current = conversationKey;
    setActiveConversationKey(conversationKey);
    setIsStartingNewConversation(false);
    setIsMobileHistoryOpen(false);
  }
  async function submitComposerMessage(
    textOverride?: string,
    options?: {
      includeAttachments?: boolean;
      preserveDraft?: boolean;
      quick_task?: AiProductLoopPrompt['quick_task'];
      subject?: Record<string, unknown>;
      onImmediateSendFailure?: () => void;
    },
  ) {
    if (isComposerPaused || isAssistantBusy) return;
    const text = (textOverride ?? draft).trim();
    const includeAttachments = options?.includeAttachments !== false;
    const sendableAttachments = includeAttachments ? readyAttachments.filter((item) => item.asset) : [];
    if ((!text && sendableAttachments.length === 0) || (includeAttachments && isAttachmentSendBlocked)) return;
    const clientMessageId = `client-${Date.now()}-${Math.random().toString(36).slice(2)}`;
    const clientRunId = `agent_run-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
    const currentConversationKey = activeConversationKeyRef.current;
    const currentConversationId = currentConversationKey && !isPendingConversationKey(currentConversationKey)
      ? currentConversationKey
      : null;
    const conversationKey = currentConversationId ?? createPendingConversationKey(clientRunId);
    const sourceComposerScope = currentConversationId ?? NEW_AI_CONVERSATION_SCOPE;
    cancelledScopesRef.current.delete(sourceComposerScope);
    cancelledScopesRef.current.delete(conversationKey);
    const messageSummary = text || `上传了 ${sendableAttachments.length} 张图片`;
    const localParts: AiMessagePart[] = [];
    if (text) {
      localParts.push({ id: `local-part-${clientMessageId}`, type: 'text', text });
    }
    for (const attachment of sendableAttachments) {
      if (!attachment.asset) continue;
      localParts.push({
        id: `local-part-${attachment.clientAttachmentId}`,
        type: 'image',
        image: {
          media_id: attachment.asset.id,
          asset: attachment.asset,
          alt: attachment.asset.alt || attachment.fileName,
        },
      });
    }
    const requestAttachments: AiChatAttachment[] = sendableAttachments
      .filter((attachment) => attachment.asset)
      .map((attachment) => ({
        type: 'image',
        media_id: attachment.asset?.id ?? '',
        client_attachment_id: attachment.clientAttachmentId,
      }));
    const tempMessage: AiMessage = {
      id: `local-${clientMessageId}`,
      conversation_id: currentConversationId ?? conversationKey,
      role: 'user',
      content: messageSummary,
      content_type: requestAttachments.length > 0 ? 'parts' : 'text',
      parts: localParts,
      status: 'completed',
      metadata: {},
      client_message_id: clientMessageId,
      created_at: new Date().toISOString(),
    };
    timelineStore.addOptimisticUserMessage(conversationKey, tempMessage);
    setActiveStreamRunIdsByConversationKey((current) => ({ ...current, [conversationKey]: clientRunId }));
    attachmentState.hideAttachments(sendableAttachments.map((attachment) => attachment.clientAttachmentId));
    const sendThinkingTier = availableThinkingTiers.length > 1 ? activeThinkingTier : undefined;
    if (sourceComposerScope !== conversationKey) {
      moveComposerScope(sourceComposerScope, conversationKey);
      moveQueueScope(sourceComposerScope, conversationKey);
      moveAttachmentScope(sourceComposerScope, conversationKey);
      if (sendThinkingTier) {
        setThinkingTierByScope((current) => {
          const next = { ...current, [conversationKey]: sendThinkingTier };
          delete next[NEW_AI_CONVERSATION_SCOPE];
          return next;
        });
      }
    }
    activeConversationKeyRef.current = conversationKey;
    setActiveConversationKey(conversationKey);
    setIsStartingNewConversation(false);
    if (!options?.preserveDraft) setDraft('');
    const sendAttachmentScope = conversationKey;
    try {
      await startChat({
        message: text,
        conversationKey,
        conversation_id: currentConversationId ?? undefined,
        client_message_id: clientMessageId,
        client_run_id: clientRunId,
        quick_task: options?.quick_task,
        subject: options?.subject,
        attachments: requestAttachments,
        thinking_tier: sendThinkingTier,
      });
      attachmentState.discardHiddenAttachments(sendableAttachments, sendAttachmentScope);
    } catch (reason) {
      const isExpectedAbort = isAiStreamAbortReason(reason);
      const isInaccessible = isApiError(reason) && reason.status === 404;
      const hasPersistedResult = hasSuccessfulOperationResultForRunRef.current(clientRunId);
      const hasPersistedServerRun = isPersistedRunStreamError(reason);
      if (isExpectedAbort || isInaccessible || hasPersistedResult || hasPersistedServerRun) {
        attachmentState.discardHiddenAttachments(sendableAttachments, sendAttachmentScope);
      } else {
        attachmentState.restoreHiddenAttachments(sendableAttachments, sendAttachmentScope);
        if (options?.onImmediateSendFailure) {
          options.onImmediateSendFailure();
        } else if (!options?.preserveDraft && text && activeConversationKeyRef.current === sendAttachmentScope && !draftRef.current.trim()) {
          setDraft(text);
          setPlanFeedback('消息发送失败，已保留你的输入内容，可直接重试。', 'danger');
        }
      }
    }
  }
  async function retryAssistantRun(runId: string) {
    if (
      !runId
      || !activeConversationKey
      || isComposerPaused
      || isAssistantBusy
      || retryingRunIds.has(runId)
    ) {
      return;
    }
    const originConversationKey = activeConversationKey;
    const clientRunId = `agent_run-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
    const sendThinkingTier = availableThinkingTiers.length > 1 ? activeThinkingTier : undefined;
    setPlanFeedback('');
    try {
      await startRetryRun({
        runId,
        conversationKey: originConversationKey,
        client_run_id: clientRunId,
        thinking_tier: sendThinkingTier,
      });
    } catch (reason) {
      const isExpectedAbort = isAiStreamAbortReason(reason);
      const isInaccessible = isApiError(reason) && reason.status === 404;
      const hasPersistedResult = hasSuccessfulOperationResultForRunRef.current(clientRunId);
      if (!isExpectedAbort && !isInaccessible && !hasPersistedResult && activeConversationKeyRef.current === originConversationKey) {
        setPlanFeedback(`重试失败：${streamFailureMessage(reason)}`, 'danger');
      }
    }
  }
  function handleEditQueuedMessage(id: string, nextContent: string) {
    updateQueuedMessage(id, nextContent, composerScopeKey);
  }
  function handleDeleteQueuedMessage(id: string) {
    const removed = removeQueuedMessage(id, composerScopeKey);
    if (!removed) return;
    if (removedQueueUndoTimerRef.current !== null) {
      window.clearTimeout(removedQueueUndoTimerRef.current);
    }
    setRemovedQueueUndo(removed);
    removedQueueUndoTimerRef.current = window.setTimeout(() => {
      setRemovedQueueUndo(null);
      removedQueueUndoTimerRef.current = null;
    }, 4200);
  }
  function handleUndoDeleteQueuedMessage() {
    if (!removedQueueUndo) return;
    restoreRemovedQueuedMessage(removedQueueUndo);
    clearRemovedQueueUndo();
  }
  async function steerQueuedMessage(item: AiQueuedMessage) {
    if (!activeSteerableRunId || isSteering || steeringQueueItemIdRef.current) return;
    const text = item.content.trim();
    if (!text) {
      removeQueuedMessage(item.id);
      return;
    }
    const originConversationKey = activeConversationKeyRef.current;
    const clientMessageId = `steer-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    steeringQueueItemIdRef.current = item.id;
    setSteeringQueueItemId(item.id);
    setIsSteering(true);
    setSteerError('');
    try {
      await api.steerAiRun(activeSteerableRunId, {
        content: text,
        client_message_id: clientMessageId,
      });
      removeQueuedMessage(item.id);
      if (activeConversationKeyRef.current !== originConversationKey) {
        return;
      }
      setSteerFeedback('补充指令已发送，将在本轮下一步生效');
      if (steerFeedbackTimerRef.current !== null) {
        window.clearTimeout(steerFeedbackTimerRef.current);
      }
      steerFeedbackTimerRef.current = window.setTimeout(() => {
        if (activeConversationKeyRef.current === originConversationKey) {
          setSteerFeedback('');
        }
        steerFeedbackTimerRef.current = null;
      }, 3600);
    } catch (reason) {
      if (activeConversationKeyRef.current === originConversationKey) {
        setSteerError(reason instanceof Error && reason.message ? reason.message : '补充发送失败，消息仍保留在队列中');
      }
    } finally {
      steeringQueueItemIdRef.current = null;
      setSteeringQueueItemId(null);
      setIsSteering(false);
    }
  }
  async function dispatchQueuedMessageNow(item: AiQueuedMessage) {
    if (isComposerPaused || isAssistantBusy) return;
    const originScope = composerScopeKey;
    removeQueuedMessage(item.id, originScope);
    clearRemovedQueueUndo();
    await submitComposerMessage(item.content, {
      includeAttachments: false,
      preserveDraft: true,
      onImmediateSendFailure: () => {
        prependQueuedMessage(item, originScope);
        setPlanFeedback('排队消息发送失败，已放回队列，可直接重试。', 'danger');
      },
    });
  }
  async function sendMessage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (isAssistantBusy && !isComposerPaused) {
      const text = draft.trim();
      if (!text) return;
      enqueueQueuedMessage(text, composerScopeKey);
      setDraft('');
      setSteerError('');
      clearRemovedQueueUndo();
      return;
    }
    if (voiceInputStatus === 'recording') {
      submitAfterVoiceRecognitionRef.current = true;
      if (voiceInputStatusByComposer.desktop === 'recording') {
        desktopVoiceButtonRef.current?.click();
      } else {
        mobileVoiceButtonRef.current?.click();
      }
      return;
    }
    if (voiceInputStatus === 'recognizing') {
      submitAfterVoiceRecognitionRef.current = true;
      return;
    }
    await submitComposerMessage();
  }
  const submitApprovalDecision = useCallback<AiApprovalDecisionSubmit>(
    async (approval, decision, values, comment) => {
      await startApproval({ approval, decision, values, comment });
    },
    [startApproval],
  );
  const submitHumanInputResponse = useCallback<AiHumanInputResponseSubmit>(
    async (message, request, response) => {
      await startHumanInput({ message, request, response });
    },
    [startHumanInput],
  );
  function openRecommendationPlan(item: AiTodayRecommendationItem, card: AiResultCard, messageId: string, partId: string) {
    if (!item.foodId || !createFoodPlanItem) return;
    setPlanFeedback('');
    setRecommendationPlanRequest({
      recommendation: item,
      messageId,
      partId,
      cardId: card.id,
      targetDate: card.data.targetDate,
      mealType: card.data.mealType,
    });
  }
  function createInventoryOperationDraft(
    item: AiInventoryResultItem,
    action: AiInventoryCardAction,
    card: AiResultCard,
    messageId: string,
    partId: string,
  ) {
    inventoryDraftAction.createDraft({ item, action, card, messageId, partId });
  }
  async function submitRecommendationPlan(payload: CreateFoodPlanItemPayload) {
    if (!createFoodPlanItem || !recommendationPlanRequest) {
      throw new Error('餐食计划功能暂不可用。');
    }
    const name = recommendationPlanRequest.recommendation.name;
    const planItem = await createFoodPlanItem(payload);
    const updatedMessage = await api.recordAiRecommendationSelection(recommendationPlanRequest.messageId, {
      part_id: recommendationPlanRequest.partId,
      card_id: recommendationPlanRequest.cardId,
      entity_id: recommendationPlanRequest.recommendation.entityId,
      food_plan_item_id: planItem.id,
    });
    queryClient.setQueryData<AiConversationSnapshot>(
      scopeFamilyQueryKey(familyScope, queryKeys.aiMessages(updatedMessage.conversation_id)),
      (snapshot) => updateAiConversationSnapshot(snapshot, (items) =>
        items.map((item) => (item.id === updatedMessage.id ? updatedMessage : item))),
    );
    timelineStore.replaceMessage(updatedMessage);
    await queryClient.invalidateQueries({ queryKey: queryKeys.aiConversations });
    setRecommendationPlanRequest(null);
    setPlanFeedback(`${name} 已加入餐食计划`);
  }
  function replaceOperationResultCard(
    card: AiResultCard,
    messageId: string,
  ) {
    const replaceInMessages = (items: AiMessage[]) => items.map((message) => {
      if (message.id !== messageId && !message.parts.some((part) => part.card?.id === card.id)) return message;
      let changed = false;
      const parts = message.parts.map((part) => {
        if (part.type !== 'result_card' || part.card?.id !== card.id) return part;
        changed = true;
        return { ...part, card };
      });
      return changed ? { ...message, parts } : message;
    });
    const conversationId = activeConversationId;
    if (conversationId) {
      queryClient.setQueryData<AiConversationSnapshot>(
        scopeFamilyQueryKey(familyScope, queryKeys.aiMessages(conversationId)),
        (snapshot) => updateAiConversationSnapshot(snapshot, replaceInMessages),
      );
    }
    timelineStore.replaceResultCard(conversationId ?? activeConversationKey, card, messageId);
  }
  async function cancelStreamingChat() {
    const runId = activeCancellableRunId;
    if (!runId) return;
    cancelledScopesRef.current.add(composerScopeKey);
    if (activeConversationId) {
      cancelledScopesRef.current.add(activeConversationId);
    }
    setCancellationTargetRunId(runId);
    const controller = chatAbortByRunIdRef.current[runId] ?? new AbortController();
    chatAbortByRunIdRef.current[runId] = controller;
    try {
      await runCancellation.cancelRun(runId, controller);
    } catch {
      // The shared cancellation controller keeps the stream alive and exposes
      // the backend error through cancellationState.
    }
  }
  async function refreshConversationState(conversationId?: string | null, runId?: string | null) {
    const targetConversationId =
      conversationId && !isPendingConversationKey(conversationId)
        ? conversationId
        : activeConversationId;
    const tasks: Array<Promise<unknown>> = [
      queryClient.invalidateQueries({ queryKey: queryKeys.aiConversations }),
    ];
    let refetchPromise: ReturnType<typeof messagesQuery.refetch> | null = null;
    if (targetConversationId && targetConversationId === activeConversationId) {
      refetchPromise = messagesQuery.refetch();
      tasks.push(refetchPromise);
    } else if (targetConversationId) {
      tasks.push(queryClient.invalidateQueries({ queryKey: queryKeys.aiMessages(targetConversationId) }));
    } else if (activeConversationId) {
      refetchPromise = messagesQuery.refetch();
      tasks.push(refetchPromise);
    }
    if (targetConversationId) {
      tasks.push(
        queryClient.invalidateQueries({
          queryKey: queryKeys.aiConversationRevertibleOperations(targetConversationId),
        }),
      );
    }
    await Promise.all(tasks);
    if (runId && refetchPromise) {
      const refetched = await refetchPromise;
      const scopeConversationId = targetConversationId ?? refetched.data?.conversation_id ?? null;
      if (scopeConversationId && Array.isArray(refetched.data?.messages)) {
        for (const message of refetched.data.messages) {
          if (message.run_id !== runId) continue;
          for (const part of message.parts ?? []) {
            if (part.type === 'result_card' && part.card) {
              invalidateSettledOperationBusinessScopes(scopeConversationId, part.card);
            }
          }
        }
      }
    }
  }
  async function refreshAfterApprovalSettled() {
    void invalidateAfterAiApprovalSettled(queryClient, activeConversationId);
    await Promise.all([
      messagesQuery.refetch(),
      queryClient.invalidateQueries({ queryKey: queryKeys.aiConversations }),
    ]);
  }
  const latestAssistantMessage = [...displayedMessages].reverse().find((message) => message.role === 'assistant') ?? null;
  const activeQueueUndoNotice: AiQueueUndoNotice | null = removedQueueUndo && removedQueueUndo.scope === composerScopeKey
    ? {
        preview: removedQueueUndo.item.content.length > 16
          ? `${removedQueueUndo.item.content.slice(0, 16)}…`
          : removedQueueUndo.item.content,
        onUndo: handleUndoDeleteQueuedMessage,
      }
    : null;
  const isQueuePausedWaiting = hasPendingApproval || hasPendingHumanInput;
  const queuePauseHint = hasPendingHumanInput
    ? '回答上方问题后按序自动发送'
    : '确认上方草稿后按序自动发送';
  const submitComposerMessageRef = useRef(submitComposerMessage);
  submitComposerMessageRef.current = submitComposerMessage;
  useEffect(() => {
    const isBusyNow = isAssistantBusy;
    const wasBusy = Boolean(prevBusyByScopeRef.current[composerScopeKey]);
    prevBusyByScopeRef.current[composerScopeKey] = isBusyNow;
    if (!wasBusy || isBusyNow) return;
    if (autoDispatchingScopeRef.current === composerScopeKey) return;
    const wasCancelled = cancelledScopesRef.current.has(composerScopeKey);
    if (wasCancelled) {
      cancelledScopesRef.current.delete(composerScopeKey);
      return;
    }
    if (
      queuedMessages.length === 0
      || isEditingQueuedMessage
      || isComposerPaused
      || hasPendingApproval
      || hasPendingHumanInput
      || isAiUnavailable
      || isAiStatusUnknown
    ) {
      return;
    }
    const latestStatus = (latestAssistantMessage?.status ?? '').toLowerCase();
    if (latestStatus && latestStatus !== 'completed') {
      return;
    }
    const nextItem = shiftFirstQueuedMessage(composerScopeKey);
    if (!nextItem) return;
    const targetScope = composerScopeKey;
    autoDispatchingScopeRef.current = targetScope;
    void submitComposerMessageRef.current(nextItem.content, {
      includeAttachments: false,
      preserveDraft: true,
      onImmediateSendFailure: () => {
        prependQueuedMessage(nextItem, targetScope);
        setPlanFeedback('排队消息自动发送失败，已放回队列，可直接重试。', 'danger');
      },
    }).finally(() => {
      if (autoDispatchingScopeRef.current === targetScope) {
        autoDispatchingScopeRef.current = null;
      }
    });
  }, [
    composerScopeKey,
    hasPendingApproval,
    hasPendingHumanInput,
    isAiStatusUnknown,
    isAiUnavailable,
    isAssistantBusy,
    isComposerPaused,
    isEditingQueuedMessage,
    latestAssistantMessage?.status,
    prependQueuedMessage,
    queuedMessages.length,
    setPlanFeedback,
    shiftFirstQueuedMessage,
  ]);

  const handlePickWelcomeSuggestion = useCallback((value: string, mode?: AiWelcomeSuggestionAction): boolean => {
    const canSendDirectly =
      mode === 'send'
      && !isComposerPaused
      && !isAssistantBusy
      && !attachmentState.hasUploadingAttachment
      && !attachmentState.hasFailedAttachment;
    if (canSendDirectly) {
      void submitComposerMessageRef.current(value, { includeAttachments: false });
      return true;
    }
    setDraft(value);
    return false;
  }, [
    attachmentState.hasFailedAttachment,
    attachmentState.hasUploadingAttachment,
    isAssistantBusy,
    isComposerPaused,
    setDraft,
  ]);

  const desktopHeaderTitle = displayedMessages.length > 0
    ? (activeConversationRecord?.title || activeConversationRecord?.prompt || getConversationTitleFromMessages(displayedMessages))
    : 'AI 厨房助手';
  const desktopHeaderSharedOwner = displayedMessages.length > 0 && activeConversationRecord?.visibility === 'family'
    ? (activeConversationRecord.owner_display_name || '')
    : null;
  const isMessageHistoryLoading = messagesQuery.isLoading && Boolean(activeConversationId) && displayedMessages.length === 0;
  const activeThreadOutputKey =
    activeStreamRunId
    ?? (isActiveConversationServerRunning ? serverActiveRunId : null)
    ?? (isSubmittingActiveApproval ? activeApprovalRunId : null)
    ?? (isSubmittingActiveHumanInput ? activeSubmittingHumanInput?.runId ?? null : null);

  const bubbleActionsRef = useRef({
    submitApprovalDecision,
    submitHumanInputResponse,
    cancelStreamingChat,
    openRecommendationPlan,
    createInventoryOperationDraft,
    submitComposerMessage,
    retryAssistantRun,
    replaceOperationResultCard,
  });
  bubbleActionsRef.current = {
    submitApprovalDecision,
    submitHumanInputResponse,
    cancelStreamingChat,
    openRecommendationPlan,
    createInventoryOperationDraft,
    submitComposerMessage,
    retryAssistantRun,
    replaceOperationResultCard,
  };
  const stableSubmitApprovalDecision = useCallback<AiApprovalDecisionSubmit>(
    (approval, decision, values, comment) => bubbleActionsRef.current.submitApprovalDecision(approval, decision, values, comment),
    [],
  );
  const stableSubmitHumanInputResponse = useCallback<AiHumanInputResponseSubmit>(
    (message, request, response) => bubbleActionsRef.current.submitHumanInputResponse(message, request, response),
    [],
  );
  const stableOnCancelRun = useCallback(() => {
    void bubbleActionsRef.current.cancelStreamingChat();
  }, []);
  const stableOpenRecommendationPlan = useCallback(
    (item: AiTodayRecommendationItem, card: AiResultCard, messageId: string, partId: string) => {
      bubbleActionsRef.current.openRecommendationPlan(item, card, messageId, partId);
    },
    [],
  );
  const stableCreateInventoryOperationDraft = useCallback(
    (item: AiInventoryResultItem, action: AiInventoryCardAction, card: AiResultCard, messageId: string, partId: string) => {
      bubbleActionsRef.current.createInventoryOperationDraft(item, action, card, messageId, partId);
    },
    [],
  );
  const stableOnPromptAction = useCallback((prompt: string) => {
    void bubbleActionsRef.current.submitComposerMessage(prompt, { includeAttachments: false, preserveDraft: true });
  }, []);
  const stableOnProductLoopPrompt = useCallback((prompt: AiProductLoopPrompt) => {
    void bubbleActionsRef.current.submitComposerMessage(prompt.message, {
      includeAttachments: false,
      preserveDraft: true,
      quick_task: prompt.quick_task,
      subject: prompt.subject,
    });
  }, []);
  const stableReplaceOperationResultCard = useCallback((card: AiResultCard, messageId: string) => {
    bubbleActionsRef.current.replaceOperationResultCard(card, messageId);
  }, []);
  const stableReplaceBarOperationResultCard = useCallback((card: AiResultCard) => {
    bubbleActionsRef.current.replaceOperationResultCard(card, '');
  }, []);
  const stableOnRetryRun = useCallback((runId: string) => {
    void bubbleActionsRef.current.retryAssistantRun(runId);
  }, []);

  const messagesError = messagesQuery.isError && activeConversationId
    ? (messagesQuery.error instanceof Error ? messagesQuery.error.message : '请稍后重试。')
    : undefined;

  const historySlice: AiWorkspaceHistorySlice = {
    conversations: historyConversations,
    isLoading,
    activeConversationKey,
    runningConversationKeys: effectiveRunningConversationKeys,
    waitingConversationKeys: effectiveWaitingConversationKeys,
    updatingConversationId: conversationMutations.updatingConversationId,
    onStartNewConversation: startNewConversation,
    onSelectConversation: selectConversation,
    onChangeVisibility: conversationMutations.changeConversationVisibility,
    onDeleteConversation: conversationMutations.requestDeleteConversation,
  };

  const threadSlice: AiWorkspaceThreadSlice = {
    activeConversationKey,
    currentUser,
    resourceOptionLoader: loadResourceOptions,
    messages: displayedMessages,
    messagesLoading: isMessageHistoryLoading,
    messagesError,
    onRetryMessages: () => { void messagesQuery.refetch(); },
    thinkingRunIds,
    thinkingMessageIds,
    activeAssistantRunId: activeVisibleRunId,
    activeStreamRunId,
    activeThreadOutputKey,
    submittingApprovalId,
    isPromptActionPending: isAssistantBusy,
    isInventoryActionPending: inventoryDraftAction.isPending,
    retryingRunIds,
    isRetryDisabled: isComposerPaused || isAssistantBusy,
    onApprovalDecision: stableSubmitApprovalDecision,
    onHumanInputResponse: stableSubmitHumanInputResponse,
    onCancelRun: activeCancellableRunId ? stableOnCancelRun : undefined,
    isCancellingRun: isCancellationInFlight,
    onAddRecommendationToPlan: stableOpenRecommendationPlan,
    onInventoryAction: stableCreateInventoryOperationDraft,
    onPromptAction: stableOnPromptAction,
    onProductLoopPrompt: stableOnProductLoopPrompt,
    onRetryRun: stableOnRetryRun,
    onOpenRunDebug: setDebugRunId,
    onNavigate,
    onResultCard: stableReplaceOperationResultCard,
  };

  const baseComposerSlice: AiWorkspaceComposerSlice = {
    draft,
    onDraftChange: setDraft,
    attachments: attachmentState.attachments,
    canAddAttachment: attachmentState.canAddMore && !isVisionUnavailableForAttachments,
    hasUploadingAttachment: attachmentState.hasUploadingAttachment,
    hasFailedAttachment: attachmentState.hasFailedAttachment || isVisionUnavailableForAttachments,
    isVisionUnavailableForAttachments,
    onAttachmentFiles: addAttachmentFiles,
    onRemoveAttachment: attachmentState.removeAttachment,
    onRetryAttachment: attachmentState.retryAttachment,
    onPasteFiles: handleComposerPaste,
    onDropFiles: handleComposerDrop,
    onPickSuggestion: handlePickWelcomeSuggestion,
    onSubmit: sendMessage,
    isSending: isAssistantBusy,
    canCancelGeneration: canCancelActiveGeneration,
    isComposerPaused,
    composerPauseMessage: effectiveComposerPauseMessage,
    isCancellationInFlight,
    cancellationError,
    onCancelSending: cancelStreamingChat,
    canSteerActiveRun,
    isSteering,
    steerFeedback,
    steerError,
    queuedMessages,
    steeringQueueItemId,
    queueUndoNotice: activeQueueUndoNotice,
    isQueuePausedWaiting,
    queuePauseHint,
    onSteerQueuedMessage: (item) => { void steerQueuedMessage(item); },
    onDispatchQueuedMessage: (item) => { void dispatchQueuedMessageNow(item); },
    onEditQueuedMessage: handleEditQueuedMessage,
    onDeleteQueuedMessage: handleDeleteQueuedMessage,
    onQueueEditingChange: setIsEditingQueuedMessage,
    liveSyncNotice,
    onRetryLiveSync: liveTail.retryNow,
    voiceInputStatus,
    onVoiceTranscript: handleMainVoiceTranscript,
    availableThinkingTiers,
    thinkingTier: activeThinkingTier,
    thinkingTierDisabled: isComposerPaused || isAssistantBusy || conversationMutations.isUpdatingThinkingTier,
    onThinkingTierChange: handleChangeThinkingTier,
  };

  const desktopComposerSlice: AiWorkspaceComposerSlice = {
    ...baseComposerSlice,
    voiceButtonRef: desktopVoiceButtonRef,
    onVoiceStateChange: (state) => setVoiceInputStatusByComposer((current) => (
      current.desktop === state.status ? current : { ...current, desktop: state.status }
    )),
  };

  const mobileComposerSlice: AiWorkspaceComposerSlice = {
    ...baseComposerSlice,
    voiceButtonRef: mobileVoiceButtonRef,
    onVoiceStateChange: (state) => setVoiceInputStatusByComposer((current) => (
      current.mobile === state.status ? current : { ...current, mobile: state.status }
    )),
  };

  const desktopStatusSlice: AiWorkspaceStatusSlice = {
    aiStatusLabel,
    isAiUnavailable,
    onOpenQualityDiagnostics: () => setIsQualityModalOpen(true),
    onOpenMemories: () => setIsMemoriesModalOpen(true),
  };

  const mobileStatusSlice: AiWorkspaceStatusSlice = {
    aiStatusLabel,
    isAiUnavailable,
    onOpenQualityDiagnostics: () => setIsQualityModalOpen(true),
    onOpenMemories: () => {
      setIsMobileHistoryOpen(false);
      setIsMemoriesModalOpen(true);
    },
  };

  return {
    effectiveIsPhoneViewport,
    familyScope,
    resolvedFamilyId,
    activeConversationId,
    isSidebarCollapsed,
    toggleSidebar,
    desktopHeaderTitle,
    desktopHeaderSharedOwner,
    planFeedback,
    clearPlanFeedback: () => setPlanFeedback(''),
    onResultCardReplacement: stableReplaceOperationResultCard,
    historySlice,
    threadSlice,
    desktopComposerSlice,
    mobileComposerSlice,
    desktopStatusSlice,
    mobileStatusSlice,
    revertibleBar: activeConversationId
      ? {
          conversationId: activeConversationId,
          items: recentRevertibleQuery.data?.items ?? [],
          serverNow: recentRevertibleQuery.data?.server_now ?? '',
          onResultCard: stableReplaceBarOperationResultCard,
        }
      : null,
    mobileChrome: {
      isMobileHistoryOpen,
      onBackHome,
      onOpenMobileHistory: () => setIsMobileHistoryOpen(true),
      onCloseMobileHistory: () => setIsMobileHistoryOpen(false),
    },
    recommendationDialog: {
      request: recommendationPlanRequest,
      isSubmitting: isCreatingFoodPlanItem,
      onClose: () => {
        if (!isCreatingFoodPlanItem) setRecommendationPlanRequest(null);
      },
      onSubmit: submitRecommendationPlan,
    },
    deleteDialog: {
      conversation: conversationMutations.pendingDeleteConversation,
      isDeleting: conversationMutations.isDeletingConversation,
      onCancel: conversationMutations.cancelDeleteConversation,
      onConfirm: conversationMutations.confirmDeleteConversation,
    },
    qualityModal: {
      open: isQualityModalOpen,
      metrics: aiQualityMetricsQuery.data,
      isLoading: aiQualityMetricsQuery.isLoading || aiQualityMetricsQuery.isFetching,
      isError: aiQualityMetricsQuery.isError,
      aiStatusLabel,
      isAiUnavailable,
      supportsVision: Boolean(aiStatusQuery.data?.supports_vision),
      supportsVoice: aiStatusQuery.data?.capabilities?.stt === 'available',
      autoExecutionEnabled: autoExecutionPreferenceQuery.data?.enabled,
      autoExecutionLoading: autoExecutionPreferenceQuery.isLoading || (autoExecutionPreferenceQuery.isFetching && autoExecutionPreferenceQuery.data === undefined),
      autoExecutionIsError: autoExecutionPreferenceQuery.isError,
      autoExecutionLoadError: autoExecutionPreferenceQuery.error instanceof Error ? autoExecutionPreferenceQuery.error.message : '',
      autoExecutionUpdating: autoExecutionPreferenceMutation.isPending,
      autoExecutionError: autoExecutionPrefError,
      onToggleAutoExecution: Boolean(resolvedFamilyId) ? (nextEnabled: boolean) => {
        autoExecutionPreferenceMutation.mutate(nextEnabled);
      } : undefined,
      onRetryAutoExecution: () => { void autoExecutionPreferenceQuery.refetch(); },
      onOpenMemories: () => setIsMemoriesModalOpen(true),
      onRetry: () => {
        void aiQualityMetricsQuery.refetch();
        if (autoExecutionPreferenceQuery.isError) {
          void autoExecutionPreferenceQuery.refetch();
        }
      },
      onClose: () => {
        setAutoExecutionPrefError('');
        setIsQualityModalOpen(false);
      },
    },
    memoriesModal: {
      open: isMemoriesModalOpen,
      familyId: resolvedFamilyId,
      onClose: () => setIsMemoriesModalOpen(false),
    },
    debugDrawer: {
      runId: debugRunId,
      familyId: familyScope,
      open: Boolean(debugRunId),
      reasoningEntries: debugReasoningEntries,
      onClose: () => setDebugRunId(null),
    },
  };
}
