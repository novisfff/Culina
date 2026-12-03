import type {
  ModelUsageGroupBy,
  ModelUsageScope,
} from '../../api/types/modelUsage';
import type { ModelUsageWorkspaceViewModel } from './modelUsageModel';
import type { ModelUsageTrendWindow } from './modelUsageChartModel';

export type ModelUsageNavigationContext = { period: string; scope: ModelUsageScope };

export type ModelUsageWorkspaceActions = {
  setScope: (scope: ModelUsageScope) => void;
  setPeriod: (period: string) => void;
  setGroupBy: (groupBy: ModelUsageGroupBy) => void;
  retry: () => void;
};

export type ModelUsageWorkspaceViewProps = {
  model: ModelUsageWorkspaceViewModel;
  isOwner: boolean;
  scope: ModelUsageScope;
  period: string;
  groupBy: ModelUsageGroupBy;
  trendWindow: ModelUsageTrendWindow;
  isBreakdownLoading: boolean;
  isOffline: boolean;
  actions: ModelUsageWorkspaceActions;
  onBack: () => void;
  onOpenRequestLogs: () => void;
  onOpenPriceSettings?: () => void;
};
