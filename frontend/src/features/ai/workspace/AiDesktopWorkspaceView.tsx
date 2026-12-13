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
  const threadAutoScroll = useAiSharedThreadAutoScroll(thread);
  const mainPanelRef = useRef<HTMLElement | null>(null);
  const composerDockRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!isTabletViewport || isSidebarCollapsed) return undefined;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      if (document.querySelector('[role="dialog"]')) return;
      onToggleSidebar(true);
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isSidebarCollapsed, isTabletViewport, onToggleSidebar]);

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
            onToggleSidebar(true);
          }
          status.onOpenMemories?.();
        } : undefined}
      />
      {isTabletViewport && !isSidebarCollapsed ? (
        <button
          type="button"
          className="ai-tablet-sidebar-backdrop"
          aria-label="收起历史会话栏"
          onClick={() => onToggleSidebar(true)}
        />
      ) : null}
      <section className="ai-main-panel" ref={mainPanelRef}>
        <div className="ai-main-head">
          <div className="ai-hero-bar">
            <div className="ai-hero-bar-lead">
              {isSidebarCollapsed && (
                <button
                  className="ai-sidebar-trigger-btn"
                  type="button"
                  title="展开侧边栏"
                  aria-label="展开侧边栏"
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
