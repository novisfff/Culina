import type { ReactNode } from 'react';
import type { Food, MealLog, MediaAsset, Member, UpdateMealLogPayload } from '../../api/types/meal';
import { OptionChipGroup, SearchField, StateBlock } from '../../components/ui-kit';
import { MEAL_TYPE_LABELS } from '../../lib/ui';
import { MealCover, type MealCoverFood } from './MealCover';
import { MealInlineRating } from './MealInlineRating';
import { MealLogIcon } from './MealLogIcons';
import { selectMealPreviewMedia } from './MealComposerModel';
import {
  MEAL_FILTERS,
  buildMealTitle,
  formatDateGroupLabel,
  formatMealTime,
  getMealIconName,
  getMealMediaCount,
  getMealParticipantCount,
  getMealRatingValue,
  getMealTone,
  type MealLogMealFilter,
} from './MealLogWorkspaceModel';

export type MealTimelineRowModel = {
  meal: MealLog;
  title: string;
  hasFoods: boolean;
  foodCount: number;
  notePreview: string | null;
  preview: MediaAsset | null;
  mealPhoto: MediaAsset | null;
  foods: MealCoverFood[];
  extraPhotoCount: number;
  ratingValue: string | null;
  ratingBadgeText: string | null;
  participantCount: number | null;
  mediaCount: number | null;
  recorderName: string | null;
};

export function buildMealTimelineRowModel(args: {
  meal: MealLog;
  foodsById: Map<string, Food>;
  membersById: Map<string, Member>;
}): MealTimelineRowModel {
  const foodCovers = args.meal.food_entries.map(
    (entry) => args.foodsById.get(entry.food_id)?.images?.[0] ?? entry.food_cover ?? null,
  );
  const preview = selectMealPreviewMedia({
    mealPhotos: args.meal.photos,
    foodCovers,
  });
  const foods = args.meal.food_entries.map((entry) => ({
    id: entry.id,
    name: entry.food_name,
    cover: args.foodsById.get(entry.food_id)?.images?.[0] ?? entry.food_cover ?? null,
  }));
  const extraPhotoCount = Math.max(0, args.meal.photos.length - 1);
  const recorderId = args.meal.created_by ?? args.meal.updated_by ?? null;
  const recorderName = recorderId ? args.membersById.get(recorderId)?.display_name ?? null : null;
  const notePreview = args.meal.notes.trim() || null;
  const ratingValue = getMealRatingValue(args.meal);
  const ratingBadgeText = ratingValue ? ratingValue.split(' · ')[0] ?? ratingValue : null;
  return {
    meal: args.meal,
    title: buildMealTitle(args.meal),
    hasFoods: args.meal.food_entries.length > 0,
    foodCount: args.meal.food_entries.length,
    notePreview,
    preview,
    mealPhoto: args.meal.photos[0] ?? null,
    foods,
    extraPhotoCount,
    ratingValue,
    ratingBadgeText,
    participantCount: getMealParticipantCount(args.meal),
    mediaCount: getMealMediaCount(args.meal),
    recorderName,
  };
}

export function MealTimelineMedia(props: {
  title: string;
  mealPhoto: MediaAsset | null;
  foods: MealCoverFood[];
  extraPhotoCount: number;
  className?: string;
}) {
  return (
    <span className={['meal-log-row-media', props.className].filter(Boolean).join(' ')}>
      <MealCover
        mealPhoto={props.mealPhoto}
        foods={props.foods}
        alt={props.mealPhoto?.alt || props.title}
      />
      {props.extraPhotoCount > 0 ? <em className="meal-log-row-media-count">+{props.extraPhotoCount}</em> : null}
    </span>
  );
}

export function MealTimelineFacts(props: {
  ratingValue: string | null;
  participantCount: number | null;
  mediaCount: number | null;
  recorderName: string | null;
  showRating?: boolean;
}) {
  const facts: string[] = [];
  if (props.showRating !== false && props.ratingValue) facts.push(`★ ${props.ratingValue}`);
  if (props.participantCount) facts.push(`${props.participantCount} 人`);
  if (props.mediaCount) facts.push(`${props.mediaCount} 张照片`);
  if (props.recorderName) facts.push(props.recorderName);
  if (facts.length === 0) return null;
  return (
    <span className="meal-log-row-facts">
      {facts.map((fact) => (
        <span key={fact}>{fact}</span>
      ))}
    </span>
  );
}

type Props = {
  selectedMeal: MealLog | null;
  isDetailOpen?: boolean;
  groupedMeals: Array<{ date: string; meals: MealLog[] }>;
  totalMealCount?: number;
  todayMealCount?: number;
  weekMealCount?: number;
  hasAnyMeals?: boolean;
  isLoadingMeals?: boolean;
  mealLogsError?: boolean;
  onRetryMealLogs?: () => void;
  hasMoreMeals?: boolean;
  isLoadingMoreMeals?: boolean;
  loadMoreMealsError?: string | null;
  onLoadMoreMeals?: () => void | Promise<void>;
  onResetFilters?: () => void;
  searchQuery: string;
  mealFilter: MealLogMealFilter;
  foodsById: Map<string, Food>;
  membersById: Map<string, Member>;
  onSelectMeal: (mealId: string) => void;
  onOpenMealRecord: (meal: MealLog) => void;
  onBackHome: () => void;
  onSearchChange: (value: string) => void;
  onMealFilterChange: (value: MealLogMealFilter) => void;
  onRecordMeal?: () => void;
  notificationCenter?: ReactNode;
  resultBar?: ReactNode;
  memoryStrip?: ReactNode;
  /** Result-linked meal for inline rating; must be that meal, not selectedMeal. */
  inlineRatingMeal?: MealLog | null;
  isUpdatingMeal?: boolean;
  inlineRateError?: string | null;
  onInlineRate?: (payload: UpdateMealLogPayload) => Promise<unknown>;
};

export function MealLogMobileView(props: Props) {
  const hasFilters = Boolean(props.searchQuery.trim() || props.mealFilter !== 'all');
  const filteredMealCount = props.groupedMeals.reduce((sum, group) => sum + group.meals.length, 0);
  const totalMealCount = props.totalMealCount ?? filteredMealCount;
  const todayMealCount = props.todayMealCount ?? 0;
  const weekMealCount = props.weekMealCount ?? 0;
  const heroSubtitle = !props.hasAnyMeals
    ? '回看家里吃过什么，随时记一餐'
    : todayMealCount > 0
      ? `今日 ${todayMealCount} 餐 · 共 ${totalMealCount} 顿`
      : weekMealCount > 0
        ? `近 7 天 ${weekMealCount} 餐 · 共 ${totalMealCount} 顿`
        : `已记录 ${totalMealCount} 顿家常餐食`;

  const filterOptions = MEAL_FILTERS.map((item) => ({
    value: item.key,
    label: item.label,
    icon: (
      <span className="meal-log-icon-slot compact">
        <MealLogIcon name={getMealIconName(item.key)} />
      </span>
    ),
  }));

  return (
    <main className="mobile-log-page" aria-label="用餐记录">
      <div className="mobile-log-topbar">
        <div className="mobile-log-brand">
          <strong>Culina</strong>
          <small>家庭厨房工作台</small>
        </div>
        <div className="mobile-log-top-actions">
          {props.notificationCenter}
          <button className="mobile-log-home-button" type="button" onClick={props.onBackHome} aria-label="返回首页">
            首页
          </button>
        </div>
      </div>

      <header className="mobile-log-hero">
        <div className="mobile-log-hero-copy">
          <h1>用餐记录</h1>
          <p>{heroSubtitle}</p>
        </div>
        <button
          className="mobile-log-primary-cta"
          type="button"
          onClick={() => props.onRecordMeal?.()}
        >
          <span className="meal-log-icon-slot compact" aria-hidden="true">
            <MealLogIcon name="plus" />
          </span>
          记一餐
        </button>
      </header>

      {props.resultBar}

      <div className="mobile-log-memory-slot" data-memory-slot="true">
        {props.memoryStrip}
      </div>

      <section className="mobile-log-controls" aria-label="筛选用餐记录">
        <SearchField
          ariaLabel="搜索食物或备注"
          placeholder="搜索食物或备注"
          value={props.searchQuery}
          onChange={props.onSearchChange}
          className="mobile-log-search-field"
          leadingIcon={<MealLogIcon name="search" />}
        />

        <div className="mobile-log-filter-stack" aria-label="餐别筛选">
          <OptionChipGroup
            ariaLabel="餐别筛选"
            value={props.mealFilter}
            options={filterOptions}
            onChange={props.onMealFilterChange}
            className="mobile-log-filter-row meal-filter"
          />
        </div>

        {hasFilters && filteredMealCount > 0 ? (
          <div className="mobile-log-filter-status">
            <span>找到 {filteredMealCount} 顿记录</span>
            {props.onResetFilters ? (
              <button
                type="button"
                className="mobile-log-filter-reset"
                onClick={props.onResetFilters}
              >
                清空筛选
              </button>
            ) : null}
          </div>
        ) : null}
      </section>

      <section id="mobile-log-timeline" className="mobile-log-timeline-list" aria-label="家庭用餐时间线">
        {props.mealLogsError ? (
          <StateBlock
            status="error"
            title="暂时无法加载用餐记录"
            description="请检查网络后重试。"
            className="mobile-log-empty"
            actionLabel={props.onRetryMealLogs ? '重新加载' : undefined}
            onAction={props.onRetryMealLogs}
          />
        ) : props.isLoadingMeals && !props.hasAnyMeals ? (
          <StateBlock
            status="loading"
            title="正在加载用餐记录"
            description="稍等片刻，马上呈现家里的用餐时间线。"
            className="mobile-log-empty"
          />
        ) : props.groupedMeals.length > 0 ? (
          props.groupedMeals.map((group) => (
            <section key={group.date} className="mobile-log-day-group">
              <div className="mobile-log-day-title">
                <span className="mobile-log-day-dot" aria-hidden="true" />
                <strong>{formatDateGroupLabel(group.date)}</strong>
                <small>{group.meals.length} 顿</small>
              </div>
              <div className="mobile-log-day-card">
                {group.meals.map((meal) => {
                  const row = buildMealTimelineRowModel({
                    meal,
                    foodsById: props.foodsById,
                    membersById: props.membersById,
                  });
                  const showInlineRating = props.inlineRatingMeal?.id === meal.id && props.onInlineRate;
                  const isRowActive = Boolean(props.isDetailOpen && props.selectedMeal?.id === meal.id);
                  return (
                    <div key={meal.id} className="mobile-log-record-block">
                      <button
                        type="button"
                        className={isRowActive ? 'mobile-log-record-row active' : 'mobile-log-record-row'}
                        onClick={() => {
                          props.onSelectMeal(meal.id);
                          props.onOpenMealRecord(meal);
                        }}
                      >
                        <MealTimelineMedia
                          title={row.title}
                          mealPhoto={row.mealPhoto}
                          foods={row.foods}
                          extraPhotoCount={row.extraPhotoCount}
                          className="mobile-log-row-media"
                        />
                        <span className="mobile-log-record-main">
                          <span className="mobile-log-record-topline">
                            <span className={`mobile-log-record-meal ${getMealTone(meal.meal_type)}`}>
                              {MEAL_TYPE_LABELS[meal.meal_type]}
                            </span>
                            <time>{formatMealTime(meal)}</time>
                            {row.foodCount > 1 ? (
                              <span className="meal-log-food-count">{row.foodCount} 道</span>
                            ) : null}
                            {row.ratingBadgeText ? (
                              <span className="meal-log-rating-pill">★ {row.ratingBadgeText}</span>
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
                        <span className="meal-log-row-chevron" aria-hidden="true">
                          <MealLogIcon name="chevronRight" />
                        </span>
                      </button>
                      {showInlineRating ? (
                        <MealInlineRating
                          meal={props.inlineRatingMeal!}
                          busy={props.isUpdatingMeal}
                          error={props.inlineRateError}
                          onRate={props.onInlineRate!}
                        />
                      ) : null}
                    </div>
                  );
                })}
              </div>
            </section>
          ))
        ) : !props.hasAnyMeals && !hasFilters ? (
          <StateBlock
            status="empty"
            title="还没有用餐记录"
            description="记下今天吃的第一顿饭，方便家人随时回看。"
            className="mobile-log-empty"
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
            className="mobile-log-empty"
            actionLabel={hasFilters && props.onResetFilters ? '清空筛选' : undefined}
            onAction={hasFilters ? props.onResetFilters : undefined}
          />
        )}
        {!props.mealLogsError && props.hasAnyMeals && (props.hasMoreMeals || props.isLoadingMoreMeals || props.loadMoreMealsError) ? (
          <div className="paged-list-status">
            {props.loadMoreMealsError ? (
              <div className="paged-list-error" role="alert">
                <span>{props.loadMoreMealsError}</span>
                {props.onLoadMoreMeals ? (
                  <button
                    className="paged-list-load-more"
                    type="button"
                    disabled={props.isLoadingMoreMeals}
                    onClick={() => void props.onLoadMoreMeals?.()}
                  >
                    {props.isLoadingMoreMeals ? '正在加载更多历史餐食…' : '重试加载更多'}
                  </button>
                ) : null}
              </div>
            ) : (props.hasMoreMeals || props.isLoadingMoreMeals) && props.onLoadMoreMeals ? (
              <>
                <button
                  className="paged-list-load-more"
                  type="button"
                  disabled={props.isLoadingMoreMeals}
                  aria-busy={props.isLoadingMoreMeals ? true : undefined}
                  onClick={() => void props.onLoadMoreMeals?.()}
                >
                  {props.isLoadingMoreMeals ? '正在加载更多历史餐食…' : '加载更多历史餐食'}
                </button>
                <span className="sr-only" role="status" aria-live="polite">
                  {props.isLoadingMoreMeals ? '正在加载更多历史餐食…' : ''}
                </span>
              </>
            ) : null}
          </div>
        ) : null}
      </section>
    </main>
  );
}
