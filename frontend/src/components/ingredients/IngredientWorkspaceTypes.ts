import type { ReactNode } from 'react';
import type {
  ConsumeInventoryResponse,
  CorrectInventoryExpiryDateRequest,
  CorrectStateExpiryDateRequest,
  DisposeExpiredInventoryRequest,
  DisposeExpiredInventoryResponse,
  Food,
  Ingredient,
  IngredientExpiryMode,
  IngredientInventoryState,
  IngredientUnitConversion,
  InventoryItem,
  InventoryStatus,
  MealType,
  Recipe,
  SetInventoryStateAbsentRequest,
  ShoppingListItem,
  SnoozeExpiryAlertsRequest,
  SnoozeStateExpiryAlertRequest,
  UpsertIngredientInventoryStateRequest,
} from '../../api/types';

export type IngredientWorkspaceProps = {
  isPhoneViewport?: boolean;
  ingredients: Ingredient[];
  foods: Food[];
  foodsReadError?: boolean;
  onRetryFoodsRead?: () => void;
  ingredientsReadError?: boolean;
  inventoryReadError?: boolean;
  shoppingReadError?: boolean;
  onRetryWorkspaceRead?: () => void;
  inventoryItems: InventoryItem[];
  inventoryStates?: IngredientInventoryState[];
  recipes: Recipe[];
  shoppingItems: ShoppingListItem[];
  doneShoppingTotalCount?: number;
  hasMoreDoneShopping?: boolean;
  isLoadingMoreDoneShopping?: boolean;
  loadMoreDoneShoppingError?: string | null;
  onLoadMoreDoneShopping?: () => void | Promise<void>;
  recordMeal?: (payload: import('../../api/types').RecordMealPayload) => Promise<import('../../api/types').RecordMealResponse>;
  loadMealCandidates?: (date: string, mealType: MealType) => Promise<import('../../api/types').MealLogCandidate[]>;
  onRecordSuccess?: (response: import('../../api/types').RecordMealResponse) => void;
  recordResult?: import('../../features/meals/useMealRecordResultState').MealRecordResult | null;
  isRevertingRecord?: boolean;
  isRatingRecord?: boolean;
  recordRevertError?: string | null;
  recordRateError?: string | null;
  onRevertRecord?: () => void | Promise<void>;
  onViewRecord?: () => void;
  onRateRecord?: (rating: number | null | undefined) => void | boolean | Promise<void | boolean>;
  onDismissRecord?: () => void;
  isRecordingMeal?: boolean;
  openShoppingIntake?: (args?: { selectedItemId?: string }) => void;
  openReconciliation?: (args?: { scope?: 'suggested' | 'refrigerated' | 'frozen' | 'room_temperature' | 'all' }) => void;
  openOperationHistory?: (operationId?: string) => void;
  operationBanner?: ReactNode;
  notificationCenter?: ReactNode;
  navigationRequest?:
    | { target: 'catalog'; requestId: number }
    | { target: 'create'; requestId: number }
    | { target: 'detail'; ingredientId: string; requestId: number }
    | { target: 'shopping'; ingredientId: string; requestId: number }
    | { target: 'priority'; requestId: number }
    | null;
  onNavigationRequestConsumed?: (requestId: number) => void;
  createIngredient: (payload: {
    name: string;
    category: string;
    default_unit: string;
    quantity_tracking_mode?: Ingredient['quantity_tracking_mode'];
    unit_conversions: IngredientUnitConversion[];
    default_storage: string;
    default_expiry_mode: IngredientExpiryMode;
    default_expiry_days?: number | null;
    default_low_stock_threshold?: number | null;
    notes: string;
    media_ids: string[];
  }) => Promise<Ingredient>;
  updateIngredient: (
    ingredientId: string,
    payload: {
      expected_row_version: number;
      name: string;
      category: string;
      default_unit: string;
      quantity_tracking_mode?: Ingredient['quantity_tracking_mode'];
      unit_conversions: IngredientUnitConversion[];
      default_storage: string;
      default_expiry_mode: IngredientExpiryMode;
      default_expiry_days?: number | null;
      default_low_stock_threshold?: number | null;
      notes: string;
      media_ids: string[];
    },
  ) => Promise<Ingredient>;
  transitionIngredientTrackingMode?: (
    ingredientId: string,
    payload: import('../../api/types').IngredientTrackingModeTransitionRequest,
  ) => Promise<Ingredient>;
  archiveIngredient?: (ingredientId: string, expectedRowVersion: number) => Promise<Ingredient>;
  restoreIngredient?: (ingredientId: string, expectedRowVersion: number) => Promise<Ingredient>;
  deleteIngredient?: (ingredientId: string, expectedRowVersion: number) => Promise<void>;
  isArchivingIngredient?: boolean;
  isDeletingIngredient?: boolean;
  createInventory: (payload: {
    ingredient_id: string;
    quantity?: number | null;
    unit?: string | null;
    status: InventoryStatus;
    purchase_date: string;
    expiry_date?: string;
    storage_location: string;
    notes: string;
    low_stock_threshold?: number;
  }) => Promise<InventoryItem>;
  upsertInventoryState: (ingredientId: string, payload: UpsertIngredientInventoryStateRequest) => Promise<IngredientInventoryState>;
  snoozeStateExpiryAlert?: (ingredientId: string, payload: SnoozeStateExpiryAlertRequest) => Promise<unknown>;
  correctStateExpiryDate?: (ingredientId: string, payload: CorrectStateExpiryDateRequest) => Promise<unknown>;
  setInventoryStateAbsent?: (ingredientId: string, payload: SetInventoryStateAbsentRequest) => Promise<unknown>;
  consumeInventory: (payload: { ingredient_id: string; quantity?: number | null; unit?: string | null }) => Promise<ConsumeInventoryResponse>;
  disposeInventory?: (payload: {
    inventory_item_id: string;
    expected_row_version: number;
    quantity?: number;
    unit?: string;
    reason: string;
  }) => Promise<unknown>;
  disposeExpiredInventory: (payload: DisposeExpiredInventoryRequest) => Promise<DisposeExpiredInventoryResponse | unknown>;
  snoozeInventoryExpiryAlerts: (payload: SnoozeExpiryAlertsRequest) => Promise<unknown>;
  correctInventoryExpiryDate: (inventoryItemId: string, payload: CorrectInventoryExpiryDateRequest) => Promise<unknown>;
  createShoppingItem: (payload: {
    title: string;
    quantity?: number | null;
    unit?: string | null;
    ingredient_id?: string | null;
    food_id?: string | null;
    quantity_mode?: ShoppingListItem['quantity_mode'];
    display_label?: string | null;
    reason: string;
  }) => Promise<ShoppingListItem>;
  updateShoppingItem: (payload: {
    itemId: string;
    payload: {
      expected_row_version: number;
      title?: string;
      quantity?: number | null;
      unit?: string | null;
      ingredient_id?: string | null;
      food_id?: string | null;
      quantity_mode?: ShoppingListItem['quantity_mode'];
      display_label?: string | null;
      reason?: string;
      done?: boolean;
    };
  }) => Promise<ShoppingListItem>;
  deleteShoppingItem: (itemId: string, expectedRowVersion: number) => Promise<void>;
  clearCompletedShopping?: () => Promise<import('../../api/types').ClearCompletedShoppingResponse | unknown>;
  isCreatingIngredient?: boolean;
  isUpdatingIngredient?: boolean;
  isCreatingInventory?: boolean;
  isConsumingInventory?: boolean;
  isDisposingInventory?: boolean;
  isDisposingExpiredInventory?: boolean;
  isCreatingShopping?: boolean;
  isUpdatingShopping?: boolean;
  isDeletingShopping?: boolean;
  isClearingCompletedShopping?: boolean;
};
