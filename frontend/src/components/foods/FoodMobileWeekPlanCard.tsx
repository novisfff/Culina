import { useId, useState } from 'react';
import type { FoodPlanItem, MealType, MediaAsset } from '../../api/types/food';
import type { HomeWeekPlanState } from '../../features/home/homeDashboardModel';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import {
  addDateKeyDays,
  calendarDaysBetweenDateKeys,
  isInNextCalendarWeek,
  isRollingNextWeekBoundary,
  parseDateKey,
  parseDateKeyParts,
  todayKey,
} from '../../lib/date';
import { isFoodPlanRecorded } from '../../lib/foodPlan';
import { MEAL_TYPE_LABELS } from '../../lib/ui';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { StateBlock, StatusBadge } from '../ui-kit';
import { FoodUiIcon, type FoodIconName } from './FoodWorkspacePrimitives';

const COMPACT_WEEKDAY_CHARS = ['日', '一', '二', '三', '四', '五', '六'];
const FULL_WEEKDAY_LABELS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
const MEAL_ORDER: MealType[] = ['breakfast', 'lunch', 'dinner', 'snack'];
const QUICK_ADD_MEALS: MealType[] = ['breakfast', 'lunch', 'dinner'];
const MAX_INLINE_ITEMS = 3;

const MEAL_SLOT_META: Record<MealType, { icon: FoodIconName; toneClass: string }> = {
  breakfast: { icon: 'sun', toneClass: 'tone-breakfast' },
  lunch: { icon: 'bowl', toneClass: 'tone-lunch' },
  dinner: { icon: 'moon', toneClass: 'tone-dinner' },
  snack: { icon: 'cloche', toneClass: 'tone-snack' },
};

export type MobileWeekPlanDay = {
  date: string;
  label: string;
  items: FoodPlanItem[];
};

function sortPlanItemsByMeal(items: FoodPlanItem[]) {
  return [...items].sort(
    (left, right) => MEAL_ORDER.indexOf(left.meal_type) - MEAL_ORDER.indexOf(right.meal_type),
  );
}

function describeDay(dateKey: string, currentDate: string, index: number) {
  const { month, day } = parseDateKeyParts(dateKey);
  const weekdayIndex = parseDateKey(dateKey).getDay();
  const diffFromToday = calendarDaysBetweenDateKeys(dateKey, currentDate);
  const isToday = diffFromToday === 0;
  const isYesterday = diffFromToday === -1;
  const isPast = diffFromToday < 0;
  const isNextWeek = isInNextCalendarWeek(dateKey, currentDate);
  const isWeekBoundary = isRollingNextWeekBoundary(dateKey, index, currentDate);
  return {
    month,
    day,
    weekdayChar: COMPACT_WEEKDAY_CHARS[weekdayIndex],
    compactChar: isToday ? '今' : isYesterday ? '昨' : COMPACT_WEEKDAY_CHARS[weekdayIndex],
    weekdayLabel: FULL_WEEKDAY_LABELS[weekdayIndex],
    isToday,
    isYesterday,
    isPast,
    isNextWeek,
    isWeekBoundary,
    isWeekend: weekdayIndex === 0 || weekdayIndex === 6,
    dateText: `${month}月${day}日 ${FULL_WEEKDAY_LABELS[weekdayIndex]}`,
  };
}

function formatRangeCompact(start: string, end: string) {
  const s = parseDateKeyParts(start);
  const e = parseDateKeyParts(end);
  return `${s.month}/${s.day} – ${e.month}/${e.day}`;
}

export function FoodMobileWeekPlanCard(props: {
  weekRange: { start: string; end: string };
  days: MobileWeekPlanDay[];
  todayDate?: string;
  title?: string;
  subtitleSuffix?: string;
  selectedDate?: string;
  onSelectDate?: (date: string) => void;
  onPreviousWeek?: () => void;
  onCurrentWeek?: () => void;
  onNextWeek?: () => void;
  collapsible?: boolean;
  defaultExpanded?: boolean;
  showOpenWeekHeaderButton?: boolean;
  showOpenFullFooterLink?: boolean;
  canCreatePlan?: boolean;
  weekPlanState?: HomeWeekPlanState;
  onRetry?: () => void;
  testId?: string;
  dataState?: string;
  stripTestId?: string;
  getPlanItemCoverAsset?: (item: FoodPlanItem) => MediaAsset | null | undefined;
  resolvePlanItemCoverUrl?: (item: FoodPlanItem) => string | undefined;
  onOpenWeekPlan: (date: string) => void;
  onOpenPlanItem?: (item: FoodPlanItem) => void;
  onCreatePlan?: (defaults?: Partial<{ planDate: string; mealType: MealType }>) => void;
}) {
  const currentDate = props.todayDate ?? todayKey();
  const [internalSelectedDate, setInternalSelectedDate] = useState<string>(() => (
    props.days.some((day) => day.date === currentDate)
      ? currentDate
      : props.days[0]?.date ?? currentDate
  ));
  const [isExpanded, setIsExpanded] = useState<boolean>(
    props.collapsible ? Boolean(props.defaultExpanded) : true,
  );
  const agendaId = useId();

  const isControlledSelection = props.selectedDate !== undefined;
  const rawSelectedDate = isControlledSelection ? props.selectedDate! : internalSelectedDate;

  const weekPlanState = props.weekPlanState;
  const isInitialLoading = weekPlanState?.phase === 'loading';
  const isInitialError = weekPlanState?.phase === 'error';
  const isSwitchingWindow = Boolean(
    weekPlanState && !isInitialLoading && (weekPlanState.isPlaceholderData || weekPlanState.isRefreshing),
  );
  const showSkeleton = Boolean(
    isInitialLoading || (weekPlanState?.isPlaceholderData && weekPlanState.isRefreshing),
  );
  const showError = Boolean(
    !showSkeleton && (isInitialError || (weekPlanState?.isPlaceholderData && weekPlanState.hasRefreshError)),
  );

  const totalPlanCount = props.days.reduce((total, day) => total + day.items.length, 0);
  const activeDayIndex = (() => {
    const exactIdx = props.days.findIndex((day) => day.date === rawSelectedDate);
    if (exactIdx >= 0) return exactIdx;
    const todayIdx = props.days.findIndex((day) => day.date === currentDate);
    if (todayIdx >= 0) return todayIdx;
    return 0;
  })();
  const activeDay = props.days[activeDayIndex];
  const activeDate = activeDay?.date ?? currentDate;
  const activeMeta = describeDay(activeDate, currentDate, activeDayIndex);
  const sortedItems = sortPlanItemsByMeal(activeDay?.items ?? []);
  const visibleItems = sortedItems.slice(0, MAX_INLINE_ITEMS);
  const hiddenCount = Math.max(0, sortedItems.length - visibleItems.length);
  const recordedCount = sortedItems.filter((item) => isFoodPlanRecorded(item)).length;
  const hasTodayInWindow = props.days.some((day) => day.date === currentDate);
  const isSchedulableDay = activeDate >= addDateKeyDays(currentDate, -1);
  const canAdd = Boolean(props.onCreatePlan) && props.canCreatePlan !== false && isSchedulableDay;
  const showHeaderOpenButton = props.showOpenWeekHeaderButton !== false;
  const hasWindowNavigation = Boolean(props.onPreviousWeek || props.onNextWeek || props.onCurrentWeek);
  const showTodayJump = (!hasTodayInWindow || !activeMeta.isToday) && Boolean(props.onCurrentWeek || hasTodayInWindow);

  function selectDate(nextDate: string) {
    if (!isControlledSelection) {
      setInternalSelectedDate(nextDate);
    }
    props.onSelectDate?.(nextDate);
  }

  function handleDayPress(date: string) {
    if (props.collapsible) {
      if (date === activeDate && isExpanded) {
        setIsExpanded(false);
        return;
      }
      selectDate(date);
      setIsExpanded(true);
      return;
    }
    selectDate(date);
  }

  function handleReturnToToday() {
    if (hasTodayInWindow) {
      selectDate(currentDate);
    }
    props.onCurrentWeek?.();
  }

  const collapsePreviewText = sortedItems.length > 0
    ? sortedItems.map((item) => item.recipe_title || item.food_name || '未命名餐食').join('、')
    : isSchedulableDay
      ? '当日还没有安排餐食，轻点展开快速排餐'
      : '当日没有餐食安排';

  const cardTitle = props.title ?? '餐食计划';
  const rangeText = formatRangeCompact(props.weekRange.start, props.weekRange.end);
  const effectiveDataState = props.dataState ?? (
    showSkeleton ? 'loading' : showError ? 'error' : sortedItems.length === 0 ? 'empty' : 'ready'
  );

  return (
    <section
      className={[
        'mobile-food-panel',
        'mobile-food-week-summary',
        props.collapsible ? 'is-collapsible-card' : '',
      ].filter(Boolean).join(' ')}
      aria-label="近七天餐食计划"
      data-testid={props.testId}
      data-state={effectiveDataState}
    >
      <div className="mobile-food-week-summary-head">
        <div className="mobile-food-week-summary-copy">
          <div className="mobile-food-week-summary-title">
            <span className="mobile-food-week-icon" aria-hidden="true">
              <FoodUiIcon name="calendar" />
            </span>
            <div className="mobile-food-week-summary-heading">
              <div className="mobile-food-week-summary-heading-row">
                <h2>{cardTitle}</h2>
                {!showSkeleton && !showError ? (
                  <StatusBadge tone={totalPlanCount > 0 ? 'plan' : 'neutral'} size="compact">
                    {totalPlanCount > 0 ? `${totalPlanCount} 项` : '待安排'}
                  </StatusBadge>
                ) : null}
              </div>
              <small>
                {rangeText}
                {props.subtitleSuffix ? ` · ${props.subtitleSuffix}` : ''}
              </small>
            </div>
          </div>
        </div>

        <div className="mobile-food-week-head-controls">
          {hasWindowNavigation ? (
            <div className="mobile-food-week-nav-group" aria-label="切换近七天日期范围">
              {props.onPreviousWeek ? (
                <button
                  type="button"
                  className="mobile-food-week-nav-btn"
                  aria-label="前 7 天"
                  onClick={props.onPreviousWeek}
                >
                  <FoodUiIcon name="arrowLeft" />
                </button>
              ) : null}
              {showTodayJump ? (
                <button
                  type="button"
                  className="mobile-food-week-today-jump"
                  aria-label="回到今天"
                  onClick={handleReturnToToday}
                >
                  今
                </button>
              ) : null}
              {props.onNextWeek ? (
                <button
                  type="button"
                  className="mobile-food-week-nav-btn"
                  aria-label="后 7 天"
                  onClick={props.onNextWeek}
                >
                  <FoodUiIcon name="arrowRight" />
                </button>
              ) : null}
            </div>
          ) : null}

          {showHeaderOpenButton ? (
            <button
              type="button"
              className="mobile-food-week-open"
              aria-label="查看完整餐食日历"
              onClick={() => props.onOpenWeekPlan(activeDate)}
            >
              日历
              <FoodUiIcon name="arrowRight" />
            </button>
          ) : null}
        </div>
      </div>

      {isSwitchingWindow ? (
        <div className="mobile-food-week-sync-status" role="status" aria-live="polite">
          正在同步餐食计划…
        </div>
      ) : null}

      {showSkeleton ? (
        <div className="mobile-food-week-skeleton" aria-label="餐食计划加载中">
          <div className="mobile-food-week-skeleton-strip">
            {[0, 1, 2, 3, 4, 5, 6].map((index) => (
              <span key={index} aria-hidden="true" />
            ))}
          </div>
          <span className="mobile-food-week-skeleton-bar" aria-hidden="true" />
        </div>
      ) : showError ? (
        <StateBlock
          status="error"
          title="餐食计划暂时加载失败"
          description="请稍后重试；其他功能仍可正常使用。"
          actionLabel={props.onRetry ? '重试餐食计划' : undefined}
          onAction={props.onRetry}
        />
      ) : (
        <>
          {props.days.length === 7 ? (
            <div
              className="mobile-food-week-mini-strip"
              role="group"
              aria-label="选择近七天日期"
              data-testid={props.stripTestId}
            >
              {props.days.map((day, index) => {
                const meta = describeDay(day.date, currentDate, index);
                const isSelected = day.date === activeDate;
                const visibleDots = day.items.slice(0, 3);
                return (
                  <button
                    key={day.date}
                    type="button"
                    data-date={day.date}
                    aria-pressed={isSelected}
                    aria-label={`${meta.isToday ? '今天 ' : ''}${meta.dateText}，${day.items.length > 0 ? `已安排 ${day.items.length} 项` : '暂无安排'}`}
                    className={[
                      'mobile-food-week-mini-day',
                      meta.isToday ? 'is-today' : '',
                      meta.isPast ? 'is-past' : '',
                      meta.isWeekend ? 'is-weekend' : '',
                      meta.isWeekBoundary ? 'is-week-boundary' : '',
                      day.items.length > 0 ? 'has-items' : '',
                    ].filter(Boolean).join(' ')}
                    onClick={() => handleDayPress(day.date)}
                  >
                    {meta.isWeekBoundary ? (
                      <span className="mobile-food-week-boundary-tag" aria-hidden="true">下周</span>
                    ) : null}
                    <small>{meta.compactChar}</small>
                    <strong>{meta.day}</strong>
                    <span className="mobile-food-week-mini-dots" aria-hidden="true">
                      {visibleDots.map((item) => (
                        <i
                          key={item.id}
                          className={isFoodPlanRecorded(item) ? 'is-recorded' : 'is-planned'}
                        />
                      ))}
                    </span>
                  </button>
                );
              })}
            </div>
          ) : null}

          {props.collapsible && !isExpanded ? (
            <button
              type="button"
              className="mobile-food-week-collapse-bar"
              aria-expanded={false}
              aria-controls={agendaId}
              aria-label="展开当天安排"
              onClick={() => setIsExpanded(true)}
            >
              <span className="mobile-food-week-collapse-copy">
                <span className="mobile-food-week-collapse-title-row">
                  {activeMeta.isToday ? (
                    <span className="mobile-food-week-today-pill">今天</span>
                  ) : null}
                  {activeMeta.isNextWeek ? (
                    <span className="mobile-food-week-next-pill">下周</span>
                  ) : null}
                  <strong>{activeMeta.dateText}</strong>
                  {sortedItems.length > 0 ? (
                    <span className="mobile-food-week-collapse-count">
                      {recordedCount > 0 ? `${sortedItems.length}项·已记${recordedCount}` : `${sortedItems.length}项`}
                    </span>
                  ) : null}
                </span>
                <small className="mobile-food-week-collapse-preview">{collapsePreviewText}</small>
              </span>
              <span className="mobile-food-week-collapse-action">
                <span>展开</span>
                <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="2.3" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M6 9l6 6 6-6" />
                </svg>
              </span>
            </button>
          ) : null}

          <div
            id={props.collapsible ? agendaId : undefined}
            className={[
              'mobile-food-week-agenda',
              isSwitchingWindow ? 'is-updating' : '',
            ].filter(Boolean).join(' ')}
            aria-label={`${activeMeta.isToday ? '今天' : activeMeta.dateText}的餐食安排`}
            hidden={Boolean(props.collapsible && !isExpanded)}
          >
            <div className="mobile-food-week-agenda-head">
              <div className="mobile-food-week-agenda-day">
                {activeMeta.isToday ? (
                  <span className="mobile-food-week-today-pill">今天</span>
                ) : null}
                {activeMeta.isNextWeek ? (
                  <span className="mobile-food-week-next-pill">下周</span>
                ) : null}
                <strong>{activeMeta.dateText}</strong>
                {sortedItems.length > 0 ? (
                  <small>
                    {recordedCount > 0 ? `${sortedItems.length}项 · 已记${recordedCount}` : `${sortedItems.length}项`}
                  </small>
                ) : null}
              </div>
              <div className="mobile-food-week-agenda-head-actions">
                {!hasWindowNavigation && !activeMeta.isToday && hasTodayInWindow ? (
                  <button
                    type="button"
                    className="mobile-food-week-back-today"
                    onClick={handleReturnToToday}
                  >
                    回今天
                  </button>
                ) : null}
                {sortedItems.length > 0 && props.onCreatePlan && isSchedulableDay ? (
                  <button
                    type="button"
                    className="mobile-food-week-create"
                    disabled={!canAdd}
                    onClick={() => props.onCreatePlan?.({ planDate: activeDate })}
                  >
                    <FoodUiIcon name="plus" />
                    安排
                  </button>
                ) : null}
                {props.collapsible ? (
                  <button
                    type="button"
                    className="mobile-food-week-collapse-btn"
                    aria-expanded={true}
                    aria-controls={agendaId}
                    aria-label="收起当天安排"
                    onClick={() => setIsExpanded(false)}
                  >
                    <span>收起</span>
                    <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="2.3" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <path d="M18 15l-6-6-6 6" />
                    </svg>
                  </button>
                ) : null}
              </div>
            </div>

            {visibleItems.length > 0 ? (
              <div className="mobile-food-week-agenda-list">
                {visibleItems.map((item) => {
                  const recorded = isFoodPlanRecorded(item);
                  const slotMeta = MEAL_SLOT_META[item.meal_type];
                  const mealLabel = MEAL_TYPE_LABELS[item.meal_type];
                  const coverAsset = props.getPlanItemCoverAsset?.(item);
                  const coverUrl = coverAsset
                    ? resolveMediaUrl(coverAsset, 'thumb')
                    : props.resolvePlanItemCoverUrl?.(item);
                  const title = item.recipe_title || item.food_name || '未命名餐食';
                  const subtitle = item.note?.trim()
                    || (item.recipe_id ? '家常菜谱' : '点击查看或记录');

                  return (
                    <button
                      key={item.id}
                      type="button"
                      className={`mobile-food-week-agenda-item${recorded ? ' is-recorded' : ''}`}
                      onClick={() => {
                        if (props.onOpenPlanItem) {
                          props.onOpenPlanItem(item);
                        } else {
                          props.onOpenWeekPlan(activeDate);
                        }
                      }}
                    >
                      <span className={`mobile-food-week-agenda-thumb ${slotMeta.toneClass}${coverUrl ? ' has-photo' : ''}`}>
                        {coverUrl ? (
                          <MediaWithPlaceholder
                            src={coverUrl}
                            srcSet={coverAsset ? buildMediaSrcSet(coverAsset) : undefined}
                            sizes={coverAsset ? buildMediaSizes('thumb') : undefined}
                            alt=""
                            ariaHidden
                            showLabel={false}
                            loading="lazy"
                            decoding="async"
                          />
                        ) : (
                          <FoodUiIcon name={slotMeta.icon} />
                        )}
                      </span>

                      <span className="mobile-food-week-agenda-copy">
                        <span className="mobile-food-week-agenda-title-row">
                          <span className={`mobile-food-week-meal-tag ${slotMeta.toneClass}`}>
                            {mealLabel}
                          </span>
                          <strong>{title}</strong>
                        </span>
                        <small>{subtitle}</small>
                      </span>

                      <span className="mobile-food-week-agenda-trailing">
                        <StatusBadge tone={recorded ? 'success' : 'plan'} size="compact">
                          {recorded ? '已记录' : '计划中'}
                        </StatusBadge>
                        <span className="mobile-food-week-agenda-arrow" aria-hidden="true">
                          <FoodUiIcon name="arrowRight" />
                        </span>
                      </span>
                    </button>
                  );
                })}

                {hiddenCount > 0 ? (
                  <button
                    type="button"
                    className="mobile-food-week-agenda-more"
                    onClick={() => props.onOpenWeekPlan(activeDate)}
                  >
                    <span>还有 {hiddenCount} 项安排，查看当天全部</span>
                    <FoodUiIcon name="arrowRight" />
                  </button>
                ) : props.showOpenFullFooterLink ? (
                  <button
                    type="button"
                    className="mobile-food-week-agenda-more"
                    onClick={() => props.onOpenWeekPlan(activeDate)}
                  >
                    <span>查看全部餐食日历</span>
                    <FoodUiIcon name="arrowRight" />
                  </button>
                ) : null}
              </div>
            ) : (
              <div className="mobile-food-week-agenda-empty" data-testid={props.collapsible ? 'home-day-empty' : undefined}>
                <p>
                  {activeMeta.isToday
                    ? '今天还没有餐食安排，挑一餐快速排进计划吧'
                    : isSchedulableDay
                      ? `${activeMeta.weekdayLabel}（${activeMeta.month}月${activeMeta.day}日）还没有餐食安排`
                      : `${activeMeta.weekdayLabel}没有餐食安排`}
                </p>
                {props.onCreatePlan && isSchedulableDay ? (
                  <div className="mobile-food-week-quick-slots" aria-label="快捷安排餐次">
                    {QUICK_ADD_MEALS.map((mealType) => {
                      const slotMeta = MEAL_SLOT_META[mealType];
                      return (
                        <button
                          key={mealType}
                          type="button"
                          className={`mobile-food-week-quick-slot ${slotMeta.toneClass}`}
                          disabled={!canAdd}
                          onClick={() => props.onCreatePlan?.({ planDate: activeDate, mealType })}
                        >
                          <FoodUiIcon name="plus" />
                          <span>{MEAL_TYPE_LABELS[mealType]}</span>
                        </button>
                      );
                    })}
                  </div>
                ) : null}
                {props.showOpenFullFooterLink ? (
                  <button
                    type="button"
                    className="mobile-food-week-empty-full-link"
                    onClick={() => props.onOpenWeekPlan(activeDate)}
                  >
                    <span>查看全部餐食日历</span>
                    <FoodUiIcon name="arrowRight" />
                  </button>
                ) : null}
              </div>
            )}
          </div>

          {weekPlanState?.hasRefreshError && props.onRetry ? (
            <button
              className="home-highlight-refresh-warning"
              type="button"
              onClick={props.onRetry}
            >
              餐食计划暂时无法更新，请重试
            </button>
          ) : null}
        </>
      )}
    </section>
  );
}
