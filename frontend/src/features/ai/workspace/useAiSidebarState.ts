import { useCallback, useEffect, useRef, useState } from 'react';
import { readStringStorage, writeStringStorage } from '../../../lib/storage';

const TABLET_COLLAPSE_MAX_WIDTH = 1280;
const TABLET_COLLAPSE_QUERY = `(max-width: ${TABLET_COLLAPSE_MAX_WIDTH}px)`;
const STORAGE_KEY = 'ai_sidebar_collapsed';

export function isTabletAiWorkspaceViewport() {
  return typeof window !== 'undefined' && window.innerWidth <= TABLET_COLLAPSE_MAX_WIDTH;
}

function readPersistedDesktopAiSidebarCollapsed() {
  try {
    return readStringStorage(STORAGE_KEY, '') === 'true';
  } catch {
    return false;
  }
}

export function resolveInitialAiSidebarCollapsed() {
  if (isTabletAiWorkspaceViewport()) return true;
  return readPersistedDesktopAiSidebarCollapsed();
}

export function persistAiSidebarCollapsed(collapsed: boolean) {
  if (isTabletAiWorkspaceViewport()) return;
  try {
    writeStringStorage(STORAGE_KEY, String(collapsed));
  } catch (error) {
    console.warn(error);
  }
}

export function useAiSidebarState() {
  const [isSidebarCollapsed, setIsSidebarCollapsed] = useState(resolveInitialAiSidebarCollapsed);
  const prevIsTabletRef = useRef(isTabletAiWorkspaceViewport());

  useEffect(() => {
    if (typeof window === 'undefined') return undefined;

    const syncViewportState = () => {
      const nextIsTablet = isTabletAiWorkspaceViewport();
      if (nextIsTablet === prevIsTabletRef.current) return;
      prevIsTabletRef.current = nextIsTablet;
      setIsSidebarCollapsed(nextIsTablet ? true : readPersistedDesktopAiSidebarCollapsed());
    };

    window.addEventListener('resize', syncViewportState);
    const mediaQuery =
      typeof window.matchMedia === 'function' ? window.matchMedia(TABLET_COLLAPSE_QUERY) : null;
    mediaQuery?.addEventListener?.('change', syncViewportState);

    return () => {
      window.removeEventListener('resize', syncViewportState);
      mediaQuery?.removeEventListener?.('change', syncViewportState);
    };
  }, []);

  const toggleSidebar = useCallback((collapsed: boolean) => {
    setIsSidebarCollapsed(collapsed);
    persistAiSidebarCollapsed(collapsed);
  }, []);

  return { isSidebarCollapsed, toggleSidebar };
}
