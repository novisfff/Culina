import { createContext, useContext, useEffect, useRef, type RefObject } from 'react';

export const OverlayDepthContext = createContext(0);

export function useOverlayDepth(): number {
  return useContext(OverlayDepthContext);
}

type OverlayStackEntry = {
  node: HTMLElement;
  depth: number;
  order: number;
};

/** Mounted overlay roots; topmost is resolved by React overlay depth, DOM nesting, and mount order. */
const overlayStack: OverlayStackEntry[] = [];
const inertLockCounts = new WeakMap<HTMLElement, number>();
let nextOverlayOrder = 0;
let bodyLockCount = 0;
let originalBodyOverflow = '';

function getTopmostOverlay(): HTMLElement | undefined {
  let top: OverlayStackEntry | undefined;
  for (const entry of overlayStack) {
    if (!top) {
      top = entry;
    } else if (entry.depth > top.depth) {
      top = entry;
    } else if (entry.depth === top.depth) {
      if (top.node.contains(entry.node)) {
        top = entry;
      } else if (!entry.node.contains(top.node) && entry.order >= top.order) {
        top = entry;
      }
    }
  }
  return top?.node;
}

function hasHigherDepthOverlay(node: HTMLElement, currentDepth: number): boolean {
  return overlayStack.some((entry) => entry.depth > currentDepth && (entry.node === node || node.contains(entry.node)));
}

function getFocusableElements(root: HTMLElement): HTMLElement[] {
  const selector = [
    'a[href]',
    'button:not([disabled])',
    'textarea:not([disabled])',
    'input:not([disabled]):not([type="hidden"])',
    'select:not([disabled])',
    '[tabindex]:not([tabindex="-1"])',
  ].join(',');
  return Array.from(root.querySelectorAll<HTMLElement>(selector)).filter((node) => {
    if (node.getAttribute('aria-hidden') === 'true') return false;
    if (node.hasAttribute('disabled') || node.tabIndex < 0) return false;
    const style = window.getComputedStyle(node);
    return style.display !== 'none' && style.visibility !== 'hidden';
  });
}

export function useOverlayFocusLifecycle(options: {
  rootRef: RefObject<HTMLElement | null>;
  focusScopeRef?: RefObject<HTMLElement | null>;
  onClose: () => void;
  busy?: boolean;
  initialFocusRef?: RefObject<HTMLElement | null>;
  restoreFocusTo?: HTMLElement | null;
}) {
  const { rootRef, focusScopeRef, initialFocusRef, restoreFocusTo } = options;
  const overlayDepth = useOverlayDepth();
  const onCloseRef = useRef(options.onClose);
  const busyRef = useRef(Boolean(options.busy));
  const restoreTargetRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    onCloseRef.current = options.onClose;
  }, [options.onClose]);

  useEffect(() => {
    busyRef.current = Boolean(options.busy);
  }, [options.busy]);

  useEffect(() => {
    restoreTargetRef.current =
      restoreFocusTo ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null);
  }, [restoreFocusTo]);

  useEffect(() => {
    const root = rootRef.current;
    if (!root) return;
    const focusScope = focusScopeRef?.current ?? root;
    const entry: OverlayStackEntry = {
      node: root,
      depth: overlayDepth,
      order: ++nextOverlayOrder,
    };
    overlayStack.push(entry);
    if (bodyLockCount === 0) {
      originalBodyOverflow = document.body.style.overflow;
      document.body.style.overflow = 'hidden';
    }
    bodyLockCount += 1;

    const inerted: HTMLElement[] = [];
    const parent = root.parentElement;
    if (parent) {
      Array.from(parent.children).forEach((child) => {
        if (child === root || !(child instanceof HTMLElement)) return;
        if (hasHigherDepthOverlay(child, overlayDepth)) return;
        const currentCount = inertLockCounts.get(child) ?? 0;
        if (currentCount === 0 && child.hasAttribute('inert')) return;
        if (currentCount === 0) {
          child.setAttribute('inert', '');
        }
        inertLockCounts.set(child, currentCount + 1);
        inerted.push(child);
      });
    }

    const focusNow = () => {
      if (getTopmostOverlay() !== root) return;
      const focusTarget = initialFocusRef?.current ?? getFocusableElements(focusScope)[0] ?? focusScope;
      if (typeof focusTarget.focus !== 'function') return;
      try {
        focusTarget.focus({ preventScroll: true });
      } catch {
        focusTarget.focus();
      }
    };
    focusNow();
    const focusFrame = window.requestAnimationFrame(() => {
      if (getTopmostOverlay() !== root) return;
      const activeElement = document.activeElement;
      if (activeElement instanceof HTMLElement && focusScope.contains(activeElement)) return;
      focusNow();
    });

    const handleKeyDown = (event: KeyboardEvent) => {
      if (getTopmostOverlay() !== root) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        if (!busyRef.current) onCloseRef.current();
        return;
      }
      if (event.key !== 'Tab') return;

      const focusable = getFocusableElements(focusScope);
      if (focusable.length === 0) {
        event.preventDefault();
        focusScope.focus();
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      const active = document.activeElement;
      if (event.shiftKey && (active === first || !focusScope.contains(active))) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && (active === last || !focusScope.contains(active))) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener('keydown', handleKeyDown);
    return () => {
      window.cancelAnimationFrame(focusFrame);
      document.removeEventListener('keydown', handleKeyDown);
      const stackIndex = overlayStack.lastIndexOf(entry);
      if (stackIndex >= 0) overlayStack.splice(stackIndex, 1);
      bodyLockCount = Math.max(0, bodyLockCount - 1);
      if (bodyLockCount === 0) {
        document.body.style.overflow = originalBodyOverflow;
      }
      inerted.forEach((node) => {
        const nextCount = (inertLockCounts.get(node) ?? 0) - 1;
        if (nextCount <= 0) {
          inertLockCounts.delete(node);
          node.removeAttribute('inert');
        } else {
          inertLockCounts.set(node, nextCount);
        }
      });
      const restoreTarget = restoreTargetRef.current;
      if (restoreTarget && document.contains(restoreTarget)) {
        try {
          restoreTarget.focus({ preventScroll: true });
        } catch {
          restoreTarget.focus();
        }
      }
    };
  }, [focusScopeRef, initialFocusRef, overlayDepth, rootRef]);
}
