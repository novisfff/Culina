import { useRef, type CSSProperties, type ReactNode } from 'react';
import { useHorizontalScrollFade } from './ScrollFadeStrip';

export type OptionChip<T extends string> = {
  value: T;
  label: string;
  description?: string;
  icon?: ReactNode;
  disabled?: boolean;
};

export type OptionChipGroupProps<T extends string> = {
  ariaLabel: string;
  value: T;
  options: readonly OptionChip<T>[];
  onChange: (value: T) => void;
  size?: 'small' | 'medium' | 'large';
  className?: string;
  /** Enables single-row horizontal scrolling with automatic transparent edge fade masks. */
  scrollable?: boolean;
  /** When scrollable, bleeds horizontally across parent padding on mobile so pills reach the screen edge. */
  edgeBleed?: boolean;
  /** Optional CSS length for edgeBleed (defaults to var(--space-5)). */
  bleedSize?: string;
};

export function OptionChipGroup<T extends string>({
  ariaLabel,
  value,
  options,
  onChange,
  size = 'medium',
  className,
  scrollable = false,
  edgeBleed = false,
  bleedSize,
}: OptionChipGroupProps<T>) {
  const scrollerRef = useRef<HTMLDivElement | null>(null);
  const fade = useHorizontalScrollFade(scrollerRef, scrollable ? `on:${options.length}` : 'off');

  const buttons = options.map((option) => (
    <button
      key={option.value}
      type="button"
      role="radio"
      aria-checked={option.value === value}
      disabled={option.disabled}
      className={option.value === value ? 'ui-option-chip is-selected' : 'ui-option-chip'}
      onClick={(event) => {
        onChange(option.value);
        if (scrollable && typeof event.currentTarget.scrollIntoView === 'function') {
          const reducedMotion =
            typeof window !== 'undefined' &&
            typeof window.matchMedia === 'function' &&
            window.matchMedia('(prefers-reduced-motion: reduce)').matches;
          event.currentTarget.scrollIntoView({
            behavior: reducedMotion ? 'auto' : 'smooth',
            inline: 'nearest',
            block: 'nearest',
          });
        }
      }}
    >
      {option.icon ? <span className="ui-option-chip-icon" aria-hidden="true">{option.icon}</span> : null}
      <span>{option.label}</span>
      {option.description ? <small>{option.description}</small> : null}
    </button>
  ));

  if (!scrollable) {
    return (
      <div
        className={['ui-option-chip-group', `size-${size}`, className].filter(Boolean).join(' ')}
        role="radiogroup"
        aria-label={ariaLabel}
      >
        {buttons}
      </div>
    );
  }

  const shellStyle: CSSProperties | undefined = bleedSize
    ? ({ '--ui-scroll-fade-bleed': bleedSize } as CSSProperties)
    : undefined;

  return (
    <div
      className={['ui-scroll-fade-shell', edgeBleed ? 'is-edge-bleed' : ''].filter(Boolean).join(' ')}
      style={shellStyle}
    >
      <div
        ref={scrollerRef}
        className={['ui-option-chip-group', 'ui-scroll-fade-strip', `size-${size}`, className]
          .filter(Boolean)
          .join(' ')}
        role="radiogroup"
        aria-label={ariaLabel}
        data-fade-left={String(fade.fadeLeft)}
        data-fade-right={String(fade.fadeRight)}
      >
        {buttons}
      </div>
    </div>
  );
}
