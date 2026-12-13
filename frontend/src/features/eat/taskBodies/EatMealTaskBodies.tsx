import { useEffect, useMemo, useRef, useState } from 'react';
import type {
  Food,
  FoodPlanItem,
  MealType,
  Member,
  Recipe,
} from '../../../api/types/food';
import type {
  CompleteFoodPlanItemPayload,
  MealLog,
  RecordMealPayload,
  RecordMealResponse,
  UpdateMealCompositionPayload,
  UpdateMealLogPayload,
} from '../../../api/types/meal';
import { getDefaultMealType, normalizeFoodType } from '../../../components/foods/FoodWorkspaceHelpers';
import {
  ActionButton,
  FormActions,
  StateBlock,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../../../components/ui-kit';
import { RouteBackedOverlayScope, useTaskBackGuard } from '../../../lib/historyBackStack';
import { formatDateTime, MEAL_TYPE_LABELS } from '../../../lib/ui';
import { MealComposer } from '../../meals/MealComposer';
import {
  canSubmitWithCandidateResolution,
  createMealBusinessDate,
  createMealRecordDateOptions,
  reconcilePlannedMealFoods,
  type MealCandidateResolution,
} from '../../meals/MealComposerModel';
import { MealCompositionEditor } from '../../meals/MealCompositionEditor';
import { MealEnrichmentModal } from '../../meals/MealEnrichmentModal';
import { MealHistorySurface } from '../../meals/MealHistorySurface';
import { MealLogDeletionDialog } from '../../meals/MealLogDeletionDialog';
import { MealLogIcon } from '../../meals/MealLogIcons';
import { useMealLogDeletion, type MealLogDeletionOutcome } from '../../meals/useMealLogDeletion';
import { buildMealTitle, getMealTone } from '../../meals/MealLogWorkspaceModel';
import { MealQuickRecordView } from '../../meals/MealQuickRecordView';
import {
  buildMealQuickRecordViewProps,
  createInitialCompactMealRecordState,
  useCompactMealRecordController,
} from '../../meals/useCompactMealRecordController';
import { useMealCandidateData } from '../../meals/useMealCandidateData';
import { useMealComposerActions } from '../../meals/useMealComposerActions';
import { useMealComposerData } from '../../meals/useMealComposerData';
import { useMealComposerState } from '../../meals/useMealComposerState';

function resolveErrorMessage(reason: unknown, fallback: string) {
  if (reason instanceof Error && reason.message.trim()) {
    return reason.message;
  }
  return fallback;
}

export function EatMealTaskBody(props: {
  mealLog: MealLog;
  foodPlanItems: FoodPlanItem[];
  foods?: Food[];
  members: Member[];
  isUpdatingMeal?: boolean;
  isDeletingMeal?: boolean;
  updateMealLog: (mealLogId: string, payload: UpdateMealLogPayload) => Promise<unknown>;
  deleteMealLog?: (mealLogId: string, expectedRowVersion: number) => Promise<unknown>;
  updateMealComposition?: (mealLogId: string, payload: UpdateMealCompositionPayload) => Promise<MealLog>;
  revertMealRecordOperation?: (operationId: string) => Promise<unknown>;
  revertRecipeCookLog?: (cookLogId: string) => Promise<unknown>;
  onMealDeleted?: (mealLogId: string) => void;
  onNotify?: (notice: { tone: 'success' | 'warning' | 'danger'; title: string; message: string }) => void;
  onClose: () => void;
}) {
  const [isEnrichOpen, setIsEnrichOpen] = useState(false);
  const [isCompositionOpen, setIsCompositionOpen] = useState(false);
  const [compositionFooter, setCompositionFooter] = useState({ busy: false, primaryLabel: '保存这顿' });
  const mealDeletion = useMealLogDeletion();
  const compositionFormId = 'eat-meal-composition-editor-form';
  const isCompositionBusy = Boolean(props.isUpdatingMeal || compositionFooter.busy);

  function handleMealDeletionSuccess(outcome: MealLogDeletionOutcome, targetMeal: MealLog) {
    setIsEnrichOpen(false);
    setIsCompositionOpen(false);
    props.onMealDeleted?.(targetMeal.id);
    props.onClose();
    props.onNotify?.({
      tone: 'success',
      title: outcome === 'reverted' ? '已撤回餐食记录' : '已删除餐食记录',
      message:
        outcome === 'reverted'
          ? '已撤回本次记录，关联的库存与餐食计划已同步还原。'
          : '已删除这条餐食记录。',
    });
  }

  return (
    <>
      <WorkspaceOverlayFrame
        rootClassName="eat-task-body-overlay-root"
        historyBackEntry={false}
        onClose={props.onClose}
      >
        <WorkspaceModal
          title="这餐详情"
          description="查看这次餐食的评价、备注和照片。"
          eyebrow="记录"
          className="meal-log-modal meal-log-enrich-modal meal-log-preview-modal"
          onClose={props.onClose}
          footerActions={
            <FormActions
              className="meal-log-preview-modal-actions"
              primaryLabel="编辑这顿"
              onPrimary={() => setIsEnrichOpen(true)}
              secondaryLabel="关闭"
              onSecondary={props.onClose}
            >
              {props.updateMealComposition ? (
                <ActionButton
                  tone="secondary"
                  type="button"
                  onClick={() => setIsCompositionOpen(true)}
                >
                  调整组合
                </ActionButton>
              ) : null}
            </FormActions>
          }
        >
          <MealHistorySurface
            mode="detail"
            meal={props.mealLog}
            detailContent={
              <div className="meal-log-preview-detail" data-testid="eat-meal-task-body">
                <div className="meal-enrichment-summary">
                  <span className={`meal-enrichment-meal-pill ${getMealTone(props.mealLog.meal_type)}`}>
                    <span className="meal-log-icon-slot">
                      <MealLogIcon name="done" />
                    </span>
                    {MEAL_TYPE_LABELS[props.mealLog.meal_type]}
                  </span>
                  <strong>{buildMealTitle(props.mealLog)}</strong>
                  <span className="meal-enrichment-summary-divider" />
                  <small>{formatDateTime(props.mealLog.created_at)}</small>
                </div>
            <p className="eat-meal-task-notes">{props.mealLog.notes || '这条记录没有备注。'}</p>
                <ul className="eat-meal-task-foods">
                  {props.mealLog.food_entries.map((entry) => (
                    <li key={entry.id}>
                      <strong>{entry.food_name || '未命名食物'}</strong>
                      <span>
                        {entry.rating == null
                          ? '—'
                          : `★ ${entry.rating.toFixed(1).replace(/\.0$/, '')} 分`}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            }
          />
        </WorkspaceModal>
      </WorkspaceOverlayFrame>

      <MealEnrichmentModal
        open={isEnrichOpen}
        meal={props.mealLog}
        members={props.members}
        availableFoods={props.foods}
        isUpdating={Boolean(props.isUpdatingMeal)}
        isDeleting={Boolean(props.isDeletingMeal || mealDeletion.isLoadingCheck)}
        updateMealLog={props.updateMealLog}
        onTriggerDelete={
          props.deleteMealLog
            ? () => {
                void mealDeletion.openCheck(props.mealLog);
              }
            : undefined
        }
        onClose={() => setIsEnrichOpen(false)}
        overlayRootClassName="eat-task-body-overlay-root"
      />

      {isCompositionOpen && props.updateMealComposition ? (
        <WorkspaceOverlayFrame
          rootClassName="eat-task-body-overlay-root"
          closeOnBackdrop={!isCompositionBusy}
          busy={isCompositionBusy}
          onClose={() => {
            if (!isCompositionBusy) setIsCompositionOpen(false);
          }}
        >
          <WorkspaceModal
            title="调整组合"
            description="添加或移除这顿包含的食物"
            className="meal-log-modal meal-log-composition-modal"
            busy={isCompositionBusy}
            onClose={() => {
              if (!isCompositionBusy) setIsCompositionOpen(false);
            }}
            footerActions={
              <FormActions
                className="meal-composition-editor-actions"
                primaryLabel={compositionFooter.primaryLabel}
                primaryType="submit"
                primaryForm={compositionFormId}
                isSubmitting={isCompositionBusy}
                secondaryLabel="取消"
                onSecondary={() => {
                  if (!isCompositionBusy) setIsCompositionOpen(false);
                }}
              />
            }
          >
            <MealCompositionEditor
              formId={compositionFormId}
              meal={props.mealLog}
              availableFoods={props.foods ?? []}
              busy={Boolean(props.isUpdatingMeal)}
              onFooterStateChange={setCompositionFooter}
              onSubmit={(payload) => props.updateMealComposition!(props.mealLog.id, payload)}
              onSaved={() => setIsCompositionOpen(false)}
              onRequestDeleteMeal={
                props.deleteMealLog
                  ? () => {
                      void mealDeletion.openCheck(props.mealLog);
                    }
                  : undefined
              }
              onClose={() => {
                if (!isCompositionBusy) setIsCompositionOpen(false);
              }}
            />
          </WorkspaceModal>
        </WorkspaceOverlayFrame>
      ) : null}

      <MealLogDeletionDialog
        open={mealDeletion.open}
        portal
        meal={mealDeletion.meal}
        check={mealDeletion.check}
        isLoadingCheck={mealDeletion.isLoadingCheck}
        checkError={mealDeletion.checkError}
        isSubmitting={mealDeletion.isSubmitting}
        submittingAction={mealDeletion.submittingAction}
        actionError={mealDeletion.actionError}
        isStaleConflict={mealDeletion.isStaleConflict}
        onConfirmDelete={() =>
          void mealDeletion.confirmDelete({
            deleteMealLog: props.deleteMealLog,
            onSuccess: (outcome, targetMeal) => handleMealDeletionSuccess(outcome, targetMeal),
          })
        }
        onRevertInstead={
          props.revertMealRecordOperation || props.revertRecipeCookLog
            ? (revertKind, operationId) =>
                void mealDeletion.revertInstead(revertKind, operationId, {
                  revertMealRecordOperation: props.revertMealRecordOperation,
                  revertRecipeCookLog: props.revertRecipeCookLog,
                  onSuccess: (outcome, targetMeal) => handleMealDeletionSuccess(outcome, targetMeal),
                })
            : undefined
        }
        onCancel={mealDeletion.close}
      />
    </>
  );
}

/**
 * History free multi-Food recording via production MealComposer + shared hooks.
 * Used when meal-create has no prefilled Food (history “记一餐”).
 *
 * Accidental close keeps draft + request identity in composer state; only success
 * (or explicit discard) should leave the meal-create task shell.
 */
function EatFreeMealComposerBody(props: {
  date?: string;
  mealType?: MealType;
  foods: Food[];
  foodPlanItems: FoodPlanItem[];
  isSubmitting?: boolean;
  recordMeal: (payload: RecordMealPayload) => Promise<RecordMealResponse>;
  onRecordSuccess?: (response: RecordMealResponse) => void;
  onClose: () => void;
}) {
  const businessToday = createMealBusinessDate();
  const [searchQuery, setSearchQuery] = useState('');
  const state = useMealComposerState({
    mode: 'full',
    initialMealType: props.mealType,
  });
  const data = useMealComposerData({
    open: state.open,
    date: state.date,
    mealType: state.mealType,
    searchQuery,
  });
  const plannedFoodSeeds = useMemo(
    () =>
      props.foodPlanItems
        .filter(
          (item) =>
            item.status === 'planned' &&
            item.plan_date === state.date &&
            item.meal_type === state.mealType,
        )
        .map((item) => {
          const food = props.foods.find((candidate) => candidate.id === item.food_id);
          return {
            id: item.id,
            foodId: item.food_id,
            foodName: item.food_name || food?.name || '未命名食物',
            rowVersion: item.row_version,
            cover: food?.images[0] ?? null,
          };
        }),
    [props.foodPlanItems, props.foods, state.date, state.mealType],
  );
  const plannedFoodSeedsKey = plannedFoodSeeds
    .map((item) => `${item.id}:${item.rowVersion}:${item.foodId}`)
    .join(',');
  const plannedFoodRefsByFoodId = useMemo(() => {
    const result: Record<string, Array<{ id: string; rowVersion: number }>> = {};
    for (const item of plannedFoodSeeds) {
      (result[item.foodId] ??= []).push({ id: item.id, rowVersion: item.rowVersion });
    }
    return result;
  }, [plannedFoodSeeds]);

  const candidateResolution = useMemo((): MealCandidateResolution => {
    if (!state.open) return { status: 'idle' };
    if (data.candidateError) {
      return {
        status: 'error',
        message:
          data.candidateError instanceof Error && data.candidateError.message.trim()
            ? data.candidateError.message
            : '暂时无法加载可选餐食，请重试',
      };
    }
    if (data.isLoadingCandidates || data.isFetchingCandidates) {
      return { status: 'loading' };
    }
    // Query settled (success or disabled with empty) — treat as ready for this slot.
    return { status: 'ready' };
  }, [
    data.candidateError,
    data.isFetchingCandidates,
    data.isLoadingCandidates,
    state.open,
  ]);

  const actions = useMealComposerActions({
    state,
    candidates: data.candidates,
    candidateResolution,
    refetchCandidates: data.refetchCandidates,
    recordMeal: props.recordMeal,
    // App-level recordMeal mutation already invalidates caches on success.
    invalidateAfterRecord: async () => undefined,
    publishRecordResult: (response) => {
      props.onRecordSuccess?.(response);
      // Success leaves the meal-create shell.
      props.onClose();
    },
  });

  // Open once with nav-provided date / mealType (history CTA).
  const openedRef = useRef(false);
  useEffect(() => {
    if (openedRef.current) return;
    openedRef.current = true;
    state.openComposer({
      date: props.date ?? businessToday,
      mealType: props.mealType,
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!state.open) return;
    state.setFoods((current) => reconcilePlannedMealFoods(current, plannedFoodSeeds));
    // Reconcile only when the authoritative plan set for the selected slot changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state.open, state.date, state.mealType, plannedFoodSeedsKey]);

  const candidateIdsKey = data.candidates
    .map((candidate) => `${candidate.meal_log_id}:${candidate.row_version}`)
    .join(',');
  useEffect(() => {
    if (!state.open || state.requiresTargetReconfirm) return;
    if (candidateResolution.status !== 'ready') return;
    // applyCandidates preserves user-chosen target unless force.
    state.applyCandidates(data.candidates);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state.open, state.date, state.mealType, candidateIdsKey, candidateResolution.status]);

  const dateOptions = useMemo(() => createMealRecordDateOptions(businessToday), [businessToday]);

  const candidatesBusy = candidateResolution.status === 'loading';
  const submitBlocked =
    candidatesBusy ||
    candidateResolution.status === 'error' ||
    state.requiresTargetReconfirm;

  const freeComposerBusy = state.busy || Boolean(props.isSubmitting);
  useTaskBackGuard(freeComposerBusy ? () => true : null);

  return (
    <RouteBackedOverlayScope>
      <MealComposer
        open={state.open}
        date={state.date}
        mealType={state.mealType}
        dateOptions={dateOptions}
        foods={state.foods}
        candidates={data.candidates}
        selectedCandidateId={state.selectedCandidateId}
        candidateMode={state.candidateMode}
        target={state.target}
        searchQuery={searchQuery}
        searchResults={data.foods}
        isSearchingFoods={data.isSearchingFoods}
        foodSearchError={data.foodSearchError ? resolveErrorMessage(data.foodSearchError, '暂时无法搜索食物，请重试') : null}
        onRetryFoodSearch={() => {
          void data.refetchFoodSearch();
        }}
        busy={freeComposerBusy}
        submitDisabled={submitBlocked}
        candidateSelectionDisabled={candidatesBusy || candidateResolution.status === 'error'}
        error={
          state.error ??
          (candidateResolution.status === 'error' ? candidateResolution.message : null)
        }
        statusMessage={
          !state.error && candidateResolution.status === 'loading'
            ? '正在查找可加入的餐食…'
            : null
        }
        plannedFoodRefsByFoodId={plannedFoodRefsByFoodId}
        overlayRootClassName="eat-task-body-overlay-root"
        onClose={() => {
          if (state.busy || props.isSubmitting) return;
          state.close();
          props.onClose();
        }}
        onDateChange={state.setDate}
        onMealTypeChange={state.setMealType}
        onSearchQueryChange={setSearchQuery}
        onFoodsChange={state.setFoods}
        onTargetChange={state.setTarget}
        onSubmit={() => {
          void actions.submitRecord();
        }}
      />
    </RouteBackedOverlayScope>
  );
}

/** Compact prefilled single-Food record (Food / plan complete). */
function EatPrefixedMealCreateBody(props: {
  food: Food | null;
  planItem: FoodPlanItem | null;
  date?: string;
  mealType?: MealType;
  recipes: Recipe[];
  isSubmitting?: boolean;
  isCompletingPlan?: boolean;
  recordMeal: (payload: RecordMealPayload) => Promise<RecordMealResponse>;
  completeFoodPlanItem: (itemId: string, payload: CompleteFoodPlanItemPayload) => Promise<MealLog>;
  onRecordSuccess?: (response: RecordMealResponse) => void;
  onStartCook?: (recipeId: string, foodPlanItemId?: string) => void;
  onClose: () => void;
}) {
  const food = props.food;
  const planItem = props.planItem;
  // Plan-sourced complete always records on the plan slot (backend enforces plan_date/meal_type).
  const slotLocked = Boolean(planItem);
  const businessToday = createMealBusinessDate();
  const initialDate = planItem?.plan_date ?? props.date ?? businessToday;
  const initialMealType =
    planItem?.meal_type ?? props.mealType ?? (food ? getDefaultMealType(food) : 'dinner');

  const [slot, setSlot] = useState<{ date: string; mealType: MealType }>({
    date: initialDate,
    mealType: initialMealType,
  });

  // Candidates always follow the effective (locked-when-plan) slot — same pattern as EatPlanTaskBody.
  const effectiveDate = planItem?.plan_date ?? slot.date;
  const effectiveMealType = planItem?.meal_type ?? slot.mealType;
  const needsCandidates = Boolean(food) && !planItem?.recipe_id;
  const candidateQuery = useMealCandidateData({
    open: needsCandidates,
    date: effectiveDate,
    mealType: effectiveMealType,
  });
  const candidates = candidateQuery.candidates;
  const candidatesFetched = candidateQuery.query.isFetched;

  const candidateResolution = useMemo((): MealCandidateResolution => {
    if (!needsCandidates) return { status: 'ready' };
    if (candidateQuery.error) {
      return {
        status: 'error',
        message:
          candidateQuery.error instanceof Error && candidateQuery.error.message.trim()
            ? candidateQuery.error.message
            : '暂时无法加载可选餐食，请重试',
      };
    }
    if (candidateQuery.isLoading || candidateQuery.isFetching || !candidatesFetched) {
      return { status: 'loading' };
    }
    return { status: 'ready' };
  }, [
    candidateQuery.error,
    candidateQuery.isFetching,
    candidateQuery.isLoading,
    candidatesFetched,
    needsCandidates,
  ]);

  const externalCandidates = useMemo(
    () => ({
      enabled: needsCandidates,
      candidates,
      resolution: candidateResolution,
      refetch: async () => {
        const refreshed = await candidateQuery.refetch();
        return Array.isArray(refreshed.data) ? refreshed.data : [];
      },
    }),
    [candidateQuery.refetch, candidateResolution, candidates, needsCandidates],
  );

  const controller = useCompactMealRecordController({
    recipes: props.recipes,
    recordMeal: props.recordMeal,
    externalCandidates,
    slotLocked,
    clearOnSuccess: false,
    clientRequestIdPrefix: 'eat-record',
    initialRecord: food
      ? createInitialCompactMealRecordState({
          food,
          date: effectiveDate,
          mealType: effectiveMealType,
          clientRequestIdPrefix: 'eat-record',
          initialResolution: candidateResolution,
        })
      : null,
    onRecordSuccess: props.onRecordSuccess,
    onSuccess: () => {
      props.onClose();
    },
  });

  // Keep local slot state pinned when planItem is present (or planItem identity changes).
  useEffect(() => {
    if (!planItem) return;
    setSlot({ date: planItem.plan_date, mealType: planItem.meal_type });
    controller.syncSlot(planItem.plan_date, planItem.meal_type);
  }, [controller.syncSlot, planItem?.id, planItem?.plan_date, planItem?.meal_type]);

  // Keep controller synchronized if the route switches food while mounted.
  useEffect(() => {
    if (!food) return;
    if (controller.record?.food.id === food.id) return;
    controller.open({ food, date: effectiveDate, mealType: effectiveMealType });
  }, [controller.open, controller.record?.food.id, effectiveDate, effectiveMealType, food]);

  // Recipe + plan source opens cook owner instead of ordinary record.
  useEffect(() => {
    if (!food) return;
    if (planItem?.recipe_id && props.onStartCook) {
      props.onStartCook(planItem.recipe_id, planItem.id);
      props.onClose();
      return;
    }
    if (!planItem && food.recipe_id && normalizeFoodType(food) === 'selfMade' && props.onStartCook) {
      // Direct meal-create for a recipe food still records as ordinary food unless cook was requested.
      // Keep ordinary record path for explicit meal-create navigation.
    }
  }, [food, planItem, props]);

  const mutationBusy = Boolean(
    controller.record?.busy || props.isSubmitting || props.isCompletingPlan,
  );
  useTaskBackGuard(mutationBusy ? () => true : null);

  // Plan without food is invalid after free-composer branch; show empty only as last resort.
  if (!food || !controller.record) {
    return (
      <WorkspaceOverlayFrame
        rootClassName="eat-task-body-overlay-root"
        historyBackEntry={false}
        onClose={props.onClose}
      >
        <WorkspaceModal title="记录一餐" onClose={props.onClose}>
          <StateBlock
            status="empty"
            title="还没有可记录的家常菜"
            description="请先从发现或餐食计划选择一份食物，再记录这一餐。"
          />
          <ActionButton tone="primary" type="button" onClick={props.onClose}>
            关闭
          </ActionButton>
        </WorkspaceModal>
      </WorkspaceOverlayFrame>
    );
  }

  // Plan-origin with recipe is handled by cook effect above; show nothing while redirecting.
  if (planItem?.recipe_id) {
    return null;
  }

  const activeRecord = controller.record;
  const dateOptions = slotLocked
    ? [effectiveDate]
    : createMealRecordDateOptions(businessToday);
  const candidatesPending = needsCandidates && !canSubmitWithCandidateResolution(candidateResolution);
  const isBusy = mutationBusy || candidatesPending;

  async function handleSubmit() {
    if (!food || isBusy) return;

    // Plan complete is a separate owner command (never ordinary record undo / never publish record result).
    if (planItem) {
      controller.setError(null);
      if (needsCandidates && !canSubmitWithCandidateResolution(candidateResolution)) {
        controller.setError(
          candidateResolution.status === 'error'
            ? candidateResolution.message
            : '正在查找可加入的餐食…',
        );
        return;
      }
      controller.setBusy(true);
      try {
        const payload: CompleteFoodPlanItemPayload = {
          expected_food_plan_item_row_version: planItem.row_version,
          ...(activeRecord.target.kind === 'existing'
            ? {
                target_meal_log_id: activeRecord.target.meal_log_id,
                expected_meal_log_row_version: activeRecord.target.expected_row_version,
              }
            : {}),
        };
        await props.completeFoodPlanItem(planItem.id, payload);
        props.onClose();
      } catch (reason) {
        controller.setError(resolveErrorMessage(reason, '完成餐食计划失败，请稍后重试。'));
        controller.setBusy(false);
      }
      return;
    }

    await controller.submit();
  }

  return (
    <RouteBackedOverlayScope>
      <MealQuickRecordView
        {...buildMealQuickRecordViewProps({
          record: {
            ...activeRecord,
            date: effectiveDate,
            mealType: effectiveMealType,
            candidates,
            candidateResolution,
          },
          recipes: props.recipes,
          dateOptions,
          isSubmitting: Boolean(props.isSubmitting || props.isCompletingPlan),
          slotLocked,
          overlayRootClassName: 'eat-task-body-overlay-root',
          onClose: props.onClose,
          onDateChange: (next) => {
            if (slotLocked) return;
            setSlot((current) => ({ ...current, date: next }));
            controller.changeDate(next);
          },
          onMealTypeChange: (next) => {
            if (slotLocked) return;
            setSlot((current) => ({ ...current, mealType: next }));
            controller.changeMealType(next);
          },
          onTargetChange: controller.changeTarget,
          onSubmit: () => {
            void handleSubmit();
          },
        })}
      />
    </RouteBackedOverlayScope>
  );
}

/** Ordinary Food record via compact MealQuickRecordView + recordMeal (Task 16). */
export function EatMealCreateTaskBody(props: {
  food: Food | null;
  planItem: FoodPlanItem | null;
  date?: string;
  mealType?: MealType;
  recipes: Recipe[];
  foods?: Food[];
  foodPlanItems?: FoodPlanItem[];
  isSubmitting?: boolean;
  isCompletingPlan?: boolean;
  recordMeal: (payload: RecordMealPayload) => Promise<RecordMealResponse>;
  completeFoodPlanItem: (itemId: string, payload: CompleteFoodPlanItemPayload) => Promise<MealLog>;
  onRecordSuccess?: (response: RecordMealResponse) => void;
  onStartCook?: (recipeId: string, foodPlanItemId?: string) => void;
  onClose: () => void;
}) {
  // History free multi-Food recording (no prefilled Food, no plan).
  if (!props.food && !props.planItem) {
    return (
      <EatFreeMealComposerBody
        date={props.date}
        mealType={props.mealType}
        foods={props.foods ?? []}
        foodPlanItems={props.foodPlanItems ?? []}
        isSubmitting={props.isSubmitting}
        recordMeal={props.recordMeal}
        onRecordSuccess={props.onRecordSuccess}
        onClose={props.onClose}
      />
    );
  }

  return <EatPrefixedMealCreateBody {...props} />;
}
