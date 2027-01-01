import { useEffect, useState } from 'react';
import type { Food, FoodPlanItem, MealLog, Member, RecordMealResponse, RevertMealRecordResponse, UpdateMealLogPayload } from '../../api/types/meal';
import { FormActions, OperationLoadingOverlay, WorkspaceModal, WorkspaceOverlayFrame } from '../../components/ui-kit';
import { MEAL_TYPE_LABELS } from '../../lib/ui';
import { MealEnrichmentForm } from './MealLogEnrichment';
import type { MealComposerFoodType } from './MealComposerModel';
import { EntityDeletionDangerZone } from '../deletion/EntityDeletionDangerZone';

export type MealEnrichmentModalProps = {
  open: boolean;
  meal: MealLog | null;
  members: Member[];
  isUpdating: boolean;
  updateMealLog: (mealLogId: string, payload: UpdateMealLogPayload) => Promise<unknown>;
  onClose: () => void;
  requireMeaningfulInput?: boolean;
  onInvalidSave?: () => void;
  overlayRootClassName?: string;
  formId?: string;
  title?: string;
  description?: string;
  primaryLabel?: string;
  pendingPlanItems?: FoodPlanItem[];
  availableFoods?: Food[];
  onRecordPlanItem?: (item: FoodPlanItem) => Promise<RecordMealResponse>;
  onAddExistingFood?: (food: Food) => Promise<RecordMealResponse>;
  onCreateFood?: (input: { name: string; type: MealComposerFoodType }) => Promise<RecordMealResponse>;
  onRevertRecord?: (operationId: string) => Promise<RevertMealRecordResponse>;
  onMealChanged?: (meal: MealLog) => void;
  onTriggerDelete?: () => void;
  isDeleting?: boolean;
};

export function MealEnrichmentModal(props: MealEnrichmentModalProps) {
  const [formBusy, setFormBusy] = useState({ saving: false, uploadingPhotos: false });

  useEffect(() => {
    if (!props.open || !props.meal) {
      setFormBusy({ saving: false, uploadingPhotos: false });
    }
  }, [props.open, props.meal?.id]);

  if (!props.open || !props.meal) {
    return null;
  }

  const formId = props.formId ?? 'meal-log-enrichment-overlay-form';
  const isSaving = props.isUpdating || formBusy.saving;
  const isUploadingPhotos = formBusy.uploadingPhotos;
  const isBusy = isSaving || isUploadingPhotos || Boolean(props.isDeleting);
  const closeIfAllowed = () => {
    if (!isBusy) {
      props.onClose();
    }
  };

  return (
    <WorkspaceOverlayFrame
      rootClassName={props.overlayRootClassName}
      closeOnBackdrop={!isBusy}
      busy={isBusy}
      onClose={closeIfAllowed}
    >
      <WorkspaceModal
        size="large"
        title={props.title ?? `评价这顿${MEAL_TYPE_LABELS[props.meal.meal_type]}`}
        description={props.description ?? '评分针对整餐；每项食物的评分会作为家人共享的感受记录。'}
        className="meal-log-modal meal-log-enrich-modal"
        closeAriaLabel="关闭"
        onClose={closeIfAllowed}
        busy={isBusy}
        footerInfo={
          <span className="meal-enrichment-modal-note">
            <svg
              className="meal-enrichment-modal-note-icon"
              viewBox="0 0 24 24"
              aria-hidden="true"
              focusable="false"
            >
              <circle cx="12" cy="12" r="9" />
              <path d="M12 11v5M12 8h.01" />
            </svg>
            <span>餐食已经记录；关闭此处不会撤销这顿饭。</span>
          </span>
        }
        footerActions={
          <FormActions
            primaryLabel={props.primaryLabel ?? '保存'}
            primaryType="submit"
            primaryForm={formId}
            isSubmitting={isBusy}
            submittingLabel={isUploadingPhotos && !isSaving ? '上传照片中…' : '正在保存…'}
            secondaryLabel="稍后再说"
            onSecondary={closeIfAllowed}
          />
        }
      >
        <div
          className={['ui-operation-loading-host', isBusy ? 'is-busy' : ''].filter(Boolean).join(' ')}
          aria-busy={isBusy}
        >
          <OperationLoadingOverlay
            active={isBusy}
            title={isUploadingPhotos && !isSaving ? '正在上传照片' : '正在保存餐食记录'}
          />
          <MealEnrichmentForm
            formId={formId}
            meal={props.meal}
            members={props.members}
            isUpdating={props.isUpdating}
            updateMealLog={props.updateMealLog}
            requireMeaningfulInput={props.requireMeaningfulInput}
            onInvalidSave={props.onInvalidSave}
            onSaved={props.onClose}
            onBusyStateChange={setFormBusy}
            pendingPlanItems={props.pendingPlanItems}
            availableFoods={props.availableFoods}
            onRecordPlanItem={props.onRecordPlanItem}
            onAddExistingFood={props.onAddExistingFood}
            onCreateFood={props.onCreateFood}
            onRevertRecord={props.onRevertRecord}
            onMealChanged={props.onMealChanged}
          />
          {props.onTriggerDelete ? (
            <EntityDeletionDangerZone
              title="删除这顿餐食记录"
              description="删除整条记录并解绑餐食照片；若关联已完成计划将还原为待完成，已扣减库存不自动退回。"
              actionLabel="删除这顿记录"
              disabled={isBusy}
              isLoading={Boolean(props.isDeleting)}
              onTrigger={props.onTriggerDelete}
            />
          ) : null}
        </div>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
