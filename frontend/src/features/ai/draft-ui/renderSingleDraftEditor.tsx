import type { ReactNode } from 'react';
import type { Ingredient } from '../../../api/types';
import type { AiResourceOption, AiResourceOptionLoader } from '../approvals/AiApprovalFields';
import { AiInventoryIntakeApproval } from '../approvals/AiInventoryIntakeApproval';
import { AiInventoryOperationEditor } from '../approvals/AiInventoryOperationEditor';
import { inventoryOperationDraftFromRecord } from '../approvals/aiInventoryOperationDraftModel';
import { asDraftArray, asText } from '../approvals/aiDraftValueUtils';
import {
  AiIngredientTrackingTransitionApproval,
  AiMealCompositionCorrectionApproval,
} from '../approvals/AiSpecializedApprovalEditors';
import { AiFamilyMemoryDraftView } from './views/AiFamilyMemoryDraftView';
import { AiFoodProfileDraftView } from './views/AiFoodProfileDraftView';
import { AiIngredientProfileDraftView } from './views/AiIngredientProfileDraftView';
import { AiMealLogDraftView } from './views/AiMealLogDraftView';
import { AiMealPlanDraftView } from './views/AiMealPlanDraftView';
import { AiRecipeCookDraftView } from './views/AiRecipeCookDraftView';
import { AiRecipeOperationDraftView } from './views/AiRecipeOperationDraftView';
import { AiShoppingListDraftView } from './views/AiShoppingListDraftView';
import type { RefProducerSummary } from './views/changesetApprovalModel';

export type SingleDraftEditorContext = {
  draftType: string;
  draft: Record<string, unknown>;
  readonly: boolean;
  status: string;
  foodOptions: readonly AiResourceOption[];
  foodCategoryOptions: Array<{ value: string; label: string; description?: string }>;
  ingredientOptions: readonly AiResourceOption[];
  ingredients: readonly Ingredient[];
  refProducerByKey?: ReadonlyMap<string, RefProducerSummary>;
  onDraftChange: (next: Record<string, unknown>) => void;
  onLoadResourceOptions: AiResourceOptionLoader;
  recipeCookSchemaVersion?: 'recipe_cook_operation.v2' | 'unknown';
  recipeCookRequiresRegeneration?: boolean;
  fallback?: ReactNode;
};

export function renderSingleDraftEditor({
  draftType,
  draft,
  readonly,
  status,
  foodOptions,
  foodCategoryOptions,
  ingredientOptions,
  ingredients,
  refProducerByKey,
  onDraftChange,
  onLoadResourceOptions,
  recipeCookSchemaVersion,
  recipeCookRequiresRegeneration,
  fallback = null,
}: SingleDraftEditorContext): ReactNode {
  switch (draftType) {
    case 'recipe':
      return (
        <AiRecipeOperationDraftView
          draft={draft}
          readonly={readonly}
          status={status}
          ingredients={ingredients}
          ingredientOptions={ingredientOptions}
          onDraftChange={onDraftChange}
          onLoadResourceOptions={onLoadResourceOptions}
        />
      );
    case 'recipe_cook': {
      const rawSchemaVersion = asText(draft.schemaVersion);
      const resolvedSchemaVersion = recipeCookSchemaVersion ?? (
        rawSchemaVersion === 'recipe_cook_operation.v2'
          ? rawSchemaVersion
          : 'unknown'
      );
      const resolvedRequiresRegeneration = recipeCookRequiresRegeneration ?? (
        resolvedSchemaVersion !== 'recipe_cook_operation.v2'
      );
      return (
        <AiRecipeCookDraftView
          draft={draft}
          readonly={readonly}
          status={status}
          schemaVersion={resolvedSchemaVersion}
          requiresRegeneration={resolvedRequiresRegeneration}
          ingredientOptions={ingredientOptions}
          onDraftChange={onDraftChange}
        />
      );
    }
    case 'meal_plan':
      return (
        <AiMealPlanDraftView
          draft={draft}
          readonly={readonly}
          status={status}
          foodOptions={foodOptions}
          ingredientOptions={ingredientOptions}
          refProducerByKey={refProducerByKey}
          onDraftChange={onDraftChange}
          onLoadResourceOptions={onLoadResourceOptions}
        />
      );
    case 'shopping_list':
      return (
        <AiShoppingListDraftView
          draft={draft}
          readonly={readonly}
          status={status}
          ingredientOptions={ingredientOptions}
          foodOptions={foodOptions}
          onDraftChange={onDraftChange}
          onLoadResourceOptions={onLoadResourceOptions}
        />
      );
    case 'inventory_intake':
      return (
        <AiInventoryIntakeApproval
          draft={draft}
          readonly={readonly}
          status={status}
          foodOptions={foodOptions}
          ingredientOptions={ingredientOptions}
          refProducerByKey={refProducerByKey}
          onChange={onDraftChange}
        />
      );
    case 'meal_log':
      if (asText(draft.action) === 'update_composition') {
        return (
          <AiMealCompositionCorrectionApproval
            draft={draft}
            readonly={readonly}
            status={status}
            foodOptions={foodOptions}
            onChange={onDraftChange}
          />
        );
      }
      return (
        <AiMealLogDraftView
          draft={draft}
          readonly={readonly}
          status={status}
          foodOptions={foodOptions}
          refProducerByKey={refProducerByKey}
          onDraftChange={onDraftChange}
          onLoadResourceOptions={onLoadResourceOptions}
        />
      );
    case 'food_profile':
      return (
        <AiFoodProfileDraftView
          draft={draft}
          readonly={readonly}
          status={status}
          categoryOptions={foodCategoryOptions}
          ingredients={ingredients}
          ingredientOptions={ingredientOptions}
          onLoadResourceOptions={onLoadResourceOptions}
          onDraftChange={onDraftChange}
        />
      );
    case 'ingredient_profile': {
      const ingredientOps = asDraftArray(draft.operations);
      if (ingredientOps.length === 1 && asText(ingredientOps[0].action) === 'transition_tracking_mode') {
        return (
          <AiIngredientTrackingTransitionApproval
            draft={draft}
            readonly={readonly}
            status={status}
            onChange={onDraftChange}
          />
        );
      }
      return (
        <AiIngredientProfileDraftView
          draft={draft}
          readonly={readonly}
          status={status}
          onDraftChange={onDraftChange}
        />
      );
    }
    case 'inventory_operation': {
      const normalized = inventoryOperationDraftFromRecord(draft);
      return (
        <AiInventoryOperationEditor
          draft={normalized}
          readonly={readonly}
          status={status}
          foodOptions={foodOptions}
          ingredientOptions={ingredientOptions}
          onUpdateItem={(index, patch) => {
            const operations = asDraftArray(draft.operations);
            onDraftChange({
              ...draft,
              operations: operations.map((entry, entryIndex) => (
                entryIndex === index ? { ...entry, ...patch } : entry
              )),
            });
          }}
          onRemoveItem={(index) => {
            const operations = asDraftArray(draft.operations);
            if (operations.length <= 1) return;
            onDraftChange({
              ...draft,
              operations: operations.filter((_, entryIndex) => entryIndex !== index),
            });
          }}
        />
      );
    }
    case 'family_memory':
      return (
        <AiFamilyMemoryDraftView
          draft={draft}
          readonly={readonly}
          status={status}
          onDraftChange={onDraftChange}
        />
      );
    default:
      return fallback;
  }
}
