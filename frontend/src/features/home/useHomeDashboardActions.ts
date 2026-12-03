import type { FormEvent } from 'react';
import type {
  CompleteFoodPlanItemPayload,
  CorrectInventoryExpiryDateRequest,
  CorrectStateExpiryDateRequest,
  CreateFoodPlanItemPayload,
  DisposeExpiredInventoryRequest,
  Food,
  FoodPlanItem,
  MealLog,
  SetInventoryStateAbsentRequest,
  SnoozeExpiryAlertsRequest,
  SnoozeStateExpiryAlertRequest,
  UpdateFoodPlanItemPayload,
  VersionedInventoryItemRef,
} from '../../api/types';
import { isApiError } from '../../api/request';
import type { NoticeState } from '../../hooks/useNotice';
import type { FoodPlanDetailFormState } from '../../components/foods/FoodPlanDetailModal';
import {
  getActionGroupTargetId,
  getActionGroupTargetKey,
  getActionGroupTargetName,
  getActionGroupTargetType,
  type InventoryActionGroup,
  type InventoryActionTargetType,
} from '../inventory/inventoryActionModel';
import type { HomeActionCompletionSummary, HomePlanAddFormState } from './useHomeDashboardState';

/**
 * Home long-unconfirmed inventory actions should open reconciliation with scope=suggested.
 * This pure helper keeps the navigation target stable for callers/tests.
 */
export function homeLongUnconfirmedReconciliationTarget(): {
  scope: 'suggested';
} {
  return { scope: 'suggested' };
}


export type HomeMealEnrichmentOpenRequest = {
  mealLogId?: string;
  mealLog?: MealLog;
  planItem?: FoodPlanItem;
};

function messageOf(reason: unknown, fallback: string) {
  if (reason instanceof Error && reason.message.trim()) {
    return reason.message;
  }
  return fallback;
}

export type InventoryActionOutcome =
  | 'dispose'
  | 'retain_expired'
  | 'snooze_upcoming'
  | 'correct_date';

function successMessageFor(outcome: InventoryActionOutcome, presenceOnly = false): string {
  switch (outcome) {
    case 'dispose':
      return presenceOnly ? '已确认没有库存' : '过期库存已处理';
    case 'retain_expired':
      return '已暂时保留，到提醒日会再出现';
    case 'snooze_upcoming':
      return '临期提醒已延后';
    case 'correct_date':
      return '到期日已更正';
  }
}

function buildSuccessSummary(
  targetType: InventoryActionTargetType,
  targetName: string,
  targetId: string,
  refreshedGroups: InventoryActionGroup[],
  outcome: InventoryActionOutcome,
  presenceOnly = false,
): { summary: HomeActionCompletionSummary; hasRemainingSameTargetExpiry: boolean } {
  const remainingExpiry = refreshedGroups.find(
    (group) =>
      group.kind === 'expiry' &&
      getActionGroupTargetType(group) === targetType &&
      getActionGroupTargetId(group) === targetId,
  );
  if (remainingExpiry && remainingExpiry.kind === 'expiry' && remainingExpiry.batches.length > 0) {
    const remainingDetail =
      outcome === 'dispose' && remainingExpiry.expiredBatchCount > 0
        ? `已处理所选批次，${targetName}仍有 ${remainingExpiry.expiredBatchCount} 批已过期。`
        : `已处理所选批次，${targetName}仍有 ${remainingExpiry.totalBatchCount} 批需要处理。`;
    return {
      hasRemainingSameTargetExpiry: true,
      summary: {
        title: `已处理部分${targetName}`,
        message: remainingDetail,
      },
    };
  }
  const lowStock = refreshedGroups.find(
    (group) =>
      group.kind === 'low_stock' &&
      getActionGroupTargetType(group) === targetType &&
      getActionGroupTargetId(group) === targetId,
  );
  return {
    hasRemainingSameTargetExpiry: false,
    summary: {
      title: `已处理${targetName}`,
      message: successMessageFor(outcome, presenceOnly),
      ...(lowStock
        ? {
            secondaryActionLabel: `${targetName}库存已不足，加入采购清单`,
            ...(targetType === 'food'
              ? { secondaryActionFoodId: targetId }
              : { secondaryActionIngredientId: targetId }),
          }
        : {}),
    },
  };
}

export function useHomeDashboardActions(input: {
  showNotice: (notice: NoticeState) => void;
  selectedActionGroup: InventoryActionGroup | null;
  homePlanDetailItem: FoodPlanItem | null;
  homePlanDetailForm: FoodPlanDetailFormState;
  homePlanAddFood: Food | null;
  homePlanAddForm: HomePlanAddFormState;
  disposeExpiredInventory: (payload: DisposeExpiredInventoryRequest) => Promise<unknown>;
  snoozeInventoryExpiryAlerts: (payload: SnoozeExpiryAlertsRequest) => Promise<unknown>;
  correctInventoryExpiryDate: (
    inventoryItemId: string,
    payload: CorrectInventoryExpiryDateRequest,
  ) => Promise<unknown>;
  snoozeStateExpiryAlert: (
    ingredientId: string,
    payload: SnoozeStateExpiryAlertRequest,
  ) => Promise<unknown>;
  correctStateExpiryDate: (
    ingredientId: string,
    payload: CorrectStateExpiryDateRequest,
  ) => Promise<unknown>;
  setInventoryStateAbsent: (
    ingredientId: string,
    payload: SetInventoryStateAbsentRequest,
  ) => Promise<unknown>;
  refreshInventoryActions: () => Promise<InventoryActionGroup[]>;
  completeActionGroup: (args: {
    ingredientId: string;
    targetKey?: string;
    allowContinueSameTarget?: boolean;
    summary: HomeActionCompletionSummary;
    refreshedGroups?: InventoryActionGroup[];
  }) => void;
  closeActionGroup: () => void;
  setActionDialogBusy: (busy: boolean) => void;
  setActionDialogError: (message: string | null) => void;
  setActionDialogConflict: (state: 'none' | 'review_again') => void;
  updateFoodPlanItem: (itemId: string, payload: UpdateFoodPlanItemPayload) => Promise<unknown>;
  deleteFoodPlanItem: (itemId: string, expectedRowVersion: number) => Promise<unknown>;
  createFoodPlanItem: (payload: CreateFoodPlanItemPayload) => Promise<unknown>;
  /** Non-Recipe plan completion owner (Task 14). Never publishes ordinary record undo. */
  completeFoodPlanItem: (itemId: string, payload: CompleteFoodPlanItemPayload) => Promise<MealLog>;
  closeHomePlanDetail: () => void;
  closeHomePlanAddDialog: () => void;
  setIsHomePlanDetailEditing: (isEditing: boolean) => void;
  startPlanRecipe: (input: {
    foodId: string;
    recipeId: string;
    foodPlanItemId: string;
    planDate: string;
    mealType: FoodPlanItem['meal_type'];
    servings?: number;
    planItemRowVersion: number;
  }) => void;
  openMealLogEnrichment: (request: HomeMealEnrichmentOpenRequest) => void;
  /**
   * Optional spy for tests / App wiring. Plan completion MUST NOT call this.
   * Ordinary record flows publish via App-level useMealRecordResultState instead.
   */
  publishRecordResult?: (response: unknown) => void;
}) {
  async function startHomePlanDetailCook(
    item: FoodPlanItem,
    target?: {
      target_meal_log_id?: string | null;
      expected_meal_log_row_version?: number | null;
    },
    action: 'default' | 'record' = 'default',
  ) {
    if (item.recipe_id && action === 'default') {
      input.closeHomePlanDetail();
      input.startPlanRecipe({
        foodId: item.food_id,
        recipeId: item.recipe_id,
        foodPlanItemId: item.id,
        planDate: item.plan_date,
        mealType: item.meal_type,
        servings: 1,
        planItemRowVersion: item.row_version,
      });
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
      const createdMeal = await input.completeFoodPlanItem(item.id, payload);
      input.closeHomePlanDetail();
      // Plan complete may open enrichment / view, but never ordinary record undo.
      input.openMealLogEnrichment({ mealLog: createdMeal, planItem: item });
    } catch (reason) {
      input.showNotice({
        tone: 'danger',
        title: '完成餐食计划失败',
        message: messageOf(reason, '完成餐食计划失败'),
      });
    }
  }

  async function handleInventoryActionConflict(args: {
    targetKey: string;
    targetName: string;
  }) {
    let refreshed: InventoryActionGroup[];
    try {
      refreshed = await input.refreshInventoryActions();
    } catch (reason) {
      // Conflict is real; recovery refresh failed — keep dialog open with actionable guidance.
      input.setActionDialogConflict('review_again');
      input.setActionDialogError('家人可能刚改动了库存，但页面暂时无法更新，请稍后重试。');
      return;
    }
    const surviving = refreshed.find(
      (group) => group.kind === 'expiry' && getActionGroupTargetKey(group) === args.targetKey,
    );
    if (surviving) {
      // Surviving group: keep dialog open, clear selection/confirmation via conflictState, require review.
      input.setActionDialogConflict('review_again');
      input.setActionDialogError('家人刚刚改动了库存，请重新选择后再提交。');
      return;
    }
    const remainingLowStock = refreshed.find(
      (group) => group.kind === 'low_stock' && getActionGroupTargetKey(group) === args.targetKey,
    );
    input.setActionDialogConflict('none');
    input.setActionDialogError(null);
    input.closeActionGroup();
    input.showNotice({
      tone: 'success',
      title: '库存已由家人处理',
      message: remainingLowStock
        ? `${args.targetName}的过期批次已由家人处理，当前库存偏低仍需补货。`
        : `${args.targetName} 已不在今天要处理列表中。`,
    });
  }

  async function runInventoryMutation(args: {
    targetType: InventoryActionTargetType;
    targetId: string;
    targetKey: string;
    targetName: string;
    mutate: () => Promise<unknown>;
    failureTitle: string;
    outcome: InventoryActionOutcome;
    presenceOnly?: boolean;
  }) {
    input.setActionDialogBusy(true);
    input.setActionDialogError(null);
    let writeSucceeded = false;
    try {
      await args.mutate();
      writeSucceeded = true;
    } catch (reason) {
      if (isApiError(reason) && reason.status === 409) {
        await handleInventoryActionConflict({
          targetKey: args.targetKey,
          targetName: args.targetName,
        });
        return;
      }
      // Network/business errors preserve current dialog inputs.
      input.setActionDialogError(messageOf(reason, args.failureTitle));
      return;
    } finally {
      if (!writeSucceeded) {
        input.setActionDialogBusy(false);
      }
    }

    // Write succeeded — never report as write failure if only the projection refresh fails.
    try {
      const refreshed = await input.refreshInventoryActions();
      input.setActionDialogConflict('none');
      const { summary, hasRemainingSameTargetExpiry } = buildSuccessSummary(
        args.targetType,
        args.targetName,
        args.targetId,
        refreshed,
        args.outcome,
        Boolean(args.presenceOnly),
      );
      input.completeActionGroup({
        ingredientId: args.targetType === 'ingredient' ? args.targetId : '',
        ...(args.targetType === 'food' ? { targetKey: args.targetKey } : {}),
        ...(hasRemainingSameTargetExpiry ? { allowContinueSameTarget: true } : {}),
        summary,
        refreshedGroups: refreshed,
      });
    } catch (reason) {
      input.setActionDialogConflict('none');
      input.setActionDialogError(null);
      input.closeActionGroup();
      input.showNotice({
        tone: 'warning',
        title: '处理已完成',
        message: messageOf(reason, '首页暂时没有更新，请下拉刷新后再试。'),
      });
    } finally {
      input.setActionDialogBusy(false);
    }
  }

  async function disposeSelectedInventoryBatches(items: VersionedInventoryItemRef[]) {
    const group = input.selectedActionGroup;
    if (!group || group.kind !== 'expiry') {
      input.showNotice({
        tone: 'warning',
        title: '食材不可用',
        message: '这份食材暂时不可用，请稍后再试。',
      });
      return;
    }
    if (items.length === 0) {
      const presenceOnly = group.targetKind === 'ingredient_inventory_state';
      input.setActionDialogError(presenceOnly ? '请先确认这份食材是否有库存。' : '请先选择要丢弃的过期库存。');
      return;
    }

    const presenceOnly = group.targetKind === 'ingredient_inventory_state';
    const targetType = getActionGroupTargetType(group);
    const targetId = getActionGroupTargetId(group);
    const targetName = getActionGroupTargetName(group);
    const targetKey = getActionGroupTargetKey(group);
    await runInventoryMutation({
      targetType,
      targetId,
      targetKey,
      targetName,
      failureTitle: presenceOnly ? '更新库存状态失败' : '处理过期库存失败',
      outcome: 'dispose',
      presenceOnly,
      mutate: () => {
        if (presenceOnly) {
          const target = group.batches[0]?.target;
          if (!target || target.targetKind !== 'ingredient_inventory_state') {
            throw new Error('库存状态不可用');
          }
          return input.setInventoryStateAbsent(group.ingredientId, {
            state_id: target.stateId,
            expected_row_version: target.expectedRowVersion,
          });
        }
        if (targetType === 'food') {
          if (!targetId) {
            throw new Error('成品食物不可用');
          }
          return input.disposeExpiredInventory({
            food_id: targetId,
            items,
          });
        }
        return input.disposeExpiredInventory({
          ingredient_id: group.ingredientId,
          items,
        });
      },
    });
  }

  async function snoozeSelectedInventoryAlerts(args: {
    action: SnoozeExpiryAlertsRequest['action'];
    items: VersionedInventoryItemRef[];
    snoozedUntil: string;
  }) {
    const group = input.selectedActionGroup;
    if (!group || group.kind !== 'expiry') {
      input.showNotice({
        tone: 'warning',
        title: '食材不可用',
        message: '这份食材暂时不可用，请稍后再试。',
      });
      return;
    }
    if (args.items.length === 0) {
      input.setActionDialogError(
        args.action === 'retain_expired' ? '请先选择要暂时保留的过期库存。' : '请先选择要稍后提醒的库存。',
      );
      return;
    }

    const presenceOnly = group.targetKind === 'ingredient_inventory_state';
    const targetType = getActionGroupTargetType(group);
    const targetId = getActionGroupTargetId(group);
    const targetName = getActionGroupTargetName(group);
    const targetKey = getActionGroupTargetKey(group);
    await runInventoryMutation({
      targetType,
      targetId,
      targetKey,
      targetName,
      failureTitle: args.action === 'retain_expired' ? '暂时保留失败' : '稍后提醒失败',
      outcome: args.action,
      presenceOnly,
      mutate: () => {
        if (presenceOnly) {
          const target = group.batches[0]?.target;
          if (!target || target.targetKind !== 'ingredient_inventory_state') {
            throw new Error('库存状态不可用');
          }
          return input.snoozeStateExpiryAlert(group.ingredientId, {
            action: args.action,
            state_id: target.stateId,
            expected_row_version: target.expectedRowVersion,
            snoozed_until: args.snoozedUntil,
          });
        }
        if (targetType === 'food') {
          if (!targetId) {
            throw new Error('成品食物不可用');
          }
          return input.snoozeInventoryExpiryAlerts({
            action: args.action,
            food_id: targetId,
            items: args.items,
            snoozed_until: args.snoozedUntil,
          });
        }
        return input.snoozeInventoryExpiryAlerts({
          action: args.action,
          ingredient_id: group.ingredientId,
          items: args.items,
          snoozed_until: args.snoozedUntil,
        });
      },
    });
  }

  async function correctSelectedInventoryExpiryDate(args: {
    inventoryItemId: string;
    expectedRowVersion: number;
    expiryDate: string;
  }) {
    const group = input.selectedActionGroup;
    if (!group || group.kind !== 'expiry') {
      input.showNotice({
        tone: 'warning',
        title: '食材不可用',
        message: '这份食材暂时不可用，请稍后再试。',
      });
      return;
    }

    const presenceOnly = group.targetKind === 'ingredient_inventory_state';
    const targetType = getActionGroupTargetType(group);
    const targetId = getActionGroupTargetId(group);
    const targetName = getActionGroupTargetName(group);
    const targetKey = getActionGroupTargetKey(group);
    await runInventoryMutation({
      targetType,
      targetId,
      targetKey,
      targetName,
      failureTitle: '更正到期日失败',
      outcome: 'correct_date',
      presenceOnly,
      mutate: () => {
        if (presenceOnly) {
          const batch = group.batches.find((item) => item.inventoryItemId === args.inventoryItemId) ?? group.batches[0];
          const target = batch?.target;
          if (!target || target.targetKind !== 'ingredient_inventory_state') {
            throw new Error('库存状态不可用');
          }
          return input.correctStateExpiryDate(group.ingredientId, {
            state_id: target.stateId,
            expected_row_version: target.expectedRowVersion,
            expiry_date: args.expiryDate,
          });
        }
        return input.correctInventoryExpiryDate(args.inventoryItemId, {
          expiry_date: args.expiryDate,
          expected_row_version: args.expectedRowVersion,
        });
      },
    });
  }

  async function submitHomePlanDetail(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!input.homePlanDetailItem) {
      return;
    }
    try {
      await input.updateFoodPlanItem(input.homePlanDetailItem.id, {
        plan_date: input.homePlanDetailForm.planDate,
        meal_type: input.homePlanDetailForm.mealType,
        note: input.homePlanDetailForm.note.trim(),
        expected_row_version: input.homePlanDetailForm.baseRowVersion,
      });
      input.setIsHomePlanDetailEditing(false);
    } catch (reason) {
      input.showNotice({ tone: 'danger', title: '更新餐食计划失败', message: messageOf(reason, '更新餐食计划失败') });
    }
  }

  async function deleteHomePlanDetail(item: FoodPlanItem) {
    try {
      await input.deleteFoodPlanItem(item.id, item.row_version);
      input.closeHomePlanDetail();
    } catch (reason) {
      input.showNotice({ tone: 'danger', title: '删除餐食计划失败', message: messageOf(reason, '删除餐食计划失败') });
    }
  }

  async function submitHomePlanAdd(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!input.homePlanAddFood) {
      input.showNotice({ tone: 'warning', title: '还不能加入餐食计划', message: '请选择要加入餐食计划的食物。' });
      return;
    }
    try {
      await input.createFoodPlanItem({
        food_id: input.homePlanAddFood.id,
        plan_date: input.homePlanAddForm.planDate,
        meal_type: input.homePlanAddForm.mealType,
        note: input.homePlanAddForm.note.trim(),
      });
      input.closeHomePlanAddDialog();
    } catch (reason) {
      input.showNotice({ tone: 'danger', title: '加入餐食计划失败', message: messageOf(reason, '加入餐食计划失败') });
    }
  }

  return {
    startHomePlanDetailCook,
    disposeSelectedInventoryBatches,
    snoozeSelectedInventoryAlerts,
    correctSelectedInventoryExpiryDate,
    submitHomePlanDetail,
    deleteHomePlanDetail,
    submitHomePlanAdd,
  };
}
