import { useCallback, useEffect, useRef, useState } from 'react';
import { readStringStorage, writeStringStorage } from '../../../lib/storage';

const TABLET_OVERLAY_MAX_WIDTH = 1023;
const TABLET_COLLAPSE_MAX_WIDTH = 1280;
const TABLET_OVERLAY_QUERY = `(max-width: ${TABLET_OVERLAY_MAX_WIDTH}px)`;
const TABLET_COLLAPSE_QUERY = `(max-width: ${TABLET_COLLAPSE_MAX_WIDTH}px)`;
const STORAGE_KEY = 'ai_sidebar_collapsed';

type AiSidebarViewportBucket = 'tablet_overlay' | 'compact_desktop' | 'wide_desktop';

function resolveAiSidebarViewportBucket(): AiSidebarViewportBucket {
  if (typeof window === 'undefined') return 'wide_desktop';
  if (window.innerWidth <= TABLET_OVERLAY_MAX_WIDTH) return 'tablet_overlay';
  if (window.innerWidth <= TABLET_COLLAPSE_MAX_WIDTH) return 'compact_desktop';
  return 'wide_desktop';
}

export function isTabletAiWorkspaceViewport() {
  return resolveAiSidebarViewportBucket() !== 'wide_desktop';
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
  const prevBucketRef = useRef<AiSidebarViewportBucket>(resolveAiSidebarViewportBucket());

  useEffect(() => {
    if (typeof window === 'undefined') return undefined;

    const syncViewportState = () => {
      const nextBucket = resolveAiSidebarViewportBucket();
      if (nextBucket === prevBucketRef.current) return;
      prevBucketRef.current = nextBucket;
      setIsSidebarCollapsed(
        nextBucket === 'wide_desktop' ? readPersistedDesktopAiSidebarCollapsed() : true,
      );
    };

    window.addEventListener('resize', syncViewportState);
    const overlayMediaQuery =
      typeof window.matchMedia === 'function' ? window.matchMedia(TABLET_OVERLAY_QUERY) : null;
    const compactMediaQuery =
      typeof window.matchMedia === 'function' ? window.matchMedia(TABLET_COLLAPSE_QUERY) : null;
    overlayMediaQuery?.addEventListener?.('change', syncViewportState);
    compactMediaQuery?.addEventListener?.('change', syncViewportState);

    return () => {
      window.removeEventListener('resize', syncViewportState);
      overlayMediaQuery?.removeEventListener?.('change', syncViewportState);
      compactMediaQuery?.removeEventListener?.('change', syncViewportState);
    };
  }, []);

  const toggleSidebar = useCallback((collapsed: boolean) => {
    setIsSidebarCollapsed(collapsed);
    persistAiSidebarCollapsed(collapsed);
  }, []);

  return { isSidebarCollapsed, toggleSidebar };
}
