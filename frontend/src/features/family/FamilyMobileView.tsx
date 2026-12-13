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
  return (
    <section className="mobile-family-page" aria-label="家庭">
      <MobileWorkspaceTopbar className="mobile-family-topbar" actions={props.notificationCenter} />

      <header className="mobile-family-hero">
        <div className="mobile-family-cover">
          <MediaWithPlaceholder
            src={props.resolveAssetUrl(props.familyHeroImageUrl)}
            alt={props.familyName ?? '家庭厨房'}
          />
        </div>
        <div className="mobile-family-hero-copy">
          <h1>{props.familyName ?? '我的家庭'}</h1>
          <p>{props.familyMotto || '管理家庭成员、权限和协作邀请，让一家人的厨房协作保持同步。'}</p>
          <div className="mobile-family-meta-row" aria-label="家庭信息">
            <span>
              <DashboardIcon name="map-pin" />
              {props.familyLocation || '还没有填写位置'}
            </span>
            <span>
              <DashboardIcon name="family" />
              {props.members.length} 位成员
            </span>
          </div>
        </div>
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
            {props.isOwner ? '家庭信息' : '修改密码'}
          </button>
        </div>
      </header>

      <section className="mobile-family-stat-strip" aria-label="家庭摘要">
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
            <span className={`mobile-family-stat-icon tone-${item.tone}`}>
              <DashboardIcon name={item.icon} />
            </span>
            <strong>
              {item.value}
              {item.unit && <small>{item.unit}</small>}
            </strong>
            <span>{item.label}</span>
          </button>
        ))}
      </section>

      {(showModelUsageEntry || props.isOwner) ? (
        <section className="mobile-family-panel mobile-family-model-usage-panel" aria-labelledby="mobile-family-model-usage-heading">
          <div className="mobile-family-section-head">
            <h2 id="mobile-family-model-usage-heading">家庭 AI 服务</h2>
          </div>
          {showModelUsageEntry ? (
            <button
              className="mobile-family-model-usage-entry"
              type="button"
              onClick={() => props.onNavigate({ workspace: 'family', view: 'modelUsage' })}
            >
              <span aria-hidden="true"><DashboardIcon name="model-usage" /></span>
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
              <span aria-hidden="true"><DashboardIcon name="ai-service" /></span>
              <strong>AI 服务</strong>
              <small>管理家庭的模型服务、密钥、功能与价格</small>
              <i className="mobile-family-entry-chevron" aria-hidden="true"><DashboardIcon name="chevron" /></i>
            </button>
          ) : null}
        </section>
      ) : null}

      <section className="mobile-family-panel mobile-family-memories-panel" aria-labelledby="mobile-family-memories-heading">
        <div className="mobile-family-section-head">
          <h2 id="mobile-family-memories-heading">小灶记住的事</h2>
        </div>
        <button
          className="mobile-family-memories-entry"
          type="button"
          onClick={() => props.onOverlayChange('memories')}
        >
          <span aria-hidden="true"><DashboardIcon name="list" /></span>
          <strong>管理厨具、习惯与临时约束</strong>
          <small>支持按条选择「仅我可见」或「共享给全家」</small>
          <i className="mobile-family-entry-chevron" aria-hidden="true"><DashboardIcon name="chevron" /></i>
        </button>
      </section>

      <section className="mobile-family-panel mobile-family-archived-panel" aria-labelledby="mobile-family-archived-heading">
        <div className="mobile-family-section-head">
          <h2 id="mobile-family-archived-heading">已归档条目</h2>
        </div>
        <button
          className="mobile-family-memories-entry"
          type="button"
          onClick={() => props.onOverlayChange('archived')}
        >
          <span aria-hidden="true"><DashboardIcon name="list" /></span>
          <strong>查看已隐藏的食物与食材</strong>
          <small>随时可恢复，无历史引用也可彻底删除</small>
          <i className="mobile-family-entry-chevron" aria-hidden="true"><DashboardIcon name="chevron" /></i>
        </button>
      </section>

      {props.currentUser && (
        <section className="mobile-family-panel mobile-family-me-card">
          <div className="mobile-family-section-head">
            <h2>我的账号</h2>
          </div>
          <div className="mobile-family-me-row">
            <Avatar
              label={props.currentUser.display_name}
              seed={props.currentUser.avatar_seed}
              imageUrl={props.currentUser.avatar_image?.url}
              large
            />
            <div>
              <strong>{props.currentUser.display_name}</strong>
              <span>{props.membership?.role === 'Owner' ? '家庭主理人' : '成员'} · {props.currentUser.username}</span>
              <small>{props.currentUser.email ?? props.currentUser.phone ?? '还没有联系方式'}</small>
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
      )}

      <section id="mobile-family-members" className="mobile-family-panel">
        <div className="mobile-family-section-head">
          <h2>家庭成员 <span>{props.members.length} 人</span></h2>
          {props.isOwner && (
            <button type="button" onClick={() => props.onOverlayChange('invite')}>
              新增
              <DashboardIcon name="plus" />
            </button>
          )}
        </div>
        <div className="mobile-family-member-list">
          {props.members.map((member) => (
            <article key={member.id} className="mobile-family-member-card">
              <Avatar label={member.display_name} seed={member.avatar_seed} imageUrl={member.avatar_image?.url} large />
              <div>
                <div className="mobile-family-member-title">
                  <strong>{member.display_name}</strong>
                  {member.status === 'disabled' ? (
                    <StatusBadge tone="warning" size="compact">已停用</StatusBadge>
                  ) : null}
                </div>
                <span>{member.role === 'Owner' ? '主理人' : member.id === props.currentUser?.id ? '这是你' : '成员'} · {member.username}</span>
                <small>
                  {(member.food_avoidances?.length ?? 0) > 0
                    ? `忌口：${member.food_avoidances!.slice(0, 3).join('、')}${member.food_avoidances!.length > 3 ? '…' : ''}`
                    : member.email ?? member.phone ?? '还没有联系方式'}
                </small>
              </div>
              {props.isOwner ? (
                <button type="button" aria-label={`修改 ${member.display_name} 的信息`} onClick={() => props.onMemberEdit(member)}>
                  <DashboardIcon name="edit" />
                </button>
              ) : (
                <i className={member.role === 'Owner' ? 'owner' : ''}>
                  <DashboardIcon name={member.role === 'Owner' ? 'shield' : 'check'} />
                </i>
              )}
            </article>
          ))}
        </div>
      </section>

      <section id="mobile-family-activity" className="mobile-family-panel">
        <div className="mobile-family-section-head">
          <h2>家庭活动</h2>
          <button type="button" onClick={props.onActivityViewerOpen}>
            全部
            <DashboardIcon name="list" />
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
            {props.onActivityRetry && (
              <button type="button" onClick={props.onActivityRetry}>
                重试活动记录
              </button>
            )}
          </div>
        ) : props.activityLogs.length > 0 ? (
          <div className="mobile-family-activity-list">
            {props.activityLogs.slice(0, 4).map((log, index) => (
              <article key={log.id} className="mobile-family-activity-item">
                <span className={`tone-${index % 4}`}>
                  <DashboardIcon name={familyActivityIconName(log)} />
                </span>
                <div>
                  <strong>{log.actor_name ?? '家庭成员'} {log.summary}</strong>
                  <small>{formatDateTime(log.created_at)}</small>
                </div>
              </article>
            ))}
            {props.activityPhase === 'ready' && props.hasRefreshError && props.onActivityRetry && (
              <button
                className="mobile-family-activity-refresh-warning"
                type="button"
                onClick={props.onActivityRetry}
              >
                暂时无法更新，请重试
              </button>
            )}
          </div>
        ) : (
          <div className="mobile-family-empty">
            <strong>还没有家庭活动</strong>
            <span>记录餐食、采购和食材后，这里会自动更新。</span>
          </div>
        )}
      </section>

      {!props.isOwner ? (
        <section className="mobile-family-panel">
          <div className="mobile-family-section-head">
            <h2>协作权限</h2>
          </div>
          <div className="mobile-family-action-list">
            <button type="button" onClick={() => props.onNavigate({ workspace: 'ingredients' })}>
              <span><DashboardIcon name="check" /></span>
              <strong>参与厨房协作</strong>
              <small>添加食材、更新采购、记录餐食和查看菜谱</small>
            </button>
            {props.familyOwnerMember && (
              <article className="mobile-family-info-card">
                <span><DashboardIcon name="shield" /></span>
                <strong>主理人管理家庭信息</strong>
                <small>{props.familyOwnerMember.display_name} · {props.familyOwnerMember.username}</small>
              </article>
            )}
          </div>
        </section>
      ) : null}
    </section>
  );
}
