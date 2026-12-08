import { useId } from 'react';
import type { ReactNode } from 'react';
import type { AiDraftTone } from './types';

export function AiDraftDisclosureRow(props: {
  title: string;
  summary?: ReactNode;
  leading?: ReactNode;
  badge?: ReactNode;
  tone?: AiDraftTone;
  expanded: boolean;
  onToggle: () => void;
  children: ReactNode;
  footer?: ReactNode;
  className?: string;
}) {
  const panelId = useId();
  const tone = props.tone ?? 'neutral';

  return (
    <article
      className={[
        'ai-draft-disclosure-row',
        `tone-${tone}`,
        props.expanded ? 'is-expanded' : 'is-collapsed',
        props.leading ? 'has-leading' : '',
        props.className,
      ].filter(Boolean).join(' ')}
    >
      <button
        type="button"
        className="ai-draft-disclosure-trigger"
        aria-expanded={props.expanded}
        aria-controls={panelId}
        onClick={props.onToggle}
      >
        {props.leading ? <span className="ai-draft-disclosure-leading">{props.leading}</span> : null}
        <span className="ai-draft-disclosure-copy">
          <strong>{props.title}</strong>
          {props.summary ? <small>{props.summary}</small> : null}
        </span>
        <span className="ai-draft-disclosure-meta">
          {props.badge}
          <svg
            className={`ai-draft-disclosure-chevron${props.expanded ? ' is-expanded' : ''}`}
            viewBox="0 0 24 24"
            width="15"
            height="15"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <polyline points="6 9 12 15 18 9" />
          </svg>
        </span>
      </button>
      {props.expanded ? (
        <div id={panelId} className="ai-draft-disclosure-body">
          {props.children}
          {props.footer ? <footer className="ai-draft-item-card-footer">{props.footer}</footer> : null}
        </div>
      ) : null}
    </article>
  );
}
