import type { ComponentProps } from 'react';
import { ActionButton, FormActions, OperationLoadingOverlay, WorkspaceModal, WorkspaceOverlayFrame } from '../ui-kit';
import { IngredientEditorView } from './IngredientEditorView';
import { IngredientWorkspaceIcon, type IngredientWorkspaceIconName } from './IngredientWorkspaceIcon';
import { IngredientStorageIcon } from './IngredientStorageOverviewCard';
import { useIngredientEditorState } from './useIngredientEditorState';

type EditorProps = ComponentProps<typeof IngredientEditorView>;
type EditorState = ReturnType<typeof useIngredientEditorState>;

export type IngredientWorkspaceEditorOverlayProps = {
  open: boolean;
  activePanelBackLabel: string;
  ingredientForm: EditorProps['ingredientForm'];
  setIngredientForm: EditorProps['setIngredientForm'];
  editorState: EditorState;
  isCreatingIngredient?: boolean;
  isUpdatingIngredient?: boolean;
  isDeletingIngredient?: boolean;
  onTriggerDelete?: () => void;
  onClose: () => void;
};

/** Owns the editor modal and maps editor controller state to its field view. */
export function IngredientWorkspaceEditorOverlay(props: IngredientWorkspaceEditorOverlayProps) {
  if (!props.open) return null;
  const editor = props.editorState;
  const isSaving = Boolean(props.isCreatingIngredient || props.isUpdatingIngredient);
  const isGeneratingImage = Boolean(editor.ingredientImageComposer.state.isGenerating);
  const isSubmitting = Boolean(isSaving || isGeneratingImage || props.isDeletingIngredient);
  const editorFormId = 'ingredient-editor-modal-form';
  const renderIcon = (name: string) => <IngredientWorkspaceIcon name={name as IngredientWorkspaceIconName} />;

  const trimmedName = props.ingredientForm.name.trim();
  const categoryLabel = props.ingredientForm.category.trim() || '未分类';
  const storageLabel = props.ingredientForm.defaultStorage.trim() || '未设位置';
  const unitLabel = editor.trimmedIngredientUnit || '个';
  const footerSummary = trimmedName
    ? `${categoryLabel} · ${storageLabel} · ${
        props.ingredientForm.quantityTrackingMode === 'not_track_quantity'
          ? '仅记有无'
          : `按「${unitLabel}」计数量`
      }`
    : '输入食材名称后即可保存或加入库存';

  return (
    <WorkspaceOverlayFrame
      rootClassName="ingredient-workspace-overlay-root"
      closeOnBackdrop={!isSubmitting}
      busy={isSubmitting}
      onClose={props.onClose}
    >
      <WorkspaceModal
        title={editor.isEditingIngredient ? '编辑食材' : '新增食材'}
        description={editor.isEditingIngredient ? '调整名称、分类、默认规则和图片后即可保存。' : '填好基础信息就能保存，也可顺手加入库存。'}
        eyebrow="食材信息"
        size="large"
        className="ingredient-editor-modal"
        closeLabel="关闭"
        busy={isSubmitting}
        onClose={props.onClose}
        footerInfo={
          <span className="ingredients-editor-footer-summary">
            <span
              className={trimmedName ? 'ingredients-editor-footer-dot' : 'ingredients-editor-footer-dot is-muted'}
              aria-hidden="true"
            />
            <span>{footerSummary}</span>
          </span>
        }
        footerActions={
          <FormActions
            className="ingredients-editor-modal-actions"
            primaryLabel={editor.isEditingIngredient ? '保存修改并加入库存' : '保存并加入库存'}
            primaryType="submit"
            primaryForm={editorFormId}
            primaryDisabled={!editor.createCanSubmit || isSubmitting}
            isSubmitting={isSubmitting}
            submittingLabel={isGeneratingImage && !isSaving ? '生成图片中…' : '保存中…'}
            secondaryLabel="取消"
            onSecondary={props.onClose}
          >
            <ActionButton
              tone="secondary"
              type="button"
              disabled={!editor.createCanSubmit || isSubmitting}
              onClick={() => void editor.submitIngredient(false)}
            >
              {editor.isEditingIngredient ? '仅保存修改' : '仅保存信息'}
            </ActionButton>
          </FormActions>
        }
      >
        <div
          className={['ui-operation-loading-host', isSubmitting ? 'is-busy' : ''].filter(Boolean).join(' ')}
          aria-busy={isSubmitting}
        >
          <OperationLoadingOverlay
            active={isSubmitting}
            title={
              isGeneratingImage && !isSaving
                ? '正在生成食材图片'
                : editor.isEditingIngredient
                  ? '正在保存食材修改'
                  : '正在保存食材信息'
            }
          />
          <IngredientEditorView
            embedded
            formId={editorFormId}
            hideInlineFooter
            activePanelBackLabel={props.activePanelBackLabel}
            isEditingIngredient={editor.isEditingIngredient}
            ingredientForm={props.ingredientForm}
            setIngredientForm={props.setIngredientForm}
            ingredientVisibleCategoryPresets={editor.ingredientVisibleCategoryPresets}
            ingredientCategoryIsVisiblePreset={editor.ingredientCategoryIsVisiblePreset}
            showIngredientCategoryCustomInput={editor.showIngredientCategoryCustomInput}
            setIngredientCustomCategoryOpen={editor.setIngredientCustomCategoryOpen}
            applyIngredientCategoryPreset={editor.applyIngredientCategoryPreset}
            ingredientUnitAdvancedOpen={editor.ingredientUnitAdvancedOpen}
            setIngredientUnitAdvancedOpen={editor.setIngredientUnitAdvancedOpen}
            ingredientUnitOptions={editor.ingredientUnitOptions}
            ingredientUsesCustomUnit={editor.ingredientUsesCustomUnit}
            ingredientUsesCustomStorage={editor.ingredientUsesCustomStorage}
            trimmedIngredientUnit={editor.trimmedIngredientUnit}
            ingredientDefaultExpiryRangeValue={editor.ingredientDefaultExpiryRangeValue}
            ingredientLowStockEnabled={editor.ingredientLowStockEnabled}
            ingredientLowStockValue={editor.ingredientLowStockValue}
            ingredientLowStockStep={editor.ingredientLowStockStep}
            ingredientLowStockQuickValues={editor.ingredientLowStockQuickValues}
            ingredientPreviewImage={editor.ingredientPreviewImage}
            createSummaryItems={editor.createSummaryItems}
            createChecklistItems={editor.createChecklistItems}
            createCanSubmit={editor.createCanSubmit}
            ingredientImageState={editor.ingredientImageComposer.state}
            trackingTransitionDraft={editor.trackingTransitionDraft}
            trackingTransitionBusy={editor.trackingTransitionBusy}
            trackingTransitionError={editor.trackingTransitionError}
            onCancelTrackingTransition={editor.cancelTrackingTransition}
            onUpdatePresenceResolution={editor.updatePresenceResolution}
            onUpdateExactResolution={editor.updateExactResolution}
            onConfirmTrackingTransition={() => void editor.confirmTrackingTransition()}
            onUploadImage={(files) => void editor.ingredientImageComposer.upload(files)}
            onGenerateImage={(mode) => void editor.ingredientImageComposer.generate(mode)}
            onResetImage={editor.ingredientImageComposer.reset}
            onSubmit={editor.handleCreateSubmit}
            onSaveWithoutRestock={() => void editor.submitIngredient(false)}
            onBack={props.onClose}
            onTriggerDelete={props.onTriggerDelete}
            isCreatingIngredient={props.isCreatingIngredient}
            isUpdatingIngredient={props.isUpdatingIngredient}
            isDeletingIngredient={props.isDeletingIngredient}
            renderIcon={renderIcon}
            renderStorageIcon={(storage) => <IngredientStorageIcon storage={storage} />}
          />
        </div>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
