import { useEffect, useId, useRef } from 'react';

export const OVERLAY_SENTINEL_KEY = 'culinaOverlaySentinel';

export type OverlayBackEntry = {
  id: string;
  isBusy: () => boolean;
  onClose: () => void;
};

export type TaskBackGuard = () => boolean;

const overlayStack: OverlayBackEntry[] = [];
const taskBackGuards: Array<{ id: string; guard: TaskBackGuard }> = [];
const consumedPopStateEvents = new WeakSet<PopStateEvent>();

let activeCoordinatorCount = 0;
let pendingSyntheticSentinelPops = 0;
let cleanupMicrotaskScheduled = false;

function hasHistoryApi(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.history !== 'undefined' &&
    typeof window.history.pushState === 'function' &&
    typeof window.history.replaceState === 'function'
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function isOverlaySentinelState(state: unknown): boolean {
  return isRecord(state) && state[OVERLAY_SENTINEL_KEY] === true;
}

function pushOverlaySentinel(): void {
  if (!hasHistoryApi() || activeCoordinatorCount <= 0) return;
  const current = window.history.state;
  if (isOverlaySentinelState(current)) return;
  const nextState: Record<string, unknown> = {
    ...(isRecord(current) ? current : {}),
    [OVERLAY_SENTINEL_KEY]: true,
  };
  try {
    window.history.pushState(nextState, '', window.location.href);
  } catch {
    // Ignore restricted history environments.
  }
}

function scheduleSyntheticSentinelCleanup(): void {
  if (cleanupMicrotaskScheduled || !hasHistoryApi() || activeCoordinatorCount <= 0) return;
  cleanupMicrotaskScheduled = true;
  queueMicrotask(() => {
    cleanupMicrotaskScheduled = false;
    if (overlayStack.length > 0 || activeCoordinatorCount <= 0 || !hasHistoryApi()) {
      return;
    }
    if (isOverlaySentinelState(window.history.state)) {
      pendingSyntheticSentinelPops += 1;
      try {
        window.history.back();
      } catch {
        pendingSyntheticSentinelPops = Math.max(0, pendingSyntheticSentinelPops - 1);
      }
    }
  });
}

function handlePopStateCapture(event: PopStateEvent): void {
  if (pendingSyntheticSentinelPops > 0) {
    pendingSyntheticSentinelPops -= 1;
    consumedPopStateEvents.add(event);
    event.stopImmediatePropagation();
    return;
  }

  if (overlayStack.length === 0) return;

  const top = overlayStack[overlayStack.length - 1];
  if (!top) return;

  consumedPopStateEvents.add(event);
  event.stopImmediatePropagation();

  if (top.isBusy()) {
    pushOverlaySentinel();
    return;
  }

  // If another overlay sits underneath the top one, keep a sentinel active for the next Back press.
  if (overlayStack.length > 1) {
    pushOverlaySentinel();
  }
  top.onClose();
}

export function isPopStateConsumed(event: PopStateEvent): boolean {
  return consumedPopStateEvents.has(event);
}

export function activateHistoryBackStack(): () => void {
  if (activeCoordinatorCount === 0 && typeof window !== 'undefined') {
    window.addEventListener('popstate', handlePopStateCapture, true);
  }
  activeCoordinatorCount += 1;
  if (overlayStack.length > 0) {
    pushOverlaySentinel();
  }

  let released = false;
  return () => {
    if (released) return;
    released = true;
    activeCoordinatorCount = Math.max(0, activeCoordinatorCount - 1);
    if (activeCoordinatorCount === 0 && typeof window !== 'undefined') {
      window.removeEventListener('popstate', handlePopStateCapture, true);
      pendingSyntheticSentinelPops = 0;
    }
  };
}

export function registerOverlayBackEntry(entry: OverlayBackEntry): () => void {
  const existingIndex = overlayStack.findIndex((item) => item.id === entry.id);
  if (existingIndex >= 0) {
    overlayStack.splice(existingIndex, 1);
  }
  const wasEmpty = overlayStack.length === 0;
  overlayStack.push(entry);
  if (wasEmpty && activeCoordinatorCount > 0) {
    pushOverlaySentinel();
  }

  let removed = false;
  return () => {
    if (removed) return;
    removed = true;
    const idx = overlayStack.findIndex((item) => item.id === entry.id);
    if (idx >= 0) {
      overlayStack.splice(idx, 1);
    }
    if (overlayStack.length === 0 && activeCoordinatorCount > 0) {
      scheduleSyntheticSentinelCleanup();
    }
  };
}

export function useOverlayBackStack(args: {
  busy: boolean;
  onClose: () => void;
}): void {
  const id = useId();
  const busyRef = useRef(args.busy);
  const onCloseRef = useRef(args.onClose);

  busyRef.current = args.busy;
  onCloseRef.current = args.onClose;

  useEffect(() => {
    return registerOverlayBackEntry({
      id,
      isBusy: () => busyRef.current,
      onClose: () => onCloseRef.current(),
    });
  }, [id]);
}

export function registerTaskBackGuard(id: string, guard: TaskBackGuard): () => void {
  const existingIndex = taskBackGuards.findIndex((item) => item.id === id);
  if (existingIndex >= 0) {
    taskBackGuards.splice(existingIndex, 1);
  }
  taskBackGuards.push({ id, guard });

  let removed = false;
  return () => {
    if (removed) return;
    removed = true;
    const idx = taskBackGuards.findIndex((item) => item.id === id);
    if (idx >= 0) {
      taskBackGuards.splice(idx, 1);
    }
  };
}

export function useTaskBackGuard(guard: TaskBackGuard | null): void {
  const id = useId();
  const guardRef = useRef<TaskBackGuard | null>(guard);
  guardRef.current = guard;

  useEffect(() => {
    if (!guard) return;
    return registerTaskBackGuard(id, () => Boolean(guardRef.current?.()));
  }, [Boolean(guard), id]);
}

/** Runs registered task guards LIFO; returns true if any guard intercepted the Back navigation. */
export function runTaskBackGuards(): boolean {
  for (let idx = taskBackGuards.length - 1; idx >= 0; idx -= 1) {
    const entry = taskBackGuards[idx];
    if (entry && entry.guard()) {
      return true;
    }
  }
  return false;
}

export function getActiveOverlayBackDepth(): number {
  return overlayStack.length;
}

export function resetHistoryBackStackForTests(): void {
  overlayStack.length = 0;
  taskBackGuards.length = 0;
  pendingSyntheticSentinelPops = 0;
  cleanupMicrotaskScheduled = false;
  if (activeCoordinatorCount > 0 && typeof window !== 'undefined') {
    window.removeEventListener('popstate', handlePopStateCapture, true);
  }
  activeCoordinatorCount = 0;
}
