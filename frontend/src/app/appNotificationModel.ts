export type BackgroundTaskNotification = {
  kind: 'background_task';
  notification_id: string;
  task_kind: 'image' | 'search_index';
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled';
  can_retry: boolean;
  can_dismiss: boolean;
  /** A stable backend code when one is available. Do not use display text as a branch condition. */
  error_code: string | null;
  title: string;
  description: string;
  occurred_at: string | null;
};

export type AppNotificationItem = BackgroundTaskNotification;

export type AppNotificationGroupKey =
  | 'needs_attention'
  | 'in_progress'
  | 'recently_completed';

export type AppNotificationGroup = {
  key: AppNotificationGroupKey;
  label: string;
  items: AppNotificationItem[];
};

const SUCCESSFUL_HISTORY_LIMIT = 5;

const APP_NOTIFICATION_GROUPS: ReadonlyArray<Pick<AppNotificationGroup, 'key' | 'label'>> = [
  { key: 'needs_attention', label: '需要处理' },
  { key: 'in_progress', label: '进行中' },
  { key: 'recently_completed', label: '最近完成' },
];

function compareByRecency(left: AppNotificationItem, right: AppNotificationItem) {
  const timestampDiff = (right.occurred_at ?? '').localeCompare(left.occurred_at ?? '');
  if (timestampDiff !== 0) return timestampDiff;
  return right.notification_id.localeCompare(left.notification_id);
}

function groupKeyFor(item: AppNotificationItem): AppNotificationGroupKey {
  if (item.status === 'failed') {
    return 'needs_attention';
  }
  if (item.status === 'queued' || item.status === 'running') {
    return 'in_progress';
  }
  return 'recently_completed';
}

export function groupAppNotifications(items: AppNotificationItem[]): AppNotificationGroup[] {
  const grouped = new Map<AppNotificationGroupKey, AppNotificationItem[]>(
    APP_NOTIFICATION_GROUPS.map(({ key }) => [key, []]),
  );
  items.forEach((item) => {
    grouped.get(groupKeyFor(item))?.push(item);
  });

  return APP_NOTIFICATION_GROUPS.flatMap(({ key, label }) => {
    const sortedItems = (grouped.get(key) ?? []).sort(compareByRecency);
    const itemsForGroup = key === 'recently_completed'
      ? sortedItems.slice(0, SUCCESSFUL_HISTORY_LIMIT)
      : sortedItems;
    return itemsForGroup.length > 0 ? [{ key, label, items: itemsForGroup }] : [];
  });
}

export function getCompletedDismissibleNotificationIds(
  items: readonly AppNotificationItem[],
): string[] {
  const seen = new Set<string>();
  const ids: string[] = [];
  for (const item of items) {
    if (!item.can_dismiss || item.status !== 'succeeded') continue;
    if (seen.has(item.notification_id)) continue;
    seen.add(item.notification_id);
    ids.push(item.notification_id);
  }
  return ids;
}

export function isExpandableAppNotification(item: AppNotificationItem): boolean {
  const titleLen = item.title.trim().length;
  const descLen = item.description.trim().length;
  if (titleLen > 20) return true;
  return item.status === 'failed' ? descLen > 22 : descLen > 18;
}

export function formatAppNotificationTime(occurredAt: string | null, nowMs: number = Date.now()): string {
  if (!occurredAt) return '';
  const timestamp = Date.parse(occurredAt);
  if (!Number.isFinite(timestamp)) return '';
  const diffMs = nowMs - timestamp;
  if (diffMs < 60_000) {
    return diffMs >= -60_000 ? '刚刚' : '';
  }
  const diffMinutes = Math.floor(diffMs / 60_000);
  if (diffMinutes < 60) {
    return `${diffMinutes} 分钟前`;
  }
  const diffHours = Math.floor(diffMinutes / 60);
  const date = new Date(timestamp);
  const nowDate = new Date(nowMs);
  const isSameDay =
    date.getFullYear() === nowDate.getFullYear() &&
    date.getMonth() === nowDate.getMonth() &&
    date.getDate() === nowDate.getDate();
  if (isSameDay && diffHours < 24) {
    return `${diffHours} 小时前`;
  }
  const yesterday = new Date(nowDate);
  yesterday.setDate(nowDate.getDate() - 1);
  const isYesterday =
    date.getFullYear() === yesterday.getFullYear() &&
    date.getMonth() === yesterday.getMonth() &&
    date.getDate() === yesterday.getDate();
  if (isYesterday) {
    const hh = String(date.getHours()).padStart(2, '0');
    const mm = String(date.getMinutes()).padStart(2, '0');
    return `昨天 ${hh}:${mm}`;
  }
  return `${date.getMonth() + 1}月${date.getDate()}日`;
}

export function appNotificationStatusLabel(item: AppNotificationItem) {
  switch (item.status) {
    case 'queued':
    case 'running':
      return '处理中';
    case 'succeeded':
      return '已完成';
    case 'failed':
      return '失败';
    case 'cancelled':
      return '已取消';
  }
}
