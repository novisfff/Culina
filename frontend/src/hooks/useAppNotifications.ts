import { useMemo } from 'react';
import type { AppNotificationItem } from '../app/appNotificationModel';
import type { BackgroundNotificationSource } from './useAiImageJobMonitor';

type UseAppNotificationsArgs = {
  background: BackgroundNotificationSource;
};

export function useAppNotifications(args: UseAppNotificationsArgs) {
  const items = useMemo<AppNotificationItem[]>(
    () => [...args.background.items],
    [args.background.items],
  );

  return {
    items,
    isLoading: args.background.isLoading,
  };
}
