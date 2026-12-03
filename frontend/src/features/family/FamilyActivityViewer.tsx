import { useQuery } from '@tanstack/react-query';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { api } from '../../api/client';
import { keepPreviousDataForFamily, queryKeys } from '../../api/queryKeys';
import { useFamilyIdScope } from '../../auth/AuthContext';
import type { ActivityLog, Member } from '../../api/types/shell';
import { DashboardIcon } from '../../app/shellIcons';
import { DatePickerField, DropdownSelect, EmptyState, FormActions, StateBlock, WorkspaceModal, WorkspaceOverlayFrame } from '../../components/ui-kit';
import { todayKey } from '../../lib/date';
import { formatDateTime } from '../../lib/ui';
import {
  DEFAULT_FAMILY_ACTIVITY_FILTERS,
  FAMILY_ACTIVITY_DATE_PRESETS,
  FAMILY_ACTIVITY_PAGE_SIZE,
  buildFamilyActivityActionOptions,
  buildFamilyActivityActorOptions,
  buildFamilyActivityEntityOptions,
  buildFamilyActivityQuery,
  familyActivityActionLabel,
  familyActivityEmptyDescription,
  familyActivityEntityLabel,
  familyActivityIconName,
  groupFamilyActivitiesByDate,
  hasFamilyActivityFilters,
  resolveFamilyActivityViewerPhase,
  type FamilyActivityFilters,
  type FamilyActivityQueryState,
} from './FamilyActivityViewerModel';

type FamilyActivityViewerProps = {
  familyId?: string;
  members: Member[];
  previewQuery: FamilyActivityQueryState;
};

function FamilyActivityFiltersPanel(props: {
  filters: FamilyActivityFilters;
  logsForOptions: ActivityLog[];
  members: Member[];
  onChange: (filters: FamilyActivityFilters) => void;
  onReset: () => void;
}) {
  const actorOptions = useMemo(
    () => buildFamilyActivityActorOptions(props.logsForOptions, props.members),
    [props.logsForOptions, props.members]
  );
  const actionOptions = useMemo(() => buildFamilyActivityActionOptions(props.logsForOptions), [props.logsForOptions]);
  const entityOptions = useMemo(() => buildFamilyActivityEntityOptions(props.logsForOptions), [props.logsForOptions]);
  const updateFilters = (patch: Partial<FamilyActivityFilters>) => props.onChange({ ...props.filters, ...patch });

  return (
    <section className="family-activity-viewer-filters" aria-label="家庭活动筛选">
      <div className="family-activity-viewer-date-presets" role="group" aria-label="日期范围">
        {FAMILY_ACTIVITY_DATE_PRESETS.map((preset) => {
          const isSelected = props.filters.datePreset === preset.value;
          return (
            <button
              key={preset.value}
              type="button"
              aria-pressed={isSelected}
              className={isSelected ? 'active' : ''}
              onClick={() => updateFilters({ datePreset: preset.value })}
            >
              {preset.label}
            </button>
          );
        })}
      </div>
      {props.filters.datePreset === 'custom' && (
        <div className="family-activity-viewer-custom-dates">
          <div className="family-activity-viewer-date-field">
            <span>开始日期</span>
            <DatePickerField
              ariaLabel="开始日期"
              value={props.filters.startDate}
              max={props.filters.endDate || todayKey()}
              allowClear
              placeholder="选择开始日期"
              onChange={(startDate) => updateFilters({ startDate })}
            />
          </div>
          <div className="family-activity-viewer-date-field">
            <span>结束日期</span>
            <DatePickerField
              ariaLabel="结束日期"
              value={props.filters.endDate}
              min={props.filters.startDate || undefined}
              max={todayKey()}
              allowClear
              placeholder="选择结束日期"
              onChange={(endDate) => updateFilters({ endDate })}
            />
          </div>
        </div>
      )}
      <div className="family-activity-viewer-select-grid">
        <DropdownSelect
          ariaLabel="筛选记录人"
          labelPrefix="记录人"
          placeholder="记录人：所有人"
          value={props.filters.actorId}
          options={actorOptions}
          clearOption={{ value: '', label: '所有人' }}
          onChange={(val) => updateFilters({ actorId: val })}
        />
        <DropdownSelect
          ariaLabel="筛选活动类型"
          labelPrefix="类型"
          placeholder="类型：全部活动"
          value={props.filters.action}
          options={actionOptions}
          clearOption={{ value: '', label: '全部活动' }}
          onChange={(val) => updateFilters({ action: val })}
        />
        <DropdownSelect
          ariaLabel="筛选记录类型"
          labelPrefix="记录类型"
          placeholder="记录类型：全部"
          value={props.filters.entityType}
          options={entityOptions}
          clearOption={{ value: '', label: '全部记录类型' }}
          onChange={(val) => updateFilters({ entityType: val })}
        />
        <button className="ghost-button" type="button" onClick={props.onReset}>
          重置筛选
        </button>
      </div>
    </section>
  );
}

function FamilyActivitySkeleton() {
  return (
    <div className="family-activity-viewer-skeleton" aria-label="家庭活动加载中">
      {[0, 1, 2, 3].map((index) => (
        <span key={index} aria-hidden="true" />
      ))}
    </div>
  );
}

function FamilyActivityTimeline(props: {
  logs: ActivityLog[];
  isFetching: boolean;
  hasFilters: boolean;
  phase: 'loading' | 'empty' | 'ready' | 'error';
  hasRefreshError: boolean;
  onRetry: () => void;
}) {
  const groups = useMemo(() => groupFamilyActivitiesByDate(props.logs), [props.logs]);

  if (props.phase === 'loading') {
    return <FamilyActivitySkeleton />;
  }

  if (props.phase === 'error') {
    return (
      <div className="family-activity-viewer-empty">
        <StateBlock
          status="error"
          title="家庭活动暂时加载失败"
          description="网络或服务暂时不可用，稍后重试即可。"
          actionLabel="重试活动记录"
          onAction={props.onRetry}
        />
      </div>
    );
  }

  if (props.phase === 'empty' || props.logs.length === 0) {
    return (
      <div className="family-activity-viewer-empty">
        <EmptyState title={props.hasFilters ? '没有匹配记录' : '还没有家庭活动'} description={familyActivityEmptyDescription(props.hasFilters)} />
        {props.hasRefreshError && (
          <button className="family-activity-viewer-refresh-warning" type="button" onClick={props.onRetry}>
            暂时无法更新，请重试
          </button>
        )}
      </div>
    );
  }

  return (
    <div className="family-activity-viewer-timeline" aria-busy={props.isFetching}>
      {groups.map((group) => (
        <section key={group.key} className="family-activity-viewer-day">
          <h4>{group.label}</h4>
          <div className="family-activity-viewer-day-list">
            {group.items.map((log, index) => (
              <article key={log.id} className="family-activity-viewer-row">
                <span className={`family-activity-viewer-icon tone-${index % 4}`}>
                  <DashboardIcon name={familyActivityIconName(log)} />
                </span>
                <div className="family-activity-viewer-row-copy">
                  <strong>{log.summary}</strong>
                  <p>
                    {log.actor_name ?? '家庭成员'} · {familyActivityActionLabel(log.action)} · {familyActivityEntityLabel(log.entity_type)}
                  </p>
                </div>
                <time dateTime={log.created_at}>{formatDateTime(log.created_at)}</time>
              </article>
            ))}
          </div>
        </section>
      ))}
      {props.hasRefreshError ? (
        <button className="family-activity-viewer-refresh-warning" type="button" onClick={props.onRetry}>
          暂时无法更新，请重试
        </button>
      ) : null}
    </div>
  );
}

function useFamilyActivityViewerData(previewQuery: FamilyActivityQueryState, familyId?: string) {
  const familyScope = useFamilyIdScope(familyId);
  const keepFamilyPreviousData = useMemo(
    () => keepPreviousDataForFamily(familyScope),
    [familyScope],
  );
  const [filters, setFilters] = useState<FamilyActivityFilters>(DEFAULT_FAMILY_ACTIVITY_FILTERS);
  const [limit, setLimit] = useState(FAMILY_ACTIVITY_PAGE_SIZE);
  const query = useMemo(() => buildFamilyActivityQuery(filters, limit), [filters, limit]);
  const hasFilters = hasFamilyActivityFilters(filters);
  const activityQuery = useQuery({
    queryKey: queryKeys.activityLogList({ ...query, family_id: familyScope ?? undefined }),
    queryFn: () => api.getActivityLogs(query),
    placeholderData: keepFamilyPreviousData,
  });
  const queryData = activityQuery.data;
  const seedData = previewQuery.data?.slice(0, limit);
  const logs = queryData ?? seedData ?? [];
  const hasCachedData = queryData !== undefined || seedData !== undefined;
  const phase = resolveFamilyActivityViewerPhase({
    queryData,
    seedData,
    logs,
    isQueryError: activityQuery.isError,
    isPreviewError: previewQuery.isError,
  });
  const hasRefreshError = hasCachedData && (
    activityQuery.isError
    || (queryData === undefined && previewQuery.isError)
    || (Boolean(seedData?.length) && previewQuery.isError && activityQuery.isError)
  );

  useEffect(() => {
    setLimit(FAMILY_ACTIVITY_PAGE_SIZE);
  }, [filters]);

  return {
    filters,
    setFilters,
    resetFilters: () => setFilters(DEFAULT_FAMILY_ACTIVITY_FILTERS),
    limit,
    setLimit,
    hasFilters,
    logs,
    phase,
    isFetching: activityQuery.isFetching,
    hasRefreshError,
    refetch: () => {
      void activityQuery.refetch();
      previewQuery.refetch();
    },
    optionLogs: previewQuery.data ?? queryData ?? [],
  };
}

export function FamilyActivityModal(props: FamilyActivityViewerProps & { onClose: () => void }) {
  const viewer = useFamilyActivityViewerData(props.previewQuery, props.familyId);
  const canLoadMore = viewer.phase === 'ready' && viewer.logs.length >= viewer.limit;

  return (
    <WorkspaceOverlayFrame rootClassName="family-settings-overlay-root" onClose={props.onClose}>
      <WorkspaceModal
        className="family-activity-viewer-modal"
        eyebrow="家庭活动"
        title="家庭活动记录"
        description={`共 ${viewer.logs.length} 条记录 · ${viewer.hasFilters ? '已应用筛选' : '按最新时间倒序展示'}`}
        closeAriaLabel="关闭家庭活动"
        onClose={props.onClose}
        footerActions={
          canLoadMore ? (
            <FormActions
              className="family-activity-viewer-actions"
              primaryLabel="加载更多"
              primaryDisabled={!canLoadMore}
              onPrimary={() => viewer.setLimit((current) => current + FAMILY_ACTIVITY_PAGE_SIZE)}
            />
          ) : undefined
        }
      >
        <FamilyActivityFiltersPanel
          filters={viewer.filters}
          logsForOptions={viewer.optionLogs}
          members={props.members}
          onChange={viewer.setFilters}
          onReset={viewer.resetFilters}
        />
        <FamilyActivityTimeline
          logs={viewer.logs}
          isFetching={viewer.isFetching}
          hasFilters={viewer.hasFilters}
          phase={viewer.phase}
          hasRefreshError={viewer.hasRefreshError}
          onRetry={viewer.refetch}
        />
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}

export function FamilyActivityMobilePage(props: FamilyActivityViewerProps & { onBack: () => void }) {
  const viewer = useFamilyActivityViewerData(props.previewQuery, props.familyId);
  const canLoadMore = viewer.phase === 'ready' && viewer.logs.length >= viewer.limit;
  const pageRef = useRef<HTMLElement | null>(null);

  useLayoutEffect(() => {
    // Prefer the page root and document scroll positions. Only call window.scrollTo
    // when it is a native browser implementation — jsdom's stub logs "Not implemented"
    // even when wrapped in try/catch.
    const windowScrollTo = window.scrollTo;
    if (
      typeof windowScrollTo === 'function' &&
      Function.prototype.toString.call(windowScrollTo).includes('[native code]')
    ) {
      windowScrollTo.call(window, 0, 0);
    }
    document.documentElement.scrollTop = 0;
    document.body.scrollTop = 0;
    if (typeof pageRef.current?.scrollTo === 'function') {
      pageRef.current.scrollTo({ top: 0, left: 0, behavior: 'auto' });
    }
  }, []);

  return (
    <section ref={pageRef} className="family-activity-mobile-page" aria-label="家庭活动记录">
      <header className="family-activity-mobile-head">
        <button type="button" onClick={props.onBack} aria-label="返回家庭页">
          <DashboardIcon name="chevron" />
        </button>
        <div>
          <h1>家庭活动记录</h1>
          <p>共 {viewer.logs.length} 条记录 · 按最新时间倒序</p>
        </div>
      </header>
      <FamilyActivityFiltersPanel
        filters={viewer.filters}
        logsForOptions={viewer.optionLogs}
        members={props.members}
        onChange={viewer.setFilters}
        onReset={viewer.resetFilters}
      />
      <FamilyActivityTimeline
        logs={viewer.logs}
        isFetching={viewer.isFetching}
        hasFilters={viewer.hasFilters}
        phase={viewer.phase}
        hasRefreshError={viewer.hasRefreshError}
        onRetry={viewer.refetch}
      />
      {canLoadMore && (
        <FormActions
          className="family-activity-viewer-actions"
          primaryLabel="加载更多"
          primaryDisabled={!canLoadMore}
          onPrimary={() => viewer.setLimit((current) => current + FAMILY_ACTIVITY_PAGE_SIZE)}
        />
      )}
    </section>
  );
}
