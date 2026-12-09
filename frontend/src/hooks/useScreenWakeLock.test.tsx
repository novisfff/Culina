// @vitest-environment jsdom
import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useScreenWakeLock } from './useScreenWakeLock';

describe('useScreenWakeLock', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    delete (navigator as { wakeLock?: unknown }).wakeLock;
  });

  it('releases an in-flight WakeLockSentinel immediately if the hook unmounts before request resolves', async () => {
    let resolveRequest!: (sentinel: { released: boolean; release: ReturnType<typeof vi.fn> }) => void;
    const request = vi.fn(
      () =>
        new Promise<{ released: boolean; release: ReturnType<typeof vi.fn> }>((resolve) => {
          resolveRequest = resolve;
        }),
    );
    Object.defineProperty(navigator, 'wakeLock', {
      configurable: true,
      value: { request },
    });

    const { unmount } = renderHook(() => useScreenWakeLock(true));
    expect(request).toHaveBeenCalledTimes(1);

    // Unmount while wakeLock.request('screen') is still pending
    unmount();

    const release = vi.fn().mockResolvedValue(undefined);
    await act(async () => {
      resolveRequest({ released: false, release });
      await Promise.resolve();
    });

    expect(release).toHaveBeenCalledTimes(1);
  });

  it('releases an in-flight WakeLockSentinel immediately if disabled before request resolves', async () => {
    let resolveRequest!: (sentinel: { released: boolean; release: ReturnType<typeof vi.fn> }) => void;
    const request = vi.fn(
      () =>
        new Promise<{ released: boolean; release: ReturnType<typeof vi.fn> }>((resolve) => {
          resolveRequest = resolve;
        }),
    );
    Object.defineProperty(navigator, 'wakeLock', {
      configurable: true,
      value: { request },
    });

    const { result } = renderHook(() => useScreenWakeLock(true));
    act(() => {
      result.current.toggle();
    });
    expect(result.current.enabled).toBe(false);

    const release = vi.fn().mockResolvedValue(undefined);
    await act(async () => {
      resolveRequest({ released: false, release });
      await Promise.resolve();
    });

    expect(release).toHaveBeenCalledTimes(1);
    expect(result.current.isActive).toBe(false);
  });
});
