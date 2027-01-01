import { useCallback, useEffect, useRef, useState, type PointerEvent } from 'react';
import type { AiUiActionsCardData } from '../../api/types';

type MobileSheetDragState = {
  pointerId: number;
  startY: number;
  startTime: number;
  distance: number;
};

const MOBILE_SHEET_QUERY = '(max-width: 767px)';
const PANEL_CLOSE_ANIMATION_MS = 280;
const MOBILE_SHEET_DISMISS_MS = 180;

function isMobileSheetViewport() {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia(MOBILE_SHEET_QUERY).matches;
}

export function useCookingAssistantState() {
  const floatingRef = useRef<HTMLElement | null>(null);
  const mobileSheetDragRef = useRef<MobileSheetDragState | null>(null);
  const removeMobileSheetDragListenersRef = useRef<(() => void) | null>(null);
  const closeTimerRef = useRef<number | null>(null);
  const [isOpen, setIsOpen] = useState(false);
  const [isClosing, setIsClosing] = useState(false);
  const [draftMessage, setDraftMessage] = useState('');
  const [pendingActionCard, setPendingActionCard] = useState<AiUiActionsCardData | null>(null);
  const [confirmationNotice, setConfirmationNotice] = useState('');

  useEffect(() => () => {
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current);
    }
    removeMobileSheetDragListenersRef.current?.();
  }, []);

  const openPanel = useCallback(() => {
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
    setIsClosing(false);
    setIsOpen(true);
  }, []);

  const closePanel = useCallback(() => {
    if (!isOpen || isClosing) return;
    setIsClosing(true);
    closeTimerRef.current = window.setTimeout(() => {
      closeTimerRef.current = null;
      setIsOpen(false);
      setIsClosing(false);
    }, PANEL_CLOSE_ANIMATION_MS);
  }, [isClosing, isOpen]);

  useEffect(() => {
    if (!isOpen || isClosing) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !document.querySelector('.workspace-overlay-root')) {
        closePanel();
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [closePanel, isClosing, isOpen]);

  const togglePanel = useCallback(() => {
    if (isOpen && !isClosing) {
      closePanel();
      return;
    }
    openPanel();
  }, [closePanel, isClosing, isOpen, openPanel]);

  const clearSheetDragStyles = useCallback((node: HTMLElement) => {
    node.style.removeProperty('transition');
    node.style.removeProperty('transform');
    node.style.removeProperty('animation');
  }, []);

  const dismissMobileSheet = useCallback(() => {
    const node = floatingRef.current;
    if (!node) {
      setIsOpen(false);
      setIsClosing(false);
      return;
    }
    node.style.transition = 'transform 180ms cubic-bezier(0.4, 0, 1, 1)';
    node.style.transform = 'translateY(110%)';
    closeTimerRef.current = window.setTimeout(() => {
      closeTimerRef.current = null;
      clearSheetDragStyles(node);
      setIsOpen(false);
      setIsClosing(false);
    }, MOBILE_SHEET_DISMISS_MS);
  }, [clearSheetDragStyles]);

  const startMobileSheetDrag = useCallback((event: PointerEvent<HTMLElement>) => {
    if (!isOpen || isClosing || !isMobileSheetViewport()) return;
    const node = floatingRef.current;
    if (!node) return;
    removeMobileSheetDragListenersRef.current?.();
    mobileSheetDragRef.current = {
      pointerId: event.pointerId,
      startY: event.clientY,
      startTime: performance.now(),
      distance: 0,
    };
    node.style.animation = 'none';
    node.style.transition = 'none';
    event.currentTarget.setPointerCapture?.(event.pointerId);

    const handlePointerMove = (pointerEvent: globalThis.PointerEvent) => {
      const drag = mobileSheetDragRef.current;
      const target = floatingRef.current;
      if (!drag || !target || drag.pointerId !== pointerEvent.pointerId) return;
      pointerEvent.preventDefault();
      const distance = Math.max(0, pointerEvent.clientY - drag.startY);
      drag.distance = distance;
      target.style.transform = `translateY(${Math.round(distance)}px)`;
    };

    const handlePointerEnd = (pointerEvent: globalThis.PointerEvent) => {
      const drag = mobileSheetDragRef.current;
      const target = floatingRef.current;
      if (!drag || !target || drag.pointerId !== pointerEvent.pointerId) return;
      removeMobileSheetDragListenersRef.current?.();
      removeMobileSheetDragListenersRef.current = null;
      const elapsed = Math.max(1, performance.now() - drag.startTime);
      const velocity = drag.distance / elapsed;
      const closeDistance = Math.min(120, target.getBoundingClientRect().height * 0.22);
      const shouldClose = drag.distance >= closeDistance || (drag.distance >= 36 && velocity >= 0.65);
      mobileSheetDragRef.current = null;

      if (shouldClose) {
        dismissMobileSheet();
        return;
      }
      target.style.transition = 'transform 220ms cubic-bezier(0.22, 1, 0.36, 1)';
      target.style.transform = 'translateY(0)';
      window.setTimeout(() => clearSheetDragStyles(target), 230);
    };

    window.addEventListener('pointermove', handlePointerMove, { passive: false });
    window.addEventListener('pointerup', handlePointerEnd);
    window.addEventListener('pointercancel', handlePointerEnd);
    removeMobileSheetDragListenersRef.current = () => {
      window.removeEventListener('pointermove', handlePointerMove);
      window.removeEventListener('pointerup', handlePointerEnd);
      window.removeEventListener('pointercancel', handlePointerEnd);
    };
  }, [clearSheetDragStyles, dismissMobileSheet, isClosing, isOpen]);

  const clearTransientNotice = useCallback(() => setConfirmationNotice(''), []);

  return {
    floatingRef,
    isOpen,
    isClosing,
    draftMessage,
    pendingActionCard,
    confirmationNotice,
    setDraftMessage,
    setPendingActionCard,
    setConfirmationNotice,
    openPanel,
    closePanel,
    togglePanel,
    startMobileSheetDrag,
    clearTransientNotice,
  };
}
