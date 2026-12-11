import { createContext, Fragment, lazy, memo, Suspense, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import type {
  AiApprovalRequest,
  AiInventoryCardAction,
  AiInventoryResultItem,
  AiMessage,
  AiMessageImagePartData,
  AiMessagePart,
  AiPlanProgress,
  AiProductLoopPrompt,
  AiResultCard,
  AiRunEvent,
  AiTodayRecommendationItem,
  UserSummary,
} from '../../../api/types';
import type { AppNavigationTarget } from '../../../app/appNavigationModel';
import {
  ModelUsageDegradationNotice,
  modelUsageFallbackCodeFromMessageMetadata,
} from '../../model-usage/ModelUsageDegradationNotice';
import { resolveAssetUrl } from '../../../lib/assets';
import { parseUtcIsoTimestamp } from '../../../lib/date';
import { avatarColor, initials } from '../../../lib/ui';
import { MediaWithPlaceholder } from '../../../components/MediaPlaceholder';
import type { AiApprovalDecisionSubmit, AiResourceOptionLoader } from '../approvals/AiApprovalPanel';
import {
  AiCancelledRunNotice,
  AiExecutionProcessBlock,
  AiSteerNotice,
  effectivePlanStepStatus,
  formatPlanProgressBadge,
  isActiveRunEventStatus,
  isCancelledRunActivityEvent,
  isRedundantPlanUpdateActivity,
  isSteerRunActivityEvent,
  planStepStatusLabel,
  runActivityEventLabel,
  runActivityKind,
  type AiProcessStep,
} from './AiExecutionProcessBlock';
import { AiMessageImageGrid } from './AiMessageImageGrid';
import { AiReasoningBlock } from './AiReasoningBlock';
import { AiApprovalHost } from '../approvals/AiApprovalHost';
import { AiHumanInputHost } from '../approvals/AiHumanInputHost';
import { AiMessagePartRenderer, type NormalizedAiMessagePart } from './AiMessagePartRenderer';
import { LazyAiMarkdownMessage, loadAiApproval, loadAiHumanInput } from '../entries';
import { ResultCard } from './AiResultCards';
import {
  isDraftRunActivityEvent,
  isPendingHumanInputPart,
  operationResultDisplayParts,
  preferredRunActivityEvent,
  runActivityCollapseKey,
} from '../workspace/aiWorkspaceHelpers';

export type { AiApprovalDecisionSubmit, AiResourceOptionLoader } from '../approvals/AiApprovalPanel';
import type { AiHumanInputResponseSubmit } from '../approvals/AiHumanInputRequestPanel';

type AiResultCardReplacement = (card: AiResultCard, messageId: string, partId: string) => void;

const AiResultCardReplacementContext = createContext<AiResultCardReplacement | undefined>(undefined);

export function AiResultCardReplacementProvider({
  children,
  onResultCard,
}: {
  children: ReactNode;
  onResultCard: AiResultCardReplacement;
}) {
  return (
    <AiResultCardReplacementContext.Provider value={onResultCard}>
      {children}
    </AiResultCardReplacementContext.Provider>
  );
}

const LazyAiApprovalEntry = lazy(loadAiApproval);
const LazyAiHumanInputEntry = lazy(loadAiHumanInput);

function resolveAiAvatarUrl(url: string | null | undefined) {
  return resolveAssetUrl(url) ?? null;
}

function formatMessageTime(value: string) {
  const parsed = parseUtcIsoTimestamp(value);
  if (parsed === null) return '';
  return new Date(parsed).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
}

const isDraftToolEvent = isDraftRunActivityEvent;

const UNFINISHED_ASSISTANT_MESSAGE_STATUSES = new Set(['pending', 'running', 'waiting_approval', 'waiting_input']);

function isPendingApprovalPart(part: AiMessage['parts'][number]) {
  if (part.type !== 'approval_request' || !part.approval) return false;
  return part.approval.status.toLowerCase() === 'pending';
}

function isUnfinishedAssistantMessage(message: AiMessage) {
  if (message.role !== 'assistant') return false;
  const status = message.status.toLowerCase();
  return UNFINISHED_ASSISTANT_MESSAGE_STATUSES.has(status)
    || message.parts.some((part) => isPendingApprovalPart(part) || isPendingHumanInputPart(part));
}

function hasActiveRunActivityPart(message: AiMessage) {
  return message.parts.some((part) => (
    part.type === 'run_activity' && part.activity ? isActiveRunEventStatus(part.activity.status) : false
  ));
}

function hasActiveDraftActivityPart(message: AiMessage) {
  return message.parts.some((part) => (
    part.type === 'run_activity' && part.activity ? isDraftToolEvent(part.activity) : false
  ));
}

function isMessageFooterReady(message: AiMessage, isAssistantResponseActive: boolean) {
  if (message.role === 'user') return true;
  if (isAssistantResponseActive || hasActiveRunActivityPart(message)) return false;
  return !isUnfinishedAssistantMessage(message);
}

function hasDraftOutcome(message: AiMessage) {
  return message.parts.some((part) => (
    Boolean(part.approval || part.draft)
    || (part.type === 'result_card' && part.card?.type === 'operation_result')
  ));
}

export type MessageTimelineItem =
  | { key: string; type: 'process_group'; steps: AiProcessStep[]; plan?: AiPlanProgress }
  | { key: string; type: 'steer_notice'; event: AiRunEvent }
  | { key: string; type: 'cancelled_notice'; event: AiRunEvent }
  | { key: string; type: 'image_group'; images: AiMessageImagePartData[] }
  | { key: string; type: 'text'; partId: string; text: string }
  | { key: string; type: 'part'; part: AiMessage['parts'][number] };

function isTimelineBoundaryPart(part: AiMessage['parts'][number]): boolean {
  if (part.type === 'run_activity' && part.activity) {
    return isSteerRunActivityEvent(part.activity) || isCancelledRunActivityEvent(part.activity);
  }
  return (
    part.type !== 'run_activity'
    && part.type !== 'reasoning'
    && part.type !== 'plan_progress'
    && part.type !== 'text'
    && part.type !== 'draft'
  );
}

function hasFollowingProcessGroupBeforeBoundary(items: MessageTimelineItem[], fromIndex: number): boolean {
  for (let index = fromIndex + 1; index < items.length; index += 1) {
    const candidate = items[index];
    if (candidate.type === 'text') continue;
    return candidate.type === 'process_group';
  }
  return false;
}

function foldIntermediateNarrationItems(items: MessageTimelineItem[]): MessageTimelineItem[] {
  const folded: MessageTimelineItem[] = [];
  for (let index = 0; index < items.length; index += 1) {
    const item = items[index];
    const previous = folded[folded.length - 1];
    if (
      item.type === 'text'
      && previous?.type === 'process_group'
      && hasFollowingProcessGroupBeforeBoundary(items, index)
    ) {
      previous.steps.push({
        kind: 'narration',
        key: `narration:${item.partId}`,
        partId: item.partId,
        text: item.text,
      });
      continue;
    }
    if (item.type === 'process_group') {
      if (previous?.type === 'process_group') {
        previous.steps.push(...item.steps);
        if (item.plan) {
          previous.plan = item.plan;
        }
        continue;
      }
      folded.push({
        ...item,
        steps: [...item.steps],
      });
      continue;
    }
    folded.push(item);
  }
  return folded;
}

export function createMessageTimelineItems(parts: AiMessage['parts']): MessageTimelineItem[] {
  // Message parts are already the materialized canonical timeline. Render
  // them in exactly that order. In particular, never infer an anchor for
  // approval/result cards from status or timestamps, and never inject run
  // events from a second source into the user-visible message stream.
  const hasPlanProgressPart = parts.some(
    (part) => part.type === 'plan_progress' && Boolean(part.plan?.steps?.length),
  );
  const activityStateByCollapseKey = new Map<string, { event: AiRunEvent; firstPartIndex: number }>();
  parts.forEach((part, partIndex) => {
    if (part.type !== 'run_activity' || !part.activity) return;
    const collapseKey = runActivityCollapseKey(part.activity);
    if (!collapseKey) return;
    const existing = activityStateByCollapseKey.get(collapseKey);
    activityStateByCollapseKey.set(collapseKey, {
      event: existing ? preferredRunActivityEvent(existing.event, part.activity) : part.activity,
      firstPartIndex: existing ? existing.firstPartIndex : partIndex,
    });
  });

  // Track whether a failed activity had the same internal_code succeed later
  // within the same phase (before the next approval/human-input/card/steer boundary),
  // even when redundant completed `plan.update` rows are filtered from display.
  const retriedFailurePartIndices = new Set<number>();
  const completedCodesInPhase = new Set<string>();
  for (let partIndex = parts.length - 1; partIndex >= 0; partIndex -= 1) {
    const part = parts[partIndex];
    if (isTimelineBoundaryPart(part)) {
      completedCodesInPhase.clear();
      continue;
    }
    if (part.type !== 'run_activity' || !part.activity) continue;
    const collapseKey = runActivityCollapseKey(part.activity);
    const activityState = collapseKey ? activityStateByCollapseKey.get(collapseKey) : undefined;
    if (activityState && activityState.firstPartIndex !== partIndex) continue;
    const activity = activityState?.event ?? part.activity;
    const code = activity.internal_code?.trim() || '';
    if (!code) continue;
    if (activity.status === 'completed') {
      completedCodesInPhase.add(code);
    } else if (activity.status === 'failed' && completedCodesInPhase.has(code)) {
      retriedFailurePartIndices.add(partIndex);
    }
  }

  const durableItems: MessageTimelineItem[] = [];
  parts.forEach((part, partIndex) => {
    if (part.type === 'draft') {
      // Draft persistence parts render null; skipping them prevents invisible
      // parts from splitting adjacent process groups.
      return;
    }
    if (part.type === 'run_activity' && part.activity) {
      const collapseKey = runActivityCollapseKey(part.activity);
      const activityState = collapseKey ? activityStateByCollapseKey.get(collapseKey) : undefined;
      if (activityState && activityState.firstPartIndex !== partIndex) return;
      const activity = activityState?.event ?? part.activity;
      if (isSteerRunActivityEvent(activity)) {
        durableItems.push({
          key: `steer:${activity.id || part.id || partIndex}`,
          type: 'steer_notice',
          event: activity,
        });
        return;
      }
      if (isCancelledRunActivityEvent(activity)) {
        durableItems.push({
          key: `cancel:${activity.id || part.id || partIndex}`,
          type: 'cancelled_notice',
          event: activity,
        });
        return;
      }
      if (isRedundantPlanUpdateActivity(activity, hasPlanProgressPart)) {
        return;
      }
      const step: AiProcessStep = {
        kind: 'activity',
        key: activity.id || part.id || `activity-${partIndex}`,
        event: activity,
        activityKind: runActivityKind(activity),
        label: runActivityEventLabel(activity),
        ...(retriedFailurePartIndices.has(partIndex) ? { retriedSucceeded: true } : {}),
      };
      const previous = durableItems[durableItems.length - 1];
      if (previous?.type === 'process_group') {
        previous.steps.push(step);
      } else {
        durableItems.push({
          key: `process-group:${part.id || partIndex}`,
          type: 'process_group',
          steps: [step],
        });
      }
      return;
    }
    if (part.type === 'reasoning') {
      const trimmed = (part.text ?? '').trim();
      if (!trimmed) return;
      const step: AiProcessStep = {
        kind: 'reasoning',
        key: `reasoning:${part.id || partIndex}`,
        partId: part.id || `reasoning-${partIndex}`,
        text: trimmed,
        status: part.status,
        durationMs: part.duration_ms,
      };
      const previous = durableItems[durableItems.length - 1];
      if (previous?.type === 'process_group') {
        previous.steps.push(step);
      } else {
        durableItems.push({
          key: `process-group:${part.id || partIndex}`,
          type: 'process_group',
          steps: [step],
        });
      }
      return;
    }
    if (part.type === 'plan_progress') {
      if (!part.plan?.steps?.length) return;
      const previous = durableItems[durableItems.length - 1];
      if (previous?.type === 'process_group') {
        previous.plan = part.plan;
      } else {
        durableItems.push({
          key: `process-group:${part.id || partIndex}`,
          type: 'process_group',
          steps: [],
          plan: part.plan,
        });
      }
      return;
    }
    if (part.type === 'text') {
      const trimmed = (part.text ?? '').trim();
      if (!trimmed) return;
      const partId = part.id || `text-${partIndex}`;
      durableItems.push({
        key: `text:${partId}`,
        type: 'text',
        partId,
        text: trimmed,
      });
      return;
    }
    if (part.type === 'image' && part.image) {
      const imageData = part.image as AiMessageImagePartData;
      const previous = durableItems[durableItems.length - 1];
      if (previous?.type === 'image_group') {
        previous.images.push(imageData);
      } else {
        durableItems.push({
          key: `image-group:${part.id || partIndex}`,
          type: 'image_group',
          images: [imageData],
        });
      }
      return;
    }
    durableItems.push({ key: `part:${part.id || partIndex}`, type: 'part', part });
  });
  return foldIntermediateNarrationItems(durableItems);
}

function PlanProgressCard({ plan, isRunActive = false }: { plan: AiPlanProgress; isRunActive?: boolean }) {
  const steps = Array.isArray(plan.steps) ? plan.steps : [];
  const [isExpanded, setIsExpanded] = useState(isRunActive);
  const userToggledRef = useRef(false);
  const wasActiveRef = useRef(isRunActive);

  useEffect(() => {
    if (isRunActive && !wasActiveRef.current && !userToggledRef.current) {
      setIsExpanded(true);
    } else if (!isRunActive && wasActiveRef.current && !userToggledRef.current) {
      setIsExpanded(false);
    }
    wasActiveRef.current = isRunActive;
  }, [isRunActive]);

  if (steps.length === 0) return null;
  const heading = plan.title.trim() || '任务进度';
  const badge = formatPlanProgressBadge(plan, isRunActive);

  return (
    <section className={`ai-plan-progress${isExpanded ? ' is-expanded' : ' is-collapsed'}`} aria-label={heading}>
      <button
        type="button"
        className="ai-plan-progress-header ai-plan-progress-toggle"
        aria-expanded={isExpanded}
        onClick={() => {
          userToggledRef.current = true;
          setIsExpanded((current) => !current);
        }}
      >
        <strong className="ai-plan-progress-title">{heading}</strong>
        <span className="ai-plan-progress-header-meta">
          <span className={`ai-plan-progress-count tone-${badge.tone}`}>{badge.label}</span>
          <span className="ai-plan-progress-chevron" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="m6 9 6 6 6-6" />
            </svg>
          </span>
        </span>
      </button>
      {isExpanded ? (
        <ol className="ai-plan-progress-list">
          {steps.map((step) => {
            const visualStatus = effectivePlanStepStatus(step.status, isRunActive);
            return (
              <li key={step.id} className={`ai-plan-progress-step is-${visualStatus}`}>
                <span className="ai-plan-progress-dot" role="img" aria-label={planStepStatusLabel(step.status, isRunActive)}>
                  {visualStatus === 'completed' ? '✓' : visualStatus === 'in_progress' ? '•' : visualStatus === 'skipped' ? '–' : '○'}
                </span>
                <span className="ai-plan-progress-step-copy">
                  <span className="ai-plan-progress-step-label">{step.label}</span>
                  {step.detail ? <small className="ai-plan-progress-step-detail">{step.detail}</small> : null}
                </span>
              </li>
            );
          })}
        </ol>
      ) : null}
    </section>
  );
}

export type { AiHumanInputResponseSubmit };
export const MessageBubble = memo(function MessageBubble({
  message,
  user,
  resourceOptionLoader,
  isThinking = false,
  isLatestAssistant = false,
  isAssistantResponseActive = false,
  activeStreamRunId = null,
  submittingApprovalId = null,
  onApprovalDecision,
  onAddRecommendationToPlan,
  onInventoryAction,
  isInventoryActionPending,
  onPromptAction,
  onProductLoopPrompt,
  isPromptActionPending,
  onHumanInputResponse,
  onCancelRun,
  isCancellingRun = false,
  onRetryRun,
  isRetryingRun = false,
  isRetryDisabled = false,
  onOpenRunDebug,
  onNavigate,
  onResultCard,
}: {
  message: AiMessage;
  user: UserSummary | null;
  resourceOptionLoader?: AiResourceOptionLoader;
  isThinking?: boolean;
  isLatestAssistant?: boolean;
  isAssistantResponseActive?: boolean;
  activeStreamRunId?: string | null;
  submittingApprovalId?: string | null;
  onApprovalDecision: AiApprovalDecisionSubmit;
  onAddRecommendationToPlan?: (item: AiTodayRecommendationItem, card: AiResultCard, messageId: string, partId: string) => void;
  onInventoryAction?: (
    item: AiInventoryResultItem,
    action: AiInventoryCardAction,
    card: AiResultCard,
    messageId: string,
    partId: string,
  ) => void;
  isInventoryActionPending?: boolean;
  onPromptAction?: (prompt: string) => void;
  onProductLoopPrompt?: (prompt: AiProductLoopPrompt) => void;
  isPromptActionPending?: boolean;
  onHumanInputResponse?: AiHumanInputResponseSubmit;
  onCancelRun?: () => void;
  isCancellingRun?: boolean;
  onRetryRun?: (runId: string) => void;
  isRetryingRun?: boolean;
  isRetryDisabled?: boolean;
  onOpenRunDebug?: (runId: string) => void;
  onNavigate?: (target: AppNavigationTarget) => void;
  onResultCard?: (card: AiResultCard, messageId: string, partId: string) => void;
}) {
  const inheritedResultCardReplacement = useContext(AiResultCardReplacementContext);
  const replaceResultCard = onResultCard ?? inheritedResultCardReplacement;
  const isUser = message.role === 'user';
  const userName = user?.display_name || user?.username || '我';
  const userAvatarUrl = resolveAiAvatarUrl(user?.avatar_image?.url);
  const messageTime = formatMessageTime(message.created_at);
  const rawDisplayParts = operationResultDisplayParts(message.parts);
  const displayParts: AiMessage['parts'] = rawDisplayParts.length > 0 || !message.content?.trim()
    ? rawDisplayParts
    : [{ id: `content-fallback-${message.id}`, type: 'text', text: message.content }];
  const hasRenderableParts = displayParts.some((part) => {
    if (part.type === 'text' || part.type === 'reasoning') return Boolean(part.text?.trim());
    if (part.type === 'run_activity') return Boolean(part.activity);
    if (part.type === 'plan_progress') return Boolean(part.plan?.steps?.length);
    if (part.type === 'image') return Boolean(part.image);
    if (part.type === 'error_recovery') return Boolean(part.card || part.text?.trim());
    return Boolean(part.card || part.approval || part.draft || part.request);
  });
  const isMessageActivelyRunning = !isUser && (
    message.status === 'pending'
    || message.status === 'running'
    || isAssistantResponseActive
  );
  const isSteerUserMessage = isUser && Boolean(message.metadata?.steer);
  const hasLiveReasoningPart = isMessageActivelyRunning && displayParts.some(
    (part) => part.type === 'reasoning' && Boolean(part.text?.trim()) && part.status !== 'done',
  );
  const isGeneratingDraft = !isUser && message.status === 'running' && hasActiveDraftActivityPart(message) && !hasDraftOutcome(message);
  const hasPendingApprovalPart = message.parts.some(isPendingApprovalPart);
  const hasPendingHumanInputRequest = message.parts.some(isPendingHumanInputPart);
  const hasPendingInteractivePart = hasPendingApprovalPart || (hasPendingHumanInputRequest && !isThinking);
  const hasSpecificProgressCue = hasActiveRunActivityPart(message) || isGeneratingDraft || hasPendingInteractivePart || hasLiveReasoningPart;
  const shouldShowThinking =
    !isUser
    && !hasSpecificProgressCue
    && isThinking;
  // Materialized message parts are the only source for visible order.
  // AIRunEvent is observability state and is never inserted into the body.
  const timelineItems = createMessageTimelineItems(displayParts);
  let lastTextTimelineIndex = -1;
  for (let idx = timelineItems.length - 1; idx >= 0; idx -= 1) {
    if (timelineItems[idx]?.type === 'text') {
      lastTextTimelineIndex = idx;
      break;
    }
  }
  const firstPendingApprovalId = displayParts.find((part) => part.approval?.status === 'pending')?.approval?.id ?? null;
  const approvalParts = displayParts.filter(
    (part): part is AiMessagePart & { approval: AiApprovalRequest } =>
      part.type === 'approval_request' && Boolean(part.approval),
  );
  const totalApprovals = approvalParts.length;
  const pendingApprovalCount = approvalParts.filter((part) => part.approval.status === 'pending').length;
  const resolvedApprovalCount = totalApprovals - pendingApprovalCount;
  const approvalIndexById = new Map<string, number>();
  approvalParts.forEach((part, index) => {
    approvalIndexById.set(part.approval.id, index + 1);
  });
  const activeApprovalIndex = firstPendingApprovalId ? (approvalIndexById.get(firstPendingApprovalId) ?? null) : null;
  const firstApprovalPartId = approvalParts[0]?.id ?? null;
  const showApprovalQueueBar = !isUser && totalApprovals > 1 && pendingApprovalCount > 0;
  const fallbackCode = isUser ? null : modelUsageFallbackCodeFromMessageMetadata(message.metadata);

  const [messageCopied, setMessageCopied] = useState(false);
  const copyTimerRef = useRef<number | null>(null);
  const showFooter = isMessageFooterReady(message, isAssistantResponseActive);

  useEffect(() => () => {
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }
  }, []);

  const copyMessageText = async () => {
    const visibleMainTexts = timelineItems
      .filter((item): item is Extract<MessageTimelineItem, { type: 'text' }> => item.type === 'text')
      .map((item) => item.text)
      .filter(Boolean);
    const textContent = (
      visibleMainTexts.length > 0
        ? visibleMainTexts.join('\n\n')
        : displayParts
          .filter((part) => part.type === 'text')
          .map((part) => part.text ?? '')
          .join('\n\n')
    ) || message.content || '';
    try {
      await navigator.clipboard.writeText(textContent);
      setMessageCopied(true);
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
      copyTimerRef.current = window.setTimeout(() => {
        setMessageCopied(false);
        copyTimerRef.current = null;
      }, 2000);
    } catch (err) {
      console.error('Failed to copy message text: ', err);
    }
  };

  const canOpenRunDebug = !isUser && Boolean(message.run_id && onOpenRunDebug);
  const showActions = showFooter && !isUser && (hasRenderableParts || canOpenRunDebug);
  const normalizedMessageStatus = message.status.toLowerCase();
  const isLocalOnlyFailure = message.id.startsWith('local-failure-') || Boolean(message.metadata?.localOnlyFailure);
  const isRetryableTerminalStatus = normalizedMessageStatus === 'failed' || normalizedMessageStatus === 'cancelled';
  const showStatusRetryStrip =
    !isUser
    && isLatestAssistant
    && !isMessageActivelyRunning
    && !isAssistantResponseActive
    && isRetryableTerminalStatus
    && Boolean(message.run_id)
    && Boolean(onRetryRun)
    && !isLocalOnlyFailure;
  const hasCancelledNoticeItem = timelineItems.some((item) => item.type === 'cancelled_notice');
  const statusStripTone = normalizedMessageStatus === 'failed' ? 'failed' : 'cancelled';
  const statusStripLabel = normalizedMessageStatus === 'failed'
    ? '本次生成未完成'
    : hasCancelledNoticeItem
      ? '可以随时重试这次请求'
      : '已停止本次生成';

  return (
    <article className={`ai-message ai-message-${message.role}`}>
      {isUser ? (
        <div className="ai-message-avatar ai-message-avatar-user" aria-hidden="true">
          {userAvatarUrl ? (
            <MediaWithPlaceholder
              className="ai-user-avatar-image"
              src={userAvatarUrl}
              alt=""
              showLabel={false}
              ariaHidden
            />
          ) : (
            <span className="ai-user-avatar-fallback" style={{ backgroundColor: avatarColor(user?.avatar_seed || userName) }}>
              {initials(userName)}
            </span>
          )}
        </div>
      ) : null}
      <div className="ai-message-content">
        {isUser ? (
          <div className="ai-message-role">{userName}</div>
        ) : (
          <div className="ai-message-head">
            <span className="ai-message-head-id">
              <span className="ai-message-avatar ai-message-avatar-assistant" aria-hidden="true">
                <img
                  className="ai-bot-avatar-image"
                  src="/assets/chatbot.webp"
                  alt=""
                />
              </span>
              <span className="ai-message-role">AI 厨房助手</span>
            </span>
            {showFooter && messageTime ? (
              <span className="ai-message-head-time">{messageTime}</span>
            ) : null}
          </div>
        )}
        {isSteerUserMessage ? (
          <div className="ai-message-steer-meta">
            <span className="ai-message-steer-tag">运行中补充</span>
          </div>
        ) : null}
        <div className="ai-message-body">
          {fallbackCode ? <ModelUsageDegradationNotice capability="llm" code={fallbackCode} /> : null}
          {timelineItems.map((item, itemIndex) => {
            if (item.type === 'process_group') {
              if (!item.plan && item.steps.length === 1 && item.steps[0].kind === 'reasoning') {
                const reasoningStep = item.steps[0];
                return (
                  <AiReasoningBlock
                    key={item.key}
                    partId={reasoningStep.partId}
                    text={reasoningStep.text}
                    status={reasoningStep.status}
                    durationMs={reasoningStep.durationMs}
                    isMessageRunning={isMessageActivelyRunning}
                    messageStatus={message.status}
                  />
                );
              }
              if (item.plan && item.steps.length === 0) {
                return (
                  <div key={item.key} className="ai-message-part ai-plan-progress-part">
                    <PlanProgressCard
                      plan={item.plan}
                      isRunActive={isUnfinishedAssistantMessage(message) || isAssistantResponseActive}
                    />
                  </div>
                );
              }
              const hasFollowingContent = timelineItems
                .slice(itemIndex + 1)
                .some((nextItem) => nextItem.type !== 'process_group');
              return (
                <AiExecutionProcessBlock
                  key={item.key}
                  steps={item.steps}
                  plan={item.plan}
                  isMessageRunning={isMessageActivelyRunning}
                  hasFollowingContent={hasFollowingContent}
                  messageStatus={message.status}
                />
              );
            }
            if (item.type === 'steer_notice') {
              return <AiSteerNotice key={item.key} event={item.event} />;
            }
            if (item.type === 'cancelled_notice') {
              return <AiCancelledRunNotice key={item.key} event={item.event} />;
            }
            if (item.type === 'image_group') {
              return (
                <div key={item.key} className="ai-message-part ai-message-image-part">
                  <AiMessageImageGrid images={item.images} />
                </div>
              );
            }
            if (item.type === 'text') {
              return (
                <div key={item.key} className="ai-message-text-block">
                  <Suspense fallback={<p>{item.text}</p>}>
                    <LazyAiMarkdownMessage
                      text={item.text}
                      isStreaming={isMessageActivelyRunning && itemIndex === lastTextTimelineIndex}
                    />
                  </Suspense>
                </div>
              );
            }
            const { part } = item;
            if (part.type === 'plan_progress') {
              return null;
            }
            if (part.type === 'error_recovery' && !part.card) {
              const upgradeText = part.text?.trim() || '当前版本暂不支持新的做菜确认，请刷新后再试。原草稿已安全保留。';
              return (
                <div key={item.key} className="ai-message-part ai-error-recovery-part" role="status">
                  <div className="ai-recipe-danger-impact">
                    <strong>需要更新后继续</strong>
                    <p className="ai-approval-compare-copy">{upgradeText}</p>
                  </div>
                </div>
              );
            }
            if ((part.type === 'result_card' || part.type === 'error_recovery') && part.card) {
              return (
                <div key={item.key} className="ai-message-part">
                  <ResultCard
                    card={part.card}
                    conversationId={message.conversation_id}
                    onAddToPlan={(item, card) => onAddRecommendationToPlan?.(item, card, message.id, part.id)}
                    onInventoryAction={(item, action, card) => onInventoryAction?.(item, action, card, message.id, part.id)}
                    isInventoryActionPending={isInventoryActionPending}
                    onPromptAction={onPromptAction}
                    onProductLoopPrompt={onProductLoopPrompt}
                    isPromptActionPending={isPromptActionPending}
                    onNavigate={onNavigate}
                    onResultCard={(card) => replaceResultCard?.(card, message.id, part.id)}
                  />
                </div>
              );
            }
            if (part.type === 'approval_request' && part.approval) {
              const isPendingApproval = part.approval.status === 'pending';
              const isSubmittingThisApproval = isPendingApproval && part.approval.id === submittingApprovalId;
              const isApprovalResumeReady =
                message.status !== 'pending'
                && message.status !== 'running'
                && (
                  !part.approval.run_id
                  || part.approval.run_id !== activeStreamRunId
                  || isSubmittingThisApproval
                );
              const canSubmitApproval =
                isLatestAssistant
                && isPendingApproval
                && part.approval.id === firstPendingApprovalId
                && isApprovalResumeReady;
              const submitDisabledReason = isPendingApproval && part.approval.id !== firstPendingApprovalId
                  ? '请先完成上一个草稿的确认，再处理这一项。'
                  : isPendingApproval && !isApprovalResumeReady
                    ? '草稿生成中，完成后即可确认…'
                  : !isLatestAssistant && isPendingApproval
                    ? '请先处理最新的待确认草稿。'
                    : undefined;
              const approvalIndex = approvalIndexById.get(part.approval.id) ?? 1;
              const isQueuedLocked = isPendingApproval && Boolean(firstPendingApprovalId) && part.approval.id !== firstPendingApprovalId;
              const queuePosition = totalApprovals > 1
                ? { index: approvalIndex, total: totalApprovals, isQueuedLocked }
                : undefined;
              const shouldRenderQueueBar = showApprovalQueueBar && part.id === firstApprovalPartId;
              const hasFailedOperationResult = message.parts.some((candidate) => {
                if (candidate.type !== 'result_card' || candidate.card?.type !== 'operation_result') return false;
                const data = candidate.card.data as Record<string, unknown>;
                if (data.result_status !== 'failed') return false;
                const candidateDraftId = typeof data.draft_id === 'string'
                  ? data.draft_id
                  : (typeof data.draftId === 'string' ? data.draftId : '');
                return Boolean(candidateDraftId && candidateDraftId === part.approval?.draft_id);
              });
              const hasPendingRetryForSameDraft = approvalParts.some(
                (candidate) =>
                  candidate.approval.id !== part.approval?.id
                  && candidate.approval.draft_id === part.approval?.draft_id
                  && candidate.approval.status === 'pending',
              );
              const approvalExecutionFailed =
                part.approval.status === 'approved'
                && hasFailedOperationResult
                && !hasPendingRetryForSameDraft;
              return (
                <Fragment key={item.key}>
                  {shouldRenderQueueBar ? (
                    <div className="ai-approval-queue-bar" role="region" aria-label="待确认队列进度">
                      <div className="ai-approval-queue-summary">
                        <strong>
                          {resolvedApprovalCount > 0
                            ? `已处理 ${resolvedApprovalCount}/${totalApprovals} · 当前第 ${activeApprovalIndex ?? totalApprovals} 项`
                            : `共 ${totalApprovals} 项待确认 · 当前第 ${activeApprovalIndex ?? 1} 项`}
                        </strong>
                        {pendingApprovalCount > 1 ? (
                          <span className="ai-approval-queue-hint">完成当前项后自动展开下一项</span>
                        ) : null}
                      </div>
                      <ol className="ai-approval-queue-steps" aria-label="待确认步骤">
                        {approvalParts.map((approvalPart, stepIdx) => {
                          const stepStatus = approvalPart.approval.status !== 'pending'
                            ? 'done'
                            : approvalPart.approval.id === firstPendingApprovalId
                              ? 'active'
                              : 'queued';
                          const stepLabel = approvalPart.approval.title || `第 ${stepIdx + 1} 项`;
                          return (
                            <li
                              key={approvalPart.approval.id}
                              className={`ai-approval-queue-step is-${stepStatus}`}
                              title={`${stepIdx + 1}. ${stepLabel}`}
                              aria-current={stepStatus === 'active' ? 'step' : undefined}
                            >
                              <span className="ai-approval-queue-step-dot" aria-hidden="true">
                                {stepStatus === 'done' ? '✓' : stepIdx + 1}
                              </span>
                            </li>
                          );
                        })}
                      </ol>
                    </div>
                  ) : null}
                  <AiApprovalHost open busy={isSubmittingThisApproval}>
                    <Suspense fallback={<div className="subtle" role="status">正在加载待确认内容…</div>}>
                      <LazyAiApprovalEntry
                        approval={part.approval}
                        resourceOptionLoader={resourceOptionLoader}
                        onDecision={onApprovalDecision}
                        executionFailed={approvalExecutionFailed}
                        isLatest={isLatestAssistant}
                        canSubmit={canSubmitApproval || !isPendingApproval}
                        submitDisabledReason={submitDisabledReason}
                        queuePosition={queuePosition}
                      />
                    </Suspense>
                  </AiApprovalHost>
                </Fragment>
              );
            }
            if (part.type === 'human_input_request' && part.request) {
              const isPendingHumanInput = isPendingHumanInputPart(part);
              const isCancelledHumanInput = part.status === 'cancelled';
              return (
                <AiHumanInputHost key={item.key} open>
                  <Suspense fallback={<div className="subtle" role="status">正在加载补充问题…</div>}>
                    <LazyAiHumanInputEntry
                      message={message}
                      request={part.request}
                      response={part.response}
                      isLatest={isLatestAssistant && isPendingHumanInput}
                      isPending={isPendingHumanInput}
                      isCancelled={isCancelledHumanInput}
                      onResponse={onHumanInputResponse}
                      onCancelRun={onCancelRun}
                      isCancellingRun={isCancellingRun}
                    />
                  </Suspense>
                </AiHumanInputHost>
              );
            }
            return <AiMessagePartRenderer key={item.key} part={part as unknown as NormalizedAiMessagePart} />;
          })}
          {shouldShowThinking && (
            <div className="ai-thinking-cue" aria-live="polite">
              <span>正在思考</span>
              <i aria-hidden="true" />
              <i aria-hidden="true" />
              <i aria-hidden="true" />
            </div>
          )}
          {isGeneratingDraft && (
            <div className="ai-draft-generating-cue" aria-live="polite">
              <span className="ai-draft-generating-icon" aria-hidden="true">
                <svg viewBox="0 0 24 24">
                  <rect x="5" y="3.75" width="14" height="16.5" rx="3" />
                  <path d="M8.25 8.25h7.5" />
                  <path d="M8.25 12h7.5" />
                  <path d="M8.25 15.75h4.75" />
                </svg>
              </span>
              <span>
                <strong>正在准备待确认草稿</strong>
                <small>生成后会在这里等你核对，确认前不会保存到家庭数据。</small>
              </span>
            </div>
          )}
          {showStatusRetryStrip && message.run_id ? (
            <div className={`ai-message-status-strip tone-${statusStripTone}`} role="status">
              <span className="ai-message-status-copy">
                {statusStripTone === 'failed' ? (
                  <svg className="ai-message-status-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <circle cx="12" cy="12" r="9" />
                    <path d="M12 8v4.5" />
                    <path d="M12 16h.01" />
                  </svg>
                ) : (
                  <svg className="ai-message-status-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <circle cx="12" cy="12" r="9" />
                    <rect x="9" y="9" width="6" height="6" rx="1" />
                  </svg>
                )}
                <span>{statusStripLabel}</span>
              </span>
              <button
                type="button"
                className={`ai-message-retry-btn tone-${statusStripTone}`}
                disabled={isRetryingRun || isRetryDisabled}
                aria-busy={isRetryingRun || undefined}
                onClick={() => onRetryRun?.(message.run_id as string)}
              >
                <svg className="ai-message-retry-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M21 12a9 9 0 1 1-2.64-6.36" />
                  <polyline points="21 3 21 9 15 9" />
                </svg>
                <span>{isRetryingRun ? '正在重试…' : '重试'}</span>
              </button>
            </div>
          ) : null}
          {showFooter && (showActions || messageTime) && (
            <div className={`ai-message-footer${showActions ? ' has-actions' : ''}`}>
              {showActions && (
                <div className="ai-message-actions-bar">
                  <button
                    className={`ai-message-action-btn ${messageCopied ? 'copied' : ''}`}
                    title={messageCopied ? '已复制' : '复制回复'}
                    aria-label={messageCopied ? '已复制回复' : '复制回复'}
                    type="button"
                    onClick={copyMessageText}
                  >
                    {messageCopied ? (
                      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"></polyline></svg>
                    ) : (
                      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>
                    )}
                  </button>
                  {canOpenRunDebug && message.run_id ? (
                    <button
                      className="ai-message-action-btn ai-message-debug-btn"
                      title="查看处理过程"
                      aria-label="查看调试信息"
                      type="button"
                      onClick={() => onOpenRunDebug?.(message.run_id as string)}
                    >
                      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                        <circle cx="12" cy="12" r="9" />
                        <path d="M12 7v5l3 2" />
                      </svg>
                    </button>
                  ) : null}
                </div>
              )}
              {isUser && messageTime ? (
                <span className="ai-message-time">{messageTime}</span>
              ) : null}
            </div>
          )}
        </div>
      </div>
    </article>
  );
});
