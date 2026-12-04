import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useLayoutEffect } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readStringStorage, writeStringStorage } from '../lib/storage';
import {
  isOverlaySentinelState,
  registerOverlayBackEntry,
  registerTaskBackGuard,
  resetHistoryBackStackForTests,
} from '../lib/historyBackStack';
import { useAppNavigationState } from './useAppNavigationState';

beforeEach(() => {
  resetHistoryBackStackForTests();
  window.history.replaceState(null, '', '/');
  localStorage.clear();
});

afterEach(() => {
  resetHistoryBackStackForTests();
  vi.restoreAllMocks();
});

describe('useAppNavigationState', () => {
  it('ignores legacy active-tab storage and starts from default navigation', () => {
    writeStringStorage('culina-active-tab', 'recipes');
    const { result } = renderHook(() => useAppNavigationState());
    expect(result.current.state).toMatchObject({
      primaryTab: 'home',
      eat: { baseView: 'discover', discoverSection: 'all', task: null },
    });
    act(() => result.current.navigate({ workspace: 'eat', view: 'recipe', recipeId: 'recipe-1' }));
    expect(JSON.parse(readStringStorage('culina-navigation-v2', '{}'))).toEqual({
      version: 2,
      primaryTab: 'eat',
      eatBaseView: 'discover',
      discoverSection: 'all',
      familyView: 'profile',
    });
  });

  it('restores navigation-v2 without reading legacy active-tab', () => {
    writeStringStorage('culina-active-tab', 'foods');
    writeStringStorage(
      'culina-navigation-v2',
      JSON.stringify({
        version: 2,
        primaryTab: 'eat',
        eatBaseView: 'plan',
        discoverSection: 'selfMade',
      }),
    );
    const { result } = renderHook(() => useAppNavigationState());
    expect(result.current.state).toMatchObject({
      primaryTab: 'eat',
      eat: { baseView: 'discover', discoverSection: 'selfMade', task: null },
    });
  });

  it('persists a family subview but never an alert-supplied period', () => {
    const { result } = renderHook(() => useAppNavigationState());

    act(() => result.current.navigate({
      workspace: 'family',
      view: 'modelUsage',
      period: '2026-06',
    }));

    expect(result.current.state).toMatchObject({
      primaryTab: 'family',
      family: { view: 'modelUsage', period: '2026-06' },
    });
    expect(JSON.parse(readStringStorage('culina-navigation-v2', '{}'))).toEqual({
      version: 2,
      primaryTab: 'family',
      eatBaseView: 'discover',
      discoverSection: 'all',
      familyView: 'modelUsage',
    });
  });

  it('restores legacy auto execution navigation as conversation without persisting it', () => {
    localStorage.setItem('culina-navigation-v2', JSON.stringify({
      version: 2,
      primaryTab: 'ai',
      eatBaseView: 'discover',
      discoverSection: 'all',
      aiView: 'autoExecution',
    }));
    const { result } = renderHook(() => useAppNavigationState());
    expect(result.current.state.ai.view).toBe('conversation');
    expect(JSON.parse(readStringStorage('culina-navigation-v2', '{}'))).not.toHaveProperty('aiView');
  });

  function NavigationFocusHarness({ detachTriggerOnOpen = false }: { detachTriggerOnOpen?: boolean }) {
    const navigation = useAppNavigationState();
    return (
      <>
        {!detachTriggerOnOpen || !navigation.state.eat.task ? (
          <button
            type="button"
            onClick={(event) => navigation.navigate(
              { workspace: 'eat', view: 'food', foodId: 'food-1' },
              event.currentTarget,
            )}
          >
            打开家常菜
          </button>
        ) : null}
        <button
          type="button"
          onClick={() => navigation.navigate({ workspace: 'eat', view: 'recipe', recipeId: 'recipe-1' })}
        >
          打开做法
        </button>
        <section
          ref={navigation.registerBaseViewFocusTarget}
          tabIndex={-1}
          aria-label="发现列表"
        >
          发现
        </section>
        {navigation.state.eat.task ? (
          <section role="dialog" aria-label="家常菜任务">
            <h2
              key={navigation.state.eat.task.kind}
              ref={navigation.registerTaskHeading}
              tabIndex={-1}
            >
              {navigation.state.eat.task.kind === 'recipe' || navigation.state.eat.task.kind === 'recipe-target'
                ? '做法详情'
                : '家常菜详情'}
            </h2>
            <button type="button" onClick={navigation.closeTask}>关闭任务</button>
          </section>
        ) : null}
      </>
    );
  }

  it('focuses the committed task heading and restores the trigger after close', async () => {
    const user = userEvent.setup();
    render(<NavigationFocusHarness />);
    const trigger = screen.getByRole('button', { name: '打开家常菜' });

    await user.click(trigger);
    expect(screen.getByRole('heading', { name: '家常菜详情' })).toHaveFocus();

    await user.click(screen.getByRole('button', { name: '关闭任务' }));
    expect(trigger).toHaveFocus();
  });

  it('restores the base view when an overlay trigger has unmounted', async () => {
    const user = userEvent.setup();
    render(<NavigationFocusHarness detachTriggerOnOpen />);
    await user.click(screen.getByRole('button', { name: '打开家常菜' }));
    await user.click(screen.getByRole('button', { name: '关闭任务' }));
    expect(screen.getByRole('region', { name: '发现列表' })).toHaveFocus();
  });

  it('re-focuses the destination task heading on popstate between two different EatTasks', async () => {
    const user = userEvent.setup();
    render(<NavigationFocusHarness />);
    await user.click(screen.getByRole('button', { name: '打开家常菜' }));
    await user.click(screen.getByRole('button', { name: '打开做法' }));
    expect(screen.getByRole('heading', { name: '做法详情' })).toHaveFocus();

    act(() => {
      window.history.replaceState(null, '', '/eat/foods/food-1');
      window.dispatchEvent(new PopStateEvent('popstate', { state: null }));
    });
    expect(screen.getByRole('heading', { name: '家常菜详情' })).toHaveFocus();
  });

  it('prefers explicit non-root URL over persisted localStorage and syncs URL on navigate/closeTask', () => {
    writeStringStorage(
      'culina-navigation-v2',
      JSON.stringify({ version: 2, primaryTab: 'ingredients', eatBaseView: 'discover' }),
    );
    window.history.replaceState(null, '', '/eat/foods/food-42');

    const pushSpy = vi.spyOn(window.history, 'pushState');
    const replaceSpy = vi.spyOn(window.history, 'replaceState');
    const goSpy = vi.spyOn(window.history, 'go');

    const { result } = renderHook(() => useAppNavigationState());
    expect(result.current.state.primaryTab).toBe('eat');
    expect(result.current.state.eat.task).toEqual({
      kind: 'food-detail',
      foodId: 'food-42',
      returnTo: 'discover',
    });

    // Closing a deep-linked task uses replaceState to returnTo instead of history.go().
    act(() => result.current.closeTask());
    expect(window.location.pathname).toBe('/eat');
    expect(goSpy).not.toHaveBeenCalled();

    pushSpy.mockClear();
    replaceSpy.mockClear();
    // Navigating to the exact same URL deduplicates via replaceState.
    act(() => result.current.navigate({ workspace: 'eat', view: 'discover' }));
    expect(pushSpy).not.toHaveBeenCalled();
    expect(replaceSpy).toHaveBeenCalled();

    // Navigating to a new tab pushes a history entry.
    act(() => result.current.navigate({ workspace: 'ingredients' }));
    expect(window.location.pathname).toBe('/ingredients');
    expect(pushSpy).toHaveBeenCalledTimes(1);
  });

  it('pops cleanly back to parent on closeTask without duplicating /eat (including with an active child sentinel)', async () => {
    const { result } = renderHook(() => useAppNavigationState());
    act(() => result.current.navigate({ workspace: 'eat', view: 'discover' }));
    act(() => result.current.navigate({ workspace: 'eat', view: 'food', foodId: 'food-9' }));
    expect(window.location.pathname).toBe('/eat/foods/food-9');

    // Programmatic closeTask pops /eat/foods/food-9 via history.go(-1) back to /eat.
    const goSpy = vi.spyOn(window.history, 'go');
    act(() => result.current.closeTask());
    expect(goSpy).toHaveBeenCalledWith(-1);
    await waitFor(() => {
      expect(window.location.pathname).toBe('/eat');
    });
    expect(result.current.state.eat.task).toBeNull();

    // Pressing Back once from /eat lands directly on '/' (no duplicate /eat).
    act(() => {
      window.history.back();
    });
    await waitFor(() => {
      expect(window.location.pathname).toBe('/');
      expect(result.current.state.primaryTab).toBe('home');
    });

    // When a child overlay sentinel is active above the task, closeTask pops both (-2).
    goSpy.mockClear();
    act(() => result.current.navigate({ workspace: 'eat', view: 'discover' }));
    act(() => result.current.navigate({ workspace: 'eat', view: 'food', foodId: 'food-10' }));
    const removeChild = registerOverlayBackEntry({
      id: 'child-confirm',
      isBusy: () => false,
      onClose: vi.fn(),
    });
    expect(isOverlaySentinelState(window.history.state)).toBe(true);

    act(() => {
      result.current.closeTask();
      removeChild();
    });
    expect(goSpy).toHaveBeenCalledWith(-2);
    await waitFor(() => {
      expect(window.location.pathname).toBe('/eat');
    });
  });

  it('pushes /family/ai-services synchronously BEFORE child useLayoutEffect mounts culinaWorkspaceGuard', async () => {
    const events: string[] = [];

    function MockFamilyModelSettingsChild() {
      useLayoutEffect(() => {
        events.push(`child-mount:${window.location.pathname}`);
        const prev = window.history.state;
        window.history.pushState(
          { ...(prev && typeof prev === 'object' ? prev : {}), culinaWorkspaceGuard: 'family-model-settings:fam-1' },
          '',
          window.location.href,
        );
      }, []);
      return <div>AI 服务设置</div>;
    }

    function Harness() {
      const navigation = useAppNavigationState();
      return (
        <>
          <button
            type="button"
            onClick={() => navigation.navigate({ workspace: 'family', view: 'profile' })}
          >
            我的
          </button>
          <button
            type="button"
            onClick={() => navigation.navigate({ workspace: 'family', view: 'aiServices' })}
          >
            打开 AI 服务
          </button>
          <button
            type="button"
            onClick={() => navigation.navigate({ workspace: 'eat', view: 'discover' })}
          >
            去吃什么
          </button>
          {navigation.state.primaryTab === 'family' && navigation.state.family.view === 'aiServices' ? (
            <MockFamilyModelSettingsChild />
          ) : null}
        </>
      );
    }

    const user = userEvent.setup();
    render(<Harness />);

    await user.click(screen.getByRole('button', { name: '我的' }));
    expect(window.location.pathname).toBe('/family');

    await user.click(screen.getByRole('button', { name: '打开 AI 服务' }));
    // Child useLayoutEffect must observe /family/ai-services ALREADY pushed, not stale /family.
    expect(events).toEqual(['child-mount:/family/ai-services']);
    expect(window.location.pathname).toBe('/family/ai-services');
    expect(window.history.state?.culinaWorkspaceGuard).toBe('family-model-settings:fam-1');

    // Navigating away via sidebar tab replaces the workspace guard slot cleanly, then navigating to /family pushes on top of /eat.
    await user.click(screen.getByRole('button', { name: '去吃什么' }));
    expect(window.location.pathname).toBe('/eat');
    expect(window.history.state?.culinaWorkspaceGuard).toBeUndefined();

    const pushSpy = vi.spyOn(window.history, 'pushState');
    await user.click(screen.getByRole('button', { name: '我的' }));
    expect(window.location.pathname).toBe('/family');
    // Must push /family rather than replacing /eat (previous primaryTab was 'eat', not 'family').
    expect(pushSpy).toHaveBeenCalledTimes(1);
  });

  it('hydrates state from popstate, yields to FamilyModelSettings workspace guard, and honors task guards', () => {
    const { result } = renderHook(() => useAppNavigationState());
    act(() => result.current.navigate({ workspace: 'eat', view: 'food', foodId: 'food-7' }));
    expect(window.location.pathname).toBe('/eat/foods/food-7');

    // Task back guard intercepts Back and keeps URL on the task.
    const removeGuard = registerTaskBackGuard('cook-guard', () => true);
    act(() => {
      window.history.replaceState(null, '', '/eat');
      window.dispatchEvent(new PopStateEvent('popstate', { state: null }));
    });
    expect(result.current.state.eat.task).toMatchObject({ kind: 'food-detail', foodId: 'food-7' });
    expect(window.location.pathname).toBe('/eat/foods/food-7');
    removeGuard();

    // Without guard, popstate navigates back cleanly to '/'.
    act(() => {
      window.history.replaceState(null, '', '/');
      window.dispatchEvent(new PopStateEvent('popstate', { state: null }));
    });
    expect(result.current.state.primaryTab).toBe('home');
    expect(result.current.state.eat.task).toBeNull();

    // When on family.view === 'aiServices', useAppNavigationState yields popstate to FamilyModelSettingsWorkspace.
    act(() => result.current.navigate({ workspace: 'family', view: 'aiServices' }));
    expect(window.location.pathname).toBe('/family/ai-services');
    act(() => {
      window.history.replaceState(null, '', '/family');
      window.dispatchEvent(new PopStateEvent('popstate', { state: null }));
    });
    expect(result.current.state.family.view).toBe('aiServices');
  });

  it('survives private mode where window.localStorage getter throws', () => {
    const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
    Object.defineProperty(globalThis, 'localStorage', {
      configurable: true,
      get() {
        throw new DOMException('Blocked', 'SecurityError');
      },
    });
    try {
      const { result } = renderHook(() => useAppNavigationState());
      expect(result.current.state.primaryTab).toBe('home');
      act(() => result.current.navigate({ workspace: 'ingredients' }));
      expect(result.current.state.primaryTab).toBe('ingredients');
    } finally {
      if (descriptor) {
        Object.defineProperty(globalThis, 'localStorage', descriptor);
      }
    }
  });

  it('strips stale pre-reload overlay sentinel and workspace guard markers before child mount', () => {
    window.history.replaceState(
      { culinaOverlaySentinel: true, culinaWorkspaceGuard: 'family-model-settings:stale' },
      '',
      '/eat',
    );
    const { result } = renderHook(() => useAppNavigationState());
    expect(result.current.state.primaryTab).toBe('eat');
    expect(isOverlaySentinelState(window.history.state)).toBe(false);
    expect(window.history.state?.culinaWorkspaceGuard).toBeUndefined();

    // New modal still pushes its own sentinel after reload.
    const remove = registerOverlayBackEntry({
      id: 'post-reload-modal',
      isBusy: () => false,
      onClose: vi.fn(),
    });
    expect(isOverlaySentinelState(window.history.state)).toBe(true);
    remove();
  });

  it('chains closeTask behind an in-flight sentinel cleanup pop instead of overshooting history', async () => {
    const { result } = renderHook(() => useAppNavigationState());
    act(() => result.current.navigate({ workspace: 'eat', view: 'discover' }));
    act(() => result.current.navigate({ workspace: 'eat', view: 'food', foodId: 'food-11' }));

    const removeChild = registerOverlayBackEntry({
      id: 'child-modal',
      isBusy: () => false,
      onClose: vi.fn(),
    });
    expect(isOverlaySentinelState(window.history.state)).toBe(true);

    // Unmount child modal first and flush its cleanup microtask so history.back() is in flight.
    removeChild();
    await Promise.resolve();

    const goSpy = vi.spyOn(window.history, 'go');
    act(() => result.current.closeTask());
    // Must wait for the sentinel pop to settle and then call go(-1), never go(-2) on top of back().
    await waitFor(() => {
      expect(window.location.pathname).toBe('/eat');
    });
    expect(goSpy).toHaveBeenCalledWith(-1);
    expect(goSpy).not.toHaveBeenCalledWith(-2);
  });

  it('replaces /family/ai-services to /family cleanly for non-Owner redirect even after child workspace guard mounts', async () => {
    window.history.replaceState(null, '', '/family/ai-services');

    function NonOwnerRedirectHarness() {
      const navigation = useAppNavigationState();
      useLayoutEffect(() => {
        if (navigation.state.primaryTab === 'family' && navigation.state.family.view === 'aiServices') {
          window.history.pushState(
            { ...(window.history.state ?? {}), culinaWorkspaceGuard: 'family-model-settings:fam-1' },
            '',
            window.location.href,
          );
        }
      }, [navigation.state.family.view, navigation.state.primaryTab]);

      return (
        <button
          type="button"
          onClick={() => navigation.navigate({ workspace: 'family', view: 'profile' }, null, { replace: true })}
        >
          非主理人跳转
        </button>
      );
    }

    const user = userEvent.setup();
    render(<NonOwnerRedirectHarness />);
    expect(window.history.state?.culinaWorkspaceGuard).toBe('family-model-settings:fam-1');

    await user.click(screen.getByRole('button', { name: '非主理人跳转' }));
    await waitFor(() => {
      expect(window.location.pathname).toBe('/family');
      expect(window.history.state?.culinaWorkspaceGuard).toBeUndefined();
    });
  });
});
