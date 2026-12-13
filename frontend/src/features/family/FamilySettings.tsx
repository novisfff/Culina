import type { FormEventHandler, ReactNode } from 'react';
import type {
  FamilyDetail,
  Member,
  MembershipSummary,
  ResetMemberPasswordResponse,
  UserSummary,
} from '../../api/types/shell';
import type { AppNavigationTarget } from '../../app/appNavigationModel';
import { DashboardIcon, ShellIcon, type DashboardIconName } from '../../app/shellIcons';
import { MediaWithPlaceholder } from '../../components/MediaPlaceholder';
import { Avatar, Badge, PageLoadingState, StateBlock, StatusBadge } from '../../components/ui-kit';
import { formatDateTime } from '../../lib/ui';
import {
  FamilyEditModal,
  InviteMemberModal,
  MemberEditModal,
  PasswordChangeModal,
  ProfileEditModal,
  type FamilyFormState,
  type ImageComposerControls,
  type InviteFormState,
  type MemberEditFormState,
  type PasswordFormState,
  type ProfileFormState,
} from './FamilySettingsModals';
import { FamilyMobileView } from './FamilyMobileView';
import { FamilyActivityMobilePage, FamilyActivityModal } from './FamilyActivityViewer';
import { familyActivityIconName, type FamilyActivityQueryState } from './FamilyActivityViewerModel';
import { FamilyMemoriesModal } from '../family-memories/FamilyMemoriesModal';
import { ArchivedItemsModal } from './ArchivedItemsModal';

export type FamilyOverlayMode =
  | 'invite'
  | 'profile'
  | 'password'
  | 'family'
  | 'member'
  | 'activity'
  | 'memories'
  | 'archived'
  | null;

export type FamilyStatCard = {
  label: string;
  value: string | number;
  unit: string;
  detail: string;
  icon: DashboardIconName;
  tone: string;
};

export type FamilySettingsProps = {
  family?: FamilyDetail | null;
  members: Member[];
  currentUser: UserSummary | null;
  membership?: MembershipSummary | null;
  isOwner: boolean;
  showModelUsageEntry?: boolean;
  isLoading?: boolean;
  errorMessage?: string | null;
  onRetryFamily?: () => void;
  familyHeroImageUrl?: string;
  familyStatCards: FamilyStatCard[];
  currentUserRecentLogs: number | null;
  familyOwnerMember?: Member;
  activityQuery: FamilyActivityQueryState;
  activityPhase?: 'loading' | 'empty' | 'ready' | 'error';
  isPhoneViewport: boolean;
  notificationCenter?: ReactNode;
  overlayMode: FamilyOverlayMode;
  editingMember?: Member;
  inviteForm: InviteFormState;
  profileForm: ProfileFormState;
  memberEditForm: MemberEditFormState;
  passwordForm: PasswordFormState;
  familyForm: FamilyFormState;
  isCreatingMember: boolean;
  isUpdatingProfile: boolean;
  isUpdatingMember: boolean;
  isMutatingMemberLifecycle?: boolean;
  isUpdatingPassword: boolean;
  isUpdatingFamily: boolean;
  inviteFormError?: string | null;
  passwordFormError?: string | null;
  familyFormError?: string | null;
  profileFormError?: string | null;
  memberEditFormError?: string | null;
  memberLifecycleError?: string | null;
  resetPasswordResult?: ResetMemberPasswordResponse | null;
  profileImageControls: ImageComposerControls;
  familyImageControls: ImageComposerControls;
  resolveAssetUrl: (url?: string) => string | undefined;
  onOverlayChange: (mode: FamilyOverlayMode) => void;
  onNavigate: (target: AppNavigationTarget) => void;
  onMemberEdit: (member: Member) => void;
  onInviteFormChange: (form: InviteFormState) => void;
  onProfileFormChange: (form: ProfileFormState) => void;
  onMemberEditFormChange: (form: MemberEditFormState) => void;
  onPasswordFormChange: (form: PasswordFormState) => void;
  onFamilyFormChange: (form: FamilyFormState) => void;
  onInviteSubmit: FormEventHandler<HTMLFormElement>;
  onProfileSubmit: FormEventHandler<HTMLFormElement>;
  onMemberEditSubmit: FormEventHandler<HTMLFormElement>;
  onDisableMember?: (memberId: string) => Promise<void> | void;
  onEnableMember?: (memberId: string) => Promise<void> | void;
  onRemoveMember?: (memberId: string) => Promise<void> | void;
  onTransferOwnership?: (memberId: string) => Promise<void> | void;
  onResetMemberPassword?: (memberId: string, newPassword?: string) => Promise<boolean | void> | boolean | void;
  onPasswordSubmit: FormEventHandler<HTMLFormElement>;
  onFamilySubmit: FormEventHandler<HTMLFormElement>;
  onLogout?: () => void;
};

function FamilyActivityPreview(props: {
  activityQuery: FamilyActivityQueryState;
  activityPhase: 'loading' | 'empty' | 'ready' | 'error';
  onOpen: () => void;
  onRetry: () => void;
}) {
  const logs = props.activityQuery.data ?? [];

  return (
    <section className="card family-activity-panel">
      <div className="family-section-head">
        <h2>家庭活动</h2>
        <button className="tertiary-button button-compact" type="button" onClick={props.onOpen}>
          查看全部
        </button>
      </div>
      <div className="family-activity-list">
        {props.activityPhase === 'loading' && (
          <div className="family-activity-preview-skeleton" aria-label="家庭活动加载中">
            {[0, 1, 2].map((index) => (
              <span key={index} aria-hidden="true" />
            ))}
          </div>
        )}
        {props.activityPhase === 'error' && (
          <StateBlock
            status="error"
            title="家庭活动暂时加载失败"
            description="稍后重试；其他家庭功能仍可使用。"
            actionLabel="重试活动记录"
            onAction={props.onRetry}
          />
        )}
        {props.activityPhase === 'empty' && (
          <StateBlock status="empty" title="还没有家庭活动" description="记录餐食、采购和食材后，这里会自动更新。" />
        )}
        {props.activityPhase === 'ready' && logs.slice(0, 4).map((log, index) => (
          <article key={log.id} className="family-activity-item">
            <span className={`family-activity-icon tone-${index % 4}`}>
              <DashboardIcon name={familyActivityIconName(log)} />
            </span>
            <div>
              <strong>{log.actor_name ?? '家庭成员'} {log.summary}</strong>
              <p>{formatDateTime(log.created_at)}</p>
            </div>
          </article>
        ))}
        {props.activityPhase === 'ready' && props.activityQuery.isError && (
          <button className="family-activity-preview-refresh-warning" type="button" onClick={props.onRetry}>
            暂时无法更新，请重试
          </button>
        )}
      </div>
    </section>
  );
}

export function FamilySettings(props: FamilySettingsProps) {
  const showModelUsageEntry = props.showModelUsageEntry ?? true;
  const closeOverlay = () => props.onOverlayChange(null);
  const activityPhase = props.activityPhase
    ?? (props.activityQuery.data !== undefined
      ? ((props.activityQuery.data.length === 0) ? 'empty' : 'ready')
      : props.activityQuery.isError
        ? 'error'
        : 'loading');
  const previewLogs = props.activityQuery.data ?? [];

  if (!props.family && props.isLoading) {
    return <PageLoadingState title="家庭信息" description="正在同步家庭成员与饮食偏好。" className="family-page-loading" />;
  }

  if (!props.family && props.errorMessage) {
    return (
      <main className="family-workspace">
        <StateBlock
          status="error"
          title="家庭信息加载失败"
          description={props.errorMessage}
          actionLabel={props.onRetryFamily ? '重新加载' : undefined}
          onAction={props.onRetryFamily}
        />
      </main>
    );
  }

  if (!props.family) {
    return (
      <main className="family-workspace">
        <StateBlock status="empty" title="还没有家庭信息" description="加入或创建家庭后即可设置饮食偏好。" />
      </main>
    );
  }

  if (props.overlayMode === 'activity' && props.isPhoneViewport) {
    return (
      <main className="family-workspace">
        <FamilyActivityMobilePage
          familyId={props.family.id}
          members={props.members}
          previewQuery={props.activityQuery}
          onBack={() => props.onOverlayChange(null)}
        />
      </main>
    );
  }

  return (
    <>
      <main className="family-workspace">
        {props.errorMessage ? (
          <div className="family-refresh-banner" role="alert">
            <p>家庭信息同步失败：{props.errorMessage}</p>
            {props.onRetryFamily ? (
              <button className="ghost-button button-compact" type="button" onClick={props.onRetryFamily}>
                重新加载
              </button>
            ) : null}
          </div>
        ) : null}
        {props.isPhoneViewport ? (
        <FamilyMobileView
          familyName={props.family?.name}
          familyMotto={props.family?.motto}
          familyLocation={props.family?.location}
          familyHeroImageUrl={props.familyHeroImageUrl}
          members={props.members}
          currentUser={props.currentUser}
          membership={props.membership}
          isOwner={props.isOwner}
          showModelUsageEntry={showModelUsageEntry}
          familyStatCards={props.familyStatCards}
          familyOwnerMember={props.familyOwnerMember}
          activityLogs={previewLogs}
          activityPhase={activityPhase}
          hasRefreshError={activityPhase === 'ready' && props.activityQuery.isError}
          onActivityRetry={() => props.activityQuery.refetch()}
          notificationCenter={props.notificationCenter}
          resolveAssetUrl={props.resolveAssetUrl}
          onOverlayChange={props.onOverlayChange}
          onNavigate={props.onNavigate}
          onActivityViewerOpen={() => props.onOverlayChange('activity')}
          onMemberEdit={props.onMemberEdit}
          onLogout={props.onLogout}
        />
      ) : (
        <div className="family-desktop-view">
        <section className="card family-hero">
          <div className="family-hero-head">
            <div className="family-hero-copy">
              <h1>我的家庭</h1>
              <p>
                {props.isOwner
                  ? '管理家庭成员、权限和协作邀请，让一家人的厨房协作保持同步。'
                  : '查看家庭成员、协作权限和自己的账号信息，安心参与厨房日常。'}
              </p>
            </div>
            <div className="family-hero-actions">
              {props.isOwner ? (
                <button className="solid-button family-action-primary" type="button" onClick={() => props.onOverlayChange('invite')}>
                  <DashboardIcon name="plus" />
                  邀请成员
                </button>
              ) : (
                <button className="solid-button family-action-primary" type="button" onClick={() => props.onOverlayChange('profile')}>
                  <DashboardIcon name="user-plus" />
                  编辑个人信息
                </button>
              )}
              {props.isOwner ? (
                <button className="ghost-button family-action-secondary" type="button" onClick={() => props.onOverlayChange('family')}>
                  <DashboardIcon name="edit" />
                  编辑家庭信息
                </button>
              ) : (
                <button className="ghost-button family-action-secondary" type="button" onClick={() => props.onOverlayChange('password')}>
                  <DashboardIcon name="lock" />
                  修改密码
                </button>
              )}
            </div>
          </div>
        </section>

        <section className="card family-profile-panel">
          <div className="family-profile-main-row">
            <div className="family-cover-card">
              <MediaWithPlaceholder
                src={props.resolveAssetUrl(props.familyHeroImageUrl)}
                alt={props.family?.name ?? '家庭厨房'}
              />
            </div>
            <div className="family-profile-copy">
              <h2>{props.family?.name ?? '未填写家庭名称'}</h2>
              <p className="family-location">
                <DashboardIcon name="map-pin" />
                {props.family?.location || '还没有填写位置'}
              </p>
              <p>{props.family?.motto || '补充一句家庭口号，方便家人识别。'}</p>
              <div className="family-chip-row">
                <Badge>
                  <ShellIcon name="logo" />
                  家庭厨房
                </Badge>
                <Badge>
                  <ShellIcon name="family" />
                  {props.members.length} 位成员
                </Badge>
                {!props.isOwner && (
                  <Badge className="family-role-member">
                    <DashboardIcon name="shield" />
                    普通成员
                  </Badge>
                )}
              </div>
            </div>
            {props.currentUser && (
              <div className="family-owner-panel">
                <Avatar
                  label={props.currentUser.display_name}
                  seed={props.currentUser.avatar_seed}
                  imageUrl={props.currentUser.avatar_image?.url}
                  large
                />
                <div className="family-owner-copy">
                  <h3>{props.currentUser.display_name}</h3>
                  <p>{props.membership?.role === 'Owner' ? '家庭主理人' : '成员'} · {props.currentUser.username}</p>
                  <span>
                    <DashboardIcon name="mail" />
                    {props.currentUser.email ?? '还没有填写邮箱'}
                  </span>
                  <span>
                    <DashboardIcon name="link" />
                    {props.currentUser.phone ?? '还没有填写手机号'}
                  </span>
                </div>
                {props.isOwner ? (
                  <div className="family-owner-actions">
                    <button className="ghost-button button-compact" type="button" onClick={() => props.onOverlayChange('profile')}>
                      <DashboardIcon name="user-plus" />
                      编辑个人信息
                    </button>
                    <button className="ghost-button button-compact" type="button" onClick={() => props.onOverlayChange('password')}>
                      <DashboardIcon name="lock" />
                      修改密码
                    </button>
                  </div>
                ) : null}
              </div>
            )}
          </div>

          <div className="family-stat-grid">
            {props.familyStatCards.map((item) => (
              <article key={item.label} className="family-stat-card">
                <span className={`family-stat-icon tone-${item.tone}`}>
                  <DashboardIcon name={item.icon} />
                </span>
                <div className="family-stat-info">
                  <div className="family-stat-header">
                    <span>{item.label}</span>
                    <strong>
                      {item.value}
                      {item.unit && <small>{item.unit}</small>}
                    </strong>
                  </div>
                  <p>{item.detail}</p>
                </div>
              </article>
            ))}
          </div>
        </section>

        {(showModelUsageEntry || props.isOwner) ? (
          <section className="family-model-usage-entry-card" aria-labelledby="family-model-usage-heading">
            <h2 id="family-model-usage-heading" className="family-model-usage-entry-heading">家庭 AI 服务</h2>
            {showModelUsageEntry ? (
              <button
                className="family-model-usage-entry"
                type="button"
                onClick={() => props.onNavigate({ workspace: 'family', view: 'modelUsage' })}
              >
                <span className="family-model-usage-entry-icon" aria-hidden="true">
                  <DashboardIcon name="model-usage" />
                </span>
                <span className="family-model-usage-entry-copy">
                  <strong>模型用量</strong>
                  <small>
                    {props.isOwner
                      ? '查看本周期费用与使用明细'
                      : '查看个人模型费用与使用明细'}
                  </small>
                </span>
                <span className="family-model-usage-entry-chevron" aria-hidden="true">
                  <DashboardIcon name="chevron" />
                </span>
              </button>
            ) : null}
            {props.isOwner ? (
              <button
                className="family-model-usage-entry family-ai-services-entry"
                type="button"
                onClick={() => props.onNavigate({ workspace: 'family', view: 'aiServices' })}
              >
                <span className="family-model-usage-entry-icon" aria-hidden="true">
                  <DashboardIcon name="ai-service" />
                </span>
                <span className="family-model-usage-entry-copy">
                  <strong>AI 服务</strong>
                  <small>管理家庭的模型服务、密钥、功能与价格</small>
                </span>
                <span className="family-model-usage-entry-chevron" aria-hidden="true">
                  <DashboardIcon name="chevron" />
                </span>
              </button>
            ) : null}
          </section>
        ) : null}

        <section className="card family-memories-entry-card" aria-labelledby="family-memories-entry-heading">
          <div className="family-memories-entry-copy">
            <h2 id="family-memories-entry-heading">小灶记住的事</h2>
            <p>管理厨具条件、做饭习惯与临时约束，自由选择仅我可见或共享给全家。</p>
          </div>
          <button
            className="ghost-button button-compact family-memories-entry-button"
            type="button"
            onClick={() => props.onOverlayChange('memories')}
          >
            <DashboardIcon name="list" />
            管理记忆
          </button>
        </section>

        <section className="card family-memories-entry-card family-archived-entry-card" aria-labelledby="family-archived-entry-heading">
          <div className="family-memories-entry-copy">
            <h2 id="family-archived-entry-heading">已归档条目</h2>
            <p>查看已归档隐藏的食物、菜谱与食材，随时可恢复或彻底清理。</p>
          </div>
          <button
            className="ghost-button button-compact family-memories-entry-button"
            type="button"
            onClick={() => props.onOverlayChange('archived')}
          >
            <DashboardIcon name="list" />
            查看已归档
          </button>
        </section>

        <section className="family-section">
          <div className="family-section-head">
            <h2>家庭成员</h2>
          </div>
          <div className="family-member-grid">
            {props.members.map((member) => (
              <article key={member.id} className="family-member-card">
                <div className="family-member-main">
                  <Avatar label={member.display_name} seed={member.avatar_seed} imageUrl={member.avatar_image?.url} large />
                  <div className="family-member-copy">
                    <div className="family-member-title">
                      <h3>{member.display_name}</h3>
                      <StatusBadge tone={member.role === 'Owner' ? 'plan' : 'neutral'} className={member.role === 'Owner' ? 'family-role-owner' : 'family-role-member'}>
                        {member.role === 'Owner' ? '主理人' : '成员'}
                      </StatusBadge>
                      {member.status === 'disabled' ? (
                        <StatusBadge tone="warning">已停用</StatusBadge>
                      ) : null}
                    </div>
                    <p>{member.username}</p>
                    <span>
                      {member.id === props.currentUser?.id
                        ? props.currentUserRecentLogs === null
                          ? '今天的记录暂未统计'
                          : `今天记录 ${props.currentUserRecentLogs} 次`
                        : member.email ?? member.phone ?? '还没有填写联系方式'}
                    </span>
                    {(member.food_avoidances?.length ?? 0) > 0 ? (
                      <span className="family-member-dietary-meta">
                        忌口：{member.food_avoidances!.slice(0, 3).join('、')}
                        {member.food_avoidances!.length > 3 ? ` 等 ${member.food_avoidances!.length} 项` : ''}
                      </span>
                    ) : null}
                  </div>
                </div>
                <div className="family-member-actions">
                  {props.isOwner ? (
                    <button
                      className="ghost-button button-compact"
                      type="button"
                      onClick={() => props.onMemberEdit(member)}
                      title={`修改 ${member.display_name} 的信息`}
                    >
                      <DashboardIcon name="edit" />
                      修改信息
                    </button>
                  ) : (
                    <span className={member.role === 'Owner' ? 'family-member-note owner' : 'family-member-note'}>
                      <DashboardIcon name={member.role === 'Owner' ? 'shield' : 'check'} />
                      {member.role === 'Owner' ? '家庭主理人' : member.id === props.currentUser?.id ? '这是你' : '协作成员'}
                    </span>
                  )}
                </div>
              </article>
            ))}
          </div>
        </section>

        <div className="family-bottom-grid">
          <FamilyActivityPreview
            activityQuery={props.activityQuery}
            activityPhase={activityPhase}
            onOpen={() => props.onOverlayChange('activity')}
            onRetry={() => props.activityQuery.refetch()}
          />

          <section className="card family-invite-panel">
            <div className="family-section-head">
              <h2>{props.isOwner ? '邀请家人一起协作' : '我的协作权限'}</h2>
            </div>
            {props.isOwner ? (
              <div className="family-invite-list">
                <article className="family-invite-option tone-account">
                  <span>
                    <DashboardIcon name="user-plus" />
                  </span>
                  <div>
                    <strong>创建家庭成员账号</strong>
                    <p>填写成员信息和初始密码，创建后即可登录，也适合老人或小孩快速加入。</p>
                  </div>
                  <button className="ghost-button button-compact" type="button" onClick={() => props.onOverlayChange('invite')}>
                    创建成员账号
                  </button>
                </article>
              </div>
            ) : (
              <div className="family-member-permission-list">
                <article className="family-member-permission-card">
                  <span>
                    <DashboardIcon name="check" />
                  </span>
                  <div>
                    <strong>可以参与厨房协作</strong>
                    <p>添加食材、更新采购、记录餐食、查看菜谱和家庭活动。</p>
                  </div>
                </article>
                <article className="family-member-permission-card muted">
                  <span>
                    <DashboardIcon name="lock" />
                  </span>
                  <div>
                    <strong>家庭信息由主理人管理</strong>
                    <p>成员邀请、家庭名称、位置和权限调整需要家庭主理人处理。</p>
                  </div>
                </article>
                {props.familyOwnerMember && (
                  <article className="family-owner-contact-card">
                    <Avatar
                      label={props.familyOwnerMember.display_name}
                      seed={props.familyOwnerMember.avatar_seed}
                      imageUrl={props.familyOwnerMember.avatar_image?.url}
                    />
                    <div>
                      <strong>{props.familyOwnerMember.display_name}</strong>
                      <p>主理人 · {props.familyOwnerMember.username}</p>
                    </div>
                    <Badge>家庭主理人</Badge>
                  </article>
                )}
              </div>
            )}
            <div className="family-permission-note">
              <span>
                <DashboardIcon name="shield" />
              </span>
              <div>
                <strong>权限说明</strong>
                <p>主理人可管理家庭信息与成员权限；普通成员可参与食材、菜谱与记录协作。</p>
              </div>
            </div>
          </section>
        </div>
      </div>
      )}
      </main>

      {props.overlayMode === 'invite' && (
        <InviteMemberModal
          form={props.inviteForm}
          isSubmitting={props.isCreatingMember}
          validationError={props.inviteFormError}
          onChange={props.onInviteFormChange}
          onSubmit={props.onInviteSubmit}
          onClose={closeOverlay}
        />
      )}

      {props.overlayMode === 'profile' && (
        <ProfileEditModal
          form={props.profileForm}
          currentUser={props.currentUser}
          roleLabel={props.membership?.role === 'Owner' ? '家庭主理人' : '成员'}
          isSubmitting={props.isUpdatingProfile}
          validationError={props.profileFormError}
          imageControls={props.profileImageControls}
          resolveAssetUrl={props.resolveAssetUrl}
          onChange={props.onProfileFormChange}
          onSubmit={props.onProfileSubmit}
          onClose={closeOverlay}
        />
      )}

      {props.overlayMode === 'member' && props.isOwner && props.editingMember && (
        <MemberEditModal
          member={props.editingMember}
          currentUserId={props.currentUser?.id ?? null}
          form={props.memberEditForm}
          isSubmitting={props.isUpdatingMember}
          validationError={props.memberEditFormError}
          isLifecycleBusy={props.isMutatingMemberLifecycle}
          lifecycleError={props.memberLifecycleError}
          resetPasswordResult={props.resetPasswordResult}
          onChange={props.onMemberEditFormChange}
          onSubmit={props.onMemberEditSubmit}
          onDisableMember={props.onDisableMember}
          onEnableMember={props.onEnableMember}
          onRemoveMember={props.onRemoveMember}
          onTransferOwnership={props.onTransferOwnership}
          onResetMemberPassword={props.onResetMemberPassword}
          onClose={closeOverlay}
        />
      )}

      {props.overlayMode === 'password' && (
        <PasswordChangeModal
          form={props.passwordForm}
          isSubmitting={props.isUpdatingPassword}
          validationError={props.passwordFormError}
          onChange={props.onPasswordFormChange}
          onSubmit={props.onPasswordSubmit}
          onClose={closeOverlay}
        />
      )}

      {props.overlayMode === 'family' && props.isOwner && (
        <FamilyEditModal
          form={props.familyForm}
          family={props.family}
          isSubmitting={props.isUpdatingFamily}
          validationError={props.familyFormError}
          imageControls={props.familyImageControls}
          resolveAssetUrl={props.resolveAssetUrl}
          onChange={props.onFamilyFormChange}
          onSubmit={props.onFamilySubmit}
          onClose={closeOverlay}
        />
      )}

      {props.overlayMode === 'activity' && !props.isPhoneViewport && (
        <FamilyActivityModal
          familyId={props.family.id}
          members={props.members}
          previewQuery={props.activityQuery}
          onClose={() => props.onOverlayChange(null)}
        />
      )}

      <FamilyMemoriesModal
        open={props.overlayMode === 'memories'}
        familyId={props.family.id}
        onClose={() => props.onOverlayChange(null)}
      />

      <ArchivedItemsModal
        open={props.overlayMode === 'archived'}
        familyId={props.family.id}
        onClose={() => props.onOverlayChange(null)}
      />
    </>
  );
}
