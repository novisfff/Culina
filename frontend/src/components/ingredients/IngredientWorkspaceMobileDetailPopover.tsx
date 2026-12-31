import { useEffect, useState, type ComponentProps } from 'react';
import { isApiError } from '../../api/request';
import { tracksIngredientQuantity } from '../../lib/ingredientTracking';
import { ActionButton, WorkspaceDrawer, WorkspaceOverlayFrame } from '../ui-kit';
import { IngredientDetailView } from './IngredientDetailView';

type IngredientWorkspaceMobileDetailPopoverProps = {
  detailViewProps: ComponentProps<typeof IngredientDetailView>;
  onClose: () => void;
};

/** Mobile detail route overlay; desktop detail remains a dedicated page. */
export function IngredientWorkspaceMobileDetailPopover({
  detailViewProps,
  onClose,
}: IngredientWorkspaceMobileDetailPopoverProps) {
  const { selectedIngredient } = detailViewProps;
  const ingredient = selectedIngredient.ingredient;
  const [restoreError, setRestoreError] = useState<string | null>(null);
  const [isRestoring, setIsRestoring] = useState(false);

  useEffect(() => {
    setRestoreError(null);
    setIsRestoring(false);
  }, [ingredient.id]);

  const isArchived = Boolean(ingredient.archived_at);
  const isArchiveBusy = Boolean(detailViewProps.isArchivingIngredient || isRestoring);
  const tracksQuantity = tracksIngredientQuantity(ingredient);
  const isOutOfStock = selectedIngredient.availableInventoryItems.length === 0;
  const storageLabel = selectedIngredient.primaryStorage || ingredient.default_storage || '常温';
  const defaultUnit = ingredient.default_unit || '个';
  const eyebrow = [ingredient.category || '食材', storageLabel, `默认 ${defaultUnit}`].join(' · ');

  async function handleRestore() {
    if (!detailViewProps.onRestoreIngredient || isArchiveBusy) return;
    setRestoreError(null);
    setIsRestoring(true);
    try {
      await detailViewProps.onRestoreIngredient(ingredient);
    } catch (reason) {
      const message =
        isApiError(reason) && reason.detail
          ? reason.detail
          : reason instanceof Error && reason.message.trim()
            ? reason.message
            : '恢复食材失败，请刷新后重试';
      setRestoreError(message);
    } finally {
      setIsRestoring(false);
    }
  }

  const footer = isArchived ? (
    detailViewProps.onRestoreIngredient ? (
      <div className="ingd-mobile-footer is-single">
        <ActionButton
          tone="primary"
          type="button"
          className="ingredient-detail-restore-action"
          disabled={isArchiveBusy}
          onClick={() => void handleRestore()}
        >
          {isArchiveBusy ? '恢复中…' : '恢复食材'}
        </ActionButton>
      </div>
    ) : undefined
  ) : tracksQuantity && !isOutOfStock ? (
    <div className="ingd-mobile-footer">
      <ActionButton
        tone="secondary"
        type="button"
        className="ingredient-detail-consume-action"
        onClick={() => detailViewProps.openConsumeOverlay(ingredient.id)}
      >
        <span className="ingredient-detail-button-icon" aria-hidden="true">
          {detailViewProps.renderIcon('check')}
        </span>
        记录用量
      </ActionButton>
      <ActionButton
        tone="primary"
        type="button"
        className="ingredient-detail-restock-action"
        onClick={() => detailViewProps.openInventoryOverlay(ingredient.id)}
      >
        <span className="ingredient-detail-button-icon" aria-hidden="true">
          {detailViewProps.renderIcon('plus')}
        </span>
        补货
      </ActionButton>
    </div>
  ) : (
    <div className="ingd-mobile-footer">
      <ActionButton
        tone="secondary"
        type="button"
        className="ingredient-detail-shopping-action"
        onClick={() =>
          detailViewProps.openShoppingOverlay({
            ingredient,
            reason: '库存偏低，准备补货',
          })
        }
      >
        <span className="ingredient-detail-button-icon" aria-hidden="true">
          {detailViewProps.renderIcon('shopping')}
        </span>
        加入采购
      </ActionButton>
      <ActionButton
        tone="primary"
        type="button"
        className="ingredient-detail-restock-action"
        onClick={() => detailViewProps.openInventoryOverlay(ingredient.id)}
      >
        <span className="ingredient-detail-button-icon" aria-hidden="true">
          {detailViewProps.renderIcon('plus')}
        </span>
        {tracksQuantity ? '补货' : '更新库存'}
      </ActionButton>
    </div>
  );

  const closeIfAllowed = () => {
    if (!isArchiveBusy) onClose();
  };

  return (
    <WorkspaceOverlayFrame
      rootClassName="ingredient-workspace-overlay-root mobile-ingredient-detail-popover-root"
      backdropClassName="mobile-ingredient-detail-popover-backdrop"
      busy={isArchiveBusy}
      closeOnBackdrop={!isArchiveBusy}
      onClose={closeIfAllowed}
    >
      <WorkspaceDrawer
        eyebrow={eyebrow}
        title={ingredient.name}
        closeLabel="关闭"
        closeAriaLabel="关闭食材详情"
        className="mobile-ingredient-detail-popover-panel ingredient-detail-drawer"
        busy={isArchiveBusy}
        footer={footer}
        onClose={closeIfAllowed}
      >
        <IngredientDetailView
          {...detailViewProps}
          inMobileDrawer
          externalArchiveError={restoreError}
        />
      </WorkspaceDrawer>
    </WorkspaceOverlayFrame>
  );
}
