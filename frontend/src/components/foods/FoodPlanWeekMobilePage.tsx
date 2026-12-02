import type { FoodPlanItem, MealType, MediaAsset } from '../../api/types/food';
import { DashboardIcon } from '../../app/shellIcons';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import { parseDateKey, parseDateKeyParts, todayKey } from '../../lib/date';
import { isFoodPlanRecorded } from '../../lib/foodPlan';
import { MEAL_TYPE_LABELS } from '../../lib/ui';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { ActionButton, StateBlock, StatusBadge } from '../ui-kit';
import { FoodUiIcon } from './FoodWorkspacePrimitives';

const WEEKDAY_LABELS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

function getDayMeta(dateKey: string, currentDate: string) {
  const { month, day } = parseDateKeyParts(dateKey);
  const weekday = WEEKDAY_LABELS[parseDateKey(dateKey).getDay()];
  return {
    title: dateKey === currentDate ? '今天' : weekday,
    shortDate: `${month}/${day}`,
  };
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
  const selectedDay = props.days.find((day) => day.date === props.selectedDate)
    ?? props.days.find((day) => day.date === currentDate)
    ?? props.days[0];
  const activeDate = selectedDay?.date ?? props.selectedDate;
  const activeMeta = selectedDay ? getDayMeta(selectedDay.date, currentDate) : null;
  const totalWeekItems = props.days.reduce((total, day) => total + day.items.length, 0);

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
          <span>整周餐食计划 · 共 {totalWeekItems} 项</span>
          <h1>
            {props.weekRange.start.slice(5).replace('-', '/')} - {props.weekRange.end.slice(5).replace('-', '/')}
          </h1>
        </div>
        {props.onCreatePlan ? (
          <ActionButton
            tone="primary"
            type="button"
            className="food-plan-week-mobile-add"
            disabled={props.isUpdatingPlan || props.canCreatePlan === false}
            onClick={() => props.onCreatePlan?.({ planDate: activeDate })}
          >
            <FoodUiIcon name="plus" />
            安排
          </ActionButton>
        ) : null}
      </header>

      {(props.onPreviousWeek || props.onCurrentWeek || props.onNextWeek) ? (
        <div className="food-plan-week-mobile-switcher" aria-label="切换餐食计划周">
          <button type="button" onClick={props.onPreviousWeek} disabled={!props.onPreviousWeek}>
            <FoodUiIcon name="arrowLeft" />
            上一周
          </button>
          <button type="button" onClick={props.onCurrentWeek} disabled={!props.onCurrentWeek}>
            本周
          </button>
          <button type="button" onClick={props.onNextWeek} disabled={!props.onNextWeek}>
            下一周
            <FoodUiIcon name="arrowRight" />
          </button>
        </div>
      ) : null}

      <div className="food-plan-week-mobile-days" aria-label="选择日期">
        {props.days.map((day) => {
          const meta = getDayMeta(day.date, currentDate);
          const isSelected = day.date === activeDate;
          return (
            <button
              key={day.date}
              type="button"
              data-date={day.date}
              className={day.date === currentDate ? 'is-today' : undefined}
              aria-pressed={isSelected}
              onClick={() => props.onSelectDate(day.date)}
            >
              <span>{meta.title}</span>
              <strong>{meta.shortDate}</strong>
              <small>{day.items.length > 0 ? `${day.items.length} 项` : '空'}</small>
            </button>
          );
        })}
      </div>

      <section className="food-plan-week-mobile-panel" aria-label="所选日期餐食计划">
        <div className="food-plan-week-mobile-panel-head">
          <div>
            <h2>{activeMeta ? `${activeMeta.title} · ${activeMeta.shortDate}` : '当日安排'}</h2>
            <span>{selectedDay?.items.length ? `已安排 ${selectedDay.items.length} 项` : '还没有安排'}</span>
          </div>
          {props.onCreatePlan ? (
            <button
              type="button"
              className="food-plan-week-mobile-day-add"
              disabled={props.isUpdatingPlan || props.canCreatePlan === false}
              onClick={() => props.onCreatePlan?.({ planDate: activeDate })}
            >
              <FoodUiIcon name="plus" />
              添加餐食
            </button>
          ) : null}
        </div>

        {selectedDay?.items.length ? (
          <div className="food-plan-week-mobile-list">
            {selectedDay.items.map((item) => {
              const recorded = isFoodPlanRecorded(item);
              const coverAsset = props.getPlanItemCoverAsset?.(item);
              return (
                <button
                  key={item.id}
                  type="button"
                  className={`food-plan-week-mobile-item${recorded ? ' is-recorded' : ''}`}
                  onClick={() => props.onOpenItem(item)}
                >
                  <span className="food-plan-week-mobile-item-media">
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
                    <small>
                      {MEAL_TYPE_LABELS[item.meal_type]}
                      {item.note?.trim() ? ` · ${item.note.trim()}` : ''}
                    </small>
                  </span>
                  <StatusBadge tone={recorded ? 'success' : 'plan'} size="compact">
                    {recorded ? '已记录' : '计划中'}
                  </StatusBadge>
                </button>
              );
            })}
          </div>
        ) : (
          <StateBlock
            status="empty"
            title="这一天还没有餐食安排"
            description="挑一道家常菜、外卖或成品放进这天吧。"
            actionLabel={props.onCreatePlan && props.canCreatePlan !== false ? '安排这一天' : undefined}
            onAction={props.onCreatePlan ? () => props.onCreatePlan?.({ planDate: activeDate }) : undefined}
            className="food-plan-week-mobile-empty"
          />
        )}
      </section>
    </section>
  );
}
