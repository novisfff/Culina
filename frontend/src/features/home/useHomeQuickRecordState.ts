import { useEffect, useMemo, useState, type FormEvent } from 'react';
import type {
  Food,
  MealLogCandidate,
  MealType,
  Recipe,
  RecordMealPayload,
  RecordMealResponse,
  RecordMealTarget,
} from '../../api/types';
import type { HomeRecommendedCookArgs } from '../../app/useAppHomeHandlers';
import type { FoodQuickMealDialogState } from '../../components/foods/FoodQuickMealDialog';
import { getFoodCoverAsset } from '../../lib/ui';
import {
  buildRecordMealPayload,
  canSubmitWithCandidateResolution,
  createMealBusinessDate,
  createMealRecordDateOptions,
  deriveCandidatePresentation,
  type MealCandidateResolution,
} from '../meals/MealComposerModel';
import {
  extractMealRecordErrorCode,
  messageFromMealRecordReason,
} from '../meals/mealRecordErrors';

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

function createClientRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `meal-record-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

export type HomeQuickRecordState = {
  food: Food;
  date: string;
  mealType: MealType;
  target: RecordMealTarget;
  selectedCandidateId: string | null;
  candidateMode: 'none' | 'single' | 'multi';
  candidates: MealLogCandidate[];
  candidateResolution: MealCandidateResolution;
  targetTouchedByUser: boolean;
  clientRequestId: string;
  busy: boolean;
  error: string | null;
};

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
  // Non-Recipe recommendation / direct Food uses compact prefilled MealQuickRecordView.
  const [quickRecord, setQuickRecord] = useState<HomeQuickRecordState | null>(null);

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
    const mealType = getHomeQuickDefaultMealType(food, fallbackMealType);
    setQuickRecord({
      food,
      date: options?.date ?? mealBusinessDate,
      mealType,
      target: { kind: 'new' },
      selectedCandidateId: null,
      candidateMode: 'none',
      candidates: [],
      candidateResolution: { status: 'loading' },
      targetTouchedByUser: false,
      clientRequestId: createClientRequestId(),
      busy: false,
      error: null,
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

  function closeQuickRecord() {
    setQuickRecord((current) => (current?.busy ? current : null));
  }

  function changeQuickRecordDate(date: string) {
    setQuickRecord((current) => {
      if (!current || current.date === date) return current;
      return {
        ...current,
        date,
        target: { kind: 'new' },
        selectedCandidateId: null,
        candidateMode: 'none',
        candidates: [],
        candidateResolution: { status: 'loading' },
        targetTouchedByUser: false,
        error: null,
      };
    });
  }

  function changeQuickRecordMealType(mealType: MealType) {
    setQuickRecord((current) => {
      if (!current || current.mealType === mealType) return current;
      return {
        ...current,
        mealType,
        target: { kind: 'new' },
        selectedCandidateId: null,
        candidateMode: 'none',
        candidates: [],
        candidateResolution: { status: 'loading' },
        targetTouchedByUser: false,
        error: null,
      };
    });
  }

  function changeQuickRecordTarget(target: RecordMealTarget, selectedCandidateId?: string | null) {
    setQuickRecord((current) =>
      current
        ? {
            ...current,
            target,
            selectedCandidateId:
              selectedCandidateId ??
              (target.kind === 'existing' ? target.meal_log_id : null),
            targetTouchedByUser: true,
            error: null,
          }
        : current,
    );
  }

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

  // Load authoritative candidates when compact record date/mealType change.
  useEffect(() => {
    if (!quickRecord) return;
    let cancelled = false;
    const { date, mealType } = quickRecord;
    const loader = loadMealCandidates;
    if (!loader) {
      setQuickRecord((current) =>
        current && current.date === date && current.mealType === mealType
          ? {
              ...current,
              candidates: [],
              candidateMode: 'none',
              candidateResolution: { status: 'ready' },
            }
          : current,
      );
      return;
    }
    setQuickRecord((current) =>
      current && current.date === date && current.mealType === mealType
        ? { ...current, candidateResolution: { status: 'loading' }, error: null }
        : current,
    );
    void (async () => {
      try {
        const candidates = await loader(date, mealType);
        if (cancelled) return;
        const presentation = deriveCandidatePresentation(candidates, mealType);
        setQuickRecord((current) => {
          if (!current || current.date !== date || current.mealType !== mealType) return current;
          return {
            ...current,
            candidates,
            candidateMode: presentation.mode,
            candidateResolution: { status: 'ready' },
            ...(current.targetTouchedByUser
              ? {}
              : {
                  target: presentation.target,
                  selectedCandidateId: presentation.selectedCandidateId,
                }),
          };
        });
      } catch (reason) {
        if (cancelled) return;
        const message =
          reason instanceof Error && reason.message.trim()
            ? reason.message
            : '暂时无法加载可选餐食，请重试';
        setQuickRecord((current) =>
          current && current.date === date && current.mealType === mealType
            ? {
                ...current,
                candidateResolution: { status: 'error', message },
                error: message,
              }
            : current,
        );
      }
    })();
    return () => {
      cancelled = true;
    };
    // Only re-run when open identity / date / mealType / loader change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [quickRecord?.food.id, quickRecord?.date, quickRecord?.mealType, loadMealCandidates]);

  async function submitCompactRecord() {
    if (!quickRecord || quickRecord.busy) return;
    if (!canSubmitWithCandidateResolution(quickRecord.candidateResolution)) {
      setQuickRecord((current) =>
        current
          ? {
              ...current,
              error:
                current.candidateResolution.status === 'error'
                  ? current.candidateResolution.message || '暂时无法加载可选餐食，请重试'
                  : '正在查找可加入的餐食…',
            }
          : current,
      );
      return;
    }
    const cover = getFoodCoverAsset(quickRecord.food, recipes) ?? null;
    let payload: RecordMealPayload;
    try {
      payload = buildRecordMealPayload({
        clientRequestId: quickRecord.clientRequestId,
        date: quickRecord.date,
        mealType: quickRecord.mealType,
        target: quickRecord.target,
        foods: [
          {
            kind: 'existing',
            food_id: quickRecord.food.id,
            name: quickRecord.food.name,
            servings: 1,
            cover,
          },
        ],
      });
    } catch (reason) {
      setQuickRecord((current) =>
        current
          ? {
              ...current,
              error: reason instanceof Error && reason.message.trim()
                ? reason.message
                : '餐食记录失败，请重试',
            }
          : current,
      );
      return;
    }

    setQuickRecord((current) => (current ? { ...current, busy: true, error: null } : current));
    try {
      const response = await recordMeal(payload);
      setQuickRecord(null);
      onRecordSuccess?.(response);
    } catch (reason) {
      const code = extractMealRecordErrorCode(reason);
      if (code === 'meal_log_stale' && loadMealCandidates) {
        try {
          const refreshed = await loadMealCandidates(quickRecord.date, quickRecord.mealType);
          const presentation = deriveCandidatePresentation(refreshed, quickRecord.mealType);
          setQuickRecord((current) =>
            current
              ? {
                  ...current,
                  busy: false,
                  candidates: refreshed,
                  candidateMode: presentation.mode,
                  candidateResolution: { status: 'ready' },
                  target: presentation.target,
                  selectedCandidateId: presentation.selectedCandidateId,
                  targetTouchedByUser: false,
                  error: '这顿饭刚被家人更新，请重新确认',
                }
              : current,
          );
          return;
        } catch {
          // fall through to generic message
        }
      }
      if (code === 'idempotency_key_reused' || code === 'record_operation_reverted') {
        setQuickRecord((current) =>
          current
            ? {
                ...current,
                busy: false,
                clientRequestId: createClientRequestId(),
                error:
                  code === 'record_operation_reverted'
                    ? '上次记录已撤销，请再试一次'
                    : '记录内容已变化，请再试一次',
              }
            : current,
        );
        return;
      }
      setQuickRecord((current) =>
        current
          ? {
              ...current,
              busy: false,
              error: messageFromMealRecordReason(reason, '餐食记录失败，请重试'),
            }
          : current,
      );
    }
  }

  return {
    mealBusinessDate,
    quickMealDateOptions,
    quickMealDialog,
    quickRecord,
    openCompactRecord,
    openQuickMealDialog,
    updateQuickMealDialog,
    closeQuickMealDialog,
    closeQuickRecord,
    changeQuickRecordDate,
    changeQuickRecordMealType,
    changeQuickRecordTarget,
    submitCookConfirmDialog,
    submitCompactRecord,
  };
}
