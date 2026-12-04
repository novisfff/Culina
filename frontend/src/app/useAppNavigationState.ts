import { useCallback, useEffect, useLayoutEffect, useReducer, useRef } from 'react';
import {
  parsePersistedNavigation,
  persistedNavigationFromState,
  reduceNavigation,
  type AppNavigationAction,
  type AppNavigationState,
  type AppNavigationTarget,
  type EatBaseView,
} from './appNavigationModel';
import { decodeUrlToNavigation, encodeNavigationToUrl } from './appUrlCodec';
import {
  OVERLAY_SENTINEL_KEY,
  activateHistoryBackStack,
  chainOnPendingSyntheticPop,
  expectSyntheticNavPop,
  hasPendingSyntheticPop,
  isOverlaySentinelState,
  isPopStateConsumed,
  runTaskBackGuards,
} from '../lib/historyBackStack';
import { readStringStorage, writeJsonStorage } from '../lib/storage';

export type NavigateOptions = {
  replace?: boolean;
};

export type AppNavigationService = {
  state: AppNavigationState;
  navigate: (target: AppNavigationTarget, trigger?: HTMLElement | null, options?: NavigateOptions) => void;
  selectEatView: (view: EatBaseView, trigger?: HTMLElement | null) => void;
  closeTask: () => void;
  registerTaskHeading: (element: HTMLElement | null) => void;
  registerBaseViewFocusTarget: (element: HTMLElement | null) => void;
};

type FocusIntent = 'task' | 'restore' | null;
type HistoryTransitionMode = 'push' | 'replace' | 'pop-if-parent';

type CulinaHistoryEntryState = {
  culinaNavUrl: string;
  culinaNavState: AppNavigationState;
  culinaSessionId: string;
  culinaDepth: number;
  culinaParentUrl: string | null;
};

type EntryMeta = {
  url: string;
  depth: number;
  parentUrl: string | null;
};

const NAVIGATION_V2_KEY = 'culina-navigation-v2';

let fallbackSessionCounter = 0;

function createNavigationSessionId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  fallbackSessionCounter += 1;
  return `culina-nav-${Date.now()}-${fallbackSessionCounter}`;
}

function hasWindowHistory(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.location !== 'undefined' &&
    typeof window.history !== 'undefined' &&
    typeof window.history.pushState === 'function' &&
    typeof window.history.replaceState === 'function'
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function hasWorkspaceGuard(state: unknown): boolean {
  return isRecord(state) && typeof state.culinaWorkspaceGuard === 'string' && state.culinaWorkspaceGuard.length > 0;
}

function extractHistoryNavState(rawState: unknown, expectedUrl: string): AppNavigationState | null {
  if (!isRecord(rawState)) return null;
  if (rawState.culinaNavUrl !== expectedUrl) return null;
  const candidate = rawState.culinaNavState;
  if (!isRecord(candidate) || typeof candidate.primaryTab !== 'string') return null;
  return candidate as AppNavigationState;
}

function extractHistoryEntryMeta(
  rawState: unknown,
  sessionId: string,
  expectedUrl: string,
): EntryMeta | null {
  if (!isRecord(rawState)) return null;
  if (rawState.culinaSessionId !== sessionId) return null;
  if (rawState.culinaNavUrl !== expectedUrl) return null;
  if (typeof rawState.culinaDepth !== 'number' || !Number.isInteger(rawState.culinaDepth) || rawState.culinaDepth < 0) {
    return null;
  }
  const parentUrl = typeof rawState.culinaParentUrl === 'string' ? rawState.culinaParentUrl : null;
  return {
    url: expectedUrl,
    depth: rawState.culinaDepth,
    parentUrl,
  };
}

function buildHistoryEntryState(
  url: string,
  state: AppNavigationState,
  sessionId: string,
  depth: number,
  parentUrl: string | null,
): CulinaHistoryEntryState {
  return {
    culinaNavUrl: url,
    culinaNavState: state,
    culinaSessionId: sessionId,
    culinaDepth: depth,
    culinaParentUrl: parentUrl,
  };
}

function safePushState(state: Record<string, unknown>, url: string): void {
  try {
    window.history.pushState(state, '', url);
  } catch {
    // Ignore restricted history environments.
  }
}

function safeReplaceState(state: Record<string, unknown>, url: string): void {
  try {
    window.history.replaceState(state, '', url);
  } catch {
    // Ignore restricted history environments.
  }
}

function canGoBackSteps(steps: number): boolean {
  if (steps <= 0) return false;
  if (typeof window.history.go !== 'function') return false;
  if (typeof window.history.length === 'number' && window.history.length <= steps) return false;
  return true;
}

function sanitizePreReloadHistoryMarkers(): void {
  if (!hasWindowHistory()) return;
  const raw = window.history.state;
  if (!isRecord(raw)) return;
  if (!isOverlaySentinelState(raw) && !hasWorkspaceGuard(raw)) return;
  const cleaned = { ...raw };
  delete cleaned[OVERLAY_SENTINEL_KEY];
  delete cleaned.culinaWorkspaceGuard;
  safeReplaceState(cleaned, `${window.location.pathname}${window.location.search}`);
}

function restoreNavigationState(): AppNavigationState {
  // Strip any stale overlay sentinel or workspace guard left in history.state across a browser reload
  // BEFORE any child component (such as FamilyModelSettingsWorkspace) mounts its fresh guard.
  sanitizePreReloadHistoryMarkers();
  if (typeof window !== 'undefined' && typeof window.location !== 'undefined') {
    const decoded = decodeUrlToNavigation(window.location.pathname, window.location.search);
    if (!decoded.isRoot) {
      return decoded.state;
    }
  }
  const raw = readStringStorage(NAVIGATION_V2_KEY, '');
  return parsePersistedNavigation(raw || null);
}

function targetOpensEatTask(target: AppNavigationTarget): boolean {
  if (target.workspace !== 'eat') return false;
  if (target.view === 'food' || target.view === 'recipe' || target.view === 'cook' || target.view === 'meal-create') {
    return true;
  }
  if (target.view === 'plan') return Boolean(target.foodPlanItemId);
  if (target.view === 'history') return Boolean(target.mealLogId);
  return false;
}

function focusWithoutScroll(element: HTMLElement): void {
  element.focus({ preventScroll: true });
}

export function useAppNavigationState(): AppNavigationService {
  const triggerRef = useRef<HTMLElement | null>(null);
  const taskHeadingRef = useRef<HTMLElement | null>(null);
  const baseViewFocusTargetRef = useRef<HTMLElement | null>(null);
  const focusIntentRef = useRef<FocusIntent>(null);
  const [state, dispatch] = useReducer(reduceNavigation, undefined, restoreNavigationState);

  const stateRef = useRef<AppNavigationState>(state);
  stateRef.current = state;
  const sessionIdRef = useRef<string>(createNavigationSessionId());
  const currentMetaRef = useRef<EntryMeta>({
    url: encodeNavigationToUrl(state),
    depth: 0,
    parentUrl: null,
  });

  useEffect(() => {
    writeJsonStorage(NAVIGATION_V2_KEY, persistedNavigationFromState(state));
  }, [state.primaryTab, state.eat.baseView, state.eat.discoverSection, state.ai.view, state.family.view]);

  // Seed the initial history entry once on mount without clobbering a freshly-mounted child workspace guard.
  useLayoutEffect(() => {
    if (!hasWindowHistory()) return;
    const initialState = stateRef.current;
    const initialUrl = encodeNavigationToUrl(initialState);
    currentMetaRef.current = { url: initialUrl, depth: 0, parentUrl: null };
    const existing = isRecord(window.history.state) ? { ...window.history.state } : {};
    delete existing[OVERLAY_SENTINEL_KEY];
    if (!(initialState.primaryTab === 'family' && initialState.family.view === 'aiServices')) {
      delete existing.culinaWorkspaceGuard;
    }
    const entryState = buildHistoryEntryState(initialUrl, initialState, sessionIdRef.current, 0, null);
    safeReplaceState({ ...existing, ...entryState }, initialUrl);
  }, []);

  const syncHistoryForTransition = useCallback(
    (
      prevState: AppNavigationState,
      nextState: AppNavigationState,
      mode: HistoryTransitionMode,
    ) => {
      if (!hasWindowHistory()) return;

      if (hasPendingSyntheticPop()) {
        chainOnPendingSyntheticPop(() => {
          syncHistoryForTransition(prevState, nextState, mode);
        });
        return;
      }

      const sessionId = sessionIdRef.current;
      const prevUrl = encodeNavigationToUrl(prevState);
      const nextUrl = encodeNavigationToUrl(nextState);
      const currentMeta = currentMetaRef.current;

      const onSentinel = isOverlaySentinelState(window.history.state);
      const onWorkspaceGuard = hasWorkspaceGuard(window.history.state);
      const extraTopLayers = (onSentinel ? 1 : 0) + (onWorkspaceGuard ? 1 : 0);

      const leavingAiServicesToProfile =
        prevState.primaryTab === 'family' &&
        prevState.family.view === 'aiServices' &&
        nextState.primaryTab === 'family' &&
        nextState.family.view === 'profile';

      const applyEntry = (
        kind: 'push' | 'replace',
        url: string,
        depth: number,
        parentUrl: string | null,
      ) => {
        currentMetaRef.current = { url, depth, parentUrl };
        const entryState = buildHistoryEntryState(url, nextState, sessionId, depth, parentUrl);
        if (kind === 'push') {
          safePushState(entryState, url);
        } else {
          safeReplaceState(entryState, url);
        }
      };

      // 1. Identical URL: keep current history slot (and preserve active sentinel/guard if any).
      if (nextUrl === prevUrl) {
        if (extraTopLayers === 0) {
          applyEntry('replace', nextUrl, currentMeta.depth, currentMeta.parentUrl);
        }
        return;
      }

      // 2. Pop back cleanly to parent when closing a task or exiting FamilyModelSettings to /family.
      const shouldPopToParent =
        (mode === 'pop-if-parent' || leavingAiServicesToProfile) &&
        currentMeta.depth > 0 &&
        currentMeta.parentUrl === nextUrl;

      if (shouldPopToParent) {
        const stepsBack = 1 + extraTopLayers;
        if (canGoBackSteps(stepsBack)) {
          const fallbackDepth = Math.max(0, currentMeta.depth - 1);
          const cancel = expectSyntheticNavPop(() => {
            const landedMeta = extractHistoryEntryMeta(window.history.state, sessionId, nextUrl);
            const resolvedMeta = landedMeta ?? {
              url: nextUrl,
              depth: fallbackDepth,
              parentUrl: null,
            };
            applyEntry('replace', nextUrl, resolvedMeta.depth, resolvedMeta.parentUrl);
          });
          try {
            window.history.go(-stepsBack);
            return;
          } catch {
            cancel();
          }
        }
      }

      // 3. Replace semantics (deep-link closeTask, non-matching parent closeTask, explicit replace, or aiServices -> profile fallback).
      if (mode === 'replace' || mode === 'pop-if-parent' || leavingAiServicesToProfile) {
        if (extraTopLayers > 0 && canGoBackSteps(extraTopLayers)) {
          const cancel = expectSyntheticNavPop(() => {
            applyEntry('replace', nextUrl, currentMeta.depth, currentMeta.parentUrl);
          });
          try {
            window.history.go(-extraTopLayers);
            return;
          } catch {
            cancel();
          }
        }
        applyEntry('replace', nextUrl, currentMeta.depth, currentMeta.parentUrl);
        return;
      }

      // 4. Push semantics: reuse a single transient sentinel/guard slot above prevUrl so Back returns cleanly to prevUrl.
      const nextDepth = currentMeta.depth + 1;
      const nextParentUrl = prevUrl;
      if (extraTopLayers === 1) {
        applyEntry('replace', nextUrl, nextDepth, nextParentUrl);
        return;
      }
      if (extraTopLayers > 1 && canGoBackSteps(extraTopLayers - 1)) {
        const cancel = expectSyntheticNavPop(() => {
          applyEntry('replace', nextUrl, nextDepth, nextParentUrl);
        });
        try {
          window.history.go(-(extraTopLayers - 1));
          return;
        } catch {
          cancel();
        }
      }
      applyEntry('push', nextUrl, nextDepth, nextParentUrl);
    },
    [],
  );

  // Activate the shared LIFO overlay back-stack coordinator and handle browser Back/Forward.
  useEffect(() => {
    const releaseBackStack = activateHistoryBackStack();
    if (!hasWindowHistory()) {
      return releaseBackStack;
    }

    const handlePopState = (event: PopStateEvent) => {
      if (isPopStateConsumed(event)) return;
      if (hasWorkspaceGuard(event.state)) return;

      const current = stateRef.current;
      // FamilyModelSettingsWorkspace owns its own culinaWorkspaceGuard + mobileTaskStack + dirty autosave.
      if (current.primaryTab === 'family' && current.family.view === 'aiServices') {
        return;
      }

      // If an active EatTask (such as live cooking or dirty recipe edit) intercepts Back, stay and re-push its URL.
      if (current.eat.task && runTaskBackGuards()) {
        const currentUrl = encodeNavigationToUrl(current);
        const meta = currentMetaRef.current;
        safePushState(
          buildHistoryEntryState(currentUrl, current, sessionIdRef.current, meta.depth, meta.parentUrl),
          currentUrl,
        );
        return;
      }

      const decoded = decodeUrlToNavigation(window.location.pathname, window.location.search);
      const targetState =
        extractHistoryNavState(event.state, decoded.canonicalUrl) ?? decoded.state;
      const targetUrl = encodeNavigationToUrl(targetState);

      const landedMeta = extractHistoryEntryMeta(event.state, sessionIdRef.current, decoded.canonicalUrl);
      currentMetaRef.current = landedMeta ?? {
        url: targetUrl,
        depth: 0,
        parentUrl: null,
      };

      const currentBrowserUrl = `${window.location.pathname}${window.location.search}`;
      if (currentBrowserUrl !== targetUrl) {
        safeReplaceState(
          buildHistoryEntryState(
            targetUrl,
            targetState,
            sessionIdRef.current,
            currentMetaRef.current.depth,
            currentMetaRef.current.parentUrl,
          ),
          targetUrl,
        );
      }

      if (current.eat.task && !targetState.eat.task) {
        focusIntentRef.current = 'restore';
      } else if (
        targetState.eat.task &&
        (!current.eat.task || encodeNavigationToUrl(current) !== targetUrl)
      ) {
        focusIntentRef.current = 'task';
      } else {
        focusIntentRef.current = null;
      }

      stateRef.current = targetState;
      dispatch({ type: 'hydrate', state: targetState });
    };

    window.addEventListener('popstate', handlePopState);
    return () => {
      window.removeEventListener('popstate', handlePopState);
      releaseBackStack();
    };
  }, []);

  const commitTransition = useCallback(
    (action: AppNavigationAction, mode: HistoryTransitionMode) => {
      const prevState = stateRef.current;
      const nextState = reduceNavigation(prevState, action);
      // Sync browser history synchronously BEFORE dispatch so child useLayoutEffects
      // (such as FamilyModelSettingsWorkspace's culinaWorkspaceGuard) see the target URL already pushed.
      syncHistoryForTransition(prevState, nextState, mode);
      stateRef.current = nextState;
      dispatch(action);
    },
    [syncHistoryForTransition],
  );

  const navigate = useCallback(
    (target: AppNavigationTarget, trigger?: HTMLElement | null, options?: NavigateOptions) => {
      triggerRef.current = trigger ?? null;
      focusIntentRef.current = targetOpensEatTask(target) ? 'task' : null;
      commitTransition({ type: 'navigate', target }, options?.replace ? 'replace' : 'push');
    },
    [commitTransition],
  );

  const closeTask = useCallback(() => {
    focusIntentRef.current = 'restore';
    commitTransition({ type: 'close-task' }, 'pop-if-parent');
  }, [commitTransition]);

  const selectEatView = useCallback(
    (view: EatBaseView, trigger?: HTMLElement | null) => {
      triggerRef.current = trigger ?? null;
      const closingTask = Boolean(stateRef.current.eat.task);
      focusIntentRef.current = closingTask ? 'restore' : null;
      commitTransition({ type: 'select-eat-view', view }, closingTask ? 'pop-if-parent' : 'push');
    },
    [commitTransition],
  );

  const registerTaskHeading = useCallback((element: HTMLElement | null) => {
    taskHeadingRef.current = element;
    if (element && focusIntentRef.current === 'task') {
      focusWithoutScroll(element);
      focusIntentRef.current = null;
    }
  }, []);

  const registerBaseViewFocusTarget = useCallback((element: HTMLElement | null) => {
    baseViewFocusTargetRef.current = element;
    if (element && focusIntentRef.current === 'restore' && !triggerRef.current?.isConnected) {
      focusWithoutScroll(element);
      triggerRef.current = null;
      focusIntentRef.current = null;
    }
  }, []);

  useLayoutEffect(() => {
    if (focusIntentRef.current === 'task' && state.eat.task && taskHeadingRef.current) {
      focusWithoutScroll(taskHeadingRef.current);
      focusIntentRef.current = null;
      return;
    }
    if (focusIntentRef.current !== 'restore' || state.eat.task) return;
    const trigger = triggerRef.current;
    const target = trigger?.isConnected ? trigger : baseViewFocusTargetRef.current;
    if (!target) return;
    focusWithoutScroll(target);
    triggerRef.current = null;
    focusIntentRef.current = null;
  }, [state.eat.task]);

  return {
    state,
    navigate,
    selectEatView,
    closeTask,
    registerTaskHeading,
    registerBaseViewFocusTarget,
  };
}
