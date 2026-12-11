import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../../api/client';
import type { Difficulty, GenerateRecipeDraftPayload, Ingredient } from '../../api/types';
import { splitTags } from '../../lib/ui';
import {
  buildRecipeFormFromGeneratedDraft,
  defaultRecipeDraftAiForm,
  getRecipeDraftGenerationActionLabel,
  getRecipeDraftGenerationButtonLabel,
  getRecipeDraftGenerationStatusCopy,
  hasRecipeDraftMinimumInput,
  isAiGeneratedRecipeDraft,
  resolveErrorMessage,
  type RecipeDraftAiFormState,
  type RecipeDraftGenerationStage,
  type RecipeDraftIngredient,
  type RecipeFormState,
} from './RecipeWorkspaceModel';
import { DIFFICULTY_LABELS } from './workspaceModel';

const RECIPE_DRAFT_STATUS_STEPS = ['整理当前信息', '生成菜谱结构', '填入编辑表单'];

type RecipeDraftEditorBinding = {
  form: RecipeFormState;
  setForm: (next: RecipeFormState | ((current: RecipeFormState) => RecipeFormState)) => void;
  ingredientRows: RecipeDraftIngredient[];
  setIngredientRows: (
    next: RecipeDraftIngredient[] | ((current: RecipeDraftIngredient[]) => RecipeDraftIngredient[]),
  ) => void;
  setIsRecipeAiApplied: (value: boolean) => void;
};

type UseRecipeDraftGenerationOptions = {
  editor: RecipeDraftEditorBinding;
  ingredients: Ingredient[];
  resetKey?: string | null;
  isImageGenerating?: boolean;
  onApplied?: (recipeTitle: string) => void;
};

function parseOptionalPositiveInt(value: string) {
  const parsed = Number.parseInt(value.trim(), 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : undefined;
}

export function useRecipeDraftGeneration(options: UseRecipeDraftGenerationOptions) {
  const { editor, ingredients, resetKey = null, isImageGenerating = false, onApplied } = options;
  const [isOpen, setIsOpen] = useState(false);
  const [aiForm, setAiForm] = useState<RecipeDraftAiFormState>(() => defaultRecipeDraftAiForm());
  const [stage, setStage] = useState<RecipeDraftGenerationStage>('idle');
  const [error, setError] = useState<string | null>(null);

  const requestGenerationRef = useRef(0);
  const formRef = useRef(editor.form);
  const ingredientRowsRef = useRef(editor.ingredientRows);
  const aiFormRef = useRef(aiForm);
  const onAppliedRef = useRef(onApplied);

  formRef.current = editor.form;
  ingredientRowsRef.current = editor.ingredientRows;
  aiFormRef.current = aiForm;
  onAppliedRef.current = onApplied;

  const isBusy = stage === 'drafting' || stage === 'imaging';

  const invalidatePendingRequests = useCallback(() => {
    requestGenerationRef.current += 1;
  }, []);

  useEffect(() => {
    invalidatePendingRequests();
    setIsOpen(false);
    setAiForm(defaultRecipeDraftAiForm());
    setStage('idle');
    setError(null);
  }, [invalidatePendingRequests, resetKey]);

  useEffect(() => () => {
    requestGenerationRef.current += 1;
  }, []);

  const openDialog = useCallback(() => {
    setError(null);
    setStage((current) => (current === 'done' || current === 'error' ? 'idle' : current));
    setIsOpen(true);
  }, []);

  const closeDialog = useCallback(() => {
    if (stage === 'drafting' || stage === 'imaging') return;
    invalidatePendingRequests();
    setIsOpen(false);
    setError(null);
    setStage((current) => (current === 'error' ? 'idle' : current));
  }, [invalidatePendingRequests, stage]);

  const handleGenerate = useCallback(async () => {
    const currentForm = formRef.current;
    const currentRows = ingredientRowsRef.current;
    const prompt = aiFormRef.current.prompt.trim();

    if (!hasRecipeDraftMinimumInput(currentForm, currentRows, prompt)) {
      setError('请先填写菜名、添加至少一个食材，或写一句补充说明。');
      setStage('error');
      return;
    }

    const generation = requestGenerationRef.current + 1;
    requestGenerationRef.current = generation;
    setError(null);
    setStage('drafting');

    const ingredientIds = Array.from(
      new Set(currentRows.map((row) => (row.ingredient_id ?? '').trim()).filter(Boolean)),
    );
    const extraIngredients = Array.from(
      new Set(
        currentRows
          .filter((row) => !(row.ingredient_id ?? '').trim())
          .map((row) => row.ingredient_name.trim())
          .filter(Boolean),
      ),
    );
    const sceneTags = splitTags(currentForm.sceneTags);
    const payload: GenerateRecipeDraftPayload = {
      title: currentForm.title.trim() || undefined,
      prompt: prompt || undefined,
      ingredient_ids: ingredientIds.length > 0 ? ingredientIds : undefined,
      extra_ingredients: extraIngredients.length > 0 ? extraIngredients : undefined,
      servings: parseOptionalPositiveInt(currentForm.servings),
      prep_minutes: parseOptionalPositiveInt(currentForm.prepMinutes),
      difficulty: (currentForm.difficulty || undefined) as Difficulty | undefined,
      scene_tags: sceneTags.length > 0 ? sceneTags : undefined,
      generate_image: false,
    };

    try {
      const response = await api.generateRecipeDraft(payload);
      if (requestGenerationRef.current !== generation) {
        return;
      }
      if (response.status !== 'completed' || !isAiGeneratedRecipeDraft(response.draft)) {
        setStage('error');
        setError(response.error?.trim() || 'AI 未能生成有效菜谱草稿，请修改说明后重试。');
        return;
      }
      const generated = buildRecipeFormFromGeneratedDraft(response.draft, formRef.current);
      editor.setForm(generated.form);
      editor.setIngredientRows(generated.ingredients);
      editor.setIsRecipeAiApplied(true);
      setStage('done');
      setError(null);
      setIsOpen(false);
      onAppliedRef.current?.(generated.form.title);
    } catch (reason) {
      if (requestGenerationRef.current !== generation) {
        return;
      }
      setStage('error');
      setError(resolveErrorMessage(reason, 'AI 菜谱生成失败，请稍后重试。'));
    }
  }, [editor]);

  const aiSourceSummary = useMemo(() => {
    const ingredientMap = new Map(ingredients.map((item) => [item.id, item.name]));
    const ingredientNames = editor.ingredientRows
      .map((row) => (row.ingredient_id ? ingredientMap.get(row.ingredient_id) : undefined) ?? row.ingredient_name.trim())
      .filter(Boolean);
    const ingredientText =
      ingredientNames.length === 0
        ? '尚未填写，将由 AI 补全'
        : ingredientNames.length <= 4
          ? ingredientNames.join('、')
          : `${ingredientNames.slice(0, 4).join('、')} 等 ${ingredientNames.length} 种`;

    const difficultyLabel = editor.form.difficulty
      ? DIFFICULTY_LABELS[editor.form.difficulty as Difficulty] ?? editor.form.difficulty
      : '';
    const specText = [
      editor.form.servings.trim() ? `${editor.form.servings.trim()} 人份` : '',
      editor.form.prepMinutes.trim() ? `${editor.form.prepMinutes.trim()} 分钟` : '',
      difficultyLabel,
    ]
      .filter(Boolean)
      .join(' · ');

    return [
      { label: '菜名', value: editor.form.title.trim() || '将由 AI 根据说明拟定' },
      { label: '已有食材', value: ingredientText },
      { label: '份数与规格', value: specText || '按常见家常规格补全' },
      { label: '补充说明', value: aiForm.prompt.trim() || '未填写额外说明' },
    ];
  }, [aiForm.prompt, editor.form.difficulty, editor.form.prepMinutes, editor.form.servings, editor.form.title, editor.ingredientRows, ingredients]);

  const dialogProps = useMemo(
    () => ({
      aiSourceSummary,
      form: aiForm,
      stage,
      statusCopy: getRecipeDraftGenerationStatusCopy(stage),
      statusSteps: RECIPE_DRAFT_STATUS_STEPS,
      error,
      actionLabel: getRecipeDraftGenerationActionLabel(stage),
      isBusy,
      isImageGenerating,
      onChangeForm: setAiForm,
      onGenerate: () => {
        void handleGenerate();
      },
      onClose: closeDialog,
    }),
    [aiForm, aiSourceSummary, closeDialog, error, handleGenerate, isBusy, isImageGenerating, stage],
  );

  return {
    isOpen,
    isBusy,
    stage,
    error,
    buttonLabel: getRecipeDraftGenerationButtonLabel(stage),
    openDialog,
    closeDialog,
    invalidatePendingRequests,
    dialogProps,
  };
}
