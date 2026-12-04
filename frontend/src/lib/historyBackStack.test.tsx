// @vitest-environment jsdom
import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ConfirmDialog, WorkspaceModal, WorkspaceOverlayFrame } from '../components/ui-kit';
import {
  OVERLAY_SENTINEL_KEY,
  RouteBackedOverlayScope,
  activateHistoryBackStack,
  chainOnPendingSyntheticPop,
  expectSyntheticNavPop,
  getActiveOverlayBackDepth,
  hasPendingSyntheticPop,
  isOverlaySentinelState,
  isPopStateConsumed,
  registerOverlayBackEntry,
  registerTaskBackGuard,
  resetHistoryBackStackForTests,
  runTaskBackGuards,
} from './historyBackStack';

function simulateUserBackPop(nextState: unknown = null): PopStateEvent {
  window.history.replaceState(nextState, '', window.location.href);
  const event = new PopStateEvent('popstate', { state: nextState });
  window.dispatchEvent(event);
  return event;
}

describe('historyBackStack', () => {
  beforeEach(() => {
    resetHistoryBackStackForTests();
    window.history.replaceState(null, '', '/');
  });

  afterEach(() => {
    resetHistoryBackStackForTests();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('pushes a single sentinel and closes stacked overlays in LIFO order on popstate', () => {
    const release = activateHistoryBackStack();
    const pushSpy = vi.spyOn(window.history, 'pushState');
    const closed: string[] = [];

    const removeA = registerOverlayBackEntry({
      id: 'overlay-a',
      isBusy: () => false,
      onClose: () => {
        closed.push('a');
        removeA();
      },
    });
    expect(isOverlaySentinelState(window.history.state)).toBe(true);
    expect(pushSpy).toHaveBeenCalledTimes(1);

    const removeB = registerOverlayBackEntry({
      id: 'overlay-b',
      isBusy: () => false,
      onClose: () => {
        closed.push('b');
        removeB();
      },
    });
    expect(pushSpy).toHaveBeenCalledTimes(1);
    expect(getActiveOverlayBackDepth()).toBe(2);

    const firstEvent = simulateUserBackPop(null);
    expect(isPopStateConsumed(firstEvent)).toBe(true);
    expect(closed).toEqual(['b']);
    expect(getActiveOverlayBackDepth()).toBe(1);
    expect(isOverlaySentinelState(window.history.state)).toBe(true);

    const secondEvent = simulateUserBackPop(null);
    expect(isPopStateConsumed(secondEvent)).toBe(true);
    expect(closed).toEqual(['b', 'a']);
    expect(getActiveOverlayBackDepth()).toBe(0);

    release();
  });

  it('blocks Back and re-pushes sentinel when the topmost overlay is busy', () => {
    const release = activateHistoryBackStack();
    const onClose = vi.fn();

    const remove = registerOverlayBackEntry({
      id: 'busy-modal',
      isBusy: () => true,
      onClose,
    });
    expect(window.history.state?.[OVERLAY_SENTINEL_KEY]).toBe(true);

    const event = simulateUserBackPop(null);
    expect(isPopStateConsumed(event)).toBe(true);
    expect(onClose).not.toHaveBeenCalled();
    expect(isOverlaySentinelState(window.history.state)).toBe(true);

    remove();
    release();
  });

  it('restores sentinel when onClose is a no-op (e.g. ForcePasswordChangeModal)', () => {
    vi.useFakeTimers();
    const release = activateHistoryBackStack();
    const onClose = vi.fn();

    const remove = registerOverlayBackEntry({
      id: 'force-password',
      isBusy: () => false,
      onClose,
    });
    expect(isOverlaySentinelState(window.history.state)).toBe(true);

    simulateUserBackPop(null);
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(isOverlaySentinelState(window.history.state)).toBe(false);

    vi.runAllTimers();
    expect(isOverlaySentinelState(window.history.state)).toBe(true);

    // Second Back press is still intercepted.
    const secondEvent = simulateUserBackPop(null);
    expect(isPopStateConsumed(secondEvent)).toBe(true);
    expect(onClose).toHaveBeenCalledTimes(2);

    remove();
    release();
  });

  it('pushes sentinel immediately when a dirty overlay opens a child confirm dialog inside onClose', () => {
    const release = activateHistoryBackStack();
    const confirmClosed = vi.fn();
    let removeConfirm: (() => void) | null = null;

    const removeEditor = registerOverlayBackEntry({
      id: 'dirty-editor',
      isBusy: () => false,
      onClose: () => {
        // Keep editor mounted and open discard ConfirmDialog.
        removeConfirm = registerOverlayBackEntry({
          id: 'discard-confirm',
          isBusy: () => false,
          onClose: () => {
            confirmClosed();
            removeConfirm?.();
          },
        });
      },
    });

    // First Back opens discard confirm and restores sentinel immediately (no timer needed).
    simulateUserBackPop(null);
    expect(getActiveOverlayBackDepth()).toBe(2);
    expect(isOverlaySentinelState(window.history.state)).toBe(true);

    // Second Back closes only the discard confirm and leaves dirty editor protected.
    simulateUserBackPop(null);
    expect(confirmClosed).toHaveBeenCalledTimes(1);
    expect(getActiveOverlayBackDepth()).toBe(1);
    expect(isOverlaySentinelState(window.history.state)).toBe(true);

    removeEditor();
    release();
  });

  it('re-pushes sentinel if a new overlay mounts before an async cleanup history.back() settles', async () => {
    const release = activateHistoryBackStack();
    const backSpy = vi.spyOn(window.history, 'back').mockImplementation(() => {
      // Simulate async browser back settling later.
    });

    const removeFirst = registerOverlayBackEntry({
      id: 'first-overlay',
      isBusy: () => false,
      onClose: vi.fn(),
    });
    expect(isOverlaySentinelState(window.history.state)).toBe(true);

    // Programmatic close unmounts first overlay and queues microtask history.back().
    removeFirst();
    await Promise.resolve();
    expect(backSpy).toHaveBeenCalledTimes(1);

    // Before the async popstate from history.back() arrives, a second overlay opens.
    const removeSecond = registerOverlayBackEntry({
      id: 'second-overlay',
      isBusy: () => false,
      onClose: vi.fn(),
    });

    // Now the delayed popstate from the first overlay's cleanup settles.
    const cleanupPop = simulateUserBackPop(null);
    expect(isPopStateConsumed(cleanupPop)).toBe(true);
    // Coordinator must immediately restore the sentinel for the second overlay.
    expect(isOverlaySentinelState(window.history.state)).toBe(true);

    removeSecond();
    release();
  });

  it('consumes synthetic navigation pops in capture phase and runs chained callbacks in FIFO order', () => {
    const release = activateHistoryBackStack();
    const order: string[] = [];
    const bubbleListener = vi.fn();
    window.addEventListener('popstate', bubbleListener);

    expectSyntheticNavPop(() => order.push('first'));
    expect(hasPendingSyntheticPop()).toBe(true);
    expect(chainOnPendingSyntheticPop(() => order.push('second'))).toBe(true);

    const event = simulateUserBackPop(null);
    expect(isPopStateConsumed(event)).toBe(true);
    expect(order).toEqual(['first', 'second']);
    expect(hasPendingSyntheticPop()).toBe(false);
    expect(bubbleListener).not.toHaveBeenCalled();

    window.removeEventListener('popstate', bubbleListener);
    release();
  });

  it('queues navigation transitions behind an in-flight sentinel cleanup history.back()', async () => {
    const release = activateHistoryBackStack();
    const backSpy = vi.spyOn(window.history, 'back').mockImplementation(() => {
      // Simulate delayed async popstate.
    });
    const removeOverlay = registerOverlayBackEntry({
      id: 'closing-overlay',
      isBusy: () => false,
      onClose: vi.fn(),
    });
    removeOverlay();
    await Promise.resolve();
    expect(backSpy).toHaveBeenCalledTimes(1);
    expect(hasPendingSyntheticPop()).toBe(true);

    const ranAfterCleanup = vi.fn();
    expect(chainOnPendingSyntheticPop(ranAfterCleanup)).toBe(true);
    expect(ranAfterCleanup).not.toHaveBeenCalled();

    const cleanupPop = simulateUserBackPop(null);
    expect(isPopStateConsumed(cleanupPop)).toBe(true);
    expect(ranAfterCleanup).toHaveBeenCalledTimes(1);
    expect(hasPendingSyntheticPop()).toBe(false);

    release();
  });

  it('skips sentinel for root overlays in RouteBackedOverlayScope while nested and explicit child modals still push', () => {
    const release = activateHistoryBackStack();
    const rootClose = vi.fn();
    const nestedClose = vi.fn();
    const siblingConfirmClose = vi.fn();

    const { rerender, unmount } = render(
      <RouteBackedOverlayScope>
        <WorkspaceOverlayFrame onClose={rootClose}>
          <WorkspaceModal title="根任务" onClose={rootClose}>
            <div>任务正文</div>
          </WorkspaceModal>
        </WorkspaceOverlayFrame>
        <ConfirmDialog
          open={false}
          historyBackEntry={true}
          title="删除确认"
          description="确认删除"
          confirmLabel="确认"
          onCancel={siblingConfirmClose}
          onConfirm={vi.fn()}
        />
      </RouteBackedOverlayScope>,
    );

    expect(getActiveOverlayBackDepth()).toBe(0);
    expect(isOverlaySentinelState(window.history.state)).toBe(false);

    // Opening a nested overlay inside children AND an explicit historyBackEntry={true} sibling pushes a sentinel.
    rerender(
      <RouteBackedOverlayScope>
        <WorkspaceOverlayFrame onClose={rootClose}>
          <WorkspaceModal title="根任务" onClose={rootClose}>
            <WorkspaceOverlayFrame onClose={nestedClose}>
              <WorkspaceModal title="子弹窗" onClose={nestedClose}>
                <div>子内容</div>
              </WorkspaceModal>
            </WorkspaceOverlayFrame>
          </WorkspaceModal>
        </WorkspaceOverlayFrame>
        <ConfirmDialog
          open={true}
          historyBackEntry={true}
          title="删除确认"
          description="确认删除"
          confirmLabel="确认"
          onCancel={siblingConfirmClose}
          onConfirm={vi.fn()}
        />
      </RouteBackedOverlayScope>,
    );

    expect(getActiveOverlayBackDepth()).toBe(2);
    expect(isOverlaySentinelState(window.history.state)).toBe(true);

    act(() => {
      simulateUserBackPop(null);
    });
    expect(siblingConfirmClose).toHaveBeenCalledTimes(1);
    expect(nestedClose).not.toHaveBeenCalled();
    expect(rootClose).not.toHaveBeenCalled();

    unmount();
    release();
  });

  it('runs task back guards in LIFO order and stops at the first intercepting guard', () => {
    const calls: string[] = [];
    const removeFirst = registerTaskBackGuard('first', () => {
      calls.push('first');
      return true;
    });
    const removeSecond = registerTaskBackGuard('second', () => {
      calls.push('second');
      return true;
    });

    expect(runTaskBackGuards()).toBe(true);
    expect(calls).toEqual(['second']);

    removeSecond();
    expect(runTaskBackGuards()).toBe(true);
    expect(calls).toEqual(['second', 'first']);

    removeFirst();
    expect(runTaskBackGuards()).toBe(false);
  });
});
