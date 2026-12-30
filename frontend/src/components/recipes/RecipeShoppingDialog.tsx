import { useMemo } from 'react';
import type { Ingredient, RecipeIngredient } from '../../api/types/recipe';
import { resolveMediaUrl } from '../../lib/assets';
import { tracksIngredientQuantity } from '../../lib/ingredientTracking';
import { resolvePreferredIngredientUnit } from '../../lib/ingredientUnits';
import { useIngredientResourceSearch } from '../../hooks/useIngredientResourceSearch';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import {
  Badge,
  FormActions,
  QuantityUnitField,
  SearchableResourceSelect,
  StateBlock,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../ui-kit';
import {
  buildRecipeIngredientAvailabilityMap,
  buildShoppingPayloadsFromDrafts,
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

type RowStatusTone = 'warn' | 'ok' | 'neutral';

function getQuantityStep(unit: string, rawQuantity: string) {
  const normalizedUnit = unit.trim().toLowerCase();
  const numeric = Number(rawQuantity);
  if ((normalizedUnit === 'g' || normalizedUnit === 'ml' || normalizedUnit === '克' || normalizedUnit === '毫升') && Number.isFinite(numeric) && numeric >= 50) {
    return 50;
  }
  return 1;
}

export function RecipeShoppingDialog(props: RecipeShoppingDialogProps) {
  const ingredientSearch = useIngredientResourceSearch(props.customForm.title, {
    fallbackIngredients: props.ingredients,
  });
  const isCreatingShopping = Boolean(props.isCreatingShopping);
  const validDraftCount = buildShoppingPayloadsFromDrafts(props.drafts).length;
  const availabilityMap = useMemo(() => buildRecipeIngredientAvailabilityMap(props.card), [props.card]);

  const ingredientById = useMemo(
    () => new Map(props.ingredients.map((ingredient) => [ingredient.id, ingredient])),
    [props.ingredients],
  );

  const { recipeRows, extraDrafts, shortageRows, otherRows } = useMemo(() => {
    const matchedDraftIds = new Set<string>();
    const shortageByRecipeIngredientId = new Map<string, RecipeCardViewModel['shortages'][number]>();
    const shortageByIngredientId = new Map<string, RecipeCardViewModel['shortages'][number]>();
    for (const shortage of props.card.shortages) {
      if (shortage.recipeIngredientId && !shortageByRecipeIngredientId.has(shortage.recipeIngredientId)) {
        shortageByRecipeIngredientId.set(shortage.recipeIngredientId, shortage);
      }
      if (shortage.ingredientId && !shortageByIngredientId.has(shortage.ingredientId)) {
        shortageByIngredientId.set(shortage.ingredientId, shortage);
      }
    }
    const hasLiveShortageSignal = props.card.shortages.length > 0;

    const rows = props.card.recipe.ingredient_items.map((item) => {
      const matchedDraft =
        props.drafts.find((draft) => !matchedDraftIds.has(draft.id) && draft.recipeIngredientId === item.id) ??
        props.drafts.find(
          (draft) =>
            !matchedDraftIds.has(draft.id) &&
            !draft.recipeIngredientId &&
            draft.source !== 'custom' &&
            Boolean(item.ingredient_id) &&
            draft.ingredientId === item.ingredient_id,
        ) ??
        null;
      if (matchedDraft) {
        matchedDraftIds.add(matchedDraft.id);
      }

      const linkedIngredient =
        (item.ingredient_id ? ingredientById.get(item.ingredient_id) ?? null : null) ??
        props.ingredients.find((ingredient) => ingredient.name === item.ingredient_name) ??
        null;
      const availability = availabilityMap.get(item.id);
      const fallbackShortage =
        shortageByRecipeIngredientId.get(item.id) ??
        (item.ingredient_id ? shortageByIngredientId.get(item.ingredient_id) : undefined);
      const effectiveShortage =
        props.card.availabilityKnown !== false && availability
          ? (!availability.ready ? availability : null)
          : fallbackShortage ?? null;
      const isShortage = Boolean(effectiveShortage);
      const isReady =
        (props.card.availabilityKnown !== false && Boolean(availability?.ready)) ||
        (hasLiveShortageSignal && !effectiveShortage && Boolean(item.ingredient_id));
      const usesPresenceQuantity =
        matchedDraft?.quantityMode === 'not_track_quantity' ||
        effectiveShortage?.shortageType === 'presence' ||
        Boolean(linkedIngredient && !tracksIngredientQuantity(linkedIngredient));
      const requirement = getRecipeShoppingRequirement(item);
      const canAddIngredient = Boolean(item.ingredient_id);

      let statusLabel = '';
      let statusTone: RowStatusTone = 'neutral';
      if (!canAddIngredient) {
        statusLabel = '先创建食材';
        statusTone = 'neutral';
      } else if (effectiveShortage) {
        statusLabel =
          effectiveShortage.shortageType === 'presence'
            ? '家中暂无'
            : `缺 ${formatShoppingQuantity(effectiveShortage.missingQuantity)} ${effectiveShortage.unit}`;
        statusTone = 'warn';
      } else if (isReady) {
        statusLabel = '已备齐';
        statusTone = 'ok';
      } else if (props.card.availabilityKnown === false) {
        statusLabel = '待确认库存';
        statusTone = 'neutral';
      } else {
        statusLabel = '无库存记录';
        statusTone = 'neutral';
      }

      let metaText = '';
      if (!canAddIngredient) {
        metaText = '未关联食材库，请先创建后再采购';
      } else if (usesPresenceQuantity) {
        metaText = '常备调料 · 仅记有无';
      } else if (effectiveShortage && 'availableQuantity' in effectiveShortage) {
        metaText = `库存 ${formatShoppingQuantity(effectiveShortage.availableQuantity)} ${effectiveShortage.unit} · 菜谱需 ${formatShoppingQuantity(item.quantity)} ${item.unit}`;
      } else {
        metaText = `菜谱需 ${formatShoppingQuantity(item.quantity)} ${item.unit}`;
      }

      return {
        item,
        draft: matchedDraft,
        linkedIngredient,
        availability,
        isShortage,
        isReady,
        usesPresenceQuantity,
        requirement,
        canAddIngredient,
        statusLabel,
        statusTone,
        metaText,
      };
    });

    const extras = props.drafts.filter((draft) => !matchedDraftIds.has(draft.id));
    const shortages = rows.filter((row) => row.isShortage);
    const others = rows.filter((row) => !row.isShortage);
    return {
      recipeRows: rows,
      extraDrafts: extras,
      shortageRows: shortages,
      otherRows: others,
    };
  }, [availabilityMap, ingredientById, props.card.availabilityKnown, props.card.recipe.ingredient_items, props.card.shortages, props.drafts, props.ingredients]);

  const selectableRecipeRows = recipeRows.filter((row) => row.canAddIngredient);
  const checkedRecipeRows = recipeRows.filter((row) => Boolean(row.draft));
  const checkedRecipeCount = checkedRecipeRows.length;
  const readyRecipeCount = recipeRows.filter((row) => row.isReady).length;
  const selectableShortageRows = shortageRows.filter((row) => row.canAddIngredient);
  const allSelectableChecked =
    selectableRecipeRows.length > 0 &&
    selectableRecipeRows.every((row) => Boolean(row.draft));
  const onlyShortagesChecked =
    selectableShortageRows.length > 0 &&
    selectableShortageRows.every((row) => Boolean(row.draft)) &&
    checkedRecipeRows.every((row) => row.isShortage);

  const selectedCustomIngredient = useMemo(() => {
    if (!props.customForm.ingredientId) return null;
    return (
      ingredientSearch.findIngredientById(props.customForm.ingredientId) ??
      ingredientById.get(props.customForm.ingredientId) ??
      null
    );
  }, [ingredientById, ingredientSearch, props.customForm.ingredientId]);
  const customUsesPresenceQuantity = Boolean(selectedCustomIngredient && !tracksIngredientQuantity(selectedCustomIngredient));

  const headerDescription = useMemo(() => {
    const title = props.card.recipe.title;
    if (shortageRows.length > 0 && readyRecipeCount > 0) {
      return `${title} · 缺 ${shortageRows.length} 项，已备齐 ${readyRecipeCount} 项`;
    }
    if (shortageRows.length > 0) {
      return `${title} · 缺 ${shortageRows.length} 项`;
    }
    if (props.card.availabilityKnown !== false && recipeRows.length > 0 && readyRecipeCount === recipeRows.length) {
      return `${title} · 食材已备齐，可按需勾选补买`;
    }
    return title;
  }, [props.card.availabilityKnown, props.card.recipe.title, readyRecipeCount, recipeRows.length, shortageRows.length]);

  function closeIfAllowed() {
    if (!isCreatingShopping) {
      props.onClose();
    }
  }

  function handleSelectOnlyShortages() {
    if (isCreatingShopping) return;
    for (const row of recipeRows) {
      if (row.isShortage && row.canAddIngredient && !row.draft) {
        props.onAddRecipeIngredient(row.item);
      } else if (!row.isShortage && row.draft) {
        props.onRemoveDraft(row.draft.id);
      }
    }
  }

  function handleSelectAllRecipeItems() {
    if (isCreatingShopping) return;
    for (const row of selectableRecipeRows) {
      if (!row.draft) {
        props.onAddRecipeIngredient(row.item);
      }
    }
  }

  function handleClearRecipeSelection() {
    if (isCreatingShopping) return;
    for (const row of checkedRecipeRows) {
      if (row.draft) {
        props.onRemoveDraft(row.draft.id);
      }
    }
  }

  function renderRecipeRow(row: (typeof recipeRows)[number]) {
    const { item, draft, linkedIngredient, usesPresenceQuantity, requirement, canAddIngredient, statusLabel, statusTone, metaText } = row;
    const isChecked = Boolean(draft);
    const toggleRow = () => {
      if (isCreatingShopping || !canAddIngredient) return;
      if (draft) {
        props.onRemoveDraft(draft.id);
      } else {
        props.onAddRecipeIngredient(item);
      }
    };

    const unitChoices = draft
      ? [draft.unit || '份', ...props.unitOptions]
          .filter((unit, index, list) => unit && list.indexOf(unit) === index)
          .map((unit) => ({ value: unit, label: unit }))
      : [];
    const presenceInputValue = draft ? (draft.displayLabel === '需要补充' ? '' : draft.displayLabel ?? '') : '';
    const step = draft ? getQuantityStep(draft.unit || '份', draft.quantity) : 1;

    return (
      <article
        key={item.id}
        className={`recipe-shopping-item-row ${isChecked ? 'is-checked' : 'is-unchecked'} ${!canAddIngredient ? 'is-unresolved' : ''}`}
      >
        <button
          type="button"
          role="checkbox"
          aria-checked={isChecked}
          aria-label={
            !canAddIngredient
              ? `请先创建${item.ingredient_name}食材`
              : isChecked
                ? `${item.ingredient_name}已加入采购清单，点击取消勾选`
                : `将${item.ingredient_name}加入采购清单`
          }
          className="recipe-shopping-check-btn"
          disabled={isCreatingShopping || !canAddIngredient}
          onClick={toggleRow}
        >
          <span className="recipe-shopping-check-box" aria-hidden="true">
            {isChecked ? (
              <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
                <path d="M3.5 8.2 6.6 11.3 12.6 4.8" />
              </svg>
            ) : null}
          </span>
        </button>

        <div
          className="recipe-shopping-item-media"
          onClick={toggleRow}
        >
          <MediaWithPlaceholder
            src={linkedIngredient?.image ? props.resolveIngredientImageUrl(linkedIngredient, item.ingredient_name) : null}
            alt={item.ingredient_name}
            emptyLabel="还没有图片"
            showLabel={false}
          />
        </div>

        <div className="recipe-shopping-item-info" onClick={toggleRow}>
          <div className="recipe-shopping-item-title-line">
            <strong>{item.ingredient_name}</strong>
            {statusLabel ? (
              <span className={`recipe-shopping-status-chip is-${statusTone} is-desktop-inline`}>
                {statusLabel}
              </span>
            ) : null}
            {requirement === 'optional' ? (
              <span className="recipe-shopping-opt-tag">可选</span>
            ) : null}
          </div>
          <span className="recipe-shopping-item-meta">{metaText}</span>
        </div>

        {statusLabel ? (
          <span className={`recipe-shopping-status-chip is-${statusTone} is-row-end ${isChecked ? 'is-mobile-only' : ''}`}>
            {statusLabel}
          </span>
        ) : null}

        {isChecked && draft ? (
          <div className="recipe-shopping-item-editor">
            {usesPresenceQuantity ? (
              <label className="recipe-shopping-presence-input-wrap">
                <input
                  type="text"
                  value={presenceInputValue}
                  placeholder="补充备注（选填）"
                  aria-label={`${item.ingredient_name}补充备注`}
                  disabled={isCreatingShopping}
                  onChange={(event) => props.onUpdateDraft(draft.id, { displayLabel: event.target.value })}
                />
                <span className="recipe-shopping-presence-edit-icon" aria-hidden="true">
                  <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M11.4 2.6a1.4 1.4 0 0 1 2 2L5.6 12.4l-2.8.8.8-2.8 7.8-7.8Z" />
                  </svg>
                </span>
              </label>
            ) : (
              <>
                <QuantityUnitField
                  className="recipe-shopping-row-qu"
                  quantity={draft.quantity === '' || draft.quantity === null || draft.quantity === undefined ? '' : String(draft.quantity)}
                  unit={draft.unit || '份'}
                  unitOptions={unitChoices}
                  quantityDisabled={isCreatingShopping}
                  unitDisabled={isCreatingShopping}
                  onQuantityChange={(value) => props.onUpdateDraft(draft.id, { quantity: value })}
                  onUnitChange={(unit) => props.onUpdateDraft(draft.id, { unit })}
                />
                <div className="recipe-shopping-step-pair" role="group" aria-label={`调整${item.ingredient_name}数量`}>
                  <button
                    type="button"
                    aria-label={`减少${item.ingredient_name}数量`}
                    disabled={isCreatingShopping}
                    onClick={() => props.onAdjustDraftQuantity(draft.id, -step)}
                  >
                    −
                  </button>
                  <button
                    type="button"
                    aria-label={`增加${item.ingredient_name}数量`}
                    disabled={isCreatingShopping}
                    onClick={() => props.onAdjustDraftQuantity(draft.id, step)}
                  >
                    +
                  </button>
                </div>
              </>
            )}
          </div>
        ) : null}
      </article>
    );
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
        description={headerDescription}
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

          <div className="recipe-shopping-layout">
            <div className="recipe-shopping-main-col">
              {selectableRecipeRows.length > 0 ? (
                <div className="recipe-shopping-quick-bar">
                  <div className="recipe-shopping-quick-pills">
                    {selectableShortageRows.length > 0 ? (
                      <button
                        type="button"
                        className={`recipe-shopping-quick-pill ${onlyShortagesChecked ? 'is-active' : ''}`}
                        disabled={isCreatingShopping}
                        onClick={handleSelectOnlyShortages}
                      >
                        仅选缺料 {selectableShortageRows.length}
                      </button>
                    ) : null}
                    <button
                      type="button"
                      className={`recipe-shopping-quick-pill ${allSelectableChecked ? 'is-active' : ''}`}
                      disabled={isCreatingShopping}
                      onClick={handleSelectAllRecipeItems}
                    >
                      全选 {selectableRecipeRows.length}
                    </button>
                    {checkedRecipeCount > 0 ? (
                      <button
                        type="button"
                        className="recipe-shopping-quick-pill is-ghost"
                        disabled={isCreatingShopping}
                        onClick={handleClearRecipeSelection}
                      >
                        清空
                      </button>
                    ) : null}
                  </div>
                  <span className="recipe-shopping-quick-hint">点击整行勾选或取消</span>
                </div>
              ) : null}

              <section className="recipe-shopping-checklist-card" aria-label="菜谱食材清单">
                <div className="recipe-shopping-card-head">
                  <div className="recipe-shopping-card-title">
                    <h3>菜谱食材清单</h3>
                    <p>勾选后可直接调数量与单位</p>
                  </div>
                  <Badge>已选 {checkedRecipeCount}/{recipeRows.length}</Badge>
                </div>

                {recipeRows.length > 0 ? (
                  <div className="recipe-shopping-item-list">
                    {shortageRows.length > 0 && otherRows.length > 0 ? (
                      <>
                        <div className="recipe-shopping-subdivider is-first">
                          <span>建议补买（库存不足）</span>
                          <span>{shortageRows.length} 项</span>
                        </div>
                        {shortageRows.map(renderRecipeRow)}
                        <div className="recipe-shopping-subdivider">
                          <span>家里已备齐（可按需勾选）</span>
                          <span>{otherRows.length} 项</span>
                        </div>
                        {otherRows.map(renderRecipeRow)}
                      </>
                    ) : (
                      recipeRows.map(renderRecipeRow)
                    )}
                  </div>
                ) : (
                  <p className="recipe-shopping-empty-note">这道菜谱暂未录入食材，可在下方直接从食材库添加采购项。</p>
                )}
              </section>
            </div>

            <aside className="recipe-shopping-side-col">
              <section className="recipe-shopping-overview-card" aria-label="本次采购概览">
                <h4>本次采购概览</h4>
                <div className="recipe-shopping-overview-stats">
                  <div className="recipe-shopping-overview-stat">
                    <span>菜谱勾选</span>
                    <strong className="is-accent">{checkedRecipeCount} 项</strong>
                  </div>
                  <div className="recipe-shopping-overview-stat">
                    <span>顺便多买</span>
                    <strong>{extraDrafts.length} 项</strong>
                  </div>
                </div>
                <p>确认后将直接加入家庭待买清单，可在食材库存页勾选登记入库。</p>
              </section>

              <section className="recipe-shopping-custom-section" aria-label="从食材库添加">
                <div className="recipe-shopping-card-head is-compact">
                  <div className="recipe-shopping-card-title">
                    <h3>顺便多买（从食材库添加）</h3>
                    <p>想一起采购的菜谱外食材可在此快速补充</p>
                  </div>
                  {extraDrafts.length > 0 ? <Badge>+{extraDrafts.length} 项</Badge> : null}
                </div>

                <div className="recipe-shopping-custom-body">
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
                        description: `${ingredient.category || '食材'} · ${tracksIngredientQuantity(ingredient) ? `默认 ${ingredient.default_unit || '个'}` : '仅记有无'}`,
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

                    <div className="recipe-shopping-custom-controls">
                      {customUsesPresenceQuantity ? (
                        <div className="recipe-shopping-custom-presence-note">
                          仅记有无 · 加入后标记为需要补充
                        </div>
                      ) : (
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
                      )}
                      <button
                        className="recipe-shopping-add-button"
                        type="button"
                        onClick={props.onAddCustomDraft}
                        disabled={isCreatingShopping || !props.customForm.ingredientId}
                      >
                        加入
                      </button>
                    </div>
                  </div>

                  {extraDrafts.length > 0 ? (
                    <div className="recipe-shopping-extra-list" aria-label="顺便多买列表">
                      {extraDrafts.map((draft) => {
                        const linked = draft.ingredientId ? ingredientById.get(draft.ingredientId) ?? null : null;
                        const isPresence = draft.quantityMode === 'not_track_quantity';
                        const unitChoices = [draft.unit || '份', ...props.unitOptions]
                          .filter((unit, index, list) => unit && list.indexOf(unit) === index)
                          .map((unit) => ({ value: unit, label: unit }));
                        return (
                          <article key={draft.id} className="recipe-shopping-extra-item">
                            <div className="recipe-shopping-extra-item-head">
                              <div className="recipe-shopping-extra-item-media">
                                <MediaWithPlaceholder
                                  src={linked?.image ? props.resolveIngredientImageUrl(linked, draft.title) : null}
                                  alt={draft.title || '待买食材'}
                                  emptyLabel="还没有图片"
                                  showLabel={false}
                                />
                              </div>
                              <div className="recipe-shopping-extra-item-copy">
                                <strong>{draft.title || '未命名食材'}</strong>
                                <span>{isPresence ? '常备调料 · 仅记有无' : '顺便多买'}</span>
                              </div>
                              <button
                                type="button"
                                className="recipe-shopping-extra-remove"
                                aria-label={`移除${draft.title || '待买食材'}`}
                                disabled={isCreatingShopping}
                                onClick={() => props.onRemoveDraft(draft.id)}
                              >
                                <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
                                  <path d="M4.5 4.5 11.5 11.5M11.5 4.5 4.5 11.5" />
                                </svg>
                              </button>
                            </div>
                            <div className="recipe-shopping-extra-item-edit">
                              {isPresence ? (
                                <label className="recipe-shopping-presence-input-wrap is-full">
                                  <input
                                    type="text"
                                    value={draft.displayLabel === '需要补充' ? '' : draft.displayLabel ?? ''}
                                    placeholder="补充备注（选填）"
                                    aria-label={`${draft.title}补充备注`}
                                    disabled={isCreatingShopping}
                                    onChange={(event) => props.onUpdateDraft(draft.id, { displayLabel: event.target.value })}
                                  />
                                  <span className="recipe-shopping-presence-edit-icon" aria-hidden="true">
                                    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
                                      <path d="M11.4 2.6a1.4 1.4 0 0 1 2 2L5.6 12.4l-2.8.8.8-2.8 7.8-7.8Z" />
                                    </svg>
                                  </span>
                                </label>
                              ) : (
                                <QuantityUnitField
                                  className="recipe-shopping-row-qu is-full"
                                  quantity={draft.quantity === '' || draft.quantity === null || draft.quantity === undefined ? '' : String(draft.quantity)}
                                  unit={draft.unit || '份'}
                                  unitOptions={unitChoices}
                                  quantityDisabled={isCreatingShopping}
                                  unitDisabled={isCreatingShopping}
                                  onQuantityChange={(value) => props.onUpdateDraft(draft.id, { quantity: value })}
                                  onUnitChange={(unit) => props.onUpdateDraft(draft.id, { unit })}
                                />
                              )}
                            </div>
                          </article>
                        );
                      })}
                    </div>
                  ) : null}
                </div>
              </section>
            </aside>
          </div>
        </div>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
