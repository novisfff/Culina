import { useEffect, useSyncExternalStore } from 'react';

export const COLLABORATIVE_REFRESH_INTERVAL_MS = 15_000;

export type CollaborativeRefreshDomain = 'shopping' | 'foodPlan';

const activePauseTokens: Record<CollaborativeRefreshDomain, Set<symbol>> = {
  shopping: new Set(),
  foodPlan: new Set(),
};

const listeners: Record<CollaborativeRefreshDomain, Set<() => void>> = {
  shopping: new Set(),
  foodPlan: new Set(),
};

function notify(domain: CollaborativeRefreshDomain) {
  listeners[domain].forEach((listener) => listener());
}

export function acquireCollaborativeRefreshPause(domain: CollaborativeRefreshDomain): () => void {
  const token = Symbol(domain);
  const wasPaused = activePauseTokens[domain].size > 0;
  activePauseTokens[domain].add(token);
  if (!wasPaused) {
    notify(domain);
  }
  return () => {
    if (!activePauseTokens[domain].delete(token)) {
      return;
    }
    if (activePauseTokens[domain].size === 0) {
      notify(domain);
    }
  };
}

export function isCollaborativeRefreshPaused(domain: CollaborativeRefreshDomain): boolean {
  return activePauseTokens[domain].size > 0;
}

export function subscribeCollaborativeRefreshPause(
  domain: CollaborativeRefreshDomain,
  listener: () => void,
): () => void {
  listeners[domain].add(listener);
  return () => {
    listeners[domain].delete(listener);
  };
}

export function usePauseCollaborativeRefresh(
  domain: CollaborativeRefreshDomain,
  paused: boolean,
): void {
  useEffect(() => {
    if (!paused) {
      return;
    }
    return acquireCollaborativeRefreshPause(domain);
  }, [domain, paused]);
}

const SUBSCRIBE_BY_DOMAIN: Record<CollaborativeRefreshDomain, (listener: () => void) => () => void> = {
  shopping: (listener) => subscribeCollaborativeRefreshPause('shopping', listener),
  foodPlan: (listener) => subscribeCollaborativeRefreshPause('foodPlan', listener),
};

const SNAPSHOT_BY_DOMAIN: Record<CollaborativeRefreshDomain, () => boolean> = {
  shopping: () => isCollaborativeRefreshPaused('shopping'),
  foodPlan: () => isCollaborativeRefreshPaused('foodPlan'),
};

const SERVER_SNAPSHOT = () => false;

export function useIsCollaborativeRefreshPaused(
  domain: CollaborativeRefreshDomain,
): boolean {
  return useSyncExternalStore(
    SUBSCRIBE_BY_DOMAIN[domain],
    SNAPSHOT_BY_DOMAIN[domain],
    SERVER_SNAPSHOT,
  );
}
