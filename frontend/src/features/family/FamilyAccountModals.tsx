import type { FormEventHandler } from 'react';
import type { ImageInputValue } from '../../api/types';
import type { FamilyDetail, UserSummary } from '../../api/types/shell';
import { MediaWithPlaceholder } from '../../components/MediaPlaceholder';
import {
  ActionButton,
  Avatar,
  DropdownSelect,
  FormActions,
  ImageComposer,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../../components/ui-kit';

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

function isValidOptionalEmail(raw: string): boolean {
  const trimmed = raw.trim();
  if (!trimmed) return true;
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmed);
}

function isStrongPassword(password: string): boolean {
  return password.length >= 8 && /[A-Za-z]/.test(password) && /\d/.test(password);
}

export function InviteMemberModal(props: {
  form: InviteFormState;
  isSubmitting: boolean;
  validationError?: string | null;
  onChange: (form: InviteFormState) => void;
  onSubmit: FormEventHandler<HTMLFormElement>;
  onClose: () => void;
}) {
  const inviteFormId = 'family-invite-member-form';
  const errorId = 'family-invite-form-error';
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
      busy={isBusy}
    >
      <WorkspaceModal
        title="创建成员账号"
        description="为家庭成员开通登录账号，完成后会立即出现在成员列表中。"
        className="invite-member-modal"
        busy={isBusy}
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
        <form id={inviteFormId} className="form-grid compact-grid" onSubmit={props.onSubmit} noValidate>
          <label>
            <span>用户名</span>
            <input
              className="text-input"
              value={props.form.username}
              aria-invalid={Boolean(props.validationError && !props.form.username.trim())}
              aria-describedby={props.validationError ? errorId : undefined}
              onChange={(event) => props.onChange({ ...props.form, username: event.target.value })}
            />
          </label>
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
            <span>初始密码</span>
            <input
              className="text-input"
              type="password"
              value={props.form.password}
              aria-invalid={Boolean(props.validationError && (!props.form.password.trim() || !isStrongPassword(props.form.password)))}
              aria-describedby={props.validationError ? errorId : undefined}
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
              aria-invalid={Boolean(props.validationError && !isValidOptionalEmail(props.form.email))}
              aria-describedby={props.validationError ? errorId : undefined}
              onChange={(event) => props.onChange({ ...props.form, email: event.target.value })}
            />
          </label>
          <p className="invite-member-password-hint span-two">
            初始密码至少 8 位且包含字母与数字；成员首次登录后系统会引导设置新密码。
          </p>
          {props.validationError ? (
            <p id={errorId} className="image-composer-error span-two" role="alert">
              {props.validationError}
            </p>
          ) : null}
        </form>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}

export function PasswordChangeModal(props: {
  form: PasswordFormState;
  isSubmitting: boolean;
  validationError?: string | null;
  onChange: (form: PasswordFormState) => void;
  onSubmit: FormEventHandler<HTMLFormElement>;
  onClose: () => void;
}) {
  const passwordFormId = 'family-password-change-form';
  const errorId = 'family-password-form-error';
  const isBusy = props.isSubmitting;
  const closeIfAllowed = () => {
    if (!isBusy) {
      props.onClose();
    }
  };
  const currentPasswordInvalid = Boolean(
    props.validationError && (!props.form.currentPassword || props.validationError.includes('当前密码')),
  );
  const newPasswordInvalid = Boolean(
    props.validationError && (
      !props.form.newPassword
      || !isStrongPassword(props.form.newPassword)
      || props.form.newPassword === props.form.currentPassword
      || props.form.newPassword !== props.form.confirmPassword
    ),
  );
  const confirmPasswordInvalid = Boolean(
    props.validationError && props.form.newPassword !== props.form.confirmPassword,
  );

  return (
    <WorkspaceOverlayFrame
      rootClassName="family-settings-overlay-root"
      onClose={closeIfAllowed}
      closeOnBackdrop={!isBusy}
      busy={isBusy}
    >
      <WorkspaceModal
        title="修改密码"
        description="输入当前密码并设置至少 8 位且包含字母和数字的新密码。"
        className="password-change-modal"
        busy={isBusy}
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
        <form id={passwordFormId} className="form-grid compact-grid" onSubmit={props.onSubmit} noValidate>
          <p className="family-password-logout-hint span-two">
            修改密码成功后将退出当前登录，需要重新登录。
          </p>
          <label className="span-two">
            <span>当前密码</span>
            <input
              className="text-input"
              type="password"
              autoComplete="current-password"
              value={props.form.currentPassword}
              aria-invalid={currentPasswordInvalid}
              aria-describedby={props.validationError ? errorId : undefined}
              onChange={(event) => props.onChange({ ...props.form, currentPassword: event.target.value })}
            />
          </label>
          <label>
            <span>新密码</span>
            <input
              className="text-input"
              type="password"
              autoComplete="new-password"
              value={props.form.newPassword}
              aria-invalid={newPasswordInvalid}
              aria-describedby={props.validationError ? errorId : undefined}
              onChange={(event) => props.onChange({ ...props.form, newPassword: event.target.value })}
            />
          </label>
          <label>
            <span>确认新密码</span>
            <input
              className="text-input"
              type="password"
              autoComplete="new-password"
              value={props.form.confirmPassword}
              aria-invalid={confirmPasswordInvalid}
              aria-describedby={props.validationError ? errorId : undefined}
              onChange={(event) => props.onChange({ ...props.form, confirmPassword: event.target.value })}
            />
          </label>
          {props.validationError ? (
            <p id={errorId} className="image-composer-error span-two" role="alert">
              {props.validationError}
            </p>
          ) : null}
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
  const isBusy = props.isSubmitting || props.imageControls.isGenerating;
  const profileEditFormId = 'family-profile-edit-form';
  const errorId = 'profile-food-context-error';
  const closeIfAllowed = () => {
    if (!isBusy) {
      props.onClose();
    }
  };

  const handleGenerateRequest = () => {
    if (!props.imageControls.isPromptOpen) {
      props.imageControls.onPromptOpen();
      return;
    }
    if (!props.form.avatarPrompt.trim()) {
      return;
    }
    void Promise.resolve(props.imageControls.onGenerateText()).then(
      () => props.imageControls.onPromptClose(),
      () => undefined,
    );
  };

  return (
    <WorkspaceOverlayFrame
      rootClassName="family-settings-overlay-root"
      onClose={closeIfAllowed}
      closeOnBackdrop={!isBusy}
      busy={isBusy}
    >
      <WorkspaceModal
        title="编辑个人信息"
        description="更新显示名称、联系方式和头像；可上传照片或按说明生成。"
        onClose={closeIfAllowed}
        busy={isBusy}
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
        <form id={profileEditFormId} className="profile-edit-form" onSubmit={props.onSubmit} noValidate>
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
                  aria-invalid={Boolean(props.validationError && !isValidOptionalEmail(props.form.email))}
                  aria-describedby={props.validationError ? errorId : undefined}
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
                  aria-describedby={props.validationError ? errorId : undefined}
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
                  aria-describedby={props.validationError ? errorId : undefined}
                  placeholder="例如：海鲜、花生；推荐与 AI 会自动避开"
                  onChange={(event) => props.onChange({ ...props.form, foodAvoidances: event.target.value })}
                />
              </label>
              {props.validationError ? (
                <p id={errorId} className="image-composer-error profile-edit-wide-field" role="alert">
                  {props.validationError}
                </p>
              ) : null}
            </div>
          </section>

          <section className="family-media-composer-section">
            <ImageComposer
              title="头像图片"
              value={props.form.avatarImages}
              previewLabel={previewLabel}
              uploadTitle="上传本地头像"
              uploadHint="支持本地照片或相册图片，上传即生效"
              generatedTitle="当前头像"
              generateLabel="根据个人信息生成头像"
              clearLabel="清空头像"
              allowDirectReplace
              replaceLabel="更换本地头像"
              capture={false}
              isGenerating={props.imageControls.isGenerating}
              errorMessage={props.imageControls.errorMessage}
              onUpload={(files) => props.imageControls.onUploadDirect(files, `${props.form.displayName || '成员'}头像`)}
              onGenerate={handleGenerateRequest}
              onReset={props.imageControls.onReset}
            />
            {props.imageControls.isPromptOpen ? (
              <div className="family-media-prompt-panel">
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
                <div className="family-media-prompt-actions">
                  <ActionButton
                    tone="secondary"
                    type="button"
                    disabled={props.imageControls.isGenerating}
                    onClick={props.imageControls.onPromptClose}
                  >
                    取消
                  </ActionButton>
                  <ActionButton
                    tone="soft"
                    type="button"
                    disabled={!props.form.avatarPrompt.trim() || props.imageControls.isGenerating}
                    loading={props.imageControls.isGenerating}
                    onClick={() => {
                      void Promise.resolve(props.imageControls.onGenerateText()).then(
                        () => props.imageControls.onPromptClose(),
                        () => undefined,
                      );
                    }}
                  >
                    {props.imageControls.isGenerating ? '生成中…' : '生成头像'}
                  </ActionButton>
                </div>
              </div>
            ) : null}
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
  const isBusy = props.isSubmitting || props.imageControls.isGenerating;
  const familyEditFormId = 'family-edit-form';
  const errorId = 'family-food-context-error';
  const closeIfAllowed = () => {
    if (!isBusy) {
      props.onClose();
    }
  };

  const handleGenerateRequest = () => {
    if (!props.imageControls.isPromptOpen) {
      props.imageControls.onPromptOpen();
      return;
    }
    if (!props.form.imagePrompt.trim()) {
      return;
    }
    void Promise.resolve(props.imageControls.onGenerateText()).then(
      () => props.imageControls.onPromptClose(),
      () => undefined,
    );
  };

  return (
    <WorkspaceOverlayFrame
      rootClassName="family-settings-overlay-root"
      onClose={closeIfAllowed}
      closeOnBackdrop={!isBusy}
      busy={isBusy}
    >
      <WorkspaceModal
        title="编辑家庭信息"
        description="管理家庭信息和头像；可上传照片，也可以按说明生成头像。"
        onClose={closeIfAllowed}
        busy={isBusy}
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
        <form id={familyEditFormId} className="family-edit-form" onSubmit={props.onSubmit} noValidate>
          <section className="family-edit-card">
            <div className="family-edit-preview">
              <MediaWithPlaceholder src={resolvedImageUrl} alt={props.form.name || '家庭头像'} showLabel={false} />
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
                  aria-invalid={Boolean(props.validationError && !props.form.name.trim())}
                  aria-describedby={props.validationError ? errorId : undefined}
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
              <label>
                <span>饮食偏好</span>
                <textarea
                  className="text-input"
                  name="foodPreferences"
                  rows={3}
                  value={props.form.foodPreferences}
                  aria-invalid={Boolean(props.validationError)}
                  aria-describedby={props.validationError ? errorId : undefined}
                  placeholder="例如：少油、清淡；支持逗号或换行分隔"
                  onChange={(event) => props.onChange({ ...props.form, foodPreferences: event.target.value })}
                />
              </label>
              <label>
                <span>忌口与规避</span>
                <textarea
                  className="text-input"
                  name="foodAvoidances"
                  rows={3}
                  value={props.form.foodAvoidances}
                  aria-invalid={Boolean(props.validationError)}
                  aria-describedby={props.validationError ? errorId : undefined}
                  placeholder="例如：花生、香菜；支持逗号或换行分隔"
                  onChange={(event) => props.onChange({ ...props.form, foodAvoidances: event.target.value })}
                />
              </label>
              {props.validationError ? (
                <p id={errorId} className="image-composer-error family-edit-wide-field" role="alert">
                  {props.validationError}
                </p>
              ) : null}
            </div>
          </section>

          <section className="family-media-composer-section">
            <ImageComposer
              title="家庭头像"
              value={props.form.images}
              previewLabel={props.form.name || '家庭头像'}
              uploadTitle="上传家庭头像"
              uploadHint="上传餐桌或厨房照片，作为家庭空间封面"
              generatedTitle="当前家庭头像"
              generateLabel="根据家庭信息生成头像"
              clearLabel="清空家庭头像"
              allowDirectReplace
              replaceLabel="更换本地头像"
              capture={false}
              isGenerating={props.imageControls.isGenerating}
              errorMessage={props.imageControls.errorMessage}
              onUpload={(files) => props.imageControls.onUploadDirect(files, `${props.form.name || '家庭'}头像`)}
              onGenerate={handleGenerateRequest}
              onReset={props.imageControls.onReset}
            />
            {props.imageControls.isPromptOpen ? (
              <div className="family-media-prompt-panel">
                <label>
                  <span>你希望家庭头像怎么生成？</span>
                  <textarea
                    className="text-input"
                    rows={3}
                    placeholder="例如：温暖明亮的家庭餐桌插画，木桌、热汤和阳光，不要文字"
                    value={props.form.imagePrompt}
                    onChange={(event) => props.onChange({ ...props.form, imagePrompt: event.target.value })}
                  />
                </label>
                <div className="family-media-prompt-actions">
                  <ActionButton
                    tone="secondary"
                    type="button"
                    disabled={props.imageControls.isGenerating}
                    onClick={props.imageControls.onPromptClose}
                  >
                    取消
                  </ActionButton>
                  <ActionButton
                    tone="soft"
                    type="button"
                    disabled={!props.form.imagePrompt.trim() || props.imageControls.isGenerating}
                    loading={props.imageControls.isGenerating}
                    onClick={() => {
                      void Promise.resolve(props.imageControls.onGenerateText()).then(
                        () => props.imageControls.onPromptClose(),
                        () => undefined,
                      );
                    }}
                  >
                    {props.imageControls.isGenerating ? '生成中…' : '生成家庭头像'}
                  </ActionButton>
                </div>
              </div>
            ) : null}
          </section>
        </form>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
