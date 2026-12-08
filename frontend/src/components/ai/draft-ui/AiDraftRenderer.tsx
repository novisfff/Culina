import type {
  AiApprovalRequest,
  AiChangesetBundle,
  AiChangesetCommitConflict,
  AiGeneratedRecipeDraft,
  Ingredient,
} from '../../../api/types';
import type { AiResourceOption, AiResourceOptionLoader } from '../AiApprovalFields';
import { renderSingleDraftEditor } from './renderSingleDraftEditor';
import { AiChangesetBundleDraftView } from './views/AiChangesetBundleDraftView';
import { AiGeneratedRecipeDraftView } from './views/AiGeneratedRecipeDraftView';

export type AiDraftRendererProps = {
  approval: AiApprovalRequest;
  draftType: string;
  recipeApproval: boolean;
  changesetApproval?: boolean;
  changesetBundle?: AiChangesetBundle | null;
  commitConflict?: AiChangesetCommitConflict | null;
  recipe: AiGeneratedRecipeDraft;
  structuredDraft: Record<string, unknown>;
  readonly: boolean;
  foodOptions: readonly AiResourceOption[];
  foodCategoryOptions: Array<{ value: string; label: string; description?: string }>;
  ingredientOptions: readonly AiResourceOption[];
  ingredients: readonly Ingredient[];
  recipeCookSchemaVersion: 'recipe_cook_operation.v1' | 'recipe_cook_operation.v2' | 'unknown';
  recipeCookRequiresRegeneration: boolean;
  onRecipeChange: (next: AiGeneratedRecipeDraft) => void;
  onStructuredDraftChange: (next: Record<string, unknown>) => void;
  onChangesetBundleChange?: (next: AiChangesetBundle) => void;
  onDeselectChangesetConflicts?: () => void;
  onApplyLatestChangesetConflictState?: () => void;
  onLoadResourceOptions: AiResourceOptionLoader;
};

export function AiDraftRenderer(props: AiDraftRendererProps) {
  if (props.changesetApproval && props.changesetBundle && props.onChangesetBundleChange) {
    return (
      <AiChangesetBundleDraftView
        bundle={props.changesetBundle}
        readonly={props.readonly}
        status={props.approval.status}
        commitConflict={props.commitConflict}
        foodOptions={props.foodOptions}
        foodCategoryOptions={props.foodCategoryOptions}
        ingredientOptions={props.ingredientOptions}
        ingredients={props.ingredients}
        onBundleChange={props.onChangesetBundleChange}
        onDeselectConflicts={props.onDeselectChangesetConflicts}
        onApplyLatestConflictState={props.onApplyLatestChangesetConflictState}
        onLoadResourceOptions={props.onLoadResourceOptions}
      />
    );
  }

  if (props.recipeApproval) {
    return (
      <AiGeneratedRecipeDraftView
        recipe={props.recipe}
        readonly={props.readonly}
        status={props.approval.status}
        ingredients={props.ingredients}
        ingredientOptions={props.ingredientOptions}
        onRecipeChange={props.onRecipeChange}
        onLoadResourceOptions={props.onLoadResourceOptions}
      />
    );
  }

  return renderSingleDraftEditor({
    draftType: props.draftType,
    draft: props.structuredDraft,
    readonly: props.readonly,
    status: props.approval.status,
    foodOptions: props.foodOptions,
    foodCategoryOptions: props.foodCategoryOptions,
    ingredientOptions: props.ingredientOptions,
    ingredients: props.ingredients,
    onDraftChange: props.onStructuredDraftChange,
    onLoadResourceOptions: props.onLoadResourceOptions,
    recipeCookSchemaVersion: props.recipeCookSchemaVersion,
    recipeCookRequiresRegeneration: props.recipeCookRequiresRegeneration,
  });
}
