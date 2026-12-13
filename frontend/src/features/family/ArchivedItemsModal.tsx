import { useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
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
  | { kind: 'food'; food: Food }
  | { kind: 'ingredient'; ingredient: Ingredient };

export function ArchivedItemsModal(props: {
  open: boolean;
  familyId?: string | null;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [activeTab, setActiveTab] = useState<ArchiveTab>('foods');
  const [busyId, setBusyId] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<{ tone: 'info' | 'error'; text: string } | null>(null);
  const [pendingDelete, setPendingDelete] = useState<PendingHardDelete | null>(null);
  const [deleteCheck, setDeleteCheck] = useState<FoodRecipeDeletionCheck | IngredientDeletionCheck | null>(null);
  const [isCheckingDelete, setIsCheckingDelete] = useState(false);
  const [checkError, setCheckError] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);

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

  if (!props.open) return null;

  const isBusy = Boolean(busyId || isCheckingDelete);

  async function handleRestoreFood(food: Food) {
    if (isBusy) return;
    setBusyId(food.id);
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
      setBusyId(null);
    }
  }

  async function handleRestoreIngredient(ingredient: Ingredient) {
    if (isBusy) return;
    setBusyId(ingredient.id);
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
      setBusyId(null);
    }
  }

  async function openHardDeleteCheck(target: PendingHardDelete) {
    if (isBusy) return;
    setPendingDelete(target);
    setDeleteCheck(null);
    setCheckError(null);
    setDeleteError(null);
    setIsCheckingDelete(true);
    try {
      const check =
        target.kind === 'food'
          ? await api.getFoodDeletionCheck(target.food.id)
          : await api.getIngredientDeletionCheck(target.ingredient.id);
      setDeleteCheck(check);
    } catch (reason) {
      setCheckError(extractDeletionErrorMessage(reason, '检查历史引用失败，请稍后重试。'));
    } finally {
      setIsCheckingDelete(false);
    }
  }

  async function handleConfirmHardDelete() {
    if (!pendingDelete || busyId) return;
    const targetId =
      pendingDelete.kind === 'food' ? pendingDelete.food.id : pendingDelete.ingredient.id;
    setBusyId(targetId);
    setDeleteError(null);
    setFeedback(null);
    try {
      if (pendingDelete.kind === 'food') {
        const food = pendingDelete.food;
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
        const ing = pendingDelete.ingredient;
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
      await Promise.all([foodsQuery.refetch(), recipesQuery.refetch(), ingredientsQuery.refetch()]);
      setDeleteError(extractDeletionErrorMessage(reason, '删除失败，请刷新后重试。'));
    } finally {
      setBusyId(null);
    }
  }

  const isLoading =
    activeTab === 'foods' ? foodsQuery.isLoading : ingredientsQuery.isLoading;
  const hasError =
    activeTab === 'foods' ? foodsQuery.isError : ingredientsQuery.isError;

  return (
    <WorkspaceOverlayFrame
      rootClassName="family-archived-overlay-root"
      busy={Boolean(busyId)}
      closeOnBackdrop={!busyId && !pendingDelete}
      onClose={props.onClose}
    >
      <WorkspaceModal
        size="medium"
        title="已归档条目"
        description="已隐藏的食物、菜谱与食材集中收纳在此，随时可恢复；若无历史引用也可彻底清理。"
        className="family-archived-modal"
        closeLabel="关闭"
        busy={Boolean(busyId)}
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
                  const rowBusy = busyId === food.id;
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
                          tone="primary"
                          type="button"
                          disabled={isBusy}
                          onClick={() => void handleRestoreFood(food)}
                        >
                          {rowBusy ? '恢复中…' : '恢复'}
                        </ActionButton>
                        <ActionButton
                          tone="danger-soft"
                          type="button"
                          disabled={isBusy}
                          onClick={() => void openHardDeleteCheck({ kind: 'food', food })}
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
                const rowBusy = busyId === ingredient.id;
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
                        tone="primary"
                        type="button"
                        disabled={isBusy}
                        onClick={() => void handleRestoreIngredient(ingredient)}
                      >
                        {rowBusy ? '恢复中…' : '恢复'}
                      </ActionButton>
                      <ActionButton
                        tone="danger-soft"
                        type="button"
                        disabled={isBusy}
                        onClick={() => void openHardDeleteCheck({ kind: 'ingredient', ingredient })}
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
              ? pendingDelete.food.name
              : pendingDelete?.kind === 'ingredient'
                ? pendingDelete.ingredient.name
                : ''
          }
          linkedRecipeNotice={Boolean(
            pendingDelete?.kind === 'food' && pendingDelete.food.recipe_id,
          )}
          check={deleteCheck}
          isLoadingCheck={isCheckingDelete}
          checkError={checkError}
          isSubmitting={Boolean(busyId)}
          actionError={deleteError}
          onConfirmHardDelete={() => void handleConfirmHardDelete()}
          onCancel={() => {
            setPendingDelete(null);
            setDeleteCheck(null);
            setCheckError(null);
            setDeleteError(null);
          }}
        />
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
