import { useEffect, useMemo, useState } from 'react';
import type {
  Food,
  Ingredient,
  InventoryItem,
  Recipe,
} from '../../../api/types/food';
import type { MealLog } from '../../../api/types/meal';
import type { UpdateRecipePayload } from '../../../api/types/recipe';
import { RecipeDetailView } from '../../../components/recipes/RecipeDetailView';
import { RecipeEditorView } from '../../../components/recipes/RecipeEditorView';
import {
  buildRecipeImagePayload,
  buildRecipePayload,
  getRecipeDraftGenerationButtonLabel,
} from '../../../components/recipes/RecipeWorkspaceModel';
import { useRecipeEditorState } from '../../../components/recipes/useRecipeEditorState';
import { buildRecipeCards } from '../../../components/recipes/workspaceModel';
import { ActionButton, StateBlock, WorkspaceModal, WorkspaceOverlayFrame } from '../../../components/ui-kit';
import { useImageComposer } from '../../../hooks/useImageComposer';
import { getPendingImageJobId } from '../../../lib/aiImages';
import { resolveAssetUrl } from '../../../lib/assets';
import { getImagePreview, splitTags } from '../../../lib/ui';

function resolveUrl(url: string) {
  return resolveAssetUrl(url) ?? url;
}

function resolveErrorMessage(reason: unknown, fallback: string) {
  if (reason instanceof Error && reason.message.trim()) {
    return reason.message;
  }
  return fallback;
}

function EatRecipeEditTaskBody(props: {
  foodId: string;
  recipeId: string;
  selectedCard: NonNullable<ReturnType<typeof buildRecipeCards>[number]>;
  editor: ReturnType<typeof useRecipeEditorState>;
  ingredients: Ingredient[];
  isUpdatingRecipe?: boolean;
  updateRecipe: (recipeId: string, payload: UpdateRecipePayload) => Promise<unknown>;
  saveError: string | null;
  setSaveError: (value: string | null) => void;
  onClose: () => void;
}) {
  const { editor, selectedCard } = props;
  const recipeImageComposer = useImageComposer({
    value: editor.form.images,
    payload: buildRecipeImagePayload(editor.form, editor.ingredientRows, props.ingredients),
    onChange: (images) => editor.setForm((current) => ({ ...current, images })),
    uploadErrorMessage: '参考图上传或 AI 主图生成失败',
    generateErrorMessage: 'AI 主图生成失败',
  });

  const editorIngredientCount = editor.ingredientRows.filter(
    (item) => item.ingredient_id || item.ingredient_name.trim(),
  ).length;
  const editorStepCount = editor.form.steps.filter((step) => step.text.trim()).length;
  const editorSceneTags = splitTags(editor.form.sceneTags);
  const editorCoverAsset = getImagePreview(editor.form.images) ?? selectedCard.recipe.images[0];
  const editorCoverUrl = editorCoverAsset?.url ? resolveUrl(editorCoverAsset.url) : undefined;
  const editorCompletionItems = [
    { label: '已填写基础信息', done: Boolean(editor.form.title.trim() && Number(editor.form.servings) > 0) },
    { label: '已添加食材', done: editorIngredientCount > 0 },
    { label: '已添加步骤', done: editorStepCount > 0 },
    { label: '已设置封面', done: Boolean(editorCoverAsset) },
  ];
  const editorCompletionPercent = Math.round(
    (editorCompletionItems.filter((item) => item.done).length / editorCompletionItems.length) * 100,
  );

  return (
    <div className="eat-recipe-task-body" data-testid="eat-recipe-task-body" data-mode="edit">
      <RecipeEditorView
        isEditing
        isRecipeAiApplied={false}
        selectedRecipeId={props.recipeId}
        form={editor.form}
        setForm={editor.setForm}
        ingredientRows={editor.ingredientRows}
        ingredients={props.ingredients}
        sceneTagDraft={editor.sceneTagDraft}
        setSceneTagDraft={editor.setSceneTagDraft}
        sceneSelectOptions={editorSceneTags}
        editorSceneTags={editorSceneTags}
        visibleStepTips={editor.visibleStepTips}
        editorCoverUrl={editorCoverUrl}
        editorCoverAsset={editorCoverAsset}
        editorIngredientCount={editorIngredientCount}
        editorStepCount={editorStepCount}
        editorCompletionItems={editorCompletionItems}
        editorCompletionPercent={editorCompletionPercent}
        recipeDraftError={props.saveError}
        isRecipeDraftBusy={false}
        recipeImageState={recipeImageComposer.state}
        recipeDraftButtonLabel={getRecipeDraftGenerationButtonLabel('idle')}
        submitDisabled={Boolean(props.isUpdatingRecipe)}
        isUpdatingRecipe={props.isUpdatingRecipe}
        showAiDraftAction={false}
        showDeleteAction={false}
        compactHeader
        entityLabel="做法"
        submitLabel="保存做法"
        backLabel="关闭"
        onBack={props.onClose}
        onSubmit={(event) => {
          event.preventDefault();
          const expectedRowVersion =
            (editor.selectedRecipeId === props.recipeId ? editor.selectedRecipeRowVersion : null)
            ?? selectedCard.recipe.row_version;
          if (!Number.isInteger(expectedRowVersion) || expectedRowVersion < 1) {
            props.setSaveError('菜谱版本信息缺失，请刷新后重试');
            return;
          }
          const payload = buildRecipePayload(
            editor.form,
            editor.ingredientRows,
            props.ingredients,
            getPendingImageJobId(editor.form.images),
          );
          void props
            .updateRecipe(props.recipeId, {
              ...payload,
              expected_row_version: expectedRowVersion,
            })
            .then(() => props.onClose())
            .catch((reason) => {
              props.setSaveError(resolveErrorMessage(reason, '保存做法失败'));
            });
        }}
        onDelete={async () => undefined}
        onOpenDraftDialog={() => undefined}
        updateIngredientRow={editor.updateIngredientRow}
        selectIngredientRow={editor.selectIngredientRow}
        updateIngredientNote={editor.updateIngredientNote}
        updateIngredientRequirement={editor.updateIngredientRequirement}
        addIngredientRow={editor.addIngredientRow}
        removeIngredientRow={editor.removeIngredientRow}
        updateStepDraft={editor.updateStepDraft}
        getStepKeyPointValues={editor.getStepKeyPointValues}
        getStepKeyPointRowCount={editor.getStepKeyPointRowCount}
        addStepTip={editor.addStepTip}
        addStepKeyPoint={editor.addStepKeyPoint}
        updateStepKeyPoint={editor.updateStepKeyPoint}
        removeStepKeyPoint={editor.removeStepKeyPoint}
        commitSceneTagDraft={editor.commitSceneTagDraft}
        handleRecipeImageUpload={async (files) => {
          await recipeImageComposer.upload(files);
        }}
        handleRecipeImageGenerate={async (mode) => {
          await recipeImageComposer.generate(mode);
        }}
        resetRecipeImageInput={() => recipeImageComposer.reset()}
      />
    </div>
  );
}

export function EatRecipeTaskBody(props: {
  foodId: string;
  recipeId: string;
  mode: 'view' | 'edit';
  recipes: Recipe[];
  foods: Food[];
  ingredients: Ingredient[];
  inventoryItems: InventoryItem[];
  inventoryStates?: import('../../../api/types/inventory').IngredientInventoryState[];
  mealLogs: MealLog[];
  isUpdatingRecipe?: boolean;
  isArchivingRecipe?: boolean;
  isRevertingCookLog?: boolean;
  updateRecipe: (recipeId: string, payload: UpdateRecipePayload) => Promise<unknown>;
  archiveRecipe?: (recipeId: string, expectedRowVersion: number) => Promise<unknown>;
  restoreRecipe?: (recipeId: string, expectedRowVersion: number) => Promise<unknown>;
  revertRecipeCookLog?: (cookLogId: string) => Promise<import('../../../api/types/recipe').RevertRecipeCookLogResponse>;
  onClose: () => void;
  onCook: (foodId: string, recipeId: string) => void;
  onEdit: (recipeId: string) => void;
}) {
  const cards = useMemo(
    () => buildRecipeCards(props.recipes, props.ingredients, props.inventoryItems, props.mealLogs, props.foods, props.inventoryStates ?? []),
    [props.foods, props.ingredients, props.inventoryItems, props.inventoryStates, props.mealLogs, props.recipes],
  );
  const selectedCard = cards.find((card) => card.recipe.id === props.recipeId) ?? null;
  const editor = useRecipeEditorState({ ingredients: props.ingredients });
  const seedKey = props.mode === 'edit' ? `${props.recipeId}:edit` : null;
  const [seededKey, setSeededKey] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);

  useEffect(() => {
    if (props.mode !== 'edit') {
      if (seededKey !== null) setSeededKey(null);
      return;
    }
    if (!selectedCard || seededKey === seedKey) return;
    editor.openEdit(selectedCard);
    setSeededKey(seedKey);
  }, [editor, props.mode, seedKey, seededKey, selectedCard]);

  useEffect(() => {
    setSaveError(null);
  }, [props.recipeId, props.mode]);

  if (!selectedCard) {
    return (
      <WorkspaceOverlayFrame rootClassName="eat-task-body-overlay-root" onClose={props.onClose}>
          <WorkspaceModal title="做法" description="正在加载做法详情。" onClose={props.onClose}>
          <StateBlock status="loading" title="请稍候" description="正在整理做法内容。" />
        </WorkspaceModal>
      </WorkspaceOverlayFrame>
    );
  }

  if (props.mode === 'edit') {
    return (
      <EatRecipeEditTaskBody
        foodId={props.foodId}
        recipeId={props.recipeId}
        selectedCard={selectedCard}
        editor={editor}
        ingredients={props.ingredients}
        isUpdatingRecipe={props.isUpdatingRecipe}
        updateRecipe={props.updateRecipe}
        saveError={saveError}
        setSaveError={setSaveError}
        onClose={props.onClose}
      />
    );
  }

  const selectedReadyCount = selectedCard.ingredientAvailability.filter((item) => item.ready).length;
  const selectedIngredientCount = selectedCard.ingredientAvailability.length;
  const selectedShortageCount = selectedCard.shortages.length;

  return (
    <div className="eat-recipe-task-body" data-testid="eat-recipe-task-body" data-mode="view">
      <section className="recipe-task-surface recipe-task-surface-view" aria-label="做法">
        <header className="eat-recipe-task-header">
          <div>
            <p className="eyebrow">做法</p>
            <h2 className="eat-recipe-task-title">{selectedCard.recipe.title}</h2>
          </div>
          <ActionButton tone="secondary" size="compact" type="button" onClick={props.onClose}>
            关闭
          </ActionButton>
        </header>
        <RecipeDetailView
          selectedCard={selectedCard}
          selectedReadyCount={selectedReadyCount}
          selectedIngredientCount={selectedIngredientCount}
          selectedShortageCount={selectedShortageCount}
          selectedRecentCookLog={selectedCard.recipe.cook_logs[0] ?? null}
          selectedRecipePlanItems={[]}
          showPlanAction={false}
          showShoppingAction={false}
          showEditAction
          showDeleteAction={false}
          compactHeader
          showHeroTitle={false}
          backLabel="关闭"
          onBack={props.onClose}
          onCook={() => props.onCook(props.foodId, props.recipeId)}
          onPlan={() => undefined}
          onShopping={() => undefined}
          onEdit={() => props.onEdit(props.recipeId)}
          onDelete={async () => undefined}
          isArchivingRecipe={props.isArchivingRecipe}
          onArchive={
            props.archiveRecipe
              ? async () => {
                  await props.archiveRecipe?.(selectedCard.recipe.id, selectedCard.recipe.row_version);
                  props.onClose();
                }
              : undefined
          }
          onRestore={
            props.restoreRecipe
              ? async () => {
                  await props.restoreRecipe?.(selectedCard.recipe.id, selectedCard.recipe.row_version);
                }
              : undefined
          }
          isRevertingCookLog={props.isRevertingCookLog}
          onRevertCookLog={props.revertRecipeCookLog}
        />
      </section>
    </div>
  );
}
