import {
  createContext,
  useContext,
  useMemo,
  useState,
  type ComponentType,
  type CompositionEventHandler,
  type CSSProperties,
  type ReactNode,
  type RefObject,
} from 'react';
import type { Food, InventoryOverviewItem, ShoppingListItem } from '../../api/types';
import { getActionGroupTargetName } from '../../features/inventory/inventoryActionModel';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import {
  ActionButton,
  Badge,
  EmptyState,
  OptionChipGroup,
  SearchField,
  StateBlock,
  StatusBadge,
} from '../ui-kit';
import {
  getUnifiedInventorySourceLabel,
  isPendingInventoryOverviewItem,
  type InventoryEntryFilter,
  type UnifiedInventoryQuickFilter,
  type UnifiedInventoryGroup,
} from './inventoryOverviewModel';
import {
  buildPriorityGroupStatus,
  getPriorityGroupPrimaryLabel,
  type IngredientSummaryViewModel,
  type InventoryStorageOverviewViewModel,
  type PrioritySurfaceRow,
  type ShoppingCardFocus,
  type ShoppingCardGroupViewModel,
  type ShoppingCardViewModel,
  type StorageGroupViewModel,
} from './workspaceModel';
import type { InventoryViewMode } from './workspaceTypes';
import { IngredientInventoryListView } from './IngredientInventoryListView';
import type { ActionNeededCatalogItem } from './useIngredientWorkspaceData';
import type { InventoryStorageFocus, InventorySortMode } from './ingredientWorkspaceForms';
import type { CatalogStatusFilter, InventorySourceFilter } from './useIngredientWorkspaceState';

type IngredientWorkspaceIconName =
  | 'search'
  | 'filter'
  | 'status'
  | 'bell'
  | 'alert'
  | 'sort'
  | 'inventory'
  | 'shopping'
  | 'plus'
  | 'metricList'
  | 'star'
  | 'link'
  | 'metricCircle'
  | 'reset'
  | 'chevronDown'
  | 'stocked'
  | 'total';

type IngredientWorkspaceIconComponent = ComponentType<{ name: IngredientWorkspaceIconName }>;
type InventoryStorageOverviewCardComponent = ComponentType<{
  item: InventoryStorageOverviewViewModel;
  active: boolean;
  mode?: 'default' | 'pending';
  onSelect: () => void;
}>;
type InventoryIngredientCardComponent = ComponentType<{
  summary: IngredientSummaryViewModel;
  onRestock: () => void;
  onConsume: () => void;
  onAddShopping: () => void;
  onDetail: () => void;
  onDestroyExpired: () => void;
}>;
type ShoppingWorkRowComponent = ComponentType<{
  card: ShoppingCardViewModel;
  onComplete: () => void;
  onDetail?: () => void;
  onEdit?: () => void;
  onMarkPurchasedOnly?: () => void;
  onDelete?: () => void;
  isBusy?: boolean;
}>;
type ShoppingHistoryRowComponent = ComponentType<{
  card: ShoppingCardViewModel;
  onRestore: () => void;
  onEdit?: () => void;
  onDetail?: () => void;
  isBusy?: boolean;
}>;
type IngredientCatalogCardComponent = ComponentType<{
  summary: IngredientSummaryViewModel;
  expanded: boolean;
  onToggle: () => void;
  onRestock: () => void;
  onConsume: () => void;
  onAddShopping: () => void;
  onHandleAlert: () => void;
  onDetail: () => void;
}>;

type CatalogStatusItem = {
  value: CatalogStatusFilter;
  label: string;
};

type CatalogPanelProps = {
  summariesCount: number;
  allAlertsCount: number;
  pendingShoppingCount: number;
  stockedIngredientCount: number;
  catalogCountLabel: string;
  catalogSearch: string;
  isCatalogSearchFetching?: boolean;
  onCatalogSearchCompositionStart?: CompositionEventHandler<HTMLInputElement>;
  onCatalogSearchCompositionEnd?: CompositionEventHandler<HTMLInputElement>;
  catalogCategoryFilter: string;
  catalogStatusFilter: CatalogStatusFilter;
  catalogCategories: string[];
  catalogStatusItems: CatalogStatusItem[];
  catalogStatusCounts: Record<CatalogStatusFilter, number>;
  filteredSummaries: IngredientSummaryViewModel[];
  visibleFilteredSummaries: IngredientSummaryViewModel[];
  hasMoreCatalogSummaries: boolean;
  isLoadingMoreCatalogSummaries: boolean;
  onLoadMoreCatalogSummaries: () => void;
  catalogLoadMoreRef: RefObject<HTMLDivElement>;
  expandedCatalogIngredientId: string | null;
  catalogGridStyle: CSSProperties | undefined;
  onCatalogSearchChange: (value: string) => void;
  onCatalogCategoryFilterChange: (value: string) => void;
  onCatalogStatusFilterChange: (value: CatalogStatusFilter) => void;
  onResetCatalogFilters: () => void;
  onOpenInventoryPanelAlerted: () => void;
  onOpenShoppingPanel: () => void;
  onOpenInventoryPanelAll: () => void;
  onOpenCreateView: () => void;
  onToggleCatalogCard: (ingredientId: string) => void;
  onOpenInventoryOverlay: (ingredientId?: string) => void;
  onOpenConsumeOverlay: (ingredientId: string) => void;
  onOpenShoppingForSummary: (summary: IngredientSummaryViewModel) => void;
  onOpenHandleAlert: (summary: IngredientSummaryViewModel) => void;
  onOpenDetailView: (ingredientId: string) => void;
  foodPriorityRows?: Array<PrioritySurfaceRow & { food?: Food | null }>;
  actionNeededCatalogItems?: ActionNeededCatalogItem[];
  visibleActionNeededItems?: ActionNeededCatalogItem[];
  foodsReadError?: boolean;
  onRetryFoodsRead?: () => void;
  ingredientsReadError?: boolean;
  inventoryReadError?: boolean;
  onRetryWorkspaceRead?: () => void;
  catalogSearchError?: boolean;
  onRetryCatalogSearch?: () => void;
  onOpenFoodPriorityExpiry?: (groupId: string) => void;
  onOpenFoodPriorityShopping?: (foodId: string) => void;
  catalogMeasureRef: RefObject<HTMLDivElement>;
  IngredientWorkspaceIcon: IngredientWorkspaceIconComponent;
  IngredientCatalogCard: IngredientCatalogCardComponent;
};

export function IngredientCatalogPanel(props: CatalogPanelProps) {
  return (
    <div className="ingredients-panel-stack ingredients-catalog-workbench">
      <section className="ingredients-catalog-toolbar">
        <div className="ingredients-catalog-search-row">
          <label className="ingredients-search-field ingredients-catalog-search-field">
            <span className="ingredients-toolbar-label ingredients-catalog-label-with-icon">
              <props.IngredientWorkspaceIcon name="search" />
              搜索食材
            </span>
            <SearchField
              className="ingredients-catalog-search-input-shell"
              ariaLabel="搜索食材"
              placeholder="搜索食材、分类、备注或相关菜谱"
              value={props.catalogSearch}
              loading={Boolean(props.catalogSearch.trim()) && Boolean(props.isCatalogSearchFetching)}
              leadingIcon={<props.IngredientWorkspaceIcon name="search" />}
              leadingIconClassName="ingredients-catalog-search-input-icon"
              onChange={props.onCatalogSearchChange}
              onClear={() => props.onCatalogSearchChange('')}
              onCompositionStart={props.onCatalogSearchCompositionStart}
              onCompositionEnd={props.onCatalogSearchCompositionEnd}
            />
          </label>
          <span className="ingredients-catalog-search-count">
            {props.catalogCountLabel}
          </span>
        </div>
        <div className="ingredients-catalog-filter-bar">
          <div className="ingredients-catalog-filter-section ingredients-catalog-filter-section-category">
            <span className="ingredients-catalog-filter-label ingredients-catalog-label-with-icon">
              <props.IngredientWorkspaceIcon name="filter" />
              分类筛选
            </span>
            <OptionChipGroup
              ariaLabel="按分类筛选食材"
              value={props.catalogCategoryFilter}
              options={[
                { value: 'all', label: '全部' },
                ...props.catalogCategories.map((category) => ({ value: category, label: category })),
              ]}
              className="ingredients-catalog-category-row ingredients-category-chip-group"
              onChange={props.onCatalogCategoryFilterChange}
            />
          </div>
          <div className="ingredients-catalog-filter-row-secondary">
            <div className="ingredients-catalog-filter-section ingredients-catalog-filter-section-status" aria-label="按库存状态筛选食材">
              <span className="ingredients-catalog-label-with-icon">
                <props.IngredientWorkspaceIcon name="status" />
                库存状态
              </span>
              <OptionChipGroup
                ariaLabel="按库存状态筛选食材"
                value={props.catalogStatusFilter}
                options={props.catalogStatusItems.map((item) => ({
                  value: item.value,
                  label: item.label,
                  description: String(props.catalogStatusCounts[item.value]),
                }))}
                className="ingredients-catalog-status-filter-row ingredients-status-chip-group"
                onChange={props.onCatalogStatusFilterChange}
              />
            </div>
            <button className="ingredients-catalog-clear-filter" type="button" onClick={props.onResetCatalogFilters}>
              <span className="ingredients-catalog-clear-filter-icon" aria-hidden="true">
                <props.IngredientWorkspaceIcon name="reset" />
              </span>
              清空筛选
            </button>
          </div>
        </div>
      </section>
      {props.catalogStatusFilter === 'actionNeeded' && props.foodsReadError ? (
        <div className="dashboard-inline-feedback" role="alert">
          <span>成品提醒读取失败，当前仅显示食材提醒。</span>
          {props.onRetryFoodsRead ? (
            <ActionButton type="button" tone="secondary" size="compact" onClick={props.onRetryFoodsRead}>
              重试加载
            </ActionButton>
          ) : null}
        </div>
      ) : null}
      {props.catalogSearchError ? (
        <div className="dashboard-inline-feedback" role="alert">
          <span>搜索食材失败，当前仅显示已加载的本地结果。</span>
          {props.onRetryCatalogSearch ? (
            <ActionButton type="button" tone="secondary" size="compact" onClick={props.onRetryCatalogSearch}>
              重试搜索
            </ActionButton>
          ) : null}
        </div>
      ) : null}
      {(props.ingredientsReadError || props.inventoryReadError) && props.summariesCount > 0 ? (
        <div className="dashboard-inline-feedback" role="alert">
          <span>食材或库存刷新失败，当前显示上次已同步的内容。</span>
          {props.onRetryWorkspaceRead ? (
            <ActionButton type="button" tone="secondary" size="compact" onClick={props.onRetryWorkspaceRead}>
              重试加载
            </ActionButton>
          ) : null}
        </div>
      ) : null}
      <div id="ingredient-priority-list" ref={props.catalogMeasureRef} className="ingredient-grid ingredient-grid-catalog ingredients-catalog-grid" style={props.catalogGridStyle} tabIndex={-1}>
        {(() => {
          const isUnifiedActionNeeded =
            props.catalogStatusFilter === 'actionNeeded' && props.actionNeededCatalogItems !== undefined;
          const actionNeededItems = props.visibleActionNeededItems ?? props.actionNeededCatalogItems ?? [];
          const hasCatalogItems = isUnifiedActionNeeded
            ? (props.actionNeededCatalogItems?.length ?? 0) > 0
            : props.filteredSummaries.length > 0;

          const renderFoodPriorityCard = (row: PrioritySurfaceRow & { food?: Food | null }) => {
            const group = row.group;
            const food = row.food ?? null;
            const targetName = getActionGroupTargetName(group);
            const status = buildPriorityGroupStatus(group);
            const primaryLabel = getPriorityGroupPrimaryLabel(group);
            const coverAsset = food?.images?.[0] ?? null;
            const hasCustomImage = Boolean(coverAsset?.url);
            const storageLabel =
              group.kind === 'expiry'
                ? group.storageLocations[0] || food?.default_storage || food?.storage_location || '常温'
                : food?.default_storage || food?.storage_location || '常温';
            const metaLine = ['成品', food?.category || '未分类', storageLabel].join(' · ');
            const stockLine =
              group.kind === 'expiry'
                ? group.quantityLabels.join(' · ') || group.detail
                : `${group.availableQuantity} ${group.unit}`;
            const statusToneClass = status.tone === 'danger' ? 'tone-danger' : 'tone-warning';
            const alertToneClass = status.tone === 'danger' ? 'ingredient-work-card-has-danger' : 'ingredient-work-card-has-warning';
            const handlePrimaryAction = () => {
              if (group.kind === 'low_stock') {
                if (group.foodId) {
                  props.onOpenFoodPriorityShopping?.(group.foodId);
                }
                return;
              }
              props.onOpenFoodPriorityExpiry?.(group.id);
            };
            return (
              <article
                key={group.id}
                className={`ingredient-card ingredient-card-interactive ingredient-visual-card ingredient-visual-card-catalog ingredient-work-card ${alertToneClass}`}
                data-testid="desktop-food-priority-card"
                data-action-group-id={group.id}
              >
                <div className="ingredient-work-card-primary">
                  <div className="ingredient-work-card-toggle">
                    <button
                      type="button"
                      className="ingredient-visual-media ingredient-visual-media-button"
                      onClick={handlePrimaryAction}
                      aria-label={
                        group.kind === 'low_stock'
                          ? `为${targetName}加入采购清单`
                          : `处理${targetName}的到期提醒`
                      }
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
                          src={resolveMediaUrl(coverAsset, 'card')}
                          srcSet={coverAsset ? buildMediaSrcSet(coverAsset) : undefined}
                          sizes={buildMediaSizes('card')}
                          alt={targetName}
                        />
                      </div>
                      <span
                        className={`ingredient-visual-corner ingredient-visual-corner-${status.tone === 'danger' ? 'danger' : 'warning'}`}
                      >
                        成品
                      </span>
                    </button>
                    <div className="ingredient-visual-body">
                      <div className="ingredient-visual-title-row">
                        <h3>{targetName}</h3>
                        <Badge>成品</Badge>
                      </div>
                      <p className="ingredient-visual-meta" title={metaLine}>
                        {metaLine}
                      </p>
                      <div className={`ingredient-catalog-status ${statusToneClass}`}>
                        <div className="ingredient-catalog-status-head">
                          <StatusBadge tone={status.tone === 'danger' ? 'danger' : 'warning'}>
                            {status.label}
                          </StatusBadge>
                        </div>
                        <p>{stockLine}</p>
                        <strong>{group.detail}</strong>
                      </div>
                    </div>
                  </div>
                  <div className="ingredient-work-card-actions">
                    <ActionButton
                      type="button"
                      tone={group.kind === 'low_stock' ? 'soft' : 'warning-soft'}
                      size="compact"
                      className="ingredient-work-card-action-button ingredient-work-card-action-button-primary"
                      onClick={handlePrimaryAction}
                    >
                      {primaryLabel}
                    </ActionButton>
                  </div>
                </div>
              </article>
            );
          };

          if (hasCatalogItems) {
            return (
              <>
                {isUnifiedActionNeeded
                  ? actionNeededItems.map((entry) =>
                      entry.kind === 'food' ? (
                        renderFoodPriorityCard(entry.row)
                      ) : (
                        <props.IngredientCatalogCard
                          key={entry.summary.ingredient.id}
                          summary={entry.summary}
                          expanded={props.expandedCatalogIngredientId === entry.summary.ingredient.id}
                          onToggle={() => props.onToggleCatalogCard(entry.summary.ingredient.id)}
                          onRestock={() => props.onOpenInventoryOverlay(entry.summary.ingredient.id)}
                          onConsume={() => props.onOpenConsumeOverlay(entry.summary.ingredient.id)}
                          onAddShopping={() => props.onOpenShoppingForSummary(entry.summary)}
                          onHandleAlert={() => props.onOpenHandleAlert(entry.summary)}
                          onDetail={() => props.onOpenDetailView(entry.summary.ingredient.id)}
                        />
                      ),
                    )
                  : props.visibleFilteredSummaries.map((summary) => (
                      <props.IngredientCatalogCard
                        key={summary.ingredient.id}
                        summary={summary}
                        expanded={props.expandedCatalogIngredientId === summary.ingredient.id}
                        onToggle={() => props.onToggleCatalogCard(summary.ingredient.id)}
                        onRestock={() => props.onOpenInventoryOverlay(summary.ingredient.id)}
                        onConsume={() => props.onOpenConsumeOverlay(summary.ingredient.id)}
                        onAddShopping={() => props.onOpenShoppingForSummary(summary)}
                        onHandleAlert={() => props.onOpenHandleAlert(summary)}
                        onDetail={() => props.onOpenDetailView(summary.ingredient.id)}
                      />
                    ))}
                <div className="paged-list-status" ref={props.catalogLoadMoreRef}>
                  {props.isLoadingMoreCatalogSummaries ? (
                    <span role="status">正在加载更多…</span>
                  ) : props.hasMoreCatalogSummaries ? (
                    <button className="paged-list-load-more" type="button" onClick={props.onLoadMoreCatalogSummaries}>
                      加载更多
                    </button>
                  ) : (
                    <span>{isUnifiedActionNeeded ? '已加载全部待处理项' : '已加载全部食材'}</span>
                  )}
                </div>
              </>
            );
          }

          if (props.ingredientsReadError && props.summariesCount === 0) {
            return (
              <StateBlock
                status="error"
                title="食材库读取失败"
                description="请检查网络连接后重试，稍后再查看或新增食材。"
                actionLabel={props.onRetryWorkspaceRead ? '重试加载' : undefined}
                onAction={props.onRetryWorkspaceRead}
              />
            );
          }

          return (
            <EmptyState
              title={
                props.catalogStatusFilter === 'actionNeeded'
                  ? '当前没有需要处理的库存'
                  : props.summariesCount === 0
                    ? '还没有食材'
                    : '没有找到匹配的食材'
              }
              description={
                props.catalogStatusFilter === 'actionNeeded'
                  ? '调整关键词或切换筛选看看，或去库存页查看全部记录。'
                  : props.summariesCount === 0
                    ? '先添加几种常用食材，后面补货、记录用量和采购都会更方便。'
                    : '换个关键词试试，或者直接新增食材。'
              }
              action={
                <button className="solid-button" type="button" onClick={props.onOpenCreateView}>
                  新增食材
                </button>
              }
            />
          );
        })()}
      </div>
    </div>
  );
}

type InventoryPanelProps = {
  operationBanner?: ReactNode;
  summariesCount: number;
  ingredientsReadError?: boolean;
  inventoryReadError?: boolean;
  onRetryWorkspaceRead?: () => void;
  inventorySearchError?: boolean;
  onRetryInventorySearch?: () => void;
  inventoryOverviewError?: boolean;
  onRetryInventoryOverview?: () => void;
  inventorySearch: string;
  isInventorySearchFetching?: boolean;
  onInventorySearchCompositionStart?: CompositionEventHandler<HTMLInputElement>;
  onInventorySearchCompositionEnd?: CompositionEventHandler<HTMLInputElement>;
  inventoryQuickFilter: UnifiedInventoryQuickFilter;
  inventoryStorageFocus: InventoryStorageFocus;
  inventorySortMode: InventorySortMode;
  focusedInventorySummaries: IngredientSummaryViewModel[];
  inventoryStorageOverview: InventoryStorageOverviewViewModel[];
  inventoryGroups: StorageGroupViewModel[];
  onInventorySearchChange: (value: string) => void;
  onInventoryQuickFilterChange: (next: UnifiedInventoryQuickFilter) => void;
  onInventoryStorageFocusChange: (next: InventoryStorageFocus | ((current: InventoryStorageFocus) => InventoryStorageFocus)) => void;
  onInventorySortModeChange: (next: InventorySortMode | ((current: InventorySortMode) => InventorySortMode)) => void;
  onResetFilters: () => void;
  onOpenInventoryOverlay: (ingredientId?: string) => void;
  onOpenConsumeOverlay: (ingredientId: string) => void;
  onOpenShoppingForSummary: (summary: IngredientSummaryViewModel) => void;
  onOpenDetailView: (summary: IngredientSummaryViewModel) => void;
  onOpenDestroyExpiredOverlay: (ingredientId: string) => void;
  onOpenCreateView: () => void;
  IngredientWorkspaceIcon: IngredientWorkspaceIconComponent;
  InventoryStorageOverviewCard: InventoryStorageOverviewCardComponent;
  InventoryIngredientCard: InventoryIngredientCardComponent;
};

type UnifiedInventorySummary = {
  totalCount: number;
  ingredientCount: number;
  foodCount: number;
  alertCount: number;
  pendingCount: number;
  stockedCount: number;
};

type CombinedInventoryGroup = {
  key: string;
  label: string;
  ingredientGroup: StorageGroupViewModel | null;
  unifiedGroup: UnifiedInventoryGroup | null;
};

type MixedInventoryCard =
  | { key: string; type: 'food'; item: InventoryOverviewItem }
  | { key: string; type: 'ingredient'; summary: IngredientSummaryViewModel };

type UnifiedInventoryPanelContextValue = {
  inventorySourceFilter: InventorySourceFilter;
  onInventorySourceFilterChange: (value: InventorySourceFilter) => void;
  inventoryEntryFilter: InventoryEntryFilter;
  onInventoryEntryFilterChange: (value: InventoryEntryFilter) => void;
  inventoryViewMode?: InventoryViewMode;
  onInventoryViewModeChange?: (value: InventoryViewMode) => void;
  unifiedInventoryItems: InventoryOverviewItem[];
  unifiedInventoryEntryItems: InventoryOverviewItem[];
  unifiedInventoryGroups: UnifiedInventoryGroup[];
  unifiedInventorySummary: UnifiedInventorySummary;
  unifiedInventoryEntrySummary: UnifiedInventorySummary;
  isInventoryOverviewFetching?: boolean;
  onOpenFoodStock: (foodId: string, item?: InventoryOverviewItem) => void;
  onRecordFoodStockMeal: (foodId: string, item?: InventoryOverviewItem) => void;
  onAddFoodShopping: (foodId: string) => void;
};

const UnifiedInventoryPanelContext = createContext<UnifiedInventoryPanelContextValue | null>(null);

export function IngredientInventoryPanelContextProvider(props: {
  value: UnifiedInventoryPanelContextValue;
  children: ReactNode;
}) {
  return (
    <UnifiedInventoryPanelContext.Provider value={props.value}>
      {props.children}
    </UnifiedInventoryPanelContext.Provider>
  );
}

function useUnifiedInventoryPanelContext() {
  return useContext(UnifiedInventoryPanelContext);
}

function UnifiedInventoryFoodCard(props: {
  item: InventoryOverviewItem;
  onRecordMeal: () => void;
  onEditStock: () => void;
  onAddShopping: () => void;
}) {
  const isPending = isPendingFoodStockItem(props.item);
  const sourceLabel = getUnifiedInventorySourceLabel(props.item);
  const imageUrl = resolveMediaUrl(props.item.image, 'card');
  const hasCustomImage = Boolean(props.item.image?.url);
  const storageLocation = props.item.storage_location || '常温';
  const metaLine = [props.item.category || '未分类', storageLocation].join(' · ');
  const expiryLabel =
    isPending
      ? '需要补充库存'
      : props.item.days_until_expiry == null
        ? '未设保质期'
        : props.item.days_until_expiry < 0
          ? `已过期 ${Math.abs(props.item.days_until_expiry)} 天`
          : props.item.days_until_expiry === 0
            ? '今天到期'
            : `${props.item.days_until_expiry} 天后到期`;
  const expiryTone =
    props.item.tone === 'danger'
      ? 'danger'
      : props.item.tone === 'warning'
        ? 'warning'
        : isPending
          ? 'neutral'
          : 'success';
  const slotSubLine = isPending
    ? `默认${storageLocation}`
    : props.item.purchase_source
      ? `${props.item.purchase_source}${props.item.expiry_date ? ` · ${props.item.expiry_date.slice(5)} 到期` : ''}`
      : props.item.expiry_date
        ? `成品速食 · ${props.item.expiry_date.slice(5)} 到期`
        : '成品速食';
  const slotTone = isPending ? 'empty' : props.item.tone;
  const shouldShowShoppingAction = isPending;
  const cornerText =
    props.item.tone === 'warning' || props.item.tone === 'danger' ? expiryLabel : sourceLabel;
  const cornerTone =
    props.item.tone === 'danger'
      ? 'danger'
      : props.item.tone === 'warning'
        ? 'warning'
        : 'food';
  const cardClassName = [
    'ingredient-card ingredient-card-interactive ingredient-visual-card ingredient-visual-card-summary ingredient-visual-card-inventory ingredient-work-card inventory-ingredient-card ingredients-unified-inventory-card ingredients-unified-inventory-card-source-food',
    `tone-${props.item.tone}`,
    isPending ? 'ingredients-unified-inventory-card-pending' : '',
    props.item.tone === 'danger' ? 'ingredient-work-card-has-danger' : '',
    props.item.tone === 'warning' ? 'ingredient-work-card-has-warning' : '',
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <article className={cardClassName}>
      <div className="ingredient-work-card-primary">
        <div className="ingredient-work-card-toggle">
          <button
            type="button"
            className="ingredient-visual-media ingredient-visual-media-button inventory-ingredient-card-media ingredients-unified-inventory-card-media"
            onClick={props.onEditStock}
            aria-label={`编辑 ${props.item.title} 库存信息`}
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
                srcSet={buildMediaSrcSet(props.item.image)}
                sizes={buildMediaSizes('card')}
                alt={props.item.title}
                category={props.item.category}
                emptyLabel="成品图片"
                showLabel={false}
              />
            </div>
            <span className="ingredient-visual-entry-hint" aria-hidden="true">
              <span>↗</span>
            </span>
            <span className={`ingredient-visual-corner ingredient-visual-corner-${cornerTone}`}>
              {cornerText}
            </span>
          </button>

          <div className="ingredient-visual-body inventory-ingredient-card-body">
            <div className="inventory-ingredient-card-head-block">
              <div className="ingredient-visual-title-row inventory-ingredient-card-title-row">
                <h3 title={props.item.title}>
                  <button
                    type="button"
                    className="inventory-ingredient-card-title-btn"
                    onClick={props.onEditStock}
                  >
                    {props.item.title}
                  </button>
                </h3>
                <span className="ingredients-unified-inventory-source-badge">{sourceLabel}</span>
              </div>
              <p className="ingredient-visual-meta" title={metaLine}>
                {metaLine}
              </p>
            </div>

            <div className={`inventory-ingredient-card-stockline is-slot-${slotTone}`}>
              <div className="inventory-ingredient-card-slot-main">
                <strong className={`inventory-ingredient-card-slot-value tone-${slotTone}`}>
                  {isPending ? '暂无库存' : props.item.quantity_label}
                </strong>
                <span className="inventory-ingredient-card-slot-sub" title={slotSubLine}>
                  {slotSubLine}
                </span>
              </div>
              <span
                className={`inventory-ingredient-card-expiry-badge tone-${expiryTone}`}
                title={props.item.expiry_date ? `到期日 ${props.item.expiry_date}` : '未填写到期日'}
              >
                {expiryLabel}
              </span>
            </div>
          </div>
        </div>

        <div className="ingredient-work-card-actions inventory-ingredient-card-actions">
          {!isPending ? (
            <ActionButton
              tone={props.item.tone === 'danger' || props.item.tone === 'warning' ? 'warning-soft' : 'soft'}
              size="compact"
              type="button"
              className="ingredient-work-card-action-button ingredient-work-card-action-button-primary"
              onClick={props.onRecordMeal}
            >
              扣减
            </ActionButton>
          ) : null}
          <ActionButton
            tone={isPending ? 'soft' : 'secondary'}
            size="compact"
            type="button"
            className={`ingredient-work-card-action-button ${
              isPending ? 'ingredient-work-card-action-button-primary' : 'ingredient-work-card-action-button-secondary'
            }`}
            onClick={props.onEditStock}
          >
            补充库存
          </ActionButton>
          {shouldShowShoppingAction ? (
            <ActionButton
              tone="secondary"
              size="compact"
              type="button"
              className="ingredient-work-card-action-button ingredient-work-card-action-button-secondary"
              onClick={props.onAddShopping}
            >
              加入采购清单
            </ActionButton>
          ) : null}
        </div>
      </div>
    </article>
  );
}

function isPendingFoodStockItem(item: InventoryOverviewItem) {
  return isPendingInventoryOverviewItem(item);
}

function isPendingIngredientSummary(summary: IngredientSummaryViewModel) {
  return summary.quantitySummaries.length === 0;
}

function getMixedCardSortRank(card: MixedInventoryCard) {
  if (card.type === 'food') {
    if (card.item.tone === 'danger') return 0;
    if (card.item.tone === 'warning') return 1;
    if (!isPendingFoodStockItem(card.item)) return 2;
    return 3;
  }
  if (card.summary.alerts.some((alert) => alert.tone === 'danger')) return 0;
  if (card.summary.alerts.some((alert) => alert.tone === 'warning')) return 1;
  if (!isPendingIngredientSummary(card.summary)) return 2;
  return 3;
}

function getMixedCardEarliestExpiry(card: MixedInventoryCard): string | null {
  if (card.type === 'food') {
    return card.item.expiry_date ?? null;
  }
  const dates = card.summary.inventoryItems
    .map((item) => item.expiry_date)
    .filter((value): value is string => Boolean(value))
    .sort((left, right) => left.localeCompare(right));
  return dates[0] ?? card.summary.inventoryState?.expiry_date ?? null;
}

export function IngredientInventoryPanel(props: InventoryPanelProps) {
  const unifiedContext = useUnifiedInventoryPanelContext();
  const [fallbackViewMode, setFallbackViewMode] = useState<InventoryViewMode>('grid');
  const viewMode = unifiedContext?.inventoryViewMode ?? fallbackViewMode;
  const setViewMode = unifiedContext?.onInventoryViewModeChange ?? setFallbackViewMode;
  const unifiedGroups = unifiedContext?.unifiedInventoryGroups ?? [];
  const sourceFilter = unifiedContext?.inventorySourceFilter ?? 'ingredient';
  const entryFilter = unifiedContext?.inventoryEntryFilter ?? 'all';
  const hasInventorySearch = props.inventorySearch.trim().length > 0;
  const unifiedSummary = unifiedContext?.unifiedInventorySummary ?? {
    totalCount: props.focusedInventorySummaries.length,
    ingredientCount: props.focusedInventorySummaries.length,
    foodCount: 0,
    alertCount: 0,
    pendingCount: 0,
    stockedCount: props.focusedInventorySummaries.length,
  };
  const entryBaseFoodItems =
    sourceFilter === 'ingredient'
      ? []
      : (unifiedContext?.unifiedInventoryEntryItems ?? []).filter((item) => item.source_type === 'food');
  const entryBaseIngredientSummaries = sourceFilter === 'food' ? [] : props.focusedInventorySummaries;
  const ingredientPendingCount = entryBaseIngredientSummaries.filter(isPendingIngredientSummary).length;
  const ingredientStockedCount = entryBaseIngredientSummaries.length - ingredientPendingCount;
  const foodPendingCount = entryBaseFoodItems.filter(isPendingFoodStockItem).length;
  const foodStockedCount = entryBaseFoodItems.length - foodPendingCount;
  const entryOptionCounts = {
    total: entryBaseIngredientSummaries.length + entryBaseFoodItems.length,
    stocked: ingredientStockedCount + foodStockedCount,
    pending: ingredientPendingCount + foodPendingCount,
  };

  const quickBadgeCounts = useMemo(() => {
    const foodItems = (unifiedContext?.unifiedInventoryEntryItems ?? []).filter(
      (item) => item.source_type === 'food',
    );
    const ingredientAlerts = props.focusedInventorySummaries.filter((item) => item.alerts.length > 0).length;
    const foodAlerts = foodItems.filter((item) => item.tone === 'danger' || item.tone === 'warning').length;
    const ingredientExpiring = props.focusedInventorySummaries.filter((item) =>
      item.alerts.some((alert) => alert.kind === 'expiry'),
    ).length;
    const foodExpiring = foodItems.filter(
      (item) => item.days_until_expiry != null && item.days_until_expiry <= 7 && (item.tone === 'warning' || item.tone === 'danger'),
    ).length;
    return {
      food: foodItems.length,
      alerted: ingredientAlerts + foodAlerts,
      expiring: ingredientExpiring + foodExpiring,
    };
  }, [props.focusedInventorySummaries, unifiedContext?.unifiedInventoryEntryItems]);

  const storageOverviewItems = useMemo<InventoryStorageOverviewViewModel[]>(() => {
    const allFoodItems = (unifiedContext?.unifiedInventoryEntryItems ?? []).filter(
      (entry) => entry.source_type === 'food',
    );
    if (props.inventoryQuickFilter === 'food' && unifiedContext) {
      const storages: string[] = ['冷藏', '冷冻', '常温'];
      for (const entry of allFoodItems) {
        const location = (entry.storage_location || '').trim();
        if (location && !storages.includes(location)) {
          storages.push(location);
        }
      }
      return storages.map((storage): InventoryStorageOverviewViewModel => {
        const items = allFoodItems.filter(
          (entry) => (entry.storage_location || '常温').trim() === storage,
        );
        const stockedCount = items.filter((entry) => !isPendingFoodStockItem(entry)).length;
        const pendingCount = items.length - stockedCount;
        const alertCount = items.filter((entry) => entry.tone === 'danger' || entry.tone === 'warning').length;
        const hasDanger = items.some((entry) => entry.tone === 'danger');
        const hasWarning = items.some((entry) => entry.tone === 'warning');
        return {
          key: storage,
          label: storage,
          ingredientCount: items.length,
          stockedCount,
          pendingCount,
          totalBatches: stockedCount,
          alertCount,
          tone:
            items.length === 0
              ? 'muted'
              : hasDanger
                ? 'danger'
                : hasWarning
                  ? 'warning'
                  : stockedCount > 0
                    ? 'stable'
                    : 'muted',
          statusLabel:
            items.length === 0
              ? '这里还没有成品'
              : alertCount > 0
                ? `${alertCount} 条提醒需要处理`
                : stockedCount > 0
                  ? '库存正常'
                  : '暂无现货',
        };
      });
    }

    if (sourceFilter === 'ingredient' || allFoodItems.length === 0) {
      return props.inventoryStorageOverview;
    }

    // Merge ready-food counts into storage cards when viewing combined inventory.
    return props.inventoryStorageOverview.map((base) => {
      const matchingFoods = allFoodItems.filter(
        (entry) => (entry.storage_location || '常温').trim() === base.key,
      );
      if (matchingFoods.length === 0) {
        return base;
      }
      const foodStocked = matchingFoods.filter((entry) => !isPendingFoodStockItem(entry)).length;
      const foodPending = matchingFoods.length - foodStocked;
      const foodAlerts = matchingFoods.filter(
        (entry) => entry.tone === 'danger' || entry.tone === 'warning',
      ).length;
      const foodDanger = matchingFoods.some((entry) => entry.tone === 'danger');
      const foodWarning = matchingFoods.some((entry) => entry.tone === 'warning');
      const stockedCount = (base.stockedCount ?? base.ingredientCount) + foodStocked;
      const pendingCount = (base.pendingCount ?? Math.max(0, base.ingredientCount - (base.stockedCount ?? 0))) + foodPending;
      const totalBatches = base.totalBatches + foodStocked;
      const alertCount = base.alertCount + foodAlerts;
      const tone =
        base.tone === 'danger' || foodDanger
          ? 'danger'
          : base.tone === 'warning' || foodWarning
            ? 'warning'
            : stockedCount > 0 || totalBatches > 0
              ? 'stable'
              : 'muted';
      const statusLabel =
        alertCount > 0
          ? `${alertCount} 条提醒需要处理`
          : stockedCount > 0 || totalBatches > 0
            ? '库存正常'
            : '暂无现货';
      return {
        ...base,
        ingredientCount: base.ingredientCount + matchingFoods.length,
        stockedCount,
        pendingCount,
        totalBatches,
        alertCount,
        tone,
        statusLabel,
      };
    });
  }, [props.inventoryQuickFilter, props.inventoryStorageOverview, sourceFilter, unifiedContext]);

  const combinedInventoryGroups = useMemo(() => {
    if (sourceFilter === 'food') {
      return unifiedGroups.map<CombinedInventoryGroup>((group) => ({
        key: group.key,
        label: group.label,
        ingredientGroup: null,
        unifiedGroup: group,
      }));
    }

    const groups = props.inventoryGroups.map<CombinedInventoryGroup>((group) => ({
      key: group.key,
      label: group.label,
      ingredientGroup: group,
      unifiedGroup: unifiedGroups.find((candidate) => candidate.key === group.key) ?? null,
    }));
    if (sourceFilter === 'ingredient') {
      return groups;
    }
    const existingKeys = new Set(groups.map((group) => group.key));
    for (const unifiedGroup of unifiedGroups) {
      if (existingKeys.has(unifiedGroup.key)) {
        continue;
      }
      groups.push({
        key: unifiedGroup.key,
        label: unifiedGroup.label,
        ingredientGroup: null,
        unifiedGroup,
      });
    }
    return groups;
  }, [props.inventoryGroups, sourceFilter, unifiedGroups]);

  const mixedInventoryCards = useMemo<MixedInventoryCard[]>(() => {
    const cards: MixedInventoryCard[] = [];
    for (const group of combinedInventoryGroups) {
      const ingredientGroup = sourceFilter === 'food' ? null : group.ingredientGroup;
      const ingredientItems = (ingredientGroup?.items ?? []).filter((summary) => {
        if (entryFilter === 'pending') {
          return isPendingIngredientSummary(summary);
        }
        if (entryFilter === 'stocked') {
          return !isPendingIngredientSummary(summary);
        }
        return true;
      });
      const foodItems = (group.unifiedGroup?.items ?? [])
        .filter((item) => item.source_type === 'food');

      for (const summary of ingredientItems) {
        cards.push({ key: `ingredient:${summary.ingredient.id}`, type: 'ingredient', summary });
      }
      for (const item of foodItems) {
        cards.push({ key: item.id, type: 'food', item });
      }
    }

    return cards.sort((left, right) => {
      if (props.inventorySortMode === 'expiry') {
        const leftExpiry = getMixedCardEarliestExpiry(left);
        const rightExpiry = getMixedCardEarliestExpiry(right);
        if (leftExpiry && rightExpiry && leftExpiry !== rightExpiry) {
          return leftExpiry.localeCompare(rightExpiry);
        }
        if (leftExpiry && !rightExpiry) return -1;
        if (!leftExpiry && rightExpiry) return 1;
      }
      const rankDiff = getMixedCardSortRank(left) - getMixedCardSortRank(right);
      if (rankDiff !== 0) {
        return rankDiff;
      }
      return 0;
    });
  }, [combinedInventoryGroups, entryFilter, props.inventorySortMode, sourceFilter]);

  const stockedCards = useMemo(
    () =>
      mixedInventoryCards.filter((card) =>
        card.type === 'food' ? !isPendingFoodStockItem(card.item) : !isPendingIngredientSummary(card.summary),
      ),
    [mixedInventoryCards],
  );
  const pendingCards = useMemo(
    () =>
      mixedInventoryCards.filter((card) =>
        card.type === 'food' ? isPendingFoodStockItem(card.item) : isPendingIngredientSummary(card.summary),
      ),
    [mixedInventoryCards],
  );

  const hasActiveFilters =
    props.inventoryStorageFocus !== 'all' ||
    props.inventoryQuickFilter !== 'all' ||
    props.inventorySortMode === 'expiry' ||
    hasInventorySearch;

  const visibleFoodCount = mixedInventoryCards.filter((card) => card.type === 'food').length;
  const inventorySummaryText = [
    entryFilter === 'stocked'
      ? `显示 ${mixedInventoryCards.length} 项在库`
      : entryFilter === 'pending'
        ? `显示 ${mixedInventoryCards.length} 项待补充`
        : `共 ${mixedInventoryCards.length} 项`,
    props.inventoryStorageFocus !== 'all' ? props.inventoryStorageFocus : null,
    visibleFoodCount > 0 && props.inventoryQuickFilter !== 'food'
      ? `含成品 ${visibleFoodCount} 项`
      : unifiedSummary.foodCount > 0 && entryFilter === 'all' && props.inventoryQuickFilter !== 'food'
        ? `成品 ${unifiedSummary.foodCount} 项`
        : null,
  ].filter(Boolean).join(' · ');

  const handleClearAllFilters = () => {
    unifiedContext?.onInventorySourceFilterChange('all');
    props.onResetFilters();
  };

  const renderCardsBlock = (cards: MixedInventoryCard[]) => {
    if (viewMode === 'list') {
      return (
        <IngredientInventoryListView
          entries={cards}
          onRestockIngredient={props.onOpenInventoryOverlay}
          onConsumeIngredient={props.onOpenConsumeOverlay}
          onAddShoppingIngredient={props.onOpenShoppingForSummary}
          onOpenDetailIngredient={props.onOpenDetailView}
          onDestroyExpiredIngredient={props.onOpenDestroyExpiredOverlay}
          onRecordFoodMeal={(foodId, item) => unifiedContext?.onRecordFoodStockMeal(foodId, item)}
          onEditFoodStock={(foodId, item) => unifiedContext?.onOpenFoodStock(foodId, item)}
          onAddFoodShopping={(foodId) => unifiedContext?.onAddFoodShopping(foodId)}
        />
      );
    }

    return (
      <div className="ingredients-inventory-grid ingredients-inventory-mixed-grid ingredients-storage-workbench-density-compact">
        {cards.map((card) =>
          card.type === 'food' ? (
            <UnifiedInventoryFoodCard
              key={card.key}
              item={card.item}
              onRecordMeal={() => unifiedContext?.onRecordFoodStockMeal(card.item.source_id, card.item)}
              onEditStock={() => unifiedContext?.onOpenFoodStock(card.item.source_id, card.item)}
              onAddShopping={() => unifiedContext?.onAddFoodShopping(card.item.source_id)}
            />
          ) : (
            <props.InventoryIngredientCard
              key={card.key}
              summary={card.summary}
              onRestock={() => props.onOpenInventoryOverlay(card.summary.ingredient.id)}
              onConsume={() => props.onOpenConsumeOverlay(card.summary.ingredient.id)}
              onAddShopping={() => props.onOpenShoppingForSummary(card.summary)}
              onDetail={() => props.onOpenDetailView(card.summary)}
              onDestroyExpired={() => props.onOpenDestroyExpiredOverlay(card.summary.ingredient.id)}
            />
          ),
        )}
      </div>
    );
  };

  const showSplitSections = entryFilter === 'all' && stockedCards.length > 0 && pendingCards.length > 0;

  return (
    <div className="ingredients-panel-stack ingredients-inventory-stack">
      {props.operationBanner}

      <section className="ingredients-inventory-overview-shell" aria-label="存放位置筛选">
        <div className="ingredients-inventory-overview-head">
          <div className="ingredients-inventory-overview-headline">
            <h3>存放位置</h3>
            <p className="ingredients-inventory-overview-summary">
              {props.inventoryStorageFocus === 'all'
                ? entryFilter === 'pending'
                  ? '点击位置卡片筛选该处待补充食材'
                  : '点击位置卡片查看该处现货库存'
                : `当前仅查看「${props.inventoryStorageFocus}」`}
            </p>
          </div>
          {props.inventoryStorageFocus !== 'all' ? (
            <button
              type="button"
              className="ingredients-inventory-storage-clear"
              onClick={() => props.onInventoryStorageFocusChange('all')}
            >
              显示全部位置
            </button>
          ) : null}
        </div>
        <div className="ingredients-inventory-overview-strip">
          {storageOverviewItems.map((item) => (
            <props.InventoryStorageOverviewCard
              key={item.key}
              item={item}
              mode={entryFilter === 'pending' ? 'pending' : 'default'}
              active={props.inventoryStorageFocus === item.key}
              onSelect={() =>
                props.onInventoryStorageFocusChange((current) =>
                  current === item.key ? 'all' : item.key,
                )
              }
            />
          ))}
        </div>
      </section>

      <div className="ingredients-panel-toolbar ingredients-inventory-toolbar">
        <div className="ingredients-inventory-toolbar-row-primary">
          {unifiedContext ? (
            <OptionChipGroup
              ariaLabel="库存状态筛选"
              value={unifiedContext.inventoryEntryFilter}
              options={[
                { value: 'stocked', label: '有库存', description: String(entryOptionCounts.stocked) },
                { value: 'pending', label: '待补充库存', description: String(entryOptionCounts.pending) },
                { value: 'all', label: '全部', description: String(entryOptionCounts.total) },
              ]}
              className="ingredients-inventory-entry-chip-group"
              onChange={unifiedContext.onInventoryEntryFilterChange}
            />
          ) : null}

          <div className="ingredients-inventory-search-field">
            <SearchField
              className="ingredients-inventory-search-input-shell"
              ariaLabel="搜索库存"
              placeholder="搜索食材、成品、分类或位置"
              value={props.inventorySearch}
              loading={
                (Boolean(props.inventorySearch.trim()) && Boolean(props.isInventorySearchFetching)) ||
                Boolean(unifiedContext?.isInventoryOverviewFetching)
              }
              leadingIcon={<props.IngredientWorkspaceIcon name="search" />}
              leadingIconClassName="ingredients-inventory-search-input-icon"
              onChange={props.onInventorySearchChange}
              onClear={() => props.onInventorySearchChange('')}
              onCompositionStart={props.onInventorySearchCompositionStart}
              onCompositionEnd={props.onInventorySearchCompositionEnd}
            />
          </div>

          <div className="ingredients-inventory-toolbar-tools">
            <button
              className={
                props.inventorySortMode === 'expiry'
                  ? 'ingredients-inventory-sort-toggle active'
                  : 'ingredients-inventory-sort-toggle'
              }
              type="button"
              aria-pressed={props.inventorySortMode === 'expiry'}
              onClick={() =>
                props.onInventorySortModeChange((current) => (current === 'expiry' ? 'default' : 'expiry'))
              }
            >
              <props.IngredientWorkspaceIcon name="sort" />
              <span>{props.inventorySortMode === 'expiry' ? '已按到期日' : '按到期日排序'}</span>
            </button>

            <div className="ingredients-inventory-view-switch" role="group" aria-label="库存视图模式">
              <button
                type="button"
                className={viewMode === 'grid' ? 'active' : undefined}
                aria-pressed={viewMode === 'grid'}
                aria-label="卡片网格视图"
                title="卡片网格视图"
                onClick={() => setViewMode('grid')}
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <rect width="7" height="7" x="3" y="3" rx="1.5" />
                  <rect width="7" height="7" x="14" y="3" rx="1.5" />
                  <rect width="7" height="7" x="14" y="14" rx="1.5" />
                  <rect width="7" height="7" x="3" y="14" rx="1.5" />
                </svg>
              </button>
              <button
                type="button"
                className={viewMode === 'list' ? 'active' : undefined}
                aria-pressed={viewMode === 'list'}
                aria-label="紧凑清单视图"
                title="紧凑清单视图"
                onClick={() => setViewMode('list')}
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <line x1="8" x2="21" y1="6" y2="6" />
                  <line x1="8" x2="21" y1="12" y2="12" />
                  <line x1="8" x2="21" y1="18" y2="18" />
                  <line x1="3" x2="3.01" y1="6" y2="6" />
                  <line x1="3" x2="3.01" y1="12" y2="12" />
                  <line x1="3" x2="3.01" y1="18" y2="18" />
                </svg>
              </button>
            </div>
          </div>
        </div>

        <div className="ingredients-inventory-toolbar-row-secondary">
          <div className="ingredients-inventory-filter-row">
            <OptionChipGroup
              ariaLabel="库存快捷筛选"
              value={props.inventoryQuickFilter}
              options={[
                { value: 'all', label: '全部' },
                { value: 'ingredient', label: '食材' },
                {
                  value: 'food',
                  label: '食物',
                  description: quickBadgeCounts.food > 0 ? String(quickBadgeCounts.food) : undefined,
                },
                { value: 'seasoning', label: '调料' },
                {
                  value: 'alerted',
                  label: '提醒',
                  description: quickBadgeCounts.alerted > 0 ? String(quickBadgeCounts.alerted) : undefined,
                },
                {
                  value: 'expiring',
                  label: '临期',
                  description: quickBadgeCounts.expiring > 0 ? String(quickBadgeCounts.expiring) : undefined,
                },
              ]}
              className="ingredients-inventory-quick-chip-group"
              onChange={props.onInventoryQuickFilterChange}
            />
          </div>

          <div className="ingredients-panel-toolbar-actions ingredients-inventory-toolbar-actions">
            <p className="ingredients-toolbar-summary">{inventorySummaryText}</p>
            {hasActiveFilters ? (
              <button
                className="ingredients-inventory-clear-filter"
                type="button"
                onClick={handleClearAllFilters}
              >
                清空筛选
              </button>
            ) : null}
          </div>
        </div>
      </div>

      {props.inventorySearchError ? (
        <div className="dashboard-inline-feedback ingredients-inventory-inline-feedback" role="alert">
          <span>库存搜索失败，当前显示本地筛选结果。</span>
          {props.onRetryInventorySearch ? (
            <ActionButton type="button" tone="secondary" size="compact" onClick={props.onRetryInventorySearch}>
              重试搜索
            </ActionButton>
          ) : null}
        </div>
      ) : null}

      {props.inventoryOverviewError ? (
        <div className="dashboard-inline-feedback ingredients-inventory-inline-feedback" role="alert">
          <span>成品速食库存读取失败，当前仅显示食材库存。</span>
          {props.onRetryInventoryOverview ? (
            <ActionButton type="button" tone="secondary" size="compact" onClick={props.onRetryInventoryOverview}>
              重试加载
            </ActionButton>
          ) : null}
        </div>
      ) : null}

      {(props.inventoryReadError || props.ingredientsReadError) && mixedInventoryCards.length > 0 ? (
        <div className="dashboard-inline-feedback ingredients-inventory-inline-feedback" role="alert">
          <span>库存数据同步失败，当前展示最近一次已读取的结果。</span>
          {props.onRetryWorkspaceRead ? (
            <ActionButton type="button" tone="secondary" size="compact" onClick={props.onRetryWorkspaceRead}>
              重试加载
            </ActionButton>
          ) : null}
        </div>
      ) : null}

      <div className="ingredients-storage-groups ingredients-inventory-groups">
        {mixedInventoryCards.length > 0 ? (
          <section className="ingredients-storage-group ingredients-inventory-storage-group ingredients-inventory-mixed-group">
            {showSplitSections ? (
              <div className="ingredients-inventory-split-sections">
                <div className="ingredients-inventory-section-block">
                  <div className="ingredients-inventory-section-divider">
                    <span>当前在库</span>
                    <span className="ingredients-inventory-section-count">{stockedCards.length} 项</span>
                  </div>
                  {renderCardsBlock(stockedCards)}
                </div>
                <div className="ingredients-inventory-section-block">
                  <div className="ingredients-inventory-section-divider">
                    <span>待补充库存（暂无现货）</span>
                    <span className="ingredients-inventory-section-count">{pendingCards.length} 项</span>
                  </div>
                  {renderCardsBlock(pendingCards)}
                </div>
              </div>
            ) : (
              renderCardsBlock(mixedInventoryCards)
            )}
          </section>
        ) : props.inventoryReadError || props.ingredientsReadError ? (
          <StateBlock
            status="error"
            title="库存读取失败"
            description="请检查网络连接后重试加载家庭库存。"
            actionLabel={props.onRetryWorkspaceRead ? '重试加载' : undefined}
            onAction={props.onRetryWorkspaceRead}
          />
        ) : (
          <EmptyState
            title={
              hasInventorySearch
                ? sourceFilter === 'food'
                  ? '没有找到匹配的成品速食库存'
                  : sourceFilter === 'ingredient'
                    ? '没有找到匹配的食材库存'
                    : '没有找到匹配的库存'
                : entryFilter === 'stocked' && entryOptionCounts.pending > 0
                  ? props.inventoryStorageFocus !== 'all'
                    ? `${props.inventoryStorageFocus}里还没有现货库存`
                    : '当前还没有现货库存'
                  : sourceFilter === 'food'
                    ? '还没有成品速食库存'
                    : sourceFilter === 'ingredient'
                      ? '还没有食材库存'
                      : '还没有库存'
            }
            description={
              hasInventorySearch
                ? props.inventoryStorageFocus !== 'all'
                  ? `当前 ${props.inventoryStorageFocus} 位置下没有匹配结果，试试切回全部位置或换个关键词。`
                  : sourceFilter === 'food'
                    ? '换个关键词试试，或者去食物页补充这份成品速食的库存信息。'
                    : sourceFilter === 'ingredient'
                      ? '换个关键词试试，或者先为常用食材加入库存。'
                      : '换个关键词试试，或者切换到食材或成品库存继续查看。'
                : entryFilter === 'stocked' && entryOptionCounts.pending > 0
                  ? '可以从「待补充库存」里快速补充家里常备食材，或点击右上角「快速加入库存」记录刚买回来的食材。'
                  : sourceFilter === 'food'
                    ? '成品速食的库存、到期和扣减信息会集中显示在这里。'
                    : sourceFilter === 'ingredient'
                      ? '先新增常用食材并加入库存，后面就能在这里集中处理提醒。'
                      : '食材库存和成品速食库存会一起汇总在这里，方便统一查看和处理。'
            }
            action={
              hasActiveFilters ? (
                <ActionButton tone="soft" size="compact" type="button" onClick={handleClearAllFilters}>
                  清空筛选
                </ActionButton>
              ) : entryFilter === 'stocked' && entryOptionCounts.pending > 0 && unifiedContext ? (
                <div className="ingredients-inventory-empty-actions">
                  <ActionButton
                    tone="soft"
                    size="compact"
                    type="button"
                    onClick={() => unifiedContext.onInventoryEntryFilterChange('pending')}
                  >
                    查看待补充库存（{entryOptionCounts.pending}）
                  </ActionButton>
                  <ActionButton
                    tone="secondary"
                    size="compact"
                    type="button"
                    onClick={() => props.onOpenInventoryOverlay()}
                  >
                    快速加入库存
                  </ActionButton>
                </div>
              ) : !hasInventorySearch && sourceFilter !== 'food' && props.summariesCount === 0 ? (
                <ActionButton tone="secondary" type="button" onClick={props.onOpenCreateView}>
                  新增食材
                </ActionButton>
              ) : undefined
            }
          />
        )}
      </div>
    </div>
  );
}

type ShoppingOverviewItem = {
  key: ShoppingCardFocus;
  label: string;
  count: number;
};

type ShoppingPanelProps = {
  operationBanner?: ReactNode;
  shoppingReadError?: boolean;
  onRetryWorkspaceRead?: () => void;
  shoppingOverview: ShoppingOverviewItem[];
  shoppingFocus: ShoppingCardFocus;
  shoppingSearch: string;
  pendingShoppingCards: ShoppingCardViewModel[];
  visiblePendingShoppingCards: ShoppingCardViewModel[];
  visiblePendingShoppingGroups: ShoppingCardGroupViewModel[];
  completedShoppingCards: ShoppingCardViewModel[];
  visibleCompletedShoppingCards: ShoppingCardViewModel[];
  doneShoppingTotalCount?: number;
  hasMoreDoneShopping?: boolean;
  isLoadingMoreDoneShopping?: boolean;
  loadMoreDoneShoppingError?: string | null;
  onLoadMoreDoneShopping?: () => void | Promise<void>;
  activeShoppingOverview: ShoppingOverviewItem | null;
  showCompletedShopping: boolean;
  isUpdatingShopping?: boolean;
  isClearingCompletedShopping?: boolean;
  isCreatingInventory?: boolean;
  onShoppingSearchChange: (value: string) => void;
  onShoppingFocusChange: (next: ShoppingCardFocus | ((current: ShoppingCardFocus) => ShoppingCardFocus)) => void;
  onOpenShoppingOverlay: () => void;
  onEditShopping?: (item: ShoppingListItem) => void;
  onMarkShoppingPurchasedOnly?: (item: ShoppingListItem) => void;
  onDeleteShopping?: (card: ShoppingCardViewModel) => void;
  onClearCompletedShopping?: () => void;
  onOpenInventoryFromShopping: (item: ShoppingListItem) => void;
  onOpenDetailView: (summary: IngredientSummaryViewModel) => void;
  onToggleCompletedShopping: () => void;
  onRestoreShopping: (item: ShoppingListItem) => void;
  IngredientWorkspaceIcon: IngredientWorkspaceIconComponent;
  ShoppingWorkRow: ShoppingWorkRowComponent;
  ShoppingHistoryRow: ShoppingHistoryRowComponent;
};

export function IngredientShoppingPanel(props: ShoppingPanelProps) {
  return (
    <div className="ingredients-panel-stack ingredients-shopping-stack">
      {props.operationBanner}

      <section className="ingredients-shopping-filter-shell" aria-label="采购筛选">
        <div className="ingredients-shopping-toolbar-tools">
          <label className="ingredients-search-field ingredients-shopping-search-field">
            <span className="ingredients-toolbar-label ingredients-catalog-label-with-icon">
              <props.IngredientWorkspaceIcon name="shopping" />
              搜索采购清单
            </span>
            <SearchField
              className="ingredients-shopping-search-input-shell"
              ariaLabel="搜索采购清单"
              placeholder="搜索名称、原因、分类或对应食材"
              value={props.shoppingSearch}
              leadingIcon={<props.IngredientWorkspaceIcon name="search" />}
              leadingIconClassName="ingredients-shopping-search-input-icon"
              onChange={props.onShoppingSearchChange}
              onClear={() => props.onShoppingSearchChange('')}
            />
          </label>
          <div className="ingredients-shopping-filter-group">
            <OptionChipGroup
              ariaLabel="采购清单筛选"
              value={props.shoppingFocus}
              options={props.shoppingOverview.map((item) => ({
                value: item.key,
                label: item.label,
                description: String(item.count),
              }))}
              className="ingredients-shopping-filter-row ingredients-shopping-filter-chip-group"
              onChange={(nextFocus) =>
                props.onShoppingFocusChange((current) => (current === nextFocus ? 'all' : nextFocus))
              }
            />
          </div>
          <button
            className="ingredients-shopping-clear-filter"
            type="button"
            onClick={() => {
              props.onShoppingSearchChange('');
              props.onShoppingFocusChange('all');
            }}
            disabled={!props.shoppingSearch.trim() && props.shoppingFocus === 'all'}
          >
            <span className="ingredients-shopping-clear-filter-icon" aria-hidden="true">
              <props.IngredientWorkspaceIcon name="reset" />
            </span>
            清空筛选
          </button>
        </div>
      </section>

      <section className="ingredients-workbench-section ingredients-shopping-stage">
        <div className="ingredients-purchase-section-head ingredients-shopping-stage-head">
          <div>
            <div className="ingredients-shopping-stage-title-line">
              <h3>采购清单</h3>
              <span>
                {props.visiblePendingShoppingCards.length} 项待买 ·{' '}
                {props.visiblePendingShoppingCards.filter((card) => card.hasAttention).length} 项建议优先购买
              </span>
            </div>
          </div>
        </div>

        {props.shoppingReadError && props.pendingShoppingCards.length > 0 ? (
          <div className="dashboard-inline-feedback" role="alert">
            <span>采购清单同步失败，当前展示上次已加载的内容。</span>
            {props.onRetryWorkspaceRead ? (
              <ActionButton type="button" tone="secondary" size="compact" onClick={props.onRetryWorkspaceRead}>
                重试加载
              </ActionButton>
            ) : null}
          </div>
        ) : null}

        {props.visiblePendingShoppingCards.length > 0 ? (
          <div className="ingredients-shopping-group-stack">
            {props.visiblePendingShoppingGroups.map((group) => (
              <section key={group.key} className={`ingredients-shopping-card-group group-${group.key}`}>
                <div className="ingredients-shopping-card-group-head">
                  <h4>{group.title}</h4>
                  <span>{group.cards.length} 项 · {group.detail}</span>
                </div>
                <div className="shopping-work-row-list">
                  {group.cards.map((card) => (
                    <props.ShoppingWorkRow
                      key={card.shoppingItem.id}
                      card={card}
                      onComplete={() => props.onOpenInventoryFromShopping(card.shoppingItem)}
                      onEdit={props.onEditShopping ? () => props.onEditShopping?.(card.shoppingItem) : undefined}
                      onMarkPurchasedOnly={
                        props.onMarkShoppingPurchasedOnly
                          ? () => props.onMarkShoppingPurchasedOnly?.(card.shoppingItem)
                          : undefined
                      }
                      onDetail={
                        card.linkedSummary
                          ? () => {
                              if (card.linkedSummary) {
                                props.onOpenDetailView(card.linkedSummary);
                              }
                            }
                          : undefined
                      }
                      isBusy={props.isUpdatingShopping || props.isCreatingInventory}
                    />
                  ))}
                </div>
              </section>
            ))}
          </div>
        ) : props.shoppingReadError && props.pendingShoppingCards.length === 0 ? (
          <StateBlock
            status="error"
            title="采购清单读取失败"
            description="请检查网络连接后重试加载采购清单。"
            actionLabel={props.onRetryWorkspaceRead ? '重试加载' : undefined}
            onAction={props.onRetryWorkspaceRead}
          />
        ) : (
          <EmptyState
            title={props.pendingShoppingCards.length === 0 ? '还没有待买内容' : '没有找到匹配的待买内容'}
            description={
              props.pendingShoppingCards.length === 0
                ? '当前没有待买内容，可以从库存提醒或食材卡片一键加入采购清单。'
                : props.shoppingFocus !== 'all'
                  ? `当前 ${props.activeShoppingOverview?.label ?? '筛选'} 下没有匹配结果，试试切回全部或换个关键词。`
                  : '换个关键词试试，或者直接添加新的待买内容。'
            }
            action={
              props.pendingShoppingCards.length === 0 ? (
                <ActionButton tone="secondary" type="button" onClick={props.onOpenShoppingOverlay}>
                  新增采购内容
                </ActionButton>
              ) : undefined
            }
          />
        )}
      </section>

      {(props.completedShoppingCards.length > 0 || (props.doneShoppingTotalCount ?? 0) > 0) && (
        <section className="ingredients-workbench-section shopping-history-shell">
          <div className="ingredients-purchase-section-head shopping-history-head">
            <div className="shopping-history-title-line">
              <h3>已购买记录</h3>
              <p className="subtle">方便回看已购买内容，需要时也能再次加入采购清单。</p>
            </div>
            <div className="shopping-history-head-actions">
              <Badge>{Math.max(props.completedShoppingCards.length, props.doneShoppingTotalCount ?? 0)} 项</Badge>
              {props.onClearCompletedShopping ? (
                <ActionButton
                  tone="secondary"
                  size="compact"
                  type="button"
                  className="shopping-history-clear-action"
                  disabled={Boolean(props.isUpdatingShopping || props.isClearingCompletedShopping)}
                  onClick={props.onClearCompletedShopping}
                >
                  {props.isClearingCompletedShopping ? '清空中…' : '清空已购'}
                </ActionButton>
              ) : null}
              <ActionButton
                tone="tertiary"
                size="compact"
                type="button"
                onClick={props.onToggleCompletedShopping}
              >
                {props.showCompletedShopping ? '收起购买记录' : '查看已购买'}
                <span
                  className={
                    props.showCompletedShopping
                      ? 'shopping-history-toggle-icon is-open'
                      : 'shopping-history-toggle-icon'
                  }
                  aria-hidden="true"
                >
                  <props.IngredientWorkspaceIcon name="chevronDown" />
                </span>
              </ActionButton>
            </div>
          </div>

          {props.showCompletedShopping ? (
            <>
              {props.visibleCompletedShoppingCards.length > 0 ? (
                <div className="shopping-history-row-list">
                  {props.visibleCompletedShoppingCards.map((card) => (
                    <props.ShoppingHistoryRow
                      key={card.shoppingItem.id}
                      card={card}
                      onRestore={() => props.onRestoreShopping(card.shoppingItem)}
                      onEdit={props.onEditShopping ? () => props.onEditShopping?.(card.shoppingItem) : undefined}
                      onDetail={
                        card.linkedSummary
                          ? () => {
                              if (card.linkedSummary) {
                                props.onOpenDetailView(card.linkedSummary);
                              }
                            }
                          : undefined
                      }
                      isBusy={props.isUpdatingShopping}
                    />
                  ))}
                </div>
              ) : (
                <EmptyState
                  title={
                    props.hasMoreDoneShopping
                      ? `当前已加载的 ${props.completedShoppingCards.length} 条已购买记录中没有匹配项`
                      : '没有找到匹配的已购买记录'
                  }
                  description={
                    props.hasMoreDoneShopping
                      ? '还有更多历史已购买记录尚未加载，可点击下方按钮继续加载，或清空搜索后再查看。'
                      : '当前搜索没有找到已购买记录，试试清空搜索后再查看。'
                  }
                />
              )}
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
            </>
          ) : null}
        </section>
      )}
    </div>
  );
}
