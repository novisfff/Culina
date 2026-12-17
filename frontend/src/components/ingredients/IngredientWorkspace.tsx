import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type FormEvent, type ReactNode } from 'react';
import { invalidateAfterFoodChanged } from '../../api/cacheInvalidation';
import type {
  ConsumeInventoryResponse,
  CorrectInventoryExpiryDateRequest,
  DisposeExpiredInventoryRequest,
  DisposeExpiredInventoryResponse,
  SnoozeExpiryAlertsRequest,
  Food,
  Ingredient,
  IngredientExpiryMode,
  IngredientInventoryState,
  IngredientUnitConversion,
  InventoryItem,
  InventoryOverviewItem,
  InventoryStatus,
  MealType,
  RecordMealResponse,
  Recipe,
  ShoppingListItem,
  UpsertIngredientInventoryStateRequest,
} from '../../api/types';
import { todayKey } from '../../lib/ui';
import { businessDateKey } from '../../lib/date';
import type { AiRenderPayload } from '../../lib/aiImages';
import { useDebouncedSearchValue, useSearchCompositionState } from '../../hooks/useDebouncedValue';
import { usePagedList } from '../../hooks/usePagedList';
import { useNotice } from '../../hooks/useNotice';
import {
  ActionButton,
} from '../ui-kit';
import { tracksIngredientQuantity } from '../../lib/ingredientTracking';
import type { ExpiryInventoryActionGroup } from '../../features/inventory/inventoryActionModel';
import { createMealBusinessDate, createMealRecordDateOptions } from '../../features/meals/MealComposerModel';
import { IngredientInventoryCard } from './IngredientInventoryCard';
import { ShoppingHistoryRow as IngredientShoppingHistoryRow } from './ShoppingHistoryRow';
import { ShoppingWorkRow } from './ShoppingWorkRow';
import { IngredientWorkspaceIcon, type IngredientWorkspaceIconName } from './IngredientWorkspaceIcon';
import { IngredientWorkspaceEditorOverlay } from './IngredientWorkspaceEditorOverlay';
import { IngredientWorkspaceDesktopActions } from './IngredientWorkspaceDesktopActions';
import { IngredientWorkspaceNotice } from './IngredientWorkspaceNotice';
import {
  isPendingShopping,
  resolveErrorMessage,
} from './ingredientWorkspaceHelpers';
import { IngredientQuickDetailPopover } from './IngredientQuickDetailPopover';
import { IngredientCatalogCard as ExtractedIngredientCatalogCard } from './IngredientCatalogCard';
import type { MealRecordResult } from '../../features/meals/useMealRecordResultState';
import {
  buildIngredientSummaries,
  buildInventoryCardPresentation,
  buildInventoryCardStatus,
  buildInventorySummaryLine,
  buildInventoryTotalLabel,
  buildCatalogCardStatus,
  buildCatalogExpandedNote,
  getIngredientAlertTone,
  resolveShoppingReason,
  countDisposableExpiredInventoryItems,
  filterIngredientSummariesByCatalogStatus,
  type IngredientSummaryViewModel,
  type IngredientWorkspacePanel,
  type ShoppingCardViewModel,
} from './workspaceModel';
import {
  defaultIngredientForm,
  resolveInventoryStatusForStorage,
  type IngredientCreateFormState,
} from './ingredientWorkspaceForms';
import { IngredientDetailView } from './IngredientDetailView';
import { IngredientDetailPage } from './IngredientDetailPage';
import { IngredientWorkspaceHubRoute } from './IngredientWorkspaceHubRoute';
import type { IngredientHubPageProps } from './IngredientHubPage';
import { IngredientWorkspaceMobileDetailPopover } from './IngredientWorkspaceMobileDetailPopover';
import {
  IngredientStorageIcon,
  IngredientStorageIllustration,
  IngredientStorageOverviewCard,
} from './IngredientStorageOverviewCard';
import {
  buildUnifiedInventoryGroups,
  buildUnifiedInventorySummary,
  filterUnifiedInventoryItems,
  parseUnifiedFoodStockQuantity,
  resolveUnifiedFoodStockDeductQuantity,
  type InventoryEntryFilter,
} from './inventoryOverviewModel';
import { useIngredientWorkspaceEffects } from './useIngredientWorkspaceEffects';
import { useIngredientWorkspaceData } from './useIngredientWorkspaceData';
import { useIngredientEditorState } from './useIngredientEditorState';
import { useIngredientActionState } from './useIngredientActionState';
import {
  useIngredientOverlayState,
} from './useIngredientOverlayState';
import {
  readPersistedIngredientWorkspaceState,
  STORAGE_SHELF_IDEAL_WIDTH,
  STORAGE_SHELF_MAX_DISPLAY_COLUMNS,
  type CatalogStatusFilter,
  type InventoryQuickFilter,
  type InventorySourceFilter,
  type PersistedIngredientWorkspaceState,
  useIngredientWorkspaceState,
} from './useIngredientWorkspaceState';
import { buildIngredientImagePayload, formatExpiryRuleLabel, formatLowStockRuleLabel } from './ingredientWorkspaceModels';
import { buildIngredientDetailViewModel } from './IngredientWorkspaceViewModel';
import {
  useIngredientFoodStockState,
} from './useIngredientFoodStockState';
import { IngredientFoodStockRecordController } from './IngredientFoodStockRecordController';
import { useIngredientFoodStockActions } from './useIngredientFoodStockActions';
import { useIngredientWorkspaceSearch } from './useIngredientWorkspaceSearch';
import {
  useIngredientInventoryRefresh,
  useIngredientInventoryOperationInvalidation,
  useIngredientShoppingInvalidation,
} from './useIngredientInventoryRefresh';
import { useIngredientFoodLookup } from './useIngredientFoodLookup';
import { useIngredientFoodStockNavigation } from './useIngredientFoodStockNavigation';
import { useIngredientWorkspaceNavigationEffects } from './useIngredientWorkspaceNavigationEffects';
import type { IngredientWorkspaceProps } from './IngredientWorkspaceTypes';
import { useCompactMealRecordController } from '../../features/meals/useCompactMealRecordController';
import { SmartEntityDeletionDialog } from '../../features/deletion/SmartEntityDeletionDialog';
import {
  useSmartEntityDeletion,
  type SmartDeletionOutcome,
  type SmartDeletionTarget,
} from '../../features/deletion/useSmartEntityDeletion';

const PANEL_ITEMS: Array<{ value: IngredientWorkspacePanel; label: string; icon: IngredientWorkspaceIconName }> = [
  { value: 'catalog', label: '食材库', icon: 'archive' },
  { value: 'inventory', label: '库存', icon: 'inventory' },
  { value: 'shopping', label: '采购', icon: 'shopping' },
];
const CATALOG_STATUS_FILTERS: Array<{ value: CatalogStatusFilter; label: string }> = [
  { value: 'all', label: '全部' },
  { value: 'actionNeeded', label: '需要处理' },
  { value: 'expired', label: '已过期' },
  { value: 'expiring', label: '临期' },
  { value: 'lowStock', label: '库存不足' },
  { value: 'stable', label: '正常' },
];

export function IngredientWorkspace(props: IngredientWorkspaceProps) {
  const lookupFood = useIngredientFoodLookup();
  const invalidateInventoryOperation = useIngredientInventoryOperationInvalidation();
  const invalidateShopping = useIngredientShoppingInvalidation();
  const todayDate = todayKey();
  const mealBusinessDate = createMealBusinessDate();
  const foodStockRecordDateOptions = useMemo(
    () => createMealRecordDateOptions(mealBusinessDate),
    [mealBusinessDate]
  );
  const [persistedWorkspaceState] = useState<PersistedIngredientWorkspaceState>(readPersistedIngredientWorkspaceState);
  const [transientIngredient, setTransientIngredient] = useState<Ingredient | null>(null);
  const [transientShoppingFood, setTransientShoppingFood] = useState<Food | null>(null);
  // Compact ordinary Food record (Task 15) — independent of inventory.
  const {
    inventoryFollowUp,
    setInventoryFollowUp,
    foodStockDeductDialog,
    setFoodStockDeductDialog,
    foodStockAdjustDialog,
    setFoodStockAdjustDialog,
    foodStockSubmitting,
    setFoodStockSubmitting,
    setFoodStockRestockQuantity,
    setFoodStockRestockExpiryDays,
    setFoodStockRestockSource,
  } = useIngredientFoodStockState(todayDate);
  const compactFoodRecord = useCompactMealRecordController<InventoryOverviewItem>({
    recipes: props.recipes,
    recordMeal: props.recordMeal,
    loadMealCandidates: props.loadMealCandidates,
    onRecordSuccess: props.onRecordSuccess,
    onSuccess: (_response, submitted) => {
      setInventoryFollowUp({
        item: submitted.meta,
        stockQuantity: submitted.meta.quantity && submitted.meta.quantity > 0 ? '1' : '',
        error: null,
      });
    },
  });
  const [editingIngredientId, setEditingIngredientId] = useState<string | null>(
    persistedWorkspaceState.editingIngredientId ?? null
  );
  const [isPhoneDetailViewport, setIsPhoneDetailViewport] = useState(() =>
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia('(max-width: 767px)').matches
      : false
  );
  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mediaQuery = window.matchMedia('(max-width: 767px)');
    const handleChange = () => setIsPhoneDetailViewport(mediaQuery.matches);
    handleChange();
    mediaQuery.addEventListener('change', handleChange);
    return () => mediaQuery.removeEventListener('change', handleChange);
  }, []);
  const isPhoneViewport = props.isPhoneViewport ?? isPhoneDetailViewport;
  const [ingredientForm, setIngredientForm] = useState<IngredientCreateFormState>(
    () => persistedWorkspaceState.ingredientForm ?? defaultIngredientForm()
  );
  const ingredientOptions = (() => {
    const activeIngredients = props.ingredients.filter((item) => !item.archived_at);
    if (!transientIngredient || transientIngredient.archived_at) {
      return activeIngredients;
    }
    const others = activeIngredients.filter((item) => item.id !== transientIngredient.id);
    // Prefer the local transitioned/saved snapshot so dual-write recovery can update mode/version
    // before query invalidation lands.
    return [transientIngredient, ...others];
  })();
  const readyFoodOptions = useMemo(
    () => {
      const sourceFoods =
        transientShoppingFood && !props.foods.some((food) => food.id === transientShoppingFood.id)
          ? [transientShoppingFood, ...props.foods]
          : props.foods;
      return sourceFoods.filter((food) => ['readyMade', 'instant', 'packaged'].includes(food.type));
    },
    [props.foods, transientShoppingFood]
  );
  const { notice, showNotice, clearNotice } = useNotice();
  const smartDelete = useSmartEntityDeletion();
  const {
    workspaceView,
    setWorkspaceView,
    activePanel,
    setActivePanel,
    selectedIngredientId,
    setSelectedIngredientId,
    expandedCatalogIngredientId,
    setExpandedCatalogIngredientId,
    catalogSearch,
    setCatalogSearch,
    catalogCategoryFilter,
    setCatalogCategoryFilter,
    catalogStatusFilter,
    setCatalogStatusFilter,
    inventorySearch,
    setInventorySearch,
    inventorySourceFilter,
    setInventorySourceFilter,
    inventoryEntryFilter,
    setInventoryEntryFilter,
    inventoryViewMode,
    setInventoryViewMode,
    inventoryQuickFilter,
    setInventoryQuickFilter,
    inventoryStorageFocus,
    setInventoryStorageFocus,
    inventorySortMode,
    setInventorySortMode,
    shoppingSearch,
    setShoppingSearch,
    shoppingFocus,
    setShoppingFocus,
    mobileIngredientFilter,
    setMobileIngredientFilter,
    mobileInventoryEntryFilter,
    setMobileInventoryEntryFilter,
    mobileStorageFocus,
    setMobileStorageFocus,
    showCompletedShopping,
    setShowCompletedShopping,
    catalogColumns,
    setCatalogColumns,
    catalogCardWidth,
    setCatalogCardWidth,
    catalogMeasureRef,
    openWorkspacePanel,
    openInventoryPanel,
    openShoppingPanel,
    toggleCatalogCard,
    openDetailView,
    goBackToWorkspace,
  } = useIngredientWorkspaceState({
    persistedWorkspaceState,
    ingredientIds: props.ingredients.map((item) => item.id),
    navigationRequest: props.navigationRequest,
    onNavigationRequestConsumed: props.onNavigationRequestConsumed,
    editingIngredientId,
    ingredientForm,
  });
  const {
    catalogSearchComposition,
    inventorySearchComposition,
    inventoryOverviewQuery,
    appliedCatalogSearch,
    appliedInventorySearch,
    catalogSearchMatchedIngredientIds,
    inventorySearchMatchedIngredientIds,
    unifiedInventoryItems,
    entryFilterBaseUnifiedInventoryItems,
    filteredUnifiedInventoryItems,
    unifiedInventoryGroups,
    unifiedInventorySummary,
    unifiedInventoryEntrySummary,
    mobileFoodStockItems,
    isCatalogSearchFetching,
    isInventorySearchFetching,
    catalogSearchError,
    inventorySearchError,
    inventoryOverviewError,
    retryCatalogSearch,
    retryInventorySearch,
    retryInventoryOverview,
  } = useIngredientWorkspaceSearch({
    catalogSearch,
    inventorySearch,
    inventorySourceFilter,
    inventoryEntryFilter,
    inventoryQuickFilter,
    inventoryStorageFocus,
    enableInventoryOverview: isPhoneViewport || activePanel === 'inventory',
  });
  const {
    summaries,
    catalogCategories,
    filteredSummaries,
    catalogCountLabel,
    catalogStatusCounts,
    inventoryStorageOverview,
    focusedInventorySummaries,
    inventoryGroups,
    selectedIngredient,
    allAlerts,
    inventoryActionGroups,
    expiryActionGroups,
    priorityActionCount,
    pendingShopping,
    completedShoppingCards,
    pendingShoppingCards,
    visiblePendingShoppingCards,
    visiblePendingShoppingGroups,
    visibleCompletedShoppingCards,
    shoppingOverview,
    activeShoppingOverview,
    stockedIngredientCount,
    workspaceMetrics,
    mobilePriorityRows,
    foodPriorityRows,
    actionNeededCatalogItems,
    mobilePrioritySummaries,
    mobileStorageCards,
    mobileCatalogSummaries,
    mobileShoppingCards,
    mobileShoppingGroups,
    mobileHasCatalogFilters,
    quickRestockIngredients,
  } = useIngredientWorkspaceData({
    // Keep canonical workspace data intact so panel-scoped search queries only
    // narrow their own list projections and never strip detail/summary batches.
    ingredients: props.ingredients,
    inventoryItems: props.inventoryItems,
    inventoryStates: props.inventoryStates ?? [],
    recipes: props.recipes,
    foods: readyFoodOptions,
    foodsReadError: props.foodsReadError,
    shoppingItems: props.shoppingItems,
    ingredientOptions,
    selectedIngredientId,
    catalogSearch: appliedCatalogSearch,
    catalogSearchMatchedIngredientIds,
    catalogCategoryFilter,
    catalogStatusFilter,
    inventoryQuickFilter,
    inventorySearch: appliedInventorySearch,
    inventorySearchMatchedIngredientIds,
    inventoryStorageFocus,
    inventorySortMode,
    shoppingSearch,
    shoppingFocus,
    mobileIngredientFilter,
    mobileInventoryEntryFilter,
    mobileStorageFocus,
    filterIngredientSummariesByCatalogStatus,
    isPendingShopping,
  });
  const mobileCatalogResetKey = [
    appliedCatalogSearch,
    mobileIngredientFilter,
    mobileInventoryEntryFilter,
    mobileStorageFocus,
  ].join('|');
  const mobileHasCatalogFiltersForUi =
    Boolean(catalogSearch.trim()) || mobileHasCatalogFilters;
  const catalogDisplayCount =
    catalogStatusFilter === 'actionNeeded'
      ? actionNeededCatalogItems.length
      : filteredSummaries.length;
  const catalogCardPager = usePagedList({
    itemCount: catalogDisplayCount,
    resetKey: [
      activePanel,
      appliedCatalogSearch,
      catalogCategoryFilter,
      catalogStatusFilter,
    ].join('|'),
  });
  const visibleFilteredSummaries = filteredSummaries.slice(0, catalogCardPager.visibleCount);
  const visibleActionNeededItems = actionNeededCatalogItems.slice(0, catalogCardPager.visibleCount);
  const maxCatalogItems = Math.max(STORAGE_SHELF_MAX_DISPLAY_COLUMNS, catalogDisplayCount);

  const editorState = useIngredientEditorState({
    editingIngredientId,
    setEditingIngredientId,
    ingredientForm,
    setIngredientForm,
    ingredientOptions,
    inventoryItems: props.inventoryItems,
    inventoryStates: props.inventoryStates,
    setTransientIngredient,
    setSelectedIngredientId,
    setWorkspaceView,
    setInventoryForm: (value) => setInventoryForm(value),
    setInventoryAdvancedOpen: (value) => setInventoryAdvancedOpen(value),
    setOverlayMode: (value) => setOverlayMode(value),
    isCreatingIngredient: props.isCreatingIngredient,
    isUpdatingIngredient: props.isUpdatingIngredient,
    createIngredient: props.createIngredient,
    updateIngredient: props.updateIngredient,
    transitionIngredientTrackingMode: props.transitionIngredientTrackingMode,
    onTrackingTransitionSettled: async () => {
      // Invalidate only after the dual-write path finishes (success or recovered transition),
      // so inventory/state refresh does not land under an open transition dialog.
      await invalidateInventoryOperation();
    },
    showNotice,
    resolveErrorMessage,
  });

  const inventoryActionReferenceDate = businessDateKey();

  const {
    overlayMode,
    setOverlayMode,
    inventoryForm,
    setInventoryForm,
    consumeForm,
    setConsumeForm,
    shoppingForm,
    setShoppingForm,
    editingShoppingItemId,
    editingShoppingItemRowVersion,
    editingShoppingItemDone,
    inventoryActionIngredientId,
    inventoryActionGroup,
    inventoryActionBusy,
    setInventoryActionBusy,
    inventoryActionError,
    setInventoryActionError,
    inventoryActionConflict,
    setInventoryActionConflict,
    overlayFormError,
    setOverlayFormError,
    inventoryAdvancedOpen,
    setInventoryAdvancedOpen,
    openInventoryOverlay,
    openConsumeOverlay,
    openInventoryFromShopping,
    openShoppingOverlay,
    openDestroyExpiredOverlay,
    closeOverlay,
  } = useIngredientOverlayState({
    ingredientOptions,
    foodOptions: readyFoodOptions,
    summaries,
    inventoryActionGroups: expiryActionGroups,
    referenceDate: inventoryActionReferenceDate,
    onRequireCreate: () => {
      setActivePanel('catalog');
      editorState.openCreateView();
    },
    onOpenShoppingIntake: (item) => {
      if (props.openShoppingIntake) {
        props.openShoppingIntake({ selectedItemId: item.id });
        return;
      }
    },
  });

  // Consume shopping/priority navigation once by requestId; do not keep shopping form state in home.
  useIngredientWorkspaceNavigationEffects({
    ingredients: props.ingredients,
    navigationRequest: props.navigationRequest,
    onNavigationRequestConsumed: props.onNavigationRequestConsumed,
    openCreateView: editorState.openCreateView,
    openShoppingOverlay,
  });
  const selectedInventoryIngredient =
    ingredientOptions.find((item) => item.id === inventoryForm.ingredientId) ?? null;

  useIngredientWorkspaceEffects({
    ingredients: props.ingredients,
    transientIngredient,
    setTransientIngredient,
    selectedIngredientId,
    setSelectedIngredientId,
    summaries,
    expandedCatalogIngredientId,
    setExpandedCatalogIngredientId,
    filteredSummaries,
    editingIngredientId,
    setEditingIngredientId,
    ingredientOptions,
    workspaceView,
    setIngredientForm,
    showCompletedShopping,
    setShowCompletedShopping,
    completedShoppingCount: completedShoppingCards.length,
    catalogCategoryFilter,
    catalogCategories,
    setCatalogCategoryFilter,
    activePanel,
    isPhoneViewport,
    catalogMeasureRef,
    maxCatalogItems,
    setCatalogColumns,
    setCatalogCardWidth,
    storageShelfIdealWidth: STORAGE_SHELF_IDEAL_WIDTH,
    storageShelfMaxDisplayColumns: STORAGE_SHELF_MAX_DISPLAY_COLUMNS,
  });

  const refreshInventoryActionGroup = useIngredientInventoryRefresh({
    recipes: props.recipes,
    referenceDate: inventoryActionReferenceDate,
  });

  const inFlightSubmissionsRef = useRef({ shopping: false, inventory: false, consume: false });
  const isSubmittingShopping = Boolean(props.isCreatingShopping || (editingShoppingItemId && props.isUpdatingShopping));
  const {
    submitInventory,
    submitShopping,
    submitConsume,
    disposeInventoryBatch,
    deleteEditingShoppingItem,
    disposeSelectedInventoryBatches,
    snoozeSelectedInventoryAlerts,
    correctSelectedInventoryExpiryDate,
  } = useIngredientActionState({
    invalidateInventoryOperation,
    invalidateShopping,
    ingredientOptions,
    foodOptions: readyFoodOptions,
    summaries,
    inventoryForm,
    setInventoryForm,
    setInventoryAdvancedOpen,
    consumeForm,
    shoppingForm,
    setShoppingForm,
    editingShoppingItemId,
    editingShoppingItemRowVersion,
    inventoryActionIngredientId,
    inventoryActionGroup,
    selectedInventoryIngredient,
    setSelectedIngredientId,
    closeOverlay,
    setInventoryActionBusy,
    setInventoryActionError,
    setInventoryActionConflict,
    setOverlayFormError,
    createInventory: props.createInventory,
    upsertInventoryState: props.upsertInventoryState,
    snoozeStateExpiryAlert: props.snoozeStateExpiryAlert,
    correctStateExpiryDate: props.correctStateExpiryDate,
    setInventoryStateAbsent: props.setInventoryStateAbsent,
    consumeInventory: props.consumeInventory,
    disposeInventory: props.disposeInventory,
    disposeExpiredInventory: props.disposeExpiredInventory,
    snoozeInventoryExpiryAlerts: props.snoozeInventoryExpiryAlerts,
    correctInventoryExpiryDate: props.correctInventoryExpiryDate,
    refreshInventoryActionGroup,
    createShoppingItem: props.createShoppingItem,
    updateShoppingItem: props.updateShoppingItem,
    deleteShoppingItem: props.deleteShoppingItem,
    showNotice,
    resolveErrorMessage,
    isSubmittingShopping,
    isCreatingInventory: props.isCreatingInventory,
    isConsumingInventory: props.isConsumingInventory,
    inFlightSubmissionsRef,
  });

  const desktopActions = (
    <IngredientWorkspaceDesktopActions
      activePanel={activePanel}
      onCreateIngredient={editorState.openCreateView}
      onReconciliation={() => props.openReconciliation?.({ scope: 'suggested' })}
      onInventoryOverlay={() => openInventoryOverlay()}
      onShoppingIntake={() => props.openShoppingIntake?.()}
      onShoppingOverlay={() => openShoppingOverlay()}
      onOperationHistory={props.openOperationHistory ? () => props.openOperationHistory?.() : undefined}
    />
  );
  const activePanelBackLabel =
    activePanel === 'inventory' ? '返回库存' : activePanel === 'shopping' ? '返回采购' : '返回食材库';
  const catalogGridStyle = {
    '--ingredients-catalog-columns': String(catalogColumns),
    '--ingredients-catalog-card-width': `${catalogCardWidth}px`,
  } as CSSProperties;
  const noticeToast = <IngredientWorkspaceNotice notice={notice} onClose={clearNotice} />;
  const openCreateView = editorState.openCreateView;
  const openEditView = editorState.openEditView;
  const goBackFromIngredientForm = editorState.goBackFromIngredientForm;
  const applyIngredientCategoryPreset = editorState.applyIngredientCategoryPreset;
  const isIngredientFormSubmitting = Boolean(props.isCreatingIngredient || props.isUpdatingIngredient);
  const closeIngredientFormIfAllowed = () => {
    if (!isIngredientFormSubmitting) {
      goBackFromIngredientForm();
    }
  };
  const overlayLayerProps = {
    overlayMode,
    closeOverlay,
    inventoryForm,
    setInventoryForm,
    inventoryAdvancedOpen,
    setInventoryAdvancedOpen,
    consumeForm,
    setConsumeForm,
    shoppingForm,
    setShoppingForm,
    inventoryActionIngredientId,
    inventoryActionGroup,
    inventoryActionReferenceDate,
    inventoryActionBusy: inventoryActionBusy || Boolean(props.isDisposingExpiredInventory),
    inventoryActionError,
    inventoryActionConflict,
    overlayFormError,
    clearOverlayFormError: () => setOverlayFormError(null),
    isEditingShopping: Boolean(editingShoppingItemId),
    isEditingCompletedShopping: Boolean(editingShoppingItemId && editingShoppingItemDone),
    ingredients: ingredientOptions,
    foods: readyFoodOptions,
    ingredientSummaries: summaries,
    quickRestockIngredients,
    submitInventory,
    submitConsume,
    submitShopping,
    disposeInventoryBatch: props.disposeInventory ? disposeInventoryBatch : undefined,
    deleteEditingShoppingItem: editingShoppingItemId ? deleteEditingShoppingItem : undefined,
    disposeSelectedInventoryBatches,
    snoozeSelectedInventoryAlerts,
    correctSelectedInventoryExpiryDate,
    isCreatingInventory: props.isCreatingInventory,
    isConsumingInventory: props.isConsumingInventory,
    isDisposingInventory: props.isDisposingInventory,
    isCreatingShopping: Boolean(props.isCreatingShopping || (editingShoppingItemId && props.isUpdatingShopping)),
    isDeletingShopping: Boolean(props.isDeletingShopping),
  } as const;

  const {
    handleOpenFoodStockFromInventory,
    handleRecordFoodStockMeal,
    handleAddFoodShopping,
  } = useIngredientFoodStockNavigation({
    unifiedInventoryItems,
    foods: props.foods,
    readyFoodOptions,
    lookupFood,
    setFoodStockAdjustDialog,
    setFoodStockDeductDialog,
    openCompactMealRecord: compactFoodRecord.open,
    setTransientShoppingFood,
    mealBusinessDate,
    showNotice,
    openShoppingOverlay,
  });

  function handleInventoryEntryFilterChange(nextFilter: InventoryEntryFilter) {
    setInventoryEntryFilter(nextFilter);
    if (nextFilter === 'pending') {
      setInventoryQuickFilter('all');
    }
  }

  function handleInventoryQuickFilterChange(nextFilter: InventoryQuickFilter) {
    setInventoryQuickFilter(nextFilter);
    setInventoryStorageFocus('all');
    if (nextFilter === 'alerted' || nextFilter === 'expiring') {
      handleInventoryEntryFilterChange('all');
    }
    setInventorySourceFilter(nextFilter === 'food' ? 'food' : 'all');
  }

  const { submitInventoryFollowUp, submitFoodStockDeductDialog, submitFoodStockAdjustDialog } = useIngredientFoodStockActions({
    foodStockSubmitting,
    setFoodStockSubmitting,
    inventoryFollowUp,
    setInventoryFollowUp,
    foodStockDeductDialog,
    setFoodStockDeductDialog,
    foodStockAdjustDialog,
    setFoodStockAdjustDialog,
    showNotice,
  });

  const inventoryPanelContext = {
        inventorySourceFilter,
        onInventorySourceFilterChange: setInventorySourceFilter,
        inventoryEntryFilter,
        onInventoryEntryFilterChange: handleInventoryEntryFilterChange,
        inventoryViewMode,
        onInventoryViewModeChange: setInventoryViewMode,
        unifiedInventoryItems: filteredUnifiedInventoryItems,
        unifiedInventoryEntryItems: entryFilterBaseUnifiedInventoryItems,
        unifiedInventoryGroups,
        unifiedInventorySummary,
        unifiedInventoryEntrySummary,
        isInventoryOverviewFetching: inventoryOverviewQuery.isFetching,
        onOpenFoodStock: handleOpenFoodStockFromInventory,
        onRecordFoodStockMeal: handleRecordFoodStockMeal,
        onAddFoodShopping: handleAddFoodShopping,
      } as const;
  const hubPageProps = {
        isPhoneViewport,
        noticeToast,
        overlays: overlayLayerProps,
        workspaceMetrics,
        desktopActions,
        panelItems: PANEL_ITEMS.map((item) => ({
          ...item,
          icon: <IngredientWorkspaceIcon name={item.icon} />,
        })),
        activePanel,
        openWorkspacePanel,
        allAlertsCount: priorityActionCount,
        stockedIngredientCount: stockedIngredientCount,
        pendingShoppingCount: pendingShopping.length,
        summariesCount: summaries.length,
        catalogSearch,
        appliedCatalogSearch,
        setCatalogSearch,
        mobileIngredientFilter,
        setMobileIngredientFilter,
        mobileInventoryEntryFilter,
        setMobileInventoryEntryFilter,
        mobileStorageFocus,
        setMobileStorageFocus,
        mobilePriorityRows,
        foodPriorityRows,
        actionNeededCatalogItems,
        visibleActionNeededItems,
        foodsReadError: props.foodsReadError,
        onRetryFoodsRead: props.onRetryFoodsRead,
        ingredientsReadError: props.ingredientsReadError,
        inventoryReadError: props.inventoryReadError,
        shoppingReadError: props.shoppingReadError,
        onRetryWorkspaceRead: props.onRetryWorkspaceRead,
        catalogSearchError,
        onRetryCatalogSearch: retryCatalogSearch,
        inventorySearchError,
        onRetryInventorySearch: retryInventorySearch,
        inventoryOverviewError,
        onRetryInventoryOverview: retryInventoryOverview,
        onShoppingActionError: (title, reason) =>
          showNotice({
            tone: 'danger',
            title,
            message: resolveErrorMessage(reason, title),
          }),
        mobilePrioritySummaries,
        mobileFoodStockItems,
        mobileStorageCards,
        mobileCatalogSummaries,
        mobileCatalogResetKey,
        mobileShoppingCards,
        mobileShoppingGroups,
        mobileHasCatalogFilters: mobileHasCatalogFiltersForUi,
        notificationCenter: props.notificationCenter,
        openDetailView,
        openInventoryOverlay,
        openConsumeOverlay,
        openShoppingOverlay,
        openDestroyExpiredOverlay,
        openCreateView,
        openInventoryFromShopping: (item) => {
          if (props.openShoppingIntake) {
            props.openShoppingIntake({ selectedItemId: item.id });
            return;
          }
          openInventoryFromShopping(item);
        },
        openShoppingIntake: props.openShoppingIntake,
        openReconciliation: props.openReconciliation,
        openOperationHistory: props.openOperationHistory,
        operationBanner: props.operationBanner,
        onClearCompletedShopping: props.clearCompletedShopping
          ? async () => {
              const result = await props.clearCompletedShopping?.();
              const count =
                result && typeof result === 'object' && 'deleted_count' in result
                  ? Number((result as { deleted_count?: number }).deleted_count ?? 0)
                  : null;
              showNotice({
                tone: 'success',
                title: '已清空已购买记录',
                message: count !== null ? `已清理 ${count} 条已购买记录。` : '已清空所有已购买记录。',
              });
            }
          : undefined,
        isClearingCompletedShopping: props.isClearingCompletedShopping,
        openFoodStockMeal: handleRecordFoodStockMeal,
        openFoodStockEditor: handleOpenFoodStockFromInventory,
        openFoodShopping: handleAddFoodShopping,
        buildPriorityStatus: buildInventoryCardStatus,
        buildCatalogStatus: buildCatalogCardStatus,
        buildInventorySummaryLine,
        buildShoppingReason: resolveShoppingReason,
        countDisposableExpiredItems: (summary) => countDisposableExpiredInventoryItems(summary, businessDateKey()),
        renderStorageIllustration: IngredientStorageIllustration,
        renderIcon: (name) => <IngredientWorkspaceIcon name={name as IngredientWorkspaceIconName} />,
        isUpdatingShopping: props.isUpdatingShopping,
        isCreatingInventory: props.isCreatingInventory,
        isCatalogSearchFetching: isCatalogSearchFetching,
        onCatalogSearchCompositionStart: catalogSearchComposition.onCompositionStart,
        onCatalogSearchCompositionEnd: catalogSearchComposition.onCompositionEnd,
        catalogCountLabel,
        catalogCategoryFilter,
        catalogStatusFilter,
        catalogCategories,
        catalogStatusItems: CATALOG_STATUS_FILTERS,
        catalogStatusCounts: catalogStatusCounts,
        filteredSummaries,
        visibleFilteredSummaries,
        hasMoreCatalogSummaries: catalogCardPager.hasMore,
        isLoadingMoreCatalogSummaries: catalogCardPager.isLoadingMore,
        onLoadMoreCatalogSummaries: catalogCardPager.loadMore,
        catalogLoadMoreRef: catalogCardPager.sentinelRef,
        expandedCatalogIngredientId,
        catalogGridStyle,
        setCatalogCategoryFilter,
        setCatalogStatusFilter,
        openInventoryPanel,
        toggleCatalogCard,
        catalogMeasureRef,
        IngredientCatalogCard: ExtractedIngredientCatalogCard,
        inventorySearch,
        isInventorySearchFetching: isInventorySearchFetching,
        onInventorySearchCompositionStart: inventorySearchComposition.onCompositionStart,
        onInventorySearchCompositionEnd: inventorySearchComposition.onCompositionEnd,
        setInventorySearch,
        inventoryQuickFilter,
        setInventoryQuickFilter: handleInventoryQuickFilterChange,
        inventoryStorageFocus,
        setInventoryStorageFocus,
        inventorySortMode,
        setInventorySortMode,
        focusedInventorySummaries,
        inventoryStorageOverview,
        inventoryGroups,
        InventoryStorageOverviewCard: IngredientStorageOverviewCard,
        InventoryIngredientCard: IngredientInventoryCard,
        shoppingOverview,
        shoppingFocus,
        setShoppingFocus,
        shoppingSearch,
        setShoppingSearch,
        pendingShoppingCards,
        visiblePendingShoppingCards,
        visiblePendingShoppingGroups,
        completedShoppingCards,
        visibleCompletedShoppingCards,
        doneShoppingTotalCount: props.doneShoppingTotalCount,
        hasMoreDoneShopping: props.hasMoreDoneShopping,
        isLoadingMoreDoneShopping: props.isLoadingMoreDoneShopping,
        loadMoreDoneShoppingError: props.loadMoreDoneShoppingError,
        onLoadMoreDoneShopping: props.onLoadMoreDoneShopping,
        activeShoppingOverview,
        showCompletedShopping,
        setShowCompletedShopping,
        onUpdateShoppingItem: props.updateShoppingItem,
        onDeleteShoppingItem: props.deleteShoppingItem,
        ShoppingWorkRow: ShoppingWorkRow,
        ShoppingHistoryRow: IngredientShoppingHistoryRow,
        mobileDetailPopover: undefined,
      } satisfies IngredientHubPageProps;

  if (workspaceView === 'detail' && selectedIngredient) {
    const { detailStorageLabel, detailMetricItems } = buildIngredientDetailViewModel(selectedIngredient);

    const handleUpdatePresenceAvailability = async (availability: 'sufficient' | 'low' | 'absent') => {
      const targetIngredient = selectedIngredient.ingredient;
      const existingState = selectedIngredient.inventoryState ?? null;
      const isAbsent = availability === 'absent';
      const storageLocation = existingState?.storage_location || targetIngredient.default_storage || '常温';
      const existingExpiryDate = existingState?.expiry_date ?? null;
      const nextPurchaseDate = isAbsent
        ? null
        : existingState?.purchase_date ?? (existingExpiryDate && existingExpiryDate < todayDate ? null : todayDate);
      try {
        await props.upsertInventoryState(targetIngredient.id, {
          expected_ingredient_row_version: targetIngredient.row_version ?? 1,
          state_id: existingState?.id ?? null,
          expected_state_row_version: existingState?.row_version ?? null,
          availability_level: availability,
          inventory_status: existingState?.inventory_status ?? resolveInventoryStatusForStorage(storageLocation),
          purchase_date: nextPurchaseDate,
          expiry_date: isAbsent ? null : existingExpiryDate,
          storage_location: isAbsent ? null : storageLocation,
          notes: existingState?.notes ?? '',
        });
        const label = availability === 'sufficient' ? '充足' : availability === 'low' ? '少量' : '用完';
        showNotice({
          tone: 'success',
          title: '库存状态已更新',
          message: `${targetIngredient.name} 已标记为「${label}」。`,
        });
      } catch (reason) {
        showNotice({
          tone: 'danger',
          title: '更新库存状态失败',
          message: resolveErrorMessage(reason, '更新库存状态失败'),
        });
      }
    };

    const detailViewProps = {
      activePanelBackLabel,
      selectedIngredient,
      detailStorageLabel,
      detailMetricItems,
      recipes: props.recipes,
      goBackToWorkspace,
      openInventoryOverlay,
      openConsumeOverlay,
      openShoppingOverlay,
      openEditView,
      onHandleAlert: openDestroyExpiredOverlay,
      onUpdatePresenceAvailability: handleUpdatePresenceAvailability,
      isUpdatingPresence: Boolean(props.isCreatingInventory),
      onArchiveIngredient: props.archiveIngredient
        ? async (ingredient: Ingredient) => {
            if (typeof ingredient.row_version !== 'number' || !Number.isInteger(ingredient.row_version) || ingredient.row_version < 1) {
              throw new Error('食材版本信息缺失，请刷新后重试');
            }
            await props.archiveIngredient?.(ingredient.id, ingredient.row_version);
            goBackToWorkspace();
            showNotice({ tone: 'success', title: '已归档', message: `「${ingredient.name}」已归档。` });
          }
        : undefined,
      onRestoreIngredient: props.restoreIngredient
        ? async (ingredient: Ingredient) => {
            if (typeof ingredient.row_version !== 'number' || !Number.isInteger(ingredient.row_version) || ingredient.row_version < 1) {
              throw new Error('食材版本信息缺失，请刷新后重试');
            }
            await props.restoreIngredient?.(ingredient.id, ingredient.row_version);
            showNotice({ tone: 'success', title: '已恢复', message: `「${ingredient.name}」已恢复到食材库。` });
          }
        : undefined,
      isArchivingIngredient: props.isArchivingIngredient,
      renderIcon: (name: string) => <IngredientWorkspaceIcon name={name as IngredientWorkspaceIconName} />,
      formatExpiryRuleLabel,
      formatLowStockRuleLabel,
    };

    return (
      <>
        {!isPhoneViewport ? (
          <div className="ingredients-detail-desktop-only">
            <IngredientDetailPage
              noticeToast={noticeToast}
              overlays={overlayLayerProps}
              onOpenCreateView={openCreateView}
              {...detailViewProps}
            />
          </div>
        ) : (
          <div className="ingredients-detail-mobile-only">
            <IngredientWorkspaceHubRoute
              inventoryPanelContext={inventoryPanelContext}
              pageProps={{
                ...hubPageProps,
                mobileDetailPopover: (
                  <IngredientWorkspaceMobileDetailPopover
                    detailViewProps={detailViewProps}
                    onClose={goBackToWorkspace}
                  />
                ),
              }}
            />
          </div>
        )}
      </>
    );
  }

  const editingIngredientTarget = editingIngredientId
    ? ingredientOptions.find((item) => item.id === editingIngredientId)
      ?? props.ingredients.find((item) => item.id === editingIngredientId)
      ?? null
    : null;

  function handleIngredientSmartDeleteSuccess(outcome: SmartDeletionOutcome, target: SmartDeletionTarget) {
    if (target.kind !== 'ingredient') return;
    setEditingIngredientId(null);
    setSelectedIngredientId(null);
    setWorkspaceView('hub');
    showNotice({
      tone: 'success',
      title: outcome === 'hard_deleted' ? '已删除食材' : '已归档食材',
      message:
        outcome === 'hard_deleted'
          ? `已彻底删除「${target.ingredient.name}」。`
          : `「${target.ingredient.name}」已归档隐藏，随时可在「我的家庭 → 已归档条目」中恢复。`,
    });
  }

  return (
    <>
      <IngredientWorkspaceHubRoute
        inventoryPanelContext={inventoryPanelContext}
        pageProps={hubPageProps}
      />

      <IngredientWorkspaceEditorOverlay
        open={workspaceView === 'create'}
        activePanelBackLabel={activePanelBackLabel}
        ingredientForm={ingredientForm}
        setIngredientForm={setIngredientForm}
        editorState={editorState}
        isCreatingIngredient={props.isCreatingIngredient}
        isUpdatingIngredient={props.isUpdatingIngredient}
        isDeletingIngredient={Boolean(props.isDeletingIngredient || smartDelete.isLoadingCheck)}
        onTriggerDelete={
          editorState.isEditingIngredient &&
          editingIngredientTarget &&
          Boolean(props.deleteIngredient || props.archiveIngredient)
            ? () => {
                void smartDelete.openCheck({
                  kind: 'ingredient',
                  ingredient: editingIngredientTarget,
                });
              }
            : undefined
        }
        onClose={closeIngredientFormIfAllowed}
      />

      <SmartEntityDeletionDialog
        open={smartDelete.open}
        portal
        entityLabel={smartDelete.entityLabel}
        entityName={smartDelete.entityName}
        check={smartDelete.check}
        isLoadingCheck={smartDelete.isLoadingCheck}
        checkError={smartDelete.checkError}
        isSubmitting={smartDelete.isSubmitting}
        actionError={smartDelete.actionError}
        isStaleConflict={smartDelete.isStaleConflict}
        onConfirmHardDelete={() =>
          void smartDelete.confirmHardDelete({
            deleteIngredient: props.deleteIngredient,
            onSuccess: handleIngredientSmartDeleteSuccess,
          })
        }
        onConfirmArchive={
          props.archiveIngredient
            ? () =>
                void smartDelete.confirmArchive({
                  archiveIngredient: props.archiveIngredient,
                  onSuccess: handleIngredientSmartDeleteSuccess,
                })
            : undefined
        }
        onCancel={smartDelete.close}
      />

      <IngredientFoodStockRecordController
        recipes={props.recipes}
        todayDate={todayDate}
        dateOptions={foodStockRecordDateOptions}
        state={{
          inventoryFollowUp,
          setInventoryFollowUp,
          foodStockDeductDialog,
          setFoodStockDeductDialog,
          foodStockAdjustDialog,
          setFoodStockAdjustDialog,
          foodStockSubmitting,
          setFoodStockSubmitting,
          setFoodStockRestockQuantity,
          setFoodStockRestockExpiryDays,
          setFoodStockRestockSource,
        }}
        quickRecord={compactFoodRecord.record}
        onCloseQuickRecord={compactFoodRecord.close}
        onChangeQuickRecordDate={compactFoodRecord.changeDate}
        onChangeQuickRecordMealType={compactFoodRecord.changeMealType}
        onChangeQuickRecordTarget={compactFoodRecord.changeTarget}
        recordResult={props.recordResult}
        isRevertingRecord={props.isRevertingRecord}
        isRatingRecord={props.isRatingRecord}
        recordRevertError={props.recordRevertError}
        recordRateError={props.recordRateError}
        onRevertRecord={props.onRevertRecord}
        onViewRecord={props.onViewRecord}
        onRateRecord={props.onRateRecord}
        onDismissRecord={props.onDismissRecord}
        isRecordingMeal={props.isRecordingMeal}
        submitCompactFoodRecord={compactFoodRecord.submit}
        submitInventoryFollowUp={submitInventoryFollowUp}
        submitFoodStockDeductDialog={submitFoodStockDeductDialog}
        submitFoodStockAdjustDialog={submitFoodStockAdjustDialog}
      />
    </>
  );
}
