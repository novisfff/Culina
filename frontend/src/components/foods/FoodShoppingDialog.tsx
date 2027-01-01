import { useState, type FormEvent } from 'react';
import type { Food, ShoppingListItem } from '../../api/types/food';
import { resolveMediaUrl } from '../../lib/assets';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { FormActions, OperationLoadingOverlay, WorkspaceModal, WorkspaceOverlayFrame } from '../ui-kit';
import { resolveTouchStep } from '../ingredients/ingredientWorkspaceForms';
import { formatFoodStockQuantity } from './FoodWorkspaceHelpers';
import type { FoodShoppingDraft } from './FoodShoppingModel';

type FoodShoppingDialogProps = {
  food: Food;
  draft: FoodShoppingDraft;
  existingItem: ShoppingListItem | null;
  onDraftChange: (draft: FoodShoppingDraft) => void;
  onSubmit: () => void;
  onClose: () => void;
  busy?: boolean;
  errorMessage?: string | null;
};

const WEIGHT_VOLUME_UNITS = new Set(['g', 'ml', '克', '毫升']);
const COUNT_QUANTITY_PRESETS = [1, 2, 3, 5] as const;
const WEIGHT_QUANTITY_PRESETS = [100, 200, 500, 1000] as const;
const COMMON_FOOD_UNITS = ['份', '袋', '盒', '瓶', '包'] as const;

function adjustQuantity(value: string, unit: string, direction: -1 | 1) {
  const step = resolveTouchStep(unit || '份');
  const current = Number(value);
  const next = Math.max(step, (Number.isFinite(current) ? current : step) + direction * step);
  return String(Number(next.toFixed(3)));
}

export function FoodShoppingDialog(props: FoodShoppingDialogProps) {
  const [detailsExpanded, setDetailsExpanded] = useState(false);
  const formId = 'food-shopping-dialog-form';
  const preview = resolveMediaUrl(props.food.images?.[0], 'thumb');
  const unitDisplay = props.draft.unit.trim() || '份';
  const stockQuantity = Number(props.food.stock_quantity ?? 0);
  const hasStock = Number.isFinite(stockQuantity) && stockQuantity > 0;
  const formattedStock = formatFoodStockQuantity(props.food);
  const step = resolveTouchStep(unitDisplay);
  const numericQuantity = Number(props.draft.quantity);
  const isAtMinQuantity = Number.isFinite(numericQuantity) && numericQuantity <= step;
  const quantityPresets = WEIGHT_VOLUME_UNITS.has(unitDisplay.toLowerCase())
    ? WEIGHT_QUANTITY_PRESETS
    : COUNT_QUANTITY_PRESETS;
  const trimmedReason = props.draft.reason.trim();

  const closeIfAllowed = () => {
    if (!props.busy) props.onClose();
  };
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    props.onSubmit();
  };

  return (
    <WorkspaceOverlayFrame
      rootClassName="food-shopping-overlay-root"
      closeOnBackdrop={!props.busy}
      busy={props.busy}
      onClose={closeIfAllowed}
    >
      <WorkspaceModal
        eyebrow="成品采购"
        title="确认采购"
        description={
          props.existingItem
            ? '正在编辑已有待买内容，数量表示确认后的最终总量。'
            : '确认数量后加入家庭采购清单。'
        }
        size="small"
        closeLabel="关闭"
        closeAriaLabel="关闭采购确认"
        className="food-shopping-modal ui-operation-loading-host"
        busy={props.busy}
        onClose={closeIfAllowed}
        footerActions={
          <FormActions
            primaryLabel={props.existingItem ? '确认更新' : '确认加入采购清单'}
            primaryType="submit"
            primaryForm={formId}
            isSubmitting={Boolean(props.busy)}
            submittingLabel="正在保存…"
            secondaryLabel="取消"
            onSecondary={closeIfAllowed}
          />
        }
      >
        <OperationLoadingOverlay
          active={Boolean(props.busy)}
          title={props.existingItem ? '正在更新待买项' : '正在加入采购清单'}
          description="请稍候，马上为你同步家庭待买清单。"
        />

        <form id={formId} className="food-shopping-form" onSubmit={submit}>
          {props.existingItem ? (
            <div className="food-shopping-existing-banner" role="note">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <circle cx="12" cy="12" r="9" />
                <path d="M12 8v4" />
                <path d="M12 16h.01" />
              </svg>
              <span>
                已在待买清单中（原计划 {props.existingItem.quantity} {props.existingItem.unit}），提交后更新为当前总量
              </span>
            </div>
          ) : null}

          <section className="food-shopping-hero">
            <div className="food-shopping-item-media">
              <MediaWithPlaceholder
                src={preview}
                alt={props.food.name}
                category={props.food.category}
              />
            </div>
            <div className="food-shopping-item-copy">
              <strong>{props.food.name}</strong>
              <span>成品速食 · 当前库存 {formattedStock}</span>
            </div>
            <span className={hasStock ? 'food-shopping-stock-badge' : 'food-shopping-stock-badge is-empty'}>
              {hasStock ? `在库 ${formattedStock}` : '暂无库存'}
            </span>
          </section>

          <section className="food-shopping-qty-block">
            <div className="food-shopping-qty-head">
              <label className="food-shopping-field-label" htmlFor="food-shopping-quantity-input">
                待买数量
              </label>
              <div className="food-shopping-quick-chips" role="group" aria-label="快捷数量">
                {quantityPresets.map((preset) => (
                  <button
                    key={preset}
                    type="button"
                    className={
                      numericQuantity === preset
                        ? 'food-shopping-quick-chip is-active'
                        : 'food-shopping-quick-chip'
                    }
                    disabled={props.busy}
                    onClick={() => props.onDraftChange({ ...props.draft, quantity: String(preset) })}
                  >
                    {preset}
                  </button>
                ))}
              </div>
            </div>

            <div className="food-shopping-quantity" aria-label="待买数量">
              <button
                type="button"
                className="food-shopping-step-btn"
                aria-label="减少待买数量"
                disabled={Boolean(props.busy) || isAtMinQuantity}
                onClick={() =>
                  props.onDraftChange({
                    ...props.draft,
                    quantity: adjustQuantity(props.draft.quantity, props.draft.unit, -1),
                  })
                }
              >
                −
              </button>
              <div className="food-shopping-step-center">
                <input
                  id="food-shopping-quantity-input"
                  className="food-shopping-step-input"
                  name="food-shopping-quantity"
                  inputMode="decimal"
                  aria-label="待买数量"
                  value={props.draft.quantity}
                  disabled={props.busy}
                  onChange={(event) => props.onDraftChange({ ...props.draft, quantity: event.target.value })}
                />
                <span className="food-shopping-step-unit">{unitDisplay}</span>
              </div>
              <button
                type="button"
                className="food-shopping-step-btn"
                aria-label="增加待买数量"
                disabled={props.busy}
                onClick={() =>
                  props.onDraftChange({
                    ...props.draft,
                    quantity: adjustQuantity(props.draft.quantity, props.draft.unit, 1),
                  })
                }
              >
                ＋
              </button>
            </div>
          </section>

          <section className={detailsExpanded ? 'food-shopping-details-card is-open' : 'food-shopping-details-card'}>
            <button
              className="food-shopping-detail-toggle"
              type="button"
              aria-expanded={detailsExpanded}
              disabled={props.busy}
              onClick={() => setDetailsExpanded((current) => !current)}
            >
              <span className="food-shopping-detail-summary">
                <strong>单位：{unitDisplay}</strong>
                {trimmedReason ? ` · ${trimmedReason}` : ''}
              </span>
              <span className="food-shopping-detail-action">
                <span>{detailsExpanded ? '收起详情' : '展开详情'}</span>
                <svg
                  className="food-shopping-detail-chevron"
                  width="14"
                  height="14"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2.2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <path d="m6 9 6 6 6-6" />
                </svg>
              </span>
            </button>

            {detailsExpanded ? (
              <div className="food-shopping-item-details">
                <div className="food-shopping-detail-field">
                  <label htmlFor="food-shopping-unit-input">单位</label>
                  <input
                    id="food-shopping-unit-input"
                    className="text-input"
                    name="food-shopping-unit"
                    placeholder="例如 份、袋、盒"
                    value={props.draft.unit}
                    disabled={props.busy}
                    onChange={(event) => props.onDraftChange({ ...props.draft, unit: event.target.value })}
                  />
                  <div className="food-shopping-unit-presets" role="group" aria-label="常用单位">
                    {COMMON_FOOD_UNITS.map((unit) => (
                      <button
                        key={unit}
                        type="button"
                        className={
                          unitDisplay === unit
                            ? 'food-shopping-unit-chip is-active'
                            : 'food-shopping-unit-chip'
                        }
                        disabled={props.busy}
                        onClick={() => props.onDraftChange({ ...props.draft, unit })}
                      >
                        {unit}
                      </button>
                    ))}
                  </div>
                </div>
                <label className="food-shopping-detail-field">
                  <span>采购原因（选填）</span>
                  <input
                    className="text-input"
                    name="food-shopping-reason"
                    placeholder="例如：周末早餐常备、补充成品库存"
                    value={props.draft.reason}
                    disabled={props.busy}
                    onChange={(event) => props.onDraftChange({ ...props.draft, reason: event.target.value })}
                  />
                </label>
              </div>
            ) : null}
          </section>

          {props.errorMessage ? (
            <p className="food-shopping-error" role="alert">
              {props.errorMessage}
            </p>
          ) : null}
        </form>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
