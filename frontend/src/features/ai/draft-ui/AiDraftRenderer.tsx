import type {
  AiApprovalRequest,
  AiChangesetBundle,
  AiChangesetCommitConflict,
  Ingredient,
} from '../../../api/types';
import type { AiResourceOption, AiResourceOptionLoader } from '../approvals/AiApprovalFields';
import { renderSingleDraftEditor } from './renderSingleDraftEditor';
import { AiChangesetBundleDraftView } from './views/AiChangesetBundleDraftView';

export type AiDraftRendererProps = {
  approval: AiApprovalRequest;
  draftType: string;
  changesetApproval?: boolean;
  changesetBundle?: AiChangesetBundle | null;
  commitConflict?: AiChangesetCommitConflict | null;
  structuredDraft: Record<string, unknown>;
  readonly: boolean;
  foodOptions: readonly AiResourceOption[];
  foodCategoryOptions: Array<{ value: string; label: string; description?: string }>;
  ingredientOptions: readonly AiResourceOption[];
  ingredients: readonly Ingredient[];
  recipeCookSchemaVersion: 'recipe_cook_operation.v2' | 'unknown';
  recipeCookRequiresRegeneration: boolean;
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
