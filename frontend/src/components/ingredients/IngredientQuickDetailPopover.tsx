import { createPortal } from 'react-dom';
import { useCallback, useId, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import {
  buildCatalogCardStatus,
  buildInventorySummaryLine,
  countDisposableExpiredInventoryItems,
  type IngredientSummaryViewModel,
} from './workspaceModel';
import { resolveMediaUrl } from '../../lib/assets';
import { businessDateKey } from '../../lib/date';
import { formatDate } from '../../lib/ui';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { OverlayCloseButton, WorkspaceOverlayFrame } from '../ui-kit';
import { tracksIngredientQuantity } from '../../lib/ingredientTracking';

type IngredientQuickDetailPopoverProps = {
  summary: IngredientSummaryViewModel;
  anchorElement: HTMLElement | null;
  onClose: () => void;
  onRestock: () => void;
  onConsume: () => void;
  onAddShopping: () => void;
  onHandleAlert: () => void;
  onDetail: () => void;
};

type QuickActionItem = {
  key: 'alert' | 'consume' | 'restock' | 'shopping';
  label: string;
  tone: 'default' | 'primary-soft' | 'danger-soft' | 'warning-soft';
  fullWidth?: boolean;
  icon: ReactNode;
  onClick: () => void;
};

const POPOVER_MARGIN = 16;
const POPOVER_OFFSET = 8;

function QuickActionAlertIcon() {
  return (
    <svg className="ingredient-quick-detail-action-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 9v4" />
      <path d="M12 17h.01" />
      <path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0Z" />
    </svg>
  );
}

function QuickActionConsumeIcon() {
  return (
    <svg className="ingredient-quick-detail-action-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <path d="M8 12h8" />
    </svg>
  );
}

function QuickActionRestockIcon() {
  return (
    <svg className="ingredient-quick-detail-action-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 5v14" />
      <path d="M5 12h14" />
    </svg>
  );
}

function QuickActionShoppingIcon() {
  return (
    <svg className="ingredient-quick-detail-action-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="9" cy="20" r="1" />
      <circle cx="17" cy="20" r="1" />
      <path d="M3 4h2l2.4 11.2a2 2 0 0 0 2 1.6h7.8a2 2 0 0 0 2-1.5L21 8H7" />
    </svg>
  );
}

export function IngredientQuickDetailPopover(props: IngredientQuickDetailPopoverProps) {
  const { summary } = props;
  const titleId = useId();
  const imageUrl = resolveMediaUrl(summary.ingredient.image, 'card');
  const hasCustomImage = Boolean(summary.ingredient.image?.url);
  const status = buildCatalogCardStatus(summary);
  const tracksQuantity = tracksIngredientQuantity(summary.ingredient);
  const expiredBatchCount = countDisposableExpiredInventoryItems(summary, businessDateKey());
  const hasExpired = expiredBatchCount > 0;
  const hasAlerts = summary.alerts.length > 0;
  const canConsume = tracksQuantity && summary.availableInventoryItems.length > 0;
  const hasAnyInventory = tracksQuantity
    ? summary.inventoryItems.length > 0
    : Boolean(summary.inventoryState && summary.inventoryState.availability_level !== 'absent');
  const storageLabel = summary.primaryStorage || summary.ingredient.default_storage || '常温';
  const categoryLabel = summary.ingredient.category || '未分类';
  const trimmedNotes = summary.ingredient.notes.trim();
  const visibleRecipes = summary.recipeReferences.slice(0, 2);
  const overflowRecipeCount = Math.max(0, summary.recipeReferences.length - visibleRecipes.length);

  const popoverRef = useRef<HTMLDivElement | null>(null);
  const [placement, setPlacement] = useState<'left' | 'right'>('left');
  const [verticalPlacement, setVerticalPlacement] = useState<'bottom' | 'top'>('bottom');
  const [position, setPosition] = useState<CSSProperties>({ top: POPOVER_MARGIN, left: POPOVER_MARGIN });

  const updatePosition = useCallback(() => {
    const node = popoverRef.current;
    const anchor = props.anchorElement;
    if (!node || !anchor) return;

    const anchorRect = anchor.getBoundingClientRect();
    const popoverRect = node.getBoundingClientRect();
    const popoverWidth = node.offsetWidth || popoverRect.width || 348;
    const popoverHeight = node.offsetHeight || popoverRect.height || 360;
    const viewportWidth = window.innerWidth;
    const viewportHeight = window.innerHeight;
    const isTriggerAnchor = anchorRect.width <= 72 && anchorRect.height <= 72;

    const openRightAligned = isTriggerAnchor
      ? anchorRect.left + popoverWidth - 24 > viewportWidth - POPOVER_MARGIN
      : viewportWidth - anchorRect.right < popoverWidth;

    const desiredLeft = isTriggerAnchor
      ? openRightAligned
        ? anchorRect.right - popoverWidth
        : anchorRect.left - 24
      : openRightAligned
        ? anchorRect.right - popoverWidth - 10
        : anchorRect.left + 10;

    const left = Math.min(
      Math.max(POPOVER_MARGIN, desiredLeft),
      Math.max(POPOVER_MARGIN, viewportWidth - popoverWidth - POPOVER_MARGIN),
    );

    const spaceBelow = viewportHeight - anchorRect.bottom - POPOVER_OFFSET - POPOVER_MARGIN;
    const spaceAbove = anchorRect.top - POPOVER_OFFSET - POPOVER_MARGIN;
    const openAbove = isTriggerAnchor && spaceBelow < popoverHeight && spaceAbove > spaceBelow;

    const desiredTop = isTriggerAnchor
      ? openAbove
        ? anchorRect.top - popoverHeight - POPOVER_OFFSET
        : anchorRect.bottom + POPOVER_OFFSET
      : anchorRect.top + 10;

    const top = Math.min(
      Math.max(POPOVER_MARGIN, desiredTop),
      Math.max(POPOVER_MARGIN, viewportHeight - popoverHeight - POPOVER_MARGIN),
    );

    setPlacement(openRightAligned ? 'right' : 'left');
    setVerticalPlacement(openAbove ? 'top' : 'bottom');
    setPosition({ top, left });
  }, [props.anchorElement]);

  useLayoutEffect(() => {
    updatePosition();
    const handleReposition = () => updatePosition();
    window.addEventListener('resize', handleReposition);
    window.addEventListener('scroll', handleReposition, { capture: true, passive: true });
    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined' && popoverRef.current) {
      observer = new ResizeObserver(handleReposition);
      observer.observe(popoverRef.current);
    }
    return () => {
      window.removeEventListener('resize', handleReposition);
      window.removeEventListener('scroll', handleReposition, true);
      observer?.disconnect();
    };
  }, [updatePosition]);

  const runAction = (callback: () => void) => {
    props.onClose();
    callback();
  };

  const restockLabel = !tracksQuantity && hasAnyInventory
    ? '更新库存'
    : hasAnyInventory
      ? '补充库存'
      : '加入库存';

  const quickActions: QuickActionItem[] = (() => {
    if (hasAlerts && !canConsume) {
      return [
        {
          key: 'alert',
          label: hasExpired ? '处理过期' : '处理提醒',
          tone: hasExpired ? 'danger-soft' : 'warning-soft',
          fullWidth: true,
          icon: <QuickActionAlertIcon />,
          onClick: () => runAction(props.onHandleAlert),
        },
        {
          key: 'restock',
          label: restockLabel,
          tone: 'default',
          icon: <QuickActionRestockIcon />,
          onClick: () => runAction(props.onRestock),
        },
        {
          key: 'shopping',
          label: '加入待买',
          tone: 'default',
          icon: <QuickActionShoppingIcon />,
          onClick: () => runAction(props.onAddShopping),
        },
      ];
    }

    if (hasAlerts && canConsume) {
      return [
        {
          key: 'alert',
          label: hasExpired ? '处理过期' : '处理提醒',
          tone: hasExpired ? 'danger-soft' : 'warning-soft',
          icon: <QuickActionAlertIcon />,
          onClick: () => runAction(props.onHandleAlert),
        },
        {
          key: 'consume',
          label: '记录用量',
          tone: 'primary-soft',
          icon: <QuickActionConsumeIcon />,
          onClick: () => runAction(props.onConsume),
        },
        {
          key: 'restock',
          label: restockLabel,
          tone: 'default',
          icon: <QuickActionRestockIcon />,
          onClick: () => runAction(props.onRestock),
        },
        {
          key: 'shopping',
          label: '加入待买',
          tone: 'default',
          icon: <QuickActionShoppingIcon />,
          onClick: () => runAction(props.onAddShopping),
        },
      ];
    }

    if (canConsume) {
      return [
        {
          key: 'consume',
          label: '记录用量',
          tone: 'primary-soft',
          icon: <QuickActionConsumeIcon />,
          onClick: () => runAction(props.onConsume),
        },
        {
          key: 'restock',
          label: restockLabel,
          tone: 'default',
          icon: <QuickActionRestockIcon />,
          onClick: () => runAction(props.onRestock),
        },
        {
          key: 'shopping',
          label: '加入待买清单',
          tone: 'default',
          fullWidth: true,
          icon: <QuickActionShoppingIcon />,
          onClick: () => runAction(props.onAddShopping),
        },
      ];
    }

    return [
      {
        key: 'restock',
        label: restockLabel,
        tone: 'primary-soft',
        icon: <QuickActionRestockIcon />,
        onClick: () => runAction(props.onRestock),
      },
      {
        key: 'shopping',
        label: '加入待买',
        tone: 'default',
        icon: <QuickActionShoppingIcon />,
        onClick: () => runAction(props.onAddShopping),
      },
    ];
  })();

  const statusHeadline = hasExpired
    ? `${expiredBatchCount} 批已过期，优先处理`
    : hasAlerts
      ? status.label
      : status.tone === 'stable'
        ? !tracksQuantity
          ? '有库存 · 状态正常'
          : '库存正常'
        : '还没有可用库存';

  const statusSubLabel = hasAlerts
    ? `共 ${summary.alerts.length} 条提醒`
    : !tracksQuantity
      ? '仅记录有无'
      : status.hint;

  const stockSubLabel = !tracksQuantity
    ? `仅记有无 · ${storageLabel}`
    : hasExpired && summary.availableInventoryItems.length === 0
      ? `另有 ${expiredBatchCount} 批待清理`
      : hasAnyInventory
        ? `${summary.inventoryItems.length} 批 · ${storageLabel}`
        : `默认放${storageLabel}`;

  const restockSubLabel = summary.confirmationLabel || (tracksQuantity ? '补货后自动更新' : '无需精确扣减');
  const hasContext = visibleRecipes.length > 0 || Boolean(trimmedNotes);
  const restoreFocusTarget =
    props.anchorElement instanceof HTMLButtonElement
      ? props.anchorElement
      : props.anchorElement?.querySelector<HTMLElement>('button') ?? props.anchorElement;

  return createPortal(
    <WorkspaceOverlayFrame
      rootClassName="ingredient-quick-detail-overlay-root"
      backdropClassName="ingredient-quick-detail-backdrop"
      labelledBy={titleId}
      restoreFocusTo={restoreFocusTarget}
      onClose={props.onClose}
    >
      <div
        ref={popoverRef}
        className={`ingredient-quick-detail-popover place-${placement} place-${verticalPlacement}`}
        style={position}
        onClick={(event) => event.stopPropagation()}
        data-workspace-overlay-panel="true"
      >
        <div className="ingredient-quick-detail-body">
          <div className="ingredient-quick-detail-head">
            <div className="ingredient-quick-detail-media-frame">
              <div
                className={
                  hasCustomImage
                    ? 'ingredient-quick-detail-media'
                    : 'ingredient-quick-detail-media is-placeholder'
                }
              >
                <MediaWithPlaceholder
                  src={imageUrl}
                  alt={summary.ingredient.name}
                  category={summary.ingredient.category}
                />
              </div>
            </div>
            <div className="ingredient-quick-detail-titles">
              <h4 id={titleId} className="ingredient-quick-detail-title">
                {summary.ingredient.name}
              </h4>
              <div className="ingredient-quick-detail-meta-row">
                <span className="ingredient-quick-detail-category-badge">
                  {categoryLabel} · {storageLabel}
                </span>
                {!tracksQuantity ? (
                  <span className="ingredient-quick-detail-mode-tag">仅记有无</span>
                ) : null}
              </div>
            </div>
            <OverlayCloseButton
              surface="light"
              edgeAlign="header"
              className="ingredient-quick-detail-close-btn"
              aria-label="关闭浮窗"
              onClick={props.onClose}
            />
          </div>

          <div className={`ingredient-quick-detail-status-banner tone-${status.tone}`}>
            <div className="ingredient-quick-detail-status-banner-head">
              <span className="ingredient-quick-detail-status-title">
                <span className={`ingredient-quick-detail-status-dot tone-${status.tone}`} aria-hidden="true" />
                <strong>{statusHeadline}</strong>
              </span>
              <span className="ingredient-quick-detail-status-sub">{statusSubLabel}</span>
            </div>
            {hasAlerts ? (
              <div className="ingredient-quick-detail-alerts-list">
                {summary.alerts.slice(0, 3).map((alert) => (
                  <div key={alert.id} className={`ingredient-quick-detail-alert-row tone-${alert.tone}`}>
                    <strong>{alert.title}</strong>
                    {alert.detail && alert.detail !== alert.title ? <span>{alert.detail}</span> : null}
                  </div>
                ))}
              </div>
            ) : null}
          </div>

          <div className="ingredient-quick-detail-facts">
            <div className="ingredient-quick-detail-fact">
              <span className="ingredient-quick-detail-card-label">当前库存</span>
              <strong className="ingredient-quick-detail-card-value">{buildInventorySummaryLine(summary)}</strong>
              <span className="ingredient-quick-detail-fact-sub">{stockSubLabel}</span>
            </div>
            <div className="ingredient-quick-detail-fact">
              <span className="ingredient-quick-detail-card-label">最近补货</span>
              <strong className="ingredient-quick-detail-card-value">
                {summary.latestPurchaseDate ? formatDate(summary.latestPurchaseDate) : '暂未记录'}
              </strong>
              <span className="ingredient-quick-detail-fact-sub">{restockSubLabel}</span>
            </div>
          </div>

          {hasContext ? (
            <div className="ingredient-quick-detail-context">
              {visibleRecipes.length > 0 ? (
                <div className="ingredient-quick-detail-recipes">
                  <span className="ingredient-quick-detail-context-label">关联菜谱</span>
                  {visibleRecipes.map((recipe) => (
                    <span key={recipe.id} className="ingredient-quick-detail-recipe-pill">
                      {recipe.title}
                    </span>
                  ))}
                  {overflowRecipeCount > 0 ? (
                    <span className="ingredient-quick-detail-recipe-pill">+{overflowRecipeCount}</span>
                  ) : null}
                </div>
              ) : null}
              {trimmedNotes ? (
                <p className="ingredient-quick-detail-card-text">{trimmedNotes}</p>
              ) : null}
            </div>
          ) : null}

          <div className="ingredient-quick-detail-actions">
            <span className="ingredient-quick-detail-section-label">快捷操作</span>
            <div className="ingredient-quick-detail-actions-grid">
              {quickActions.map((action) => (
                <button
                  key={action.key}
                  type="button"
                  className={[
                    'ingredient-quick-detail-action-btn',
                    action.tone !== 'default' ? `tone-${action.tone}` : '',
                    action.fullWidth ? 'is-full' : '',
                  ]
                    .filter(Boolean)
                    .join(' ')}
                  onClick={action.onClick}
                >
                  {action.icon}
                  <span>{action.label}</span>
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="ingredient-quick-detail-footer">
          <button
            type="button"
            className="ingredient-quick-detail-full-link"
            onClick={() => runAction(props.onDetail)}
          >
            <span>查看完整详情</span>
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M7 17 17 7" />
              <path d="M8 7h9v9" />
            </svg>
          </button>
        </div>
      </div>
    </WorkspaceOverlayFrame>,
    document.body,
  );
}
