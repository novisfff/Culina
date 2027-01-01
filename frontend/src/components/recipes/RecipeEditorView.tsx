import { useEffect, useMemo, useRef, useState, type Dispatch, type FormEvent, type SetStateAction } from 'react';
import type { Difficulty, Ingredient, MediaAsset } from '../../api/types/recipe';
import { resolveAssetUrl } from '../../lib/assets';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { useIngredientResourceSearch } from '../../hooks/useIngredientResourceSearch';
import {
  ActionButton,
  DropdownSelect,
  FormActions,
  ImageComposer,
  QuantityUnitField,
  SearchableResourceSelect,
  StateBlock,
  WorkspaceSubpageShell,
} from '../ui-kit';
import { EntityDeletionDangerZone } from '../../features/deletion/EntityDeletionDangerZone';
import {
  MAX_STEP_INGREDIENTS,
  MAX_STEP_KEY_POINTS,
  RECIPE_STEP_ICON_OPTIONS,
  SHOPPING_UNIT_OPTIONS,
} from './RecipeWorkspaceOptions';
import { RecipeUiIcon } from './RecipeWorkspaceCards';
import {
  createEmptyRecipeStepDraft,
  getRecipeShoppingRequirement,
  getRecipeStepIconName,
  isPresenceOnlyRecipeIngredient,
  newDraftId,
  stripRecipeIngredientRequirementNote,
  type RecipeDraftIngredient,
  type RecipeFormState,
  type RecipeShoppingRequirement,
  type RecipeStepDraft,
  type RecipeStepIngredientDraft,
} from './RecipeWorkspaceModel';
import { normalizeStepIngredientKey } from './cookStepIngredients';
import { RecipeStepImageGallery } from './RecipeStepImageGallery';
import { RecipeStepImageUploader } from './RecipeStepImageUploader';
import { RecipeStepRichContent } from './RecipeStepRichContent';
import { canAutoSplitStepText, convertStepTextToLightMarkdown } from './recipeStepContentModel';
import { DIFFICULTY_LABELS } from './workspaceModel';

type RecipeEditorCompletionItem = {
  label: string;
  done: boolean;
};

type RecipeEditorTab = 'basic' | 'ingredients' | 'steps';
type StepOptionalKey = 'ingredients' | 'images' | 'tip' | 'keyPoints';

const SERVING_OPTIONS = [1, 2, 3, 4, 5, 6, 8].map((serving) => ({
  value: String(serving),
  label: `${serving} 人份`,
}));

const DIFFICULTY_OPTIONS: Array<{ value: Difficulty; label: string }> = [
  { value: 'easy', label: DIFFICULTY_LABELS.easy },
  { value: 'medium', label: DIFFICULTY_LABELS.medium },
  { value: 'hard', label: DIFFICULTY_LABELS.hard },
];

type RecipeImageState = {
  isGenerating: boolean;
  errorMessage: string | null;
};

export function buildRecipeEditorModalChrome(
  view: Pick<
    RecipeEditorViewProps,
    | 'form'
    | 'editorCoverUrl'
    | 'editorIngredientCount'
    | 'editorStepCount'
    | 'showAiDraftAction'
    | 'isRecipeDraftBusy'
    | 'recipeDraftButtonLabel'
    | 'submitDisabled'
    | 'isCreatingRecipe'
    | 'isUpdatingRecipe'
    | 'submitLabel'
    | 'entityLabel'
    | 'onOpenDraftDialog'
  >,
  opts: {
    titleId: string;
    formId: string;
    title: string;
    fallbackTitle?: string | null;
    isSaving?: boolean;
    isUploadingStepImages?: boolean;
    onCancel: () => void;
  },
) {
  const { form } = view;
  const dishName = form.title.trim() || opts.fallbackTitle?.trim() || '未命名菜谱';
  const metaParts = [
    dishName,
    `${form.servings || '2'} 人份`,
    form.prepMinutes.trim() ? `${form.prepMinutes.trim()} 分钟` : null,
    form.difficulty ? DIFFICULTY_LABELS[form.difficulty] : null,
  ].filter(Boolean);
  const isSaving = Boolean(view.isCreatingRecipe || view.isUpdatingRecipe || opts.isSaving);
  const isUploading = Boolean(opts.isUploadingStepImages);
  const missingHint = !form.title.trim()
    ? '请先填写菜谱名称'
    : view.editorStepCount === 0
      ? '补充至少 1 个步骤即可保存'
      : null;

  return {
    headerContent: (
      <div className="recipe-editor-modal-head">
        <div className="recipe-editor-modal-head-left">
          <div className="recipe-editor-modal-thumb" aria-hidden="true">
            <MediaWithPlaceholder src={view.editorCoverUrl ?? undefined} alt={dishName} showLabel={false} />
          </div>
          <div className="recipe-editor-modal-titleblock">
            <div className="recipe-editor-modal-title-row">
              <span className="eyebrow">家常菜谱</span>
              <h3 id={opts.titleId}>{opts.title}</h3>
            </div>
            <p className="recipe-editor-modal-meta">{metaParts.join(' · ')}</p>
          </div>
        </div>
        {view.showAiDraftAction !== false ? (
          <button
            type="button"
            className="recipe-editor-ai-trigger"
            disabled={Boolean(view.isRecipeDraftBusy || isSaving)}
            onClick={view.onOpenDraftDialog}
          >
            <RecipeUiIcon name="sparkle" />
            <span>{view.recipeDraftButtonLabel || 'AI 补充菜谱'}</span>
          </button>
        ) : null}
      </div>
    ),
    footerInfo: (
      <div className="recipe-editor-footer-status">
        <span
          className={`recipe-editor-status-dot ${isUploading || missingHint ? 'is-pending' : 'is-ready'}`}
          aria-hidden="true"
        />
        <span>
          {isUploading
            ? '步骤图上传中，完成后即可保存'
            : missingHint ?? `已填 ${view.editorIngredientCount} 项用料 · ${view.editorStepCount} 个步骤 · 随时可保存`}
        </span>
      </div>
    ),
    footerActions: (
      <FormActions
        className="recipe-editor-footer-actions"
        primaryLabel={isUploading ? '步骤图上传中…' : (view.submitLabel ?? `保存${view.entityLabel ?? '菜谱'}`)}
        primaryType="submit"
        primaryForm={opts.formId}
        primaryDisabled={Boolean(view.submitDisabled || isUploading)}
        isSubmitting={isSaving}
        submittingLabel="保存中…"
        secondaryLabel="取消"
        onSecondary={opts.onCancel}
      />
    ),
  };
}

type RecipeEditorViewProps = {
  formId?: string;
  embeddedInModal?: boolean;
  onStepUploadingChange?: (uploading: boolean) => void;
  isEditing: boolean;
  isRecipeAiApplied: boolean;
  selectedRecipeId: string | null;
  form: RecipeFormState;
  setForm: Dispatch<SetStateAction<RecipeFormState>>;
  ingredientRows: RecipeDraftIngredient[];
  ingredients: Ingredient[];
  sceneTagDraft: string;
  setSceneTagDraft: Dispatch<SetStateAction<string>>;
  sceneSelectOptions: string[];
  editorSceneTags: string[];
  visibleStepTips: Record<string, boolean>;
  editorCoverUrl: string | null | undefined;
  editorCoverAsset: MediaAsset | undefined;
  editorIngredientCount: number;
  editorStepCount: number;
  editorCompletionItems: RecipeEditorCompletionItem[];
  editorCompletionPercent: number;
  recipeDraftError: string | null;
  isRecipeDraftBusy: boolean;
  recipeImageState: RecipeImageState;
  recipeDraftButtonLabel: string;
  submitDisabled: boolean;
  isCreatingRecipe?: boolean;
  isUpdatingRecipe?: boolean;
  isDeletingRecipe?: boolean;
  showAiDraftAction?: boolean;
  showDeleteAction?: boolean;
  compactHeader?: boolean;
  entityLabel?: string;
  submitLabel?: string;
  previewLabel?: string;
  deleteLabel?: string;
  summaryCreateHint?: string;
  backLabel?: string;
  onBack: () => void;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
  onDelete: () => Promise<void> | void;
  onOpenDraftDialog: () => void;
  updateIngredientRow: (id: string, key: 'ingredient_id' | 'quantity' | 'unit' | 'note', value: string) => void;
  selectIngredientRow: (id: string, ingredient: Ingredient | null) => void;
  updateIngredientNote: (id: string, value: string) => void;
  updateIngredientRequirement: (id: string, requirement: RecipeShoppingRequirement) => void;
  addIngredientRow: () => void;
  removeIngredientRow: (id: string) => void;
  updateStepDraft: (stepId: string, patch: Partial<RecipeStepDraft>) => void;
  getStepKeyPointValues: (step: RecipeStepDraft) => string[];
  getStepKeyPointRowCount: (step: RecipeStepDraft) => number;
  addStepTip: (stepId: string) => void;
  addStepKeyPoint: (step: RecipeStepDraft) => void;
  updateStepKeyPoint: (step: RecipeStepDraft, index: number, value: string) => void;
  removeStepKeyPoint: (step: RecipeStepDraft, index: number) => void;
  commitSceneTagDraft: () => void;
  handleRecipeImageUpload: (files: FileList | null) => Promise<void>;
  handleRecipeImageGenerate: (mode: 'reference' | 'text') => Promise<void>;
  resetRecipeImageInput: () => void;
};

type RecipeIngredientPickerProps = {
  row: RecipeDraftIngredient;
  rowIndex: number;
  ingredients: Ingredient[];
  onSelect: (ingredient: Ingredient | null) => void;
};

function RecipeIngredientPicker({ row, rowIndex, ingredients, onSelect }: RecipeIngredientPickerProps) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState('');
  const rootRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const selectedIngredient = ingredients.find((ingredient) => ingredient.id === row.ingredient_id) ?? null;
  const selectedLabel = selectedIngredient?.name ?? row.ingredient_name.trim();
  const ingredientSearch = useIngredientResourceSearch(search, {
    enabled: open,
    fallbackIngredients: ingredients,
  });
  const options = useMemo(() => {
    const seen = new Set<string>();
    return [
      selectedIngredient,
      ...ingredientSearch.ingredients,
    ]
      .filter((ingredient): ingredient is Ingredient => Boolean(ingredient))
      .filter((ingredient) => {
        if (seen.has(ingredient.id)) return false;
        seen.add(ingredient.id);
        return true;
      });
  }, [ingredientSearch.ingredients, selectedIngredient]);

  useEffect(() => {
    if (!open) return;
    const handlePointerDown = (event: MouseEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', handlePointerDown);
    return () => document.removeEventListener('mousedown', handlePointerDown);
  }, [open]);

  useEffect(() => {
    if (open) {
      window.setTimeout(() => inputRef.current?.focus(), 0);
    }
  }, [open]);

  function openPicker() {
    if (!open) setSearch(selectedLabel || '');
    setOpen(true);
  }

  function selectOption(ingredient: Ingredient | null) {
    onSelect(ingredient);
    setSearch(ingredient?.name ?? '');
    setOpen(false);
  }

  return (
    <div className="recipe-ingredient-picker" ref={rootRef}>
      <SearchableResourceSelect
        className={open ? 'recipe-ingredient-picker-select is-open' : 'recipe-ingredient-picker-select'}
        ariaLabel="选择已有食材"
        placeholder={`选择食材 ${rowIndex + 1}`}
        value={row.ingredient_id ?? ''}
        query={open ? search : selectedLabel}
        presentation="popover"
        listOpen={open}
        loading={ingredientSearch.isSearching}
        loadingMore={ingredientSearch.isFetchingNextPage}
        hasMore={ingredientSearch.hasMore}
        emptyText={ingredientSearch.isSearching ? '正在搜索…' : '没有找到匹配食材'}
        loadMoreText="加载更多食材"
        loadingMoreText="正在加载更多食材…"
        searchInputRef={inputRef}
        options={options.map((ingredient) => ({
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
        onSearchFocus={openPicker}
        onSearchClear={() => selectOption(null)}
        onSearchCompositionStart={ingredientSearch.onCompositionStart}
        onSearchCompositionEnd={ingredientSearch.onCompositionEnd}
        onSearchKeyDown={(event) => {
          if (event.key === 'Escape') {
            setOpen(false);
          }
          if (event.key === 'Enter' && options[0]) {
            event.preventDefault();
            selectOption(options[0]);
          }
        }}
        onQueryChange={(nextSearch) => {
          setSearch(nextSearch);
          setOpen(true);
        }}
        onLoadMore={() => {
          if (ingredientSearch.hasMore && !ingredientSearch.isFetchingNextPage) {
            void ingredientSearch.fetchNextPage();
          }
        }}
        onChange={(ingredientId) => {
          const ingredient = options.find((item) => item.id === ingredientId);
          if (ingredient) selectOption(ingredient);
        }}
      />
    </div>
  );
}

export function RecipeEditorView({
  formId = 'recipe-editor-form',
  embeddedInModal = false,
  onStepUploadingChange,
  isEditing,
  isRecipeAiApplied,
  selectedRecipeId,
  form,
  setForm,
  ingredientRows,
  ingredients,
  visibleStepTips,
  editorIngredientCount,
  editorCompletionPercent,
  recipeDraftError,
  isRecipeDraftBusy,
  recipeImageState,
  recipeDraftButtonLabel,
  submitDisabled,
  isCreatingRecipe,
  isUpdatingRecipe,
  isDeletingRecipe,
  showAiDraftAction = true,
  showDeleteAction = true,
  compactHeader = false,
  entityLabel = '菜谱',
  submitLabel,
  previewLabel,
  deleteLabel,
  backLabel,
  onBack,
  onSubmit,
  onDelete,
  onOpenDraftDialog,
  updateIngredientRow,
  selectIngredientRow,
  updateIngredientNote,
  updateIngredientRequirement,
  addIngredientRow,
  removeIngredientRow,
  updateStepDraft,
  getStepKeyPointValues,
  getStepKeyPointRowCount,
  addStepTip,
  addStepKeyPoint,
  updateStepKeyPoint,
  removeStepKeyPoint,
  handleRecipeImageUpload,
  handleRecipeImageGenerate,
  resetRecipeImageInput,
}: RecipeEditorViewProps) {
  const [activeTab, setActiveTab] = useState<RecipeEditorTab>('basic');
  const [expandedStepIds, setExpandedStepIds] = useState<Record<string, boolean>>({});
  const [openOptionalPanels, setOpenOptionalPanels] = useState<
    Record<string, Partial<Record<StepOptionalKey, boolean>>>
  >({});
  const [previewStepIds, setPreviewStepIds] = useState<Record<string, boolean>>({});
  const [uploadingStepIds, setUploadingStepIds] = useState<Record<string, boolean>>({});
  const mainColumnRef = useRef<HTMLDivElement | null>(null);
  const stepTextareaRefs = useRef<Record<string, HTMLTextAreaElement | null>>({});

  function selectTab(nextTab: RecipeEditorTab) {
    setActiveTab(nextTab);
    mainColumnRef.current?.scrollTo({ top: 0 });
  }
  const isUploadingAnyStepImage = Object.values(uploadingStepIds).some(Boolean);
  const effectiveSubmitDisabled = submitDisabled || isUploadingAnyStepImage;

  useEffect(() => {
    onStepUploadingChange?.(isUploadingAnyStepImage);
  }, [isUploadingAnyStepImage, onStepUploadingChange]);

  const requiredIngredientCount = useMemo(
    () => ingredientRows.filter((row) => getRecipeShoppingRequirement(row) === 'required').length,
    [ingredientRows],
  );

  const totalStepMinutes = useMemo(
    () => form.steps.reduce((sum, step) => sum + (Number(step.estimatedMinutes) > 0 ? Number(step.estimatedMinutes) : 0), 0),
    [form.steps],
  );

  const isBasicDone = Boolean(form.title.trim() && Number(form.servings) > 0);

  function isStepExpanded(stepId: string, index: number) {
    if (stepId in expandedStepIds) {
      return Boolean(expandedStepIds[stepId]);
    }
    return index === 0;
  }

  function toggleStepExpanded(stepId: string, index: number) {
    setExpandedStepIds((current) => ({
      ...current,
      [stepId]: !isStepExpanded(stepId, index),
    }));
  }

  function handleAddStep() {
    const nextStep = createEmptyRecipeStepDraft();
    setForm({ ...form, steps: [...form.steps, nextStep] });
    setExpandedStepIds((current) => ({ ...current, [nextStep.id]: true }));
  }

  function isOptionalPanelOpen(step: RecipeStepDraft, key: StepOptionalKey, keyPointCount: number): boolean {
    const explicit = openOptionalPanels[step.id]?.[key];
    if (typeof explicit === 'boolean') return explicit;
    if (key === 'ingredients') return (step.stepIngredients?.length ?? 0) > 0;
    if (key === 'images') return (step.stepImages?.length ?? 0) > 0;
    if (key === 'tip') return Boolean(step.tip.trim()) || Boolean(visibleStepTips[step.id]);
    return keyPointCount > 0;
  }

  function toggleOptionalPanel(step: RecipeStepDraft, key: StepOptionalKey, keyPointCount: number) {
    const currentlyOpen = isOptionalPanelOpen(step, key, keyPointCount);
    if (!currentlyOpen && key === 'tip' && !step.tip.trim() && !visibleStepTips[step.id]) {
      addStepTip(step.id);
    }
    if (!currentlyOpen && key === 'keyPoints' && keyPointCount === 0) {
      addStepKeyPoint(step);
    }
    setOpenOptionalPanels((current) => ({
      ...current,
      [step.id]: {
        ...(current[step.id] ?? {}),
        [key]: !currentlyOpen,
      },
    }));
  }

  function applyStepFormatting(step: RecipeStepDraft, action: 'ordered' | 'bold' | 'note' | 'autosplit') {
    if (action === 'autosplit') {
      const converted = convertStepTextToLightMarkdown(step.text);
      if (converted !== step.text) updateStepDraft(step.id, { text: converted });
      return;
    }
    const el = stepTextareaRefs.current[step.id];
    const value = step.text;
    const start = el ? el.selectionStart : value.length;
    const end = el ? el.selectionEnd : value.length;
    const selected = value.slice(start, end);
    const nl = start > 0 && value[start - 1] !== '\n' ? '\n' : '';
    const replacement =
      action === 'bold'
        ? `**${selected || '重点状态'}**`
        : action === 'note'
          ? `${nl}> ${selected || '补充火候或正常现象说明'}`
          : `${nl}${value.slice(0, start).split('\n').filter((line) => /^\s*\d+[.、)]\s+/.test(line)).length + 1}. ${selected}`;
    const nextCursor = start + replacement.length;
    updateStepDraft(step.id, { text: `${value.slice(0, start)}${replacement}${value.slice(end)}` });
    window.requestAnimationFrame(() => {
      const nextEl = stepTextareaRefs.current[step.id];
      nextEl?.focus();
      nextEl?.setSelectionRange(nextCursor, nextCursor);
    });
  }

  function handleStepUploadingChange(stepId: string, uploading: boolean) {
    setUploadingStepIds((current) => {
      if (Boolean(current[stepId]) === uploading) return current;
      const next = { ...current };
      if (uploading) next[stepId] = true;
      else delete next[stepId];
      return next;
    });
  }

  const availableStepIngredientOptions = useMemo(() => {
    const seen = new Set<string>();
    const result: Array<{ name: string; defaultUnit: string }> = [];
    for (const row of ingredientRows) {
      const linked = ingredients.find((entry) => entry.id === row.ingredient_id);
      const name = (linked?.name ?? row.ingredient_name).trim();
      const key = name ? normalizeStepIngredientKey(name) : '';
      if (!key || seen.has(key)) continue;
      seen.add(key);
      result.push({ name, defaultUnit: (row.unit || linked?.default_unit || '').trim() });
    }
    return result;
  }, [ingredientRows, ingredients]);

  const toggleStepIngredient = (step: RecipeStepDraft, option: { name: string; defaultUnit: string }) => {
    const current = step.stepIngredients ?? [];
    const key = normalizeStepIngredientKey(option.name);
    if (current.some((e) => normalizeStepIngredientKey(e.ingredient_name) === key)) {
      updateStepDraft(step.id, { stepIngredients: current.filter((e) => normalizeStepIngredientKey(e.ingredient_name) !== key) });
      return;
    }
    if (current.length >= MAX_STEP_INGREDIENTS) return;
    updateStepDraft(step.id, {
      stepIngredients: [...current, { id: newDraftId('step-ing'), ingredient_name: option.name, quantity: '', unit: option.defaultUnit.slice(0, 32), note: '' }],
    });
  };

  const updateStepIngredientEntry = (step: RecipeStepDraft, entryId: string, patch: Partial<RecipeStepIngredientDraft>) =>
    updateStepDraft(step.id, { stepIngredients: (step.stepIngredients ?? []).map((e) => (e.id === entryId ? { ...e, ...patch } : e)) });

  const removeStepIngredientEntry = (step: RecipeStepDraft, entryId: string) =>
    updateStepDraft(step.id, { stepIngredients: (step.stepIngredients ?? []).filter((e) => e.id !== entryId) });

  return (
    <WorkspaceSubpageShell className={embeddedInModal ? 'recipe-editor-subpage is-modal-embedded' : 'recipe-editor-subpage'}>
      {!compactHeader && (
        <>
          <div className="recipe-editor-topbar">
            <button className="workspace-back-link recipe-detail-back-link" type="button" onClick={() => onBack()}>
              <RecipeUiIcon name="chevronLeft" />
              {backLabel ?? (isEditing ? '返回详情' : `返回${entityLabel}`)}
            </button>
          </div>
          <div className="recipe-editor-title-block">
            <p className="eyebrow">{entityLabel}</p>
            <h2>{isEditing ? `编辑${entityLabel}` : `新增${entityLabel}`}</h2>
            <p>填写菜谱名称、用料、步骤和图片。</p>
          </div>
        </>
      )}

      <form
        id={formId}
        className={isRecipeAiApplied ? 'recipe-editor-workbench ai-applied' : 'recipe-editor-workbench'}
        onSubmit={onSubmit}
      >
        <div className="recipe-editor-tabbar">
          <div className="recipe-editor-tabs" role="tablist" aria-label={`${entityLabel}编辑分区`}>
            {([
              ['basic', '基础与封面', '基础', isBasicDone ? <span className="recipe-editor-tab-done" aria-hidden="true" /> : null],
              ['ingredients', '食材清单', '食材', <span className="recipe-editor-tab-count">{editorIngredientCount || ingredientRows.length}</span>],
              ['steps', '做法步骤', '步骤', <span className="recipe-editor-tab-count">{form.steps.length}</span>],
            ] as const).map(([key, desktopLabel, mobileLabel, indicator]) => (
              <button
                key={key}
                type="button"
                role="tab"
                aria-selected={activeTab === key}
                className={activeTab === key ? 'recipe-editor-tab is-active' : 'recipe-editor-tab'}
                onClick={() => selectTab(key)}
              >
                <span className="recipe-editor-tab-label-desktop">{desktopLabel}</span>
                <span className="recipe-editor-tab-label-mobile">{mobileLabel}</span>
                {indicator}
              </button>
            ))}
          </div>

          <div className="recipe-editor-tabbar-right">
            <div className="recipe-editor-tabbar-progress" aria-label={`填写完整度 ${editorCompletionPercent}%`}>
              <span>完整度 {editorCompletionPercent}%</span>
              <span className="recipe-editor-progress-mini" aria-hidden="true">
                <span style={{ width: `${Math.max(0, Math.min(100, editorCompletionPercent))}%` }} />
              </span>
            </div>
            {showAiDraftAction && !embeddedInModal ? (
              <button
                type="button"
                className="recipe-editor-ai-trigger"
                disabled={isRecipeDraftBusy}
                onClick={onOpenDraftDialog}
              >
                <RecipeUiIcon name="sparkle" />
                <span>{recipeDraftButtonLabel}</span>
              </button>
            ) : null}
            {showAiDraftAction ? (
              <button
                type="button"
                className="recipe-editor-mobile-ai-pill"
                disabled={isRecipeDraftBusy}
                onClick={onOpenDraftDialog}
              >
                <RecipeUiIcon name="sparkle" />
                <span>AI 补充</span>
              </button>
            ) : null}
          </div>
        </div>

        <div className="recipe-editor-main-column" ref={mainColumnRef}>
          {recipeDraftError ? (
            <div className="recipe-editor-error-banner" role="alert">
              <StateBlock status="error" title={`无法保存${entityLabel}`} description={recipeDraftError} />
            </div>
          ) : null}

          {/* TAB 1: Basic Info + Cover + Danger Zone */}
          <div className="recipe-editor-tabpanel" role="tabpanel" hidden={activeTab !== 'basic'}>
            <div className="recipe-editor-basic-split">
              <section className="recipe-editor-card">
                <div className="recipe-editor-card-head">
                  <h3>基础信息</h3>
                  <span className="recipe-editor-card-sub">菜谱名与做菜参数</span>
                </div>
                <div className="recipe-editor-basic-grid">
                  <label className="recipe-editor-basic-name">
                    <span>{entityLabel}名称</span>
                    <input
                      className="text-input"
                      value={form.title}
                      onChange={(event) => setForm({ ...form, title: event.target.value })}
                    />
                  </label>
                  <div className="recipe-editor-meta-row">
                    <label>
                      <span>份量</span>
                      <DropdownSelect
                        ariaLabel="选择份量"
                        placeholder="选择份量"
                        value={form.servings}
                        options={SERVING_OPTIONS}
                        onChange={(servings) => setForm({ ...form, servings })}
                      />
                    </label>
                    <label>
                      <span>时长</span>
                      <div className="recipe-editor-input-with-unit">
                        <input
                          type="number"
                          min="1"
                          aria-label="准备时长（分钟）"
                          value={form.prepMinutes}
                          onChange={(event) => setForm({ ...form, prepMinutes: event.target.value })}
                        />
                        <span>分钟</span>
                      </div>
                    </label>
                    <label>
                      <span>难度</span>
                      <DropdownSelect
                        ariaLabel="选择难度"
                        placeholder="选择难度"
                        value={form.difficulty}
                        options={DIFFICULTY_OPTIONS}
                        onChange={(difficulty) => setForm({ ...form, difficulty: difficulty as Difficulty })}
                      />
                    </label>
                  </div>
                  <label className="recipe-editor-tips-field">
                    <span>技巧 / 说明（选填）</span>
                    <textarea
                      className="text-input"
                      rows={3}
                      maxLength={200}
                      value={form.tips}
                      onChange={(event) => setForm({ ...form, tips: event.target.value })}
                    />
                    <small>{form.tips.length}/200</small>
                  </label>
                </div>
              </section>

              <section className="recipe-editor-card recipe-editor-cover-card">
                <div className="recipe-editor-card-head">
                  <h3>{entityLabel}封面</h3>
                  <span className="recipe-editor-card-sub">4:3 主图</span>
                </div>
                <ImageComposer
                  title={`${entityLabel}封面`}
                  value={form.images}
                  previewLabel={form.title || `${entityLabel}封面`}
                  onUpload={(files) => void handleRecipeImageUpload(files)}
                  onGenerate={(mode) => void handleRecipeImageGenerate(mode)}
                  onReset={resetRecipeImageInput}
                  isGenerating={recipeImageState.isGenerating}
                  errorMessage={recipeImageState.errorMessage}
                  variant="workspace-inline"
                  allowDirectReplace
                  replaceLabel="上传参考图"
                  uploadTitle="上传参考图"
                  uploadHint="上传后生成统一风格封面"
                  generatedTitle="封面主图"
                  generateLabel={recipeImageState.isGenerating ? '正在生成…' : undefined}
                  clearLabel="清空图片"
                />
              </section>
            </div>

            {showDeleteAction && isEditing && selectedRecipeId ? (
              <EntityDeletionDangerZone
                className="recipe-editor-danger-zone"
                title={`删除${entityLabel}`}
                description="会同步检查关联的家常食物与家庭历史记录。若存在历史记录，可改为归档隐藏并在「我的家庭 → 已归档条目」中随时恢复。"
                actionLabel={deleteLabel ?? `删除${entityLabel}`}
                disabled={Boolean(isCreatingRecipe || isUpdatingRecipe || isDeletingRecipe)}
                isLoading={Boolean(isDeletingRecipe)}
                onTrigger={() => void onDelete()}
              />
            ) : null}
          </div>

          {/* TAB 2: Ingredients */}
          <div className="recipe-editor-tabpanel" role="tabpanel" hidden={activeTab !== 'ingredients'}>
            <div className="recipe-editor-pane-toolbar">
              <span className="recipe-editor-pane-meta">
                共 <strong>{editorIngredientCount || ingredientRows.length} 项</strong>食材 · <strong>{requiredIngredientCount} 项</strong>必须（缺料时自动加入采购清单）
              </span>
              <ActionButton tone="secondary" size="compact" type="button" onClick={addIngredientRow}>
                <RecipeUiIcon name="plus" />
                添加食材
              </ActionButton>
            </div>

            <div className="recipe-editor-ingredient-table">
              {ingredientRows.map((item, index) => {
                const selectedIngredient = item.ingredient_id ? ingredients.find((ingredient) => ingredient.id === item.ingredient_id) : null;
                const usesPresenceOnlyQuantity = isPresenceOnlyRecipeIngredient(item, selectedIngredient ?? undefined);
                const isRequired = getRecipeShoppingRequirement(item) === 'required';
                return (
                  <div key={item.id} className="recipe-editor-ingredient-row">
                    <span className="recipe-editor-row-index" aria-hidden="true">{index + 1}</span>

                    <div className="recipe-editor-ingredient-main">
                      <div className="recipe-editor-ingredient-col-left">
                        <RecipeIngredientPicker
                          row={item}
                          rowIndex={index}
                          ingredients={ingredients}
                          onSelect={(ingredient) => selectIngredientRow(item.id, ingredient)}
                        />
                        <input
                          className="text-input recipe-editor-ingredient-note"
                          value={stripRecipeIngredientRequirementNote(item.note)}
                          placeholder="备注（选填）"
                          onChange={(event) => updateIngredientNote(item.id, event.target.value)}
                        />
                      </div>

                      <div className="recipe-editor-ingredient-col-right">
                        <QuantityUnitField
                          className={usesPresenceOnlyQuantity ? 'recipe-editor-ingredient-presence-field' : 'recipe-editor-ingredient-qty-group'}
                          quantity={item.quantity === undefined || item.quantity === null ? '' : String(item.quantity)}
                          unit={item.unit || '份'}
                          unitOptions={[item.unit || '份', ...SHOPPING_UNIT_OPTIONS]
                            .filter((unit, unitIndex, list) => unit && list.indexOf(unit) === unitIndex)
                            .map((unit) => ({ value: unit, label: unit }))}
                          quantityDisabled={usesPresenceOnlyQuantity}
                          quantityDisabledReason={usesPresenceOnlyQuantity ? '这个食材只记录是否有库存，用量写在步骤或备注里。' : undefined}
                          onQuantityChange={(quantity) => updateIngredientRow(item.id, 'quantity', quantity)}
                          onUnitChange={(unit) => updateIngredientRow(item.id, 'unit', unit)}
                        />

                        <label className="recipe-editor-ingredient-must-toggle">
                          <input
                            type="checkbox"
                            checked={isRequired}
                            onChange={(event) => updateIngredientRequirement(item.id, event.target.checked ? 'required' : 'optional')}
                          />
                          <span className="toggle-slider" />
                          <span className="toggle-label">{isRequired ? '必须' : '可选'}</span>
                        </label>
                      </div>
                    </div>

                    <button
                      className="recipe-editor-icon-button"
                      type="button"
                      onClick={() => removeIngredientRow(item.id)}
                      aria-label={`删除食材 ${index + 1}`}
                    >
                      <span className="recipe-editor-icon-cap" aria-hidden="true">
                        <RecipeUiIcon name="minus" />
                      </span>
                    </button>
                  </div>
                );
              })}
            </div>

            <button type="button" className="recipe-editor-add-dashed" onClick={addIngredientRow}>
              <RecipeUiIcon name="plus" />
              <span>添加一项食材</span>
            </button>
          </div>

          {/* TAB 3: Steps */}
          <div className="recipe-editor-tabpanel" role="tabpanel" hidden={activeTab !== 'steps'}>
            <div className="recipe-editor-pane-toolbar">
              <span className="recipe-editor-pane-meta">
                共 <strong>{form.steps.length} 步</strong>
                {totalStepMinutes > 0 ? <> · 预计总用时 <strong>{totalStepMinutes} 分钟</strong></> : null}
                {' · '}点击步骤标题可折叠/展开
              </span>
              <ActionButton tone="secondary" size="compact" type="button" onClick={handleAddStep}>
                <RecipeUiIcon name="plus" />
                添加步骤
              </ActionButton>
            </div>

            <div className="recipe-editor-step-list">
              {form.steps.map((step, index) => {
                const expanded = isStepExpanded(step.id, index);
                const stepIngredientCount = step.stepIngredients?.length ?? 0;
                const stepImageCount = step.stepImages?.length ?? 0;
                const keyPointValues = getStepKeyPointValues(step);
                const keyPointRowCount = getStepKeyPointRowCount(step);
                const keyPointRows = Array.from({ length: keyPointRowCount }, (_, rowIndex) => keyPointValues[rowIndex] ?? '');
                const ingredientsOpen = isOptionalPanelOpen(step, 'ingredients', keyPointValues.length);
                const imagesOpen = isOptionalPanelOpen(step, 'images', keyPointValues.length);
                const tipOpen = isOptionalPanelOpen(step, 'tip', keyPointValues.length);
                const keyPointsOpen = isOptionalPanelOpen(step, 'keyPoints', keyPointValues.length);
                const summaryParts = [
                  step.summary.trim() || (step.text.trim() ? step.text.trim().slice(0, 28) : '点击展开填写详细做法'),
                  stepIngredientCount > 0 ? `已关联 ${stepIngredientCount} 项用料` : null,
                  stepImageCount > 0 ? `${stepImageCount} 张图` : null,
                ].filter(Boolean);

                return (
                  <article
                    key={step.id}
                    className={expanded ? 'recipe-editor-step-card is-expanded' : 'recipe-editor-step-card'}
                  >
                    <div className="recipe-editor-step-card-head">
                      <button
                        type="button"
                        className="recipe-editor-step-toggle"
                        aria-expanded={expanded}
                        onClick={() => toggleStepExpanded(step.id, index)}
                      >
                        <span className="recipe-editor-step-index">{String(index + 1).padStart(2, '0')}</span>
                        <span className="recipe-editor-step-head-copy">
                          <strong>{step.title.trim() || `步骤 ${index + 1}`}</strong>
                          <span>{summaryParts.join(' · ')}</span>
                        </span>
                        {step.estimatedMinutes.trim() ? (
                          <span className="recipe-editor-step-time-pill">{step.estimatedMinutes.trim()} 分钟</span>
                        ) : null}
                        <span className="recipe-editor-step-chevron" aria-hidden="true">
                          <RecipeUiIcon name="chevronDown" />
                        </span>
                      </button>
                      <button
                        className="recipe-editor-icon-button"
                        type="button"
                        disabled={form.steps.length <= 1}
                        onClick={() =>
                          setForm({
                            ...form,
                            steps: form.steps.length > 1 ? form.steps.filter((item) => item.id !== step.id) : form.steps,
                          })
                        }
                        aria-label={`删除步骤 ${index + 1}`}
                      >
                        <span className="recipe-editor-icon-cap" aria-hidden="true">
                          <RecipeUiIcon name="minus" />
                        </span>
                      </button>
                    </div>

                    <div className="recipe-editor-step-card-body" hidden={!expanded}>
                      <div className="recipe-editor-step-fields">
                        <div className="recipe-editor-step-meta-row">
                          <label className="recipe-editor-step-field-icon">
                            <span>图标</span>
                            <span className="recipe-editor-icon-select">
                              <DropdownSelect
                                ariaLabel="选择步骤图标"
                                placeholder="图标"
                                value={step.icon}
                                leadingIcon={<RecipeUiIcon name={getRecipeStepIconName(step.icon)} />}
                                options={RECIPE_STEP_ICON_OPTIONS.map((option) => ({
                                  value: option.value,
                                  label: option.label,
                                  icon: <RecipeUiIcon name={getRecipeStepIconName(option.value)} />,
                                }))}
                                onChange={(icon) => updateStepDraft(step.id, { icon })}
                              />
                            </span>
                          </label>
                          <label className="recipe-editor-step-field-time">
                            <span>用时</span>
                            <div className="recipe-editor-input-with-unit">
                              <input
                                type="number"
                                min="0"
                                step="1"
                                aria-label="预计用时（分钟）"
                                value={step.estimatedMinutes}
                                onChange={(event) => updateStepDraft(step.id, { estimatedMinutes: event.target.value })}
                              />
                              <span>分钟</span>
                            </div>
                          </label>
                          <label className="recipe-editor-step-field-title">
                            <span>步骤名称</span>
                            <input
                              className="text-input"
                              value={step.title}
                              placeholder="例如：清蒸三文鱼"
                              onChange={(event) => updateStepDraft(step.id, { title: event.target.value })}
                            />
                          </label>
                          <label className="recipe-editor-step-field-summary">
                            <span>一句话说明</span>
                            <input
                              className="text-input"
                              value={step.summary}
                              placeholder="例如：蒸出嫩滑口感"
                              onChange={(event) => updateStepDraft(step.id, { summary: event.target.value })}
                            />
                          </label>
                        </div>

                        <div className="recipe-editor-rich-box">
                          <div className="recipe-editor-step-text-head">
                            <div className="recipe-editor-step-toolbar" role="toolbar" aria-label={`步骤 ${index + 1} 格式工具`}>
                              {!previewStepIds[step.id] ? (
                                <>
                                  {([
                                    ['ordered', '插入编号小步', '1. 分步'],
                                    ['bold', '标出火候或完成状态重点', <><strong>B</strong> 重点</>],
                                    ['note', '插入补充备注行', '> 提示'],
                                  ] as const).map(([action, titleText, label]) => (
                                    <button
                                      key={action}
                                      type="button"
                                      className="recipe-editor-step-tool-btn"
                                      onClick={() => applyStepFormatting(step, action)}
                                      title={titleText}
                                    >
                                      {label}
                                    </button>
                                  ))}
                                  {canAutoSplitStepText(step.text) ? (
                                    <button
                                      type="button"
                                      className="recipe-editor-step-tool-btn is-accent"
                                      onClick={() => applyStepFormatting(step, 'autosplit')}
                                      title="将连续长段落一键转为编号小步"
                                    >
                                      一键拆成小步
                                    </button>
                                  ) : null}
                                </>
                              ) : null}
                            </div>
                            <button
                              type="button"
                              className={`recipe-editor-step-tool-btn is-mode${previewStepIds[step.id] ? ' is-active' : ''}`}
                              aria-pressed={Boolean(previewStepIds[step.id])}
                              onClick={() =>
                                setPreviewStepIds((current) => ({
                                  ...current,
                                  [step.id]: !current[step.id],
                                }))
                              }
                            >
                              {previewStepIds[step.id] ? '返回编辑' : '预览效果'}
                            </button>
                          </div>

                          {previewStepIds[step.id] ? (
                            <div className="recipe-editor-step-preview-box" aria-label={`步骤 ${index + 1} 排版预览`}>
                              {step.text.trim() ? (
                                <RecipeStepRichContent text={step.text} variant="preview" />
                              ) : (
                                <p className="recipe-editor-step-preview-empty">填写步骤正文后，可在这里预览做菜页的实际分层效果。</p>
                              )}
                              <RecipeStepImageGallery
                                images={(step.stepImages ?? [])
                                  .filter((item): item is { media_id: string; caption: string; image: MediaAsset } => Boolean(item.image))
                                  .map((item) => ({
                                    media_id: item.media_id,
                                    caption: item.caption,
                                    image: item.image,
                                  }))}
                                variant="preview"
                                stepTitle={step.title || `步骤 ${index + 1}`}
                              />
                            </div>
                          ) : (
                            <div className="recipe-editor-rich-body">
                              <textarea
                                ref={(el) => {
                                  stepTextareaRefs.current[step.id] = el;
                                }}
                                className="text-input recipe-editor-rich-textarea"
                                rows={4}
                                value={step.text}
                                aria-label={`步骤 ${index + 1} 详细步骤`}
                                placeholder={'写清楚处理、火候和时间。多动作步骤推荐按行写：\n1. 加入盐和小苏打抓拌 1~2 分钟，至**起胶发黏**。\n> 出现少许白沫属正常现象'}
                                onChange={(event) => updateStepDraft(step.id, { text: event.target.value })}
                              />
                              <small className="recipe-editor-step-format-hint">
                                支持 <code>1. </code> 分步、<code>**重点**</code> 与 <code>&gt; 提示</code>；写清如「1~2分钟」做菜页可一键计时。
                              </small>
                            </div>
                          )}
                        </div>

                        {/* Progressive Optional Enhancement Chips */}
                        <div className="recipe-editor-optional-strip">
                          {([
                            ['ingredients', ingredientsOpen, stepIngredientCount > 0 ? `✓ 本步用到 (${stepIngredientCount})` : '+ 本步用到'],
                            ['images', imagesOpen, stepImageCount > 0 ? `✓ 步骤参考图 (${stepImageCount})` : '+ 步骤参考图'],
                            ['tip', tipOpen, step.tip.trim() ? '✓ 烹饪小贴士' : '+ 烹饪小贴士'],
                            ['keyPoints', keyPointsOpen, keyPointValues.length > 0 ? `✓ 关键要点 (${keyPointValues.length})` : '+ 关键要点'],
                          ] as const).map(([key, open, label]) => (
                            <button
                              key={key}
                              type="button"
                              className={open ? 'recipe-editor-optional-chip is-open' : 'recipe-editor-optional-chip'}
                              aria-expanded={open}
                              onClick={() => toggleOptionalPanel(step, key, keyPointValues.length)}
                            >
                              {label}
                            </button>
                          ))}
                        </div>

                        <section className="recipe-editor-optional-drawer" hidden={!ingredientsOpen}>
                          <div className="recipe-editor-optional-head">
                            <strong>本步用到的食材</strong>
                            <small>点选上方食材即可关联；留空时做菜页会自动匹配</small>
                          </div>
                          {availableStepIngredientOptions.length > 0 ? (
                            <div className="recipe-editor-step-ing-picker" role="group" aria-label={`步骤 ${index + 1} 用到的食材`}>
                              {availableStepIngredientOptions.map((option) => {
                                const selected = (step.stepIngredients ?? []).some(
                                  (entry) => normalizeStepIngredientKey(entry.ingredient_name) === normalizeStepIngredientKey(option.name),
                                );
                                const limitReached = !selected && (step.stepIngredients ?? []).length >= MAX_STEP_INGREDIENTS;
                                return (
                                  <button
                                    key={option.name}
                                    type="button"
                                    className={`recipe-editor-step-ing-chip${selected ? ' is-selected' : ''}`}
                                    aria-pressed={selected}
                                    disabled={limitReached}
                                    title={limitReached ? `每步最多关联 ${MAX_STEP_INGREDIENTS} 项用料` : undefined}
                                    onClick={() => toggleStepIngredient(step, option)}
                                  >
                                    {selected ? '✓ ' : '+ '}
                                    {option.name}
                                  </button>
                                );
                              })}
                            </div>
                          ) : (
                            <p className="recipe-editor-step-ing-empty">先在「食材清单」中添加配料，这里就可以一键勾选。</p>
                          )}
                          {(step.stepIngredients ?? []).length > 0 ? (
                            <div className="recipe-editor-step-ing-rows">
                              {(step.stepIngredients ?? []).map((entry) => (
                                <div key={entry.id} className="recipe-editor-step-ing-row">
                                  <span className="recipe-editor-step-ing-name">{entry.ingredient_name}</span>
                                  <input
                                    className="text-input recipe-editor-step-ing-qty"
                                    type="number"
                                    min="0"
                                    step="any"
                                    value={entry.quantity}
                                    placeholder="默认全量"
                                    aria-label={`${entry.ingredient_name}本步用量`}
                                    onChange={(event) => updateStepIngredientEntry(step, entry.id, { quantity: event.target.value })}
                                  />
                                  <input
                                    className="text-input recipe-editor-step-ing-unit"
                                    value={entry.unit}
                                    maxLength={32}
                                    placeholder="单位"
                                    aria-label={`${entry.ingredient_name}本步单位`}
                                    onChange={(event) => updateStepIngredientEntry(step, entry.id, { unit: event.target.value })}
                                  />
                                  <input
                                    className="text-input recipe-editor-step-ing-note"
                                    value={entry.note}
                                    maxLength={120}
                                    placeholder="切配或分次说明（选填）"
                                    aria-label={`${entry.ingredient_name}本步说明`}
                                    onChange={(event) => updateStepIngredientEntry(step, entry.id, { note: event.target.value })}
                                  />
                                  <button
                                    type="button"
                                    className="recipe-editor-step-ing-remove"
                                    onClick={() => removeStepIngredientEntry(step, entry.id)}
                                    aria-label={`移除本步食材 ${entry.ingredient_name}`}
                                  >
                                    <RecipeUiIcon name="minus" />
                                  </button>
                                </div>
                              ))}
                            </div>
                          ) : null}
                        </section>

                        <section className="recipe-editor-optional-drawer" hidden={!imagesOpen}>
                          <RecipeStepImageUploader
                            stepLabel={step.title.trim() || `步骤 ${index + 1}`}
                            images={step.stepImages ?? []}
                            disabled={Boolean(isCreatingRecipe || isUpdatingRecipe)}
                            onChange={(nextImages) => updateStepDraft(step.id, { stepImages: nextImages })}
                            onUploadingChange={(uploading) => handleStepUploadingChange(step.id, uploading)}
                          />
                        </section>

                        <section className="recipe-editor-optional-drawer" hidden={!tipOpen}>
                          <div className="recipe-editor-optional-head">
                            <strong>烹饪小贴士</strong>
                            <small>仅可添加 1 条</small>
                          </div>
                          <textarea
                            className="text-input"
                            rows={2}
                            value={step.tip}
                            placeholder="例如：出锅前补一小勺热油，香气更明显。"
                            onChange={(event) => updateStepDraft(step.id, { tip: event.target.value })}
                          />
                        </section>

                        <section className="recipe-editor-optional-drawer" hidden={!keyPointsOpen}>
                          <div className="recipe-editor-optional-head">
                            <strong>关键要点</strong>
                            <small>最多 {MAX_STEP_KEY_POINTS} 条，每条一句</small>
                          </div>
                          <div className="recipe-editor-keypoint-list">
                            {keyPointRows.map((point, pointIndex) => (
                              <div key={`${step.id}-keypoint-${pointIndex}`} className="recipe-editor-keypoint-row">
                                <span className="recipe-editor-row-index" aria-hidden="true">{pointIndex + 1}</span>
                                <input
                                  className="text-input"
                                  value={point}
                                  placeholder={`要点 ${pointIndex + 1}`}
                                  onChange={(event) => updateStepKeyPoint(step, pointIndex, event.target.value)}
                                />
                                <button type="button" onClick={() => removeStepKeyPoint(step, pointIndex)} aria-label={`删除要点 ${pointIndex + 1}`}>
                                  <RecipeUiIcon name="minus" />
                                </button>
                              </div>
                            ))}
                            {keyPointRowCount < MAX_STEP_KEY_POINTS ? (
                              <button className="recipe-editor-keypoint-placeholder" type="button" onClick={() => addStepKeyPoint(step)}>
                                还可添加 {MAX_STEP_KEY_POINTS - keyPointRowCount} 条要点
                              </button>
                            ) : null}
                          </div>
                        </section>
                      </div>
                    </div>
                  </article>
                );
              })}
            </div>

            <button type="button" className="recipe-editor-add-dashed" onClick={handleAddStep}>
              <RecipeUiIcon name="plus" />
              <span>添加下一步</span>
            </button>
          </div>

          {!embeddedInModal ? (
            <div className="recipe-editor-submit-stack">
              <ActionButton tone="secondary" type="button" onClick={() => onBack()} disabled={isCreatingRecipe || isUpdatingRecipe}>
                {previewLabel ?? '取消'}
              </ActionButton>
              <ActionButton tone="primary" type="submit" disabled={effectiveSubmitDisabled}>
                {isUploadingAnyStepImage
                  ? '步骤图上传中…'
                  : isCreatingRecipe || isUpdatingRecipe
                    ? '保存中…'
                    : (submitLabel ?? `保存${entityLabel}`)}
              </ActionButton>
            </div>
          ) : null}
        </div>
      </form>
    </WorkspaceSubpageShell>
  );
}
