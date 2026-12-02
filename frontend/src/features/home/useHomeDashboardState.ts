import { useEffect, useMemo, useRef, useState } from 'react';
import type { Food, FoodPlanItem, MealType } from '../../api/types';
import type { FoodPlanDetailFormState } from '../../components/foods/FoodPlanDetailModal';
import { getActionGroupTargetKey, type InventoryActionGroup } from '../inventory/inventoryActionModel';
import { todayKey } from '../../lib/ui';
import { advanceRecommendationCursor } from './homeDashboardModel';
import { resolveFoodPlanDate } from '../../components/foods/foodPlanDateOptions';

export type HomePlanAddFormState = {
  planDate: string;
  mealType: MealType;
  note: string;
};

export type HomeActionCompletionSummary = {
  title: string;
  message: string;
  secondaryActionLabel?: string;
  secondaryActionIngredientId?: string;
  secondaryActionFoodId?: string;
};

export type ActionDialogConflictState = 'none' | 'review_again';

function createDefaultPlanAddForm(businessDateKey: string): HomePlanAddFormState {
  return {
    planDate: businessDateKey,
    mealType: 'dinner',
    note: '',
  };
}

export function createHomePlanDetailForm(businessDateKey: string, item?: FoodPlanItem | null): FoodPlanDetailFormState {
  if (!item) {
    return {
      planDate: businessDateKey,
      mealType: 'dinner',
      note: '',
      baseRowVersion: 1,
    };
  }
  return {
    planDate: item.plan_date < businessDateKey ? businessDateKey : item.plan_date,
    mealType: item.meal_type,
    note: item.note ?? '',
    baseRowVersion: item.row_version,
  };
}

export function getDefaultHomePlanMealType(food: Food, fallback: MealType = 'dinner') {
  return food.suitable_meal_types[0] ?? fallback;
}

function groupsKeyOf(groups: InventoryActionGroup[]) {
  // Fingerprint content, not just group ids, so partial batch handling still
  // counts as a refreshed projection even when the same expiry:<ingredientId> remains.
  return groups
    .map((group) => {
      if (group.kind === 'expiry') {
        const batches = group.batches
          .map(
            (batch) =>
              `${batch.inventoryItemId}:${batch.rowVersion}:${batch.daysLeft}:${batch.remainingQuantity}`,
          )
          .join(',');
        return `${group.id}|${group.severity}|${batches}`;
      }
      return `${group.id}|${group.availableQuantity}|${group.threshold}`;
    })
    .join('\0');
}

const EMPTY_ACTION_GROUPS: InventoryActionGroup[] = [];

export function useHomeDashboardState(input: {
  foodPlanWeekRange: { start: string; end: string };
  homeEligibleInventoryActionGroups?: InventoryActionGroup[];
  /** Shanghai business date key for home plan/date defaults. Falls back to device today only if omitted. */
  businessDateKey?: string;
  /** Source length used by independent desktop/mobile recommendation cursors. */
  recommendationCount?: number;
  /** Ordered recommendation ID signature; when it changes both cursors reset to 0. */
  recommendationIdSignature?: string;
}) {
  const businessDateKey = input.businessDateKey ?? todayKey();
  const recommendationCount = input.recommendationCount ?? 0;
  const [desktopRecommendationCursor, setDesktopRecommendationCursor] = useState(0);
  const [mobileRecommendationCursor, setMobileRecommendationCursor] = useState(0);
  const previousRecommendationIdSignatureRef = useRef(input.recommendationIdSignature);
  const [selectedDashboardPlanDate, setSelectedDashboardPlanDate] = useState(businessDateKey);
  const [homePlanDetailItemId, setHomePlanDetailItemId] = useState<string | null>(null);
  const [isHomePlanAddDialogOpen, setIsHomePlanAddDialogOpen] = useState(false);
  const [homePlanAddFoodId, setHomePlanAddFoodId] = useState<string | null>(null);
  const [homePlanAddFoodSearch, setHomePlanAddFoodSearch] = useState('');
  const [homePlanAddForm, setHomePlanAddForm] = useState<HomePlanAddFormState>(() =>
    createDefaultPlanAddForm(businessDateKey),
  );
  const [homePlanDetailForm, setHomePlanDetailForm] = useState<FoodPlanDetailFormState>(() =>
    createHomePlanDetailForm(businessDateKey),
  );
  const [isHomePlanDetailEditing, setIsHomePlanDetailEditing] = useState(false);
  const [selectedActionGroupId, setSelectedActionGroupId] = useState<string | null>(null);
  const [completionSummary, setCompletionSummary] = useState<HomeActionCompletionSummary | null>(null);
  const [completedIngredientId, setCompletedIngredientId] = useState<string | null>(null);
  const [completedTargetKey, setCompletedTargetKey] = useState<string | null>(null);
  const [allowContinueSameTarget, setAllowContinueSameTarget] = useState(false);
  const [nextGroupId, setNextGroupId] = useState<string | null>(null);
  const [groupsKeyAtCompletion, setGroupsKeyAtCompletion] = useState<string | null>(null);
  const [initialGroupsKeyAtCompletion, setInitialGroupsKeyAtCompletion] = useState<string | null>(null);
  const [awaitingRefreshAfterCompletion, setAwaitingRefreshAfterCompletion] = useState(false);
  const [actionDialogBusy, setActionDialogBusy] = useState(false);
  const [actionDialogError, setActionDialogError] = useState<string | null>(null);
  const [actionDialogConflict, setActionDialogConflict] = useState<ActionDialogConflictState>('none');

  const eligibleGroups = input.homeEligibleInventoryActionGroups ?? EMPTY_ACTION_GROUPS;
  const groupsKey = useMemo(() => groupsKeyOf(eligibleGroups), [eligibleGroups]);

  useEffect(() => {
    if (businessDateKey >= input.foodPlanWeekRange.start && businessDateKey <= input.foodPlanWeekRange.end) {
      setSelectedDashboardPlanDate(businessDateKey);
      return;
    }
    setSelectedDashboardPlanDate(input.foodPlanWeekRange.start);
  }, [businessDateKey, input.foodPlanWeekRange.end, input.foodPlanWeekRange.start]);

  useEffect(() => {
    if (previousRecommendationIdSignatureRef.current === input.recommendationIdSignature) {
      return;
    }
    previousRecommendationIdSignatureRef.current = input.recommendationIdSignature;
    setDesktopRecommendationCursor(0);
    setMobileRecommendationCursor(0);
  }, [input.recommendationIdSignature]);

  function selectNextAfterCompletion(
    groups: InventoryActionGroup[],
    targetKey: string,
    includeSameTarget: boolean,
  ): InventoryActionGroup | null {
    if (includeSameTarget) {
      const remainingSameTarget = groups.find(
        (group) => group.kind === 'expiry' && getActionGroupTargetKey(group) === targetKey,
      );
      if (remainingSameTarget) {
        return remainingSameTarget;
      }
    }
    return groups.find((group) => getActionGroupTargetKey(group) !== targetKey) ?? null;
  }

  useEffect(() => {
    if (!completedTargetKey || groupsKeyAtCompletion === null) {
      return;
    }
    if (awaitingRefreshAfterCompletion) {
      // Offer next only after query invalidation produces a refreshed projection.
      if (groupsKey === groupsKeyAtCompletion) {
        setNextGroupId(null);
        return;
      }
      setAwaitingRefreshAfterCompletion(false);
      setGroupsKeyAtCompletion(groupsKey);
      setInitialGroupsKeyAtCompletion(groupsKey);
      const next = selectNextAfterCompletion(eligibleGroups, completedTargetKey, allowContinueSameTarget);
      setNextGroupId(next?.id ?? null);
      return;
    }
    // Already computed nextGroupId from refreshedGroups: preserve it when React Query's
    // current groupsKey matches either the refreshed projection or the pre-refetch render.
    // Recompute only if a subsequent projection change arrives.
    if (groupsKey === groupsKeyAtCompletion || groupsKey === initialGroupsKeyAtCompletion) {
      return;
    }
    setGroupsKeyAtCompletion(groupsKey);
    setInitialGroupsKeyAtCompletion(groupsKey);
    const next = selectNextAfterCompletion(eligibleGroups, completedTargetKey, allowContinueSameTarget);
    setNextGroupId(next?.id ?? null);
  }, [
    allowContinueSameTarget,
    awaitingRefreshAfterCompletion,
    completedTargetKey,
    eligibleGroups,
    groupsKey,
    groupsKeyAtCompletion,
    initialGroupsKeyAtCompletion,
  ]);

  function openActionGroup(groupId: string) {
    setSelectedActionGroupId(groupId);
    setActionDialogBusy(false);
    setActionDialogError(null);
    setActionDialogConflict('none');
  }

  function closeActionGroup() {
    setSelectedActionGroupId(null);
    setActionDialogBusy(false);
    setActionDialogError(null);
    setActionDialogConflict('none');
  }

  function completeActionGroup(args: {
    ingredientId: string;
    targetKey?: string;
    allowContinueSameTarget?: boolean;
    summary: HomeActionCompletionSummary;
    /** When provided, compute next immediately from the post-mutation projection. */
    refreshedGroups?: InventoryActionGroup[];
  }) {
    const resolvedTargetKey = args.targetKey ?? `ingredient:${args.ingredientId}`;
    const shouldContinueSameTarget = Boolean(args.allowContinueSameTarget);
    setSelectedActionGroupId(null);
    setActionDialogBusy(false);
    setActionDialogError(null);
    setActionDialogConflict('none');
    setCompletedIngredientId(args.ingredientId || null);
    setCompletedTargetKey(resolvedTargetKey);
    setAllowContinueSameTarget(shouldContinueSameTarget);
    setCompletionSummary(args.summary);
    if (args.refreshedGroups) {
      const refreshedKey = groupsKeyOf(args.refreshedGroups);
      setAwaitingRefreshAfterCompletion(false);
      setGroupsKeyAtCompletion(refreshedKey);
      setInitialGroupsKeyAtCompletion(groupsKey);
      const next = selectNextAfterCompletion(
        args.refreshedGroups,
        resolvedTargetKey,
        shouldContinueSameTarget,
      );
      setNextGroupId(next?.id ?? null);
      return;
    }
    setAwaitingRefreshAfterCompletion(true);
    setGroupsKeyAtCompletion(groupsKey);
    setInitialGroupsKeyAtCompletion(groupsKey);
    // nextGroupId is chosen only after query invalidation produces a refreshed projection.
    setNextGroupId(null);
  }

  /**
   * Opens the next household action after completion.
   * Expiry groups select the inventory dialog; low_stock does not (caller should route to shopping).
   * Returns the next group so App can mirror list primary-action routing.
   */
  function openNextActionGroup(): InventoryActionGroup | null {
    if (!nextGroupId) {
      return null;
    }
    const group = eligibleGroups.find((item) => item.id === nextGroupId) ?? null;
    setCompletionSummary(null);
    setCompletedIngredientId(null);
    setCompletedTargetKey(null);
    setAllowContinueSameTarget(false);
    setAwaitingRefreshAfterCompletion(false);
    setGroupsKeyAtCompletion(null);
    setInitialGroupsKeyAtCompletion(null);
    setNextGroupId(null);
    setActionDialogBusy(false);
    setActionDialogError(null);
    setActionDialogConflict('none');
    if (group?.kind === 'expiry') {
      setSelectedActionGroupId(group.id);
    } else {
      // low_stock (or missing): never leave a non-expiry selection that mounts no dialog.
      setSelectedActionGroupId(null);
    }
    return group;
  }

  function dismissCompletionSummary() {
    setCompletionSummary(null);
    setCompletedIngredientId(null);
    setCompletedTargetKey(null);
    setAllowContinueSameTarget(false);
    setAwaitingRefreshAfterCompletion(false);
    setGroupsKeyAtCompletion(null);
    setInitialGroupsKeyAtCompletion(null);
    setNextGroupId(null);
  }

  function openHomePlanDetail(item: FoodPlanItem) {
    setHomePlanDetailItemId(item.id);
    setHomePlanDetailForm(createHomePlanDetailForm(businessDateKey, item));
    setIsHomePlanDetailEditing(false);
  }

  function closeHomePlanDetail() {
    setHomePlanDetailItemId(null);
    setIsHomePlanDetailEditing(false);
  }

  function resetHomePlanDetailForm(item?: FoodPlanItem | null) {
    if (!item) return;
    setHomePlanDetailForm(createHomePlanDetailForm(businessDateKey, item));
    setIsHomePlanDetailEditing(false);
  }

  function openHomePlanAddDialog(food: Food, fallbackMealType: MealType = 'dinner') {
    setHomePlanAddFoodId(food.id);
    setHomePlanAddFoodSearch(food.name);
    setHomePlanAddForm({
      planDate: businessDateKey,
      mealType: getDefaultHomePlanMealType(food, fallbackMealType),
      note: '',
    });
    setIsHomePlanAddDialogOpen(true);
  }

  function openHomePlanAddEmptyDialog(planDate: string, mealType: MealType) {
    setHomePlanAddFoodId(null);
    setHomePlanAddFoodSearch('');
    setHomePlanAddForm({ planDate: resolveFoodPlanDate(planDate, businessDateKey), mealType, note: '' });
    setIsHomePlanAddDialogOpen(true);
  }

  function selectHomePlanAddFood(food: Food) {
    setHomePlanAddFoodId(food.id);
    setHomePlanAddFoodSearch(food.name);
  }

  function closeHomePlanAddDialog() {
    setIsHomePlanAddDialogOpen(false);
    setHomePlanAddFoodId(null);
    setHomePlanAddFoodSearch('');
    setHomePlanAddForm(createDefaultPlanAddForm(businessDateKey));
  }

  function showNextDesktopRecommendations() {
    setDesktopRecommendationCursor((current) =>
      advanceRecommendationCursor(current, recommendationCount, 3),
    );
  }

  function showNextMobileRecommendation() {
    setMobileRecommendationCursor((current) =>
      advanceRecommendationCursor(current, recommendationCount, 1),
    );
  }

  return {
    desktopRecommendationCursor,
    mobileRecommendationCursor,
    showNextDesktopRecommendations,
    showNextMobileRecommendation,
    selectedDashboardPlanDate,
    setSelectedDashboardPlanDate,
    homePlanDetailItemId,
    setHomePlanDetailItemId,
    isHomePlanAddDialogOpen,
    setIsHomePlanAddDialogOpen,
    homePlanAddFoodId,
    setHomePlanAddFoodId,
    homePlanAddFoodSearch,
    setHomePlanAddFoodSearch,
    homePlanAddForm,
    setHomePlanAddForm,
    homePlanDetailForm,
    setHomePlanDetailForm,
    isHomePlanDetailEditing,
    setIsHomePlanDetailEditing,
    selectedActionGroupId,
    setSelectedActionGroupId,
    completionSummary,
    completedIngredientId,
    completedTargetKey,
    nextGroupId,
    actionDialogBusy,
    actionDialogError,
    actionDialogConflict,
    setActionDialogBusy,
    setActionDialogError,
    setActionDialogConflict,
    openActionGroup,
    closeActionGroup,
    completeActionGroup,
    openNextActionGroup,
    dismissCompletionSummary,
    openHomePlanDetail,
    closeHomePlanDetail,
    resetHomePlanDetailForm,
    openHomePlanAddDialog,
    openHomePlanAddEmptyDialog,
    selectHomePlanAddFood,
    closeHomePlanAddDialog,
  };
}

export type UseHomeDashboardStateResult = ReturnType<typeof useHomeDashboardState>;
