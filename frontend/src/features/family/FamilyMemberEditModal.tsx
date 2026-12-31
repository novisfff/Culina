import { useEffect, useState, type FormEventHandler } from 'react';
import type { Member, ResetMemberPasswordResponse } from '../../api/types/shell';
import {
  ActionButton,
  Avatar,
  ConfirmDialog,
  FormActions,
  StatusBadge,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../../components/ui-kit';
import type { MemberEditFormState } from './FamilyAccountModals';

type MemberLifecyclePendingAction =
  | 'disable'
  | 'enable'
  | 'remove'
  | 'transfer'
  | 'reset-password'
  | null;

export function MemberEditModal(props: {
  member: Member;
  currentUserId?: string | null;
  form: MemberEditFormState;
  isSubmitting: boolean;
  validationError?: string | null;
  isLifecycleBusy?: boolean;
  lifecycleError?: string | null;
  resetPasswordResult?: ResetMemberPasswordResponse | null;
  onChange: (form: MemberEditFormState) => void;
  onSubmit: FormEventHandler<HTMLFormElement>;
  onDisableMember?: (memberId: string) => Promise<void> | void;
  onEnableMember?: (memberId: string) => Promise<void> | void;
  onRemoveMember?: (memberId: string) => Promise<void> | void;
  onTransferOwnership?: (memberId: string) => Promise<void> | void;
  onResetMemberPassword?: (memberId: string, newPassword?: string) => Promise<boolean | void> | boolean | void;
  onClose: () => void;
}) {
  const memberEditFormId = 'family-member-edit-form';
  const errorId = 'member-edit-form-error';
  const [customTempPassword, setCustomTempPassword] = useState('');
  const [copyFeedback, setCopyFeedback] = useState<string | null>(null);
  const [pendingAction, setPendingAction] = useState<MemberLifecyclePendingAction>(null);
  const isLifecycleBusy = Boolean(props.isLifecycleBusy);
  const isBusy = props.isSubmitting || isLifecycleBusy;
  const isSelf = Boolean(props.currentUserId && props.member.id === props.currentUserId);
  const isDisabledMember = props.member.status === 'disabled';
  const isActiveNonOwner = props.member.status === 'active' && props.member.role !== 'Owner';
  const showLifecycleControls = !isSelf && Boolean(
    props.onDisableMember
    || props.onEnableMember
    || props.onRemoveMember
    || props.onTransferOwnership
    || props.onResetMemberPassword,
  );
  const activeResetResult = props.resetPasswordResult?.member.id === props.member.id
    ? props.resetPasswordResult
    : null;

  useEffect(() => {
    setCustomTempPassword('');
    setCopyFeedback(null);
    setPendingAction(null);
  }, [props.member.id]);

  const closeIfAllowed = () => {
    if (!isBusy) {
      props.onClose();
    }
  };

  async function handleCopyTempPassword(password: string) {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(password);
        setCopyFeedback('已复制到剪贴板');
        return;
      }
      setCopyFeedback('当前浏览器不支持自动复制，请手动复制');
    } catch {
      setCopyFeedback('复制失败，请手动选中临时密码复制');
    }
  }

  async function handleConfirmLifecycleAction() {
    if (!pendingAction) return;
    const action = pendingAction;
    try {
      if (action === 'disable') {
        await props.onDisableMember?.(props.member.id);
      } else if (action === 'enable') {
        await props.onEnableMember?.(props.member.id);
      } else if (action === 'remove') {
        await props.onRemoveMember?.(props.member.id);
      } else if (action === 'transfer') {
        await props.onTransferOwnership?.(props.member.id);
      } else if (action === 'reset-password') {
        const trimmed = customTempPassword.trim();
        const result = await props.onResetMemberPassword?.(props.member.id, trimmed || undefined);
        if (result !== false) {
          setCustomTempPassword('');
          setCopyFeedback(null);
        }
      }
    } finally {
      setPendingAction(null);
    }
  }

  const confirmDialogConfig = pendingAction === 'disable'
    ? {
        title: `停用 ${props.member.display_name} 的账号？`,
        description: '停用后将立即登出该成员的全部设备，停用期间其个人忌口暂不计入家庭推荐与 AI 规避。随时可以重新启用。',
        confirmLabel: '确认停用',
        tone: 'danger' as const,
      }
    : pendingAction === 'enable'
      ? {
          title: `重新启用 ${props.member.display_name} 的账号？`,
          description: '启用后该成员可以重新登录家庭厨房，其个人饮食偏好与忌口也会重新生效。',
          confirmLabel: '确认启用',
          tone: 'primary' as const,
        }
      : pendingAction === 'remove'
        ? {
            title: `将 ${props.member.display_name} 移出家庭？`,
            description: '移除后该成员将立即失去家庭访问权限且无法登录，不会出现在日常成员列表中，历史操作记录仍保留其显示名称。',
            confirmLabel: '确认移除',
            tone: 'danger' as const,
          }
        : pendingAction === 'transfer'
          ? {
              title: `将家庭主理人转交给 ${props.member.display_name}？`,
              description: '转交后对方将成为新的家庭主理人，你的身份会降为普通成员，家庭与成员管理权限将移交对方。',
              confirmLabel: '确认转交',
              tone: 'danger' as const,
            }
          : pendingAction === 'reset-password'
            ? {
                title: `重置 ${props.member.display_name} 的登录密码？`,
                description: customTempPassword.trim()
                  ? '将使用你填写的临时密码覆盖旧密码，并立即吊销该成员全部现有登录会话，其下次登录必须修改密码。'
                  : '系统将生成一个新的随机临时密码（仅展示一次），并立即吊销该成员全部现有登录会话，其下次登录必须修改密码。',
                confirmLabel: '确认重置密码',
                tone: 'danger' as const,
              }
            : null;

  return (
    <>
      <WorkspaceOverlayFrame
        rootClassName="family-settings-overlay-root"
        onClose={closeIfAllowed}
        closeOnBackdrop={!isBusy}
        busy={isBusy}
      >
        <WorkspaceModal
          title="修改成员信息"
          description="家庭主理人可以管理成员昵称、联系方式、个人饮食偏好，以及账号启用与安全状态。"
          onClose={closeIfAllowed}
          busy={isBusy}
          className="member-edit-modal"
          footerActions={
            <FormActions
              primaryLabel="保存信息"
              primaryType="submit"
              primaryForm={memberEditFormId}
              isSubmitting={props.isSubmitting}
              primaryDisabled={isLifecycleBusy}
              secondaryLabel="取消"
              onSecondary={closeIfAllowed}
            />
          }
        >
        <div className="member-edit-modal-stack">
          <form id={memberEditFormId} className="member-edit-form" onSubmit={props.onSubmit} noValidate>
            <section className="member-edit-card">
              <div className="member-edit-preview">
                <Avatar
                  label={props.form.displayName || props.member.display_name}
                  seed={props.form.displayName || props.member.avatar_seed}
                  imageUrl={props.member.avatar_image?.url}
                  large
                />
                <div>
                  <strong>{props.form.displayName || props.member.display_name}</strong>
                  <p>{props.member.role === 'Owner' ? '主理人' : '成员'} · {props.member.username}</p>
                  {isDisabledMember ? (
                    <StatusBadge tone="warning">已停用</StatusBadge>
                  ) : null}
                </div>
              </div>
              <div className="member-edit-basic-grid">
                <label>
                  <span>显示名称</span>
                  <input
                    className="text-input"
                    value={props.form.displayName}
                    aria-invalid={Boolean(props.validationError && !props.form.displayName.trim())}
                    aria-describedby={props.validationError ? errorId : undefined}
                    onChange={(event) => props.onChange({ ...props.form, displayName: event.target.value })}
                  />
                </label>
                <label>
                  <span>邮箱</span>
                  <input
                    className="text-input"
                    type="email"
                    value={props.form.email}
                    aria-invalid={Boolean(props.validationError && props.form.email.trim() && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(props.form.email.trim()))}
                    aria-describedby={props.validationError ? errorId : undefined}
                    onChange={(event) => props.onChange({ ...props.form, email: event.target.value })}
                  />
                </label>
                <label className="member-edit-wide-field">
                  <span>手机号</span>
                  <input
                    className="text-input"
                    value={props.form.phone}
                    onChange={(event) => props.onChange({ ...props.form, phone: event.target.value })}
                  />
                </label>
                <label>
                  <span>饮食偏好</span>
                  <textarea
                    className="text-input"
                    name="memberFoodPreferences"
                    rows={3}
                    value={props.form.foodPreferences ?? ''}
                    aria-invalid={Boolean(props.validationError)}
                    aria-describedby={props.validationError ? errorId : undefined}
                    placeholder="例如：清淡、爱喝汤；支持逗号或换行分隔"
                    onChange={(event) => props.onChange({ ...props.form, foodPreferences: event.target.value })}
                  />
                </label>
                <label>
                  <span>忌口与规避</span>
                  <textarea
                    className="text-input"
                    name="memberFoodAvoidances"
                    rows={3}
                    value={props.form.foodAvoidances ?? ''}
                    aria-invalid={Boolean(props.validationError)}
                    aria-describedby={props.validationError ? errorId : undefined}
                    placeholder="例如：花生、海鲜；成员活跃时会参与家庭推荐与 AI 规避"
                    onChange={(event) => props.onChange({ ...props.form, foodAvoidances: event.target.value })}
                  />
                </label>
                {props.validationError ? (
                  <p id={errorId} className="image-composer-error member-edit-wide-field" role="alert">
                    {props.validationError}
                  </p>
                ) : null}
              </div>
            </section>
          </form>

          {showLifecycleControls ? (
            <section className="member-lifecycle-card" aria-labelledby="member-lifecycle-heading">
                <div className="member-lifecycle-head">
                  <div>
                    <h4 id="member-lifecycle-heading">账号状态与安全</h4>
                    <p>停用、移除或重置密码会立即吊销该成员的现有登录会话。</p>
                  </div>
                  {isDisabledMember ? (
                    <StatusBadge tone="warning">账号已停用</StatusBadge>
                  ) : (
                    <StatusBadge tone="success">账号活跃</StatusBadge>
                  )}
                </div>

                {activeResetResult ? (
                  <div className="family-lifecycle-temp-password-box" role="status">
                    <div>
                      <strong>
                        {activeResetResult.temporary_password
                          ? '已生成一次性临时密码'
                          : '已重置成员登录密码'}
                      </strong>
                      <p>
                        {activeResetResult.temporary_password
                          ? '仅展示本次，请及时告知成员。成员登录后需立即修改密码。'
                          : '已立即吊销该成员全部现有登录会话，成员下次登录后需立即修改密码。'}
                      </p>
                    </div>
                    {activeResetResult.temporary_password ? (
                      <div className="family-lifecycle-temp-password-row">
                        <code className="family-lifecycle-temp-password-code">
                          {activeResetResult.temporary_password}
                        </code>
                        <ActionButton
                          tone="secondary"
                          type="button"
                          onClick={() => void handleCopyTempPassword(activeResetResult.temporary_password!)}
                        >
                          复制临时密码
                        </ActionButton>
                      </div>
                    ) : null}
                    {copyFeedback ? <small>{copyFeedback}</small> : null}
                  </div>
                ) : null}

                {props.onResetMemberPassword ? (
                  <div className="member-lifecycle-reset-row">
                    <label>
                      <span>临时密码（可选，留空自动生成）</span>
                      <input
                        className="text-input"
                        name="resetMemberPassword"
                        type="text"
                        autoComplete="off"
                        value={customTempPassword}
                        disabled={isBusy}
                        placeholder="留空则由系统生成强临时密码"
                        onChange={(event) => setCustomTempPassword(event.target.value)}
                      />
                    </label>
                    <ActionButton
                      tone="secondary"
                      type="button"
                      disabled={isBusy}
                      onClick={() => setPendingAction('reset-password')}
                    >
                      重置密码
                    </ActionButton>
                  </div>
                ) : null}

                <div className="member-lifecycle-actions">
                  {isDisabledMember ? (
                    props.onEnableMember ? (
                      <ActionButton
                        tone="secondary"
                        type="button"
                        disabled={isBusy}
                        onClick={() => setPendingAction('enable')}
                      >
                        重新启用账号
                      </ActionButton>
                    ) : null
                  ) : (
                    props.onDisableMember ? (
                      <ActionButton
                        tone="secondary"
                        type="button"
                        disabled={isBusy}
                        onClick={() => setPendingAction('disable')}
                      >
                        停用账号
                      </ActionButton>
                    ) : null
                  )}
                  {isActiveNonOwner && props.onTransferOwnership ? (
                    <ActionButton
                      tone="secondary"
                      type="button"
                      disabled={isBusy}
                      onClick={() => setPendingAction('transfer')}
                    >
                      转交主理人
                    </ActionButton>
                  ) : null}
                  {props.onRemoveMember ? (
                    <ActionButton
                      tone="danger-soft"
                      type="button"
                      className="family-lifecycle-danger-button"
                      disabled={isBusy}
                      onClick={() => setPendingAction('remove')}
                    >
                      移除成员
                    </ActionButton>
                  ) : null}
                </div>

                {props.lifecycleError ? (
                  <p className="family-lifecycle-inline-error" role="alert">
                    {props.lifecycleError}
                  </p>
                ) : null}
              </section>
            ) : null}
        </div>
        </WorkspaceModal>
      </WorkspaceOverlayFrame>

      {confirmDialogConfig ? (
        <ConfirmDialog
          open
          portal
          title={confirmDialogConfig.title}
          description={confirmDialogConfig.description}
          confirmLabel={confirmDialogConfig.confirmLabel}
          tone={confirmDialogConfig.tone}
          isSubmitting={isLifecycleBusy}
          rootClassName="family-settings-overlay-root"
          onConfirm={() => void handleConfirmLifecycleAction()}
          onCancel={() => {
            if (!isLifecycleBusy) setPendingAction(null);
          }}
        />
      ) : null}
    </>
  );
}
