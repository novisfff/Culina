import { useMemo, useState } from 'react';
import type { Food, FoodPlanItem, Member } from '../../../api/types/food';
import type {
  MealLog,
  UpdateMealCompositionPayload,
  UpdateMealLogPayload,
} from '../../../api/types/meal';
import {
  ActionButton,
  FormActions,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../../../components/ui-kit';
import { MealCompositionEditor } from '../../meals/MealCompositionEditor';
import { MealDetailPreview, formatMealDetailSubtitle } from '../../meals/MealDetailPreview';
import { MealEnrichmentModal } from '../../meals/MealEnrichmentModal';
import { MealHistorySurface } from '../../meals/MealHistorySurface';
import { MealLogDeletionDialog } from '../../meals/MealLogDeletionDialog';
import { MealPhotoLightbox } from '../../meals/MealLogEnrichment';
import { useMealLogDeletion, type MealLogDeletionOutcome } from '../../meals/useMealLogDeletion';
import { buildMealTitle, getParticipantMembers } from '../../meals/MealLogWorkspaceModel';

export function EatMealTaskBody(props: {
  mealLog: MealLog;
  foodPlanItems: FoodPlanItem[];
  foods?: Food[];
  members: Member[];
  isUpdatingMeal?: boolean;
  isDeletingMeal?: boolean;
  updateMealLog: (mealLogId: string, payload: UpdateMealLogPayload) => Promise<unknown>;
  deleteMealLog?: (mealLogId: string, expectedRowVersion: number) => Promise<unknown>;
  updateMealComposition?: (mealLogId: string, payload: UpdateMealCompositionPayload) => Promise<MealLog>;
  revertMealRecordOperation?: (operationId: string) => Promise<unknown>;
  revertRecipeCookLog?: (cookLogId: string) => Promise<unknown>;
  onMealDeleted?: (mealLogId: string) => void;
  onNotify?: (notice: { tone: 'success' | 'warning' | 'danger'; title: string; message: string }) => void;
  onClose: () => void;
}) {
  const [isEnrichOpen, setIsEnrichOpen] = useState(false);
  const [isCompositionOpen, setIsCompositionOpen] = useState(false);
  const [activePreviewPhotoId, setActivePreviewPhotoId] = useState<string | null>(null);
  const [compositionFooter, setCompositionFooter] = useState({ busy: false, primaryLabel: '保存这顿' });
  const mealDeletion = useMealLogDeletion();
  const compositionFormId = 'eat-meal-composition-editor-form';
  const isCompositionBusy = Boolean(props.isUpdatingMeal || compositionFooter.busy);
  const participantMembers = useMemo(
    () => getParticipantMembers(props.mealLog, props.members),
    [props.mealLog, props.members],
  );
  const activePreviewPhoto =
    props.mealLog.photos.find((photo) => photo.id === activePreviewPhotoId) ?? null;

  function handleMealDeletionSuccess(outcome: MealLogDeletionOutcome, targetMeal: MealLog) {
    setIsEnrichOpen(false);
    setIsCompositionOpen(false);
    props.onMealDeleted?.(targetMeal.id);
    props.onClose();
    props.onNotify?.({
      tone: 'success',
      title: outcome === 'reverted' ? '已撤回餐食记录' : '已删除餐食记录',
      message:
        outcome === 'reverted'
          ? '已撤回本次记录，关联的库存与餐食计划已同步还原。'
          : '已删除这条餐食记录。',
    });
  }

  return (
    <>
      <WorkspaceOverlayFrame
        rootClassName="eat-task-body-overlay-root"
        historyBackEntry={false}
        onClose={props.onClose}
      >
        <WorkspaceModal
          title="这餐详情"
          description={formatMealDetailSubtitle(props.mealLog)}
          eyebrow="餐食记录"
          className="meal-log-modal meal-log-preview-modal"
          onClose={props.onClose}
          footerInfo={
            <span className="meal-log-preview-footer-hint">
              可在「编辑这顿」中评分、补充备注、上传照片或撤回记录
            </span>
          }
          footerActions={
            <FormActions
              className="meal-log-preview-modal-actions"
              primaryLabel="编辑这顿"
              onPrimary={() => setIsEnrichOpen(true)}
            >
              {props.updateMealComposition ? (
                <ActionButton
                  tone="secondary"
                  type="button"
                  onClick={() => setIsCompositionOpen(true)}
                >
                  调整组合
                </ActionButton>
              ) : null}
            </FormActions>
          }
        >
          <MealHistorySurface
            mode="detail"
            meal={props.mealLog}
            detailContent={
              <MealDetailPreview
                meal={props.mealLog}
                foods={props.foods ?? []}
                participantMembers={participantMembers}
                members={props.members}
                onOpenPhoto={setActivePreviewPhotoId}
                onEditMeal={() => setIsEnrichOpen(true)}
                testId="eat-meal-task-body"
              />
            }
          />
        </WorkspaceModal>
      </WorkspaceOverlayFrame>

      <MealEnrichmentModal
        open={isEnrichOpen}
        meal={props.mealLog}
        members={props.members}
        availableFoods={props.foods}
        isUpdating={Boolean(props.isUpdatingMeal)}
        isDeleting={Boolean(props.isDeletingMeal || mealDeletion.isLoadingCheck)}
        updateMealLog={props.updateMealLog}
        onTriggerDelete={
          props.deleteMealLog
            ? () => {
                void mealDeletion.openCheck(props.mealLog);
              }
            : undefined
        }
        onClose={() => setIsEnrichOpen(false)}
        overlayRootClassName="eat-task-body-overlay-root"
      />

      {isCompositionOpen && props.updateMealComposition ? (
        <WorkspaceOverlayFrame
          rootClassName="eat-task-body-overlay-root"
          closeOnBackdrop={!isCompositionBusy}
          busy={isCompositionBusy}
          onClose={() => {
            if (!isCompositionBusy) setIsCompositionOpen(false);
          }}
        >
          <WorkspaceModal
            title="调整组合"
            description="添加或移除这顿包含的食物"
            className="meal-log-modal meal-log-composition-modal"
            busy={isCompositionBusy}
            onClose={() => {
              if (!isCompositionBusy) setIsCompositionOpen(false);
            }}
            footerActions={
              <FormActions
                className="meal-composition-editor-actions"
                primaryLabel={compositionFooter.primaryLabel}
                primaryType="submit"
                primaryForm={compositionFormId}
                isSubmitting={isCompositionBusy}
                secondaryLabel="取消"
                onSecondary={() => {
                  if (!isCompositionBusy) setIsCompositionOpen(false);
                }}
              />
            }
          >
            <MealCompositionEditor
              formId={compositionFormId}
              meal={props.mealLog}
              availableFoods={props.foods ?? []}
              busy={Boolean(props.isUpdatingMeal)}
              onFooterStateChange={setCompositionFooter}
              onSubmit={(payload) => props.updateMealComposition!(props.mealLog.id, payload)}
              onSaved={() => setIsCompositionOpen(false)}
              onRequestDeleteMeal={
                props.deleteMealLog
                  ? () => {
                      void mealDeletion.openCheck(props.mealLog);
                    }
                  : undefined
              }
              onClose={() => {
                if (!isCompositionBusy) setIsCompositionOpen(false);
              }}
            />
          </WorkspaceModal>
        </WorkspaceOverlayFrame>
      ) : null}

      <MealLogDeletionDialog
        open={mealDeletion.open}
        portal
        meal={mealDeletion.meal}
        check={mealDeletion.check}
        isLoadingCheck={mealDeletion.isLoadingCheck}
        checkError={mealDeletion.checkError}
        isSubmitting={mealDeletion.isSubmitting}
        submittingAction={mealDeletion.submittingAction}
        actionError={mealDeletion.actionError}
        isStaleConflict={mealDeletion.isStaleConflict}
        onConfirmDelete={() =>
          void mealDeletion.confirmDelete({
            deleteMealLog: props.deleteMealLog,
            onSuccess: (outcome, targetMeal) => handleMealDeletionSuccess(outcome, targetMeal),
          })
        }
        onRevertInstead={
          props.revertMealRecordOperation || props.revertRecipeCookLog
            ? (revertKind, operationId) =>
                void mealDeletion.revertInstead(revertKind, operationId, {
                  revertMealRecordOperation: props.revertMealRecordOperation,
                  revertRecipeCookLog: props.revertRecipeCookLog,
                  onSuccess: (outcome, targetMeal) => handleMealDeletionSuccess(outcome, targetMeal),
                })
            : undefined
        }
        onCancel={mealDeletion.close}
      />

      {activePreviewPhoto ? (
        <MealPhotoLightbox
          photo={activePreviewPhoto}
          photos={props.mealLog.photos}
          title={buildMealTitle(props.mealLog)}
          onSelectPhoto={(nextPhoto) => setActivePreviewPhotoId(nextPhoto.id)}
          onClose={() => setActivePreviewPhotoId(null)}
        />
      ) : null}
    </>
  );
}

export default EatMealTaskBody;
