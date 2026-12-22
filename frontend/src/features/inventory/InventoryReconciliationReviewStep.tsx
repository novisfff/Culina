import { useDeferredValue, useEffect, useMemo, useState, type ReactNode } from 'react';
import type {
  InventoryAvailabilityLevel,
  InventoryOperationResult,
  InventoryReconciliationGroup,
  InventoryStatus,
} from '../../api/types/inventory';
import {
  ActionButton,
  DatePickerField,
  DropdownSelect,
  FormActions,
  MobileActionBar,
  OptionChipGroup,
  OperationLoadingOverlay,
  QuantityUnitField,
  StateBlock,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../../components/ui-kit';
import { formatDateTime } from '../../lib/ui';
import { convertQuantityToDefaultUnit, getIngredientUnitOptions } from '../../lib/ingredientUnits';
import { isOperationStillRevertible } from './InventoryOperationBanner';
import {
  AVAILABILITY_LEVEL_LABELS,
  batchGroupBatches,
  batchGroupDefaultUnit,
  batchGroupName,
  buildBatchAdjustIntent,
  buildBatchConfirmAllIntent,
  buildBatchCreateIntent,
  buildBatchSetAbsentIntent,
  buildBatchUpdateFromGroup,
  buildExactTotalAdjustmentSuggestion,
  buildFoodConfirmIntent,
  buildFoodSetAbsentIntent,
  buildFoodSetStockIntent,
  buildGroupHeadline,
  buildPresenceIntent,
  findIntent,
  hasActiveFoodBatches,
  isFoodBatchIntent,
  isPhysicalBatchExpired,
  reconciliationGroupTargetKey,
  storageLocationForScope,
  type BatchBackedReconciliationGroup,
  type BatchBackedReconciliationIntent,
  type ExactBatchCreateIntent,
  type ExactBatchUpdateIntent,
  type ExactTotalAdjustmentSuggestion,
  type FoodSlotIntent,
  type InventoryReconciliationDraft,
  type InventoryReconciliationScope,
  type InventoryReconciliationStep,
  type PresenceIngredientIntent,
  type ReconciliationConflictState,
  type ReconciliationFieldError,
  type ReconciliationIntent,
  type ReconciliationSubmitSummary,
} from './inventoryReconciliationModel';
import { InventoryReconciliationScopeStep } from './InventoryReconciliationScopeStep';
import { InventoryReconciliationResultStep } from './InventoryReconciliationResultStep';

export type InventoryReconciliationDialogProps = {
  open: boolean;
  step: InventoryReconciliationStep;
  scope: InventoryReconciliationScope;
  draft: InventoryReconciliationDraft | null;
  groups: InventoryReconciliationGroup[];
  orderedGroups: InventoryReconciliationGroup[];
  referenceDate: string;
  loading?: boolean;
  busy?: boolean;
  errorMessage?: string | null;
  fieldErrors?: ReconciliationFieldError[];
  focusFieldKey?: string | null;
  conflictState?: ReconciliationConflictState;
  result?: InventoryOperationResult | null;
  summary?: ReconciliationSubmitSummary;
  checkedCount?: number;
  totalCount?: number;
  canSubmit?: boolean;
  expandedBatchGroupKeys?: string[];
  overlayRootClassName?: string;
  onClose: () => void;
  onChangeScope: (scope: InventoryReconciliationScope) => void;
  onToggleBatchDetails: (groupKey: string) => void;
  onSetIntent: (intent: ReconciliationIntent) => void;
  onClearIntent: (targetKey: string) => void;
  onGoSummary: () => void;
  onGoReview: () => void;
  onSubmit: () => void;
  onRetry?: () => void;
  onRevertResult?: (operationId: string) => void;
  onViewResult?: (operationId: string) => void;
};

const PRESENCE_OPTIONS: Array<{ value: InventoryAvailabilityLevel; label: string }> = [
  { value: 'present_unknown', label: AVAILABILITY_LEVEL_LABELS.present_unknown },
  { value: 'low', label: AVAILABILITY_LEVEL_LABELS.low },
  { value: 'sufficient', label: AVAILABILITY_LEVEL_LABELS.sufficient },
  { value: 'absent', label: AVAILABILITY_LEVEL_LABELS.absent },
];

const RECONCILIATION_STORAGE_OPTIONS = ['冷藏', '冷冻', '常温'].map((value) => ({
  value,
  label: value,
}));

function compactTimeLabel(iso: string) {
  try {
    return formatDateTime(iso);
  } catch {
    return iso;
  }
}

function fieldErrorFor(
  fieldErrors: ReconciliationFieldError[] | undefined,
  targetKey: string,
  field?: string,
) {
  if (!fieldErrors?.length) return null;
  return (
    fieldErrors.find(
      (error) =>
        error.targetKey === targetKey &&
        (field ? error.field === field || error.field.includes(field) : true),
    ) ?? null
  );
}

function fieldErrorsFor(
  fieldErrors: ReconciliationFieldError[] | undefined,
  targetKey: string,
  fields: string[],
): ReconciliationFieldError[] {
  return fields.flatMap((field) => {
    const error = fieldErrorFor(fieldErrors, targetKey, field);
    return error ? [error] : [];
  });
}

function intentActionLabel(intent: ReconciliationIntent | null): string | null {
  if (!intent) return null;
  if (intent.kind === 'exact_ingredient') {
    return '已加入本次盘点';
  }
  if (intent.kind === 'presence_ingredient') {
    return AVAILABILITY_LEVEL_LABELS[intent.availabilityLevel];
  }
  return '已加入本次盘点';
}

export function InventoryReconciliationReviewStep(props: {
  draft: InventoryReconciliationDraft;
  orderedGroups: InventoryReconciliationGroup[];
  totalGroupCount: number;
  isRenderingGroups: boolean;
  referenceDate: string;
  busy: boolean;
  fieldErrors: ReconciliationFieldError[];
  expanded: Set<string>;
  summary: ReconciliationSubmitSummary;
  onToggleBatchDetails: (groupKey: string) => void;
  onSetIntent: (intent: ReconciliationIntent) => void;
  onClearIntent: (targetKey: string) => void;
}) {
  return (
    <div className="inventory-reconciliation-layout">
      <section className="inventory-reconciliation-list" aria-label="库存清单">
        <div className="inventory-reconciliation-list-head">
          <div className="inventory-reconciliation-list-title">
            <span>待核对库存</span>
            <em>{props.totalGroupCount} 项</em>
          </div>
          <span className="inventory-reconciliation-list-hint">未点击的项不会变动</span>
        </div>
        {props.isRenderingGroups ? (
          <div className="inventory-reconciliation-list-loading" role="status" aria-live="polite">
            <span aria-hidden="true" />
            <div>
              <strong>正在准备库存卡片</strong>
              <p>盘点清单马上就好，请稍等片刻。</p>
            </div>
          </div>
        ) : (
          <div className="inventory-maintenance-item-list">
            {props.orderedGroups.map((group) => {
              const targetKey = reconciliationGroupTargetKey(group);
              const intent = findIntent(props.draft, targetKey);
              return (
                <GroupCard
                  key={targetKey}
                  group={group}
                  intent={intent}
                  referenceDate={props.referenceDate}
                  busy={props.busy}
                  fieldErrors={props.fieldErrors}
                  expanded={props.expanded.has(targetKey)}
                  onToggleBatchDetails={() => props.onToggleBatchDetails(targetKey)}
                  onSetIntent={props.onSetIntent}
                  onClearIntent={() => props.onClearIntent(targetKey)}
                />
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}

function GroupCard(props: {
  group: InventoryReconciliationGroup;
  intent: ReconciliationIntent | null;
  referenceDate: string;
  busy: boolean;
  fieldErrors: ReconciliationFieldError[];
  expanded: boolean;
  onToggleBatchDetails: () => void;
  onSetIntent: (intent: ReconciliationIntent) => void;
  onClearIntent: () => void;
}) {
  const targetKey = reconciliationGroupTargetKey(props.group);
  const headline = buildGroupHeadline(props.group, props.referenceDate);
  const actionLabel = intentActionLabel(props.intent);
  const error = fieldErrorFor(props.fieldErrors, targetKey);
  const isBatchBackedFood = props.group.kind === 'food' && hasActiveFoodBatches(props.group);
  const isBatchBackedGroup = props.group.kind === 'exact_ingredient' || isBatchBackedFood;
  const batchIntent: BatchBackedReconciliationIntent | null =
    props.intent?.kind === 'exact_ingredient'
      ? props.intent
      : props.intent?.kind === 'food' && isFoodBatchIntent(props.intent)
        ? props.intent
        : null;
  const foodSlotIntent: FoodSlotIntent | null =
    props.intent?.kind === 'food' && !isFoodBatchIntent(props.intent) ? props.intent : null;

  const isAllExpired =
    isBatchBackedGroup &&
    (() => {
      const batches = batchGroupBatches(props.group as BatchBackedReconciliationGroup).filter(
        (batch) => batch.remaining_quantity > 0,
      );
      return (
        batches.length > 0 &&
        batches.every((batch) => isPhysicalBatchExpired(batch, props.referenceDate))
      );
    })();

  return (
    <article
      className={[
        'inventory-maintenance-item-card',
        'inventory-reconciliation-group-card',
        props.intent ? 'is-selected' : '',
        error ? 'has-error' : '',
        headline.hasExpiredPhysicalBatch ? 'has-expired' : '',
        isAllExpired ? 'is-all-expired' : '',
      ]
        .filter(Boolean)
        .join(' ')}
      data-group-key={targetKey}
    >
      {props.group.kind === 'presence_ingredient' ? (
        <div className="inventory-maintenance-item-copy">
          <div className="inventory-maintenance-item-title-row">
            <strong>{headline.title}</strong>
            <span
              className={`inventory-maintenance-chip is-confirmation is-${props.group.confirmation_status === 'current' ? 'current' : props.group.confirmation_status === 'stale' ? 'stale' : 'neutral'}`}
            >
              {headline.confirmationLabel}
            </span>
            {actionLabel ? <span className="inventory-maintenance-chip is-action">{actionLabel}</span> : null}
          </div>
          <p className="subtle">{headline.detail}</p>
        </div>
      ) : null}

      {props.group.kind === 'exact_ingredient' || (props.group.kind === 'food' && isBatchBackedFood) ? (
        <ExactGroupActions
          group={props.group}
          headline={headline}
          intent={batchIntent}
          referenceDate={props.referenceDate}
          busy={props.busy}
          expanded={props.expanded}
          fieldErrors={props.fieldErrors}
          onToggleBatchDetails={props.onToggleBatchDetails}
          onSetIntent={props.onSetIntent}
          onClearIntent={props.onClearIntent}
        />
      ) : null}

      {props.group.kind === 'presence_ingredient' ? (
        <PresenceGroupActions
          group={props.group}
          intent={props.intent?.kind === 'presence_ingredient' ? props.intent : null}
          busy={props.busy}
          fieldErrors={props.fieldErrors}
          onSetIntent={props.onSetIntent}
          onClearIntent={props.onClearIntent}
        />
      ) : null}

      {props.group.kind === 'food' && !isBatchBackedFood ? (
        <FoodGroupActions
          group={props.group}
          headline={headline}
          intent={foodSlotIntent}
          busy={props.busy}
          fieldErrors={props.fieldErrors}
          onSetIntent={props.onSetIntent}
          onClearIntent={props.onClearIntent}
        />
      ) : null}

      {error ? <p className="inventory-maintenance-field-error">{error.message}</p> : null}
    </article>
  );
}

function ExactGroupActions(props: {
  group: BatchBackedReconciliationGroup;
  headline: ReturnType<typeof buildGroupHeadline>;
  intent: BatchBackedReconciliationIntent | null;
  referenceDate: string;
  busy: boolean;
  expanded: boolean;
  fieldErrors: ReconciliationFieldError[];
  onToggleBatchDetails: () => void;
  onSetIntent: (intent: ReconciliationIntent) => void;
  onClearIntent: () => void;
}) {
  const targetKey = reconciliationGroupTargetKey(props.group);
  const groupBatches = batchGroupBatches(props.group);
  const groupName = batchGroupName(props.group);
  const fallbackUnit = batchGroupDefaultUnit(props.group);
  const units = getIngredientUnitOptions({
    default_unit: fallbackUnit,
    unit_conversions: props.group.unit_conversions ?? [],
  });
  const primaryUnit = units[0]?.unit || fallbackUnit;
  const zeroSuggestion = buildExactTotalAdjustmentSuggestion({
    group: props.group,
    actualQuantity: '0',
    actualUnit: primaryUnit,
    referenceDate: props.referenceDate,
  });
  const recordedQuantity = zeroSuggestion.ok
    ? zeroSuggestion.recordedQuantityInDefaultUnit
    : groupBatches.reduce((sum, batch) => sum + Math.max(batch.remaining_quantity, 0), 0);
  const availableQuantity = zeroSuggestion.ok
    ? zeroSuggestion.availableQuantityInDefaultUnit
    : recordedQuantity;
  const physicalBatches = groupBatches.filter((batch) => batch.remaining_quantity > 0);
  const expiredBatchCount = physicalBatches.filter((batch) =>
    isPhysicalBatchExpired(batch, props.referenceDate),
  ).length;
  const hasExpiredBatches = expiredBatchCount > 0;
  const allExpired = physicalBatches.length > 0 && expiredBatchCount === physicalBatches.length;
  const initialManualIntent =
    props.intent?.action === 'adjust_batches'
      ? props.intent
      : buildBatchAdjustIntent({
          group: props.group,
          updates: physicalBatches
            .map((batch) => buildBatchUpdateFromGroup(props.group, batch.inventory_item_id))
            .filter((entry): entry is NonNullable<typeof entry> => Boolean(entry)),
        });
  const groupFieldErrors = useMemo(
    () => props.fieldErrors.filter((error) => error.targetKey === targetKey),
    [props.fieldErrors, targetKey],
  );
  const [mode, setMode] = useState<'idle' | 'total' | 'manual'>(
    props.expanded || groupFieldErrors.length > 0 ? 'manual' : 'idle',
  );
  const [actualQuantity, setActualQuantity] = useState('');
  const [actualUnit, setActualUnit] = useState(primaryUnit);
  const [manualIntent, setManualIntent] = useState<BatchBackedReconciliationIntent | null>(initialManualIntent);
  const [expandedDetailIds, setExpandedDetailIds] = useState<string[]>(() =>
    groupFieldErrors.flatMap((error) => {
      const match = error.field.match(/^batch:([^:]+):/);
      return match ? [match[1]] : [];
    }),
  );
  const suggestion = useMemo(
    () =>
      actualQuantity.trim()
        ? buildExactTotalAdjustmentSuggestion({
            group: props.group,
            actualQuantity,
            actualUnit,
            referenceDate: props.referenceDate,
          })
        : null,
    [actualQuantity, actualUnit, props.group, props.referenceDate],
  );

  useEffect(() => {
    if (!props.expanded && groupFieldErrors.length === 0) return;
    if (props.intent?.action === 'adjust_batches') {
      setManualIntent(props.intent);
    }
    setExpandedDetailIds((current) => {
      const next = new Set(current);
      for (const error of groupFieldErrors) {
        const match = error.field.match(/^batch:([^:]+):/);
        if (match) next.add(match[1]);
      }
      return [...next];
    });
    setMode('manual');
  }, [props.expanded, groupFieldErrors, props.intent]);

  function formatQuantity(value: number) {
    return String(Number(value.toFixed(2)));
  }

  function openTotalEditor() {
    setActualUnit(primaryUnit);
    setActualQuantity(allExpired ? '' : formatQuantity(recordedQuantity));
    setMode('total');
  }

  function openExpirySuggestion() {
    setActualUnit(primaryUnit);
    setActualQuantity(formatQuantity(availableQuantity));
    setMode('total');
  }

  function buildCurrentBatchIntent() {
    return buildBatchAdjustIntent({
      group: props.group,
      updates: physicalBatches
        .map((batch) => buildBatchUpdateFromGroup(props.group, batch.inventory_item_id))
        .filter((entry): entry is NonNullable<typeof entry> => Boolean(entry)),
      creates: props.intent?.action === 'adjust_batches' ? props.intent.creates : [],
    });
  }

  function openManualEditor(seed?: BatchBackedReconciliationIntent | null) {
    setManualIntent(seed ?? (props.intent?.action === 'adjust_batches' ? props.intent : buildCurrentBatchIntent()));
    setExpandedDetailIds([]);
    setMode('manual');
  }

  if (props.intent && mode === 'idle') {
    const summary =
      props.intent.action === 'confirm_all'
        ? `数量没问题 · 当前库存 ${formatQuantity(recordedQuantity)} ${primaryUnit}`
        : props.intent.action === 'set_absent'
          ? `将清空 ${physicalBatches.length} 批库存 · 最终库存 0 ${primaryUnit}`
          : `将按库存明细修正 · 共 ${physicalBatches.length} 批库存`;
    return (
      <div className="inventory-reconciliation-selection-summary">
        <div className="inventory-reconciliation-selection-left">
          <span className="inventory-reconciliation-selection-check" aria-hidden="true">✓</span>
          <div className="inventory-reconciliation-selection-copy">
            <strong>{props.headline.title}</strong>
            <span className="sr-only">已加入本次盘点</span>
            <p>{summary}</p>
          </div>
        </div>
        <div className="inventory-reconciliation-selection-actions">
          <ActionButton tone="secondary" size="compact" type="button" disabled={props.busy} onClick={() => {
            if (props.intent?.action === 'adjust_batches') openManualEditor(props.intent);
            else openTotalEditor();
          }}>
            修改
          </ActionButton>
          <ActionButton tone="tertiary" size="compact" type="button" disabled={props.busy} onClick={props.onClearIntent}>
            撤销
          </ActionButton>
        </div>
      </div>
    );
  }

  if (mode === 'total') {
    return (
      <div className="inventory-reconciliation-group-actions">
        <div className="inventory-reconciliation-card-top">
          <div className="inventory-reconciliation-card-identity">
            <div className="inventory-maintenance-item-title-row">
              <strong>{props.headline.title}</strong>
              <span className="inventory-maintenance-chip is-confirmation is-neutral">调整总量</span>
            </div>
            <p className="inventory-reconciliation-card-sub">
              当前记录总量 {formatQuantity(recordedQuantity)} {primaryUnit}
              {expiredBatchCount > 0 ? ` · 含 ${expiredBatchCount} 批已过期` : ''}
            </p>
          </div>
        </div>
        <div className="inventory-reconciliation-total-editor">
          <div className="inventory-maintenance-field-head">
            <span>家里实际还有多少？</span>
            <p className="subtle">先确认总量，系统再建议如何调整库存。</p>
          </div>
          <QuantityUnitField
            quantity={actualQuantity}
            unit={actualUnit}
            unitOptions={units.map((entry) => ({ value: entry.unit, label: entry.unit }))}
            quantityFieldKey={`${targetKey}:actualTotal`}
            onQuantityChange={setActualQuantity}
            onUnitChange={setActualUnit}
            className="inventory-reconciliation-total-field"
          />
          <div className={['inventory-reconciliation-suggestion', suggestion?.ok ? 'is-ready' : ''].filter(Boolean).join(' ')}>
            <span>系统建议</span>
            {!suggestion ? (
              <p>填写实际总量后，系统会优先处理过期和较早到期的库存。</p>
            ) : suggestion.ok ? (
              <>
                <strong>
                  建议处理 {suggestion.processedBatchIds.length} 批库存，保留 {suggestion.retainedBatchIds.length} 批库存
                </strong>
                <p>
                  当前库存 {formatQuantity(suggestion.recordedQuantityInDefaultUnit)} {primaryUnit}
                  {' → '}实际库存 {formatQuantity(suggestion.actualQuantityInDefaultUnit)} {primaryUnit}
                </p>
              </>
            ) : (
              <p className="inventory-maintenance-field-error">{suggestion.message}</p>
            )}
          </div>
          <div className="inventory-reconciliation-editor-actions">
            <ActionButton
              tone="soft"
              size="compact"
              type="button"
              disabled={!suggestion?.ok || props.busy}
              onClick={() => {
                if (!suggestion?.ok) return;
                props.onSetIntent(suggestion.intent);
                setMode('idle');
              }}
            >
              接受建议
            </ActionButton>
            <ActionButton
              tone="secondary"
              size="compact"
              type="button"
              disabled={props.busy}
              onClick={() => openManualEditor(suggestion?.ok ? suggestion.intent : null)}
            >
              手动调整库存
            </ActionButton>
            <ActionButton tone="tertiary" size="compact" type="button" onClick={() => setMode('idle')}>
              返回
            </ActionButton>
            {props.intent ? (
              <ActionButton tone="tertiary" size="compact" type="button" onClick={() => {
                props.onClearIntent();
                setMode('idle');
              }}>
                取消这项盘点
              </ActionButton>
            ) : null}
          </div>
        </div>
      </div>
    );
  }

  if (mode === 'manual' && manualIntent) {
    const manualSuggestion: ExactTotalAdjustmentSuggestion | null = suggestion?.ok ? suggestion : null;
    return (
      <div className="inventory-reconciliation-batch-workspace">
        <div className="inventory-reconciliation-batch-workspace-head">
          <ActionButton tone="tertiary" size="compact" type="button" onClick={() => setMode(actualQuantity ? 'total' : 'idle')}>
            返回盘点
          </ActionButton>
          <div>
            <strong>调整{groupName}库存</strong>
            <span>逐批确认数量，需要时再修改日期和位置。</span>
          </div>
        </div>
        <ExactBatchEditor
          group={props.group}
          intent={manualIntent}
          suggestion={manualSuggestion}
          referenceDate={props.referenceDate}
          busy={props.busy}
          fieldErrors={props.fieldErrors}
          expandedDetailIds={expandedDetailIds}
          onToggleBatchDetail={(batchId) =>
            setExpandedDetailIds((current) =>
              current.includes(batchId)
                ? current.filter((entry) => entry !== batchId)
                : [...current, batchId],
            )
          }
          onSetIntent={setManualIntent}
        />
        <div className="inventory-reconciliation-batch-workspace-actions">
          <ActionButton tone="secondary" size="compact" type="button" onClick={() => setMode(actualQuantity ? 'total' : 'idle')}>
            取消
          </ActionButton>
          <ActionButton tone="primary" size="compact" type="button" disabled={props.busy} onClick={() => {
            props.onSetIntent(manualIntent);
            setMode('idle');
          }}>
            确认库存调整
          </ActionButton>
        </div>
      </div>
    );
  }

  const primaryStorageLocations = Array.from(
    new Set(physicalBatches.map((batch) => batch.storage_location).filter(Boolean)),
  );
  const subCopy = allExpired
    ? `${physicalBatches.length} 批库存全部过期${primaryStorageLocations.length ? ` · ${primaryStorageLocations.join(' / ')}` : ''}`
    : expiredBatchCount > 0
      ? `共 ${physicalBatches.length} 批 · 其中 ${expiredBatchCount} 批库存已过期${primaryStorageLocations.length ? ` · ${primaryStorageLocations.join(' / ')}` : ''}`
      : `${physicalBatches.length} 批库存${primaryStorageLocations.length ? ` · ${primaryStorageLocations.join(' / ')}` : ''}`;

  return (
    <div className="inventory-reconciliation-group-actions">
      <div className="inventory-reconciliation-card-top">
        <div className="inventory-reconciliation-card-identity">
          <div className="inventory-maintenance-item-title-row">
            <strong>{props.headline.title}</strong>
            <span
              className={`inventory-maintenance-chip is-confirmation ${
                allExpired
                  ? 'is-danger'
                  : expiredBatchCount > 0
                    ? 'is-warning'
                    : props.group.confirmation_status === 'current'
                      ? 'is-current'
                      : props.group.confirmation_status === 'stale'
                        ? 'is-stale'
                        : 'is-neutral'
              }`}
            >
              {allExpired ? '全部过期' : expiredBatchCount > 0 ? '含过期' : props.headline.confirmationLabel}
            </span>
          </div>
          <p
            className={[
              'inventory-reconciliation-card-sub',
              allExpired ? 'is-danger' : expiredBatchCount > 0 ? 'is-warning' : '',
            ]
              .filter(Boolean)
              .join(' ')}
          >
            {subCopy}
          </p>
        </div>
        <div
          className={[
            'inventory-reconciliation-overview',
            hasExpiredBatches ? 'has-exception' : 'is-compact',
          ].join(' ')}
        >
          <div className="inventory-reconciliation-metric-primary">
            <span className="sr-only">库存总量</span>
            <strong>
              {formatQuantity(recordedQuantity)} {primaryUnit}
            </strong>
          </div>
          <div className="inventory-reconciliation-metric-secondary">
            <span>{hasExpiredBatches ? '可用库存' : '可用'}</span>
            <strong className={availableQuantity === 0 ? 'is-zero' : ''}>
              {formatQuantity(availableQuantity)} {primaryUnit}
            </strong>
          </div>
        </div>
      </div>
      <div className="inventory-reconciliation-card-actions">
        <div className="inventory-reconciliation-primary-decisions">
          <ActionButton
            tone={allExpired ? 'danger-soft' : hasExpiredBatches ? 'warning-soft' : 'soft'}
            size="compact"
            type="button"
            disabled={props.busy}
            data-field-key={`${targetKey}:${allExpired ? 'set_absent' : 'confirm_all'}`}
            onClick={() => {
              if (allExpired) {
                props.onSetIntent(buildBatchSetAbsentIntent(props.group));
                return;
              }
              if (hasExpiredBatches) {
                openExpirySuggestion();
                return;
              }
              props.onSetIntent(buildBatchConfirmAllIntent(props.group));
            }}
          >
            {allExpired
              ? '确认没有库存'
              : hasExpiredBatches
                ? '处理过期库存'
                : `确认库存为 ${formatQuantity(recordedQuantity)} ${primaryUnit}`}
          </ActionButton>
          <ActionButton
            tone="secondary"
            size="compact"
            type="button"
            disabled={props.busy}
            data-field-key={`${targetKey}:correct_total`}
            onClick={openTotalEditor}
          >
            {allExpired ? '家里实际还有' : hasExpiredBatches ? '家里实际数量' : '实际数量不同'}
          </ActionButton>
        </div>
        <ActionButton
          tone="tertiary"
          size="compact"
          type="button"
          className="inventory-reconciliation-details-btn"
          disabled={props.busy}
          onClick={() => openManualEditor()}
        >
          库存详情（{physicalBatches.length}）
        </ActionButton>
      </div>
    </div>
  );
}

function ExactBatchEditor(props: {
  group: BatchBackedReconciliationGroup;
  intent: BatchBackedReconciliationIntent | null;
  suggestion?: ExactTotalAdjustmentSuggestion | null;
  referenceDate: string;
  busy: boolean;
  fieldErrors: ReconciliationFieldError[];
  expandedDetailIds: string[];
  onToggleBatchDetail: (batchId: string) => void;
  onSetIntent: (intent: BatchBackedReconciliationIntent) => void;
}) {
  const targetKey = reconciliationGroupTargetKey(props.group);
  const groupBatches = batchGroupBatches(props.group);
  const groupName = batchGroupName(props.group);
  const updates =
    props.intent?.action === 'adjust_batches'
      ? props.intent.updates
      : groupBatches
          .filter((batch) => batch.remaining_quantity > 0)
          .map((batch) => buildBatchUpdateFromGroup(props.group, batch.inventory_item_id)!)
          .filter(Boolean);
  const creates = props.intent?.creates ?? [];
  const suggestedProcessIds = new Set(
    props.suggestion?.ok
      ? props.suggestion.processedBatchIds
      : groupBatches
          .filter((batch) => isPhysicalBatchExpired(batch, props.referenceDate))
          .map((batch) => batch.inventory_item_id),
  );
  const sortedBatches = [...groupBatches.filter((batch) => batch.remaining_quantity > 0)].sort(
    (left, right) => {
      const leftGroup = suggestedProcessIds.has(left.inventory_item_id) ? 0 : 1;
      const rightGroup = suggestedProcessIds.has(right.inventory_item_id) ? 0 : 1;
      if (leftGroup !== rightGroup) return leftGroup - rightGroup;
      return (left.expiry_date || '9999-12-31').localeCompare(right.expiry_date || '9999-12-31');
    },
  );

  const ensureAdjustIntent = (
    nextUpdates: ExactBatchUpdateIntent[],
    nextCreates: ExactBatchCreateIntent[],
  ) => {
    props.onSetIntent(
      buildBatchAdjustIntent({
        group: props.group,
        updates: nextUpdates,
        creates: nextCreates,
      }),
    );
  };

  return (
    <div className="inventory-reconciliation-batch-list" aria-label={`${groupName} 库存详情`}>
      {sortedBatches.map((batch, index) => {
          const previousBatch = sortedBatches[index - 1];
          const groupLabel = suggestedProcessIds.has(batch.inventory_item_id) ? '建议处理' : '建议保留';
          const previousGroupLabel = previousBatch
            ? suggestedProcessIds.has(previousBatch.inventory_item_id) ? '建议处理' : '建议保留'
            : null;
          const update =
            updates.find((entry) => entry.inventoryItemId === batch.inventory_item_id) ??
            buildBatchUpdateFromGroup(props.group, batch.inventory_item_id)!;
          const batchErrors = fieldErrorsFor(props.fieldErrors, targetKey, [
            `batch:${batch.inventory_item_id}:actualRemainingQuantity`,
            `batch:${batch.inventory_item_id}:purchaseDate`,
            `batch:${batch.inventory_item_id}:expiryDate`,
            `batch:${batch.inventory_item_id}:storageLocation`,
          ]);
          const expired = isPhysicalBatchExpired(batch, props.referenceDate);
          const detailExpanded = props.expandedDetailIds.includes(batch.inventory_item_id);
          return (
            <div key={batch.inventory_item_id} className="inventory-reconciliation-batch-entry">
              {groupLabel !== previousGroupLabel ? (
                <div className={`inventory-reconciliation-batch-group-label is-${groupLabel === '建议处理' ? 'process' : 'retain'}`}>
                  <strong>{groupLabel}</strong>
                  <span>{groupLabel === '建议处理' ? '优先处理过期或较早的库存' : '建议保留较新的库存'}</span>
                </div>
              ) : null}
            <div
              className={['inventory-reconciliation-batch-row', expired ? 'is-expired' : '']
                .filter(Boolean)
                .join(' ')}
            >
              <div className="inventory-maintenance-item-title-row">
                <strong>
                  {batch.purchase_date.slice(5).replace('-', ' 月 ')} 日购买 · {batch.storage_location || '未填写存放位置'}
                </strong>
                {expired ? <span className="inventory-maintenance-chip is-warning">已过期</span> : null}
              </div>
              <QuantityUnitField
                quantity={update.actualRemainingQuantity}
                unit={batch.unit}
                unitOptions={[{ value: batch.unit, label: batch.unit || '单位' }]}
                quantityDisabled={props.busy}
                quantityFieldKey={`${targetKey}:batch:${batch.inventory_item_id}:actualRemainingQuantity`}
                onQuantityChange={(value) => {
                  const nextUpdates = updates.map((entry) =>
                    entry.inventoryItemId === batch.inventory_item_id
                      ? { ...entry, actualRemainingQuantity: value }
                      : entry,
                  );
                  if (!nextUpdates.some((entry) => entry.inventoryItemId === batch.inventory_item_id)) {
                    nextUpdates.push({ ...update, actualRemainingQuantity: value });
                  }
                  ensureAdjustIntent(nextUpdates, creates);
                }}
                onUnitChange={() => undefined}
                className="inventory-maintenance-quantity"
              />
              <ActionButton
                tone="tertiary"
                size="compact"
                type="button"
                onClick={() => props.onToggleBatchDetail(batch.inventory_item_id)}
              >
                {detailExpanded ? '收起详情' : '修改详情'}
              </ActionButton>
              {detailExpanded ? <div className="inventory-reconciliation-batch-fields">
                <div className="inventory-maintenance-date-field">
                  <span>购买日期</span>
                  <DatePickerField
                    ariaLabel="购买日期"
                    value={update.purchaseDate}
                    disabled={props.busy}
                    triggerFieldKey={`${targetKey}:batch:${batch.inventory_item_id}:purchaseDate`}
                    onChange={(purchaseDate) => {
                      ensureAdjustIntent(
                        updates.map((entry) =>
                          entry.inventoryItemId === batch.inventory_item_id
                            ? { ...entry, purchaseDate }
                            : entry,
                        ),
                        creates,
                      );
                    }}
                  />
                </div>
                <div className="inventory-maintenance-date-field">
                  <span>到期日</span>
                  <DatePickerField
                    ariaLabel="到期日"
                    allowClear
                    value={update.expiryDate ?? ''}
                    disabled={props.busy}
                    triggerFieldKey={`${targetKey}:batch:${batch.inventory_item_id}:expiryDate`}
                    onChange={(expiryDate) => {
                      ensureAdjustIntent(
                        updates.map((entry) =>
                          entry.inventoryItemId === batch.inventory_item_id
                            ? { ...entry, expiryDate: expiryDate || null }
                            : entry,
                        ),
                        creates,
                      );
                    }}
                  />
                </div>
                <label className="inventory-maintenance-date-field">
                  <span>存放位置</span>
                  <input
                    type="text"
                    value={update.storageLocation}
                    disabled={props.busy}
                    data-field-key={`${targetKey}:batch:${batch.inventory_item_id}:storageLocation`}
                    onChange={(event) => {
                      ensureAdjustIntent(
                        updates.map((entry) =>
                          entry.inventoryItemId === batch.inventory_item_id
                            ? { ...entry, storageLocation: event.target.value }
                            : entry,
                        ),
                        creates,
                      );
                    }}
                  />
                </label>
              </div> : null}
              {batchErrors.map((error) => (
                <p key={error.field} className="inventory-maintenance-field-error">
                  {error.message}
                </p>
              ))}
            </div>
            </div>
          );
        })}

      {creates.map((create) => {
        const createErrors = fieldErrorsFor(props.fieldErrors, targetKey, [
          `create:${create.clientLineId}:actualRemainingQuantity`,
          `create:${create.clientLineId}:unit`,
          `create:${create.clientLineId}:purchaseDate`,
          `create:${create.clientLineId}:expiryDate`,
          `create:${create.clientLineId}:storageLocation`,
        ]);
        return (
        <div key={create.clientLineId} className="inventory-reconciliation-batch-row is-create">
          <div className="inventory-maintenance-item-title-row">
            <strong>新增库存</strong>
          </div>
          <QuantityUnitField
            quantity={create.actualRemainingQuantity}
            unit={create.unit}
            unitOptions={[{ value: create.unit, label: create.unit || '单位' }]}
            quantityDisabled={props.busy}
            quantityFieldKey={`${targetKey}:create:${create.clientLineId}:actualRemainingQuantity`}
            unitFieldKey={`${targetKey}:create:${create.clientLineId}:unit`}
            onQuantityChange={(value) => {
              ensureAdjustIntent(
                updates,
                creates.map((entry) =>
                  entry.clientLineId === create.clientLineId
                    ? { ...entry, actualRemainingQuantity: value }
                    : entry,
                ),
              );
            }}
            onUnitChange={(value) => {
              ensureAdjustIntent(
                updates,
                creates.map((entry) =>
                  entry.clientLineId === create.clientLineId ? { ...entry, unit: value } : entry,
                ),
              );
            }}
            className="inventory-maintenance-quantity"
          />
          <div className="inventory-reconciliation-batch-fields">
            <div className="inventory-maintenance-date-field">
              <span>购买日期</span>
              <DatePickerField
                ariaLabel="新增库存购买日期"
                value={create.purchaseDate}
                disabled={props.busy}
                triggerFieldKey={`${targetKey}:create:${create.clientLineId}:purchaseDate`}
                onChange={(purchaseDate) => {
                  ensureAdjustIntent(
                    updates,
                    creates.map((entry) =>
                      entry.clientLineId === create.clientLineId
                        ? { ...entry, purchaseDate }
                        : entry,
                    ),
                  );
                }}
              />
            </div>
            <div className="inventory-maintenance-date-field">
              <span>到期日</span>
              <DatePickerField
                ariaLabel="新增库存到期日"
                allowClear
                value={create.expiryDate ?? ''}
                disabled={props.busy}
                triggerFieldKey={`${targetKey}:create:${create.clientLineId}:expiryDate`}
                onChange={(expiryDate) => {
                  ensureAdjustIntent(
                    updates,
                    creates.map((entry) =>
                      entry.clientLineId === create.clientLineId
                        ? { ...entry, expiryDate: expiryDate || null }
                        : entry,
                    ),
                  );
                }}
              />
            </div>
            <label className="inventory-maintenance-date-field">
              <span>存放位置</span>
              <input
                type="text"
                value={create.storageLocation}
                disabled={props.busy}
                data-field-key={`${targetKey}:create:${create.clientLineId}:storageLocation`}
                onChange={(event) => {
                  ensureAdjustIntent(
                    updates,
                    creates.map((entry) =>
                      entry.clientLineId === create.clientLineId
                        ? { ...entry, storageLocation: event.target.value }
                        : entry,
                    ),
                  );
                }}
              />
            </label>
          </div>
          {createErrors.map((error) => (
            <p key={error.field} className="inventory-maintenance-field-error">
              {error.message}
            </p>
          ))}
          <ActionButton
            tone="tertiary"
            size="compact"
            type="button"
            disabled={props.busy}
            onClick={() =>
              ensureAdjustIntent(
                updates,
                creates.filter((entry) => entry.clientLineId !== create.clientLineId),
              )
            }
          >
            移除这批库存
          </ActionButton>
        </div>
        );
      })}

      <ActionButton
        tone="secondary"
        size="compact"
        type="button"
        disabled={props.busy}
        onClick={() => {
          const defaultUnit = batchGroupDefaultUnit(props.group);
          const defaultLocation =
            groupBatches[0]?.storage_location ||
            storageLocationForScope('refrigerated') ||
            '冷藏';
          ensureAdjustIntent(updates, [
            ...creates,
            buildBatchCreateIntent({
              actualRemainingQuantity: '1',
              unit: defaultUnit,
              inventoryStatus: 'fresh' as InventoryStatus,
              purchaseDate: props.referenceDate,
              expiryDate: null,
              storageLocation: defaultLocation,
            }),
          ]);
        }}
      >
        补充库存
      </ActionButton>
    </div>
  );
}

function PresenceGroupActions(props: {
  group: Extract<InventoryReconciliationGroup, { kind: 'presence_ingredient' }>;
  intent: PresenceIngredientIntent | null;
  busy: boolean;
  fieldErrors: ReconciliationFieldError[];
  onSetIntent: (intent: ReconciliationIntent) => void;
  onClearIntent: () => void;
}) {
  const targetKey = reconciliationGroupTargetKey(props.group);
  // Unselected until explicit intent — avoid looking "already checked" from current state.
  const selectedLevel = props.intent?.availabilityLevel ?? null;
  const storageError = fieldErrorFor(props.fieldErrors, targetKey, 'storageLocation');

  return (
    <div className="inventory-reconciliation-group-actions inventory-reconciliation-presence-actions">
      <div className="inventory-reconciliation-presence-head">
        <span>家庭库存状态</span>
        <small>点一下即更新</small>
      </div>
      <OptionChipGroup
        ariaLabel={`${props.group.ingredient_name} 库存状态`}
        value={(selectedLevel ?? '') as InventoryAvailabilityLevel}
        size="large"
        className="inventory-maintenance-chip-group"
        onChange={(value) => {
          if (props.busy) return;
          props.onSetIntent(
            buildPresenceIntent({
              group: props.group,
              availabilityLevel: value as InventoryAvailabilityLevel,
              inventoryStatus: props.intent?.inventoryStatus,
              purchaseDate: props.intent?.purchaseDate,
              expiryDate: props.intent?.expiryDate,
              storageLocation: props.intent?.storageLocation,
              notes: props.intent?.notes,
            }),
          );
        }}
        options={PRESENCE_OPTIONS}
      />
      {selectedLevel && selectedLevel !== 'absent' ? (
        <div className="inventory-reconciliation-batch-fields">
          <label className="inventory-maintenance-date-field">
            <span>存放位置</span>
            <input
              type="text"
              value={props.intent?.storageLocation ?? props.group.state.storage_location ?? ''}
              disabled={props.busy}
              data-field-key={`${targetKey}:storageLocation`}
              onChange={(event) => {
                props.onSetIntent(
                  buildPresenceIntent({
                    group: props.group,
                    availabilityLevel: selectedLevel,
                    storageLocation: event.target.value,
                    purchaseDate: props.intent?.purchaseDate,
                    expiryDate: props.intent?.expiryDate,
                    notes: props.intent?.notes,
                  }),
                );
              }}
            />
          </label>
          <div className="inventory-maintenance-date-field">
            <span>到期日（可选）</span>
            <DatePickerField
              ariaLabel="到期日"
              allowClear
              value={props.intent?.expiryDate ?? props.group.state.expiry_date ?? ''}
              disabled={props.busy}
              triggerFieldKey={`${targetKey}:expiryDate`}
              onChange={(expiryDate) => {
                props.onSetIntent(
                  buildPresenceIntent({
                    group: props.group,
                    availabilityLevel: selectedLevel,
                    expiryDate: expiryDate || null,
                    storageLocation: props.intent?.storageLocation,
                    purchaseDate: props.intent?.purchaseDate,
                    notes: props.intent?.notes,
                  }),
                );
              }}
            />
          </div>
        </div>
      ) : null}
      {props.group.pending_shopping_item_id ? (
        <p className="subtle">已加入采购清单</p>
      ) : selectedLevel === 'low' ? (
        <p className="subtle">标记少量后可一键加入采购清单（不会自动保存）。</p>
      ) : null}
      {storageError ? <p className="inventory-maintenance-field-error">{storageError.message}</p> : null}
      {props.intent ? (
        <ActionButton tone="tertiary" size="compact" type="button" disabled={props.busy} onClick={props.onClearIntent}>
          取消
        </ActionButton>
      ) : null}
    </div>
  );
}

function FoodGroupActions(props: {
  group: Extract<InventoryReconciliationGroup, { kind: 'food' }>;
  headline: ReturnType<typeof buildGroupHeadline>;
  intent: FoodSlotIntent | null;
  busy: boolean;
  fieldErrors: ReconciliationFieldError[];
  onSetIntent: (intent: ReconciliationIntent) => void;
  onClearIntent: () => void;
}) {
  const targetKey = reconciliationGroupTargetKey(props.group);
  const initialEditing = props.fieldErrors.length > 0;
  const [editing, setEditing] = useState(initialEditing);
  const [quantity, setQuantity] = useState(
    props.intent?.action === 'set_stock' && props.intent.stockQuantity !== null
      ? props.intent.stockQuantity
      : props.group.stock_quantity > 0
        ? String(props.group.stock_quantity)
        : '',
  );
  const [unit, setUnit] = useState(
    props.intent?.action === 'set_stock'
      ? props.intent.stockUnit || props.group.stock_unit || '份'
      : props.group.stock_unit || '份',
  );
  const [storageLocation, setStorageLocation] = useState(
    props.intent?.action === 'set_stock'
      ? props.intent.storageLocation || props.group.storage_location || '冷藏'
      : props.group.storage_location || '冷藏',
  );
  const [expiryDate, setExpiryDate] = useState(
    props.intent?.action === 'set_stock'
      ? props.intent.expiryDate || props.group.expiry_date || ''
      : props.group.expiry_date || '',
  );
  const qtyError = fieldErrorFor(props.fieldErrors, targetKey, 'stockQuantity');
  const unitError = fieldErrorFor(props.fieldErrors, targetKey, 'stockUnit');
  const storageError = fieldErrorFor(props.fieldErrors, targetKey, 'storageLocation');
  const parsedQuantity = Number(quantity);
  const canConfirmActual = Number.isFinite(parsedQuantity) && parsedQuantity > 0;

  useEffect(() => {
    if (props.fieldErrors.length > 0) setEditing(true);
  }, [props.fieldErrors]);

  if (props.intent && !editing) {
    const summary =
      props.intent.action === 'confirm'
        ? `数量没问题 · 当前 ${props.group.stock_quantity} ${props.group.stock_unit || '份'}`
        : props.intent.stockQuantity === '0'
          ? `确认家里没有 · 最终库存 0 ${props.group.stock_unit || '份'}`
          : `修正为 ${props.intent.stockQuantity} ${props.intent.stockUnit || props.group.stock_unit || '份'} · ${props.intent.storageLocation || '未填写存放位置'}`;
    return (
      <div className="inventory-reconciliation-selection-summary">
        <div className="inventory-reconciliation-selection-left">
          <span className="inventory-reconciliation-selection-check" aria-hidden="true">✓</span>
          <div className="inventory-reconciliation-selection-copy">
            <strong>{props.headline.title}</strong>
            <span className="sr-only">已加入本次盘点</span>
            <p>{summary}</p>
          </div>
        </div>
        <div className="inventory-reconciliation-selection-actions">
          <ActionButton tone="secondary" size="compact" type="button" onClick={() => setEditing(true)}>
            修改
          </ActionButton>
          <ActionButton tone="tertiary" size="compact" type="button" onClick={props.onClearIntent}>
            撤销
          </ActionButton>
        </div>
      </div>
    );
  }

  if (editing) {
    return (
      <div className="inventory-reconciliation-group-actions">
        <div className="inventory-reconciliation-card-top">
          <div className="inventory-reconciliation-card-identity">
            <div className="inventory-maintenance-item-title-row">
              <strong>{props.headline.title}</strong>
              <span className="inventory-maintenance-chip is-confirmation is-neutral">成品 · 调整总量</span>
            </div>
          </div>
        </div>
        <div className="inventory-reconciliation-food-editor">
          <div className="inventory-maintenance-field-head">
            <span>家里实际还有多少？</span>
            <p className="subtle">按总量记录，不需要逐盒或逐袋拆分。</p>
          </div>
          <QuantityUnitField
            quantity={quantity}
            unit={unit}
            unitOptions={[{ value: unit, label: unit }]}
            quantityDisabled={props.busy}
            quantityStep="0.1"
            quantityFieldKey={`${targetKey}:stockQuantity`}
            unitFieldKey={`${targetKey}:stockUnit`}
            onQuantityChange={setQuantity}
            onUnitChange={setUnit}
            className="inventory-maintenance-quantity"
          />
          <div className="inventory-reconciliation-food-meta-fields">
            <label className="inventory-maintenance-date-field">
              <span>存放位置</span>
              <DropdownSelect
                ariaLabel="存放位置"
                placeholder="选择存放位置"
                value={storageLocation}
                options={RECONCILIATION_STORAGE_OPTIONS}
                triggerFieldKey={`${targetKey}:storageLocation`}
                onChange={setStorageLocation}
              />
            </label>
            <div className="inventory-maintenance-date-field">
              <span>到期日（可选）</span>
              <DatePickerField
                ariaLabel="成品到期日"
                allowClear
                value={expiryDate}
                disabled={props.busy}
                triggerFieldKey={`${targetKey}:expiryDate`}
                onChange={setExpiryDate}
              />
            </div>
          </div>
          {[qtyError, unitError, storageError]
            .filter((error): error is ReconciliationFieldError => error !== null)
            .map((error) => (
              <p key={error.field} className="inventory-maintenance-field-error">{error.message}</p>
            ))}
          <div className="inventory-reconciliation-editor-actions">
            <ActionButton
              tone="soft"
              size="compact"
              type="button"
              disabled={props.busy || !canConfirmActual}
              onClick={() => {
                props.onSetIntent(buildFoodSetStockIntent({
                  group: props.group,
                  stockQuantity: quantity,
                  stockUnit: unit,
                  expiryDate: expiryDate || null,
                  storageLocation,
                }));
                setEditing(false);
              }}
            >
              确认实际库存
            </ActionButton>
            <ActionButton tone="secondary" size="compact" type="button" onClick={() => setEditing(false)}>
              返回
            </ActionButton>
            {props.intent ? (
              <ActionButton tone="tertiary" size="compact" type="button" onClick={() => {
                props.onClearIntent();
                setEditing(false);
              }}>
                取消这项盘点
              </ActionButton>
            ) : null}
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="inventory-reconciliation-group-actions">
      <div className="inventory-reconciliation-card-top">
        <div className="inventory-reconciliation-card-identity">
          <div className="inventory-maintenance-item-title-row">
            <strong>{props.headline.title}</strong>
            <span className="inventory-maintenance-chip is-confirmation is-neutral">按总量记录</span>
          </div>
          <p className="inventory-reconciliation-card-sub">
            家里现在还有{props.group.food_name}吗？{props.group.storage_location ? ` · ${props.group.storage_location}` : ''}
          </p>
        </div>
        <div className="inventory-reconciliation-overview is-compact">
          <div className="inventory-reconciliation-metric-primary">
            <strong>
              {props.group.stock_quantity} {props.group.stock_unit || '份'}
            </strong>
          </div>
          <div className="inventory-reconciliation-metric-secondary">
            <span>当前记录</span>
          </div>
        </div>
      </div>
      <div className="inventory-reconciliation-card-actions">
        <div className="inventory-reconciliation-primary-decisions">
          <ActionButton
            tone={props.group.stock_quantity > 0 ? 'soft' : 'danger-soft'}
            size="compact"
            type="button"
            disabled={props.busy}
            data-field-key={`${targetKey}:${props.group.stock_quantity > 0 ? 'confirm' : 'set_absent'}`}
            onClick={() => props.onSetIntent(
              props.group.stock_quantity > 0
                ? buildFoodConfirmIntent(props.group)
                : buildFoodSetAbsentIntent(props.group),
            )}
          >
            {props.group.stock_quantity > 0 ? '数量没问题' : '确认家里没有'}
          </ActionButton>
          <ActionButton
            tone="secondary"
            size="compact"
            type="button"
            disabled={props.busy}
            data-field-key={`${targetKey}:set_stock`}
            onClick={() => setEditing(true)}
          >
            {props.group.stock_quantity > 0 ? '修正实际库存' : '家里实际有'}
          </ActionButton>
        </div>
      </div>
    </div>
  );
}
