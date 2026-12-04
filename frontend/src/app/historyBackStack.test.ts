// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  activateHistoryBackStack,
  getActiveOverlayBackDepth,
  isOverlaySentinelState,
  isPopStateConsumed,
  registerOverlayBackEntry,
  registerTaskBackGuard,
  resetHistoryBackStackForTests,
  runTaskBackGuards,
} from './historyBackStack';

function dispatchPopState(state: unknown = null): PopStateEvent {
  window.history.replaceState(state, '', window.location.href);
  const event = new PopStateEvent('popstate', { state });
  window.dispatchEvent(event);
  return event;
}

beforeEach(() => {
  resetHistoryBackStackForTests();
  window.history.replaceState(null, '', '/');
});

afterEach(() => {
  resetHistoryBackStackForTests();
  vi.restoreAllMocks();
});

describe('historyBackStack', () => {
  it('does not touch window.history when coordinator is inactive (isolated component tests)', () => {
    const pushSpy = vi.spyOn(window.history, 'pushState');
    const backSpy = vi.spyOn(window.history, 'back');
    const unregister = registerOverlayBackEntry({
      id: 'isolated-modal',
      isBusy: () => false,
      onClose: vi.fn(),
    });
    expect(getActiveOverlayBackDepth()).toBe(1);
    expect(pushSpy).not.toHaveBeenCalled();

    unregister();
    expect(getActiveOverlayBackDepth()).toBe(0);
    expect(backSpy).not.toHaveBeenCalled();
  });

  it('closes stacked overlays LIFO on popstate and consumes events before app navigation', () => {
    const release = activateHistoryBackStack();
    const bubbleListener = vi.fn();
    window.addEventListener('popstate', bubbleListener);

    const closeFirst = vi.fn();
    const closeSecond = vi.fn();
    let removeFirst!: () => void;
    let removeSecond!: () => void;

    removeFirst = registerOverlayBackEntry({
      id: 'drawer-1',
      isBusy: () => false,
      onClose: () => {
        closeFirst();
        removeFirst();
      },
    });
    expect(isOverlaySentinelState(window.history.state)).toBe(true);

    removeSecond = registerOverlayBackEntry({
      id: 'dialog-2',
      isBusy: () => false,
      onClose: () => {
        closeSecond();
        removeSecond();
      },
    });

    const firstPop = dispatchPopState(null);
    expect(isPopStateConsumed(firstPop)).toBe(true);
    expect(closeSecond).toHaveBeenCalledTimes(1);
    expect(closeFirst).not.toHaveBeenCalled();
    expect(bubbleListener).not.toHaveBeenCalled();
    // Sentinel must remain pushed for drawer-1 underneath.
    expect(isOverlaySentinelState(window.history.state)).toBe(true);

    const secondPop = dispatchPopState(null);
    expect(isPopStateConsumed(secondPop)).toBe(true);
    expect(closeFirst).toHaveBeenCalledTimes(1);
    expect(bubbleListener).not.toHaveBeenCalled();
    expect(getActiveOverlayBackDepth()).toBe(0);

    window.removeEventListener('popstate', bubbleListener);
    release();
  });

  it('blocks Back and re-pushes sentinel when the top overlay is busy', () => {
    const release = activateHistoryBackStack();
    const onClose = vi.fn();
    const unregister = registerOverlayBackEntry({
      id: 'busy-dialog',
      isBusy: () => true,
      onClose,
    });

    const pop = dispatchPopState(null);
    expect(isPopStateConsumed(pop)).toBe(true);
    expect(onClose).not.toHaveBeenCalled();
    expect(isOverlaySentinelState(window.history.state)).toBe(true);

    unregister();
    release();
  });

  it('skips synthetic history.back() when a follow-up overlay mounts in the same tick', async () => {
    const release = activateHistoryBackStack();
    const backSpy = vi.spyOn(window.history, 'back').mockImplementation(() => undefined);

    const unregisterA = registerOverlayBackEntry({
      id: 'quick-record',
      isBusy: () => false,
      onClose: vi.fn(),
    });
    unregisterA();
    const unregisterB = registerOverlayBackEntry({
      id: 'inventory-follow-up',
      isBusy: () => false,
      onClose: vi.fn(),
    });

    await Promise.resolve();
    expect(backSpy).not.toHaveBeenCalled();
    expect(isOverlaySentinelState(window.history.state)).toBe(true);

    unregisterB();
    await Promise.resolve();
    expect(backSpy).toHaveBeenCalledTimes(1);
    release();
  });

  it('runs task back guards LIFO and returns true when intercepted', () => {
    const first = vi.fn(() => false);
    const second = vi.fn(() => true);
    const removeFirst = registerTaskBackGuard('g1', first);
    const removeSecond = registerTaskBackGuard('g2', second);

    expect(runTaskBackGuards()).toBe(true);
    expect(second).toHaveBeenCalledTimes(1);
    expect(first).not.toHaveBeenCalled();

    removeSecond();
    expect(runTaskBackGuards()).toBe(false);
    expect(first).toHaveBeenCalledTimes(1);

    removeFirst();
  });
});
