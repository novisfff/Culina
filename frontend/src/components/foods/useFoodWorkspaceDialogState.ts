import { useState } from 'react';
import type { FoodQuickMealDialogState } from './FoodQuickMealDialog';

export type MobileCookingFilter = 'all' | 'ready' | 'shortage';

export function useFoodWorkspaceDialogState() {
  const [quickMealDialog, setQuickMealDialog] = useState<FoodQuickMealDialogState | null>(null);
  const [isFoodRecipeEditorOpen, setIsFoodRecipeEditorOpen] = useState(false);
  const [mobileCookingFilter, setMobileCookingFilter] = useState<MobileCookingFilter>('all');

  return {
    quickMealDialog,
    setQuickMealDialog,
    isFoodRecipeEditorOpen,
    setIsFoodRecipeEditorOpen,
    mobileCookingFilter,
    setMobileCookingFilter,
  };
}
