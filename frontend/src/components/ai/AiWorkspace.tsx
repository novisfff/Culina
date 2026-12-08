import { lazy, useCallback, useEffect, useMemo, useRef, useState, type ClipboardEvent, type DragEvent, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { invalidateAfterAiApprovalSettled, invalidateAfterAiMessageSent, invalidateAfterAiOperationSettled } from '../../api/cacheInvalidation';
import { api, isApiError } from '../../api/client';
import { queryKeys, scopeFamilyQueryKey } from '../../api/queryKeys';
import { useFamilyIdScope } from '../../auth/AuthContext';
import type {
  AiChatAttachment,
  AiChatResponse,
  AiConversation,
  AiConversationSnapshot,
  AiConversationVisibility,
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
} from '../../api/types';
import type { AppNavigationTarget } from '../../app/appNavigationModel';
import { resolveMediaUrl } from '../../lib/assets';
import { abortAiStream, isAiStreamAbortReason } from '../../lib/aiStreamAbort';
import { FOOD_TYPE_LABELS } from '../../lib/ui';
import {
  AiDesktopConversationHistory,
  createPendingConversationKey,
  getConversationTitleFromMessages,
  isPendingConversationKey,
} from './AiConversationHistory';
import { AiDeleteConversationDialog } from './AiDeleteConversationDialog';
import { AiMobilePage } from './AiMobilePage';
import { AiResultCardReplacementProvider, MessageBubble, type AiApprovalDecisionSubmit, type AiHumanInputResponseSubmit, type AiResourceOptionLoader } from './AiConversationThread';
import { AiComposerAttachments } from './AiComposerAttachments';
import { AiComposerQueueTray, type AiQueueUndoNotice } from './AiComposerQueueTray';
import { AiQualityDiagnosticsModal } from './AiQualityDiagnosticsModal';
import type { AiDebugReasoningEntry } from './AiRunDebugDrawer';
import { AiRecommendationPlanDialog, type AiRecommendationPlanRequest } from './AiRecommendationPlanDialog';
import { AiThinkingTierSelector } from './AiThinkingTierSelector';
import { AiWelcomePrompt } from './AiWelcomePrompt';
import type { AiWelcomeSuggestionAction } from './AiWorkspaceOptions';
import { AiVoiceInputButton } from './AiVoiceInputButton';
import { AiWorkspaceRoute } from './AiWorkspaceRoute';
import { AiDebugHost } from './views/AiDebugHost';
import { loadAiDebug, loadAiMarkdown } from './entries';
import {
  isPendingHumanInputPart,
  hasOutputAfterHumanInputRequest,
  hasSuccessfulOperationResult,
  collectSettledOperationCardCacheScopes,
  collectSettledOperationCards,
  settledOperationResultInvalidationKey,
  resolveMessageBubbleState,
  updateAiConversationSnapshot,
} from './aiWorkspaceHelpers';
import { useAiConversationLiveSync } from './useAiConversationLiveSync';
import { useAiConversationLiveTail } from './useAiConversationLiveTail';
import type { AiTimelineStreamResult } from '../../api/aiApi';
import { useAiAttachmentState } from './useAiAttachmentState';
import { NEW_AI_CONVERSATION_SCOPE, useAiConversationComposerState } from './useAiConversationComposerState';
import { useAiQueuedMessages, type AiQueuedMessage, type AiRemovedQueuedMessage } from './useAiQueuedMessages';
import { useAiInventoryDraftAction } from './useAiInventoryDraftAction';
import { AiOperationRevertProvider } from '../../features/ai-auto-execution/useAiOperationRevert';
import { AiRecentRevertibleBar } from '../../features/ai-auto-execution/AiRecentRevertibleBar';
import { FamilyMemoriesModal } from '../../features/family-memories/FamilyMemoriesModal';
import { useAiConversationStreams } from './useAiConversationStreams';
import { isPersistedRunStreamError } from './useAiChatStream';
import { useAiThinkingState } from './useAiThinkingState';
import { useAiRunCancellation } from '../../hooks/useAiRunCancellation';
import { aiThreadAutoScrollKey, latestUserMessageScrollKey, useAiThreadAutoScroll } from './useAiThreadAutoScroll';
import { useAiSidebarState } from './useAiSidebarState';
import { useAiTimelineStore } from './useAiTimelineStore';

const LazyAiDebugEntry = lazy(loadAiDebug);
type AiWorkspaceProps = {
  familyId?: string;
  conversations: AiConversation[];
  isLoading: boolean;
  currentUser?: UserSummary | null;
  isPhoneViewport?: boolean;
  onBackHome?: () => void;
  createFoodPlanItem?: (payload: CreateFoodPlanItemPayload) => Promise<FoodPlanItem>;
  isCreatingFoodPlanItem?: boolean;
  onNavigate?: (target: AppNavigationTarget) => void;
};
const AI_PHONE_VIEWPORT_QUERY = '(max-width: 767px)';
const EMPTY_STRING_SET = new Set<string>();

type AiPlanFeedbackState = {
  message: string;
  tone: 'success' | 'warning' | 'danger';
};

function inferPlanFeedbackTone(message: string): AiPlanFeedbackState['tone'] {
  if (/失败|不可用|错误|无法/.test(message)) return 'danger';
  if (/取消公开|等待|草稿已生成/.test(message)) return 'warning';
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

export function AiWorkspace({
  familyId = '',
  conversations,
  isLoading,
  currentUser = null,
  isPhoneViewport,
  onBackHome,
  createFoodPlanItem,
  isCreatingFoodPlanItem = false,
  onNavigate,
}: AiWorkspaceProps) {
  const familyScope = useFamilyIdScope(familyId?.trim() || undefined);
  const resolvedFamilyId = familyScope ?? '';
  const effectiveIsPhoneViewport = usePhoneViewportFallback(isPhoneViewport);
  const queryClient = useQueryClient();
  const [activeConversationKey, setActiveConversationKey] = useState<string | null>(conversations[0]?.id ?? null);
  const activeConversationKeyRef = useRef<string | null>(activeConversationKey);
  activeConversationKeyRef.current = activeConversationKey;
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
  const invalidateSettledOperationBusinessScopes = useCallback((
    conversationId: string,
    card: AiResultCard | null | undefined,
  ) => {
    if (!card) return;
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
  const [isQualityModalOpen, setIsQualityModalOpen] = useState(false);
  const [isMemoriesModalOpen, setIsMemoriesModalOpen] = useState(false);
  const [debugRunId, setDebugRunId] = useState<string | null>(null);
  const inventoryDraftAction = useAiInventoryDraftAction({
    familyId: familyScope,
    onMessageUpdated: timelineStore.replaceMessage,
    setFeedback: setPlanFeedback,
  });
  const { isSidebarCollapsed, toggleSidebar } = useAiSidebarState();
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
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
  useEffect(() => {
    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto';
      textareaRef.current.style.height = `${Math.min(textareaRef.current.scrollHeight, 180)}px`;
    }
  }, [draft]);
  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.nativeEvent.isComposing || e.keyCode === 229) {
      return;
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      const form = e.currentTarget.form;
      if (form) {
        form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
      }
    }
  };
  function mergeVoiceTranscript(current: string, text: string) {
    const transcript = text.trim();
    if (!transcript) return current;
    return current.trim() ? `${current.trimEnd()} ${transcript}` : transcript;
  }

  function handleMainVoiceTranscript(text: string, context?: { interaction: 'tap' | 'hold' }) {
    const nextDraft = mergeVoiceTranscript(draftRef.current, text);
    const shouldSubmit = context?.interaction === 'hold' || submitAfterVoiceRecognitionRef.current;
    submitAfterVoiceRecognitionRef.current = false;
    if (shouldSubmit) {
      void submitComposerMessage(nextDraft);
      return;
    }
    setDraft(nextDraft);
    window.requestAnimationFrame(() => textareaRef.current?.focus());
  }
  const [deletingConversationId, setDeletingConversationId] = useState<string | null>(null);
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
  const [pendingDeleteConversation, setPendingDeleteConversation] = useState<AiConversation | null>(null);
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
      // Abort before delete so an in-flight approval/chat stream cannot settle
      // after access is revoked and rehydrate local messages via applyChatResponse.
      const controller = chatAbortByRunIdRef.current[inaccessibleRunId];
      if (controller) {
        abortAiStream(controller, { type: 'conversation_inaccessible', conversationId });
      }
      delete chatAbortByRunIdRef.current[inaccessibleRunId];
    }
    const fallbackConversation = conversations.find((item) => item.id !== conversationId) ?? null;
    setActiveConversationKey(fallbackConversation?.id ?? null);
    setIsStartingNewConversation(fallbackConversation === null);
    setPlanFeedback('该会话已取消公开');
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
    if (!activeConversationKey && !isStartingNewConversation && conversations[0]) {
      setActiveConversationKey(conversations[0].id);
    }
  }, [activeConversationKey, conversations, isStartingNewConversation]);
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
  const activeCanonicalRunId = !isConversationWaitingForUser
    ? (activeCanonicalTimeline?.activeRunId ?? null)
    : null;
  const isHandedOffToActiveConversation = Boolean(
    activeConversationId && handedOffLiveTail?.conversationId === activeConversationId,
  );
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
  const displayedMessages = useMemo(() => {
    const rawItems = selectTimelineMessages(activeConversationKey, activeConversationId, remoteSnapshotMessages);
    const items = isConversationWaitingForUser && !activeStreamRunId && !isHandedOffToActiveConversation
      ? rawItems.map((message) => (
          message.role === 'assistant'
          && message.status === 'running'
          && message.parts.some((part) => part.type === 'approval_request' && part.approval?.status === 'pending')
            ? { ...message, status: 'waiting_approval' }
            : message
        ))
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
  }, [activeConversationId, activeConversationKey, activeStreamRunId, activeVisibleRunId, isConversationWaitingForUser, isHandedOffToActiveConversation, remoteSnapshotMessages, selectTimelineMessages]);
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
        description: [food.category, FOOD_TYPE_LABELS[food.type] ?? food.type].filter(Boolean).join(' · '),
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
    setActiveConversationKey((current) => (current === sourceConversationKey ? conversationId : current));
    if (activeConversationKeyRef.current === sourceConversationKey) {
      activeConversationKeyRef.current = conversationId;
    }
    setIsStartingNewConversation(false);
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
    submittingHumanInputRequestIds,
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
  const deleteConversationMutation = useMutation({
    mutationFn: api.deleteAiConversation,
    onSuccess: async (_, conversationId) => {
      const remainingConversations = conversations.filter((conversation) => conversation.id !== conversationId);
      if (conversationId === activeConversationId) {
        const nextConversation = remainingConversations[0] ?? null;
        setActiveConversationKey(nextConversation?.id ?? null);
        setIsStartingNewConversation(!nextConversation);
      }
      timelineStore.removeConversation(conversationId);
      clearComposerScope(conversationId);
      clearQueueScope(conversationId);
      clearAttachmentScope(conversationId);
      clearThinkingTierScope(conversationId);
      await queryClient.invalidateQueries({ queryKey: queryKeys.aiConversations });
      queryClient.removeQueries({ queryKey: queryKeys.aiMessages(conversationId) });
    queryClient.removeQueries({ queryKey: queryKeys.aiConversationRevertibleOperations(conversationId) });
      setHandedOffLiveTail((current) => (current?.conversationId === conversationId ? null : current));
      setPendingDeleteConversation(null);
    },
    onSettled: () => setDeletingConversationId(null),
  });
  const visibilityMutation = useMutation({
    mutationFn: ({ conversationId, visibility }: { conversationId: string; visibility: AiConversationVisibility }) =>
      api.updateAiConversationVisibility(conversationId, visibility),
    onSuccess: (updated) => {
      queryClient.setQueryData<AiConversation[]>(scopeFamilyQueryKey(familyScope, queryKeys.aiConversations), (items = []) =>
        items.map((item) => (item.id === updated.id ? updated : item)));
    },
    onError: (error) => {
      setPlanFeedback(isApiError(error) && error.status === 409
        ? '会话正在生成回复，请先等待完成或取消当前任务'
        : error instanceof Error ? error.message : '更新公开状态失败');
    },
  });
  const availableThinkingTiers = useMemo<AiThinkingTier[]>(() => {
    const raw = aiStatusQuery.data?.available_thinking_tiers;
    return Array.isArray(raw) ? raw : [];
  }, [aiStatusQuery.data?.available_thinking_tiers]);
  const defaultThinkingTier: AiThinkingTier = aiStatusQuery.data?.default_thinking_tier ?? 'standard';
  const activeConversationRecord = useMemo(
    () => (activeConversationId ? conversations.find((item) => item.id === activeConversationId) ?? null : null),
    [activeConversationId, conversations],
  );
  const thinkingTierScope = activeConversationKey ?? NEW_AI_CONVERSATION_SCOPE;
  const activeThinkingTier = useMemo<AiThinkingTier>(() => {
    const rawSaved = activeConversationRecord?.context?.thinking_tier;
    const savedOnConversation: AiThinkingTier | null =
      rawSaved === 'fast' || rawSaved === 'standard' || rawSaved === 'deep' ? rawSaved : null;
    const preferred = thinkingTierByScope[thinkingTierScope] ?? savedOnConversation ?? defaultThinkingTier;
    if (availableThinkingTiers.length === 0) return preferred;
    if (availableThinkingTiers.includes(preferred)) return preferred;
    return availableThinkingTiers.includes('standard') ? 'standard' : availableThinkingTiers[0];
  }, [activeConversationRecord?.context?.thinking_tier, availableThinkingTiers, defaultThinkingTier, thinkingTierByScope, thinkingTierScope]);
  const thinkingTierMutation = useMutation({
    mutationFn: ({ conversationId, tier }: { conversationId: string; tier: AiThinkingTier }) =>
      api.updateAiConversationThinkingTier(conversationId, tier),
    onMutate: async () => {
      await queryClient.cancelQueries({ queryKey: queryKeys.aiConversations });
    },
    onSuccess: (updated) => {
      queryClient.setQueryData<AiConversation[]>(scopeFamilyQueryKey(familyScope, queryKeys.aiConversations), (items = []) => (
        items.some((item) => item.id === updated.id)
          ? items.map((item) => (item.id === updated.id ? updated : item))
          : [updated, ...items]
      ));
      clearThinkingTierScope(updated.id);
    },
    onError: (error, variables) => {
      clearThinkingTierScope(variables.conversationId);
      setPlanFeedback(
        isApiError(error) && error.status === 409
          ? '会话正在生成回复，请先等待完成或取消当前任务'
          : error instanceof Error ? error.message : '更新思考强度失败',
      );
    },
  });
  useEffect(() => {
    if (thinkingTierMutation.isPending) return;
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
  }, [conversations, thinkingTierMutation.isPending]);
  const handleChangeThinkingTier = useCallback((tier: AiThinkingTier) => {
    const scope = activeConversationKeyRef.current ?? NEW_AI_CONVERSATION_SCOPE;
    setThinkingTierByScope((current) => ({ ...current, [scope]: tier }));
    if (activeConversationId) {
      thinkingTierMutation.mutate({ conversationId: activeConversationId, tier });
    }
  }, [activeConversationId, thinkingTierMutation]);
  const updatingConversationId = visibilityMutation.isPending
    ? visibilityMutation.variables?.conversationId ?? null
    : deletingConversationId;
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
      // Only attribute approvals that belong to the active conversation's visible data.
      // Never fall back to "any sole submitting id" or "any id while a stream is active".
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
  const threadThinkingKeys = useMemo(
    () => (thinkingMessageIds.size === 0 ? thinkingRunIds : new Set([...thinkingRunIds, ...thinkingMessageIds])),
    [thinkingMessageIds, thinkingRunIds],
  );
  const effectiveComposerPauseMessage = isSubmittingActiveHumanInput
    ? '正在提交你的回答，AI 会接着处理当前任务。'
    : isSubmittingActiveApproval
      ? '正在提交确认结果，AI 会接着处理当前任务。'
      : composerPauseMessage;
  const readyAttachments = attachmentState.readyAttachments;
  const hasReadyAttachments = readyAttachments.length > 0;
  const hasAnyAttachments = attachmentState.attachments.length > 0;
  const isVisionUnavailableForAttachments = hasAnyAttachments && aiStatusQuery.data?.enabled === true && aiStatusQuery.data.supports_vision === false;
  const isAttachmentSendBlocked = attachmentState.hasUploadingAttachment || attachmentState.hasFailedAttachment || isVisionUnavailableForAttachments;
  const canSubmitMessage = Boolean(draft.trim()) || hasReadyAttachments;

  function imageFilesFromList(files: FileList | File[]) {
    return Array.from(files).filter((file) => file.type.startsWith('image/'));
  }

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

  function deleteConversation(conversation: AiConversation) {
    if (deleteConversationMutation.isPending) return;
    setPendingDeleteConversation(conversation);
  }
  function changeConversationVisibility(conversation: AiConversation, visibility: AiConversationVisibility) {
    if (visibilityMutation.isPending) return;
    visibilityMutation.mutate({ conversationId: conversation.id, visibility });
  }
  function confirmDeleteConversation() {
    if (!pendingDeleteConversation || deleteConversationMutation.isPending) return;
    const conversation = pendingDeleteConversation;
    setDeletingConversationId(conversation.id);
    deleteConversationMutation.mutate(conversation.id);
  }
  function startNewConversation() {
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
    const conversationKey = activeConversationId ?? createPendingConversationKey(clientRunId);
    const sourceComposerScope = activeConversationId ?? NEW_AI_CONVERSATION_SCOPE;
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
      conversation_id: activeConversationId ?? conversationKey,
      role: 'user',
      content: messageSummary,
      content_type: requestAttachments.length > 0 ? 'parts' : 'text',
      parts: localParts,
      status: 'completed',
      metadata: {},
      client_message_id: clientMessageId,
      created_at: new Date().toISOString(),
    };
    // Only the user input is optimistic. The assistant row is allocated by
    // the server before streaming and arrives through the canonical timeline.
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
        conversation_id: activeConversationId ?? undefined,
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
      // Keep request failures out of the form event promise; message-level state already carries visible run feedback.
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
  const latestAssistantMessageId = latestAssistantMessage?.id ?? null;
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
  const hasDesktopQueueTray = queuedMessages.length > 0 || Boolean(activeQueueUndoNotice);
  const hasDesktopAttachments = attachmentState.attachments.length > 0;
  const hasDesktopComposerShelf = hasDesktopAttachments || hasDesktopQueueTray;
  const hasDesktopDraftText = Boolean(draft.trim());
  const isDesktopEnqueueSubmitMode = isAssistantBusy && !isComposerPaused && hasDesktopDraftText;
  const isDesktopStopButtonMode = isAssistantBusy && !isDesktopEnqueueSubmitMode;

  const handlePickWelcomeSuggestion = useCallback((value: string, mode?: AiWelcomeSuggestionAction) => {
    const canSendDirectly =
      mode === 'send'
      && !isComposerPaused
      && !isAssistantBusy
      && !attachmentState.hasUploadingAttachment
      && !attachmentState.hasFailedAttachment;
    if (canSendDirectly) {
      void submitComposerMessageRef.current(value, { includeAttachments: false });
      return;
    }
    setDraft(value);
    window.requestAnimationFrame(() => {
      const target = textareaRef.current;
      if (!target || target.disabled) return;
      target.focus();
      const len = target.value.length;
      target.setSelectionRange(len, len);
    });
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
  const threadAutoScroll = useAiThreadAutoScroll({
    contentKey: aiThreadAutoScrollKey(displayedMessages, threadThinkingKeys),
    resetKey: activeConversationKey,
    activeOutputKey: activeThreadOutputKey,
    forceScrollKey: latestUserMessageScrollKey(displayedMessages),
    enabled: !effectiveIsPhoneViewport && displayedMessages.length > 0,
  });
  const bubbleActionsRef = useRef({
    submitApprovalDecision,
    submitHumanInputResponse,
    openRecommendationPlan,
    createInventoryOperationDraft,
    submitComposerMessage,
    retryAssistantRun,
    replaceOperationResultCard,
  });
  bubbleActionsRef.current = {
    submitApprovalDecision,
    submitHumanInputResponse,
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

  return (
    <AiWorkspaceRoute>
    <AiResultCardReplacementProvider onResultCard={stableReplaceOperationResultCard}>
    <AiOperationRevertProvider>
    <main className={`ai-workspace-shell ${isSidebarCollapsed ? 'is-collapsed' : ''}`}>
      {planFeedback && (
        <div
          className={`ai-plan-feedback tone-${planFeedback.tone}`}
          role={planFeedback.tone === 'danger' ? 'alert' : 'status'}
        >
          <span>{planFeedback.message}</span>
          <button type="button" aria-label="关闭提示" onClick={() => setPlanFeedback('')}>×</button>
        </div>
      )}
      <AiRecommendationPlanDialog
        request={recommendationPlanRequest}
        isSubmitting={isCreatingFoodPlanItem}
        onClose={() => {
          if (!isCreatingFoodPlanItem) setRecommendationPlanRequest(null);
        }}
        onSubmit={submitRecommendationPlan}
      />
      {pendingDeleteConversation && (
        <AiDeleteConversationDialog
          conversation={pendingDeleteConversation}
          isDeleting={deleteConversationMutation.isPending}
          onCancel={() => setPendingDeleteConversation(null)}
          onConfirm={confirmDeleteConversation}
        />
      )}
      {effectiveIsPhoneViewport ? (
        <AiMobilePage
          conversations={historyConversations}
          isLoading={isLoading}
          activeConversationKey={activeConversationKey}
          runningConversationKeys={effectiveRunningConversationKeys}
          waitingConversationKeys={effectiveWaitingConversationKeys}
          updatingConversationId={updatingConversationId}
          isMobileHistoryOpen={isMobileHistoryOpen}
          aiStatusLabel={aiStatusLabel}
          isAiUnavailable={isAiUnavailable}
          isVisionUnavailableForAttachments={isVisionUnavailableForAttachments}
          onOpenQualityDiagnostics={() => setIsQualityModalOpen(true)}
          onOpenMemories={() => {
            setIsMobileHistoryOpen(false);
            setIsMemoriesModalOpen(true);
          }}
          currentUser={currentUser}
          resourceOptionLoader={loadResourceOptions}
          messages={displayedMessages}
          thinkingRunIds={thinkingRunIds}
          thinkingMessageIds={thinkingMessageIds}
          activeAssistantRunId={activeVisibleRunId}
          activeStreamRunId={activeStreamRunId}
          submittingApprovalId={submittingApprovalId}
          draft={draft}
          attachments={attachmentState.attachments}
          canAddAttachment={attachmentState.canAddMore && !isVisionUnavailableForAttachments}
          hasUploadingAttachment={attachmentState.hasUploadingAttachment}
          hasFailedAttachment={attachmentState.hasFailedAttachment || isVisionUnavailableForAttachments}
          isSending={isAssistantBusy}
          isPromptActionPending={isAssistantBusy}
          canSteerActiveRun={canSteerActiveRun}
          isSteering={isSteering}
          steerFeedback={steerFeedback}
          steerError={steerError}
          queuedMessages={queuedMessages}
          steeringQueueItemId={steeringQueueItemId}
          queueUndoNotice={activeQueueUndoNotice}
          isQueuePausedWaiting={isQueuePausedWaiting}
          queuePauseHint={queuePauseHint}
          onSteerQueuedMessage={(item) => { void steerQueuedMessage(item); }}
          onDispatchQueuedMessage={(item) => { void dispatchQueuedMessageNow(item); }}
          onEditQueuedMessage={handleEditQueuedMessage}
          onDeleteQueuedMessage={handleDeleteQueuedMessage}
          onQueueEditingChange={setIsEditingQueuedMessage}
          liveSyncNotice={liveSyncNotice}
          onRetryLiveSync={liveTail.retryNow}
          isCancellationInFlight={isCancellationInFlight}
          cancellationError={cancellationError}
          voiceInputStatus={voiceInputStatus}
          availableThinkingTiers={availableThinkingTiers}
          thinkingTier={activeThinkingTier}
          thinkingTierDisabled={isComposerPaused || isAssistantBusy || thinkingTierMutation.isPending}
          onThinkingTierChange={handleChangeThinkingTier}
          isComposerPaused={isComposerPaused}
          composerPauseMessage={effectiveComposerPauseMessage}
          messagesLoading={isMessageHistoryLoading}
          messagesError={
            messagesQuery.isError && activeConversationId
              ? messagesQuery.error instanceof Error
                ? messagesQuery.error.message
                : '请稍后重试。'
              : undefined
          }
          onRetryMessages={() => void messagesQuery.refetch()}
          onBackHome={onBackHome}
          onOpenMobileHistory={() => setIsMobileHistoryOpen(true)}
          onCloseMobileHistory={() => setIsMobileHistoryOpen(false)}
          onStartNewConversation={startNewConversation}
          onSelectConversation={selectConversation}
          onChangeVisibility={changeConversationVisibility}
          onDeleteConversation={deleteConversation}
          onDraftChange={setDraft}
          onAttachmentFiles={addAttachmentFiles}
          onRemoveAttachment={attachmentState.removeAttachment}
          onRetryAttachment={attachmentState.retryAttachment}
          voiceButtonRef={mobileVoiceButtonRef}
          onVoiceTranscript={handleMainVoiceTranscript}
          onVoiceStateChange={(state) => setVoiceInputStatusByComposer((current) => (
            current.mobile === state.status ? current : { ...current, mobile: state.status }
          ))}
          onPasteFiles={handleComposerPaste}
          onDropFiles={handleComposerDrop}
          onPickSuggestion={handlePickWelcomeSuggestion}
          onSubmit={sendMessage}
          onApprovalDecision={stableSubmitApprovalDecision}
          onHumanInputResponse={stableSubmitHumanInputResponse}
          onAddRecommendationToPlan={stableOpenRecommendationPlan}
          onInventoryAction={stableCreateInventoryOperationDraft}
          isInventoryActionPending={inventoryDraftAction.isPending}
          onPromptAction={stableOnPromptAction}
          onProductLoopPrompt={stableOnProductLoopPrompt}
          onCancelSending={cancelStreamingChat}
          onRetryRun={stableOnRetryRun}
          retryingRunIds={retryingRunIds}
          isRetryDisabled={isComposerPaused || isAssistantBusy}
          onOpenRunDebug={setDebugRunId}
          onNavigate={onNavigate}
          recentRevertibleBar={
            activeConversationId ? (
              <AiRecentRevertibleBar
                conversationId={activeConversationId}
                items={recentRevertibleQuery.data?.items ?? []}
                serverNow={recentRevertibleQuery.data?.server_now ?? ''}
                onResultCard={stableReplaceBarOperationResultCard}
                compact
              />
            ) : null
          }
        />
      ) : (
        <div className="ai-desktop-view">
          <AiDesktopConversationHistory
            conversations={historyConversations}
            isLoading={isLoading}
            activeConversationKey={activeConversationKey}
            runningConversationKeys={effectiveRunningConversationKeys}
            waitingConversationKeys={effectiveWaitingConversationKeys}
            updatingConversationId={updatingConversationId}
            onToggleSidebar={toggleSidebar}
            onStartNewConversation={startNewConversation}
            onSelectConversation={selectConversation}
            onChangeVisibility={changeConversationVisibility}
            onDeleteConversation={deleteConversation}
            onOpenMemories={() => setIsMemoriesModalOpen(true)}
          />
          <section className="ai-main-panel">
            <div className="ai-main-head">
              <div className="ai-hero-bar">
                <div className="ai-hero-bar-lead">
                  {isSidebarCollapsed && (
                    <button
                      className="ai-sidebar-trigger-btn"
                      type="button"
                      title="展开侧边栏"
                      aria-label="展开侧边栏"
                      onClick={() => toggleSidebar(false)}
                    >
                      <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="3"></rect><line x1="9" y1="3" x2="9" y2="21"></line></svg>
                    </button>
                  )}
                  <span className="ai-hero-bar-title">{desktopHeaderTitle}</span>
                  {desktopHeaderSharedOwner !== null ? (
                    <span className="ai-history-shared-badge">
                      {desktopHeaderSharedOwner ? `家庭公开 · ${desktopHeaderSharedOwner}` : '家庭公开'}
                    </span>
                  ) : null}
                </div>
                <div className="ai-workspace-header-actions">
                  {isSidebarCollapsed ? (
                    <button
                      className="ai-workspace-memory-trigger"
                      type="button"
                      onClick={() => setIsMemoriesModalOpen(true)}
                      aria-label="管理小灶记住的事"
                    >
                      小灶记住的事
                    </button>
                  ) : null}
                  <button className={`ai-ready-pill ai-quality-trigger ${isAiUnavailable ? 'is-disabled' : ''}`} type="button" onClick={() => setIsQualityModalOpen(true)} aria-label="查看 AI 使用情况" title="查看 AI 使用情况">
                    <span />{aiStatusLabel}
                  </button>
                </div>
              </div>
              {activeConversationId ? (
                <AiRecentRevertibleBar
                  conversationId={activeConversationId}
                  items={recentRevertibleQuery.data?.items ?? []}
                  serverNow={recentRevertibleQuery.data?.server_now ?? ''}
                  onResultCard={stableReplaceBarOperationResultCard}
                />
              ) : null}
            </div>
            <div className="ai-thread-scroll" ref={threadAutoScroll.threadScrollRef}>
              {isMessageHistoryLoading ? (
                <p className="subtle">正在加载消息…</p>
              ) : displayedMessages.length > 0 ? (
                <>
                  {messagesQuery.isError && activeConversationId ? (
                    <p className="ai-composer-pause-note ai-message-refresh-error" role="alert">
                      <span>历史消息刷新失败：{messagesQuery.error instanceof Error ? messagesQuery.error.message : '请稍后重试。'}</span>
                      {' '}
                      <button className="ghost-button" type="button" onClick={() => void messagesQuery.refetch()}>
                        重新加载
                      </button>
                    </p>
                  ) : null}
                  {displayedMessages.map((message) => {
                    const bubbleState = resolveMessageBubbleState({
                      message,
                      latestAssistantMessageId,
                      activeVisibleRunId,
                      thinkingRunIds,
                      thinkingMessageIds,
                    });
                    return (
                      <MessageBubble
                        key={message.id}
                        message={message}
                        user={currentUser}
                        resourceOptionLoader={loadResourceOptions}
                        isThinking={bubbleState.isThinking}
                        isLatestAssistant={bubbleState.isLatestAssistant}
                        activeStreamRunId={activeStreamRunId}
                        submittingApprovalId={submittingApprovalId}
                        isAssistantResponseActive={bubbleState.isAssistantResponseActive}
                        onApprovalDecision={stableSubmitApprovalDecision}
                        onHumanInputResponse={stableSubmitHumanInputResponse}
                        onAddRecommendationToPlan={stableOpenRecommendationPlan}
                        onInventoryAction={stableCreateInventoryOperationDraft}
                        isInventoryActionPending={inventoryDraftAction.isPending}
                        onPromptAction={stableOnPromptAction}
                        onProductLoopPrompt={stableOnProductLoopPrompt}
                        isPromptActionPending={isAssistantBusy}
                        onRetryRun={stableOnRetryRun}
                        isRetryingRun={Boolean(message.run_id && retryingRunIds.has(message.run_id))}
                        isRetryDisabled={isComposerPaused || isAssistantBusy}
                        onOpenRunDebug={setDebugRunId}
                        onNavigate={onNavigate}
                        onResultCard={stableReplaceOperationResultCard}
                      />
                    );
                  })}
                </>
              ) : messagesQuery.isError && activeConversationId ? (
                <div className="ai-query-empty ai-message-load-error">
                  <strong>历史消息加载失败</strong>
                  <span>{messagesQuery.error instanceof Error ? messagesQuery.error.message : '请稍后重试。'}</span>
                  <button className="ghost-button" type="button" onClick={() => void messagesQuery.refetch()}>
                    重新加载
                  </button>
                </div>
              ) : (
                <AiWelcomePrompt onPickSuggestion={handlePickWelcomeSuggestion} />
              )}
            </div>
            {threadAutoScroll.showScrollToBottom ? (
              <button
                className={`ai-thread-follow-button${threadAutoScroll.isAutoScrollPaused ? ' has-new-reply' : ' is-circle'}`}
                type="button"
                aria-label={threadAutoScroll.isAutoScrollPaused ? '回到底部查看有新回复' : '回到底部'}
                title={threadAutoScroll.isAutoScrollPaused ? '有新回复，点击回到底部' : '回到底部'}
                onClick={threadAutoScroll.resumeAutoScroll}
              >
                {threadAutoScroll.isAutoScrollPaused ? (
                  <span className="ai-thread-follow-pulse" aria-hidden="true" />
                ) : null}
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M12 5v14" />
                  <path d="m6 13 6 6 6-6" />
                </svg>
                <span className={threadAutoScroll.isAutoScrollPaused ? 'ai-thread-follow-label' : 'ai-thread-follow-label is-sr-only'}>
                  {threadAutoScroll.isAutoScrollPaused ? '有新回复' : '回到底部'}
                </span>
              </button>
            ) : null}
            <div className="ai-composer-dock">
              {cancellationError ? (
                <p className="ai-composer-pause-note" role="alert" aria-live="assertive">{cancellationError}</p>
              ) : null}
              {steerError ? (
                <p className="ai-composer-pause-note" role="alert" aria-live="assertive">{steerError}</p>
              ) : null}
              {steerFeedback ? (
                <p className="ai-composer-steer-note" role="status" aria-live="polite">{steerFeedback}</p>
              ) : null}
              {liveSyncNotice ? (
                <p className="ai-composer-steer-note" role="status" aria-live="polite">
                  <span>{liveSyncNotice}</span>
                  {' '}
                  <button type="button" className="ghost-button" onClick={liveTail.retryNow}>立即重连</button>
                </p>
              ) : null}
              {isVisionUnavailableForAttachments && <p className="ai-composer-pause-note" role="alert">当前 AI 模型暂不支持图片识别，请移除图片或切换支持视觉输入的模型。</p>}
              <div className={`ai-composer-shell${hasDesktopQueueTray ? ' has-queue' : ''}${hasDesktopComposerShelf ? ' has-shelf' : ''}`}>
                <AiComposerAttachments
                  attachments={attachmentState.attachments}
                  disabled={isComposerPaused || isAssistantBusy}
                  onRemove={attachmentState.removeAttachment}
                  onRetry={attachmentState.retryAttachment}
                />
                <AiComposerQueueTray
                  items={queuedMessages}
                  variant="desktop"
                  isRunActive={isAssistantBusy}
                  canSteer={canSteerActiveRun}
                  isPausedWaiting={isQueuePausedWaiting}
                  pauseHint={queuePauseHint}
                  steeringItemId={steeringQueueItemId}
                  undoNotice={activeQueueUndoNotice}
                  onSteer={(item) => { void steerQueuedMessage(item); }}
                  onDispatchNow={(item) => { void dispatchQueuedMessageNow(item); }}
                  onEdit={handleEditQueuedMessage}
                  onDelete={handleDeleteQueuedMessage}
                  onEditingChange={setIsEditingQueuedMessage}
                />
                <form className="ai-composer" onSubmit={sendMessage} onDrop={handleComposerDrop} onDragOver={(event) => event.preventDefault()}>
                  <input
                    ref={fileInputRef}
                    type="file"
                    accept="image/png,image/jpeg,image/webp,image/bmp"
                    multiple
                    hidden
                    onChange={(event) => {
                      addAttachmentFiles(Array.from(event.target.files ?? []));
                      event.currentTarget.value = '';
                    }}
                  />
                  <textarea
                    ref={textareaRef}
                    className="text-input"
                    aria-label="输入消息"
                    rows={1}
                    value={draft}
                    placeholder={
                      isComposerPaused
                        ? effectiveComposerPauseMessage ?? '等待你确认草稿…'
                        : isAssistantBusy
                          ? (queuedMessages.length > 0 ? '继续输入下一条待发送消息…' : 'AI 正在回复，输入内容可加入排队…')
                          : '输入你的问题，或让 AI 帮你安排一餐…'
                    }
                    disabled={isComposerPaused}
                    onChange={(event) => setDraft(event.target.value)}
                    onKeyDown={handleKeyDown}
                    onPaste={handleComposerPaste}
                  />
                  <div className="ai-composer-toolbar">
                    <div className="ai-composer-toolbar-start">
                      <button
                        type="button"
                        className="ai-attachment-button"
                        title="添加图片"
                        aria-label="添加图片"
                        disabled={isComposerPaused || isAssistantBusy || !attachmentState.canAddMore || isVisionUnavailableForAttachments}
                        onClick={() => fileInputRef.current?.click()}
                      >
                        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2.3" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><line x1="12" y1="5" x2="12" y2="19"></line><line x1="5" y1="12" x2="19" y2="12"></line></svg>
                      </button>
                      {availableThinkingTiers.length > 1 ? (
                        <AiThinkingTierSelector
                          tiers={availableThinkingTiers}
                          value={activeThinkingTier}
                          disabled={isComposerPaused || isAssistantBusy || thinkingTierMutation.isPending}
                          onChange={handleChangeThinkingTier}
                        />
                      ) : null}
                      {isDesktopEnqueueSubmitMode ? (
                        <button
                          type="button"
                          className="ai-composer-quiet-stop"
                          disabled={isCancellationInFlight}
                          aria-label={isCancellationInFlight ? '正在停止生成' : '中止生成'}
                          aria-busy={isCancellationInFlight || undefined}
                          title="保留输入并停止当前生成"
                          onClick={cancelStreamingChat}
                        >
                          <span className="ai-composer-quiet-stop-mark" aria-hidden="true" />
                          <span>{isCancellationInFlight ? '停止中…' : '停止'}</span>
                        </button>
                      ) : null}
                    </div>
                    <div className="ai-composer-actions">
                      {!isDesktopEnqueueSubmitMode || voiceInputStatus !== 'idle' ? (
                        <AiVoiceInputButton
                          surface="main_ai"
                          className="ai-composer-voice-button"
                          disabled={isComposerPaused || isAssistantBusy}
                          buttonRef={desktopVoiceButtonRef}
                          enableHoldToSend
                          onStateChange={(state) => setVoiceInputStatusByComposer((current) => (
                            current.desktop === state.status ? current : { ...current, desktop: state.status }
                          ))}
                          onTranscript={handleMainVoiceTranscript}
                        />
                      ) : null}
                      <button
                        className={`ai-send-button ${isDesktopStopButtonMode ? 'is-sending' : ''}`}
                        type={isDesktopStopButtonMode ? 'button' : 'submit'}
                        disabled={
                          isDesktopStopButtonMode
                            ? isCancellationInFlight
                            : isDesktopEnqueueSubmitMode
                              ? false
                              : (isAiUnavailable || (voiceInputStatus !== 'recording' && voiceInputStatus !== 'recognizing' && !canSubmitMessage) || isAttachmentSendBlocked || isComposerPaused || isCurrentConversationBusy)
                        }
                        aria-label={
                          isDesktopStopButtonMode
                            ? (isCancellationInFlight ? '正在停止生成' : '中止生成')
                            : isDesktopEnqueueSubmitMode
                              ? '加入待发送队列'
                              : '发送消息'
                        }
                        title={
                          isDesktopStopButtonMode
                            ? (isCancellationInFlight ? '正在停止生成' : '停止生成')
                            : isDesktopEnqueueSubmitMode
                              ? '加入待发送队列'
                              : '发送消息'
                        }
                        aria-busy={isDesktopStopButtonMode && isCancellationInFlight ? true : undefined}
                        onClick={isDesktopStopButtonMode ? cancelStreamingChat : undefined}
                      >
                        {isDesktopStopButtonMode ? (
                          <svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor" aria-hidden="true"><rect x="4" y="4" width="16" height="16" rx="2.5"></rect></svg>
                        ) : (
                          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><line x1="12" y1="19" x2="12" y2="5"></line><polyline points="5 12 12 5 19 12"></polyline></svg>
                        )}
                      </button>
                    </div>
                  </div>
                </form>
              </div>
            </div>
          </section>
        </div>
      )}
      {isQualityModalOpen && (
        <AiQualityDiagnosticsModal
          metrics={aiQualityMetricsQuery.data}
          isLoading={aiQualityMetricsQuery.isLoading || aiQualityMetricsQuery.isFetching}
          isError={aiQualityMetricsQuery.isError}
          aiStatusLabel={aiStatusLabel}
          isAiUnavailable={isAiUnavailable}
          supportsVision={Boolean(aiStatusQuery.data?.supports_vision)}
          supportsVoice={aiStatusQuery.data?.capabilities?.stt === 'available'}
          autoExecutionEnabled={autoExecutionPreferenceQuery.data?.enabled}
          autoExecutionLoading={autoExecutionPreferenceQuery.isLoading || (autoExecutionPreferenceQuery.isFetching && autoExecutionPreferenceQuery.data === undefined)}
          autoExecutionIsError={autoExecutionPreferenceQuery.isError}
          autoExecutionLoadError={autoExecutionPreferenceQuery.error instanceof Error ? autoExecutionPreferenceQuery.error.message : ''}
          autoExecutionUpdating={autoExecutionPreferenceMutation.isPending}
          autoExecutionError={autoExecutionPrefError}
          onToggleAutoExecution={Boolean(resolvedFamilyId) ? (nextEnabled) => {
            autoExecutionPreferenceMutation.mutate(nextEnabled);
          } : undefined}
          onRetryAutoExecution={() => void autoExecutionPreferenceQuery.refetch()}
          onOpenMemories={() => setIsMemoriesModalOpen(true)}
          onRetry={() => {
            void aiQualityMetricsQuery.refetch();
            if (autoExecutionPreferenceQuery.isError) {
              void autoExecutionPreferenceQuery.refetch();
            }
          }}
          onClose={() => {
            setAutoExecutionPrefError('');
            setIsQualityModalOpen(false);
          }}
        />
      )}
      <FamilyMemoriesModal
        open={isMemoriesModalOpen}
        familyId={resolvedFamilyId}
        onClose={() => setIsMemoriesModalOpen(false)}
      />
      <AiDebugHost open={Boolean(debugRunId)}>
        <LazyAiDebugEntry
          runId={debugRunId}
          familyId={familyScope}
          open={Boolean(debugRunId)}
          reasoningEntries={debugReasoningEntries}
          onClose={() => setDebugRunId(null)}
        />
      </AiDebugHost>
    </main>
    </AiOperationRevertProvider>
    </AiResultCardReplacementProvider>
    </AiWorkspaceRoute>
  );
}
