import type { ReactNode } from 'react';
import { WorkspaceModal, WorkspaceOverlayFrame } from '../ui-kit';

type FoodRecipeEditorDialogProps = {
  children: ReactNode;
  currentRecipeTitle?: string | null;
  isEditing: boolean;
  isSaving?: boolean;
  closeOnBackdrop?: boolean;
  portal?: boolean;
  titleId?: string;
  headerContent?: ReactNode;
  footerInfo?: ReactNode;
  footerActions?: ReactNode;
  onClose: () => void;
};

export function FoodRecipeEditorDialog(props: FoodRecipeEditorDialogProps) {
  const isSaving = Boolean(props.isSaving);
  const closeOnBackdrop = props.closeOnBackdrop ?? !isSaving;

  function closeIfAllowed() {
    if (!isSaving) {
      props.onClose();
    }
  }

  return (
    <WorkspaceOverlayFrame
      portal={props.portal}
      rootClassName="food-workspace-overlay-root"
      busy={isSaving}
      onClose={closeIfAllowed}
      closeOnBackdrop={closeOnBackdrop}
    >
      <WorkspaceModal
        size="large"
        title={props.isEditing ? '编辑菜谱和用料' : '添加菜谱和用料'}
        titleId={props.titleId}
        description={props.currentRecipeTitle ? `正在编辑「${props.currentRecipeTitle}」` : '保存后会自动在食物库中生成对应的家常菜信息。'}
        eyebrow="家常菜谱"
        headerContent={props.headerContent}
        footerInfo={props.footerInfo}
        footerActions={props.footerActions}
        className="food-recipe-editor-modal"
        closeLabel="关闭"
        busy={isSaving}
        onClose={closeIfAllowed}
      >
        {props.children}
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
