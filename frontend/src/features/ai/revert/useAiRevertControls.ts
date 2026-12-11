import { useCallback, useEffect, useRef, useState } from 'react';
import { parseUtcIsoTimestamp } from '../../../lib/date';

export const HIGH_IMPACT_REVERT_CONFIRM_RESET_MS = 20_000;

export function computeNextRevertClockDelayMs(
  deadlines: readonly (string | null | undefined)[],
  effectiveNowMs: number,
): number | null {
  if (!Number.isFinite(effectiveNowMs)) return null;
  let nextDelay = Number.POSITIVE_INFINITY;
  for (const deadline of deadlines) {
    if (!deadline) continue;
    const deadlineMs = parseUtcIsoTimestamp(deadline);
    if (deadlineMs === null) continue;
    const remaining = deadlineMs - effectiveNowMs;
    if (remaining < 0) continue;
    if (remaining === 0) {
      nextDelay = Math.min(nextDelay, 1);
    } else if (remaining < 60_000) {
      nextDelay = Math.min(nextDelay, remaining + 1);
    } else if (remaining === 60_000) {
      nextDelay = Math.min(nextDelay, 1);
    } else {
      const untilMinuteBoundary = remaining % 60_000;
      const step = untilMinuteBoundary > 0 ? untilMinuteBoundary : 60_000;
      nextDelay = Math.min(nextDelay, step);
    }
  }
  return Number.isFinite(nextDelay) ? Math.max(1, nextDelay) : null;
}

export function useAiRevertClock(
  serverNow: string,
  deadlines: readonly (string | null | undefined)[],
  options?: {
    active?: boolean;
    fallbackToClientNow?: boolean;
  },
): number {
  const active = options?.active ?? true;
  const fallbackToClientNow = options?.fallbackToClientNow ?? false;

  const [clock, setClock] = useState(() => {
    const parsed = parseUtcIsoTimestamp(serverNow);
    const clientNowMs = Date.now();
    return {
      serverNow,
      offsetMs: parsed !== null
        ? parsed - clientNowMs
        : (fallbackToClientNow ? 0 : Number.NaN),
      clientNowMs,
      tick: 0,
    };
  });

  useEffect(() => {
    const parsed = parseUtcIsoTimestamp(serverNow);
    const clientNowMs = Date.now();
    setClock((current) => ({
      serverNow,
      offsetMs: parsed !== null
        ? parsed - clientNowMs
        : (fallbackToClientNow ? 0 : Number.NaN),
      clientNowMs,
      tick: current.tick + 1,
    }));
  }, [fallbackToClientNow, serverNow]);

  const parsedCurrentServerNow = parseUtcIsoTimestamp(serverNow);
  const effectiveNowMs = clock.serverNow === serverNow
    ? clock.clientNowMs + clock.offsetMs
    : (parsedCurrentServerNow !== null
      ? parsedCurrentServerNow
      : (fallbackToClientNow ? Date.now() : Number.NaN));

  const nextDelayMs = active ? computeNextRevertClockDelayMs(deadlines, effectiveNowMs) : null;

  useEffect(() => {
    if (nextDelayMs === null) return undefined;
    const elapsedMs = clock.serverNow === serverNow
      ? Math.max(0, Date.now() - clock.clientNowMs)
      : 0;
    const scheduledDelayMs = Math.max(1, nextDelayMs - elapsedMs);
    const timer = window.setTimeout(() => {
      setClock((current) => ({
        ...current,
        clientNowMs: Date.now(),
        tick: current.tick + 1,
      }));
    }, scheduledDelayMs);
    return () => window.clearTimeout(timer);
  }, [clock.clientNowMs, clock.serverNow, clock.tick, effectiveNowMs, nextDelayMs, serverNow]);

  return effectiveNowMs;
}

export function useAiHighImpactRevertConfirm(args: {
  highImpact: boolean;
  canConfirm: boolean;
  resetKey: string;
}) {
  const { highImpact, canConfirm, resetKey } = args;
  const [confirming, setConfirming] = useState(false);
  const confirmGroupRef = useRef<HTMLDivElement | null>(null);
  const triggerBtnRef = useRef<HTMLButtonElement | null>(null);
  const cancelBtnRef = useRef<HTMLButtonElement | null>(null);
  const restoreTriggerFocusRef = useRef(false);

  const enterConfirm = useCallback(() => {
    if (!highImpact || !canConfirm) return;
    restoreTriggerFocusRef.current = false;
    setConfirming(true);
  }, [canConfirm, highImpact]);

  const cancelConfirm = useCallback(() => {
    restoreTriggerFocusRef.current = true;
    setConfirming(false);
  }, []);

  const clearConfirm = useCallback(() => {
    restoreTriggerFocusRef.current = false;
    setConfirming(false);
  }, []);

  useEffect(() => {
    if (!confirming) {
      if (restoreTriggerFocusRef.current) {
        restoreTriggerFocusRef.current = false;
        triggerBtnRef.current?.focus();
      }
      return undefined;
    }
    if (!highImpact || !canConfirm) {
      restoreTriggerFocusRef.current = false;
      setConfirming(false);
      return undefined;
    }
    // Move focus safely to the non-destructive "取消" button so keyboard Enter
    // or double-tap on "撤销" never accidentally confirms a high-impact revert.
    cancelBtnRef.current?.focus();
    const resetTimer = window.setTimeout(() => {
      const active = document.activeElement;
      if (active && confirmGroupRef.current?.contains(active)) {
        restoreTriggerFocusRef.current = true;
      }
      setConfirming(false);
    }, HIGH_IMPACT_REVERT_CONFIRM_RESET_MS);
    return () => window.clearTimeout(resetTimer);
  }, [canConfirm, confirming, highImpact, resetKey]);

  useEffect(() => {
    restoreTriggerFocusRef.current = false;
    setConfirming(false);
  }, [resetKey]);

  return {
    confirming,
    confirmGroupRef,
    triggerBtnRef,
    cancelBtnRef,
    enterConfirm,
    cancelConfirm,
    clearConfirm,
  };
}
