import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import type {
  Food,
  Ingredient,
  InventoryItem,
  MealType,
  Recipe,
  UpdateFoodPayload,
} from '../../../api/types/food';
import type { IngredientInventoryState } from '../../../api/types/inventory';
import type { MealLog } from '../../../api/types/meal';
import { FoodDetailOverlay } from '../../../components/foods/FoodDetailOverlay';
import { FoodEditorForm } from '../../../components/foods/FoodEditorForm';
import { FoodPlanDialog } from '../../../components/foods/FoodPlanDialog';
import {
  getDefaultMealType,
  getFoodSceneTags,
  normalizeFoodType,
} from '../../../components/foods/FoodWorkspaceHelpers';
import {
  buildFoodPayloadFromForm,
  foodToForm,
  getFoodFormCompletionItems,
  getFoodImagePayload,
  getFoodPlanDateParts,
  isReadyLikeType,
  parseOptionalFoodThreshold,
  validateFoodDefaultUnitAgainstConversions,
  type FoodFormState,
} from '../../../components/foods/FoodWorkspaceModel';
import {
  ActionButton,
  ConfirmDialog,
  FormActions,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../../../components/ui-kit';
import { useImageComposer } from '../../../hooks/useImageComposer';
import { getMediaIds, getPendingImageJobId } from '../../../lib/aiImages';
import { resolveAssetUrl } from '../../../lib/assets';
import { RouteBackedOverlayScope } from '../../../lib/historyBackStack';
import { getFoodCover, getFoodCoverAsset, splitTags, todayKey } from '../../../lib/ui';
import { SmartEntityDeletionDialog } from '../../deletion/SmartEntityDeletionDialog';
import {
  useSmartEntityDeletion,
  type SmartDeletionOutcome,
  type SmartDeletionTarget,
} from '../../deletion/useSmartEntityDeletion';

const EAT_FOOD_EDITOR_FORM_ID = 'eat-food-editor-form';

function resolveUrl(url: string) {
  return resolveAssetUrl(url) ?? url;
}

function resolveErrorMessage(reason: unknown, fallback: string) {
  if (reason instanceof Error && reason.message.trim()) {
    return reason.message;
  }
  return fallback;
}

export function EatFoodTaskBody(props: {
  food: Food;
  recipes: Recipe[];
  ingredients: Ingredient[];
  inventoryItems: InventoryItem[];
  inventoryStates?: IngredientInventoryState[];
  mealLogs: MealLog[];
  foods: Food[];
  isQuickAdding?: boolean;
  isSavingFood?: boolean;
  isArchivingFood?: boolean;
  isDeletingFood?: boolean;
  isArchivingRecipe?: boolean;
  isDeletingRecipe?: boolean;
  isRevertingCookLog?: boolean;
  isRecipesFallbackLoading?: boolean;
  isRecipesFallbackError?: boolean;
  isUpdatingPlan?: boolean;
  updateFood: (foodId: string, payload: UpdateFoodPayload) => Promise<unknown>;
  archiveFood?: (foodId: string, expectedRowVersion: number) => Promise<unknown>;
  restoreFood?: (foodId: string, expectedRowVersion: number) => Promise<unknown>;
  deleteFood?: (foodId: string, expectedRowVersion: number) => Promise<unknown>;
  archiveRecipe?: (recipeId: string, expectedRowVersion: number) => Promise<unknown>;
  restoreRecipe?: (recipeId: string, expectedRowVersion: number) => Promise<unknown>;
  deleteRecipe?: (recipeId: string, expectedRowVersion: number) => Promise<unknown>;
  revertRecipeCookLog?: (cookLogId: string) => Promise<unknown>;
  onNotify?: (notice: { tone: 'success' | 'warning' | 'danger'; title: string; message: string }) => void;
  createFoodPlanItem: (payload: {
    food_id: string;
    plan_date: string;
    meal_type: MealType;
    note: string;
  }) => Promise<unknown>;
  onClose: () => void;
  onEditRecipe: (food: Food) => void;
  onOpenLogs: () => void;
  onStartCook: (recipeId: string) => void;
  onQuickAdd: (food: Food, mealType: MealType) => void;
}) {
  const [isEditing, setIsEditing] = useState(false);
  const [form, setForm] = useState<FoodFormState>(() => foodToForm(props.food));
  const [editBaseRowVersion, setEditBaseRowVersion] = useState(props.food.row_version);
  const [editInitialSnapshot, setEditInitialSnapshot] = useState(() => JSON.stringify(foodToForm(props.food)));
  const [confirmDiscardEdit, setConfirmDiscardEdit] = useState(false);
  const [isPlanDialogOpen, setIsPlanDialogOpen] = useState(false);
  const [planError, setPlanError] = useState<string | null>(null);
  const [planForm, setPlanForm] = useState({
    foodId: props.food.id,
    planDate: todayKey(),
    mealType: getDefaultMealType(props.food),
    note: '',
  });
  const [planFoodSearch, setPlanFoodSearch] = useState(props.food.name);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [isSceneTagPickerOpen, setIsSceneTagPickerOpen] = useState(false);
  const [newSceneTagName, setNewSceneTagName] = useState('');
  const prevFoodIdRef = useRef(props.food.id);
  const smartDelete = useSmartEntityDeletion();

  function handleSmartDeleteSuccess(outcome: SmartDeletionOutcome, target: SmartDeletionTarget) {
    const label = target.kind === 'food' ? target.food.name : target.kind === 'recipe' ? target.recipe.title : target.ingredient.name;
    setConfirmDiscardEdit(false);
    setIsEditing(false);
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
    const foodSwitched = prevFoodIdRef.current !== props.food.id;
    prevFoodIdRef.current = props.food.id;
    if (foodSwitched) {
      const nextForm = foodToForm(props.food);
      setForm(nextForm);
      setEditBaseRowVersion(props.food.row_version);
      setEditInitialSnapshot(JSON.stringify(nextForm));
      setIsEditing(false);
      setConfirmDiscardEdit(false);
      setSaveError(null);
      setPlanError(null);
      setIsSceneTagPickerOpen(false);
      setNewSceneTagName('');
      return;
    }
    if (!isEditing) {
      const nextForm = foodToForm(props.food);
      setForm(nextForm);
      setEditBaseRowVersion(props.food.row_version);
      setEditInitialSnapshot(JSON.stringify(nextForm));
      setSaveError(null);
    }
  }, [isEditing, props.food]);

  const hasStaleEditDraft = Boolean(isEditing && editBaseRowVersion !== props.food.row_version);
  const isEditDirty = Boolean(isEditing && JSON.stringify(form) !== editInitialSnapshot);

  function openEditor() {
    const nextForm = foodToForm(props.food);
    setForm(nextForm);
    setEditBaseRowVersion(props.food.row_version);
    setEditInitialSnapshot(JSON.stringify(nextForm));
    setSaveError(null);
    setConfirmDiscardEdit(false);
    setIsSceneTagPickerOpen(false);
    setNewSceneTagName('');
    setIsEditing(true);
  }

  function reloadLatestForEdit() {
    const nextForm = foodToForm(props.food);
    setForm(nextForm);
    setEditBaseRowVersion(props.food.row_version);
    setEditInitialSnapshot(JSON.stringify(nextForm));
    setSaveError(null);
  }

  function requestCloseEditor() {
    if (props.isSavingFood) return;
    if (isEditDirty) {
      setConfirmDiscardEdit(true);
      return;
    }
    setIsEditing(false);
  }

  const imageComposer = useImageComposer({
    value: form.images,
    payload: getFoodImagePayload(form, props.recipes),
    onChange: (images) => setForm((current) => ({ ...current, images })),
    uploadErrorMessage: '图片上传成功，但生成主图失败。',
    generateErrorMessage: '生成主图失败，请稍后再试。',
  });

  const sceneTags = splitTags(form.sceneTags);
  const availableSceneTagOptions = useMemo(() => {
    const names = new Set<string>();
    props.foods.forEach((food) => getFoodSceneTags(food).forEach((tag) => names.add(tag)));
    sceneTags.forEach((tag) => names.add(tag));
    return Array.from(names)
      .filter((tag) => !sceneTags.includes(tag))
      .sort((left, right) => left.localeCompare(right, 'zh-CN'));
  }, [props.foods, sceneTags]);

  const normalizedType = normalizeFoodType(props.food);
  const recipe = props.food.recipe_id
    ? props.recipes.find((item) => item.id === props.food.recipe_id) ?? null
    : null;

  const isSelfMade = normalizedType === 'selfMade';
  const completionItems = getFoodFormCompletionItems(form, props.food, props.recipes);
  const completionPercent = Math.round(
    (completionItems.filter((item) => item.done).length / Math.max(completionItems.length, 1)) * 100,
  );

  async function handleSubmitFood(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (hasStaleEditDraft) return;
    setSaveError(null);
    if (isReadyLikeType(form.type)) {
      const unitError = validateFoodDefaultUnitAgainstConversions(form.defaultUnit, form.unitConversions);
      if (unitError) {
        setSaveError(unitError);
        return;
      }
      const threshold = parseOptionalFoodThreshold(form.defaultLowStockThreshold);
      if (threshold.error) {
        setSaveError(threshold.error);
        return;
      }
    }
    try {
      const payload = buildFoodPayloadFromForm(
        form,
        props.recipes,
        getMediaIds(form.images).length > 0
          ? getMediaIds(form.images)
          : props.food.images.map((image) => image.id).filter(Boolean),
        getPendingImageJobId(form.images),
      );
      await props.updateFood(props.food.id, {
        ...payload,
        expected_row_version: editBaseRowVersion,
      });
      setConfirmDiscardEdit(false);
      setIsEditing(false);
    } catch (reason) {
      setSaveError(resolveErrorMessage(reason, '保存食物失败'));
    }
  }

  async function handleSubmitPlan(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!planForm.foodId) return;
    setPlanError(null);
    try {
      await props.createFoodPlanItem({
        food_id: planForm.foodId,
        plan_date: planForm.planDate,
        meal_type: planForm.mealType,
        note: planForm.note.trim(),
      });
      setIsPlanDialogOpen(false);
    } catch (reason) {
      setPlanError(resolveErrorMessage(reason, '加入餐食计划失败，请稍后重试。'));
    }
  }

  return (
    <>
      <RouteBackedOverlayScope>
        <FoodDetailOverlay
          food={props.food}
          recipes={props.recipes}
          ingredients={props.ingredients}
          mealLogs={props.mealLogs}
          foods={props.foods}
          todayDate={todayKey()}
          isQuickAdding={props.isQuickAdding}
          onClose={props.onClose}
          onEdit={openEditor}
          onArchive={
            props.food.recipe_id
              ? (recipe && props.archiveRecipe
                  ? async () => {
                      await props.archiveRecipe?.(recipe.id, recipe.row_version);
                      props.onClose();
                    }
                  : undefined)
              : (props.archiveFood
                  ? async (food) => {
                      await props.archiveFood?.(food.id, food.row_version);
                      props.onClose();
                    }
                  : undefined)
          }
          onRestore={
            props.food.recipe_id
              ? (recipe && props.restoreRecipe
                  ? async () => {
                      await props.restoreRecipe?.(recipe.id, recipe.row_version);
                    }
                  : undefined)
              : (props.restoreFood
                  ? async (food) => {
                      await props.restoreFood?.(food.id, food.row_version);
                    }
                  : undefined)
          }
          isArchiving={Boolean(props.isArchivingFood || props.isArchivingRecipe)}
          isRevertingCookLog={props.isRevertingCookLog}
          onRevertCookLog={props.revertRecipeCookLog}
          isRestoreLoading={Boolean(
            props.food.archived_at
            && props.food.recipe_id
            && !recipe
            && props.isRecipesFallbackLoading
          )}
          restoreUnavailableMessage={
            props.food.archived_at
            && props.food.recipe_id
            && !recipe
            && props.isRecipesFallbackError
              ? '关联做法加载失败，请关闭后重试查看已归档内容。'
              : null
          }
          onEditRecipe={props.onEditRecipe}
          onOpenPlanDialog={() => {
            setPlanError(null);
            setPlanForm({
              foodId: props.food.id,
              planDate: todayKey(),
              mealType: getDefaultMealType(props.food),
              note: '',
            });
            setPlanFoodSearch(props.food.name);
            setIsPlanDialogOpen(true);
          }}
          onStartCook={props.onStartCook}
          onQuickAdd={props.onQuickAdd}
          resolveAssetUrl={resolveUrl}
          overlayRootClassName="eat-task-body-overlay-root"
        />
      </RouteBackedOverlayScope>

      {isEditing ? (
        <WorkspaceOverlayFrame
          rootClassName="eat-task-body-overlay-root"
          onClose={requestCloseEditor}
          busy={Boolean(props.isSavingFood)}
          closeOnBackdrop={!props.isSavingFood && !confirmDiscardEdit}
        >
          <WorkspaceModal
            title="编辑食物"
            description="补充名称、默认存放配置和日常信息。"
            eyebrow="食物信息"
            size="large"
            className="food-editor-modal"
            busy={Boolean(props.isSavingFood)}
            footerInfo={(
              <>
                <strong>
                  已完成 {completionItems.filter((item) => item.done).length} / {completionItems.length} 项信息
                </strong>
                <span>保存后仍可继续完善</span>
              </>
            )}
            footerActions={(
              <FormActions
                primaryLabel="保存"
                submittingLabel="保存中…"
                primaryType="submit"
                primaryForm={EAT_FOOD_EDITOR_FORM_ID}
                primaryDisabled={props.isSavingFood || hasStaleEditDraft || !Boolean(form.name.trim() || isSelfMade)}
                isSubmitting={Boolean(props.isSavingFood)}
                secondaryLabel="取消"
                onSecondary={requestCloseEditor}
              />
            )}
            onClose={requestCloseEditor}
          >
            {hasStaleEditDraft ? (
              <div className="food-plan-detail-stale-notice" role="status">
                <div>
                  <strong>这份食物已被家人更新</strong>
                  <p>为了避免覆盖最新内容，请先载入最新信息，再核对并保存修改。</p>
                </div>
                <ActionButton
                  tone="secondary"
                  size="compact"
                  type="button"
                  disabled={Boolean(props.isSavingFood)}
                  onClick={reloadLatestForEdit}
                >
                  载入最新信息
                </ActionButton>
              </div>
            ) : null}
            <FoodEditorForm
              embedded
              availableSceneTagOptions={availableSceneTagOptions}
              canSubmit={!props.isSavingFood && !hasStaleEditDraft && Boolean(form.name.trim() || isSelfMade)}
              completionItems={completionItems}
              completionPercent={completionPercent}
              currentRecipe={recipe}
              editorProfile={{
                title: isSelfMade ? '家常菜信息' : '食物信息',
                description: '保存后会更新这份家常菜的基础信息。',
              }}
              editorRecipeCover={recipe?.images[0]?.url}
              editorRecipeMeta={recipe ? `${recipe.ingredient_items.length} 项用料 · ${recipe.steps.length} 步` : '还没有做法'}
              formId={EAT_FOOD_EDITOR_FORM_ID}
              form={form}
              imageState={imageComposer.state}
              isSavingFood={props.isSavingFood}
              isDeletingFood={Boolean(props.isDeletingFood || props.isDeletingRecipe || smartDelete.isLoadingCheck)}
              isSceneTagPickerOpen={isSceneTagPickerOpen}
              isSelfMade={isSelfMade}
              isUpdatingScene={false}
              newSceneTagName={newSceneTagName}
              sceneTags={sceneTags}
              showActions={false}
              submitLabel="保存"
              view="edit"
              onAddSceneTag={(tag) =>
                setForm((current) => ({
                  ...current,
                  sceneTags: [...new Set([...splitTags(current.sceneTags), tag])].join('、'),
                }))
              }
              onBack={requestCloseEditor}
              onCreateAndAddSceneTag={() => {
                const name = newSceneTagName.trim();
                if (!name) return;
                setForm((current) => ({
                  ...current,
                  sceneTags: [...new Set([...splitTags(current.sceneTags), name])].join('、'),
                }));
                setNewSceneTagName('');
                setIsSceneTagPickerOpen(false);
              }}
              onFormChange={setForm}
              onGenerateImage={(mode) => {
                void imageComposer.generate(mode);
              }}
              onEditRecipe={() => {
                setIsEditing(false);
                props.onEditRecipe(props.food);
              }}
              onRemoveSceneTag={(tag) =>
                setForm((current) => ({
                  ...current,
                  sceneTags: splitTags(current.sceneTags).filter((item) => item !== tag).join('、'),
                }))
              }
              onResetImage={() => imageComposer.reset()}
              onSceneTagPickerToggle={() => setIsSceneTagPickerOpen((current) => !current)}
              onSubmit={(event) => {
                void handleSubmitFood(event);
              }}
              onToggleMealType={(mealType, checked) =>
                setForm((current) => ({
                  ...current,
                  suitableMealTypes: checked
                    ? [...new Set([...current.suitableMealTypes, mealType])]
                    : current.suitableMealTypes.filter((item) => item !== mealType),
                }))
              }
              onTriggerDelete={
                Boolean(props.deleteFood || props.archiveFood || props.deleteRecipe || props.archiveRecipe)
                  ? () => {
                      void smartDelete.openCheck({
                        kind: 'food',
                        food: props.food,
                        linkedRecipe: recipe,
                      });
                    }
                  : undefined
              }
              onUploadImage={(files) => {
                void imageComposer.upload(files);
              }}
              resolveAssetUrl={resolveUrl}
              setNewSceneTagName={setNewSceneTagName}
            />
            {saveError ? <p className="food-plan-detail-action-error" role="alert">{saveError}</p> : null}
          </WorkspaceModal>
        </WorkspaceOverlayFrame>
      ) : null}

      <ConfirmDialog
        open={confirmDiscardEdit}
        title="放弃未保存的修改？"
        description="关闭后当前编辑的食物信息不会保存。"
        confirmLabel="放弃修改"
        cancelLabel="继续编辑"
        tone="danger"
        rootClassName="eat-task-body-overlay-root"
        onCancel={() => setConfirmDiscardEdit(false)}
        onClose={() => setConfirmDiscardEdit(false)}
        onConfirm={() => {
          setConfirmDiscardEdit(false);
          setIsEditing(false);
        }}
      />

      <FoodPlanDialog
        isOpen={isPlanDialogOpen}
        selectedPlanFood={props.food}
        foods={props.foods}
        recipes={props.recipes}
        planFoodSearch={planFoodSearch}
        planForm={planForm}
        todayDate={todayKey()}
        isUpdatingPlan={props.isUpdatingPlan}
        errorMessage={planError}
        overlayRootClassName="eat-task-body-overlay-root"
        onClose={() => {
          setPlanError(null);
          setIsPlanDialogOpen(false);
        }}
        onSubmit={(event) => {
          void handleSubmitPlan(event);
        }}
        onClearPlanFoodSelection={() => {
          setPlanForm((current) => ({ ...current, foodId: '' }));
          setPlanFoodSearch('');
        }}
        onPlanFoodSearchChange={setPlanFoodSearch}
        onSelectPlanFood={(food) => {
          setPlanForm((current) => ({
            ...current,
            foodId: food.id,
            mealType: getDefaultMealType(food),
          }));
          setPlanFoodSearch(food.name);
        }}
        onPlanDateChange={(value) => setPlanForm((current) => ({ ...current, planDate: value }))}
        onMealTypeChange={(value) => setPlanForm((current) => ({ ...current, mealType: value }))}
        onPlanNoteChange={(value) => setPlanForm((current) => ({ ...current, note: value }))}
        resolveFoodAssetUrl={resolveUrl}
        getFoodCover={getFoodCover}
        getFoodCoverAsset={getFoodCoverAsset}
        getDefaultMealType={getDefaultMealType}
        getPlanDateParts={getFoodPlanDateParts}
        normalizeFoodType={normalizeFoodType}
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
            deleteFood: props.deleteFood,
            deleteRecipe: props.deleteRecipe,
            onSuccess: handleSmartDeleteSuccess,
          })
        }
        onConfirmArchive={
          props.archiveFood || props.archiveRecipe
            ? () =>
                void smartDelete.confirmArchive({
                  archiveFood: props.archiveFood,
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
