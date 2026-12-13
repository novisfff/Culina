import type { Dispatch, FormEvent, MutableRefObject, SetStateAction } from 'react';
import type { QueryClient } from '@tanstack/react-query';
import { invalidateAfterInventoryOperation, invalidateAfterShoppingChanged } from '../../api/cacheInvalidation';
import type {
  ConsumeInventoryResponse,
  CorrectInventoryExpiryDateRequest,
  CorrectStateExpiryDateRequest,
  DisposeExpiredInventoryRequest,
  DisposeExpiredInventoryResponse,
  Food,
  Ingredient,
  IngredientInventoryState,
  InventoryItem,
  SetInventoryStateAbsentRequest,
  ShoppingListItem,
  SnoozeExpiryAlertsRequest,
  SnoozeExpiryAlertsResponse,
  SnoozeStateExpiryAlertRequest,
  UpsertIngredientInventoryStateRequest,
  VersionedInventoryItemRef,
} from '../../api/types';
import { isApiError } from '../../api/request';
import type { NoticeTone } from '../../hooks/useNotice';
import {
  getActionGroupTargetId,
  getActionGroupTargetName,
  getActionGroupTargetType,
  type ExpiryInventoryActionGroup,
  type LowStockInventoryActionGroup,
} from '../../features/inventory/inventoryActionModel';
import type { IngredientInventoryActionRefreshResult } from './useIngredientInventoryRefresh';
import type { IngredientSummaryViewModel } from './workspaceModel';
import {
  buildConsumeUnitOptions,
  buildInventoryForm,
  buildShoppingForm,
  formatNumericString,
  parsePositiveNumber,
  type ConsumeDialogFormState,
  type InventoryDrawerFormState,
  type ShoppingDialogFormState,
} from './ingredientWorkspaceForms';
import type { InventoryActionConflictState } from './IngredientWorkspaceOverlayTypes';
import { tracksIngredientQuantity } from '../../lib/ingredientTracking';
import { resolveShoppingFormSubmission } from './shoppingFormSubmission';

type UseIngredientActionStateArgs = {
  queryClient?: QueryClient;
  ingredientOptions: Ingredient[];
  foodOptions: Food[];
  summaries: IngredientSummaryViewModel[];
  inventoryForm: InventoryDrawerFormState;
  setInventoryForm: Dispatch<SetStateAction<InventoryDrawerFormState>>;
  setInventoryAdvancedOpen: Dispatch<SetStateAction<boolean>>;
  consumeForm: ConsumeDialogFormState;
  shoppingForm: ShoppingDialogFormState;
  setShoppingForm: Dispatch<SetStateAction<ShoppingDialogFormState>>;
  editingShoppingItemId: string | null;
  editingShoppingItemRowVersion: number | null;
  inventoryActionIngredientId: string | null;
  inventoryActionGroup: ExpiryInventoryActionGroup | null;
  selectedInventoryIngredient: Ingredient | null;
  setSelectedIngredientId: Dispatch<SetStateAction<string | null>>;
  closeOverlay: () => void;
  setInventoryActionBusy: (busy: boolean) => void;
  setInventoryActionError: (message: string | null) => void;
  setInventoryActionConflict: (state: InventoryActionConflictState) => void;
  setOverlayFormError?: (message: string | null) => void;
  createInventory: (payload: {
    ingredient_id: string;
    quantity?: number | null;
    unit?: string | null;
    status: InventoryItem['status'];
    purchase_date: string;
    expiry_date?: string;
    storage_location: string;
    notes: string;
    low_stock_threshold?: number;
  }) => Promise<InventoryItem>;
  /** Presence-only ordinary restock (State PUT). Not used for track_quantity. */
  upsertInventoryState: (
    ingredientId: string,
    payload: UpsertIngredientInventoryStateRequest,
  ) => Promise<IngredientInventoryState>;
  snoozeStateExpiryAlert?: (
    ingredientId: string,
    payload: SnoozeStateExpiryAlertRequest,
  ) => Promise<unknown>;
  correctStateExpiryDate?: (
    ingredientId: string,
    payload: CorrectStateExpiryDateRequest,
  ) => Promise<unknown>;
  setInventoryStateAbsent?: (
    ingredientId: string,
    payload: SetInventoryStateAbsentRequest,
  ) => Promise<unknown>;
  consumeInventory: (payload: {
    ingredient_id: string;
    quantity?: number | null;
    unit?: string | null;
  }) => Promise<ConsumeInventoryResponse>;
  disposeInventory?: (payload: {
    inventory_item_id: string;
    expected_row_version: number;
    quantity?: number;
    unit?: string;
    reason: string;
  }) => Promise<unknown>;
  disposeExpiredInventory: (payload: DisposeExpiredInventoryRequest) => Promise<DisposeExpiredInventoryResponse | unknown>;
  snoozeInventoryExpiryAlerts: (payload: SnoozeExpiryAlertsRequest) => Promise<SnoozeExpiryAlertsResponse | unknown>;
  correctInventoryExpiryDate: (
    inventoryItemId: string,
    payload: CorrectInventoryExpiryDateRequest,
  ) => Promise<unknown>;
  refreshInventoryActionGroup: (
    ingredientId: string,
  ) => Promise<ExpiryInventoryActionGroup | IngredientInventoryActionRefreshResult | null>;
  createShoppingItem: (payload: {
    title: string;
    quantity?: number | null;
    unit?: string | null;
    ingredient_id?: string | null;
    food_id?: string | null;
    quantity_mode?: ShoppingListItem['quantity_mode'];
    display_label?: string | null;
    reason: string;
  }) => Promise<ShoppingListItem>;
  updateShoppingItem: (payload: {
    itemId: string;
    payload: {
      expected_row_version: number;
      title?: string;
      quantity?: number | null;
      unit?: string | null;
      ingredient_id?: string | null;
      food_id?: string | null;
      quantity_mode?: ShoppingListItem['quantity_mode'];
      display_label?: string | null;
      reason?: string;
      done?: boolean;
    };
  }) => Promise<ShoppingListItem>;
  deleteShoppingItem?: (itemId: string, expectedRowVersion: number) => Promise<unknown>;
  showNotice: (notice: { tone: NoticeTone; title: string; message: string }) => void;
  resolveErrorMessage: (reason: unknown, fallback: string) => string;
  isSubmittingShopping?: boolean;
  isCreatingInventory?: boolean;
  isConsumingInventory?: boolean;
  inFlightSubmissionsRef?: MutableRefObject<{ shopping: boolean; inventory: boolean; consume: boolean }>;
};

function messageOf(reason: unknown, fallback: string) {
  if (reason instanceof Error && reason.message.trim()) {
    return reason.message;
  }
  return fallback;
}

export function useIngredientActionState(args: UseIngredientActionStateArgs) {
  const queryClient = args.queryClient;
  const localLocks = { shopping: false, inventory: false, consume: false };
  const getLocks = () => args.inFlightSubmissionsRef?.current ?? localLocks;

  async function submitShopping(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const locks = getLocks();
    if (args.isSubmittingShopping || locks.shopping) {
      return;
    }
    args.setOverlayFormError?.(null);
    const resolution = resolveShoppingFormSubmission({
      form: args.shoppingForm,
      ingredients: args.ingredientOptions,
      foods: args.foodOptions,
    });
    if (!resolution.ok) {
      args.setOverlayFormError?.(resolution.message);
      args.showNotice({
        tone: 'warning',
        title: resolution.title,
        message: resolution.message,
      });
      return;
    }
    locks.shopping = true;
    try {
      const payload = resolution.payload satisfies Parameters<typeof args.createShoppingItem>[0];
      if (args.editingShoppingItemId) {
        if (args.editingShoppingItemRowVersion === null) {
          const message = '请刷新采购清单后再编辑。';
          args.setOverlayFormError?.(message);
          args.showNotice({ tone: 'warning', title: '采购清单已更新', message });
          return;
        }
        await args.updateShoppingItem({
          itemId: args.editingShoppingItemId,
          payload: {
            ...payload,
            expected_row_version: args.editingShoppingItemRowVersion,
          },
        });
      } else {
        await args.createShoppingItem(payload);
      }
      args.setOverlayFormError?.(null);
      args.setShoppingForm(buildShoppingForm());
      args.closeOverlay();
    } catch (reason) {
      const message = args.resolveErrorMessage(
        reason,
        args.editingShoppingItemId ? '修改待买内容失败' : '加入采购清单失败',
      );
      args.setOverlayFormError?.(message);
      args.showNotice({
        tone: 'danger',
        title: args.editingShoppingItemId ? '修改待买内容失败' : '加入采购清单失败',
        message,
      });
    } finally {
      locks.shopping = false;
    }
  }

  async function submitInventory(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const locks = getLocks();
    if (args.isCreatingInventory || locks.inventory) {
      return;
    }
    args.setOverlayFormError?.(null);
    if (!args.inventoryForm.ingredientId) {
      const message = '先选择这次补充的食材，再保存库存。';
      args.setOverlayFormError?.(message);
      args.showNotice({ tone: 'warning', title: '暂时无法加入库存', message });
      return;
    }
    const tracksQuantity = tracksIngredientQuantity(args.selectedInventoryIngredient);
    const quantity = tracksQuantity ? parsePositiveNumber(args.inventoryForm.quantity) : null;
    if (tracksQuantity && quantity === null) {
      const message = '数量必须大于 0，才能保存这份库存。';
      args.setOverlayFormError?.(message);
      args.showNotice({ tone: 'warning', title: '库存数量无效', message });
      return;
    }
    if (!args.inventoryForm.purchaseDate) {
      const message = '请确认这份库存的购买日期。';
      args.setOverlayFormError?.(message);
      args.showNotice({ tone: 'warning', title: '缺少购买日期', message });
      return;
    }
    if (!args.inventoryForm.storageLocation.trim()) {
      const message = '请确认这份库存放在哪里，后面的提醒才会更准确。';
      args.setOverlayFormError?.(message);
      args.showNotice({ tone: 'warning', title: '缺少存放位置', message });
      return;
    }
    if (args.inventoryForm.expiryInputMode === 'days' && parsePositiveNumber(args.inventoryForm.expiryDays) === null) {
      const message = '请填写这份库存预计几天后到期，系统才能自动计算到期日。';
      args.setOverlayFormError?.(message);
      args.showNotice({ tone: 'warning', title: '缺少保质期信息', message });
      return;
    }
    if (args.inventoryForm.expiryInputMode === 'manual_date' && !args.inventoryForm.expiryDate) {
      const message = '请填写包装上的到期日，系统才能继续帮你监控临期。';
      args.setOverlayFormError?.(message);
      args.showNotice({ tone: 'warning', title: '缺少到期日', message });
      return;
    }
    locks.inventory = true;
    try {
      // Ordinary manual restock only. Shopping-origin writes must use shared shopping intake.
      // Presence ingredients use State PUT; exact ingredients keep InventoryItem POST.
      if (!tracksQuantity) {
        const existingState =
          args.summaries.find((item) => item.ingredient.id === args.inventoryForm.ingredientId)?.inventoryState ?? null;
        await args.upsertInventoryState(args.inventoryForm.ingredientId, {
          expected_ingredient_row_version: args.selectedInventoryIngredient?.row_version ?? 1,
          state_id: existingState?.id ?? null,
          expected_state_row_version: existingState?.row_version ?? null,
          // Manual restock confirms household still has the item; match shopping-intake default.
          availability_level: 'sufficient',
          inventory_status: args.inventoryForm.status,
          purchase_date: args.inventoryForm.purchaseDate,
          expiry_date: args.inventoryForm.expiryDate || null,
          storage_location: args.inventoryForm.storageLocation.trim(),
          notes: args.inventoryForm.notes.trim(),
        });
      } else {
        await args.createInventory({
          ingredient_id: args.inventoryForm.ingredientId,
          quantity,
          unit:
            args.inventoryForm.unit.trim() || args.selectedInventoryIngredient?.default_unit || '个',
          status: args.inventoryForm.status,
          purchase_date: args.inventoryForm.purchaseDate,
          expiry_date: args.inventoryForm.expiryDate || undefined,
          storage_location: args.inventoryForm.storageLocation.trim(),
          notes: args.inventoryForm.notes.trim(),
        });
      }
      args.setOverlayFormError?.(null);
      args.setSelectedIngredientId(args.inventoryForm.ingredientId);
      args.setInventoryForm(buildInventoryForm(args.ingredientOptions, args.inventoryForm.ingredientId));
      args.setInventoryAdvancedOpen(false);
      args.closeOverlay();
    } catch (reason) {
      const message = args.resolveErrorMessage(reason, '保存库存失败');
      args.setOverlayFormError?.(message);
      args.showNotice({ tone: 'danger', title: '保存库存失败', message });
    } finally {
      locks.inventory = false;
    }
  }

  async function submitConsume(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const locks = getLocks();
    if (args.isConsumingInventory || locks.consume) {
      return;
    }
    args.setOverlayFormError?.(null);
    if (!args.consumeForm.ingredientId) {
      const message = '先确认要记录哪种食材。';
      args.setOverlayFormError?.(message);
      args.showNotice({ tone: 'warning', title: '还不能记录用量', message });
      return;
    }

    const selectedSummary = args.summaries.find((item) => item.ingredient.id === args.consumeForm.ingredientId) ?? null;
    if (!selectedSummary) {
      const message = '这份食材暂时不可用，请稍后再试。';
      args.setOverlayFormError?.(message);
      args.showNotice({ tone: 'warning', title: '食材不可用', message });
      return;
    }
    if (!tracksIngredientQuantity(selectedSummary.ingredient)) {
      const message = '这类食材只记录家里有没有，做菜时不会按数量扣减。';
      args.setOverlayFormError?.(message);
      args.showNotice({ tone: 'warning', title: '无需记录数量', message });
      return;
    }

    const unitOptions = buildConsumeUnitOptions(
      selectedSummary.ingredient,
      selectedSummary.availableInventoryItems,
      selectedSummary.ingredient.default_unit
    );
    const selectedUnitOption = unitOptions.find((item) => item.unit === args.consumeForm.unit) ?? unitOptions[0] ?? null;
    if (!selectedUnitOption) {
      const message = '这份食材当前没有可记录用量的库存。';
      args.setOverlayFormError?.(message);
      args.showNotice({ tone: 'warning', title: '没有可用库存', message });
      return;
    }

    const quantity = parsePositiveNumber(args.consumeForm.quantity);
    if (quantity === null) {
      const message = '请确认这次实际用了多少。';
      args.setOverlayFormError?.(message);
      args.showNotice({ tone: 'warning', title: '用量无效', message });
      return;
    }

    if (quantity - selectedUnitOption.available > 0.0001) {
      const message = `当前最多还能记录 ${formatNumericString(selectedUnitOption.available)} ${selectedUnitOption.unit}。`;
      args.setOverlayFormError?.(message);
      args.showNotice({
        tone: 'warning',
        title: '超过可用库存',
        message,
      });
      return;
    }

    locks.consume = true;
    try {
      await args.consumeInventory({
        ingredient_id: args.consumeForm.ingredientId,
        quantity,
        unit: selectedUnitOption.unit,
      });
      args.setOverlayFormError?.(null);
      args.setSelectedIngredientId(args.consumeForm.ingredientId);
      args.closeOverlay();
    } catch (reason) {
      const message = args.resolveErrorMessage(reason, '记录用量失败');
      args.setOverlayFormError?.(message);
      args.showNotice({ tone: 'danger', title: '记录用量失败', message });
    } finally {
      locks.consume = false;
    }
  }

  function normalizeRefreshOutcome(
    result: ExpiryInventoryActionGroup | IngredientInventoryActionRefreshResult | null,
  ): {
    expiryGroup: ExpiryInventoryActionGroup | null;
    lowStockGroup: LowStockInventoryActionGroup | null;
  } {
    if (!result) {
      return { expiryGroup: null, lowStockGroup: null };
    }
    if ('expiryGroup' in result) {
      return {
        expiryGroup: result.expiryGroup,
        lowStockGroup: result.lowStockGroup,
      };
    }
    return { expiryGroup: result, lowStockGroup: null };
  }

  async function handleInventoryActionConflict(argsLocal: {
    refreshKey: string;
    targetName: string;
  }) {
    let outcome: {
      expiryGroup: ExpiryInventoryActionGroup | null;
      lowStockGroup: LowStockInventoryActionGroup | null;
    };
    try {
      outcome = normalizeRefreshOutcome(
        await args.refreshInventoryActionGroup(argsLocal.refreshKey),
      );
    } catch (reason) {
      args.setInventoryActionConflict('review_again');
      args.setInventoryActionError('家人可能刚改动了库存，但页面暂时无法更新，请稍后重试。');
      return;
    }
    if (outcome.expiryGroup) {
      args.setInventoryActionConflict('review_again');
      args.setInventoryActionError('家人刚刚改动了库存，请重新选择后再提交。');
      return;
    }
    args.setInventoryActionConflict('none');
    args.setInventoryActionError(null);
    args.closeOverlay();
    args.showNotice({
      tone: 'success',
      title: '库存已由家人处理',
      message: outcome.lowStockGroup
        ? `${argsLocal.targetName}的过期批次已由家人处理，当前库存偏低仍需补货。`
        : `${argsLocal.targetName} 已不在今天的提醒列表中。`,
    });
  }

  async function runInventoryMutation(mutationArgs: {
    refreshKey: string;
    ingredientId: string;
    isFood: boolean;
    targetName: string;
    mutate: () => Promise<unknown>;
    failureTitle: string;
  }) {
    args.setInventoryActionBusy(true);
    args.setInventoryActionError(null);
    let writeSucceeded = false;
    try {
      await mutationArgs.mutate();
      writeSucceeded = true;
    } catch (reason) {
      if (isApiError(reason) && reason.status === 409) {
        await handleInventoryActionConflict({
          refreshKey: mutationArgs.refreshKey,
          targetName: mutationArgs.targetName,
        });
        return;
      }
      args.setInventoryActionError(messageOf(reason, mutationArgs.failureTitle));
      return;
    } finally {
      if (!writeSucceeded) {
        args.setInventoryActionBusy(false);
      }
    }

    try {
      const outcome = normalizeRefreshOutcome(
        await args.refreshInventoryActionGroup(mutationArgs.refreshKey),
      );
      const remaining = outcome.expiryGroup;
      args.setInventoryActionConflict('none');
      if (!mutationArgs.isFood && mutationArgs.ingredientId) {
        args.setSelectedIngredientId(mutationArgs.ingredientId);
      }
      if (remaining && remaining.batches.length > 0) {
        // Partial success: keep dialog open so the user can continue remaining batches.
        args.setInventoryActionError(null);
        args.showNotice({
          tone: 'success',
          title: `已处理 ${mutationArgs.targetName}`,
          message: '还剩部分库存，请继续选择要处理的内容。',
        });
        return;
      }
      args.closeOverlay();
    } catch (reason) {
      args.setInventoryActionConflict('none');
      args.setInventoryActionError(null);
      if (!mutationArgs.isFood && mutationArgs.ingredientId) {
        args.setSelectedIngredientId(mutationArgs.ingredientId);
      }
      args.closeOverlay();
      args.showNotice({
        tone: 'warning',
        title: '操作已完成',
        message: messageOf(reason, '页面暂时没有更新，请刷新后查看最新库存。'),
      });
    } finally {
      args.setInventoryActionBusy(false);
    }
  }

  async function disposeSelectedInventoryBatches(items: VersionedInventoryItemRef[]) {
    const group = args.inventoryActionGroup;
    if (!group || group.kind !== 'expiry') {
      args.showNotice({
        tone: 'warning',
        title: '食材不可用',
        message: '这份食材暂时不可用，请稍后再试。',
      });
      return;
    }
    const presenceOnly = group.targetKind === 'ingredient_inventory_state';
    if (items.length === 0) {
      args.setInventoryActionError(presenceOnly ? '请先确认这份食材是否有库存。' : '请先选择要丢弃的过期库存。');
      return;
    }

    const isFood = getActionGroupTargetType(group) === 'food';
    const targetId = getActionGroupTargetId(group);
    const targetName = getActionGroupTargetName(group);
    await runInventoryMutation({
      refreshKey: isFood ? group.id : group.ingredientId,
      ingredientId: group.ingredientId,
      isFood,
      targetName,
      failureTitle: presenceOnly ? '更新库存状态失败' : '处理过期库存失败',
      mutate: () => {
        if (presenceOnly) {
          const target = group.batches[0]?.target;
          if (!target || target.targetKind !== 'ingredient_inventory_state' || !args.setInventoryStateAbsent) {
            throw new Error('库存状态不可用');
          }
          return args.setInventoryStateAbsent(group.ingredientId, {
            state_id: target.stateId,
            expected_row_version: target.expectedRowVersion,
          });
        }
        return isFood
          ? args.disposeExpiredInventory({
              food_id: targetId,
              items,
            })
          : args.disposeExpiredInventory({
              ingredient_id: group.ingredientId,
              items,
            });
      },
    });
  }

  async function snoozeSelectedInventoryAlerts(snoozeArgs: {
    action: SnoozeExpiryAlertsRequest['action'];
    items: VersionedInventoryItemRef[];
    snoozedUntil: string;
  }) {
    const group = args.inventoryActionGroup;
    if (!group || group.kind !== 'expiry') {
      args.showNotice({
        tone: 'warning',
        title: '食材不可用',
        message: '这份食材暂时不可用，请稍后再试。',
      });
      return;
    }
    if (snoozeArgs.items.length === 0) {
      args.setInventoryActionError(
        snoozeArgs.action === 'retain_expired' ? '请先选择要暂时保留的过期库存。' : '请先选择要稍后提醒的库存。',
      );
      return;
    }

    const presenceOnly = group.targetKind === 'ingredient_inventory_state';
    const isFood = getActionGroupTargetType(group) === 'food';
    const targetId = getActionGroupTargetId(group);
    const targetName = getActionGroupTargetName(group);
    await runInventoryMutation({
      refreshKey: isFood ? group.id : group.ingredientId,
      ingredientId: group.ingredientId,
      isFood,
      targetName,
      failureTitle: snoozeArgs.action === 'retain_expired' ? '暂时保留失败' : '稍后提醒失败',
      mutate: () => {
        if (presenceOnly) {
          const target = group.batches[0]?.target;
          if (!target || target.targetKind !== 'ingredient_inventory_state' || !args.snoozeStateExpiryAlert) {
            throw new Error('库存状态不可用');
          }
          return args.snoozeStateExpiryAlert(group.ingredientId, {
            action: snoozeArgs.action,
            state_id: target.stateId,
            expected_row_version: target.expectedRowVersion,
            snoozed_until: snoozeArgs.snoozedUntil,
          });
        }
        return isFood
          ? args.snoozeInventoryExpiryAlerts({
              action: snoozeArgs.action,
              food_id: targetId,
              items: snoozeArgs.items,
              snoozed_until: snoozeArgs.snoozedUntil,
            })
          : args.snoozeInventoryExpiryAlerts({
              action: snoozeArgs.action,
              ingredient_id: group.ingredientId,
              items: snoozeArgs.items,
              snoozed_until: snoozeArgs.snoozedUntil,
            });
      },
    });
  }

  async function correctSelectedInventoryExpiryDate(correctArgs: {
    inventoryItemId: string;
    expectedRowVersion: number;
    expiryDate: string;
  }) {
    const group = args.inventoryActionGroup;
    if (!group || group.kind !== 'expiry') {
      args.showNotice({
        tone: 'warning',
        title: '食材不可用',
        message: '这份食材暂时不可用，请稍后再试。',
      });
      return;
    }

    const presenceOnly = group.targetKind === 'ingredient_inventory_state';
    const isFood = getActionGroupTargetType(group) === 'food';
    const targetName = getActionGroupTargetName(group);
    await runInventoryMutation({
      refreshKey: isFood ? group.id : group.ingredientId,
      ingredientId: group.ingredientId,
      isFood,
      targetName,
      failureTitle: '更正到期日失败',
      mutate: () => {
        if (presenceOnly) {
          const batch = group.batches.find((item) => item.inventoryItemId === correctArgs.inventoryItemId) ?? group.batches[0];
          const target = batch?.target;
          if (!target || target.targetKind !== 'ingredient_inventory_state' || !args.correctStateExpiryDate) {
            throw new Error('库存状态不可用');
          }
          return args.correctStateExpiryDate(group.ingredientId, {
            state_id: target.stateId,
            expected_row_version: target.expectedRowVersion,
            expiry_date: correctArgs.expiryDate,
          });
        }
        return args.correctInventoryExpiryDate(correctArgs.inventoryItemId, {
          expiry_date: correctArgs.expiryDate,
          expected_row_version: correctArgs.expectedRowVersion,
        });
      },
    });
  }

  async function disposeInventoryBatch(payload: {
    inventory_item_id: string;
    expected_row_version: number;
    quantity?: number;
    unit?: string;
    reason: string;
  }) {
    const locks = getLocks();
    if (!args.disposeInventory || args.isConsumingInventory || locks.consume) return;
    locks.consume = true;
    args.setOverlayFormError?.(null);
    try {
      await args.disposeInventory(payload);
      args.setOverlayFormError?.(null);
      if (args.consumeForm.ingredientId) {
        args.setSelectedIngredientId(args.consumeForm.ingredientId);
      }
      args.closeOverlay();
      args.showNotice({
        tone: 'success',
        title: '已登记丢弃损耗',
        message: '1 小时内可在库存变更记录中一键撤回。',
      });
    } catch (reason) {
      const message = args.resolveErrorMessage(reason, '登记丢弃损耗失败，请刷新后重试');
      if (isApiError(reason) && reason.status === 409) {
        if (queryClient) {
          await invalidateAfterInventoryOperation(queryClient);
        }
        args.closeOverlay();
        args.showNotice({ tone: 'warning', title: '库存批次已更新', message });
      } else {
        args.setOverlayFormError?.(message);
        args.showNotice({ tone: 'danger', title: '登记丢弃损耗失败', message });
      }
    } finally {
      locks.consume = false;
    }
  }

  async function deleteEditingShoppingItem() {
    const locks = getLocks();
    if (!args.editingShoppingItemId || !args.deleteShoppingItem || args.isSubmittingShopping || locks.shopping) return;
    if (args.editingShoppingItemRowVersion === null) {
      const message = '采购项版本信息缺失，请刷新后重试。';
      args.setOverlayFormError?.(message);
      return;
    }
    locks.shopping = true;
    args.setOverlayFormError?.(null);
    try {
      await args.deleteShoppingItem(args.editingShoppingItemId, args.editingShoppingItemRowVersion);
      args.setOverlayFormError?.(null);
      args.setShoppingForm(buildShoppingForm());
      args.closeOverlay();
      args.showNotice({
        tone: 'success',
        title: '已删除采购项',
        message: '已从采购清单中移除。',
      });
    } catch (reason) {
      const message = args.resolveErrorMessage(reason, '删除采购项失败，请刷新后重试');
      if (isApiError(reason) && reason.status === 409) {
        if (queryClient) {
          await invalidateAfterShoppingChanged(queryClient);
        }
        args.setShoppingForm(buildShoppingForm());
        args.closeOverlay();
        args.showNotice({ tone: 'warning', title: '采购项已更新', message });
      } else {
        args.setOverlayFormError?.(message);
        args.showNotice({ tone: 'danger', title: '删除采购项失败', message });
      }
    } finally {
      locks.shopping = false;
    }
  }

  return {
    submitInventory,
    submitShopping,
    submitConsume,
    disposeInventoryBatch,
    deleteEditingShoppingItem,
    disposeSelectedInventoryBatches,
    snoozeSelectedInventoryAlerts,
    correctSelectedInventoryExpiryDate,
  };
}
