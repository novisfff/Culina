import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { Avatar, OverlayCloseButton, WorkspaceOverlayFrame } from '../components/ui-kit';
import { useOnlineStatus } from '../hooks/useOnlineStatus';
import type { PrimaryTabKey } from './appNavigationModel';
import {
  appNotificationStatusLabel,
  formatAppNotificationTime,
  getCompletedDismissibleNotificationIds,
  groupAppNotifications,
  isExpandableAppNotification,
  type AppNotificationItem,
  type BackgroundTaskNotification,
} from './appNotificationModel';
import { DashboardIcon, ShellIcon, type ShellIconName } from './shellIcons';

export {
  groupAppNotifications,
  type AppNotificationGroup,
  type AppNotificationGroupKey,
  type AppNotificationItem,
  type BackgroundTaskNotification,
} from './appNotificationModel';

/** @deprecated Prefer PrimaryTabKey; retained for legacy workspace consumers. */
export type TabKey = 'home' | 'foods' | 'recipes' | 'ingredients' | 'logs' | 'ai' | 'family';

export const PRIMARY_NAV_ITEMS: ReadonlyArray<{
  key: PrimaryTabKey;
  label: string;
  icon: ShellIconName;
}> = [
  { key: 'home', label: '首页', icon: 'home' },
  { key: 'eat', label: '吃什么', icon: 'foods' },
  { key: 'ingredients', label: '食材', icon: 'ingredients' },
  { key: 'ai', label: 'AI', icon: 'ai' },
  { key: 'family', label: '家庭', icon: 'family' },
];

// Desktop keeps the information-oriented sidebar order. On phones, AI is the
// center primary action so the raised avatar aligns with the middle grid slot.
const MOBILE_PRIMARY_NAV_ITEMS = [
  PRIMARY_NAV_ITEMS[0]!,
  PRIMARY_NAV_ITEMS[1]!,
  PRIMARY_NAV_ITEMS[3]!,
  PRIMARY_NAV_ITEMS[2]!,
  PRIMARY_NAV_ITEMS[4]!,
] as const;

const MOBILE_VIEWPORT_HEIGHT_VAR = '--app-visual-viewport-height';
const MOBILE_VIEWPORT_TOP_VAR = '--app-visual-viewport-top';
const MOBILE_VIEWPORT_BOTTOM_INSET_VAR = '--app-visual-viewport-bottom-inset';
const MOBILE_VIEWPORT_LAYOUT_HEIGHT_VAR = '--app-visual-viewport-layout-height';
const MOBILE_KEYBOARD_OPEN_CLASS = 'app-mobile-keyboard-open';

function notificationSummary(attentionCount: number, activeCount: number, totalCount: number) {
  if (attentionCount > 0 && activeCount > 0) return `${attentionCount} 项需处理 · ${activeCount} 项进行中`;
  if (attentionCount > 0) return `${attentionCount} 项需处理`;
  if (activeCount > 0) return `${activeCount} 项进行中`;
  if (totalCount > 0) return `${totalCount} 条动态`;
  return '暂无动态';
}

function notificationSummaryTone(attentionCount: number, activeCount: number) {
  if (attentionCount > 0) return 'danger';
  if (activeCount > 0) return 'active';
  return 'quiet';
}

function viewportPixelValue(value: number) {
  return `${Math.max(0, Math.round(value))}px`;
}

function isTextEntryElement(element: Element | null) {
  if (!(element instanceof HTMLElement)) return false;
  if (element.isContentEditable) return true;
  return element.matches('input, textarea, select');
}

function syncMobileVisualViewportMetrics() {
  const root = document.documentElement;
  const visualViewport = window.visualViewport ?? null;
  const viewportHeight = visualViewport?.height ?? window.innerHeight;
  const viewportOffsetTop = visualViewport?.offsetTop ?? 0;
  const coveredBottom = Math.max(0, window.innerHeight - viewportHeight - viewportOffsetTop);
  const isKeyboardOpen = coveredBottom > 80 && isTextEntryElement(document.activeElement);
  const keyboardInset = isKeyboardOpen ? coveredBottom : 0;

  root.style.setProperty(MOBILE_VIEWPORT_HEIGHT_VAR, viewportPixelValue(viewportHeight));
  root.style.setProperty(MOBILE_VIEWPORT_TOP_VAR, viewportPixelValue(viewportOffsetTop));
  root.style.setProperty(MOBILE_VIEWPORT_BOTTOM_INSET_VAR, viewportPixelValue(keyboardInset));
  root.style.setProperty(MOBILE_VIEWPORT_LAYOUT_HEIGHT_VAR, viewportPixelValue(viewportHeight + keyboardInset));
  root.classList.toggle(MOBILE_KEYBOARD_OPEN_CLASS, isKeyboardOpen);
}

function useMobileVisualViewportMetrics(activeTab: PrimaryTabKey) {
  useEffect(() => {
    let frameId: number | null = null;
    const timeoutIds: number[] = [];
    const visualViewport = window.visualViewport ?? null;

    const scheduleSync = () => {
      if (frameId !== null) {
        window.cancelAnimationFrame(frameId);
      }
      frameId = window.requestAnimationFrame(() => {
        frameId = null;
        syncMobileVisualViewportMetrics();
      });
    };

    const scheduleKeyboardTransitionSync = () => {
      scheduleSync();
      timeoutIds.push(window.setTimeout(scheduleSync, 80));
      timeoutIds.push(window.setTimeout(scheduleSync, 260));
    };

    scheduleSync();
    window.addEventListener('resize', scheduleSync);
    window.addEventListener('orientationchange', scheduleSync);
    window.addEventListener('pageshow', scheduleSync);
    document.addEventListener('visibilitychange', scheduleSync);
    document.addEventListener('focusin', scheduleKeyboardTransitionSync);
    document.addEventListener('focusout', scheduleKeyboardTransitionSync);
    visualViewport?.addEventListener('resize', scheduleSync);
    visualViewport?.addEventListener('scroll', scheduleSync);

    return () => {
      if (frameId !== null) {
        window.cancelAnimationFrame(frameId);
      }
      timeoutIds.forEach((timeoutId) => window.clearTimeout(timeoutId));
      window.removeEventListener('resize', scheduleSync);
      window.removeEventListener('orientationchange', scheduleSync);
      window.removeEventListener('pageshow', scheduleSync);
      document.removeEventListener('visibilitychange', scheduleSync);
      document.removeEventListener('focusin', scheduleKeyboardTransitionSync);
      document.removeEventListener('focusout', scheduleKeyboardTransitionSync);
      visualViewport?.removeEventListener('resize', scheduleSync);
      visualViewport?.removeEventListener('scroll', scheduleSync);
      document.documentElement.classList.remove(MOBILE_KEYBOARD_OPEN_CLASS);
    };
  }, [activeTab]);
}

function OrientationLockScreen() {
  return (
    <section
      className="app-orientation-lock app-orientation-lock-portrait"
      aria-live="polite"
      aria-label="请竖屏使用 Culina"
    >
      <div className="app-orientation-card" role="status">
        <div className="app-orientation-visual" aria-hidden="true">
          <svg
            className="app-orientation-rotate-icon"
            viewBox="0 0 36 36"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
            focusable="false"
          >
            <rect x="11" y="5" width="14" height="24" rx="3" />
            <line x1="16.5" y1="25.5" x2="19.5" y2="25.5" />
            <path d="M5.5 14.5A12.5 12.5 0 0 1 11 7.2" strokeDasharray="2.5 2.5" />
            <path d="M30.5 21.5A12.5 12.5 0 0 1 25 28.8" />
            <polyline points="28.2 28.6 24.8 29 25.3 25.5" />
          </svg>
          <span className="app-orientation-brand-dot">
            <ShellIcon name="logo" />
          </span>
        </div>
        <div className="app-orientation-copy">
          <p>请竖屏使用 Culina</p>
          <strong>竖屏查看效果更好</strong>
          <span>手机端暂不支持横屏，转为竖屏后即可继续使用。</span>
          <span className="app-orientation-reassure">
            <span className="app-orientation-reassure-dot" aria-hidden="true" />
            旋转回竖屏将保留当前进度，无需重新操作
          </span>
        </div>
      </div>
    </section>
  );
}

export function AppNotificationCenter(props: {
  items: AppNotificationItem[];
  isLoading?: boolean;
  variant?: 'desktop' | 'sidebar' | 'mobileIcon';
  onDismissBackgroundTask?: (notificationId: string) => void;
  onDismissCompletedBackgroundTasks?: () => string[] | void;
  onRestoreDismissedBackgroundTasks?: (notificationIds: readonly string[]) => void;
  onRetryBackgroundTask?: (notificationId: string) => void;
  retryingBackgroundTaskId?: string | null;
}) {
  const [isOpen, setIsOpen] = useState(false);
  const [lastClearedIds, setLastClearedIds] = useState<string[]>([]);
  const [expandedIds, setExpandedIds] = useState<Set<string>>(() => new Set());
  const [sidebarPortalPos, setSidebarPortalPos] = useState<{ top: number; left: number } | null>(null);
  const titleId = useId();
  const centerRef = useRef<HTMLDivElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const mobileInitialFocusRef = useRef<HTMLElement | null>(null);
  const restoreFocusOnCloseRef = useRef(false);
  const variant = props.variant ?? 'desktop';
  const groups = groupAppNotifications(props.items);
  const visibleItems = groups.flatMap((group) => group.items);
  const attentionCount = groups.find((group) => group.key === 'needs_attention')?.items.length ?? 0;
  const activeCount = groups.find((group) => group.key === 'in_progress')?.items.length ?? 0;
  const badgeCount = attentionCount + activeCount;
  const hasItems = visibleItems.length > 0;
  const totalCount = visibleItems.length;
  const summaryTone = notificationSummaryTone(attentionCount, activeCount);
  const completedDismissibleIds = getCompletedDismissibleNotificationIds(props.items);
  const canClearCompleted =
    completedDismissibleIds.length > 0 &&
    Boolean(props.onDismissCompletedBackgroundTasks || props.onDismissBackgroundTask);

  const closePopover = useCallback((restoreFocus = false) => {
    restoreFocusOnCloseRef.current = restoreFocus;
    setLastClearedIds([]);
    setExpandedIds(new Set());
    setSidebarPortalPos(null);
    setIsOpen(false);
  }, []);

  const updateSidebarPortalPosition = useCallback(() => {
    if (!isOpen || variant !== 'sidebar') return;
    const trigger = triggerRef.current;
    if (!trigger) return;
    const triggerRect = trigger.getBoundingClientRect();
    const sidebarEl = trigger.closest<HTMLElement>('.sidebar-shell');
    const sidebarRect = sidebarEl?.getBoundingClientRect();
    const margin = 16;
    const viewportWidth = window.innerWidth;
    const viewportHeight = window.innerHeight;
    const popoverEl = popoverRef.current;
    const popoverWidth = popoverEl?.offsetWidth || Math.min(396, Math.max(280, viewportWidth - margin * 2));
    const popoverHeight = popoverEl?.offsetHeight || 360;
    const anchorRight = sidebarRect && sidebarRect.width > 0 ? sidebarRect.right : triggerRect.right;
    const preferredLeft = anchorRight + 12;
    const maxLeft = Math.max(margin, viewportWidth - popoverWidth - margin);
    const left = Math.round(Math.min(Math.max(margin, preferredLeft), maxLeft));
    const maxTop = Math.max(margin, viewportHeight - popoverHeight - margin);
    const top = Math.round(Math.min(Math.max(margin, triggerRect.top), maxTop));
    setSidebarPortalPos((prev) => (prev && prev.top === top && prev.left === left ? prev : { top, left }));
  }, [isOpen, variant]);

  const handleClearCompleted = useCallback(() => {
    const targetIds = getCompletedDismissibleNotificationIds(props.items);
    if (targetIds.length === 0) return;
    if (props.onDismissCompletedBackgroundTasks) {
      const cleared = props.onDismissCompletedBackgroundTasks();
      if (Array.isArray(cleared) && cleared.length > 0 && props.onRestoreDismissedBackgroundTasks) {
        setLastClearedIds(cleared);
      } else {
        setLastClearedIds([]);
      }
      return;
    }
    targetIds.forEach((id) => props.onDismissBackgroundTask?.(id));
    setLastClearedIds([]);
  }, [props]);

  const handleUndoClear = useCallback(() => {
    if (lastClearedIds.length === 0) return;
    props.onRestoreDismissedBackgroundTasks?.(lastClearedIds);
    setLastClearedIds([]);
  }, [lastClearedIds, props]);

  const toggleExpanded = useCallback((notificationId: string) => {
    setExpandedIds((current) => {
      const next = new Set(current);
      if (next.has(notificationId)) {
        next.delete(notificationId);
      } else {
        next.add(notificationId);
      }
      return next;
    });
  }, []);

  useLayoutEffect(() => {
    if (isOpen) {
      if (variant === 'sidebar') {
        updateSidebarPortalPosition();
      }
      const firstAction =
        popoverRef.current?.querySelector<HTMLElement>('.app-notification-row-actions button:not(:disabled)') ??
        popoverRef.current?.querySelector<HTMLElement>('.app-notification-list button:not(:disabled)') ??
        popoverRef.current?.querySelector<HTMLElement>('.app-notification-undo-btn:not(:disabled)');
      const focusTarget = firstAction ?? popoverRef.current;
      mobileInitialFocusRef.current = focusTarget;
      focusTarget?.focus({ preventScroll: true });
      return;
    }

    mobileInitialFocusRef.current = null;
    if (restoreFocusOnCloseRef.current) {
      restoreFocusOnCloseRef.current = false;
      triggerRef.current?.focus({ preventScroll: true });
    }
  }, [isOpen, updateSidebarPortalPosition, variant]);

  useEffect(() => {
    if (!isOpen || variant !== 'sidebar') return;

    updateSidebarPortalPosition();
    window.addEventListener('resize', updateSidebarPortalPosition);
    window.addEventListener('scroll', updateSidebarPortalPosition, { capture: true, passive: true });

    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(updateSidebarPortalPosition);
      if (popoverRef.current) {
        observer.observe(popoverRef.current);
      }
      const sidebarEl = triggerRef.current?.closest<HTMLElement>('.sidebar-shell');
      if (sidebarEl) {
        observer.observe(sidebarEl);
      }
    }

    return () => {
      window.removeEventListener('resize', updateSidebarPortalPosition);
      window.removeEventListener('scroll', updateSidebarPortalPosition, { capture: true });
      observer?.disconnect();
    };
  }, [isOpen, updateSidebarPortalPosition, variant]);

  useEffect(() => {
    if (!isOpen || variant === 'mobileIcon') return;

    function isInsideCenter(target: EventTarget | null) {
      return target instanceof Node && Boolean(centerRef.current?.contains(target) || popoverRef.current?.contains(target));
    }

    function handlePointerDown(event: PointerEvent) {
      if (!isInsideCenter(event.target)) {
        closePopover();
      }
    }

    function handleFocusIn(event: FocusEvent) {
      if (!isInsideCenter(event.target)) {
        closePopover();
      }
    }

    function handleKeyDown(event: globalThis.KeyboardEvent) {
      if (event.key === 'Escape') {
        closePopover(true);
      }
    }

    document.addEventListener('pointerdown', handlePointerDown);
    document.addEventListener('focusin', handleFocusIn);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown);
      document.removeEventListener('focusin', handleFocusIn);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [closePopover, isOpen, variant]);

  const popoverClassName = [
    'app-notification-popover',
    variant === 'mobileIcon' ? 'mobile-notification-popover' : '',
    variant === 'sidebar' ? 'sidebar-notification-popover-portal' : '',
  ]
    .filter(Boolean)
    .join(' ');

  const popover = (
    <div
      ref={popoverRef}
      className={popoverClassName}
      style={
        variant === 'sidebar' && sidebarPortalPos
          ? { top: `${sidebarPortalPos.top}px`, left: `${sidebarPortalPos.left}px` }
          : undefined
      }
      data-workspace-overlay-panel={variant === 'mobileIcon' ? 'true' : undefined}
      role="dialog"
      aria-label="通知"
      tabIndex={-1}
    >
      {variant === 'mobileIcon' && (
        <div className="app-notification-mobile-handle-bar" aria-hidden="true">
          <span className="app-notification-mobile-handle" />
        </div>
      )}
      <div className="app-notification-popover-head">
        <div className="app-notification-head-copy">
          <strong id={titleId}>通知</strong>
          <span className={`app-notification-summary tone-${summaryTone}`} role="status" aria-live="polite">
            {notificationSummary(attentionCount, activeCount, totalCount)}
          </span>
        </div>
        <div className="app-notification-head-actions">
          {canClearCompleted && (
            <button
              className="app-notification-clear-all"
              type="button"
              onClick={handleClearCompleted}
              aria-label={`一键清理 ${completedDismissibleIds.length} 条已完成通知`}
              title="一键清理正常已完成的通知"
            >
              <DashboardIcon name="clear" />
              <span>一键清理</span>
            </button>
          )}
          <OverlayCloseButton
            surface="light"
            edgeAlign="header"
            className="app-notification-close-btn"
            aria-label="关闭通知"
            onClick={() => closePopover(true)}
          />
        </div>
      </div>
      <div className="app-notification-body">
        {lastClearedIds.length > 0 && props.onRestoreDismissedBackgroundTasks && (
          <div className="app-notification-undo-bar" role="status" aria-live="polite">
            <span>已清理 {lastClearedIds.length} 条已完成通知</span>
            <button
              className="app-notification-undo-btn"
              type="button"
              onClick={handleUndoClear}
            >
              撤销
            </button>
          </div>
        )}
        {props.isLoading ? (
          <p className="app-notification-empty app-notification-loading">正在加载通知…</p>
        ) : hasItems ? (
          <div className="app-notification-list">
            {groups.map((group) => (
              <section className="app-notification-group" key={group.key} aria-labelledby={`notification-${group.key}`}>
                <div className="app-notification-group-head">
                  <span className="app-notification-group-label">
                    <span className={`app-notification-group-dot is-${group.key}`} aria-hidden="true" />
                    <h3 className="app-notification-group-title" id={`notification-${group.key}`}>{group.label}</h3>
                    <span className="app-notification-group-count">{group.items.length}</span>
                  </span>
                </div>
                <div className="app-notification-group-list">
                  {group.items.map((item) => {
                    const isRetrying = props.retryingBackgroundTaskId === item.notification_id;
                    const canRetry = item.can_retry && Boolean(props.onRetryBackgroundTask);
                    const canDismiss = item.can_dismiss && Boolean(props.onDismissBackgroundTask);
                    const showDismissButton = canDismiss || (canRetry && item.can_dismiss);
                    const statusClass = `status-${item.status}`;
                    const rowIcon = item.status === 'failed' ? 'bell' : item.status === 'succeeded' ? 'check' : 'circle';
                    const statusLabel = appNotificationStatusLabel(item);
                    const relativeTime = formatAppNotificationTime(item.occurred_at);
                    const canExpand = isExpandableAppNotification(item);
                    const isExpanded = canExpand && expandedIds.has(item.notification_id);

                    const titleBlock = (
                      <span className="app-notification-row-title">
                        <strong title={item.title}>{item.title}</strong>
                      </span>
                    );

                    const metaBlock = (
                      <>
                        <p className="app-notification-row-meta" title={item.description}>
                          <em className={`app-notification-inline-status is-${item.status}`}>{statusLabel}</em>
                          <span className="app-notification-meta-sep" aria-hidden="true">·</span>
                          {relativeTime && (
                            <>
                              <time className="app-notification-row-time" dateTime={item.occurred_at ?? undefined}>
                                {relativeTime}
                              </time>
                              <span className="app-notification-meta-sep" aria-hidden="true">·</span>
                            </>
                          )}
                          {item.description}
                        </p>
                        {canExpand && (
                          <span className="app-notification-expand-hint" aria-hidden="true">
                            {isExpanded ? '收起 ▴' : '展开全文 ▾'}
                          </span>
                        )}
                      </>
                    );

                    const actionsBlock = (canRetry || showDismissButton) ? (
                      <span className="app-notification-row-actions">
                        {canRetry && (
                          <button
                            className={`app-notification-retry${isRetrying ? ' is-retrying' : ''}`}
                            type="button"
                            onClick={(event) => {
                              event.stopPropagation();
                              setLastClearedIds([]);
                              props.onRetryBackgroundTask?.(item.notification_id);
                            }}
                            disabled={isRetrying}
                            aria-label={isRetrying ? `正在重试${item.title}` : `重试${item.title}`}
                            aria-busy={isRetrying}
                            title={isRetrying ? '重试中' : '重试'}
                          >
                            <span className="app-notification-retry-pill" aria-hidden="true">
                              <DashboardIcon name="refresh" />
                            </span>
                          </button>
                        )}
                        {showDismissButton && (
                          <button
                            className="app-notification-clear"
                            type="button"
                            onClick={(event) => {
                              event.stopPropagation();
                              setLastClearedIds([]);
                              props.onDismissBackgroundTask?.(item.notification_id);
                            }}
                            aria-label={`清除${item.title}通知`}
                            title="清除"
                          >
                            <DashboardIcon name="x" />
                          </button>
                        )}
                      </span>
                    ) : null;

                    return (
                      <div
                        key={item.notification_id}
                        className={`app-notification-row ${statusClass}${isExpanded ? ' is-expanded' : ''}`}
                      >
                        <span className="app-notification-row-icon" aria-hidden="true">
                          <DashboardIcon name={rowIcon} />
                        </span>
                        {canExpand ? (
                          <button
                            className={
                              isExpanded
                                ? 'app-notification-copy-btn app-notification-expanded-body'
                                : 'app-notification-copy-btn'
                            }
                            type="button"
                            aria-expanded={isExpanded}
                            aria-label={isExpanded ? `收起${item.title}详情` : `展开${item.title}全文`}
                            onClick={() => toggleExpanded(item.notification_id)}
                          >
                            {titleBlock}
                            {metaBlock}
                          </button>
                        ) : (
                          <span className="app-notification-row-copy">
                            {titleBlock}
                            {metaBlock}
                          </span>
                        )}
                        {actionsBlock}
                      </div>
                    );
                  })}
                </div>
              </section>
            ))}
          </div>
        ) : (
          <div className="app-notification-empty">
            <span className="app-notification-empty-icon" aria-hidden="true">
              <DashboardIcon name={lastClearedIds.length > 0 ? 'check' : 'bell'} />
            </span>
            <strong>{lastClearedIds.length > 0 ? '通知已清理干净' : '当前没有通知'}</strong>
            <p>图片生成与搜索索引动态会实时同步到这里。</p>
          </div>
        )}
      </div>
    </div>
  );

  return (
    <div
      ref={centerRef}
      className={
        variant === 'mobileIcon'
          ? 'app-notification-center mobile-notification-center'
          : variant === 'sidebar'
            ? 'app-notification-center sidebar-notification-center'
            : 'app-notification-center'
      }
    >
      <button
        ref={triggerRef}
        className={badgeCount > 0 ? 'app-notification-trigger is-active' : 'app-notification-trigger'}
        type="button"
        onClick={() => setIsOpen((current) => !current)}
        aria-expanded={isOpen}
        aria-label={(() => {
          if (badgeCount <= 0) {
            return '查看通知';
          }
          const parts: string[] = [];
          if (attentionCount > 0) {
            parts.push(`${attentionCount} 项需要处理`);
          }
          if (activeCount > 0) {
            parts.push(`${activeCount} 项进行中`);
          }
          return `查看通知，${parts.join('，')}`;
        })()}
      >
        <span className="app-notification-icon" aria-hidden="true">
          <DashboardIcon name="bell" />
          {badgeCount > 0 && (
            <span className="app-notification-count">{badgeCount > 99 ? '99+' : badgeCount}</span>
          )}
        </span>
        {variant !== 'mobileIcon' && <strong>通知</strong>}
      </button>
      {isOpen && (variant === 'mobileIcon'
        ? (
            <WorkspaceOverlayFrame
              portal
              labelledBy={titleId}
              initialFocusRef={mobileInitialFocusRef}
              restoreFocusTo={triggerRef.current}
              rootClassName="app-notification-mobile-overlay-root"
              backdropClassName="app-notification-mobile-backdrop"
              onClose={() => closePopover(true)}
            >
              {popover}
            </WorkspaceOverlayFrame>
          )
        : variant === 'sidebar' && typeof document !== 'undefined'
          ? createPortal(popover, document.body)
          : popover)}
    </div>
  );
}

type AppShellProps = {
  activeTab: PrimaryTabKey;
  isPhoneViewport?: boolean;
  sidebarCollapsed: boolean;
  familyName: string;
  familyMotto: string;
  familyLocation: string;
  familyMemberLabel: string;
  familyActivityLabel: string;
  userName: string;
  userSeed: string;
  userImageUrl?: string;
  userMeta: string;
  userNote: string;
  notice?: ReactNode;
  notifications?: AppNotificationItem[];
  notificationsLoading?: boolean;
  onDismissBackgroundTask?: (notificationId: string) => void;
  onDismissCompletedBackgroundTasks?: () => string[] | void;
  onRestoreDismissedBackgroundTasks?: (notificationIds: readonly string[]) => void;
  onRetryBackgroundTask?: (notificationId: string) => void;
  retryingBackgroundTaskId?: string | null;
  children: ReactNode;
  onTabChange: (tab: PrimaryTabKey) => void;
  onToggleSidebar: () => void;
  onOpenProfile: () => void;
  onLogout: () => void;
};

export function AppShell({
  activeTab,
  isPhoneViewport = false,
  sidebarCollapsed,
  familyName,
  familyMotto,
  familyLocation,
  familyMemberLabel,
  familyActivityLabel,
  userName,
  userSeed,
  userImageUrl,
  userMeta,
  userNote,
  notice,
  notifications = [],
  notificationsLoading = false,
  onDismissBackgroundTask,
  onDismissCompletedBackgroundTasks,
  onRestoreDismissedBackgroundTasks,
  onRetryBackgroundTask,
  retryingBackgroundTaskId,
  children,
  onTabChange,
  onToggleSidebar,
  onOpenProfile,
  onLogout,
}: AppShellProps) {
  const isAiActive = activeTab === 'ai';
  const isOnline = useOnlineStatus();
  useMobileVisualViewportMetrics(activeTab);

  return (
    <div className={isAiActive ? 'app-shell app-shell-ai' : 'app-shell'}>
      <OrientationLockScreen />
      {notice}
      <div className={sidebarCollapsed ? 'app-frame sidebar-collapsed' : 'app-frame sidebar-expanded'}>
        {!isPhoneViewport && (
        <aside className="sidebar-shell card">
          <div className="sidebar-top">
            <div className="sidebar-brand">
              <div className="sidebar-brand-row">
                <div className="sidebar-mark">
                  <ShellIcon name="logo" />
                </div>
                <div className="sidebar-brand-copy">
                  <strong>Culina</strong>
                  <span>家庭厨房工作台</span>
                </div>
                <div className="sidebar-brand-actions">
                  <AppNotificationCenter
                    items={notifications}
                    isLoading={notificationsLoading}
                    variant="sidebar"
                    onDismissBackgroundTask={onDismissBackgroundTask}
                    onDismissCompletedBackgroundTasks={onDismissCompletedBackgroundTasks}
                    onRestoreDismissedBackgroundTasks={onRestoreDismissedBackgroundTasks}
                    onRetryBackgroundTask={onRetryBackgroundTask}
                    retryingBackgroundTaskId={retryingBackgroundTaskId}
                  />
                  <button
                    className="sidebar-toggle"
                    type="button"
                    onClick={onToggleSidebar}
                    aria-label={sidebarCollapsed ? '展开侧边栏' : '收起侧边栏'}
                    title={sidebarCollapsed ? '展开侧边栏' : '收起侧边栏'}
                  >
                    <ShellIcon name={sidebarCollapsed ? 'panel-open' : 'panel-close'} />
                  </button>
                </div>
              </div>
              <div className="sidebar-family">
                <div className="sidebar-family-title">
                  <h2>{familyName}</h2>
                </div>
                <p className="subtle">{familyMotto}</p>
                <div className="sidebar-family-meta" aria-label="家庭信息">
                  <span>
                    <DashboardIcon name="map-pin" />
                    {familyLocation}
                  </span>
                  <span>
                    <DashboardIcon name="family" />
                    {familyMemberLabel}
                  </span>
                  <span className="sidebar-family-meta-active">
                    <DashboardIcon name="check" />
                    {familyActivityLabel}
                  </span>
                </div>
              </div>
            </div>

            <nav className="sidebar-nav" aria-label="侧边导航">
              {PRIMARY_NAV_ITEMS.map((item) => (
                <button
                  key={item.key}
                  className={activeTab === item.key ? 'sidebar-nav-item active' : 'sidebar-nav-item'}
                  type="button"
                  onClick={() => onTabChange(item.key)}
                  aria-label={item.label}
                  aria-current={activeTab === item.key ? 'page' : undefined}
                  title={item.label}
                >
                  <span className="sidebar-icon">
                    <ShellIcon name={item.icon} />
                  </span>
                  <span className="sidebar-label">{item.label}</span>
                </button>
              ))}
            </nav>
          </div>

          <div className="sidebar-footer">
            <button
              className="current-user-card sidebar-user-card"
              type="button"
              onClick={onOpenProfile}
              aria-label="编辑个人信息"
              title="编辑个人信息"
            >
              <span className="sidebar-user-settings" aria-hidden="true">
                <DashboardIcon name="more" />
              </span>
              <div className="sidebar-user-main">
                <Avatar label={userName} seed={userSeed} imageUrl={userImageUrl} large={!sidebarCollapsed} />
                {!sidebarCollapsed && (
                  <div className="sidebar-user-copy">
                    <strong>{userName}</strong>
                    <p className="subtle">{userMeta}</p>
                    <p className="sidebar-user-note">{userNote}</p>
                  </div>
                )}
              </div>
            </button>
            <button className="ghost-button sidebar-logout" type="button" onClick={onLogout} title="退出登录">
              <span className="sidebar-logout-icon">
                <ShellIcon name="logout" />
              </span>
              <span className="sidebar-logout-label">退出登录</span>
            </button>
          </div>
        </aside>
        )}

        <div className={isAiActive ? 'app-content app-content-ai' : 'app-content'}>
          {!isOnline && (
            <div
              className={
                isAiActive
                  ? (isPhoneViewport
                      ? 'app-offline-banner app-offline-banner-floating'
                      : 'app-offline-banner app-offline-banner-ai')
                  : 'app-offline-banner'
              }
              role="status"
              aria-live="polite"
            >
              <span className="app-offline-banner-dot" aria-hidden="true" />
              <span>当前处于离线查看模式，可查看最近同步的购物清单与菜谱；新增或修改需联网后提交</span>
            </div>
          )}
          {children}
        </div>
      </div>
      {isPhoneViewport && activeTab !== 'ai' && (
        <nav className="mobile-bottom-nav" aria-label="底部导航">
          {MOBILE_PRIMARY_NAV_ITEMS.map((item) => {
            const isActive = activeTab === item.key;
            const isAiTab = item.key === 'ai';
            return (
              <button
                key={item.key}
                className={`mobile-bottom-nav-item${isActive ? ' active' : ''}${isAiTab ? ' mobile-bottom-nav-ai-item' : ''}`}
                type="button"
                onClick={() => onTabChange(item.key)}
                aria-current={isActive ? 'page' : undefined}
              >
                {isAiTab ? (
                  <span className="mobile-bottom-nav-ai-avatar" aria-hidden="true">
                    <img src="/assets/ai-tab-chef-bot-active.webp" alt="" />
                  </span>
                ) : (
                  <span>
                    <ShellIcon name={item.icon} />
                  </span>
                )}
                <strong>{item.label}</strong>
              </button>
            );
          })}
        </nav>
      )}
    </div>
  );
}
