import type { ComponentProps } from 'react';
import { FoodWorkspaceEditorOverlay, type FoodWorkspaceEditorOverlayProps } from './FoodWorkspaceEditorOverlay';
import { FoodWorkspaceRecipeEditorOverlay } from './FoodWorkspaceRecipeEditorOverlay';

export type FoodWorkspaceEditorSurfaceProps = {
  editor: FoodWorkspaceEditorOverlayProps;
  recipeEditor: ComponentProps<typeof FoodWorkspaceRecipeEditorOverlay> | null;
};

export function FoodWorkspaceEditorSurface({ editor, recipeEditor }: FoodWorkspaceEditorSurfaceProps) {
  return (
    <>
      <FoodWorkspaceEditorOverlay {...editor} />
      {recipeEditor ? <FoodWorkspaceRecipeEditorOverlay {...recipeEditor} /> : null}
    </>
  );
}
