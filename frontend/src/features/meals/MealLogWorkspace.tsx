import { useEffect, useMemo, useState, type ReactNode } from 'react';
import type { Food, FoodPlanItem, MealInsight, MealLog, Member, UpdateMealLogPayload } from '../../api/types/meal';
import {
  ActionButton,
  FormActions,
  OptionChipGroup,
  PageHeader,
  SearchField,
  StateBlock,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../../components/ui-kit';
import { MEAL_TYPE_LABELS } from '../../lib/ui';
import { MealCompositionEditor } from './MealCompositionEditor';
import { MealDetailPreview, formatMealDetailSubtitle } from './MealDetailPreview';
import { MealEnrichmentModal } from './MealEnrichmentModal';
import { MealHistorySurface } from './MealHistorySurface';
import { MealInlineRating } from './MealInlineRating';
import { MealLogDeletionDialog } from './MealLogDeletionDialog';
import { useMealLogDeletion, type MealLogDeletionOutcome } from './useMealLogDeletion';
import { MealPhotoLightbox } from './MealLogEnrichment';
import { MealLogIcon } from './MealLogIcons';
import {
  MealLogMobileView,
  MealTimelineFacts,
  MealTimelineMedia,
  buildMealTimelineRowModel,
} from './MealLogMobileView';
import { MealMemoryStrip, type MealMemoryStripStatus } from './MealMemoryStrip';
import { MealRecordResultBar } from './MealRecordResultBar';
import {
  MEAL_FILTERS,
  buildMealLogWorkspaceViewModel,
  buildMealTitle,
  formatDateGroupLabel,
  formatMealTime,
  getMealIconName,
  getMealTone,
  getParticipantMembers,
  selectInitialMeal,
  type MealLogMealFilter,
} from './MealLogWorkspaceModel';
import type { MealRecordResult } from './useMealRecordResultState';

type Props = {
  isPhoneViewport?: boolean;
  foodPlanItems: FoodPlanItem[];
  members: Member[];
  recentMeals: MealLog[];
  totalMealCount?: number;
  hasMoreMeals?: boolean;
  isLoadingMoreMeals?: boolean;
  loadMoreMealsError?: string | null;
  onLoadMoreMeals?: () => void | Promise<void>;
  foods?: Food[];
  isLoadingMeals?: boolean;
  mealLogsError?: boolean;
  onRetryMealLogs?: () => void;
  mealInsights?: MealInsight[];
  mealInsightsStatus?: MealMemoryStripStatus;
  onRetryMealInsights?: () => void;
  isUpdatingMeal: boolean;
  isDeletingMeal?: boolean;
  notificationCenter?: ReactNode;
  /** When set, select this meal log (e.g. meal-detail eat task). */
  focusMealLogId?: string | null;
  updateMealLog: (mealLogId: string, payload: UpdateMealLogPayload) => Promise<unknown>;
  deleteMealLog?: (mealLogId: string, expectedRowVersion: number) => Promise<unknown>;
  revertMealRecordOperation?: (operationId: string) => Promise<unknown>;
  revertRecipeCookLog?: (cookLogId: string) => Promise<unknown>;
  onNotify?: (notice: { tone: 'success' | 'warning' | 'danger'; title: string; message: string }) => void;
  onBackHome: () => void;
  onBackToEat: () => void;
  onRecordMeal?: () => void;
  /** Shared Task 11 result; History only renders, does not own mutations. */
  recordResult?: MealRecordResult | null;
  isRevertingRecord?: boolean;
  isRatingRecord?: boolean;
  recordRevertError?: string | null;
  recordRateError?: string | null;
  onRevertRecord?: () => void | Promise<void>;
  onViewRecord?: () => void;
  onRateRecord?: (rating: number | null | undefined) => void | boolean | Promise<void | boolean>;
  onDismissRecord?: () => void;
  updateMealComposition?: (
    mealLogId: string,
    payload: import('../../api/types').UpdateMealCompositionPayload,
  ) => Promise<MealLog>;
  refetchMealLog?: (mealLogId: string) => Promise<MealLog | null>;
};

type MealLogModalMode = 'detail' | 'enrich' | 'composition' | null;

export function MealLogWorkspace(props: Props) {
  const initialMealId = selectInitialMeal(props.recentMeals)?.id ?? null;
  const [selectedMealId, setSelectedMealId] = useState<string | null>(initialMealId);
  const [modalMode, setModalMode] = useState<MealLogModalMode>(null);
  const [pinnedModalMeal, setPinnedModalMeal] = useState<MealLog | null>(null);
  const [activePreviewPhotoId, setActivePreviewPhotoId] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState('');
  const [mealFilter, setMealFilter] = useState<MealLogMealFilter>('all');
  const [inlineRateError, setInlineRateError] = useState<string | null>(null);
  const [compositionFooter, setCompositionFooter] = useState({ busy: false, primaryLabel: '保存这顿' });
  const mealDeletion = useMealLogDeletion();

  function handleMealDeletionSuccess(outcome: MealLogDeletionOutcome, targetMeal: MealLog) {
    closeMealModal();
    if (props.recordResult?.mealLogId === targetMeal.id) {
      props.onDismissRecord?.();
    }
    props.onNotify?.({
      tone: 'success',
      title: outcome === 'reverted' ? '已撤回餐食记录' : '已删除餐食记录',
      message:
        outcome === 'reverted'
          ? '已撤回本次记录，关联的库存与餐食计划已同步还原。'
          : '已删除这条餐食记录。',
    });
  }

  const foodsById = useMemo(
    () => new Map((props.foods ?? []).map((food) => [food.id, food])),
    [props.foods],
  );
  const membersById = useMemo(
    () => new Map(props.members.map((member) => [member.id, member])),
    [props.members],
  );

  const viewModel = useMemo(
    () =>
      buildMealLogWorkspaceViewModel({
        recentMeals: props.recentMeals,
        members: props.members,
        selectedMealId,
        searchQuery,
        mealFilter,
      }),
    [props.recentMeals, props.members, selectedMealId, searchQuery, mealFilter],
  );
  const activeModalMeal = useMemo(() => {
    if (!modalMode) return null;
    if (pinnedModalMeal) {
      const liveMatch = props.recentMeals.find((meal) => meal.id === pinnedModalMeal.id);
      if (liveMatch) {
        if (
          liveMatch.row_version > pinnedModalMeal.row_version
          || (
            liveMatch.row_version === pinnedModalMeal.row_version
            && liveMatch.updated_at > pinnedModalMeal.updated_at
          )
        ) {
          return liveMatch;
        }
        return pinnedModalMeal;
      }
      return pinnedModalMeal;
    }
    return viewModel.selectedMeal;
  }, [modalMode, pinnedModalMeal, props.recentMeals, viewModel.selectedMeal]);
  const activeModalParticipantMembers = useMemo(
    () => (activeModalMeal ? getParticipantMembers(activeModalMeal, props.members) : []),
    [activeModalMeal, props.members],
  );
  const activePreviewPhoto =
    activeModalMeal?.photos.find((photo) => photo.id === activePreviewPhotoId) ?? null;
  const mealEnrichmentFormId = 'meal-log-enrichment-overlay-form';
  const mealCompositionFormId = 'meal-composition-editor-overlay-form';
  const hasAnyMeals = props.recentMeals.length > 0;
  const displayTotalMealCount = Math.max(props.recentMeals.length, props.totalMealCount ?? props.recentMeals.length);
  const hasFilters = Boolean(searchQuery.trim() || mealFilter !== 'all');
  const isCompositionBusy = props.isUpdatingMeal || compositionFooter.busy;

  useEffect(() => {
    if (modalMode !== 'composition') {
      setCompositionFooter({ busy: false, primaryLabel: '保存这顿' });
    }
  }, [modalMode]);

  useEffect(() => {
    if (!selectedMealId && viewModel.selectedMeal) {
      setSelectedMealId(viewModel.selectedMeal.id);
    }
  }, [selectedMealId, viewModel.selectedMeal?.id]);

  useEffect(() => {
    if (!props.focusMealLogId) return;
    if (!props.recentMeals.some((meal) => meal.id === props.focusMealLogId)) return;
    setSelectedMealId(props.focusMealLogId);
  }, [props.focusMealLogId, props.recentMeals]);

  function openMealRecord(meal: MealLog) {
    setSelectedMealId(meal.id);
    setPinnedModalMeal(meal);
    setModalMode('detail');
  }

  function closeMealModal() {
    setModalMode(null);
    setPinnedModalMeal(null);
    setActivePreviewPhotoId(null);
  }

  async function handleModalUpdateMealLog(mealLogId: string, payload: UpdateMealLogPayload) {
    const updated = await props.updateMealLog(mealLogId, payload);
    if (updated && typeof updated === 'object' && 'id' in updated) {
      setPinnedModalMeal(updated as MealLog);
    }
    return updated;
  }

  function resetFilters() {
    setSearchQuery('');
    setMealFilter('all');
  }

  function closeCompositionIfAllowed() {
    if (!isCompositionBusy) {
      closeMealModal();
    }
  }

  const desktopFilterOptions = useMemo(
    () =>
      MEAL_FILTERS.map((item) => ({
        value: item.key,
        label: item.label,
        icon: (
          <span className="meal-log-icon-slot compact">
            <MealLogIcon name={getMealIconName(item.key)} />
          </span>
        ),
      })),
    [],
  );

  const resultBar =
    props.recordResult != null ? (
      <MealRecordResultBar
        result={props.recordResult}
        isReverting={props.isRevertingRecord}
        isRating={props.isRatingRecord}
        revertError={props.recordRevertError}
        rateError={props.recordRateError}
        onRevert={props.onRevertRecord}
        onView={props.onViewRecord}
        onRate={props.onRateRecord}
        onDismiss={props.onDismissRecord}
      />
    ) : null;

  const filteredMealCount = viewModel.groupedMeals.reduce((total, group) => total + group.meals.length, 0);
  const insightsStatus = props.mealInsightsStatus ?? 'idle';
  const insightsList = props.mealInsights ?? [];
  const hasVisibleMemory =
    insightsStatus === 'loading' ||
    insightsStatus === 'error' ||
    (insightsStatus === 'success' && insightsList.length > 0);
  const showAsideRail = hasAnyMeals || hasVisibleMemory;

  const mealBreakdownOrder: Array<MealLog['meal_type']> = ['breakfast', 'lunch', 'dinner', 'snack'];

  const renderDesktopTimeline = () => (
    <main className="meal-log-desktop-view meal-log-center-page">
      <PageHeader
        variant="compact"
        title="用餐记录"
        description="回看家里吃过什么，随时记一餐。"
        actions={
          <div className="meal-log-header-actions">
            <ActionButton tone="secondary" type="button" onClick={props.onBackToEat}>
              返回吃什么
            </ActionButton>
            <ActionButton
              tone="primary"
              type="button"
              onClick={() => props.onRecordMeal?.()}
            >
              <span className="meal-log-icon-slot compact" aria-hidden="true">
                <MealLogIcon name="plus" />
              </span>
              记一餐
            </ActionButton>
          </div>
        }
      />

      {resultBar}

      <div className={showAsideRail ? 'meal-log-workspace-grid' : 'meal-log-workspace-grid is-single-column'}>
        <section className="meal-log-main-column" aria-label="家庭用餐时间线">
          <div className="meal-log-toolbar">
            <SearchField
              ariaLabel="搜索食物或备注"
              placeholder="搜索食物或备注"
              value={searchQuery}
              onChange={setSearchQuery}
              className="meal-log-search"
              leadingIcon={<MealLogIcon name="search" />}
            />
            <OptionChipGroup
              ariaLabel="餐别筛选"
              value={mealFilter}
              options={desktopFilterOptions}
              onChange={setMealFilter}
              className="meal-log-meal-filter"
            />
          </div>

          {hasFilters && filteredMealCount > 0 ? (
            <div className="meal-log-active-filter-bar">
              <span>
                找到 <strong>{filteredMealCount}</strong> / {props.recentMeals.length} 顿记录
              </span>
              <button
                type="button"
                className="meal-log-filter-reset"
                onClick={resetFilters}
              >
                清空筛选
              </button>
            </div>
          ) : null}

          {props.mealLogsError ? (
            <StateBlock
              status="error"
              title="暂时无法加载用餐记录"
              description="请检查网络后重试。"
              className="meal-log-empty-panel"
              actionLabel={props.onRetryMealLogs ? '重新加载' : undefined}
              onAction={props.onRetryMealLogs}
            />
          ) : props.isLoadingMeals && !hasAnyMeals ? (
            <StateBlock
              status="loading"
              title="正在加载用餐记录"
              description="稍等片刻，马上呈现家里的用餐时间线。"
              className="meal-log-empty-panel"
            />
          ) : viewModel.groupedMeals.length > 0 ? (
            <div className="meal-log-record-timeline">
              {viewModel.groupedMeals.map((group) => (
                <section key={group.date} className="meal-log-day-group">
                  <div className="meal-log-day-header">
                    <span className="meal-log-day-dot" aria-hidden="true" />
                    <strong>{formatDateGroupLabel(group.date)}</strong>
                    <span className="meal-log-day-rule" aria-hidden="true" />
                    <small>{group.meals.length} 顿</small>
                  </div>
                  <div className="meal-log-record-list">
                    {group.meals.map((meal) => {
                      const row = buildMealTimelineRowModel({
                        meal,
                        foodsById,
                        membersById,
                      });
                      const isRowActive = modalMode !== null && (activeModalMeal?.id ?? viewModel.selectedMeal?.id) === meal.id;
                      const showInlineRating =
                        props.recordResult?.mealLogId === meal.id && props.recordResult.canRate;
                      // Always rate the result-linked meal (prefer full mealLog on result for row_version).
                      const ratingMeal =
                        props.recordResult?.mealLogId === meal.id
                          ? props.recordResult.mealLog ?? meal
                          : meal;
                      return (
                        <div key={meal.id} className="meal-log-record-block">
                          <button
                            type="button"
                            className={isRowActive ? 'meal-log-record-row active' : 'meal-log-record-row'}
                            onClick={() => openMealRecord(meal)}
                          >
                            <MealTimelineMedia
                              title={row.title}
                              mealPhoto={row.mealPhoto}
                              foods={row.foods}
                              extraPhotoCount={row.extraPhotoCount}
                            />
                            <span className="meal-log-record-main">
                              <span className="meal-log-record-topline">
                                <span className={`meal-log-meal-pill ${getMealTone(meal.meal_type)}`}>
                                  <span className="meal-log-icon-slot compact">
                                    <MealLogIcon name={getMealIconName(meal.meal_type)} />
                                  </span>
                                  {MEAL_TYPE_LABELS[meal.meal_type]}
                                </span>
                                <time>{formatMealTime(meal)}</time>
                                {row.foodCount > 1 ? (
                                  <span className="meal-log-food-count">{row.foodCount} 道</span>
                                ) : null}
                              </span>
                              <strong className={row.hasFoods ? undefined : 'is-placeholder-title'}>
                                {row.title}
                              </strong>
                              {row.notePreview ? (
                                <span className="meal-log-record-note">{row.notePreview}</span>
                              ) : null}
                              <MealTimelineFacts
                                ratingValue={row.ratingValue}
                                participantCount={row.participantCount}
                                mediaCount={row.mediaCount}
                                recorderName={row.recorderName}
                                showRating={false}
                              />
                            </span>
                            <span className="meal-log-record-trailing">
                              {row.ratingBadgeText ? (
                                <span className="meal-log-rating-pill">★ {row.ratingBadgeText}</span>
                              ) : null}
                              <span className="meal-log-row-chevron" aria-hidden="true">
                                <MealLogIcon name="chevronRight" />
                              </span>
                            </span>
                          </button>
                          {showInlineRating && ratingMeal ? (
                            <MealInlineRating
                              meal={ratingMeal}
                              busy={props.isUpdatingMeal}
                              error={inlineRateError}
                              onRate={async (payload) => {
                                setInlineRateError(null);
                                try {
                                  await props.updateMealLog(ratingMeal.id, payload);
                                } catch (reason) {
                                  setInlineRateError(
                                    reason instanceof Error ? reason.message : '评分失败，请重试',
                                  );
                                  throw reason;
                                }
                              }}
                            />
                          ) : null}
                        </div>
                      );
                    })}
                  </div>
                </section>
              ))}
            </div>
          ) : !hasAnyMeals && !hasFilters ? (
            <StateBlock
              status="empty"
              title="还没有用餐记录"
              description="记下今天吃的第一顿饭，方便家人随时回看。"
              className="meal-log-empty-panel"
              actionLabel={props.onRecordMeal ? '记一餐' : undefined}
              onAction={props.onRecordMeal}
            />
          ) : (
            <StateBlock
              status="empty"
              title={props.hasMoreMeals ? '当前已加载的记录中没有符合条件的条目' : '没有符合条件的记录'}
              description={
                props.hasMoreMeals
                  ? '还有更多历史记录尚未加载，可点击下方按钮继续加载，或清空筛选查看全部已加载记录。'
                  : '换一个搜索词，或清空筛选查看全部记录。'
              }
              className="meal-log-empty-panel"
              actionLabel={hasFilters ? '清空筛选' : undefined}
              onAction={hasFilters ? resetFilters : undefined}
            />
          )}
          {!props.mealLogsError && hasAnyMeals && (props.hasMoreMeals || props.isLoadingMoreMeals || props.loadMoreMealsError) ? (
            <div className="paged-list-status">
              {props.loadMoreMealsError ? (
                <p className="paged-list-error" role="alert">
                  {props.loadMoreMealsError}
                </p>
              ) : null}
              {props.onLoadMoreMeals ? (
                <button
                  className="paged-list-load-more"
                  type="button"
                  aria-disabled={props.isLoadingMoreMeals ? true : undefined}
                  aria-busy={props.isLoadingMoreMeals ? true : undefined}
                  onClick={() => {
                    if (!props.isLoadingMoreMeals) {
                      void props.onLoadMoreMeals?.();
                    }
                  }}
                >
                  {props.isLoadingMoreMeals
                    ? '正在加载更多历史餐食…'
                    : props.loadMoreMealsError
                      ? '重试加载更多'
                      : '加载更多历史餐食'}
                </button>
              ) : null}
              <span className="sr-only" role="status" aria-live="polite">
                {props.isLoadingMoreMeals ? '正在加载更多历史餐食…' : ''}
              </span>
            </div>
          ) : null}
        </section>

        <aside className="meal-log-aside" aria-label="用餐概览与家庭记忆">
          {hasAnyMeals ? (
            <section className="meal-log-overview-card" aria-label="近期用餐概览">
              <div className="meal-log-overview-head">
                <h3>近期用餐</h3>
                <small>共 {displayTotalMealCount} 顿</small>
              </div>
              <div className="meal-log-overview-stats">
                <div className="meal-log-overview-stat">
                  <span>今日已记</span>
                  <strong>
                    {viewModel.todayMeals.length}
                    <small>顿</small>
                  </strong>
                </div>
                <div className="meal-log-overview-stat">
                  <span>近 7 天</span>
                  <strong>
                    {viewModel.weekRecordCount}
                    <small>顿</small>
                  </strong>
                </div>
              </div>
              <div className="meal-log-overview-breakdown" aria-label="按餐次筛选">
                {mealBreakdownOrder.map((mealType) => {
                  const count = viewModel.mealTypeCounts[mealType];
                  const isActive = mealFilter === mealType;
                  return (
                    <button
                      key={mealType}
                      type="button"
                      className={`meal-log-breakdown-chip ${getMealTone(mealType)}${isActive ? ' is-active' : ''}`}
                      aria-pressed={isActive}
                      onClick={() => setMealFilter(isActive ? 'all' : mealType)}
                    >
                      <span className="meal-log-icon-slot compact">
                        <MealLogIcon name={getMealIconName(mealType)} />
                      </span>
                      <span>{MEAL_TYPE_LABELS[mealType]}</span>
                      <strong>{count}</strong>
                    </button>
                  );
                })}
              </div>
            </section>
          ) : null}

          <div className="meal-log-memory-slot" data-memory-slot="true">
            <MealMemoryStrip
              insights={insightsList}
              status={insightsStatus}
              variant="rail"
              heading="家庭饮食记忆"
              onRetry={() => props.onRetryMealInsights?.()}
            />
          </div>
        </aside>
      </div>
    </main>
  );

  const renderMobileTimeline = () => {
    const resultMeal =
      props.recordResult != null
        ? props.recordResult.mealLog ??
          props.recentMeals.find((meal) => meal.id === props.recordResult?.mealLogId) ??
          null
        : null;
    const showResultInlineRating = Boolean(props.recordResult?.canRate && resultMeal);

    return (
      <MealLogMobileView
        selectedMeal={activeModalMeal ?? viewModel.selectedMeal}
        isDetailOpen={modalMode !== null}
        groupedMeals={viewModel.groupedMeals}
        totalMealCount={displayTotalMealCount}
        todayMealCount={viewModel.todayMeals.length}
        weekMealCount={viewModel.weekRecordCount}
        hasAnyMeals={hasAnyMeals}
        isLoadingMeals={props.isLoadingMeals}
        mealLogsError={props.mealLogsError}
        onRetryMealLogs={props.onRetryMealLogs}
        hasMoreMeals={props.hasMoreMeals}
        isLoadingMoreMeals={props.isLoadingMoreMeals}
        loadMoreMealsError={props.loadMoreMealsError}
        onLoadMoreMeals={props.onLoadMoreMeals}
        onResetFilters={resetFilters}
        searchQuery={searchQuery}
        mealFilter={mealFilter}
        foodsById={foodsById}
        membersById={membersById}
        onSelectMeal={setSelectedMealId}
        onOpenMealRecord={openMealRecord}
        onBackHome={props.onBackHome}
        onSearchChange={setSearchQuery}
        onMealFilterChange={setMealFilter}
        onRecordMeal={props.onRecordMeal}
        notificationCenter={props.notificationCenter}
        resultBar={resultBar}
        memoryStrip={
          <MealMemoryStrip
            insights={insightsList}
            status={insightsStatus}
            variant="strip"
            onRetry={() => props.onRetryMealInsights?.()}
          />
        }
        inlineRatingMeal={showResultInlineRating ? resultMeal : null}
        isUpdatingMeal={props.isUpdatingMeal}
        inlineRateError={inlineRateError}
        onInlineRate={
          resultMeal
            ? async (payload) => {
                setInlineRateError(null);
                try {
                  await props.updateMealLog(resultMeal.id, payload);
                } catch (reason) {
                  setInlineRateError(
                    reason instanceof Error ? reason.message : '评分失败，请重试',
                  );
                  throw reason;
                }
              }
            : undefined
        }
      />
    );
  };

  return (
    <>
      <MealHistorySurface mode="timeline" meal={viewModel.selectedMeal}>
        {props.isPhoneViewport ? renderMobileTimeline() : renderDesktopTimeline()}
      </MealHistorySurface>

      {modalMode === 'detail' && activeModalMeal ? (
        <WorkspaceOverlayFrame onClose={closeMealModal}>
          <WorkspaceModal
            title="这餐详情"
            description={formatMealDetailSubtitle(activeModalMeal)}
            eyebrow="餐食记录"
            className="meal-log-modal meal-log-preview-modal"
            onClose={closeMealModal}
            footerInfo={
              <span className="meal-log-preview-footer-hint">
                可在「编辑这顿」中评分、补充备注、上传照片或撤回记录
              </span>
            }
            footerActions={
              <FormActions
                className="meal-log-preview-modal-actions"
                primaryLabel="编辑这顿"
                onPrimary={() => setModalMode('enrich')}
              >
                {props.updateMealComposition ? (
                  <ActionButton
                    tone="secondary"
                    type="button"
                    onClick={() => setModalMode('composition')}
                  >
                    调整组合
                  </ActionButton>
                ) : null}
              </FormActions>
            }
          >
            <MealDetailPreview
              meal={activeModalMeal}
              foods={props.foods ?? []}
              participantMembers={activeModalParticipantMembers}
              members={props.members}
              onOpenPhoto={setActivePreviewPhotoId}
              onEditMeal={() => setModalMode('enrich')}
            />
          </WorkspaceModal>
        </WorkspaceOverlayFrame>
      ) : null}

      {modalMode === 'enrich' && activeModalMeal ? (
        <MealEnrichmentModal
          open
          meal={activeModalMeal}
          members={props.members}
          availableFoods={props.foods}
          isUpdating={props.isUpdatingMeal}
          isDeleting={Boolean(props.isDeletingMeal || mealDeletion.isLoadingCheck)}
          updateMealLog={handleModalUpdateMealLog}
          onMealChanged={setPinnedModalMeal}
          onTriggerDelete={
            props.deleteMealLog
              ? () => {
                  void mealDeletion.openCheck(activeModalMeal);
                }
              : undefined
          }
          onClose={closeMealModal}
          formId={mealEnrichmentFormId}
        />
      ) : null}

      {modalMode === 'composition' && activeModalMeal && props.updateMealComposition ? (
        <WorkspaceOverlayFrame
          closeOnBackdrop={!isCompositionBusy}
          busy={isCompositionBusy}
          onClose={closeCompositionIfAllowed}
        >
          <WorkspaceModal
            title="调整组合"
            description="添加或移除这顿包含的食物"
            className="meal-log-modal meal-log-composition-modal"
            busy={isCompositionBusy}
            onClose={closeCompositionIfAllowed}
            footerActions={
              <FormActions
                className="meal-composition-editor-actions"
                primaryLabel={compositionFooter.primaryLabel}
                primaryType="submit"
                primaryForm={mealCompositionFormId}
                isSubmitting={isCompositionBusy}
                secondaryLabel="取消"
                onSecondary={closeCompositionIfAllowed}
              />
            }
          >
            <MealCompositionEditor
              formId={mealCompositionFormId}
              meal={activeModalMeal}
              availableFoods={props.foods ?? []}
              busy={props.isUpdatingMeal}
              onFooterStateChange={setCompositionFooter}
              onSubmit={async (payload) => {
                const saved = await props.updateMealComposition!(activeModalMeal.id, payload);
                setPinnedModalMeal(saved);
                return saved;
              }}
              onRefetchMeal={
                props.refetchMealLog
                  ? async () => {
                      const refreshed = await props.refetchMealLog!(activeModalMeal.id);
                      if (refreshed) {
                        setPinnedModalMeal(refreshed);
                      } else {
                        closeMealModal();
                      }
                      return refreshed;
                    }
                  : undefined
              }
              onSaved={(saved) => {
                setPinnedModalMeal(saved);
                setModalMode('detail');
              }}
              onRequestDeleteMeal={
                props.deleteMealLog
                  ? () => {
                      void mealDeletion.openCheck(activeModalMeal);
                    }
                  : undefined
              }
              onClose={closeCompositionIfAllowed}
            />
          </WorkspaceModal>
        </WorkspaceOverlayFrame>
      ) : null}

      <MealLogDeletionDialog
        open={mealDeletion.open}
        portal
        meal={mealDeletion.meal}
        check={mealDeletion.check}
        isLoadingCheck={mealDeletion.isLoadingCheck}
        checkError={mealDeletion.checkError}
        isSubmitting={mealDeletion.isSubmitting}
        submittingAction={mealDeletion.submittingAction}
        actionError={mealDeletion.actionError}
        isStaleConflict={mealDeletion.isStaleConflict}
        onConfirmDelete={() =>
          void mealDeletion.confirmDelete({
            deleteMealLog: props.deleteMealLog,
            onSuccess: (outcome, targetMeal) => handleMealDeletionSuccess(outcome, targetMeal),
          })
        }
        onRevertInstead={
          props.revertMealRecordOperation || props.revertRecipeCookLog
            ? (revertKind, operationId) =>
                void mealDeletion.revertInstead(revertKind, operationId, {
                  revertMealRecordOperation: props.revertMealRecordOperation,
                  revertRecipeCookLog: props.revertRecipeCookLog,
                  onSuccess: (outcome, targetMeal) => handleMealDeletionSuccess(outcome, targetMeal),
                })
            : undefined
        }
        onCancel={mealDeletion.close}
      />

      {activePreviewPhoto && activeModalMeal && (
        <MealPhotoLightbox
          photo={activePreviewPhoto}
          photos={activeModalMeal.photos}
          title={buildMealTitle(activeModalMeal)}
          onSelectPhoto={(nextPhoto) => setActivePreviewPhotoId(nextPhoto.id)}
          onClose={() => setActivePreviewPhotoId(null)}
        />
      )}
    </>
  );
}

export { EatMealTaskBody } from '../eat/taskBodies/EatMealTaskBody';
