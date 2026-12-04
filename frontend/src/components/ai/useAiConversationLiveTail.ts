import { useCallback, useEffect, useRef, useState } from 'react';
import type { AiTimelineStreamResult } from '../../api/aiApi';
import { api, isApiError, refreshAuthSession } from '../../api/client';
import type { AiTimelineEvent } from '../../api/types';

export type AiLiveSyncStatus = 'idle' | 'streaming' | 'reconnecting' | 'fallback';

export type AiLiveTailCursor = {
  lastSequence: number;
  lastEventId: string | null;
};

const BASE_RECONNECT_DELAY_MS = 1000;
const MAX_RECONNECT_DELAY_MS = 10_000;
const FALLBACK_THRESHOLD_ATTEMPTS = 4;
const STABLE_CONNECTION_MS = 5000;

export function useAiConversationLiveTail(args: {
  conversationId: string | null;
  activeRunId: string | null;
  shouldTail: boolean;
  handoffToken: number;
  getCursor: (conversationId: string) => AiLiveTailCursor;
  onTimelineEvent: (event: AiTimelineEvent) => void;
  onStreamSettled?: (conversationId: string, result: AiTimelineStreamResult) => void;
  onStreamStopped?: (conversationId: string) => void;
  onInaccessibleConversation?: (conversationId: string) => void;
  onVisibilityResync?: (conversationId: string) => void;
}) {
  const {
    conversationId,
    activeRunId,
    shouldTail,
    handoffToken,
    getCursor,
    onTimelineEvent,
    onStreamSettled,
    onStreamStopped,
    onInaccessibleConversation,
    onVisibilityResync,
  } = args;

  const [liveSyncStatus, setLiveSyncStatus] = useState<AiLiveSyncStatus>('idle');
  const [reopenSeq, setReopenSeq] = useState(0);

  const activeRunIdRef = useRef(activeRunId);
  activeRunIdRef.current = activeRunId;
  const getCursorRef = useRef(getCursor);
  getCursorRef.current = getCursor;
  const onTimelineEventRef = useRef(onTimelineEvent);
  onTimelineEventRef.current = onTimelineEvent;
  const onStreamSettledRef = useRef(onStreamSettled);
  onStreamSettledRef.current = onStreamSettled;
  const onStreamStoppedRef = useRef(onStreamStopped);
  onStreamStoppedRef.current = onStreamStopped;
  const onInaccessibleConversationRef = useRef(onInaccessibleConversation);
  onInaccessibleConversationRef.current = onInaccessibleConversation;
  const onVisibilityResyncRef = useRef(onVisibilityResync);
  onVisibilityResyncRef.current = onVisibilityResync;

  const settledGuardRef = useRef<{
    conversationId: string;
    runId: string | null;
    handoffToken: number;
  } | null>(null);
  const triggerImmediateReconnectRef = useRef<(() => boolean) | null>(null);

  useEffect(() => {
    const settled = settledGuardRef.current;
    if (!settled) return;
    if (!conversationId || settled.conversationId !== conversationId || !shouldTail) {
      settledGuardRef.current = null;
      return;
    }
    if (activeRunId && activeRunId !== settled.runId) {
      settledGuardRef.current = null;
      setReopenSeq((current) => current + 1);
    }
  }, [activeRunId, conversationId, shouldTail]);

  const retryNow = useCallback(() => {
    settledGuardRef.current = null;
    if (triggerImmediateReconnectRef.current?.()) {
      return;
    }
    setReopenSeq((current) => current + 1);
  }, []);

  useEffect(() => {
    if (!conversationId || !shouldTail) {
      triggerImmediateReconnectRef.current = null;
      setLiveSyncStatus('idle');
      return undefined;
    }
    const settled = settledGuardRef.current;
    if (
      settled
      && settled.conversationId === conversationId
      && handoffToken <= settled.handoffToken
      && (!activeRunIdRef.current || activeRunIdRef.current === settled.runId)
    ) {
      triggerImmediateReconnectRef.current = null;
      setLiveSyncStatus('idle');
      return undefined;
    }
    if (settled && settled.conversationId === conversationId && handoffToken > settled.handoffToken) {
      settledGuardRef.current = null;
    }

    let isDisposed = false;
    let attempt = 0;
    let authRefreshedForCurrentFailure = false;
    let activeController: AbortController | null = null;
    let reconnectTimer: number | null = null;
    let stabilityTimer: number | null = null;

    const clearReconnectTimer = () => {
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
    };

    const clearStabilityTimer = () => {
      if (stabilityTimer !== null) {
        window.clearTimeout(stabilityTimer);
        stabilityTimer = null;
      }
    };

    const markConnectionStable = () => {
      clearStabilityTimer();
      attempt = 0;
      authRefreshedForCurrentFailure = false;
      setLiveSyncStatus('streaming');
    };

    const connect = async () => {
      if (isDisposed) return;
      clearReconnectTimer();
      clearStabilityTimer();
      const controller = new AbortController();
      activeController = controller;
      const cursor = getCursorRef.current(conversationId);
      try {
        const result = await api.streamAiConversationEvents(conversationId, {
          afterSequence: cursor.lastSequence,
          lastEventId: cursor.lastEventId,
          follow: true,
          signal: controller.signal,
          onOpen: () => {
            if (isDisposed || controller.signal.aborted) return;
            if (attempt === 0) {
              setLiveSyncStatus('streaming');
            }
            // FastAPI StreamingResponse sends HTTP 200 before executing the SSE
            // generator. Only reset backoff once a data/keepalive frame arrives
            // or the stream remains healthy past STABLE_CONNECTION_MS.
            clearStabilityTimer();
            stabilityTimer = window.setTimeout(() => {
              stabilityTimer = null;
              if (!isDisposed && !controller.signal.aborted) {
                markConnectionStable();
              }
            }, STABLE_CONNECTION_MS);
          },
          onKeepalive: () => {
            if (isDisposed || controller.signal.aborted) return;
            markConnectionStable();
          },
          onTimelineEvent: (event) => {
            if (isDisposed || controller.signal.aborted) return;
            markConnectionStable();
            onTimelineEventRef.current(event);
          },
        });
        clearStabilityTimer();
        if (isDisposed || controller.signal.aborted) return;
        settledGuardRef.current = {
          conversationId,
          runId: activeRunIdRef.current,
          handoffToken,
        };
        setLiveSyncStatus('idle');
        onStreamSettledRef.current?.(conversationId, result);
      } catch (error) {
        clearStabilityTimer();
        if (isDisposed || controller.signal.aborted) return;
        if (isApiError(error) && error.status === 404) {
          settledGuardRef.current = {
            conversationId,
            runId: activeRunIdRef.current,
            handoffToken,
          };
          setLiveSyncStatus('idle');
          onStreamStoppedRef.current?.(conversationId);
          onInaccessibleConversationRef.current?.(conversationId);
          return;
        }
        if (isApiError(error) && error.status === 401) {
          if (!authRefreshedForCurrentFailure) {
            authRefreshedForCurrentFailure = true;
            setLiveSyncStatus('reconnecting');
            try {
              await refreshAuthSession();
              if (!isDisposed && !controller.signal.aborted) {
                void connect();
              }
              return;
            } catch {
              if (isDisposed || controller.signal.aborted) return;
            }
          }
          settledGuardRef.current = {
            conversationId,
            runId: activeRunIdRef.current,
            handoffToken,
          };
          setLiveSyncStatus('idle');
          onStreamStoppedRef.current?.(conversationId);
          return;
        }
        if (isApiError(error) && error.status === 403) {
          settledGuardRef.current = {
            conversationId,
            runId: activeRunIdRef.current,
            handoffToken,
          };
          setLiveSyncStatus('idle');
          onStreamStoppedRef.current?.(conversationId);
          return;
        }
        attempt += 1;
        setLiveSyncStatus(attempt >= FALLBACK_THRESHOLD_ATTEMPTS ? 'fallback' : 'reconnecting');
        const delayMs = Math.min(
          MAX_RECONNECT_DELAY_MS,
          BASE_RECONNECT_DELAY_MS * 2 ** (attempt - 1),
        );
        reconnectTimer = window.setTimeout(() => {
          reconnectTimer = null;
          if (!isDisposed) {
            void connect();
          }
        }, delayMs);
      } finally {
        if (activeController === controller) {
          activeController = null;
        }
      }
    };

    triggerImmediateReconnectRef.current = () => {
      if (isDisposed || reconnectTimer === null) return false;
      clearReconnectTimer();
      clearStabilityTimer();
      attempt = 0;
      authRefreshedForCurrentFailure = false;
      setLiveSyncStatus('reconnecting');
      void connect();
      return true;
    };

    void connect();

    return () => {
      isDisposed = true;
      triggerImmediateReconnectRef.current = null;
      clearReconnectTimer();
      clearStabilityTimer();
      activeController?.abort();
      activeController = null;
    };
  }, [conversationId, handoffToken, reopenSeq, shouldTail]);

  useEffect(() => {
    if (!conversationId || typeof document === 'undefined') return undefined;
    const handleVisibilityChange = () => {
      if (document.visibilityState !== 'visible') return;
      if (triggerImmediateReconnectRef.current?.()) {
        return;
      }
      if (settledGuardRef.current?.conversationId === conversationId) {
        settledGuardRef.current = null;
      }
      onVisibilityResyncRef.current?.(conversationId);
    };
    document.addEventListener('visibilitychange', handleVisibilityChange);
    return () => {
      document.removeEventListener('visibilitychange', handleVisibilityChange);
    };
  }, [conversationId]);

  return {
    liveSyncStatus,
    isLiveTailStreaming: liveSyncStatus === 'streaming',
    shouldUseFallbackPolling: liveSyncStatus === 'fallback',
    retryNow,
  };
}
