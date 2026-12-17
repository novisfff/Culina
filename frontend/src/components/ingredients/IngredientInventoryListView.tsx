import type { InventoryOverviewItem } from '../../api/types';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import { businessDateKey } from '../../lib/date';
import { tracksIngredientQuantity } from '../../lib/ingredientTracking';
import { formatDate } from '../../lib/ui';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { ActionButton } from '../ui-kit';
import { buildCompactInventorySlot } from './IngredientInventoryCard';
import { isPendingInventoryOverviewItem } from './inventoryOverviewModel';
import {
  buildInventoryCardPresentation,
  buildInventoryCardStatus,
  countDisposableExpiredInventoryItems,
  type IngredientSummaryViewModel,
} from './workspaceModel';

export type DesktopInventoryListEntry =
  | { key: string; type: 'ingredient'; summary: IngredientSummaryViewModel }
  | { key: string; type: 'food'; item: InventoryOverviewItem };

export type IngredientInventoryListViewProps = {
  entries: DesktopInventoryListEntry[];
  onRestockIngredient: (ingredientId: string) => void;
  onConsumeIngredient: (ingredientId: string) => void;
  onAddShoppingIngredient: (summary: IngredientSummaryViewModel) => void;
  onOpenDetailIngredient: (summary: IngredientSummaryViewModel) => void;
  onDestroyExpiredIngredient: (ingredientId: string) => void;
  onRecordFoodMeal: (foodId: string, item: InventoryOverviewItem) => void;
  onEditFoodStock: (foodId: string, item: InventoryOverviewItem) => void;
  onAddFoodShopping: (foodId: string) => void;
};

function storageToneClass(storage: string) {
  if (storage === '冷冻') return 'is-frozen';
  if (storage === '常温') return 'is-room';
  return 'is-fridge';
}

export function IngredientInventoryListView(props: IngredientInventoryListViewProps) {
  const referenceDate = businessDateKey();

  return (
    <div className="ingredients-inventory-list" role="table" aria-label="家庭库存清单">
      <div className="ingredients-inventory-list-head" role="row">
        <span role="columnheader">食材 / 成品</span>
        <span role="columnheader">位置</span>
        <span role="columnheader">可用库存</span>
        <span role="columnheader">保质期 / 状态</span>
        <span className="ingredients-inventory-list-col-confirm" role="columnheader">确认状态</span>
        <span className="ingredients-inventory-list-col-actions" role="columnheader">快捷操作</span>
      </div>

      <div className="ingredients-inventory-list-body" role="rowgroup">
        {props.entries.map((entry) => {
          if (entry.type === 'food') {
            const { item } = entry;
            const isPending = isPendingInventoryOverviewItem(item);
            const storageLocation = item.storage_location || '常温';
            const imageUrl = resolveMediaUrl(item.image, 'thumb');
            const expiryLabel = isPending
              ? '需要补充库存'
              : item.days_until_expiry == null
                ? '未设保质期'
                : item.days_until_expiry < 0
                  ? `已过期 ${Math.abs(item.days_until_expiry)} 天`
                  : item.days_until_expiry === 0
                    ? '今天到期'
                    : `${item.days_until_expiry} 天后到期`;
            const badgeTone =
              item.tone === 'danger'
                ? 'danger'
                : item.tone === 'warning'
                  ? 'warning'
                  : isPending
                    ? 'neutral'
                    : 'success';
            const subLine = isPending
              ? '成品速食 · 待补录'
              : item.purchase_source
                ? `成品 · ${item.purchase_source}`
                : '成品速食';

            return (
              <div
                key={entry.key}
                className={`ingredients-inventory-list-row tone-${item.tone} is-food`}
                role="row"
              >
                <div className="ingredients-inventory-list-identity" role="cell">
                  <button
                    type="button"
                    className="ingredients-inventory-list-thumb"
                    onClick={() => props.onEditFoodStock(item.source_id, item)}
                    aria-label={`编辑 ${item.title} 库存信息`}
                  >
                    <MediaWithPlaceholder
                      className="ingredient-visual-cover-frame"
                      imageClassName="ingredient-visual-cover"
                      src={imageUrl}
                      srcSet={buildMediaSrcSet(item.image)}
                      sizes="44px"
                      alt={item.title}
                      category={item.category}
                      showLabel={false}
                    />
                  </button>
                  <div className="ingredients-inventory-list-name-wrap">
                    <div className="ingredients-inventory-list-name-line">
                      <button
                        type="button"
                        className="ingredients-inventory-list-name-btn"
                        onClick={() => props.onEditFoodStock(item.source_id, item)}
                      >
                        {item.title}
                      </button>
                      <span className="ingredients-unified-inventory-source-badge">成品速食</span>
                    </div>
                    <span className="ingredients-inventory-list-cat">{item.category || '未分类'}</span>
                  </div>
                </div>

                <div role="cell">
                  <span className={`ingredients-inventory-list-storage ${storageToneClass(storageLocation)}`}>
                    {storageLocation}
                  </span>
                </div>

                <div className="ingredients-inventory-list-stock" role="cell">
                  <strong className={isPending ? 'is-empty' : undefined}>
                    {isPending ? '暂无库存' : item.quantity_label}
                  </strong>
                  <small title={subLine}>{subLine}</small>
                </div>

                <div role="cell">
                  <span className={`inventory-ingredient-card-expiry-badge tone-${badgeTone}`}>
                    {expiryLabel}
                  </span>
                </div>

                <div className="ingredients-inventory-list-col-confirm" role="cell">
                  <span className="inventory-maintenance-chip is-confirmation is-neutral">成品库存</span>
                </div>

                <div className="ingredients-inventory-list-actions" role="cell">
                  {!isPending ? (
                    <ActionButton
                      tone={item.tone === 'danger' || item.tone === 'warning' ? 'warning-soft' : 'soft'}
                      size="compact"
                      type="button"
                      onClick={() => props.onRecordFoodMeal(item.source_id, item)}
                    >
                      扣减
                    </ActionButton>
                  ) : null}
                  <ActionButton
                    tone={isPending ? 'soft' : 'secondary'}
                    size="compact"
                    type="button"
                    onClick={() => props.onEditFoodStock(item.source_id, item)}
                  >
                    补充库存
                  </ActionButton>
                  {isPending ? (
                    <ActionButton
                      tone="secondary"
                      size="compact"
                      type="button"
                      onClick={() => props.onAddFoodShopping(item.source_id)}
                    >
                      加入采购清单
                    </ActionButton>
                  ) : null}
                </div>
              </div>
            );
          }

          const { summary } = entry;
          const status = buildInventoryCardStatus(summary);
          const presentation = buildInventoryCardPresentation(summary, referenceDate);
          const slot = buildCompactInventorySlot(summary, referenceDate);
          const canDestroyExpired = countDisposableExpiredInventoryItems(summary, referenceDate) > 0;
          const tracksQuantity = tracksIngredientQuantity(summary.ingredient);
          const storageLocation = summary.primaryStorage || summary.ingredient.default_storage || '常温';
          const imageUrl = resolveMediaUrl(summary.ingredient.image, 'thumb');

          return (
            <div
              key={entry.key}
              className={`ingredients-inventory-list-row tone-${status.tone}`}
              role="row"
            >
              <div className="ingredients-inventory-list-identity" role="cell">
                <button
                  type="button"
                  className="ingredients-inventory-list-thumb"
                  onClick={() => props.onOpenDetailIngredient(summary)}
                  aria-label={`查看 ${summary.ingredient.name} 详情`}
                >
                  <MediaWithPlaceholder
                    className="ingredient-visual-cover-frame"
                    imageClassName="ingredient-visual-cover"
                    src={imageUrl}
                    srcSet={buildMediaSrcSet(summary.ingredient.image)}
                    sizes="44px"
                    alt={summary.ingredient.name}
                    category={summary.ingredient.category}
                    showLabel={false}
                  />
                </button>
                <div className="ingredients-inventory-list-name-wrap">
                  <div className="ingredients-inventory-list-name-line">
                    <button
                      type="button"
                      className="ingredients-inventory-list-name-btn"
                      onClick={() => props.onOpenDetailIngredient(summary)}
                    >
                      {summary.ingredient.name}
                    </button>
                  </div>
                  <span className="ingredients-inventory-list-cat">{summary.ingredient.category || '未分类'}</span>
                </div>
              </div>

              <div role="cell">
                <span className={`ingredients-inventory-list-storage ${storageToneClass(storageLocation)}`}>
                  {storageLocation}
                </span>
              </div>

              <div className="ingredients-inventory-list-stock" role="cell">
                <strong className={`inventory-ingredient-card-slot-value tone-${slot.valueTone}`}>
                  {slot.value}
                </strong>
                <small title={slot.sub}>{slot.sub}</small>
              </div>

              <div role="cell">
                <span
                  className={`inventory-ingredient-card-expiry-badge tone-${slot.badgeTone}`}
                  title={presentation.expiryDateLabel ? `最早 ${presentation.expiryDateLabel} 到期` : slot.badgeLabel}
                >
                  {slot.badgeLabel}
                </span>
              </div>

              <div className="ingredients-inventory-list-col-confirm" role="cell">
                <span
                  className={`inventory-maintenance-chip is-confirmation is-${presentation.confirmationTone}`}
                  title={presentation.lastConfirmedAt ? `上次确认 ${formatDate(presentation.lastConfirmedAt.slice(0, 10))}` : '未确认库存'}
                >
                  {presentation.confirmationLabel}
                </span>
              </div>

              <div className="ingredients-inventory-list-actions" role="cell">
                {canDestroyExpired ? (
                  <>
                    <ActionButton
                      tone="danger-soft"
                      size="compact"
                      type="button"
                      onClick={() => props.onDestroyExpiredIngredient(summary.ingredient.id)}
                    >
                      查看提醒
                    </ActionButton>
                    <ActionButton
                      tone="secondary"
                      size="compact"
                      type="button"
                      onClick={() => props.onOpenDetailIngredient(summary)}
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
                      onClick={() => props.onConsumeIngredient(summary.ingredient.id)}
                    >
                      记录用量
                    </ActionButton>
                    <ActionButton
                      tone="secondary"
                      size="compact"
                      type="button"
                      onClick={() => props.onRestockIngredient(summary.ingredient.id)}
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
                      onClick={() => props.onOpenDetailIngredient(summary)}
                    >
                      查看详情
                    </ActionButton>
                    <ActionButton
                      tone="secondary"
                      size="compact"
                      type="button"
                      onClick={() => props.onRestockIngredient(summary.ingredient.id)}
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
                      onClick={() => props.onRestockIngredient(summary.ingredient.id)}
                    >
                      {summary.inventoryItems.length > 0 ? '补货' : '加入库存'}
                    </ActionButton>
                    <ActionButton
                      tone="secondary"
                      size="compact"
                      type="button"
                      onClick={() => props.onAddShoppingIngredient(summary)}
                    >
                      加入采购清单
                    </ActionButton>
                  </>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
