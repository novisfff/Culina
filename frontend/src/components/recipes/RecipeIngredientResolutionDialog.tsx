import { useEffect, useState } from 'react';
import type { Ingredient } from '../../api/types/recipe';
import { resolveAssetUrl } from '../../lib/assets';
import { useIngredientResourceSearch } from '../../hooks/useIngredientResourceSearch';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { ActionButton, Badge, EmptyState, FormActions, SearchableResourceSelect, WorkspaceModal, WorkspaceOverlayFrame } from '../ui-kit';
import { RecipeUiIcon } from './RecipeWorkspaceCards';
import type { RecipeUnresolvedIngredientTarget } from './RecipeWorkspaceModel';

type RecipeIngredientResolutionDialogProps = {
  targets: RecipeUnresolvedIngredientTarget[];
  ingredients: Ingredient[];
  isCreatingIngredient?: boolean;
  onClose: () => void;
  onRetrySave: () => void;
  onResolveWithIngredient: (target: RecipeUnresolvedIngredientTarget, ingredient: Ingredient) => void;
  onCreateIngredient: (target: RecipeUnresolvedIngredientTarget) => Promise<void> | void;
  onRemoveIngredientRow: (target: RecipeUnresolvedIngredientTarget) => void;
};

function reasonLabel(reason: string) {
  if (reason === 'ingredient_not_found') return '食材不存在或不属于当前家庭';
  if (reason === 'missing_ingredient_id') return '还没有选择对应食材';
  return '需要重新确认';
}

function formatTargetQuantity(target: RecipeUnresolvedIngredientTarget) {
  const quantity = target.quantity === undefined || target.quantity === null || target.quantity === '' ? '' : String(target.quantity);
  return [quantity, target.unit].filter(Boolean).join(' ');
}

function RecipeIngredientCandidateSearch({
  target,
  ingredients,
  isCreatingIngredient,
  onResolveWithIngredient,
  onCreateIngredient,
  onRemoveIngredientRow,
}: {
  target: RecipeUnresolvedIngredientTarget;
  ingredients: Ingredient[];
  isCreatingIngredient?: boolean;
  onResolveWithIngredient: (target: RecipeUnresolvedIngredientTarget, ingredient: Ingredient) => void;
  onCreateIngredient: (target: RecipeUnresolvedIngredientTarget) => Promise<void> | void;
  onRemoveIngredientRow: (target: RecipeUnresolvedIngredientTarget) => void;
}) {
  const [search, setSearch] = useState(target.ingredient_name);
  const ingredientSearch = useIngredientResourceSearch(search, { fallbackIngredients: ingredients });

  useEffect(() => {
    setSearch(target.ingredient_name);
  }, [target.rowId, target.ingredient_name]);

  return (
    <article className="recipe-ingredient-resolution-row">
      <div className="recipe-ingredient-resolution-row-head">
        <div>
          <strong>{target.ingredient_name || `第 ${target.index + 1} 项食材`}</strong>
          <span>
            {[formatTargetQuantity(target), reasonLabel(target.reason)].filter(Boolean).join(' · ')}
          </span>
        </div>
        <Badge>待关联</Badge>
      </div>

      <div className="recipe-ingredient-resolution-search">
          <span>搜索已有食材</span>
        <SearchableResourceSelect
          ariaLabel="选择匹配食材"
          placeholder="输入食材名或别名"
          value=""
          query={search}
          loading={ingredientSearch.isSearching}
          loadingMore={ingredientSearch.isFetchingNextPage}
          hasMore={ingredientSearch.hasMore}
          disabled={isCreatingIngredient}
          emptyText={ingredientSearch.isSearching ? '正在搜索相似食材…' : '没有找到合适候选，可以先创建食材。'}
          loadMoreText="加载更多食材"
          loadingMoreText="正在加载更多食材…"
          options={ingredientSearch.ingredients.map((ingredient) => ({
            id: ingredient.id,
            label: ingredient.name,
            description: [ingredient.category, `默认 ${ingredient.default_unit}`, ingredient.default_storage].filter(Boolean).join(' · '),
            image: (
              <MediaWithPlaceholder
                src={resolveAssetUrl(ingredient.image?.url)}
                alt={ingredient.name}
                emptyLabel="还没有图片"
              />
            ),
          }))}
          onQueryChange={setSearch}
          onLoadMore={() => {
            if (ingredientSearch.hasMore && !ingredientSearch.isFetchingNextPage) {
              void ingredientSearch.fetchNextPage();
            }
          }}
          onChange={(ingredientId) => {
            const ingredient = ingredientSearch.findIngredientById(ingredientId);
            if (ingredient) onResolveWithIngredient(target, ingredient);
          }}
          onSearchCompositionStart={ingredientSearch.onCompositionStart}
          onSearchCompositionEnd={ingredientSearch.onCompositionEnd}
        />
      </div>

      <div className="recipe-ingredient-resolution-actions">
        <ActionButton tone="primary" size="compact" type="button" onClick={() => onCreateIngredient(target)} disabled={isCreatingIngredient}>
          <RecipeUiIcon name="plus" />
          创建食材
        </ActionButton>
        <ActionButton tone="secondary" size="compact" type="button" onClick={() => onRemoveIngredientRow(target)}>
          <RecipeUiIcon name="minus" />
          从菜谱中移除
        </ActionButton>
      </div>
    </article>
  );
}

export function RecipeIngredientResolutionDialog(props: RecipeIngredientResolutionDialogProps) {
  const unresolvedCount = props.targets.length;

  function closeIfAllowed() {
    if (!props.isCreatingIngredient) {
      props.onClose();
    }
  }

  const isBusy = Boolean(props.isCreatingIngredient);

  return (
    <WorkspaceOverlayFrame
      rootClassName="recipe-workspace-overlay-root"
      busy={isBusy}
      onClose={closeIfAllowed}
      closeOnBackdrop={!isBusy}
    >
      <WorkspaceModal
        title="处理未关联食材"
        description="这些食材还没有关联到食材库，处理后才能保存菜谱。"
        eyebrow="保存前确认"
        busy={isBusy}
        onClose={closeIfAllowed}
        className="recipe-ingredient-resolution-modal"
        footerActions={
          <FormActions
            primaryLabel="重新保存"
            primaryDisabled={unresolvedCount > 0}
            secondaryLabel="稍后处理"
            isSubmitting={Boolean(props.isCreatingIngredient)}
            onSecondary={closeIfAllowed}
            onPrimary={props.onRetrySave}
          />
        }
      >
        <div className="recipe-ingredient-resolution-dialog">
          <section className="recipe-ingredient-resolution-summary">
            <div>
            <h3>{unresolvedCount > 0 ? '需要逐项确认' : '食材处理完成'}</h3>
            <p>{unresolvedCount > 0 ? '可以匹配已有食材、创建新食材，或移除不需要扣库存的食材。' : '现在可以重新保存菜谱。'}</p>
            </div>
            <Badge>{unresolvedCount} 项</Badge>
          </section>

          {unresolvedCount > 0 ? (
            <div className="recipe-ingredient-resolution-list">
              {props.targets.map((target) => (
                <RecipeIngredientCandidateSearch
                  key={`${target.rowId ?? target.index}-${target.reason}`}
                  target={target}
                  ingredients={props.ingredients}
                  isCreatingIngredient={props.isCreatingIngredient}
                  onResolveWithIngredient={props.onResolveWithIngredient}
                  onCreateIngredient={props.onCreateIngredient}
                  onRemoveIngredientRow={props.onRemoveIngredientRow}
                />
              ))}
            </div>
          ) : (
            <EmptyState title="没有需要处理的食材" description="已为所有食材完成关联，或已从菜谱中移除。" />
          )}

        </div>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
