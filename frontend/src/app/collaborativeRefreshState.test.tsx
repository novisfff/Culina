// @vitest-environment jsdom

import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import {
  acquireCollaborativeRefreshPause,
  isCollaborativeRefreshPaused,
  useIsCollaborativeRefreshPaused,
  usePauseCollaborativeRefresh,
} from './collaborativeRefreshState';

describe('collaborativeRefreshState', () => {
  it('ref-counts overlapping pause tokens per domain and handles idempotent release', () => {
    const releaseA = acquireCollaborativeRefreshPause('shopping');
    const releaseB = acquireCollaborativeRefreshPause('shopping');
    try {
      expect(isCollaborativeRefreshPaused('shopping')).toBe(true);
      expect(isCollaborativeRefreshPaused('foodPlan')).toBe(false);

      // Releasing one token keeps domain paused until all tokens release.
      releaseA();
      // Double-release is a safe no-op.
      releaseA();
      expect(isCollaborativeRefreshPaused('shopping')).toBe(true);

      releaseB();
      expect(isCollaborativeRefreshPaused('shopping')).toBe(false);
    } finally {
      releaseA();
      releaseB();
    }
  });

  it('automatically releases pause tokens on prop change and unmount', () => {
    const { result, rerender, unmount } = renderHook(
      ({ paused }: { paused: boolean }) => {
        usePauseCollaborativeRefresh('foodPlan', paused);
        return useIsCollaborativeRefreshPaused('foodPlan');
      },
      { initialProps: { paused: false } },
    );

    expect(result.current).toBe(false);
    rerender({ paused: true });
    expect(result.current).toBe(true);

    rerender({ paused: false });
    expect(result.current).toBe(false);

    rerender({ paused: true });
    expect(result.current).toBe(true);

    act(() => {
      unmount();
    });
    expect(isCollaborativeRefreshPaused('foodPlan')).toBe(false);
  });
});
