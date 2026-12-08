import { useId, useState } from 'react';
import type { ReactNode } from 'react';

export function AiDraftSection(props: {
  title: string;
  description?: string;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
  collapsible?: boolean;
  defaultExpanded?: boolean;
  collapsedHint?: string;
}) {
  const titleId = useId();
  const bodyId = useId();
  const [isExpanded, setIsExpanded] = useState(props.defaultExpanded ?? true);
  const expanded = props.collapsible ? isExpanded : true;

  return (
    <section
      className={[
        'ai-draft-section',
        props.collapsible ? 'is-collapsible' : '',
        expanded ? 'is-expanded' : 'is-collapsed',
        props.className,
      ].filter(Boolean).join(' ')}
      role="region"
      aria-labelledby={titleId}
    >
      <header className="ai-draft-section-head">
        <div className="ai-draft-section-copy">
          <h3 id={titleId}>{props.title}</h3>
          {props.description ? (
            <p>{!expanded && props.collapsedHint ? props.collapsedHint : props.description}</p>
          ) : !expanded && props.collapsedHint ? (
            <p>{props.collapsedHint}</p>
          ) : null}
        </div>
        {(props.action || props.collapsible) ? (
          <div className="ai-draft-section-action">
            <div className="ai-draft-section-actions">
              {props.action}
              {props.collapsible ? (
                <button
                  type="button"
                  className="ghost-button ai-draft-section-collapse-toggle"
                  aria-expanded={expanded}
                  aria-controls={bodyId}
                  onClick={() => setIsExpanded((current) => !current)}
                >
                  <span>{expanded ? '收起' : '展开'}</span>
                  <svg
                    className={`ai-draft-disclosure-chevron${expanded ? ' is-expanded' : ''}`}
                    viewBox="0 0 24 24"
                    width="14"
                    height="14"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                  >
                    <polyline points="6 9 12 15 18 9" />
                  </svg>
                </button>
              ) : null}
            </div>
          </div>
        ) : null}
      </header>
      {expanded ? (
        <div id={bodyId} className="ai-draft-section-body">{props.children}</div>
      ) : null}
    </section>
  );
}
