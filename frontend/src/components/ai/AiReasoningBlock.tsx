import { memo, useEffect, useId, useRef, useState } from 'react';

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

export interface AiReasoningBlockProps {
  partId: string;
  text: string;
  status?: string | null;
  durationMs?: number | null;
  isMessageRunning?: boolean;
}

export const AiReasoningBlock = memo(function AiReasoningBlock({
  partId,
  text,
  status,
  durationMs,
  isMessageRunning,
}: AiReasoningBlockProps) {
  const isThinking = isMessageRunning === undefined
    ? status === 'thinking'
    : (isMessageRunning && status !== 'done');
  const [expanded, setExpanded] = useState<boolean>(isThinking);
  const userToggledRef = useRef(false);
  const wasThinkingRef = useRef(isThinking);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const contentId = useId();

  useEffect(() => {
    if (isThinking && !wasThinkingRef.current && !userToggledRef.current) {
      setExpanded(true);
    } else if (!isThinking && wasThinkingRef.current && !userToggledRef.current) {
      setExpanded(false);
    }
    wasThinkingRef.current = isThinking;
  }, [isThinking]);

  useEffect(() => {
    if (!isThinking || !expanded) return;
    const node = bodyRef.current;
    if (!node) return;
    node.scrollTop = node.scrollHeight;
  }, [expanded, isThinking, text]);

  const trimmed = text.trim();
  if (!trimmed) return null;

  const heading = isThinking ? '正在思考…' : formatReasoningDuration(durationMs);

  return (
    <section
      className={`ai-reasoning-block${isThinking ? ' is-thinking' : ' is-done'}${expanded ? ' is-expanded' : ''}`}
      aria-label="思考过程"
      data-reasoning-part-id={partId}
    >
      <button
        type="button"
        className="ai-reasoning-toggle"
        aria-expanded={expanded}
        aria-controls={contentId}
        onClick={() => {
          userToggledRef.current = true;
          setExpanded((current) => !current);
        }}
      >
        <span className="ai-reasoning-toggle-lead">
          {isThinking ? (
            <span className="ai-reasoning-dot" aria-hidden="true" />
          ) : (
            <svg className="ai-reasoning-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M9 18h6" />
              <path d="M10 22h4" />
              <path d="M12 2a7 7 0 0 0-4 12.7c.6.4 1 1.1 1 1.8V17h6v-.5c0-.7.4-1.4 1-1.8A7 7 0 0 0 12 2Z" />
            </svg>
          )}
          <span className="ai-reasoning-title">{heading}</span>
        </span>
        <span className="ai-reasoning-chevron" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <path d="m6 9 6 6 6-6" />
          </svg>
        </span>
      </button>
      {expanded ? (
        <div
          id={contentId}
          ref={bodyRef}
          className={`ai-reasoning-body${isThinking ? ' is-live' : ''}`}
        >
          <p className="ai-reasoning-text">{trimmed}</p>
        </div>
      ) : null}
    </section>
  );
});
