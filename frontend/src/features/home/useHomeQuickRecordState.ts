import { useEffect, useMemo, useState, type FormEvent } from 'react';
import type {
  Food,
  MealLogCandidate,
  MealType,
  Recipe,
  RecordMealPayload,
  RecordMealResponse,
} from '../../api/types';
import type { HomeRecommendedCookArgs } from '../../app/useAppHomeHandlers';
import type { FoodQuickMealDialogState } from '../../components/foods/FoodQuickMealDialog';
import {
  createMealBusinessDate,
  createMealRecordDateOptions,
} from '../meals/MealComposerModel';
import {
  useCompactMealRecordController,
  type CompactMealRecordState,
} from '../meals/useCompactMealRecordController';

function getSuggestedHomeMealType(hour = new Date().getHours()): MealType {
  if (hour < 10) return 'breakfast';
  if (hour < 15) return 'lunch';
  if (hour < 22) return 'dinner';
  return 'snack';
}

function getHomeQuickDefaultMealType(food: Food, fallbackMealType?: MealType): MealType {
  const suggestedMealType = fallbackMealType ?? getSuggestedHomeMealType();
  if (food.suitable_meal_types.includes(suggestedMealType)) return suggestedMealType;
  if (food.suitable_meal_types.length === 0) return suggestedMealType;
  return food.suitable_meal_types[0] ?? suggestedMealType;
}

export type HomeQuickRecordState = CompactMealRecordState<undefined>;

export function useHomeQuickRecordState(args: {
  businessDateKey: string;
  recipes: Recipe[];
  recordMeal: (payload: RecordMealPayload) => Promise<RecordMealResponse>;
  loadMealCandidates?: (date: string, mealType: MealType) => Promise<MealLogCandidate[]>;
  onRecordSuccess?: (response: RecordMealResponse) => void;
  onStartRecommendedRecipe: (input: HomeRecommendedCookArgs) => void;
}) {
  const {
    businessDateKey,
    recipes,
    recordMeal,
    loadMealCandidates,
    onRecordSuccess,
    onStartRecommendedRecipe,
  } = args;

  // Recipe cook confirmation uses FoodQuickMealDialog.
  const [quickMealDialog, setQuickMealDialog] = useState<FoodQuickMealDialogState | null>(null);
  const [quickMealServingsTouched, setQuickMealServingsTouched] = useState(false);
  const [quickMealServingsResolved, setQuickMealServingsResolved] = useState(false);

  // Non-Recipe recommendation / direct Food uses shared compact meal record controller.
  const compactRecord = useCompactMealRecordController({
    recipes,
    recordMeal,
    loadMealCandidates,
    onRecordSuccess,
  });

  const mealBusinessDate = businessDateKey || createMealBusinessDate();
  const quickMealDateOptions = useMemo(
    () => createMealRecordDateOptions(mealBusinessDate),
    [mealBusinessDate],
  );

  function openCookConfirmDialog(
    food: Food,
    fallbackMealType?: MealType,
    options?: { date?: string; preferFallbackMealType?: boolean },
  ) {
    const recipeId = food.recipe_id ?? undefined;
    const matchedRecipe =
      recipeId != null
        ? recipes.find((recipe) => recipe.id === recipeId)
        : undefined;
    const recipeServings = matchedRecipe?.servings;
    const mealType =
      options?.preferFallbackMealType && fallbackMealType
        ? fallbackMealType
        : getHomeQuickDefaultMealType(food, fallbackMealType);
    setQuickMealServingsTouched(false);
    setQuickMealServingsResolved(Boolean(matchedRecipe));
    setQuickMealDialog({
      action: 'cook',
      date: options?.date ?? mealBusinessDate,
      food,
      mealType,
      recipeId,
      servings: recipeServings && recipeServings > 0 ? recipeServings : 1,
    });
  }

  function openCompactRecord(
    food: Food,
    fallbackMealType?: MealType,
    options?: { date?: string },
  ) {
    compactRecord.open({
      food,
      date: options?.date ?? mealBusinessDate,
      mealType: getHomeQuickDefaultMealType(food, fallbackMealType),
    });
  }

  /** Recommendation / detail primary action: cook for recipe foods, compact record otherwise. */
  function openQuickMealDialog(
    food: Food,
    fallbackMealType?: MealType,
    options?: { date?: string; preferFallbackMealType?: boolean },
  ) {
    if (food.recipe_id) {
      openCookConfirmDialog(food, fallbackMealType, options);
      return;
    }
    openCompactRecord(food, fallbackMealType, options);
  }

  function updateQuickMealDialog(
    patch: Partial<Pick<FoodQuickMealDialogState, 'date' | 'mealType' | 'servings'>>,
  ) {
    if (patch.servings !== undefined) {
      setQuickMealServingsTouched(true);
    }
    setQuickMealDialog((current) => (current ? { ...current, ...patch } : current));
  }

  function closeQuickMealDialog() {
    setQuickMealDialog(null);
    setQuickMealServingsTouched(false);
    setQuickMealServingsResolved(false);
  }

  useEffect(() => {
    if (!quickMealDialog?.recipeId || quickMealServingsTouched || quickMealServingsResolved) {
      return;
    }
    const matchedRecipe = recipes.find((recipe) => recipe.id === quickMealDialog.recipeId);
    if (!matchedRecipe) return;
    setQuickMealServingsResolved(true);
    if (matchedRecipe.servings > 0 && matchedRecipe.servings !== quickMealDialog.servings) {
      setQuickMealDialog((current) =>
        current && current.recipeId === matchedRecipe.id
          ? { ...current, servings: matchedRecipe.servings }
          : current,
      );
    }
  }, [
    quickMealDialog?.recipeId,
    quickMealDialog?.servings,
    quickMealServingsResolved,
    quickMealServingsTouched,
    recipes,
  ]);

  async function submitCookConfirmDialog(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!quickMealDialog) return;
    const current = quickMealDialog;
    if (!current.food.recipe_id) return;
    const servings =
      current.servings != null && current.servings > 0
        ? current.servings
        : recipes.find((recipe) => recipe.id === current.food.recipe_id)?.servings || 1;
    setQuickMealDialog(null);
    setQuickMealServingsTouched(false);
    setQuickMealServingsResolved(false);
    onStartRecommendedRecipe({
      foodId: current.food.id,
      recipeId: current.food.recipe_id,
      date: current.date,
      mealType: current.mealType,
      servings,
    });
  }

  return {
    mealBusinessDate,
    quickMealDateOptions,
    quickMealDialog,
    quickRecord: compactRecord.record,
    openCompactRecord,
    openQuickMealDialog,
    updateQuickMealDialog,
    closeQuickMealDialog,
    closeQuickRecord: compactRecord.close,
    changeQuickRecordDate: compactRecord.changeDate,
    changeQuickRecordMealType: compactRecord.changeMealType,
    changeQuickRecordTarget: compactRecord.changeTarget,
    submitCookConfirmDialog,
    submitCompactRecord: compactRecord.submit,
  };
}
