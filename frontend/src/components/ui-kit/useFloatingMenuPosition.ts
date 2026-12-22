import { useLayoutEffect, useRef, useState, type CSSProperties, type RefObject } from 'react';

export type FloatingMenuPlacement = 'bottom' | 'top';
export type FloatingMenuAlign = 'start' | 'end';

export type UseFloatingMenuPositionOptions = {
  open: boolean;
  anchorRef: RefObject<HTMLElement | null>;
  menuRef: RefObject<HTMLElement | null>;
  minWidth?: number;
  maxWidth?: number;
  maxHeight?: number;
  gap?: number;
  viewportInset?: number;
  align?: FloatingMenuAlign;
  preferPlacement?: FloatingMenuPlacement;
  /** Change this value whenever menu content length changes so height/flip recalculates. */
  contentKey?: number | string;
  onAnchorHidden?: () => void;
};

export type FloatingMenuPositionResult = {
  style: CSSProperties;
  placement: FloatingMenuPlacement;
};

type RectLike = Pick<DOMRect, 'top' | 'bottom' | 'left' | 'right' | 'width' | 'height'>;

type ComputeFloatingMenuArgs = {
  anchorRect: RectLike;
  menuScrollHeight: number;
  viewportWidth: number;
  viewportHeight: number;
  visualTop: number;
  visualLeft: number;
  visualWidth: number;
  visualHeight: number;
  minWidth?: number;
  maxWidth?: number;
  maxHeight: number;
  gap: number;
  viewportInset: number;
  topInset?: number;
  bottomInset?: number;
  align: FloatingMenuAlign;
  preferPlacement: FloatingMenuPlacement;
};

const DEFAULT_FALLBACK_STYLE: CSSProperties = {
  position: 'fixed',
  top: 0,
  left: 0,
  right: 'auto',
  bottom: 'auto',
};

export function computeFloatingMenuPosition(args: ComputeFloatingMenuArgs): FloatingMenuPositionResult & { anchorHidden: boolean } {
  const {
    anchorRect,
    menuScrollHeight,
    viewportWidth,
    viewportHeight,
    visualTop,
    visualLeft,
    visualWidth,
    visualHeight,
    minWidth,
    maxWidth,
    maxHeight,
    gap,
    viewportInset,
    topInset = 0,
    bottomInset = 0,
    align,
    preferPlacement,
  } = args;

  // JSDOM / detached elements report an all-zero rect; keep a predictable fallback without auto-closing.
  if (anchorRect.width === 0 && anchorRect.height === 0) {
    return {
      style: DEFAULT_FALLBACK_STYLE,
      placement: preferPlacement,
      anchorHidden: false,
    };
  }

  const visibleTop = Math.max(Math.max(0, visualTop) + viewportInset, Math.max(0, topInset));
  const layoutBottom = viewportHeight - Math.max(0, bottomInset);
  const visualBottom = visualTop + visualHeight;
  const visibleBottom = Math.max(visibleTop + 120, Math.min(layoutBottom, visualBottom) - viewportInset);
  const visibleLeft = Math.max(0, visualLeft) + viewportInset;
  const visibleRight = Math.min(viewportWidth, visualLeft + visualWidth) - viewportInset;

  const usableViewportHeight = Math.max(120, visibleBottom - visibleTop);
  const viewportHeightCap = Math.max(120, Math.min(viewportHeight, visualHeight) - viewportInset * 2);
  const anchorHidden = anchorRect.bottom < visibleTop - 8 || anchorRect.top > visibleBottom + 8;

  const spaceBelow = Math.max(0, visibleBottom - anchorRect.bottom - gap);
  const spaceAbove = Math.max(0, anchorRect.top - visibleTop - gap);

  const effectiveMaxHeight = Math.min(maxHeight, Math.max(120, Math.floor(viewportHeightCap * 0.65)));
  const desiredHeight = menuScrollHeight > 0
    ? Math.min(Math.ceil(menuScrollHeight), effectiveMaxHeight)
    : effectiveMaxHeight;
  const minComfortableHeight = Math.min(desiredHeight, 180);

  let placement: FloatingMenuPlacement;
  if (preferPlacement === 'top') {
    placement = spaceAbove >= minComfortableHeight || spaceAbove >= spaceBelow ? 'top' : 'bottom';
  } else {
    placement = spaceBelow >= minComfortableHeight || spaceBelow >= spaceAbove ? 'bottom' : 'top';
  }

  const availableWidth = Math.max(160, visibleRight - visibleLeft);
  const resolvedMinWidth = minWidth ? Math.min(minWidth, availableWidth) : 0;
  const resolvedMaxWidth = maxWidth ? Math.min(maxWidth, availableWidth) : availableWidth;
  const width = Math.round(Math.min(Math.max(anchorRect.width, resolvedMinWidth), resolvedMaxWidth, availableWidth));

  const rawLeft = align === 'end' ? anchorRect.right - width : anchorRect.left;
  const left = Math.round(Math.min(Math.max(visibleLeft, rawLeft), Math.max(visibleLeft, visibleRight - width)));

  if (placement === 'top') {
    const resolvedMaxHeight = Math.round(Math.max(Math.min(120, usableViewportHeight), Math.min(effectiveMaxHeight, spaceAbove || usableViewportHeight)));
    const rawBottom = viewportHeight - (anchorRect.top - gap);
    const maxBottom = Math.max(viewportInset, viewportHeight - visibleTop - Math.min(desiredHeight, resolvedMaxHeight));
    const bottom = Math.round(Math.min(Math.max(viewportInset, rawBottom), maxBottom));
    return {
      placement,
      anchorHidden,
      style: {
        position: 'fixed',
        top: 'auto',
        bottom,
        left,
        right: 'auto',
        width,
        maxHeight: resolvedMaxHeight,
      },
    };
  }

  const resolvedMaxHeight = Math.round(Math.max(Math.min(120, usableViewportHeight), Math.min(effectiveMaxHeight, spaceBelow || usableViewportHeight)));
  const rawTop = anchorRect.bottom + gap;
  const maxTop = Math.max(visibleTop, visibleBottom - Math.min(desiredHeight, resolvedMaxHeight));
  const top = Math.round(Math.min(Math.max(visibleTop, rawTop), maxTop));
  return {
    placement,
    anchorHidden,
    style: {
      position: 'fixed',
      top,
      bottom: 'auto',
      left,
      right: 'auto',
      width,
      maxHeight: resolvedMaxHeight,
    },
  };
}

function isSamePositionResult(a: FloatingMenuPositionResult, b: FloatingMenuPositionResult): boolean {
  return (
    a.placement === b.placement
    && a.style.top === b.style.top
    && a.style.bottom === b.style.bottom
    && a.style.left === b.style.left
    && a.style.width === b.style.width
    && a.style.maxHeight === b.style.maxHeight
  );
}

export function useFloatingMenuPosition({
  open,
  anchorRef,
  menuRef,
  minWidth,
  maxWidth,
  maxHeight = 320,
  gap = 6,
  viewportInset = 12,
  align = 'start',
  preferPlacement = 'bottom',
  contentKey,
  onAnchorHidden,
}: UseFloatingMenuPositionOptions): FloatingMenuPositionResult {
  const [result, setResult] = useState<FloatingMenuPositionResult>({
    style: DEFAULT_FALLBACK_STYLE,
    placement: preferPlacement,
  });
  const onAnchorHiddenRef = useRef(onAnchorHidden);
  onAnchorHiddenRef.current = onAnchorHidden;

  useLayoutEffect(() => {
    if (!open || typeof window === 'undefined') return undefined;

    function updatePosition() {
      const anchorEl = anchorRef.current;
      if (!anchorEl) return;
      const menuEl = menuRef.current;
      const vv = window.visualViewport;
      const rawBottomInset = window.getComputedStyle(anchorEl).getPropertyValue('--floating-menu-bottom-inset').trim();
      const parsedBottomInset = Number.parseFloat(rawBottomInset);
      const cssBottomInset = Number.isFinite(parsedBottomInset) && parsedBottomInset > 0 ? parsedBottomInset : 0;
      const overlayPanel = anchorEl.closest<HTMLElement>('.workspace-modal, .workspace-drawer');
      const overlayHead = overlayPanel?.querySelector<HTMLElement>(':scope > .workspace-overlay-head') ?? null;
      const overlayFooter = overlayPanel?.querySelector<HTMLElement>(':scope > .workspace-overlay-footer') ?? null;
      const headBottom = overlayHead && !overlayHead.contains(anchorEl)
        ? overlayHead.getBoundingClientRect().bottom
        : 0;
      const footerTop = overlayFooter && !overlayFooter.contains(anchorEl)
        ? overlayFooter.getBoundingClientRect().top
        : 0;
      const topInset = headBottom > 0 && headBottom < window.innerHeight
        ? Math.max(0, headBottom + 4)
        : 0;
      const modalFooterBottomInset = footerTop > 0 && footerTop < window.innerHeight
        ? Math.max(0, window.innerHeight - footerTop + 4)
        : 0;
      const bottomInset = Math.max(cssBottomInset, modalFooterBottomInset);
      const computed = computeFloatingMenuPosition({
        anchorRect: anchorEl.getBoundingClientRect(),
        menuScrollHeight: menuEl ? menuEl.scrollHeight : 0,
        viewportWidth: window.innerWidth,
        viewportHeight: window.innerHeight,
        visualTop: vv ? vv.offsetTop : 0,
        visualLeft: vv ? vv.offsetLeft : 0,
        visualWidth: vv ? vv.width : window.innerWidth,
        visualHeight: vv ? vv.height : window.innerHeight,
        minWidth,
        maxWidth,
        maxHeight,
        gap,
        viewportInset,
        topInset,
        bottomInset,
        align,
        preferPlacement,
      });
      if (computed.anchorHidden) {
        onAnchorHiddenRef.current?.();
        return;
      }
      const next: FloatingMenuPositionResult = {
        style: computed.style,
        placement: computed.placement,
      };
      setResult((prev) => (isSamePositionResult(prev, next) ? prev : next));
    }

    function handleScroll(event: Event) {
      if (event.target instanceof Node && menuRef.current?.contains(event.target)) {
        return;
      }
      updatePosition();
    }

    updatePosition();
    const frameId = window.requestAnimationFrame(updatePosition);
    const settleTimer = window.setTimeout(updatePosition, 260);
    window.addEventListener('resize', updatePosition);
    window.addEventListener('scroll', handleScroll, true);
    const vv = window.visualViewport;
    vv?.addEventListener('resize', updatePosition);
    vv?.addEventListener('scroll', updatePosition);

    let resizeObserver: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(() => updatePosition());
      if (anchorRef.current) resizeObserver.observe(anchorRef.current);
      if (menuRef.current) resizeObserver.observe(menuRef.current);
    }

    return () => {
      window.cancelAnimationFrame(frameId);
      window.clearTimeout(settleTimer);
      window.removeEventListener('resize', updatePosition);
      window.removeEventListener('scroll', handleScroll, true);
      vv?.removeEventListener('resize', updatePosition);
      vv?.removeEventListener('scroll', updatePosition);
      resizeObserver?.disconnect();
    };
  }, [open, anchorRef, menuRef, minWidth, maxWidth, maxHeight, gap, viewportInset, align, preferPlacement, contentKey]);

  return result;
}
