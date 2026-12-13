import { useEffect, useState, type CSSProperties, type FormEvent } from 'react';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { ActionButton, Badge, FormActions, OperationLoadingOverlay, OptionChipGroup, QuantityUnitField, WorkspaceModal } from '../ui-kit';
import { tracksIngredientQuantity } from '../../lib/ingredientTracking';
import { getInventoryRemainingQuantity } from '../../lib/ingredientUnits';
import { formatDate } from '../../lib/ui';
import type { IngredientSummaryViewModel } from './workspaceModel';
import type { ConsumeQuickPreset } from './consumeQuickHelpers';
import { formatNumericString } from './ingredientWorkspaceForms';

const DISPOSAL_REASON_PRESETS = ['发霉变质', '弄洒损耗', '包装破损', '不再需要'] as const;

type ConsumeUnitOption = {
  unit: string;
  available: number;
};

type IngredientConsumeOverlayProps = {
  closeOverlay: () => void;
  consumeForm: { quantity: string; unit: string };
  selectedConsumeSummary: IngredientSummaryViewModel;
  selectedConsumePreview?: string;
  selectedConsumeMeta: string[];
  consumeUnitOptions: ConsumeUnitOption[];
  selectedConsumeUnit: ConsumeUnitOption | null;
  consumeAvailableQuantity: number;
  consumeStep: number;
  consumeSuggestedQuantity: number;
  consumeQuantityValue: number;
  consumeRemainingQuantity: number;
  consumeIsAllState: boolean;
  consumeCanSubmit: boolean;
  consumeRangeStyle: CSSProperties;
  consumeQuickValues: ConsumeQuickPreset[];
  consumeTotalRemainingLabel: string;
  updateConsumeUnit: (unit: string) => void;
  updateConsumeQuantity: (value: number) => void;
  updateConsumeQuantityInput: (value: string) => void;
  submitConsume: (event: FormEvent<HTMLFormElement>) => Promise<void>;
  onDisposeInventoryBatch?: (payload: {
    inventory_item_id: string;
    expected_row_version: number;
    quantity?: number;
    unit?: string;
    reason: string;
  }) => Promise<void>;
  isConsumingInventory?: boolean;
  isDisposingInventory?: boolean;
  errorMessage?: string | null;
};

export function IngredientConsumeOverlay(props: IngredientConsumeOverlayProps) {
  const consumeFormId = 'ingredient-consume-overlay-form';
  const availableBatches = props.selectedConsumeSummary.availableInventoryItems;
  const canSwitchToDispose = Boolean(props.onDisposeInventoryBatch && availableBatches.length > 0);
  const [mode, setMode] = useState<'consume' | 'dispose'>('consume');
  const [selectedBatchId, setSelectedBatchId] = useState<string>(() => availableBatches[0]?.id ?? '');
  const [disposeAll, setDisposeAll] = useState(true);
  const [disposeQuantity, setDisposeQuantity] = useState('');
  const [disposeReason, setDisposeReason] = useState<string>(DISPOSAL_REASON_PRESETS[0]);

  useEffect(() => {
    setMode('consume');
    const firstBatch = availableBatches[0];
    setSelectedBatchId(firstBatch?.id ?? '');
    setDisposeAll(true);
    setDisposeQuantity(firstBatch ? formatNumericString(getInventoryRemainingQuantity(firstBatch)) : '');
    setDisposeReason(DISPOSAL_REASON_PRESETS[0]);
  }, [props.selectedConsumeSummary.ingredient.id]);

  const selectedBatch =
    availableBatches.find((item) => item.id === selectedBatchId) ?? availableBatches[0] ?? null;
  const effectiveMode: 'consume' | 'dispose' =
    mode === 'dispose' && Boolean(selectedBatch) ? 'dispose' : 'consume';
  const selectedBatchRemaining = selectedBatch ? getInventoryRemainingQuantity(selectedBatch) : 0;
  const parsedDisposeQuantity = Number(disposeQuantity);
  const effectiveDisposeQuantity = disposeAll
    ? selectedBatchRemaining
    : Number.isFinite(parsedDisposeQuantity)
      ? parsedDisposeQuantity
      : 0;
  const disposeCanSubmit = Boolean(
    selectedBatch &&
      effectiveDisposeQuantity > 0 &&
      effectiveDisposeQuantity <= selectedBatchRemaining + 0.0001 &&
      disposeReason.trim().length > 0,
  );
  const isBusy = Boolean(props.isConsumingInventory || props.isDisposingInventory);

  const consumeTracksQuantity = tracksIngredientQuantity(props.selectedConsumeSummary.ingredient);
  const currentUnit = props.selectedConsumeUnit?.unit ?? props.consumeForm.unit;
  const consumeQuantityUnitOptions = [currentUnit, ...props.consumeUnitOptions.map((option) => option.unit)]
    .filter((unit, index, list) => unit && list.indexOf(unit) === index)
    .map((unit) => ({ value: unit, label: unit }));

  async function handleFormSubmit(event: FormEvent<HTMLFormElement>) {
    if (effectiveMode === 'dispose') {
      event.preventDefault();
      if (!selectedBatch || !props.onDisposeInventoryBatch || !disposeCanSubmit || isBusy) return;
      await props.onDisposeInventoryBatch({
        inventory_item_id: selectedBatch.id,
        expected_row_version: selectedBatch.row_version,
        quantity: disposeAll ? undefined : effectiveDisposeQuantity,
        unit: selectedBatch.unit,
        reason: disposeReason.trim(),
      });
      return;
    }
    await props.submitConsume(event);
  }

  return (
    <WorkspaceModal
      title={effectiveMode === 'dispose' ? '登记丢弃损耗' : '快速记录用量'}
      description={
        effectiveMode === 'dispose'
          ? '登记变质、弄洒或不再需要的批次损耗；1 小时内可在变更记录中撤回。'
          : '输入这次用掉的量，系统自动扣减库存。'
      }
      closeLabel="关闭"
      closeAriaLabel="关闭"
      className="consume-quick-modal"
      onClose={props.closeOverlay}
      busy={isBusy}
      footerInfo={
        effectiveMode === 'dispose' ? (
          <div className="consume-quick-footer-summary">
            <span>本次将丢弃损耗</span>
            <strong>
              {selectedBatch
                ? `${formatNumericString(effectiveDisposeQuantity)} ${selectedBatch.unit}`
                : '请选择批次'}
            </strong>
            <p>丢弃后 1 小时内可在「变更记录」中一键撤回。</p>
          </div>
        ) : (
          <div className="consume-quick-footer-summary">
            <span>本次将记录用量</span>
            <strong>
              {props.selectedConsumeUnit
                ? `${formatNumericString(props.consumeQuantityValue)} ${props.selectedConsumeUnit.unit}`
                : '请先选择单位'}
            </strong>
            <p>
              {props.selectedConsumeUnit
                ? props.consumeIsAllState
                  ? '提交后该单位库存将接近用完。'
                  : `提交后剩余 ${formatNumericString(props.consumeRemainingQuantity)} ${props.selectedConsumeUnit.unit}。`
                : '系统会优先扣减更早到期的库存。'}
            </p>
          </div>
        )
      }
      footerActions={
        <FormActions
          className="consume-quick-actions"
          primaryLabel={effectiveMode === 'dispose' ? '确认丢弃损耗' : '确认记录用量'}
          primaryTone={effectiveMode === 'dispose' ? 'danger' : 'primary'}
          primaryType="submit"
          primaryForm={consumeFormId}
          primaryDisabled={effectiveMode === 'dispose' ? !disposeCanSubmit : !props.consumeCanSubmit}
          isSubmitting={isBusy}
          secondaryLabel="取消"
          onSecondary={props.closeOverlay}
        />
      }
    >
      <form
        id={consumeFormId}
        className={[
          'consume-quick-form',
          'ui-operation-loading-host',
          isBusy ? 'is-busy' : '',
        ].filter(Boolean).join(' ')}
        aria-busy={isBusy}
        onSubmit={(event) => void handleFormSubmit(event)}
      >
        <OperationLoadingOverlay
          active={isBusy}
          title={effectiveMode === 'dispose' ? '正在登记丢弃损耗' : '正在记录用量'}
        />
        <div className="consume-quick-scroll">
          {props.errorMessage ? (
            <div className="ingredient-overlay-inline-error" role="alert">
              {props.errorMessage}
            </div>
          ) : null}
          <section className="ingredients-restock-identity-card ingredients-consume-identity-card">
            <div className="ingredients-restock-identity-media">
              <MediaWithPlaceholder
                src={props.selectedConsumePreview}
                alt={props.selectedConsumeSummary.ingredient.name}
              />
            </div>
            <div className="ingredients-restock-identity-copy">
              <div className="ingredients-restock-identity-head">
                <div>
                  <h4>{props.selectedConsumeSummary.ingredient.name}</h4>
                  <p>{props.selectedConsumeMeta.join(' · ')}</p>
                </div>
                <div className="consume-quick-identity-badges">
                  <Badge>剩余 {props.consumeTotalRemainingLabel}</Badge>
                  {props.consumeIsAllState && <Badge className="consume-quick-state-badge">即将用完</Badge>}
                </div>
              </div>
              {props.consumeUnitOptions.length > 1 && (
                <div className="ingredients-consume-stock-strip consume-quick-stock-strip">
                  {props.consumeUnitOptions.map((item) => (
                    <span key={`${props.selectedConsumeSummary.ingredient.id}-${item.unit}`} className="ingredient-visual-pill">
                      {formatNumericString(item.available)} {item.unit}
                    </span>
                  ))}
                </div>
              )}
            </div>
          </section>

          {canSwitchToDispose ? (
            <div className="ingredients-consume-mode-switch">
              <OptionChipGroup
                ariaLabel="选择库存调整方式"
                value={effectiveMode}
                options={[
                  { value: 'consume', label: '记录用量' },
                  { value: 'dispose', label: '丢弃损耗' },
                ]}
                onChange={(nextMode) => setMode(nextMode as 'consume' | 'dispose')}
              />
            </div>
          ) : null}

          {effectiveMode === 'dispose' && selectedBatch ? (
            <section className="ingredients-restock-field-group ingredients-dispose-section">
              <div className="ingredients-restock-field-head">
                <span>选择要丢弃的批次</span>
                <p className="subtle">支持处理变质、弄洒或不再需要的库存批次。</p>
              </div>
              <div className="ingredients-dispose-batch-list" role="radiogroup" aria-label="选择要丢弃的库存批次">
                {availableBatches.map((batch) => {
                  const remaining = getInventoryRemainingQuantity(batch);
                  const active = batch.id === selectedBatch.id;
                  return (
                    <button
                      key={batch.id}
                      type="button"
                      role="radio"
                      aria-checked={active}
                      className={active ? 'ingredients-dispose-batch-card is-active' : 'ingredients-dispose-batch-card'}
                      disabled={isBusy}
                      onClick={() => {
                        setSelectedBatchId(batch.id);
                        setDisposeAll(true);
                        setDisposeQuantity(formatNumericString(remaining));
                      }}
                    >
                      <strong>
                        剩余 {formatNumericString(remaining)} {batch.unit}
                      </strong>
                      <span>
                        {batch.storage_location || '常温'} · 购于 {formatDate(batch.purchase_date)}
                        {batch.expiry_date ? ` · 到期 ${formatDate(batch.expiry_date)}` : ''}
                      </span>
                    </button>
                  );
                })}
              </div>

              <div className="ingredients-restock-field-head">
                <span>丢弃数量</span>
              </div>
              <OptionChipGroup
                ariaLabel="丢弃数量范围"
                value={disposeAll ? 'all' : 'partial'}
                options={[
                  { value: 'all', label: `丢弃全部 (${formatNumericString(selectedBatchRemaining)} ${selectedBatch.unit})` },
                  { value: 'partial', label: '丢弃部分' },
                ]}
                onChange={(nextScope) => {
                  const isAll = nextScope === 'all';
                  setDisposeAll(isAll);
                  if (isAll) {
                    setDisposeQuantity(formatNumericString(selectedBatchRemaining));
                  }
                }}
              />
              {!disposeAll ? (
                <label className="ingredients-dispose-qty-field">
                  <span>丢弃数量（最多 {formatNumericString(selectedBatchRemaining)} {selectedBatch.unit}）</span>
                  <input
                    className="text-input"
                    type="number"
                    min="0.01"
                    max={selectedBatchRemaining}
                    step="any"
                    value={disposeQuantity}
                    disabled={isBusy}
                    onChange={(event) => setDisposeQuantity(event.target.value)}
                  />
                </label>
              ) : null}

              <div className="ingredients-restock-field-head">
                <span>损耗原因</span>
              </div>
              <OptionChipGroup
                ariaLabel="损耗原因"
                value={disposeReason}
                options={DISPOSAL_REASON_PRESETS.map((reason) => ({ value: reason, label: reason }))}
                onChange={(nextReason) => setDisposeReason(nextReason)}
              />
            </section>
          ) : (
          <section
            className={
              props.consumeIsAllState
                ? 'ingredients-restock-field-group ingredients-consume-amount-section is-all'
                : 'ingredients-restock-field-group ingredients-consume-amount-section'
            }
          >
            <div className="ingredients-restock-field-head">
              <span>本次用量</span>
            </div>
            <QuantityUnitField
              className="ingredients-consume-quantity-field"
              quantity={props.consumeForm.quantity}
              unit={currentUnit}
              unitOptions={consumeQuantityUnitOptions}
              quantityDisabled={!consumeTracksQuantity || !props.selectedConsumeUnit}
              quantityDisabledReason={
                !consumeTracksQuantity
                  ? '这个食材只记录是否有库存，不按数量扣减。'
                  : !props.selectedConsumeUnit
                    ? '先选择可用单位。'
                    : undefined
              }
              onQuantityChange={props.updateConsumeQuantityInput}
              onUnitChange={props.updateConsumeUnit}
            />
            <div
              className={
                props.consumeIsAllState
                  ? 'touch-field touch-range-field consume-quick-range-field is-all'
                  : 'touch-field touch-range-field consume-quick-range-field'
              }
            >
              <div className="touch-field-head consume-quick-range-head">
                <span>快速调整用量</span>
              </div>
              <div className="touch-field-helper">
                {props.selectedConsumeUnit
                  ? `最多 ${formatNumericString(props.consumeAvailableQuantity)} ${props.selectedConsumeUnit.unit}`
                  : '请先选择单位'}
              </div>
              <div className="touch-range-main">
                <ActionButton
                  tone="secondary"
                  size="compact"
                  type="button"
                  className="touch-stepper-button"
                    aria-label="用量减少"
                  disabled={!props.selectedConsumeUnit}
                  onClick={() => props.updateConsumeQuantity(props.consumeQuantityValue - props.consumeStep)}
                >
                  -
                </ActionButton>
                <input
                  className="touch-range-input"
                  type="range"
                  min={0}
                  max={props.consumeAvailableQuantity || props.consumeStep}
                  step={props.consumeStep}
                  value={props.consumeQuantityValue}
                  style={props.consumeRangeStyle}
                  disabled={!props.selectedConsumeUnit}
                  aria-valuetext={
                    props.selectedConsumeUnit
                      ? `${formatNumericString(props.consumeQuantityValue)} ${props.selectedConsumeUnit.unit}`
                      : formatNumericString(props.consumeQuantityValue)
                  }
                  onChange={(event) => props.updateConsumeQuantity(Number(event.target.value))}
                />
                <ActionButton
                  tone="secondary"
                  size="compact"
                  type="button"
                  className="touch-stepper-button"
                    aria-label="用量增加"
                  disabled={!props.selectedConsumeUnit}
                  onClick={() => props.updateConsumeQuantity(props.consumeQuantityValue + props.consumeStep)}
                >
                  +
                </ActionButton>
              </div>
            </div>
            {props.consumeQuickValues.length > 0 && (
              <div className="consume-quick-shortcut-row">
                {props.consumeQuickValues.map((item) => {
                  const isActive = item.isAll
                    ? props.consumeIsAllState
                    : Math.abs(props.consumeQuantityValue - item.value) < 0.001;
                  const className = ['consume-quick-shortcut', isActive ? 'active' : '', item.isAll ? 'is-all' : '']
                    .filter(Boolean)
                    .join(' ');

                  return (
                    <button
                      key={item.key}
                      type="button"
                      className={className}
                      disabled={!props.selectedConsumeUnit}
                      onClick={() => props.updateConsumeQuantity(item.value)}
                    >
                      {item.label}
                    </button>
                  );
                })}
              </div>
            )}
          </section>
          )}
        </div>

      </form>
    </WorkspaceModal>
  );
}
