import { useCallback, useLayoutEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import type { Food, FoodPlanItem } from '../../api/types/food';
import type { MealLog } from '../../api/types/meal';
import {
  createMealBusinessDate,
  createMealRecordDateOptions,
} from '../../features/meals/MealComposerModel';
import {
  IDLE_IMAGE_GENERATION_STATE,
  useImageComposer,
} from '../../hooks/useImageComposer';
import { useNotice } from '../../hooks/useNotice';
import { useTabletViewport } from '../../hooks/useViewportTier';
import { formatDate, getFoodCover, getFoodCoverAsset, MEAL_TYPE_LABELS, todayKey } from '../../lib/ui';
import { resolveIngredientImageUrl } from '../recipes/RecipeWorkspaceModel';
import { SHOPPING_UNIT_OPTIONS } from '../recipes/RecipeWorkspaceOptions';
import { useRecipeDraftGeneration } from '../recipes/useRecipeDraftGeneration';
import { useRecipeEditorState } from '../recipes/useRecipeEditorState';
import { useRecipeShoppingState } from '../recipes/useRecipeShoppingState';
import { ConfirmDialog } from '../ui-kit';
import { type FoodLibraryCardActions } from './FoodLibraryCard';
import { getMobileFoodSceneFilterState } from './FoodMobileSceneModel';
import { type FoodPlanSurfaceProps } from './FoodPlanSurface';
import { FoodPlanWeekMobilePage } from './FoodPlanWeekMobilePage';
import {
  buildFoodShoppingDialogState,
  type FoodShoppingDialogState,
} from './FoodShoppingModel';
import { FoodWorkspaceDiscoverDesktop, FoodWorkspaceDiscoverMobile } from './FoodWorkspaceDiscoverDesktop';
import { FoodWorkspaceDiscoverView } from './FoodWorkspaceDiscoverView';
import { FoodWorkspaceEditorSurface } from './FoodWorkspaceEditorSurface';
import { buildFoodWorkspaceEditorViewModel } from './FoodWorkspaceEditorViewModel';
import {
  buildFoodCookingSummaryFromRecipeCards,
  getDefaultMealType,
  getFoodSceneTags,
  isReadyLikeFood,
  normalizeFoodType,
  type FoodCookingSummary,
} from './FoodWorkspaceHelpers';
import {
  getFoodCardPrimaryActionLabel,
  getFoodImagePayload,
  getFoodPlanDateParts,
  getSuggestedMealTypeForHour,
  isReadyLikeType,
  resolveFoodAssetUrl,
} from './FoodWorkspaceModel';
import { FoodWorkspaceNotice } from './FoodWorkspaceNotice';
import { FoodWorkspaceOperationalOverlays } from './FoodWorkspaceOperationalOverlays';
import {
  FOOD_GOVERNANCE_ISSUE_OPTIONS,
  FOOD_LENS_COPY,
  MOBILE_DEFAULT_FOOD_SCENES,
} from './FoodWorkspaceOptions';
import { buildFoodWorkspacePlanSurfaceProps } from './FoodWorkspacePlanSurfaceModel';
import { FoodWorkspaceShoppingOverlays } from './FoodWorkspaceShoppingOverlays';
import type { FoodWorkspaceProps } from './FoodWorkspaceTypes';
import {
  buildFoodGovernanceSummary,
  buildFoodMobileFilterTabs,
  buildFoodMobileWorkspaceViewModel,
} from './FoodWorkspaceViewModel';
import { submitFoodCookConfirmAction } from './useFoodCookActions';
import { useFoodEditorNavigation } from './useFoodEditorNavigation';
import { submitFoodFormAction } from './useFoodFormActions';
import { useFoodGovernanceData } from './useFoodGovernanceData';
import { useFoodNavigationRequests } from './useFoodNavigationRequests';
import { useFoodPlanState } from './useFoodPlanState';
import { useFoodQuickMealActions } from './useFoodQuickMealActions';
import { submitFoodRecipeEditorAction } from './useFoodRecipeEditorActions';
import { useFoodSceneState } from './useFoodSceneState';
import { createFoodShoppingSubmit } from './useFoodShoppingActions';
import { useFoodWorkspaceData } from './useFoodWorkspaceData';
import { useFoodWorkspaceDialogState } from './useFoodWorkspaceDialogState';
import { useFoodWorkspaceSearch } from './useFoodWorkspaceSearch';
import { useFoodWorkspaceState } from './useFoodWorkspaceState';
import { useCompactMealRecordController } from '../../features/meals/useCompactMealRecordController';
import { SmartEntityDeletionDialog } from '../../features/deletion/SmartEntityDeletionDialog';
import {
  useSmartEntityDeletion,
  type SmartDeletionOutcome,
  type SmartDeletionTarget,
} from '../../features/deletion/useSmartEntityDeletion';

const FOOD_EDITOR_FORM_ID = 'food-editor-form';

export { FOOD_CREATE_TYPE_OPTIONS, type FoodGovernanceIssue } from './FoodWorkspaceOptions';
export { buildFoodPayloadFromForm, type FoodFormState } from './FoodWorkspaceModel';
export { getSuggestedMealTypeForHour } from './FoodWorkspaceModel';

export type { TodayFoodRecommendation } from './FoodRecommendationsModel';
export { buildTodayFoodRecommendations } from './FoodRecommendationsModel';

export { resolveFoodNavigationRequestAction } from './FoodNavigationModel';
export type { FoodWorkspaceNavigationRequest } from './FoodNavigationModel';

// Ordinary Food recording uses recordMeal + MealQuickRecordView via FoodWorkspaceOperationalOverlays.
export function FoodWorkspace(props: FoodWorkspaceProps) {
  const isPhoneViewport = Boolean(props.isPhoneViewport);
  const isTabletViewport = useTabletViewport(isPhoneViewport ? false : props.isTabletViewport);
  const {
    view,
    setView,
    editingFood,
    detailFoodId,
    closeDetail,
    form,
    setForm,
    isEditorDirty,
    search,
    setSearch,
    lensFilter,
    setLensFilter,
    governanceIssueFilter,
    setGovernanceIssueFilter,
    typeFilter,
    setTypeFilter,
    mealFilter,
    setMealFilter,
    sceneFilter,
    setSceneFilter,
    isSceneTagPickerOpen,
    setIsSceneTagPickerOpen,
    newSceneTagName,
    setNewSceneTagName,
    feedback,
    setFeedback,
    editorSceneTags,
    openCreate,
    openEdit,
    openDetail,
    submitFood,
    toggleMealType,
    removeSceneTag,
    addSceneTag,
    createAndAddSceneTag,
    clearFoodFilters,
    openGovernanceIssue,
  } = useFoodWorkspaceState({
    foods: props.foods,
    foodScenes: props.foodScenes,
    recipes: props.recipes,
    navigationRequest: props.navigationRequest,
    createFood: props.createFood,
    updateFood: props.updateFood,
    createFoodScene: props.createFoodScene,
  });
  const { notice, showNotice, clearNotice } = useNotice();
  const recipeShopping = useRecipeShoppingState({
    ingredients: props.ingredients,
    createShoppingItem: props.createShoppingItem,
    showRecipeNotice: showNotice,
  });
  const foodPlanWeekRef = useRef<HTMLDivElement | null>(null);
  const [mobileWeekPlanDate, setMobileWeekPlanDate] = useState<string | null>(null);
  const [confirmDiscardEditor, setConfirmDiscardEditor] = useState(false);
  const [planMealEnrichment, setPlanMealEnrichment] = useState<{
    meal: MealLog;
    planItem: FoodPlanItem;
  } | null>(null);
  const [foodShoppingDialog, setFoodShoppingDialog] = useState<FoodShoppingDialogState | null>(null);
  const [foodShoppingError, setFoodShoppingError] = useState<string | null>(null);
  const [isFoodShoppingSubmitting, setIsFoodShoppingSubmitting] = useState(false);
  const smartDelete = useSmartEntityDeletion();

  const handleNavigateToWeek = useCallback((planDate: string) => {
    if (isPhoneViewport) {
      setMobileWeekPlanDate(planDate);
      return;
    }
    requestAnimationFrame(() => {
      foodPlanWeekRef.current?.scrollIntoView?.({ block: 'start', behavior: 'smooth' });
      foodPlanWeekRef.current?.focus({ preventScroll: true });
    });
  }, [isPhoneViewport]);

  const {
    closeSceneForm,
    deleteScene,
    generateFoodSceneImage,
    isSceneManagerOpen,
    openCreateScene,
    openEditScene,
    sceneCards,
    sceneDraft,
    sceneFormMode,
    sceneImageState,
    setIsSceneManagerOpen,
    setSceneDraft,
    submitScene,
  } = useFoodSceneState({
    foods: props.foods,
    foodScenes: props.foodScenes,
    createFoodScene: props.createFoodScene,
    updateFoodScene: props.updateFoodScene,
    deleteFoodScene: props.deleteFoodScene,
  });
  const {
    activePlanDetailFood,
    activePlanDetailItem,
    clearPlanFoodSelection,
    closePlanDetail,
    closePlanDialog,
    completePlanItem,
    deletePlanDetail,
    foodPlanDays,
    isPlanDetailEditing,
    isPlanDialogOpen,
    openPlanDetail,
    openPlanDialog,
    planDetailForm,
    planFoodSearch,
    planForm,
    reloadPlanDetailForm,
    resetPlanDetailForm,
    selectedPlanFood,
    setIsPlanDetailEditing,
    setPlanDetailForm,
    setPlanFoodSearch,
    setPlanForm,
    submitPlanDetail,
    submitPlanItem,
  } = useFoodPlanState({
    foods: props.foods,
    foodPlanItems: props.foodPlanItems,
    foodPlanWeekRange: props.foodPlanWeekRange,
    navigationRequest: props.foodPlanNavigationRequest,
    onNavigateToWeek: handleNavigateToWeek,
    showNotice,
    setFeedback,
    getDefaultMealType,
    createFoodPlanItem: props.createFoodPlanItem,
    updateFoodPlanItem: props.updateFoodPlanItem,
    deleteFoodPlanItem: props.deleteFoodPlanItem,
    completeFoodPlanItem: props.completeFoodPlanItem,
    // Plan complete must never publish ordinary record undo.
    publishRecordResult: undefined,
    onMealRecorded: (meal, planItem) => setPlanMealEnrichment({ meal, planItem }),
    onStartRecipe: props.onStartRecipe,
  });
  const recipeEditor = useRecipeEditorState({ ingredients: props.ingredients });
  const {
    appliedSearch: appliedFoodSearch,
    matchedFoodIds,
    searchAwareFoods: remoteSearchFoods,
    isFetching: isFoodSearchFetching,
    errorMessage: foodSearchError,
    retry: retryFoodSearch,
    composition: foodSearchComposition,
  } = useFoodWorkspaceSearch(search);
  const searchAwareFoods = remoteSearchFoods ?? props.foods;

  const {
    recipeCards,
    repeatFoods,
    repeatFoodCount,
    filteredFoods,
    foodCardViewModels,
    foodCardResetKey,
  } = useFoodWorkspaceData({
    foods: props.foods,
    searchAwareFoods,
    recipes: props.recipes,
    ingredients: props.ingredients,
    inventoryItems: props.inventoryItems,
    inventoryStates: props.inventoryStates,
    mealLogs: props.mealLogs,
    appliedFoodSearch,
    matchedFoodIds,
    typeFilter,
    mealFilter,
    lensFilter,
    sceneFilter,
    governanceIssueFilter,
  });
  const getFoodCookingSummary = (food: Food): FoodCookingSummary | null =>
    buildFoodCookingSummaryFromRecipeCards(food, recipeCards);
  const { expiringFoods, needsInfoFoods, governanceIssueSummaries, governanceQueue } = useFoodGovernanceData({
    foods: props.foods,
    recipes: props.recipes,
    issueFilter: governanceIssueFilter,
    issueOptions: FOOD_GOVERNANCE_ISSUE_OPTIONS,
  });
  const suggestedMealType = useMemo(() => getSuggestedMealTypeForHour(), []);
  const currentLensCopy = FOOD_LENS_COPY[lensFilter];
  const detailFood = detailFoodId
    ? searchAwareFoods.find((food) => food.id === detailFoodId) ?? props.foods.find((food) => food.id === detailFoodId) ?? null
    : null;
  const governanceSummary = buildFoodGovernanceSummary({
    expiringFoods,
    needsInfoFoods,
    governanceQueue,
    recipes: props.recipes,
    hasFilters: Boolean(search.trim()) || typeFilter !== 'all' || mealFilter !== 'all' || lensFilter !== 'all' || sceneFilter !== 'all' || governanceIssueFilter !== 'all',
  });
  const { managementIssueCount, nextGovernanceFood, nextGovernanceSummary, hasFoodFilters } = governanceSummary;
  const todayDate = todayKey();
  const mealBusinessDate = createMealBusinessDate();
  // Recipe cook confirmation still uses FoodQuickMealDialog (no stock fields).
  const {
    quickMealDialog,
    setQuickMealDialog,
    isFoodRecipeEditorOpen,
    setIsFoodRecipeEditorOpen,
    mobileCookingFilter,
    setMobileCookingFilter,
  } = useFoodWorkspaceDialogState();
  const quickMealDateOptions = useMemo(
    () => createMealRecordDateOptions(mealBusinessDate),
    [mealBusinessDate],
  );
  const compactRecord = useCompactMealRecordController({
    recipes: props.recipes,
    recordMeal: props.recordMeal,
    loadMealCandidates: props.loadMealCandidates,
    onRecordSuccess: props.onRecordSuccess,
    onSuccess: (_response, submitted) => {
      setFeedback(
        `${submitted.food.name} 已记入${submitted.date === mealBusinessDate ? '今天' : formatDate(submitted.date)}${MEAL_TYPE_LABELS[submitted.mealType]}`,
      );
    },
  });
  const {
    openQuickMealDialog,
    updateQuickMealDialog,
    handleFoodCardPrimaryAction,
  } = useFoodQuickMealActions({
    recipes: props.recipes,
    mealBusinessDate,
    suggestedMealType,
    setQuickMealDialog,
    openCompactMealRecord: compactRecord.open,
  });

  function selectMobileFoodScene(sceneName: string) {
    const nextFilters = getMobileFoodSceneFilterState(sceneName);
    setSearch(nextFilters.search);
    setLensFilter(nextFilters.lensFilter);
    setTypeFilter(nextFilters.typeFilter);
    setMealFilter(nextFilters.mealFilter);
    setSceneFilter(nextFilters.sceneFilter);
    setGovernanceIssueFilter(nextFilters.governanceIssueFilter);
  }

  const mobileWorkspaceViewModel = buildFoodMobileWorkspaceViewModel({
    foods: props.foods,
    filteredFoods,
    sceneCards,
    defaultScenes: MOBILE_DEFAULT_FOOD_SCENES,
    cookingFilter: mobileCookingFilter,
    appliedSearch: appliedFoodSearch,
    typeFilter,
    mealFilter,
    lensFilter,
    sceneFilter,
    governanceIssueFilter,
    getCookingSummary: getFoodCookingSummary,
  });
  const mobileScenePages = mobileWorkspaceViewModel.mobileScenePages.map((page) =>
    page.map((card) => ({ ...card, onClick: () => selectMobileFoodScene(card.title) })),
  );
  const mobileLibraryFoods = mobileWorkspaceViewModel.mobileLibraryFoods;
  const mobileLibraryResetKey = mobileWorkspaceViewModel.mobileLibraryResetKey;
  const mobileFilterTabs = buildFoodMobileFilterTabs({
    lensFilter,
    typeFilter,
    mealFilter,
    sceneFilter,
    governanceIssueFilter,
    cookingFilter: mobileCookingFilter,
    clearFilters: clearFoodFilters,
    setCookingFilter: setMobileCookingFilter,
    setLensFilter,
    setTypeFilter,
    setMealFilter,
    setSceneFilter,
    setGovernanceIssueFilter,
  });

  const imagePayload = getFoodImagePayload(form, props.recipes);
  const imageComposer = useImageComposer({
    value: form.images,
    payload: imagePayload,
    onChange: (next) => setForm((current) => ({ ...current, images: next })),
    uploadErrorMessage: '图片上传成功，但生成主图失败。',
    generateErrorMessage: '生成主图失败，请稍后再试。',
  });
  const currentRecipe = props.recipes.find((recipe) => recipe.id === form.recipeId);
  const currentRecipeCard = currentRecipe ? recipeCards.find((card) => card.recipe.id === currentRecipe.id) ?? null : null;
  const editorViewModel = buildFoodWorkspaceEditorViewModel({
    form,
    editingFood,
    recipes: props.recipes,
    foods: props.foods,
    foodScenes: props.foodScenes,
    editorSceneTags,
    recipeForm: recipeEditor.form,
    ingredientRows: recipeEditor.ingredientRows,
    ingredients: props.ingredients,
    view,
    isSavingFood: Boolean(props.isSavingFood),
    isCreatingRecipe: Boolean(props.isCreatingRecipe),
    isUpdatingRecipe: Boolean(props.isUpdatingRecipe),
  });
  const {
    isSelfMade,
    editorProfile,
    editorCompletionItems,
    editorCompletedCount,
    editorCompletionPercent,
    availableSceneTagOptions,
    editorRecipeCover,
    editorRecipeMeta,
    canSubmit,
    foodEditorSubmitLabel,
    recipeEditorSceneTags,
    recipeEditorCoverAsset,
    recipeEditorCoverUrl,
    recipeEditorCompletionItems,
    recipeEditorCompletionPercent,
    recipeEditorIngredientCount,
    recipeEditorStepCount,
    recipeEditorSceneSelectOptions,
    recipeEditorImagePayload,
    recipeEditorSubmitDisabled,
  } = editorViewModel;
  const recipeEditorImageComposer = useImageComposer({
    value: recipeEditor.form.images,
    payload: recipeEditorImagePayload,
    onChange: (images) => recipeEditor.setForm((current) => ({ ...current, images })),
    uploadErrorMessage: '参考图上传或 AI 主图生成失败',
    generateErrorMessage: 'AI 主图生成失败',
  });
  const recipeDraftGen = useRecipeDraftGeneration({
    editor: recipeEditor,
    ingredients: props.ingredients,
    resetKey: isFoodRecipeEditorOpen ? (recipeEditor.selectedRecipeId ?? form.recipeId ?? 'new') : null,
    isImageGenerating: recipeEditorImageComposer.state.isGenerating,
    onApplied: (title) => {
      showNotice({
        tone: 'success',
        title: 'AI 已补充菜谱',
        message: title ? `已为「${title}」填入用料和步骤，核对后保存即可。` : '已填入用料和步骤，核对后保存即可。',
      });
    },
  });

  const {
    handleOpenCreate,
    handleOpenEdit,
    handleOpenRecipeEditorDirectly: openRecipeEditorDirectly,
    closeFoodRecipeEditor,
  } = useFoodEditorNavigation({
    resetFoodImage: () => imageComposer.setState(IDLE_IMAGE_GENERATION_STATE),
    resetRecipeImage: () => recipeEditorImageComposer.setState(IDLE_IMAGE_GENERATION_STATE),
    openCreate,
    openEdit,
    recipeCards,
    recipeEditorOpenCreate: recipeEditor.openCreate,
    recipeEditorOpenEdit: recipeEditor.openEdit,
    resetRecipeSelection: () => {
      recipeEditor.setSelectedRecipeId(null);
      recipeEditor.setSelectedRecipeRowVersion(null);
    },
    setRecipeEditorOpen: setIsFoodRecipeEditorOpen,
    closeDetail,
  });

  function handleOpenRecipeEditor() {
    if (!currentRecipeCard) {
      if (view === 'create' && isSelfMade) {
        recipeEditor.openCreate();
        setIsFoodRecipeEditorOpen(true);
        return;
      }
      showNotice({ tone: 'warning', title: '还没有菜谱', message: '请先补充菜谱和用料。' });
      return;
    }
    recipeEditorImageComposer.setState(IDLE_IMAGE_GENERATION_STATE);
    recipeEditor.openEdit(currentRecipeCard);
    setIsFoodRecipeEditorOpen(true);
  }

  function handleOpenRecipeEditorDirectly(food: Food) {
    if (openRecipeEditorDirectly(food)) return;
    showNotice({
      tone: 'warning',
      title: food.recipe_id ? '没有找到对应菜谱' : '没有相关菜谱',
      message: food.recipe_id ? '请确认该菜谱是否存在。' : '这份食物还没有对应的菜谱。',
    });
  }

  function closeFoodRecipeEditorIfAllowed() {
    if (!props.isCreatingRecipe && !props.isUpdatingRecipe && !recipeDraftGen.isBusy && !recipeDraftGen.isOpen) {
      closeFoodRecipeEditor();
    }
  }

  function closeFoodEditorIfAllowed() {
    if (props.isSavingFood || smartDelete.isSubmitting) return;
    if (isEditorDirty) {
      setConfirmDiscardEditor(true);
      return;
    }
    setView('list');
  }

  const editingRecipeTarget = recipeEditor.selectedRecipeId
    ? props.recipes.find((recipe) => recipe.id === recipeEditor.selectedRecipeId) ?? currentRecipe ?? null
    : currentRecipe ?? null;

  function handleSmartDeleteSuccess(outcome: SmartDeletionOutcome, target: SmartDeletionTarget) {
    const label = target.kind === 'recipe' ? target.recipe.title : target.kind === 'food' ? target.food.name : target.ingredient.name;
    setIsFoodRecipeEditorOpen(false);
    setConfirmDiscardEditor(false);
    setView('list');
    closeDetail();
    showNotice({
      tone: 'success',
      title: outcome === 'hard_deleted' ? '已删除' : '已归档',
      message:
        outcome === 'hard_deleted'
          ? `已彻底删除「${label}」。`
          : `「${label}」已归档隐藏，随时可在「我的家庭 → 已归档条目」中恢复。`,
    });
  }

  function handleSubmitFood(event: FormEvent<HTMLFormElement>) {
    void submitFoodFormAction({
      event,
      canSubmit,
      form,
      isReadyLike: isReadyLikeType(form.type),
      isSelfMade,
      recipeForm: recipeEditor.form,
      ingredientRows: recipeEditor.ingredientRows,
      ingredients: props.ingredients,
      recipes: props.recipes,
      selectedRecipeId: recipeEditor.selectedRecipeId,
      selectedRecipeRowVersion: recipeEditor.selectedRecipeRowVersion,
      onRecipeSaved: (saved) => {
        recipeEditor.setSelectedRecipeId(saved.id);
        recipeEditor.setSelectedRecipeRowVersion(saved.row_version);
      },
      submitFood,
      updateRecipe: props.updateRecipe,
      createRecipe: props.createRecipe,
      setView,
      resetFoodImage: () => imageComposer.setState(IDLE_IMAGE_GENERATION_STATE),
      resetRecipeImage: () => recipeEditorImageComposer.setState(IDLE_IMAGE_GENERATION_STATE),
      showNotice,
    });
  }

  function submitFoodRecipeEditor(event: FormEvent<HTMLFormElement>) {
    void submitFoodRecipeEditorAction(event, {
      form,
      recipeForm: recipeEditor.form,
      ingredientRows: recipeEditor.ingredientRows,
      ingredients: props.ingredients,
      recipes: props.recipes,
      selectedRecipeId: recipeEditor.selectedRecipeId,
      selectedRecipeRowVersion: recipeEditor.selectedRecipeRowVersion,
      onRecipeSaved: (saved) => {
        recipeEditor.setSelectedRecipeId(saved.id);
        recipeEditor.setSelectedRecipeRowVersion(saved.row_version);
      },
      updateRecipe: props.updateRecipe,
      createRecipe: props.createRecipe,
      showNotice,
      setForm,
      setView,
      view: view === 'list' ? 'create' : view,
      isSelfMade,
      closeEditor: () => {
        setIsFoodRecipeEditorOpen(false);
        recipeEditorImageComposer.setState(IDLE_IMAGE_GENERATION_STATE);
      },
      resetImageState: () => imageComposer.setState(IDLE_IMAGE_GENERATION_STATE),
    });
  }

  function openFoodShoppingDialog(food: Food) {
    if (!isReadyLikeFood(food)) return;
    setFoodShoppingError(null);
    setFoodShoppingDialog(buildFoodShoppingDialogState(food, props.shoppingItems));
  }

  function openFoodShopping(food: Food) {
    if (normalizeFoodType(food) === 'selfMade' && food.recipe_id) {
      const card = recipeCards.find((entry) => entry.recipe.id === food.recipe_id);
      if (!card) {
        showNotice({ tone: 'warning', title: '暂时无法打开菜谱', message: '没有找到这道家常菜需要的食材，请刷新后再试。' });
        return;
      }
      recipeShopping.openShoppingDialog(card, () => undefined, card.availabilityKnown === false ? 'all' : 'shortages');
      return;
    }
    openFoodShoppingDialog(food);
  }

  const submitFoodShopping = createFoodShoppingSubmit({
    dialog: foodShoppingDialog,
    isSubmitting: isFoodShoppingSubmitting,
    setDialog: setFoodShoppingDialog,
    setSubmitting: setIsFoodShoppingSubmitting,
    setError: setFoodShoppingError,
    createShoppingItem: props.createShoppingItem,
    updateShoppingItem: props.updateShoppingItem,
    showNotice,
  });

  function submitCookConfirmDialog(event: FormEvent<HTMLFormElement>) {
    void submitFoodCookConfirmAction({
      event,
      dialog: quickMealDialog,
      recipes: props.recipes,
      setDialog: setQuickMealDialog,
      navigate: props.navigate,
      onStartRecipe: props.onStartRecipe,
    });
  }

  const foodLibraryCardActionsRef = useRef<FoodLibraryCardActions>({
    onOpenDetail: openDetail,
    onToggleFavorite: (food) => {
      void props.updateFoodFavorite(food.id, !food.favorite, food.row_version);
    },
    onPrimaryAction: handleFoodCardPrimaryAction,
    onAddShopping: openFoodShopping,
    onAddPlan: (food) => openPlanDialog(food),
  });
  useLayoutEffect(() => {
    foodLibraryCardActionsRef.current = {
      onOpenDetail: openDetail,
      onToggleFavorite: (food) => {
        void props.updateFoodFavorite(food.id, !food.favorite, food.row_version);
      },
      onPrimaryAction: handleFoodCardPrimaryAction,
      onAddShopping: openFoodShopping,
      onAddPlan: (food) => openPlanDialog(food),
    };
  });

  function openNextGovernanceFood() {
    const nextFood = governanceQueue[0];
    if (!nextFood) return;
    handleOpenEdit(nextFood);
  }

  useFoodNavigationRequests({
    foods: props.foods,
    navigationRequest: props.navigationRequest,
    onEdit: handleOpenEdit,
    onQuickMeal: openQuickMealDialog,
  });

  const getPlanItemCoverAsset = useCallback((item: FoodPlanItem) => {
    const food = props.foods.find((candidate) => candidate.id === item.food_id);
    return food ? getFoodCoverAsset(food, props.recipes) : null;
  }, [props.foods, props.recipes]);

  const mobileWeekPage = mobileWeekPlanDate ? (
    <FoodPlanWeekMobilePage
      weekRange={props.foodPlanWeekRange}
      days={foodPlanDays}
      selectedDate={mobileWeekPlanDate}
      todayDate={todayDate}
      isUpdatingPlan={props.isUpdatingPlan}
      canCreatePlan={props.foods.length > 0}
      getPlanItemCoverAsset={getPlanItemCoverAsset}
      onSelectDate={setMobileWeekPlanDate}
      onPreviousWeek={props.onFoodPlanPreviousWeek}
      onCurrentWeek={props.onFoodPlanCurrentWeek}
      onNextWeek={props.onFoodPlanNextWeek}
      onCreatePlan={(defaults) => openPlanDialog(undefined, defaults)}
      onOpenItem={(item) => {
        setMobileWeekPlanDate(null);
        openPlanDetail(item);
      }}
      onBack={() => setMobileWeekPlanDate(null)}
    />
  ) : null;

  const planSurfaceProps: FoodPlanSurfaceProps = buildFoodWorkspacePlanSurfaceProps({
    weekRange: props.foodPlanWeekRange,
    days: foodPlanDays,
    getPlanItemCoverAsset,
    weekSectionRef: foodPlanWeekRef,
    isUpdatingPlan: props.isUpdatingPlan,
    isStartingPlanItem: Boolean(props.isCompletingPlan || props.isQuickAdding),
    canCreatePlan: props.foods.length > 0,
    mobileWeekPage,
    onPreviousWeek: props.onFoodPlanPreviousWeek,
    onCurrentWeek: props.onFoodPlanCurrentWeek,
    onNextWeek: props.onFoodPlanNextWeek,
    onCreatePlan: (defaults) => openPlanDialog(undefined, defaults),
    onOpenPlanItem: openPlanDetail,
    onStartPlanItem: (item: FoodPlanItem) => {
      void completePlanItem(item);
    },
  });

  const discoverDesktopContent = !isPhoneViewport ? (
    <FoodWorkspaceDiscoverDesktop
      isTabletViewport={isTabletViewport}
      search={search}
      searchLoading={isFoodSearchFetching}
      searchError={foodSearchError}
      onRetrySearch={retryFoodSearch}
      typeFilter={typeFilter}
      mealFilter={mealFilter}
      lensFilter={lensFilter}
      governanceIssueFilter={governanceIssueFilter}
      hasFoodFilters={hasFoodFilters}
      filteredFoods={filteredFoods}
      totalFoods={props.foods.length}
      governanceQueueLength={governanceQueue.length}
      needsInfoCount={needsInfoFoods.length}
      nextGovernanceSummary={nextGovernanceSummary}
      governanceIssueSummaries={governanceIssueSummaries}
      feedback={feedback}
      currentLensCopy={currentLensCopy}
      foodCardViewModels={foodCardViewModels}
      foodCardResetKey={foodCardResetKey}
      foodLibraryCardActionsRef={foodLibraryCardActionsRef}
      repeatFoods={repeatFoods}
      repeatFoodCount={repeatFoodCount}
      managementIssueCount={managementIssueCount}
      foodScenes={props.foodScenes}
      sceneCards={sceneCards}
      sceneFilter={sceneFilter}
      nextGovernanceFood={nextGovernanceFood}
      planSurfaceProps={planSurfaceProps}
      onCreateFood={handleOpenCreate}
      onOpenLogs={props.onOpenLogs}
      onSearchChange={setSearch}
      onSearchClear={() => setSearch('')}
      onSearchCompositionStart={foodSearchComposition.onCompositionStart}
      onSearchCompositionEnd={foodSearchComposition.onCompositionEnd}
      onTypeFilterChange={setTypeFilter}
      onMealFilterChange={setMealFilter}
      onClearFilters={clearFoodFilters}
      onOpenNextGovernanceFood={openNextGovernanceFood}
      onGovernanceIssueChange={openGovernanceIssue}
      onSetLensFavorite={() => setLensFilter('favorite')}
      onSetLensExpiring={() => (expiringFoods.length > 0 ? setLensFilter('expiring') : openGovernanceIssue('all'))}
      onOpenGovernanceIssue={() => openGovernanceIssue('all')}
      onOpenSceneManager={() => setIsSceneManagerOpen(true)}
      onToggleScene={(sceneName) => setSceneFilter(sceneFilter === sceneName ? 'all' : sceneName)}
      isUpdatingFavorite={Boolean(props.isUpdatingFavorite)}
      isQuickAdding={Boolean(props.isQuickAdding)}
    />
  ) : null;

  const discoverMobileContent = isPhoneViewport ? (
    <FoodWorkspaceDiscoverMobile
      recipes={props.recipes}
      mealLogs={props.mealLogs}
      managementIssueCount={managementIssueCount}
      mobileScenePages={mobileScenePages}
      mobileLibraryFoods={mobileLibraryFoods}
      mobileLibraryResetKey={mobileLibraryResetKey}
      hasFoodFilters={hasFoodFilters}
      search={search}
      isSearchFetching={isFoodSearchFetching}
      searchError={foodSearchError}
      onRetrySearch={retryFoodSearch}
      emptyTitle={currentLensCopy.emptyTitle}
      isQuickAdding={props.isQuickAdding}
      isUpdatingFavorite={props.isUpdatingFavorite}
      notificationCenter={props.notificationCenter}
      weekPage={mobileWeekPage}
      foodPlanWeekRange={props.foodPlanWeekRange}
      foodPlanDays={foodPlanDays}
      todayDate={todayDate}
      canCreatePlan={props.foods.length > 0}
      getPlanItemCoverAsset={getPlanItemCoverAsset}
      onOpenWeekPlan={(date) => setMobileWeekPlanDate(date)}
      onFoodPlanPreviousWeek={props.onFoodPlanPreviousWeek}
      onFoodPlanCurrentWeek={props.onFoodPlanCurrentWeek}
      onFoodPlanNextWeek={props.onFoodPlanNextWeek}
      onOpenPlanItem={openPlanDetail}
      onCreatePlan={(defaults) => openPlanDialog(undefined, defaults)}
      resolveFoodAssetUrl={resolveFoodAssetUrl}
      getFoodCardPrimaryActionLabel={getFoodCardPrimaryActionLabel}
      getDefaultMealType={getDefaultMealType}
      getFoodSceneTags={getFoodSceneTags}
      getFoodCookingSummary={getFoodCookingSummary}
      onSearchChange={setSearch}
      onSearchCompositionStart={foodSearchComposition.onCompositionStart}
      onSearchCompositionEnd={foodSearchComposition.onCompositionEnd}
      onOpenGovernanceIssue={() => openGovernanceIssue('all')}
      onOpenSceneManager={() => setIsSceneManagerOpen(true)}
      onOpenDetail={openDetail}
      onOpenPlanDialog={(food) => openPlanDialog(food)}
      onHandleFoodCardPrimaryAction={handleFoodCardPrimaryAction}
      onToggleFavorite={(food) => void props.updateFoodFavorite(food.id, !food.favorite, food.row_version)}
      onOpenShopping={openFoodShopping}
      onOpenCreate={() => handleOpenCreate('takeout')}
      onOpenLogs={props.onOpenLogs}
      onClearFoodFilters={() => {
        clearFoodFilters();
        setMobileCookingFilter('all');
      }}
      filterTabs={mobileFilterTabs}
    />
  ) : null;

  const surfaceContent = (
    <FoodWorkspaceDiscoverView
      desktopContent={discoverDesktopContent}
      mobileContent={discoverMobileContent}
      isPhoneViewport={isPhoneViewport}
      loading={Boolean(props.foodsLoading && props.foods.length === 0)}
      errorMessage={props.foodsError ?? null}
      onRetry={props.onRetryFoods}
      isEmpty={Boolean(props.foodsError && props.foods.length === 0)}
      onCreateFood={() => handleOpenCreate('takeout')}
    />
  );

  const shoppingDialogFood = foodShoppingDialog
    ? props.foods.find((item) => item.id === foodShoppingDialog.draft.foodId) ?? null
    : null;

  return (
    <div className="food-workspace">
      <FoodWorkspaceNotice notice={notice} onClose={clearNotice} />
      {surfaceContent}
      <FoodWorkspaceShoppingOverlays
        food={shoppingDialogFood}
        foodShopping={foodShoppingDialog ? {
          open: true,
          draft: foodShoppingDialog.draft,
          existingItem: foodShoppingDialog.existingItem,
          busy: isFoodShoppingSubmitting,
          errorMessage: foodShoppingError,
          onDraftChange: (draft) => setFoodShoppingDialog((current) => current ? { ...current, draft } : current),
          onSubmit: () => void submitFoodShopping(),
          onClose: () => {
            if (!isFoodShoppingSubmitting) {
              setFoodShoppingDialog(null);
              setFoodShoppingError(null);
            }
          },
        } : null}
        recipeShopping={recipeShopping.shoppingDialogCard ? {
          open: true,
          card: recipeShopping.shoppingDialogCard,
          ingredients: props.ingredients,
          drafts: recipeShopping.shoppingDrafts,
          customForm: recipeShopping.shoppingCustomForm,
          isIngredientPickerOpen: recipeShopping.isShoppingIngredientPickerOpen,
          isCreatingShopping: recipeShopping.isSubmittingShopping || props.isCreatingShopping,
          submitError: recipeShopping.shoppingSubmitError,
          unitOptions: SHOPPING_UNIT_OPTIONS,
          resolveIngredientImageUrl,
          onClose: recipeShopping.closeShoppingDialog,
          onUpdateDraft: recipeShopping.updateShoppingDraft,
          onAdjustDraftQuantity: recipeShopping.adjustShoppingDraftQuantity,
          onRemoveDraft: recipeShopping.removeShoppingDraft,
          onAddRecipeIngredient: recipeShopping.addRecipeIngredientToShoppingDraft,
          onChangeCustomForm: recipeShopping.setShoppingCustomForm,
          onSetIngredientPickerOpen: recipeShopping.setIsShoppingIngredientPickerOpen,
          onSelectIngredientOption: recipeShopping.selectShoppingIngredientOption,
          onAdjustCustomQuantity: recipeShopping.adjustCustomShoppingQuantity,
          onAddCustomDraft: recipeShopping.addCustomShoppingDraft,
          onSubmit: () => void recipeShopping.submitShoppingDrafts(),
        } : null}
      />

      {/* FoodWorkspaceEditorSurface owns <FoodWorkspaceEditorOverlay and recipe editor composition. */}
      <FoodWorkspaceEditorSurface
        editor={{
          open: view !== 'list' && !isFoodRecipeEditorOpen,
          title: view === 'create' ? '新增食物' : '编辑食物',
          description: isSelfMade
            ? '家常菜的菜谱、用料和日常记录都可以在这里补充。'
            : '补充来源、价格、评分和到期信息，方便下次继续安排。',
          isSavingFood: Boolean(props.isSavingFood),
          isPhoneViewport,
          completedCount: editorCompletedCount,
          onClose: closeFoodEditorIfAllowed,
          onSubmit: handleSubmitFood,
          editor: {
            availableSceneTagOptions,
            canSubmit,
            completionItems: editorCompletionItems,
            completionPercent: editorCompletionPercent,
            currentRecipe,
            editorProfile,
            editorRecipeCover,
            editorRecipeMeta,
            showActions: false,
            formId: FOOD_EDITOR_FORM_ID,
            form,
            imageState: imageComposer.state,
            isSavingFood: props.isSavingFood,
            isDeletingFood: Boolean(props.isDeletingFood || props.isDeletingRecipe || smartDelete.isLoadingCheck),
            isSceneTagPickerOpen,
            isSelfMade,
            isUpdatingScene: props.isUpdatingScene,
            newSceneTagName,
            sceneTags: editorSceneTags,
            submitLabel: foodEditorSubmitLabel,
            view: view === 'edit' ? 'edit' : 'create',
            onAddSceneTag: addSceneTag,
            onBack: closeFoodEditorIfAllowed,
            onCreateAndAddSceneTag: () => void createAndAddSceneTag(),
            onEditRecipe: handleOpenRecipeEditor,
            onFormChange: setForm,
            onGenerateImage: (mode) => void imageComposer.generate(mode),
            onRemoveSceneTag: removeSceneTag,
            onResetImage: imageComposer.reset,
            onSceneTagPickerToggle: () => setIsSceneTagPickerOpen((current) => !current),
            onSubmit: handleSubmitFood,
            onToggleMealType: toggleMealType,
            onTriggerDelete:
              view === 'edit' &&
              editingFood &&
              Boolean(props.deleteFood || props.archiveFood || props.deleteRecipe || props.archiveRecipe)
                ? () => {
                    void smartDelete.openCheck({
                      kind: 'food',
                      food: editingFood,
                      linkedRecipe: currentRecipe ?? null,
                    });
                  }
                : undefined,
            onUploadImage: (files) => void imageComposer.upload(files),
            resolveAssetUrl: resolveFoodAssetUrl,
            setNewSceneTagName,
          },
        }}
        recipeEditor={isFoodRecipeEditorOpen ? {
          dialog: {
            currentRecipeTitle: currentRecipe?.title,
            isEditing: Boolean(recipeEditor.selectedRecipeId || form.recipeId),
            isSaving: Boolean(props.isCreatingRecipe || props.isUpdatingRecipe || recipeDraftGen.isBusy),
            closeOnBackdrop: !props.isCreatingRecipe && !props.isUpdatingRecipe && !recipeDraftGen.isBusy && !recipeDraftGen.isOpen,
            onClose: closeFoodRecipeEditorIfAllowed,
          },
          view: {
            isEditing: Boolean(recipeEditor.selectedRecipeId || form.recipeId),
            entityLabel: '菜谱',
            submitLabel: '保存菜谱',
            previewLabel: '回到食物',
            summaryCreateHint: '保存后回到食物库',
            backLabel: '回到食物',
            isRecipeAiApplied: recipeEditor.isRecipeAiApplied,
            selectedRecipeId: recipeEditor.selectedRecipeId,
            isRecipeDraftBusy: recipeDraftGen.isBusy,
            recipeDraftButtonLabel: recipeDraftGen.buttonLabel,
            showAiDraftAction: true,
            showDeleteAction: Boolean(editingRecipeTarget && (props.deleteRecipe || props.archiveRecipe)),
            compactHeader: true,
            isDeletingRecipe: Boolean(props.isDeletingRecipe || smartDelete.isLoadingCheck),
            onDelete: () => {
              if (editingRecipeTarget) {
                void smartDelete.openCheck({ kind: 'recipe', recipe: editingRecipeTarget });
              }
            },
            onOpenDraftDialog: recipeDraftGen.openDialog,
            form: recipeEditor.form,
            setForm: recipeEditor.setForm,
            ingredientRows: recipeEditor.ingredientRows,
            ingredients: props.ingredients,
            sceneTagDraft: recipeEditor.sceneTagDraft,
            setSceneTagDraft: recipeEditor.setSceneTagDraft,
            sceneSelectOptions: recipeEditorSceneSelectOptions,
            editorSceneTags: recipeEditorSceneTags,
            visibleStepTips: recipeEditor.visibleStepTips,
            editorCoverUrl: recipeEditorCoverUrl,
            editorCoverAsset: recipeEditorCoverAsset,
            editorIngredientCount: recipeEditorIngredientCount,
            editorStepCount: recipeEditorStepCount,
            editorCompletionItems: recipeEditorCompletionItems,
            editorCompletionPercent: recipeEditorCompletionPercent,
            recipeDraftError: recipeEditor.recipeDraftError,
            recipeImageState: recipeEditorImageComposer.state,
            submitDisabled: recipeEditorSubmitDisabled,
            isCreatingRecipe: props.isCreatingRecipe,
            isUpdatingRecipe: props.isUpdatingRecipe,
            onSubmit: submitFoodRecipeEditor,
            onBack: closeFoodRecipeEditorIfAllowed,
            updateIngredientRow: recipeEditor.updateIngredientRow,
            selectIngredientRow: recipeEditor.selectIngredientRow,
            updateIngredientNote: recipeEditor.updateIngredientNote,
            updateIngredientRequirement: recipeEditor.updateIngredientRequirement,
            addIngredientRow: recipeEditor.addIngredientRow,
            removeIngredientRow: recipeEditor.removeIngredientRow,
            updateStepDraft: recipeEditor.updateStepDraft,
            getStepKeyPointValues: recipeEditor.getStepKeyPointValues,
            getStepKeyPointRowCount: recipeEditor.getStepKeyPointRowCount,
            addStepTip: recipeEditor.addStepTip,
            addStepKeyPoint: recipeEditor.addStepKeyPoint,
            updateStepKeyPoint: recipeEditor.updateStepKeyPoint,
            removeStepKeyPoint: recipeEditor.removeStepKeyPoint,
            commitSceneTagDraft: recipeEditor.commitSceneTagDraft,
            handleRecipeImageUpload: (files) => recipeEditorImageComposer.upload(files),
            handleRecipeImageGenerate: (mode) => recipeEditorImageComposer.generate(mode),
            resetRecipeImageInput: recipeEditorImageComposer.reset,
          },
        } : null}
        recipeDraftDialog={
          isFoodRecipeEditorOpen && recipeDraftGen.isOpen
            ? { ...recipeDraftGen.dialogProps, rootClassName: 'food-workspace-overlay-root' }
            : null
        }
      />

      <ConfirmDialog
        open={confirmDiscardEditor}
        title="放弃未保存的修改？"
        description="关闭后当前编辑的食物信息不会保存。"
        confirmLabel="放弃修改"
        cancelLabel="继续编辑"
        tone="danger"
        rootClassName="food-workspace-overlay-root"
        onCancel={() => setConfirmDiscardEditor(false)}
        onClose={() => setConfirmDiscardEditor(false)}
        onConfirm={() => {
          setConfirmDiscardEditor(false);
          setView('list');
        }}
      />

      {/* FoodWorkspaceOperationalOverlays owns <FoodWorkspaceMealOverlays, <FoodWorkspacePlanOverlays and <FoodWorkspaceDialogController. */}
      <FoodWorkspaceOperationalOverlays
        mealOverlays={{
          resultBar: {
            result: props.recordResult ?? null,
            isReverting: props.isRevertingRecord,
            isRating: props.isRatingRecord,
            revertError: props.recordRevertError,
            rateError: props.recordRateError,
            onRevert: props.onRevertRecord,
            onView: props.onViewRecord,
            onRate: props.onRateRecord,
            onDismiss: props.onDismissRecord,
          },
          quickRecord: {
            record: compactRecord.record,
            recipes: props.recipes,
            dateOptions: quickMealDateOptions,
            isRecording: props.isQuickAdding,
            onClose: compactRecord.close,
            onDateChange: compactRecord.changeDate,
            onMealTypeChange: compactRecord.changeMealType,
            onTargetChange: compactRecord.changeTarget,
            onSubmit: () => void compactRecord.submit(),
          },
          quickMeal: quickMealDialog ? {
            dialog: quickMealDialog,
            dateOptions: quickMealDateOptions,
            todayDate,
            isQuickAdding: props.isQuickAdding,
            isUpdatingPlan: props.isUpdatingPlan,
            recipes: props.recipes,
            onChange: updateQuickMealDialog,
            onClose: () => setQuickMealDialog(null),
            onSubmit: submitCookConfirmDialog,
          } : null,
        }}
        detail={{
          food: detailFood,
          recipes: props.recipes,
          mealLogs: props.mealLogs,
          recipeCards,
          todayDate,
          isQuickAdding: props.isQuickAdding,
          isArchiving: Boolean(props.isArchivingFood || props.isArchivingRecipe),
          isRevertingCookLog: props.isRevertingCookLog,
          onRevertCookLog: props.revertRecipeCookLog,
          onClose: closeDetail,
          onEdit: handleOpenEdit,
          onArchive: (() => {
            if (!detailFood) return undefined;
            if (detailFood.recipe_id) {
              const linkedRecipe = props.recipes.find((item) => item.id === detailFood.recipe_id);
              if (!linkedRecipe || !props.archiveRecipe) return undefined;
              return async () => {
                await props.archiveRecipe?.(linkedRecipe.id, linkedRecipe.row_version);
                closeDetail();
                showNotice({ tone: 'success', title: '已归档', message: `「${detailFood.name}」与关联菜谱已归档。` });
              };
            }
            if (!props.archiveFood) return undefined;
            return async (food) => {
              await props.archiveFood?.(food.id, food.row_version);
              closeDetail();
              showNotice({ tone: 'success', title: '已归档', message: `「${food.name}」已归档。` });
            };
          })(),
          onRestore: (() => {
            if (!detailFood) return undefined;
            if (detailFood.recipe_id) {
              const linkedRecipe = props.recipes.find((item) => item.id === detailFood.recipe_id);
              if (!linkedRecipe || !props.restoreRecipe) return undefined;
              return async () => {
                await props.restoreRecipe?.(linkedRecipe.id, linkedRecipe.row_version);
                showNotice({ tone: 'success', title: '已恢复', message: `「${detailFood.name}」与关联菜谱已恢复。` });
              };
            }
            if (!props.restoreFood) return undefined;
            return async (food) => {
              await props.restoreFood?.(food.id, food.row_version);
              showNotice({ tone: 'success', title: '已恢复', message: `「${food.name}」已恢复到食物库。` });
            };
          })(),
          onEditRecipe: handleOpenRecipeEditorDirectly,
          onOpenPlanDialog: (food) => openPlanDialog(food),
          onStartCook: () => {
            if (detailFood) openQuickMealDialog(detailFood, getDefaultMealType(detailFood), 'cook');
          },
          onQuickAdd: (food, mealType) => openQuickMealDialog(food, mealType, 'eat'),
          resolveAssetUrl: resolveFoodAssetUrl,
        }}
        planOverlays={{
          planDialog: {
            isOpen: isPlanDialogOpen,
            selectedPlanFood,
            foods: props.foods,
            recipes: props.recipes,
            planFoodSearch,
            planForm,
            todayDate,
            isUpdatingPlan: props.isUpdatingPlan,
            onClose: closePlanDialog,
            onSubmit: submitPlanItem,
            onClearPlanFoodSelection: clearPlanFoodSelection,
            onPlanFoodSearchChange: setPlanFoodSearch,
            onSelectPlanFood: (food) => {
              setPlanForm((current) => ({ ...current, foodId: food.id, mealType: getDefaultMealType(food) }));
              setPlanFoodSearch(food.name);
            },
            onPlanDateChange: (value) => setPlanForm((current) => ({ ...current, planDate: value })),
            onMealTypeChange: (value) => setPlanForm((current) => ({ ...current, mealType: value })),
            onPlanNoteChange: (value) => setPlanForm((current) => ({ ...current, note: value })),
            resolveFoodAssetUrl,
            getFoodCover,
            getFoodCoverAsset,
            getDefaultMealType,
            getPlanDateParts: getFoodPlanDateParts,
            normalizeFoodType,
          },
          planDetail: activePlanDetailItem ? {
            item: activePlanDetailItem,
            food: activePlanDetailFood,
            recipes: props.recipes,
            form: planDetailForm,
            isEditing: isPlanDetailEditing,
            isUpdatingPlan: props.isUpdatingPlan,
            isCompleting: Boolean(props.isCompletingPlan || props.isQuickAdding),
            onClose: closePlanDetail,
            onChangeForm: setPlanDetailForm,
            onEditingChange: setIsPlanDetailEditing,
            onResetEdit: resetPlanDetailForm,
            onReloadLatest: reloadPlanDetailForm,
            onSubmit: submitPlanDetail,
            completePlanItem: (target) => void completePlanItem(activePlanDetailItem, target),
            onOpenMealRecord: () => {
              const mealLogId = activePlanDetailItem?.meal_log_id;
              closePlanDetail();
              if (mealLogId && props.navigate) {
                props.navigate({ workspace: 'eat', view: 'history', mealLogId });
              } else {
                props.onOpenLogs();
              }
            },
            deletePlanItem: () => void deletePlanDetail(activePlanDetailItem),
            resolveAssetUrl: resolveFoodAssetUrl,
          } : null,
        }}
        enrichment={{
          open: Boolean(planMealEnrichment),
          meal: planMealEnrichment?.meal ?? null,
          members: props.members,
          isUpdating: Boolean(props.isUpdatingMeal),
          updateMealLog: props.updateMealLog,
          onClose: () => setPlanMealEnrichment(null),
          overlayRootClassName: 'food-workspace-overlay-root',
          formId: 'food-plan-meal-enrichment-form',
        }}
        scenes={{
          isSceneManagerOpen,
          sceneFormMode,
          sceneCards,
          sceneDraft,
          sceneImageState,
          isUpdatingScene: props.isUpdatingScene,
          onCloseManager: () => setIsSceneManagerOpen(false),
          onOpenCreateScene: () => openCreateScene(),
          onOpenEditScene: openEditScene,
          onDeleteScene: (id: string) => void deleteScene(id),
          onCloseSceneForm: closeSceneForm,
          onSubmitScene: submitScene,
          onGenerateSceneImage: () => void generateFoodSceneImage(),
          onSceneDraftChange: setSceneDraft,
          resolveFoodAssetUrl,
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
    </div>
  );
}
