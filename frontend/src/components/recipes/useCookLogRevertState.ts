import { useEffect, useState } from 'react';
import { isApiError } from '../../api/request';
import type { RecipeCookLog } from '../../api/types/recipe';

export const PERMANENT_COOK_REVERT_BLOCK_CODES = new Set([
  'recipe_cook_revert_expired',
  'recipe_cook_not_revertible',
  'recipe_cook_revert_forbidden',
  'recipe_cook_log_not_found',
  'recipe_cook_inventory_changed',
  'recipe_cook_target_changed',
]);

export function extractCookRevertErrorCode(reason: unknown): string | null {
  if (!isApiError(reason) || !reason.payload || typeof reason.payload !== 'object') {
    return null;
  }
  const payload = reason.payload as { detail?: unknown; code?: unknown };
  if (typeof payload.code === 'string' && payload.code.trim()) {
    return payload.code.trim();
  }
  if (payload.detail && typeof payload.detail === 'object') {
    const detail = payload.detail as { code?: unknown };
    if (typeof detail.code === 'string' && detail.code.trim()) {
      return detail.code.trim();
    }
  }
  return null;
}

export function extractCookApiErrorMessage(reason: unknown, fallback: string): string {
  if (isApiError(reason) && reason.detail) return reason.detail;
  if (reason instanceof Error && reason.message.trim()) return reason.message;
  return fallback;
}

export function useCookLogRevertState({
  resetKey,
  cookLogs,
  onRevertCookLog,
  isExternalReverting,
  fallbackErrorMessage,
}: {
  resetKey: string;
  cookLogs: RecipeCookLog[];
  onRevertCookLog?: (cookLogId: string) => Promise<unknown> | void;
  isExternalReverting?: boolean;
  fallbackErrorMessage: string;
}) {
  const [revertError, setRevertError] = useState<string | null>(null);
  const [revertNotice, setRevertNotice] = useState<string | null>(null);
  const [revertingCookLogId, setRevertingCookLogId] = useState<string | null>(null);
  const [blockedCookLogIds, setBlockedCookLogIds] = useState<Record<string, boolean>>({});
  const [nowMs, setNowMs] = useState(() => Date.now());

  const hasServerRevertible = cookLogs.some((log) => Boolean(log.can_revert && log.revertible_until));

  useEffect(() => {
    setRevertError(null);
    setRevertNotice(null);
    setRevertingCookLogId(null);
  }, [resetKey]);

  useEffect(() => {
    if (!hasServerRevertible) return;
    const timer = window.setInterval(() => setNowMs(Date.now()), 15_000);
    return () => window.clearInterval(timer);
  }, [hasServerRevertible]);

  function isCookLogRevertible(log: RecipeCookLog | null | undefined): boolean {
    if (!log || !onRevertCookLog) return false;
    if (log.status === 'reverted' || !log.can_revert || blockedCookLogIds[log.id]) return false;
    const deadlineMs = log.revertible_until ? Date.parse(log.revertible_until) : Number.NaN;
    return !Number.isNaN(deadlineMs) && deadlineMs >= nowMs;
  }

  const isRevertBusy = Boolean(isExternalReverting || revertingCookLogId);

  async function handleRevertCookLog(cookLogId: string) {
    if (!onRevertCookLog || isRevertBusy) return;
    setRevertError(null);
    setRevertNotice(null);
    setRevertingCookLogId(cookLogId);
    try {
      await onRevertCookLog(cookLogId);
      setRevertNotice('已撤销本次做菜，库存扣减、餐食记录与关联计划已还原。');
    } catch (reason) {
      const code = extractCookRevertErrorCode(reason);
      if (code && PERMANENT_COOK_REVERT_BLOCK_CODES.has(code)) {
        setBlockedCookLogIds((current) => ({ ...current, [cookLogId]: true }));
      }
      setRevertError(extractCookApiErrorMessage(reason, fallbackErrorMessage));
    } finally {
      setRevertingCookLogId(null);
    }
  }

  return {
    revertError,
    revertNotice,
    revertingCookLogId,
    isRevertBusy,
    isCookLogRevertible,
    handleRevertCookLog,
  };
}
