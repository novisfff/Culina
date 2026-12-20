import { useEffect, useMemo, useRef, useState } from 'react';
import type {
  InventoryOperationDetail,
  InventoryOperationSummary,
} from '../../api/types/inventory';
import {
  ActionButton,
  OperationLoadingOverlay,
  StateBlock,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../../components/ui-kit';
import { useMobileViewport } from '../../hooks/useViewportTier';
import { formatDateTime } from '../../lib/ui';
import {
  isOperationStillRevertible,
  operationTypeEyebrow,
  operationTypeLabel,
} from './InventoryOperationBanner';
import {
  HistoryAlertIcon,
  HistoryBackIcon,
  HistoryChevronIcon,
  HistoryClockIcon,
  HistoryUndoIcon,
  OperationTypeIcon,
} from './InventoryOperationHistoryIcons';
import {
  buildRevertConfirmCopy,
  computeHistoryFilterCounts,
  filterHistoryOperations,
  formatOperationShortTime,
  getChangeTypeMeta,
  getEntityTypeLabel,
  getOperationHistoryStatus,
  getOperationVisualMeta,
  groupOperationsByDate,
  isRecipeCookWithinWindow,
  sliceRecentOperations,
  type InventoryHistoryFilter,
  type InventoryHistoryStatusPresentation,
} from './inventoryOperationHistoryModel';

export type InventoryOperationHistoryDialogProps = {
  open: boolean;
  operations: InventoryOperationSummary[];
  loading?: boolean;
  busy?: boolean;
  errorMessage?: string | null;
  selectedOperationId?: string | null;
  detail?: InventoryOperationDetail | null;
  detailLoading?: boolean;
  detailError?: string | null;
  conflictMessage?: string | null;
  initialOperationId?: string | null;
  overlayRootClassName?: string;
  now?: () => number;
  onClose: () => void;
  onSelectOperation: (operationId: string) => void;
  onLoadDetail?: (operationId: string) => void;
  onRevert: (operationId: string) => void;
  onRetry?: () => void;
};

const FILTER_ITEMS: ReadonlyArray<{ key: InventoryHistoryFilter; label: string }> = [
  { key: 'all', label: '全部' },
  { key: 'revertible', label: '可撤销' },
  { key: 'reverted', label: '已撤销' },
];

const OPERATION_TONE_CLASS = {
  intake: 'is-intake',
  reconcile: 'is-reconcile',
  dispose: 'is-dispose',
  consume: 'is-consume',
  cook: 'is-cook',
  reverted: 'is-reverted',
} as const;

const CHANGE_TONE_CLASS = {
  create: 'is-create',
  update: 'is-update',
  delete: 'is-delete',
} as const;

function compactTimeLabel(iso: string) {
  try {
    return formatDateTime(iso);
  } catch {
    return iso;
  }
}

function HistoryStatusPill(props: {
  status: InventoryHistoryStatusPresentation;
  showCountdown?: boolean;
}) {
  const { status, showCountdown = false } = props;
  if (status.kind === 'revertible') {
    return (
      <span className="inventory-operation-history-pill is-revertible">
        {showCountdown ? <HistoryClockIcon size={12} /> : null}
        <span>{showCountdown ? status.listLabel : status.detailLabel}</span>
      </span>
    );
  }
  if (status.kind === 'reverted') {
    return (
      <span className="inventory-operation-history-pill is-reverted">
        {status.detailLabel}
      </span>
    );
  }
  return (
    <span className="inventory-operation-history-pill is-applied">
      {status.detailLabel}
    </span>
  );
}

export function InventoryOperationHistoryDialog(props: InventoryOperationHistoryDialogProps) {
  const busy = Boolean(props.busy);
  const loading = Boolean(props.loading);
  const nowFn = props.now ?? Date.now;
  const isMobile = useMobileViewport();

  const [nowMs, setNowMs] = useState(() => nowFn());
  const [filter, setFilter] = useState<InventoryHistoryFilter>('all');
  const [confirmingOperationId, setConfirmingOperationId] = useState<string | null>(null);
  const [mobileScreen, setMobileScreen] = useState<'list' | 'detail'>(() =>
    props.initialOperationId ? 'detail' : 'list',
  );
  const cancelConfirmButtonRef = useRef<HTMLButtonElement | null>(null);

  const recentOperations = useMemo(
    () => sliceRecentOperations(props.operations),
    [props.operations],
  );

  useEffect(() => {
    if (!props.open) return undefined;
    const current = nowFn();
    setNowMs(current);
    const needsTick = (timestamp: number) =>
      recentOperations.some(
        (operation) =>
          isOperationStillRevertible(operation, timestamp) ||
          isRecipeCookWithinWindow(operation, timestamp),
      ) ||
      Boolean(
        props.detail &&
          (isOperationStillRevertible(props.detail, timestamp) ||
            isRecipeCookWithinWindow(props.detail, timestamp)),
      );
    if (!needsTick(current)) {
      return undefined;
    }
    const timer = window.setInterval(() => {
      const next = nowFn();
      setNowMs(next);
      if (!needsTick(next)) {
        window.clearInterval(timer);
      }
    }, 1000);
    return () => window.clearInterval(timer);
  }, [nowFn, props.open, recentOperations, props.detail]);

  useEffect(() => {
    if (!props.open) {
      setConfirmingOperationId(null);
      setFilter('all');
      setMobileScreen('list');
    }
  }, [props.open]);

  useEffect(() => {
    if (!props.open || !props.initialOperationId) return;
    props.onSelectOperation(props.initialOperationId);
    props.onLoadDetail?.(props.initialOperationId);
    setMobileScreen('detail');
    setConfirmingOperationId(null);
    // Intentionally run when open/initial id changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.open, props.initialOperationId]);

  const firstRecentOperationId = recentOperations[0]?.operation_id ?? null;

  useEffect(() => {
    if (!props.open || isMobile || loading || props.initialOperationId) return;
    if (props.selectedOperationId || !firstRecentOperationId) return;
    props.onSelectOperation(firstRecentOperationId);
    props.onLoadDetail?.(firstRecentOperationId);
    // Intentionally auto-select the newest record on desktop/tablet when none is selected.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.open, isMobile, loading, props.initialOperationId, props.selectedOperationId, firstRecentOperationId]);

  useEffect(() => {
    if (confirmingOperationId) {
      cancelConfirmButtonRef.current?.focus();
    }
  }, [confirmingOperationId]);

  const filterCounts = useMemo(
    () => computeHistoryFilterCounts(recentOperations, nowMs),
    [recentOperations, nowMs],
  );
  const filteredOperations = useMemo(
    () => filterHistoryOperations(recentOperations, filter, nowMs),
    [recentOperations, filter, nowMs],
  );
  const dateGroups = useMemo(
    () => groupOperationsByDate(filteredOperations, nowMs),
    [filteredOperations, nowMs],
  );

  const selectedId = props.selectedOperationId ?? null;
  const detail = props.detail && props.detail.operation_id === selectedId ? props.detail : null;
  const selectedSummary = useMemo(() => {
    if (!selectedId) return null;
    return (
      recentOperations.find((operation) => operation.operation_id === selectedId) ??
      props.operations.find((operation) => operation.operation_id === selectedId) ??
      detail
    );
  }, [recentOperations, props.operations, selectedId, detail]);

  const selectedOperation = detail ?? selectedSummary;
  const selectedStatus = selectedOperation
    ? getOperationHistoryStatus(selectedOperation, nowMs)
    : null;
  const selectedVisual = selectedOperation
    ? getOperationVisualMeta(selectedOperation)
    : null;
  const selectedTitle = selectedOperation
    ? selectedOperation.summary.title || operationTypeLabel(selectedOperation.operation_type)
    : '';
  const canRevertSelected = selectedOperation
    ? isOperationStillRevertible(selectedOperation, nowMs)
    : false;
  const sortedLines = useMemo(
    () =>
      detail?.lines?.length
        ? detail.lines.slice().sort((left, right) => left.sequence - right.sequence)
        : [],
    [detail?.lines],
  );

  const hasOperations = recentOperations.length > 0;
  const fullErrorPresentation =
    !loading && !hasOperations && Boolean(props.errorMessage) && !props.conflictMessage;
  const emptyPresentation =
    !loading && !hasOperations && !props.errorMessage && !props.conflictMessage;
  const compactPresentation = loading || !hasOperations;
  const isMobileDetail =
    isMobile && mobileScreen === 'detail' && hasOperations && Boolean(selectedOperation);
  const showMobileRevertFooter =
    isMobileDetail && canRevertSelected && !props.conflictMessage && !props.detailLoading;

  if (!props.open) {
    return null;
  }

  const closeIfAllowed = () => {
    if (!busy) props.onClose();
  };

  const handleSelectOperation = (operationId: string) => {
    if (busy) return;
    props.onSelectOperation(operationId);
    props.onLoadDetail?.(operationId);
    setConfirmingOperationId(null);
    if (isMobile) {
      setMobileScreen('detail');
    }
  };

  const handleChangeFilter = (nextFilter: InventoryHistoryFilter) => {
    if (busy) return;
    setFilter(nextFilter);
    setConfirmingOperationId(null);
    if (!isMobile) {
      const nextFiltered = filterHistoryOperations(recentOperations, nextFilter, nowMs);
      if (
        nextFiltered.length > 0 &&
        !nextFiltered.some((operation) => operation.operation_id === selectedId)
      ) {
        const nextId = nextFiltered[0].operation_id;
        props.onSelectOperation(nextId);
        props.onLoadDetail?.(nextId);
      }
    }
  };

  const handleConfirmRevert = () => {
    if (!selectedId || busy) return;
    props.onRevert(selectedId);
    setConfirmingOperationId(null);
  };

  const confirmCopy = buildRevertConfirmCopy(selectedTitle, sortedLines.length);

  const filterBar = (
    <div className="inventory-operation-history-filter-bar">
      <div
        className="inventory-operation-history-filter-pills"
        role="group"
        aria-label="筛选变更状态"
      >
        {FILTER_ITEMS.map((item) => {
          const active = filter === item.key;
          const count = filterCounts[item.key];
          return (
            <button
              key={item.key}
              type="button"
              className={['inventory-operation-history-filter-pill', active ? 'is-active' : '']
                .filter(Boolean)
                .join(' ')}
              aria-pressed={active}
              disabled={busy}
              onClick={() => handleChangeFilter(item.key)}
            >
              <span>{item.label}</span>
              <span className="inventory-operation-history-filter-count">{count}</span>
            </button>
          );
        })}
      </div>
    </div>
  );

  const renderOperationList = (mobileLayout: boolean) => {
    if (dateGroups.length === 0) {
      return (
        <div className="inventory-operation-history-filter-empty">
          <strong>当前筛选下没有记录</strong>
          <p>试试切回「全部」查看最近 20 次变更。</p>
          {filter !== 'all' ? (
            <ActionButton
              tone="secondary"
              size="compact"
              type="button"
              disabled={busy}
              onClick={() => handleChangeFilter('all')}
            >
              查看全部
            </ActionButton>
          ) : null}
        </div>
      );
    }

    return dateGroups.map((group) => (
      <div key={group.key} className="inventory-operation-history-date-group">
        <div className="inventory-operation-history-date-label">{group.label}</div>
        <div className="inventory-operation-history-list">
          {group.operations.map((operation) => {
            const active = !mobileLayout && operation.operation_id === selectedId;
            const status = getOperationHistoryStatus(operation, nowMs);
            const visual = getOperationVisualMeta(operation);
            const title = operation.summary.title || operationTypeLabel(operation.operation_type);
            return (
              <button
                key={operation.operation_id}
                type="button"
                className={[
                  'inventory-operation-history-row',
                  active ? 'is-selected' : '',
                  status.kind === 'revertible' ? 'is-revertible' : '',
                  operation.status === 'reverted' ? 'is-reverted' : '',
                ]
                  .filter(Boolean)
                  .join(' ')}
                aria-current={active ? 'true' : undefined}
                disabled={busy}
                onClick={() => handleSelectOperation(operation.operation_id)}
              >
                <span
                  className={`inventory-operation-history-icon ${OPERATION_TONE_CLASS[visual.tone]}`}
                  aria-hidden="true"
                >
                  <OperationTypeIcon iconKey={visual.iconKey} size={16} />
                </span>
                <span className="inventory-operation-history-row-body">
                  <span className="inventory-operation-history-row-top">
                    <span className="inventory-operation-history-row-title">{title}</span>
                    <HistoryStatusPill status={status} showCountdown />
                  </span>
                  <span className="inventory-operation-history-row-meta">
                    {operation.summary.description ? (
                      <>
                        <strong>{operation.summary.description}</strong>
                        <span aria-hidden="true"> · </span>
                      </>
                    ) : null}
                    <span>
                      {operation.actor_display_name} · {formatOperationShortTime(operation.applied_at)}
                    </span>
                  </span>
                </span>
                {mobileLayout ? (
                  <span className="inventory-operation-history-row-chevron" aria-hidden="true">
                    <HistoryChevronIcon size={16} />
                  </span>
                ) : null}
              </button>
            );
          })}
        </div>
      </div>
    ));
  };

  const renderRevertStatusBox = (mobileLayout: boolean) => {
    if (!selectedOperation || !selectedStatus) return null;

    if (props.conflictMessage) {
      return (
        <div className="inventory-operation-history-revert-box is-conflict" role="status">
          <div className="inventory-operation-history-revert-row">
            <div className="inventory-operation-history-revert-copy">
              <strong>
                <HistoryAlertIcon size={15} />
                <span>暂时无法撤销</span>
              </strong>
              <p>{props.conflictMessage}</p>
            </div>
            {props.onRetry ? (
              <ActionButton
                tone="secondary"
                size={mobileLayout ? 'default' : 'compact'}
                type="button"
                className="inventory-operation-history-revert-retry"
                disabled={busy}
                onClick={props.onRetry}
              >
                重新检查
              </ActionButton>
            ) : null}
          </div>
        </div>
      );
    }

    if (selectedOperation.status === 'reverted') {
      return (
        <div className="inventory-operation-history-revert-box is-neutral">
          <div className="inventory-operation-history-revert-copy">
            <strong>这次变更已撤销</strong>
            <p>涉及的全部库存与采购清单条目已恢复至本次变更前的状态。</p>
          </div>
        </div>
      );
    }

    if (selectedOperation.operation_type === 'recipe_cook') {
      const inWindow = isRecipeCookWithinWindow(selectedOperation, nowMs);
      return (
        <div
          className={[
            'inventory-operation-history-revert-box',
            inWindow ? 'is-cook' : 'is-neutral',
          ].join(' ')}
        >
          <div className="inventory-operation-history-revert-copy">
            <strong>{inWindow ? '来自菜谱做菜记录的自动扣减' : '来自菜谱做菜记录'}</strong>
            <p>
              {inWindow
                ? '该扣减来自菜谱做菜记录，请前往菜谱页撤销整条做菜记录，以保持餐食记录与库存一致。'
                : '该扣减来自菜谱做菜记录，已超过可撤销时间。'}
            </p>
          </div>
        </div>
      );
    }

    if (canRevertSelected) {
      const isConfirmingDesktop = !mobileLayout && confirmingOperationId === selectedId;
      return (
        <div className="inventory-operation-history-revert-box is-revertible">
          <div className="inventory-operation-history-revert-row">
            <div className="inventory-operation-history-revert-copy">
              <strong>
                <HistoryClockIcon size={15} />
                <span>撤销窗口剩余 {selectedStatus.countdownLabel ?? '0:00'}</span>
              </strong>
              <p>
                可在 {compactTimeLabel(selectedOperation.revertible_until)} 前撤销整次变更
                {sortedLines.length > 0
                  ? `，自动恢复本次涉及的 ${sortedLines.length} 项改动。`
                  : '，恢复本次变更涉及的全部内容。'}
              </p>
            </div>
            {!mobileLayout && !isConfirmingDesktop ? (
              <ActionButton
                tone="danger-soft"
                type="button"
                className="inventory-operation-history-revert-trigger"
                disabled={busy}
                onClick={() => {
                  if (!selectedId || busy) return;
                  setConfirmingOperationId(selectedId);
                }}
              >
                <HistoryUndoIcon size={15} />
                <span>撤销本次变更</span>
              </ActionButton>
            ) : null}
          </div>
          {isConfirmingDesktop ? (
            <div className="inventory-operation-history-confirm-panel" role="status">
              <p>{confirmCopy.desktop}</p>
              <div className="inventory-operation-history-confirm-actions">
                <button
                  ref={cancelConfirmButtonRef}
                  type="button"
                  className="ghost-button"
                  disabled={busy}
                  onClick={() => setConfirmingOperationId(null)}
                >
                  取消
                </button>
                <ActionButton
                  tone="danger"
                  type="button"
                  disabled={busy}
                  onClick={handleConfirmRevert}
                >
                  确认撤销
                </ActionButton>
              </div>
            </div>
          ) : null}
        </div>
      );
    }

    return (
      <div className="inventory-operation-history-revert-box is-neutral">
        <div className="inventory-operation-history-revert-copy">
          <strong>已生效 · 仅支持查看明细</strong>
          <p>已超过可撤销时间，或当前成员没有撤销权限。</p>
        </div>
      </div>
    );
  };

  const renderDetailContent = (mobileLayout: boolean) => {
    if (!selectedOperation || !selectedStatus || !selectedVisual) {
      return (
        <div className="inventory-operation-history-detail-placeholder">
          <strong>选择一条变更记录</strong>
          <p>点击左侧记录，即可查看本次变更明细与撤销状态。</p>
        </div>
      );
    }

    return (
      <div className="inventory-operation-history-detail">
        <div className="inventory-operation-history-hero">
          <span
            className={`inventory-operation-history-icon is-hero ${OPERATION_TONE_CLASS[selectedVisual.tone]}`}
            aria-hidden="true"
          >
            <OperationTypeIcon iconKey={selectedVisual.iconKey} size={20} />
          </span>
          <div className="inventory-operation-history-hero-copy">
            <div className="inventory-operation-history-hero-top">
              <span className="inventory-operation-history-hero-eyebrow">
                {operationTypeEyebrow(selectedOperation.operation_type)}
              </span>
              {!mobileLayout ? <HistoryStatusPill status={selectedStatus} /> : null}
            </div>
            <h4>{selectedTitle}</h4>
            <p className="inventory-operation-history-hero-sub">
              {selectedOperation.actor_display_name} · 记录于{' '}
              {compactTimeLabel(selectedOperation.applied_at)}
              {selectedOperation.summary.description
                ? ` · ${selectedOperation.summary.description}`
                : ''}
            </p>
          </div>
        </div>

        {renderRevertStatusBox(mobileLayout)}

        {props.detailLoading ? (
          <StateBlock
            status="loading"
            title="正在加载详情"
            description="正在读取这次变更的明细。"
            className="inventory-operation-history-detail-state"
          />
        ) : null}

        {!props.detailLoading && props.detailError ? (
          <div className="inventory-operation-history-inline-error" role="alert">
            <span>{props.detailError}</span>
            {selectedId && props.onLoadDetail ? (
              <ActionButton
                tone="secondary"
                size="compact"
                type="button"
                disabled={busy}
                onClick={() => props.onLoadDetail?.(selectedId)}
              >
                重试
              </ActionButton>
            ) : null}
          </div>
        ) : null}

        {!props.detailLoading && !props.detailError ? (
          sortedLines.length > 0 ? (
            <div className="inventory-operation-history-lines-section">
              <div className="inventory-operation-history-lines-head">
                <h5>变更明细</h5>
                <span>共 {sortedLines.length} 项改动</span>
              </div>
              <ul className="inventory-operation-history-lines" aria-label="变更明细">
                {sortedLines.map((line) => {
                  const change = getChangeTypeMeta(line.change_type);
                  return (
                    <li
                      key={`${line.sequence}:${line.entity_type}:${line.title}`}
                      className="inventory-operation-history-line"
                    >
                      <span
                        className={`inventory-operation-history-change-badge ${CHANGE_TONE_CLASS[change.tone]}`}
                      >
                        {change.label}
                      </span>
                      <div className="inventory-operation-history-line-copy">
                        <div className="inventory-operation-history-line-head">
                          <strong>{line.title}</strong>
                          <span className="inventory-operation-history-entity-tag">
                            {getEntityTypeLabel(line.entity_type)}
                          </span>
                        </div>
                        {line.description ? (
                          <span className="inventory-operation-history-line-desc">
                            {line.description}
                          </span>
                        ) : null}
                      </div>
                    </li>
                  );
                })}
              </ul>
            </div>
          ) : (
            <p className="inventory-operation-history-no-lines">这次变更没有可展示的明细。</p>
          )
        ) : null}
      </div>
    );
  };

  const mobileDetailHeader = isMobileDetail && selectedStatus ? (
    <div className="inventory-operation-history-mobile-detail-nav">
      <button
        type="button"
        className="inventory-operation-history-back-btn"
        disabled={busy}
        onClick={() => {
          if (busy) return;
          setConfirmingOperationId(null);
          setMobileScreen('list');
        }}
      >
        <HistoryBackIcon size={18} />
        <span>变更记录</span>
      </button>
      <h3 id="inventory-operation-history-title" className="inventory-maintenance-live">
        {selectedTitle} · 变更详情
      </h3>
      <HistoryStatusPill status={selectedStatus} showCountdown />
    </div>
  ) : undefined;

  const mobileDetailFooter = showMobileRevertFooter ? (
    <div className="inventory-operation-history-mobile-footer">
      {confirmingOperationId !== selectedId ? (
        <ActionButton
          tone="danger-soft"
          type="button"
          className="inventory-operation-history-mobile-revert-trigger"
          disabled={busy}
          onClick={() => {
            if (!selectedId || busy) return;
            setConfirmingOperationId(selectedId);
          }}
        >
          <HistoryUndoIcon size={16} />
          <span>撤销本次变更</span>
        </ActionButton>
      ) : (
        <div className="inventory-operation-history-mobile-confirm" role="status">
          <p className="inventory-operation-history-mobile-confirm-tip">{confirmCopy.mobile}</p>
          <div className="inventory-operation-history-mobile-confirm-row">
            <button
              ref={cancelConfirmButtonRef}
              type="button"
              className="ghost-button"
              disabled={busy}
              onClick={() => setConfirmingOperationId(null)}
            >
              取消
            </button>
            <ActionButton
              tone="danger"
              type="button"
              disabled={busy}
              onClick={handleConfirmRevert}
            >
              确认撤销
            </ActionButton>
          </div>
        </div>
      )}
    </div>
  ) : undefined;

  return (
    <WorkspaceOverlayFrame
      rootClassName={['inventory-maintenance-overlay-root', props.overlayRootClassName]
        .filter(Boolean)
        .join(' ')}
      closeOnBackdrop={!busy}
      busy={busy}
      labelledBy="inventory-operation-history-title"
      onClose={closeIfAllowed}
    >
      <WorkspaceModal
        title="库存变更记录"
        titleId="inventory-operation-history-title"
        eyebrow={isMobile ? undefined : '变更记录'}
        description={
          isMobile
            ? '最近 20 次 · 点击查看明细或 1 小时内撤销'
            : '查看最近 20 次家庭库存变更；1 小时内可一键撤销并恢复整次内容。'
        }
        headerContent={mobileDetailHeader}
        closeLabel="关闭"
        closeAriaLabel="关闭变更记录"
        className={[
          'workspace-modal-wide',
          'inventory-maintenance-modal',
          'inventory-operation-history-modal',
          compactPresentation ? 'is-compact' : '',
          emptyPresentation ? 'is-empty' : '',
          isMobileDetail ? 'is-mobile-detail' : '',
        ]
          .filter(Boolean)
          .join(' ')}
        onClose={closeIfAllowed}
        busy={busy}
        footer={mobileDetailFooter}
      >
        <div
          className={[
            'inventory-operation-history-surface',
            'ui-operation-loading-host',
            busy ? 'is-busy' : '',
          ]
            .filter(Boolean)
            .join(' ')}
          aria-busy={busy}
        >
          <OperationLoadingOverlay active={busy} title="正在撤销库存变更" />
          <div className="inventory-maintenance-live" aria-live="polite">
            {props.conflictMessage || props.errorMessage || props.detailError || ''}
          </div>

          {props.errorMessage && !props.conflictMessage && hasOperations ? (
            <div className="inventory-operation-history-top-banner is-error" role="alert">
              <div className="inventory-operation-history-top-banner-copy">
                <HistoryAlertIcon size={15} />
                <span>{props.errorMessage}</span>
              </div>
              {props.onRetry ? (
                <ActionButton
                  tone="secondary"
                  size="compact"
                  type="button"
                  disabled={busy}
                  onClick={props.onRetry}
                >
                  重试
                </ActionButton>
              ) : null}
            </div>
          ) : null}

          {props.conflictMessage && (!selectedOperation || (isMobile && !isMobileDetail)) ? (
            <div className="inventory-operation-history-top-banner is-conflict" role="status">
              <div className="inventory-operation-history-top-banner-copy">
                <HistoryAlertIcon size={15} />
                <div>
                  <strong>暂时无法撤销</strong>
                  <p>{props.conflictMessage}</p>
                </div>
              </div>
              {props.onRetry ? (
                <ActionButton
                  tone="secondary"
                  size="compact"
                  type="button"
                  disabled={busy}
                  onClick={props.onRetry}
                >
                  重新检查
                </ActionButton>
              ) : null}
            </div>
          ) : null}

          {loading ? (
            <div className="inventory-operation-history-state-wrap">
              <StateBlock
                status="loading"
                title="正在加载变更记录"
                description="稍等一下，正在读取最近的家庭库存变更。"
                className="inventory-operation-history-state-card"
              />
            </div>
          ) : null}

          {fullErrorPresentation ? (
            <div className="inventory-operation-history-state-wrap">
              <StateBlock
                status="error"
                title={props.errorMessage || '加载库存变更记录失败'}
                description="暂时无法获取最近的家庭库存变更，请检查网络后重试。"
                actionLabel={props.onRetry ? '重试加载' : undefined}
                onAction={props.onRetry ? () => { if (!busy) props.onRetry?.(); } : undefined}
                className="inventory-operation-history-state-card"
              />
            </div>
          ) : null}

          {emptyPresentation ? (
            <div className="inventory-operation-history-state-wrap">
              <StateBlock
                status="empty"
                title="还没有库存变更记录"
                description="记录购买或完成快速盘点后，内容会自动保存在这里。"
                className="inventory-operation-history-empty"
              />
            </div>
          ) : null}

          {!loading && hasOperations ? (
            isMobile ? (
              isMobileDetail ? (
                <div className="inventory-operation-history-mobile-detail-scroll">
                  {renderDetailContent(true)}
                </div>
              ) : (
                <div className="inventory-operation-history-mobile-list-shell">
                  {filterBar}
                  <div className="inventory-operation-history-list-scroll">
                    {renderOperationList(true)}
                  </div>
                </div>
              )
            ) : (
              <div className="inventory-operation-history-split">
                <section
                  className="inventory-operation-history-list-pane"
                  aria-label="最近变更"
                >
                  {filterBar}
                  <div className="inventory-operation-history-list-scroll">
                    {renderOperationList(false)}
                  </div>
                </section>
                <section
                  className="inventory-operation-history-detail-pane"
                  aria-label="变更详情"
                >
                  <div className="inventory-operation-history-detail-scroll">
                    {renderDetailContent(false)}
                  </div>
                </section>
              </div>
            )
          ) : null}
        </div>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
