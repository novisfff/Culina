import type { MealLog, MealLogDeletionCheck } from '../../api/types';
import {
  ActionButton,
  ConfirmDialog,
  FormActions,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../../components/ui-kit';
import { formatDate, MEAL_TYPE_LABELS } from '../../lib/ui';

export type MealLogDeletionDialogProps = {
  open: boolean;
  meal: MealLog | null;
  check: MealLogDeletionCheck | null;
  isLoadingCheck?: boolean;
  checkError?: string | null;
  isSubmitting?: boolean;
  submittingAction?: 'delete' | 'revert' | null;
  actionError?: string | null;
  isStaleConflict?: boolean;
  portal?: boolean;
  onConfirmDelete: () => void;
  onRevertInstead?: (revertKind: 'meal_record' | 'recipe_cook', operationId: string) => void;
  onCancel: () => void;
};

export function MealLogDeletionDialog(props: MealLogDeletionDialogProps) {
  if (!props.open || !props.meal) return null;

  const isBusy = Boolean(props.isLoadingCheck || props.isSubmitting);
  const closeIfAllowed = () => {
    if (!isBusy) props.onCancel();
  };
  const mealLabel = `${formatDate(props.meal.date)} ${MEAL_TYPE_LABELS[props.meal.meal_type]}`;

  if (props.isLoadingCheck || (!props.check && !props.checkError)) {
    return (
      <WorkspaceOverlayFrame
        busy
        closeOnBackdrop={false}
        portal={props.portal}
        onClose={closeIfAllowed}
      >
        <WorkspaceModal
          size="small"
          title="检查这顿餐食的关联记录"
          description="正在确认是否仍在 1 小时可撤回窗口、以及关联的餐食计划与照片，请稍候…"
          busy
          onClose={closeIfAllowed}
        >
          <div className="ui-deletion-loading">正在检查…</div>
        </WorkspaceModal>
      </WorkspaceOverlayFrame>
    );
  }

  if (props.checkError || !props.check) {
    return (
      <WorkspaceOverlayFrame
        busy={false}
        closeOnBackdrop
        portal={props.portal}
        onClose={closeIfAllowed}
      >
        <WorkspaceModal
          size="small"
          title="暂时无法检查餐食记录"
          description={props.checkError ?? '加载关联状态失败，请稍后重试。'}
          onClose={closeIfAllowed}
          footerActions={
            <FormActions primaryLabel="我知道了" onPrimary={closeIfAllowed} />
          }
        >
          <div />
        </WorkspaceModal>
      </WorkspaceOverlayFrame>
    );
  }

  if (props.isStaleConflict) {
    return (
      <WorkspaceOverlayFrame
        busy={false}
        closeOnBackdrop
        portal={props.portal}
        onClose={closeIfAllowed}
      >
        <WorkspaceModal
          size="small"
          title="这条餐食记录已更新"
          description={props.actionError ?? '餐食记录刚刚发生了变更，已刷新最新数据，请关闭后重新确认。'}
          onClose={closeIfAllowed}
          footerActions={
            <FormActions primaryLabel="关闭并查看最新状态" onPrimary={closeIfAllowed} />
          }
        >
          <div />
        </WorkspaceModal>
      </WorkspaceOverlayFrame>
    );
  }

  const check = props.check;
  const isReverting = props.submittingAction === 'revert';
  const isDeleting =
    props.submittingAction === 'delete' || (Boolean(props.isSubmitting) && !isReverting);
  const canRevertInstead = Boolean(
    check.has_active_revert_operation &&
      check.revert_operation_id &&
      check.revert_kind &&
      props.onRevertInstead,
  );

  return (
    <ConfirmDialog
      open
      tone="danger"
      portal={props.portal}
      title={`删除「${mealLabel}」记录？`}
      description={
        <div className="ui-deletion-dialog-body">
          {check.has_active_revert_operation ? (
            <div className="ui-deletion-revert-banner" role="note">
              <strong className="ui-deletion-revert-banner-title">
                这顿饭仍在 1 小时可撤回窗口内
              </strong>
              <p className="ui-deletion-revert-banner-copy">
                直接删除记录不会退回已扣减的库存；如果是刚刚记错，建议改用「撤回」同步还原库存与关联计划。
              </p>
              {canRevertInstead ? (
                <div className="ui-deletion-revert-banner-actions">
                  <ActionButton
                    tone="secondary"
                    type="button"
                    disabled={Boolean(props.isSubmitting)}
                    onClick={() =>
                      props.onRevertInstead?.(check.revert_kind!, check.revert_operation_id!)
                    }
                  >
                    {isReverting
                      ? '正在撤回…'
                      : check.revert_kind === 'recipe_cook'
                        ? '改用撤回做菜（同步退回库存）'
                        : '改用撤回记录'}
                  </ActionButton>
                </div>
              ) : null}
            </div>
          ) : null}

          <ul className="ui-deletion-impact-list">
            <li>包含 {check.food_count} 道食物记录，删除后无法恢复。</li>
            {check.linked_plan_count > 0 ? (
              <li>关联的 {check.linked_plan_count} 条已完成餐食计划将自动还原为「待完成」。</li>
            ) : null}
            {check.photo_count > 0 ? (
              <li>关联的 {check.photo_count} 张餐食照片将一并解绑清理。</li>
            ) : null}
            {check.linked_cook_log_count > 0 ? (
              <li>关联的 {check.linked_cook_log_count} 条做菜记录保留在菜谱历史中。</li>
            ) : null}
            <li>直接删除不会自动退回已扣减的食材或成品库存。</li>
          </ul>

          {props.actionError ? (
            <p className="ui-danger-zone-error" role="alert">
              {props.actionError}
            </p>
          ) : null}
        </div>
      }
      confirmLabel={isDeleting ? '删除中…' : '确认删除记录'}
      cancelLabel="取消"
      isSubmitting={Boolean(props.isSubmitting)}
      onConfirm={props.onConfirmDelete}
      onCancel={closeIfAllowed}
    />
  );
}
