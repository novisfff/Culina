import { useMemo } from 'react';
import type { Ingredient, RecipeIngredient } from '../../api/types/recipe';
import { resolveMediaUrl } from '../../lib/assets';
import { resolvePreferredIngredientUnit } from '../../lib/ingredientUnits';
import { useIngredientResourceSearch } from '../../hooks/useIngredientResourceSearch';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { Badge, EmptyState, FormActions, QuantityUnitField, SearchableResourceSelect, StateBlock, WorkspaceModal, WorkspaceOverlayFrame } from '../ui-kit';
import {
  buildRecipeIngredientAvailabilityMap,
  buildShoppingDraftSourceLabel,
  buildShoppingPayloadsFromDrafts,
  buildShoppingRequirementLabel,
  formatShoppingQuantity,
  getRecipeShoppingRequirement,
  type RecipeShoppingCustomForm,
  type RecipeShoppingDraftItem,
} from './RecipeWorkspaceModel';
import { RecipeUiIcon } from './RecipeWorkspaceCards';
import type { RecipeCardViewModel } from './workspaceModel';

type RecipeShoppingDialogProps = {
  card: RecipeCardViewModel;
  ingredients: Ingredient[];
  drafts: RecipeShoppingDraftItem[];
  customForm: RecipeShoppingCustomForm;
  isIngredientPickerOpen: boolean;
  isCreatingShopping?: boolean;
  submitError?: string | null;
  unitOptions: string[];
  resolveIngredientImageUrl: (ingredient: Ingredient | null | undefined, fallbackName: string) => string;
  onClose: () => void;
  onUpdateDraft: (
    itemId: string,
    patch: Partial<Pick<RecipeShoppingDraftItem, 'title' | 'quantity' | 'unit' | 'reason' | 'quantityMode' | 'displayLabel' | 'ingredientId'>>
  ) => void;
  onAdjustDraftQuantity: (itemId: string, delta: number) => void;
  onRemoveDraft: (itemId: string) => void;
  onAddRecipeIngredient: (item: RecipeIngredient) => void;
  onChangeCustomForm: (form: RecipeShoppingCustomForm) => void;
  onSetIngredientPickerOpen: (open: boolean) => void;
  onSelectIngredientOption: (ingredient: Ingredient) => void;
  onAdjustCustomQuantity: (delta: number) => void;
  onAddCustomDraft: () => void;
  onSubmit: () => void;
};

export function RecipeShoppingDialog(props: RecipeShoppingDialogProps) {
  const ingredientSearch = useIngredientResourceSearch(props.customForm.title, {
    fallbackIngredients: props.ingredients,
  });
  const isCreatingShopping = Boolean(props.isCreatingShopping);
  const validDraftCount = buildShoppingPayloadsFromDrafts(props.drafts).length;
  const availabilityMap = useMemo(() => buildRecipeIngredientAvailabilityMap(props.card), [props.card]);

  function closeIfAllowed() {
    if (!isCreatingShopping) {
      props.onClose();
    }
  }

  return (
    <WorkspaceOverlayFrame
      rootClassName="recipe-workspace-overlay-root"
      onClose={closeIfAllowed}
      closeOnBackdrop={!isCreatingShopping}
      busy={isCreatingShopping}
    >
      <WorkspaceModal
        title="加入采购清单"
        description={props.card.recipe.title}
        eyebrow="采购确认"
        closeLabel="关闭"
        closeAriaLabel="关闭采购确认"
        onClose={closeIfAllowed}
        busy={isCreatingShopping}
        className="recipe-shopping-modal"
        footerInfo={
          <div className="recipe-shopping-footer-summary">
            <span><RecipeUiIcon name="clipboard" /></span>
            <p>已选择 <strong>{validDraftCount} 项</strong></p>
          </div>
        }
        footerActions={
          <FormActions
            className="recipe-shopping-actions"
            primaryLabel={props.submitError ? '重试剩余项' : '确认加入'}
            primaryDisabled={validDraftCount === 0}
            isSubmitting={isCreatingShopping}
            secondaryLabel="取消"
            onPrimary={props.onSubmit}
            onSecondary={closeIfAllowed}
          />
        }
      >
        <div className="recipe-shopping-dialog">
          {props.submitError ? (
            <StateBlock status="error" title="仍有内容未加入采购清单" description={props.submitError} />
          ) : null}
          <section className="recipe-shopping-draft-section">
            <div className="recipe-shopping-section-head">
              <div>
                <h3>待加入采购清单</h3>
                <p>确认数量和单位后，再加入采购清单。</p>
              </div>
              <Badge>{props.drafts.length} 项</Badge>
            </div>
            {props.drafts.length > 0 ? (
              <div className="recipe-shopping-draft-list">
                {props.drafts.map((item) => {
                  const linkedIngredient =
                    (item.ingredientId ? props.ingredients.find((ingredient) => ingredient.id === item.ingredientId) ?? null : null) ??
                    props.ingredients.find((ingredient) => ingredient.name === item.title) ??
                    null;
                  const usesPresenceQuantity = item.quantityMode === 'not_track_quantity';
                  return (
                    <article key={item.id} className="recipe-shopping-draft-row">
                      <div className="recipe-shopping-media">
                        <MediaWithPlaceholder
                          src={linkedIngredient?.image ? props.resolveIngredientImageUrl(linkedIngredient, item.title) : null}
                          alt={item.title || '待买内容'}
                          emptyLabel="还没有图片"
                          showLabel={false}
                        />
                      </div>
                      <div className="recipe-shopping-draft-main">
                        <div className="recipe-shopping-draft-title">
                          <strong>{item.title || '未命名食材'}</strong>
                          <span className={`recipe-shopping-pill tone-${item.requirement}`}>{buildShoppingRequirementLabel(item.requirement)}</span>
                          <span className="recipe-shopping-pill">{buildShoppingDraftSourceLabel(item.source)}</span>
                          {usesPresenceQuantity && <span className="recipe-shopping-pill tone-presence">只记录是否有库存</span>}
                        </div>
                        <input
                          className="text-input"
                          value={item.title}
                          placeholder="待买内容名称"
                          disabled={isCreatingShopping}
                          onChange={(event) => props.onUpdateDraft(item.id, { title: event.target.value })}
                        />
                      </div>
                      <div className="recipe-shopping-draft-controls">
                        {usesPresenceQuantity ? (
                          <label className="recipe-shopping-presence-control">
                            <span>需要补充</span>
                            <input
                              value={item.displayLabel ?? '需要补充'}
                              placeholder="需要补充"
                              disabled={isCreatingShopping}
                              onChange={(event) => props.onUpdateDraft(item.id, { displayLabel: event.target.value })}
                            />
                          </label>
                        ) : (
                          <QuantityUnitField
                            quantity={item.quantity === '' || item.quantity === null || item.quantity === undefined ? '' : String(item.quantity)}
                            unit={item.unit || '份'}
                            unitOptions={[item.unit || '份', ...props.unitOptions]
                              .filter((unit, index, list) => unit && list.indexOf(unit) === index)
                              .map((unit) => ({ value: unit, label: unit }))}
                            quantityDisabled={isCreatingShopping}
                            unitDisabled={isCreatingShopping}
                            onQuantityChange={(value) => props.onUpdateDraft(item.id, { quantity: value })}
                            onUnitChange={(unit) => props.onUpdateDraft(item.id, { unit })}
                          />
                        )}
                        <button className="recipe-shopping-delete-button" type="button" onClick={() => props.onRemoveDraft(item.id)} disabled={isCreatingShopping}>删除</button>
                      </div>
                    </article>
                  );
                })}
              </div>
            ) : (
              <EmptyState title="还没有待买内容" description="可以点击下方已有食材的加号，或从食材库选择要补买的食材。" />
            )}
          </section>

          <section className="recipe-shopping-candidate-section">
            <div className="recipe-shopping-section-head compact">
              <div>
                <h3>菜谱中的食材</h3>
                <p>点击加号加入采购清单。</p>
              </div>
            </div>
            <div className="recipe-shopping-candidate-list">
              {props.card.recipe.ingredient_items.map((item) => {
                const availability = availabilityMap.get(item.id);
                const alreadyAdded = props.drafts.some((draft) => draft.recipeIngredientId === item.id);
                const requirement = getRecipeShoppingRequirement(item);
                const linkedIngredient = item.ingredient_id ? props.ingredients.find((ingredient) => ingredient.id === item.ingredient_id) ?? null : null;
                const canAddIngredient = Boolean(item.ingredient_id);
                return (
                  <article key={item.id} className="recipe-shopping-candidate-row">
                    <div className="recipe-shopping-candidate-media">
                      <MediaWithPlaceholder
                        src={linkedIngredient?.image ? props.resolveIngredientImageUrl(linkedIngredient, item.ingredient_name) : null}
                        alt={item.ingredient_name}
                        emptyLabel="还没有图片"
                        showLabel={false}
                      />
                    </div>
                    <div>
                      <strong>{item.ingredient_name}</strong>
                      <span>
                        {formatShoppingQuantity(item.quantity)} {item.unit} · {buildShoppingRequirementLabel(requirement)} ·{' '}
                        {props.card.availabilityKnown === false
                          ? '待确认库存'
                          : availability?.ready
                            ? '已备齐'
                            : availability?.shortageType === 'presence'
                              ? '需要补充'
                              : availability
                                ? `缺少 ${formatShoppingQuantity(availability.missingQuantity)} ${availability.unit}`
                                : '还没有库存信息'}
                      </span>
                    </div>
                    <button
                      type="button"
                      aria-label={alreadyAdded ? `${item.ingredient_name}已加入采购清单` : canAddIngredient ? `将${item.ingredient_name}加入采购清单` : `请先创建${item.ingredient_name}食材`}
                      disabled={isCreatingShopping || alreadyAdded || !canAddIngredient}
                      onClick={() => props.onAddRecipeIngredient(item)}
                    >
                      {alreadyAdded ? '已加入' : canAddIngredient ? <RecipeUiIcon name="plus" /> : '先创建食材'}
                    </button>
                  </article>
                );
              })}
            </div>
          </section>

          <section className="recipe-shopping-custom-section">
            <div className="recipe-shopping-section-head compact">
              <div>
                <h3>从食材库添加</h3>
                <p>先选择已有食材，再补数量和单位。</p>
              </div>
            </div>
            <div className="recipe-shopping-custom-row">
              <SearchableResourceSelect
                ariaLabel="从食材库添加"
                placeholder="搜索食材库"
                value={props.customForm.ingredientId ?? ''}
                query={props.customForm.title}
                listOpen={props.isIngredientPickerOpen}
                presentation="popover"
                loading={ingredientSearch.isSearching}
                loadingMore={ingredientSearch.isFetchingNextPage}
                hasMore={ingredientSearch.hasMore}
                disabled={isCreatingShopping}
                loadMoreText="加载更多食材"
                loadingMoreText="正在加载更多食材…"
                options={ingredientSearch.ingredients.map((ingredient) => ({
                  id: ingredient.id,
                  label: ingredient.name,
                  description: `${ingredient.category || '食材'} · 默认 ${ingredient.default_unit || '个'}`,
                  image: <MediaWithPlaceholder src={resolveMediaUrl(ingredient.image, 'thumb')} alt="" />,
                }))}
                emptyText={ingredientSearch.isSearching ? '正在搜索…' : '没有匹配的食材，请先到食材库添加。'}
                onSearchFocus={() => props.onSetIngredientPickerOpen(true)}
                onSearchBlur={() => props.onSetIngredientPickerOpen(false)}
                onSearchClear={() => {
                  props.onChangeCustomForm({
                    ...props.customForm,
                    ingredientId: null,
                    title: '',
                  });
                  props.onSetIngredientPickerOpen(true);
                }}
                onSearchCompositionStart={ingredientSearch.onCompositionStart}
                onSearchCompositionEnd={ingredientSearch.onCompositionEnd}
                onQueryChange={(nextTitle) => {
                  const matched = ingredientSearch.findIngredientByName(nextTitle);
                  props.onChangeCustomForm({
                    ...props.customForm,
                    ingredientId: matched?.id ?? null,
                    title: nextTitle,
                    unit: matched
                      ? resolvePreferredIngredientUnit(matched, props.customForm.unit) || matched.default_unit
                      : props.customForm.unit,
                  });
                  props.onSetIngredientPickerOpen(true);
                }}
                onLoadMore={() => {
                  if (ingredientSearch.hasMore && !ingredientSearch.isFetchingNextPage) {
                    void ingredientSearch.fetchNextPage();
                  }
                }}
                onChange={(ingredientId) => {
                  const ingredient = ingredientSearch.findIngredientById(ingredientId);
                  if (ingredient) props.onSelectIngredientOption(ingredient);
                }}
              />
              <QuantityUnitField
                className="recipe-shopping-custom-quantity"
                quantity={props.customForm.quantity}
                unit={props.customForm.unit || '份'}
                unitOptions={[props.customForm.unit || '份', ...props.unitOptions]
                  .filter((unit, index, list) => unit && list.indexOf(unit) === index)
                  .map((unit) => ({ value: unit, label: unit }))}
                onQuantityChange={(quantity) => props.onChangeCustomForm({ ...props.customForm, quantity })}
                onUnitChange={(unit) => props.onChangeCustomForm({ ...props.customForm, unit })}
                quantityDisabled={isCreatingShopping}
                unitDisabled={isCreatingShopping}
              />
              <button className="recipe-shopping-add-button" type="button" onClick={props.onAddCustomDraft} disabled={isCreatingShopping || !props.customForm.ingredientId}>加入</button>
            </div>
          </section>

        </div>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
