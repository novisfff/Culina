import type { ModelUsageNavigationContext } from '../features/model-usage/modelUsageWorkspaceViewModel';
import { lazy, Suspense, useState, type ComponentProps } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import { queryKeys } from '../api/queryKeys';
import type { AppNavigationState } from './appNavigationModel';
import { canRenderFamilyAiServices } from './appNavigationModel';
import type { FamilyDetail, Member, MembershipSummary, UserSummary } from '../api/types/shell';
import { PageLoadingState } from '../components/ui-kit';

const FamilySettings = lazy(() => import('./routeEntries/family').then((module) => module.loadFamilySettings()));
const ModelUsageWorkspace = lazy(() => import('./routeEntries/modelUsage').then((module) => module.loadModelUsageWorkspace()));
const ModelUsageRequestLogsPage = lazy(() => import('./routeEntries/modelUsage').then((module) => module.loadModelUsageRequestLogs()));
const FamilyModelSettingsWorkspace = lazy(() => import('./routeEntries/modelUsage').then((module) => module.loadFamilyModelSettings()));

type FamilySettingsProps = ComponentProps<typeof FamilySettings>;

export type AppFamilyWorkspaceProps = {
  state: AppNavigationState;
  isOwner: boolean;
  family: FamilyDetail | null;
  isFamilyLoading?: boolean;
  familyQueryError: unknown;
  onRetryFamily?: () => void;
  members: Member[];
  currentUser: UserSummary | null;
  membership: MembershipSummary | null;
  familyHeroImageUrl?: string;
  familyStatCards: FamilySettingsProps['familyStatCards'];
  currentUserRecentLogs: FamilySettingsProps['currentUserRecentLogs'];
  familyOwnerMember: FamilySettingsProps['familyOwnerMember'];
  activityQuery: FamilySettingsProps['activityQuery'];
  activityPhase: FamilySettingsProps['activityPhase'];
  isPhoneViewport: boolean;
  notificationCenter: FamilySettingsProps['notificationCenter'];
  overlayMode: FamilySettingsProps['overlayMode'];
  editingMember: FamilySettingsProps['editingMember'];
  inviteForm: FamilySettingsProps['inviteForm'];
  profileForm: FamilySettingsProps['profileForm'];
  memberEditForm: FamilySettingsProps['memberEditForm'];
  passwordForm: FamilySettingsProps['passwordForm'];
  familyForm: FamilySettingsProps['familyForm'];
  isCreatingMember: FamilySettingsProps['isCreatingMember'];
  isUpdatingProfile: FamilySettingsProps['isUpdatingProfile'];
  isUpdatingMember: FamilySettingsProps['isUpdatingMember'];
  isMutatingMemberLifecycle?: FamilySettingsProps['isMutatingMemberLifecycle'];
  isUpdatingPassword: FamilySettingsProps['isUpdatingPassword'];
  isUpdatingFamily: FamilySettingsProps['isUpdatingFamily'];
  inviteFormError?: FamilySettingsProps['inviteFormError'];
  passwordFormError?: FamilySettingsProps['passwordFormError'];
  familyFormError: FamilySettingsProps['familyFormError'];
  profileFormError?: FamilySettingsProps['profileFormError'];
  memberEditFormError?: FamilySettingsProps['memberEditFormError'];
  memberLifecycleError?: FamilySettingsProps['memberLifecycleError'];
  resetPasswordResult?: FamilySettingsProps['resetPasswordResult'];
  profileImageControls: FamilySettingsProps['profileImageControls'];
  familyImageControls: FamilySettingsProps['familyImageControls'];
  resolveAssetUrl: FamilySettingsProps['resolveAssetUrl'];
  onOverlayChange: FamilySettingsProps['onOverlayChange'];
  onNavigate: FamilySettingsProps['onNavigate'];
  onMemberEdit: FamilySettingsProps['onMemberEdit'];
  onInviteFormChange: FamilySettingsProps['onInviteFormChange'];
  onProfileFormChange: FamilySettingsProps['onProfileFormChange'];
  onMemberEditFormChange: FamilySettingsProps['onMemberEditFormChange'];
  onPasswordFormChange: FamilySettingsProps['onPasswordFormChange'];
  onFamilyFormChange: FamilySettingsProps['onFamilyFormChange'];
  onInviteSubmit: FamilySettingsProps['onInviteSubmit'];
  onProfileSubmit: FamilySettingsProps['onProfileSubmit'];
  onMemberEditSubmit: FamilySettingsProps['onMemberEditSubmit'];
  onDisableMember?: FamilySettingsProps['onDisableMember'];
  onEnableMember?: FamilySettingsProps['onEnableMember'];
  onRemoveMember?: FamilySettingsProps['onRemoveMember'];
  onTransferOwnership?: FamilySettingsProps['onTransferOwnership'];
  onResetMemberPassword?: FamilySettingsProps['onResetMemberPassword'];
  onPasswordSubmit: FamilySettingsProps['onPasswordSubmit'];
  onFamilySubmit: FamilySettingsProps['onFamilySubmit'];
  onLogout?: FamilySettingsProps['onLogout'];
};

export function AppFamilyWorkspace(props: AppFamilyWorkspaceProps) {
  const familyView = props.state.family.view;
  const familyId = props.family?.id ?? '';
  const aiStatusQuery = useQuery({
    queryKey: queryKeys.aiStatus(familyId),
    queryFn: api.getAiStatus,
    enabled: Boolean(familyId),
    staleTime: 60_000,
  });
  const usageMode = aiStatusQuery.data?.usage_mode ?? 'simple';
  const [usageContext, setUsageContext] = useState<(ModelUsageNavigationContext & { familyId: string }) | null>(null);
  const activeUsageContext = usageContext?.familyId === props.family?.id ? usageContext : null;
  const navigateUsage = (view: 'modelUsage' | 'modelUsageRequests', context: ModelUsageNavigationContext) => {
    setUsageContext({ ...context, familyId });
    props.onNavigate({ workspace: 'family', view, period: context.period });
  };
  const routeFallback = (title: string, description: string) => (
    <PageLoadingState title={title} description={description} eyebrow="正在准备" />
  );
  if (canRenderFamilyAiServices(familyView, props.isOwner)) {
    return (
      <Suspense fallback={routeFallback('家庭 AI 服务', '正在加载服务配置页面，请稍候。')}>
        <FamilyModelSettingsWorkspace
          familyId={familyId}
          role={props.membership?.role ?? 'Member'}
          isPhoneViewport={props.isPhoneViewport}
          onBack={() => props.onNavigate({ workspace: 'family', view: 'profile' })}
        />
      </Suspense>
    );
  }
  if (familyView === 'modelUsageRequests') {
    return (
      <Suspense fallback={routeFallback('请求记录', '正在加载请求明细页面，请稍候。')}>
        <ModelUsageRequestLogsPage
          familyId={familyId}
          role={props.membership?.role ?? 'Member'}
          usageMode={usageMode}
          initialPeriod={props.state.family.period}
          initialScope={activeUsageContext?.scope}
          isPhoneViewport={props.isPhoneViewport}
          onBack={(context) => (usageMode === 'off'
            ? props.onNavigate({ workspace: 'family', view: 'profile' })
            : navigateUsage('modelUsage', context))}
        />
      </Suspense>
    );
  }
  if (familyView === 'modelUsage') {
    return (
      <Suspense fallback={routeFallback('模型用量', '正在加载模型用量页面，请稍候。')}>
        <ModelUsageWorkspace
          familyId={familyId}
          role={props.membership?.role ?? 'Member'}
          usageMode={usageMode}
          initialPeriod={props.state.family.period}
          initialScope={activeUsageContext?.scope}
          isPhoneViewport={props.isPhoneViewport}
          onBack={() => props.onNavigate({ workspace: 'family', view: 'profile' })}
          onOpenRequestLogs={(context) => navigateUsage('modelUsageRequests', context)}
          onOpenPriceSettings={props.isOwner ? () => props.onNavigate({ workspace: 'family', view: 'aiServices' }) : undefined}
        />
      </Suspense>
    );
  }
  return (
    <Suspense fallback={routeFallback('家庭信息', '正在加载家庭设置页面，请稍候。')}>
      <FamilySettings
        family={props.family}
        isLoading={props.isFamilyLoading ?? (!props.family && !props.familyQueryError)}
        errorMessage={props.familyQueryError instanceof Error ? props.familyQueryError.message : null}
        onRetryFamily={props.onRetryFamily}
        members={props.members}
        currentUser={props.currentUser}
        membership={props.membership}
        isOwner={props.isOwner}
        showModelUsageEntry={usageMode !== 'off'}
        familyHeroImageUrl={props.familyHeroImageUrl}
        familyStatCards={props.familyStatCards}
        currentUserRecentLogs={props.currentUserRecentLogs}
        familyOwnerMember={props.familyOwnerMember}
        activityQuery={props.activityQuery}
        activityPhase={props.activityPhase}
        isPhoneViewport={props.isPhoneViewport}
        notificationCenter={props.notificationCenter}
        overlayMode={props.overlayMode}
        editingMember={props.editingMember}
        inviteForm={props.inviteForm}
        profileForm={props.profileForm}
        memberEditForm={props.memberEditForm}
        passwordForm={props.passwordForm}
        familyForm={props.familyForm}
        isCreatingMember={props.isCreatingMember}
        isUpdatingProfile={props.isUpdatingProfile}
        isUpdatingMember={props.isUpdatingMember}
        isMutatingMemberLifecycle={props.isMutatingMemberLifecycle}
        isUpdatingPassword={props.isUpdatingPassword}
        isUpdatingFamily={props.isUpdatingFamily}
        inviteFormError={props.inviteFormError}
        passwordFormError={props.passwordFormError}
        familyFormError={props.familyFormError}
        profileFormError={props.profileFormError}
        memberEditFormError={props.memberEditFormError}
        memberLifecycleError={props.memberLifecycleError}
        resetPasswordResult={props.resetPasswordResult}
        profileImageControls={props.profileImageControls}
        familyImageControls={props.familyImageControls}
        resolveAssetUrl={props.resolveAssetUrl}
        onOverlayChange={props.onOverlayChange}
        onNavigate={props.onNavigate}
        onMemberEdit={props.onMemberEdit}
        onInviteFormChange={props.onInviteFormChange}
        onProfileFormChange={props.onProfileFormChange}
        onMemberEditFormChange={props.onMemberEditFormChange}
        onPasswordFormChange={props.onPasswordFormChange}
        onFamilyFormChange={props.onFamilyFormChange}
        onInviteSubmit={props.onInviteSubmit}
        onProfileSubmit={props.onProfileSubmit}
        onMemberEditSubmit={props.onMemberEditSubmit}
        onDisableMember={props.onDisableMember}
        onEnableMember={props.onEnableMember}
        onRemoveMember={props.onRemoveMember}
        onTransferOwnership={props.onTransferOwnership}
        onResetMemberPassword={props.onResetMemberPassword}
        onPasswordSubmit={props.onPasswordSubmit}
        onFamilySubmit={props.onFamilySubmit}
        onLogout={props.onLogout}
      />
    </Suspense>
  );
}
