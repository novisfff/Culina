import { useEffect, useRef, useState, type FormEvent } from 'react';
import type {
  Food,
  FoodPlanItem,
  Member,
  Recipe,
  UpdateFoodPlanItemPayload,
} from '../../../api/types/food';
import type {
  MealLog,
  RecordMealTarget,
  UpdateMealLogPayload,
} from '../../../api/types/meal';
import { usePauseCollaborativeRefresh } from '../../../app/collaborativeRefreshState';
import { FoodPlanDetailModal, type FoodPlanDetailFormState } from '../../../components/foods/FoodPlanDetailModal';
import { ActionButton } from '../../../components/ui-kit';
import { resolveAssetUrl } from '../../../lib/assets';
import { isFoodPlanRecorded } from '../../../lib/foodPlan';
import { RouteBackedOverlayScope, useTaskBackGuard } from '../../../lib/historyBackStack';
import { MealCandidateSelector } from '../../meals/MealCandidateSelector';
import {
  canSubmitWithCandidateResolution,
  deriveCandidatePresentation,
  type MealCandidateResolution,
  type MealComposerFood,
} from '../../meals/MealComposerModel';
import { MealEnrichmentModal } from '../../meals/MealEnrichmentModal';
import { useMealCandidateData } from '../../meals/useMealCandidateData';

function resolveUrl(url: string) {
  return resolveAssetUrl(url) ?? url;
}

function resolveErrorMessage(reason: unknown, fallback: string) {
  if (reason instanceof Error && reason.message.trim()) {
    return reason.message;
  }
  return fallback;
}

export function EatPlanTaskBody(props: {
  item: FoodPlanItem;
  food: Food | null;
  recipes: Recipe[];
  isUpdatingPlan?: boolean;
  isCompleting?: boolean;
  isUpdatingMeal?: boolean;
  members: Member[];
  onClose: () => void;
  onUpdate: (itemId: string, payload: UpdateFoodPlanItemPayload) => Promise<unknown>;
  onDelete: (itemId: string, expectedRowVersion: number) => Promise<unknown>;
  onOpenMealRecord?: () => void;
  /** Non-recipe plan complete owner (Task 16). Never publishes ordinary record undo. */
  onComplete: (
    item: FoodPlanItem,
    target?: {
      target_meal_log_id?: string | null;
      expected_meal_log_row_version?: number | null;
    },
  ) => Promise<MealLog>;
  updateMealLog: (mealLogId: string, payload: UpdateMealLogPayload) => Promise<unknown>;
  onStartCook?: (recipeId: string, foodPlanItemId: string) => void;
}) {
  const [isEditing, setIsEditing] = useState(false);
  usePauseCollaborativeRefresh('foodPlan', isEditing);
  const [recordedMeal, setRecordedMeal] = useState<MealLog | null>(null);
  const [completionError, setCompletionError] = useState<string | null>(null);
  const activeItemIdRef = useRef(props.item.id);
  const completionRequestRef = useRef(0);
  activeItemIdRef.current = props.item.id;
  const [form, setForm] = useState<FoodPlanDetailFormState>({
    planDate: props.item.plan_date,
    mealType: props.item.meal_type,
    note: props.item.note ?? '',
    baseRowVersion: props.item.row_version,
  });

  function snapshotItemForm(item: FoodPlanItem): FoodPlanDetailFormState {
    return {
      planDate: item.plan_date,
      mealType: item.meal_type,
      note: item.note ?? '',
      baseRowVersion: item.row_version,
    };
  }

  const needsPlanCompleteCandidates = Boolean(
    props.item && !props.item.recipe_id && !isFoodPlanRecorded(props.item),
  );
  const planCandidateQuery = useMealCandidateData({
    open: needsPlanCompleteCandidates,
    date: props.item.plan_date,
    mealType: props.item.meal_type,
  });
  const planCandidates = planCandidateQuery.candidates;
  const planCandidatesFetched = planCandidateQuery.query.isFetched;
  const planCandidateIdsKey = planCandidates
    .map((candidate) => `${candidate.meal_log_id}:${candidate.row_version}`)
    .join(',');
  const [planCompleteTarget, setPlanCompleteTarget] = useState<RecordMealTarget>({ kind: 'new' });
  const [planCompleteSelectedCandidateId, setPlanCompleteSelectedCandidateId] = useState<string | null>(
    null,
  );
  const [planCompleteCandidateMode, setPlanCompleteCandidateMode] = useState<'none' | 'single' | 'multi'>(
    'none',
  );

  useEffect(() => {
    completionRequestRef.current += 1;
    setIsEditing(false);
    setRecordedMeal(null);
    setCompletionError(null);
    setForm(snapshotItemForm(props.item));
  }, [props.item.id]);

  useEffect(() => {
    if (isEditing) return;
    setForm(snapshotItemForm(props.item));
  }, [isEditing, props.item.plan_date, props.item.meal_type, props.item.note, props.item.row_version]);

  useEffect(() => {
    if (!needsPlanCompleteCandidates) {
      setPlanCompleteTarget({ kind: 'new' });
      setPlanCompleteSelectedCandidateId(null);
      setPlanCompleteCandidateMode('none');
      return;
    }
    if (!planCandidatesFetched) return;
    const presentation = deriveCandidatePresentation(planCandidates, props.item.meal_type);
    setPlanCompleteTarget(presentation.target);
    setPlanCompleteSelectedCandidateId(presentation.selectedCandidateId);
    setPlanCompleteCandidateMode(presentation.mode);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    needsPlanCompleteCandidates,
    props.item.id,
    props.item.plan_date,
    props.item.meal_type,
    planCandidateIdsKey,
    planCandidatesFetched,
  ]);

  function resetEdit() {
    setCompletionError(null);
    setForm(snapshotItemForm(props.item));
    setIsEditing(false);
  }

  function reloadLatestForEdit() {
    setCompletionError(null);
    setForm(snapshotItemForm(props.item));
  }

  function handleEditingChange(editing: boolean) {
    if (editing) {
      setCompletionError(null);
      setForm(snapshotItemForm(props.item));
    }
    setIsEditing(editing);
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setCompletionError(null);
    try {
      await props.onUpdate(props.item.id, {
        plan_date: form.planDate,
        meal_type: form.mealType,
        note: form.note.trim(),
        expected_row_version: form.baseRowVersion,
      });
      setIsEditing(false);
    } catch (reason) {
      setCompletionError(resolveErrorMessage(reason, '更新餐食计划失败，请稍后重试。'));
    }
  }

  const planCompleteDraftFoods: MealComposerFood[] = [
    {
      kind: 'existing',
      food_id: props.item.food_id,
      name: props.item.food_name,
      servings: 1,
      cover: null,
    },
  ];

  const candidateResolution: MealCandidateResolution = !needsPlanCompleteCandidates
    ? { status: 'ready' }
    : planCandidateQuery.isFetching
      ? { status: 'loading' }
      : planCandidateQuery.query.isError
        ? { status: 'error', message: '检查同餐次记录失败，暂时无法确认是否合并。' }
        : planCandidatesFetched
          ? { status: 'ready' }
          : { status: 'loading' };
  const completeBlockedByCandidates = needsPlanCompleteCandidates
    && !canSubmitWithCandidateResolution(candidateResolution);

  const planCompleteExtras = needsPlanCompleteCandidates ? (
    candidateResolution.status === 'loading' ? (
      <p className="food-plan-detail-candidates-status" role="status">
        正在检查同餐次已有记录…
      </p>
    ) : candidateResolution.status === 'error' ? (
      <div className="food-plan-detail-candidates-error" role="alert">
        <span>{candidateResolution.message}</span>
        <ActionButton
          tone="secondary"
          size="compact"
          type="button"
          onClick={() => {
            void planCandidateQuery.query.refetch();
          }}
        >
          重试加载候选记录
        </ActionButton>
      </div>
    ) : (
      <MealCandidateSelector
        mode={planCompleteCandidateMode}
        mealType={props.item.meal_type}
        candidates={planCandidates}
        selectedCandidateId={planCompleteSelectedCandidateId}
        target={planCompleteTarget}
        draftFoods={planCompleteDraftFoods}
        disabled={props.isCompleting}
        className="eat-plan-detail-candidates"
        onTargetChange={(target, selectedCandidateId) => {
          setPlanCompleteTarget(target);
          setPlanCompleteSelectedCandidateId(selectedCandidateId ?? null);
        }}
      />
    )
  ) : null;

  useTaskBackGuard(
    props.isUpdatingPlan || props.isCompleting || props.isUpdatingMeal ? () => true : null,
  );

  if (recordedMeal) {
    return (
      <RouteBackedOverlayScope>
        <MealEnrichmentModal
          open
          meal={recordedMeal}
          members={props.members}
          isUpdating={Boolean(props.isUpdatingMeal)}
          updateMealLog={props.updateMealLog}
          onClose={props.onClose}
          overlayRootClassName="eat-task-body-overlay-root"
          formId="eat-plan-meal-enrichment-form"
        />
      </RouteBackedOverlayScope>
    );
  }

  return (
    <RouteBackedOverlayScope>
      <FoodPlanDetailModal
        item={props.item}
        food={props.food}
        recipes={props.recipes}
        form={form}
        isEditing={isEditing}
        isUpdatingPlan={props.isUpdatingPlan}
        isCompleting={props.isCompleting}
        completeDisabled={completeBlockedByCandidates}
        actionError={completionError}
        completeExtras={planCompleteExtras}
        onClose={props.onClose}
        onChangeForm={setForm}
        onEditingChange={handleEditingChange}
        onResetEdit={resetEdit}
        onReloadLatest={reloadLatestForEdit}
        onSubmit={(event) => {
          void handleSubmit(event);
        }}
        onComplete={() => {
          if (props.item.recipe_id && props.onStartCook) {
            props.onStartCook(props.item.recipe_id, props.item.id);
            return;
          }
          if (completeBlockedByCandidates) return;
          setCompletionError(null);
          const completingItemId = props.item.id;
          const requestId = ++completionRequestRef.current;
          const target =
            planCompleteTarget.kind === 'existing'
              ? {
                  target_meal_log_id: planCompleteTarget.meal_log_id,
                  expected_meal_log_row_version: planCompleteTarget.expected_row_version,
                }
              : undefined;
          void props
            .onComplete(props.item, target)
            .then((meal) => {
              if (activeItemIdRef.current === completingItemId && completionRequestRef.current === requestId) {
                setRecordedMeal(meal);
              }
            })
            .catch((reason) => {
              if (activeItemIdRef.current === completingItemId && completionRequestRef.current === requestId) {
                setCompletionError(resolveErrorMessage(reason, '记录这餐失败，请稍后重试。'));
              }
            });
        }}
        onOpenMealRecord={props.onOpenMealRecord}
        onDelete={() => {
          setCompletionError(null);
          void props
            .onDelete(props.item.id, isEditing ? form.baseRowVersion : props.item.row_version)
            .then(() => props.onClose())
            .catch((reason) => {
              setCompletionError(resolveErrorMessage(reason, '删除餐食计划失败，请稍后重试。'));
            });
        }}
        resolveAssetUrl={resolveUrl}
        overlayRootClassName="eat-task-body-overlay-root"
      />
    </RouteBackedOverlayScope>
  );
}
