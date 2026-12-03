import { useEffect, useState, type FormEventHandler } from 'react';
import type { ImageInputValue } from '../../api/types';
import type { FamilyDetail, Member, ResetMemberPasswordResponse, UserSummary } from '../../api/types/shell';
import { MediaWithPlaceholder } from '../../components/MediaPlaceholder';
import { ActionButton, Avatar, ConfirmDialog, DropdownSelect, FormActions, StatusBadge, WorkspaceModal, WorkspaceOverlayFrame } from '../../components/ui-kit';

export type InviteFormState = {
  username: string;
  displayName: string;
  password: string;
  role: 'Owner' | 'Member';
  email: string;
};

export type MemberEditFormState = {
  memberId: string;
  displayName: string;
  email: string;
  phone: string;
  foodPreferences?: string;
  foodAvoidances?: string;
};

export type PasswordFormState = {
  currentPassword: string;
  newPassword: string;
  confirmPassword: string;
};

export type ProfileFormState = {
  displayName: string;
  email: string;
  phone: string;
  foodPreferences?: string;
  foodAvoidances?: string;
  avatarPrompt: string;
  avatarImages: ImageInputValue;
};

export type FamilyFormState = {
  name: string;
  motto: string;
  location: string;
  foodPreferences: string;
  foodAvoidances: string;
  imagePrompt: string;
  images: ImageInputValue;
};

export type ImageComposerControls = {
  isGenerating: boolean;
  errorMessage?: string | null;
  isPromptOpen: boolean;
  onPromptOpen: () => void;
  onPromptClose: () => void;
  onUploadDirect: (files: FileList | null, alt: string) => void;
  onGenerateText: () => Promise<void> | void;
  onReset: () => void;
};

export function InviteMemberModal(props: {
  form: InviteFormState;
  isSubmitting: boolean;
  onChange: (form: InviteFormState) => void;
  onSubmit: FormEventHandler<HTMLFormElement>;
  onClose: () => void;
}) {
  const inviteFormId = 'family-invite-member-form';
  const isBusy = props.isSubmitting;
  const closeIfAllowed = () => {
    if (!isBusy) {
      props.onClose();
    }
  };

  return (
    <WorkspaceOverlayFrame
      rootClassName="family-settings-overlay-root"
      onClose={closeIfAllowed}
      closeOnBackdrop={!isBusy}
    >
      <WorkspaceModal
        title="创建成员账号"
        description="为家庭成员开通登录账号，完成后会立即出现在成员列表中。"
        className="invite-member-modal"
        onClose={closeIfAllowed}
        footerActions={
          <FormActions
            primaryLabel="创建成员账号"
            primaryType="submit"
            primaryForm={inviteFormId}
            isSubmitting={isBusy}
            secondaryLabel="取消"
            onSecondary={closeIfAllowed}
          />
        }
      >
        <form id={inviteFormId} className="form-grid compact-grid" onSubmit={props.onSubmit}>
          <label>
            <span>用户名</span>
            <input
              className="text-input"
              value={props.form.username}
              onChange={(event) => props.onChange({ ...props.form, username: event.target.value })}
            />
          </label>
          <label>
            <span>显示名称</span>
            <input
              className="text-input"
              value={props.form.displayName}
              onChange={(event) => props.onChange({ ...props.form, displayName: event.target.value })}
            />
          </label>
          <label>
            <span>初始密码</span>
            <input
              className="text-input"
              type="password"
              value={props.form.password}
              onChange={(event) => props.onChange({ ...props.form, password: event.target.value })}
            />
          </label>
          <label>
            <span>角色</span>
            <DropdownSelect
              ariaLabel="选择成员角色"
              placeholder="选择成员角色"
              value={props.form.role}
              options={[
                { value: 'Member', label: '家庭成员' },
                { value: 'Owner', label: '主理人' },
              ]}
              onChange={(role) => props.onChange({ ...props.form, role: role as 'Owner' | 'Member' })}
            />
          </label>
          <label className="span-two">
            <span>邮箱</span>
            <input
              className="text-input"
              type="email"
              value={props.form.email}
              onChange={(event) => props.onChange({ ...props.form, email: event.target.value })}
            />
          </label>
        </form>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}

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
  onResetMemberPassword?: (memberId: string, newPassword?: string) => Promise<void> | void;
  onClose: () => void;
}) {
  const memberEditFormId = 'family-member-edit-form';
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
        await props.onResetMemberPassword?.(props.member.id, trimmed || undefined);
        setCustomTempPassword('');
        setCopyFeedback(null);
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
          <form id={memberEditFormId} className="member-edit-form" onSubmit={props.onSubmit}>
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
                    onChange={(event) => props.onChange({ ...props.form, displayName: event.target.value })}
                  />
                </label>
                <label>
                  <span>邮箱</span>
                  <input
                    className="text-input"
                    type="email"
                    value={props.form.email}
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
                <label className="member-edit-wide-field">
                  <span>饮食偏好</span>
                  <textarea
                    className="text-input"
                    name="memberFoodPreferences"
                    rows={2}
                    value={props.form.foodPreferences ?? ''}
                    aria-invalid={Boolean(props.validationError)}
                    aria-describedby={props.validationError ? 'member-food-context-error' : undefined}
                    placeholder="例如：清淡、爱喝汤；支持逗号或换行分隔"
                    onChange={(event) => props.onChange({ ...props.form, foodPreferences: event.target.value })}
                  />
                </label>
                <label className="member-edit-wide-field">
                  <span>忌口与规避</span>
                  <textarea
                    className="text-input"
                    name="memberFoodAvoidances"
                    rows={2}
                    value={props.form.foodAvoidances ?? ''}
                    aria-invalid={Boolean(props.validationError)}
                    aria-describedby={props.validationError ? 'member-food-context-error' : undefined}
                    placeholder="例如：花生、海鲜；成员活跃时会参与家庭推荐与 AI 规避"
                    onChange={(event) => props.onChange({ ...props.form, foodAvoidances: event.target.value })}
                  />
                </label>
                {props.validationError ? (
                  <p id="member-food-context-error" className="image-composer-error member-edit-wide-field" role="alert">
                    {props.validationError}
                  </p>
                ) : null}
              </div>
            </section>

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
                          size="compact"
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
                      size="compact"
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
                        size="compact"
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
                        size="compact"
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
                      size="compact"
                      type="button"
                      disabled={isBusy}
                      onClick={() => setPendingAction('transfer')}
                    >
                      转交主理人
                    </ActionButton>
                  ) : null}
                  {props.onRemoveMember ? (
                    <ActionButton
                      tone="secondary"
                      size="compact"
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
          </form>
        </WorkspaceModal>
      </WorkspaceOverlayFrame>

      {confirmDialogConfig ? (
        <ConfirmDialog
          open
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

export function PasswordChangeModal(props: {
  form: PasswordFormState;
  isSubmitting: boolean;
  onChange: (form: PasswordFormState) => void;
  onSubmit: FormEventHandler<HTMLFormElement>;
  onClose: () => void;
}) {
  const passwordFormId = 'family-password-change-form';
  const isBusy = props.isSubmitting;
  const closeIfAllowed = () => {
    if (!isBusy) {
      props.onClose();
    }
  };

  return (
    <WorkspaceOverlayFrame
      rootClassName="family-settings-overlay-root"
      onClose={closeIfAllowed}
      closeOnBackdrop={!isBusy}
    >
      <WorkspaceModal
        title="修改密码"
        description="输入当前密码并设置一个包含字母和数字的新密码。"
        className="password-change-modal"
        onClose={closeIfAllowed}
        footerActions={
          <FormActions
            primaryLabel="修改密码"
            primaryType="submit"
            primaryForm={passwordFormId}
            isSubmitting={isBusy}
            secondaryLabel="取消"
            onSecondary={closeIfAllowed}
          />
        }
      >
        <form id={passwordFormId} className="form-grid compact-grid" onSubmit={props.onSubmit}>
          <label className="span-two">
            <span>当前密码</span>
            <input
              className="text-input"
              type="password"
              value={props.form.currentPassword}
              onChange={(event) => props.onChange({ ...props.form, currentPassword: event.target.value })}
            />
          </label>
          <label>
            <span>新密码</span>
            <input
              className="text-input"
              type="password"
              value={props.form.newPassword}
              onChange={(event) => props.onChange({ ...props.form, newPassword: event.target.value })}
            />
          </label>
          <label>
            <span>确认新密码</span>
            <input
              className="text-input"
              type="password"
              value={props.form.confirmPassword}
              onChange={(event) => props.onChange({ ...props.form, confirmPassword: event.target.value })}
            />
          </label>
        </form>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}

export function ProfileEditModal(props: {
  form: ProfileFormState;
  currentUser: UserSummary | null;
  roleLabel: string;
  isSubmitting: boolean;
  validationError?: string | null;
  imageControls: ImageComposerControls;
  resolveAssetUrl: (url?: string) => string | undefined;
  onChange: (form: ProfileFormState) => void;
  onSubmit: FormEventHandler<HTMLFormElement>;
  onClose: () => void;
}) {
  const previewLabel = props.form.displayName || props.currentUser?.display_name || '成员';
  const previewSeed = props.form.displayName || props.currentUser?.avatar_seed || '成员';
  const imageUrl = props.form.avatarImages.generatedAsset?.url ?? props.currentUser?.avatar_image?.url;
  const isBusy = props.isSubmitting;
  const showBottomPreview = !!(
    (props.form.avatarImages.generatedAsset && props.form.avatarImages.generatedAsset.id !== props.currentUser?.avatar_image?.id) ||
    props.imageControls.isGenerating
  );
  const bottomPreviewUrl = props.resolveAssetUrl(props.form.avatarImages.generatedAsset?.url);
  const profileEditFormId = 'family-profile-edit-form';
  const closeIfAllowed = () => {
    if (!isBusy) {
      props.onClose();
    }
  };

  return (
    <WorkspaceOverlayFrame
      rootClassName="family-settings-overlay-root"
      onClose={closeIfAllowed}
      closeOnBackdrop={!isBusy}
    >
      <WorkspaceModal
        title="编辑个人信息"
        description="更新显示名称、联系方式和头像；可上传图片，也可以按说明生成。"
        onClose={closeIfAllowed}
        className="profile-edit-modal"
        footerActions={
          <FormActions
            primaryLabel="保存个人信息"
            primaryType="submit"
            primaryForm={profileEditFormId}
            isSubmitting={isBusy}
            secondaryLabel="取消"
            onSecondary={closeIfAllowed}
          />
        }
      >
        <form id={profileEditFormId} className="profile-edit-form" onSubmit={props.onSubmit}>
          <section className="profile-edit-card">
            <div className="profile-edit-preview">
              <Avatar label={previewLabel} seed={previewSeed} imageUrl={imageUrl} large />
              <div>
                <strong>{props.form.displayName || props.currentUser?.display_name || '家庭成员'}</strong>
                <p>{props.roleLabel} · {props.currentUser?.username}</p>
              </div>
            </div>
            <div className="profile-edit-basic-grid">
              <label>
                <span>显示名称</span>
                <input
                  className="text-input"
                  value={props.form.displayName}
                  onChange={(event) => props.onChange({ ...props.form, displayName: event.target.value })}
                />
              </label>
              <label>
                <span>邮箱</span>
                <input
                  className="text-input"
                  type="email"
                  value={props.form.email}
                  onChange={(event) => props.onChange({ ...props.form, email: event.target.value })}
                />
              </label>
              <label className="profile-edit-wide-field">
                <span>手机号</span>
                <input
                  className="text-input"
                  value={props.form.phone}
                  onChange={(event) => props.onChange({ ...props.form, phone: event.target.value })}
                />
              </label>
              <label className="profile-edit-wide-field">
                <span>个人饮食偏好</span>
                <textarea
                  className="text-input"
                  name="profileFoodPreferences"
                  rows={2}
                  value={props.form.foodPreferences ?? ''}
                  aria-invalid={Boolean(props.validationError)}
                  aria-describedby={props.validationError ? 'profile-food-context-error' : undefined}
                  placeholder="例如：偏辣、爱喝汤；支持逗号或换行分隔"
                  onChange={(event) => props.onChange({ ...props.form, foodPreferences: event.target.value })}
                />
              </label>
              <label className="profile-edit-wide-field">
                <span>个人忌口与规避</span>
                <textarea
                  className="text-input"
                  name="profileFoodAvoidances"
                  rows={2}
                  value={props.form.foodAvoidances ?? ''}
                  aria-invalid={Boolean(props.validationError)}
                  aria-describedby={props.validationError ? 'profile-food-context-error' : undefined}
                  placeholder="例如：海鲜、花生；推荐与 AI 会自动避开"
                  onChange={(event) => props.onChange({ ...props.form, foodAvoidances: event.target.value })}
                />
              </label>
              {props.validationError ? (
                <p id="profile-food-context-error" className="image-composer-error profile-edit-wide-field" role="alert">
                  {props.validationError}
                </p>
              ) : null}
            </div>
          </section>
          <section className="profile-avatar-card">
            <div className="profile-avatar-head">
              <div>
                <span>头像图片</span>
                <p>上传图片，或根据你的个人信息和说明生成头像。</p>
              </div>
              <div className="profile-avatar-actions">
                <label className="ghost-button profile-avatar-upload-button">
                  上传本地头像
                  <input
                    type="file"
                    accept="image/*,.svg"
                    disabled={props.imageControls.isGenerating}
                    onChange={(event) => {
                      props.imageControls.onUploadDirect(event.target.files, `${props.form.displayName || '成员'}头像`);
                      event.currentTarget.value = '';
                    }}
                  />
                </label>
                <ActionButton
                  tone="secondary"
                  type="button"
                  onClick={props.imageControls.onPromptOpen}
                  disabled={props.imageControls.isGenerating}
                >
                  根据个人信息生成头像
                </ActionButton>
                <ActionButton
                  tone="secondary"
                  type="button"
                  onClick={props.imageControls.onReset}
                  disabled={props.imageControls.isGenerating}
                >
                  清空头像
                </ActionButton>
              </div>
            </div>
            <div className="profile-avatar-body">
              {showBottomPreview && (
                <div
                  className={`profile-avatar-large-preview ${props.form.avatarImages.generatedAsset ? 'has-image' : ''} ${props.imageControls.isGenerating ? 'is-loading' : ''}`}
                >
                  {props.imageControls.isGenerating ? (
                    <div className="profile-avatar-generating-overlay">
                      <div className="profile-avatar-generating-sparkles">
                        <span className="sparkle sparkle-1" />
                        <span className="sparkle sparkle-2" />
                        <span className="sparkle sparkle-3" />
                      </div>
                    </div>
                  ) : (
                    <div className="profile-avatar-preview-mask">
                      <Avatar label={previewLabel} seed={previewSeed} imageUrl={bottomPreviewUrl} large />
                    </div>
                  )}
                  <span>{props.imageControls.isGenerating ? 'AI 正在生成头像…' : props.form.avatarImages.generatedAsset ? '已设置头像' : '当前预览'}</span>
                </div>
              )}
              {props.imageControls.isPromptOpen && (
                <div className="profile-avatar-prompt-panel">
                  <label>
                    <span>你希望头像怎么生成？</span>
                    <textarea
                      className="text-input"
                      rows={3}
                      placeholder="例如：温暖一点的厨房插画头像，绿色围裙，柔和明亮，不要真人照片"
                      value={props.form.avatarPrompt}
                      onChange={(event) => props.onChange({ ...props.form, avatarPrompt: event.target.value })}
                    />
                  </label>
                  <FormActions
                    className="profile-avatar-prompt-actions"
                    primaryLabel="生成头像"
                    primaryDisabled={!props.form.avatarPrompt.trim()}
                    isSubmitting={props.imageControls.isGenerating}
                    secondaryLabel="取消"
                    onPrimary={() => {
                      void Promise.resolve(props.imageControls.onGenerateText()).then(props.imageControls.onPromptClose);
                    }}
                    onSecondary={props.imageControls.onPromptClose}
                  />
                </div>
              )}
            </div>
            {props.imageControls.errorMessage && <span className="image-composer-error">{props.imageControls.errorMessage}</span>}
          </section>
        </form>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}

export function FamilyEditModal(props: {
  form: FamilyFormState;
  family?: FamilyDetail | null;
  isSubmitting: boolean;
  validationError?: string | null;
  imageControls: ImageComposerControls;
  resolveAssetUrl: (url?: string) => string | undefined;
  onChange: (form: FamilyFormState) => void;
  onSubmit: FormEventHandler<HTMLFormElement>;
  onClose: () => void;
}) {
  const imageUrl = props.form.images.generatedAsset?.url ?? props.family?.image?.url;
  const resolvedImageUrl = props.resolveAssetUrl(imageUrl);
  const isBusy = props.isSubmitting;
  const showBottomPreview = !!(
    (props.form.images.generatedAsset && props.form.images.generatedAsset.id !== props.family?.image?.id) ||
    props.imageControls.isGenerating
  );
  const bottomPreviewUrl = props.resolveAssetUrl(props.form.images.generatedAsset?.url);
  const familyEditFormId = 'family-edit-form';
  const closeIfAllowed = () => {
    if (!isBusy) {
      props.onClose();
    }
  };

  return (
    <WorkspaceOverlayFrame
      rootClassName="family-settings-overlay-root"
      onClose={closeIfAllowed}
      closeOnBackdrop={!isBusy}
    >
      <WorkspaceModal
        title="编辑家庭信息"
        description="管理家庭信息和头像；可上传照片，也可以按说明生成头像。"
        onClose={closeIfAllowed}
        className="family-edit-modal"
        footerActions={
          <FormActions
            primaryLabel="保存家庭信息"
            primaryType="submit"
            primaryForm={familyEditFormId}
            isSubmitting={isBusy}
            secondaryLabel="取消"
            onSecondary={closeIfAllowed}
          />
        }
      >
        <form id={familyEditFormId} className="family-edit-form" onSubmit={props.onSubmit}>
          <section className="family-edit-card">
            <div
              className={`family-edit-preview ${imageUrl ? 'has-image' : ''}`}
              style={resolvedImageUrl ? { backgroundImage: `url(${resolvedImageUrl})` } : undefined}
            >
              <MediaWithPlaceholder src={resolvedImageUrl} alt={props.form.name || '家庭头像'} />
              <div>
                <strong>{props.form.name || props.family?.name || '家庭厨房'}</strong>
                <p>{props.form.location || props.family?.location || '还没有填写位置'}</p>
              </div>
            </div>
            <div className="family-edit-basic-grid">
              <label>
                <span>家庭名称</span>
                <input
                  className="text-input"
                  value={props.form.name}
                  onChange={(event) => props.onChange({ ...props.form, name: event.target.value })}
                />
              </label>
              <label>
                <span>所在位置</span>
                <input
                  className="text-input"
                  value={props.form.location}
                  onChange={(event) => props.onChange({ ...props.form, location: event.target.value })}
                />
              </label>
              <label className="family-edit-wide-field">
                <span>家庭口号</span>
                <input
                  className="text-input"
                  value={props.form.motto}
                  onChange={(event) => props.onChange({ ...props.form, motto: event.target.value })}
                />
              </label>
              <label className="family-edit-wide-field">
                <span>饮食偏好</span>
                <textarea
                  className="text-input"
                  name="foodPreferences"
                  rows={3}
                  value={props.form.foodPreferences}
                  aria-invalid={Boolean(props.validationError)}
                  aria-describedby={props.validationError ? 'family-food-context-error' : undefined}
                  placeholder="例如：少油、清淡；支持逗号或换行分隔"
                  onChange={(event) => props.onChange({ ...props.form, foodPreferences: event.target.value })}
                />
              </label>
              <label className="family-edit-wide-field">
                <span>忌口与规避</span>
                <textarea
                  className="text-input"
                  name="foodAvoidances"
                  rows={3}
                  value={props.form.foodAvoidances}
                  aria-invalid={Boolean(props.validationError)}
                  aria-describedby={props.validationError ? 'family-food-context-error' : undefined}
                  placeholder="例如：花生、香菜；支持逗号或换行分隔"
                  onChange={(event) => props.onChange({ ...props.form, foodAvoidances: event.target.value })}
                />
              </label>
              {props.validationError ? (
                <p id="family-food-context-error" className="image-composer-error family-edit-wide-field" role="alert">
                  {props.validationError}
                </p>
              ) : null}
            </div>
          </section>
          <section className="family-image-card">
            <div className="family-image-head">
              <div>
                <span>家庭头像</span>
                <p>上传餐桌或厨房照片，或根据家庭信息生成一张统一风格头像。</p>
              </div>
              <div className="family-image-actions">
                <label className="ghost-button family-image-upload-button">
                  上传家庭头像
                  <input
                    type="file"
                    accept="image/*,.svg"
                    disabled={props.imageControls.isGenerating}
                    onChange={(event) => {
                      props.imageControls.onUploadDirect(event.target.files, `${props.form.name || '家庭'}头像`);
                      event.currentTarget.value = '';
                    }}
                  />
                </label>
                <ActionButton
                  tone="secondary"
                  type="button"
                  onClick={props.imageControls.onPromptOpen}
                  disabled={props.imageControls.isGenerating}
                >
                  根据家庭信息生成头像
                </ActionButton>
                <ActionButton
                  tone="secondary"
                  type="button"
                  onClick={props.imageControls.onReset}
                  disabled={props.imageControls.isGenerating}
                >
                  移除家庭头像
                </ActionButton>
              </div>
            </div>
            <div className="family-image-body">
              {props.imageControls.isPromptOpen && (
                <div className="family-image-prompt-panel">
                  <label>
                    <span>你希望头像怎么生成？</span>
                    <textarea
                      className="text-input"
                      rows={3}
                      placeholder="例如：明亮温暖的家庭餐桌，绿植和早餐，按方形原图生成，不要人物和文字"
                      value={props.form.imagePrompt}
                      onChange={(event) => props.onChange({ ...props.form, imagePrompt: event.target.value })}
                    />
                  </label>
                  <FormActions
                    className="family-image-prompt-actions"
                    primaryLabel="生成家庭头像"
                    primaryDisabled={!props.form.imagePrompt.trim()}
                    isSubmitting={props.imageControls.isGenerating}
                    secondaryLabel="取消"
                    onPrimary={() => {
                      void Promise.resolve(props.imageControls.onGenerateText()).then(props.imageControls.onPromptClose);
                    }}
                    onSecondary={props.imageControls.onPromptClose}
                  />
                </div>
              )}
              {showBottomPreview && (
                <div
                  className={`family-image-large-preview ${props.form.images.generatedAsset ? 'has-image' : ''} ${props.imageControls.isGenerating ? 'is-loading' : ''}`}
                >
                  {props.imageControls.isGenerating ? (
                    <div className="family-image-generating-overlay">
                      <div className="family-image-generating-sparkles">
                        <span className="sparkle sparkle-1" />
                        <span className="sparkle sparkle-2" />
                        <span className="sparkle sparkle-3" />
                      </div>
                    </div>
                  ) : (
                    <div className="family-image-preview-mask">
                      <MediaWithPlaceholder
                        src={bottomPreviewUrl}
                        alt={props.form.name || '家庭头像'}
                        className="family-image-preview-media"
                        imageClassName="family-image-preview-media-image"
                      />
                    </div>
                  )}
                        <span>{props.imageControls.isGenerating ? 'AI 正在生成家庭头像…' : props.form.images.generatedAsset ? '已设置家庭头像' : '当前预览'}</span>
                </div>
              )}
            </div>
            {props.imageControls.errorMessage && <span className="image-composer-error">{props.imageControls.errorMessage}</span>}
          </section>
        </form>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
