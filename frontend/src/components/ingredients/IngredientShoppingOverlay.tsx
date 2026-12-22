import { useMemo, useState, type FormEvent } from 'react';
import type { Food, Ingredient, IngredientUnitConversion } from '../../api/types';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { ActionButton, Badge, ConfirmDialog, FormActions, InlineBanner, OperationLoadingOverlay, QuantityUnitField, SearchableResourceSelect, WorkspaceModal } from '../ui-kit';
import { EntityDeletionDangerZone } from '../../features/deletion/EntityDeletionDangerZone';
import { resolvePreferredIngredientUnit } from '../../lib/ingredientUnits';
import { tracksIngredientQuantity } from '../../lib/ingredientTracking';
import { resolveMediaUrl } from '../../lib/assets';
import { useIngredientResourceSearch } from '../../hooks/useIngredientResourceSearch';
import { buildUnitPresetOptions, type ShoppingDialogFormState } from './ingredientWorkspaceForms';

type IngredientShoppingOverlayProps = {
  closeOverlay: () => void;
  ingredients: Ingredient[];
  foods: Food[];
  shoppingForm: ShoppingDialogFormState;
  setShoppingForm: (next: ShoppingDialogFormState) => void;
  selectedShoppingIngredient: Ingredient | null;
  selectedShoppingFood: Food | null;
  selectedShoppingIngredientPreview?: string;
  selectedShoppingFoodPreview?: string;
  selectedShoppingIngredientMeta: string[];
  selectedShoppingFoodMeta: string[];
  shoppingIngredientUnitOptions: IngredientUnitConversion[];
  shoppingQuantityValue: number;
  shoppingQuantityStep: number;
  shoppingQuantityQuickValues: number[];
  submitShopping: (event: FormEvent<HTMLFormElement>) => Promise<void>;
  onDeleteShopping?: () => Promise<void>;
  isCreatingShopping?: boolean;
  isDeletingShopping?: boolean;
  isEditing?: boolean;
  isEditingCompleted?: boolean;
  errorMessage?: string | null;
};

export function IngredientShoppingOverlay(props: IngredientShoppingOverlayProps) {
  const [confirmDeleteOpen, setConfirmDeleteOpen] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const shoppingFormId = 'ingredient-shopping-overlay-form';
  const isBusy = Boolean(props.isCreatingShopping || props.isDeletingShopping);
  const shoppingUnitOptions = buildUnitPresetOptions(props.shoppingForm.unit || '个');
  const selectedTarget = props.selectedShoppingFood ?? props.selectedShoppingIngredient;
  const tracksQuantity = props.selectedShoppingFood
    ? true
    : props.selectedShoppingIngredient
      ? tracksIngredientQuantity(props.selectedShoppingIngredient)
      : true;
  const ingredientSearch = useIngredientResourceSearch(props.shoppingForm.title, {
    enabled: !props.selectedShoppingIngredient,
    fallbackIngredients: props.ingredients,
  });
  const shoppingQuantityUnitOptions = useMemo(() => {
    const foodDefaultUnit = props.selectedShoppingFood?.default_unit || props.selectedShoppingFood?.stock_unit || '';
    const currentUnit = props.shoppingForm.unit || foodDefaultUnit || props.selectedShoppingIngredient?.default_unit || '份';
    const units = props.selectedShoppingFood
      ? [currentUnit, foodDefaultUnit || '份', ...shoppingUnitOptions]
      : props.selectedShoppingIngredient
      ? [currentUnit, ...props.shoppingIngredientUnitOptions.map((option) => option.unit)]
      : [currentUnit, ...shoppingUnitOptions];
    return units
      .filter((unit, index, list) => unit && list.indexOf(unit) === index)
      .map((unit) => ({ value: unit, label: unit }));
  }, [props.selectedShoppingFood, props.selectedShoppingIngredient, props.shoppingForm.unit, props.shoppingIngredientUnitOptions, shoppingUnitOptions]);
  const readyFoodOptions = useMemo(() => {
    const query = props.shoppingForm.title.trim();
    return props.foods
      .filter((food) => ['readyMade', 'instant', 'packaged'].includes(food.type))
      .filter((food) => !query || food.name.includes(query) || food.category.includes(query))
      .slice(0, 20);
  }, [props.foods, props.shoppingForm.title]);
  const selectIngredient = (ingredient: Ingredient) => {
    props.setShoppingForm({
      ...props.shoppingForm,
      targetType: 'ingredient',
      ingredientId: ingredient.id,
      foodId: '',
      title: ingredient.name,
      unit: resolvePreferredIngredientUnit(ingredient, props.shoppingForm.unit) || ingredient.default_unit,
      reason: props.shoppingForm.reason,
    });
  };
  const selectFood = (food: Food) => {
    props.setShoppingForm({
      ...props.shoppingForm,
      targetType: 'food',
      ingredientId: '',
      foodId: food.id,
      title: food.name,
      unit: food.default_unit || food.stock_unit || '份',
      reason: props.shoppingForm.reason || '补充成品库存',
    });
  };

  const isFreeText = props.shoppingForm.targetType === 'free_text' || !selectedTarget;
  const canSubmit = Boolean(selectedTarget) || (isFreeText && props.shoppingForm.title.trim().length > 0);
  const deleteTitle = props.shoppingForm.title.trim() || selectedTarget?.name || '该采购项';

  async function handleConfirmDelete() {
    if (!props.onDeleteShopping || isBusy) return;
    await props.onDeleteShopping();
    setConfirmDeleteOpen(false);
  }

  return (
    <>
    <WorkspaceModal
      title={
        props.isEditing
          ? props.isEditingCompleted
            ? '修改已购记录'
            : '修改待买内容'
          : '新增采购内容'
      }
      description={props.isEditing ? '调整数量、单位或备注后即可保存。' : '可从已有食材或成品速食中选择，也可以直接添加其他采购。'}
      closeLabel="关闭"
      closeAriaLabel="关闭"
      className="workspace-modal-medium shopping-quick-modal"
      onClose={props.closeOverlay}
      busy={isBusy}
      footerActions={
        <FormActions
          className="shopping-quick-actions"
          primaryLabel={props.isEditing ? '保存修改' : '加入采购清单'}
          primaryType="submit"
          primaryForm={shoppingFormId}
          primaryDisabled={!canSubmit}
          isSubmitting={isBusy}
          secondaryLabel="取消"
          onSecondary={props.closeOverlay}
        />
      }
    >
      <form
        id={shoppingFormId}
        className={[
          'shopping-quick-form',
          'ui-operation-loading-host',
          props.isCreatingShopping ? 'is-busy' : '',
        ].filter(Boolean).join(' ')}
        aria-busy={Boolean(props.isCreatingShopping)}
        onSubmit={(event) => void props.submitShopping(event)}
      >
        <OperationLoadingOverlay
          active={Boolean(props.isCreatingShopping)}
          title={props.isEditing ? '正在保存修改' : '正在加入采购清单'}
        />
        <div className="shopping-quick-scroll">
          {props.errorMessage ? (
            <div className="ingredient-overlay-inline-error" role="alert">
              {props.errorMessage}
            </div>
          ) : null}
          {selectedTarget ? (
            <section className="ingredients-restock-identity-card">
              <div className="ingredients-restock-identity-media">
                <MediaWithPlaceholder
                  src={props.selectedShoppingFood ? props.selectedShoppingFoodPreview : props.selectedShoppingIngredientPreview}
                  alt={selectedTarget.name}
                />
              </div>
              <div className="ingredients-restock-identity-copy">
                <div className="ingredients-restock-identity-head">
                  <div>
                    <h4>{selectedTarget.name}</h4>
                    <p>{(props.selectedShoppingFood ? props.selectedShoppingFoodMeta : props.selectedShoppingIngredientMeta).join(' · ')}</p>
                  </div>
                  <div className="ingredients-restock-identity-actions">
                    <Badge>{props.selectedShoppingFood ? '成品速食' : '已有食材'}</Badge>
                    <ActionButton
                      type="button"
                      tone="secondary"
                      size="compact"
                      className="ingredients-shopping-switch-target"
                      onClick={() =>
                        props.setShoppingForm({
                          ...props.shoppingForm,
                          targetType: 'free_text',
                          ingredientId: '',
                          foodId: '',
                          unit: props.shoppingForm.unit || '份',
                        })
                      }
                    >
                      改为其他采购
                    </ActionButton>
                  </div>
                </div>
              </div>
            </section>
          ) : (
            <div className="shopping-quick-name-field">
              <span>名称</span>
              <SearchableResourceSelect
                ariaLabel="选择采购食材或输入其他采购"
                placeholder="输入名称，或点击选择已有食材与成品"
                value=""
                query={props.shoppingForm.title}
                listOpen={pickerOpen}
                presentation="popover"
                loading={ingredientSearch.isSearching}
                loadingMore={ingredientSearch.isFetchingNextPage}
                hasMore={ingredientSearch.hasMore}
                loadMoreText="加载更多食材"
                loadingMoreText="正在加载更多食材…"
                options={ingredientSearch.ingredients.map((ingredient) => ({
                  id: `ingredient:${ingredient.id}`,
                  label: ingredient.name,
                  description: `${ingredient.category || '食材'} · 默认 ${ingredient.default_unit || '个'}`,
                  image: <MediaWithPlaceholder src={resolveMediaUrl(ingredient.image, 'thumb')} alt="" showLabel={false} />,
                })).concat(
                  readyFoodOptions.map((food) => ({
                    id: `food:${food.id}`,
                    label: food.name,
                    description: `${food.category || '成品速食'} · ${food.default_storage || food.storage_location || '常温'} · 默认 ${food.default_unit || food.stock_unit || '份'}`,
                    image: <MediaWithPlaceholder src={resolveMediaUrl(food.images?.[0], 'thumb')} alt="" showLabel={false} />,
                  }))
                ).concat(
                  props.shoppingForm.title.trim()
                    ? [
                        {
                          id: 'free_text:other',
                          label: `其他采购：${props.shoppingForm.title.trim()}`,
                          description: '不关联食材，仅添加其他采购',
                          image: <MediaWithPlaceholder src={undefined} alt="" showLabel={false} />,
                        },
                      ]
                    : []
                )}
                emptyText={ingredientSearch.isSearching ? '正在搜索…' : '没有找到匹配内容，可继续输入，或选择“其他采购”。'}
                onSearchFocus={() => setPickerOpen(true)}
                onSearchClick={() => setPickerOpen(true)}
                onSearchBlur={() => setPickerOpen(false)}
                onSearchCompositionStart={ingredientSearch.onCompositionStart}
                onSearchCompositionEnd={ingredientSearch.onCompositionEnd}
                onQueryChange={(nextTitle) => {
                  setPickerOpen(true);
                  // Typing never auto-binds by title; binding is always an explicit selection.
                  props.setShoppingForm({
                    ...props.shoppingForm,
                    targetType: 'free_text',
                    ingredientId: '',
                    foodId: '',
                    title: nextTitle,
                    unit: props.shoppingForm.unit || '份',
                  });
                }}
                onLoadMore={() => {
                  if (ingredientSearch.hasMore && !ingredientSearch.isFetchingNextPage) {
                    void ingredientSearch.fetchNextPage();
                  }
                }}
                onChange={(optionId) => {
                  setPickerOpen(false);
                  const [kind, rawId = ''] = optionId.split(':');
                  if (kind === 'ingredient') {
                    const ingredient = ingredientSearch.findIngredientById(rawId);
                    if (ingredient) selectIngredient(ingredient);
                    return;
                  }
                  if (kind === 'food') {
                    const food = props.foods.find((item) => item.id === rawId);
                    if (food) selectFood(food);
                    return;
                  }
                  if (kind === 'free_text') {
                    props.setShoppingForm({
                      ...props.shoppingForm,
                      targetType: 'free_text',
                      ingredientId: '',
                      foodId: '',
                      unit: props.shoppingForm.unit || '份',
                    });
                  }
                }}
              />
              {props.shoppingForm.title.trim() && (
                <p className="subtle">
                  当前为<strong>其他采购</strong>：不会按名称自动关联食材。需要对应食材或成品时，请从列表中明确选择。
                </p>
              )}
            </div>
          )}

          {tracksQuantity ? (
            <section className="ingredients-restock-field-group ingredients-restock-quantity-section">
              <QuantityUnitField
                className="ingredients-shopping-quantity-field"
                quantity={props.shoppingForm.quantity}
                unit={props.shoppingForm.unit || props.selectedShoppingFood?.default_unit || props.selectedShoppingFood?.stock_unit || props.selectedShoppingIngredient?.default_unit || '份'}
                unitOptions={shoppingQuantityUnitOptions}
                onQuantityChange={(quantity) =>
                  props.setShoppingForm({
                    ...props.shoppingForm,
                    quantity,
                  })
                }
                onUnitChange={(unit) =>
                  props.setShoppingForm({
                    ...props.shoppingForm,
                    unit,
                  })
                }
              />
            </section>
          ) : (
            <InlineBanner tone="info" role="note">
              这项食材按“有没有库存”记录，无需填写具体采购数量；买回后可直接标记为充足。
            </InlineBanner>
          )}

          <section className="ingredients-restock-field-group">
            <div className="ingredients-restock-field-head">
              <span>备注</span>
              <p className="subtle">补充备注，方便之后查看。</p>
            </div>
            <input
              className="text-input"
              placeholder="例如：备一份新的，替换临期库存"
              value={props.shoppingForm.reason}
              onChange={(event) =>
                props.setShoppingForm({ ...props.shoppingForm, reason: event.target.value })
              }
            />
          </section>

          {props.isEditing && props.onDeleteShopping ? (
            <EntityDeletionDangerZone
              title="删除这条采购项"
              description="删除后将从采购清单移除，不会影响已有库存。"
              actionLabel="删除采购项"
              loadingLabel="删除中…"
              disabled={isBusy}
              isLoading={Boolean(props.isDeletingShopping)}
              onTrigger={() => setConfirmDeleteOpen(true)}
            />
          ) : null}

        </div>
      </form>
    </WorkspaceModal>
    <ConfirmDialog
      open={confirmDeleteOpen}
      portal
      tone="danger"
      title="确认删除采购项？"
      description={`删除后将从采购清单移除「${deleteTitle}」，不会改动已有库存。`}
      confirmLabel={props.isDeletingShopping ? '删除中…' : '确认删除'}
      cancelLabel="保留"
      closeLabel="关闭"
      isSubmitting={Boolean(props.isDeletingShopping)}
      rootClassName="ingredient-workspace-overlay-root"
      onConfirm={() => void handleConfirmDelete()}
      onCancel={() => setConfirmDeleteOpen(false)}
    />
    </>
  );
}
