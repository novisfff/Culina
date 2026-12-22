import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type HTMLAttributes,
  type ReactNode,
  type RefObject,
} from 'react';

export type HorizontalScrollFadeMetrics = {
  scrollLeft: number;
  scrollWidth: number;
  clientWidth: number;
};

export type HorizontalScrollFadeState = {
  fadeLeft: boolean;
  fadeRight: boolean;
};

const DEFAULT_TOLERANCE = 2;

export function computeHorizontalScrollFade(
  metrics: HorizontalScrollFadeMetrics,
  tolerance = DEFAULT_TOLERANCE,
): HorizontalScrollFadeState {
  const maxScroll = metrics.scrollWidth - metrics.clientWidth;
  if (maxScroll <= tolerance) {
    return { fadeLeft: false, fadeRight: false };
  }
  return {
    fadeLeft: metrics.scrollLeft > tolerance,
    fadeRight: metrics.scrollLeft < maxScroll - tolerance,
  };
}

export function useHorizontalScrollFade<T extends HTMLElement>(
  ref: RefObject<T | null>,
  depsKey?: string | number,
): HorizontalScrollFadeState {
  const [state, setState] = useState<HorizontalScrollFadeState>({
    fadeLeft: false,
    fadeRight: false,
  });

  const sync = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    const next = computeHorizontalScrollFade({
      scrollLeft: el.scrollLeft,
      scrollWidth: el.scrollWidth,
      clientWidth: el.clientWidth,
    });
    setState((prev) =>
      prev.fadeLeft === next.fadeLeft && prev.fadeRight === next.fadeRight ? prev : next,
    );
  }, [ref]);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;

    sync();
    el.addEventListener('scroll', sync, { passive: true });
    window.addEventListener('resize', sync);

    let resizeObserver: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(sync);
      resizeObserver.observe(el);
    }

    let mutationObserver: MutationObserver | null = null;
    if (typeof MutationObserver !== 'undefined') {
      mutationObserver = new MutationObserver(sync);
      mutationObserver.observe(el, {
        childList: true,
        subtree: true,
        characterData: true,
      });
    }

    return () => {
      el.removeEventListener('scroll', sync);
      window.removeEventListener('resize', sync);
      resizeObserver?.disconnect();
      mutationObserver?.disconnect();
    };
  }, [ref, sync, depsKey]);

  return state;
}

export type ScrollFadeStripProps = Omit<HTMLAttributes<HTMLDivElement>, 'children'> & {
  children: ReactNode;
  /** Bleeds horizontally across parent padding on mobile so pills scroll cleanly to screen edges. */
  edgeBleed?: boolean;
  /** Optional CSS length for edgeBleed (defaults to var(--space-5, 16px)). */
  bleedSize?: string;
  /** Extra className forwarded to the inner scrollable track element. */
  scrollerClassName?: string;
};

/**
 * Canonical Culina horizontal scroll container with automatic transparent mask-image edge fades.
 * Dynamically shows left/right fade masks only when overflow exists in that direction,
 * adapting cleanly to warm-white, white, or muted backgrounds with zero color seams.
 */
export function ScrollFadeStrip({
  children,
  edgeBleed = false,
  bleedSize,
  className,
  scrollerClassName,
  style,
  ...scrollerProps
}: ScrollFadeStripProps) {
  const scrollerRef = useRef<HTMLDivElement | null>(null);
  const fade = useHorizontalScrollFade(scrollerRef);
  const shellStyle: CSSProperties | undefined = bleedSize
    ? ({ ...style, '--ui-scroll-fade-bleed': bleedSize } as CSSProperties)
    : style;

  return (
    <div
      className={['ui-scroll-fade-shell', edgeBleed ? 'is-edge-bleed' : '', className]
        .filter(Boolean)
        .join(' ')}
      style={shellStyle}
    >
      <div
        ref={scrollerRef}
        className={['ui-scroll-fade-strip', scrollerClassName].filter(Boolean).join(' ')}
        data-fade-left={String(fade.fadeLeft)}
        data-fade-right={String(fade.fadeRight)}
        {...scrollerProps}
      >
        {children}
      </div>
    </div>
  );
}
