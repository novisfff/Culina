import { createContext, lazy, memo, Suspense, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import type {
  AiInventoryCardAction,
  AiInventoryResultItem,
  AiMessage,
  AiMessageImagePartData,
  AiPlanProgress,
  AiPlanProgressStep,
  AiProductLoopPrompt,
  AiResultCard,
  AiRunEvent,
  AiTodayRecommendationItem,
  Food,
  Ingredient,
  UserSummary,
} from '../../api/types';
import type { AppNavigationTarget } from '../../app/appNavigationModel';
import {
  ModelUsageDegradationNotice,
  modelUsageFallbackCodeFromMessageMetadata,
} from '../../features/model-usage/ModelUsageDegradationNotice';
import { resolveAssetUrl } from '../../lib/assets';
import { avatarColor, initials } from '../../lib/ui';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import type { AiApprovalDecisionSubmit, AiResourceOptionLoader } from './AiApprovalPanel';
import { AiMessageImageGrid } from './AiMessageImageGrid';
import { AiReasoningBlock } from './AiReasoningBlock';
import { AiApprovalHost } from './views/AiApprovalHost';
import { AiHumanInputHost } from './views/AiHumanInputHost';
import { AiMessagePartRenderer, type NormalizedAiMessagePart } from './views/AiMessagePartRenderer';
import { loadAiApproval, loadAiHumanInput } from './entries';
import { ResultCard } from './AiResultCards';
import {
  extractRunActivitySkillName,
  isDraftRunActivityEvent,
  isPendingHumanInputPart,
  operationResultDisplayParts,
  preferredRunActivityEvent,
  runActivityCollapseKey,
} from './aiWorkspaceHelpers';

export { ApprovalPanel } from './AiApprovalPanel';
export type { AiApprovalDecisionSubmit, AiResourceOptionLoader } from './AiApprovalPanel';
export { HumanInputRequestPanel } from './AiHumanInputRequestPanel';
import type { AiHumanInputResponseSubmit } from './AiHumanInputRequestPanel';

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

const MarkdownMessage = lazy(() => import('./MarkdownMessage'));
const LazyAiApprovalEntry = lazy(loadAiApproval);
const LazyAiHumanInputEntry = lazy(loadAiHumanInput);

function resolveAiAvatarUrl(url: string | null | undefined) {
  return resolveAssetUrl(url) ?? null;
}

function formatMessageTime(value: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
}

function isActiveRunStatus(status: AiRunEvent['status']) {
  return status === 'pending' || status === 'running';
}

function extractSkillName(event: AiRunEvent | undefined) {
  return extractRunActivitySkillName(event);
}

type RunActivityEventEntry = {
  key: string;
  event: AiRunEvent;
  sequence: number;
};

const isDraftToolEvent = isDraftRunActivityEvent;

type RunActivityItem = {
  key: string;
  event: AiRunEvent;
  kind: 'skill' | 'tool' | 'draft';
  label: string;
};

function collapseRunActivityEntries(entries: RunActivityEventEntry[]) {
  const collapsedEntries: RunActivityEventEntry[] = [];
  const indexByCollapseKey = new Map<string, number>();
  entries.forEach((entry) => {
    const collapseKey = runActivityCollapseKey(entry.event);
    if (!collapseKey) {
      collapsedEntries.push(entry);
      return;
    }
    const existingIndex = indexByCollapseKey.get(collapseKey);
    if (existingIndex === undefined) {
      indexByCollapseKey.set(collapseKey, collapsedEntries.length);
      collapsedEntries.push(entry);
      return;
    }
    collapsedEntries[existingIndex] = {
      ...collapsedEntries[existingIndex],
      event: preferredRunActivityEvent(collapsedEntries[existingIndex].event, entry.event),
    };
  });
  return collapsedEntries.map((entry, index) => ({ ...entry, sequence: index + 1 }));
}

function runActivitySkillLabel(event: AiRunEvent) {
  const skillName = extractSkillName(event);
  return event.status === 'completed' ? `已完成：${skillName}` : `正在处理：${skillName}`;
}

function runActivityScriptLabel(event: AiRunEvent) {
  if (event.status === 'failed') return '自动处理失败';
  if (event.status === 'completed') return '自动处理已完成';
  return '正在自动处理';
}

function normalizeToolMessage(message: string) {
  return message.replace(/执行完成$/, '').trim();
}

function runActivityToolLabel(event: AiRunEvent) {
  if (event.type === 'script') return runActivityScriptLabel(event);
  if (event.status === 'waiting') return `等你补充：${event.user_message}`;
  if (event.status === 'failed') return `处理失败：${event.user_message}`;
  if (isDraftToolEvent(event)) {
    const message = event.user_message.startsWith('生成「') ? event.user_message : `生成「${event.user_message}」`;
    return event.status === 'completed' ? `已${message}` : `正在${message}`;
  }
  const message = normalizeToolMessage(event.user_message);
  const normalized = message.replace(/^处理：/, '').trim();
  return event.status === 'completed' ? `已完成：${normalized}` : `正在处理：${normalized}`;
}

function runActivityKind(event: AiRunEvent): RunActivityItem['kind'] {
  if (event.type === 'skill') return 'skill';
  return isDraftToolEvent(event) ? 'draft' : 'tool';
}

function runActivityEventLabel(event: AiRunEvent) {
  if (event.status === 'cancelled') return event.user_message.trim() || '已取消这次任务';
  if (event.type === 'skill') return runActivitySkillLabel(event);
  return runActivityToolLabel(event);
}

const UNFINISHED_ASSISTANT_MESSAGE_STATUSES = new Set(['pending', 'running', 'waiting_approval', 'waiting_input']);

function isPendingApprovalPart(part: AiMessage['parts'][number]) {
  if (part.type !== 'approval_request' || !part.approval) return false;
  const status = part.approval.status.toLowerCase();
  return status === 'pending' || status === 'pending_retry';
}

function isUnfinishedAssistantMessage(message: AiMessage) {
  if (message.role !== 'assistant') return false;
  const status = message.status.toLowerCase();
  return UNFINISHED_ASSISTANT_MESSAGE_STATUSES.has(status)
    || message.parts.some((part) => isPendingApprovalPart(part) || isPendingHumanInputPart(part));
}

function hasActiveRunActivityPart(message: AiMessage) {
  return message.parts.some((part) => (
    part.type === 'run_activity' && part.activity ? isActiveRunStatus(part.activity.status) : false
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

function ToolEventIcon({ event }: { event: AiRunEvent }) {
  if (isDraftToolEvent(event)) {
    return (
      <svg className="ai-run-activity-icon ai-run-tool-icon icon-form" viewBox="0 0 24 24" aria-hidden="true">
        <rect x="5" y="3.75" width="14" height="16.5" rx="3" />
        <path d="M8.25 8.25h7.5" />
        <path d="M8.25 12h7.5" />
        <path d="M8.25 15.75h4.75" />
      </svg>
    );
  }
  return (
    <svg className="ai-run-activity-icon ai-run-tool-icon icon-tool" viewBox="0 0 24 24" aria-hidden="true">
      <path
        fillRule="evenodd"
        clipRule="evenodd"
        d="M15.9 2.9a5.15 5.15 0 0 0-5.1 6.05l-7.25 7.25a3.05 3.05 0 0 0 4.25 4.25l7.25-7.25A5.15 5.15 0 0 0 21.1 7.1l-3.35 3.35-4.2-4.2L16.9 2.9h-1Zm-9.75 16.3a1.35 1.35 0 1 0 0-2.7 1.35 1.35 0 0 0 0 2.7Z"
      />
    </svg>
  );
}

function SkillEventIcon() {
  return (
    <svg className="ai-run-activity-icon ai-run-skill-icon" viewBox="0 0 24 24" aria-hidden="true">
      <rect x="4.75" y="4.75" width="6.5" height="6.5" rx="1.8" />
      <rect x="12.75" y="4.75" width="6.5" height="6.5" rx="1.8" />
      <rect x="4.75" y="12.75" width="6.5" height="6.5" rx="1.8" />
      <path d="M14.3 16h3.4" />
      <path d="M16 14.3v3.4" />
    </svg>
  );
}

function RunActivityInline({
  entries,
  isLive,
  includeCompletedSkill = false,
}: {
  entries?: RunActivityEventEntry[];
  isLive: boolean;
  includeCompletedSkill?: boolean;
}) {
  const activityEntries = collapseRunActivityEntries(entries ?? []);
  const skillEntries = activityEntries.filter(({ event }) => event.type === 'skill');
  const displayedSkillEntry = includeCompletedSkill
    ? undefined
    : [...skillEntries].reverse().find(({ event }) => event.status !== 'completed');
  const visibleActivityItems: RunActivityItem[] = activityEntries
    .filter(({ event, key }) => (
      event.type !== 'skill'
      || includeCompletedSkill
      || (displayedSkillEntry?.key === key && event.status !== 'completed')
    ))
    .map(({ event, key }) => ({
      key,
      event,
      kind: runActivityKind(event),
      label: runActivityEventLabel(event),
    }));
  if (visibleActivityItems.length === 0) return null;
  const newestKey = isLive ? visibleActivityItems[visibleActivityItems.length - 1]?.key : null;

  return (
    <section className="ai-run-activity" aria-label="AI 处理过程">
      <div className="ai-run-activity-summary">
        {visibleActivityItems.map((item) => {
          const movementClass = item.key === newestKey ? ' is-newest' : '';
          const displayStatus = item.kind === 'skill' ? 'called' : item.event.status;
          const isActive = item.kind !== 'skill' && isActiveRunStatus(item.event.status);
          return (
            <div
              key={item.key}
              className={`ai-run-activity-row kind-${item.kind} status-${displayStatus}${isActive ? ' is-active' : ''}${movementClass}`}
            >
              {item.kind === 'skill' ? <SkillEventIcon /> : <ToolEventIcon event={item.event} />}
              <span title={item.label}>{item.label}</span>
            </div>
          );
        })}
      </div>
    </section>
  );
}

type MessageTimelineItem =
  | { key: string; type: 'activity_group'; entries: RunActivityEventEntry[] }
  | { key: string; type: 'image_group'; images: AiMessageImagePartData[] }
  | { key: string; type: 'reasoning'; partId: string; text: string; status?: string | null; durationMs?: number | null }
  | { key: string; type: 'text'; text: string }
  | { key: string; type: 'part'; part: AiMessage['parts'][number] };

function createMessageTimelineItems(parts: AiMessage['parts']): MessageTimelineItem[] {
  // Message parts are already the materialized canonical timeline. Render
  // them in exactly that order. In particular, never infer an anchor for
  // approval/result cards from status or timestamps, and never inject run
  // events from a second source into the user-visible message stream.
  const activityStateByCollapseKey = new Map<string, { event: AiRunEvent; partIndex: number }>();
  parts.forEach((part, partIndex) => {
    if (part.type !== 'run_activity' || !part.activity) return;
    const collapseKey = runActivityCollapseKey(part.activity);
    if (!collapseKey) return;
    const existing = activityStateByCollapseKey.get(collapseKey);
    activityStateByCollapseKey.set(collapseKey, {
      event: existing ? preferredRunActivityEvent(existing.event, part.activity) : part.activity,
      partIndex,
    });
  });

  const durableItems: MessageTimelineItem[] = [];
  parts.forEach((part, partIndex) => {
    if (part.type === 'run_activity' && part.activity) {
      const collapseKey = runActivityCollapseKey(part.activity);
      const activityState = collapseKey ? activityStateByCollapseKey.get(collapseKey) : undefined;
      if (activityState && activityState.partIndex !== partIndex) return;
      const activity = activityState?.event ?? part.activity;
      const entry: RunActivityEventEntry = {
        key: part.activity.id || part.id || `activity-${partIndex}`,
        event: activity,
        sequence: partIndex + 1,
      };
      const previous = durableItems[durableItems.length - 1];
      if (previous?.type === 'activity_group') {
        previous.entries.push(entry);
      } else {
        durableItems.push({
          key: `activity-group:${part.id || partIndex}`,
          type: 'activity_group',
          entries: [entry],
        });
      }
      return;
    }
    if (part.type === 'reasoning') {
      const trimmed = (part.text ?? '').trim();
      if (!trimmed) return;
      durableItems.push({
        key: `reasoning:${part.id || partIndex}`,
        type: 'reasoning',
        partId: part.id || `reasoning-${partIndex}`,
        text: trimmed,
        status: part.status,
        durationMs: part.duration_ms,
      });
      return;
    }
    if (part.type === 'text') {
      const trimmed = (part.text ?? '').trim();
      if (!trimmed) return;
      durableItems.push({
        key: `text:${part.id || partIndex}`,
        type: 'text',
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
  return durableItems;
}

function planStepStatusLabel(status: AiPlanProgressStep['status']) {
  if (status === 'completed') return '已完成';
  if (status === 'in_progress') return '进行中';
  if (status === 'skipped') return '已跳过';
  return '待执行';
}

function PlanProgressCard({ plan, isRunActive = false }: { plan: AiPlanProgress; isRunActive?: boolean }) {
  const steps = Array.isArray(plan.steps) ? plan.steps : [];
  const total = plan.totalCount > 0 ? plan.totalCount : steps.length;
  const completed = Math.min(total, Math.max(0, plan.completedCount));
  const isAllSettled = steps.length > 0 && !isRunActive && steps.every((step) => step.status === 'completed' || step.status === 'skipped');
  const [isExpanded, setIsExpanded] = useState(!isAllSettled);

  useEffect(() => {
    if (isRunActive) {
      setIsExpanded(true);
    } else if (isAllSettled) {
      setIsExpanded(false);
    }
  }, [isAllSettled, isRunActive]);

  if (steps.length === 0) return null;
  const heading = plan.title.trim() || '任务进度';

  return (
    <section className={`ai-plan-progress${isExpanded ? ' is-expanded' : ' is-collapsed'}`} aria-label={heading}>
      <button
        type="button"
        className="ai-plan-progress-header ai-plan-progress-toggle"
        aria-expanded={isExpanded}
        onClick={() => setIsExpanded((current) => !current)}
      >
        <strong className="ai-plan-progress-title">{heading}</strong>
        <span className="ai-plan-progress-header-meta">
          <span className="ai-plan-progress-count">已完成 {completed}/{total}</span>
          <span className="ai-plan-progress-chevron" aria-hidden="true">{isExpanded ? '收起' : '展开'}</span>
        </span>
      </button>
      {isExpanded ? (
        <ol className="ai-plan-progress-list">
          {steps.map((step) => (
            <li key={step.id} className={`ai-plan-progress-step is-${step.status}`}>
              <span className="ai-plan-progress-dot" role="img" aria-label={planStepStatusLabel(step.status)}>
                {step.status === 'completed' ? '✓' : step.status === 'in_progress' ? '•' : step.status === 'skipped' ? '–' : '○'}
              </span>
              <span className="ai-plan-progress-step-copy">
                <span className="ai-plan-progress-step-label">{step.label}</span>
                {step.detail ? <small className="ai-plan-progress-step-detail">{step.detail}</small> : null}
              </span>
            </li>
          ))}
        </ol>
      ) : null}
    </section>
  );
}

export type { AiHumanInputResponseSubmit };
export const MessageBubble = memo(function MessageBubble({
  message,
  user,
  foods = [],
  ingredients = [],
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
  onOpenRunDebug,
  onNavigate,
  onResultCard,
}: {
  message: AiMessage;
  user: UserSummary | null;
  foods?: Food[];
  ingredients?: Ingredient[];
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
  const displayParts = operationResultDisplayParts(message.parts);
  const hasRenderableParts = displayParts.some((part) => {
    if (part.type === 'text' || part.type === 'reasoning') return Boolean(part.text?.trim());
    if (part.type === 'run_activity') return Boolean(part.activity);
    if (part.type === 'plan_progress') return Boolean(part.plan?.steps?.length);
    if (part.type === 'image') return Boolean(part.image);
    if (part.type === 'error_recovery') return Boolean(part.card || part.text?.trim());
    return Boolean(part.card || part.approval || part.draft || part.request);
  });
  const isAssistantRunning = !isUser && (isUnfinishedAssistantMessage(message) || isAssistantResponseActive);
  const hasLiveReasoningPart = isAssistantRunning && displayParts.some(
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
  const firstPendingApprovalId = displayParts.find((part) => part.approval?.status === 'pending')?.approval?.id ?? null;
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
    const textContent = displayParts
      .filter((part) => part.type === 'text')
      .map((part) => part.text ?? '')
      .join('\n\n') || message.content || '';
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

  return (
    <article className={`ai-message ai-message-${message.role}`}>
      <div className={isUser ? 'ai-message-avatar ai-message-avatar-user' : 'ai-message-avatar ai-message-avatar-assistant'} aria-hidden="true">
        {isUser ? (
          userAvatarUrl ? (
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
          )
        ) : (
          <img
            className="ai-bot-avatar-image"
            src="/assets/chatbot.webp"
            alt=""
          />
        )}
      </div>
      <div className="ai-message-content">
        <div className="ai-message-role">{isUser ? userName : 'AI 厨房助手'}</div>
        <div className="ai-message-body">
          {fallbackCode ? <ModelUsageDegradationNotice capability="llm" code={fallbackCode} /> : null}
          {timelineItems.map((item) => {
            if (item.type === 'activity_group') {
              return <RunActivityInline key={item.key} entries={item.entries} isLive={isUnfinishedAssistantMessage(message)} includeCompletedSkill />;
            }
            if (item.type === 'image_group') {
              return (
                <div key={item.key} className="ai-message-part ai-message-image-part">
                  <AiMessageImageGrid images={item.images} />
                </div>
              );
            }
            if (item.type === 'reasoning') {
              return (
                <AiReasoningBlock
                  key={item.key}
                  partId={item.partId}
                  text={item.text}
                  status={item.status}
                  durationMs={item.durationMs}
                  isMessageRunning={isAssistantRunning}
                />
              );
            }
            if (item.type === 'text') {
              return (
                <div key={item.key} className="ai-message-text-block">
                  <Suspense fallback={<p>{item.text}</p>}>
                    <MarkdownMessage text={item.text} />
                  </Suspense>
                </div>
              );
            }
            const { part } = item;
            if (part.type === 'plan_progress' && part.plan) {
              return (
                <div key={item.key} className="ai-message-part ai-plan-progress-part">
                  <PlanProgressCard plan={part.plan} isRunActive={isUnfinishedAssistantMessage(message) || isAssistantResponseActive} />
                </div>
              );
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
                    ? '确认功能暂时不可用，请稍后再试。'
                  : !isLatestAssistant && isPendingApproval
                    ? '请先处理最新的待确认草稿。'
                    : undefined;
              return (
                <AiApprovalHost key={item.key} open busy={isSubmittingThisApproval}>
                  <Suspense fallback={<div className="subtle" role="status">正在加载待确认内容…</div>}>
                    <LazyAiApprovalEntry
                      approval={part.approval}
                      foods={foods}
                      ingredients={ingredients}
                      resourceOptionLoader={resourceOptionLoader}
                      onDecision={onApprovalDecision}
                      isLatest={isLatestAssistant}
                      canSubmit={canSubmitApproval || !isPendingApproval}
                      submitDisabledReason={submitDisabledReason}
                    />
                  </Suspense>
                </AiApprovalHost>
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
                      title="查看调试信息"
                      aria-label="查看调试信息"
                      type="button"
                      onClick={() => onOpenRunDebug?.(message.run_id as string)}
                    >
                      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"></rect><path d="m8 10 3 2.5L8 15"></path><path d="M13 15h4"></path></svg>
                    </button>
                  ) : null}
                </div>
              )}
              {messageTime && (
                <span className="ai-message-time">
                  {messageTime}
                  {isUser && <span className="ai-message-sent-mark" aria-label="已发送">✓✓</span>}
                </span>
              )}
            </div>
          )}
        </div>
      </div>
    </article>
  );
});
