import { useCallback, useEffect, useRef, useState } from 'react';
import { aiApi } from '../api/aiApi';
import type {
  AiRunCancellationPhase,
  AiRunCancellationResponse,
} from '../api/types';
import { isApiError } from '../api/request';
import { abortAiStream } from '../lib/aiStreamAbort';
import { cancellationStateFromError } from './aiRunCancellationState';

type CancellationState = {
  phase: AiRunCancellationPhase;
  error: string;
  response?: AiRunCancellationResponse;
};

type UseAiRunCancellationOptions = {
  pollIntervalMs?: number;
  maxPollDurationMs?: number;
  onConfirmed?: (runId: string, response: AiRunCancellationResponse) => void;
  onConflict?: (runId: string) => void;
};

const IDLE_CANCELLATION_STATE: CancellationState = {
  phase: 'idle',
  error: '',
};

const DEFAULT_MAX_POLL_DURATION_MS = 15_000;
const NON_CANCELLED_TERMINAL_RUN_STATUSES = new Set(['completed', 'failed']);

function isCancellationConfirmed(response: AiRunCancellationResponse) {
  return response.run?.status === 'cancelled'
    || response.outcome === 'cancelled'
    || response.outcome === 'already_cancelled';
}

function isNonCancelledTerminal(response: AiRunCancellationResponse) {
  const runStatus = (response.run?.status ?? '').toLowerCase();
  return NON_CANCELLED_TERMINAL_RUN_STATUSES.has(runStatus);
}

function wait(ms: number, signal?: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('Aborted', 'AbortError'));
      return;
    }
    const onAbort = () => {
      window.clearTimeout(timer);
      reject(new DOMException('Aborted', 'AbortError'));
    };
    const timer = window.setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

export function useAiRunCancellation(options: UseAiRunCancellationOptions) {
  const promiseByRunIdRef = useRef<Record<string, Promise<AiRunCancellationResponse>>>({});
  const pollControllersRef = useRef<Set<AbortController>>(new Set());
  const isMountedRef = useRef(true);
  const optionsRef = useRef(options);
  optionsRef.current = options;
  const [stateByRunId, setStateByRunId] = useState<Record<string, CancellationState>>({});

  useEffect(() => {
    isMountedRef.current = true;
    const controllers = pollControllersRef.current;
    return () => {
      isMountedRef.current = false;
      for (const pollController of controllers) {
        pollController.abort();
      }
      controllers.clear();
    };
  }, []);

  const updateState = useCallback((runId: string, state: CancellationState) => {
    if (!isMountedRef.current) return;
    setStateByRunId((current) => ({ ...current, [runId]: state }));
  }, []);

  const cancelRun = useCallback((
    runId: string,
    controller: AbortController,
  ): Promise<AiRunCancellationResponse> => {
    const existing = promiseByRunIdRef.current[runId];
    if (existing) {
      return existing;
    }

    const pollController = new AbortController();
    pollControllersRef.current.add(pollController);
    updateState(runId, { phase: 'requesting', error: '' });
    const cancellation = (async () => {
      try {
        let response = await aiApi.cancelAiRun(runId, { signal: pollController.signal });
        if (!isMountedRef.current || pollController.signal.aborted) {
          return response;
        }
        abortAiStream(controller, { type: 'cancel_accepted', runId });
        if (!isCancellationConfirmed(response)) {
          if (isNonCancelledTerminal(response)) {
            const terminalError = new Error('任务已结束，无法取消。');
            updateState(runId, { phase: 'failed', error: terminalError.message, response });
            optionsRef.current.onConflict?.(runId);
            throw terminalError;
          }
          updateState(runId, { phase: 'cancelling', error: '', response });
          const intervalMs = optionsRef.current.pollIntervalMs ?? 250;
          const maxDurationMs = optionsRef.current.maxPollDurationMs ?? DEFAULT_MAX_POLL_DURATION_MS;
          const startedAt = Date.now();
          let pollCount = 0;
          const maxPolls = Math.max(1, Math.ceil(maxDurationMs / Math.max(1, intervalMs)));
          do {
            if (pollCount >= maxPolls || (pollCount > 0 && Date.now() - startedAt >= maxDurationMs)) {
              throw new Error('停止任务等待超时，请刷新状态后重试。');
            }
            pollCount += 1;
            await wait(intervalMs, pollController.signal);
            if (!isMountedRef.current || pollController.signal.aborted) {
              return response;
            }
            response = await aiApi.getAiRunCancellation(runId, { signal: pollController.signal });
            if (!isMountedRef.current || pollController.signal.aborted) {
              return response;
            }
            if (isNonCancelledTerminal(response)) {
              const terminalError = new Error('任务已结束，无法取消。');
              updateState(runId, { phase: 'failed', error: terminalError.message, response });
              optionsRef.current.onConflict?.(runId);
              throw terminalError;
            }
          } while (!isCancellationConfirmed(response));
        }
        updateState(runId, { phase: 'cancelled', error: '', response });
        optionsRef.current.onConfirmed?.(runId, response);
        return response;
      } catch (error) {
        if (!isMountedRef.current || pollController.signal.aborted) {
          return undefined as unknown as AiRunCancellationResponse;
        }
        const projection = cancellationStateFromError(error);
        updateState(runId, {
          phase: projection.phase,
          error: projection.error,
        });
        if (isApiError(error) && error.status === 409) {
          optionsRef.current.onConflict?.(runId);
        }
        throw error;
      } finally {
        pollControllersRef.current.delete(pollController);
      }
    })();
    promiseByRunIdRef.current[runId] = cancellation;
    void cancellation.then(
      () => {
        if (promiseByRunIdRef.current[runId] === cancellation) {
          delete promiseByRunIdRef.current[runId];
        }
      },
      () => {
        if (promiseByRunIdRef.current[runId] === cancellation) {
          delete promiseByRunIdRef.current[runId];
        }
      },
    );
    return cancellation;
  }, [updateState]);

  const getCancellationState = useCallback(
    (runId: string) => stateByRunId[runId] ?? IDLE_CANCELLATION_STATE,
    [stateByRunId],
  );

  const clearCancellation = useCallback((runId: string) => {
    setStateByRunId((current) => {
      if (!(runId in current)) {
        return current;
      }
      const next = { ...current };
      delete next[runId];
      return next;
    });
  }, []);

  return {
    cancelRun,
    getCancellationState,
    clearCancellation,
  };
}
