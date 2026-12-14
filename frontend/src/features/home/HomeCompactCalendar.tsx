import { DashboardIcon } from '../../app/shellIcons';
import type { FoodPlanItem, MealType } from '../../api/types';
import { MediaWithPlaceholder } from '../../components/MediaPlaceholder';
import { FoodMobileWeekPlanCard, type MobileWeekPlanDay } from '../../components/foods/FoodMobileWeekPlanCard';
import { StateBlock } from '../../components/ui-kit';
import { todayKey } from '../../lib/date';
import { MEAL_TYPE_LABELS } from '../../lib/ui';
import { isFoodPlanRecorded } from '../../lib/foodPlan';
import {
  formatDashboardPlanRange,
  getDashboardPlanProgress,
  type DashboardPlanDay,
  type HomeWeekPlanState,
} from './homeDashboardModel';

const MEAL_TYPE_ARTWORK: Record<MealType, string> = {
  breakfast: '/assets/home-meal-breakfast.webp',
  lunch: '/assets/home-meal-lunch.webp',
  dinner: '/assets/home-meal-dinner.webp',
  snack: '/assets/home-meal-snack.webp',
};

const DEFAULT_WEEK_PLAN_STATE: HomeWeekPlanState = {
  phase: 'ready',
  hasRefreshError: false,
  isRefreshing: false,
  isPlaceholderData: false,
};

export function HomeCompactCalendar(props: {
  days: DashboardPlanDay[];
  selectedDate: string;
  selectedSummary: string;
  weekPlanState?: HomeWeekPlanState;
  onSelectDate: (date: string) => void;
  onPreviousWeek: () => void;
  onCurrentWeek: () => void;
  onNextWeek: () => void;
  onOpenFullWeek: (planDate: string) => void;
  onAddMeal: (planDate: string, mealType: MealType) => void;
  onOpenPlanDetail: (item: FoodPlanItem) => void;
  onOpenMealPlans: (planDate: string, mealType: MealType, items: FoodPlanItem[]) => void;
  onRetry?: () => void;
  resolvePlanItemCoverUrl?: (item: FoodPlanItem) => string | undefined;
  mobile?: boolean;
}) {
  const weekPlanState = props.weekPlanState ?? DEFAULT_WEEK_PLAN_STATE;
  const isInitialLoading = weekPlanState.phase === 'loading';
  const isInitialError = weekPlanState.phase === 'error';
  const isSwitchingWeek = !isInitialLoading && (weekPlanState.isPlaceholderData || weekPlanState.isRefreshing);
  const showCalendarSkeleton = isInitialLoading || (weekPlanState.isPlaceholderData && weekPlanState.isRefreshing);
  const showCalendarError = !showCalendarSkeleton && (isInitialError || (weekPlanState.isPlaceholderData && weekPlanState.hasRefreshError));
  const selectedDay = props.days.find((day) => day.date === props.selectedDate);
  const selectedDayProgress = getDashboardPlanProgress(
    selectedDay?.mealItems.flatMap((meal) => meal.items) ?? [],
  );
  const isSelectedDayEmpty = Boolean(selectedDay && selectedDayProgress.totalCount === 0);
  const todayInWindow = props.days.find((day) => day.isToday);
  const isCurrentWindow = Boolean(todayInWindow);

  const calendarDataState = showCalendarSkeleton
    ? 'loading'
    : showCalendarError
      ? 'error'
      : isSelectedDayEmpty
        ? 'empty'
        : 'ready';

  if (props.mobile) {
    const mobileDays: MobileWeekPlanDay[] = props.days.map((day) => ({
      date: day.date,
      label: day.dayLabel,
      items: day.mealItems.flatMap((meal) => meal.items),
    }));
    const weekRange = props.days.length > 0
      ? { start: props.days[0].date, end: props.days[props.days.length - 1].date }
      : { start: props.selectedDate || todayKey(), end: props.selectedDate || todayKey() };
    const inferredToday = todayInWindow?.date ?? todayKey();

    return (
      <FoodMobileWeekPlanCard
        title="近期怎么吃"
        subtitleSuffix="滚动 7 天"
        weekRange={weekRange}
        days={mobileDays}
        todayDate={inferredToday}
        selectedDate={props.selectedDate}
        onSelectDate={props.onSelectDate}
        onPreviousWeek={props.onPreviousWeek}
        onCurrentWeek={props.onCurrentWeek}
        onNextWeek={props.onNextWeek}
        collapsible
        defaultExpanded={false}
        showOpenWeekHeaderButton={false}
        showOpenFullFooterLink
        weekPlanState={weekPlanState}
        onRetry={props.onRetry}
        testId="mobile-week-plan"
        stripTestId="mobile-home-calendar-days"
        dataState={calendarDataState}
        resolvePlanItemCoverUrl={props.resolvePlanItemCoverUrl}
        onOpenWeekPlan={props.onOpenFullWeek}
        onOpenPlanItem={props.onOpenPlanDetail}
        onCreatePlan={(defaults) => props.onAddMeal(defaults?.planDate ?? props.selectedDate, defaults?.mealType ?? 'dinner')}
      />
    );
  }

  const selectedDateLabel = selectedDay
    ? selectedDay.dayLabel.endsWith(selectedDay.weekday)
      ? selectedDay.dayLabel.slice(0, -selectedDay.weekday.length)
      : selectedDay.dayLabel
    : props.selectedSummary;
  const weekDateRange =
    props.days.length > 0
      ? formatDashboardPlanRange({ start: props.days[0].date, end: props.days[props.days.length - 1].date })
      : '';

  function handleDesktopReturnToday() {
    if (todayInWindow) {
      props.onSelectDate(todayInWindow.date);
    }
    props.onCurrentWeek();
  }

  return (
    <section
      className="home-compact-calendar"
      aria-label="近七天餐食计划"
      data-testid="home-week-plan"
      data-state={calendarDataState}
    >
      <header className="home-compact-calendar-head">
        <div className="home-compact-calendar-title">
          <span className="home-compact-calendar-title-icon" aria-hidden="true">
            <DashboardIcon name="calendar" />
          </span>
          <div>
            <h3>近期怎么吃</h3>
            <p>从昨天起向后看 5 天，周末也能直接安排下周餐食</p>
          </div>
        </div>
        {weekDateRange && <span className="home-compact-week-range">{weekDateRange}</span>}
        <div className="home-compact-week-controls">
          <button type="button" aria-label="前 7 天" onClick={props.onPreviousWeek}>
            <DashboardIcon name="arrow-left" />
          </button>
          <button
            className={`home-compact-current-week${isCurrentWindow && selectedDay?.isToday ? ' is-today-active' : ''}`}
            type="button"
            onClick={handleDesktopReturnToday}
          >
            今天
          </button>
          <button type="button" aria-label="后 7 天" onClick={props.onNextWeek}>
            <DashboardIcon name="arrow-right" />
          </button>
        </div>
      </header>

      {isSwitchingWeek ? (
        <div className="home-compact-week-status" role="status" aria-live="polite">
          正在同步餐食计划…
        </div>
      ) : null}

      {showCalendarSkeleton ? (
        <div className="home-compact-skeleton" aria-label="餐食计划加载中">
          <div className="home-compact-skeleton-days">
            {[0, 1, 2, 3, 4, 5, 6].map((index) => (
              <span key={index} aria-hidden="true" />
            ))}
          </div>
          <span className="home-compact-skeleton-detail" aria-hidden="true" />
        </div>
      ) : showCalendarError ? (
        <StateBlock
          status="error"
          title="餐食计划暂时加载失败"
          description="请稍后重试；首页其他功能仍可正常使用。"
          actionLabel={props.onRetry ? '重试餐食计划' : undefined}
          onAction={props.onRetry}
        />
      ) : (
        <>
          <div className="home-compact-days">
            {props.days.map((day) => {
              const progress = getDashboardPlanProgress(day.mealItems.flatMap((meal) => meal.items));
              const dateLabel = day.dayLabel.endsWith(day.weekday)
                ? day.dayLabel.slice(0, -day.weekday.length)
                : day.dayLabel;
              const weekdayLabel = day.isToday ? '今天' : day.isYesterday ? '昨天' : `周${day.weekday}`;
              return (
                <button
                  key={day.date}
                  type="button"
                  aria-label={`选择 ${day.date}，${day.totalCount} 项餐食安排`}
                  aria-pressed={day.date === props.selectedDate}
                  className={[
                    day.date === props.selectedDate ? 'is-selected' : '',
                    day.isToday ? 'is-today' : '',
                    day.isPast ? 'is-past' : '',
                    day.isWeekBoundary ? 'is-week-boundary' : '',
                    progress.totalCount > 0 ? 'has-plan' : '',
                    progress.state === 'partial' ? 'is-partial' : '',
                    progress.state === 'complete' ? 'is-complete' : '',
                  ]
                    .filter(Boolean)
                    .join(' ')}
                  onClick={() => props.onSelectDate(day.date)}
                >
                  {day.isWeekBoundary ? (
                    <span className="home-compact-week-boundary-tag" aria-hidden="true">下周</span>
                  ) : null}
                  <span className="home-compact-day-date">
                    <span className="home-compact-day-weekday">{weekdayLabel}</span>
                    <strong>{dateLabel}</strong>
                  </span>
                  <span className="home-compact-day-status">
                    <i aria-hidden="true" />
                    {progress.totalCount > 0 && (
                      <span>{progress.label}</span>
                    )}
                  </span>
                </button>
              );
            })}
          </div>

          <div
            className={[
              'home-compact-day-detail',
              isSwitchingWeek ? 'is-updating' : '',
            ].filter(Boolean).join(' ')}
          >
            {isSelectedDayEmpty ? (
              <div className="home-compact-week-empty" data-testid="home-day-empty">
                <div className="home-compact-week-empty-visual" aria-hidden="true">
                  <img
                    className="home-compact-week-empty-art"
                    src="/assets/home-week-plan-empty.webp"
                    alt=""
                    loading="lazy"
                    decoding="async"
                    draggable={false}
                  />
                </div>
                <div className="home-compact-week-empty-copy">
                  <strong>当日还没有安排餐食</strong>
                  <p>从任意餐次开始安排，让当天吃什么更清楚。</p>
                </div>
                <div className="home-compact-week-empty-actions" aria-label="餐次安排入口">
                  {selectedDay?.mealItems.map((meal) => (
                    <button
                      key={meal.mealType}
                      type="button"
                      aria-label={`为${selectedDateLabel}${MEAL_TYPE_LABELS[meal.mealType]}安排餐食`}
                      onClick={() => props.onAddMeal(selectedDay.date, meal.mealType)}
                    >
                      <img
                        className="home-compact-week-empty-action-art"
                        src={MEAL_TYPE_ARTWORK[meal.mealType]}
                        width="320"
                        height="320"
                        alt=""
                        aria-hidden="true"
                        loading="lazy"
                        decoding="async"
                        draggable={false}
                      />
                      <span className="home-compact-week-empty-action-copy">
                        <span className="home-compact-week-empty-action-label">
                          {MEAL_TYPE_LABELS[meal.mealType]}
                        </span>
                        <strong>
                          <DashboardIcon name="plus" />
                          安排
                        </strong>
                      </span>
                    </button>
                  ))}
                </div>
                <button
                  className="home-compact-full-week-button is-empty-day-button"
                  type="button"
                  aria-label="完整餐食日历"
                  onClick={() => props.onOpenFullWeek(props.selectedDate)}
                >
                  <span>完整餐食日历</span>
                  <DashboardIcon name="arrow-right" />
                </button>
              </div>
            ) : (
              <>
                <div className="home-compact-day-detail-head">
                  <div className="home-compact-day-summary-copy">
                    <span>
                      {selectedDay?.isToday
                        ? '今天'
                        : selectedDay?.isYesterday
                          ? '昨天'
                          : selectedDay
                            ? `周${selectedDay.weekday}`
                            : '已选日期'}
                    </span>
                    <strong>{selectedDateLabel}</strong>
                    <small>
                      {selectedDayProgress.totalCount
                        ? `${selectedDay?.plannedMealCount ?? 0} 个餐次 · ${selectedDayProgress.totalCount} 项餐食安排 · 已记录 ${selectedDayProgress.recordedCount} 项`
                        : '当天还没有安排餐食'}
                    </small>
                  </div>
                  <button
                    className="home-compact-full-week-button"
                    type="button"
                    aria-label="完整餐食日历"
                    onClick={() => props.onOpenFullWeek(props.selectedDate)}
                  >
                    <span>完整餐食日历</span>
                    <DashboardIcon name="arrow-right" />
                  </button>
                </div>
                <div
                  className="home-compact-meal-grid"
                  aria-label={`${selectedDateLabel}餐次安排`}
                >
                  {selectedDay?.mealItems.map((meal) => {
                    const progress = getDashboardPlanProgress(meal.items);
                    const visibleItems = meal.items.slice(0, 2);
                    const hiddenItemCount = meal.items.length - visibleItems.length;
                    return (
                      <section
                        key={meal.mealType}
                        className={[
                          'home-compact-meal-slot',
                          meal.items.length > 0 ? 'has-items' : '',
                          meal.items.length === 0 ? 'is-empty' : '',
                          hiddenItemCount > 0 ? 'has-overflow' : '',
                        ]
                          .filter(Boolean)
                          .join(' ')}
                      >
                        {meal.items.length === 0 && (
                          <img
                            className="home-compact-meal-empty-art"
                            src={MEAL_TYPE_ARTWORK[meal.mealType]}
                            width="320"
                            height="320"
                            alt=""
                            aria-hidden="true"
                            loading="lazy"
                            decoding="async"
                            draggable={false}
                          />
                        )}
                        <div className="home-compact-meal-slot-head">
                          <strong>{MEAL_TYPE_LABELS[meal.mealType]}</strong>
                          {progress.totalCount > 0 && (
                            <>
                              <span className="home-compact-meal-status-long">
                                {progress.totalCount} 项餐食安排 · 已记录 {progress.recordedCount} 项
                              </span>
                              <span className="home-compact-meal-status-tablet">
                                已记 {progress.recordedCount}/{progress.totalCount}
                              </span>
                            </>
                          )}
                        </div>
                        <div className="home-compact-meal-items">
                          <div className="home-compact-meal-foods">
                            {visibleItems.map((item) => {
                              const title = item.recipe_title || item.food_name || '未命名餐食';
                              const coverUrl = props.resolvePlanItemCoverUrl?.(item);
                              return (
                                <button
                                  key={item.id}
                                  className={[
                                    'home-compact-meal-item',
                                    isFoodPlanRecorded(item) ? 'is-cooked' : '',
                                    'has-media',
                                    coverUrl ? 'has-cover' : '',
                                  ]
                                    .filter(Boolean)
                                    .join(' ')}
                                  type="button"
                                  title={title}
                                  aria-label={`${title}，${isFoodPlanRecorded(item) ? '已记录' : '还未记录'}`}
                                  onClick={() => props.onOpenPlanDetail(item)}
                                >
                                  <MediaWithPlaceholder
                                    src={coverUrl}
                                    alt=""
                                    className="home-compact-meal-item-media"
                                    imageClassName="home-compact-meal-item-image"
                                    loading="lazy"
                                    decoding="async"
                                    showLabel={false}
                                    ariaHidden
                                  />
                                  <span className="home-compact-meal-item-label">{title}</span>
                                </button>
                              );
                            })}
                          </div>
                          <div className="home-compact-meal-actions">
                            {hiddenItemCount > 0 && (
                              <button
                                className="home-compact-meal-more"
                                type="button"
                                aria-label={`查看${MEAL_TYPE_LABELS[meal.mealType]}全部 ${meal.items.length} 项安排`}
                                onClick={() => props.onOpenMealPlans(selectedDay.date, meal.mealType, meal.items)}
                              >
                                +{hiddenItemCount}
                              </button>
                            )}
                            <button
                              className="home-compact-meal-add"
                              type="button"
                              aria-label={`为${selectedDateLabel}${MEAL_TYPE_LABELS[meal.mealType]}安排餐食`}
                              onClick={() => props.onAddMeal(selectedDay.date, meal.mealType)}
                            >
                              <DashboardIcon name="plus" />
                              <span>{meal.items.length === 0 ? '安排' : '加餐'}</span>
                            </button>
                          </div>
                        </div>
                      </section>
                    );
                  })}
                </div>
              </>
            )}
          </div>
          {weekPlanState.hasRefreshError && props.onRetry ? (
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
