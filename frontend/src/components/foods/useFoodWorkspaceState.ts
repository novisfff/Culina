import { useEffect, useMemo, useState, type FormEvent } from 'react';
import type { Food, FoodPayload, FoodScene, FoodType, MealType, Recipe, UpdateFoodPayload } from '../../api/types/food';
import { getMediaIds, getPendingImageJobId } from '../../lib/aiImages';
import { splitTags } from '../../lib/ui';
import type { FoodGovernanceIssue, FoodWorkspaceLens } from './FoodWorkspaceOptions';
import { buildFoodPayloadFromForm, foodToForm, makeBlankFoodForm, type FoodFormState } from './FoodWorkspaceModel';

type UseFoodWorkspaceStateArgs = {
  foods: Food[];
  foodScenes: FoodScene[];
  recipes: Recipe[];
  navigationRequest?: {
    foodId: string;
    requestId: number;
    target?: 'detail' | 'edit' | 'quickMeal';
    quickMealAction?: 'eat' | 'cook';
  } | null;
  createFood: (payload: FoodPayload) => Promise<Food>;
  updateFood: (foodId: string, payload: UpdateFoodPayload) => Promise<Food>;
  createFoodScene: (payload: {
    name: string;
    description: string;
    image_prompt: string;
    image_asset_id?: string;
    pending_image_job_id?: string | null;
    hidden: boolean;
    custom: boolean;
    sort_order: number;
  }) => Promise<FoodScene>;
};

export function useFoodWorkspaceState(args: UseFoodWorkspaceStateArgs) {
  const [view, setView] = useState<'list' | 'create' | 'edit'>('list');
  const [editingFood, setEditingFood] = useState<Food | null>(null);
  const [detailFoodId, setDetailFoodId] = useState<string | null>(null);
  const [form, setForm] = useState<FoodFormState>(() => makeBlankFoodForm());
  const [editorInitialSnapshot, setEditorInitialSnapshot] = useState(() => JSON.stringify(makeBlankFoodForm()));
  const [search, setSearch] = useState('');
  const [lensFilter, setLensFilter] = useState<FoodWorkspaceLens>('all');
  const [governanceIssueFilter, setGovernanceIssueFilter] = useState<'all' | FoodGovernanceIssue>('all');
  const [typeFilter, setTypeFilter] = useState<'all' | FoodType>('all');
  const [mealFilter, setMealFilter] = useState<'all' | MealType>('all');
  const [sceneFilter, setSceneFilter] = useState('all');
  const [isSceneTagPickerOpen, setIsSceneTagPickerOpen] = useState(false);
  const [newSceneTagName, setNewSceneTagName] = useState('');
  const [feedback, setFeedback] = useState('');

  const editorSceneTags = useMemo(() => splitTags(form.sceneTags), [form.sceneTags]);

  useEffect(() => {
    if (!args.navigationRequest) return;
    if (args.navigationRequest?.target === 'edit' || args.navigationRequest?.target === 'quickMeal') return;
    setEditingFood(null);
    setDetailFoodId(args.navigationRequest.foodId);
    setView('list');
  }, [args.navigationRequest?.requestId]);

  function resetEditorState() {
    setFeedback('');
    setIsSceneTagPickerOpen(false);
    setNewSceneTagName('');
  }

  function openCreate(type: FoodType = 'takeout') {
    const nextForm = makeBlankFoodForm(type);
    setEditingFood(null);
    setForm(nextForm);
    setEditorInitialSnapshot(JSON.stringify(nextForm));
    resetEditorState();
    setView('create');
  }

  function openEdit(food: Food) {
    const nextForm = foodToForm(food);
    setDetailFoodId(null);
    setEditingFood(food);
    setForm(nextForm);
    setEditorInitialSnapshot(JSON.stringify(nextForm));
    resetEditorState();
    setView('edit');
  }

  function openDetail(food: Food) {
    setDetailFoodId(food.id);
  }

  function closeDetail() {
    setDetailFoodId(null);
  }

  async function submitFood(event: FormEvent<HTMLFormElement>, canSubmit: boolean, payloadOverride?: FoodPayload) {
    event.preventDefault();
    if (!canSubmit) return;
    const payload = payloadOverride ?? buildFoodPayloadFromForm(form, args.recipes, getMediaIds(form.images), getPendingImageJobId(form.images));
    if (editingFood) {
      await args.updateFood(editingFood.id, {
        ...payload,
        expected_row_version: editingFood.row_version,
      });
    } else {
      await args.createFood(payload);
    }
    setView('list');
    setEditingFood(null);
    const blankForm = makeBlankFoodForm();
    setForm(blankForm);
    setEditorInitialSnapshot(JSON.stringify(blankForm));
    resetEditorState();
  }

  function toggleMealType(mealType: MealType, checked: boolean) {
    setForm((current) => ({
      ...current,
      suitableMealTypes: checked
        ? Array.from(new Set([...current.suitableMealTypes, mealType]))
        : current.suitableMealTypes.filter((item) => item !== mealType),
    }));
  }

  function removeSceneTag(tag: string) {
    setForm((current) => ({
      ...current,
      sceneTags: splitTags(current.sceneTags)
        .filter((item) => item !== tag)
        .join('、'),
    }));
  }

  function addSceneTag(tag: string) {
    const nextTag = tag.trim();
    if (!nextTag) return;
    setForm((current) => {
      const tags = splitTags(current.sceneTags);
      if (tags.includes(nextTag)) return current;
      return { ...current, sceneTags: [...tags, nextTag].join('、') };
    });
    setIsSceneTagPickerOpen(false);
    setNewSceneTagName('');
  }

  async function createAndAddSceneTag() {
    const name = newSceneTagName.trim();
    if (!name) return;
    const existing = args.foodScenes.find((scene) => scene.name === name) || args.foods.some((food) => (food.scene_tags ?? []).includes(name));
    if (existing) {
      addSceneTag(name);
      return;
    }
    await args.createFoodScene({
      name,
      description: '',
      image_prompt: '',
      hidden: false,
      custom: true,
      sort_order: 0,
    });
    addSceneTag(name);
  }

  function clearFoodFilters() {
    setSearch('');
    setTypeFilter('all');
    setMealFilter('all');
    setLensFilter('all');
    setSceneFilter('all');
    setGovernanceIssueFilter('all');
  }

  function openGovernanceIssue(issue: 'all' | FoodGovernanceIssue) {
    setLensFilter('needsInfo');
    setGovernanceIssueFilter(issue);
  }

  const isEditorDirty = view !== 'list' && JSON.stringify(form) !== editorInitialSnapshot;

  return {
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
  };
}
