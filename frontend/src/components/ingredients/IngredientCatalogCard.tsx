import { useRef } from 'react';
import type { IngredientSummaryViewModel } from './workspaceModel';
import { buildCatalogCardStatus, getIngredientAlertTone, countDisposableExpiredInventoryItems } from './workspaceModel';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import { businessDateKey } from '../../lib/date';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { ActionButton, Badge } from '../ui-kit';
import { tracksIngredientQuantity } from '../../lib/ingredientTracking';
import { IngredientQuickDetailPopover } from './IngredientQuickDetailPopover';

type IngredientCatalogCardProps = {
  summary: IngredientSummaryViewModel;
  expanded: boolean;
  onToggle: () => void;
  onRestock: () => void;
  onConsume: () => void;
  onAddShopping: () => void;
  onHandleAlert: () => void;
  onDetail: () => void;
};

export function IngredientCatalogCard(props: IngredientCatalogCardProps) {
  const { summary, expanded } = props;
  const isArchived = Boolean(summary.ingredient.archived_at);
  const cardRef = useRef<HTMLElement | null>(null);
  const moreTriggerRef = useRef<HTMLSpanElement | null>(null);
  const hasCustomImage = Boolean(summary.ingredient.image?.url);
  const imageUrl = resolveMediaUrl(summary.ingredient.image, 'card');
  const alertTone = getIngredientAlertTone(summary);
  const status = buildCatalogCardStatus(summary);
  const tracksQuantity = tracksIngredientQuantity(summary.ingredient);
  const canConsume = tracksQuantity && summary.availableInventoryItems.length > 0;
  const expiredBatchCount = countDisposableExpiredInventoryItems(summary, businessDateKey());
  const canDestroyExpired = expiredBatchCount > 0;
  const cornerBadgeLabel = canDestroyExpired
    ? `${expiredBatchCount} 批已过期`
    : summary.alerts.length > 0
      ? `${summary.alerts.length} 条提醒`
      : null;
  const statusKicker = !tracksQuantity ? '库存状态 · 仅记有无' : '可用库存';
  const compactStockValue = status.stockLine.replace(/^(库存状态|库存)\s+/, '');
  const metaLine = [
    summary.ingredient.category || '未分类',
    summary.primaryStorage || summary.ingredient.default_storage || '常温',
  ].join(' · ');
  const cardClassName = [
    'ingredient-card ingredient-card-interactive ingredient-visual-card ingredient-visual-card-catalog ingredient-work-card',
    expanded ? 'is-popover-open' : '',
    summary.alerts.length > 0 ? `ingredient-work-card-has-${alertTone}` : '',
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <article ref={cardRef} className={cardClassName}>
      <div className="ingredient-work-card-primary">
        <div className="ingredient-work-card-toggle">
          <button
            type="button"
            className="ingredient-visual-media ingredient-visual-media-button"
            onClick={props.onDetail}
            aria-label={`查看 ${summary.ingredient.name} 详情`}
          >
            <div
              className={
                hasCustomImage
                  ? 'ingredient-visual-canvas'
                  : 'ingredient-visual-canvas ingredient-visual-canvas-placeholder'
              }
            >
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
            <span className="ingredient-visual-entry-hint" aria-hidden="true">
              <span>↗</span>
            </span>
            {cornerBadgeLabel && (
              <span className={`ingredient-visual-corner ingredient-visual-corner-${alertTone}`}>
                {cornerBadgeLabel}
              </span>
            )}
          </button>
          <div className="ingredient-visual-body">
            <div className="ingredient-visual-title-row">
              <h3>{summary.ingredient.name}</h3>
              {isArchived ? (
                <Badge>已归档</Badge>
              ) : (
                <span ref={moreTriggerRef} className="ingredient-work-card-more-anchor">
                  <ActionButton
                    tone="tertiary"
                    size="compact"
                    type="button"
                    className="ingredient-work-card-more-icon"
                    onClick={props.onToggle}
                    aria-expanded={expanded}
                    aria-label={`${expanded ? '关闭' : '查看'} ${summary.ingredient.name} 快捷操作`}
                  >
                    <span aria-hidden="true">•••</span>
                  </ActionButton>
                </span>
              )}
            </div>
            <p className="ingredient-visual-meta" title={metaLine}>
              {metaLine}
            </p>
            <div className={`ingredient-catalog-status tone-${status.tone}`}>
              <span className="ingredient-catalog-status-kicker">{statusKicker}</span>
              <strong className="ingredient-catalog-status-value">{compactStockValue}</strong>
              <p className="ingredient-catalog-status-hint">{status.hint}</p>
            </div>
          </div>
        </div>

        <div className="ingredient-work-card-actions">
          {isArchived ? (
            <ActionButton
              tone="secondary"
              size="compact"
              type="button"
              className="ingredient-work-card-action-button ingredient-work-card-action-button-secondary"
              onClick={props.onDetail}
            >
              查看详情 / 恢复
            </ActionButton>
          ) : canDestroyExpired ? (
            <>
              <ActionButton
                tone="danger-soft"
                size="compact"
                type="button"
                className="ingredient-work-card-action-button ingredient-work-card-action-button-primary"
                onClick={props.onHandleAlert}
              >
                处理过期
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
          ) : canConsume ? (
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
                tone="soft"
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

      {expanded && (
        <IngredientQuickDetailPopover
          summary={summary}
          anchorElement={moreTriggerRef.current ?? cardRef.current}
          onClose={props.onToggle}
          onRestock={props.onRestock}
          onConsume={props.onConsume}
          onAddShopping={props.onAddShopping}
          onHandleAlert={props.onHandleAlert}
          onDetail={props.onDetail}
        />
      )}
    </article>
  );
}
