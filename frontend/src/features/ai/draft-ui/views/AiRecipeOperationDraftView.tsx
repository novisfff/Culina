import { useMemo } from 'react';
import type { AiGeneratedRecipeDraft, Ingredient, MediaAsset } from '../../../../api/types';
import type { AiResourceOption, AiResourceOptionLoader } from '../../approvals/AiApprovalFields';
import { asNumber, asText } from '../../approvals/aiDraftValueUtils';
import { AiDraftImpactNote } from '../AiDraftImpactNote';
import { AiDraftResolvedSummary } from '../AiDraftResolvedSummary';
import { AiDraftSection } from '../AiDraftSection';
import { AiDraftSummaryCard } from '../AiDraftSummaryCard';
import { normalizeDraftResolvedStatus, resolveDraftStatusCopy } from '../aiDraftStatusModel';
import { AiRecipeDraftEditorFields } from './AiRecipeDraftEditorFields';
import {
  recipeDifficultyLabel,
  recipeDraftFromRecord,
  recipeDraftSummaryItems,
} from './aiRecipeDraftViewModel';

function recordFrom(value: unknown) {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

function actionLabel(action: string) {
  if (action === 'update') return '修改';
  if (action === 'delete') return '删除';
  if (action === 'create') return '新增';
  return '待确认';
}

function resolvedOperationTitle(status: string, label: string) {
  return resolveDraftStatusCopy(status, {
    approved: `${label}菜谱已确认`,
    rejected: '这份菜谱没有保存',
    expired: '这份菜谱建议已过期',
    cancelled: '这份菜谱建议已取消',
  });
}

function recipeCompareText(recipe: { title: string; servings: number | ''; difficulty: string }) {
  return [
    recipe.title,
    `${asNumber(recipe.servings)} 人份`,
    recipeDifficultyLabel(recipe.difficulty),
  ].filter(Boolean).join(' · ');
}

export function AiRecipeOperationDraftView(props: {
  draft: Record<string, unknown>;
  readonly: boolean;
  status: string;
  ingredients: readonly Ingredient[];
  ingredientOptions: readonly AiResourceOption[];
  onDraftChange: (next: Record<string, unknown>) => void;
  onLoadResourceOptions: AiResourceOptionLoader;
}) {
  const action = asText(props.draft.action);
  const label = actionLabel(action);
  const payload = recordFrom(props.draft.payload);
  const before = recordFrom(props.draft.before);
  const beforeStepMediaById = useMemo(() => {
    const map = new Map<string, MediaAsset>();
    const rawSteps = Array.isArray(before.steps) ? before.steps : [];
    for (const rawStep of rawSteps) {
      if (!rawStep || typeof rawStep !== 'object') continue;
      const stepImages = Array.isArray((rawStep as Record<string, unknown>).step_images)
        ? ((rawStep as Record<string, unknown>).step_images as unknown[])
        : [];
      for (const rawImg of stepImages) {
        if (!rawImg || typeof rawImg !== 'object') continue;
        const entry = rawImg as Record<string, unknown>;
        const mediaId = asText(entry.media_id) || asText(entry.mediaId);
        const image = entry.image;
        if (mediaId && image && typeof image === 'object' && typeof (image as MediaAsset).url === 'string') {
          map.set(mediaId, image as MediaAsset);
        }
      }
    }
    return map;
  }, [before.steps]);
  const recipe = recipeDraftFromRecord(payload, before);
  const beforeRecipe = recipeDraftFromRecord(before);
  const deleteImpact = recordFrom(before.deleteImpact);
  const mediaCount = Array.isArray(before.media_ids)
    ? before.media_ids.length
    : Array.isArray(before.mediaIds)
      ? before.mediaIds.length
      : 0;
  const updatePayload = (patch: Record<string, unknown>) => {
    props.onDraftChange({ ...props.draft, payload: { ...payload, ...patch } });
  };
  const replaceRecipePayload = (next: AiGeneratedRecipeDraft) => {
    updatePayload({
      title: next.title,
      servings: next.servings,
      prep_minutes: next.prep_minutes,
      difficulty: next.difficulty,
      ingredient_items: next.ingredient_items,
      steps: next.steps,
      tips: next.tips,
      scene_tags: next.scene_tags,
      media_ids: next.media_ids,
    });
  };

  if (props.status !== 'pending') {
    return (
      <div className="ai-recipe-editor ai-confirmation-editor ai-recipe-draft-editor">
        <AiDraftResolvedSummary
          status={normalizeDraftResolvedStatus(props.status)}
          title={resolvedOperationTitle(props.status, label)}
          summary={recipe.title || '菜谱'}
          className="ai-recipe-summary-card"
        >
          <dl className="ai-draft-summary-items">
            {recipeDraftSummaryItems(recipe).map((item) => (
              <div key={item.label} className="ai-draft-summary-item">
                <dt>{item.label}</dt>
                <dd>{item.value}</dd>
              </div>
            ))}
          </dl>
          {recipe.tips ? <p className="ai-recipe-summary-note">{recipe.tips}</p> : null}
        </AiDraftResolvedSummary>
      </div>
    );
  }

  return (
    <div className="ai-recipe-editor ai-confirmation-editor ai-recipe-draft-editor">
      <AiDraftSummaryCard
        title={recipe.title || '待确认菜谱'}
        items={recipeDraftSummaryItems(recipe)}
        tone={action === 'delete' ? 'danger' : 'plan'}
        className="ai-recipe-summary-card"
      />
      <AiDraftImpactNote tone="plan" title="确认后">
        {action === 'delete'
          ? '将删除这份菜谱，并按现有规则处理关联食物和相关图片。'
          : '确认后会保存菜谱信息，并更新关联的家常菜信息。'}
      </AiDraftImpactNote>
      {action === 'update' ? (
        <AiDraftImpactNote tone="plan" title="原内容与调整后" className="ai-recipe-operation-compare">
          <p>当前：{recipeCompareText(beforeRecipe)}</p>
          <p>调整后：{recipeCompareText(recipe)}</p>
        </AiDraftImpactNote>
      ) : null}
      {action === 'delete' ? (
        <AiDraftSection title="删除确认">
          <AiDraftImpactNote tone="danger" title="删除影响" className="ai-recipe-danger-impact">
            <p>要删除的菜谱：{recipe.title || asText(before.title) || '当前菜谱'}</p>
            <div className="ai-recipe-delete-stats">
              <div className="ai-recipe-delete-stat"><span>关联食物：</span><strong>{asNumber(deleteImpact.linkedFoodCount, 0)} 项</strong></div>
              <div className="ai-recipe-delete-stat"><span>关联计划：</span><strong>{asNumber(deleteImpact.planItemCount, 0)} 条</strong></div>
              <div className="ai-recipe-delete-stat"><span>做菜记录：</span><strong>{asNumber(deleteImpact.cookLogCount, 0)} 条</strong></div>
              <div className="ai-recipe-delete-stat"><span>相关图片：</span><strong>{asNumber(deleteImpact.mediaCount, mediaCount)} 张</strong></div>
            </div>
          </AiDraftImpactNote>
          <label className="ai-resource-field ai-confirmation-copy-field">
            <span>删除原因</span>
            <textarea
              className="text-input"
              rows={2}
              value={asText(payload.reason)}
              disabled={props.readonly}
              placeholder="可选，说明删除原因"
              onChange={(event) => updatePayload({ reason: event.target.value })}
            />
          </label>
        </AiDraftSection>
      ) : (
        <AiRecipeDraftEditorFields
          recipe={recipe}
          readonly={props.readonly}
          ingredients={props.ingredients}
          ingredientOptions={props.ingredientOptions}
          ingredientSectionTitle="食材匹配"
          extraMediaById={beforeStepMediaById}
          onRecipeChange={replaceRecipePayload}
          onLoadResourceOptions={props.onLoadResourceOptions}
        />
      )}
    </div>
  );
}
