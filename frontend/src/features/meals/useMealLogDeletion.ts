import { useCallback, useContext, useRef, useState } from 'react';
import { QueryClientContext } from '@tanstack/react-query';
import { api } from '../../api/client';
import { invalidateAfterMealLogChanged } from '../../api/cacheInvalidation';
import { isApiError } from '../../api/request';
import type { MealLog, MealLogDeletionCheck } from '../../api/types';
import { extractDeletionErrorMessage } from '../deletion/deletionErrorHelper';

export type MealLogDeletionOutcome = 'deleted' | 'reverted';
export type MealLogDeletionAction = 'delete' | 'revert' | null;

export function useMealLogDeletion() {
  const queryClient = useContext(QueryClientContext);
  const reqIdRef = useRef(0);
  const [meal, setMeal] = useState<MealLog | null>(null);
  const [check, setCheck] = useState<MealLogDeletionCheck | null>(null);
  const [isLoadingCheck, setIsLoadingCheck] = useState(false);
  const [checkError, setCheckError] = useState<string | null>(null);
  const [submittingAction, setSubmittingAction] = useState<MealLogDeletionAction>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [isStaleConflict, setIsStaleConflict] = useState(false);
  const isSubmitting = submittingAction !== null;

  const close = useCallback(() => {
    if (isSubmitting) return;
    reqIdRef.current += 1;
    setMeal(null);
    setCheck(null);
    setIsLoadingCheck(false);
    setCheckError(null);
    setActionError(null);
    setIsStaleConflict(false);
  }, [isSubmitting]);

  const openCheck = useCallback(async (targetMeal: MealLog) => {
    const reqId = reqIdRef.current + 1;
    reqIdRef.current = reqId;
    setMeal(targetMeal);
    setCheck(null);
    setCheckError(null);
    setActionError(null);
    setIsStaleConflict(false);
    setIsLoadingCheck(true);
    try {
      const result = await api.getMealLogDeletionCheck(targetMeal.id);
      if (reqIdRef.current !== reqId) return;
      setCheck(result);
    } catch (reason) {
      if (reqIdRef.current !== reqId) return;
      setCheckError(extractDeletionErrorMessage(reason, '检查餐食关联记录失败，请稍后重试。'));
    } finally {
      if (reqIdRef.current === reqId) {
        setIsLoadingCheck(false);
      }
    }
  }, []);

  const confirmDelete = useCallback(
    async (args: {
      deleteMealLog?: (mealLogId: string, expectedRowVersion: number) => Promise<unknown>;
      onSuccess?: (outcome: MealLogDeletionOutcome, deletedMeal: MealLog) => void;
    }) => {
      if (!meal || isSubmitting) return;
      if (!args.deleteMealLog) {
        setActionError('暂不支持删除餐食记录，请刷新后重试。');
        return;
      }
      setSubmittingAction('delete');
      setActionError(null);
      try {
        await args.deleteMealLog(meal.id, meal.row_version);
        const targetMeal = meal;
        reqIdRef.current += 1;
        setMeal(null);
        setCheck(null);
        setCheckError(null);
        setActionError(null);
        setIsStaleConflict(false);
        args.onSuccess?.('deleted', targetMeal);
      } catch (reason) {
        if (isApiError(reason) && reason.status === 409) {
          setIsStaleConflict(true);
          if (queryClient) {
            await invalidateAfterMealLogChanged(queryClient);
          }
        }
        setActionError(extractDeletionErrorMessage(reason, '删除餐食记录失败，请刷新后重试。'));
      } finally {
        setSubmittingAction(null);
      }
    },
    [isSubmitting, meal, queryClient],
  );

  const revertInstead = useCallback(
    async (
      revertKind: 'meal_record' | 'recipe_cook',
      operationId: string,
      args: {
        revertMealRecordOperation?: (opId: string) => Promise<unknown>;
        revertRecipeCookLog?: (cookLogId: string) => Promise<unknown>;
        onSuccess?: (outcome: MealLogDeletionOutcome, revertedMeal: MealLog) => void;
      },
    ) => {
      if (!meal || isSubmitting) return;
      setSubmittingAction('revert');
      setActionError(null);
      try {
        if (revertKind === 'recipe_cook') {
          if (!args.revertRecipeCookLog) {
            throw new Error('当前页面暂不支持撤回做菜记录，请刷新后重试。');
          }
          await args.revertRecipeCookLog(operationId);
        } else {
          if (!args.revertMealRecordOperation) {
            throw new Error('当前页面暂不支持撤回餐食记录，请刷新后重试。');
          }
          await args.revertMealRecordOperation(operationId);
        }
        const targetMeal = meal;
        reqIdRef.current += 1;
        setMeal(null);
        setCheck(null);
        setCheckError(null);
        setActionError(null);
        setIsStaleConflict(false);
        args.onSuccess?.('reverted', targetMeal);
      } catch (reason) {
        setActionError(extractDeletionErrorMessage(reason, '撤回失败，你可以改用直接删除记录。'));
      } finally {
        setSubmittingAction(null);
      }
    },
    [isSubmitting, meal],
  );

  return {
    open: Boolean(meal),
    meal,
    check,
    isLoadingCheck,
    checkError,
    isSubmitting,
    submittingAction,
    actionError,
    isStaleConflict,
    openCheck,
    close,
    confirmDelete,
    revertInstead,
  };
}
