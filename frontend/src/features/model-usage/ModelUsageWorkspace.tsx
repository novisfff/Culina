import { useCallback, useEffect, useState } from 'react';
import type { ModelUsageMode, ModelUsageScope, UserRole } from '../../api/types/modelUsage';
import { StateBlock } from '../../components/ui-kit';
import { ModelUsageDesktopView } from './ModelUsageDesktopView';
import { ModelUsageMobileView } from './ModelUsageMobileView';
import { ModelUsageDisabledState } from './ModelUsageOverviewSections';
import { useModelUsageQueries } from './useModelUsageQueries';
import type { ModelUsageNavigationContext, ModelUsageWorkspaceActions } from './modelUsageWorkspaceViewModel';

export interface ModelUsageWorkspaceProps {
  familyId: string;
  role: UserRole;
  usageMode?: ModelUsageMode;
  initialPeriod?: string | null;
  initialScope?: ModelUsageScope;
  isPhoneViewport: boolean;
  onBack: () => void;
  onOpenRequestLogs?: (context: ModelUsageNavigationContext) => void;
  onOpenPriceSettings?: () => void;
}

function useOnlineStatus(): boolean {
  const [isOnline, setIsOnline] = useState(
    () => (typeof navigator === 'undefined' ? true : navigator.onLine !== false),
  );
  useEffect(() => {
    if (typeof window === 'undefined') return undefined;
    const handleOnline = () => setIsOnline(true);
    const handleOffline = () => setIsOnline(false);
    window.addEventListener('online', handleOnline);
    window.addEventListener('offline', handleOffline);
    return () => {
      window.removeEventListener('online', handleOnline);
      window.removeEventListener('offline', handleOffline);
    };
  }, []);
  return isOnline;
}

export function ModelUsageWorkspace(props: ModelUsageWorkspaceProps) {
  const isOnline = useOnlineStatus();
  const isDisabled = props.usageMode === 'off';
  const queries = useModelUsageQueries({
    familyId: props.familyId,
    role: props.role,
    initialPeriod: props.initialPeriod,
    initialScope: props.initialScope,
    enabled: !isDisabled,
  });
  const retry = useCallback(() => {
    void queries.overviewQuery.refetch();
    void queries.breakdownQuery.refetch();
    void queries.dailyTrendQuery.refetch();
    void queries.capabilityBreakdownQuery.refetch();
  }, [
    queries.breakdownQuery,
    queries.capabilityBreakdownQuery,
    queries.dailyTrendQuery,
    queries.overviewQuery,
  ]);
  const actions: ModelUsageWorkspaceActions = {
    ...queries.actions,
    retry,
  };

  if (!props.familyId) {
    return (
      <main className="model-usage-workspace">
        <StateBlock
          status="empty"
          title="暂时没有家庭上下文"
          description="返回家庭页后，确认当前账号已加入一个家庭。"
          actionLabel="返回家庭"
          onAction={props.onBack}
        />
      </main>
    );
  }

  if (isDisabled) {
    return (
      <main className="model-usage-workspace model-usage-ledger">
        <ModelUsageDisabledState onBack={props.onBack} />
      </main>
    );
  }

  const View = props.isPhoneViewport ? ModelUsageMobileView : ModelUsageDesktopView;

  return (
    <View
      model={queries.viewModel}
      isOwner={queries.isOwner}
      scope={queries.scope}
      period={queries.period}
      groupBy={queries.groupBy}
      trendWindow={queries.trendWindow}
      isBreakdownLoading={queries.activeBreakdownQuery.isLoading}
      isOffline={!isOnline}
      actions={actions}
      onBack={props.onBack}
      onOpenRequestLogs={() => props.onOpenRequestLogs?.({ period: queries.period, scope: queries.scope })}
      onOpenPriceSettings={props.onOpenPriceSettings}
    />
  );
}
