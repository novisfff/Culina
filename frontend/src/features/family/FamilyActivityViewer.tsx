import { useQuery } from '@tanstack/react-query';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { api } from '../../api/client';
import { keepPreviousDataForFamily, queryKeys } from '../../api/queryKeys';
import type { ActivityLog, Member } from '../../api/types/shell';
import { DashboardIcon } from '../../app/shellIcons';
import { useFamilyIdScope } from '../../auth/AuthContext';
import {
  DatePickerField,
  DropdownSelect,
  EmptyState,
  FormActions,
  ScrollFadeStrip,
  StateBlock,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../../components/ui-kit';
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
  countSecondaryFamilyActivityFilters,
  familyActivityActionLabel,
  familyActivityActionTone,
  familyActivityActorInitial,
  familyActivityActorTone,
  familyActivityDomain,
  familyActivityEmptyDescription,
  familyActivityEntityLabel,
  familyActivityIconName,
  formatFamilyActivitySummary,
  formatFamilyActivityTime,
  groupFamilyActivitiesByDate,
  hasFamilyActivityFilters,
  resolveFamilyActivityViewerPhase,
  type FamilyActivityFilters,
  type FamilyActivityOption,
  type FamilyActivityQueryState,
} from './FamilyActivityViewerModel';

type FamilyActivityViewerProps = {
  familyId?: string;
  members: Member[];
  previewQuery: FamilyActivityQueryState;
};

type ActivityFilterOptions = {
  actorOptions: FamilyActivityOption[];
  entityOptions: FamilyActivityOption[];
  actionOptions: FamilyActivityOption[];
};

function useActivityFilterOptions(logsForOptions: ActivityLog[], members: Member[]): ActivityFilterOptions {
  const actorOptions = useMemo(
    () => buildFamilyActivityActorOptions(logsForOptions, members),
    [logsForOptions, members]
  );
  const entityOptions = useMemo(
    () => buildFamilyActivityEntityOptions(logsForOptions),
    [logsForOptions]
  );
  const actionOptions = useMemo(
    () => buildFamilyActivityActionOptions(logsForOptions),
    [logsForOptions]
  );
  return { actorOptions, entityOptions, actionOptions };
}

function FilterTriggerIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <line x1="4" y1="6" x2="20" y2="6" />
      <line x1="7" y1="12" x2="17" y2="12" />
      <line x1="10" y1="18" x2="14" y2="18" />
    </svg>
  );
}

function FamilyActivityDatePresetStrip(props: {
  value: FamilyActivityFilters['datePreset'];
  onChange: (datePreset: FamilyActivityFilters['datePreset']) => void;
}) {
  return (
    <div className="family-activity-viewer-date-presets" role="group" aria-label="日期范围">
      {FAMILY_ACTIVITY_DATE_PRESETS.map((preset) => {
        const isSelected = props.value === preset.value;
        return (
          <button
            key={preset.value}
            type="button"
            aria-pressed={isSelected}
            className={isSelected ? 'active' : ''}
            onClick={() => props.onChange(preset.value)}
          >
            {preset.label}
          </button>
        );
      })}
    </div>
  );
}

function FamilyActivityCustomDateBar(props: {
  startDate: string;
  endDate: string;
  onChange: (patch: Pick<Partial<FamilyActivityFilters>, 'startDate' | 'endDate'>) => void;
}) {
  return (
    <div className="family-activity-viewer-custom-dates">
      <div className="family-activity-viewer-date-field">
        <span>开始</span>
        <DatePickerField
          ariaLabel="开始日期"
          value={props.startDate}
          max={props.endDate || todayKey()}
          allowClear
          placeholder="选择开始日期"
          onChange={(startDate) => props.onChange({ startDate })}
        />
      </div>
      <span className="family-activity-date-sep" aria-hidden="true">至</span>
      <div className="family-activity-viewer-date-field">
        <span>结束</span>
        <DatePickerField
          ariaLabel="结束日期"
          value={props.endDate}
          min={props.startDate || undefined}
          max={todayKey()}
          allowClear
          placeholder="选择结束日期"
          onChange={(endDate) => props.onChange({ endDate })}
        />
      </div>
    </div>
  );
}

function FamilyActivitySelectFields(props: {
  filters: FamilyActivityFilters;
  options: ActivityFilterOptions;
  onUpdate: (patch: Partial<FamilyActivityFilters>) => void;
}) {
  return (
    <>
      <DropdownSelect
        className={props.filters.actorId ? 'is-filtered' : undefined}
        ariaLabel="筛选成员"
        labelPrefix="成员"
        placeholder="成员：全部成员"
        value={props.filters.actorId}
        options={props.options.actorOptions}
        clearOption={{ value: '', label: '全部成员' }}
        onChange={(actorId) => props.onUpdate({ actorId })}
      />
      <DropdownSelect
        className={props.filters.entityType ? 'is-filtered' : undefined}
        ariaLabel="筛选模块"
        labelPrefix="模块"
        placeholder="模块：全部模块"
        value={props.filters.entityType}
        options={props.options.entityOptions}
        clearOption={{ value: '', label: '全部模块' }}
        onChange={(entityType) => props.onUpdate({ entityType })}
      />
      <DropdownSelect
        className={props.filters.action ? 'is-filtered' : undefined}
        ariaLabel="筛选操作"
        labelPrefix="操作"
        placeholder="操作：全部操作"
        value={props.filters.action}
        options={props.options.actionOptions}
        clearOption={{ value: '', label: '全部操作' }}
        onChange={(action) => props.onUpdate({ action })}
      />
    </>
  );
}

function FamilyActivityDesktopFilters(props: {
  filters: FamilyActivityFilters;
  hasFilters: boolean;
  options: ActivityFilterOptions;
  onChange: (filters: FamilyActivityFilters) => void;
  onReset: () => void;
}) {
  const updateFilters = (patch: Partial<FamilyActivityFilters>) => props.onChange({ ...props.filters, ...patch });

  return (
    <section className="family-activity-viewer-filters family-activity-desktop-filters" aria-label="家庭活动筛选">
      <div className="family-activity-filter-top-row">
        <FamilyActivityDatePresetStrip
          value={props.filters.datePreset}
          onChange={(datePreset) => updateFilters({ datePreset })}
        />
        {props.hasFilters ? (
          <button className="family-activity-reset-link" type="button" onClick={props.onReset}>
            <DashboardIcon name="refresh" />
            <span>重置筛选</span>
          </button>
        ) : null}
      </div>
      {props.filters.datePreset === 'custom' ? (
        <FamilyActivityCustomDateBar
          startDate={props.filters.startDate}
          endDate={props.filters.endDate}
          onChange={updateFilters}
        />
      ) : null}
      <div className="family-activity-viewer-select-grid">
        <FamilyActivitySelectFields
          filters={props.filters}
          options={props.options}
          onUpdate={updateFilters}
        />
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
  onResetFilters: () => void;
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
        <EmptyState
          title={props.hasFilters ? '没有符合条件的活动记录' : '还没有家庭活动'}
          description={familyActivityEmptyDescription(props.hasFilters)}
          action={
            props.hasFilters ? (
              <button className="family-activity-empty-reset" type="button" onClick={props.onResetFilters}>
                重置全部筛选
              </button>
            ) : undefined
          }
        />
        {props.hasRefreshError ? (
          <button className="family-activity-viewer-refresh-warning" type="button" onClick={props.onRetry}>
            暂时无法更新，请重试
          </button>
        ) : null}
      </div>
    );
  }

  return (
    <div className="family-activity-viewer-timeline" aria-busy={props.isFetching}>
      {groups.map((group) => (
        <section key={group.key} className="family-activity-viewer-day">
          <div className="family-activity-viewer-day-head">
            <h4>
              {group.isToday ? <span className="family-activity-today-dot" aria-hidden="true" /> : null}
              <span>{group.label}</span>
            </h4>
            <span className="family-activity-viewer-day-count">共 {group.items.length} 条</span>
          </div>
          <div className="family-activity-viewer-day-list">
            {group.items.map((log) => {
              const domain = familyActivityDomain(log);
              const actionTone = familyActivityActionTone(log.action);
              const summary = formatFamilyActivitySummary(log);
              const actorName = log.actor_name?.trim() || '家庭成员';
              const actorInitial = familyActivityActorInitial(actorName);
              const actorTone = familyActivityActorTone(log.actor_id || actorName);

              return (
                <article key={log.id} className="family-activity-viewer-row">
                  <span className={`family-activity-viewer-icon dom-${domain}`} aria-hidden="true">
                    <DashboardIcon name={familyActivityIconName(log)} />
                  </span>
                  <div className="family-activity-viewer-row-copy">
                    <div className="family-activity-viewer-title-line">
                      <strong>{summary.text}</strong>
                      {summary.isAi ? (
                        <span className="family-activity-ai-pill">
                          <DashboardIcon name="sparkles" />
                          <span>AI</span>
                        </span>
                      ) : null}
                    </div>
                    <div className="family-activity-viewer-meta">
                      <span className="family-activity-actor-chip">
                        <span className={`family-activity-actor-avatar av-${actorTone}`} aria-hidden="true">
                          {actorInitial}
                        </span>
                        <span>{actorName}</span>
                      </span>
                      <span className={`family-activity-action-tag act-${actionTone}`}>
                        {familyActivityActionLabel(log.action)}
                      </span>
                      <span className="family-activity-meta-dot" aria-hidden="true">·</span>
                      <span className="family-activity-entity-label">
                        {familyActivityEntityLabel(log.entity_type)}
                      </span>
                    </div>
                  </div>
                  <time
                    className="family-activity-viewer-time"
                    dateTime={log.created_at}
                    title={formatDateTime(log.created_at)}
                  >
                    {formatFamilyActivityTime(log.created_at)}
                  </time>
                </article>
              );
            })}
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
  const options = useActivityFilterOptions(viewer.optionLogs, props.members);
  const canLoadMore = viewer.phase === 'ready' && viewer.logs.length >= viewer.limit;
  const showFooter = viewer.phase === 'ready' && viewer.logs.length > 0;

  return (
    <WorkspaceOverlayFrame rootClassName="family-settings-overlay-root" onClose={props.onClose}>
      <WorkspaceModal
        className="family-activity-viewer-modal"
        eyebrow="家庭协作"
        title="家庭活动记录"
        description={`共 ${viewer.logs.length} 条记录 · ${viewer.hasFilters ? '已应用筛选条件' : '按最新时间倒序记录厨房做菜、库存与采购动态'}`}
        closeAriaLabel="关闭家庭活动"
        onClose={props.onClose}
        footerInfo={
          showFooter ? (
            <span className="family-activity-footer-meta">
              已加载 {viewer.logs.length} 条记录 · {canLoadMore ? `每次最多加载 ${FAMILY_ACTIVITY_PAGE_SIZE} 条` : '已显示全部结果'}
            </span>
          ) : undefined
        }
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
        <FamilyActivityDesktopFilters
          filters={viewer.filters}
          hasFilters={viewer.hasFilters}
          options={options}
          onChange={viewer.setFilters}
          onReset={viewer.resetFilters}
        />
        <div className="family-activity-viewer-scroll-body">
          <FamilyActivityTimeline
            logs={viewer.logs}
            isFetching={viewer.isFetching}
            hasFilters={viewer.hasFilters}
            phase={viewer.phase}
            hasRefreshError={viewer.hasRefreshError}
            onRetry={viewer.refetch}
            onResetFilters={viewer.resetFilters}
          />
        </div>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}

export function FamilyActivityMobilePage(props: FamilyActivityViewerProps & { onBack: () => void }) {
  const viewer = useFamilyActivityViewerData(props.previewQuery, props.familyId);
  const options = useActivityFilterOptions(viewer.optionLogs, props.members);
  const [isFilterOpen, setIsFilterOpen] = useState(false);
  const canLoadMore = viewer.phase === 'ready' && viewer.logs.length >= viewer.limit;
  const secondaryCount = countSecondaryFamilyActivityFilters(viewer.filters);
  const pageRef = useRef<HTMLElement | null>(null);

  const updateFilters = (patch: Partial<FamilyActivityFilters>) => {
    viewer.setFilters({ ...viewer.filters, ...patch });
  };

  const activeChips = useMemo(() => {
    const chips: Array<{ key: 'actorId' | 'entityType' | 'action'; label: string }> = [];
    if (viewer.filters.actorId) {
      const actor = options.actorOptions.find((item) => item.value === viewer.filters.actorId);
      chips.push({ key: 'actorId', label: `成员：${actor?.label ?? '已选成员'}` });
    }
    if (viewer.filters.entityType) {
      chips.push({ key: 'entityType', label: `模块：${familyActivityEntityLabel(viewer.filters.entityType)}` });
    }
    if (viewer.filters.action) {
      chips.push({ key: 'action', label: `操作：${familyActivityActionLabel(viewer.filters.action)}` });
    }
    return chips;
  }, [options.actorOptions, viewer.filters.action, viewer.filters.actorId, viewer.filters.entityType]);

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
        <button
          className="family-activity-mobile-back"
          type="button"
          onClick={props.onBack}
          aria-label="返回家庭页"
        >
          <DashboardIcon name="arrow-left" />
        </button>
        <div className="family-activity-mobile-title">
          <h1>家庭活动记录</h1>
          <p>共 {viewer.logs.length} 条 · {viewer.hasFilters ? '已筛选' : '最新倒序'}</p>
        </div>
        <button
          className={[
            'family-activity-mobile-filter-trigger',
            isFilterOpen ? 'is-open' : '',
            secondaryCount > 0 ? 'has-active' : '',
          ].filter(Boolean).join(' ')}
          type="button"
          aria-expanded={isFilterOpen}
          aria-controls="family-activity-mobile-filter-panel"
          onClick={() => setIsFilterOpen((open) => !open)}
        >
          <FilterTriggerIcon />
          <span>筛选</span>
          {secondaryCount > 0 ? (
            <span className="family-activity-mobile-filter-count" aria-label={`已选 ${secondaryCount} 项筛选`}>
              {secondaryCount}
            </span>
          ) : null}
        </button>
      </header>

      <div className="family-activity-mobile-body">
        <ScrollFadeStrip className="family-activity-mobile-date-bar">
          <FamilyActivityDatePresetStrip
            value={viewer.filters.datePreset}
            onChange={(datePreset) => updateFilters({ datePreset })}
          />
        </ScrollFadeStrip>

        {viewer.filters.datePreset === 'custom' ? (
          <FamilyActivityCustomDateBar
            startDate={viewer.filters.startDate}
            endDate={viewer.filters.endDate}
            onChange={updateFilters}
          />
        ) : null}

        {!isFilterOpen && activeChips.length > 0 ? (
          <div className="family-activity-active-chips" aria-label="已生效筛选">
            {activeChips.map((chip) => (
              <span key={chip.key} className="family-activity-active-chip">
                <span>{chip.label}</span>
                <button
                  type="button"
                  aria-label={`移除${chip.label}`}
                  onClick={() => updateFilters({ [chip.key]: '' })}
                >
                  ×
                </button>
              </span>
            ))}
            <button
              className="family-activity-active-chips-clear"
              type="button"
              onClick={viewer.resetFilters}
            >
              清空
            </button>
          </div>
        ) : null}

        {isFilterOpen ? (
          <section
            id="family-activity-mobile-filter-panel"
            className="family-activity-mobile-filter-panel"
            aria-label="家庭活动筛选"
          >
            <div className="family-activity-mobile-filter-grid">
              <FamilyActivitySelectFields
                filters={viewer.filters}
                options={options}
                onUpdate={updateFilters}
              />
            </div>
            <div className="family-activity-mobile-filter-actions">
              <button
                className="family-activity-mobile-drawer-btn is-reset"
                type="button"
                onClick={() => {
                  viewer.resetFilters();
                  setIsFilterOpen(false);
                }}
              >
                重置筛选
              </button>
              <button
                className="family-activity-mobile-drawer-btn is-done"
                type="button"
                onClick={() => setIsFilterOpen(false)}
              >
                完成筛选
              </button>
            </div>
          </section>
        ) : null}

        <FamilyActivityTimeline
          logs={viewer.logs}
          isFetching={viewer.isFetching}
          hasFilters={viewer.hasFilters}
          phase={viewer.phase}
          hasRefreshError={viewer.hasRefreshError}
          onRetry={viewer.refetch}
          onResetFilters={viewer.resetFilters}
        />

        {canLoadMore ? (
          <button
            className="family-activity-mobile-load-more"
            type="button"
            onClick={() => viewer.setLimit((current) => current + FAMILY_ACTIVITY_PAGE_SIZE)}
          >
            加载更多记录
          </button>
        ) : null}
      </div>
    </section>
  );
}
