import { useEffect, useMemo, useRef, useState } from 'react';
import type {
  Food,
  Ingredient,
  InventoryItem,
  Member,
  Recipe,
} from '../../../api/types/food';
import type { MealLog } from '../../../api/types/meal';
import type { UpdateRecipePayload } from '../../../api/types/recipe';
import { RecipeDetailView } from '../../../components/recipes/RecipeDetailView';
import { RecipeDraftDialog } from '../../../components/recipes/RecipeDraftDialog';
import { RecipeEditorView } from '../../../components/recipes/RecipeEditorView';
import {
  buildRecipeImagePayload,
  buildRecipePayload,
} from '../../../components/recipes/RecipeWorkspaceModel';
import { useRecipeDraftGeneration } from '../../../components/recipes/useRecipeDraftGeneration';
import { useRecipeEditorState } from '../../../components/recipes/useRecipeEditorState';
import { buildRecipeCards } from '../../../components/recipes/workspaceModel';
import { ActionButton, ConfirmDialog, StateBlock, WorkspaceModal, WorkspaceOverlayFrame } from '../../../components/ui-kit';
import { useImageComposer } from '../../../hooks/useImageComposer';
import { getPendingImageJobId } from '../../../lib/aiImages';
import { resolveAssetUrl } from '../../../lib/assets';
import { useTaskBackGuard } from '../../../lib/historyBackStack';
import { getImagePreview, splitTags } from '../../../lib/ui';
import { SmartEntityDeletionDialog } from '../../deletion/SmartEntityDeletionDialog';
import {
  useSmartEntityDeletion,
  type SmartDeletionOutcome,
  type SmartDeletionTarget,
} from '../../deletion/useSmartEntityDeletion';

const DESKTOP_SIDE_PANEL_QUERY = '(min-width: 1024px)';

function getIsDesktopSidePanel() {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia(DESKTOP_SIDE_PANEL_QUERY).matches
    : false;
}

function resolveUrl(url: string) {
  return resolveAssetUrl(url) ?? url;
}

function resolveErrorMessage(reason: unknown, fallback: string) {
  if (reason instanceof Error && reason.message.trim()) {
    return reason.message;
  }
  return fallback;
}

function buildEditSnapshot(editor: ReturnType<typeof useRecipeEditorState>) {
  return JSON.stringify({
    form: editor.form,
    ingredientRows: editor.ingredientRows,
  });
}

function EatRecipeEditTaskBody(props: {
  foodId: string;
  recipeId: string;
  selectedCard: NonNullable<ReturnType<typeof buildRecipeCards>[number]>;
  editor: ReturnType<typeof useRecipeEditorState>;
  recipes: Recipe[];
  foods: Food[];
  ingredients: Ingredient[];
  isUpdatingRecipe?: boolean;
  isDeletingRecipe?: boolean;
  isModalOverlay: boolean;
  updateRecipe: (recipeId: string, payload: UpdateRecipePayload) => Promise<unknown>;
  deleteRecipe?: (recipeId: string, expectedRowVersion: number) => Promise<unknown>;
  archiveRecipe?: (recipeId: string, expectedRowVersion: number) => Promise<unknown>;
  onNotify?: (notice: { tone: 'success' | 'warning' | 'danger'; title: string; message: string }) => void;
  saveError: string | null;
  setSaveError: (value: string | null) => void;
  onClose: () => void;
}) {
  const { editor, selectedCard } = props;
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const smartDelete = useSmartEntityDeletion();
  const initialSnapshotRef = useRef<string | null>(null);
  const lastRecipeIdRef = useRef<string | null>(null);

  function handleSmartDeleteSuccess(outcome: SmartDeletionOutcome, target: SmartDeletionTarget) {
    const label = target.kind === 'recipe' ? target.recipe.title : selectedCard.recipe.title;
    setConfirmDiscard(false);
    props.onClose();
    props.onNotify?.({
      tone: 'success',
      title: outcome === 'hard_deleted' ? '已删除' : '已归档',
      message:
        outcome === 'hard_deleted'
          ? `已彻底删除「${label}」。`
          : `「${label}」已归档隐藏，随时可在「我的家庭 → 已归档条目」中恢复。`,
    });
  }

  useEffect(() => {
    if (lastRecipeIdRef.current !== props.recipeId) {
      lastRecipeIdRef.current = props.recipeId;
      initialSnapshotRef.current = null;
      setConfirmDiscard(false);
    }
    if (editor.selectedRecipeId === props.recipeId && initialSnapshotRef.current === null) {
      initialSnapshotRef.current = buildEditSnapshot(editor);
    }
  }, [editor, props.recipeId]);

  const isDirty = Boolean(
    initialSnapshotRef.current !== null && buildEditSnapshot(editor) !== initialSnapshotRef.current,
  );

  const recipeImageComposer = useImageComposer({
    value: editor.form.images,
    payload: buildRecipeImagePayload(editor.form, editor.ingredientRows, props.ingredients),
    onChange: (images) => editor.setForm((current) => ({ ...current, images })),
    uploadErrorMessage: '参考图上传或 AI 主图生成失败',
    generateErrorMessage: 'AI 主图生成失败',
  });
  const recipeDraftGen = useRecipeDraftGeneration({
    editor,
    ingredients: props.ingredients,
    resetKey: props.recipeId,
    isImageGenerating: recipeImageComposer.state.isGenerating,
    onApplied: () => {
      props.setSaveError(null);
    },
  });

  useTaskBackGuard(
    props.isUpdatingRecipe || recipeDraftGen.isBusy || recipeDraftGen.isOpen || isDirty
      ? () => {
          if (props.isUpdatingRecipe || recipeDraftGen.isBusy) return true;
          if (recipeDraftGen.isOpen) {
            recipeDraftGen.closeDialog();
            return true;
          }
          if (isDirty) {
            setConfirmDiscard(true);
            return true;
          }
          return false;
        }
      : null,
  );

  function requestClose() {
    if (props.isUpdatingRecipe || recipeDraftGen.isBusy || recipeDraftGen.isOpen) return;
    if (isDirty) {
      setConfirmDiscard(true);
      return;
    }
    props.onClose();
  }

  const editorIngredientCount = editor.ingredientRows.filter(
    (item) => item.ingredient_id || item.ingredient_name.trim(),
  ).length;
  const editorStepCount = editor.form.steps.filter((step) => step.text.trim()).length;
  const editorSceneTags = splitTags(editor.form.sceneTags);
  const familySceneOptions = useMemo(() => {
    const names = new Set<string>(editorSceneTags);
    props.recipes.forEach((recipe) => (recipe.scene_tags ?? []).forEach((tag) => {
      if (tag.trim()) names.add(tag.trim());
    }));
    props.foods.forEach((food) => (food.scene_tags ?? []).forEach((tag) => {
      if (tag.trim()) names.add(tag.trim());
    }));
    return Array.from(names).sort((left, right) => left.localeCompare(right, 'zh-CN'));
  }, [editorSceneTags, props.foods, props.recipes]);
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

  const editorContent = (
    <div className="eat-recipe-task-body" data-testid="eat-recipe-task-body" data-mode="edit">
      <RecipeEditorView
        isEditing
        isRecipeAiApplied={editor.isRecipeAiApplied}
        selectedRecipeId={props.recipeId}
        form={editor.form}
        setForm={editor.setForm}
        ingredientRows={editor.ingredientRows}
        ingredients={props.ingredients}
        sceneTagDraft={editor.sceneTagDraft}
        setSceneTagDraft={editor.setSceneTagDraft}
        sceneSelectOptions={familySceneOptions}
        editorSceneTags={editorSceneTags}
        visibleStepTips={editor.visibleStepTips}
        editorCoverUrl={editorCoverUrl}
        editorCoverAsset={editorCoverAsset}
        editorIngredientCount={editorIngredientCount}
        editorStepCount={editorStepCount}
        editorCompletionItems={editorCompletionItems}
        editorCompletionPercent={editorCompletionPercent}
        recipeDraftError={props.saveError}
        isRecipeDraftBusy={recipeDraftGen.isBusy}
        recipeImageState={recipeImageComposer.state}
        recipeDraftButtonLabel={recipeDraftGen.buttonLabel}
        submitDisabled={Boolean(props.isUpdatingRecipe || recipeDraftGen.isBusy)}
        isUpdatingRecipe={props.isUpdatingRecipe}
        isDeletingRecipe={Boolean(props.isDeletingRecipe || smartDelete.isLoadingCheck)}
        showAiDraftAction
        showDeleteAction={Boolean(props.deleteRecipe || props.archiveRecipe)}
        compactHeader
        entityLabel="做法"
        submitLabel="保存做法"
        backLabel="关闭"
        onBack={requestClose}
        onSubmit={(event) => {
          event.preventDefault();
          const expectedRowVersion =
            (editor.selectedRecipeId === props.recipeId ? editor.selectedRecipeRowVersion : null)
            ?? selectedCard.recipe.row_version;
          if (!Number.isInteger(expectedRowVersion) || expectedRowVersion < 1) {
            props.setSaveError('菜谱版本信息缺失，请刷新后重试');
            return;
          }
          props.setSaveError(null);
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
            .then(() => {
              setConfirmDiscard(false);
              props.onClose();
            })
            .catch((reason) => {
              props.setSaveError(resolveErrorMessage(reason, '保存做法失败'));
            });
        }}
        onDelete={() => {
          void smartDelete.openCheck({ kind: 'recipe', recipe: selectedCard.recipe });
        }}
        onOpenDraftDialog={recipeDraftGen.openDialog}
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

  return (
    <>
      {props.isModalOverlay ? (
        <WorkspaceOverlayFrame
          rootClassName="eat-task-body-overlay-root"
          historyBackEntry={false}
          onClose={requestClose}
          closeOnBackdrop={!props.isUpdatingRecipe && !recipeDraftGen.isBusy && !recipeDraftGen.isOpen && !confirmDiscard}
          busy={Boolean(props.isUpdatingRecipe || recipeDraftGen.isBusy)}
        >
          <WorkspaceModal
            title={`编辑做法：${selectedCard.recipe.title}`}
            description="修改名称、用料、步骤或封面图，保存后将同步更新菜谱。"
            eyebrow="做法"
            size="large"
            className="eat-recipe-overlay-modal"
            busy={Boolean(props.isUpdatingRecipe || recipeDraftGen.isBusy)}
            onClose={requestClose}
          >
            {editorContent}
          </WorkspaceModal>
        </WorkspaceOverlayFrame>
      ) : (
        editorContent
      )}

      {recipeDraftGen.isOpen ? (
        <RecipeDraftDialog
          {...recipeDraftGen.dialogProps}
          rootClassName="eat-task-body-overlay-root"
        />
      ) : null}

      <ConfirmDialog
        open={confirmDiscard}
        title="放弃未保存的做法修改？"
        description="关闭后当前编辑的用料、步骤和备注将不会保存。"
        confirmLabel="放弃修改"
        cancelLabel="继续编辑"
        tone="danger"
        rootClassName="eat-task-body-overlay-root"
        onCancel={() => setConfirmDiscard(false)}
        onClose={() => setConfirmDiscard(false)}
        onConfirm={() => {
          setConfirmDiscard(false);
          props.onClose();
        }}
      />

      <SmartEntityDeletionDialog
        open={smartDelete.open}
        portal
        entityLabel={smartDelete.entityLabel}
        entityName={smartDelete.entityName}
        linkedRecipeNotice={smartDelete.linkedRecipeNotice}
        check={smartDelete.check}
        isLoadingCheck={smartDelete.isLoadingCheck}
        checkError={smartDelete.checkError}
        isSubmitting={smartDelete.isSubmitting}
        actionError={smartDelete.actionError}
        isStaleConflict={smartDelete.isStaleConflict}
        onConfirmHardDelete={() =>
          void smartDelete.confirmHardDelete({
            deleteRecipe: props.deleteRecipe,
            onSuccess: handleSmartDeleteSuccess,
          })
        }
        onConfirmArchive={
          props.archiveRecipe
            ? () =>
                void smartDelete.confirmArchive({
                  archiveRecipe: props.archiveRecipe,
                  onSuccess: handleSmartDeleteSuccess,
                })
            : undefined
        }
        onCancel={smartDelete.close}
      />
    </>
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
  members?: Member[];
  isUpdatingRecipe?: boolean;
  isArchivingRecipe?: boolean;
  isDeletingRecipe?: boolean;
  isRevertingCookLog?: boolean;
  updateRecipe: (recipeId: string, payload: UpdateRecipePayload) => Promise<unknown>;
  archiveRecipe?: (recipeId: string, expectedRowVersion: number) => Promise<unknown>;
  restoreRecipe?: (recipeId: string, expectedRowVersion: number) => Promise<unknown>;
  deleteRecipe?: (recipeId: string, expectedRowVersion: number) => Promise<unknown>;
  revertRecipeCookLog?: (cookLogId: string) => Promise<import('../../../api/types/recipe').RevertRecipeCookLogResponse>;
  onNotify?: (notice: { tone: 'success' | 'warning' | 'danger'; title: string; message: string }) => void;
  onClose: () => void;
  onCook: (foodId: string, recipeId: string) => void;
  onEdit: (recipeId: string) => void;
}) {
  const [isDesktopSidePanel, setIsDesktopSidePanel] = useState(getIsDesktopSidePanel);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mediaQuery = window.matchMedia(DESKTOP_SIDE_PANEL_QUERY);
    const handleChange = () => setIsDesktopSidePanel(mediaQuery.matches);
    handleChange();
    mediaQuery.addEventListener('change', handleChange);
    return () => mediaQuery.removeEventListener('change', handleChange);
  }, []);

  const isModalOverlay = !isDesktopSidePanel;
  const cards = useMemo(
    () => buildRecipeCards(props.recipes, props.ingredients, props.mealLogs, props.foods),
    [props.foods, props.ingredients, props.mealLogs, props.recipes],
  );
  const selectedCard = cards.find((card) => card.recipe.id === props.recipeId) ?? null;
  const editor = useRecipeEditorState({ ingredients: props.ingredients });
  const seedKey = props.mode === 'edit' ? `${props.recipeId}:edit` : null;
  const [seededKey, setSeededKey] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);

  useEffect(() => {
    if (props.mode !== 'edit' || selectedCard?.recipe.archived_at) {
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
      <WorkspaceOverlayFrame
        rootClassName="eat-task-body-overlay-root"
        historyBackEntry={false}
        onClose={props.onClose}
      >
        <WorkspaceModal title="做法" description="正在加载做法详情。" onClose={props.onClose}>
          <StateBlock status="loading" title="请稍候" description="正在整理做法内容。" />
        </WorkspaceModal>
      </WorkspaceOverlayFrame>
    );
  }

  if (props.mode === 'edit' && !selectedCard.recipe.archived_at) {
    return (
      <EatRecipeEditTaskBody
        foodId={props.foodId}
        recipeId={props.recipeId}
        selectedCard={selectedCard}
        editor={editor}
        recipes={props.recipes}
        foods={props.foods}
        ingredients={props.ingredients}
        isUpdatingRecipe={props.isUpdatingRecipe}
        isDeletingRecipe={props.isDeletingRecipe}
        isModalOverlay={isModalOverlay}
        updateRecipe={props.updateRecipe}
        deleteRecipe={props.deleteRecipe}
        archiveRecipe={props.archiveRecipe}
        onNotify={props.onNotify}
        saveError={saveError}
        setSaveError={setSaveError}
        onClose={props.onClose}
      />
    );
  }

  const selectedReadyCount = selectedCard.ingredientAvailability.filter((item) => item.ready).length;
  const selectedIngredientCount = selectedCard.ingredientAvailability.length;
  const selectedShortageCount = selectedCard.shortages.length;

  const detailBody = (
    <div className="eat-recipe-task-body" data-testid="eat-recipe-task-body" data-mode="view">
      <section className="recipe-task-surface recipe-task-surface-view" aria-label="做法">
        {!isModalOverlay ? (
          <header className="eat-recipe-task-header">
            <div>
              <p className="eyebrow">做法</p>
              <h2 className="eat-recipe-task-title">{selectedCard.recipe.title}</h2>
            </div>
            <ActionButton tone="secondary" size="compact" type="button" onClick={props.onClose}>
              关闭
            </ActionButton>
          </header>
        ) : null}
        <RecipeDetailView
          selectedCard={selectedCard}
          selectedReadyCount={selectedReadyCount}
          selectedIngredientCount={selectedIngredientCount}
          selectedShortageCount={selectedShortageCount}
          selectedRecentCookLog={selectedCard.recipe.cook_logs[0] ?? null}
          selectedRecipePlanItems={[]}
          members={props.members}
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

  if (isModalOverlay) {
    return (
      <WorkspaceOverlayFrame
        rootClassName="eat-task-body-overlay-root"
        historyBackEntry={false}
        onClose={props.onClose}
        closeOnBackdrop
      >
        <WorkspaceModal
          title={selectedCard.recipe.title}
          description={`${selectedCard.recipe.prep_minutes} 分钟 · ${selectedCard.recipe.servings} 人份 · ${selectedCard.availabilityLabel}`}
          eyebrow="做法"
          size="large"
          className="eat-recipe-overlay-modal"
          onClose={props.onClose}
        >
          {detailBody}
        </WorkspaceModal>
      </WorkspaceOverlayFrame>
    );
  }

  return detailBody;
}
