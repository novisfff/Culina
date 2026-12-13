import type { Dispatch, FormEvent, SetStateAction } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import { isApiError } from '../../api/request';
import { invalidateAfterFoodChanged, invalidateAfterInventoryOperation } from '../../api/cacheInvalidation';
import { parseUnifiedFoodStockQuantity, resolveUnifiedFoodStockDeductQuantity } from './inventoryOverviewModel';
import type { FoodStockAdjustDialogState, FoodStockDeductDialogState, FoodStockInventoryFollowUpState } from './useIngredientFoodStockState';

type Notice = { tone: 'success' | 'warning'; title: string; message: string };

type Args = {
  foodStockSubmitting: 'meal' | 'adjust' | null;
  setFoodStockSubmitting: Dispatch<SetStateAction<'meal' | 'adjust' | null>>;
  inventoryFollowUp: FoodStockInventoryFollowUpState | null;
  setInventoryFollowUp: Dispatch<SetStateAction<FoodStockInventoryFollowUpState | null>>;
  foodStockDeductDialog: FoodStockDeductDialogState | null;
  setFoodStockDeductDialog: Dispatch<SetStateAction<FoodStockDeductDialogState | null>>;
  foodStockAdjustDialog: FoodStockAdjustDialogState | null;
  setFoodStockAdjustDialog: Dispatch<SetStateAction<FoodStockAdjustDialogState | null>>;
  showNotice: (notice: Notice) => void;
};

export function useIngredientFoodStockActions(args: Args) {
  const queryClient = useQueryClient();
  async function submitInventoryFollowUp(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const current = args.inventoryFollowUp;
    if (!current || args.foodStockSubmitting) return;
    const parsed = parseUnifiedFoodStockQuantity(current.stockQuantity, '扣减数量', current.item.quantity);
    if (parsed.error || parsed.quantity === null) {
      args.setInventoryFollowUp({ ...current, error: parsed.error ?? '请输入大于 0 的扣减数量。' });
      return;
    }
    const resolved = resolveUnifiedFoodStockDeductQuantity(parsed.quantity, current.item.quantity, current.item.unit || '份');
    if (resolved.error || resolved.quantity === null) {
      args.setInventoryFollowUp({ ...current, error: resolved.error ?? '当前库存不足。' });
      return;
    }
    args.setFoodStockSubmitting('meal');
    try {
      await api.consumeFoodStock(current.item.source_id, { expected_row_version: current.item.row_version, quantity: resolved.quantity, unit: current.item.unit || '份', note: '从库存页扣减成品库存' });
      await invalidateAfterFoodChanged(queryClient);
      args.setInventoryFollowUp(null);
      args.showNotice({ tone: 'success', title: '已扣减库存', message: `${current.item.title} 已扣减 ${resolved.quantity} ${current.item.unit || '份'}。` });
    } catch (error) {
      if (isApiError(error) && error.status === 409) {
        await Promise.all([
          invalidateAfterFoodChanged(queryClient),
          invalidateAfterInventoryOperation(queryClient),
        ]);
        args.setInventoryFollowUp(null);
        args.showNotice({
          tone: 'warning',
          title: '库存数据已更新',
          message: error.message || '这项成品库存刚被更新，已自动刷新最新数据，请确认后再操作。',
        });
      } else {
        args.setInventoryFollowUp({ ...current, error: error instanceof Error ? error.message : '扣减库存失败，请稍后再试。' });
      }
    } finally {
      args.setFoodStockSubmitting(null);
    }
  }

  async function submitFoodStockDeductDialog(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const current = args.foodStockDeductDialog;
    if (!current || args.foodStockSubmitting) return;
    const isDispose = current.mode === 'dispose';
    const label = isDispose ? '丢弃数量' : '扣减数量';
    const parsed = parseUnifiedFoodStockQuantity(current.stockQuantity, label, current.item.quantity);
    if (parsed.error || parsed.quantity === null) {
      args.setFoodStockDeductDialog({ ...current, error: parsed.error ?? `请输入大于 0 的${label}。` });
      return;
    }
    const resolved = resolveUnifiedFoodStockDeductQuantity(parsed.quantity, current.item.quantity, current.item.unit || '份');
    if (resolved.error || resolved.quantity === null) {
      args.setFoodStockDeductDialog({ ...current, error: resolved.error ?? '当前库存不足。' });
      return;
    }
    args.setFoodStockSubmitting('meal');
    try {
      const unit = current.item.unit || '份';
      if (isDispose) {
        await api.disposeFoodStock(current.item.source_id, {
          expected_row_version: current.item.row_version,
          quantity: resolved.quantity,
          unit,
          reason: current.disposeReason?.trim() || '从库存页丢弃成品损耗',
        });
        await Promise.all([
          invalidateAfterFoodChanged(queryClient),
          invalidateAfterInventoryOperation(queryClient),
        ]);
        args.setFoodStockDeductDialog(null);
        args.showNotice({
          tone: 'success',
          title: '已登记丢弃损耗',
          message: `${current.item.title} 已丢弃 ${resolved.quantity} ${unit}，1 小时内可在变更记录中撤回。`,
        });
      } else {
        await api.consumeFoodStock(current.item.source_id, {
          expected_row_version: current.item.row_version,
          quantity: resolved.quantity,
          unit,
          note: '从库存页扣减成品库存',
        });
        await invalidateAfterFoodChanged(queryClient);
        args.setFoodStockDeductDialog(null);
        args.showNotice({
          tone: 'success',
          title: '已扣减库存',
          message: `${current.item.title} 已扣减 ${resolved.quantity} ${unit}。`,
        });
      }
    } catch (error) {
      if (isApiError(error) && error.status === 409) {
        await Promise.all([
          invalidateAfterFoodChanged(queryClient),
          invalidateAfterInventoryOperation(queryClient),
        ]);
        args.setFoodStockDeductDialog(null);
        args.showNotice({
          tone: 'warning',
          title: '库存数据已更新',
          message: error.message || '这项成品库存刚被更新，已自动刷新最新数据，请重新打开确认后操作。',
        });
      } else {
        args.setFoodStockDeductDialog({
          ...current,
          error: error instanceof Error ? error.message : (isDispose ? '登记丢弃损耗失败，请稍后再试。' : '扣减库存失败，请稍后再试。'),
        });
      }
    } finally {
      args.setFoodStockSubmitting(null);
    }
  }

  async function submitFoodStockAdjustDialog(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const current = args.foodStockAdjustDialog;
    if (!current || args.foodStockSubmitting) return;
    const parsed = parseUnifiedFoodStockQuantity(current.quantity);
    if (parsed.error || parsed.quantity === null) {
      args.setFoodStockAdjustDialog({ ...current, error: parsed.error ?? '请输入大于 0 的数量。' });
      return;
    }
    const payload = { expected_row_version: current.item.row_version, quantity: parsed.quantity, unit: current.unit || current.item.unit || '份', expiry_date: current.expiryDate || null, purchase_source: current.purchaseSource || null, note: '从库存页补充成品库存' };
    args.setFoodStockSubmitting('adjust');
    try {
      await api.restockFoodStock(current.item.source_id, payload);
      await invalidateAfterFoodChanged(queryClient);
      args.setFoodStockAdjustDialog(null);
      args.showNotice({ tone: 'success', title: '库存已补充', message: `${current.item.title} 已补充 ${parsed.quantity} ${payload.unit}。` });
    } catch (error) {
      if (isApiError(error) && error.status === 409) {
        await Promise.all([
          invalidateAfterFoodChanged(queryClient),
          invalidateAfterInventoryOperation(queryClient),
        ]);
        args.setFoodStockAdjustDialog(null);
        args.showNotice({
          tone: 'warning',
          title: '库存数据已更新',
          message: error.message || '这项成品库存刚被更新，已自动刷新最新数据，请重新打开确认后操作。',
        });
      } else {
        args.setFoodStockAdjustDialog({ ...current, error: error instanceof Error ? error.message : '库存调整失败，请稍后再试。' });
      }
    } finally {
      args.setFoodStockSubmitting(null);
    }
  }

  return { submitInventoryFollowUp, submitFoodStockDeductDialog, submitFoodStockAdjustDialog };
}
