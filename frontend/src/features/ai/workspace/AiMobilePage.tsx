import { useLayoutEffect, useRef, type ReactNode, type RefObject } from 'react';
import { AiMobileChrome } from './AiMobileChrome';
import { AiSharedThreadAndComposer, useAiSharedThreadAutoScroll } from './AiSharedThreadAndComposer';
import type {
  AiWorkspaceComposerSlice,
  AiWorkspaceHistorySlice,
  AiWorkspaceStatusSlice,
  AiWorkspaceThreadSlice,
} from './aiWorkspaceSlices';

export type AiMobilePageProps = {
  history: AiWorkspaceHistorySlice;
  thread: AiWorkspaceThreadSlice;
  composer: AiWorkspaceComposerSlice;
  status: AiWorkspaceStatusSlice;
  isMobileHistoryOpen: boolean;
  onBackHome?: () => void;
  onOpenMobileHistory: () => void;
  onCloseMobileHistory: () => void;
  revertBar?: ReactNode;
};

function setPixelVariable(element: HTMLElement, name: string, value: number) {
  element.style.setProperty(name, `${Math.max(0, Math.round(value))}px`);
}

function isTextEntryElement(element: Element | null) {
  if (!(element instanceof HTMLElement)) return false;
  if (element.isContentEditable) return true;
  return element.matches('input, textarea, select');
}

function useAiMobileViewport(
  composerDockRef: RefObject<HTMLDivElement>,
  onKeyboardOpen?: () => void,
) {
  const pageRef = useRef<HTMLElement | null>(null);
  const onKeyboardOpenRef = useRef(onKeyboardOpen);
  onKeyboardOpenRef.current = onKeyboardOpen;

  useLayoutEffect(() => {
    const page = pageRef.current;
    if (!page) return undefined;

    const viewport = window.visualViewport;
    const raf = window.requestAnimationFrame ?? ((callback: FrameRequestCallback) => window.setTimeout(callback, 16));
    const cancelRaf = window.cancelAnimationFrame ?? window.clearTimeout;
    let frameId: number | undefined;
    let transitionTimers: number[] = [];
    let wasKeyboardOpen = false;

    const clearTransitionTimers = () => {
      for (const timerId of transitionTimers) {
        window.clearTimeout(timerId);
      }
      transitionTimers = [];
    };

    const updateViewportVars = () => {
      if (frameId !== undefined) {
        cancelRaf(frameId);
      }
      frameId = raf(() => {
        frameId = undefined;
        const currentViewport = window.visualViewport;
        const layoutHeight = window.innerHeight || document.documentElement.clientHeight || 0;
        const viewportHeight = currentViewport?.height ?? layoutHeight;
        const rawKeyboardInset = currentViewport
          ? Math.max(0, layoutHeight - currentViewport.height - currentViewport.offsetTop)
          : 0;
        const isKeyboardOpen = rawKeyboardInset > 80 && page.contains(document.activeElement) && isTextEntryElement(document.activeElement);
        const keyboardInset = isKeyboardOpen ? rawKeyboardInset : 0;
        const measuredComposerHeight = composerDockRef.current?.getBoundingClientRect().height ?? 0;
        const composerHeight = measuredComposerHeight > 0 ? measuredComposerHeight : 88;

        setPixelVariable(page, '--ai-mobile-viewport-height', viewportHeight || layoutHeight);
        setPixelVariable(page, '--ai-mobile-viewport-top', currentViewport?.offsetTop ?? 0);
        setPixelVariable(page, '--ai-mobile-keyboard-inset', keyboardInset);
        setPixelVariable(page, '--ai-mobile-page-height', (viewportHeight || layoutHeight) + keyboardInset);
        setPixelVariable(page, '--ai-mobile-composer-height', composerHeight);
        page.style.setProperty(
          '--ai-mobile-composer-safe-bottom',
          isKeyboardOpen ? '0px' : 'env(safe-area-inset-bottom, 0px)',
        );
        if (isKeyboardOpen && !wasKeyboardOpen) {
          onKeyboardOpenRef.current?.();
        }
        wasKeyboardOpen = isKeyboardOpen;
      });
    };

    const updateAfterKeyboardTransition = () => {
      clearTransitionTimers();
      updateViewportVars();
      transitionTimers = [
        window.setTimeout(updateViewportVars, 80),
        window.setTimeout(updateViewportVars, 260),
      ];
    };

    updateViewportVars();
    window.addEventListener('resize', updateViewportVars);
    window.addEventListener('orientationchange', updateAfterKeyboardTransition);
    viewport?.addEventListener('resize', updateViewportVars);
    viewport?.addEventListener('scroll', updateViewportVars);
    document.addEventListener('focusin', updateAfterKeyboardTransition, true);
    document.addEventListener('focusout', updateAfterKeyboardTransition, true);

    const resizeObserver = typeof ResizeObserver === 'undefined'
      ? null
      : new ResizeObserver(updateViewportVars);
    if (composerDockRef.current) {
      resizeObserver?.observe(composerDockRef.current);
    }

    return () => {
      clearTransitionTimers();
      if (frameId !== undefined) {
        cancelRaf(frameId);
      }
      resizeObserver?.disconnect();
      window.removeEventListener('resize', updateViewportVars);
      window.removeEventListener('orientationchange', updateAfterKeyboardTransition);
      viewport?.removeEventListener('resize', updateViewportVars);
      viewport?.removeEventListener('scroll', updateViewportVars);
      document.removeEventListener('focusin', updateAfterKeyboardTransition, true);
      document.removeEventListener('focusout', updateAfterKeyboardTransition, true);
      page.style.removeProperty('--ai-mobile-viewport-height');
      page.style.removeProperty('--ai-mobile-viewport-top');
      page.style.removeProperty('--ai-mobile-keyboard-inset');
      page.style.removeProperty('--ai-mobile-page-height');
      page.style.removeProperty('--ai-mobile-composer-height');
      page.style.removeProperty('--ai-mobile-composer-safe-bottom');
    };
  }, [composerDockRef]);

  return pageRef;
}

export function AiMobilePage({
  history,
  thread,
  composer,
  status,
  isMobileHistoryOpen,
  onBackHome,
  onOpenMobileHistory,
  onCloseMobileHistory,
  revertBar,
}: AiMobilePageProps) {
  const composerDockRef = useRef<HTMLDivElement | null>(null);
  const threadAutoScroll = useAiSharedThreadAutoScroll(thread);
  const pageRef = useAiMobileViewport(composerDockRef, threadAutoScroll.scrollToBottomIfPinned);

  return (
    <section className="ai-mobile-page" ref={pageRef}>
      <AiMobileChrome
        conversations={history.conversations}
        isLoading={history.isLoading}
        activeConversationKey={history.activeConversationKey}
        runningConversationKeys={history.runningConversationKeys}
        waitingConversationKeys={history.waitingConversationKeys}
        updatingConversationId={history.updatingConversationId}
        isMobileHistoryOpen={isMobileHistoryOpen}
        aiStatusLabel={status.aiStatusLabel}
        isAiUnavailable={status.isAiUnavailable}
        onOpenQualityDiagnostics={status.onOpenQualityDiagnostics}
        onBackHome={onBackHome}
        onOpenMobileHistory={onOpenMobileHistory}
        onCloseMobileHistory={onCloseMobileHistory}
        onOpenMemories={status.onOpenMemories}
        onStartNewConversation={history.onStartNewConversation}
        onSelectConversation={history.onSelectConversation}
        onChangeVisibility={history.onChangeVisibility}
        onDeleteConversation={history.onDeleteConversation}
      />

      {revertBar}

      <AiSharedThreadAndComposer
        variant="mobile"
        thread={thread}
        composer={composer}
        status={status}
        threadAutoScroll={threadAutoScroll}
        composerDockRef={composerDockRef}
      />
    </section>
  );
}
