import { useCallback, useEffect, useRef, useState } from 'react';
import type { AiTimelineStreamResult } from '../../../api/aiApi';
import { api, isApiError, refreshAuthSession } from '../../../api/client';
import type { AiTimelineEvent } from '../../../api/types';

export type AiLiveSyncStatus = 'idle' | 'streaming' | 'reconnecting' | 'fallback';

export type AiLiveTailCursor = {
  lastSequence: number;
  lastEventId: string | null;
};

const BASE_RECONNECT_DELAY_MS = 1000;
const MAX_RECONNECT_DELAY_MS = 10_000;
const FALLBACK_THRESHOLD_ATTEMPTS = 4;
const STABLE_CONNECTION_MS = 5000;

type ActiveTailSession = {
  conversationId: string;
  handoffToken: number;
  disposed: boolean;
  attempt: number;
  authRefreshedForCurrentFailure: boolean;
  controller: AbortController | null;
  reconnectTimer: number | null;
  stabilityTimer: number | null;
  inFlight: boolean;
};

export function useAiConversationLiveTail(args: {
  conversationId: string | null;
  activeRunId: string | null;
  shouldTail: boolean;
  hasLocalPostStream?: boolean;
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
    hasLocalPostStream = false,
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
  const shouldTailRef = useRef(shouldTail);
  shouldTailRef.current = shouldTail;
  const hasLocalPostStreamRef = useRef(hasLocalPostStream);
  hasLocalPostStreamRef.current = hasLocalPostStream;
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

  const sessionRef = useRef<ActiveTailSession | null>(null);
  const settledGuardRef = useRef<{
    conversationId: string;
    runId: string | null;
    handoffToken: number;
  } | null>(null);
  const triggerImmediateReconnectRef = useRef<(() => boolean) | null>(null);

  const disposeSession = useCallback(() => {
    const session = sessionRef.current;
    if (!session) return;
    session.disposed = true;
    if (session.reconnectTimer !== null) {
      window.clearTimeout(session.reconnectTimer);
      session.reconnectTimer = null;
    }
    if (session.stabilityTimer !== null) {
      window.clearTimeout(session.stabilityTimer);
      session.stabilityTimer = null;
    }
    session.controller?.abort();
    session.controller = null;
    sessionRef.current = null;
    triggerImmediateReconnectRef.current = null;
  }, []);

  // Hard lifecycle boundary: switching conversations, local POST stream takeover,
  // or unmount always aborts immediately.
  useEffect(() => {
    if (!conversationId || hasLocalPostStream) {
      disposeSession();
      setLiveSyncStatus('idle');
      return undefined;
    }
    return () => {
      disposeSession();
      setLiveSyncStatus('idle');
    };
  }, [conversationId, disposeSession, hasLocalPostStream]);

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
    if (!conversationId || hasLocalPostStream) return;

    const existing = sessionRef.current;
    if (!shouldTail) {
      // If we are waiting on a reconnect timer (not actively streaming), stop
      // immediately. If a live stream is currently open on this same conversation,
      // allow it to drain trailing events (e.g. part.appended + run.terminal) until
      // the server closes EOF cleanly so onStreamSettled always runs.
      if (existing && !existing.inFlight) {
        disposeSession();
        setLiveSyncStatus('idle');
      }
      return;
    }

    const settled = settledGuardRef.current;
    if (
      settled
      && settled.conversationId === conversationId
      && handoffToken <= settled.handoffToken
      && (!activeRunIdRef.current || activeRunIdRef.current === settled.runId)
    ) {
      return;
    }
    if (settled && settled.conversationId === conversationId && handoffToken > settled.handoffToken) {
      settledGuardRef.current = null;
    }

    // Reuse an already-open session for the same conversation unless a newer
    // handoff explicitly requested a fresh connection.
    if (existing && existing.conversationId === conversationId && !existing.disposed) {
      if (handoffToken <= existing.handoffToken) {
        return;
      }
      disposeSession();
    }

    const session: ActiveTailSession = {
      conversationId,
      handoffToken,
      disposed: false,
      attempt: 0,
      authRefreshedForCurrentFailure: false,
      controller: null,
      reconnectTimer: null,
      stabilityTimer: null,
      inFlight: false,
    };
    sessionRef.current = session;

    const clearReconnectTimer = () => {
      if (session.reconnectTimer !== null) {
        window.clearTimeout(session.reconnectTimer);
        session.reconnectTimer = null;
      }
    };

    const clearStabilityTimer = () => {
      if (session.stabilityTimer !== null) {
        window.clearTimeout(session.stabilityTimer);
        session.stabilityTimer = null;
      }
    };

    const finishSession = () => {
      clearReconnectTimer();
      clearStabilityTimer();
      session.controller = null;
      session.inFlight = false;
      if (sessionRef.current === session) {
        sessionRef.current = null;
        triggerImmediateReconnectRef.current = null;
      }
      setLiveSyncStatus('idle');
    };

    const markConnectionStable = () => {
      clearStabilityTimer();
      session.attempt = 0;
      session.authRefreshedForCurrentFailure = false;
      setLiveSyncStatus('streaming');
    };

    const connect = async () => {
      if (session.disposed || hasLocalPostStreamRef.current) return;
      clearReconnectTimer();
      clearStabilityTimer();
      const controller = new AbortController();
      session.controller = controller;
      session.inFlight = true;
      const cursor = getCursorRef.current(conversationId);
      try {
        const result = await api.streamAiConversationEvents(conversationId, {
          afterSequence: cursor.lastSequence,
          lastEventId: cursor.lastEventId,
          follow: true,
          signal: controller.signal,
          onOpen: () => {
            if (session.disposed || controller.signal.aborted) return;
            if (session.attempt === 0) {
              setLiveSyncStatus('streaming');
            }
            // FastAPI StreamingResponse sends HTTP 200 before executing the SSE
            // generator. Only reset backoff once a data/keepalive frame arrives
            // or the stream remains healthy past STABLE_CONNECTION_MS.
            clearStabilityTimer();
            session.stabilityTimer = window.setTimeout(() => {
              session.stabilityTimer = null;
              if (!session.disposed && !controller.signal.aborted) {
                markConnectionStable();
              }
            }, STABLE_CONNECTION_MS);
          },
          onKeepalive: () => {
            if (session.disposed || controller.signal.aborted) return;
            markConnectionStable();
          },
          onTimelineEvent: (event) => {
            if (session.disposed || controller.signal.aborted) return;
            markConnectionStable();
            onTimelineEventRef.current(event);
          },
        });
        clearStabilityTimer();
        if (session.disposed || controller.signal.aborted) return;
        settledGuardRef.current = {
          conversationId,
          runId: activeRunIdRef.current,
          handoffToken: session.handoffToken,
        };
        finishSession();
        onStreamSettledRef.current?.(conversationId, result);
      } catch (error) {
        clearStabilityTimer();
        session.inFlight = false;
        if (session.disposed || controller.signal.aborted) return;
        if (isApiError(error) && error.status === 404) {
          settledGuardRef.current = {
            conversationId,
            runId: activeRunIdRef.current,
            handoffToken: session.handoffToken,
          };
          finishSession();
          onStreamStoppedRef.current?.(conversationId);
          onInaccessibleConversationRef.current?.(conversationId);
          return;
        }
        if (isApiError(error) && error.status === 401) {
          if (!session.authRefreshedForCurrentFailure && shouldTailRef.current) {
            session.authRefreshedForCurrentFailure = true;
            setLiveSyncStatus('reconnecting');
            try {
              await refreshAuthSession();
              if (!session.disposed && !controller.signal.aborted && !hasLocalPostStreamRef.current) {
                void connect();
              }
              return;
            } catch {
              if (session.disposed || controller.signal.aborted) return;
            }
          }
          settledGuardRef.current = {
            conversationId,
            runId: activeRunIdRef.current,
            handoffToken: session.handoffToken,
          };
          finishSession();
          onStreamStoppedRef.current?.(conversationId);
          return;
        }
        if (isApiError(error) && error.status === 403) {
          settledGuardRef.current = {
            conversationId,
            runId: activeRunIdRef.current,
            handoffToken: session.handoffToken,
          };
          finishSession();
          onStreamStoppedRef.current?.(conversationId);
          return;
        }
        // If the conversation already transitioned out of active running while
        // draining, stop cleanly instead of retrying forever.
        if (!shouldTailRef.current) {
          finishSession();
          onStreamStoppedRef.current?.(conversationId);
          return;
        }
        session.attempt += 1;
        setLiveSyncStatus(session.attempt >= FALLBACK_THRESHOLD_ATTEMPTS ? 'fallback' : 'reconnecting');
        const delayMs = Math.min(
          MAX_RECONNECT_DELAY_MS,
          BASE_RECONNECT_DELAY_MS * 2 ** (session.attempt - 1),
        );
        session.reconnectTimer = window.setTimeout(() => {
          session.reconnectTimer = null;
          if (!session.disposed && shouldTailRef.current && !hasLocalPostStreamRef.current) {
            void connect();
          } else if (!session.disposed) {
            finishSession();
          }
        }, delayMs);
      } finally {
        if (session.controller === controller) {
          session.controller = null;
        }
      }
    };

    triggerImmediateReconnectRef.current = () => {
      if (session.disposed || session.reconnectTimer === null) return false;
      clearReconnectTimer();
      clearStabilityTimer();
      session.attempt = 0;
      session.authRefreshedForCurrentFailure = false;
      setLiveSyncStatus('reconnecting');
      void connect();
      return true;
    };

    void connect();
  }, [conversationId, disposeSession, handoffToken, hasLocalPostStream, reopenSeq, shouldTail]);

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
