import {
  useState,
  type CSSProperties,
  type ComponentType,
  type CompositionEventHandler,
  type Dispatch,
  type ReactNode,
  type RefObject,
  type SetStateAction,
} from 'react';
import type { Food, InventoryOverviewItem, ShoppingListItem } from '../../api/types';
import { ConfirmDialog } from '../ui-kit';
import type { OverlayLayerProps } from './IngredientWorkspaceOverlayTypes';
import { IngredientHubView } from './IngredientHubView';
import { IngredientMobileView } from './IngredientMobileView';
import type { IngredientWorkspaceIconName } from './IngredientWorkspaceIcon';
import {
  IngredientCatalogPanel,
  IngredientInventoryPanel,
  IngredientShoppingPanel,
} from './IngredientWorkspacePanels';
import { IngredientWorkspaceFrame } from './IngredientWorkspaceFrame';
import type { InventoryStorageFocus, InventorySortMode } from './ingredientWorkspaceForms';
import type { InventoryEntryFilter } from './inventoryOverviewModel';
import type {
  IngredientSummaryViewModel,
  InventoryCardStatusViewModel,
  IngredientWorkspacePanel,
  InventoryStorageOverviewViewModel,
  PrioritySurfaceRow,
  ShoppingCardFocus,
  ShoppingCardGroupViewModel,
  ShoppingCardViewModel,
  ShoppingOverviewViewModel,
  StorageGroupViewModel,
} from './workspaceModel';
import type { ActionNeededCatalogItem } from './useIngredientWorkspaceData';
import type {
  CatalogStatusFilter,
  InventoryQuickFilter,
  MobileIngredientFilter,
} from './useIngredientWorkspaceState';

type InventoryStorageIllustrationComponent = ComponentType<{ storage: string }>;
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

export type IngredientHubPageProps = {
  isPhoneViewport?: boolean;
  noticeToast: ReactNode;
  overlays: OverlayLayerProps;
  workspaceMetrics: Array<{ label: string; value: string; detail?: string }>;
  desktopActions: ReactNode;
  panelItems: Array<{ value: IngredientWorkspacePanel; label: string; icon: ReactNode }>;
  activePanel: IngredientWorkspacePanel;
  openWorkspacePanel: (value: IngredientWorkspacePanel) => void;
  allAlertsCount: number;
  stockedIngredientCount: number;
  pendingShoppingCount: number;
  summariesCount: number;
  catalogSearch: string;
  appliedCatalogSearch?: string;
  setCatalogSearch: (value: string) => void;
  mobileIngredientFilter: MobileIngredientFilter;
  setMobileIngredientFilter: (value: MobileIngredientFilter) => void;
  mobileInventoryEntryFilter: InventoryEntryFilter;
  setMobileInventoryEntryFilter: (value: InventoryEntryFilter) => void;
  mobileStorageFocus: InventoryStorageFocus;
  setMobileStorageFocus: (value: InventoryStorageFocus | ((current: InventoryStorageFocus) => InventoryStorageFocus)) => void;
  mobilePriorityRows: Array<PrioritySurfaceRow & { summary: IngredientSummaryViewModel | null; food?: Food | null }>;
  foodPriorityRows?: Array<PrioritySurfaceRow & { food?: Food | null }>;
  actionNeededCatalogItems?: ActionNeededCatalogItem[];
  visibleActionNeededItems?: ActionNeededCatalogItem[];
  foodsReadError?: boolean;
  onRetryFoodsRead?: () => void;
  ingredientsReadError?: boolean;
  inventoryReadError?: boolean;
  shoppingReadError?: boolean;
  onRetryWorkspaceRead?: () => void;
  catalogSearchError?: boolean;
  onRetryCatalogSearch?: () => void;
  inventorySearchError?: boolean;
  onRetryInventorySearch?: () => void;
  inventoryOverviewError?: boolean;
  onRetryInventoryOverview?: () => void;
  onShoppingActionError?: (title: string, reason: unknown) => void;
  mobilePrioritySummaries?: IngredientSummaryViewModel[];
  mobileFoodStockItems: InventoryOverviewItem[];
  mobileStorageCards: InventoryStorageOverviewViewModel[];
  mobileCatalogSummaries: IngredientSummaryViewModel[];
  mobileCatalogResetKey: string;
  mobileShoppingCards: ShoppingCardViewModel[];
  mobileShoppingGroups: ShoppingCardGroupViewModel[];
  mobileHasCatalogFilters: boolean;
  notificationCenter?: ReactNode;
  openDetailView: (ingredientId: string) => void;
  openInventoryOverlay: (ingredientId?: string) => void;
  openConsumeOverlay: (ingredientId: string) => void;
  openShoppingOverlay: (options?: { ingredient?: IngredientSummaryViewModel['ingredient']; reason?: string; shoppingItem?: ShoppingListItem }) => void;
  openDestroyExpiredOverlay: (ingredientId: string) => void;
  openCreateView: () => void;
  openInventoryFromShopping: (item: ShoppingListItem) => void;
  openShoppingIntake?: (args?: { selectedItemId?: string }) => void;
  openReconciliation?: (args?: { scope?: 'suggested' | 'refrigerated' | 'frozen' | 'room_temperature' | 'all' }) => void;
  openOperationHistory?: (operationId?: string) => void;
  operationBanner?: ReactNode;
  onClearCompletedShopping?: () => Promise<unknown>;
  isClearingCompletedShopping?: boolean;
  openFoodStockMeal: (foodId: string, item?: InventoryOverviewItem) => void;
  openFoodStockEditor: (foodId: string, item?: InventoryOverviewItem) => void;
  openFoodShopping: (foodId: string) => void;
  buildPriorityStatus: (summary: IngredientSummaryViewModel) => InventoryCardStatusViewModel;
  buildCatalogStatus: (summary: IngredientSummaryViewModel) => {
    label: string;
    tone: 'stable' | 'warning' | 'danger' | 'empty';
    stockLine: string;
    hint: string;
  };
  buildInventorySummaryLine: (summary: IngredientSummaryViewModel) => string;
  buildShoppingReason: (summary: IngredientSummaryViewModel) => string;
  countDisposableExpiredItems: (summary: IngredientSummaryViewModel) => number;
  renderStorageIllustration: InventoryStorageIllustrationComponent;
  renderIcon: (name: IngredientWorkspaceIconName) => ReactNode;
  isUpdatingShopping?: boolean;
  isCreatingInventory?: boolean;
  isCatalogSearchFetching?: boolean;
  onCatalogSearchCompositionStart?: CompositionEventHandler<HTMLInputElement>;
  onCatalogSearchCompositionEnd?: CompositionEventHandler<HTMLInputElement>;
  catalogCountLabel: string;
  catalogCategoryFilter: string;
  catalogStatusFilter: CatalogStatusFilter;
  catalogCategories: string[];
  catalogStatusItems: Array<{ value: CatalogStatusFilter; label: string }>;
  catalogStatusCounts: Record<CatalogStatusFilter, number>;
  filteredSummaries: IngredientSummaryViewModel[];
  visibleFilteredSummaries: IngredientSummaryViewModel[];
  hasMoreCatalogSummaries: boolean;
  isLoadingMoreCatalogSummaries: boolean;
  onLoadMoreCatalogSummaries: () => void;
  catalogLoadMoreRef: RefObject<HTMLDivElement>;
  expandedCatalogIngredientId: string | null;
  catalogGridStyle: CSSProperties | undefined;
  setCatalogCategoryFilter: (value: string) => void;
  setCatalogStatusFilter: (value: CatalogStatusFilter) => void;
  openInventoryPanel: (focus?: InventoryQuickFilter) => void;
  toggleCatalogCard: (ingredientId: string) => void;
  catalogMeasureRef: RefObject<HTMLDivElement>;
  IngredientCatalogCard: IngredientCatalogCardComponent;
  inventorySearch: string;
  isInventorySearchFetching?: boolean;
  onInventorySearchCompositionStart?: CompositionEventHandler<HTMLInputElement>;
  onInventorySearchCompositionEnd?: CompositionEventHandler<HTMLInputElement>;
  setInventorySearch: (value: string) => void;
  inventoryQuickFilter: InventoryQuickFilter;
  setInventoryQuickFilter: (value: InventoryQuickFilter) => void;
  inventoryStorageFocus: InventoryStorageFocus;
  setInventoryStorageFocus: Dispatch<SetStateAction<InventoryStorageFocus>>;
  inventorySortMode: InventorySortMode;
  setInventorySortMode: Dispatch<SetStateAction<InventorySortMode>>;
  focusedInventorySummaries: IngredientSummaryViewModel[];
  inventoryStorageOverview: InventoryStorageOverviewViewModel[];
  inventoryGroups: StorageGroupViewModel[];
  InventoryStorageOverviewCard: InventoryStorageOverviewCardComponent;
  InventoryIngredientCard: InventoryIngredientCardComponent;
  shoppingOverview: ShoppingOverviewViewModel[];
  shoppingFocus: ShoppingCardFocus;
  setShoppingFocus: Dispatch<SetStateAction<ShoppingCardFocus>>;
  shoppingSearch: string;
  setShoppingSearch: (value: string) => void;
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
  activeShoppingOverview: ShoppingOverviewViewModel | null;
  showCompletedShopping: boolean;
  setShowCompletedShopping: Dispatch<SetStateAction<boolean>>;
  onUpdateShoppingItem: (payload: {
    itemId: string;
    payload: {
      expected_row_version: number;
      title?: string;
      quantity?: number | null;
      unit?: string | null;
      ingredient_id?: string | null;
      quantity_mode?: ShoppingListItem['quantity_mode'];
      display_label?: string | null;
      reason?: string;
      done?: boolean;
    };
  }) => Promise<unknown>;
  onDeleteShoppingItem: (itemId: string, expectedRowVersion: number) => Promise<unknown>;
  ShoppingWorkRow: ShoppingWorkRowComponent;
  ShoppingHistoryRow: ShoppingHistoryRowComponent;
  mobileDetailPopover?: ReactNode;
};

export function IngredientHubPage(props: IngredientHubPageProps) {
  const [confirmClearCompletedOpen, setConfirmClearCompletedOpen] = useState(false);

  async function handleRestoreShopping(item: ShoppingListItem) {
    try {
      await props.onUpdateShoppingItem({
        itemId: item.id,
        payload: { done: false, expected_row_version: item.row_version },
      });
    } catch (reason) {
      props.onShoppingActionError?.('重新加入采购清单失败', reason);
    }
  }

  async function handleMarkShoppingPurchasedOnly(item: ShoppingListItem) {
    try {
      await props.onUpdateShoppingItem({
        itemId: item.id,
        payload: { done: true, expected_row_version: item.row_version },
      });
    } catch (reason) {
      props.onShoppingActionError?.('标记已购买失败', reason);
      throw reason;
    }
  }

  async function confirmClearCompletedShopping() {
    if (!props.onClearCompletedShopping) return;
    try {
      await props.onClearCompletedShopping();
      setConfirmClearCompletedOpen(false);
    } catch (reason) {
      setConfirmClearCompletedOpen(false);
      props.onShoppingActionError?.('清空已购记录失败', reason);
    }
  }

  const activePanelContent = props.isPhoneViewport
    ? null
    : props.activePanel === 'catalog' ? (
      <IngredientCatalogPanel
        summariesCount={props.summariesCount}
        allAlertsCount={props.allAlertsCount}
        pendingShoppingCount={props.pendingShoppingCount}
        stockedIngredientCount={props.stockedIngredientCount}
        catalogCountLabel={props.catalogCountLabel}
        catalogSearch={props.catalogSearch}
        isCatalogSearchFetching={props.isCatalogSearchFetching}
        onCatalogSearchCompositionStart={props.onCatalogSearchCompositionStart}
        onCatalogSearchCompositionEnd={props.onCatalogSearchCompositionEnd}
        catalogCategoryFilter={props.catalogCategoryFilter}
        catalogStatusFilter={props.catalogStatusFilter}
        catalogCategories={props.catalogCategories}
        catalogStatusItems={props.catalogStatusItems}
        catalogStatusCounts={props.catalogStatusCounts}
        filteredSummaries={props.filteredSummaries}
        visibleFilteredSummaries={props.visibleFilteredSummaries}
        hasMoreCatalogSummaries={props.hasMoreCatalogSummaries}
        isLoadingMoreCatalogSummaries={props.isLoadingMoreCatalogSummaries}
        onLoadMoreCatalogSummaries={props.onLoadMoreCatalogSummaries}
        catalogLoadMoreRef={props.catalogLoadMoreRef}
        expandedCatalogIngredientId={props.expandedCatalogIngredientId}
        catalogGridStyle={props.catalogGridStyle}
        onCatalogSearchChange={props.setCatalogSearch}
        onCatalogCategoryFilterChange={props.setCatalogCategoryFilter}
        onCatalogStatusFilterChange={props.setCatalogStatusFilter}
        onResetCatalogFilters={() => {
          props.setCatalogSearch('');
          props.setCatalogCategoryFilter('all');
          props.setCatalogStatusFilter('all');
        }}
        onOpenInventoryPanelAlerted={() => props.openInventoryPanel('alerted')}
        onOpenShoppingPanel={() => props.openWorkspacePanel('shopping')}
        onOpenInventoryPanelAll={() => props.openInventoryPanel('all')}
        onOpenCreateView={props.openCreateView}
        onToggleCatalogCard={props.toggleCatalogCard}
        onOpenInventoryOverlay={props.openInventoryOverlay}
        onOpenConsumeOverlay={props.openConsumeOverlay}
        onOpenShoppingForSummary={(summary) =>
          props.openShoppingOverlay({
            ingredient: summary.ingredient,
            reason: props.buildShoppingReason(summary),
          })
        }
        onOpenHandleAlert={(summary) =>
          props.countDisposableExpiredItems(summary) > 0
            ? props.openDestroyExpiredOverlay(summary.ingredient.id)
            : props.openDetailView(summary.ingredient.id)
        }
        onOpenDetailView={props.openDetailView}
        foodPriorityRows={props.foodPriorityRows}
        actionNeededCatalogItems={props.actionNeededCatalogItems}
        visibleActionNeededItems={props.visibleActionNeededItems}
        foodsReadError={props.foodsReadError}
        onRetryFoodsRead={props.onRetryFoodsRead}
        ingredientsReadError={props.ingredientsReadError}
        inventoryReadError={props.inventoryReadError}
        onRetryWorkspaceRead={props.onRetryWorkspaceRead}
        catalogSearchError={props.catalogSearchError}
        onRetryCatalogSearch={props.onRetryCatalogSearch}
        onOpenFoodPriorityExpiry={props.openDestroyExpiredOverlay}
        onOpenFoodPriorityShopping={props.openFoodShopping}
        catalogMeasureRef={props.catalogMeasureRef}
        IngredientWorkspaceIcon={({ name }) => props.renderIcon(name as IngredientWorkspaceIconName)}
        IngredientCatalogCard={props.IngredientCatalogCard}
      />
    ) : props.activePanel === 'inventory' ? (
      <IngredientInventoryPanel
        operationBanner={props.operationBanner}
        summariesCount={props.summariesCount}
        ingredientsReadError={props.ingredientsReadError}
        inventoryReadError={props.inventoryReadError}
        onRetryWorkspaceRead={props.onRetryWorkspaceRead}
        inventorySearchError={props.inventorySearchError}
        onRetryInventorySearch={props.onRetryInventorySearch}
        inventoryOverviewError={props.inventoryOverviewError}
        onRetryInventoryOverview={props.onRetryInventoryOverview}
        inventorySearch={props.inventorySearch}
        isInventorySearchFetching={props.isInventorySearchFetching}
        onInventorySearchCompositionStart={props.onInventorySearchCompositionStart}
        onInventorySearchCompositionEnd={props.onInventorySearchCompositionEnd}
        inventoryQuickFilter={props.inventoryQuickFilter}
        inventoryStorageFocus={props.inventoryStorageFocus}
        inventorySortMode={props.inventorySortMode}
        focusedInventorySummaries={props.focusedInventorySummaries}
        inventoryStorageOverview={props.inventoryStorageOverview}
        inventoryGroups={props.inventoryGroups}
        onInventorySearchChange={props.setInventorySearch}
        onInventoryQuickFilterChange={props.setInventoryQuickFilter}
        onInventoryStorageFocusChange={props.setInventoryStorageFocus}
        onInventorySortModeChange={props.setInventorySortMode}
        onResetFilters={() => {
          props.setInventorySearch('');
          props.setInventoryQuickFilter('all');
          props.setInventoryStorageFocus('all');
          props.setInventorySortMode('default');
        }}
        onOpenInventoryOverlay={props.openInventoryOverlay}
        onOpenConsumeOverlay={props.openConsumeOverlay}
        onOpenShoppingForSummary={(summary) =>
          props.openShoppingOverlay({
            ingredient: summary.ingredient,
            reason: props.buildShoppingReason(summary),
          })
        }
        onOpenDetailView={(summary) => props.openDetailView(summary.ingredient.id)}
        onOpenDestroyExpiredOverlay={props.openDestroyExpiredOverlay}
        onOpenCreateView={props.openCreateView}
        IngredientWorkspaceIcon={({ name }) => props.renderIcon(name as IngredientWorkspaceIconName)}
        InventoryStorageOverviewCard={props.InventoryStorageOverviewCard}
        InventoryIngredientCard={props.InventoryIngredientCard}
      />
    ) : (
      <IngredientShoppingPanel
        operationBanner={props.operationBanner}
        shoppingReadError={props.shoppingReadError}
        onRetryWorkspaceRead={props.onRetryWorkspaceRead}
        shoppingOverview={props.shoppingOverview}
        shoppingFocus={props.shoppingFocus}
        shoppingSearch={props.shoppingSearch}
        pendingShoppingCards={props.pendingShoppingCards}
        visiblePendingShoppingCards={props.visiblePendingShoppingCards}
        visiblePendingShoppingGroups={props.visiblePendingShoppingGroups}
        completedShoppingCards={props.completedShoppingCards}
        visibleCompletedShoppingCards={props.visibleCompletedShoppingCards}
        doneShoppingTotalCount={props.doneShoppingTotalCount}
        hasMoreDoneShopping={props.hasMoreDoneShopping}
        isLoadingMoreDoneShopping={props.isLoadingMoreDoneShopping}
        loadMoreDoneShoppingError={props.loadMoreDoneShoppingError}
        onLoadMoreDoneShopping={props.onLoadMoreDoneShopping}
        activeShoppingOverview={props.activeShoppingOverview}
        showCompletedShopping={props.showCompletedShopping}
        isUpdatingShopping={props.isUpdatingShopping}
        isClearingCompletedShopping={props.isClearingCompletedShopping}
        isCreatingInventory={props.isCreatingInventory}
        onShoppingSearchChange={props.setShoppingSearch}
        onShoppingFocusChange={props.setShoppingFocus}
        onOpenShoppingOverlay={() => props.openShoppingOverlay()}
        onEditShopping={(item) => props.openShoppingOverlay({ shoppingItem: item })}
        onMarkShoppingPurchasedOnly={(item) => void handleMarkShoppingPurchasedOnly(item).catch(() => undefined)}
        onClearCompletedShopping={
          props.onClearCompletedShopping ? () => setConfirmClearCompletedOpen(true) : undefined
        }
        onOpenInventoryFromShopping={props.openInventoryFromShopping}
        onOpenDetailView={(summary) => props.openDetailView(summary.ingredient.id)}
        onToggleCompletedShopping={() => props.setShowCompletedShopping((current) => !current)}
        onRestoreShopping={(item) => void handleRestoreShopping(item)}
        IngredientWorkspaceIcon={({ name }) => props.renderIcon(name as IngredientWorkspaceIconName)}
        ShoppingWorkRow={props.ShoppingWorkRow}
        ShoppingHistoryRow={props.ShoppingHistoryRow}
      />
    );

  return (
    <IngredientWorkspaceFrame
      noticeToast={props.noticeToast}
      overlays={props.overlays}
    >
      <IngredientHubView
        isPhoneViewport={props.isPhoneViewport}
        mobileView={
          props.isPhoneViewport ? (
            <>
              <IngredientMobileView
                activePanel={props.activePanel}
                onSwitchPanel={props.openWorkspacePanel}
                allAlertsCount={props.allAlertsCount}
                stockedIngredientCount={props.stockedIngredientCount}
                pendingShoppingCount={props.pendingShoppingCount}
                summariesCount={props.summariesCount}
                catalogSearch={props.catalogSearch}
                appliedCatalogSearch={props.appliedCatalogSearch}
                setCatalogSearch={props.setCatalogSearch}
                shoppingSearch={props.shoppingSearch}
                setShoppingSearch={props.setShoppingSearch}
                mobileIngredientFilter={props.mobileIngredientFilter}
                setMobileIngredientFilter={props.setMobileIngredientFilter}
                mobileInventoryEntryFilter={props.mobileInventoryEntryFilter}
                setMobileInventoryEntryFilter={props.setMobileInventoryEntryFilter}
                mobileStorageFocus={props.mobileStorageFocus}
                setMobileStorageFocus={props.setMobileStorageFocus}
                mobilePriorityRows={props.mobilePriorityRows}
                foodsReadError={props.foodsReadError}
                onRetryFoodsRead={props.onRetryFoodsRead}
                ingredientsReadError={props.ingredientsReadError}
                inventoryReadError={props.inventoryReadError}
                shoppingReadError={props.shoppingReadError}
                onRetryWorkspaceRead={props.onRetryWorkspaceRead}
                catalogSearchError={props.catalogSearchError}
                onRetryCatalogSearch={props.onRetryCatalogSearch}
                inventoryOverviewError={props.inventoryOverviewError}
                onRetryInventoryOverview={props.onRetryInventoryOverview}
                mobilePrioritySummaries={props.mobilePrioritySummaries}
                mobileFoodStockItems={props.mobileFoodStockItems}
                mobileStorageCards={props.mobileStorageCards}
                mobileCatalogSummaries={props.mobileCatalogSummaries}
                mobileCatalogResetKey={props.mobileCatalogResetKey}
                mobileShoppingCards={props.mobileShoppingCards}
                mobileShoppingGroups={props.mobileShoppingGroups}
                completedShoppingCards={props.completedShoppingCards}
                doneShoppingTotalCount={props.doneShoppingTotalCount}
                hasMoreDoneShopping={props.hasMoreDoneShopping}
                isLoadingMoreDoneShopping={props.isLoadingMoreDoneShopping}
                loadMoreDoneShoppingError={props.loadMoreDoneShoppingError}
                onLoadMoreDoneShopping={props.onLoadMoreDoneShopping}
                showCompletedShopping={props.showCompletedShopping}
                onToggleCompletedShopping={() => props.setShowCompletedShopping((current) => !current)}
                onRestoreShopping={handleRestoreShopping}
                onMarkShoppingPurchasedOnly={handleMarkShoppingPurchasedOnly}
                mobileHasCatalogFilters={props.mobileHasCatalogFilters}
                notificationCenter={props.notificationCenter}
                openDetailView={props.openDetailView}
                openInventoryOverlay={props.openInventoryOverlay}
                openConsumeOverlay={props.openConsumeOverlay}
                openShoppingOverlay={props.openShoppingOverlay}
                openDestroyExpiredOverlay={props.openDestroyExpiredOverlay}
                openCreateView={props.openCreateView}
                openInventoryFromShopping={props.openInventoryFromShopping}
                openShoppingIntake={props.openShoppingIntake}
                openReconciliation={props.openReconciliation}
                openOperationHistory={props.openOperationHistory}
                operationBanner={props.operationBanner}
                onClearCompletedShopping={
                  props.onClearCompletedShopping ? () => setConfirmClearCompletedOpen(true) : undefined
                }
                isClearingCompletedShopping={props.isClearingCompletedShopping}
                openFoodStockMeal={props.openFoodStockMeal}
                openFoodStockEditor={props.openFoodStockEditor}
                openFoodShopping={props.openFoodShopping}
                onDeleteShoppingItem={props.onDeleteShoppingItem}
                onShoppingActionError={props.onShoppingActionError}
                buildPriorityStatus={props.buildPriorityStatus}
                buildCatalogStatus={props.buildCatalogStatus}
                buildInventorySummaryLine={props.buildInventorySummaryLine}
                buildShoppingReason={props.buildShoppingReason}
                countDisposableExpiredItems={props.countDisposableExpiredItems}
                renderStorageIllustration={(storage) => <props.renderStorageIllustration storage={storage} />}
                renderIcon={(name) => props.renderIcon(name as IngredientWorkspaceIconName)}
                isUpdatingShopping={props.isUpdatingShopping}
                isCreatingInventory={props.isCreatingInventory}
                isCatalogSearchFetching={props.isCatalogSearchFetching}
                onCatalogSearchCompositionStart={props.onCatalogSearchCompositionStart}
                onCatalogSearchCompositionEnd={props.onCatalogSearchCompositionEnd}
              />
              {props.mobileDetailPopover}
            </>
          ) : null
        }
        workspaceMetrics={props.workspaceMetrics}
        onMetricClick={(label) => {
          if (label === '提醒') {
            props.openInventoryPanel('alerted');
          } else if (label === '待买') {
            props.openWorkspacePanel('shopping');
          } else if (label === '在库食材') {
            props.openInventoryPanel('all');
          }
        }}
        desktopActions={props.desktopActions}
        panelItems={props.panelItems}
        activePanel={props.activePanel}
        onPanelChange={props.openWorkspacePanel}
        activePanelContent={activePanelContent}
      />

      <ConfirmDialog
        open={confirmClearCompletedOpen}
        portal
        title="清空所有已购买记录？"
        description="将永久移除全部已完成采购记录，不会影响已有库存和食材档案。"
        confirmLabel={props.isClearingCompletedShopping ? '清空中…' : '确认清空'}
        cancelLabel="取消"
        closeLabel="关闭"
        tone="danger"
        isSubmitting={Boolean(props.isClearingCompletedShopping)}
        rootClassName="ingredient-workspace-overlay-root"
        onConfirm={() => void confirmClearCompletedShopping()}
        onCancel={() => setConfirmClearCompletedOpen(false)}
      />
    </IngredientWorkspaceFrame>
  );
}
