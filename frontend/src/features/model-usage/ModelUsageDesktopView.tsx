import { PageLoadingState, StateBlock } from '../../components/ui-kit';
import { DashboardIcon } from '../../app/shellIcons';
import {
  ModelUsageEmptyState,
  ModelUsageSummary,
} from './ModelUsageOverviewSections';
import { ModelUsageBreakdown } from './ModelUsageBreakdown';
import { ModelUsageInsights } from './ModelUsageInsights';
import { ModelUsagePeriodSelector } from './ModelUsagePeriodSelector';
import type { ModelUsageWorkspaceViewProps } from './modelUsageWorkspaceViewModel';

function UsageHeader(props: Pick<ModelUsageWorkspaceViewProps, 'isOwner' | 'scope' | 'period' | 'actions' | 'onBack' | 'onOpenRequestLogs'>) {
  const title = props.scope === 'family' ? '家庭模型用量' : '我的模型用量';
  return (
    <header className="model-usage-header">
      <div className="model-usage-header-left">
        <button className="model-usage-back" type="button" onClick={props.onBack}>
          <DashboardIcon name="arrow-left" />
          <span>返回家庭</span>
        </button>
        <h1>{title}</h1>
      </div>
      <div className="model-usage-header-controls">
        {props.isOwner ? (
          <div className="model-usage-scope-toggle" aria-label="用量范围">
            <button type="button" aria-pressed={props.scope === 'family'} onClick={() => props.actions.setScope('family')}>家庭</button>
            <button type="button" aria-pressed={props.scope === 'me'} onClick={() => props.actions.setScope('me')}>我的</button>
          </div>
        ) : null}
        <ModelUsagePeriodSelector
          period={props.period}
          onChange={props.actions.setPeriod}
        />
        <div className="model-usage-page-actions">
          <button type="button" className="secondary-button" onClick={props.onOpenRequestLogs}>请求记录</button>
        </div>
      </div>
    </header>
  );
}

export function ModelUsageDesktopView(props: ModelUsageWorkspaceViewProps) {
  if (props.model.state === 'loading') {
    return (
      <PageLoadingState
        title="模型用量"
        eyebrow={props.scope === 'family' ? '正在加载家庭' : '正在加载我的'}
        description="正在读取本统计周期的费用和用量明细。"
        className="model-usage-page-loading"
      />
    );
  }
  if (props.model.state === 'error') {
    return (
      <main className="model-usage-workspace model-usage-ledger model-usage-desktop">
        <StateBlock
          status="error"
          title="模型用量加载失败"
          description={props.model.errorMessage}
          actionLabel="重新加载"
          onAction={props.actions.retry}
        />
      </main>
    );
  }

  const { overview, breakdown } = props.model;
  const dailyTrendItems = props.model.dailyTrend?.items ?? [];
  const capabilityItems = props.model.capabilityBreakdown?.items ?? [];
  return (
    <main className="model-usage-workspace model-usage-ledger model-usage-desktop" aria-busy={props.model.isRefreshing || undefined}>
      <UsageHeader {...props} />
      {props.model.isRefreshing ? <p className="model-usage-refresh-status" role="status">正在刷新当前统计周期的数据。</p> : null}
      {props.isOffline || props.model.refreshError ? (
        <p className="model-usage-refresh-error" role="status">
          {props.isOffline ? '当前离线，以下显示已缓存的数据。' : `暂时无法刷新，以下显示最近一次成功加载的数据：${props.model.refreshError}`}
        </p>
      ) : null}
      <ModelUsageSummary
        overview={overview}
        dailyTrendItems={dailyTrendItems}
        capabilityItems={capabilityItems}
        onOpenPriceSettings={props.isOwner ? props.onOpenPriceSettings : undefined}
      />
      {props.model.state === 'empty' ? (
        <ModelUsageEmptyState usageMode={overview.usage_mode} />
      ) : (
        <>
          <ModelUsageInsights
            overview={overview}
            trendWindow={props.trendWindow}
            dailyTrendItems={dailyTrendItems}
            capabilityItems={capabilityItems}
            isDailyTrendLoading={props.model.isDailyTrendLoading}
            isCapabilityBreakdownLoading={props.model.isCapabilityBreakdownLoading}
          />
          <ModelUsageBreakdown
            overview={overview}
            groupBy={props.groupBy}
            scope={props.scope}
            isOwner={props.isOwner}
            actions={props.actions}
            isBreakdownLoading={props.isBreakdownLoading}
            items={breakdown?.items ?? null}
          />
        </>
      )}
    </main>
  );
}
