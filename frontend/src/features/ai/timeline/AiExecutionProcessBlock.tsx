import { memo, Suspense, useEffect, useId, useRef, useState } from 'react';
import type { AiPlanProgress, AiPlanProgressStep, AiRunEvent } from '../../../api/types';
import { formatReasoningDuration } from './AiReasoningBlock';
import { LazyAiMarkdownMessage } from '../entries';
import { extractRunActivitySkillName, isDraftRunActivityEvent } from '../workspace/aiWorkspaceHelpers';

export type AiProcessActivityKind = 'skill' | 'tool' | 'draft';

export type ProcessStepFailureRecovery = 'none' | 'retried' | 'skipped';

export type AiProcessStep =
  | {
      kind: 'reasoning';
      key: string;
      partId: string;
      text: string;
      status?: string | null;
      durationMs?: number | null;
    }
  | {
      kind: 'narration';
      key: string;
      partId: string;
      text: string;
    }
  | {
      kind: 'activity';
      key: string;
      event: AiRunEvent;
      activityKind: AiProcessActivityKind;
      label: string;
      retriedSucceeded?: boolean;
    };

export function classifyProcessStepFailureRecovery(
  steps: AiProcessStep[],
  stepIndex: number,
  messageStatus?: string | null,
): ProcessStepFailureRecovery {
  const step = steps[stepIndex];
  if (!step || step.kind !== 'activity' || step.event.status !== 'failed') {
    return 'none';
  }
  if ((messageStatus ?? '').toLowerCase() === 'failed') {
    return 'none';
  }
  if (step.retriedSucceeded) {
    return 'retried';
  }
  const failedCode = step.event.internal_code?.trim() || '';
  let hasLaterCompletedWork = false;
  for (let index = stepIndex + 1; index < steps.length; index += 1) {
    const later = steps[index];
    if (later.kind !== 'activity' || later.event.status !== 'completed') {
      continue;
    }
    if (failedCode && later.event.internal_code?.trim() === failedCode) {
      return 'retried';
    }
    if (later.activityKind !== 'skill') {
      hasLaterCompletedWork = true;
    }
  }
  return hasLaterCompletedWork ? 'skipped' : 'none';
}

export function isActiveRunEventStatus(status: AiRunEvent['status']): boolean {
  return status === 'pending' || status === 'running';
}

export function isSteerRunActivityEvent(event: AiRunEvent): boolean {
  return event.type === 'steer' || event.internal_code === 'run.steer_consumed';
}

export function isCancelledRunActivityEvent(event: AiRunEvent): boolean {
  return event.status === 'cancelled' || event.type === 'cancel';
}

export function isRedundantPlanUpdateActivity(event: AiRunEvent, hasPlanProgressPart: boolean): boolean {
  if (!hasPlanProgressPart) return false;
  return event.internal_code === 'plan.update' && event.status !== 'failed';
}

export function planStepStatusLabel(status: AiPlanProgressStep['status'], isRunActive: boolean): string {
  if (status === 'completed') return '已完成';
  if (status === 'in_progress') return isRunActive ? '进行中' : '未完成';
  if (status === 'skipped') return '已跳过';
  return '待执行';
}

export function effectivePlanStepStatus(
  status: AiPlanProgressStep['status'],
  isRunActive: boolean,
): AiPlanProgressStep['status'] {
  if (!isRunActive && status === 'in_progress') {
    return 'pending';
  }
  return status;
}

export function formatPlanProgressBadge(
  plan: AiPlanProgress,
  isRunActive: boolean,
): { label: string; tone: 'active' | 'done' | 'muted' } {
  const steps = Array.isArray(plan.steps) ? plan.steps : [];
  const total = plan.totalCount > 0 ? plan.totalCount : steps.length;
  const completed = Math.min(total, Math.max(0, plan.completedCount));
  if (isRunActive) {
    return { label: `已完成 ${completed}/${total}`, tone: 'active' };
  }
  const allSettled = steps.length > 0 && (
    completed >= total
    || steps.every((step) => step.status === 'completed' || step.status === 'skipped')
  );
  if (allSettled) {
    return { label: `已完成 ${completed}/${total}`, tone: 'done' };
  }
  if (completed === 0) {
    return { label: `规划 ${total} 项`, tone: 'muted' };
  }
  return { label: `进度 ${completed}/${total}`, tone: 'muted' };
}

export function runActivityKind(event: AiRunEvent): AiProcessActivityKind {
  if (event.type === 'skill') return 'skill';
  return isDraftRunActivityEvent(event) ? 'draft' : 'tool';
}

function runActivitySkillLabel(event: AiRunEvent): string {
  const skillName = extractRunActivitySkillName(event);
  return event.status === 'completed' ? `已完成：${skillName}` : `正在处理：${skillName}`;
}

function runActivityScriptLabel(event: AiRunEvent): string {
  if (event.status === 'failed') return '自动处理失败';
  if (event.status === 'completed') return '自动处理已完成';
  return '正在自动处理';
}

function normalizeToolMessage(message: string): string {
  return message.replace(/执行完成$/, '').trim();
}

function runActivityToolLabel(event: AiRunEvent): string {
  if (event.type === 'script') return runActivityScriptLabel(event);
  if (event.status === 'waiting') return `等你补充：${event.user_message}`;
  if (event.status === 'failed') return `处理失败：${event.user_message}`;
  const rawMessage = normalizeToolMessage(event.user_message);
  if (isDraftRunActivityEvent(event)) {
    if (event.status === 'completed' && rawMessage.startsWith('已')) return rawMessage;
    if (event.status !== 'completed' && rawMessage.startsWith('正在')) return rawMessage;
    const message = rawMessage.startsWith('生成「') ? rawMessage : `生成「${rawMessage}」`;
    return event.status === 'completed' ? `已${message}` : `正在${message}`;
  }
  const normalized = rawMessage.replace(/^处理：/, '').trim();
  if (event.status === 'completed') {
    return normalized.startsWith('已') ? normalized : `已完成：${normalized}`;
  }
  return normalized.startsWith('正在') ? normalized : `正在处理：${normalized}`;
}

export function runActivityEventLabel(event: AiRunEvent): string {
  if (event.status === 'cancelled') return event.user_message.trim() || '已取消这次任务';
  if (event.type === 'skill') return runActivitySkillLabel(event);
  return runActivityToolLabel(event);
}

function ProcessStepIcon({
  step,
  isActive,
  isInterrupted,
  isCompleted,
}: {
  step: AiProcessStep;
  isActive: boolean;
  isInterrupted?: boolean;
  isCompleted?: boolean;
}) {
  if (step.kind === 'reasoning') {
    if (isActive) {
      return <span className="ai-process-dot" aria-hidden="true" />;
    }
    if (isInterrupted) {
      return (
        <svg className="ai-process-step-icon icon-interrupted" viewBox="0 0 24 24" aria-hidden="true">
          <circle cx="12" cy="12" r="9" />
          <rect x="9" y="9" width="6" height="6" rx="1" />
        </svg>
      );
    }
    return (
      <svg className="ai-process-step-icon icon-reasoning" viewBox="0 0 24 24" aria-hidden="true">
        <path d="M9 18h6" />
        <path d="M10 22h4" />
        <path d="M12 2a7 7 0 0 0-4 12.7c.6.4 1 1.1 1 1.8V17h6v-.5c0-.7.4-1.4 1-1.8A7 7 0 0 0 12 2Z" />
      </svg>
    );
  }

  if (step.kind === 'narration') {
    return (
      <svg className="ai-process-step-icon icon-narration" viewBox="0 0 24 24" aria-hidden="true">
        <path d="M21 15a2 2 0 0 1-2 2H8l-5 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2Z" />
      </svg>
    );
  }

  if (step.activityKind === 'skill') {
    return (
      <svg className="ai-process-step-icon icon-skill" viewBox="0 0 24 24" aria-hidden="true">
        <rect x="4.75" y="4.75" width="6.5" height="6.5" rx="1.8" />
        <rect x="12.75" y="4.75" width="6.5" height="6.5" rx="1.8" />
        <rect x="4.75" y="12.75" width="6.5" height="6.5" rx="1.8" />
        <path d="M14.3 16h3.4" />
        <path d="M16 14.3v3.4" />
      </svg>
    );
  }

  if (step.event.status === 'failed') {
    return (
      <svg className="ai-process-step-icon icon-failed" viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="12" cy="12" r="9" />
        <path d="M12 8v4.5" />
        <path d="M12 16h.01" />
      </svg>
    );
  }

  if (step.activityKind === 'draft') {
    return (
      <svg className="ai-process-step-icon icon-draft" viewBox="0 0 24 24" aria-hidden="true">
        <rect x="5" y="3.75" width="14" height="16.5" rx="3" />
        <path d="M8.25 8.25h7.5" />
        <path d="M8.25 12h7.5" />
        <path d="M8.25 15.75h4.75" />
      </svg>
    );
  }

  if (isInterrupted) {
    return (
      <svg className="ai-process-step-icon icon-interrupted" viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="12" cy="12" r="9" />
        <rect x="9" y="9" width="6" height="6" rx="1" />
      </svg>
    );
  }

  if (isCompleted || step.event.status === 'completed') {
    return (
      <svg className="ai-process-step-icon icon-completed" viewBox="0 0 24 24" aria-hidden="true">
        <polyline points="20 6 9 17 4 12" />
      </svg>
    );
  }

  if (step.event.status === 'waiting') {
    return (
      <svg className="ai-process-step-icon icon-waiting" viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="12" cy="12" r="9" />
        <path d="M12 7.5v4.75l3 1.75" />
      </svg>
    );
  }

  return (
    <svg className="ai-process-step-icon icon-tool" viewBox="0 0 24 24" aria-hidden="true">
      <path
        fillRule="evenodd"
        clipRule="evenodd"
        d="M15.9 2.9a5.15 5.15 0 0 0-5.1 6.05l-7.25 7.25a3.05 3.05 0 0 0 4.25 4.25l7.25-7.25A5.15 5.15 0 0 0 21.1 7.1l-3.35 3.35-4.2-4.2L16.9 2.9h-1Zm-9.75 16.3a1.35 1.35 0 1 0 0-2.7 1.35 1.35 0 0 0 0 2.7Z"
      />
    </svg>
  );
}

function ProcessSummaryLeadIcon({
  hasActiveStep,
  hasFailedStep,
  hasWaitingStep,
  hasInterruptedStep,
}: {
  hasActiveStep: boolean;
  hasFailedStep: boolean;
  hasWaitingStep: boolean;
  hasInterruptedStep: boolean;
}) {
  if (hasActiveStep) {
    return <span className="ai-process-dot" aria-hidden="true" />;
  }
  if (hasFailedStep) {
    return (
      <svg className="ai-process-summary-icon is-failed" viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="12" cy="12" r="9" />
        <path d="M12 8v4.5" />
        <path d="M12 16h.01" />
      </svg>
    );
  }
  if (hasWaitingStep) {
    return (
      <svg className="ai-process-summary-icon is-waiting" viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="12" cy="12" r="9" />
        <path d="M12 7.5v4.75l3 1.75" />
      </svg>
    );
  }
  if (hasInterruptedStep) {
    return (
      <svg className="ai-process-summary-icon is-interrupted" viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="12" cy="12" r="9" />
        <rect x="9" y="9" width="6" height="6" rx="1" />
      </svg>
    );
  }
  return (
    <svg className="ai-process-summary-icon is-completed" viewBox="0 0 24 24" aria-hidden="true">
      <polyline points="20 6 9 17 4 12" />
    </svg>
  );
}

export function resolveActiveReasoningLabel({
  steps,
  plan,
}: {
  steps: AiProcessStep[];
  plan?: AiPlanProgress | null;
}): string {
  const activePlanStep = plan?.steps?.find((item) => item.status === 'in_progress' && item.label.trim());
  if (activePlanStep) {
    return `正在推进：${activePlanStep.label.trim()}`;
  }
  const activitySteps = steps.filter(
    (step): step is Extract<AiProcessStep, { kind: 'activity' }> => step.kind === 'activity',
  );
  const completedNonSkillCount = activitySteps.filter(
    (step) => step.activityKind !== 'skill' && step.event.status === 'completed',
  ).length;
  let latestSkillName = '';
  for (let index = activitySteps.length - 1; index >= 0; index -= 1) {
    if (activitySteps[index].activityKind === 'skill') {
      const candidate = extractRunActivitySkillName(activitySteps[index].event);
      if (candidate) {
        latestSkillName = candidate;
        break;
      }
    }
  }
  if (latestSkillName) {
    if (completedNonSkillCount > 0) {
      return latestSkillName.endsWith('整理')
        ? `正在结合已查信息推进${latestSkillName}…`
        : `正在结合已查信息整理${latestSkillName}…`;
    }
    return `正在处理${latestSkillName}…`;
  }
  if (completedNonSkillCount > 0) {
    return '正在结合已查信息分析…';
  }
  return '正在思考…';
}

function computeTotalReasoningDurationMs(steps: AiProcessStep[]): number | null {
  let total = 0;
  let hasAny = false;
  for (const step of steps) {
    if (
      step.kind === 'reasoning'
      && typeof step.durationMs === 'number'
      && Number.isFinite(step.durationMs)
      && step.durationMs >= 0
    ) {
      total += step.durationMs;
      hasAny = true;
    }
  }
  return hasAny ? total : null;
}

export interface AiExecutionProcessBlockProps {
  steps: AiProcessStep[];
  plan?: AiPlanProgress | null;
  isMessageRunning: boolean;
  hasFollowingContent: boolean;
  messageStatus?: string | null;
}

export const AiExecutionProcessBlock = memo(function AiExecutionProcessBlock({
  steps,
  plan,
  isMessageRunning,
  hasFollowingContent,
  messageStatus,
}: AiExecutionProcessBlockProps) {
  const reasoningSteps = steps.filter((step): step is Extract<AiProcessStep, { kind: 'reasoning' }> => step.kind === 'reasoning');
  const activitySteps = steps.filter((step): step is Extract<AiProcessStep, { kind: 'activity' }> => step.kind === 'activity');
  const hasPlan = Boolean(plan && Array.isArray(plan.steps) && plan.steps.length > 0);
  const normalizedMessageStatus = (messageStatus ?? '').toLowerCase();
  const isMessageCancelled = !isMessageRunning && normalizedMessageStatus === 'cancelled';
  const isMessageInterrupted = !isMessageRunning && (normalizedMessageStatus === 'failed' || normalizedMessageStatus === 'cancelled');

  const isStepRunning = (step: AiProcessStep): boolean => {
    if (!isMessageRunning) return false;
    if (step.kind === 'reasoning') return step.status !== 'done';
    if (step.kind === 'narration') return false;
    return isActiveRunEventStatus(step.event.status);
  };

  const failureRecoveryByKey = new Map<string, ProcessStepFailureRecovery>();
  steps.forEach((step, index) => {
    if (step.kind === 'activity' && step.event.status === 'failed') {
      failureRecoveryByKey.set(step.key, classifyProcessStepFailureRecovery(steps, index, messageStatus));
    }
  });

  const activeSteps = steps.filter(isStepRunning);
  const failedSteps = activitySteps.filter((step) => step.event.status === 'failed');
  const unrecoveredFailedSteps = failedSteps.filter((step) => failureRecoveryByKey.get(step.key) === 'none');
  const recoveredFailedSteps = failedSteps.filter((step) => {
    const recovery = failureRecoveryByKey.get(step.key);
    return recovery === 'retried' || recovery === 'skipped';
  });
  const waitingSteps = !isMessageInterrupted
    ? activitySteps.filter((step) => step.event.status === 'waiting')
    : [];
  const interruptedSteps = !isMessageRunning
    ? activitySteps.filter(
        (step) =>
          step.activityKind !== 'skill'
          && (isActiveRunEventStatus(step.event.status) || (isMessageInterrupted && step.event.status === 'waiting')),
      )
    : [];
  const hasInterruptedReasoning = isMessageInterrupted && reasoningSteps.some((step) => step.durationMs == null);

  const hasActiveStep = activeSteps.length > 0;
  const hasFailedStep = unrecoveredFailedSteps.length > 0;
  const hasWaitingStep = waitingSteps.length > 0;
  const hasInterruptedStep = interruptedSteps.length > 0 || hasInterruptedReasoning;
  const hasAttentionStep = hasFailedStep || hasWaitingStep;
  const activeReasoningLabel = resolveActiveReasoningLabel({ steps, plan });
  const latestActiveReasoningKey = isMessageRunning
    ? [...reasoningSteps].reverse().find((step) => step.status !== 'done')?.key ?? null
    : null;
  const visibleBodySteps = steps.filter((step) => {
    if (step.kind !== 'reasoning') return true;
    if (isMessageRunning) {
      return step.key === latestActiveReasoningKey && (activitySteps.length > 0 || hasPlan);
    }
    return isMessageInterrupted && step.durationMs == null;
  });
  const canExpand = hasPlan || visibleBodySteps.length > 0;

  const isLive = hasActiveStep || (isMessageRunning && !hasFollowingContent);
  const shouldAutoExpand = canExpand && (isLive || hasAttentionStep);

  const [expanded, setExpanded] = useState<boolean>(shouldAutoExpand);
  const userToggledRef = useRef(false);
  const wasAutoExpandedRef = useRef(shouldAutoExpand);
  const contentId = useId();

  useEffect(() => {
    if (!canExpand) {
      setExpanded(false);
      wasAutoExpandedRef.current = false;
      return;
    }
    if (shouldAutoExpand && !wasAutoExpandedRef.current && !userToggledRef.current) {
      setExpanded(true);
    } else if (!shouldAutoExpand && wasAutoExpandedRef.current && !userToggledRef.current) {
      setExpanded(false);
    }
    wasAutoExpandedRef.current = shouldAutoExpand;
  }, [canExpand, shouldAutoExpand]);

  if (steps.length === 0 && !hasPlan) return null;

  const completedActivityCount = activitySteps.filter((step) => step.event.status === 'completed').length;
  const uniqueSkillNames = Array.from(
    new Set(
      activitySteps
        .filter((step) => step.activityKind === 'skill')
        .map((step) => extractRunActivitySkillName(step.event))
        .filter(Boolean),
    ),
  );

  let summaryTitle = '';
  let summaryMeta = '';
  let isSummaryMetaRecovered = false;
  if (hasActiveStep) {
    const latestActive = activeSteps[activeSteps.length - 1];
    summaryTitle = latestActive.kind === 'reasoning'
      ? activeReasoningLabel
      : latestActive.kind === 'activity'
        ? latestActive.label
        : '正在处理…';
    if (activitySteps.length > 1) {
      summaryMeta = `已完成 ${completedActivityCount}/${activitySteps.length}`;
    }
  } else if (hasFailedStep) {
    summaryTitle = unrecoveredFailedSteps[unrecoveredFailedSteps.length - 1].label;
  } else if (hasWaitingStep) {
    const nonSkillWaiting = waitingSteps.filter((step) => step.activityKind !== 'skill');
    const preferredWaiting = nonSkillWaiting.length > 0 ? nonSkillWaiting : waitingSteps;
    summaryTitle = preferredWaiting[preferredWaiting.length - 1].label;
  } else if (hasInterruptedStep) {
    const interruptedPrefix = isMessageCancelled ? '处理已取消' : '处理已中断';
    const singlePrefix = isMessageCancelled ? '已取消' : '已中断';
    if (completedActivityCount > 0 && completedActivityCount < activitySteps.length) {
      summaryTitle = `${interruptedPrefix} · 已完成 ${completedActivityCount}/${activitySteps.length} 步`;
    } else if (completedActivityCount > 0) {
      summaryTitle = `${interruptedPrefix} · 已完成 ${completedActivityCount} 步`;
    } else if (activitySteps.length === 1) {
      summaryTitle = `${singlePrefix}：${activitySteps[0].event.user_message.trim() || '处理步骤'}`;
    } else if (activitySteps.length > 1) {
      summaryTitle = `${interruptedPrefix}（共 ${activitySteps.length} 步）`;
    } else {
      summaryTitle = isMessageCancelled ? '思考已取消' : '思考已中断';
    }
  } else {
    const totalReasoningDurationMs = computeTotalReasoningDurationMs(steps);
    const hasRecoveredFailures = recoveredFailedSteps.length > 0;
    const settledActivityCount = hasRecoveredFailures ? completedActivityCount : activitySteps.length;
    if (reasoningSteps.length > 0 && settledActivityCount > 0) {
      summaryTitle = `${formatReasoningDuration(totalReasoningDurationMs)} · 完成 ${settledActivityCount} 步处理`;
    } else if (reasoningSteps.length > 0) {
      summaryTitle = formatReasoningDuration(totalReasoningDurationMs);
    } else if (!hasRecoveredFailures && activitySteps.length === 1) {
      summaryTitle = activitySteps[0].label;
    } else if (!hasRecoveredFailures && uniqueSkillNames.length === 1) {
      summaryTitle = `${uniqueSkillNames[0]} · 完成 ${settledActivityCount} 步处理`;
    } else if (settledActivityCount > 0) {
      summaryTitle = `已完成 ${settledActivityCount} 步处理`;
    } else if (plan) {
      summaryTitle = plan.title.trim() || '任务规划';
    } else {
      summaryTitle = '处理已完成';
    }
    if (hasRecoveredFailures) {
      summaryMeta = `含 ${recoveredFailedSteps.length} 步异常`;
      isSummaryMetaRecovered = true;
    }
  }

  const blockStateClass = hasActiveStep
    ? ' is-live'
    : hasFailedStep
      ? ' is-failed'
      : hasWaitingStep
        ? ' is-waiting'
        : hasInterruptedStep
          ? ' is-interrupted'
          : ' is-settled';

  const planBadge = hasPlan && plan ? formatPlanProgressBadge(plan, isMessageRunning) : null;
  const planTitle = hasPlan && plan ? (plan.title.trim() || '任务规划') : '';

  return (
    <section
      className={`ai-process-block${blockStateClass}${canExpand && expanded ? ' is-expanded' : ''}`}
      aria-label="AI 处理过程"
    >
      {canExpand ? (
        <button
          type="button"
          className="ai-process-toggle"
          aria-expanded={expanded}
          aria-controls={contentId}
          onClick={() => {
            userToggledRef.current = true;
            setExpanded((current) => !current);
          }}
        >
          <span className="ai-process-toggle-lead">
            <ProcessSummaryLeadIcon
              hasActiveStep={hasActiveStep}
              hasFailedStep={hasFailedStep}
              hasWaitingStep={hasWaitingStep}
              hasInterruptedStep={hasInterruptedStep}
            />
            <span className="ai-process-title" title={summaryTitle}>{summaryTitle}</span>
          </span>
          <span className="ai-process-toggle-tail">
            {summaryMeta ? (
              <span className={`ai-process-meta${isSummaryMetaRecovered ? ' is-recovered' : ''}`}>{summaryMeta}</span>
            ) : null}
            <span className="ai-process-chevron" aria-hidden="true">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <path d="m6 9 6 6 6-6" />
              </svg>
            </span>
          </span>
        </button>
      ) : (
        <div className="ai-process-toggle is-static" role={hasActiveStep ? 'status' : undefined}>
          <span className="ai-process-toggle-lead">
            <ProcessSummaryLeadIcon
              hasActiveStep={hasActiveStep}
              hasFailedStep={hasFailedStep}
              hasWaitingStep={hasWaitingStep}
              hasInterruptedStep={hasInterruptedStep}
            />
            <span className="ai-process-title" title={summaryTitle}>{summaryTitle}</span>
          </span>
          {summaryMeta ? (
            <span className="ai-process-toggle-tail">
              <span className={`ai-process-meta${isSummaryMetaRecovered ? ' is-recovered' : ''}`}>{summaryMeta}</span>
            </span>
          ) : null}
        </div>
      )}
      {canExpand && expanded ? (
        <div id={contentId} className="ai-process-body">
          {hasPlan && plan && planBadge ? (
            <div className="ai-process-plan" aria-label={planTitle}>
              <div className="ai-process-plan-header">
                <span className="ai-process-plan-title">{planTitle}</span>
                <span className={`ai-process-plan-badge tone-${planBadge.tone}`}>{planBadge.label}</span>
              </div>
              <ol className="ai-process-plan-list">
                {plan.steps.map((planStep) => {
                  const visualStatus = effectivePlanStepStatus(planStep.status, isMessageRunning);
                  return (
                    <li key={planStep.id} className={`ai-process-plan-step is-${visualStatus}`}>
                      <span
                        className="ai-process-plan-dot"
                        role="img"
                        aria-label={planStepStatusLabel(planStep.status, isMessageRunning)}
                      >
                        {visualStatus === 'completed' ? '✓' : visualStatus === 'in_progress' ? '•' : visualStatus === 'skipped' ? '–' : '○'}
                      </span>
                      <span className="ai-process-plan-copy">
                        <span className="ai-process-plan-label">{planStep.label}</span>
                        {planStep.detail ? <small className="ai-process-plan-detail">{planStep.detail}</small> : null}
                      </span>
                    </li>
                  );
                })}
              </ol>
            </div>
          ) : null}
          {visibleBodySteps.map((step) => {
            if (step.kind === 'reasoning') {
              const isThinking = isMessageRunning && step.status !== 'done';
              const isStepInterrupted = !isThinking && isMessageInterrupted && step.durationMs == null;
              const stepLabel = isThinking ? activeReasoningLabel : isMessageCancelled ? '思考已取消' : '思考已中断';
              return (
                <div
                  key={step.key}
                  className={`ai-process-step kind-reasoning${isThinking ? ' is-active' : isStepInterrupted ? ' status-interrupted' : ' status-completed'}`}
                  data-reasoning-part-id={step.partId}
                >
                  <div className="ai-process-step-row">
                    <ProcessStepIcon step={step} isActive={isThinking} isInterrupted={isStepInterrupted} />
                    <span className="ai-process-step-label" title={stepLabel}>
                      {stepLabel}
                    </span>
                  </div>
                </div>
              );
            }

            if (step.kind === 'narration') {
              return (
                <div
                  key={step.key}
                  className="ai-process-step kind-narration status-completed"
                  data-narration-part-id={step.partId}
                >
                  <div className="ai-process-step-row">
                    <ProcessStepIcon step={step} isActive={false} />
                    <span className="ai-process-step-label">阶段说明</span>
                  </div>
                  <div className="ai-process-narration-box">
                    <Suspense fallback={<p className="ai-process-reasoning-text">{step.text}</p>}>
                      <LazyAiMarkdownMessage text={step.text} isStreaming={false} compact />
                    </Suspense>
                  </div>
                </div>
              );
            }

            const failureRecovery = failureRecoveryByKey.get(step.key) ?? 'none';
            const isRecoveredFailure = step.event.status === 'failed' && failureRecovery !== 'none';
            const isInterruptedWaiting = isMessageInterrupted && step.event.status === 'waiting';
            const isRowInterrupted = !isMessageRunning
              && step.activityKind !== 'skill'
              && (isActiveRunEventStatus(step.event.status) || isInterruptedWaiting);
            const displayStatus = step.activityKind === 'skill'
              ? 'called'
              : isRowInterrupted
                ? 'interrupted'
                : isRecoveredFailure
                  ? 'recovered-failure'
                  : step.event.status;
            const rowLabel = isInterruptedWaiting
              ? `${isMessageCancelled ? '已取消' : '已中断'}：${step.event.user_message.trim() || '等待用户补充信息'}`
              : step.label;
            const isRowActive = isMessageRunning && step.activityKind !== 'skill' && isActiveRunEventStatus(step.event.status);
            const recoveryTagLabel = failureRecovery === 'retried'
              ? '已重试'
              : failureRecovery === 'skipped'
                ? '已跳过'
                : null;
            return (
              <div
                key={step.key}
                className={`ai-process-step kind-${step.activityKind} status-${displayStatus}${isRowActive ? ' is-active' : ''}`}
              >
                <div className={`ai-process-step-row${recoveryTagLabel ? ' has-tag' : ''}`}>
                  <ProcessStepIcon
                    step={step}
                    isActive={isRowActive}
                    isInterrupted={isRowInterrupted}
                    isCompleted={displayStatus === 'completed'}
                  />
                  <span className="ai-process-step-label" title={rowLabel}>{rowLabel}</span>
                  {recoveryTagLabel ? (
                    <span className="ai-process-step-tag">{recoveryTagLabel}</span>
                  ) : null}
                </div>
              </div>
            );
          })}
        </div>
      ) : null}
    </section>
  );
});

export const AiSteerNotice = memo(function AiSteerNotice({ event }: { event: AiRunEvent }) {
  const steerTexts = Array.isArray(event.payload?.steers)
    ? event.payload.steers
      .map((item) => (typeof item?.content === 'string' ? item.content.trim() : ''))
      .filter(Boolean)
    : [];
  const count = typeof event.payload?.count === 'number' && event.payload.count > 0
    ? event.payload.count
    : steerTexts.length;
  const heading = count > 1 ? `已采纳 ${count} 条运行中补充` : '已采纳运行中补充';
  const fallbackMessage = event.user_message.trim() || '正在按你的补充要求继续处理';

  return (
    <div className="ai-steer-notice" role="status" data-steer-event-id={event.id}>
      <span className="ai-steer-notice-icon" aria-hidden="true">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
          <polyline points="15 10 20 15 15 20" />
          <path d="M4 4v7a4 4 0 0 0 4 4h12" />
        </svg>
      </span>
      <div className="ai-steer-notice-copy">
        <span className="ai-steer-notice-title">{heading}</span>
        {steerTexts.length === 1 ? (
          <p className="ai-steer-notice-quote">「{steerTexts[0]}」</p>
        ) : steerTexts.length > 1 ? (
          <ul className="ai-steer-notice-list">
            {steerTexts.map((text, index) => (
              <li key={`${event.id}-steer-${index}`}>「{text}」</li>
            ))}
          </ul>
        ) : (
          <p className="ai-steer-notice-quote">{fallbackMessage}</p>
        )}
      </div>
    </div>
  );
});

export const AiCancelledRunNotice = memo(function AiCancelledRunNotice({ event }: { event: AiRunEvent }) {
  const text = event.user_message.trim() || '已取消这次任务';
  return (
    <div className="ai-run-cancelled-notice status-cancelled" role="status" data-cancelled-event-id={event.id}>
      <svg className="ai-run-cancelled-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <circle cx="12" cy="12" r="9" />
        <rect x="9" y="9" width="6" height="6" rx="1" />
      </svg>
      <span>{text}</span>
    </div>
  );
});
