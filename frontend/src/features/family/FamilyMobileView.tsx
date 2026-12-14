import type { ActivityLog, Member, MembershipSummary, UserSummary } from '../../api/types/shell';
import type { ReactNode } from 'react';
import type { AppNavigationTarget } from '../../app/appNavigationModel';
import { DashboardIcon, ShellIcon } from '../../app/shellIcons';
import { MediaWithPlaceholder } from '../../components/MediaPlaceholder';
import { Avatar, MobileWorkspaceTopbar, StatusBadge } from '../../components/ui-kit';
import { formatDateTime } from '../../lib/ui';
import { familyActivityIconName } from './FamilyActivityViewerModel';
import type { FamilyOverlayMode, FamilyStatCard } from './FamilySettings';

export function FamilyMobileView(props: {
  familyName?: string;
  familyMotto?: string;
  familyLocation?: string;
  familyFoodPreferences?: string[];
  familyFoodAvoidances?: string[];
  familyHeroImageUrl?: string;
  members: Member[];
  currentUser: UserSummary | null;
  membership?: MembershipSummary | null;
  isOwner: boolean;
  showModelUsageEntry?: boolean;
  familyStatCards: FamilyStatCard[];
  familyOwnerMember?: Member;
  activityLogs: ActivityLog[];
  activityPhase?: 'loading' | 'empty' | 'ready' | 'error';
  hasRefreshError?: boolean;
  onActivityRetry?: () => void;
  notificationCenter?: ReactNode;
  resolveAssetUrl: (url?: string) => string | undefined;
  onOverlayChange: (mode: FamilyOverlayMode) => void;
  onNavigate: (target: AppNavigationTarget) => void;
  onActivityViewerOpen: () => void;
  onMemberEdit: (member: Member) => void;
  onLogout?: () => void;
}) {
  const showModelUsageEntry = props.showModelUsageEntry ?? true;
  const foodPreferences = props.familyFoodPreferences ?? [];
  const foodAvoidances = props.familyFoodAvoidances ?? [];

  return (
    <section className="mobile-family-page" aria-label="家庭">
      <MobileWorkspaceTopbar className="mobile-family-topbar" actions={props.notificationCenter} />

      <header className="mobile-family-hero">
        <div className="mobile-family-hero-body">
          <div className="mobile-family-hero-top">
            <div className="mobile-family-cover">
              <MediaWithPlaceholder
                src={props.resolveAssetUrl(props.familyHeroImageUrl)}
                alt={props.familyName ?? '家庭厨房'}
              />
            </div>

            <div className="mobile-family-hero-copy">
              <h1>{props.familyName ?? '我的家庭'}</h1>
              <div className="mobile-family-meta-row" aria-label="家庭信息">
                {props.familyLocation ? (
                  <span className="mobile-family-meta-chip">
                    <DashboardIcon name="map-pin" />
                    {props.familyLocation}
                  </span>
                ) : props.isOwner ? (
                  <button
                    type="button"
                    className="mobile-family-meta-chip is-prompt"
                    onClick={() => props.onOverlayChange('family')}
                  >
                    <DashboardIcon name="map-pin" />
                    补充位置
                  </button>
                ) : (
                  <span className="mobile-family-meta-chip is-empty">
                    <DashboardIcon name="map-pin" />
                    未填写位置
                  </span>
                )}
                <span className="mobile-family-meta-chip">
                  <DashboardIcon name="family" />
                  {props.members.length} 位成员
                </span>
              </div>
              <p className={props.familyMotto ? 'mobile-family-motto' : 'mobile-family-motto is-empty'}>
                {props.familyMotto || (props.isOwner
                  ? '补充一句家庭口号，方便家人一眼认出厨房。'
                  : '查看家庭成员、协作权限与自己的账号信息。')}
              </p>
            </div>
          </div>

          {(foodPreferences.length > 0 || foodAvoidances.length > 0) ? (
            <div className="mobile-family-taste-strip" aria-label="全家口味与忌口">
              {foodPreferences.length > 0 ? (
                <span className="mobile-family-taste-group">
                  <span className="mobile-family-taste-label">口味</span>
                  {foodPreferences.slice(0, 3).map((item) => (
                    <span key={`m-pref-${item}`} className="mobile-family-taste-chip is-pref">{item}</span>
                  ))}
                  {foodPreferences.length > 3 ? (
                    <span className="mobile-family-taste-chip is-more">+{foodPreferences.length - 3}</span>
                  ) : null}
                </span>
              ) : null}
              {foodPreferences.length > 0 && foodAvoidances.length > 0 ? (
                <span className="mobile-family-taste-divider" aria-hidden="true" />
              ) : null}
              {foodAvoidances.length > 0 ? (
                <span className="mobile-family-taste-group">
                  <span className="mobile-family-taste-label">忌口</span>
                  {foodAvoidances.slice(0, 3).map((item) => (
                    <span key={`m-avoid-${item}`} className="mobile-family-taste-chip is-avoid">{item}</span>
                  ))}
                  {foodAvoidances.length > 3 ? (
                    <span className="mobile-family-taste-chip is-more">+{foodAvoidances.length - 3}</span>
                  ) : null}
                </span>
              ) : null}
            </div>
          ) : props.isOwner ? (
            <div className="mobile-family-taste-strip">
              <button
                type="button"
                className="mobile-family-taste-chip is-prompt"
                onClick={() => props.onOverlayChange('family')}
              >
                <DashboardIcon name="plus" />
                设置全家口味与忌口
              </button>
            </div>
          ) : null}

          <div className="mobile-family-actions">
            {props.isOwner ? (
              <button className="mobile-family-primary" type="button" onClick={() => props.onOverlayChange('invite')}>
                <DashboardIcon name="plus" />
                邀请成员
              </button>
            ) : (
              <button className="mobile-family-primary" type="button" onClick={() => props.onOverlayChange('profile')}>
                <DashboardIcon name="user-plus" />
                编辑个人信息
              </button>
            )}
            <button
              className="mobile-family-secondary"
              type="button"
              onClick={() => props.onOverlayChange(props.isOwner ? 'family' : 'password')}
            >
              <DashboardIcon name={props.isOwner ? 'edit' : 'lock'} />
              {props.isOwner ? '编辑家庭' : '修改密码'}
            </button>
          </div>
        </div>

        {props.familyStatCards.length > 0 ? (
          <div className="mobile-family-stat-strip" role="region" aria-label="家庭摘要">
            {props.familyStatCards.map((item) => (
              <button
                key={item.label}
                type="button"
                onClick={() => {
                  if (item.label === '家庭成员') {
                    document.getElementById('mobile-family-members')?.scrollIntoView({ block: 'start', behavior: 'smooth' });
                  } else if (item.label === '家庭信息') {
                    props.onOverlayChange(props.isOwner ? 'family' : 'profile');
                  } else if (item.label === '待采购') {
                    props.onNavigate({ workspace: 'ingredients' });
                  } else if (item.label === '我的记录') {
                    props.onNavigate({ workspace: 'eat', view: 'history' });
                  } else {
                    document.getElementById('mobile-family-activity')?.scrollIntoView({ block: 'start', behavior: 'smooth' });
                  }
                }}
              >
                <strong>
                  {item.value}
                  {item.unit ? <small>{item.unit}</small> : null}
                </strong>
                <span>{item.label}</span>
              </button>
            ))}
          </div>
        ) : null}
      </header>

      <section id="mobile-family-members" className="mobile-family-panel" aria-labelledby="mobile-family-members-heading">
        <div className="mobile-family-section-head">
          <div className="mobile-family-section-title">
            <h2 id="mobile-family-members-heading">家庭成员</h2>
            <span className="mobile-family-count-chip">{props.members.length} 人</span>
          </div>
          {props.isOwner ? (
            <button
              className="mobile-family-head-action"
              type="button"
              onClick={() => props.onOverlayChange('invite')}
            >
              <DashboardIcon name="plus" />
              新增
            </button>
          ) : null}
        </div>

        <div className="mobile-family-member-list">
          {props.members.map((member) => (
            <article key={member.id} className="mobile-family-member-card">
              <Avatar label={member.display_name} seed={member.avatar_seed} imageUrl={member.avatar_image?.url} large />
              <div className="mobile-family-member-copy">
                <div className="mobile-family-member-title">
                  <strong>{member.display_name}</strong>
                  <StatusBadge tone={member.role === 'Owner' ? 'plan' : 'neutral'} size="compact">
                    {member.role === 'Owner' ? '主理人' : '成员'}
                  </StatusBadge>
                  {member.id === props.currentUser?.id ? (
                    <StatusBadge tone="info" size="compact">我</StatusBadge>
                  ) : null}
                  {member.status === 'disabled' ? (
                    <StatusBadge tone="warning" size="compact">已停用</StatusBadge>
                  ) : null}
                </div>
                <small>
                  {(member.food_avoidances?.length ?? 0) > 0
                    ? `忌口：${member.food_avoidances!.slice(0, 3).join('、')}${member.food_avoidances!.length > 3 ? '…' : ''}`
                    : `@${member.username} · ${member.email ?? member.phone ?? (member.id === props.currentUser?.id ? '这是你' : '协作成员')}`}
                </small>
              </div>
              {props.isOwner ? (
                <button
                  className="mobile-family-member-edit"
                  type="button"
                  aria-label={`修改 ${member.display_name} 的信息`}
                  onClick={() => props.onMemberEdit(member)}
                >
                  <DashboardIcon name="edit" />
                </button>
              ) : (
                <i className={member.role === 'Owner' ? 'mobile-family-member-role owner' : 'mobile-family-member-role'} aria-hidden="true">
                  <DashboardIcon name={member.role === 'Owner' ? 'shield' : 'check'} />
                </i>
              )}
            </article>
          ))}
        </div>

        {!props.isOwner && props.familyOwnerMember ? (
          <article className="mobile-family-info-card">
            <span aria-hidden="true"><DashboardIcon name="shield" /></span>
            <strong>主理人管理家庭信息</strong>
            <small>{props.familyOwnerMember.display_name} · 普通成员可协作食材、采购与记录</small>
          </article>
        ) : null}
      </section>

      <section className="mobile-family-panel mobile-family-hub-panel" aria-labelledby="mobile-family-hub-heading">
        <div className="mobile-family-section-head">
          <div className="mobile-family-section-title">
            <h2 id="mobile-family-hub-heading">管理与服务</h2>
          </div>
        </div>

        {(showModelUsageEntry || props.isOwner) ? (
          <div className="mobile-family-hub-group mobile-family-model-usage-panel">
            <span className="mobile-family-hub-label">AI 与模型</span>
            <div className="mobile-family-hub-list">
              {showModelUsageEntry ? (
                <button
                  className="mobile-family-model-usage-entry"
                  type="button"
                  onClick={() => props.onNavigate({ workspace: 'family', view: 'modelUsage' })}
                >
                  <span className="mobile-family-hub-icon is-usage" aria-hidden="true">
                    <DashboardIcon name="model-usage" />
                  </span>
                  <strong>模型用量</strong>
                  <small>
                    {props.isOwner
                      ? '查看本周期费用与使用明细'
                      : '查看个人模型费用与使用明细'}
                  </small>
                  <i className="mobile-family-entry-chevron" aria-hidden="true"><DashboardIcon name="chevron" /></i>
                </button>
              ) : null}
              {props.isOwner ? (
                <button
                  className="mobile-family-model-usage-entry mobile-family-ai-services-entry"
                  type="button"
                  onClick={() => props.onNavigate({ workspace: 'family', view: 'aiServices' })}
                >
                  <span className="mobile-family-hub-icon is-ai" aria-hidden="true">
                    <DashboardIcon name="ai-service" />
                  </span>
                  <strong>AI 服务</strong>
                  <small>管理家庭的模型服务、密钥、功能与价格</small>
                  <i className="mobile-family-entry-chevron" aria-hidden="true"><DashboardIcon name="chevron" /></i>
                </button>
              ) : null}
            </div>
          </div>
        ) : null}

        <div className="mobile-family-hub-group">
          <span className="mobile-family-hub-label">记忆与数据</span>
          <div className="mobile-family-hub-list">
            <button
              className="mobile-family-hub-entry"
              type="button"
              onClick={() => props.onOverlayChange('memories')}
            >
              <span className="mobile-family-hub-icon is-memory" aria-hidden="true">
                <DashboardIcon name="sparkles" />
              </span>
              <strong>小灶记住的事</strong>
              <small>厨具条件、做饭习惯与临时约束</small>
              <i className="mobile-family-entry-chevron" aria-hidden="true"><DashboardIcon name="chevron" /></i>
            </button>
            <button
              className="mobile-family-hub-entry"
              type="button"
              onClick={() => props.onOverlayChange('archived')}
            >
              <span className="mobile-family-hub-icon is-archive" aria-hidden="true">
                <DashboardIcon name="archive" />
              </span>
              <strong>已归档条目</strong>
              <small>恢复或彻底清理已隐藏的食物、菜谱与食材</small>
              <i className="mobile-family-entry-chevron" aria-hidden="true"><DashboardIcon name="chevron" /></i>
            </button>
          </div>
        </div>
      </section>

      <section id="mobile-family-activity" className="mobile-family-panel" aria-labelledby="mobile-family-activity-heading">
        <div className="mobile-family-section-head">
          <div className="mobile-family-section-title">
            <h2 id="mobile-family-activity-heading">最近家庭动态</h2>
          </div>
          <button className="mobile-family-head-action" type="button" onClick={props.onActivityViewerOpen}>
            查看全部
            <DashboardIcon name="chevron" />
          </button>
        </div>
        {props.activityPhase === 'loading' ? (
          <div className="mobile-family-activity-skeleton" aria-label="家庭活动加载中">
            {[0, 1, 2].map((index) => (
              <span key={index} aria-hidden="true" />
            ))}
          </div>
        ) : props.activityPhase === 'error' ? (
          <div className="mobile-family-empty" role="alert">
            <strong>家庭活动暂时加载失败</strong>
            <span>稍后重试即可继续查看协作动态。</span>
            {props.onActivityRetry ? (
              <button type="button" onClick={props.onActivityRetry}>
                重试活动记录
              </button>
            ) : null}
          </div>
        ) : props.activityLogs.length > 0 ? (
          <div className="mobile-family-activity-list">
            {props.activityLogs.slice(0, 4).map((log, index) => (
              <article key={log.id} className="mobile-family-activity-item">
                <span className={`tone-${index % 4}`} aria-hidden="true">
                  <DashboardIcon name={familyActivityIconName(log)} />
                </span>
                <div className="mobile-family-activity-copy">
                  <strong>{log.actor_name ?? '家庭成员'} {log.summary}</strong>
                  <small>{formatDateTime(log.created_at)}</small>
                </div>
              </article>
            ))}
            {props.activityPhase === 'ready' && props.hasRefreshError && props.onActivityRetry ? (
              <button
                className="mobile-family-activity-refresh-warning"
                type="button"
                onClick={props.onActivityRetry}
              >
                暂时无法更新，请重试
              </button>
            ) : null}
          </div>
        ) : (
          <div className="mobile-family-empty">
            <strong>还没有家庭活动</strong>
            <span>记录餐食、采购和食材后，这里会自动更新。</span>
          </div>
        )}
      </section>

      {props.currentUser ? (
        <section className="mobile-family-panel mobile-family-me-card" aria-labelledby="mobile-family-account-heading">
          <div className="mobile-family-section-head">
            <div className="mobile-family-section-title">
              <h2 id="mobile-family-account-heading">我的账号</h2>
            </div>
            <StatusBadge tone={props.membership?.role === 'Owner' ? 'plan' : 'neutral'} size="compact">
              {props.membership?.role === 'Owner' ? '家庭主理人' : '普通成员'}
            </StatusBadge>
          </div>
          <div className="mobile-family-me-row">
            <Avatar
              label={props.currentUser.display_name}
              seed={props.currentUser.avatar_seed}
              imageUrl={props.currentUser.avatar_image?.url}
              large
            />
            <div className="mobile-family-me-copy">
              <strong>{props.currentUser.display_name}</strong>
              <small>@{props.currentUser.username} · {props.currentUser.email ?? props.currentUser.phone ?? '暂未绑定联系方式'}</small>
            </div>
          </div>
          <div className="mobile-family-account-actions">
            <button type="button" onClick={() => props.onOverlayChange('profile')}>编辑个人信息</button>
            <button type="button" onClick={() => props.onOverlayChange('password')}>修改密码</button>
          </div>
          {props.onLogout ? (
            <button
              className="mobile-family-logout-button"
              type="button"
              onClick={props.onLogout}
            >
              <ShellIcon name="logout" />
              退出登录
            </button>
          ) : null}
        </section>
      ) : null}
    </section>
  );
}
