import type { FoodPlanItem, MealType, MediaAsset } from '../../api/types/food';
import { DashboardIcon } from '../../app/shellIcons';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import {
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
import { ActionButton, StatusBadge } from '../ui-kit';
import { FoodUiIcon, type FoodIconName } from './FoodWorkspacePrimitives';

const WEEKDAY_SHORT_CHARS = ['日', '一', '二', '三', '四', '五', '六'];
const WEEKDAY_FULL_LABELS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

const MEAL_SLOTS: Array<{
  mealType: MealType;
  icon: FoodIconName;
  emptyPrompt: string;
  toneClass: string;
}> = [
  { mealType: 'breakfast', icon: 'sun', emptyPrompt: '元气开启一天，挑份早餐吧', toneClass: 'tone-breakfast' },
  { mealType: 'lunch', icon: 'bowl', emptyPrompt: '中午吃点顺手的家常或快手餐', toneClass: 'tone-lunch' },
  { mealType: 'dinner', icon: 'moon', emptyPrompt: '晚间聚餐，选几道热乎好菜', toneClass: 'tone-dinner' },
  { mealType: 'snack', icon: 'cloche', emptyPrompt: '下午茶、夜宵或水果小点', toneClass: 'tone-snack' },
];

function getDayMeta(dateKey: string, currentDate: string, index: number) {
  const { year, month, day } = parseDateKeyParts(dateKey);
  const weekdayIndex = parseDateKey(dateKey).getDay();
  const diffFromToday = calendarDaysBetweenDateKeys(dateKey, currentDate);
  const isToday = diffFromToday === 0;
  const isYesterday = diffFromToday === -1;
  const isPast = diffFromToday < 0;
  const isNextWeek = isInNextCalendarWeek(dateKey, currentDate);
  const isWeekBoundary = isRollingNextWeekBoundary(dateKey, index, currentDate);
  return {
    year,
    month,
    day,
    weekdayChar: isToday ? '今' : isYesterday ? '昨' : WEEKDAY_SHORT_CHARS[weekdayIndex],
    weekdayLabel: WEEKDAY_FULL_LABELS[weekdayIndex],
    isToday,
    isYesterday,
    isPast,
    isNextWeek,
    isWeekBoundary,
    isWeekend: weekdayIndex === 0 || weekdayIndex === 6,
    headline: isToday ? `今天 · ${month}月${day}日 ${WEEKDAY_FULL_LABELS[weekdayIndex]}` : `${month}月${day}日 ${WEEKDAY_FULL_LABELS[weekdayIndex]}`,
  };
}

function formatRangeShort(start: string, end: string) {
  const s = parseDateKeyParts(start);
  const e = parseDateKeyParts(end);
  return `${s.month}/${s.day} – ${e.month}/${e.day}`;
}

export function FoodPlanWeekMobilePage(props: {
  weekRange: { start: string; end: string };
  days: Array<{ date: string; label: string; items: FoodPlanItem[] }>;
  selectedDate: string;
  todayDate?: string;
  isUpdatingPlan?: boolean;
  canCreatePlan?: boolean;
  getPlanItemCoverAsset?: (item: FoodPlanItem) => MediaAsset | null | undefined;
  onSelectDate: (date: string) => void;
  onPreviousWeek?: () => void;
  onCurrentWeek?: () => void;
  onNextWeek?: () => void;
  onCreatePlan?: (defaults?: Partial<{ planDate: string; mealType: MealType }>) => void;
  onOpenItem: (item: FoodPlanItem) => void;
  onBack: () => void;
}) {
  const currentDate = props.todayDate ?? todayKey();
  const selectedDayIndex = (() => {
    const exact = props.days.findIndex((day) => day.date === props.selectedDate);
    if (exact >= 0) return exact;
    const todayIdx = props.days.findIndex((day) => day.date === currentDate);
    return todayIdx >= 0 ? todayIdx : 0;
  })();
  const selectedDay = props.days[selectedDayIndex];
  const activeDate = selectedDay?.date ?? props.selectedDate;
  const activeMeta = selectedDay
    ? getDayMeta(selectedDay.date, currentDate, selectedDayIndex)
    : getDayMeta(currentDate, currentDate, 0);
  const totalWeekItems = props.days.reduce((total, day) => total + day.items.length, 0);
  const plannedDayCount = props.days.filter((day) => day.items.length > 0).length;
  const recordedWeekItems = props.days.reduce(
    (total, day) => total + day.items.filter((item) => isFoodPlanRecorded(item)).length,
    0,
  );
  const selectedItems = selectedDay?.items ?? [];
  const selectedRecordedCount = selectedItems.filter((item) => isFoodPlanRecorded(item)).length;
  const isCurrentWeekShown = props.days.some((day) => day.date === currentDate);
  const canAdd = Boolean(props.onCreatePlan) && !props.isUpdatingPlan && props.canCreatePlan !== false;

  return (
    <section className="food-plan-week-mobile-page" aria-label="周餐食计划">
      <header className="food-plan-week-mobile-head">
        <button
          type="button"
          className="food-plan-week-mobile-back"
          aria-label="返回食物页"
          onClick={props.onBack}
        >
          <DashboardIcon name="chevron" />
        </button>
        <div className="food-plan-week-mobile-title">
          <h1>{activeMeta.year}年{activeMeta.month}月</h1>
          <span>
            {formatRangeShort(props.weekRange.start, props.weekRange.end)}
            {totalWeekItems > 0 ? ` · 共 ${totalWeekItems} 餐` : ' · 餐食日历'}
          </span>
        </div>
        {props.onCreatePlan ? (
          <ActionButton
            tone="primary"
            type="button"
            className="food-plan-week-mobile-add"
            disabled={!canAdd}
            onClick={() => props.onCreatePlan?.({ planDate: activeDate })}
          >
            <FoodUiIcon name="plus" />
            安排
          </ActionButton>
        ) : null}
      </header>

      <section className="food-plan-week-mobile-calendar" aria-label="近七天日历">
        <div className="food-plan-week-mobile-cal-head">
          <div className="food-plan-week-mobile-cal-meta">
            <strong>{totalWeekItems > 0 ? `已规划 ${plannedDayCount}/7 天` : '近 7 天餐单'}</strong>
            <small>
              {totalWeekItems > 0
                ? (recordedWeekItems > 0 ? `已记录 ${recordedWeekItems} 餐` : '点选日期查看当日安排')
                : '轻点下方餐次即可排餐'}
            </small>
          </div>
          {(props.onPreviousWeek || props.onCurrentWeek || props.onNextWeek) ? (
            <div className="food-plan-week-mobile-switcher" aria-label="切换近七天日期范围">
              <button
                type="button"
                aria-label="前 7 天"
                onClick={props.onPreviousWeek}
                disabled={!props.onPreviousWeek}
              >
                <FoodUiIcon name="arrowLeft" />
              </button>
              <button
                type="button"
                className={isCurrentWeekShown && activeMeta.isToday ? 'is-current-week' : undefined}
                onClick={() => {
                  if (isCurrentWeekShown) {
                    props.onSelectDate(currentDate);
                  }
                  props.onCurrentWeek?.();
                }}
                disabled={!props.onCurrentWeek}
              >
                今天
              </button>
              <button
                type="button"
                aria-label="后 7 天"
                onClick={props.onNextWeek}
                disabled={!props.onNextWeek}
              >
                <FoodUiIcon name="arrowRight" />
              </button>
            </div>
          ) : null}
        </div>

        <div className="food-plan-week-mobile-days" aria-label="选择日期">
          {props.days.map((day, index) => {
            const meta = getDayMeta(day.date, currentDate, index);
            const isSelected = day.date === activeDate;
            const visibleDots = day.items.slice(0, 3);
            const showMonthHint = meta.day === 1 && index > 0;
            return (
              <button
                key={day.date}
                type="button"
                data-date={day.date}
                className={[
                  'food-plan-week-mobile-day',
                  meta.isToday ? 'is-today' : '',
                  meta.isPast ? 'is-past' : '',
                  meta.isWeekend ? 'is-weekend' : '',
                  meta.isWeekBoundary ? 'is-week-boundary' : '',
                  day.items.length > 0 ? 'has-items' : '',
                ].filter(Boolean).join(' ')}
                aria-pressed={isSelected}
                aria-label={`${meta.headline}，${day.items.length > 0 ? `已安排 ${day.items.length} 项` : '暂无安排'}`}
                onClick={() => props.onSelectDate(day.date)}
              >
                {meta.isWeekBoundary ? (
                  <span className="food-plan-week-mobile-boundary-tag" aria-hidden="true">下周</span>
                ) : null}
                <span className="food-plan-week-mobile-day-weekday">{meta.weekdayChar}</span>
                <span className="food-plan-week-mobile-day-num">{meta.day}</span>
                <span className="food-plan-week-mobile-day-indicator" aria-hidden="true">
                  {visibleDots.length > 0 ? (
                    <span className="food-plan-week-mobile-day-dots">
                      {visibleDots.map((item) => (
                        <i
                          key={item.id}
                          className={isFoodPlanRecorded(item) ? 'is-recorded' : 'is-planned'}
                        />
                      ))}
                    </span>
                  ) : showMonthHint ? (
                    <em className="food-plan-week-mobile-month-hint">{meta.month}月</em>
                  ) : null}
                </span>
              </button>
            );
          })}
        </div>
      </section>

      <section className="food-plan-week-mobile-agenda" aria-label="所选日期餐食计划">
        <div className="food-plan-week-mobile-day-banner">
          <div>
            <h2>{activeMeta.headline}</h2>
            <span>
              {selectedItems.length > 0
                ? (selectedRecordedCount > 0
                  ? `已安排 ${selectedItems.length} 项 · 已记录 ${selectedRecordedCount} 项`
                  : `已安排 ${selectedItems.length} 项餐食`)
                : activeMeta.isToday
                  ? '今天还没有排餐，挑一道放进餐单吧'
                  : '这一天还没有排餐，挑一道放进餐单吧'}
            </span>
          </div>
          <StatusBadge tone={selectedItems.length > 0 ? 'plan' : 'neutral'} size="compact">
            {selectedItems.length > 0 ? `${selectedItems.length} 项` : '待规划'}
          </StatusBadge>
        </div>

        <div className="food-plan-week-mobile-slots">
          {MEAL_SLOTS.map((slot) => {
            const slotItems = selectedItems.filter((item) => item.meal_type === slot.mealType);
            const mealLabel = MEAL_TYPE_LABELS[slot.mealType];
            const hasSlotItems = slotItems.length > 0;

            return (
              <section
                key={slot.mealType}
                className={`food-plan-week-mobile-slot ${slot.toneClass}${hasSlotItems ? ' has-items' : ' is-empty'}`}
                aria-label={`${mealLabel}安排`}
              >
                {hasSlotItems ? (
                  <>
                    <div className="food-plan-week-mobile-slot-head">
                      <div className="food-plan-week-mobile-slot-title">
                        <span className="food-plan-week-mobile-slot-icon" aria-hidden="true">
                          <FoodUiIcon name={slot.icon} />
                        </span>
                        <div>
                          <h3>{mealLabel}</h3>
                          <small>{slotItems.length} 道餐食</small>
                        </div>
                      </div>
                      {props.onCreatePlan ? (
                        <button
                          type="button"
                          className="food-plan-week-mobile-slot-quick-add"
                          aria-label={`添加${mealLabel}`}
                          disabled={!canAdd}
                          onClick={() => props.onCreatePlan?.({ planDate: activeDate, mealType: slot.mealType })}
                        >
                          <FoodUiIcon name="plus" />
                        </button>
                      ) : null}
                    </div>

                    <div className="food-plan-week-mobile-list">
                      {slotItems.map((item) => {
                        const recorded = isFoodPlanRecorded(item);
                        const coverAsset = props.getPlanItemCoverAsset?.(item);
                        return (
                          <button
                            key={item.id}
                            type="button"
                            className={`food-plan-week-mobile-item${recorded ? ' is-recorded' : ''}`}
                            onClick={() => props.onOpenItem(item)}
                          >
                            <span className={`food-plan-week-mobile-item-media${coverAsset ? '' : ' is-empty'}`}>
                              <MediaWithPlaceholder
                                src={resolveMediaUrl(coverAsset, 'thumb')}
                                srcSet={buildMediaSrcSet(coverAsset)}
                                sizes={buildMediaSizes('thumb')}
                                alt=""
                                ariaHidden
                                showLabel={false}
                                loading="lazy"
                                decoding="async"
                              />
                            </span>
                            <span className="food-plan-week-mobile-item-copy">
                              <strong>{item.food_name}</strong>
                              <small>{item.note?.trim() || (item.recipe_id ? '家常菜谱' : '轻点查看或记录')}</small>
                            </span>
                            <StatusBadge tone={recorded ? 'success' : 'plan'} size="compact">
                              {recorded ? '已记录' : '计划中'}
                            </StatusBadge>
                          </button>
                        );
                      })}
                    </div>
                  </>
                ) : (
                  <button
                    type="button"
                    className="food-plan-week-mobile-slot-empty-trigger"
                    aria-label={`安排${mealLabel}`}
                    disabled={!canAdd}
                    onClick={() => props.onCreatePlan?.({ planDate: activeDate, mealType: slot.mealType })}
                  >
                    <span className="food-plan-week-mobile-slot-icon" aria-hidden="true">
                      <FoodUiIcon name={slot.icon} />
                    </span>
                    <span className="food-plan-week-mobile-slot-empty-copy">
                      <strong>{mealLabel}</strong>
                      <small>{slot.emptyPrompt}</small>
                    </span>
                    {props.onCreatePlan ? (
                      <span className="food-plan-week-mobile-slot-empty-pill">
                        <FoodUiIcon name="plus" />
                        安排
                      </span>
                    ) : null}
                  </button>
                )}
              </section>
            );
          })}
        </div>
      </section>
    </section>
  );
}
