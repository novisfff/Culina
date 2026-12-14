import type { FormEventHandler, ReactNode } from 'react';
import type {
  FamilyDetail,
  Member,
  MembershipSummary,
  ResetMemberPasswordResponse,
  UserSummary,
} from '../../api/types/shell';
import type { AppNavigationTarget } from '../../app/appNavigationModel';
import { DashboardIcon, type DashboardIconName } from '../../app/shellIcons';
import { MediaWithPlaceholder } from '../../components/MediaPlaceholder';
import { Avatar, PageLoadingState, StateBlock, StatusBadge } from '../../components/ui-kit';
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
    <section id="family-desktop-activity" className="card family-surface-card family-activity-panel" aria-labelledby="family-activity-heading">
      <div className="family-card-head">
        <div className="family-card-head-title">
          <h2 id="family-activity-heading">最近家庭动态</h2>
        </div>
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
            <span className={`family-activity-icon tone-${index % 4}`} aria-hidden="true">
              <DashboardIcon name={familyActivityIconName(log)} />
            </span>
            <p className="family-activity-copy">
              <strong>{log.actor_name ?? '家庭成员'}</strong> {log.summary}
            </p>
            <time className="family-activity-time" dateTime={log.created_at}>{formatDateTime(log.created_at)}</time>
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
          familyFoodPreferences={props.family?.food_preferences}
          familyFoodAvoidances={props.family?.food_avoidances}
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
          <section className="card family-banner-card" aria-label="家庭厨房档案">
            <div className="family-banner-top">
              <div className="family-banner-cover">
                <MediaWithPlaceholder
                  src={props.resolveAssetUrl(props.familyHeroImageUrl)}
                  alt={props.family?.name ?? '家庭厨房'}
                />
              </div>

              <div className="family-banner-identity">
                <div className="family-banner-title-line">
                  <h1>{props.family?.name ?? '未填写家庭名称'}</h1>
                  {props.family?.location ? (
                    <span className="family-location-pill">
                      <DashboardIcon name="map-pin" />
                      {props.family.location}
                    </span>
                  ) : props.isOwner ? (
                    <button
                      type="button"
                      className="family-location-pill is-prompt"
                      onClick={() => props.onOverlayChange('family')}
                    >
                      <DashboardIcon name="map-pin" />
                      补充家庭位置
                    </button>
                  ) : (
                    <span className="family-location-pill is-empty">
                      <DashboardIcon name="map-pin" />
                      未填写位置
                    </span>
                  )}
                  {!props.isOwner ? (
                    <StatusBadge tone="neutral" size="compact">普通成员</StatusBadge>
                  ) : null}
                </div>

                <p className={props.family?.motto ? 'family-motto' : 'family-motto is-empty'}>
                  {props.family?.motto || (props.isOwner
                    ? '补充一句家庭口号，方便家人一眼认出厨房。'
                    : '查看家庭成员、协作权限和自己的账号信息，安心参与厨房日常。')}
                </p>

                {((props.family?.food_preferences?.length ?? 0) > 0 || (props.family?.food_avoidances?.length ?? 0) > 0) ? (
                  <div className="family-taste-strip" aria-label="全家口味与忌口">
                    {(props.family?.food_preferences?.length ?? 0) > 0 ? (
                      <span className="family-taste-group">
                        <span className="family-taste-group-label">口味</span>
                        {props.family!.food_preferences.slice(0, 4).map((item) => (
                          <span key={`pref-${item}`} className="family-taste-chip is-pref">{item}</span>
                        ))}
                        {props.family!.food_preferences.length > 4 ? (
                          <span className="family-taste-chip is-more">+{props.family!.food_preferences.length - 4}</span>
                        ) : null}
                      </span>
                    ) : null}
                    {(props.family?.food_preferences?.length ?? 0) > 0 && (props.family?.food_avoidances?.length ?? 0) > 0 ? (
                      <span className="family-taste-divider" aria-hidden="true" />
                    ) : null}
                    {(props.family?.food_avoidances?.length ?? 0) > 0 ? (
                      <span className="family-taste-group">
                        <span className="family-taste-group-label">忌口</span>
                        {props.family!.food_avoidances.slice(0, 4).map((item) => (
                          <span key={`avoid-${item}`} className="family-taste-chip is-avoid">{item}</span>
                        ))}
                        {props.family!.food_avoidances.length > 4 ? (
                          <span className="family-taste-chip is-more">+{props.family!.food_avoidances.length - 4}</span>
                        ) : null}
                      </span>
                    ) : null}
                  </div>
                ) : props.isOwner ? (
                  <div className="family-taste-strip">
                    <button
                      type="button"
                      className="family-taste-chip is-prompt"
                      onClick={() => props.onOverlayChange('family')}
                    >
                      <DashboardIcon name="plus" />
                      设置全家口味与忌口
                    </button>
                  </div>
                ) : null}
              </div>

              <div className="family-banner-actions">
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

            {props.familyStatCards.length > 0 ? (
              <div className="family-metrics-bar" role="region" aria-label="家庭摘要">
                {props.familyStatCards.map((item) => (
                  <button
                    key={item.label}
                    type="button"
                    className="family-metric-cell"
                    onClick={() => {
                      if (item.label === '家庭成员') {
                        document.getElementById('family-desktop-members')?.scrollIntoView({ block: 'start', behavior: 'smooth' });
                      } else if (item.label === '家庭信息') {
                        props.onOverlayChange(props.isOwner ? 'family' : 'profile');
                      } else if (item.label === '待采购') {
                        props.onNavigate({ workspace: 'ingredients' });
                      } else if (item.label === '我的记录') {
                        props.onNavigate({ workspace: 'eat', view: 'history' });
                      } else {
                        document.getElementById('family-desktop-activity')?.scrollIntoView({ block: 'start', behavior: 'smooth' });
                      }
                    }}
                  >
                    <span className={`family-metric-icon tone-${item.tone}`} aria-hidden="true">
                      <DashboardIcon name={item.icon} />
                    </span>
                    <span className="family-metric-copy">
                      <span className="family-metric-top">
                        <span>{item.label}</span>
                        <strong>
                          {item.value}
                          {item.unit ? <small>{item.unit}</small> : null}
                        </strong>
                      </span>
                      <span className="family-metric-detail">{item.detail}</span>
                    </span>
                    <span className="family-metric-chevron" aria-hidden="true">
                      <DashboardIcon name="chevron" />
                    </span>
                  </button>
                ))}
              </div>
            ) : null}
          </section>

          <div className="family-workbench-grid">
            <div className="family-col-main">
              <section id="family-desktop-members" className="card family-surface-card" aria-labelledby="family-members-heading">
                <div className="family-card-head">
                  <div className="family-card-head-title">
                    <h2 id="family-members-heading">家庭成员</h2>
                    <span className="family-count-chip">{props.members.length} 人</span>
                  </div>
                  {props.isOwner ? (
                    <button className="tertiary-button button-compact" type="button" onClick={() => props.onOverlayChange('invite')}>
                      <DashboardIcon name="plus" />
                      新增成员账号
                    </button>
                  ) : null}
                </div>

                <div className="family-member-list">
                  {props.members.map((member) => (
                    <article key={member.id} className="family-member-row">
                      <Avatar label={member.display_name} seed={member.avatar_seed} imageUrl={member.avatar_image?.url} large />
                      <div className="family-member-copy">
                        <div className="family-member-title">
                          <h3>{member.display_name}</h3>
                          <StatusBadge
                            tone={member.role === 'Owner' ? 'plan' : 'neutral'}
                            size="compact"
                            className={member.role === 'Owner' ? 'family-role-owner' : 'family-role-member'}
                          >
                            {member.role === 'Owner' ? '主理人' : '成员'}
                          </StatusBadge>
                          {member.id === props.currentUser?.id ? (
                            <StatusBadge tone="info" size="compact">我</StatusBadge>
                          ) : null}
                          {member.status === 'disabled' ? (
                            <StatusBadge tone="warning" size="compact">已停用</StatusBadge>
                          ) : null}
                        </div>
                        <p className="family-member-sub">
                          @{member.username} · {member.id === props.currentUser?.id
                            ? (props.currentUserRecentLogs === null
                              ? '今天的记录暂未统计'
                              : `今天记录 ${props.currentUserRecentLogs} 次`)
                            : (member.email ?? member.phone ?? '暂未填写联系方式')}
                        </p>
                        {(member.food_avoidances?.length ?? 0) > 0 ? (
                          <div className="family-member-dietary-meta">
                            <span className="family-member-dietary-label">忌口：</span>
                            <span className="family-member-dietary-pill">
                              {member.food_avoidances!.slice(0, 4).join('、')}
                              {member.food_avoidances!.length > 4 ? ` 等 ${member.food_avoidances!.length} 项` : ''}
                            </span>
                          </div>
                        ) : null}
                      </div>

                      <div className="family-member-actions">
                        {props.isOwner ? (
                          <button
                            className="ghost-button button-compact family-member-edit-btn"
                            type="button"
                            onClick={() => props.onMemberEdit(member)}
                            title={`修改 ${member.display_name} 的信息`}
                          >
                            <DashboardIcon name="edit" />
                            编辑信息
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

                <div className="family-permission-foot">
                  <span className="family-permission-foot-icon" aria-hidden="true">
                    <DashboardIcon name="shield" />
                  </span>
                  <p>
                    {props.isOwner
                      ? '主理人可管理家庭资料、成员账号与 AI 服务；普通成员可协作采购、菜谱与记录。'
                      : `你可以参与食材、采购、菜谱与餐食记录协作；家庭信息与成员权限由主理人${props.familyOwnerMember ? `「${props.familyOwnerMember.display_name}」` : ''}管理。`}
                  </p>
                </div>
              </section>

              <FamilyActivityPreview
                activityQuery={props.activityQuery}
                activityPhase={activityPhase}
                onOpen={() => props.onOverlayChange('activity')}
                onRetry={() => props.activityQuery.refetch()}
              />
            </div>

            <div className="family-col-side">
              {props.currentUser ? (
                <section className="card family-surface-card family-account-card" aria-labelledby="family-account-heading">
                  <div className="family-card-head">
                    <div className="family-card-head-title">
                      <h2 id="family-account-heading">我的账号</h2>
                    </div>
                    <StatusBadge tone={props.membership?.role === 'Owner' ? 'plan' : 'neutral'} size="compact">
                      {props.membership?.role === 'Owner' ? '家庭主理人' : '普通成员'}
                    </StatusBadge>
                  </div>

                  <div className="family-account-header">
                    <Avatar
                      label={props.currentUser.display_name}
                      seed={props.currentUser.avatar_seed}
                      imageUrl={props.currentUser.avatar_image?.url}
                      large
                    />
                    <div className="family-account-identity">
                      <h3>{props.currentUser.display_name}</h3>
                      <span>@{props.currentUser.username}</span>
                    </div>
                  </div>

                  <div className="family-account-info-rows">
                    <div className="family-account-info-row">
                      <span className="family-account-info-label">
                        <DashboardIcon name="mail" />
                        邮箱
                      </span>
                      <span className={props.currentUser.email ? 'family-account-info-val' : 'family-account-info-val is-unset'}>
                        {props.currentUser.email ?? '未绑定'}
                      </span>
                    </div>
                    <div className="family-account-info-row">
                      <span className="family-account-info-label">
                        <DashboardIcon name="phone" />
                        手机号
                      </span>
                      <span className={props.currentUser.phone ? 'family-account-info-val' : 'family-account-info-val is-unset'}>
                        {props.currentUser.phone ?? '未绑定'}
                      </span>
                    </div>
                  </div>

                  {props.isOwner ? (
                    <div className="family-account-actions">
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
                </section>
              ) : null}

              <section className="card family-surface-card family-hub-card" aria-labelledby="family-hub-heading">
                <div className="family-card-head">
                  <div className="family-card-head-title">
                    <h2 id="family-hub-heading">厨房管理与服务</h2>
                  </div>
                </div>

                {(showModelUsageEntry || props.isOwner) ? (
                  <div className="family-hub-group family-model-usage-entry-card">
                    <span className="family-hub-group-label">AI 与模型</span>
                    <div className="family-hub-list">
                      {showModelUsageEntry ? (
                        <button
                          className="family-model-usage-entry"
                          type="button"
                          onClick={() => props.onNavigate({ workspace: 'family', view: 'modelUsage' })}
                        >
                          <span className="family-model-usage-entry-icon is-usage" aria-hidden="true">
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
                          <span className="family-model-usage-entry-icon is-ai" aria-hidden="true">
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
                    </div>
                  </div>
                ) : null}

                <div className="family-hub-group">
                  <span className="family-hub-group-label">记忆与数据</span>
                  <div className="family-hub-list">
                    <button
                      className="family-hub-row"
                      type="button"
                      onClick={() => props.onOverlayChange('memories')}
                    >
                      <span className="family-model-usage-entry-icon is-memory" aria-hidden="true">
                        <DashboardIcon name="sparkles" />
                      </span>
                      <span className="family-model-usage-entry-copy">
                        <strong>小灶记住的事</strong>
                        <small>厨具条件、做饭习惯与临时约束</small>
                      </span>
                      <span className="family-model-usage-entry-chevron" aria-hidden="true">
                        <DashboardIcon name="chevron" />
                      </span>
                    </button>

                    <button
                      className="family-hub-row"
                      type="button"
                      onClick={() => props.onOverlayChange('archived')}
                    >
                      <span className="family-model-usage-entry-icon is-archive" aria-hidden="true">
                        <DashboardIcon name="archive" />
                      </span>
                      <span className="family-model-usage-entry-copy">
                        <strong>已归档条目</strong>
                        <small>恢复或彻底清理已隐藏的食物、菜谱与食材</small>
                      </span>
                      <span className="family-model-usage-entry-chevron" aria-hidden="true">
                        <DashboardIcon name="chevron" />
                      </span>
                    </button>
                  </div>
                </div>
              </section>
            </div>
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
