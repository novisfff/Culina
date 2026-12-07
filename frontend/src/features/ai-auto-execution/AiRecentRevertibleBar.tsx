import { useEffect, useMemo, useRef, useState } from 'react';
import type { AiResultCard, AiRevertibleOperationItem } from '../../api/types';
import {
  AiOperationRevertBoundary,
  type AiOperationRevertController,
  useAiOperationRevertWithController,
} from './useAiOperationRevert';

const CONFIRM_RESET_MS = 5_000;

function revertTargetKey(item: Pick<AiRevertibleOperationItem, 'operation_id' | 'changeset_id'>): string {
  return item.changeset_id ? `changeset:${item.changeset_id}` : item.operation_id;
}

function formatRelativeRemaining(remainingMs: number): string {
  if (remainingMs < 60_000) return '不足 1 分钟';
  const minutes = Math.ceil(remainingMs / 60_000);
  return `剩余 ${minutes} 分钟`;
}

function RevertibleActionRow({
  item,
  controller,
  conversationId,
  effectiveNowMs,
  onResultCard,
  onInitiateRevert,
  showMeta = true,
}: {
  item: AiRevertibleOperationItem;
  controller: AiOperationRevertController;
  conversationId: string;
  effectiveNowMs: number;
  onResultCard: (card: AiResultCard) => void;
  onInitiateRevert: (targetKey: string, title: string) => void;
  showMeta?: boolean;
}) {
  const [confirming, setConfirming] = useState(false);
  const confirmTimerRef = useRef<number | null>(null);
  const cancelBtnRef = useRef<HTMLButtonElement | null>(null);
  const triggerBtnRef = useRef<HTMLButtonElement | null>(null);
  const confirmGroupRef = useRef<HTMLDivElement | null>(null);
  const prevConfirmingRef = useRef(false);

  const revert = useAiOperationRevertWithController(controller, {
    operationId: item.operation_id,
    changesetId: item.changeset_id,
    conversationId,
    onResultCard,
  });

  const deadlineMs = Date.parse(item.revertible_until);
  const remainingMs = Number.isFinite(deadlineMs) ? Math.max(0, deadlineMs - effectiveNowMs) : 0;
  const expired = Number.isFinite(deadlineMs) && effectiveNowMs > deadlineMs;
  const warningId = `ai-recent-revert-warn-${item.changeset_id ?? item.operation_id}`;

  useEffect(() => {
    if (!confirming) return undefined;
    confirmTimerRef.current = window.setTimeout(() => {
      setConfirming(false);
    }, CONFIRM_RESET_MS);
    return () => {
      if (confirmTimerRef.current !== null) {
        window.clearTimeout(confirmTimerRef.current);
        confirmTimerRef.current = null;
      }
    };
  }, [confirming]);

  useEffect(() => {
    if (confirming && (revert.isPending || expired || revert.isPermanentConflict)) {
      setConfirming(false);
    }
  }, [confirming, expired, revert.isPending, revert.isPermanentConflict]);

  useEffect(() => {
    const wasConfirming = prevConfirmingRef.current;
    prevConfirmingRef.current = confirming;
    if (!wasConfirming && confirming) {
      cancelBtnRef.current?.focus();
    } else if (wasConfirming && !confirming && !revert.isPending && !expired) {
      const active = document.activeElement;
      if (active === document.body || (active && confirmGroupRef.current?.contains(active))) {
        triggerBtnRef.current?.focus();
      }
    }
  }, [confirming, expired, revert.isPending]);

  const handleTrigger = () => {
    if (item.high_impact && !confirming) {
      setConfirming(true);
      return;
    }
    setConfirming(false);
    onInitiateRevert(revertTargetKey(item), item.title);
    revert.mutate(item.operation_id);
  };

  return (
    <div className="ai-recent-revert-row">
      <div className="ai-recent-revert-copy">
        <span className="ai-recent-revert-title">{item.title}</span>
        {showMeta ? (
          <span className="ai-recent-revert-meta">
            {item.summary} · {formatRelativeRemaining(remainingMs)}
          </span>
        ) : (
          <span className="ai-recent-revert-meta">{formatRelativeRemaining(remainingMs)}</span>
        )}
        {confirming ? (
          <span id={warningId} className="ai-recent-revert-warning" role="status" aria-live="polite">
            {item.kind === 'changeset' ? '将整包回滚组合方案变更' : '将回滚关联库存/做菜记录'}
          </span>
        ) : null}
        {revert.announcement && !confirming ? (
          <span
            className={revert.isError ? 'ai-recent-revert-warning' : 'ai-recent-revert-status'}
            role={revert.isError ? 'alert' : 'status'}
            aria-live={revert.isError ? undefined : 'polite'}
          >
            {revert.announcement}
          </span>
        ) : null}
      </div>
      <div className="ai-recent-revert-controls" ref={confirmGroupRef}>
        {confirming ? (
          <>
            <button
              key="confirm"
              type="button"
              className="ai-recent-revert-btn is-confirming-danger"
              disabled={revert.isPending || expired}
              aria-describedby={warningId}
              onClick={handleTrigger}
            >
              确认撤销
            </button>
            <button
              key="cancel"
              ref={cancelBtnRef}
              type="button"
              className="ai-recent-revert-cancel-btn"
              onClick={() => setConfirming(false)}
            >
              取消
            </button>
          </>
        ) : (
          <button
            key="trigger"
            ref={triggerBtnRef}
            type="button"
            className="ai-recent-revert-btn"
            disabled={revert.isPending || expired}
            aria-busy={revert.isPending || undefined}
            aria-label={`撤销「${item.title}」`}
            onClick={handleTrigger}
          >
            {revert.isPending ? '撤销中…' : '撤销'}
          </button>
        )}
      </div>
    </div>
  );
}

function AiRecentRevertibleBarInner({
  conversationId,
  items,
  serverNow,
  onResultCard,
  controller,
  compact = false,
}: {
  conversationId: string;
  items: readonly AiRevertibleOperationItem[];
  serverNow: string;
  onResultCard: (card: AiResultCard) => void;
  controller: AiOperationRevertController;
  compact?: boolean;
}) {
  const [expanded, setExpanded] = useState(false);
  const [initiatedTitles, setInitiatedTitles] = useState<Record<string, string>>({});
  const [dismissedConflictKeys, setDismissedConflictKeys] = useState<string[]>([]);
  const [clockOffsetMs, setClockOffsetMs] = useState(() => {
    const parsed = Date.parse(serverNow);
    return Number.isFinite(parsed) ? parsed - Date.now() : 0;
  });
  const [nowTickMs, setNowTickMs] = useState(() => Date.now());

  useEffect(() => {
    const parsed = Date.parse(serverNow);
    if (Number.isFinite(parsed)) {
      setClockOffsetMs(parsed - Date.now());
      setNowTickMs(Date.now());
    }
  }, [serverNow]);

  useEffect(() => {
    setExpanded(false);
    setInitiatedTitles({});
    setDismissedConflictKeys([]);
  }, [conversationId]);

  const effectiveNowMs = nowTickMs + clockOffsetMs;

  const activeItems = useMemo(() => (
    items.filter((item) => {
      const deadlineMs = Date.parse(item.revertible_until);
      if (Number.isFinite(deadlineMs) && effectiveNowMs > deadlineMs) {
        return false;
      }
      const targetKey = revertTargetKey(item);
      const phase = controller.states.get(targetKey)?.phase;
      if (phase === 'succeeded' || phase === 'permanent_conflict') {
        return false;
      }
      return true;
    })
  ), [controller.states, effectiveNowMs, items]);

  const conflictNotices = useMemo(() => {
    const dismissedSet = new Set(dismissedConflictKeys);
    const notices: Array<{ targetKey: string; title: string; message: string }> = [];
    for (const [targetKey, title] of Object.entries(initiatedTitles)) {
      if (dismissedSet.has(targetKey)) continue;
      const state = controller.states.get(targetKey);
      if (state?.phase === 'permanent_conflict') {
        notices.push({
          targetKey,
          title,
          message: state.announcement || '该操作当前无法撤销',
        });
      }
    }
    return notices;
  }, [controller.states, dismissedConflictKeys, initiatedTitles]);

  useEffect(() => {
    if (activeItems.length === 0) return undefined;
    let nextDelay = 60_000;
    for (const item of activeItems) {
      const deadlineMs = Date.parse(item.revertible_until);
      if (!Number.isFinite(deadlineMs)) continue;
      const remaining = deadlineMs - effectiveNowMs;
      if (remaining <= 0) {
        nextDelay = Math.min(nextDelay, 50);
      } else if (remaining < 60_000) {
        nextDelay = Math.min(nextDelay, remaining + 50);
      } else if (remaining === 60_000) {
        nextDelay = Math.min(nextDelay, 50);
      } else {
        const untilMinuteBoundary = remaining % 60_000;
        const step = untilMinuteBoundary > 0 ? untilMinuteBoundary : 60_000;
        nextDelay = Math.min(nextDelay, step + 50);
      }
    }
    const timer = window.setTimeout(() => setNowTickMs(Date.now()), Math.max(50, nextDelay));
    return () => window.clearTimeout(timer);
  }, [activeItems, effectiveNowMs]);

  const handleInitiateRevert = (targetKey: string, title: string) => {
    setInitiatedTitles((current) => (current[targetKey] === title ? current : { ...current, [targetKey]: title }));
    setDismissedConflictKeys((current) => current.filter((key) => key !== targetKey));
  };

  const handleDismissConflict = (targetKey: string) => {
    setDismissedConflictKeys((current) => (current.includes(targetKey) ? current : [...current, targetKey]));
  };

  if (activeItems.length === 0 && conflictNotices.length === 0) return null;

  const latest = activeItems[0] ?? null;
  const hasMultiple = activeItems.length > 1;

  return (
    <section
      className={`ai-recent-revert-bar${compact ? ' is-compact' : ''}${expanded ? ' is-expanded' : ''}`}
      aria-label="最近 1 小时可撤销操作"
    >
      {latest ? (
        <div className="ai-recent-revert-summary">
          <span className="ai-recent-revert-badge" aria-hidden="true">
            <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
              <path d="M3.5 6.5H10a3 3 0 1 1 0 6H7.5" />
              <path d="M6 4 3.5 6.5 6 9" />
            </svg>
          </span>
          <span className="ai-recent-revert-heading">最近可撤销</span>
          <span className="ai-recent-revert-count">{activeItems.length} 项</span>
          {!hasMultiple ? (
            <div className="ai-recent-revert-single">
              <RevertibleActionRow
                item={latest}
                controller={controller}
                conversationId={conversationId}
                effectiveNowMs={effectiveNowMs}
                onResultCard={onResultCard}
                onInitiateRevert={handleInitiateRevert}
                showMeta={false}
              />
            </div>
          ) : (
            <div className="ai-recent-revert-multi-head">
              <span className="ai-recent-revert-preview">{latest.title}</span>
              <button
                type="button"
                className="ai-recent-revert-toggle"
                aria-expanded={expanded}
                onClick={() => setExpanded((value) => !value)}
              >
                {expanded ? '收起' : `查看全部 (${activeItems.length})`}
              </button>
            </div>
          )}
        </div>
      ) : null}
      {hasMultiple && expanded ? (
        <div className="ai-recent-revert-list">
          {activeItems.map((item) => (
            <RevertibleActionRow
              key={item.changeset_id ? `cs:${item.changeset_id}` : item.operation_id}
              item={item}
              controller={controller}
              conversationId={conversationId}
              effectiveNowMs={effectiveNowMs}
              onResultCard={onResultCard}
              onInitiateRevert={handleInitiateRevert}
            />
          ))}
        </div>
      ) : null}
      {conflictNotices.length > 0 ? (
        <div className={`ai-recent-revert-conflicts${latest ? ' has-divider' : ''}`}>
          {conflictNotices.map((notice) => (
            <div key={notice.targetKey} className="ai-recent-revert-conflict-row" role="alert">
              <div className="ai-recent-revert-copy">
                <span className="ai-recent-revert-title">{notice.title}</span>
                <span className="ai-recent-revert-warning">{notice.message}</span>
              </div>
              <button
                type="button"
                className="ai-recent-revert-dismiss-btn"
                onClick={() => handleDismissConflict(notice.targetKey)}
              >
                知道了
              </button>
            </div>
          ))}
        </div>
      ) : null}
    </section>
  );
}

export function AiRecentRevertibleBar({
  conversationId,
  items,
  serverNow,
  onResultCard,
  compact = false,
}: {
  conversationId: string;
  items: readonly AiRevertibleOperationItem[];
  serverNow: string;
  onResultCard: (card: AiResultCard) => void;
  compact?: boolean;
}) {
  if (!conversationId) return null;
  return (
    <AiOperationRevertBoundary>
      {(controller) => (
        <AiRecentRevertibleBarInner
          conversationId={conversationId}
          items={items}
          serverNow={serverNow}
          onResultCard={onResultCard}
          controller={controller}
          compact={compact}
        />
      )}
    </AiOperationRevertBoundary>
  );
}
