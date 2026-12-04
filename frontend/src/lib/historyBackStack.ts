import { createContext, createElement, useContext, useEffect, useId, useRef, type ReactNode } from 'react';

export const OVERLAY_SENTINEL_KEY = 'culinaOverlaySentinel';

export type OverlayBackEntry = {
  id: string;
  isBusy: () => boolean;
  onClose: () => void;
};

export type TaskBackGuard = () => boolean;

const RouteBackedOverlayContext = createContext(false);

/**
 * Marks the root overlay of a URL-backed task (e.g. EatFoodTaskBody, EatPlanTaskBody)
 * so WorkspaceOverlayFrame does not push a duplicate overlay sentinel on top of the
 * task's own route entry. Nested WorkspaceOverlayFrames reset this scope to false so
 * child modals still push sentinels.
 */
export function RouteBackedOverlayScope({
  children,
  value = true,
}: {
  children: ReactNode;
  value?: boolean;
}) {
  return createElement(RouteBackedOverlayContext.Provider, { value }, children);
}

const overlayStack: OverlayBackEntry[] = [];
const taskBackGuards: Array<{ id: string; guard: TaskBackGuard }> = [];
const consumedPopStateEvents = new WeakSet<PopStateEvent>();
const pendingSyntheticNavPopCallbacks: Array<(() => void) | undefined> = [];
const pendingAfterSentinelPopCallbacks: Array<() => void> = [];

let activeCoordinatorCount = 0;
let pendingSyntheticSentinelPops = 0;
let cleanupMicrotaskScheduled = false;
let sentinelRecheckTimer: ReturnType<typeof setTimeout> | null = null;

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

function scheduleSentinelRecheck(): void {
  if (sentinelRecheckTimer !== null) {
    clearTimeout(sentinelRecheckTimer);
  }
  sentinelRecheckTimer = setTimeout(() => {
    sentinelRecheckTimer = null;
    if (
      activeCoordinatorCount > 0 &&
      overlayStack.length > 0 &&
      pendingSyntheticNavPopCallbacks.length === 0 &&
      hasHistoryApi() &&
      !isOverlaySentinelState(window.history.state)
    ) {
      pushOverlaySentinel();
    }
  }, 0);
}

function scheduleSyntheticSentinelCleanup(): void {
  if (cleanupMicrotaskScheduled || !hasHistoryApi() || activeCoordinatorCount <= 0) return;
  cleanupMicrotaskScheduled = true;
  queueMicrotask(() => {
    cleanupMicrotaskScheduled = false;
    if (
      overlayStack.length > 0 ||
      activeCoordinatorCount <= 0 ||
      pendingSyntheticNavPopCallbacks.length > 0 ||
      !hasHistoryApi()
    ) {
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
  // 1. Consume synthetic sentinel cleanup pops first if a sentinel cleanup history.back() was issued,
  //    then drain any navigation transitions queued behind it, and re-push a sentinel if needed.
  if (pendingSyntheticSentinelPops > 0) {
    pendingSyntheticSentinelPops -= 1;
    consumedPopStateEvents.add(event);
    event.stopImmediatePropagation();
    if (pendingSyntheticSentinelPops === 0 && pendingAfterSentinelPopCallbacks.length > 0) {
      const queued = pendingAfterSentinelPopCallbacks.splice(0);
      for (const callback of queued) {
        callback();
      }
    }
    if (
      pendingSyntheticSentinelPops === 0 &&
      pendingSyntheticNavPopCallbacks.length === 0 &&
      overlayStack.length > 0 &&
      !isOverlaySentinelState(window.history.state)
    ) {
      pushOverlaySentinel();
    }
    return;
  }

  // 2. Consume synthetic navigation pops issued by closeTask / aiServices exit.
  if (pendingSyntheticNavPopCallbacks.length > 0) {
    const callback = pendingSyntheticNavPopCallbacks.shift();
    consumedPopStateEvents.add(event);
    event.stopImmediatePropagation();
    callback?.();
    if (
      pendingSyntheticNavPopCallbacks.length === 0 &&
      pendingSyntheticSentinelPops === 0 &&
      overlayStack.length > 0 &&
      !isOverlaySentinelState(window.history.state)
    ) {
      pushOverlaySentinel();
    }
    return;
  }

  // 3. Intercept user Back press when any non-route-backed overlay is open (LIFO).
  if (overlayStack.length === 0) return;

  const top = overlayStack[overlayStack.length - 1];
  if (!top) return;

  consumedPopStateEvents.add(event);
  event.stopImmediatePropagation();

  if (top.isBusy()) {
    pushOverlaySentinel();
    return;
  }

  if (overlayStack.length > 1) {
    pushOverlaySentinel();
  }
  top.onClose();
  // If top.onClose() kept the overlay mounted (e.g. ForcePasswordChangeModal no-op or dirty confirm),
  // restore the sentinel after React commits so the next Back press cannot escape underneath.
  scheduleSentinelRecheck();
}

export function expectSyntheticNavPop(onLanded?: () => void): () => void {
  const entry = { callback: onLanded };
  const wrapper = () => {
    entry.callback?.();
  };
  pendingSyntheticNavPopCallbacks.push(wrapper);
  return () => {
    const idx = pendingSyntheticNavPopCallbacks.indexOf(wrapper);
    if (idx >= 0) {
      pendingSyntheticNavPopCallbacks.splice(idx, 1);
    }
  };
}

export function hasPendingSyntheticPop(): boolean {
  return pendingSyntheticNavPopCallbacks.length > 0 || pendingSyntheticSentinelPops > 0;
}

export function chainOnPendingSyntheticPop(onLanded: () => void): boolean {
  if (pendingSyntheticNavPopCallbacks.length > 0) {
    const lastIndex = pendingSyntheticNavPopCallbacks.length - 1;
    const previous = pendingSyntheticNavPopCallbacks[lastIndex];
    pendingSyntheticNavPopCallbacks[lastIndex] = () => {
      previous?.();
      onLanded();
    };
    return true;
  }
  if (pendingSyntheticSentinelPops > 0) {
    pendingAfterSentinelPopCallbacks.push(onLanded);
    return true;
  }
  return false;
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
      pendingSyntheticNavPopCallbacks.length = 0;
      pendingAfterSentinelPopCallbacks.length = 0;
      if (sentinelRecheckTimer !== null) {
        clearTimeout(sentinelRecheckTimer);
        sentinelRecheckTimer = null;
      }
    }
  };
}

export function registerOverlayBackEntry(entry: OverlayBackEntry): () => void {
  const existingIndex = overlayStack.findIndex((item) => item.id === entry.id);
  if (existingIndex >= 0) {
    overlayStack.splice(existingIndex, 1);
  }
  overlayStack.push(entry);
  // Always ensure a sentinel exists whenever an overlay is registered (even if overlayStack was non-empty
  // after a pop that kept the parent mounted, e.g. opening a discard ConfirmDialog from a dirty editor),
  // unless an async synthetic pop is already in flight (which re-pushes on settle).
  if (
    activeCoordinatorCount > 0 &&
    pendingSyntheticNavPopCallbacks.length === 0 &&
    pendingSyntheticSentinelPops === 0 &&
    !isOverlaySentinelState(window.history.state)
  ) {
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
  enabled?: boolean;
}): void {
  const id = useId();
  const isRouteBacked = useContext(RouteBackedOverlayContext);
  const enabled = args.enabled !== undefined ? args.enabled : !isRouteBacked;
  const busyRef = useRef(args.busy);
  const onCloseRef = useRef(args.onClose);

  busyRef.current = args.busy;
  onCloseRef.current = args.onClose;

  useEffect(() => {
    if (!enabled) return;
    return registerOverlayBackEntry({
      id,
      isBusy: () => busyRef.current,
      onClose: () => onCloseRef.current(),
    });
  }, [enabled, id]);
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
  pendingSyntheticNavPopCallbacks.length = 0;
  pendingAfterSentinelPopCallbacks.length = 0;
  cleanupMicrotaskScheduled = false;
  if (sentinelRecheckTimer !== null) {
    clearTimeout(sentinelRecheckTimer);
    sentinelRecheckTimer = null;
  }
  if (activeCoordinatorCount > 0 && typeof window !== 'undefined') {
    window.removeEventListener('popstate', handlePopStateCapture, true);
  }
  activeCoordinatorCount = 0;
}
