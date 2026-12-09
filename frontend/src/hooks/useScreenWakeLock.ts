import { useCallback, useEffect, useRef, useState } from 'react';

type WakeLockSentinelLike = {
  released?: boolean;
  release: () => Promise<void>;
  addEventListener?: (type: 'release', listener: () => void) => void;
  removeEventListener?: (type: 'release', listener: () => void) => void;
};

type NavigatorWithWakeLock = Navigator & {
  wakeLock?: {
    request: (type: 'screen') => Promise<WakeLockSentinelLike>;
  };
};

export function useScreenWakeLock(defaultEnabled = true) {
  const isSupported = typeof navigator !== 'undefined' && Boolean((navigator as NavigatorWithWakeLock).wakeLock?.request);
  const [enabled, setEnabled] = useState<boolean>(defaultEnabled);
  const [isActive, setIsActive] = useState<boolean>(false);
  const sentinelRef = useRef<WakeLockSentinelLike | null>(null);

  const releaseLock = useCallback(async () => {
    const sentinel = sentinelRef.current;
    sentinelRef.current = null;
    setIsActive(false);
    if (sentinel && !sentinel.released) {
      try {
        await sentinel.release();
      } catch {
        // Ignore release errors when document is already hidden or browser released it.
      }
    }
  }, []);

  const acquireLock = useCallback(async () => {
    if (!isSupported) return;
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    const api = (navigator as NavigatorWithWakeLock).wakeLock;
    if (!api) return;
    try {
      const sentinel = await api.request('screen');
      sentinelRef.current = sentinel;
      setIsActive(true);
      sentinel.addEventListener?.('release', () => {
        if (sentinelRef.current === sentinel) {
          sentinelRef.current = null;
          setIsActive(false);
        }
      });
    } catch {
      setIsActive(false);
    }
  }, [isSupported]);

  useEffect(() => {
    if (!isSupported) return undefined;
    if (!enabled) {
      void releaseLock();
      return undefined;
    }

    void acquireLock();

    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        void acquireLock();
      }
    };
    document.addEventListener('visibilitychange', handleVisibilityChange);
    return () => {
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      void releaseLock();
    };
  }, [acquireLock, enabled, isSupported, releaseLock]);

  const toggle = useCallback(() => {
    setEnabled((current) => !current);
  }, []);

  return {
    isSupported,
    enabled,
    isActive,
    setEnabled,
    toggle,
  };
}
