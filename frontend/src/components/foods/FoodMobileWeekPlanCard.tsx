import { useState } from 'react';
import type { FoodPlanItem, MealType, MediaAsset } from '../../api/types/food';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import { addDateKeyDays, parseDateKey, parseDateKeyParts, todayKey } from '../../lib/date';
import { isFoodPlanRecorded } from '../../lib/foodPlan';
import { MEAL_TYPE_LABELS } from '../../lib/ui';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { StatusBadge } from '../ui-kit';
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

function describeDay(dateKey: string, currentDate: string) {
  const { month, day } = parseDateKeyParts(dateKey);
  const weekdayIndex = parseDateKey(dateKey).getDay();
  const isToday = dateKey === currentDate;
  return {
    month,
    day,
    weekdayChar: COMPACT_WEEKDAY_CHARS[weekdayIndex],
    weekdayLabel: FULL_WEEKDAY_LABELS[weekdayIndex],
    isToday,
    isWeekend: weekdayIndex === 0 || weekdayIndex === 6,
    dateText: `${month}月${day}日 ${FULL_WEEKDAY_LABELS[weekdayIndex]}`,
  };
}

export function FoodMobileWeekPlanCard(props: {
  weekRange: { start: string; end: string };
  days: MobileWeekPlanDay[];
  todayDate?: string;
  canCreatePlan?: boolean;
  getPlanItemCoverAsset?: (item: FoodPlanItem) => MediaAsset | null | undefined;
  onOpenWeekPlan: (date: string) => void;
  onOpenPlanItem?: (item: FoodPlanItem) => void;
  onCreatePlan?: (defaults?: Partial<{ planDate: string; mealType: MealType }>) => void;
}) {
  const currentDate = props.todayDate ?? todayKey();
  const [selectedDate, setSelectedDate] = useState<string>(() => (
    props.days.some((day) => day.date === currentDate)
      ? currentDate
      : props.days[0]?.date ?? currentDate
  ));

  const totalPlanCount = props.days.reduce((total, day) => total + day.items.length, 0);
  const activeDay = props.days.find((day) => day.date === selectedDate)
    ?? props.days.find((day) => day.date === currentDate)
    ?? props.days[0];
  const activeDate = activeDay?.date ?? currentDate;
  const activeMeta = describeDay(activeDate, currentDate);
  const sortedItems = sortPlanItemsByMeal(activeDay?.items ?? []);
  const visibleItems = sortedItems.slice(0, MAX_INLINE_ITEMS);
  const hiddenCount = Math.max(0, sortedItems.length - visibleItems.length);
  const recordedCount = sortedItems.filter((item) => isFoodPlanRecorded(item)).length;
  const hasTodayInWeek = props.days.some((day) => day.date === currentDate);
  const isSchedulableDay = activeDate >= addDateKeyDays(currentDate, -1);
  const canAdd = Boolean(props.onCreatePlan) && props.canCreatePlan !== false && isSchedulableDay;

  return (
    <section className="mobile-food-panel mobile-food-week-summary" aria-label="本周餐食计划">
      <div className="mobile-food-week-summary-head">
        <div className="mobile-food-week-summary-copy">
          <div className="mobile-food-week-summary-title">
            <span className="mobile-food-week-icon" aria-hidden="true">
              <FoodUiIcon name="calendar" />
            </span>
            <div className="mobile-food-week-summary-heading">
              <div className="mobile-food-week-summary-heading-row">
                <h2>本周餐食计划</h2>
                <StatusBadge tone={totalPlanCount > 0 ? 'plan' : 'neutral'} size="compact">
                  {totalPlanCount > 0 ? `${totalPlanCount} 项` : '待安排'}
                </StatusBadge>
              </div>
              <small>
                {props.weekRange.start.slice(5).replace('-', '/')} – {props.weekRange.end.slice(5).replace('-', '/')}
              </small>
            </div>
          </div>
        </div>
        <button
          type="button"
          className="mobile-food-week-open"
          aria-label="查看整周计划"
          onClick={() => props.onOpenWeekPlan(activeDate)}
        >
          整周
          <FoodUiIcon name="arrowRight" />
        </button>
      </div>

      {props.days.length === 7 ? (
        <div className="mobile-food-week-mini-strip" role="group" aria-label="选择本周日期">
          {props.days.map((day) => {
            const meta = describeDay(day.date, currentDate);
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
                  meta.isWeekend ? 'is-weekend' : '',
                  day.items.length > 0 ? 'has-items' : '',
                ].filter(Boolean).join(' ')}
                onClick={() => setSelectedDate(day.date)}
              >
                <small>{meta.weekdayChar}</small>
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

      <div className="mobile-food-week-agenda" aria-label={`${activeMeta.isToday ? '今天' : activeMeta.dateText}的餐食安排`}>
        <div className="mobile-food-week-agenda-head">
          <div className="mobile-food-week-agenda-day">
            {activeMeta.isToday ? (
              <span className="mobile-food-week-today-pill">今天</span>
            ) : null}
            <strong>{activeMeta.dateText}</strong>
            {sortedItems.length > 0 ? (
              <small>
                {recordedCount > 0 ? `${sortedItems.length} 项 · 已记 ${recordedCount}` : `${sortedItems.length} 项安排`}
              </small>
            ) : null}
          </div>
          <div className="mobile-food-week-agenda-head-actions">
            {!activeMeta.isToday && hasTodayInWeek ? (
              <button
                type="button"
                className="mobile-food-week-back-today"
                onClick={() => setSelectedDate(currentDate)}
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
          </div>
        </div>

        {visibleItems.length > 0 ? (
          <div className="mobile-food-week-agenda-list">
            {visibleItems.map((item) => {
              const recorded = isFoodPlanRecorded(item);
              const slotMeta = MEAL_SLOT_META[item.meal_type];
              const mealLabel = MEAL_TYPE_LABELS[item.meal_type];
              const coverAsset = props.getPlanItemCoverAsset?.(item);
              const coverUrl = resolveMediaUrl(coverAsset, 'thumb');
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
                        srcSet={buildMediaSrcSet(coverAsset)}
                        sizes={buildMediaSizes('thumb')}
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
                      <strong>{item.food_name}</strong>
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
            ) : null}
          </div>
        ) : (
          <div className="mobile-food-week-agenda-empty">
            <p>
              {activeMeta.isToday
                ? '今天还没有餐食安排，挑一餐快速排进计划吧'
                : isSchedulableDay
                  ? `${activeMeta.weekdayLabel}还没有餐食安排`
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
          </div>
        )}
      </div>
    </section>
  );
}
