// @vitest-environment jsdom

import { renderHook } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { useAppNotifications } from './useAppNotifications';

const actEnvironment = globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean };
const previousActEnvironment = actEnvironment.IS_REACT_ACT_ENVIRONMENT;

function background() {
  return {
    items: [
      {
        kind: 'background_task' as const,
        notification_id: 'image:job-1',
        task_kind: 'image' as const,
        status: 'running' as const,
        can_retry: false,
        can_dismiss: false,
        error_code: null,
        title: '菜谱图片生成',
        description: '正在处理。',
        occurred_at: '2026-07-30T09:00:00.000Z',
      },
    ],
    isLoading: false,
    dismissJob: vi.fn(),
    retryJob: vi.fn(),
    retryingJobId: null,
  };
}

describe('useAppNotifications', () => {
  beforeAll(() => {
    actEnvironment.IS_REACT_ACT_ENVIRONMENT = true;
  });

  afterAll(() => {
    actEnvironment.IS_REACT_ACT_ENVIRONMENT = previousActEnvironment;
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it('surfaces background task notifications without polling model usage alerts', () => {
    vi.useFakeTimers();
    const fetchSpy = vi.spyOn(globalThis, 'fetch');
    const source = background();
    const { result, unmount } = renderHook(() => useAppNotifications({ background: source }));

    expect(result.current.items).toEqual(source.items);
    expect(result.current.isLoading).toBe(false);

    vi.advanceTimersByTime(120_000);
    window.dispatchEvent(new Event('focus'));
    expect(fetchSpy).not.toHaveBeenCalled();

    unmount();
  });
});
