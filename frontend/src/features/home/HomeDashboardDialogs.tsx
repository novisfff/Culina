import { useEffect, useState, type Dispatch, type FormEvent, type SetStateAction } from 'react';
import { isFoodPlanRecorded } from '../../lib/foodPlan';
import type {
  Food,
  FoodPlanItem,
  Ingredient,
  MealLog,
  Member,
  Recipe,
  RecordMealPayload,
  RecordMealResponse,
  RecordMealTarget,
  RevertMealRecordResponse,
  UpdateMealLogPayload,
  VersionedInventoryItemRef,
} from '../../api/types';
import { FoodPlanDetailModal, type FoodPlanDetailFormState } from '../../components/foods/FoodPlanDetailModal';
import { FoodPlanDialog } from '../../components/foods/FoodPlanDialog';
import {
  InventoryActionDialog,
} from '../inventory/InventoryActionDialog';
import type {
  ExpiryInventoryActionGroup,
  InventoryActionGroup,
} from '../inventory/inventoryActionModel';
import {
  createHomePlanDetailForm,
  type HomeActionCompletionSummary,
  type HomePlanAddFormState,
} from './useHomeDashboardState';
import { ActionButton, FormActions, WorkspaceModal, WorkspaceOverlayFrame } from '../../components/ui-kit';
import { getFoodCover } from '../../lib/ui';
import type { DashboardPlanDay } from './homeDashboardModel';
import { MealCandidateSelector } from '../meals/MealCandidateSelector';
import {
  canSubmitWithCandidateResolution,
  deriveCandidatePresentation,
  type MealCandidateResolution,
  type MealComposerFood,
} from '../meals/MealComposerModel';
import { useMealCandidateData } from '../meals/useMealCandidateData';
import { MealEnrichmentModal } from '../meals/MealEnrichmentModal';
import { buildMealEnrichmentRecordPayload } from '../meals/MealLogEnrichmentModel';

type Props = {
  recipes: Recipe[];
  ingredients: Ingredient[];
  homePlanDetailItem: FoodPlanItem | null;
  homePlanDetailFood: Food | null;
  homePlanDetailForm: FoodPlanDetailFormState;
  isHomePlanDetailEditing: boolean;
  setHomePlanDetailForm: (form: FoodPlanDetailFormState) => void;
  setIsHomePlanDetailEditing: (value: boolean) => void;
  resetHomePlanDetailForm: (item?: FoodPlanItem | null) => void;
  submitHomePlanDetail: (event: FormEvent<HTMLFormElement>) => Promise<void>;
  startHomePlanDetailCook: (
    item: FoodPlanItem,
    target?: {
      target_meal_log_id?: string | null;
      expected_meal_log_row_version?: number | null;
    },
    action?: 'default' | 'record',
  ) => Promise<void>;
  openHomeMealRecord: (item: FoodPlanItem) => void;
  deleteHomePlanDetail: (item: FoodPlanItem) => Promise<void>;
  closeHomePlanDetail: () => void;
  isUpdatingHomePlanDetail: boolean;
  isCompletingHomePlanDetail: boolean;
  homeMealEnrichmentMeal: MealLog | null;
  homeMealEnrichmentMembers: Member[];
  foodPlanItems: FoodPlanItem[];
  foods: Food[];
  recordMeal: (payload: RecordMealPayload) => Promise<RecordMealResponse>;
  revertMealRecord: (operationId: string) => Promise<RevertMealRecordResponse>;
  onHomeMealEnrichmentMealChanged: (meal: MealLog) => void;
  closeHomeMealEnrichment: () => void;
  updateMealLog: (mealLogId: string, payload: UpdateMealLogPayload) => Promise<unknown>;
  onInvalidMealEnrichmentSave: () => void;
  isUpdatingMeal: boolean;
  isHomePlanAddDialogOpen: boolean;
  homePlanAddFood: Food | null;
  homePlanAddFoodSearch: string;
  setHomePlanAddFoodSearch: (value: string) => void;
  homePlanAddFoodOptions: Food[];
  selectHomePlanAddFood: (food: Food) => void;
  setHomePlanAddFoodId: (value: string | null) => void;
  homePlanAddForm: HomePlanAddFormState;
  setHomePlanAddForm: Dispatch<SetStateAction<HomePlanAddFormState>>;
  dashboardPlanDays: DashboardPlanDay[];
  submitHomePlanAdd: (event: FormEvent<HTMLFormElement>) => Promise<void>;
  closeHomePlanAddDialog: () => void;
  isCreatingFoodPlanItem: boolean;
  selectedActionGroup: InventoryActionGroup | null;
  businessDateKey: string;
  actionDialogBusy: boolean;
  actionDialogError: string | null;
  actionDialogConflict: 'none' | 'review_again';
  closeActionGroup: () => void;
  disposeSelectedInventoryBatches: (items: VersionedInventoryItemRef[]) => Promise<void>;
  snoozeSelectedInventoryAlerts: (args: {
    action: 'retain_expired' | 'snooze_upcoming';
    items: VersionedInventoryItemRef[];
    snoozedUntil: string;
  }) => Promise<void>;
  correctSelectedInventoryExpiryDate: (args: {
    inventoryItemId: string;
    expectedRowVersion: number;
    expiryDate: string;
  }) => Promise<void>;
  completionSummary: HomeActionCompletionSummary | null;
  nextGroupId: string | null;
  nextGroupLabel: string | null;
  openNextActionGroup: () => void;
  dismissCompletionSummary: () => void;
  onCompletionSecondaryAction: (ingredientId: string) => void;
  onCompletionFoodSecondaryAction?: (foodId: string) => void;
  resolveAssetUrl: (url?: string) => string | undefined;
};

export function HomeDashboardDialogs(props: Props) {
  const homePlanDetailItem = props.homePlanDetailItem;
  const selectedExpiryGroup =
    props.selectedActionGroup && props.selectedActionGroup.kind === 'expiry'
      ? (props.selectedActionGroup as ExpiryInventoryActionGroup)
      : null;
  const pendingEnrichmentPlanItems = props.homeMealEnrichmentMeal
    ? props.foodPlanItems.filter(
        (item) =>
          item.status === 'planned' &&
          item.plan_date === props.homeMealEnrichmentMeal?.date &&
          item.meal_type === props.homeMealEnrichmentMeal?.meal_type,
      )
    : [];

  function createRecordRequestId(prefix: string) {
    return `${prefix}-${typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`}`;
  }

  function requireEnrichmentMeal() {
    if (!props.homeMealEnrichmentMeal) throw new Error('餐食记录还没有加载完成，请稍后重试');
    return props.homeMealEnrichmentMeal;
  }

  // Direct record (with or without a Recipe): load authoritative candidates for plan_date + meal_type.
  const needsPlanCompleteCandidates = Boolean(
    homePlanDetailItem && !isFoodPlanRecorded(homePlanDetailItem),
  );
  const planCandidateQuery = useMealCandidateData({
    open: needsPlanCompleteCandidates,
    date: homePlanDetailItem?.plan_date ?? '',
    mealType: homePlanDetailItem?.meal_type ?? 'dinner',
  });
  const planCandidates = planCandidateQuery.candidates;
  const planCandidatesFetched = planCandidateQuery.query.isFetched;
  const planCandidateErrorMessage =
    planCandidateQuery.error instanceof Error && planCandidateQuery.error.message.trim()
      ? planCandidateQuery.error.message
      : '暂时无法加载可选餐食记录，请重试后再记录。';
  const planCandidateResolution: MealCandidateResolution = !needsPlanCompleteCandidates
    ? { status: 'ready' }
    : planCandidateQuery.isFetching || (!planCandidatesFetched && !planCandidateQuery.query.isError)
      ? { status: 'loading' }
      : planCandidateQuery.query.isError
        ? { status: 'error', message: planCandidateErrorMessage }
        : { status: 'ready' };
  const canCompleteWithCandidates = canSubmitWithCandidateResolution(planCandidateResolution);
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
    if (!needsPlanCompleteCandidates || !homePlanDetailItem) {
      setPlanCompleteTarget((current) => (current.kind === 'new' ? current : { kind: 'new' }));
      setPlanCompleteSelectedCandidateId(null);
      setPlanCompleteCandidateMode('none');
      return;
    }
    // Wait for authoritative candidate fetch (empty list is a valid result).
    if (!planCandidatesFetched || planCandidateQuery.query.isError) {
      return;
    }
    const presentation = deriveCandidatePresentation(planCandidates, homePlanDetailItem.meal_type);
    setPlanCompleteTarget(presentation.target);
    setPlanCompleteSelectedCandidateId(presentation.selectedCandidateId);
    setPlanCompleteCandidateMode(presentation.mode);
    // planCandidates is captured via planCandidateIdsKey identity.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    needsPlanCompleteCandidates,
    homePlanDetailItem?.id,
    homePlanDetailItem?.plan_date,
    homePlanDetailItem?.meal_type,
    planCandidateIdsKey,
    planCandidatesFetched,
    planCandidateQuery.query.isError,
  ]);

  function handleHomePlanDetailComplete(item: FoodPlanItem) {
    if (item.recipe_id) {
      void props.startHomePlanDetailCook(item);
      return;
    }
    if (!canCompleteWithCandidates) {
      return;
    }
    const target =
      planCompleteTarget.kind === 'existing'
        ? {
            target_meal_log_id: planCompleteTarget.meal_log_id,
            expected_meal_log_row_version: planCompleteTarget.expected_row_version,
          }
        : undefined;
    void props.startHomePlanDetailCook(item, target);
  }

  function handleHomePlanDetailRecordEaten(item: FoodPlanItem) {
    if (!canCompleteWithCandidates) {
      return;
    }
    const target =
      planCompleteTarget.kind === 'existing'
        ? {
            target_meal_log_id: planCompleteTarget.meal_log_id,
            expected_meal_log_row_version: planCompleteTarget.expected_row_version,
          }
        : undefined;
    void props.startHomePlanDetailCook(item, target, 'record');
  }

  const planCompleteDraftFoods: MealComposerFood[] = homePlanDetailItem
    ? [
        {
          kind: 'existing',
          food_id: homePlanDetailItem.food_id,
          name: homePlanDetailItem.food_name,
          servings: 1,
          cover: null,
        },
      ]
    : [];

  const planCompleteExtras =
    homePlanDetailItem && needsPlanCompleteCandidates ? (
      planCandidateResolution.status === 'loading' ? (
        <div className="home-plan-candidate-status" role="status" aria-live="polite">
          正在核对当天餐次已有记录…
        </div>
      ) : planCandidateResolution.status === 'error' ? (
        <div className="home-plan-candidate-status is-error" role="alert">
          <span>{planCandidateResolution.message}</span>
          <ActionButton
            tone="secondary"
            size="compact"
            type="button"
            onClick={() => void planCandidateQuery.refetch()}
          >
            重试加载候选记录
          </ActionButton>
        </div>
      ) : (
        <MealCandidateSelector
          mode={planCompleteCandidateMode}
          mealType={homePlanDetailItem.meal_type}
          candidates={planCandidates}
          selectedCandidateId={planCompleteSelectedCandidateId}
          target={planCompleteTarget}
          draftFoods={planCompleteDraftFoods}
          disabled={props.isCompletingHomePlanDetail}
          className="food-plan-detail-candidates"
          onTargetChange={(target, selectedCandidateId) => {
            setPlanCompleteTarget(target);
            setPlanCompleteSelectedCandidateId(selectedCandidateId ?? null);
          }}
        />
      )
    ) : null;

  useEffect(() => {
    if (!homePlanDetailItem || props.isHomePlanDetailEditing) return;
    props.setHomePlanDetailForm(createHomePlanDetailForm(props.businessDateKey, homePlanDetailItem));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    props.businessDateKey,
    props.isHomePlanDetailEditing,
    homePlanDetailItem?.id,
    homePlanDetailItem?.plan_date,
    homePlanDetailItem?.meal_type,
    homePlanDetailItem?.note,
    homePlanDetailItem?.row_version,
  ]);

  return (
    <>
      {homePlanDetailItem && (
        <FoodPlanDetailModal
          item={homePlanDetailItem}
          food={props.homePlanDetailFood}
          recipes={props.recipes}
          form={props.homePlanDetailForm}
          isEditing={props.isHomePlanDetailEditing}
          isUpdatingPlan={props.isUpdatingHomePlanDetail}
          isCompleting={props.isCompletingHomePlanDetail}
          completeDisabled={!homePlanDetailItem.recipe_id && !canCompleteWithCandidates}
          recordEatenDisabled={!canCompleteWithCandidates}
          completeExtras={planCompleteExtras}
          onClose={props.closeHomePlanDetail}
          onChangeForm={props.setHomePlanDetailForm}
          onEditingChange={(editing) => {
            if (editing) {
              props.setHomePlanDetailForm(
                createHomePlanDetailForm(props.businessDateKey, homePlanDetailItem),
              );
            }
            props.setIsHomePlanDetailEditing(editing);
          }}
          onResetEdit={() => props.resetHomePlanDetailForm(homePlanDetailItem)}
          onReloadLatest={() =>
            props.setHomePlanDetailForm(
              createHomePlanDetailForm(props.businessDateKey, homePlanDetailItem),
            )
          }
          onSubmit={(event) => void props.submitHomePlanDetail(event)}
          onComplete={() => handleHomePlanDetailComplete(homePlanDetailItem)}
          onRecordEaten={() => handleHomePlanDetailRecordEaten(homePlanDetailItem)}
          onOpenMealRecord={() => props.openHomeMealRecord(homePlanDetailItem)}
          onDelete={() => void props.deleteHomePlanDetail(homePlanDetailItem)}
          resolveAssetUrl={(url) => props.resolveAssetUrl(url) ?? url}
          overlayRootClassName="home-dashboard-overlay-root"
        />
      )}

      <FoodPlanDialog
        isOpen={props.isHomePlanAddDialogOpen}
        selectedPlanFood={props.homePlanAddFood}
        foods={props.homePlanAddFoodOptions}
        recipes={props.recipes}
        planFoodSearch={props.homePlanAddFoodSearch}
        planForm={{ ...props.homePlanAddForm, foodId: props.homePlanAddFood?.id }}
        todayDate={props.businessDateKey}
        isUpdatingPlan={props.isCreatingFoodPlanItem}
        overlayRootClassName="home-dashboard-overlay-root"
        modalClassName="home-plan-add-modal"
        onClose={props.closeHomePlanAddDialog}
        onSubmit={(event) => void props.submitHomePlanAdd(event)}
        onClearPlanFoodSelection={() => props.setHomePlanAddFoodId(null)}
        onPlanFoodSearchChange={props.setHomePlanAddFoodSearch}
        onSelectPlanFood={props.selectHomePlanAddFood}
        onPlanDateChange={(planDate) => props.setHomePlanAddForm((current) => ({ ...current, planDate }))}
        onMealTypeChange={(mealType) => props.setHomePlanAddForm((current) => ({ ...current, mealType }))}
        onPlanNoteChange={(note) => props.setHomePlanAddForm((current) => ({ ...current, note }))}
        resolveFoodAssetUrl={(url) => props.resolveAssetUrl(url) ?? url}
        getFoodCover={getFoodCover}
        getDefaultMealType={(food) => food.suitable_meal_types[0] ?? 'dinner'}
        getPlanDateParts={(dateKey) => {
          const day = props.dashboardPlanDays.find((item) => item.date === dateKey);
          const [year = '2026', month = '1', date = '1'] = dateKey.split('-');
          const weekday = day
            ? `周${day.weekday}`
            : new Intl.DateTimeFormat('zh-CN', { weekday: 'short' }).format(
                new Date(Number(year), Number(month) - 1, Number(date)),
              );
          return {
            month: Number(month),
            day: Number(date),
            weekday,
          };
        }}
        normalizeFoodType={(food) => food.type}
      />

      <MealEnrichmentModal
        open={Boolean(props.homeMealEnrichmentMeal)}
        meal={props.homeMealEnrichmentMeal}
        members={props.homeMealEnrichmentMembers}
        pendingPlanItems={pendingEnrichmentPlanItems}
        availableFoods={props.foods}
        onRecordPlanItem={(item) => {
          const meal = requireEnrichmentMeal();
          return props.recordMeal(buildMealEnrichmentRecordPayload({
            meal,
            clientRequestId: createRecordRequestId(`meal-enrichment-plan-${item.id}`),
            food: { kind: 'existing', foodId: item.food_id },
            planItem: item,
          }));
        }}
        onAddExistingFood={(food) => {
          const meal = requireEnrichmentMeal();
          return props.recordMeal(buildMealEnrichmentRecordPayload({
            meal,
            clientRequestId: createRecordRequestId(`meal-enrichment-food-${food.id}`),
            food: { kind: 'existing', foodId: food.id },
          }));
        }}
        onCreateFood={(input) => {
          const meal = requireEnrichmentMeal();
          const clientFoodId = createRecordRequestId('meal-enrichment-new-food');
          return props.recordMeal(buildMealEnrichmentRecordPayload({
            meal,
            clientRequestId: createRecordRequestId('meal-enrichment-record'),
            food: { kind: 'new', clientFoodId, name: input.name, type: input.type },
          }));
        }}
        onRevertRecord={props.revertMealRecord}
        onMealChanged={props.onHomeMealEnrichmentMealChanged}
        isUpdating={props.isUpdatingMeal}
        updateMealLog={props.updateMealLog}
        requireMeaningfulInput={props.homeMealEnrichmentMeal?.id.startsWith('draft-')}
        onInvalidSave={props.onInvalidMealEnrichmentSave}
        onClose={props.closeHomeMealEnrichment}
        overlayRootClassName="home-dashboard-overlay-root"
        formId="home-meal-enrichment-overlay-form"
      />

      {selectedExpiryGroup && (
        <InventoryActionDialog
          open
          group={selectedExpiryGroup}
          referenceDate={props.businessDateKey}
          busy={props.actionDialogBusy}
          errorMessage={props.actionDialogError}
          conflictState={props.actionDialogConflict}
          overlayRootClassName="home-dashboard-overlay-root"
          onClose={props.closeActionGroup}
          onDispose={props.disposeSelectedInventoryBatches}
          onSnooze={props.snoozeSelectedInventoryAlerts}
          onCorrectExpiry={props.correctSelectedInventoryExpiryDate}
        />
      )}

      {props.completionSummary && (
        <WorkspaceOverlayFrame
          rootClassName="home-dashboard-overlay-root"
          onClose={props.dismissCompletionSummary}
        >
          <WorkspaceModal
            title={props.completionSummary.title}
            description={props.completionSummary.message}
            className="dashboard-todo-modal home-action-completion-modal"
            onClose={props.dismissCompletionSummary}
            footerActions={
              <FormActions
                className="dashboard-todo-actions"
                primaryLabel={props.nextGroupLabel ? `处理下一项：${props.nextGroupLabel}` : '知道了'}
                onPrimary={() => {
                  if (props.nextGroupId) {
                    props.openNextActionGroup();
                    return;
                  }
                  props.dismissCompletionSummary();
                }}
                secondaryLabel={
                  props.completionSummary.secondaryActionLabel
                  ?? (props.nextGroupId ? '关闭' : undefined)
                }
                onSecondary={
                  props.completionSummary.secondaryActionFoodId
                    ? () => {
                        const foodId = props.completionSummary?.secondaryActionFoodId;
                        props.dismissCompletionSummary();
                        if (foodId) {
                          props.onCompletionFoodSecondaryAction?.(foodId);
                        }
                      }
                    : props.completionSummary.secondaryActionIngredientId
                      ? () => {
                          const ingredientId = props.completionSummary?.secondaryActionIngredientId;
                          props.dismissCompletionSummary();
                          if (ingredientId) {
                            props.onCompletionSecondaryAction(ingredientId);
                          }
                        }
                      : props.nextGroupId
                        ? props.dismissCompletionSummary
                        : undefined
                }
              />
            }
          >
            <div className="dashboard-todo-dialog">
              <p className="subtle">{props.completionSummary.message}</p>
              {props.nextGroupLabel ? (
                <p>下一项：{props.nextGroupLabel}</p>
              ) : (
                <p className="subtle">今天没有其他需要处理的库存。</p>
              )}
            </div>
          </WorkspaceModal>
        </WorkspaceOverlayFrame>
      )}
    </>
  );
}
