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

async function safeReleaseSentinel(sentinel: WakeLockSentinelLike | null | undefined) {
  if (!sentinel || sentinel.released) return;
  try {
    await sentinel.release();
  } catch {
    // Ignore release errors when document is already hidden or browser released it.
  }
}

export function useScreenWakeLock(defaultEnabled = true) {
  const isSupported = typeof navigator !== 'undefined' && Boolean((navigator as NavigatorWithWakeLock).wakeLock?.request);
  const [enabled, setEnabled] = useState<boolean>(defaultEnabled);
  const [isActive, setIsActive] = useState<boolean>(false);
  const sentinelRef = useRef<WakeLockSentinelLike | null>(null);
  const requestSeqRef = useRef<number>(0);

  const releaseLock = useCallback(async () => {
    requestSeqRef.current += 1;
    const sentinel = sentinelRef.current;
    sentinelRef.current = null;
    setIsActive(false);
    await safeReleaseSentinel(sentinel);
  }, []);

  useEffect(() => {
    if (!isSupported) return undefined;
    if (!enabled) {
      void releaseLock();
      return undefined;
    }

    let cancelled = false;

    const acquireLock = async () => {
      if (cancelled) return;
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      const api = (navigator as NavigatorWithWakeLock).wakeLock;
      if (!api) return;
      const seq = (requestSeqRef.current += 1);
      try {
        const sentinel = await api.request('screen');
        if (cancelled || requestSeqRef.current !== seq) {
          await safeReleaseSentinel(sentinel);
          return;
        }
        const previous = sentinelRef.current;
        sentinelRef.current = sentinel;
        if (previous && previous !== sentinel) {
          void safeReleaseSentinel(previous);
        }
        setIsActive(true);
        sentinel.addEventListener?.('release', () => {
          if (sentinelRef.current === sentinel) {
            sentinelRef.current = null;
            if (!cancelled) {
              setIsActive(false);
            }
          }
        });
      } catch {
        if (!cancelled && requestSeqRef.current === seq) {
          setIsActive(false);
        }
      }
    };

    void acquireLock();

    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        void acquireLock();
      }
    };
    document.addEventListener('visibilitychange', handleVisibilityChange);
    return () => {
      cancelled = true;
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      void releaseLock();
    };
  }, [enabled, isSupported, releaseLock]);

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
