// @vitest-environment jsdom

import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { screen, within } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import {
  AppNotificationCenter,
  AppShell,
  groupAppNotifications,
  type BackgroundTaskNotification,
} from './AppShell';
import {
  formatAppNotificationTime,
  getCompletedDismissibleNotificationIds,
  isExpandableAppNotification,
} from './appNotificationModel';
import type { PrimaryTabKey } from './appNavigationModel';

const actEnvironment = globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean };
const previousActEnvironment = actEnvironment.IS_REACT_ACT_ENVIRONMENT;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

function failedImageJob(overrides: Partial<BackgroundTaskNotification> = {}): BackgroundTaskNotification {
  return {
    notification_id: 'image:image-job-failed',
    kind: 'background_task',
    task_kind: 'image',
    status: 'failed',
    title: '板栗烧鸡的菜谱图片生成',
    description: '生成失败，可以直接重试',
    can_retry: true,
    can_dismiss: true,
    error_code: null,
    occurred_at: '2026-07-11T10:05:00.000Z',
    ...overrides,
  };
}

function job(
  status: BackgroundTaskNotification['status'],
  overrides: Partial<BackgroundTaskNotification> = {},
): BackgroundTaskNotification {
  const baseId = overrides.notification_id ?? `image:job-${status}`;
  const isActive = status === 'queued' || status === 'running';
  return {
    notification_id: baseId,
    kind: 'background_task',
    task_kind: overrides.task_kind ?? 'image',
    status,
    title: overrides.title ?? `${status} job`,
    description: overrides.description ?? status,
    can_retry: status === 'failed',
    can_dismiss: status === 'failed' || status === 'succeeded',
    error_code: overrides.error_code ?? null,
    occurred_at: overrides.occurred_at ?? (isActive ? '2026-07-11T10:00:00.000Z' : '2026-07-11T10:05:00.000Z'),
    ...overrides,
  };
}

function renderNotificationCenter(props: Parameters<typeof AppNotificationCenter>[0]) {
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
  act(() => {
    root?.render(<AppNotificationCenter {...props} />);
  });
  return container;
}

function renderAppShell(
  children: React.ReactNode,
  activeTab: PrimaryTabKey = 'home',
  isPhoneViewport = false,
) {
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
  act(() => {
    root?.render(
      <AppShell
        activeTab={activeTab}
        isPhoneViewport={isPhoneViewport}
        sidebarCollapsed={false}
        familyName="今天家"
        familyMotto="好好吃饭"
        familyLocation="上海"
        familyMemberLabel="3 人"
        familyActivityLabel="今天有记录"
        userName="小李"
        userSeed="user"
        userMeta="管理员"
        userNote="负责今日晚餐"
        onTabChange={() => undefined}
        onToggleSidebar={() => undefined}
        onOpenProfile={() => undefined}
        onLogout={() => undefined}
      >
        {children}
      </AppShell>,
    );
  });
  return container;
}

function mockVisualViewport({ height, offsetTop }: { height: number; offsetTop: number }) {
  const originalDescriptor = Object.getOwnPropertyDescriptor(window, 'visualViewport');
  const viewport = new EventTarget() as VisualViewport;
  Object.defineProperties(viewport, {
    height: { value: height, writable: true, configurable: true },
    offsetTop: { value: offsetTop, writable: true, configurable: true },
    width: { value: 390, writable: true, configurable: true },
    offsetLeft: { value: 0, writable: true, configurable: true },
    pageLeft: { value: 0, writable: true, configurable: true },
    pageTop: { value: 0, writable: true, configurable: true },
    scale: { value: 1, writable: true, configurable: true },
  });
  Object.defineProperty(window, 'visualViewport', { value: viewport, configurable: true });

  return {
    viewport,
    setMetrics(nextMetrics: { height: number; offsetTop: number }) {
      Object.defineProperties(viewport, {
        height: { value: nextMetrics.height, writable: true, configurable: true },
        offsetTop: { value: nextMetrics.offsetTop, writable: true, configurable: true },
      });
    },
    restore() {
      if (originalDescriptor) {
        Object.defineProperty(window, 'visualViewport', originalDescriptor);
      } else {
        delete (window as unknown as Record<string, unknown>).visualViewport;
      }
    },
  };
}

function click(element: Element | null) {
  expect(element).not.toBeNull();
  act(() => {
    element?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
  });
}

beforeAll(() => {
  actEnvironment.IS_REACT_ACT_ENVIRONMENT = true;
});

afterAll(() => {
  actEnvironment.IS_REACT_ACT_ENVIRONMENT = previousActEnvironment;
});

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  document.body.replaceChildren();
  document.documentElement.classList.remove('app-mobile-keyboard-open');
  document.documentElement.style.removeProperty('--app-visual-viewport-height');
  document.documentElement.style.removeProperty('--app-visual-viewport-top');
  document.documentElement.style.removeProperty('--app-visual-viewport-bottom-inset');
  document.documentElement.style.removeProperty('--app-visual-viewport-layout-height');
  root = null;
  container = null;
});

describe('AppNotificationCenter', () => {
  it('shows a retry action for failed image jobs', () => {
    const onRetryBackgroundTask = vi.fn();
    const view = renderNotificationCenter({
      items: [failedImageJob()],
      onRetryBackgroundTask,
    });

    click(view.querySelector('.app-notification-trigger'));

    expect(view.textContent).toContain('板栗烧鸡的菜谱图片生成');
    expect(view.textContent).toContain('失败');
    expect(view.textContent).not.toContain('失败，可重试');
    const retryButton = view.querySelector<HTMLButtonElement>('.app-notification-retry');
    expect(retryButton?.textContent).toBe('');
    expect(retryButton?.getAttribute('aria-label')).toBe('重试板栗烧鸡的菜谱图片生成');
    expect(retryButton?.getAttribute('title')).toBe('重试');
    const clearButton = view.querySelector<HTMLButtonElement>('.app-notification-clear');
    expect(clearButton?.textContent).toBe('');
    expect(clearButton?.getAttribute('aria-label')).toBe('清除板栗烧鸡的菜谱图片生成通知');
    expect(clearButton?.getAttribute('title')).toBe('清除');
    click(retryButton ?? null);

    expect(onRetryBackgroundTask).toHaveBeenCalledWith('image:image-job-failed');
  });

  it('shows a search index task in the same notification list', () => {
    const onRetryBackgroundTask = vi.fn();
    const view = renderNotificationCenter({
      items: [
        failedImageJob({
          notification_id: 'search-index:job-1',
          task_kind: 'search_index',
          title: '酱油的食材索引更新',
          description: '索引更新失败，可以直接重试',
        }),
      ],
      onRetryBackgroundTask,
    });

    click(view.querySelector('.app-notification-trigger'));

    expect(view.textContent).toContain('通知');
    expect(view.textContent).toContain('酱油的食材索引更新');
    const retryButton = view.querySelector<HTMLButtonElement>('.app-notification-retry');
    click(retryButton ?? null);

    expect(onRetryBackgroundTask).toHaveBeenCalledWith('search-index:job-1');
  });

  it('keeps mobile failed notifications compact inline and expands long error details on tap', () => {
    const view = renderNotificationCenter({
      items: [
        failedImageJob({
          title: '好欢螺柳州螺蛳粉（加辣加臭双倍酸笋腐竹版）的菜谱图片生成',
          description: '模型服务返回 429 速率受限，当前家庭本月图像生成配额已达上限，请前往家庭模型设置调整额度后再重试',
        }),
      ],
      variant: 'mobileIcon',
      onRetryBackgroundTask: vi.fn(),
      onDismissBackgroundTask: vi.fn(),
    });

    click(view.querySelector('.app-notification-trigger'));

    const row = document.body.querySelector('.mobile-notification-popover .app-notification-row');
    expect(row).not.toBeNull();
    expect(row).not.toHaveClass('is-expanded');
    expect(row?.textContent).toContain('展开全文');

    const expandButton = row?.querySelector<HTMLButtonElement>('.app-notification-copy-btn');
    expect(expandButton?.getAttribute('aria-expanded')).toBe('false');
    click(expandButton ?? null);

    const expandedRow = document.body.querySelector('.mobile-notification-popover .app-notification-row');
    expect(expandedRow).toHaveClass('is-expanded');
    expect(expandedRow?.querySelector('.app-notification-expanded-body')).not.toBeNull();
    expect(expandedRow?.querySelectorAll('button[aria-expanded="true"]')).toHaveLength(1);
    expect(expandedRow?.textContent).toContain('收起');

    // Clicking again collapses back to compact row
    click(expandedRow?.querySelector('.app-notification-expanded-body') ?? null);
    expect(document.body.querySelector('.mobile-notification-popover .app-notification-row')).not.toHaveClass('is-expanded');
  });

  it('closes the popover on Escape and outside click', () => {
    const view = renderNotificationCenter({ items: [failedImageJob()] });
    const outsideButton = document.createElement('button');
    outsideButton.type = 'button';
    outsideButton.textContent = '页面其他位置';
    document.body.append(outsideButton);

    click(view.querySelector('.app-notification-trigger'));
    act(() => document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
    expect(view.querySelector('.app-notification-popover')).toBeNull();

    click(view.querySelector('.app-notification-trigger'));
    act(() => outsideButton.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true })));
    expect(view.querySelector('.app-notification-popover')).toBeNull();
  });

  it('renders the mobile popover outside the topbar stacking context', () => {
    const view = renderNotificationCenter({ items: [failedImageJob()], variant: 'mobileIcon' });

    click(view.querySelector('.app-notification-trigger'));

    const popover = document.body.querySelector('.mobile-notification-popover');
    expect(popover).not.toBeNull();
    expect(view.querySelector('.mobile-notification-popover')).toBeNull();
  });

  it('moves focus into the mobile portal and restores its trigger after Escape', () => {
    const view = renderNotificationCenter({
      items: [failedImageJob()],
      variant: 'mobileIcon',
      onRetryBackgroundTask: vi.fn(),
    });
    const trigger = view.querySelector<HTMLButtonElement>('.app-notification-trigger');
    expect(trigger).not.toBeNull();

    act(() => trigger?.focus());
    click(trigger);

    const retry = document.body.querySelector<HTMLButtonElement>('[aria-label="重试板栗烧鸡的菜谱图片生成"]');
    expect(document.activeElement).toBe(retry);

    act(() => document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
    expect(document.activeElement).toBe(trigger);
  });

  it('closes via the unified header close button without dismissing notifications', () => {
    const onDismissBackgroundTask = vi.fn();
    const view = renderNotificationCenter({
      items: [failedImageJob()],
      onDismissBackgroundTask,
    });
    const trigger = view.querySelector<HTMLButtonElement>('.app-notification-trigger');
    click(trigger);

    const closeButton = view.querySelector<HTMLButtonElement>('.app-notification-close-btn');
    expect(closeButton).not.toBeNull();
    expect(closeButton?.className).toContain('ui-overlay-close-btn');
    expect(closeButton?.getAttribute('aria-label')).toBe('关闭通知');

    click(closeButton);
    expect(view.querySelector('.app-notification-popover')).toBeNull();
    expect(onDismissBackgroundTask).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(trigger);
  });

  it('portals the sidebar notification popover to document.body outside sidebar stacking context', () => {
    const view = renderNotificationCenter({
      items: [failedImageJob()],
      variant: 'sidebar',
    });

    click(view.querySelector('.app-notification-trigger'));

    const portalPopover = document.body.querySelector<HTMLElement>('.sidebar-notification-popover-portal');
    expect(portalPopover).not.toBeNull();
    expect(view.querySelector('.sidebar-notification-popover-portal')).toBeNull();
    expect(portalPopover?.querySelector('.app-notification-close-btn')).not.toBeNull();

    click(portalPopover?.querySelector('.app-notification-close-btn') ?? null);
    expect(document.body.querySelector('.sidebar-notification-popover-portal')).toBeNull();
  });

  it('wraps mobile notifications in WorkspaceOverlayFrame bottom sheet with scroll lock and backdrop close', () => {
    const view = renderNotificationCenter({
      items: [failedImageJob()],
      variant: 'mobileIcon',
      onRetryBackgroundTask: vi.fn(),
    });
    const trigger = view.querySelector<HTMLButtonElement>('.app-notification-trigger');

    click(trigger);

    const overlayRoot = document.body.querySelector('.workspace-overlay-root.app-notification-mobile-overlay-root');
    const sheet = document.body.querySelector('.mobile-notification-popover');
    const backdrop = document.body.querySelector<HTMLElement>('.app-notification-mobile-backdrop');
    expect(overlayRoot).not.toBeNull();
    expect(sheet?.getAttribute('aria-modal')).toBe('true');
    expect(sheet?.querySelector('.app-notification-mobile-handle-bar')).not.toBeNull();
    expect(sheet?.querySelector('.app-notification-close-btn')).not.toBeNull();
    expect(document.body.style.overflow).toBe('hidden');

    click(backdrop);
    expect(document.body.querySelector('.mobile-notification-popover')).toBeNull();
    expect(document.body.style.overflow).toBe('');
    expect(document.activeElement).toBe(trigger);
  });

  it('does not show a badge when only successful jobs exist', () => {
    const view = renderNotificationCenter({
      items: [job('succeeded', { notification_id: 'image:success-1', title: '成功图片生成', occurred_at: '2026-07-11T12:01:00.000Z' })],
    });

    expect(view.querySelector('.app-notification-count')).toBeNull();
    expect(view.querySelector('.app-notification-trigger')?.getAttribute('aria-label')).toBe('查看通知');
  });

  it('badges attention and active items and renders fixed group headings', () => {
    const view = renderNotificationCenter({
      items: [
        job('succeeded', { notification_id: 'image:success-1', title: '成功 1' }),
        job('running', { notification_id: 'image:running-1', title: '进行中 1' }),
        job('queued', { notification_id: 'search-index:queued-1', task_kind: 'search_index', title: '排队索引' }),
        job('failed', { notification_id: 'image:failed-1', title: '失败 1' }),
      ],
    });

    expect(view.querySelector('.app-notification-count')?.textContent).toBe('3');
    expect(view.querySelector('.app-notification-trigger')?.getAttribute('aria-label')).toBe('查看通知，1 项需要处理，2 项进行中');

    click(view.querySelector('.app-notification-trigger'));
    const popover = view.querySelector('.app-notification-popover');
    expect(popover?.getAttribute('aria-label')).toBe('通知');
    expect(popover?.getAttribute('aria-live')).toBeNull();
    expect(popover?.querySelector('.app-notification-summary')?.getAttribute('aria-live')).toBe('polite');
    expect(Array.from(view.querySelectorAll('.app-notification-group-title')).map((node) => node.textContent)).toEqual([
      '需要处理',
      '进行中',
      '最近完成',
    ]);
  });

  it('hides one-click clear when no normal completed notifications exist and renders mobile backdrop', () => {
    const view = renderNotificationCenter({
      items: [
        job('failed', { notification_id: 'image:fail-1', title: '失败任务' }),
        job('running', { notification_id: 'image:run-1', title: '运行中任务' }),
        job('cancelled', { notification_id: 'search-index:cancel-1', task_kind: 'search_index', title: '已取消任务', can_dismiss: true }),
      ],
      variant: 'mobileIcon',
      onDismissBackgroundTask: vi.fn(),
      onDismissCompletedBackgroundTasks: vi.fn(() => []),
      onRetryBackgroundTask: vi.fn(),
    });

    click(view.querySelector('.app-notification-trigger'));

    expect(document.body.querySelector('.app-notification-mobile-backdrop')).not.toBeNull();
    expect(document.body.querySelector('.app-notification-clear-all')).toBeNull();
  });

  it('one-click clear only clears succeeded notifications and supports inline undo', () => {
    const onDismissCompletedBackgroundTasks = vi.fn(() => ['image:ok-1', 'image:ok-2']);
    const onRestoreDismissedBackgroundTasks = vi.fn();

    const view = renderNotificationCenter({
      items: [
        job('failed', { notification_id: 'image:failed-1', title: '失败任务' }),
        job('running', { notification_id: 'image:running-1', title: '运行任务' }),
        job('succeeded', { notification_id: 'image:ok-1', title: '完成任务 1' }),
        job('succeeded', { notification_id: 'image:ok-2', title: '完成任务 2' }),
      ],
      onDismissBackgroundTask: vi.fn(),
      onDismissCompletedBackgroundTasks,
      onRestoreDismissedBackgroundTasks,
      onRetryBackgroundTask: vi.fn(),
    });

    click(view.querySelector('.app-notification-trigger'));

    const clearAllButton = view.querySelector<HTMLButtonElement>('.app-notification-clear-all');
    expect(clearAllButton?.textContent).toContain('一键清理');
    expect(clearAllButton?.getAttribute('aria-label')).toBe('一键清理 2 条已完成通知');
    click(clearAllButton ?? null);

    expect(onDismissCompletedBackgroundTasks).toHaveBeenCalledTimes(1);
    expect(view.querySelector('.app-notification-undo-bar')?.textContent).toContain('已清理 2 条已完成通知');

    click(view.querySelector('.app-notification-undo-btn'));
    expect(onRestoreDismissedBackgroundTasks).toHaveBeenCalledWith(['image:ok-1', 'image:ok-2']);
    expect(view.querySelector('.app-notification-undo-bar')).toBeNull();
  });

  it('formats relative notification timestamps, detects expandable items, and collects only succeeded ids', () => {
    const nowDate = new Date(2026, 11, 10, 10, 0, 0);
    const now = nowDate.getTime();
    const iso = (y: number, m: number, d: number, hh: number, mm: number, ss = 0) =>
      new Date(y, m - 1, d, hh, mm, ss).toISOString();
    expect(formatAppNotificationTime(iso(2026, 12, 10, 9, 59, 40), now)).toBe('刚刚');
    expect(formatAppNotificationTime(iso(2026, 12, 10, 9, 45, 0), now)).toBe('15 分钟前');
    expect(formatAppNotificationTime(iso(2026, 12, 10, 7, 0, 0), now)).toBe('3 小时前');
    expect(formatAppNotificationTime(iso(2026, 12, 9, 18, 5, 0), now)).toBe('昨天 18:05');
    expect(formatAppNotificationTime(iso(2026, 12, 5, 12, 0, 0), now)).toBe('12月5日');
    expect(formatAppNotificationTime(null, now)).toBe('');

    const items = [
      job('running', { notification_id: 'image:run-1' }),
      job('failed', { notification_id: 'image:fail-1' }),
      job('cancelled', { notification_id: 'search-index:cancel-1', can_dismiss: true }),
      ...Array.from({ length: 7 }, (_, i) => job('succeeded', { notification_id: `image:ok-${i}` })),
    ];
    expect(getCompletedDismissibleNotificationIds(items)).toHaveLength(7);
    expect(getCompletedDismissibleNotificationIds(items)).not.toContain('image:fail-1');
    expect(getCompletedDismissibleNotificationIds(items)).not.toContain('search-index:cancel-1');

    expect(isExpandableAppNotification(job('succeeded', { title: '茶叶的食材搜索更新', description: '搜索和语义理解已更新' }))).toBe(false);
    expect(isExpandableAppNotification(job('failed', { title: '板栗烧鸡的图片生成', description: '模型服务返回 429 速率受限，当前家庭本月图像生成配额已达上限，请前往设置调整' }))).toBe(true);
  });
});

describe('groupAppNotifications', () => {
  it('orders attention before progress and completion with deterministic recency and capped history', () => {
    const groups = groupAppNotifications([
      job('failed', { notification_id: 'image:failed-a', occurred_at: '2026-07-30T10:00:00.000Z' }),
      job('failed', { notification_id: 'image:failed-b', occurred_at: '2026-07-30T10:00:00.000Z' }),
      job('failed', { notification_id: 'image:failed', occurred_at: '2026-07-30T09:00:00.000Z' }),
      job('running', { notification_id: 'image:running', occurred_at: '2026-07-30T08:00:00.000Z' }),
      ...Array.from({ length: 6 }, (_, index) => job('succeeded', {
        notification_id: `image:success-${index}`,
        occurred_at: `2026-07-30T0${index}:00:00.000Z`,
      })),
    ]);

    expect(groups.map((group) => group.key)).toEqual(['needs_attention', 'in_progress', 'recently_completed']);
    expect(groups[0]?.items.map((item) => item.notification_id)).toEqual(['image:failed-b', 'image:failed-a', 'image:failed']);
    expect(groups[1]?.items.map((item) => item.notification_id)).toEqual(['image:running']);
    expect(groups[2]?.items).toHaveLength(5);
    expect(groups[2]?.items.map((item) => item.notification_id)).not.toContain('image:success-0');
  });

  it('keeps all attention and active rows while capping successful history and sorting by occurrence', () => {
    const items = [
      job('failed', { notification_id: 'image:failed-old', title: '失败旧', occurred_at: '2026-07-11T08:00:00.000Z' }),
      job('failed', { notification_id: 'search-index:failed-new', task_kind: 'search_index', title: '失败新', occurred_at: '2026-07-11T09:00:00.000Z' }),
      job('running', { notification_id: 'image:running-1', title: '运行中', occurred_at: '2026-07-11T09:30:00.000Z' }),
      job('queued', { notification_id: 'search-index:queued-1', task_kind: 'search_index', title: '排队中', occurred_at: '2026-07-11T09:40:00.000Z' }),
      ...Array.from({ length: 7 }, (_, index) => job('succeeded', {
        notification_id: `image:success-${index + 1}`,
        title: `成功 ${index + 1}`,
        occurred_at: `2026-07-11T1${index}:05:00.000Z`,
      })),
    ];

    const grouped = groupAppNotifications(items);
    expect(grouped.flatMap((group) => group.items).map((item) => item.title)).toEqual([
      '失败新', '失败旧', '排队中', '运行中', '成功 7', '成功 6', '成功 5', '成功 4', '成功 3',
    ]);
  });
});

describe('AppShell primary navigation', () => {
  it('mounts only desktop sidebar navigation on desktop viewports', () => {
    renderAppShell(<div>内容</div>, 'eat', false);
    const sidebar = within(screen.getByRole('navigation', { name: '侧边导航' }));
    expect(sidebar.getAllByRole('button').map((node) => node.textContent?.trim())).toEqual([
      '首页',
      '吃什么',
      '食材',
      'AI',
      '家庭',
    ]);
    expect(screen.queryByRole('navigation', { name: '底部导航' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '菜谱' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '记录' })).not.toBeInTheDocument();
  });

  it('mounts only mobile bottom navigation with AI centered on phone viewports', () => {
    renderAppShell(<div>内容</div>, 'eat', true);
    const bottomNav = within(screen.getByRole('navigation', { name: '底部导航' }));
    expect(bottomNav.getAllByRole('button').map((node) => node.textContent?.trim())).toEqual([
      '首页',
      '吃什么',
      'AI',
      '食材',
      '家庭',
    ]);
    expect(screen.queryByRole('navigation', { name: '侧边导航' })).not.toBeInTheDocument();
  });

  it('omits both sidebar and mobile bottom navigation on phone AI workspace', () => {
    renderAppShell(<div>AI 内容</div>, 'ai', true);
    expect(screen.queryByRole('navigation', { name: '侧边导航' })).not.toBeInTheDocument();
    expect(screen.queryByRole('navigation', { name: '底部导航' })).not.toBeInTheDocument();
  });

  it('keeps the collapsed sidebar profile button accessible and clickable', () => {
    const onOpenProfile = vi.fn();
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
    act(() => {
      root?.render(
        <AppShell
          activeTab="home"
          isPhoneViewport={false}
          sidebarCollapsed
          familyName="今天家"
          familyMotto="好好吃饭"
          familyLocation="上海"
          familyMemberLabel="3 人"
          familyActivityLabel="今天有记录"
          userName="小李"
          userSeed="user"
          userMeta="管理员"
          userNote="负责今日晚餐"
          onTabChange={() => undefined}
          onToggleSidebar={() => undefined}
          onOpenProfile={onOpenProfile}
          onLogout={() => undefined}
        >
          <div>内容</div>
        </AppShell>,
      );
    });

    const profileButton = screen.getByRole('button', { name: '编辑个人信息' });
    click(profileButton);
    expect(onOpenProfile).toHaveBeenCalledTimes(1);
  });
});

describe('AppShell mobile keyboard layout', () => {
  it('keeps tablet portrait workspaces available while retaining mobile landscape guidance', () => {
    const view = renderAppShell(<main>工作区内容</main>);

    expect(view.textContent).not.toContain('电脑和 iPad 端需要横屏查看');
    expect(screen.queryByRole('region', { name: '请横屏使用 Culina' })).not.toBeInTheDocument();
    expect(view.textContent).toContain('竖屏查看效果更好');
    expect(view.textContent).toContain('手机端暂不支持横屏');
    expect(view.textContent).toContain('旋转回竖屏将保留当前进度');
    const lockRegion = screen.getByRole('region', { name: '请竖屏使用 Culina' });
    expect(lockRegion).toBeInTheDocument();
    expect(lockRegion.querySelector('.app-orientation-rotate-icon')).not.toBeNull();
  });

  it('does not keep a keyboard bottom inset when the viewport changes without text focus', () => {
    const rafSpy = vi.spyOn(window, 'requestAnimationFrame').mockImplementation((callback: FrameRequestCallback) => {
      callback(0);
      return 1;
    });
    vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => undefined);
    vi.spyOn(window, 'innerHeight', 'get').mockReturnValue(900);
    const visualViewport = mockVisualViewport({ height: 520, offsetTop: 0 });

    try {
      renderAppShell(<button type="button">普通按钮</button>);

      act(() => {
        visualViewport.viewport.dispatchEvent(new Event('resize'));
      });

      expect(document.documentElement.classList.contains('app-mobile-keyboard-open')).toBe(false);
      expect(document.documentElement.style.getPropertyValue('--app-visual-viewport-bottom-inset')).toBe('0px');
      expect(document.documentElement.style.getPropertyValue('--app-visual-viewport-layout-height')).toBe('520px');
    } finally {
      visualViewport.restore();
      rafSpy.mockRestore();
    }
  });

  it('marks the mobile keyboard as open only while a text field owns focus', () => {
    const rafSpy = vi.spyOn(window, 'requestAnimationFrame').mockImplementation((callback: FrameRequestCallback) => {
      callback(0);
      return 1;
    });
    vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => undefined);
    vi.spyOn(window, 'innerHeight', 'get').mockReturnValue(900);
    const visualViewport = mockVisualViewport({ height: 520, offsetTop: 0 });

    try {
      const view = renderAppShell(<input aria-label="搜索食物" />);
      const input = view.querySelector('input');
      expect(input).not.toBeNull();

      act(() => {
        input?.focus();
        visualViewport.viewport.dispatchEvent(new Event('resize'));
      });

      expect(document.documentElement.classList.contains('app-mobile-keyboard-open')).toBe(true);
      expect(document.documentElement.style.getPropertyValue('--app-visual-viewport-bottom-inset')).toBe('380px');
      expect(document.documentElement.style.getPropertyValue('--app-visual-viewport-layout-height')).toBe('900px');

      visualViewport.setMetrics({ height: 900, offsetTop: 0 });
      act(() => {
        input?.blur();
        visualViewport.viewport.dispatchEvent(new Event('resize'));
      });

      expect(document.documentElement.classList.contains('app-mobile-keyboard-open')).toBe(false);
      expect(document.documentElement.style.getPropertyValue('--app-visual-viewport-bottom-inset')).toBe('0px');
      expect(document.documentElement.style.getPropertyValue('--app-visual-viewport-layout-height')).toBe('900px');
    } finally {
      visualViewport.restore();
      rafSpy.mockRestore();
    }
  });

  it('shows the canonical offline status banner only while offline', () => {
    const originalOnLine = Object.getOwnPropertyDescriptor(navigator, 'onLine');
    let online = true;
    Object.defineProperty(navigator, 'onLine', {
      configurable: true,
      get: () => online,
    });
    try {
      renderAppShell(<div>主内容</div>);
      expect(screen.queryByText(/当前处于离线查看模式/)).toBeNull();

      act(() => {
        online = false;
        window.dispatchEvent(new Event('offline'));
      });
      const bannerText = screen.getByText(/当前处于离线查看模式/);
      expect(bannerText.closest('[role="status"]')).not.toBeNull();

      act(() => {
        online = true;
        window.dispatchEvent(new Event('online'));
      });
      expect(screen.queryByText(/当前处于离线查看模式/)).toBeNull();
    } finally {
      if (originalOnLine) {
        Object.defineProperty(navigator, 'onLine', originalOnLine);
      } else {
        delete (navigator as unknown as Record<string, unknown>).onLine;
      }
    }
  });

  it('uses floating offline banner class on mobile AI view so fixed AI page cannot cover it', () => {
    const originalOnLine = Object.getOwnPropertyDescriptor(navigator, 'onLine');
    Object.defineProperty(navigator, 'onLine', {
      configurable: true,
      get: () => false,
    });
    try {
      renderAppShell(<div>AI 对话</div>, 'ai', true);
      const banner = screen.getByText(/当前处于离线查看模式/).closest('[role="status"]');
      expect(banner?.classList.contains('app-offline-banner-floating')).toBe(true);
    } finally {
      if (originalOnLine) {
        Object.defineProperty(navigator, 'onLine', originalOnLine);
      } else {
        delete (navigator as unknown as Record<string, unknown>).onLine;
      }
    }
  });
});
