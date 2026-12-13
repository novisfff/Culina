import type {
  FoodRecipeDeletionCheck,
  IngredientDeletionCheck,
} from '../../api/types';
import {
  ActionButton,
  Badge,
  ConfirmDialog,
  FormActions,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../../components/ui-kit';
import {
  buildFoodRecipeBlockerRows,
  buildFoodRecipeHistoryChips,
  buildIngredientBlockerRows,
  buildIngredientHistoryChips,
  isIngredientDeletionCheck,
} from './deletionErrorHelper';

export type SmartEntityDeletionDialogProps = {
  open: boolean;
  entityLabel: '食物' | '菜谱' | '食材';
  entityName: string;
  linkedRecipeNotice?: boolean;
  check: FoodRecipeDeletionCheck | IngredientDeletionCheck | null;
  isLoadingCheck?: boolean;
  checkError?: string | null;
  isSubmitting?: boolean;
  actionError?: string | null;
  isStaleConflict?: boolean;
  portal?: boolean;
  onConfirmHardDelete: () => void;
  onConfirmArchive?: () => void;
  onCancel: () => void;
};

export function SmartEntityDeletionDialog(props: SmartEntityDeletionDialogProps) {
  if (!props.open) return null;

  const isBusy = Boolean(props.isLoadingCheck || props.isSubmitting);
  const closeIfAllowed = () => {
    if (!isBusy) props.onCancel();
  };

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
          title={`检查「${props.entityName}」关联记录`}
          description="正在核对在库库存、购物清单和家庭历史记录，请稍候…"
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
          title={`暂时无法检查「${props.entityName}」`}
          description={props.checkError ?? '加载关联记录失败，请稍后重试。'}
          onClose={closeIfAllowed}
          footerActions={
            <FormActions
              primaryLabel="我知道了"
              onPrimary={closeIfAllowed}
            />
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
          title={`「${props.entityName}」状态已更新`}
          description={props.actionError ?? '这条记录刚刚发生了变更，已刷新最新状态，请关闭后重新确认。'}
          onClose={closeIfAllowed}
          footerActions={
            <FormActions
              primaryLabel="关闭并查看最新状态"
              onPrimary={closeIfAllowed}
            />
          }
        >
          <div />
        </WorkspaceModal>
      </WorkspaceOverlayFrame>
    );
  }

  const check = props.check;
  const isIngredient = isIngredientDeletionCheck(check);
  const historyChips = isIngredient
    ? buildIngredientHistoryChips(check)
    : buildFoodRecipeHistoryChips(check);
  const blockerRows = isIngredient
    ? buildIngredientBlockerRows(check)
    : buildFoodRecipeBlockerRows(check);

  if (check.recommended_action === 'hard_delete') {
    const syncNote =
      !isIngredient && (props.linkedRecipeNotice || check.managed_by_recipe_id)
        ? '，关联的自做菜谱与食物将一并删除'
        : '';
    return (
      <ConfirmDialog
        open
        tone="danger"
        portal={props.portal}
        title={`彻底删除「${props.entityName}」？`}
        description={
          <div className="ui-deletion-dialog-body">
            <p>
              该{props.entityLabel}没有任何历史记录、库存批次或待购清单引用。彻底删除后
              <strong>无法恢复</strong>
              {syncNote}。
            </p>
            {props.actionError ? (
              <p className="ui-danger-zone-error" role="alert">
                {props.actionError}
              </p>
            ) : null}
          </div>
        }
        confirmLabel={props.isSubmitting ? '删除中…' : '确认彻底删除'}
        cancelLabel="取消"
        isSubmitting={Boolean(props.isSubmitting)}
        onConfirm={props.onConfirmHardDelete}
        onCancel={closeIfAllowed}
      />
    );
  }

  if (check.recommended_action === 'archive' && props.onConfirmArchive) {
    return (
      <ConfirmDialog
        open
        tone="primary"
        portal={props.portal}
        title={`「${props.entityName}」有家庭历史记录，建议改用归档`}
        description={
          <div className="ui-deletion-dialog-body">
            <p>
              直接彻底删除会破坏家庭过往记录。选择「归档隐藏」后，它不会再出现在默认列表和日常推荐中，
              <strong>历史记录完整保留，且随时可在「我的家庭 → 已归档条目」中恢复</strong>。
            </p>
            {historyChips.length > 0 ? (
              <div className="ui-deletion-chip-row">
                {historyChips.map((chip) => (
                  <Badge key={chip}>{chip}</Badge>
                ))}
              </div>
            ) : null}
            {props.actionError ? (
              <p className="ui-danger-zone-error" role="alert">
                {props.actionError}
              </p>
            ) : null}
          </div>
        }
        confirmLabel={props.isSubmitting ? '归档中…' : '改用归档隐藏'}
        cancelLabel="先留着"
        isSubmitting={Boolean(props.isSubmitting)}
        onConfirm={props.onConfirmArchive}
        onCancel={closeIfAllowed}
      />
    );
  }

  // Blocked (active stock/shopping/plans OR already archived with history refs)
  const isArchivedWithHistory = check.is_archived && blockerRows.length === 0;
  return (
    <WorkspaceOverlayFrame
      busy={Boolean(props.isSubmitting)}
      closeOnBackdrop={!props.isSubmitting}
      portal={props.portal}
      onClose={closeIfAllowed}
    >
      <WorkspaceModal
        size="small"
        title={
          isArchivedWithHistory
            ? `「${props.entityName}」有历史引用，暂不可彻底删除`
            : `暂时无法删除或归档「${props.entityName}」`
        }
        onClose={closeIfAllowed}
        footerActions={
          <ActionButton tone="primary" type="button" onClick={closeIfAllowed}>
            我知道了
          </ActionButton>
        }
      >
        <div className="ui-deletion-dialog-body">
          <p>
            {check.reason ||
              (isArchivedWithHistory
                ? '该条目已处于归档隐藏状态，不会干扰日常列表；因仍存在历史记录引用暂不允许彻底删除。'
                : '检测到进行中的厨房事项，请先处理后再操作：')}
          </p>
          {blockerRows.length > 0 ? (
            <div className="ui-deletion-blocker-list">
              {blockerRows.map((row) => (
                <div
                  key={row.label}
                  className={['ui-deletion-blocker-row', `is-${row.tone}`].join(' ')}
                >
                  <strong>{row.label}</strong>
                  <span>{row.detail}</span>
                </div>
              ))}
            </div>
          ) : null}
          {isArchivedWithHistory && historyChips.length > 0 ? (
            <div className="ui-deletion-chip-row">
              {historyChips.map((chip) => (
                <Badge key={chip}>{chip}</Badge>
              ))}
            </div>
          ) : null}
          {props.actionError ? (
            <p className="ui-danger-zone-error" role="alert">
              {props.actionError}
            </p>
          ) : null}
        </div>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
