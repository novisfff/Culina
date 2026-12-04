import { useCallback, useEffect, useLayoutEffect, useReducer, useRef } from 'react';
import {
  parsePersistedNavigation,
  persistedNavigationFromState,
  reduceNavigation,
  type AppNavigationState,
  type AppNavigationTarget,
  type EatBaseView,
} from './appNavigationModel';
import { decodeUrlToNavigation, encodeNavigationToUrl } from './appUrlCodec';
import {
  activateHistoryBackStack,
  isOverlaySentinelState,
  isPopStateConsumed,
  runTaskBackGuards,
} from './historyBackStack';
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

type CulinaHistoryEntryState = {
  culinaNavUrl: string;
  culinaNavState: AppNavigationState;
};

const NAVIGATION_V2_KEY = 'culina-navigation-v2';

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

function buildHistoryEntryState(url: string, state: AppNavigationState): CulinaHistoryEntryState {
  return {
    culinaNavUrl: url,
    culinaNavState: state,
  };
}

function restoreNavigationState(): AppNavigationState {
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
  const isInitialSyncRef = useRef(true);
  const skipNextHistorySyncRef = useRef(false);
  const pendingHistoryModeRef = useRef<'push' | 'replace'>('push');
  const prevFamilyViewRef = useRef(state.family.view);

  const canonicalUrl = encodeNavigationToUrl(state);

  useEffect(() => {
    writeJsonStorage(NAVIGATION_V2_KEY, persistedNavigationFromState(state));
  }, [state.primaryTab, state.eat.baseView, state.eat.discoverSection, state.ai.view, state.family.view]);

  // Synchronize AppNavigationState -> browser URL/History synchronously before effects & overlay microtasks.
  useLayoutEffect(() => {
    const previousFamilyView = prevFamilyViewRef.current;
    prevFamilyViewRef.current = state.family.view;

    if (!hasWindowHistory()) return;

    const currentBrowserUrl = `${window.location.pathname}${window.location.search}`;
    const entryState = buildHistoryEntryState(canonicalUrl, state);

    if (isInitialSyncRef.current) {
      isInitialSyncRef.current = false;
      const existing = isRecord(window.history.state) ? window.history.state : {};
      try {
        window.history.replaceState({ ...existing, ...entryState }, '', canonicalUrl);
      } catch {
        // Ignore restricted history environments.
      }
      return;
    }

    if (skipNextHistorySyncRef.current) {
      skipNextHistorySyncRef.current = false;
      if (currentBrowserUrl !== canonicalUrl) {
        try {
          window.history.replaceState(entryState, '', canonicalUrl);
        } catch {
          // Ignore restricted history environments.
        }
      }
      return;
    }

    const leavingAiServicesToProfile =
      previousFamilyView === 'aiServices' &&
      state.primaryTab === 'family' &&
      state.family.view === 'profile';

    const shouldReplace =
      pendingHistoryModeRef.current === 'replace' ||
      leavingAiServicesToProfile ||
      canonicalUrl === currentBrowserUrl ||
      isOverlaySentinelState(window.history.state);

    pendingHistoryModeRef.current = 'push';

    try {
      if (shouldReplace) {
        window.history.replaceState(entryState, '', canonicalUrl);
      } else {
        window.history.pushState(entryState, '', canonicalUrl);
      }
    } catch {
      // Ignore restricted history environments.
    }
  }, [canonicalUrl, state]);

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

      // If an active EatTask (such as live cooking) intercepts Back, stay on the task and re-push its URL.
      if (current.eat.task && runTaskBackGuards()) {
        const currentUrl = encodeNavigationToUrl(current);
        try {
          window.history.pushState(buildHistoryEntryState(currentUrl, current), '', currentUrl);
        } catch {
          // Ignore restricted history environments.
        }
        return;
      }

      const decoded = decodeUrlToNavigation(window.location.pathname, window.location.search);
      const targetState =
        extractHistoryNavState(event.state, decoded.canonicalUrl) ?? decoded.state;

      if (current.eat.task && !targetState.eat.task) {
        focusIntentRef.current = 'restore';
      } else if (!current.eat.task && targetState.eat.task) {
        focusIntentRef.current = 'task';
      } else {
        focusIntentRef.current = null;
      }

      skipNextHistorySyncRef.current = true;
      dispatch({ type: 'hydrate', state: targetState });
    };

    window.addEventListener('popstate', handlePopState);
    return () => {
      window.removeEventListener('popstate', handlePopState);
      releaseBackStack();
    };
  }, []);

  const navigate = useCallback(
    (target: AppNavigationTarget, trigger?: HTMLElement | null, options?: NavigateOptions) => {
      triggerRef.current = trigger ?? null;
      focusIntentRef.current = targetOpensEatTask(target) ? 'task' : null;
      pendingHistoryModeRef.current = options?.replace ? 'replace' : 'push';
      dispatch({ type: 'navigate', target });
    },
    [],
  );

  const closeTask = useCallback(() => {
    focusIntentRef.current = 'restore';
    pendingHistoryModeRef.current = 'replace';
    dispatch({ type: 'close-task' });
  }, []);

  const selectEatView = useCallback((view: EatBaseView, trigger?: HTMLElement | null) => {
    triggerRef.current = trigger ?? null;
    focusIntentRef.current = state.eat.task ? 'restore' : null;
    pendingHistoryModeRef.current = 'push';
    dispatch({ type: 'select-eat-view', view });
  }, [state.eat.task]);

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
