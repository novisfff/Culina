import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import { queryKeys } from '../../api/queryKeys';
import { isApiError } from '../../api/request';
import {
  invalidateAfterInventoryChanged,
  invalidateAfterInventoryOperation,
  invalidateAfterInventoryOperationReverted,
} from '../../api/cacheInvalidation';

export function useInventoryMutations() {
  const queryClient = useQueryClient();
  const changed = async () => invalidateAfterInventoryChanged(queryClient);
  const operation = async () => invalidateAfterInventoryOperation(queryClient);
  const operationReverted = async () => invalidateAfterInventoryOperationReverted(queryClient);
  const onChangedConflict = async (reason: unknown) => {
    if (isApiError(reason) && reason.status === 409) {
      await invalidateAfterInventoryChanged(queryClient);
    }
  };
  const onOperationConflict = async (reason: unknown) => {
    if (isApiError(reason) && reason.status === 409) {
      await invalidateAfterInventoryOperation(queryClient);
    }
  };
  const onRevertConflict = async (reason: unknown) => {
    if (isApiError(reason) && reason.status === 409) {
      await invalidateAfterInventoryOperationReverted(queryClient);
    }
  };
  const createInventoryMutation = useMutation({ mutationFn: api.createInventory, onSuccess: changed });
  const consumeInventoryMutation = useMutation({ mutationFn: api.consumeInventory, retry: false, onSuccess: changed, onError: onChangedConflict });
  const disposeInventoryMutation = useMutation({ mutationFn: api.disposeInventory, retry: false, onSuccess: operation, onError: onOperationConflict });
  const disposeExpiredInventoryMutation = useMutation({ mutationFn: api.disposeExpiredInventory, retry: false, onSuccess: changed, onError: onChangedConflict });
  const snoozeInventoryExpiryAlertsMutation = useMutation({ mutationFn: api.snoozeInventoryExpiryAlerts, retry: false, onSuccess: changed, onError: onChangedConflict });
  const correctInventoryExpiryDateMutation = useMutation({ mutationFn: ({ inventoryItemId, payload }: { inventoryItemId: string; payload: Parameters<typeof api.correctInventoryExpiryDate>[1] }) => api.correctInventoryExpiryDate(inventoryItemId, payload), retry: false, onSuccess: changed, onError: onChangedConflict });
  const upsertInventoryStateMutation = useMutation({ mutationFn: ({ ingredientId, payload }: { ingredientId: string; payload: Parameters<typeof api.upsertInventoryState>[1] }) => api.upsertInventoryState(ingredientId, payload), retry: false, onSuccess: operation, onError: onOperationConflict });
  const snoozeStateExpiryAlertMutation = useMutation({ mutationFn: ({ ingredientId, payload }: { ingredientId: string; payload: Parameters<typeof api.snoozeStateExpiryAlert>[1] }) => api.snoozeStateExpiryAlert(ingredientId, payload), retry: false, onSuccess: operation, onError: onOperationConflict });
  const correctStateExpiryDateMutation = useMutation({ mutationFn: ({ ingredientId, payload }: { ingredientId: string; payload: Parameters<typeof api.correctStateExpiryDate>[1] }) => api.correctStateExpiryDate(ingredientId, payload), retry: false, onSuccess: operation, onError: onOperationConflict });
  const setInventoryStateAbsentMutation = useMutation({ mutationFn: ({ ingredientId, payload }: { ingredientId: string; payload: Parameters<typeof api.setInventoryStateAbsent>[1] }) => api.setInventoryStateAbsent(ingredientId, payload), retry: false, onSuccess: operation, onError: onOperationConflict });
  const submitShoppingIntakeMutation = useMutation({ mutationKey: [...queryKeys.shoppingList, 'intake'], mutationFn: api.submitShoppingIntake, retry: false, onSuccess: operation, onError: onOperationConflict });
  const submitInventoryReconciliationMutation = useMutation({ mutationFn: api.submitInventoryReconciliation, retry: false, onSuccess: operation, onError: onOperationConflict });
  const revertInventoryOperationMutation = useMutation({ mutationFn: api.revertInventoryOperation, retry: false, onSuccess: operationReverted, onError: onRevertConflict });
  return { createInventoryMutation, consumeInventoryMutation, disposeInventoryMutation, disposeExpiredInventoryMutation, snoozeInventoryExpiryAlertsMutation, correctInventoryExpiryDateMutation, upsertInventoryStateMutation, snoozeStateExpiryAlertMutation, correctStateExpiryDateMutation, setInventoryStateAbsentMutation, submitShoppingIntakeMutation, submitInventoryReconciliationMutation, revertInventoryOperationMutation };
}
