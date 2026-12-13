import { useEffect, useLayoutEffect, useRef, type ReactNode } from 'react';
import { useTabletViewport } from '../../../hooks/useViewportTier';
import { AiDesktopConversationHistory } from './AiConversationHistory';
import { AiSharedThreadAndComposer, useAiSharedThreadAutoScroll } from './AiSharedThreadAndComposer';
import type {
  AiWorkspaceComposerSlice,
  AiWorkspaceHistorySlice,
  AiWorkspaceStatusSlice,
  AiWorkspaceThreadSlice,
} from './aiWorkspaceSlices';

const DEFAULT_DESKTOP_COMPOSER_CLEARANCE_PX = 148;
const DESKTOP_COMPOSER_BOTTOM_OFFSET_PX = 18;
const FOCUSABLE_DRAWER_SELECTOR =
  'button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])';

function setElementInert(element: HTMLElement | null, inert: boolean) {
  if (!element) return;
  (element as HTMLElement & { inert: boolean }).inert = inert;
}

export type AiDesktopWorkspaceViewProps = {
  history: AiWorkspaceHistorySlice;
  thread: AiWorkspaceThreadSlice;
  composer: AiWorkspaceComposerSlice;
  status: AiWorkspaceStatusSlice;
  revertBar?: ReactNode;
  isSidebarCollapsed: boolean;
  onToggleSidebar: (nextCollapsed: boolean) => void;
  headerTitle: string;
  headerSharedOwner: string | null;
};

export function AiDesktopWorkspaceView({
  history,
  thread,
  composer,
  status,
  revertBar,
  isSidebarCollapsed,
  onToggleSidebar,
  headerTitle,
  headerSharedOwner,
}: AiDesktopWorkspaceViewProps) {
  const isTabletViewport = useTabletViewport();
  const isTabletDrawerOpen = isTabletViewport && !isSidebarCollapsed;
  const threadAutoScroll = useAiSharedThreadAutoScroll(thread);
  const mainPanelRef = useRef<HTMLElement | null>(null);
  const sidePanelRef = useRef<HTMLElement | null>(null);
  const closeSidebarBtnRef = useRef<HTMLButtonElement | null>(null);
  const openSidebarBtnRef = useRef<HTMLButtonElement | null>(null);
  const wasTabletDrawerOpenRef = useRef(false);
  const suppressFocusRestoreRef = useRef(false);
  const composerDockRef = useRef<HTMLDivElement | null>(null);

  useLayoutEffect(() => {
    setElementInert(mainPanelRef.current, isTabletDrawerOpen);
    setElementInert(sidePanelRef.current, isSidebarCollapsed);

    if (isTabletDrawerOpen && !wasTabletDrawerOpenRef.current) {
      wasTabletDrawerOpenRef.current = true;
      (closeSidebarBtnRef.current ?? sidePanelRef.current)?.focus({ preventScroll: true });
    } else if (!isTabletDrawerOpen && wasTabletDrawerOpenRef.current) {
      wasTabletDrawerOpenRef.current = false;
      const shouldRestoreFocus = !suppressFocusRestoreRef.current;
      suppressFocusRestoreRef.current = false;
      if (shouldRestoreFocus && isSidebarCollapsed) {
        const externalDialog = Array.from(document.querySelectorAll('[role="dialog"]')).some(
          (node) => node !== sidePanelRef.current,
        );
        if (!externalDialog) {
          openSidebarBtnRef.current?.focus({ preventScroll: true });
        }
      }
    }

    return () => {
      setElementInert(mainPanelRef.current, false);
      setElementInert(sidePanelRef.current, false);
    };
  }, [isSidebarCollapsed, isTabletDrawerOpen]);

  useEffect(() => {
    if (!isTabletDrawerOpen) return undefined;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented) return;
      const externalDialog = Array.from(document.querySelectorAll('[role="dialog"]')).some(
        (node) => node !== sidePanelRef.current,
      );
      if (externalDialog) return;

      if (event.key === 'Escape') {
        event.preventDefault();
        onToggleSidebar(true);
        return;
      }

      if (event.key === 'Tab' && sidePanelRef.current) {
        const focusables = Array.from(
          sidePanelRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_DRAWER_SELECTOR),
        ).filter((node) => !node.hasAttribute('disabled'));
        if (focusables.length === 0) {
          event.preventDefault();
          sidePanelRef.current.focus({ preventScroll: true });
          return;
        }
        const first = focusables[0]!;
        const last = focusables[focusables.length - 1]!;
        const active = document.activeElement as HTMLElement | null;
        if (event.shiftKey) {
          if (!active || !sidePanelRef.current.contains(active) || active === first) {
            event.preventDefault();
            last.focus({ preventScroll: true });
          }
        } else if (!active || !sidePanelRef.current.contains(active) || active === last) {
          event.preventDefault();
          first.focus({ preventScroll: true });
        }
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isTabletDrawerOpen, onToggleSidebar]);

  useLayoutEffect(() => {
    const panel = mainPanelRef.current;
    const dock = composerDockRef.current;
    if (!panel || !dock) return undefined;

    const syncComposerHeight = () => {
      const measured = Math.ceil(dock.getBoundingClientRect().height);
      const effectiveHeight = measured > 0
        ? measured + DESKTOP_COMPOSER_BOTTOM_OFFSET_PX
        : DEFAULT_DESKTOP_COMPOSER_CLEARANCE_PX;
      panel.style.setProperty('--ai-composer-height', `${effectiveHeight}px`);
    };

    syncComposerHeight();
    const resizeObserver = typeof ResizeObserver === 'undefined'
      ? null
      : new ResizeObserver(syncComposerHeight);
    resizeObserver?.observe(dock);
    window.addEventListener('resize', syncComposerHeight);

    return () => {
      resizeObserver?.disconnect();
      window.removeEventListener('resize', syncComposerHeight);
      panel.style.removeProperty('--ai-composer-height');
    };
  }, []);

  return (
    <div className="ai-desktop-view">
      <AiDesktopConversationHistory
        conversations={history.conversations}
        isLoading={history.isLoading}
        activeConversationKey={history.activeConversationKey}
        runningConversationKeys={history.runningConversationKeys}
        waitingConversationKeys={history.waitingConversationKeys}
        updatingConversationId={history.updatingConversationId}
        isCollapsed={isSidebarCollapsed}
        isTabletDrawerOpen={isTabletDrawerOpen}
        panelRef={sidePanelRef}
        closeButtonRef={closeSidebarBtnRef}
        onToggleSidebar={onToggleSidebar}
        onStartNewConversation={() => {
          history.onStartNewConversation();
          if (isTabletViewport) {
            onToggleSidebar(true);
          }
        }}
        onSelectConversation={(conversationKey) => {
          history.onSelectConversation(conversationKey);
          if (isTabletViewport) {
            onToggleSidebar(true);
          }
        }}
        onChangeVisibility={history.onChangeVisibility}
        onDeleteConversation={history.onDeleteConversation}
        onOpenMemories={status.onOpenMemories ? () => {
          if (isTabletViewport) {
            suppressFocusRestoreRef.current = true;
            onToggleSidebar(true);
          }
          status.onOpenMemories?.();
        } : undefined}
      />
      {isTabletDrawerOpen ? (
        <div
          className="ai-tablet-sidebar-backdrop"
          aria-hidden="true"
          onClick={() => onToggleSidebar(true)}
        />
      ) : null}
      <section className="ai-main-panel" ref={mainPanelRef} aria-hidden={isTabletDrawerOpen || undefined}>
        <div className="ai-main-head">
          <div className="ai-hero-bar">
            <div className="ai-hero-bar-lead">
              {isSidebarCollapsed && (
                <button
                  ref={openSidebarBtnRef}
                  className="ai-sidebar-trigger-btn"
                  type="button"
                  title="展开侧边栏"
                  aria-label="展开侧边栏"
                  aria-expanded={false}
                  onClick={() => onToggleSidebar(false)}
                >
                  <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <rect x="3" y="3" width="18" height="18" rx="3" />
                    <line x1="9" y1="3" x2="9" y2="21" />
                  </svg>
                </button>
              )}
              <span className="ai-hero-bar-title">{headerTitle}</span>
              {headerSharedOwner !== null ? (
                <span className="ai-history-shared-badge">
                  {headerSharedOwner ? `家庭公开 · ${headerSharedOwner}` : '家庭公开'}
                </span>
              ) : null}
            </div>
            <div className="ai-workspace-header-actions">
              {isSidebarCollapsed && status.onOpenMemories ? (
                <button
                  className="ai-workspace-memory-trigger"
                  type="button"
                  onClick={status.onOpenMemories}
                  aria-label="管理小灶记住的事"
                >
                  小灶记住的事
                </button>
              ) : null}
              <button
                className={`ai-ready-pill ai-quality-trigger ${status.isAiUnavailable ? 'is-disabled' : ''}`}
                type="button"
                onClick={status.onOpenQualityDiagnostics}
                aria-label="查看 AI 使用情况"
                title="查看 AI 使用情况"
              >
                <span />
                {status.aiStatusLabel}
              </button>
            </div>
          </div>
          {revertBar}
        </div>
        <AiSharedThreadAndComposer
          variant="desktop"
          thread={thread}
          composer={composer}
          status={status}
          threadAutoScroll={threadAutoScroll}
          composerDockRef={composerDockRef}
        />
      </section>
    </div>
  );
}
