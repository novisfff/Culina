import type { ComponentProps } from 'react';
import { RecipeDraftDialog } from '../recipes/RecipeDraftDialog';
import { FoodWorkspaceEditorOverlay, type FoodWorkspaceEditorOverlayProps } from './FoodWorkspaceEditorOverlay';
import { FoodWorkspaceRecipeEditorOverlay } from './FoodWorkspaceRecipeEditorOverlay';

export type FoodWorkspaceEditorSurfaceProps = {
  editor: FoodWorkspaceEditorOverlayProps;
  recipeEditor: ComponentProps<typeof FoodWorkspaceRecipeEditorOverlay> | null;
  recipeDraftDialog?: ComponentProps<typeof RecipeDraftDialog> | null;
};

export function FoodWorkspaceEditorSurface({
  editor,
  recipeEditor,
  recipeDraftDialog,
}: FoodWorkspaceEditorSurfaceProps) {
  return (
    <>
      <FoodWorkspaceEditorOverlay {...editor} />
      {recipeEditor ? <FoodWorkspaceRecipeEditorOverlay {...recipeEditor} /> : null}
      {recipeDraftDialog ? <RecipeDraftDialog {...recipeDraftDialog} /> : null}
    </>
  );
}
