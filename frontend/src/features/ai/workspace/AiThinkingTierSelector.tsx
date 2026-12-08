import { memo, useEffect, useId, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react';
import type { AiThinkingTier } from '../../../api/types';

export const AI_THINKING_TIER_META: Record<
  AiThinkingTier,
  { label: string; description: string; hintTag: string }
> = {
  fast: {
    label: '快速',
    description: '查库存、随口问、记一笔，立刻回应',
    hintTag: '秒回',
  },
  standard: {
    label: '标准',
    description: '均衡实用，适合日常做饭与搭配安排',
    hintTag: '常用',
  },
  deep: {
    label: '深度思考',
    description: '一周晚餐计划、多步统筹与营养均衡',
    hintTag: '多步',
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
      <path d="M12 3c.5 4.4 4.6 8.5 9 9-4.4.5-8.5 4.6-9 9-.5-4.4-4.6-8.5-9-9 4.4-.5 8.5-4.6 9-9Z" />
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
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const optionRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const menuId = useId();

  useEffect(() => {
    if (!menuOpen) return;
    const handlePointerDown = (event: PointerEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setMenuOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener('pointerdown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown);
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
  const activeIndex = Math.max(0, tiers.indexOf(effectiveValue));
  const activeMeta = AI_THINKING_TIER_META[effectiveValue];

  const handleOptionKeyDown = (event: ReactKeyboardEvent<HTMLButtonElement>, currentIndex: number) => {
    let nextIndex: number | null = null;
    if (event.key === 'ArrowDown' || event.key === 'ArrowRight') {
      nextIndex = (currentIndex + 1) % tiers.length;
    } else if (event.key === 'ArrowUp' || event.key === 'ArrowLeft') {
      nextIndex = (currentIndex - 1 + tiers.length) % tiers.length;
    } else if (event.key === 'Home') {
      nextIndex = 0;
    } else if (event.key === 'End') {
      nextIndex = tiers.length - 1;
    } else if (event.key === 'Tab') {
      setMenuOpen(false);
      return;
    }
    if (nextIndex === null) return;
    event.preventDefault();
    optionRefs.current[nextIndex]?.focus();
  };

  return (
    <div className={`ai-thinking-tier-selector${compact ? ' is-compact' : ''}`} ref={rootRef}>
      <button
        ref={triggerRef}
        type="button"
        className={`ai-thinking-tier-trigger is-${effectiveValue}${menuOpen ? ' is-open' : ''}`}
        disabled={disabled}
        title={`思考强度：${activeMeta.label}（${activeMeta.description}）`}
        aria-haspopup="listbox"
        aria-expanded={menuOpen}
        aria-controls={menuId}
        aria-label={`思考强度：${activeMeta.label}`}
        onClick={() => {
          setMenuOpen((open) => {
            const nextOpen = !open;
            if (nextOpen) {
              window.requestAnimationFrame(() => optionRefs.current[activeIndex]?.focus());
            }
            return nextOpen;
          });
        }}
        onKeyDown={(event) => {
          if (!disabled && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
            event.preventDefault();
            setMenuOpen(true);
            window.requestAnimationFrame(() => optionRefs.current[activeIndex]?.focus());
          }
        }}
      >
        <span className="ai-thinking-tier-trigger-chip">
          <TierIcon tier={effectiveValue} />
          <span className="ai-thinking-tier-trigger-label">{activeMeta.label}</span>
          <svg
            className={`ai-thinking-tier-caret${menuOpen ? ' is-open' : ''}`}
            viewBox="0 0 24 24"
            width="14"
            height="14"
            fill="none"
            stroke="currentColor"
            strokeWidth="2.1"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <polyline points="6 9 12 15 18 9" />
          </svg>
        </span>
      </button>
      {menuOpen ? (
        <div id={menuId} className="ai-thinking-tier-popover" role="listbox" aria-label="选择思考强度">
          {tiers.map((tier, index) => {
            const meta = AI_THINKING_TIER_META[tier];
            const selected = tier === effectiveValue;
            return (
              <button
                key={tier}
                ref={(node) => { optionRefs.current[index] = node; }}
                type="button"
                role="option"
                aria-selected={selected}
                className={`ai-thinking-tier-option${selected ? ' is-selected' : ''}`}
                onKeyDown={(event) => handleOptionKeyDown(event, index)}
                onClick={() => {
                  setMenuOpen(false);
                  triggerRef.current?.focus();
                  if (tier !== effectiveValue) onChange(tier);
                }}
              >
                <span className="ai-thinking-tier-option-icon" aria-hidden="true">
                  <TierIcon tier={tier} />
                </span>
                <span className="ai-thinking-tier-option-copy">
                  <strong>{meta.label}</strong>
                  <small>{meta.description}</small>
                </span>
                <span className={`ai-thinking-tier-tag${selected ? ' is-selected' : ''}`}>
                  {selected ? (
                    <>
                      <span className="ai-thinking-tier-check" aria-hidden="true">✓</span>
                      <span>{meta.hintTag}</span>
                    </>
                  ) : meta.hintTag}
                </span>
              </button>
            );
          })}
        </div>
      ) : null}
    </div>
  );
});
