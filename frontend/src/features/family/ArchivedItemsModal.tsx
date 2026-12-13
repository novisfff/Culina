import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import { isApiError } from '../../api/request';
import {
  invalidateAfterFoodArchived,
  invalidateAfterFoodDeleted,
  invalidateAfterIngredientArchived,
  invalidateAfterIngredientDeleted,
  invalidateAfterRecipeArchived,
  invalidateAfterRecipeDeleted,
} from '../../api/cacheInvalidation';
import { queryKeys, scopeFamilyQueryKey } from '../../api/queryKeys';
import type {
  Food,
  FoodRecipeDeletionCheck,
  Ingredient,
  IngredientDeletionCheck,
} from '../../api/types';
import {
  ActionButton,
  Badge,
  OptionChipGroup,
  StateBlock,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../../components/ui-kit';
import { formatDate } from '../../lib/ui';
import {
  extractDeletionErrorMessage,
} from '../deletion/deletionErrorHelper';
import { SmartEntityDeletionDialog } from '../deletion/SmartEntityDeletionDialog';

type ArchiveTab = 'foods' | 'ingredients';

type PendingHardDelete =
  | { kind: 'food'; id: string; fallbackName: string; fallbackRecipeId?: string | null }
  | { kind: 'ingredient'; id: string; fallbackName: string };

type BusyAction = { id: string; kind: 'restore' | 'delete' } | null;

export function ArchivedItemsModal(props: {
  open: boolean;
  familyId?: string | null;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const checkReqIdRef = useRef(0);
  const [activeTab, setActiveTab] = useState<ArchiveTab>('foods');
  const [busyAction, setBusyAction] = useState<BusyAction>(null);
  const [feedback, setFeedback] = useState<{ tone: 'info' | 'error'; text: string } | null>(null);
  const [pendingDelete, setPendingDelete] = useState<PendingHardDelete | null>(null);
  const [deleteCheck, setDeleteCheck] = useState<FoodRecipeDeletionCheck | IngredientDeletionCheck | null>(null);
  const [isCheckingDelete, setIsCheckingDelete] = useState(false);
  const [checkError, setCheckError] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  useEffect(() => {
    if (!props.open) {
      checkReqIdRef.current += 1;
      setBusyAction(null);
      setFeedback(null);
      setPendingDelete(null);
      setDeleteCheck(null);
      setIsCheckingDelete(false);
      setCheckError(null);
      setDeleteError(null);
    }
  }, [props.open]);

  useEffect(() => {
    checkReqIdRef.current += 1;
    setActiveTab('foods');
    setBusyAction(null);
    setFeedback(null);
    setPendingDelete(null);
    setDeleteCheck(null);
    setIsCheckingDelete(false);
    setCheckError(null);
    setDeleteError(null);
  }, [props.familyId]);

  const foodsQuery = useQuery({
    queryKey: scopeFamilyQueryKey(props.familyId, queryKeys.foodsWithArchived),
    queryFn: () => api.getFoods({ include_archived: true }),
    enabled: props.open,
  });

  const recipesQuery = useQuery({
    queryKey: scopeFamilyQueryKey(props.familyId, queryKeys.recipesWithArchived),
    queryFn: () => api.getRecipes({ include_archived: true }),
    enabled: props.open,
  });

  const ingredientsQuery = useQuery({
    queryKey: scopeFamilyQueryKey(props.familyId, queryKeys.ingredientsWithArchived),
    queryFn: () => api.getIngredients({ include_archived: true }),
    enabled: props.open,
  });

  const archivedFoods = useMemo(
    () => (foodsQuery.data ?? []).filter((item) => Boolean(item.archived_at)),
    [foodsQuery.data],
  );
  const archivedIngredients = useMemo(
    () => (ingredientsQuery.data ?? []).filter((item) => Boolean(item.archived_at)),
    [ingredientsQuery.data],
  );
  const recipeVersionById = useMemo(() => {
    const map = new Map<string, number>();
    for (const recipe of recipesQuery.data ?? []) {
      map.set(recipe.id, recipe.row_version);
    }
    return map;
  }, [recipesQuery.data]);

  const pendingFood = useMemo(
    () =>
      pendingDelete?.kind === 'food'
        ? archivedFoods.find((item) => item.id === pendingDelete.id) ?? null
        : null,
    [archivedFoods, pendingDelete],
  );
  const pendingIngredient = useMemo(
    () =>
      pendingDelete?.kind === 'ingredient'
        ? archivedIngredients.find((item) => item.id === pendingDelete.id) ?? null
        : null,
    [archivedIngredients, pendingDelete],
  );

  if (!props.open) return null;

  const isBusy = Boolean(busyAction || isCheckingDelete);

  async function handleRestoreFood(food: Food) {
    if (isBusy) return;
    setBusyAction({ id: food.id, kind: 'restore' });
    setFeedback(null);
    try {
      if (food.recipe_id) {
        let recipeRowVersion = recipeVersionById.get(food.recipe_id);
        if (recipeRowVersion == null) {
          const check = await api.getFoodDeletionCheck(food.id);
          recipeRowVersion = check.managed_recipe_row_version ?? 1;
        }
        await api.restoreRecipe(food.recipe_id, recipeRowVersion);
        await invalidateAfterRecipeArchived(queryClient);
      } else {
        await api.restoreFood(food.id, food.row_version);
        await invalidateAfterFoodArchived(queryClient);
      }
      setFeedback({ tone: 'info', text: `已恢复「${food.name}」到食物库。` });
    } catch (reason) {
      await Promise.all([foodsQuery.refetch(), recipesQuery.refetch()]);
      setFeedback({
        tone: 'error',
        text: extractDeletionErrorMessage(reason, '恢复食物失败，请刷新后重试。'),
      });
    } finally {
      setBusyAction(null);
    }
  }

  async function handleRestoreIngredient(ingredient: Ingredient) {
    if (isBusy) return;
    setBusyAction({ id: ingredient.id, kind: 'restore' });
    setFeedback(null);
    try {
      const version = ingredient.row_version;
      if (typeof version !== 'number' || !Number.isInteger(version) || version < 1) {
        throw new Error('食材版本信息缺失，请刷新后重试。');
      }
      await api.restoreIngredient(ingredient.id, version);
      await invalidateAfterIngredientArchived(queryClient);
      setFeedback({ tone: 'info', text: `已恢复食材「${ingredient.name}」。` });
    } catch (reason) {
      await ingredientsQuery.refetch();
      setFeedback({
        tone: 'error',
        text: extractDeletionErrorMessage(reason, '恢复食材失败，请刷新后重试。'),
      });
    } finally {
      setBusyAction(null);
    }
  }

  async function openHardDeleteCheck(target: PendingHardDelete) {
    if (isBusy) return;
    const reqId = checkReqIdRef.current + 1;
    checkReqIdRef.current = reqId;
    setPendingDelete(target);
    setDeleteCheck(null);
    setCheckError(null);
    setDeleteError(null);
    setIsCheckingDelete(true);
    try {
      const check =
        target.kind === 'food'
          ? await api.getFoodDeletionCheck(target.id)
          : await api.getIngredientDeletionCheck(target.id);
      if (checkReqIdRef.current !== reqId) return;
      setDeleteCheck(check);
    } catch (reason) {
      if (checkReqIdRef.current !== reqId) return;
      setCheckError(extractDeletionErrorMessage(reason, '检查历史引用失败，请稍后重试。'));
    } finally {
      if (checkReqIdRef.current === reqId) {
        setIsCheckingDelete(false);
      }
    }
  }

  async function handleConfirmHardDelete() {
    if (!pendingDelete || busyAction) return;
    const targetId = pendingDelete.id;
    setBusyAction({ id: targetId, kind: 'delete' });
    setDeleteError(null);
    setFeedback(null);
    try {
      if (pendingDelete.kind === 'food') {
        const food = pendingFood;
        if (!food) {
          setPendingDelete(null);
          setDeleteCheck(null);
          setFeedback({ tone: 'info', text: `「${pendingDelete.fallbackName}」已更新或不存在，列表已刷新。` });
          return;
        }
        if (food.recipe_id) {
          const check = deleteCheck as FoodRecipeDeletionCheck | null;
          const version =
            check?.managed_recipe_row_version ??
            recipeVersionById.get(food.recipe_id) ??
            1;
          await api.deleteRecipe(food.recipe_id, version);
          await invalidateAfterRecipeDeleted(queryClient);
        } else {
          await api.deleteFood(food.id, food.row_version);
          await invalidateAfterFoodDeleted(queryClient);
        }
        setFeedback({ tone: 'info', text: `已彻底删除「${food.name}」。` });
      } else {
        const ing = pendingIngredient;
        if (!ing) {
          setPendingDelete(null);
          setDeleteCheck(null);
          setFeedback({ tone: 'info', text: `食材「${pendingDelete.fallbackName}」已更新或不存在，列表已刷新。` });
          return;
        }
        const version = ing.row_version;
        if (typeof version !== 'number' || !Number.isInteger(version) || version < 1) {
          throw new Error('食材版本信息缺失，请刷新后重试。');
        }
        await api.deleteIngredient(ing.id, version);
        await invalidateAfterIngredientDeleted(queryClient);
        setFeedback({ tone: 'info', text: `已彻底删除食材「${ing.name}」。` });
      }
      setPendingDelete(null);
      setDeleteCheck(null);
    } catch (reason) {
      const errorMessage = extractDeletionErrorMessage(reason, '删除失败，请刷新后重试。');
      const [foodsRes, , ingredientsRes] = await Promise.all([
        foodsQuery.refetch(),
        recipesQuery.refetch(),
        ingredientsQuery.refetch(),
      ]);
      const stillPresent =
        pendingDelete.kind === 'food'
          ? (foodsRes.data ?? []).some((item) => item.id === pendingDelete.id && Boolean(item.archived_at))
          : (ingredientsRes.data ?? []).some((item) => item.id === pendingDelete.id && Boolean(item.archived_at));
      if (!stillPresent) {
        setPendingDelete(null);
        setDeleteCheck(null);
        setFeedback({ tone: 'error', text: errorMessage });
        return;
      }
      if (isApiError(reason) && reason.status === 409) {
        const reqId = checkReqIdRef.current + 1;
        checkReqIdRef.current = reqId;
        try {
          const freshCheck =
            pendingDelete.kind === 'food'
              ? await api.getFoodDeletionCheck(pendingDelete.id)
              : await api.getIngredientDeletionCheck(pendingDelete.id);
          if (checkReqIdRef.current === reqId) {
            setDeleteCheck(freshCheck);
          }
        } catch {
          // Keep existing error message if refresh check fails.
        }
      }
      setDeleteError(errorMessage);
    } finally {
      setBusyAction(null);
    }
  }

  const isLoading =
    activeTab === 'foods' ? foodsQuery.isLoading : ingredientsQuery.isLoading;
  const hasError =
    activeTab === 'foods' ? foodsQuery.isError : ingredientsQuery.isError;

  return (
    <WorkspaceOverlayFrame
      rootClassName="family-archived-overlay-root"
      busy={isBusy}
      closeOnBackdrop={!isBusy && !pendingDelete}
      onClose={props.onClose}
    >
      <WorkspaceModal
        size="medium"
        title="已归档条目"
        description="已隐藏的食物、菜谱与食材集中收纳在此，随时可恢复；若无历史引用也可彻底清理。"
        className="family-archived-modal"
        closeLabel="关闭"
        busy={isBusy}
        onClose={props.onClose}
      >
        <div className="family-archived-body">
          <OptionChipGroup
            ariaLabel="切换已归档分类"
            value={activeTab}
            options={[
              { value: 'foods', label: `食物与菜谱 (${archivedFoods.length})` },
              { value: 'ingredients', label: `食材 (${archivedIngredients.length})` },
            ]}
            onChange={(value) => {
              setActiveTab(value as ArchiveTab);
              setFeedback(null);
            }}
          />

          {feedback ? (
            <div
              className={`ui-inline-banner ${feedback.tone === 'error' ? 'ui-inline-banner-danger' : 'ui-inline-banner-success'}`}
              role={feedback.tone === 'error' ? 'alert' : 'status'}
            >
              <span className="ui-inline-banner-body">{feedback.text}</span>
            </div>
          ) : null}

          {isLoading ? (
            <StateBlock status="loading" title="正在加载已归档条目" description="请稍候…" />
          ) : hasError ? (
            <StateBlock
              status="error"
              title="暂时无法加载已归档条目"
              description="请检查网络后重试。"
              actionLabel="重试"
              onAction={() => {
                if (activeTab === 'foods') {
                  void foodsQuery.refetch();
                  void recipesQuery.refetch();
                } else {
                  void ingredientsQuery.refetch();
                }
              }}
            />
          ) : activeTab === 'foods' ? (
            archivedFoods.length === 0 ? (
              <StateBlock
                status="empty"
                title="没有已归档的食物或菜谱"
                description="归档隐藏的食物与菜谱会收纳在这里，不会干扰日常食物库。"
              />
            ) : (
              <div className="family-archived-list">
                {archivedFoods.map((food) => {
                  const isRestoringRow =
                    busyAction?.id === food.id && busyAction.kind === 'restore';
                  return (
                    <article key={food.id} className="family-archived-card">
                      <div className="family-archived-card-copy">
                        <div className="family-archived-card-title">
                          <strong>{food.name}</strong>
                          <Badge>{food.recipe_id ? '自做菜谱' : food.category || '食物'}</Badge>
                        </div>
                        <span className="family-archived-card-meta">
                          归档于 {food.archived_at ? formatDate(food.archived_at) : '近期'}
                        </span>
                      </div>
                      <div className="family-archived-card-actions">
                        <ActionButton
                          tone="soft"
                          type="button"
                          disabled={isBusy}
                          onClick={() => void handleRestoreFood(food)}
                        >
                          {isRestoringRow ? '恢复中…' : '恢复'}
                        </ActionButton>
                        <ActionButton
                          tone="danger-soft"
                          type="button"
                          disabled={isBusy}
                          onClick={() =>
                            void openHardDeleteCheck({
                              kind: 'food',
                              id: food.id,
                              fallbackName: food.name,
                              fallbackRecipeId: food.recipe_id,
                            })
                          }
                        >
                          彻底删除
                        </ActionButton>
                      </div>
                    </article>
                  );
                })}
              </div>
            )
          ) : archivedIngredients.length === 0 ? (
            <StateBlock
              status="empty"
              title="没有已归档的食材"
              description="归档隐藏的食材会收纳在这里，随时可以找回恢复。"
            />
          ) : (
            <div className="family-archived-list">
              {archivedIngredients.map((ingredient) => {
                const isRestoringRow =
                  busyAction?.id === ingredient.id && busyAction.kind === 'restore';
                return (
                  <article key={ingredient.id} className="family-archived-card">
                    <div className="family-archived-card-copy">
                      <div className="family-archived-card-title">
                        <strong>{ingredient.name}</strong>
                        <Badge>{ingredient.category || '食材'}</Badge>
                      </div>
                      <span className="family-archived-card-meta">
                        归档于 {ingredient.archived_at ? formatDate(ingredient.archived_at) : '近期'}
                      </span>
                    </div>
                    <div className="family-archived-card-actions">
                      <ActionButton
                        tone="soft"
                        type="button"
                        disabled={isBusy}
                        onClick={() => void handleRestoreIngredient(ingredient)}
                      >
                        {isRestoringRow ? '恢复中…' : '恢复'}
                      </ActionButton>
                      <ActionButton
                        tone="danger-soft"
                        type="button"
                        disabled={isBusy}
                        onClick={() =>
                          void openHardDeleteCheck({
                            kind: 'ingredient',
                            id: ingredient.id,
                            fallbackName: ingredient.name,
                          })
                        }
                      >
                        彻底删除
                      </ActionButton>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </div>

        <SmartEntityDeletionDialog
          open={Boolean(pendingDelete)}
          portal
          entityLabel={pendingDelete?.kind === 'ingredient' ? '食材' : '食物'}
          entityName={
            pendingDelete?.kind === 'food'
              ? (pendingFood?.name ?? pendingDelete.fallbackName)
              : pendingDelete?.kind === 'ingredient'
                ? (pendingIngredient?.name ?? pendingDelete.fallbackName)
                : ''
          }
          linkedRecipeNotice={Boolean(
            pendingDelete?.kind === 'food' &&
              (pendingFood?.recipe_id ?? pendingDelete.fallbackRecipeId),
          )}
          check={deleteCheck}
          isLoadingCheck={isCheckingDelete}
          checkError={checkError}
          isSubmitting={busyAction?.kind === 'delete'}
          actionError={deleteError}
          onConfirmHardDelete={() => void handleConfirmHardDelete()}
          onCancel={() => {
            if (busyAction?.kind === 'delete') return;
            checkReqIdRef.current += 1;
            setPendingDelete(null);
            setDeleteCheck(null);
            setIsCheckingDelete(false);
            setCheckError(null);
            setDeleteError(null);
          }}
        />
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
