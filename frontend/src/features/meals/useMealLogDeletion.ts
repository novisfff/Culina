import { useCallback, useRef, useState } from 'react';
import { api } from '../../api/client';
import type { MealLog, MealLogDeletionCheck } from '../../api/types';
import { extractDeletionErrorMessage } from '../deletion/deletionErrorHelper';

export type MealLogDeletionOutcome = 'deleted' | 'reverted';

export function useMealLogDeletion() {
  const reqIdRef = useRef(0);
  const [meal, setMeal] = useState<MealLog | null>(null);
  const [check, setCheck] = useState<MealLogDeletionCheck | null>(null);
  const [isLoadingCheck, setIsLoadingCheck] = useState(false);
  const [checkError, setCheckError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const close = useCallback(() => {
    if (isSubmitting) return;
    reqIdRef.current += 1;
    setMeal(null);
    setCheck(null);
    setIsLoadingCheck(false);
    setCheckError(null);
    setActionError(null);
  }, [isSubmitting]);

  const openCheck = useCallback(async (targetMeal: MealLog) => {
    const reqId = reqIdRef.current + 1;
    reqIdRef.current = reqId;
    setMeal(targetMeal);
    setCheck(null);
    setCheckError(null);
    setActionError(null);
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
      setIsSubmitting(true);
      setActionError(null);
      try {
        await args.deleteMealLog(meal.id, meal.row_version);
        const targetMeal = meal;
        reqIdRef.current += 1;
        setMeal(null);
        setCheck(null);
        setCheckError(null);
        setActionError(null);
        args.onSuccess?.('deleted', targetMeal);
      } catch (reason) {
        setActionError(extractDeletionErrorMessage(reason, '删除餐食记录失败，请刷新后重试。'));
      } finally {
        setIsSubmitting(false);
      }
    },
    [isSubmitting, meal],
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
      setIsSubmitting(true);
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
        args.onSuccess?.('reverted', targetMeal);
      } catch (reason) {
        setActionError(extractDeletionErrorMessage(reason, '撤回失败，你可以改用直接删除记录。'));
      } finally {
        setIsSubmitting(false);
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
    actionError,
    openCheck,
    close,
    confirmDelete,
    revertInstead,
  };
}
