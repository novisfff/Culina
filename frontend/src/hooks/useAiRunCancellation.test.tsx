// @vitest-environment jsdom

import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { aiApi } from '../api/aiApi';
import type {
  AiRunCancellationPhase,
  AiRunCancellationResponse,
} from '../api/types';
import { ApiError } from '../api/request';
import { useAiRunCancellation } from './useAiRunCancellation';

type ProbeValue = {
  cancelRun: (runId: string, controller: AbortController) => Promise<AiRunCancellationResponse>;
  getCancellationState: (runId: string) => { phase: AiRunCancellationPhase; error: string };
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function cancellationResponse(
  runId: string,
  outcome: AiRunCancellationResponse['outcome'],
): AiRunCancellationResponse {
  const cancelled = outcome !== 'cancel_requested';
  return {
    outcome,
    request: {
      run_id: runId,
      status: cancelled ? 'applied' : 'requested',
      requested_at: '2026-07-23T00:00:00Z',
      resolved_at: cancelled ? '2026-07-23T00:00:01Z' : null,
    },
    run: {
      id: runId,
      agent_key: 'workspace_orchestrator',
      intent: 'workspace_orchestrator',
      status: cancelled ? 'cancelled' : 'cancelling',
      model: 'fake',
      created_at: '2026-07-23T00:00:00Z',
    },
    events: [],
  };
}

describe('useAiRunCancellation', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('deduplicates rapid stop clicks for one run', async () => {
    const pending = deferred<AiRunCancellationResponse>();
    const post = vi.spyOn(aiApi, 'cancelAiRun').mockReturnValue(pending.promise);
    const controller = new AbortController();
    const { result } = renderHook(() => useAiRunCancellation({})) as { result: { current: ProbeValue } };

    let first!: Promise<AiRunCancellationResponse>;
    let second!: Promise<AiRunCancellationResponse>;
    act(() => {
      first = result.current.cancelRun('run-1', controller);
      second = result.current.cancelRun('run-1', controller);
    });

    expect(first).toBe(second);
    expect(post).toHaveBeenCalledTimes(1);
    expect(result.current.getCancellationState('run-1').phase).toBe('requesting');

    await act(async () => {
      pending.resolve(cancellationResponse('run-1', 'cancelled'));
      await first;
    });
    expect(controller.signal.aborted).toBe(true);
    expect(result.current.getCancellationState('run-1').phase).toBe('cancelled');
  });

  it.each([404, 409, 500])('keeps the stream alive when cancel returns %s', async (status) => {
    const onConflict = vi.fn();
    vi.spyOn(aiApi, 'cancelAiRun').mockRejectedValue(new ApiError({
      status,
      detail: `取消失败 ${status}`,
      path: '/api/ai/runs/run-1/cancel',
      payload: {},
    }));
    const controller = new AbortController();
    const { result } = renderHook(() => useAiRunCancellation({ onConflict }));

    await act(async () => {
      await expect(result.current.cancelRun('run-1', controller)).rejects.toThrow(`取消失败 ${status}`);
    });

    expect(controller.signal.aborted).toBe(false);
    expect(result.current.getCancellationState('run-1')).toMatchObject({
      phase: 'failed',
      error: `取消失败 ${status}`,
    });
    expect(onConflict).toHaveBeenCalledTimes(status === 409 ? 1 : 0);
  });

  it('shows cancelling for 202 and waits for backend cancelled status', async () => {
    vi.useFakeTimers();
    const post = deferred<AiRunCancellationResponse>();
    vi.spyOn(aiApi, 'cancelAiRun').mockReturnValue(post.promise);
    const get = vi.spyOn(aiApi, 'getAiRunCancellation')
      .mockResolvedValue(cancellationResponse('run-1', 'cancelled'));
    const onConfirmed = vi.fn();
    const controller = new AbortController();
    const { result } = renderHook(() => useAiRunCancellation({ pollIntervalMs: 25, onConfirmed }));

    let cancellation!: Promise<AiRunCancellationResponse>;
    act(() => {
      cancellation = result.current.cancelRun('run-1', controller);
    });
    expect(result.current.getCancellationState('run-1').phase).toBe('requesting');

    await act(async () => {
      post.resolve(cancellationResponse('run-1', 'cancel_requested'));
      await Promise.resolve();
    });
    expect(controller.signal.aborted).toBe(true);
    expect(result.current.getCancellationState('run-1').phase).toBe('cancelling');
    expect(onConfirmed).not.toHaveBeenCalled();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(25);
      await cancellation;
    });
    expect(get).toHaveBeenCalledTimes(1);
    expect(result.current.getCancellationState('run-1').phase).toBe('cancelled');
    expect(onConfirmed).toHaveBeenCalledWith(
      'run-1',
      expect.objectContaining({ outcome: 'cancelled' }),
    );
  });

  it('keeps cancellation state isolated between two runs', async () => {
    const runA = deferred<AiRunCancellationResponse>();
    const runB = deferred<AiRunCancellationResponse>();
    vi.spyOn(aiApi, 'cancelAiRun').mockImplementation((runId) => (
      runId === 'run-a' ? runA.promise : runB.promise
    ));
    const { result } = renderHook(() => useAiRunCancellation({}));
    let promiseA!: Promise<AiRunCancellationResponse>;
    let promiseB!: Promise<AiRunCancellationResponse>;

    act(() => {
      promiseA = result.current.cancelRun('run-a', new AbortController());
      promiseB = result.current.cancelRun('run-b', new AbortController());
    });
    expect(result.current.getCancellationState('run-a').phase).toBe('requesting');
    expect(result.current.getCancellationState('run-b').phase).toBe('requesting');

    await act(async () => {
      runA.resolve(cancellationResponse('run-a', 'cancelled'));
      await promiseA;
    });
    expect(result.current.getCancellationState('run-a').phase).toBe('cancelled');
    expect(result.current.getCancellationState('run-b').phase).toBe('requesting');

    await act(async () => {
      runB.resolve(cancellationResponse('run-b', 'cancelled'));
      await promiseB;
    });
  });

  it('stops polling cleanly when unmounted during 202 cancellation polling', async () => {
    vi.useFakeTimers();
    vi.spyOn(aiApi, 'cancelAiRun').mockResolvedValue(cancellationResponse('run-unmount', 'cancel_requested'));
    const getSpy = vi.spyOn(aiApi, 'getAiRunCancellation')
      .mockResolvedValue(cancellationResponse('run-unmount', 'cancel_requested'));
    const onConfirmed = vi.fn();
    const { result, unmount } = renderHook(() => useAiRunCancellation({ pollIntervalMs: 50, onConfirmed }));

    let pending!: Promise<AiRunCancellationResponse>;
    await act(async () => {
      pending = result.current.cancelRun('run-unmount', new AbortController());
      await Promise.resolve();
    });
    unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
      await pending;
    });
    expect(getSpy).not.toHaveBeenCalled();
    expect(onConfirmed).not.toHaveBeenCalled();
  });

  it('fails with non-cancelled timeout error instead of false cancelled state when polling exceeds maxPollDurationMs', async () => {
    vi.useFakeTimers();
    vi.spyOn(aiApi, 'cancelAiRun').mockResolvedValue(cancellationResponse('run-timeout', 'cancel_requested'));
    vi.spyOn(aiApi, 'getAiRunCancellation').mockResolvedValue(cancellationResponse('run-timeout', 'cancel_requested'));
    const onConfirmed = vi.fn();
    const { result } = renderHook(() => useAiRunCancellation({
      pollIntervalMs: 25,
      maxPollDurationMs: 50,
      onConfirmed,
    }));

    let caughtError: unknown = null;
    await act(async () => {
      const promise = result.current.cancelRun('run-timeout', new AbortController()).catch((err) => {
        caughtError = err;
      });
      await vi.advanceTimersByTimeAsync(200);
      await promise;
    });

    expect(caughtError).toBeInstanceOf(Error);
    expect((caughtError as Error).message).toContain('超时');
    expect(result.current.getCancellationState('run-timeout').phase).toBe('failed');
    expect(onConfirmed).not.toHaveBeenCalled();
  });

  it('stops polling and triggers onConflict when polled run reaches terminal completed status', async () => {
    vi.useFakeTimers();
    vi.spyOn(aiApi, 'cancelAiRun').mockResolvedValue(cancellationResponse('run-done', 'cancel_requested'));
    vi.spyOn(aiApi, 'getAiRunCancellation').mockResolvedValue({
      ...cancellationResponse('run-done', 'cancel_requested'),
      run: {
        id: 'run-done',
        agent_key: 'workspace_orchestrator',
        intent: 'workspace_orchestrator',
        status: 'completed',
        model: 'fake',
        created_at: '2026-07-23T00:00:00Z',
      },
    });
    const onConflict = vi.fn();
    const onConfirmed = vi.fn();
    const { result } = renderHook(() => useAiRunCancellation({
      pollIntervalMs: 25,
      onConflict,
      onConfirmed,
    }));

    let caughtError: unknown = null;
    await act(async () => {
      const promise = result.current.cancelRun('run-done', new AbortController()).catch((err) => {
        caughtError = err;
      });
      await vi.advanceTimersByTimeAsync(100);
      await promise;
    });

    expect(caughtError).toBeInstanceOf(Error);
    expect(result.current.getCancellationState('run-done').phase).toBe('failed');
    expect(onConflict).toHaveBeenCalledWith('run-done');
    expect(onConfirmed).not.toHaveBeenCalled();
  });
});
