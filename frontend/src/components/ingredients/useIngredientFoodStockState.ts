import { useCallback, useState } from 'react';
import type { InventoryOverviewItem } from '../../api/types';
import { addDateKeyDays } from '../../lib/date';

export type FoodStockDeductDialogState = {
  item: InventoryOverviewItem;
  stockQuantity: string;
  mode?: 'consume' | 'dispose';
  disposeReason?: string;
  error: string | null;
};

export type FoodStockInventoryFollowUpState = FoodStockDeductDialogState;

export type FoodStockAdjustDialogState = {
  item: InventoryOverviewItem;
  quantity: string;
  unit: string;
  expiryDate: string;
  purchaseSource: string;
  error: string | null;
};

export function useIngredientFoodStockState(todayDate: string) {
  const [inventoryFollowUp, setInventoryFollowUp] = useState<FoodStockInventoryFollowUpState | null>(null);
  const [foodStockDeductDialog, setFoodStockDeductDialog] = useState<FoodStockDeductDialogState | null>(null);
  const [foodStockAdjustDialog, setFoodStockAdjustDialog] = useState<FoodStockAdjustDialogState | null>(null);
  const [foodStockSubmitting, setFoodStockSubmitting] = useState<'meal' | 'adjust' | null>(null);

  const setFoodStockRestockQuantity = useCallback((quantity: string) => {
    setFoodStockAdjustDialog((current) => current ? { ...current, quantity, error: null } : current);
  }, []);
  const setFoodStockRestockExpiryDays = useCallback((days: number | null) => {
    setFoodStockAdjustDialog((current) => current ? {
      ...current,
      expiryDate: days === null ? '' : addDateKeyDays(todayDate, days),
      error: null,
    } : current);
  }, [todayDate]);
  const setFoodStockRestockSource = useCallback((purchaseSource: string) => {
    setFoodStockAdjustDialog((current) => current ? { ...current, purchaseSource, error: null } : current);
  }, []);

  return {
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
  };
}
