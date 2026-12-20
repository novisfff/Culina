import { useEffect, useMemo, useState } from 'react';
import type { InventoryOperationResult } from '../../api/types/inventory';
import { ActionButton } from '../../components/ui-kit';
import { formatDateTime } from '../../lib/ui';

export type InventoryOperationBannerProps = {
  operation: InventoryOperationResult | null;
  now?: () => number;
  onView?: (operationId: string) => void;
  onRevert?: (operationId: string) => void;
  onOpenHistory?: () => void;
  busy?: boolean;
  className?: string;
};

function compactTimeLabel(iso: string) {
  try {
    return formatDateTime(iso);
  } catch {
    return iso;
  }
}

export function formatCountdown(ms: number) {
  if (ms <= 0) return '0:00';
  const totalSeconds = Math.floor(ms / 1000);
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}:${String(seconds).padStart(2, '0')}`;
}

export function isOperationStillRevertible(
  operation: InventoryOperationResult | null | undefined,
  nowMs: number,
): boolean {
  if (!operation) return false;
  if (operation.status !== 'applied') return false;
  if (!operation.can_revert) return false;
  const until = Date.parse(operation.revertible_until);
  if (Number.isNaN(until)) return false;
  return until >= nowMs;
}

export function selectRecentBannerOperation(
  operations: InventoryOperationResult[],
  nowMs: number,
): InventoryOperationResult | null {
  const eligible = operations
    .filter((operation) => isOperationStillRevertible(operation, nowMs))
    .sort((left, right) => Date.parse(right.applied_at) - Date.parse(left.applied_at));
  return eligible[0] ?? null;
}

export function selectRecentBannerOperationWithOverride(
  operations: InventoryOperationResult[],
  override: InventoryOperationResult | null,
  nowMs: number,
): InventoryOperationResult | null {
  const fromList = selectRecentBannerOperation(operations, nowMs);
  const fromOverride = override ? selectRecentBannerOperation([override], nowMs) : null;
  if (fromOverride && (!fromList || Date.parse(fromOverride.applied_at) >= Date.parse(fromList.applied_at))) {
    return fromOverride;
  }
  return fromList;
}

export function operationTypeLabel(operationType: InventoryOperationResult['operation_type']) {
  switch (operationType) {
    case 'shopping_intake':
      return '本次购买已记录';
    case 'reconciliation':
      return '本次盘点已完成';
    case 'consume':
      return '消耗库存';
    case 'dispose':
      return '销毁库存';
    case 'batch_create':
      return '新增库存批次';
    case 'restock':
      return '补充食物库存';
    case 'expiry_adjust':
      return '更正到期日';
    case 'adjustment':
      return '库存变更';
    case 'recipe_cook':
      return '做菜扣减库存';
    default:
      return '库存变更';
  }
}

export function operationTypeEyebrow(operationType: InventoryOperationResult['operation_type']) {
  switch (operationType) {
    case 'shopping_intake':
      return '购买记录';
    case 'reconciliation':
      return '快速盘点';
    case 'consume':
      return '消耗库存';
    case 'dispose':
      return '销毁库存';
    case 'batch_create':
      return '录入批次';
    case 'restock':
      return '食物补货';
    case 'expiry_adjust':
      return '更正到期日';
    case 'adjustment':
      return '库存变更';
    case 'recipe_cook':
      return '做菜扣减';
    default:
      return '库存变更';
  }
}

function BannerCheckIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path d="m6 12.4 4 4L18.5 8" />
    </svg>
  );
}

function BannerClockIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <circle cx="12" cy="12" r="8" />
      <path d="M12 8v4l2.5 2" />
    </svg>
  );
}

function BannerUndoIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path d="M7 8.5A6.5 6.5 0 1 1 6.7 15" />
      <path d="M7 5v3.5h3.5" />
    </svg>
  );
}

export function InventoryOperationBanner(props: InventoryOperationBannerProps) {
  const nowFn = props.now ?? Date.now;
  const [nowMs, setNowMs] = useState(() => nowFn());
  const operation = props.operation;
  const shouldTick = Boolean(operation && isOperationStillRevertible(operation, nowMs));

  useEffect(() => {
    const current = nowFn();
    setNowMs(current);
    if (!operation || !isOperationStillRevertible(operation, current)) {
      return undefined;
    }
    const timer = window.setInterval(() => {
      const next = nowFn();
      setNowMs(next);
      if (!isOperationStillRevertible(operation, next)) {
        window.clearInterval(timer);
      }
    }, 1000);
    return () => window.clearInterval(timer);
  }, [nowFn, operation?.operation_id, operation?.revertible_until, operation?.status, operation?.can_revert]);

  const remainingMs = useMemo(() => {
    if (!operation) return 0;
    const until = Date.parse(operation.revertible_until);
    if (Number.isNaN(until)) return 0;
    return Math.max(0, until - nowMs);
  }, [nowMs, operation]);

  if (!operation) {
    return null;
  }

  const canRevert = shouldTick && isOperationStillRevertible(operation, nowMs);
  const title = operation.summary.title || operationTypeLabel(operation.operation_type);
  const statusPillLabel =
    operation.status === 'reverted'
      ? '已撤销'
      : canRevert
        ? `剩余 ${formatCountdown(remainingMs)}`
        : '已超过可撤销时间';
  const detailCopy = canRevert
    ? `可在 ${compactTimeLabel(operation.revertible_until)} 前撤销 · 恢复本次全部变更`
    : operation.summary.description || '可在变更记录中查看详情';

  return (
    <section
      className={[
        'inventory-operation-banner',
        canRevert ? 'is-revertible' : 'is-expired',
        props.className,
      ]
        .filter(Boolean)
        .join(' ')}
      aria-label="最近库存变更"
      data-operation-id={operation.operation_id}
    >
      <div className="inventory-operation-banner-main">
        <span className="inventory-operation-banner-icon" aria-hidden="true">
          {canRevert ? <BannerCheckIcon /> : <BannerClockIcon />}
        </span>
        <div className="inventory-operation-banner-copy">
          <div className="inventory-operation-banner-head">
            <strong className="inventory-operation-banner-title">{title}</strong>
            <span
              className={
                canRevert
                  ? 'inventory-operation-banner-pill'
                  : 'inventory-operation-banner-pill is-muted'
              }
              aria-live={canRevert ? 'polite' : undefined}
            >
              {canRevert ? <BannerClockIcon /> : null}
              <span>{statusPillLabel}</span>
            </span>
          </div>
          <p className="inventory-operation-banner-sub">{detailCopy}</p>
        </div>
      </div>
      <div className="inventory-operation-banner-actions">
        {props.onView || props.onOpenHistory ? (
          <ActionButton
            tone="secondary"
            size="compact"
            type="button"
            className="inventory-operation-banner-view"
            disabled={Boolean(props.busy)}
            onClick={() => {
              if (props.onView) {
                props.onView(operation.operation_id);
                return;
              }
              props.onOpenHistory?.();
            }}
          >
            查看
          </ActionButton>
        ) : null}
        {canRevert && props.onRevert ? (
          <ActionButton
            tone="soft"
            size="compact"
            type="button"
            className="inventory-operation-banner-undo"
            disabled={Boolean(props.busy)}
            onClick={() => props.onRevert?.(operation.operation_id)}
          >
            <BannerUndoIcon />
            <span>撤销本次变更</span>
          </ActionButton>
        ) : null}
      </div>
    </section>
  );
}
