import type { AiGeneratedRecipeDraft, Ingredient } from '../../../../api/types';
import type { AiResourceOption, AiResourceOptionLoader } from '../../AiApprovalFields';
import { AiDraftImpactNote } from '../AiDraftImpactNote';
import { AiDraftResolvedSummary } from '../AiDraftResolvedSummary';
import { AiDraftSummaryCard } from '../AiDraftSummaryCard';
import { normalizeDraftResolvedStatus, resolveDraftStatusCopy } from '../aiDraftStatusModel';
import { AiRecipeDraftEditorFields } from './AiRecipeDraftEditorFields';
import { recipeDraftSummaryItems } from './aiRecipeDraftViewModel';

function resolvedRecipeTitle(status: string) {
  return resolveDraftStatusCopy(status, {
    approved: '已创建菜谱',
    rejected: '这份菜谱没有保存',
    expired: '这份菜谱建议已过期',
    cancelled: '这份菜谱建议已取消',
  });
}

export function AiGeneratedRecipeDraftView(props: {
  recipe: AiGeneratedRecipeDraft;
  readonly: boolean;
  status: string;
  ingredients: readonly Ingredient[];
  ingredientOptions: readonly AiResourceOption[];
  onRecipeChange: (next: AiGeneratedRecipeDraft) => void;
  onLoadResourceOptions: AiResourceOptionLoader;
}) {
  const summaryItems = recipeDraftSummaryItems(props.recipe);

  if (props.status !== 'pending') {
    return (
      <div className="ai-recipe-editor ai-confirmation-editor ai-recipe-draft-editor">
        <AiDraftResolvedSummary
          status={normalizeDraftResolvedStatus(props.status)}
          title={resolvedRecipeTitle(props.status)}
          summary={props.recipe.title || '未命名菜谱'}
          className="ai-recipe-summary-card"
        >
          <dl className="ai-draft-summary-items">
            {summaryItems.map((item) => (
              <div key={item.label} className="ai-draft-summary-item">
                <dt>{item.label}</dt>
                <dd>{item.value}</dd>
              </div>
            ))}
          </dl>
          {props.recipe.tips ? <p className="ai-recipe-summary-note">{props.recipe.tips}</p> : null}
        </AiDraftResolvedSummary>
      </div>
    );
  }

  return (
    <div className="ai-recipe-editor ai-confirmation-editor ai-recipe-draft-editor">
      <AiDraftSummaryCard
        title={props.recipe.title || '菜谱草稿'}
        items={summaryItems}
        className="ai-recipe-summary-card"
      />
      <AiDraftImpactNote tone="plan" title="确认后">
        将新增这份菜谱，并同时更新关联的家常菜信息。
      </AiDraftImpactNote>
      <AiRecipeDraftEditorFields
        recipe={props.recipe}
        readonly={props.readonly}
        ingredients={props.ingredients}
        ingredientOptions={props.ingredientOptions}
        onRecipeChange={props.onRecipeChange}
        onLoadResourceOptions={props.onLoadResourceOptions}
      />
    </div>
  );
}
