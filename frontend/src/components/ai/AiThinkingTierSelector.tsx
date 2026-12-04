import { memo, useEffect, useId, useRef, useState } from 'react';
import type { AiThinkingTier } from '../../api/types';

export const AI_THINKING_TIER_META: Record<
  AiThinkingTier,
  { label: string; description: string }
> = {
  fast: {
    label: '快速',
    description: '直出或轻量思考，适合随口查询与快记',
  },
  standard: {
    label: '标准',
    description: '均衡速度与质量，适合日常家常安排',
  },
  deep: {
    label: '深度思考',
    description: '多步深入推演，适合周计划与复杂搭配',
  },
};

function TierIcon({ tier }: { tier: AiThinkingTier }) {
  if (tier === 'fast') {
    return (
      <svg className="ai-thinking-tier-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M13 2 4 14h7l-1 8 10-12h-7l0-8Z" />
      </svg>
    );
  }
  if (tier === 'deep') {
    return (
      <svg className="ai-thinking-tier-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M9 18h6" />
        <path d="M10 22h4" />
        <path d="M12 2a7 7 0 0 0-4 12.7c.6.4 1 1.1 1 1.8V17h6v-.5c0-.7.4-1.4 1-1.8A7 7 0 0 0 12 2Z" />
      </svg>
    );
  }
  return (
    <svg className="ai-thinking-tier-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 3l1.8 4.6L18.5 9.5l-4.7 1.9L12 16l-1.8-4.6L5.5 9.5l4.7-1.9L12 3Z" />
    </svg>
  );
}

export interface AiThinkingTierSelectorProps {
  tiers: readonly AiThinkingTier[];
  value: AiThinkingTier;
  disabled?: boolean;
  compact?: boolean;
  onChange: (tier: AiThinkingTier) => void;
}

export const AiThinkingTierSelector = memo(function AiThinkingTierSelector({
  tiers,
  value,
  disabled = false,
  compact = false,
  onChange,
}: AiThinkingTierSelectorProps) {
  const [menuOpen, setMenuOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const menuId = useId();

  useEffect(() => {
    if (!menuOpen) return;
    const handlePointerDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [menuOpen]);

  useEffect(() => {
    if (disabled && menuOpen) {
      setMenuOpen(false);
    }
  }, [disabled, menuOpen]);

  if (tiers.length <= 1) {
    return null;
  }

  const effectiveValue = tiers.includes(value) ? value : (tiers.includes('standard') ? 'standard' : tiers[0]);
  const activeMeta = AI_THINKING_TIER_META[effectiveValue];

  if (compact) {
    return (
      <div className="ai-thinking-tier-compact" ref={rootRef}>
        <button
          type="button"
          className={`ai-thinking-tier-trigger is-${effectiveValue}`}
          disabled={disabled}
          aria-haspopup="listbox"
          aria-expanded={menuOpen}
          aria-controls={menuId}
          aria-label={`思考强度：${activeMeta.label}`}
          onClick={() => setMenuOpen((open) => !open)}
        >
          <TierIcon tier={effectiveValue} />
          <span>{activeMeta.label}</span>
          <svg className={`ai-thinking-tier-caret${menuOpen ? ' is-open' : ''}`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="m6 9 6 6 6-6" />
          </svg>
        </button>
        {menuOpen ? (
          <div id={menuId} className="ai-thinking-tier-popover" role="listbox" aria-label="选择思考强度">
            {tiers.map((tier) => {
              const meta = AI_THINKING_TIER_META[tier];
              const selected = tier === effectiveValue;
              return (
                <button
                  key={tier}
                  type="button"
                  role="option"
                  aria-selected={selected}
                  className={`ai-thinking-tier-option${selected ? ' is-selected' : ''}`}
                  onClick={() => {
                    setMenuOpen(false);
                    if (tier !== effectiveValue) onChange(tier);
                  }}
                >
                  <TierIcon tier={tier} />
                  <span className="ai-thinking-tier-option-copy">
                    <strong>{meta.label}</strong>
                    <small>{meta.description}</small>
                  </span>
                  {selected ? <span className="ai-thinking-tier-check" aria-hidden="true">✓</span> : null}
                </button>
              );
            })}
          </div>
        ) : null}
      </div>
    );
  }

  return (
    <div className="ai-thinking-tier-strip" role="radiogroup" aria-label="思考强度">
      {tiers.map((tier) => {
        const meta = AI_THINKING_TIER_META[tier];
        const selected = tier === effectiveValue;
        return (
          <button
            key={tier}
            type="button"
            role="radio"
            aria-checked={selected}
            title={meta.description}
            disabled={disabled}
            className={`ai-thinking-tier-pill is-${tier}${selected ? ' is-selected' : ''}`}
            onClick={() => {
              if (!disabled && tier !== effectiveValue) {
                onChange(tier);
              }
            }}
          >
            <TierIcon tier={tier} />
            <span>{meta.label}</span>
          </button>
        );
      })}
    </div>
  );
});
