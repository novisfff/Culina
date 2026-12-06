import { memo } from 'react';

export function formatReasoningDuration(durationMs?: number | null): string {
  if (typeof durationMs !== 'number' || !Number.isFinite(durationMs) || durationMs < 0) {
    return '已完成思考';
  }
  if (durationMs < 1000) {
    return '已思考不到 1 秒';
  }
  const seconds = durationMs / 1000;
  if (seconds < 9.95) {
    return `已思考 ${seconds.toFixed(1)} 秒`;
  }
  const roundedSeconds = Math.round(seconds);
  if (roundedSeconds < 60) {
    return `已思考 ${roundedSeconds} 秒`;
  }
  const minutes = Math.floor(roundedSeconds / 60);
  const remainingSeconds = roundedSeconds % 60;
  return remainingSeconds > 0
    ? `已思考 ${minutes} 分 ${remainingSeconds} 秒`
    : `已思考 ${minutes} 分`;
}

export interface AiReasoningBlockProps {
  partId: string;
  text: string;
  status?: string | null;
  durationMs?: number | null;
  isMessageRunning?: boolean;
  messageStatus?: string | null;
}

export const AiReasoningBlock = memo(function AiReasoningBlock({
  partId,
  text,
  status,
  durationMs,
  isMessageRunning,
  messageStatus,
}: AiReasoningBlockProps) {
  const isThinking = isMessageRunning === undefined
    ? status === 'thinking'
    : (isMessageRunning && status !== 'done');
  const normalizedMessageStatus = (messageStatus ?? '').toLowerCase();
  const isInterrupted = !isThinking
    && durationMs == null
    && (normalizedMessageStatus === 'failed' || normalizedMessageStatus === 'cancelled');

  const trimmed = text.trim();
  if (!trimmed) return null;

  const heading = isThinking
    ? '正在思考…'
    : isInterrupted
      ? '思考已中断'
      : formatReasoningDuration(durationMs);

  return (
    <section
      className={`ai-reasoning-block${isThinking ? ' is-thinking' : isInterrupted ? ' is-interrupted' : ' is-done'}`}
      aria-label="思考状态"
      role={isThinking ? 'status' : undefined}
      data-reasoning-part-id={partId}
    >
      <div className="ai-reasoning-status">
        <span className="ai-reasoning-toggle-lead">
          {isThinking ? (
            <span className="ai-reasoning-dot" aria-hidden="true" />
          ) : isInterrupted ? (
            <svg className="ai-reasoning-icon is-interrupted" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <circle cx="12" cy="12" r="9" />
              <rect x="9" y="9" width="6" height="6" rx="1" />
            </svg>
          ) : (
            <svg className="ai-reasoning-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M9 18h6" />
              <path d="M10 22h4" />
              <path d="M12 2a7 7 0 0 0-4 12.7c.6.4 1 1.1 1 1.8V17h6v-.5c0-.7.4-1.4 1-1.8A7 7 0 0 0 12 2Z" />
            </svg>
          )}
          <span className="ai-reasoning-title">{heading}</span>
        </span>
      </div>
    </section>
  );
});
