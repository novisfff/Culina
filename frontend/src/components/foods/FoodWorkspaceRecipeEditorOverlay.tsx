import { useId, useState, type ComponentProps } from 'react';
import { FoodRecipeEditorDialog } from './FoodRecipeEditorDialog';
import {
  buildRecipeEditorModalChrome,
  RecipeEditorView,
} from '../recipes/RecipeEditorView';

type FoodWorkspaceRecipeEditorOverlayProps = {
  dialog: Omit<ComponentProps<typeof FoodRecipeEditorDialog>, 'children'>;
  view: ComponentProps<typeof RecipeEditorView>;
};

/** Recipe editor route boundary; the workspace supplies state and typed actions. */
export function FoodWorkspaceRecipeEditorOverlay({
  dialog,
  view,
}: FoodWorkspaceRecipeEditorOverlayProps) {
  const titleId = useId();
  const [isUploadingStepImages, setIsUploadingStepImages] = useState(false);
  const formId = 'food-recipe-editor-form';
  const modalChrome = buildRecipeEditorModalChrome(view, {
    titleId,
    formId,
    title: dialog.isEditing ? '编辑菜谱和用料' : '添加菜谱和用料',
    fallbackTitle: dialog.currentRecipeTitle,
    isSaving: dialog.isSaving,
    isUploadingStepImages,
    onCancel: dialog.onClose,
  });

  return (
    <FoodRecipeEditorDialog
      {...dialog}
      titleId={titleId}
      headerContent={modalChrome.headerContent}
      footerInfo={modalChrome.footerInfo}
      footerActions={modalChrome.footerActions}
    >
      <RecipeEditorView
        {...view}
        formId={formId}
        embeddedInModal
        onStepUploadingChange={setIsUploadingStepImages}
      />
    </FoodRecipeEditorDialog>
  );
}
