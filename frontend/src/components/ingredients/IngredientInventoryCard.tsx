import type { IngredientSummaryViewModel } from './workspaceModel';
import {
  buildInventoryCardPresentation,
  buildInventoryCardStatus,
  countDisposableExpiredInventoryItems,
  getIngredientAlertTone,
} from './workspaceModel';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import { businessDateKey } from '../../lib/date';
import { formatDate } from '../../lib/ui';
import { tracksIngredientQuantity } from '../../lib/ingredientTracking';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { ActionButton } from '../ui-kit';

export type IngredientInventoryCardProps = {
  summary: IngredientSummaryViewModel;
  onRestock: () => void;
  onConsume: () => void;
  onAddShopping: () => void;
  onDetail: () => void;
  onDestroyExpired: () => void;
};

export function buildCompactInventorySlot(summary: IngredientSummaryViewModel, referenceDate: string) {
  const status = buildInventoryCardStatus(summary);
  const presentation = buildInventoryCardPresentation(summary, referenceDate);
  const tracksQuantity = tracksIngredientQuantity(summary.ingredient);
  const isStocked = summary.quantitySummaries.length > 0;
  const expiredBatches = countDisposableExpiredInventoryItems(summary, referenceDate);
  const defaultUnit = summary.ingredient.default_unit || '个';
  const primaryStorage = summary.primaryStorage || summary.ingredient.default_storage || '常温';

  if (!tracksQuantity) {
    const level = summary.inventoryState?.availability_level;
    if (level === 'sufficient' || level === 'present_unknown') {
      return {
        value: '充足',
        valueTone: 'sufficient' as const,
        sub: '常备调料 · 只记有无',
        badgeLabel: presentation.hasExpiryInfo && presentation.expiryLabel ? presentation.expiryLabel : '家里够用',
        badgeTone: (presentation.expiryTone ?? 'success') as 'danger' | 'warning' | 'success' | 'neutral',
        slotTone: status.tone,
      };
    }
    if (level === 'low') {
      return {
        value: '少量',
        valueTone: 'low' as const,
        sub: '常备调料 · 建议补货',
        badgeLabel: '剩余不多',
        badgeTone: 'warning' as const,
        slotTone: 'warning' as const,
      };
    }
    if (level === 'absent') {
      return {
        value: '已用完',
        valueTone: 'absent' as const,
        sub: '常备调料 · 家里没有',
        badgeLabel: '待补货',
        badgeTone: 'danger' as const,
        slotTone: 'empty' as const,
      };
    }
    return {
      value: '未确认状态',
      valueTone: 'empty' as const,
      sub: '常备调料 · 只记有无',
      badgeLabel: `默认${primaryStorage}`,
      badgeTone: 'neutral' as const,
      slotTone: 'empty' as const,
    };
  }

  if (isStocked) {
    const batchCount = summary.inventoryItems.length;
    const subParts: string[] = [];
    if (expiredBatches > 0) {
      subParts.push(`${batchCount} 批（${expiredBatches} 批过期）`);
    } else if (batchCount > 0) {
      subParts.push(`${batchCount} 批`);
    }
    if (expiredBatches === 0) {
      if (presentation.hasExpiryInfo && presentation.expiryDateLabel) {
        subParts.push(`${presentation.expiryDateLabel} 到期`);
      } else if (summary.latestPurchaseDate) {
        subParts.push(`购于 ${formatDate(summary.latestPurchaseDate)}`);
      } else {
        subParts.push('未设保质期');
      }
    }

    const badgeLabel =
      presentation.hasExpiryInfo && presentation.expiryLabel
        ? presentation.expiryLabel
        : status.tone === 'warning'
          ? '库存偏低'
          : '库存正常';
    const badgeTone: 'danger' | 'warning' | 'success' | 'neutral' =
      presentation.hasExpiryInfo && presentation.expiryTone
        ? presentation.expiryTone
        : status.tone === 'warning'
          ? 'warning'
          : 'success';

    return {
      value: presentation.headline,
      valueTone: status.tone,
      sub: subParts.join(' · '),
      badgeLabel,
      badgeTone,
      slotTone: status.tone,
    };
  }

  if (summary.inventoryItems.length > 0 && expiredBatches > 0) {
    return {
      value: '无可用库存',
      valueTone: 'danger' as const,
      sub: `${expiredBatches} 批已过期待处理`,
      badgeLabel: presentation.expiryLabel || '已过期',
      badgeTone: 'danger' as const,
      slotTone: 'danger' as const,
    };
  }

  return {
    value: '暂无库存',
    valueTone: 'empty' as const,
    sub: `默认单位：${defaultUnit}`,
    badgeLabel: `默认${primaryStorage}`,
    badgeTone: 'neutral' as const,
    slotTone: 'empty' as const,
  };
}

export function IngredientInventoryCard(props: IngredientInventoryCardProps) {
  const { summary } = props;
  const referenceDate = businessDateKey();
  const status = buildInventoryCardStatus(summary);
  const presentation = buildInventoryCardPresentation(summary, referenceDate);
  const slot = buildCompactInventorySlot(summary, referenceDate);
  const canDestroyExpired = countDisposableExpiredInventoryItems(summary, referenceDate) > 0;
  const alertTone = summary.alerts.length > 0 ? getIngredientAlertTone(summary) : null;
  const imageUrl = resolveMediaUrl(summary.ingredient.image, 'card');
  const hasCustomImage = Boolean(summary.ingredient.image?.url);
  const tracksQuantity = tracksIngredientQuantity(summary.ingredient);
  const metaLine = [summary.ingredient.category || '未分类', summary.primaryStorage].join(' · ');
  const cornerLabel =
    alertTone && presentation.hasExpiryInfo && presentation.expiryLabel && presentation.expiryTone !== 'neutral'
      ? presentation.expiryLabel
      : alertTone
        ? `${summary.alerts.length} 条提醒`
        : null;
  const cardClassName = [
    'ingredient-card ingredient-card-interactive ingredient-visual-card ingredient-visual-card-summary ingredient-visual-card-inventory ingredient-work-card inventory-ingredient-card',
    `tone-${status.tone}`,
    alertTone ? `ingredient-work-card-has-${alertTone}` : '',
  ].filter(Boolean).join(' ');

  return (
    <article className={cardClassName}>
      <div className="ingredient-work-card-primary">
        <div className="ingredient-work-card-toggle">
          <button
            type="button"
            className="ingredient-visual-media ingredient-visual-media-button inventory-ingredient-card-media"
            onClick={props.onDetail}
            aria-label={`查看 ${summary.ingredient.name} 详情`}
          >
            <div className={hasCustomImage ? 'ingredient-visual-canvas' : 'ingredient-visual-canvas ingredient-visual-canvas-placeholder'}>
              <MediaWithPlaceholder
                className="ingredient-visual-cover-frame"
                imageClassName="ingredient-visual-cover"
                src={imageUrl}
                srcSet={buildMediaSrcSet(summary.ingredient.image)}
                sizes={buildMediaSizes('card')}
                alt={summary.ingredient.name}
                category={summary.ingredient.category}
              />
            </div>
            <span className="ingredient-visual-entry-hint" aria-hidden="true"><span>↗</span></span>
            {alertTone && cornerLabel ? (
              <span className={`ingredient-visual-corner ingredient-visual-corner-${alertTone}`}>{cornerLabel}</span>
            ) : null}
          </button>

          <div className="ingredient-visual-body inventory-ingredient-card-body">
            <div className="inventory-ingredient-card-head-block">
              <div className="ingredient-visual-title-row inventory-ingredient-card-title-row">
                <h3 title={summary.ingredient.name}>
                  <button
                    type="button"
                    className="inventory-ingredient-card-title-btn"
                    onClick={props.onDetail}
                  >
                    {summary.ingredient.name}
                  </button>
                </h3>
                <span
                  className={`inventory-maintenance-chip is-confirmation is-${presentation.confirmationTone}`}
                  title={presentation.lastConfirmedAt ? `上次确认 ${formatDate(presentation.lastConfirmedAt.slice(0, 10))}` : '未确认库存'}
                >
                  {presentation.confirmationLabel}
                </span>
              </div>
              <p className="ingredient-visual-meta" title={metaLine}>{metaLine}</p>
            </div>

            <div className={`inventory-ingredient-card-stockline is-slot-${slot.slotTone}`}>
              <div className="inventory-ingredient-card-slot-main">
                <strong className={`inventory-ingredient-card-slot-value tone-${slot.valueTone}`}>{slot.value}</strong>
                <span className="inventory-ingredient-card-slot-sub" title={slot.sub}>{slot.sub}</span>
              </div>
              <span
                className={`inventory-ingredient-card-expiry-badge tone-${slot.badgeTone}`}
                title={presentation.expiryDateLabel ? `最早 ${presentation.expiryDateLabel} 到期` : slot.badgeLabel}
              >
                {slot.badgeLabel}
              </span>
            </div>
          </div>
        </div>

        <div className="ingredient-work-card-actions inventory-ingredient-card-actions">
          {canDestroyExpired ? (
            <>
              <ActionButton
                tone="danger-soft"
                size="compact"
                type="button"
                className="ingredient-work-card-action-button ingredient-work-card-action-button-primary"
                onClick={props.onDestroyExpired}
                title="查看并确认处理已过期库存"
              >
                查看提醒
              </ActionButton>
              <ActionButton
                tone="secondary"
                size="compact"
                type="button"
                className="ingredient-work-card-action-button ingredient-work-card-action-button-secondary"
                onClick={props.onDetail}
              >
                查看详情
              </ActionButton>
            </>
          ) : tracksQuantity && summary.quantitySummaries.length > 0 ? (
            <>
              <ActionButton
                tone={status.tone === 'warning' ? 'warning-soft' : 'soft'}
                size="compact"
                type="button"
                className="ingredient-work-card-action-button ingredient-work-card-action-button-primary"
                onClick={props.onConsume}
              >
                记录用量
              </ActionButton>
              <ActionButton
                tone="secondary"
                size="compact"
                type="button"
                className="ingredient-work-card-action-button ingredient-work-card-action-button-secondary"
                onClick={props.onRestock}
              >
                补货
              </ActionButton>
            </>
          ) : !tracksQuantity && summary.inventoryItems.length > 0 ? (
            <>
              <ActionButton
                tone={status.tone === 'warning' ? 'warning-soft' : 'soft'}
                size="compact"
                type="button"
                className="ingredient-work-card-action-button ingredient-work-card-action-button-primary"
                onClick={props.onDetail}
              >
                查看详情
              </ActionButton>
              <ActionButton
                tone="secondary"
                size="compact"
                type="button"
                className="ingredient-work-card-action-button ingredient-work-card-action-button-secondary"
                onClick={props.onRestock}
              >
                补充库存
              </ActionButton>
            </>
          ) : (
            <>
              <ActionButton
                tone={status.tone === 'warning' ? 'warning-soft' : 'soft'}
                size="compact"
                type="button"
                className="ingredient-work-card-action-button ingredient-work-card-action-button-primary"
                onClick={props.onRestock}
              >
                {summary.inventoryItems.length > 0 ? '补货' : '加入库存'}
              </ActionButton>
              <ActionButton
                tone="secondary"
                size="compact"
                type="button"
                className="ingredient-work-card-action-button ingredient-work-card-action-button-secondary"
                onClick={props.onAddShopping}
              >
                加入采购清单
              </ActionButton>
            </>
          )}
        </div>
      </div>
    </article>
  );
}
