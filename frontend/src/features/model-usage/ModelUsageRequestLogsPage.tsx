import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '../../api/client';
import { queryKeys } from '../../api/queryKeys';
import type { ModelUsageMode, ModelUsageScope, UserRole } from '../../api/types/modelUsage';
import { DashboardIcon } from '../../app/shellIcons';
import { DateRangePickerField, DropdownSelect, StateBlock } from '../../components/ui-kit';
import { currentModelUsagePeriod } from './useModelUsageQueries';
import type { ModelUsageNavigationContext } from './modelUsageWorkspaceViewModel';
import { businessDateKey } from '../../lib/date';
import { MODEL_USAGE_CAPABILITY_OPTIONS } from './modelUsageOptions';
import { ModelUsageRequestLogs } from './ModelUsageRequestLogs';
import type { ModelUsageRequestLogFilters } from './modelUsageRequestLogsModel';
import { useModelUsageRequestLogs } from './useModelUsageRequestLogs';

type Props = {
  familyId: string;
  role: UserRole;
  usageMode?: ModelUsageMode;
  initialPeriod?: string | null;
  initialScope?: ModelUsageScope;
  isPhoneViewport: boolean;
  onBack: (context: ModelUsageNavigationContext) => void;
};

const capabilityOptions = [
  { value: '', label: '全部功能' },
  ...Object.entries(MODEL_USAGE_CAPABILITY_OPTIONS).map(([value, option]) => ({ value, label: option.label })),
];

const statusOptions = [
  { value: '', label: '全部状态' },
  { value: 'priced', label: '已定价' },
  { value: 'estimated', label: '含估算' },
  { value: 'unpriced', label: '未定价' },
];

export function ModelUsageRequestLogsPage(props: Props) {
  const isDisabled = props.usageMode === 'off';
  const logs = useModelUsageRequestLogs({
    familyId: props.familyId,
    role: props.role,
    initialPeriod: props.initialPeriod,
    initialScope: props.initialScope,
    enabled: !isDisabled,
  });
  const { draftFilters, filters, requestQuery } = logs;
  const isFamilyScope = logs.scope === 'family';

  const providerSettingsQuery = useQuery({
    queryKey: queryKeys.familyModelSettings(props.familyId),
    queryFn: () => api.getSettings(),
    enabled: !isDisabled && isFamilyScope && logs.isOwner && Boolean(props.familyId) && typeof api.getSettings === 'function',
    staleTime: 60_000,
    retry: false,
  });

  const providerNames = useMemo(() => {
    const profiles = providerSettingsQuery.data?.provider_profiles;
    if (!profiles?.length) return undefined;
    return Object.fromEntries(profiles.map((profile) => [profile.id, profile.display_name]));
  }, [providerSettingsQuery.data?.provider_profiles]);

  const providerOptions = useMemo(() => {
    const profiles = providerSettingsQuery.data?.provider_profiles ?? [];
    if (!profiles.length) return [];
    const options = [
      { value: '', label: '全部服务' },
      ...profiles.map((profile) => ({ value: profile.id, label: profile.display_name })),
    ];
    if (draftFilters.provider && !options.some((option) => option.value === draftFilters.provider)) {
      options.push({ value: draftFilters.provider, label: draftFilters.provider });
    }
    return options;
  }, [providerSettingsQuery.data?.provider_profiles, draftFilters.provider]);

  const [showAdvanced, setShowAdvanced] = useState(false);
  const filtersDirty = ['dateFrom', 'dateTo', 'capability', 'status', 'provider', 'model'].some(
    (key) => draftFilters[key as keyof ModelUsageRequestLogFilters] !== filters[key as keyof ModelUsageRequestLogFilters],
  );
  const hasAdvancedFilter = Boolean(
    isFamilyScope && (filters.provider || filters.model || draftFilters.provider || draftFilters.model),
  );

  const appliedSummary = [
    `${filters.dateFrom} 至 ${filters.dateTo}`,
    capabilityOptions.find((option) => option.value === filters.capability)?.label ?? '全部功能',
    statusOptions.find((option) => option.value === filters.status)?.label ?? '全部状态',
    isFamilyScope && filters.provider ? `服务：${providerNames?.[filters.provider] || filters.provider}` : '',
    isFamilyScope && filters.model ? `模型：${filters.model}` : '',
  ].filter(Boolean).join(' · ');

  const pageItemCount = logs.page?.items.length ?? 0;
  const pageTotal = logs.page?.total ?? 0;
  const pageOffset = logs.page?.offset ?? 0;
  const rangeStart = pageItemCount > 0 ? pageOffset + 1 : 0;
  const rangeEnd = pageOffset + pageItemCount;

  if (isDisabled) {
    return (
      <main className={`model-usage-workspace model-usage-request-logs-page model-usage-request-ledger ${props.isPhoneViewport ? 'is-mobile' : ''}`}>
        <StateBlock
          status="empty"
          title="已关闭模型用量记录"
          description="当前服务已关闭模型用量记录，如需查看明细请联系管理员在服务端开启用量统计。"
          actionLabel="返回"
          onAction={() => props.onBack({ period: props.initialPeriod ?? currentModelUsagePeriod(), scope: logs.scope })}
        />
      </main>
    );
  }

  const paginationFooter = logs.page ? (
    <nav className="model-usage-request-pagination" aria-label="请求记录分页">
      <span className="model-usage-request-page-range model-usage-number">
        {pageItemCount > 0
          ? `显示第 ${rangeStart.toLocaleString('zh-CN')}–${rangeEnd.toLocaleString('zh-CN')} 条，共 ${pageTotal.toLocaleString('zh-CN')} 条`
          : '共 0 条记录'}
      </span>
      <div className="model-usage-request-page-nav">
        <button
          type="button"
          disabled={requestQuery.isFetching || filters.page === 0}
          onClick={() => logs.actions.setPage(filters.page - 1)}
        >
          上一页
        </button>
        <span className="model-usage-request-page-indicator model-usage-number">
          第 {filters.page + 1} / {logs.totalPages} 页
        </span>
        <button
          type="button"
          disabled={requestQuery.isFetching || filters.page + 1 >= logs.totalPages}
          onClick={() => logs.actions.setPage(filters.page + 1)}
        >
          下一页
        </button>
      </div>
    </nav>
  ) : null;

  return (
    <main className={`model-usage-workspace model-usage-request-logs-page model-usage-request-ledger ${props.isPhoneViewport ? 'is-mobile' : ''}`}>
      <header className="model-usage-request-page-header">
        <div className="model-usage-request-page-left">
          <button
            type="button"
            className="model-usage-back model-usage-request-page-back"
            aria-label="返回模型用量"
            onClick={() => props.onBack({ period: props.initialPeriod ?? currentModelUsagePeriod(), scope: logs.scope })}
          >
            <DashboardIcon name="arrow-left" />
            <span>返回模型用量</span>
          </button>
          <div className="model-usage-request-page-copy">
            <h1>请求记录</h1>
            <small>{isFamilyScope ? '查看家庭的每次模型用量与费用' : '查看我的每次模型用量'}</small>
          </div>
        </div>
        {logs.isOwner ? (
          <div className="model-usage-scope-toggle" aria-label="记录范围">
            <button type="button" aria-pressed={logs.scope === 'family'} onClick={() => logs.actions.setScope('family')}>家庭</button>
            <button type="button" aria-pressed={logs.scope === 'me'} onClick={() => logs.actions.setScope('me')}>我的</button>
          </div>
        ) : null}
      </header>

      <section className={`model-usage-request-filters ${showAdvanced ? 'is-expanded' : ''}`} aria-label="请求记录筛选">
        <form onSubmit={(event) => { event.preventDefault(); logs.actions.applyFilters(); }}>
          <div className="model-usage-request-filters-grid">
            <div className="model-usage-request-filter-field model-usage-request-date-range">
              <span className="model-usage-request-field-label">日期</span>
              <span className="model-usage-request-field-sep" aria-hidden="true" />
              <DateRangePickerField
                ariaLabel="日期范围"
                startValue={draftFilters.dateFrom}
                endValue={draftFilters.dateTo}
                max={businessDateKey(new Date(), 'Asia/Shanghai')}
                onChange={(value) => logs.actions.patchDraftFilters({ dateFrom: value.start, dateTo: value.end })}
              />
            </div>

            <div className="model-usage-request-filter-field model-usage-request-filter-dropdown model-usage-request-capability-filter">
              <span className="model-usage-request-field-label">功能</span>
              <span className="model-usage-request-field-sep" aria-hidden="true" />
              <DropdownSelect
                ariaLabel="模型功能"
                triggerAriaLabel="模型功能"
                value={draftFilters.capability}
                options={capabilityOptions}
                placeholder="全部功能"
                onChange={(value) => logs.actions.patchDraftFilters({
                  capability: (value ?? '') as ModelUsageRequestLogFilters['capability'],
                })}
              />
            </div>

            <div className="model-usage-request-filter-field model-usage-request-filter-dropdown">
              <span className="model-usage-request-field-label">状态</span>
              <span className="model-usage-request-field-sep" aria-hidden="true" />
              <DropdownSelect
                ariaLabel="记录状态"
                triggerAriaLabel="记录状态"
                value={draftFilters.status}
                options={statusOptions}
                placeholder="全部状态"
                onChange={(value) => logs.actions.patchDraftFilters({
                  status: (value ?? '') as ModelUsageRequestLogFilters['status'],
                })}
              />
            </div>

            <div className="model-usage-request-filter-actions">
              {isFamilyScope ? (
                <button
                  type="button"
                  className="tertiary-button model-usage-filter-toggle"
                  aria-expanded={showAdvanced}
                  aria-controls="model-usage-advanced-filters"
                  onClick={() => setShowAdvanced((current) => !current)}
                >
                  <span>{showAdvanced ? '收起筛选' : '更多筛选'}</span>
                  {hasAdvancedFilter ? <span className="model-usage-filter-active-dot" aria-hidden="true" /> : null}
                  <span className="model-usage-filter-toggle-caret" aria-hidden="true" />
                </button>
              ) : null}

              <div className="model-usage-request-filter-actions-right">
                <button type="button" className="model-usage-request-reset-btn" onClick={logs.actions.resetFilters}>清除筛选</button>
                <button type="submit" className="model-usage-request-submit-btn" disabled={requestQuery.isFetching && !filtersDirty}>查看记录</button>
              </div>
            </div>
          </div>

          {isFamilyScope ? (
            <div id="model-usage-advanced-filters" className="model-usage-request-advanced-fields" hidden={!showAdvanced}>
              {providerOptions.length > 0 ? (
                <div className="model-usage-request-filter-field model-usage-request-filter-dropdown model-usage-request-provider-filter">
                  <span className="model-usage-request-field-label">模型服务</span>
                  <span className="model-usage-request-field-sep" aria-hidden="true" />
                  <DropdownSelect
                    ariaLabel="模型服务"
                    triggerAriaLabel="模型服务"
                    value={draftFilters.provider}
                    options={providerOptions}
                    placeholder="全部服务"
                    onChange={(value) => logs.actions.patchDraftFilters({ provider: value ?? '' })}
                  />
                </div>
              ) : (
                <label className="model-usage-request-filter-field model-usage-request-provider-filter">
                  <span className="model-usage-request-field-label">模型服务</span>
                  <span className="model-usage-request-field-sep" aria-hidden="true" />
                  <input
                    value={draftFilters.provider}
                    placeholder="输入服务名称"
                    onChange={(event) => logs.actions.patchDraftFilters({ provider: event.target.value })}
                  />
                </label>
              )}
              <label className="model-usage-request-filter-field model-usage-request-model-filter">
                <span className="model-usage-request-field-label">模型</span>
                <span className="model-usage-request-field-sep" aria-hidden="true" />
                <input
                  value={draftFilters.model}
                  placeholder="搜索模型名称"
                  onChange={(event) => logs.actions.patchDraftFilters({ model: event.target.value })}
                />
              </label>
            </div>
          ) : null}

          <div className="model-usage-request-filter-summary">
            <span className="model-usage-request-applied-text model-usage-number">
              已应用：<strong>{appliedSummary}</strong>
            </span>
            <span
              role="status"
              className={filtersDirty ? 'model-usage-request-dirty-pill' : 'model-usage-request-status-note'}
            >
              {filtersDirty ? '筛选已修改，点击“查看记录”应用。' : requestQuery.isFetching ? '正在更新记录…' : ''}
            </span>
          </div>
        </form>
      </section>

      {requestQuery.isError ? (
        <StateBlock
          status="error"
          title={logs.page ? '请求记录刷新失败' : '请求记录加载失败'}
          description={logs.page ? '保留上次加载的结果，可重新加载。' : '筛选条件已保留，请重新加载或返回用量总览。'}
          actionLabel="重新加载"
          onAction={() => { void requestQuery.refetch(); }}
        />
      ) : null}

      {requestQuery.isLoading && !logs.page ? (
        <p className="model-usage-request-loading" role="status">正在加载请求记录。</p>
      ) : logs.page ? (
        <ModelUsageRequestLogs
          page={logs.page}
          providerNames={providerNames}
          onResetFilters={logs.hasActiveFilters ? logs.actions.resetFilters : undefined}
          footer={paginationFooter}
        />
      ) : null}
    </main>
  );
}
