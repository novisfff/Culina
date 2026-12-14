import { useId, type ReactNode } from 'react';
import { DashboardIcon } from '../../app/shellIcons';
import { getActionGroupTargetName, type InventoryActionGroup } from '../inventory/inventoryActionModel';
import type { HomeRequiredAction } from './homeDashboardModel';

export function getHomeActionPrimaryLabel(group: InventoryActionGroup) {
  if (group.kind === 'low_stock') {
    return '加入采购清单';
  }
  if (group.severity === 'expired') {
    return '集中处理';
  }
  return '处理提醒';
}

export function getHomeActionTone(group: InventoryActionGroup) {
  if (group.kind === 'low_stock') {
    return 'low-stock';
  }
  if (group.severity === 'expired') {
    return 'expired';
  }
  if (group.severity === 'expires_today' || group.severity === 'expires_soon') {
    return 'soon';
  }
  return 'later';
}

export function getHomeActionStatusTag(group: InventoryActionGroup): string {
  if (group.kind === 'low_stock') {
    return '库存不足';
  }
  if (group.severity === 'expired') {
    if (typeof group.earliestDaysLeft === 'number' && group.earliestDaysLeft < 0) {
      return `已过期 ${Math.abs(group.earliestDaysLeft)} 天`;
    }
    return '已过期';
  }
  if (group.severity === 'expires_today') {
    return '今天到期';
  }
  if (group.severity === 'expires_soon') {
    return group.earliestDaysLeft === 1 ? '明天到期' : '3 天内到期';
  }
  return '7 天内到期';
}

function getHomeActionMetaChips(group: InventoryActionGroup): string[] {
  if (group.kind !== 'expiry') {
    return [];
  }
  const detail = group.detail || '';
  const candidates = [group.storageLocations[0], group.quantityLabels[0]].filter(
    (item): item is string => Boolean(item && item.trim()),
  );
  return candidates.filter((chip) => !detail.includes(chip));
}

function buildHeaderSummary(actions: HomeRequiredAction[]) {
  if (actions.length === 0) {
    return {
      badgeText: '状态良好',
      badgeTone: 'success' as const,
      mobileSubtitle: '状态良好 · 无待办提醒',
      hasExpired: false,
    };
  }

  let expiredCount = 0;
  let soonCount = 0;
  let lowStockCount = 0;
  let shoppingPendingCount = 0;

  for (const action of actions) {
    if (action.kind === 'shopping') {
      shoppingPendingCount += action.pendingCount;
    } else if (action.group.kind === 'low_stock') {
      lowStockCount += 1;
    } else if (action.group.severity === 'expired') {
      expiredCount += 1;
    } else {
      soonCount += 1;
    }
  }

  if (expiredCount > 0) {
    return {
      badgeText: `含 ${expiredCount} 项过期`,
      badgeTone: 'danger' as const,
      mobileSubtitle: `含 ${expiredCount} 项过期 · 建议优先确认`,
      hasExpired: true,
    };
  }

  const parts: string[] = [`${actions.length} 项待办`];
  if (soonCount > 0) parts.push(`${soonCount} 临期`);
  if (lowStockCount > 0) parts.push(`${lowStockCount} 补货`);
  if (shoppingPendingCount > 0) parts.push(`${shoppingPendingCount} 待买`);

  return {
    badgeText: `${actions.length} 项待办`,
    badgeTone: 'warning' as const,
    mobileSubtitle: parts.join(' · '),
    hasExpired: false,
  };
}

function AlertTriangleIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.9"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z" />
      <path d="M12 9v4" />
      <path d="M12 17h.01" />
    </svg>
  );
}

function HomeInventoryActionRow(props: {
  group: InventoryActionGroup;
  isPrimaryCta: boolean;
  onOpen: () => void;
}) {
  const primaryLabel = getHomeActionPrimaryLabel(props.group);
  const tone = getHomeActionTone(props.group);
  const targetName = getActionGroupTargetName(props.group);
  const statusTag = getHomeActionStatusTag(props.group);
  const metaChips = getHomeActionMetaChips(props.group);
  const isExpired = tone === 'expired';

  return (
    <article
      className={`home-action-row tone-${tone}`}
      data-testid="home-action-group"
    >
      <span className="home-action-icon" aria-hidden="true">
        {isExpired ? <AlertTriangleIcon /> : <DashboardIcon name="leaf" />}
      </span>
      <div className="home-action-row-copy">
        <div className="home-action-row-title-line">
          <strong>{targetName}</strong>
          <span className={`home-action-tag tone-${tone}`}>{statusTag}</span>
        </div>
        <p className="home-action-row-meta">
          <span className="home-action-row-detail">{props.group.detail}</span>
          {metaChips.map((chip) => (
            <span key={chip} className="home-action-meta-chip">{chip}</span>
          ))}
        </p>
      </div>
      <button
        className={
          props.isPrimaryCta
            ? 'warning-soft-button button-compact home-action-cta is-primary-cta'
            : 'ghost-button button-compact home-action-cta'
        }
        type="button"
        data-testid="home-action-primary"
        onClick={props.onOpen}
        aria-label={`${primaryLabel}${targetName}`}
      >
        {primaryLabel}
      </button>
    </article>
  );
}

export function HomeRequiredActions(props: {
  actions: HomeRequiredAction[];
  hasMore: boolean;
  inventoryFeedback?: ReactNode;
  onOpenInventory: (group: InventoryActionGroup) => void;
  onOpenShoppingIntake: () => void;
  onOpenReconciliation: () => void;
  onViewAll: () => void;
}) {
  const headingId = useId();
  const hasFeedback = Boolean(props.inventoryFeedback);
  const isEmpty = !hasFeedback && props.actions.length === 0;
  const showSingleActionHint = !hasFeedback && props.actions.length === 1 && !props.hasMore;
  const primaryExpiredIndex = props.actions.findIndex(
    (action) => action.kind === 'inventory' && getHomeActionTone(action.group) === 'expired',
  );
  const summary = buildHeaderSummary(props.actions);
  const showFooter = !hasFeedback && props.actions.length > 0;

  return (
    <section
      className={[
        'home-question-panel',
        'home-required-actions',
        showSingleActionHint ? 'is-single-action' : '',
        summary.hasExpired && !hasFeedback ? 'has-expired' : '',
        isEmpty ? 'is-empty-state' : '',
      ].filter(Boolean).join(' ')}
      aria-labelledby={headingId}
    >
      <header className="home-question-head home-required-head">
        <div className="home-required-head-left">
          <span className="home-required-head-icon" aria-hidden="true">
            {summary.hasExpired && !hasFeedback
              ? <AlertTriangleIcon />
              : isEmpty
                ? <DashboardIcon name="check" />
                : <DashboardIcon name="bell" />}
          </span>
          <div className="home-required-head-copy">
            <div className="home-required-head-title-row">
              <h2 id={headingId}>今天需要处理什么</h2>
              {!hasFeedback ? (
                <span className={`home-required-status-pill tone-${summary.badgeTone}`}>
                  {summary.badgeText}
                </span>
              ) : null}
            </div>
            {!hasFeedback ? (
              <small className="home-required-mobile-subtitle">{summary.mobileSubtitle}</small>
            ) : null}
          </div>
        </div>
        <button
          className="ghost-button button-compact home-question-head-action"
          type="button"
          onClick={props.onOpenReconciliation}
        >
          <DashboardIcon name="refresh" />
          核对库存
        </button>
      </header>

      {hasFeedback ? (
        <div className="home-required-feedback-slot">{props.inventoryFeedback}</div>
      ) : props.actions.length > 0 ? (
        <div className="home-action-list">
          {props.actions.map((action, index) =>
            action.kind === 'shopping' ? (
              <article key="shopping" className="home-action-row tone-shopping">
                <span className="home-action-icon" aria-hidden="true">
                  <DashboardIcon name="cart" />
                </span>
                <div className="home-action-row-copy">
                  <div className="home-action-row-title-line">
                    <strong>{action.pendingCount} 项待采购</strong>
                    <span className="home-action-tag tone-shopping">采购清单</span>
                  </div>
                  <p className="home-action-row-meta">
                    <span className="home-action-row-detail">买完后可一键记录本次购买并入库</span>
                  </p>
                </div>
                <button
                  className="ghost-button button-compact home-action-cta is-shopping-cta"
                  type="button"
                  data-testid="home-action-primary"
                  onClick={props.onOpenShoppingIntake}
                >
                  记录购买
                </button>
              </article>
            ) : (
              <HomeInventoryActionRow
                key={action.group.id}
                group={action.group}
                isPrimaryCta={index === primaryExpiredIndex}
                onOpen={() => props.onOpenInventory(action.group)}
              />
            ),
          )}
        </div>
      ) : (
        <div className="home-required-empty-card" role="status">
          <span className="home-required-empty-icon" aria-hidden="true">
            <DashboardIcon name="check" />
          </span>
          <strong>今天没有需要处理的事项</strong>
          <p>目前没有需要处理的库存或采购内容。</p>
        </div>
      )}

      {showFooter ? (
        <footer
          className={[
            'home-required-footer',
            props.hasMore ? 'has-more' : '',
            showSingleActionHint ? 'is-single-footer' : '',
          ].filter(Boolean).join(' ')}
        >
          <p className={showSingleActionHint ? 'home-required-single-hint' : 'home-required-footer-note'}>
            <span
              className={`home-required-footer-dot${props.hasMore ? ' is-more' : ''}`}
              aria-hidden="true"
            >
              {props.hasMore ? '!' : <DashboardIcon name="check" />}
            </span>
            <span>
              {props.hasMore
                ? '还有更多库存提醒待确认'
                : showSingleActionHint
                  ? '处理完这一项后，今天暂时没有其他需要处理的事。'
                  : '其余在库食材状态良好'}
            </span>
          </p>
          <button
            className="tertiary-button button-compact home-question-more"
            type="button"
            onClick={props.onViewAll}
          >
            <span>{props.hasMore ? '查看全部' : '库存与提醒'}</span>
            <DashboardIcon name="arrow-right" />
          </button>
        </footer>
      ) : null}
    </section>
  );
}
