import { useEffect, useRef, useState, type FormEvent } from 'react';
import type {
  Food,
  FoodPlanItem,
  MealType,
  UpdateFoodPlanItemPayload,
} from '../../api/types/food';
import type { CompleteFoodPlanItemPayload, MealLog } from '../../api/types/meal';
import { usePauseCollaborativeRefresh } from '../../app/collaborativeRefreshState';
import type { FoodPlanNavigationRequest } from '../../app/useAppGlobalSearchNavigation';
import type { NoticeState } from '../../hooks/useNotice';
import { addDateKeyDays, todayKey } from '../../lib/date';
import type { FoodPlanDetailFormState } from './FoodPlanDetailModal';
import { createFoodPlanDateOptions, resolveFoodPlanDate } from './foodPlanDateOptions';

type PlanFormState = {
  foodId: string;
  planDate: string;
  mealType: MealType;
  note: string;
};

function resolveErrorMessage(reason: unknown, fallback: string) {
  if (reason instanceof Error && reason.message.trim()) {
    return reason.message;
  }
  return fallback;
}

export function useFoodPlanState(input: {
  foods: Food[];
  foodPlanItems: FoodPlanItem[];
  foodPlanWeekRange: { start: string; end: string };
  navigationRequest?: FoodPlanNavigationRequest | null;
  onNavigateToWeek: (planDate: string) => void;
  showNotice: (notice: NoticeState) => void;
  setFeedback: (message: string) => void;
  getDefaultMealType: (food: Food) => MealType;
  createFoodPlanItem: (payload: { food_id: string; plan_date: string; meal_type: MealType; note: string }) => Promise<FoodPlanItem>;
  updateFoodPlanItem: (itemId: string, payload: UpdateFoodPlanItemPayload) => Promise<FoodPlanItem>;
  deleteFoodPlanItem: (itemId: string, expectedRowVersion: number) => Promise<void>;
  /** Non-Recipe plan completion owner (Task 15). Never publishes ordinary record undo. */
  completeFoodPlanItem: (itemId: string, payload: CompleteFoodPlanItemPayload) => Promise<MealLog>;
  onMealRecorded?: (meal: MealLog, planItem: FoodPlanItem) => void;
  /**
   * Optional spy for tests / App wiring. Plan completion MUST NOT call this.
   * Ordinary record flows publish via App-level useMealRecordResultState instead.
   */
  publishRecordResult?: (response: unknown) => void;
  onStartRecipe: (recipeId: string, foodPlanItemId?: string) => void;
}) {
  const todayDate = todayKey();
  const defaultPlanDate = todayDate;
  const [isPlanDialogOpen, setIsPlanDialogOpen] = useState(false);
  const [planFoodSearch, setPlanFoodSearch] = useState('');
  const [planForm, setPlanForm] = useState<PlanFormState>(() => ({
    foodId: '',
    planDate: defaultPlanDate,
    mealType: 'dinner',
    note: '',
  }));
  const [planDetailItemId, setPlanDetailItemId] = useState<string | null>(null);
  const [planDetailForm, setPlanDetailForm] = useState<FoodPlanDetailFormState>(() => ({
    planDate: todayKey(),
    mealType: 'dinner',
    note: '',
    baseRowVersion: 1,
  }));
  const [isPlanDetailEditing, setIsPlanDetailEditingState] = useState(false);
  const handledNavigationRequestIdRef = useRef<number | null>(null);

  function buildPlanDetailForm(item: FoodPlanItem): FoodPlanDetailFormState {
    const today = todayKey();
    return {
      planDate: item.plan_date < today ? today : item.plan_date,
      mealType: item.meal_type,
      note: item.note ?? '',
      baseRowVersion: item.row_version,
    };
  }

  const activePlanItems = input.foodPlanItems.filter((item) => item.status !== 'skipped');
  const activePlanDetailItem = planDetailItemId
    ? input.foodPlanItems.find((item) => item.id === planDetailItemId) ?? null
    : null;
  usePauseCollaborativeRefresh(
    'foodPlan',
    isPlanDialogOpen || (isPlanDetailEditing && Boolean(activePlanDetailItem)),
  );
  const activePlanDetailFood = activePlanDetailItem
    ? input.foods.find((food) => food.id === activePlanDetailItem.food_id) ?? null
    : null;
  const foodPlanDays = Array.from({ length: 7 }, (_, index) => {
    const date = addDateKeyDays(input.foodPlanWeekRange.start, index);
    const items = activePlanItems.filter((item) => item.plan_date === date);
    return {
      date,
      label: date === todayDate ? '今天' : date,
      items,
    };
  });
  const planDateOptions = createFoodPlanDateOptions(todayDate);
  const selectedPlanFood = planForm.foodId ? input.foods.find((food) => food.id === planForm.foodId) ?? null : null;

  function openPlanDialog(
    food?: Food,
    defaults?: Partial<Pick<PlanFormState, 'planDate' | 'mealType'>>,
  ) {
    setPlanForm({
      foodId: food?.id ?? '',
      planDate: resolveFoodPlanDate(defaults?.planDate, todayDate),
      mealType: defaults?.mealType ?? (food ? input.getDefaultMealType(food) : 'dinner'),
      note: '',
    });
    setPlanFoodSearch(food?.name ?? '');
    setIsPlanDialogOpen(true);
  }

  function clearPlanFoodSelection() {
    setPlanForm((current) => ({ ...current, foodId: '' }));
    setPlanFoodSearch('');
  }

  function closePlanDialog() {
    setIsPlanDialogOpen(false);
    setPlanFoodSearch('');
  }

  async function submitPlanItem(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!planForm.foodId) {
      input.showNotice({
        tone: 'warning',
        title: '还不能加入餐食计划',
        message: '请选择要加入餐食计划的食物。',
      });
      return;
    }
    try {
      await input.createFoodPlanItem({
        food_id: planForm.foodId,
        plan_date: planForm.planDate,
        meal_type: planForm.mealType,
        note: planForm.note.trim(),
      });
      closePlanDialog();
    } catch (reason) {
      input.showNotice({
        tone: 'danger',
        title: '添加餐食计划失败',
        message: resolveErrorMessage(reason, '添加餐食计划失败'),
      });
    }
  }

  function openPlanDetail(item: FoodPlanItem) {
    setPlanDetailItemId(item.id);
    setPlanDetailForm(buildPlanDetailForm(item));
    setIsPlanDetailEditingState(false);
  }

  useEffect(() => {
    if (!activePlanDetailItem || isPlanDetailEditing) return;
    setPlanDetailForm(buildPlanDetailForm(activePlanDetailItem));
  }, [
    isPlanDetailEditing,
    activePlanDetailItem?.id,
    activePlanDetailItem?.plan_date,
    activePlanDetailItem?.meal_type,
    activePlanDetailItem?.note,
    activePlanDetailItem?.row_version,
  ]);

  function setIsPlanDetailEditing(editing: boolean) {
    if (editing && activePlanDetailItem) {
      setPlanDetailForm(buildPlanDetailForm(activePlanDetailItem));
    }
    setIsPlanDetailEditingState(editing);
  }

  function reloadPlanDetailForm() {
    if (!activePlanDetailItem) return;
    setPlanDetailForm(buildPlanDetailForm(activePlanDetailItem));
  }

  useEffect(() => {
    const request = input.navigationRequest;
    if (!request || handledNavigationRequestIdRef.current === request.requestId) return;
    if (request.planDate < input.foodPlanWeekRange.start || request.planDate > input.foodPlanWeekRange.end) return;

    if (request.target === 'week') {
      input.onNavigateToWeek(request.planDate);
      handledNavigationRequestIdRef.current = request.requestId;
      return;
    }

    const item = input.foodPlanItems.find((entry) => entry.id === request.itemId);
    if (!item) return;
    openPlanDetail(item);
    handledNavigationRequestIdRef.current = request.requestId;
  }, [
    input.foodPlanItems,
    input.foodPlanWeekRange.end,
    input.foodPlanWeekRange.start,
    input.navigationRequest,
    input.onNavigateToWeek,
  ]);

  function closePlanDetail() {
    setPlanDetailItemId(null);
    setIsPlanDetailEditingState(false);
  }

  function resetPlanDetailForm() {
    if (!activePlanDetailItem) return;
    setPlanDetailForm(buildPlanDetailForm(activePlanDetailItem));
    setIsPlanDetailEditingState(false);
  }

  async function submitPlanDetail(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!activePlanDetailItem) return;
    try {
      await input.updateFoodPlanItem(activePlanDetailItem.id, {
        plan_date: planDetailForm.planDate,
        meal_type: planDetailForm.mealType,
        note: planDetailForm.note.trim(),
        expected_row_version: planDetailForm.baseRowVersion,
      });
      setIsPlanDetailEditingState(false);
    } catch (reason) {
      input.showNotice({
        tone: 'danger',
        title: '更新餐食计划失败',
        message: resolveErrorMessage(reason, '更新餐食计划失败'),
      });
    }
  }

  async function deletePlanDetail(item: FoodPlanItem) {
    try {
      const expectedRowVersion =
        isPlanDetailEditing && activePlanDetailItem?.id === item.id
          ? planDetailForm.baseRowVersion
          : item.row_version;
      await input.deleteFoodPlanItem(item.id, expectedRowVersion);
      closePlanDetail();
    } catch (reason) {
      input.showNotice({
        tone: 'danger',
        title: '删除餐食计划失败',
        message: resolveErrorMessage(reason, '删除餐食计划失败'),
      });
    }
  }

  async function completePlanItem(
    item: FoodPlanItem,
    target?: {
      target_meal_log_id?: string | null;
      expected_meal_log_row_version?: number | null;
    },
  ) {
    if (item.recipe_id) {
      input.onStartRecipe(item.recipe_id, item.id);
      return;
    }
    try {
      const payload: CompleteFoodPlanItemPayload = {
        expected_food_plan_item_row_version: item.row_version,
        ...(target?.target_meal_log_id
          ? {
              target_meal_log_id: target.target_meal_log_id,
              expected_meal_log_row_version: target.expected_meal_log_row_version ?? null,
            }
          : {}),
      };
      // Accepts replayed stored MealLog as success (backend idempotent complete).
      // Plan complete may open enrichment / view, but never ordinary record undo.
      const createdMeal = await input.completeFoodPlanItem(item.id, payload);
      input.setFeedback(`${item.food_name} 已完成餐食计划`);
      closePlanDetail();
      input.onMealRecorded?.(createdMeal, item);
    } catch (reason) {
      input.showNotice({
        tone: 'danger',
        title: '完成餐食计划失败',
        message: resolveErrorMessage(reason, '完成餐食计划失败'),
      });
    }
  }

  return {
    activePlanItems,
    activePlanDetailFood,
    activePlanDetailItem,
    clearPlanFoodSelection,
    closePlanDetail,
    closePlanDialog,
    completePlanItem,
    deletePlanDetail,
    foodPlanDays,
    isPlanDetailEditing,
    isPlanDialogOpen,
    openPlanDetail,
    openPlanDialog,
    planDateOptions,
    planDetailForm,
    planFoodSearch,
    planForm,
    reloadPlanDetailForm,
    resetPlanDetailForm,
    selectedPlanFood,
    setIsPlanDetailEditing,
    setPlanDetailForm,
    setPlanFoodSearch,
    setPlanForm,
    submitPlanDetail,
    submitPlanItem,
  };
}
