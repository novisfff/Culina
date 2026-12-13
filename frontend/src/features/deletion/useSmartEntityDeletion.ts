import { useCallback, useRef, useState } from 'react';
import { api } from '../../api/client';
import type {
  Food,
  FoodRecipeDeletionCheck,
  Ingredient,
  IngredientDeletionCheck,
  Recipe,
} from '../../api/types';
import { extractDeletionErrorMessage } from './deletionErrorHelper';

export type SmartDeletionTarget =
  | { kind: 'food'; food: Food; linkedRecipe?: Recipe | null }
  | { kind: 'recipe'; recipe: Recipe }
  | { kind: 'ingredient'; ingredient: Ingredient };

export type SmartDeletionOutcome = 'hard_deleted' | 'archived';

export type SmartDeletionHandlers = {
  deleteFood?: (foodId: string, expectedRowVersion: number) => Promise<unknown>;
  archiveFood?: (foodId: string, expectedRowVersion: number) => Promise<unknown>;
  deleteRecipe?: (recipeId: string, expectedRowVersion: number) => Promise<unknown>;
  archiveRecipe?: (recipeId: string, expectedRowVersion: number) => Promise<unknown>;
  deleteIngredient?: (ingredientId: string, expectedRowVersion: number) => Promise<unknown>;
  archiveIngredient?: (ingredientId: string, expectedRowVersion: number) => Promise<unknown>;
  onSuccess?: (outcome: SmartDeletionOutcome, target: SmartDeletionTarget) => void;
};

export function useSmartEntityDeletion() {
  const reqIdRef = useRef(0);
  const [target, setTarget] = useState<SmartDeletionTarget | null>(null);
  const [check, setCheck] = useState<FoodRecipeDeletionCheck | IngredientDeletionCheck | null>(null);
  const [isLoadingCheck, setIsLoadingCheck] = useState(false);
  const [checkError, setCheckError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const close = useCallback(() => {
    if (isSubmitting) return;
    reqIdRef.current += 1;
    setTarget(null);
    setCheck(null);
    setIsLoadingCheck(false);
    setCheckError(null);
    setActionError(null);
  }, [isSubmitting]);

  const openCheck = useCallback(async (nextTarget: SmartDeletionTarget) => {
    const reqId = reqIdRef.current + 1;
    reqIdRef.current = reqId;
    setTarget(nextTarget);
    setCheck(null);
    setCheckError(null);
    setActionError(null);
    setIsLoadingCheck(true);
    try {
      const result =
        nextTarget.kind === 'food'
          ? await api.getFoodDeletionCheck(nextTarget.food.id)
          : nextTarget.kind === 'recipe'
            ? await api.getRecipeDeletionCheck(nextTarget.recipe.id)
            : await api.getIngredientDeletionCheck(nextTarget.ingredient.id);
      if (reqIdRef.current !== reqId) return;
      setCheck(result);
    } catch (reason) {
      if (reqIdRef.current !== reqId) return;
      setCheckError(extractDeletionErrorMessage(reason, '检查关联记录失败，请稍后重试。'));
    } finally {
      if (reqIdRef.current === reqId) {
        setIsLoadingCheck(false);
      }
    }
  }, []);

  const confirmHardDelete = useCallback(
    async (handlers: SmartDeletionHandlers) => {
      if (!target || isSubmitting) return;
      setIsSubmitting(true);
      setActionError(null);
      try {
        if (target.kind === 'food') {
          const foodCheck = check as FoodRecipeDeletionCheck | null;
          const recipeId = foodCheck?.managed_by_recipe_id ?? target.food.recipe_id ?? null;
          if (recipeId) {
            if (!handlers.deleteRecipe) {
              throw new Error('暂不支持删除关联菜谱，请刷新后重试。');
            }
            const recipeVersion =
              foodCheck?.managed_recipe_row_version ?? target.linkedRecipe?.row_version ?? 1;
            await handlers.deleteRecipe(recipeId, recipeVersion);
          } else {
            if (!handlers.deleteFood) {
              throw new Error('暂不支持删除食物，请刷新后重试。');
            }
            await handlers.deleteFood(target.food.id, target.food.row_version);
          }
        } else if (target.kind === 'recipe') {
          if (!handlers.deleteRecipe) {
            throw new Error('暂不支持删除菜谱，请刷新后重试。');
          }
          await handlers.deleteRecipe(target.recipe.id, target.recipe.row_version);
        } else {
          if (!handlers.deleteIngredient) {
            throw new Error('暂不支持删除食材，请刷新后重试。');
          }
          const version = target.ingredient.row_version;
          if (typeof version !== 'number' || !Number.isInteger(version) || version < 1) {
            throw new Error('食材版本信息缺失，请刷新后重试。');
          }
          await handlers.deleteIngredient(target.ingredient.id, version);
        }

        const completedTarget = target;
        reqIdRef.current += 1;
        setTarget(null);
        setCheck(null);
        setCheckError(null);
        setActionError(null);
        handlers.onSuccess?.('hard_deleted', completedTarget);
      } catch (reason) {
        setActionError(extractDeletionErrorMessage(reason, '删除失败，请刷新后重试。'));
      } finally {
        setIsSubmitting(false);
      }
    },
    [check, isSubmitting, target],
  );

  const confirmArchive = useCallback(
    async (handlers: SmartDeletionHandlers) => {
      if (!target || isSubmitting) return;
      setIsSubmitting(true);
      setActionError(null);
      try {
        if (target.kind === 'food') {
          const foodCheck = check as FoodRecipeDeletionCheck | null;
          const recipeId = foodCheck?.managed_by_recipe_id ?? target.food.recipe_id ?? null;
          if (recipeId) {
            if (!handlers.archiveRecipe) {
              throw new Error('暂不支持归档关联菜谱，请刷新后重试。');
            }
            const recipeVersion =
              foodCheck?.managed_recipe_row_version ?? target.linkedRecipe?.row_version ?? 1;
            await handlers.archiveRecipe(recipeId, recipeVersion);
          } else {
            if (!handlers.archiveFood) {
              throw new Error('暂不支持归档食物，请刷新后重试。');
            }
            await handlers.archiveFood(target.food.id, target.food.row_version);
          }
        } else if (target.kind === 'recipe') {
          if (!handlers.archiveRecipe) {
            throw new Error('暂不支持归档菜谱，请刷新后重试。');
          }
          await handlers.archiveRecipe(target.recipe.id, target.recipe.row_version);
        } else {
          if (!handlers.archiveIngredient) {
            throw new Error('暂不支持归档食材，请刷新后重试。');
          }
          const version = target.ingredient.row_version;
          if (typeof version !== 'number' || !Number.isInteger(version) || version < 1) {
            throw new Error('食材版本信息缺失，请刷新后重试。');
          }
          await handlers.archiveIngredient(target.ingredient.id, version);
        }

        const completedTarget = target;
        reqIdRef.current += 1;
        setTarget(null);
        setCheck(null);
        setCheckError(null);
        setActionError(null);
        handlers.onSuccess?.('archived', completedTarget);
      } catch (reason) {
        setActionError(extractDeletionErrorMessage(reason, '归档失败，请刷新后重试。'));
      } finally {
        setIsSubmitting(false);
      }
    },
    [check, isSubmitting, target],
  );

  const entityLabel: '食物' | '菜谱' | '食材' =
    target?.kind === 'recipe' ? '菜谱' : target?.kind === 'ingredient' ? '食材' : '食物';

  const entityName =
    target?.kind === 'food'
      ? target.food.name
      : target?.kind === 'recipe'
        ? target.recipe.title
        : target?.kind === 'ingredient'
          ? target.ingredient.name
          : '';

  const linkedRecipeNotice = Boolean(
    (target?.kind === 'food' && target.food.recipe_id) || target?.kind === 'recipe',
  );

  return {
    open: Boolean(target),
    target,
    check,
    isLoadingCheck,
    checkError,
    isSubmitting,
    actionError,
    entityLabel,
    entityName,
    linkedRecipeNotice,
    openCheck,
    close,
    confirmHardDelete,
    confirmArchive,
  };
}
