import { useCallback, useEffect, useState, type SetStateAction } from 'react';
import { readStringStorage, writeStringStorage } from '../lib/storage';

const SIDEBAR_COLLAPSED_KEY = 'culina-large-shell-sidebar-collapsed-v3';
const PHONE_VIEWPORT_QUERY = '(max-width: 767px)';
const TABLET_VIEWPORT_QUERY = '(min-width: 768px) and (max-width: 1023px)';

function matchesMedia(query: string) {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia(query).matches
    : false;
}

export function useAppShellLayoutState() {
  const [isPhoneViewport, setIsPhoneViewport] = useState(() => matchesMedia(PHONE_VIEWPORT_QUERY));
  const [isTabletViewport, setIsTabletViewport] = useState(() => matchesMedia(TABLET_VIEWPORT_QUERY));
  const [desktopSidebarCollapsed, setDesktopSidebarCollapsed] = useState(
    () => readStringStorage(SIDEBAR_COLLAPSED_KEY, '') === '1',
  );
  const [tabletSidebarCollapsed, setTabletSidebarCollapsed] = useState(true);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const phoneQuery = window.matchMedia(PHONE_VIEWPORT_QUERY);
    const tabletQuery = window.matchMedia(TABLET_VIEWPORT_QUERY);
    const handlePhoneChange = () => setIsPhoneViewport(phoneQuery.matches);
    const handleTabletChange = () => {
      setIsTabletViewport(tabletQuery.matches);
      if (tabletQuery.matches) {
        setTabletSidebarCollapsed(true);
      }
    };
    handlePhoneChange();
    handleTabletChange();
    phoneQuery.addEventListener('change', handlePhoneChange);
    tabletQuery.addEventListener('change', handleTabletChange);
    return () => {
      phoneQuery.removeEventListener('change', handlePhoneChange);
      tabletQuery.removeEventListener('change', handleTabletChange);
    };
  }, []);

  useEffect(() => {
    writeStringStorage(SIDEBAR_COLLAPSED_KEY, desktopSidebarCollapsed ? '1' : '0');
  }, [desktopSidebarCollapsed]);

  const sidebarCollapsed = isTabletViewport ? tabletSidebarCollapsed : desktopSidebarCollapsed;
  const setSidebarCollapsed = useCallback(
    (next: SetStateAction<boolean>) => {
      if (isTabletViewport) {
        setTabletSidebarCollapsed(next);
      } else {
        setDesktopSidebarCollapsed(next);
      }
    },
    [isTabletViewport],
  );

  return { isPhoneViewport, sidebarCollapsed, setSidebarCollapsed };
}
