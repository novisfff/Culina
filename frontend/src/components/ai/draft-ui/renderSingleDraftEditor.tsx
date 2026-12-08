import type { ReactNode } from 'react';
import type { Ingredient } from '../../../api/types';
import type { AiResourceOption, AiResourceOptionLoader } from '../AiApprovalFields';
import { AiInventoryIntakeApproval } from '../AiInventoryIntakeApproval';
import { AiInventoryOperationEditor } from '../AiInventoryOperationEditor';
import { inventoryOperationDraftFromRecord } from '../aiInventoryOperationDraftModel';
import { asDraftArray, asText } from '../aiDraftValueUtils';
import {
  AiIngredientTrackingTransitionApproval,
  AiMealCompositionCorrectionApproval,
} from '../AiSpecializedApprovalEditors';
import { AiFamilyMemoryDraftView } from './views/AiFamilyMemoryDraftView';
import { AiFoodProfileDraftView } from './views/AiFoodProfileDraftView';
import { AiGeneratedRecipeDraftView } from './views/AiGeneratedRecipeDraftView';
import { AiIngredientProfileDraftView } from './views/AiIngredientProfileDraftView';
import { AiMealLogDraftView } from './views/AiMealLogDraftView';
import { AiMealPlanDraftView } from './views/AiMealPlanDraftView';
import { AiRecipeCookDraftView } from './views/AiRecipeCookDraftView';
import { AiRecipeOperationDraftView } from './views/AiRecipeOperationDraftView';
import { AiShoppingListDraftView } from './views/AiShoppingListDraftView';
import { recipeDraftFromRecord } from './views/aiRecipeDraftViewModel';

export type SingleDraftEditorContext = {
  draftType: string;
  draft: Record<string, unknown>;
  readonly: boolean;
  status: string;
  foodOptions: readonly AiResourceOption[];
  foodCategoryOptions: Array<{ value: string; label: string; description?: string }>;
  ingredientOptions: readonly AiResourceOption[];
  ingredients: readonly Ingredient[];
  onDraftChange: (next: Record<string, unknown>) => void;
  onLoadResourceOptions: AiResourceOptionLoader;
  recipeCookSchemaVersion?: 'recipe_cook_operation.v1' | 'recipe_cook_operation.v2' | 'unknown';
  recipeCookRequiresRegeneration?: boolean;
  allowFlatRecipeDraft?: boolean;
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
  onDraftChange,
  onLoadResourceOptions,
  recipeCookSchemaVersion,
  recipeCookRequiresRegeneration,
  allowFlatRecipeDraft = false,
  fallback = null,
}: SingleDraftEditorContext): ReactNode {
  switch (draftType) {
    case 'recipe': {
      if (allowFlatRecipeDraft) {
        const action = asText(draft.action);
        const isFlatRecipeDraft = !action && asText(draft.schemaVersion) !== 'recipe_operation.v1';
        if (isFlatRecipeDraft) {
          const flatRecipe = recipeDraftFromRecord(draft);
          return (
            <AiGeneratedRecipeDraftView
              recipe={flatRecipe}
              readonly={readonly}
              status={status}
              ingredients={ingredients}
              ingredientOptions={ingredientOptions}
              onRecipeChange={(next) => {
                onDraftChange({
                  ...draft,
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
              }}
              onLoadResourceOptions={onLoadResourceOptions}
            />
          );
        }
      }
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
    }
    case 'recipe_cook': {
      const rawSchemaVersion = asText(draft.schemaVersion);
      const resolvedSchemaVersion = recipeCookSchemaVersion ?? (
        rawSchemaVersion === 'recipe_cook_operation.v1' || rawSchemaVersion === 'recipe_cook_operation.v2'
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
    case 'ingredient_profile':
      if (asText(draft.action) === 'transition_tracking_mode') {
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
