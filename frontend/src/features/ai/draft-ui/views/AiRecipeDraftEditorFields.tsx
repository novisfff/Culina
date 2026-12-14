import { useState } from 'react';
import type { AiGeneratedRecipeDraft, Difficulty, Ingredient, MediaAsset } from '../../../../api/types';
import { resolveMediaUrl } from '../../../../lib/assets';
import { MediaWithPlaceholder } from '../../../../components/MediaPlaceholder';
import { StatusBadge } from '../../../../components/ui-kit';
import { RecipeUiIcon } from '../../../../components/recipes/RecipeWorkspaceCards';
import { RecipeStepRichContent } from '../../../../components/recipes/RecipeStepRichContent';
import { stripStepMarkdownToPlainText } from '../../../../components/recipes/recipeStepContentModel';
import { normalizeStepIngredientKey } from '../../../../components/recipes/cookStepIngredients';
import { getRecipeStepIconName } from '../../../../components/recipes/RecipeWorkspaceModel';
import { RECIPE_STEP_ICON_OPTIONS } from '../../../../components/recipes/RecipeWorkspaceOptions';
import { useAiConversationMediaMap } from '../AiConversationMediaContext';
import {
  AiSearchableResourceSelect,
  ApprovalComboboxField,
  ApprovalSelectField,
} from '../../approvals/AiApprovalFields';
import type { AiResourceOption, AiResourceOptionLoader } from '../../approvals/AiApprovalFields';
import { draftNumberFromInput, draftNumberInputValue, nullableDraftNumberFromInput } from '../../approvals/aiDraftValueUtils';
import { AiDraftDisclosureRow } from '../AiDraftDisclosureRow';
import { AiDraftItemCard } from '../AiDraftItemCard';
import { AiDraftSection } from '../AiDraftSection';
import { AiDraftTagInput } from '../AiDraftTagInput';
import { AiDraftEntityThumb, AiDraftVisualBadge, findResourceOption } from '../AiDraftVisualBadge';
import {
  RECIPE_DIFFICULTY_OPTIONS,
  recipeDraftUnitOptions,
  recipeIngredientUsesPresenceQuantity,
} from './aiRecipeDraftViewModel';

const COMPACT_LIST_THRESHOLD = 3;

const RECIPE_STEP_DRAFT_ICON_OPTIONS = RECIPE_STEP_ICON_OPTIONS.map((option) => ({
  ...option,
  icon: (
    <RecipeUiIcon
      name={getRecipeStepIconName(option.value)}
      className={`ai-recipe-step-icon-${option.value}`}
    />
  ),
}));

export function AiRecipeDraftEditorFields(props: {
  recipe: AiGeneratedRecipeDraft;
  readonly: boolean;
  ingredients: readonly Ingredient[];
  ingredientOptions: readonly AiResourceOption[];
  ingredientSectionTitle?: string;
  extraMediaById?: ReadonlyMap<string, MediaAsset>;
  onRecipeChange: (next: AiGeneratedRecipeDraft) => void;
  onLoadResourceOptions: AiResourceOptionLoader;
}) {
  const conversationMediaById = useAiConversationMediaMap();
  const [previewStepIndices, setPreviewStepIndices] = useState<Record<number, boolean>>({});
  const useCompactIngredients = props.recipe.ingredient_items.length > COMPACT_LIST_THRESHOLD;
  const useCompactSteps = props.recipe.steps.length > COMPACT_LIST_THRESHOLD;

  const [expandedIngredientIndices, setExpandedIngredientIndices] = useState<number[]>(() => {
    if (props.recipe.ingredient_items.length <= COMPACT_LIST_THRESHOLD) return [];
    const initial: number[] = [];
    props.recipe.ingredient_items.forEach((item, index) => {
      if (!item.ingredient_id) initial.push(index);
    });
    return initial;
  });
  const [expandedStepIndices, setExpandedStepIndices] = useState<number[]>(() => {
    if (props.recipe.steps.length <= COMPACT_LIST_THRESHOLD) return [];
    const initial: number[] = [];
    props.recipe.steps.forEach((step, index) => {
      if (!step.title.trim() && !step.text.trim()) initial.push(index);
    });
    return initial;
  });

  const expandedIngredientSet = new Set(expandedIngredientIndices);
  const expandedStepSet = new Set(expandedStepIndices);
  const allIngredientsExpanded = useCompactIngredients
    && props.recipe.ingredient_items.every((_, index) => expandedIngredientSet.has(index));
  const allStepsExpanded = useCompactSteps
    && props.recipe.steps.every((_, index) => expandedStepSet.has(index));

  const toggleIngredientExpanded = (index: number) => {
    setExpandedIngredientIndices((current) => (
      current.includes(index) ? current.filter((i) => i !== index) : [...current, index]
    ));
  };
  const toggleAllIngredientsExpanded = () => {
    setExpandedIngredientIndices(allIngredientsExpanded ? [] : props.recipe.ingredient_items.map((_, index) => index));
  };
  const toggleStepExpanded = (index: number) => {
    setExpandedStepIndices((current) => (
      current.includes(index) ? current.filter((i) => i !== index) : [...current, index]
    ));
  };
  const toggleAllStepsExpanded = () => {
    setExpandedStepIndices(allStepsExpanded ? [] : props.recipe.steps.map((_, index) => index));
  };

  const updateIngredient = (index: number, patch: Partial<AiGeneratedRecipeDraft['ingredient_items'][number]>) => {
    const previousName = props.recipe.ingredient_items[index]?.ingredient_name?.trim() ?? '';
    const nextIngredientItems = props.recipe.ingredient_items.map((item, itemIndex) =>
      itemIndex === index ? { ...item, ...patch } : item,
    );
    const nextName = nextIngredientItems[index]?.ingredient_name?.trim() ?? '';
    const prevKey = normalizeStepIngredientKey(previousName);
    const nextKey = normalizeStepIngredientKey(nextName);
    const otherHasPrev = Boolean(
      prevKey &&
        nextIngredientItems.some(
          (item, itemIndex) => itemIndex !== index && normalizeStepIngredientKey(item.ingredient_name) === prevKey,
        ),
    );
    const shouldSyncSteps = Boolean(prevKey && prevKey !== nextKey && !otherHasPrev);
    props.onRecipeChange({
      ...props.recipe,
      ingredient_items: nextIngredientItems,
      ...(shouldSyncSteps
        ? {
            steps: props.recipe.steps.map((step) => {
              const entries = step.step_ingredients ?? [];
              if (!entries.length) return step;
              const seen = new Set<string>();
              const nextStepIngredients = entries.reduce<typeof entries>((acc, entry) => {
                const entryKey = normalizeStepIngredientKey(entry.ingredient_name);
                if (entryKey === prevKey) {
                  if (!nextName || seen.has(nextKey)) return acc;
                  seen.add(nextKey);
                  acc.push({ ...entry, ingredient_name: nextName });
                  return acc;
                }
                if (entryKey && seen.has(entryKey)) return acc;
                if (entryKey) seen.add(entryKey);
                acc.push(entry);
                return acc;
              }, []);
              return { ...step, step_ingredients: nextStepIngredients };
            }),
          }
        : {}),
    });
  };
  const addIngredient = () => {
    const nextIndex = props.recipe.ingredient_items.length;
    setExpandedIngredientIndices((current) => (current.includes(nextIndex) ? current : [...current, nextIndex]));
    props.onRecipeChange({
      ...props.recipe,
      ingredient_items: [...props.recipe.ingredient_items, { ingredient_id: null, ingredient_name: '', quantity: 1, unit: '份', note: '' }],
    });
  };
  const removeIngredient = (index: number) => {
    setExpandedIngredientIndices((current) => (
      current.filter((i) => i !== index).map((i) => (i > index ? i - 1 : i))
    ));
    const removedName = props.recipe.ingredient_items[index]?.ingredient_name?.trim() ?? '';
    const removedKey = normalizeStepIngredientKey(removedName);
    const nextIngredientItems = props.recipe.ingredient_items.filter((_, itemIndex) => itemIndex !== index);
    const stillExists = Boolean(
      removedKey &&
        nextIngredientItems.some((item) => normalizeStepIngredientKey(item.ingredient_name) === removedKey),
    );
    props.onRecipeChange({
      ...props.recipe,
      ingredient_items: nextIngredientItems,
      ...(removedKey && !stillExists
        ? {
            steps: props.recipe.steps.map((step) => ({
              ...step,
              step_ingredients: (step.step_ingredients ?? []).filter(
                (entry) => normalizeStepIngredientKey(entry.ingredient_name) !== removedKey,
              ),
            })),
          }
        : {}),
    });
  };
  const updateStep = (index: number, patch: Partial<AiGeneratedRecipeDraft['steps'][number]>) => {
    props.onRecipeChange({
      ...props.recipe,
      steps: props.recipe.steps.map((step, stepIndex) => (stepIndex === index ? { ...step, ...patch } : step)),
    });
  };
  const addStep = () => {
    const nextIndex = props.recipe.steps.length;
    setExpandedStepIndices((current) => (current.includes(nextIndex) ? current : [...current, nextIndex]));
    props.onRecipeChange({
      ...props.recipe,
      steps: [
        ...props.recipe.steps,
        {
          title: `步骤 ${props.recipe.steps.length + 1}`,
          text: '',
          icon: 'pan',
          summary: '',
          estimated_minutes: 5,
          tip: '',
          key_points: [],
          step_ingredients: [],
          step_images: [],
        },
      ],
    });
  };
  const removeStep = (index: number) => {
    setExpandedStepIndices((current) => (
      current.filter((i) => i !== index).map((i) => (i > index ? i - 1 : i))
    ));
    setPreviewStepIndices((current) => {
      const next: Record<number, boolean> = {};
      for (const [key, value] of Object.entries(current)) {
        const idx = Number(key);
        if (!value || Number.isNaN(idx) || idx === index) continue;
        next[idx > index ? idx - 1 : idx] = true;
      }
      return next;
    });
    props.onRecipeChange({
      ...props.recipe,
      steps: props.recipe.steps.filter((_, stepIndex) => stepIndex !== index),
    });
  };

  return (
    <>
      <AiDraftSection
        title="菜谱信息"
        description="用于菜谱库展示、搜索和后续餐食计划。"
      >
        <label className="ai-resource-field">
          <span>菜谱名</span>
          <input
            className="text-input"
            value={props.recipe.title}
            disabled={props.readonly}
            onChange={(event) => props.onRecipeChange({ ...props.recipe, title: event.target.value })}
          />
        </label>
        <div className="ai-confirmation-grid ai-confirmation-grid-three">
          <label className="ai-resource-field">
            <span>份量</span>
            <input
              className="text-input"
              type="number"
              min={1}
              value={draftNumberInputValue(props.recipe.servings, 1)}
              disabled={props.readonly}
              onChange={(event) => props.onRecipeChange({ ...props.recipe, servings: draftNumberFromInput(event.target.value) as number })}
            />
          </label>
          <label className="ai-resource-field">
            <span>准备时间（分钟）</span>
            <input
              className="text-input"
              type="number"
              min={0}
              value={draftNumberInputValue(props.recipe.prep_minutes, 0)}
              disabled={props.readonly}
              onChange={(event) => props.onRecipeChange({ ...props.recipe, prep_minutes: draftNumberFromInput(event.target.value) as number })}
            />
          </label>
          <ApprovalSelectField
            label="难度"
            value={props.recipe.difficulty}
            disabled={props.readonly}
            options={RECIPE_DIFFICULTY_OPTIONS}
            icon="difficulty"
            onChange={(difficulty) => props.onRecipeChange({ ...props.recipe, difficulty: difficulty as Difficulty })}
          />
        </div>
      </AiDraftSection>

      <AiDraftSection
        title={props.ingredientSectionTitle ?? '食材'}
        description={useCompactIngredients
          ? `共 ${props.recipe.ingredient_items.length} 种食材，默认折叠展示摘要，未匹配食材自动展开。`
          : `共 ${props.recipe.ingredient_items.length} 种食材，请选择对应的家庭食材。`}
        action={(useCompactIngredients || !props.readonly) ? (
          <div className="ai-draft-section-actions">
            {useCompactIngredients ? (
              <button
                className="ghost-button ai-draft-expand-all-button"
                type="button"
                aria-pressed={allIngredientsExpanded}
                onClick={toggleAllIngredientsExpanded}
              >
                {allIngredientsExpanded ? '收起全部' : '展开全部'}
              </button>
            ) : null}
            {!props.readonly ? (
              <button
                className="ghost-button ai-draft-add-button"
                type="button"
                onClick={addIngredient}
              >
                添加食材
              </button>
            ) : null}
          </div>
        ) : null}
      >
        {props.recipe.ingredient_items.map((item, index) => {
          const usesPresenceQuantity = recipeIngredientUsesPresenceQuantity(item, props.ingredients);
          const isUnbound = !item.ingredient_id;
          const quantityText = usesPresenceQuantity
            ? '适量'
            : `${draftNumberInputValue(item.quantity)} ${item.unit ?? ''}`.trim();
          const footer = !props.readonly && props.recipe.ingredient_items.length > 1 ? (
            <button
              className="ghost-button ai-draft-remove-button"
              type="button"
              onClick={() => removeIngredient(index)}
            >
              移除食材
            </button>
          ) : undefined;
          const body = (
            <>
              <div className={usesPresenceQuantity ? 'ai-recipe-ingredient-presence-row' : 'ai-recipe-ingredient-top'}>
                <AiSearchableResourceSelect
                  kind="ingredient"
                  label="选择食材"
                  value={item.ingredient_id ?? ''}
                  selectedLabel={item.ingredient_name}
                  placeholder="从食材库选择"
                  disabled={props.readonly}
                  selectedOption={props.ingredientOptions.find((option) => option.id === item.ingredient_id || option.label === item.ingredient_name) ?? null}
                  loadOptions={props.onLoadResourceOptions}
                  onSelect={(option) => updateIngredient(index, {
                    ingredient_id: option.id,
                    ingredient_name: option.label,
                    unit: option.unit || item.unit || '',
                  })}
                />
                {usesPresenceQuantity ? (
                  <div className="recipe-editor-ingredient-presence-note">用量写在步骤或备注里</div>
                ) : (
                  <div className="ai-confirmation-grid ai-confirmation-grid-compact ai-recipe-ingredient-qty-grid">
                    <label className="ai-resource-field">
                      <span>数量</span>
                      <input
                        className="text-input"
                        type="number"
                        min={0.1}
                        step={0.1}
                        value={draftNumberInputValue(item.quantity)}
                        disabled={props.readonly}
                        onChange={(event) => updateIngredient(index, { quantity: draftNumberFromInput(event.target.value) as number })}
                      />
                    </label>
                    <ApprovalComboboxField
                      label="单位"
                      value={item.unit ?? ''}
                      disabled={props.readonly}
                      options={recipeDraftUnitOptions(item.unit ?? '')}
                      placeholder="选择单位"
                      icon="step"
                      onChange={(unit) => updateIngredient(index, { unit })}
                    />
                  </div>
                )}
              </div>
              {isUnbound ? (
                <p className="ai-recipe-binding-warning">
                  还没选择食材。请先从家庭食材中选择；如果还没有，可以先添加食材。
                </p>
              ) : null}
              <label className="ai-resource-field">
                <span>准备说明</span>
                <input
                  className="text-input"
                  value={item.note}
                  disabled={props.readonly}
                  placeholder="例如切块、提前浸泡"
                  onChange={(event) => updateIngredient(index, { note: event.target.value })}
                />
              </label>
            </>
          );

          const ingredientOption = findResourceOption(props.ingredientOptions, {
            id: item.ingredient_id,
            name: item.ingredient_name,
          });
          const ingredientLeading = isUnbound
            ? <AiDraftVisualBadge icon="missing" tone="warning" />
            : <AiDraftEntityThumb imageUrl={ingredientOption?.imageUrl} category={ingredientOption?.description} name={item.ingredient_name} />;

          if (useCompactIngredients) {
            return (
              <AiDraftDisclosureRow
                key={`ingredient-${index}`}
                title={item.ingredient_name || `食材 ${index + 1}`}
                summary={[quantityText, item.note].filter(Boolean).join(' · ') || `食材 ${index + 1}`}
                leading={ingredientLeading}
                tone={isUnbound ? 'warning' : 'neutral'}
                badge={(
                  <StatusBadge size="compact" tone={isUnbound ? 'warning' : 'success'}>
                    {isUnbound ? '待选择' : '已匹配'}
                  </StatusBadge>
                )}
                expanded={expandedIngredientSet.has(index)}
                onToggle={() => toggleIngredientExpanded(index)}
                footer={footer}
                className={`ai-recipe-ingredient-card${isUnbound ? ' is-unbound' : ''}`}
              >
                {body}
              </AiDraftDisclosureRow>
            );
          }

          return (
            <AiDraftItemCard
              key={`${item.ingredient_name}-${index}`}
              title={item.ingredient_name || `食材 ${index + 1}`}
              summary={`食材 ${index + 1} · ${item.ingredient_id ? '已选择食材' : '待选择食材'}`}
              leading={ingredientLeading}
              tone={isUnbound ? 'warning' : 'neutral'}
              className={`ai-recipe-ingredient-card${isUnbound ? ' is-unbound' : ''}`}
              footer={footer}
            >
              {body}
            </AiDraftItemCard>
          );
        })}
      </AiDraftSection>

      <AiDraftSection
        title="烹饪步骤"
        description={useCompactSteps
          ? `共 ${props.recipe.steps.length} 步，默认折叠展示摘要，点击任意步骤可展开修改。`
          : `${props.recipe.steps.length} 步，标题或说明至少填写一项。`}
        action={(useCompactSteps || !props.readonly) ? (
          <div className="ai-draft-section-actions">
            {useCompactSteps ? (
              <button
                className="ghost-button ai-draft-expand-all-button"
                type="button"
                aria-pressed={allStepsExpanded}
                onClick={toggleAllStepsExpanded}
              >
                {allStepsExpanded ? '收起全部' : '展开全部'}
              </button>
            ) : null}
            {!props.readonly ? (
              <button
                className="ghost-button ai-draft-add-button"
                type="button"
                onClick={addStep}
              >
                添加步骤
              </button>
            ) : null}
          </div>
        ) : null}
      >
        {props.recipe.steps.map((step, index) => {
          const footer = !props.readonly && props.recipe.steps.length > 1 ? (
            <button
              className="ghost-button ai-draft-remove-button"
              type="button"
              onClick={() => removeStep(index)}
            >
              移除步骤
            </button>
          ) : undefined;
          const body = (
            <>
              <div className="ai-recipe-step-top">
                <label className="ai-resource-field">
                  <span>步骤 {index + 1}</span>
                  <input
                    className="text-input ai-confirmation-title-input"
                    value={step.title}
                    disabled={props.readonly}
                    placeholder={`步骤 ${index + 1}`}
                    onChange={(event) => updateStep(index, { title: event.target.value })}
                  />
                </label>
                <label className="ai-resource-field">
                  <span>预计用时（分钟）</span>
                  <input
                    className="text-input"
                    type="number"
                    min={1}
                    value={draftNumberInputValue(step.estimated_minutes)}
                    disabled={props.readonly}
                    placeholder="分钟"
                    onChange={(event) => updateStep(index, { estimated_minutes: nullableDraftNumberFromInput(event.target.value) })}
                  />
                </label>
                <ApprovalSelectField
                  label="步骤图标"
                  value={step.icon ?? 'pan'}
                  disabled={props.readonly}
                  options={RECIPE_STEP_DRAFT_ICON_OPTIONS}
                  useSelectedOptionIcon
                  onChange={(icon) => updateStep(index, { icon })}
                />
              </div>
              <label className="ai-resource-field">
                <span>简要说明</span>
                <input
                  className="text-input"
                  value={step.summary ?? ''}
                  disabled={props.readonly}
                  placeholder="简短概括这一步的核心动作"
                  onChange={(event) => updateStep(index, { summary: event.target.value })}
                />
              </label>
              {(() => {
                const isStepPreviewing = Boolean(previewStepIndices[index] && step.text.trim());
                return (
                  <div className="ai-resource-field ai-confirmation-copy-field">
                    <div className="ai-recipe-step-text-head">
                      <span>步骤说明</span>
                      {step.text.trim() ? (
                        <button
                          type="button"
                          className="ai-recipe-step-preview-toggle"
                          aria-pressed={isStepPreviewing}
                          onClick={() =>
                            setPreviewStepIndices((current) => ({
                              ...current,
                              [index]: !current[index],
                            }))
                          }
                        >
                          {isStepPreviewing ? '编辑原文' : '预览排版'}
                        </button>
                      ) : null}
                    </div>
                    {isStepPreviewing ? (
                      <div className="ai-recipe-step-preview-box">
                        <RecipeStepRichContent text={step.text} variant="preview" />
                      </div>
                    ) : (
                      <textarea
                        className="text-input"
                        rows={3}
                        value={step.text}
                        disabled={props.readonly}
                        aria-label={`步骤 ${index + 1} 步骤说明`}
                        placeholder="写清处理方式、火候和时间"
                        onChange={(event) => updateStep(index, { text: event.target.value })}
                      />
                    )}
                  </div>
                );
              })()}
              {(step.step_images ?? []).length > 0 ? (
                <div className="ai-resource-field">
                  <span>步骤参考图（{(step.step_images ?? []).length} 张）</span>
                  <div className="ai-recipe-step-images-list" aria-label={`步骤 ${index + 1} 参考图列表`}>
                    {(step.step_images ?? []).map((entry, imgIndex) => {
                      const resolvedAsset =
                        props.extraMediaById?.get(entry.media_id) ?? conversationMediaById.get(entry.media_id) ?? null;
                      const thumbUrl = resolvedAsset
                        ? resolveMediaUrl(resolvedAsset, 'thumb') ?? resolveMediaUrl(resolvedAsset, 'card')
                        : undefined;
                      return (
                        <div key={`${entry.media_id}-${imgIndex}`} className="ai-recipe-step-image-row">
                          <div className="ai-recipe-step-image-thumb">
                            {thumbUrl ? (
                              <MediaWithPlaceholder
                                src={thumbUrl}
                                alt={entry.caption || `步骤 ${index + 1} 参考图 ${imgIndex + 1}`}
                                loading="lazy"
                                decoding="async"
                                showLabel={false}
                              />
                            ) : (
                              <span>图 {imgIndex + 1}</span>
                            )}
                          </div>
                          {props.readonly ? (
                            <span className="ai-recipe-step-image-caption-text">
                              {entry.caption || '无图注'}
                            </span>
                          ) : (
                            <>
                              <input
                                type="text"
                                className="text-input ai-recipe-step-image-caption-input"
                                value={entry.caption ?? ''}
                                maxLength={80}
                                placeholder="可选图注"
                                aria-label={`步骤 ${index + 1} 第 ${imgIndex + 1} 张参考图图注`}
                                onChange={(event) =>
                                  updateStep(index, {
                                    step_images: (step.step_images ?? []).map((item, idx) =>
                                      idx === imgIndex ? { ...item, caption: event.target.value.slice(0, 80) } : item,
                                    ),
                                  })
                                }
                              />
                              <button
                                type="button"
                                className="ai-draft-tag-chip is-removable"
                                aria-label={`移除步骤 ${index + 1} 参考图 ${imgIndex + 1}`}
                                onClick={() =>
                                  updateStep(index, {
                                    step_images: (step.step_images ?? []).filter((_, idx) => idx !== imgIndex),
                                  })
                                }
                              >
                                <span>移除</span>
                                <span className="ai-draft-tag-remove-mark" aria-hidden="true">×</span>
                              </button>
                            </>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>
              ) : null}
              <AiDraftTagInput
                label="关键点"
                values={step.key_points ?? []}
                disabled={props.readonly}
                placeholder="火候、状态、注意点"
                className="ai-resource-field ai-tag-input-field"
                onChange={(keyPoints) => updateStep(index, { key_points: keyPoints })}
              />
              {(step.step_ingredients ?? []).length > 0 ? (
                <div className="ai-resource-field">
                  <span>本步用到（{(step.step_ingredients ?? []).length} 项）</span>
                  <div className="ai-draft-tag-editor" aria-label={`步骤 ${index + 1} 本步用到列表`}>
                    {(step.step_ingredients ?? []).map((entry, entryIndex) => {
                      const label = [
                        entry.ingredient_name,
                        entry.quantity ? `${entry.quantity}${entry.unit || ''}` : '',
                        entry.note ? `(${entry.note})` : '',
                      ].filter(Boolean).join(' ');
                      return props.readonly ? (
                        <span key={`${entry.ingredient_name}-${entryIndex}`} className="ai-draft-tag-chip">
                          <span>{label}</span>
                        </span>
                      ) : (
                        <button
                          key={`${entry.ingredient_name}-${entryIndex}`}
                          type="button"
                          className="ai-draft-tag-chip is-removable"
                          aria-label={`移除步骤 ${index + 1} 用料 ${entry.ingredient_name}`}
                          onClick={() => updateStep(index, {
                            step_ingredients: (step.step_ingredients ?? []).filter((_, idx) => idx !== entryIndex),
                          })}
                        >
                          <span>{label}</span>
                          <span className="ai-draft-tag-remove-mark" aria-hidden="true">×</span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              ) : null}
            </>
          );

          const stepLeading = (
            <AiDraftVisualBadge
              customIcon={<RecipeUiIcon name={getRecipeStepIconName(step.icon ?? 'pan')} />}
              tone="accent"
            />
          );

          const plainStepText = stripStepMarkdownToPlainText(step.text);
          if (useCompactSteps) {
            const stepSummary = [
              step.estimated_minutes ? `${step.estimated_minutes} 分钟` : '',
              (step.step_images ?? []).length > 0 ? `${(step.step_images ?? []).length} 张参考图` : '',
              step.summary || plainStepText || '未填写步骤说明',
            ].filter(Boolean).join(' · ');
            return (
              <AiDraftDisclosureRow
                key={`step-${index}`}
                title={`${index + 1}. ${step.title || `步骤 ${index + 1}`}`}
                summary={stepSummary}
                leading={stepLeading}
                tone="neutral"
                expanded={expandedStepSet.has(index)}
                onToggle={() => toggleStepExpanded(index)}
                footer={footer}
                className="ai-recipe-step-card"
              >
                {body}
              </AiDraftDisclosureRow>
            );
          }

          return (
            <AiDraftItemCard
              key={`${step.title}-${index}`}
              title={`步骤 ${index + 1}`}
              summary={step.summary || plainStepText || '未填写步骤说明'}
              leading={stepLeading}
              className="ai-recipe-step-card"
              footer={footer}
            >
              {body}
            </AiDraftItemCard>
          );
        })}
      </AiDraftSection>

      <AiDraftSection
        title="补充信息"
        description="用于后续筛选和家庭做菜备注。"
      >
        <AiDraftTagInput
          label="场景标签"
          values={props.recipe.scene_tags ?? []}
          disabled={props.readonly}
          placeholder="家常菜、快手菜"
          className="ai-resource-field ai-tag-input-field"
          onChange={(sceneTags) => props.onRecipeChange({ ...props.recipe, scene_tags: sceneTags })}
        />
        <label className="ai-resource-field ai-confirmation-copy-field">
          <span>小贴士</span>
          <textarea
            className="text-input"
            rows={2}
            value={props.recipe.tips}
            disabled={props.readonly}
            placeholder="补充火候、替换食材等提示"
            onChange={(event) => props.onRecipeChange({ ...props.recipe, tips: event.target.value })}
          />
        </label>
      </AiDraftSection>
    </>
  );
}
