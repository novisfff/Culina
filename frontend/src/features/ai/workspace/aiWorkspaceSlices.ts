import type { ClipboardEventHandler, DragEventHandler, FormEventHandler, RefObject } from 'react';
import type {
  AiConversation,
  AiConversationVisibility,
  AiInventoryCardAction,
  AiInventoryResultItem,
  AiMessage,
  AiProductLoopPrompt,
  AiResultCard,
  AiThinkingTier,
  AiTodayRecommendationItem,
  UserSummary,
} from '../../../api/types';
import type { AppNavigationTarget } from '../../../app/appNavigationModel';
import type {
  AiApprovalDecisionSubmit,
  AiHumanInputResponseSubmit,
  AiResourceOptionLoader,
} from '../timeline/AiConversationThread';
import type { AiQueueUndoNotice } from './AiComposerQueueTray';
import type { AiWelcomeSuggestionAction } from './AiWorkspaceOptions';
import type { AiComposerAttachment } from './useAiAttachmentState';
import type { AiQueuedMessage } from './useAiQueuedMessages';

export type AiWorkspaceHistorySlice = {
  conversations: AiConversation[];
  isLoading: boolean;
  activeConversationKey: string | null;
  runningConversationKeys: Set<string>;
  waitingConversationKeys: Set<string>;
  updatingConversationId: string | null;
  onStartNewConversation: () => void;
  onSelectConversation: (conversationKey: string) => void;
  onChangeVisibility: (conversation: AiConversation, visibility: AiConversationVisibility) => void;
  onDeleteConversation: (conversation: AiConversation) => void;
};

export type AiWorkspaceThreadSlice = {
  activeConversationKey: string | null;
  currentUser: UserSummary | null;
  resourceOptionLoader: AiResourceOptionLoader;
  messages: AiMessage[];
  messagesLoading: boolean;
  messagesError?: string;
  onRetryMessages: () => void;
  thinkingRunIds: Set<string>;
  thinkingMessageIds: Set<string>;
  activeAssistantRunId: string | null;
  activeStreamRunId: string | null;
  activeThreadOutputKey?: string | null;
  submittingApprovalId: string | null;
  isPromptActionPending: boolean;
  isInventoryActionPending: boolean;
  retryingRunIds?: Set<string>;
  isRetryDisabled?: boolean;
  onApprovalDecision: AiApprovalDecisionSubmit;
  onHumanInputResponse?: AiHumanInputResponseSubmit;
  onCancelRun?: () => void;
  isCancellingRun?: boolean;
  onAddRecommendationToPlan: (item: AiTodayRecommendationItem, card: AiResultCard, messageId: string, partId: string) => void;
  onInventoryAction: (
    item: AiInventoryResultItem,
    action: AiInventoryCardAction,
    card: AiResultCard,
    messageId: string,
    partId: string,
  ) => void;
  onPromptAction: (prompt: string) => void;
  onProductLoopPrompt?: (prompt: AiProductLoopPrompt) => void;
  onRetryRun?: (runId: string) => void;
  onOpenRunDebug?: (runId: string) => void;
  onNavigate?: (target: AppNavigationTarget) => void;
  onResultCard?: (card: AiResultCard, messageId: string) => void;
};

export type AiWorkspaceComposerSlice = {
  draft: string;
  onDraftChange: (value: string) => void;
  attachments: AiComposerAttachment[];
  canAddAttachment: boolean;
  hasUploadingAttachment: boolean;
  hasFailedAttachment: boolean;
  isVisionUnavailableForAttachments?: boolean;
  onAttachmentFiles: (files: File[]) => void;
  onRemoveAttachment: (clientAttachmentId: string) => void;
  onRetryAttachment?: (clientAttachmentId: string) => void;
  onPasteFiles: ClipboardEventHandler<HTMLTextAreaElement>;
  onDropFiles: DragEventHandler<HTMLFormElement>;
  onPickSuggestion: (value: string, mode?: AiWelcomeSuggestionAction) => boolean | void;
  onSubmit: FormEventHandler<HTMLFormElement>;
  isSending: boolean;
  canCancelGeneration?: boolean;
  isComposerPaused: boolean;
  composerPauseMessage?: string;
  isCancellationInFlight: boolean;
  cancellationError?: string;
  onCancelSending: () => void;
  canSteerActiveRun?: boolean;
  isSteering?: boolean;
  steerFeedback?: string;
  steerError?: string;
  queuedMessages?: readonly AiQueuedMessage[];
  steeringQueueItemId?: string | null;
  queueUndoNotice?: AiQueueUndoNotice | null;
  isQueuePausedWaiting?: boolean;
  queuePauseHint?: string;
  onSteerQueuedMessage?: (item: AiQueuedMessage) => void;
  onDispatchQueuedMessage?: (item: AiQueuedMessage) => void;
  onEditQueuedMessage?: (id: string, nextContent: string) => void;
  onDeleteQueuedMessage?: (id: string) => void;
  onQueueEditingChange?: (isEditing: boolean) => void;
  liveSyncNotice?: string;
  onRetryLiveSync?: () => void;
  voiceInputStatus: 'idle' | 'recording' | 'recognizing';
  voiceButtonRef?: RefObject<HTMLButtonElement>;
  onVoiceTranscript?: (text: string, context?: { interaction: 'tap' | 'hold' }) => boolean | void;
  onVoiceStateChange?: (state: { status: 'idle' | 'recording' | 'recognizing'; interaction: 'tap' | 'hold' | null }) => void;
  availableThinkingTiers?: readonly AiThinkingTier[];
  thinkingTier?: AiThinkingTier;
  thinkingTierDisabled?: boolean;
  onThinkingTierChange?: (tier: AiThinkingTier) => void;
};

export type AiWorkspaceStatusSlice = {
  aiStatusLabel?: string;
  isAiUnavailable?: boolean;
  onOpenQualityDiagnostics?: () => void;
  onOpenMemories?: () => void;
};
