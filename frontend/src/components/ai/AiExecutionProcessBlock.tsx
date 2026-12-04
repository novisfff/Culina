import { memo, useEffect, useId, useRef, useState } from 'react';
import type { AiRunEvent } from '../../api/types';
import { extractRunActivitySkillName, isDraftRunActivityEvent } from './aiWorkspaceHelpers';

export type AiProcessActivityKind = 'skill' | 'tool' | 'draft';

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
      kind: 'activity';
      key: string;
      event: AiRunEvent;
      activityKind: AiProcessActivityKind;
      label: string;
    };

export function isActiveRunEventStatus(status: AiRunEvent['status']): boolean {
  return status === 'pending' || status === 'running';
}

export function isSteerRunActivityEvent(event: AiRunEvent): boolean {
  return event.type === 'steer' || event.internal_code === 'run.steer_consumed';
}

export function isCancelledRunActivityEvent(event: AiRunEvent): boolean {
  return event.status === 'cancelled' || event.type === 'cancel';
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
  if (isDraftRunActivityEvent(event)) {
    const message = event.user_message.startsWith('生成「') ? event.user_message : `生成「${event.user_message}」`;
    return event.status === 'completed' ? `已${message}` : `正在${message}`;
  }
  const message = normalizeToolMessage(event.user_message);
  const normalized = message.replace(/^处理：/, '').trim();
  return event.status === 'completed' ? `已完成：${normalized}` : `正在处理：${normalized}`;
}

export function runActivityEventLabel(event: AiRunEvent): string {
  if (event.status === 'cancelled') return event.user_message.trim() || '已取消这次任务';
  if (event.type === 'skill') return runActivitySkillLabel(event);
  return runActivityToolLabel(event);
}

function formatReasoningDuration(durationMs?: number | null): string {
  if (typeof durationMs !== 'number' || !Number.isFinite(durationMs) || durationMs < 0) {
    return '思考过程';
  }
  if (durationMs < 1000) {
    return '已思考不到 1 秒';
  }
  const seconds = durationMs / 1000;
  return `已思考 ${seconds >= 10 ? Math.round(seconds) : seconds.toFixed(1)} 秒`;
}

function ProcessStepIcon({ step, isActive }: { step: AiProcessStep; isActive: boolean }) {
  if (step.kind === 'reasoning') {
    if (isActive) {
      return <span className="ai-process-dot" aria-hidden="true" />;
    }
    return (
      <svg className="ai-process-step-icon icon-reasoning" viewBox="0 0 24 24" aria-hidden="true">
        <path d="M9 18h6" />
        <path d="M10 22h4" />
        <path d="M12 2a7 7 0 0 0-4 12.7c.6.4 1 1.1 1 1.8V17h6v-.5c0-.7.4-1.4 1-1.8A7 7 0 0 0 12 2Z" />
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

  if (step.event.status === 'failed') {
    return (
      <svg className="ai-process-step-icon icon-failed" viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="12" cy="12" r="9" />
        <path d="M12 8v4.5" />
        <path d="M12 16h.01" />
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

  if (step.event.status === 'completed') {
    return (
      <svg className="ai-process-step-icon icon-completed" viewBox="0 0 24 24" aria-hidden="true">
        <polyline points="20 6 9 17 4 12" />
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
  isMessageRunning: boolean;
  hasFollowingContent: boolean;
}

export const AiExecutionProcessBlock = memo(function AiExecutionProcessBlock({
  steps,
  isMessageRunning,
  hasFollowingContent,
}: AiExecutionProcessBlockProps) {
  const reasoningSteps = steps.filter((step): step is Extract<AiProcessStep, { kind: 'reasoning' }> => step.kind === 'reasoning');
  const activitySteps = steps.filter((step): step is Extract<AiProcessStep, { kind: 'activity' }> => step.kind === 'activity');

  const isStepRunning = (step: AiProcessStep): boolean => {
    if (!isMessageRunning) return false;
    if (step.kind === 'reasoning') return step.status !== 'done';
    return isActiveRunEventStatus(step.event.status);
  };

  const activeSteps = steps.filter(isStepRunning);
  const failedSteps = activitySteps.filter((step) => step.event.status === 'failed');
  const waitingSteps = activitySteps.filter((step) => step.event.status === 'waiting');
  const interruptedSteps = !isMessageRunning
    ? activitySteps.filter((step) => step.activityKind !== 'skill' && isActiveRunEventStatus(step.event.status))
    : [];

  const hasActiveStep = activeSteps.length > 0;
  const hasFailedStep = failedSteps.length > 0;
  const hasWaitingStep = waitingSteps.length > 0;
  const hasInterruptedStep = interruptedSteps.length > 0;
  const hasAttentionStep = hasFailedStep || hasWaitingStep;
  const isLive = hasActiveStep || (isMessageRunning && !hasFollowingContent);
  const shouldAutoExpand = isLive || hasAttentionStep;

  const [expanded, setExpanded] = useState<boolean>(shouldAutoExpand);
  const userToggledRef = useRef(false);
  const wasAutoExpandedRef = useRef(shouldAutoExpand);
  const liveReasoningBodyRef = useRef<HTMLDivElement | null>(null);
  const contentId = useId();

  useEffect(() => {
    if (shouldAutoExpand && !wasAutoExpandedRef.current && !userToggledRef.current) {
      setExpanded(true);
    } else if (!shouldAutoExpand && wasAutoExpandedRef.current && !userToggledRef.current) {
      setExpanded(false);
    }
    wasAutoExpandedRef.current = shouldAutoExpand;
  }, [shouldAutoExpand]);

  const liveReasoningText = isMessageRunning
    ? reasoningSteps.find((step) => step.status !== 'done')?.text ?? ''
    : '';

  useEffect(() => {
    if (!expanded || !liveReasoningText) return;
    const node = liveReasoningBodyRef.current;
    if (!node) return;
    node.scrollTop = node.scrollHeight;
  }, [expanded, liveReasoningText]);

  if (steps.length === 0) return null;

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
  if (hasActiveStep) {
    const latestActive = activeSteps[activeSteps.length - 1];
    summaryTitle = latestActive.kind === 'reasoning' ? '正在思考…' : latestActive.label;
    if (activitySteps.length > 1) {
      summaryMeta = `已完成 ${completedActivityCount}/${activitySteps.length}`;
    }
  } else if (hasFailedStep) {
    summaryTitle = failedSteps[failedSteps.length - 1].label;
  } else if (hasWaitingStep) {
    const nonSkillWaiting = waitingSteps.filter((step) => step.activityKind !== 'skill');
    const preferredWaiting = nonSkillWaiting.length > 0 ? nonSkillWaiting : waitingSteps;
    summaryTitle = preferredWaiting[preferredWaiting.length - 1].label;
  } else if (hasInterruptedStep) {
    if (completedActivityCount > 0) {
      summaryTitle = `处理已中断 · 已完成 ${completedActivityCount}/${activitySteps.length} 步`;
    } else {
      summaryTitle = activitySteps.length === 1
        ? `已中断：${activitySteps[0].event.user_message.trim() || '处理步骤'}`
        : `处理已中断（共 ${activitySteps.length} 步）`;
    }
  } else {
    const totalReasoningDurationMs = computeTotalReasoningDurationMs(steps);
    if (reasoningSteps.length > 0 && activitySteps.length > 0) {
      summaryTitle = `${formatReasoningDuration(totalReasoningDurationMs)} · 完成 ${activitySteps.length} 步处理`;
    } else if (reasoningSteps.length > 0) {
      summaryTitle = formatReasoningDuration(totalReasoningDurationMs);
    } else if (activitySteps.length === 1) {
      summaryTitle = activitySteps[0].label;
    } else if (uniqueSkillNames.length === 1) {
      summaryTitle = `${uniqueSkillNames[0]} · 完成 ${activitySteps.length} 步处理`;
    } else {
      summaryTitle = `已完成 ${activitySteps.length} 步处理`;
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

  return (
    <section
      className={`ai-process-block${blockStateClass}${expanded ? ' is-expanded' : ''}`}
      aria-label="AI 处理过程"
    >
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
          {summaryMeta ? <span className="ai-process-meta">{summaryMeta}</span> : null}
          <span className="ai-process-chevron" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="m6 9 6 6 6-6" />
            </svg>
          </span>
        </span>
      </button>
      {expanded ? (
        <div id={contentId} className="ai-process-body">
          {steps.map((step) => {
            if (step.kind === 'reasoning') {
              const isThinking = isMessageRunning && step.status !== 'done';
              return (
                <div
                  key={step.key}
                  className={`ai-process-step kind-reasoning${isThinking ? ' is-active' : ' status-completed'}`}
                  data-reasoning-part-id={step.partId}
                >
                  <div className="ai-process-step-row">
                    <ProcessStepIcon step={step} isActive={isThinking} />
                    <span className="ai-process-step-label">
                      {isThinking ? '正在思考…' : formatReasoningDuration(step.durationMs)}
                    </span>
                  </div>
                  <div
                    ref={isThinking ? liveReasoningBodyRef : undefined}
                    className={`ai-process-reasoning-box${isThinking ? ' is-live' : ''}`}
                  >
                    <p className="ai-process-reasoning-text">{step.text}</p>
                  </div>
                </div>
              );
            }

            const displayStatus = step.activityKind === 'skill' ? 'called' : step.event.status;
            const isRowActive = isMessageRunning && step.activityKind !== 'skill' && isActiveRunEventStatus(step.event.status);
            return (
              <div
                key={step.key}
                className={`ai-process-step kind-${step.activityKind} status-${displayStatus}${isRowActive ? ' is-active' : ''}`}
              >
                <div className="ai-process-step-row">
                  <ProcessStepIcon step={step} isActive={isRowActive} />
                  <span className="ai-process-step-label" title={step.label}>{step.label}</span>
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
