import { useMemo, useState, type CompositionEventHandler, type ReactNode } from 'react';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import type { Food, InventoryOverviewItem, ShoppingListItem } from '../../api/types';
import { getActionGroupTargetName, getActionGroupTargetType } from '../../features/inventory/inventoryActionModel';
import { usePagedList } from '../../hooks/usePagedList';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import {
  ActionButton,
  OperationLoadingOverlay,
  OptionChipGroup,
  ScrollFadeStrip,
  SearchField,
  StateBlock,
  WorkspaceDrawer,
  WorkspaceOverlayFrame,
  type OptionChip,
} from '../ui-kit';
import { tracksIngredientQuantity } from '../../lib/ingredientTracking';
import { focusMobileInput } from '../../lib/mobileFocus';
import { formatDate } from '../../lib/ui';
import type {
  IngredientSummaryViewModel,
  InventoryCardStatusViewModel,
  InventoryStorageOverviewViewModel,
  PrioritySurfaceRow,
  ShoppingCardGroupViewModel,
  ShoppingCardViewModel,
} from './workspaceModel';
import {
  buildPriorityGroupStatus,
  buildShoppingCardGroups,
  getPriorityGroupPrimaryLabel,
  isSeasoningIngredient,
  type IngredientWorkspacePanel,
} from './workspaceModel';
import type { InventoryStorageFocus } from './ingredientWorkspaceForms';
import type { MobileIngredientFilter } from './useIngredientWorkspaceState';
import {
  filterUnifiedInventoryItems,
  isPendingInventoryOverviewItem,
  type InventoryEntryFilter,
} from './inventoryOverviewModel';

type CatalogCardStatus = {
  label: string;
  tone: 'stable' | 'warning' | 'danger' | 'empty';
  stockLine: string;
  hint: string;
};

type MobileInventoryListItem =
  | { type: 'ingredient'; summary: IngredientSummaryViewModel }
  | { type: 'food'; item: InventoryOverviewItem };

const MOBILE_INVENTORY_ENTRY_FILTER_OPTIONS: readonly OptionChip<InventoryEntryFilter>[] = [
  { value: 'all', label: '全部' },
  { value: 'stocked', label: '有库存' },
  { value: 'pending', label: '需要补充' },
];

const MOBILE_INVENTORY_QUICK_FILTER_OPTIONS: readonly OptionChip<MobileIngredientFilter>[] = [
  { value: 'all', label: '全部' },
  { value: 'ingredient', label: '食材' },
  { value: 'food', label: '食物' },
  { value: 'seasoning', label: '调料' },
  { value: 'alerted', label: '提醒' },
  { value: 'expiring', label: '临期' },
];

type MobileShoppingQuickFilter = 'all' | 'urgent' | 'regular' | 'seasoning';

function scrollMobileWorkspaceToTop() {
  const windowScrollTo = window.scrollTo;
  if (
    typeof windowScrollTo === 'function' &&
    Function.prototype.toString.call(windowScrollTo).includes('[native code]')
  ) {
    windowScrollTo.call(window, 0, 0);
  }
  document.documentElement.scrollTop = 0;
  document.body.scrollTop = 0;
}

function scrollMobileSectionIntoView(elementId: string) {
  window.requestAnimationFrame(() => {
    const target = document.getElementById(elementId);
    target?.scrollIntoView?.({ block: 'start', behavior: 'smooth' });
  });
}

function focusMobileIngredientSearch(tab: 'inventory' | 'shopping') {
  if (tab === 'shopping') {
    focusMobileInput('mobile-shopping-search', { containerSelector: '.mobile-shopping-tools' });
    return;
  }
  focusMobileInput('mobile-ingredient-search', { containerSelector: '.mobile-ingredient-library-filters' });
}

function compactMobileActionLabel(label: string): string {
  if (label.includes('处理过期')) return '处理过期';
  if (label.includes('采购')) return '加采购';
  if (label.includes('补充库存')) return '补库存';
  if (label.includes('加入库存')) return '加库存';
  if (label.includes('查看详情')) return '详情';
  if (label.includes('记录用量')) return '记用量';
  return label;
}

export function compactMobileTag(label: string): string {
  if (label.includes('还没有可用库存') || label === '还没有库存' || label === '没有库存') return '无库存';
  if (label.includes('需要补充库存')) return '待补充';
  if (label.includes('未确认库存') || label === '尚未确认') return '未确认';
  if (label.includes('加入采购清单')) return '待采购';
  return label;
}

export function buildMobileIngredientCardTags(input: {
  isArchived: boolean;
  statusLabel: string;
  inventorySummaryLine: string;
  confirmationLabel: string;
}) {
  const statusTag = input.isArchived ? '已归档' : compactMobileTag(input.statusLabel);
  const confirmationTag = input.isArchived
    ? ''
    : compactMobileTag(input.confirmationLabel === '尚未确认' ? '未确认库存' : input.confirmationLabel);
  const compactQuantity = compactMobileTag(input.inventorySummaryLine);
  const quantityTag =
    compactQuantity && compactQuantity !== statusTag && compactQuantity !== confirmationTag
      ? compactQuantity
      : '';
  return {
    statusTag,
    quantityTag,
    confirmationTag: confirmationTag && confirmationTag !== statusTag ? confirmationTag : '',
  };
}

type IngredientMobileViewProps = {
  activePanel?: IngredientWorkspacePanel;
  onSwitchPanel?: (panel: IngredientWorkspacePanel) => void;
  allAlertsCount: number;
  stockedIngredientCount: number;
  pendingShoppingCount: number;
  summariesCount: number;
  catalogSearch: string;
  appliedCatalogSearch?: string;
  isCatalogSearchFetching?: boolean;
  onCatalogSearchCompositionStart?: CompositionEventHandler<HTMLInputElement>;
  onCatalogSearchCompositionEnd?: CompositionEventHandler<HTMLInputElement>;
  setCatalogSearch: (value: string) => void;
  shoppingSearch?: string;
  setShoppingSearch?: (value: string) => void;
  mobileIngredientFilter: MobileIngredientFilter;
  setMobileIngredientFilter: (value: MobileIngredientFilter) => void;
  mobileInventoryEntryFilter: InventoryEntryFilter;
  setMobileInventoryEntryFilter: (value: InventoryEntryFilter) => void;
  mobileStorageFocus: InventoryStorageFocus;
  setMobileStorageFocus: (value: InventoryStorageFocus | ((current: InventoryStorageFocus) => InventoryStorageFocus)) => void;
  mobilePriorityRows: Array<PrioritySurfaceRow & { summary: IngredientSummaryViewModel | null; food?: Food | null }>;
  foodsReadError?: boolean;
  onRetryFoodsRead?: () => void;
  ingredientsReadError?: boolean;
  inventoryReadError?: boolean;
  shoppingReadError?: boolean;
  onRetryWorkspaceRead?: () => void;
  catalogSearchError?: boolean;
  onRetryCatalogSearch?: () => void;
  inventoryOverviewError?: boolean;
  onRetryInventoryOverview?: () => void;
  /** @deprecated prefer mobilePriorityRows; kept for transitional callers */
  mobilePrioritySummaries?: IngredientSummaryViewModel[];
  mobileFoodStockItems: InventoryOverviewItem[];
  mobileStorageCards: InventoryStorageOverviewViewModel[];
  mobileCatalogSummaries: IngredientSummaryViewModel[];
  mobileCatalogResetKey: string;
  mobileShoppingCards: ShoppingCardViewModel[];
  mobileShoppingGroups: ShoppingCardGroupViewModel[];
  completedShoppingCards?: ShoppingCardViewModel[];
  doneShoppingTotalCount?: number;
  hasMoreDoneShopping?: boolean;
  isLoadingMoreDoneShopping?: boolean;
  loadMoreDoneShoppingError?: string | null;
  onLoadMoreDoneShopping?: () => void | Promise<void>;
  showCompletedShopping?: boolean;
  onToggleCompletedShopping?: () => void;
  onRestoreShopping?: (item: ShoppingListItem) => Promise<void> | void;
  onMarkShoppingPurchasedOnly?: (item: ShoppingListItem) => Promise<void> | void;
  mobileHasCatalogFilters: boolean;
  notificationCenter?: ReactNode;
  openDetailView: (ingredientId: string) => void;
  openInventoryOverlay: (ingredientId?: string) => void;
  openConsumeOverlay: (ingredientId: string) => void;
  openShoppingOverlay: (options?: { ingredient?: IngredientSummaryViewModel['ingredient']; reason?: string; shoppingItem?: ShoppingListItem }) => void;
  onDeleteShoppingItem: (itemId: string, expectedRowVersion: number) => Promise<unknown>;
  openDestroyExpiredOverlay: (ingredientId: string) => void;
  openCreateView: () => void;
  openInventoryFromShopping: (item: ShoppingListItem) => void;
  openShoppingIntake?: (args?: { selectedItemId?: string }) => void;
  openReconciliation?: (args?: { scope?: 'suggested' | 'refrigerated' | 'frozen' | 'room_temperature' | 'all' }) => void;
  openOperationHistory?: (operationId?: string) => void;
  operationBanner?: ReactNode;
  onClearCompletedShopping?: () => void;
  isClearingCompletedShopping?: boolean;
  openFoodStockMeal: (foodId: string, item?: InventoryOverviewItem) => void;
  openFoodStockEditor: (foodId: string, item?: InventoryOverviewItem) => void;
  openFoodShopping: (foodId: string) => void;
  onShoppingActionError?: (title: string, reason: unknown) => void;
  buildPriorityStatus: (summary: IngredientSummaryViewModel) => InventoryCardStatusViewModel;
  buildCatalogStatus: (summary: IngredientSummaryViewModel) => CatalogCardStatus;
  buildInventorySummaryLine: (summary: IngredientSummaryViewModel) => string;
  buildShoppingReason: (summary: IngredientSummaryViewModel) => string;
  countDisposableExpiredItems: (summary: IngredientSummaryViewModel) => number;
  renderStorageIllustration: (storage: string) => ReactNode;
  renderIcon: (name: string) => ReactNode;
  isUpdatingShopping?: boolean;
  isCreatingInventory?: boolean;
};

export function IngredientMobileView(props: IngredientMobileViewProps) {
  const [fallbackTab, setFallbackTab] = useState<'inventory' | 'shopping'>('inventory');
  const [fallbackShoppingSearch, setFallbackShoppingSearch] = useState('');
  const [mobileShoppingFilter, setMobileShoppingFilter] = useState<MobileShoppingQuickFilter>('all');
  const [selectedShoppingCardId, setSelectedShoppingCardId] = useState<string | null>(null);
  const [shoppingDrawerError, setShoppingDrawerError] = useState<string | null>(null);
  const mobileTab: 'inventory' | 'shopping' =
    props.activePanel !== undefined
      ? (props.activePanel === 'shopping' ? 'shopping' : 'inventory')
      : fallbackTab;
  const effectiveShoppingSearch = props.shoppingSearch ?? fallbackShoppingSearch;
  const updateShoppingSearch = props.setShoppingSearch ?? setFallbackShoppingSearch;

  const priorityRows = props.mobilePriorityRows;
  const priorityItemCount = priorityRows.length;
  const hasPriorityItems = priorityItemCount > 0;
  const stockedFoodCount = props.mobileFoodStockItems.filter((item) => !isPendingFoodStockItem(item)).length;
  const totalStockedCount = props.stockedIngredientCount + stockedFoodCount;
  const effectiveFoodSearch = props.appliedCatalogSearch ?? props.catalogSearch;
  const visibleFoodStockItems = useMemo(
    () =>
      filterUnifiedInventoryItems(props.mobileFoodStockItems, {
        source: 'food',
        entry: props.mobileInventoryEntryFilter,
        quick: props.mobileIngredientFilter,
        storage: props.mobileStorageFocus,
        search: effectiveFoodSearch,
      }),
    [
      effectiveFoodSearch,
      props.mobileFoodStockItems,
      props.mobileIngredientFilter,
      props.mobileInventoryEntryFilter,
      props.mobileStorageFocus,
    ]
  );
  const mobileInventoryItems = useMemo<MobileInventoryListItem[]>(
    () => [
      ...props.mobileCatalogSummaries.map((summary) => ({ type: 'ingredient' as const, summary })),
      ...visibleFoodStockItems.map((item) => ({ type: 'food' as const, item })),
    ],
    [props.mobileCatalogSummaries, visibleFoodStockItems]
  );
  const catalogPager = usePagedList({
    itemCount: mobileInventoryItems.length,
    resetKey: props.mobileCatalogResetKey,
  });
  const visibleMobileInventoryItems = mobileInventoryItems.slice(0, catalogPager.visibleCount);

  const urgentShoppingCount = useMemo(
    () => props.mobileShoppingCards.filter((card) => card.hasAttention).length,
    [props.mobileShoppingCards]
  );
  const seasoningShoppingCount = useMemo(
    () => props.mobileShoppingCards.filter((card) => card.linkedSummary && isSeasoningIngredient(card.linkedSummary.ingredient)).length,
    [props.mobileShoppingCards]
  );
  const regularShoppingCount = props.mobileShoppingCards.length - seasoningShoppingCount;

  const effectiveMobileShoppingFilter: MobileShoppingQuickFilter =
    (mobileShoppingFilter === 'urgent' && urgentShoppingCount === 0) ||
    (mobileShoppingFilter === 'regular' && regularShoppingCount === 0) ||
    (mobileShoppingFilter === 'seasoning' && seasoningShoppingCount === 0)
      ? 'all'
      : mobileShoppingFilter;

  const filteredMobileShoppingCards = useMemo(() => {
    const query = effectiveShoppingSearch.trim().toLowerCase();
    return props.mobileShoppingCards.filter((card) => {
      if (effectiveMobileShoppingFilter === 'urgent' && !card.hasAttention) return false;
      const isSeasoning = Boolean(card.linkedSummary && isSeasoningIngredient(card.linkedSummary.ingredient));
      if (effectiveMobileShoppingFilter === 'regular' && isSeasoning) return false;
      if (effectiveMobileShoppingFilter === 'seasoning' && !isSeasoning) return false;
      if (query) {
        return (
          card.searchText.toLowerCase().includes(query) ||
          card.title.toLowerCase().includes(query) ||
          card.reasonLabel.toLowerCase().includes(query)
        );
      }
      return true;
    });
  }, [effectiveMobileShoppingFilter, effectiveShoppingSearch, props.mobileShoppingCards]);

  const filteredMobileShoppingGroups = useMemo(
    () =>
      effectiveShoppingSearch.trim() || effectiveMobileShoppingFilter !== 'all'
        ? buildShoppingCardGroups(filteredMobileShoppingCards)
        : props.mobileShoppingGroups,
    [effectiveMobileShoppingFilter, effectiveShoppingSearch, filteredMobileShoppingCards, props.mobileShoppingGroups]
  );

  const hasMobileShoppingFilters = Boolean(effectiveShoppingSearch.trim()) || effectiveMobileShoppingFilter !== 'all';

  const selectedShoppingCard =
    selectedShoppingCardId
      ? props.mobileShoppingCards.find((card) => card.shoppingItem.id === selectedShoppingCardId) ?? null
      : null;

  function switchMobileTab(nextTab: 'inventory' | 'shopping') {
    setFallbackTab(nextTab);
    if (props.onSwitchPanel) {
      props.onSwitchPanel(nextTab === 'shopping' ? 'shopping' : 'catalog');
    }
    scrollMobileWorkspaceToTop();
  }

  function openShoppingCard(card: ShoppingCardViewModel) {
    setShoppingDrawerError(null);
    setSelectedShoppingCardId(card.shoppingItem.id);
  }

  function closeShoppingCard() {
    setShoppingDrawerError(null);
    setSelectedShoppingCardId(null);
  }

  function closeShoppingCardIfAllowed() {
    if (!props.isUpdatingShopping) {
      closeShoppingCard();
    }
  }

  function editShoppingCard(card: ShoppingCardViewModel) {
    closeShoppingCard();
    props.openShoppingOverlay({ shoppingItem: card.shoppingItem });
  }

  function restockShoppingCard(card: ShoppingCardViewModel) {
    closeShoppingCard();
    props.openInventoryFromShopping(card.shoppingItem);
  }

  async function markShoppingCardPurchasedOnly(card: ShoppingCardViewModel) {
    if (!props.onMarkShoppingPurchasedOnly) return;
    setShoppingDrawerError(null);
    try {
      await props.onMarkShoppingPurchasedOnly(card.shoppingItem);
      closeShoppingCard();
    } catch (reason) {
      setShoppingDrawerError(reason instanceof Error && reason.message ? reason.message : '标记已买失败，请稍后重试。');
    }
  }

  function getFoodStockExpiryLine(item: InventoryOverviewItem) {
    if (item.days_until_expiry == null) {
      return '未填写到期日';
    }
    if (item.days_until_expiry < 0) {
      return `已过期 ${Math.abs(item.days_until_expiry)} 天`;
    }
    if (item.days_until_expiry === 0) {
      return '今天到期';
    }
    return `${item.days_until_expiry} 天后到期`;
  }

  function handleMobileQuickFilterChange(nextFilter: MobileIngredientFilter) {
    props.setMobileIngredientFilter(nextFilter);
    props.setMobileStorageFocus('all');
    props.setMobileInventoryEntryFilter('all');
  }

  return (
    <section className="mobile-ingredient-page" aria-label="食材">
      <div className="mobile-ingredient-topbar">
        <div className="mobile-ingredient-brand">
          <span className="mobile-ingredient-logo">{props.renderIcon('logo')}</span>
          <span>
            <strong>Culina</strong>
            <small>家庭厨房工作台</small>
          </span>
        </div>
        <div className="mobile-ingredient-top-actions">
          {props.openOperationHistory ? (
            <button
              type="button"
              aria-label="库存变更记录"
              onClick={() => props.openOperationHistory?.()}
            >
              {props.renderIcon('clock')}
            </button>
          ) : null}
          <button type="button" aria-label="聚焦搜索" onClick={() => focusMobileIngredientSearch(mobileTab)}>
            {props.renderIcon('search')}
          </button>
          {props.notificationCenter ?? (
            <button
              type="button"
              aria-label="查看食材提醒"
              onClick={() => {
                if (mobileTab !== 'inventory') switchMobileTab('inventory');
                handleMobileQuickFilterChange('alerted');
                scrollMobileSectionIntoView('mobile-ingredient-library');
              }}
            >
              {props.renderIcon('bell')}
              {props.allAlertsCount > 0 && <i aria-hidden="true" />}
            </button>
          )}
        </div>
      </div>

      <header className="mobile-ingredient-hero">
        <div className="mobile-ingredient-hero-head">
          <h1>食材</h1>
        </div>
      </header>

      <div className="mobile-ingredient-mode-bar">
        <div className="mobile-ingredient-mode-switch" role="tablist" aria-label="切换家里库存与待买清单">
          <button
            type="button"
            role="tab"
            id="mobile-ingredient-tab-inventory"
            aria-selected={mobileTab === 'inventory'}
            aria-controls="mobile-ingredient-panel-inventory"
            className={mobileTab === 'inventory' ? 'mobile-ingredient-mode-btn is-active' : 'mobile-ingredient-mode-btn'}
            onClick={() => switchMobileTab('inventory')}
          >
            {props.renderIcon('stocked')}
            <span>家里库存</span>
            <span className="mobile-ingredient-mode-count">{totalStockedCount}</span>
          </button>
          <button
            type="button"
            role="tab"
            id="mobile-ingredient-tab-shopping"
            aria-selected={mobileTab === 'shopping'}
            aria-controls="mobile-ingredient-shopping"
            className={
              mobileTab === 'shopping'
                ? 'mobile-ingredient-mode-btn is-shopping is-active'
                : 'mobile-ingredient-mode-btn is-shopping'
            }
            onClick={() => switchMobileTab('shopping')}
          >
            {props.renderIcon('shopping')}
            <span>待买清单</span>
            <span
              className={
                props.pendingShoppingCount > 0
                  ? 'mobile-ingredient-mode-count is-shopping-badge'
                  : 'mobile-ingredient-mode-count'
              }
            >
              {props.pendingShoppingCount}
            </span>
          </button>
        </div>
      </div>

      {mobileTab === 'inventory' ? (
        <div
          id="mobile-ingredient-panel-inventory"
          className="mobile-ingredient-tab-pane"
          role="tabpanel"
          aria-labelledby="mobile-ingredient-tab-inventory"
        >
          <section className="mobile-ingredient-workbench" aria-label="食材概览与快捷操作">
            <div className="mobile-ingredient-metrics" aria-label="食材摘要">
              <button
                type="button"
                className="metric-btn tone-stocked"
                onClick={() => {
                  props.setMobileInventoryEntryFilter('stocked');
                  props.setMobileIngredientFilter('all');
                  props.setMobileStorageFocus('all');
                  scrollMobileSectionIntoView('mobile-ingredient-inventory-filter');
                }}
              >
                <span className="metric-btn-val">
                  <span className="metric-btn-dot" aria-hidden="true" />
                  <strong>{totalStockedCount}</strong>
                </span>
                <span className="metric-btn-label">有库存</span>
              </button>
              <button
                type="button"
                className={props.allAlertsCount > 0 ? 'metric-btn tone-alert has-alert' : 'metric-btn tone-alert'}
                onClick={() => {
                  handleMobileQuickFilterChange('alerted');
                  scrollMobileSectionIntoView('mobile-ingredient-library');
                }}
              >
                <span className="metric-btn-val">
                  <span className="metric-btn-dot" aria-hidden="true" />
                  <strong>{props.allAlertsCount}</strong>
                </span>
                <span className="metric-btn-label">提醒</span>
              </button>
              <button
                type="button"
                className="metric-btn tone-shopping"
                aria-label={`查看待买清单，共 ${props.pendingShoppingCount} 项`}
                onClick={() => switchMobileTab('shopping')}
              >
                <span className="metric-btn-val">
                  <span className="metric-btn-dot" aria-hidden="true" />
                  <strong>{props.pendingShoppingCount}</strong>
                </span>
                <span className="metric-btn-label">
                  待买 <span className="metric-btn-chevron" aria-hidden="true">›</span>
                </span>
              </button>
            </div>
            <div className="mobile-ingredient-actions">
              {props.openReconciliation ? (
                <button
                  className="mobile-ingredient-primary"
                  type="button"
                  onClick={() => props.openReconciliation?.({ scope: 'suggested' })}
                >
                  {props.renderIcon('stocked')}
                  快速盘点
                </button>
              ) : null}
              <button
                className={props.openReconciliation ? 'mobile-ingredient-secondary' : 'mobile-ingredient-primary'}
                type="button"
                onClick={() => props.openInventoryOverlay()}
              >
                {props.renderIcon('plus')}
                快速入库
              </button>
              <button className="mobile-ingredient-secondary" type="button" onClick={() => props.openShoppingOverlay()}>
                {props.renderIcon('shopping')}
                加采购
              </button>
            </div>
          </section>

          {props.operationBanner ? (
            <div className="mobile-ingredient-operation-banner">
              {props.operationBanner}
            </div>
          ) : null}

      <section
        id="mobile-ingredient-priority"
        className="mobile-ingredient-panel"
        tabIndex={-1}
        aria-label="今天需要处理"
      >
        <div className="mobile-ingredient-section-head">
          {props.foodsReadError ? (
            <h2>今天需要处理 <span>暂未确认</span></h2>
          ) : (
            <h2>今天需要处理 <span>{priorityItemCount} 项</span></h2>
          )}
          {props.foodsReadError && props.onRetryFoodsRead ? (
            <button type="button" onClick={props.onRetryFoodsRead}>
              重试加载
            </button>
          ) : null}
        </div>
        {props.foodsReadError ? (
          <div className="mobile-ingredient-empty" role="alert">
            <strong>成品提醒读取失败</strong>
            <span>当前可能缺少成品临期或补货提醒，请重试加载。</span>
          </div>
        ) : null}
        {hasPriorityItems ? (
          <div className="mobile-ingredient-priority-scroller">
            {priorityRows.map((row) => {
              const group = row.group;
              const summary = row.summary;
              const food = row.food ?? null;
              const isFood = getActionGroupTargetType(group) === 'food';
              const targetName = getActionGroupTargetName(group);
              const imageUrl = isFood
                ? resolveMediaUrl(food?.images?.[0], 'card')
                : summary
                  ? resolveMediaUrl(summary.ingredient.image, 'card')
                  : null;
              const imageSrcSet = isFood
                ? (food?.images?.[0] ? buildMediaSrcSet(food.images[0]) : undefined)
                : summary
                  ? buildMediaSrcSet(summary.ingredient.image)
                  : undefined;
              const status = buildPriorityGroupStatus(group);
              const primaryLabel = getPriorityGroupPrimaryLabel(group);
              return (
                <article key={group.id} className={`mobile-ingredient-priority-card tone-${status.tone}`} data-action-group-id={group.id} data-action-group-kind={group.kind}>
                  <button
                    className="mobile-ingredient-priority-cover"
                    type="button"
                    aria-label={
                      isFood
                        ? group.kind === 'low_stock'
                          ? `为${targetName}加入采购清单`
                          : `处理${targetName}的到期提醒`
                        : `查看${targetName}详情`
                    }
                    onClick={() => {
                      if (isFood) {
                        if (group.kind === 'low_stock' && group.foodId) {
                          props.openFoodShopping(group.foodId);
                        } else {
                          props.openDestroyExpiredOverlay(group.id);
                        }
                        return;
                      }
                      props.openDetailView(group.ingredientId);
                    }}
                  >
                    <MediaWithPlaceholder
                      src={imageUrl}
                      srcSet={imageSrcSet}
                      sizes={buildMediaSizes('card')}
                      alt={targetName}
                      category={isFood ? food?.category : summary?.ingredient.category}
                    />
                  </button>
                  <div className="mobile-ingredient-priority-body">
                    <div className="mobile-ingredient-card-head">
                      <h3>{targetName}</h3>
                      <span>{status.label}</span>
                    </div>
                    <p>{group.detail}</p>
                    <div className="mobile-ingredient-meta-row">
                      <span>
                        {isFood
                          ? (group.kind === 'expiry'
                              ? group.storageLocations[0] || food?.default_storage || food?.storage_location || '成品'
                              : food?.default_storage || food?.storage_location || '成品')
                          : group.kind === 'expiry'
                            ? group.storageLocations[0] || summary?.primaryStorage || '库存'
                            : summary?.primaryStorage || '库存'}
                      </span>
                      <span>
                        {group.kind === 'expiry'
                          ? group.quantityLabels.join(' · ') || (summary ? props.buildInventorySummaryLine(summary) : '')
                          : summary
                            ? props.buildInventorySummaryLine(summary)
                            : `${group.availableQuantity} ${group.unit}`}
                      </span>
                    </div>
                    <div className="mobile-ingredient-card-actions">
                      {group.kind === 'low_stock' ? (
                        <>
                          <button
                            className={`mobile-ingredient-card-cta ${status.tone === 'danger' ? 'mobile-ingredient-card-cta-danger' : 'mobile-ingredient-card-cta-warning'} compact`}
                            type="button"
                            onClick={() => {
                              if (isFood && group.foodId) {
                                props.openFoodShopping(group.foodId);
                                return;
                              }
                              if (!summary) {
                                props.openDetailView(group.ingredientId);
                                return;
                              }
                              props.openShoppingOverlay({
                                ingredient: summary.ingredient,
                                reason: row.shoppingBinding?.reason ?? '库存不足',
                              });
                            }}
                          >
                            {compactMobileActionLabel(primaryLabel)}
                          </button>
                          {!isFood ? (
                            <button type="button" onClick={() => props.openDetailView(group.ingredientId)}>
                              详情
                            </button>
                          ) : null}
                        </>
                      ) : (
                        <>
                          <button
                            className={`mobile-ingredient-card-cta ${status.tone === 'danger' ? 'mobile-ingredient-card-cta-danger' : 'mobile-ingredient-card-cta-warning'} compact`}
                            type="button"
                            onClick={() => {
                              if (isFood) {
                                props.openDestroyExpiredOverlay(group.id);
                                return;
                              }
                              props.openDestroyExpiredOverlay(group.ingredientId);
                            }}
                          >
                            {compactMobileActionLabel(primaryLabel)}
                          </button>
                          {!isFood ? (
                            <button type="button" onClick={() => props.openDetailView(group.ingredientId)}>
                              详情
                            </button>
                          ) : null}
                        </>
                      )}
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        ) : (
          <div className="mobile-ingredient-empty">
            <strong>当前没有需要优先处理的食材</strong>
            <span>可以继续浏览库存，或为常用食材加入库存。</span>
          </div>
        )}
      </section>

      <section className="mobile-ingredient-panel">
        <div className="mobile-ingredient-section-head">
          <h2>按位置看库存</h2>
          <button
            type="button"
            onClick={() => {
              props.setMobileStorageFocus('all');
              props.setMobileIngredientFilter('all');
              props.setMobileInventoryEntryFilter('all');
            }}
          >
            全部
            {props.renderIcon('reset')}
          </button>
        </div>
        <div className="mobile-ingredient-storage-row" aria-label="库存位置">
          {props.mobileStorageCards.map((item) => (
            <button
              key={item.key}
              className={props.mobileStorageFocus === item.key ? `active tone-${item.tone}` : `tone-${item.tone}`}
              type="button"
              onClick={() => {
                const isSelecting = props.mobileStorageFocus !== item.key;
                props.setMobileStorageFocus((current) =>
                  current === item.key ? 'all' : (item.key as InventoryStorageFocus)
                );
                if (isSelecting) {
                  scrollMobileSectionIntoView('mobile-ingredient-library');
                }
              }}
            >
              <span>{props.renderStorageIllustration(item.key)}</span>
              <strong>{item.label}</strong>
              <small>{item.ingredientCount} 种 · {item.alertCount} 提醒</small>
            </button>
          ))}
        </div>
      </section>

      <div id="mobile-ingredient-inventory-filter" className="mobile-ingredient-inventory-status-filter">
        <OptionChipGroup
          ariaLabel="库存筛选"
          value={props.mobileInventoryEntryFilter}
          options={MOBILE_INVENTORY_ENTRY_FILTER_OPTIONS}
          size="large"
          className="mobile-ingredient-chip-group"
          onChange={props.setMobileInventoryEntryFilter}
        />
      </div>

      <section id="mobile-ingredient-library" className="mobile-ingredient-panel mobile-ingredient-library">
        <div className="mobile-ingredient-section-head">
          <h2>
            库存
            {mobileInventoryItems.length > 0 && (
              <>
                {' '}
                <span>{catalogPager.visibleCount}/{mobileInventoryItems.length}</span>
              </>
            )}
          </h2>
          <button
            type="button"
            onClick={
              props.mobileHasCatalogFilters
                ? () => {
                    props.setCatalogSearch('');
                    props.setMobileIngredientFilter('all');
                    props.setMobileInventoryEntryFilter('all');
                    props.setMobileStorageFocus('all');
                  }
                : props.openCreateView
            }
          >
            {props.mobileHasCatalogFilters ? '清除筛选' : '新增'}
            {props.renderIcon(props.mobileHasCatalogFilters ? 'reset' : 'plus')}
          </button>
        </div>
        <div className="mobile-ingredient-library-filters">
          <SearchField
            className="mobile-ingredient-search"
            inputId="mobile-ingredient-search"
            leadingIcon={props.renderIcon('search')}
            ariaLabel="搜索库存"
            placeholder="搜索食材、成品、分类或位置"
            value={props.catalogSearch}
            loading={Boolean(props.catalogSearch.trim()) && Boolean(props.isCatalogSearchFetching)}
            onChange={props.setCatalogSearch}
            onCompositionStart={props.onCatalogSearchCompositionStart}
            onCompositionEnd={props.onCatalogSearchCompositionEnd}
          />
          <OptionChipGroup
            ariaLabel="库存快捷筛选"
            value={props.mobileIngredientFilter}
            options={MOBILE_INVENTORY_QUICK_FILTER_OPTIONS}
            size="large"
            scrollable
            className="mobile-ingredient-chip-group mobile-ingredient-inventory-quick-filter"
            onChange={handleMobileQuickFilterChange}
          />
        </div>
        {props.catalogSearchError ? (
          <div className="dashboard-inline-feedback" role="alert">
            <span>搜索失败，当前显示已加载的本地内容。</span>
            {props.onRetryCatalogSearch ? (
              <ActionButton type="button" tone="secondary" size="compact" onClick={props.onRetryCatalogSearch}>
                重试搜索
              </ActionButton>
            ) : null}
          </div>
        ) : null}
        {props.inventoryOverviewError ? (
          <div className="dashboard-inline-feedback" role="alert">
            <span>成品库存读取失败，当前仅显示食材库存。</span>
            {props.onRetryInventoryOverview ? (
              <ActionButton type="button" tone="secondary" size="compact" onClick={props.onRetryInventoryOverview}>
                重试加载
              </ActionButton>
            ) : null}
          </div>
        ) : null}
        {(props.ingredientsReadError || props.inventoryReadError) && mobileInventoryItems.length > 0 ? (
          <div className="dashboard-inline-feedback" role="alert">
            <span>食材或库存同步失败，当前显示已加载的本地内容。</span>
            {props.onRetryWorkspaceRead ? (
              <ActionButton type="button" tone="secondary" size="compact" onClick={props.onRetryWorkspaceRead}>
                重试加载
              </ActionButton>
            ) : null}
          </div>
        ) : null}
        {mobileInventoryItems.length > 0 ? (
          <>
            <div className="mobile-ingredient-library-list" aria-label="库存列表">
              <div className="mobile-ingredient-library-grid">
                {visibleMobileInventoryItems.map((inventoryItem) => {
                    if (inventoryItem.type === 'food') {
                      const item = inventoryItem.item;
                      const isPending = isPendingFoodStockItem(item);
                      const shouldShowFoodShoppingAction = isPending;
                      const imageUrl = resolveMediaUrl(item.image, 'card');
                      return (
                        <article key={item.id} className={`mobile-ingredient-library-card mobile-ingredient-food-card tone-${item.tone}${isPending ? ' is-pending' : ''}`}>
                          <button className="mobile-ingredient-library-cover" type="button" onClick={() => props.openFoodStockEditor(item.source_id, item)}>
                            <MediaWithPlaceholder
                              src={imageUrl}
                              srcSet={buildMediaSrcSet(item.image)}
                              sizes={buildMediaSizes('card')}
                              alt={item.title}
                              category={item.category}
                              emptyLabel="成品图片"
                              showLabel={false}
                            />
                            <span>成品</span>
                          </button>
                          <div className="mobile-ingredient-library-body">
                            <h3>{item.title}</h3>
                            <p>{item.category || '未分类'} · {item.storage_location || '常温'}</p>
                            <div className="mobile-ingredient-meta-row">
                              <span>{item.quantity_label}</span>
                            <span>{isPending ? '待补充' : getFoodStockExpiryLine(item)}</span>
                            </div>
                            <div className="mobile-ingredient-library-actions">
                              {!isPending ? (
                                <button
                                  className={
                                    item.tone === 'danger' || item.tone === 'warning'
                                      ? 'mobile-ingredient-card-cta mobile-ingredient-card-cta-warning'
                                      : 'mobile-ingredient-card-cta mobile-ingredient-card-cta-soft'
                                  }
                                  type="button"
                                  onClick={() => props.openFoodStockMeal(item.source_id, item)}
                                >
                                  扣减
                                </button>
                              ) : null}
                              <button
                                className={
                                  isPending
                                    ? 'mobile-ingredient-card-cta mobile-ingredient-card-cta-soft mobile-ingredient-food-action-primary'
                                    : 'mobile-ingredient-food-action-secondary'
                                }
                                type="button"
                                onClick={() => props.openFoodStockEditor(item.source_id, item)}
                              >
                                  补库存
                              </button>
                              {shouldShowFoodShoppingAction ? (
                                <button
                                  className="mobile-ingredient-food-action-secondary"
                                  type="button"
                                  onClick={() => props.openFoodShopping(item.source_id)}
                                >
                                加采购
                                </button>
                              ) : null}
                            </div>
                          </div>
                        </article>
                      );
                    }

                    const summary = inventoryItem.summary;
                    const isArchived = Boolean(summary.ingredient.archived_at);
                    const imageUrl = resolveMediaUrl(summary.ingredient.image, 'card');
                    const status = props.buildCatalogStatus(summary);
                    const inventorySummaryLine = props.buildInventorySummaryLine(summary);
                    const cardTags = buildMobileIngredientCardTags({
                      isArchived,
                      statusLabel: status.label,
                      inventorySummaryLine,
                      confirmationLabel: summary.confirmationLabel,
                    });
                    const canConsume = !isArchived && tracksIngredientQuantity(summary.ingredient) && summary.availableInventoryItems.length > 0;
                    const canDestroyExpired = !isArchived && props.countDisposableExpiredItems(summary) > 0;
                    return (
                      <article key={summary.ingredient.id} className={`mobile-ingredient-library-card tone-${status.tone}`}>
                        <button className="mobile-ingredient-library-cover" type="button" onClick={() => props.openDetailView(summary.ingredient.id)}>
                          <MediaWithPlaceholder
                            src={imageUrl}
                            srcSet={buildMediaSrcSet(summary.ingredient.image)}
                            sizes={buildMediaSizes('card')}
                            alt={summary.ingredient.name}
                            category={summary.ingredient.category}
                          />
                          {isArchived ? <span>已归档</span> : summary.alerts.length > 0 ? <span>{summary.alerts.length} 提醒</span> : null}
                        </button>
                        <div className="mobile-ingredient-library-body">
                          <h3>{summary.ingredient.name}</h3>
                          <p>{summary.ingredient.category || '未分类'} · {summary.primaryStorage}</p>
                          <div className="mobile-ingredient-meta-row">
                            <span title={isArchived ? '已归档' : status.label}>{cardTags.statusTag}</span>
                            {cardTags.quantityTag ? (
                              <span title={inventorySummaryLine}>{cardTags.quantityTag}</span>
                            ) : null}
                            {cardTags.confirmationTag ? (
                              <span
                                className={`inventory-maintenance-chip is-confirmation is-${summary.confirmationTone}`}
                                title={
                                  summary.lastConfirmedAt
                                    ? `上次确认 ${summary.lastConfirmedAt.slice(0, 10)}`
                                    : '未确认'
                                }
                              >
                                {cardTags.confirmationTag}
                              </span>
                            ) : null}
                          </div>
                          <div className="mobile-ingredient-library-actions">
                            {isArchived ? (
                              <button
                                className="mobile-ingredient-card-cta mobile-ingredient-card-cta-soft"
                                type="button"
                                onClick={() => props.openDetailView(summary.ingredient.id)}
                              >
                                查看详情 / 恢复
                              </button>
                            ) : canDestroyExpired ? (
                              <>
                                <button
                                  className="mobile-ingredient-card-cta mobile-ingredient-card-cta-warning"
                                  type="button"
                                  onClick={() => props.openDestroyExpiredOverlay(summary.ingredient.id)}
                                >
                                  处理过期
                                </button>
                                <button
                                  type="button"
                                  onClick={() => props.openDetailView(summary.ingredient.id)}
                                >
                                  详情
                                </button>
                              </>
                            ) : canConsume ? (
                              <>
                                <button
                                  className={
                                    status.tone === 'warning'
                                      ? 'mobile-ingredient-card-cta mobile-ingredient-card-cta-warning'
                                      : 'mobile-ingredient-card-cta mobile-ingredient-card-cta-soft'
                                  }
                                  type="button"
                                  onClick={() => props.openConsumeOverlay(summary.ingredient.id)}
                                >
                                  记用量
                                </button>
                                <button
                                  type="button"
                                  onClick={() => props.openInventoryOverlay(summary.ingredient.id)}
                                >
                                  补货
                                </button>
                              </>
                            ) : (
                              <>
                                <button
                                  className={
                                    status.tone === 'warning'
                                      ? 'mobile-ingredient-card-cta mobile-ingredient-card-cta-warning'
                                      : 'mobile-ingredient-card-cta mobile-ingredient-card-cta-soft'
                                  }
                                  type="button"
                                  onClick={() => props.openInventoryOverlay(summary.ingredient.id)}
                                >
                                  {summary.inventoryItems.length > 0 ? '补货' : '加库存'}
                                </button>
                                <button
                                  type="button"
                                  onClick={() =>
                                    props.openShoppingOverlay({
                                      ingredient: summary.ingredient,
                                      reason: props.buildShoppingReason(summary),
                                    })
                                  }
                                >
                                  加采购
                                </button>
                              </>
                            )}
                          </div>
                        </div>
                      </article>
                    );
                })}
              </div>
              <div className="paged-list-status" ref={catalogPager.sentinelRef}>
                {catalogPager.isLoadingMore ? (
                  <span role="status">正在加载更多…</span>
                ) : catalogPager.hasMore ? (
                  <button className="paged-list-load-more" type="button" onClick={catalogPager.loadMore}>
                    加载更多
                  </button>
                ) : (
                  <span>已显示全部 {mobileInventoryItems.length} 项</span>
                )}
              </div>
            </div>
          </>
        ) : (props.ingredientsReadError || props.inventoryReadError) ? (
          <StateBlock
            status="error"
            title="库存读取失败"
            description="请检查网络连接后重试加载食材和库存。"
            actionLabel={props.onRetryWorkspaceRead ? '重试加载' : undefined}
            onAction={props.onRetryWorkspaceRead}
          />
        ) : (
          <div className="mobile-ingredient-empty">
            {(() => {
              const isLibraryCompletelyEmpty =
                props.summariesCount === 0 && props.mobileFoodStockItems.length === 0;
              return (
                <>
                  <strong>{isLibraryCompletelyEmpty ? '还没有库存' : '没有匹配的库存'}</strong>
                  <span>
                    {isLibraryCompletelyEmpty
                      ? '先新增常用食材，后续补货、记录用量和采购都会更快。'
                      : '换个关键词或清空筛选后再试。'}
                  </span>
                  <button
                    type="button"
                    onClick={
                      isLibraryCompletelyEmpty
                        ? props.openCreateView
                        : () => {
                            props.setCatalogSearch('');
                            props.setMobileIngredientFilter('all');
                            props.setMobileInventoryEntryFilter('all');
                            props.setMobileStorageFocus('all');
                          }
                    }
                  >
                    {isLibraryCompletelyEmpty ? '新增食材' : '清空筛选'}
                  </button>
                </>
              );
            })()}
          </div>
        )}
      </section>
        </div>
      ) : (
        <section
          id="mobile-ingredient-shopping"
          className="mobile-ingredient-tab-pane mobile-shopping-workspace"
          role="tabpanel"
          aria-labelledby="mobile-ingredient-tab-shopping"
        >
          {props.operationBanner ? (
            <div className="mobile-ingredient-operation-banner">
              {props.operationBanner}
            </div>
          ) : null}
          {props.shoppingReadError && props.mobileShoppingCards.length > 0 ? (
            <div className="dashboard-inline-feedback" role="alert">
              <span>采购清单同步失败，当前显示上次已加载的内容。</span>
              {props.onRetryWorkspaceRead ? (
                <ActionButton type="button" tone="secondary" size="compact" onClick={props.onRetryWorkspaceRead}>
                  重试加载
                </ActionButton>
              ) : null}
            </div>
          ) : null}

          {props.mobileShoppingCards.length > 0 ? (
            <>
              <section className="mobile-shopping-hero-card" aria-label="待买摘要与操作">
                <div className="mobile-shopping-hero-head">
                  <h2>共 {props.pendingShoppingCount} 项待买</h2>
                  <div className="mobile-shopping-hero-chips">
                    {urgentShoppingCount > 0 ? (
                      <span className="mobile-shopping-stat-chip is-urgent">{urgentShoppingCount} 项优先购买</span>
                    ) : null}
                    {regularShoppingCount > 0 && seasoningShoppingCount > 0 ? (
                      <span className="mobile-shopping-stat-chip is-calm">
                        普通 {regularShoppingCount} · 调料 {seasoningShoppingCount}
                      </span>
                    ) : null}
                  </div>
                </div>
                <div className="mobile-shopping-cta-row">
                  {props.openShoppingIntake ? (
                    <button
                      type="button"
                      className="mobile-shopping-cta-btn is-primary"
                      onClick={() => props.openShoppingIntake?.()}
                    >
                      {props.renderIcon('check')}
                      <span>记录本次购买</span>
                    </button>
                  ) : null}
                  <button
                    type="button"
                    className={
                      props.openShoppingIntake
                        ? 'mobile-shopping-cta-btn is-secondary'
                        : 'mobile-shopping-cta-btn is-primary'
                    }
                    onClick={() => props.openShoppingOverlay()}
                  >
                    {props.renderIcon('plus')}
                    <span>新增待买</span>
                  </button>
                </div>
              </section>

              <div className="mobile-shopping-tools">
                <SearchField
                  className="mobile-shopping-search"
                  inputId="mobile-shopping-search"
                  leadingIcon={props.renderIcon('search')}
                  ariaLabel="搜索待买清单"
                  placeholder="搜索待买食材、原因或菜谱"
                  value={effectiveShoppingSearch}
                  onChange={updateShoppingSearch}
                />
                <ScrollFadeStrip scrollerClassName="mobile-shopping-filter-pills" role="group" aria-label="待买快捷筛选">
                  <button
                    type="button"
                    aria-pressed={effectiveMobileShoppingFilter === 'all'}
                    className={effectiveMobileShoppingFilter === 'all' ? 'mobile-shopping-filter-pill is-active' : 'mobile-shopping-filter-pill'}
                    onClick={() => setMobileShoppingFilter('all')}
                  >
                    <span>全部</span>
                    <span className="mobile-shopping-filter-num">{props.mobileShoppingCards.length}</span>
                  </button>
                  {urgentShoppingCount > 0 ? (
                    <button
                      type="button"
                      aria-pressed={effectiveMobileShoppingFilter === 'urgent'}
                      className={effectiveMobileShoppingFilter === 'urgent' ? 'mobile-shopping-filter-pill is-active' : 'mobile-shopping-filter-pill'}
                      onClick={() => setMobileShoppingFilter((current) => (current === 'urgent' ? 'all' : 'urgent'))}
                    >
                      <span>优先购买</span>
                      <span className="mobile-shopping-filter-num">{urgentShoppingCount}</span>
                    </button>
                  ) : null}
                  {regularShoppingCount > 0 ? (
                    <button
                      type="button"
                      aria-pressed={effectiveMobileShoppingFilter === 'regular'}
                      className={effectiveMobileShoppingFilter === 'regular' ? 'mobile-shopping-filter-pill is-active' : 'mobile-shopping-filter-pill'}
                      onClick={() => setMobileShoppingFilter((current) => (current === 'regular' ? 'all' : 'regular'))}
                    >
                      <span>普通食材</span>
                      <span className="mobile-shopping-filter-num">{regularShoppingCount}</span>
                    </button>
                  ) : null}
                  {seasoningShoppingCount > 0 ? (
                    <button
                      type="button"
                      aria-pressed={effectiveMobileShoppingFilter === 'seasoning'}
                      className={effectiveMobileShoppingFilter === 'seasoning' ? 'mobile-shopping-filter-pill is-active' : 'mobile-shopping-filter-pill'}
                      onClick={() => setMobileShoppingFilter((current) => (current === 'seasoning' ? 'all' : 'seasoning'))}
                    >
                      <span>调料常备</span>
                      <span className="mobile-shopping-filter-num">{seasoningShoppingCount}</span>
                    </button>
                  ) : null}
                </ScrollFadeStrip>
              </div>

              {filteredMobileShoppingGroups.length > 0 ? (
                <div className="mobile-ingredient-shopping-list">
                  {filteredMobileShoppingGroups.map((group) => (
                    <section key={group.key} className={`mobile-ingredient-shopping-group group-${group.key}`}>
                      <div className="mobile-ingredient-shopping-group-head">
                        <strong>{group.title}</strong>
                        <span>{group.cards.length} 项</span>
                      </div>
                      <div className="mobile-ingredient-shopping-group-card">
                        {group.cards.map((card) => {
                          const shoppingImage = card.linkedSummary?.ingredient.image ?? card.linkedFood?.images?.[0] ?? null;
                          const imageUrl = resolveMediaUrl(shoppingImage, 'thumb');
                          return (
                            <article
                              key={card.shoppingItem.id}
                              className={`mobile-ingredient-shopping-card tone-${card.statusTone}`}
                            >
                              <button
                                type="button"
                                className="mobile-ingredient-shopping-card-trigger"
                                aria-label={`查看待买内容：${card.title}`}
                                onClick={() => openShoppingCard(card)}
                              >
                                <span className={`mobile-ingredient-shopping-cover tone-${card.statusTone}`}>
                                  <MediaWithPlaceholder
                                    src={imageUrl}
                                    srcSet={buildMediaSrcSet(shoppingImage)}
                                    sizes={buildMediaSizes('thumb')}
                                    alt={card.title}
                                    category={card.linkedSummary?.ingredient.category ?? card.linkedFood?.category}
                                  />
                                </span>
                                <span className="mobile-ingredient-shopping-copy">
                                  <span className="mobile-shopping-title-row">
                                    <strong>{card.title}</strong>
                                    <span className="mobile-shopping-qty-pill">{card.quantityLabel}</span>
                                  </span>
                                  <span className="mobile-shopping-sub-row">
                                    <span className={`mobile-shopping-dot tone-${card.statusTone}`} aria-hidden="true" />
                                    <small>{card.reasonLabel}</small>
                                  </span>
                                </span>
                              </button>
                              <button
                                type="button"
                                className="mobile-ingredient-shopping-card-action"
                                disabled={props.isUpdatingShopping || props.isCreatingInventory}
                                onClick={() => props.openInventoryFromShopping(card.shoppingItem)}
                              >
                                加库存
                              </button>
                            </article>
                          );
                        })}
                      </div>
                    </section>
                  ))}
                </div>
              ) : (
                <div className="mobile-shopping-empty-card">
                  <strong>没有匹配的待买项</strong>
                  <span>换个关键词或清空当前筛选后再试。</span>
                  {hasMobileShoppingFilters ? (
                    <div className="mobile-shopping-empty-actions">
                      <button
                        type="button"
                        className="mobile-shopping-cta-btn is-secondary"
                        onClick={() => {
                          updateShoppingSearch('');
                          setMobileShoppingFilter('all');
                        }}
                      >
                        清空筛选
                      </button>
                    </div>
                  ) : null}
                </div>
              )}
            </>
          ) : props.shoppingReadError ? (
            <StateBlock
              status="error"
              title="采购清单读取失败"
              description="请检查网络连接后重试加载采购清单。"
              actionLabel={props.onRetryWorkspaceRead ? '重试加载' : undefined}
              onAction={props.onRetryWorkspaceRead}
            />
          ) : (
            <div className="mobile-shopping-empty-card">
              <span className="mobile-shopping-empty-icon" aria-hidden="true">
                {props.renderIcon('check')}
              </span>
              <strong>当前没有待买内容</strong>
              <span>家里常备食材都齐啦。可以手动添加想买的食材，或切回「家里库存」从低库存一键补货。</span>
              <div className="mobile-shopping-empty-actions">
                <button
                  type="button"
                  className="mobile-shopping-cta-btn is-primary"
                  onClick={() => props.openShoppingOverlay()}
                >
                  {props.renderIcon('plus')}
                  <span>新增待买</span>
                </button>
                <button
                  type="button"
                  className="mobile-shopping-cta-btn is-secondary"
                  onClick={() => switchMobileTab('inventory')}
                >
                  去看家里库存
                </button>
              </div>
            </div>
          )}

          {((props.completedShoppingCards?.length ?? 0) > 0 || (props.doneShoppingTotalCount ?? 0) > 0) && props.onToggleCompletedShopping ? (
            <div className="mobile-ingredient-shopping-history">
              <div className="mobile-ingredient-shopping-history-bar">
                <button
                  type="button"
                  className="mobile-ingredient-shopping-history-toggle"
                  aria-expanded={Boolean(props.showCompletedShopping)}
                  onClick={props.onToggleCompletedShopping}
                >
                  <span>
                    已购买记录（{Math.max(props.completedShoppingCards?.length ?? 0, props.doneShoppingTotalCount ?? 0)} 项）
                  </span>
                  <span>{props.showCompletedShopping ? '收起' : '展开'}</span>
                </button>
                {props.onClearCompletedShopping ? (
                  <ActionButton
                    tone="secondary"
                    type="button"
                    className="mobile-ingredient-shopping-clear-btn"
                    disabled={Boolean(props.isUpdatingShopping || props.isClearingCompletedShopping)}
                    onClick={props.onClearCompletedShopping}
                  >
                    {props.isClearingCompletedShopping ? '清空中…' : '清空已购'}
                  </ActionButton>
                ) : null}
              </div>
              {props.showCompletedShopping ? (
                <div className="mobile-ingredient-shopping-history-list">
                  {(props.completedShoppingCards ?? []).map((card) => (
                    <article key={card.shoppingItem.id} className="mobile-ingredient-shopping-history-row">
                      <div className="mobile-ingredient-shopping-history-copy">
                        <strong>{card.title}</strong>
                        <small>{card.quantityLabel} · {card.reasonLabel}</small>
                      </div>
                      <div className="mobile-ingredient-shopping-history-actions">
                        <button
                          type="button"
                          disabled={props.isUpdatingShopping}
                          onClick={() => props.openShoppingOverlay({ shoppingItem: card.shoppingItem })}
                        >
                          编辑
                        </button>
                        {props.onRestoreShopping ? (
                          <button
                            type="button"
                            disabled={props.isUpdatingShopping}
                            onClick={() => void props.onRestoreShopping?.(card.shoppingItem)}
                          >
                            再次加入
                          </button>
                        ) : null}
                      </div>
                    </article>
                  ))}
                  {(props.hasMoreDoneShopping || props.isLoadingMoreDoneShopping || props.loadMoreDoneShoppingError) ? (
                    <div className="paged-list-status">
                      {props.loadMoreDoneShoppingError ? (
                        <p className="paged-list-error" role="alert">
                          {props.loadMoreDoneShoppingError}
                        </p>
                      ) : null}
                      {props.onLoadMoreDoneShopping ? (
                        <button
                          className="paged-list-load-more"
                          type="button"
                          aria-disabled={props.isLoadingMoreDoneShopping ? true : undefined}
                          aria-busy={props.isLoadingMoreDoneShopping ? true : undefined}
                          onClick={() => {
                            if (!props.isLoadingMoreDoneShopping) {
                              void props.onLoadMoreDoneShopping?.();
                            }
                          }}
                        >
                          {props.isLoadingMoreDoneShopping
                            ? '正在加载更多已完成采购…'
                            : props.loadMoreDoneShoppingError
                              ? '重试加载更多'
                              : '加载更多已完成采购'}
                        </button>
                      ) : null}
                      <span className="sr-only" role="status" aria-live="polite">
                        {props.isLoadingMoreDoneShopping ? '正在加载更多已完成采购…' : ''}
                      </span>
                    </div>
                  ) : null}
                </div>
              ) : null}
            </div>
          ) : null}
        </section>
      )}

      {selectedShoppingCard && (() => {
        const linkedSummary = selectedShoppingCard.linkedSummary;
        const linkedFood = selectedShoppingCard.linkedFood;
        const linkedMedia = linkedSummary?.ingredient.image ?? linkedFood?.images?.[0] ?? null;
        const linkedCategory = linkedSummary?.ingredient.category ?? linkedFood?.category;
        const drawerDescription = selectedShoppingCard.isLinked
          ? selectedShoppingCard.contextLine
          : '自由待买项 · 未关联食材';
        const statusBadgeLabel = selectedShoppingCard.isLinked ? selectedShoppingCard.statusLabel : '待购买';
        const topAlert = linkedSummary?.alerts[0] ?? null;
        const alertBannerText = topAlert ? (topAlert.detail || topAlert.title) : '';
        const secondFactLabel = linkedSummary ? '最近补货' : '默认单位';
        const secondFactValue = linkedSummary
          ? linkedSummary.latestPurchaseDate
            ? formatDate(linkedSummary.latestPurchaseDate)
            : '暂未记录'
          : linkedFood?.stock_unit || selectedShoppingCard.shoppingItem.unit || '份';
        const foodContextNote = linkedFood
          ? `买回后将直接补充「${linkedFood.name}」成品库存。`
          : '';

        return (
          <WorkspaceOverlayFrame
            rootClassName="ingredient-workspace-overlay-root mobile-ingredient-shopping-drawer-root"
            backdropClassName="mobile-ingredient-shopping-drawer-backdrop"
            closeOnBackdrop={!props.isUpdatingShopping}
            busy={Boolean(props.isUpdatingShopping)}
            onClose={closeShoppingCardIfAllowed}
          >
            <WorkspaceDrawer
              eyebrow={selectedShoppingCard.sourceLabel}
              title={selectedShoppingCard.title}
              description={drawerDescription}
              closeLabel="关闭"
              closeAriaLabel="关闭待买内容详情"
              className={`mobile-ingredient-shopping-drawer ui-operation-loading-host tone-${selectedShoppingCard.statusTone}`}
              busy={Boolean(props.isUpdatingShopping)}
              onClose={closeShoppingCardIfAllowed}
              footerActions={
                <div className="mobile-ingredient-shopping-drawer-actions">
                  <button
                    className="primary"
                    type="button"
                    disabled={props.isUpdatingShopping || props.isCreatingInventory}
                    onClick={() => restockShoppingCard(selectedShoppingCard)}
                  >
                    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <path d="M12 5v14" />
                      <path d="M5 12h14" />
                    </svg>
                    <span>买回并加库存</span>
                  </button>
                  {props.onMarkShoppingPurchasedOnly ? (
                    <button
                      type="button"
                      disabled={props.isUpdatingShopping}
                      onClick={() => void markShoppingCardPurchasedOnly(selectedShoppingCard)}
                    >
                      只标记已买
                    </button>
                  ) : null}
                  <button
                    type="button"
                    disabled={props.isUpdatingShopping}
                    onClick={() => editShoppingCard(selectedShoppingCard)}
                  >
                    修改
                  </button>
                </div>
              }
            >
              <OperationLoadingOverlay
                active={Boolean(props.isUpdatingShopping)}
                title="正在更新待买状态"
                description="请稍候，马上为你同步待买清单。"
              />

              <div className="mobile-ingredient-shopping-drawer-content">
                {shoppingDrawerError ? (
                  <div className="ingredient-overlay-inline-error" role="alert">
                    {shoppingDrawerError}
                  </div>
                ) : null}

                <div
                  className={
                    selectedShoppingCard.isLinked
                      ? 'mobile-ingredient-shopping-drawer-plan'
                      : 'mobile-ingredient-shopping-drawer-plan is-freeform'
                  }
                >
                  {selectedShoppingCard.isLinked ? (
                    <span className="mobile-ingredient-shopping-drawer-cover">
                      <MediaWithPlaceholder
                        src={resolveMediaUrl(linkedMedia, 'thumb')}
                        srcSet={buildMediaSrcSet(linkedMedia)}
                        sizes={buildMediaSizes('thumb')}
                        alt={selectedShoppingCard.title}
                        category={linkedCategory}
                      />
                    </span>
                  ) : null}
                  <div className="mobile-ingredient-shopping-drawer-plan-copy">
                    <span className="mobile-ingredient-shopping-drawer-plan-kicker">计划购买</span>
                    <strong className="mobile-ingredient-shopping-drawer-plan-qty">
                      {selectedShoppingCard.quantityLabel}
                    </strong>
                    {selectedShoppingCard.reasonLabel ? (
                      <span className="mobile-ingredient-shopping-drawer-plan-reason">
                        {selectedShoppingCard.reasonLabel}
                      </span>
                    ) : null}
                  </div>
                  <span
                    className={`mobile-ingredient-shopping-drawer-status-pill tone-${selectedShoppingCard.statusTone}`}
                  >
                    <span className="mobile-ingredient-shopping-drawer-status-dot" aria-hidden="true" />
                    <span>{statusBadgeLabel}</span>
                  </span>
                </div>

                {selectedShoppingCard.isLinked ? (
                  <div className="mobile-ingredient-shopping-drawer-inventory">
                    {alertBannerText ? (
                      <div
                        className={`mobile-ingredient-shopping-drawer-alert tone-${selectedShoppingCard.statusTone}`}
                      >
                        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                          <circle cx="12" cy="12" r="9" />
                          <path d="M12 8v4" />
                          <path d="M12 16h.01" />
                        </svg>
                        <span>{alertBannerText}</span>
                      </div>
                    ) : null}

                    <div className="mobile-ingredient-shopping-drawer-facts">
                      <div className="mobile-ingredient-shopping-drawer-fact">
                        <span>当前库存</span>
                        <strong>{selectedShoppingCard.inventoryLabel}</strong>
                      </div>
                      <div className="mobile-ingredient-shopping-drawer-fact">
                        <span>{secondFactLabel}</span>
                        <strong>{secondFactValue}</strong>
                      </div>
                    </div>

                    {foodContextNote ? (
                      <p className="mobile-ingredient-shopping-drawer-note">{foodContextNote}</p>
                    ) : null}

                    {linkedSummary ? (
                      <button
                        type="button"
                        className="mobile-ingredient-shopping-drawer-linked-entry"
                        disabled={props.isUpdatingShopping}
                        onClick={() => {
                          closeShoppingCard();
                          props.openDetailView(linkedSummary.ingredient.id);
                        }}
                      >
                        <span>查看「{linkedSummary.ingredient.name}」食材详情</span>
                        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                          <path d="M7 17 17 7" />
                          <path d="M8 7h9v9" />
                        </svg>
                      </button>
                    ) : null}
                  </div>
                ) : (
                  <div className="mobile-ingredient-shopping-drawer-freeform">
                    <strong>未关联食材库</strong>
                    <p>买回后点击「买回并加库存」可顺手绑定或新建食材；若属于日用品，直接点「只标记已买」即可。</p>
                  </div>
                )}
              </div>
            </WorkspaceDrawer>
          </WorkspaceOverlayFrame>
        );
      })()}
    </section>
  );
}

function isPendingFoodStockItem(item: InventoryOverviewItem) {
  return isPendingInventoryOverviewItem(item);
}
