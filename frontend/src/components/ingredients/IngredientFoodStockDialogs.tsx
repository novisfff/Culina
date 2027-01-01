import type { FormEvent } from 'react';
import type { InventoryOverviewItem } from '../../api/types';
import { addDateKeyDays } from '../../lib/date';
import { formatDate } from '../../lib/ui';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import {
  DatePickerField,
  FormActions,
  OperationLoadingOverlay,
  OptionChipGroup,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../ui-kit';
import { resolveTouchStep } from './ingredientWorkspaceForms';
import type {
  FoodStockAdjustDialogState,
  FoodStockDeductDialogState,
  FoodStockInventoryFollowUpState,
} from './useIngredientFoodStockState';

const QUANTITY_PRESETS = ['1', '2', '5', '10'];
const EXPIRY_PRESETS = [
  { value: 7, label: '7 天' },
  { value: 30, label: '30 天' },
  { value: 90, label: '90 天' },
];
const SOURCE_PRESETS = ['超市', '便利店', '网购', '盒马'];
const FOOD_DISPOSE_REASONS = ['变质过期', '开封久了', '弄洒损耗', '不再需要'] as const;

type IngredientFoodStockDialogsProps = {
  todayDate: string;
  inventoryFollowUp: FoodStockInventoryFollowUpState | null;
  foodStockDeductDialog: FoodStockDeductDialogState | null;
  foodStockAdjustDialog: FoodStockAdjustDialogState | null;
  foodStockSubmitting: 'meal' | 'adjust' | null;
  setInventoryFollowUp: (value: FoodStockInventoryFollowUpState | null) => void;
  setFoodStockDeductDialog: (value: FoodStockDeductDialogState | null) => void;
  setFoodStockAdjustDialog: (value: FoodStockAdjustDialogState | null) => void;
  setFoodStockRestockQuantity: (value: string) => void;
  setFoodStockRestockExpiryDays: (value: number | null) => void;
  setFoodStockRestockSource: (value: string) => void;
  submitInventoryFollowUp: (event: FormEvent<HTMLFormElement>) => void;
  submitFoodStockDeductDialog: (event: FormEvent<HTMLFormElement>) => void;
  submitFoodStockAdjustDialog: (event: FormEvent<HTMLFormElement>) => void;
};

function adjustStepQuantity(value: string, unit: string, direction: -1 | 1) {
  const step = resolveTouchStep(unit || '份');
  const current = Number(value);
  const next = Math.max(step, (Number.isFinite(current) ? current : step) + direction * step);
  return String(Number(next.toFixed(3)));
}

function ItemHero({
  item,
  badgePrefix,
  className = '',
}: {
  item: InventoryOverviewItem;
  badgePrefix: string;
  className?: string;
}) {
  const meta = [item.category || '成品速食', item.storage_location || '常温'].join(' · ');
  return (
    <div className={`ingredients-food-stock-quick-hero ${className}`.trim()}>
      <span className="ingredients-food-stock-quick-cover">
        <MediaWithPlaceholder
          src={resolveMediaUrl(item.image, 'card')}
          srcSet={buildMediaSrcSet(item.image)}
          sizes={buildMediaSizes('thumb')}
          alt=""
          category={item.category}
          emptyLabel="成品图片"
          showLabel={false}
        />
      </span>
      <span className="ingredients-food-stock-quick-copy">
        <strong>{item.title}</strong>
        <small>{meta}</small>
      </span>
      <span className="ingredients-food-stock-hero-badge">
        {badgePrefix} {item.quantity_label}
      </span>
    </div>
  );
}

function QuantityStepper({
  inputId,
  ariaLabel,
  value,
  unit,
  disabled,
  onChange,
}: {
  inputId: string;
  ariaLabel: string;
  value: string;
  unit: string;
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  const unitDisplay = unit.trim() || '份';
  const step = resolveTouchStep(unitDisplay);
  const numericValue = Number(value);
  const atMin = Number.isFinite(numericValue) && numericValue <= step;

  return (
    <div className="ingredients-food-stock-stepper">
      <button
        type="button"
        className="ingredients-food-stock-step-btn"
        aria-label={`减少${ariaLabel}`}
        disabled={disabled || atMin}
        onClick={() => onChange(adjustStepQuantity(value, unitDisplay, -1))}
      >
        −
      </button>
      <div className="ingredients-food-stock-step-center">
        <input
          id={inputId}
          className="ingredients-food-stock-step-input"
          type="number"
          inputMode="decimal"
          min="0.01"
          step="any"
          aria-label={ariaLabel}
          value={value}
          disabled={disabled}
          onChange={(event) => onChange(event.target.value)}
        />
        <span className="ingredients-food-stock-step-unit">{unitDisplay}</span>
      </div>
      <button
        type="button"
        className="ingredients-food-stock-step-btn"
        aria-label={`增加${ariaLabel}`}
        disabled={disabled}
        onClick={() => onChange(adjustStepQuantity(value, unitDisplay, 1))}
      >
        ＋
      </button>
    </div>
  );
}

export function IngredientFoodStockDialogs(props: IngredientFoodStockDialogsProps) {
  const mealBusy = props.foodStockSubmitting === 'meal';
  const adjustBusy = props.foodStockSubmitting === 'adjust';

  return (
    <>
      {props.inventoryFollowUp && (() => {
        const followUp = props.inventoryFollowUp;
        const unitLabel = followUp.item.unit || '份';
        const maxQuantity = followUp.item.quantity;
        return (
          <WorkspaceOverlayFrame
            rootClassName="ingredient-workspace-overlay-root ingredients-food-stock-overlay-root"
            busy={mealBusy}
            closeOnBackdrop={!mealBusy}
            onClose={() => {
              if (!mealBusy) props.setInventoryFollowUp(null);
            }}
          >
            <WorkspaceModal
              eyebrow="成品库存"
              title="更新库存"
              description="可选顺手扣减成品库存；跳过不影响刚才保存的餐食记录。"
              size="small"
              className="ingredients-food-stock-modal ingredients-food-stock-quick-modal ui-operation-loading-host"
              closeLabel="关闭"
              busy={mealBusy}
              onClose={() => {
                if (!mealBusy) props.setInventoryFollowUp(null);
              }}
              footerActions={
                <FormActions
                  primaryLabel="确认扣减"
                  primaryType="submit"
                  primaryForm="ingredients-food-stock-inventory-followup-form"
                  isSubmitting={mealBusy}
                  submittingLabel="正在扣减…"
                  secondaryLabel="跳过"
                  onSecondary={() => props.setInventoryFollowUp(null)}
                />
              }
            >
              <OperationLoadingOverlay
                active={mealBusy}
                title="正在更新成品库存"
                description="请稍候，马上为你同步最新库存数量。"
              />
              <form
                id="ingredients-food-stock-inventory-followup-form"
                className="ingredients-food-stock-form ingredients-food-stock-quick-form"
                onSubmit={props.submitInventoryFollowUp}
              >
                <div className="ingredients-food-stock-status-strip tone-success" role="status">
                  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <path d="M20 6 9 17l-5-5" />
                  </svg>
                  <span>餐食已记下 · 跳过不会回滚本次餐食记录</span>
                </div>
                <ItemHero item={followUp.item} badgePrefix="库存" />
                <div className="ingredients-food-stock-field">
                  <div className="ingredients-food-stock-field-head">
                    <label htmlFor="ingredients-food-stock-followup-qty">扣减数量</label>
                    {maxQuantity != null && maxQuantity > 0 ? (
                      <button
                        type="button"
                        className="ingredients-food-stock-fill-all"
                        disabled={mealBusy}
                        onClick={() =>
                          props.setInventoryFollowUp({
                            ...followUp,
                            stockQuantity: String(maxQuantity),
                            error: null,
                          })
                        }
                      >
                        填入全部（{maxQuantity} {unitLabel}）
                      </button>
                    ) : null}
                  </div>
                  <QuantityStepper
                    inputId="ingredients-food-stock-followup-qty"
                    ariaLabel="扣减数量"
                    value={followUp.stockQuantity}
                    unit={unitLabel}
                    disabled={mealBusy}
                    onChange={(value) =>
                      props.setInventoryFollowUp({ ...followUp, stockQuantity: value, error: null })
                    }
                  />
                </div>
                {followUp.error ? (
                  <p className="form-error ingredients-food-stock-error" role="alert">
                    {followUp.error}
                  </p>
                ) : null}
              </form>
            </WorkspaceModal>
          </WorkspaceOverlayFrame>
        );
      })()}

      {props.foodStockDeductDialog && (() => {
        const deductDialog = props.foodStockDeductDialog;
        const deductMode = deductDialog.mode ?? 'consume';
        const isDispose = deductMode === 'dispose';
        const disposeReason = deductDialog.disposeReason ?? FOOD_DISPOSE_REASONS[0];
        const maxQuantity = deductDialog.item.quantity;
        const unitLabel = deductDialog.item.unit || '份';

        return (
          <WorkspaceOverlayFrame
            rootClassName="ingredient-workspace-overlay-root ingredients-food-stock-overlay-root"
            busy={mealBusy}
            closeOnBackdrop={!mealBusy}
            onClose={() => {
              if (!mealBusy) props.setFoodStockDeductDialog(null);
            }}
          >
            <WorkspaceModal
              eyebrow="成品库存"
              title={isDispose ? '丢弃成品库存' : '扣减库存'}
              description={
                isDispose
                  ? '登记变质、开封过期或不再需要的损耗。'
                  : '只从库存扣减数量，不保存餐食记录。'
              }
              size="small"
              className="ingredients-food-stock-modal ingredients-food-stock-quick-modal ui-operation-loading-host"
              closeLabel="关闭"
              busy={mealBusy}
              onClose={() => {
                if (!mealBusy) props.setFoodStockDeductDialog(null);
              }}
              footerActions={
                <FormActions
                  primaryLabel={isDispose ? '确认丢弃损耗' : '确认扣减'}
                  primaryTone={isDispose ? 'danger' : 'primary'}
                  primaryType="submit"
                  primaryForm="ingredients-food-stock-deduct-form"
                  isSubmitting={mealBusy}
                  submittingLabel={isDispose ? '正在登记损耗…' : '正在扣减…'}
                  secondaryLabel="取消"
                  onSecondary={() => props.setFoodStockDeductDialog(null)}
                />
              }
            >
              <OperationLoadingOverlay
                active={mealBusy}
                title={isDispose ? '正在登记损耗' : '正在扣减库存'}
                description="请稍候，马上为你更新成品库存。"
              />
              <form
                id="ingredients-food-stock-deduct-form"
                className="ingredients-food-stock-form ingredients-food-stock-quick-form"
                onSubmit={props.submitFoodStockDeductDialog}
              >
                <ItemHero item={deductDialog.item} badgePrefix="库存" />
                <OptionChipGroup
                  ariaLabel="选择成品扣减方式"
                  value={deductMode}
                  className={
                    isDispose
                      ? 'ingredients-food-stock-mode-group is-dispose'
                      : 'ingredients-food-stock-mode-group'
                  }
                  options={[
                    { value: 'consume', label: '常规扣减' },
                    { value: 'dispose', label: '丢弃损耗' },
                  ]}
                  onChange={(nextMode) =>
                    props.setFoodStockDeductDialog({
                      ...deductDialog,
                      mode: nextMode as 'consume' | 'dispose',
                      disposeReason: deductDialog.disposeReason ?? FOOD_DISPOSE_REASONS[0],
                      stockQuantity:
                        nextMode === 'dispose' && maxQuantity != null && maxQuantity > 0
                          ? String(maxQuantity)
                          : deductDialog.stockQuantity,
                      error: null,
                    })
                  }
                />

                {isDispose ? (
                  <div className="ingredients-food-stock-status-strip tone-danger" role="note">
                    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <circle cx="12" cy="12" r="9" />
                      <path d="M12 8v4" />
                      <path d="M12 16h.01" />
                    </svg>
                    <span>本次损耗将记入库存变更历史，1 小时内支持一键撤回。</span>
                  </div>
                ) : null}

                <div className="ingredients-food-stock-field">
                  <div className="ingredients-food-stock-field-head">
                    <label htmlFor="ingredients-food-stock-deduct-qty">
                      {isDispose ? '丢弃数量' : '扣减数量'}
                    </label>
                    {maxQuantity != null && maxQuantity > 0 ? (
                      <button
                        type="button"
                        className="ingredients-food-stock-fill-all"
                        disabled={mealBusy}
                        onClick={() =>
                          props.setFoodStockDeductDialog({
                            ...deductDialog,
                            stockQuantity: String(maxQuantity),
                            error: null,
                          })
                        }
                      >
                        填入全部（{maxQuantity} {unitLabel}）
                      </button>
                    ) : null}
                  </div>
                  <QuantityStepper
                    inputId="ingredients-food-stock-deduct-qty"
                    ariaLabel={isDispose ? '丢弃数量' : '扣减数量'}
                    value={deductDialog.stockQuantity}
                    unit={unitLabel}
                    disabled={mealBusy}
                    onChange={(value) =>
                      props.setFoodStockDeductDialog({ ...deductDialog, stockQuantity: value, error: null })
                    }
                  />
                </div>

                {isDispose ? (
                  <div className="ingredients-food-stock-dispose-extras">
                    <div className="ingredients-food-stock-field">
                      <span>损耗原因</span>
                      <OptionChipGroup
                        ariaLabel="成品损耗原因"
                        value={disposeReason}
                        className="ingredients-food-stock-reason-group"
                        options={FOOD_DISPOSE_REASONS.map((reason) => ({ value: reason, label: reason }))}
                        onChange={(reason) =>
                          props.setFoodStockDeductDialog({ ...deductDialog, disposeReason: reason, error: null })
                        }
                      />
                    </div>
                  </div>
                ) : null}

                {deductDialog.error ? (
                  <p className="form-error ingredients-food-stock-error" role="alert">
                    {deductDialog.error}
                  </p>
                ) : null}
              </form>
            </WorkspaceModal>
          </WorkspaceOverlayFrame>
        );
      })()}

      {props.foodStockAdjustDialog && (() => {
        const adjustDialog = props.foodStockAdjustDialog;
        const unitLabel = adjustDialog.unit || adjustDialog.item.unit || '份';
        return (
          <WorkspaceOverlayFrame
            rootClassName="ingredient-workspace-overlay-root ingredients-food-stock-overlay-root"
            busy={adjustBusy}
            closeOnBackdrop={!adjustBusy}
            onClose={() => {
              if (!adjustBusy) props.setFoodStockAdjustDialog(null);
            }}
          >
            <WorkspaceModal
              eyebrow="成品库存"
              title="补充库存"
              description="补充数量、到期与来源；存放位置统一在食物信息中维护。"
              size="medium"
              className="ingredients-food-stock-modal ingredients-food-stock-restock-modal ui-operation-loading-host"
              closeLabel="关闭"
              busy={adjustBusy}
              onClose={() => {
                if (!adjustBusy) props.setFoodStockAdjustDialog(null);
              }}
              footerActions={
                <FormActions
                  primaryLabel="确认补充"
                  primaryType="submit"
                  primaryForm="ingredients-food-stock-adjust-form"
                  isSubmitting={adjustBusy}
                  submittingLabel="正在补充…"
                  secondaryLabel="取消"
                  onSecondary={() => props.setFoodStockAdjustDialog(null)}
                />
              }
            >
              <OperationLoadingOverlay
                active={adjustBusy}
                title="正在补充成品库存"
                description="请稍候，马上为你记录本次补货批次。"
              />
              <form
                id="ingredients-food-stock-adjust-form"
                className="ingredients-food-stock-form ingredients-food-stock-restock-form"
                onSubmit={props.submitFoodStockAdjustDialog}
              >
                <ItemHero
                  item={adjustDialog.item}
                  badgePrefix="当前"
                  className="ingredients-food-stock-restock-hero"
                />

                <div className="ingredients-food-stock-restock-stack">
                  <section className="ingredients-food-stock-restock-section">
                    <div className="ingredients-food-stock-restock-section-head">
                      <strong>补充数量</strong>
                      <span>点下方常用量可快速填入</span>
                    </div>
                    <div className="ingredients-food-stock-restock-unit-row">
                      <label className="ingredients-food-stock-field">
                        <span>数量</span>
                        <input
                          className="text-input"
                          type="number"
                          inputMode="decimal"
                          min="0.1"
                          step="0.1"
                          value={adjustDialog.quantity}
                          disabled={adjustBusy}
                          onChange={(event) =>
                            props.setFoodStockAdjustDialog({
                              ...adjustDialog,
                              quantity: event.target.value,
                              error: null,
                            })
                          }
                        />
                      </label>
                      <label className="ingredients-food-stock-field">
                        <span>单位</span>
                        <input
                          className="text-input"
                          value={adjustDialog.unit}
                          disabled={adjustBusy}
                          onChange={(event) =>
                            props.setFoodStockAdjustDialog({
                              ...adjustDialog,
                              unit: event.target.value,
                              error: null,
                            })
                          }
                        />
                      </label>
                    </div>
                    <div
                      className="ingredients-food-stock-restock-presets ingredients-food-stock-quantity-presets"
                      aria-label="常用补充数量"
                    >
                      {QUANTITY_PRESETS.map((quantity) => (
                        <button
                          key={quantity}
                          type="button"
                          className={adjustDialog.quantity === quantity ? 'active' : ''}
                          disabled={adjustBusy}
                          onClick={() => props.setFoodStockRestockQuantity(quantity)}
                        >
                          +{quantity} {unitLabel}
                        </button>
                      ))}
                    </div>
                  </section>

                  <section className="ingredients-food-stock-restock-section">
                    <div className="ingredients-food-stock-restock-section-head">
                      <strong>到期信息</strong>
                      <span>不确定可先留空</span>
                    </div>
                    <div className="ingredients-food-stock-field">
                      <DatePickerField
                        ariaLabel="到期日"
                        allowClear
                        placeholder="不设置到期日"
                        value={adjustDialog.expiryDate}
                        disabled={adjustBusy}
                        onChange={(expiryDate) =>
                          props.setFoodStockAdjustDialog({ ...adjustDialog, expiryDate, error: null })
                        }
                      />
                    </div>
                    <div
                      className="ingredients-food-stock-restock-presets ingredients-food-stock-expiry-presets"
                      aria-label="常用到期时间"
                    >
                      <button
                        type="button"
                        className={adjustDialog.expiryDate ? '' : 'active'}
                        disabled={adjustBusy}
                        onClick={() => props.setFoodStockRestockExpiryDays(null)}
                      >
                        不设置到期日
                      </button>
                      {EXPIRY_PRESETS.map((preset) => {
                        const presetDate = addDateKeyDays(props.todayDate, preset.value);
                        return (
                          <button
                            key={preset.value}
                            type="button"
                            className={adjustDialog.expiryDate === presetDate ? 'active' : ''}
                            disabled={adjustBusy}
                            onClick={() => props.setFoodStockRestockExpiryDays(preset.value)}
                          >
                            {preset.label}
                            <span>{formatDate(presetDate)}</span>
                          </button>
                        );
                      })}
                    </div>
                    <p className="ingredients-food-stock-restock-helper">
                      包装无明确日期可先留空，后续可在食物信息或下次补货时补填。
                    </p>
                  </section>

                  <section className="ingredients-food-stock-restock-section">
                    <div className="ingredients-food-stock-restock-section-head">
                      <strong>购买来源</strong>
                      <span>选填 · 方便下次复购</span>
                    </div>
                    <label className="ingredients-food-stock-field">
                      <input
                        className="text-input"
                        aria-label="购买来源"
                        placeholder="例如：楼下超市、京东、盒马"
                        value={adjustDialog.purchaseSource}
                        disabled={adjustBusy}
                        onChange={(event) =>
                          props.setFoodStockAdjustDialog({
                            ...adjustDialog,
                            purchaseSource: event.target.value,
                            error: null,
                          })
                        }
                      />
                    </label>
                    <div
                      className="ingredients-food-stock-restock-presets ingredients-food-stock-source-presets"
                      aria-label="常用购买来源"
                    >
                      {SOURCE_PRESETS.map((source) => (
                        <button
                          key={source}
                          type="button"
                          className={adjustDialog.purchaseSource === source ? 'active' : ''}
                          disabled={adjustBusy}
                          onClick={() => props.setFoodStockRestockSource(source)}
                        >
                          {source}
                        </button>
                      ))}
                    </div>
                  </section>
                </div>

                {adjustDialog.error ? (
                  <p className="form-error ingredients-food-stock-error" role="alert">
                    {adjustDialog.error}
                  </p>
                ) : null}
              </form>
            </WorkspaceModal>
          </WorkspaceOverlayFrame>
        );
      })()}
    </>
  );
}
