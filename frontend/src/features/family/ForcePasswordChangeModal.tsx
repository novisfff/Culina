import { useState, type FormEvent } from 'react';
import { api, isApiError } from '../../api/client';
import type { UserSummary } from '../../api/types/shell';
import { FormActions, WorkspaceModal, WorkspaceOverlayFrame } from '../../components/ui-kit';

function validateNewPasswordClient(password: string): string | null {
  if (password.length < 8) {
    return '新密码至少需要 8 位字符。';
  }
  if (!/[A-Za-z]/.test(password) || !/\d/.test(password)) {
    return '新密码需要同时包含字母和数字。';
  }
  return null;
}

export function ForcePasswordChangeModal(props: {
  currentUser: UserSummary | null;
  onLogout: () => Promise<void> | void;
}) {
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isLoggingOut, setIsLoggingOut] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [logoutError, setLogoutError] = useState<string | null>(null);
  const formId = 'force-password-change-form';
  const formErrorId = 'force-password-change-error';
  const isBusy = isSubmitting || isLoggingOut;

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError(null);
    setLogoutError(null);
    if (!currentPassword || !newPassword) {
      setFormError('请完整填写当前临时密码和新密码。');
      return;
    }
    const strengthError = validateNewPasswordClient(newPassword);
    if (strengthError) {
      setFormError(strengthError);
      return;
    }
    if (newPassword !== confirmPassword) {
      setFormError('两次输入的新密码不一致。');
      return;
    }
    if (currentPassword === newPassword) {
      setFormError('新密码不能与临时密码相同。');
      return;
    }
    setIsSubmitting(true);
    try {
      await api.updatePassword({
        current_password: currentPassword,
        new_password: newPassword,
      });
    } catch (reason) {
      const detail = isApiError(reason) && reason.detail
        ? reason.detail
        : reason instanceof Error && reason.message
          ? reason.message
          : '修改密码失败，请核对当前密码后重试。';
      setFormError(detail);
    } finally {
      setIsSubmitting(false);
    }
  }

  async function handleLogoutClick() {
    if (isBusy) return;
    setLogoutError(null);
    setIsLoggingOut(true);
    try {
      await Promise.resolve(props.onLogout());
    } catch (reason) {
      const detail = isApiError(reason) && reason.detail
        ? reason.detail
        : reason instanceof Error && reason.message
          ? reason.message
          : '退出登录失败，请检查网络后重试。';
      setLogoutError(detail);
    } finally {
      setIsLoggingOut(false);
    }
  }

  return (
    <WorkspaceOverlayFrame
      rootClassName="family-settings-overlay-root"
      onClose={() => undefined}
      closeOnBackdrop={false}
      busy={isBusy}
    >
      <WorkspaceModal
        title="请先修改登录密码"
        description={`${props.currentUser?.display_name ?? '你的账号'}的密码已由主理人或管理员重置。完成改密后将自动退出，请使用新密码重新登录。`}
        eyebrow="账号安全"
        size="small"
        className="force-password-change-modal"
        hideCloseButton
        busy={isBusy}
        onClose={() => undefined}
        footerActions={
          <FormActions
            primaryLabel="确认修改密码"
            primaryType="submit"
            primaryForm={formId}
            isSubmitting={isSubmitting}
            secondaryLabel="退出登录"
            secondaryIsSubmitting={isLoggingOut}
            onSecondary={() => void handleLogoutClick()}
          />
        }
      >
        <form id={formId} className="form-grid compact-grid" onSubmit={(event) => void handleSubmit(event)}>
          <label className="span-two">
            <span>当前密码（临时密码）</span>
            <input
              className="text-input"
              type="password"
              autoComplete="current-password"
              value={currentPassword}
              disabled={isBusy}
              aria-invalid={Boolean(formError)}
              aria-describedby={formError ? formErrorId : undefined}
              onChange={(event) => setCurrentPassword(event.target.value)}
            />
          </label>
          <label className="span-two">
            <span>新密码（至少 8 位，含字母与数字）</span>
            <input
              className="text-input"
              type="password"
              autoComplete="new-password"
              value={newPassword}
              disabled={isBusy}
              aria-invalid={Boolean(formError)}
              aria-describedby={formError ? formErrorId : undefined}
              onChange={(event) => setNewPassword(event.target.value)}
            />
          </label>
          <label className="span-two">
            <span>确认新密码</span>
            <input
              className="text-input"
              type="password"
              autoComplete="new-password"
              value={confirmPassword}
              disabled={isBusy}
              aria-invalid={Boolean(formError)}
              aria-describedby={formError ? formErrorId : undefined}
              onChange={(event) => setConfirmPassword(event.target.value)}
            />
          </label>
          {formError ? (
            <p id={formErrorId} className="image-composer-error family-lifecycle-inline-error span-two" role="alert">
              {formError}
            </p>
          ) : null}
          {logoutError ? (
            <p className="image-composer-error family-lifecycle-inline-error span-two" role="alert">
              {logoutError}
            </p>
          ) : null}
        </form>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
