import { act, render, renderHook, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readStringStorage, writeStringStorage } from '../lib/storage';
import { registerTaskBackGuard, resetHistoryBackStackForTests } from './historyBackStack';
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
        <section
          ref={navigation.registerBaseViewFocusTarget}
          tabIndex={-1}
          aria-label="发现列表"
        >
          发现
        </section>
        {navigation.state.eat.task ? (
          <section role="dialog" aria-label="家常菜任务">
            <h2 ref={navigation.registerTaskHeading} tabIndex={-1}>家常菜详情</h2>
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

  it('prefers explicit non-root URL over persisted localStorage and syncs URL on navigate/closeTask', () => {
    writeStringStorage(
      'culina-navigation-v2',
      JSON.stringify({ version: 2, primaryTab: 'ingredients', eatBaseView: 'discover' }),
    );
    window.history.replaceState(null, '', '/eat/foods/food-42');

    const pushSpy = vi.spyOn(window.history, 'pushState');
    const replaceSpy = vi.spyOn(window.history, 'replaceState');
    const backSpy = vi.spyOn(window.history, 'back');

    const { result } = renderHook(() => useAppNavigationState());
    expect(result.current.state.primaryTab).toBe('eat');
    expect(result.current.state.eat.task).toEqual({
      kind: 'food-detail',
      foodId: 'food-42',
      returnTo: 'discover',
    });

    // Closing a deep-linked task uses replaceState to returnTo instead of window.history.back().
    act(() => result.current.closeTask());
    expect(window.location.pathname).toBe('/eat');
    expect(backSpy).not.toHaveBeenCalled();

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
});
