import type { CompositionEventHandler, ReactNode } from 'react';
import type { Food, FoodPlanItem, MealType, MediaAsset, Recipe } from '../../api/types/food';
import type { MealLog } from '../../api/types/meal';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import { parseDateKey, parseDateKeyParts, todayKey } from '../../lib/date';
import { focusMobileInput } from '../../lib/mobileFocus';
import { FOOD_TYPE_LABELS, MEAL_TYPE_LABELS, getFoodCoverAsset } from '../../lib/ui';
import { usePagedList } from '../../hooks/usePagedList';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { OptionChipGroup, SearchField, StateBlock, StatusBadge, type StatusBadgeTone } from '../ui-kit';
import { resolveMobileSceneCoverSource } from './FoodMobileSceneModel';
import { describeExpiry, type FoodCookingSummary } from './FoodWorkspaceHelpers';
import { FoodUiIcon } from './FoodWorkspacePrimitives';

const COMPACT_WEEKDAY_CHARS = ['日', '一', '二', '三', '四', '五', '六'];

function getCookingAvailabilityTone(label: string): StatusBadgeTone {
  if (label.includes('不足') || label.includes('缺')) return 'warning';
  if (label.includes('齐') || label.includes('直接') || label.includes('可做')) return 'success';
  return 'neutral';
}

function focusMobileFoodSearch() {
  focusMobileInput('mobile-food-search', { containerSelector: '.mobile-food-library-filters' });
}

type MobileSceneCard = {
  key: string;
  title: string;
  count: number;
  imageFood?: Food;
  imageUrl?: string;
  imageAsset?: MediaAsset | null;
  onClick: () => void;
};

type MobileFilterTab = {
  label: string;
  active: boolean;
  onClick: () => void;
};

type MobileWeekPlanDay = {
  date: string;
  label: string;
  items: FoodPlanItem[];
};

function countMealUsage(food: Food, mealLogs: MealLog[]) {
  return mealLogs.filter((log) => log.food_entries.some((entry) => entry.food_id === food.id)).length;
}

export function FoodMobileView(props: {
  recipes: Recipe[];
  mealLogs: MealLog[];
  managementIssueCount: number;
  mobileScenePages: MobileSceneCard[][];
  mobileLibraryFoods: Food[];
  mobileLibraryResetKey: string;
  hasFoodFilters: boolean;
  search: string;
  isSearchFetching?: boolean;
  searchError?: string | null;
  onRetrySearch?: () => void;
  emptyTitle: string;
  isQuickAdding?: boolean;
  isUpdatingFavorite?: boolean;
  notificationCenter?: ReactNode;
  weekPage?: ReactNode;
  foodPlanWeekRange?: { start: string; end: string };
  foodPlanDays?: MobileWeekPlanDay[];
  todayDate?: string;
  canCreatePlan?: boolean;
  onOpenWeekPlan?: (date: string) => void;
  onCreatePlan?: (defaults?: Partial<{ planDate: string; mealType: MealType }>) => void;
  resolveFoodAssetUrl: (url: string) => string;
  getFoodCardPrimaryActionLabel: (food: Food) => string;
  getDefaultMealType: (food: Food) => MealType;
  getFoodSceneTags: (food: Food) => string[];
  getFoodCookingSummary: (food: Food) => FoodCookingSummary | null;
  onSearchChange: (value: string) => void;
  onSearchCompositionStart?: CompositionEventHandler<HTMLInputElement>;
  onSearchCompositionEnd?: CompositionEventHandler<HTMLInputElement>;
  onOpenGovernanceIssue: () => void;
  onOpenSceneManager: () => void;
  onOpenDetail: (food: Food) => void;
  onOpenPlanDialog: (food: Food) => void;
  onHandleFoodCardPrimaryAction: (food: Food, mealType: MealType) => void;
  onToggleFavorite: (food: Food) => void;
  onOpenShopping: (food: Food) => void;
  onOpenCreate: () => void;
  onOpenLogs?: () => void;
  onClearFoodFilters: () => void;
  filterTabs: MobileFilterTab[];
}) {
  const pager = usePagedList({
    itemCount: props.mobileLibraryFoods.length,
    resetKey: props.mobileLibraryResetKey,
    initialCount: 8,
    pageSize: 6,
  });
  const visibleFoods = props.mobileLibraryFoods.slice(0, pager.visibleCount);
  const currentDate = props.todayDate ?? todayKey();
  const weekDays = props.foodPlanDays ?? [];
  const totalPlanCount = weekDays.reduce((total, day) => total + day.items.length, 0);
  const todayPlanDay = weekDays.find((day) => day.date === currentDate);
  const featuredPlanDay = (todayPlanDay && todayPlanDay.items.length > 0)
    ? todayPlanDay
    : weekDays.find((day) => day.items.length > 0) ?? todayPlanDay ?? weekDays[0];
  const weekPlanPreview = featuredPlanDay && featuredPlanDay.items.length > 0
    ? `${featuredPlanDay.date === currentDate ? '今天' : featuredPlanDay.date.slice(5).replace('-', '/')}：${featuredPlanDay.items.slice(0, 3).map((item) => item.food_name).join('、')}${featuredPlanDay.items.length > 3 ? ` 等 ${featuredPlanDay.items.length} 项` : ''}`
    : '本周还没有餐食安排，先挑一道放进计划吧。';

  if (props.weekPage) {
    return <>{props.weekPage}</>;
  }

  return (
    <section className="mobile-food-page" aria-label="食物库">
      <div className="mobile-food-topbar">
        <div className="mobile-food-brand">
          <span className="mobile-food-logo">
            <FoodUiIcon name="logo" />
          </span>
          <span>
            <strong>Culina</strong>
            <small>家庭厨房工作台</small>
          </span>
        </div>
        <div className="mobile-food-top-actions">
          <button type="button" aria-label="聚焦搜索" onClick={focusMobileFoodSearch}>
            <FoodUiIcon name="search" />
          </button>
          {props.notificationCenter ?? (
            <button type="button" aria-label="查看食物提醒" onClick={props.onOpenGovernanceIssue}>
              <FoodUiIcon name="bell" />
              {props.managementIssueCount > 0 && <i aria-hidden="true" />}
            </button>
          )}
        </div>
      </div>

      <section className="mobile-food-command-panel" aria-label="吃什么快捷操作">
        <div className="mobile-food-command-copy">
          <h1>吃什么</h1>
          <p>选一份，安排这一餐。</p>
        </div>
        <div className="mobile-food-command-actions">
          <button className="mobile-food-command-primary" type="button" onClick={props.onOpenCreate}>
            <FoodUiIcon name="plus" />
            新增食物
          </button>
          <button className="mobile-food-command-secondary" type="button" onClick={() => props.onOpenLogs?.()}>
            <FoodUiIcon name="receipt" />
            用餐记录
          </button>
        </div>
      </section>

      {props.foodPlanWeekRange && props.onOpenWeekPlan ? (
        <section className="mobile-food-panel mobile-food-week-summary" aria-label="本周餐食计划">
          <div className="mobile-food-week-summary-head">
            <div className="mobile-food-week-summary-copy">
              <div className="mobile-food-week-summary-title">
                <span className="mobile-food-week-icon" aria-hidden="true">
                  <FoodUiIcon name="calendar" />
                </span>
                <h2>本周餐食计划</h2>
                <StatusBadge tone={totalPlanCount > 0 ? 'plan' : 'neutral'} size="compact">
                  {totalPlanCount > 0 ? `${totalPlanCount} 项` : '待安排'}
                </StatusBadge>
              </div>
              <small>
                {props.foodPlanWeekRange.start.slice(5).replace('-', '/')} - {props.foodPlanWeekRange.end.slice(5).replace('-', '/')}
              </small>
            </div>
          </div>
          <p className="mobile-food-week-summary-preview">{weekPlanPreview}</p>
          {weekDays.length === 7 ? (
            <div className="mobile-food-week-mini-strip" aria-hidden="true">
              {weekDays.map((day) => {
                const { day: dayNumber } = parseDateKeyParts(day.date);
                const weekdayChar = COMPACT_WEEKDAY_CHARS[parseDateKey(day.date).getDay()];
                const isToday = day.date === currentDate;
                const hasItems = day.items.length > 0;
                return (
                  <span
                    key={day.date}
                    className={`mobile-food-week-mini-day${isToday ? ' is-today' : ''}${hasItems ? ' has-items' : ''}`}
                  >
                    <small>{weekdayChar}</small>
                    <strong>{dayNumber}</strong>
                    <i />
                  </span>
                );
              })}
            </div>
          ) : null}
          <div className="mobile-food-week-summary-actions">
            <button
              type="button"
              className="mobile-food-week-open"
              onClick={() => props.onOpenWeekPlan?.(featuredPlanDay?.date ?? currentDate)}
            >
              查看整周计划
              <FoodUiIcon name="arrowRight" />
            </button>
            {props.onCreatePlan ? (
              <button
                type="button"
                className="mobile-food-week-create"
                disabled={props.canCreatePlan === false}
                onClick={() => props.onCreatePlan?.({ planDate: currentDate })}
              >
                <FoodUiIcon name="plus" />
                安排一餐
              </button>
            ) : null}
          </div>
        </section>
      ) : null}

      <section className="mobile-food-panel">
        <div className="mobile-food-section-head">
          <h2>按场景探索</h2>
          <button type="button" onClick={props.onOpenSceneManager}>
            查看更多
            <FoodUiIcon name="arrowRight" />
          </button>
        </div>
        <div className="mobile-food-scene-scroller" aria-label="按场景探索">
          {props.mobileScenePages.map((page, pageIndex) => (
            <div className="mobile-food-scene-grid" key={`scene-page-${pageIndex}`}>
              {page.map((item) => {
                const cover = resolveMobileSceneCoverSource(item, props.recipes, props.resolveFoodAssetUrl);
                return (
                  <button
                    key={item.key}
                    className={cover.source === 'fallback' ? 'is-fallback' : undefined}
                    type="button"
                    onClick={item.onClick}
                  >
                    <MediaWithPlaceholder
                      className="mobile-food-scene-media"
                      src={cover.url}
                      srcSet={buildMediaSrcSet(cover.asset)}
                      sizes={buildMediaSizes('card')}
                      alt=""
                      emptyLabel="还没有场景图"
                      loadingLabel="加载场景图"
                      errorLabel="场景图加载失败"
                    />
                    <span>
                      <strong>{item.title}</strong>
                      <small>{item.count} 种食物</small>
                    </span>
                    <b aria-hidden="true">
                      <FoodUiIcon name="arrowRight" />
                    </b>
                  </button>
                );
              })}
            </div>
          ))}
        </div>
      </section>

      <section className="mobile-food-panel mobile-food-library">
        <div className="mobile-food-section-head">
          <h2>
            食物库
            {props.mobileLibraryFoods.length > 0 && (
              <span>{visibleFoods.length}/{props.mobileLibraryFoods.length}</span>
            )}
          </h2>
          <button type="button" onClick={props.hasFoodFilters ? props.onClearFoodFilters : props.onOpenCreate}>
            {props.hasFoodFilters ? '查看全部' : '新增食物'}
            <FoodUiIcon name="arrowRight" />
          </button>
        </div>
        <div className="mobile-food-library-filters">
          <SearchField
            className="mobile-food-search"
            inputId="mobile-food-search"
            ariaLabel="搜索食物"
            placeholder="搜索食物、来源、口味或备注…"
            value={props.search}
            loading={Boolean(props.search.trim()) && Boolean(props.isSearchFetching)}
            leadingIcon={<FoodUiIcon name="search" />}
            onChange={props.onSearchChange}
            onClear={() => props.onSearchChange('')}
            onCompositionStart={props.onSearchCompositionStart}
            onCompositionEnd={props.onSearchCompositionEnd}
          />
          <OptionChipGroup
            ariaLabel="食物分类"
            value={props.filterTabs.find((item) => item.active)?.label ?? ''}
            options={props.filterTabs.map((item) => ({ value: item.label, label: item.label }))}
            size="large"
            className="mobile-food-chip-group"
            onChange={(nextValue) => props.filterTabs.find((item) => item.label === nextValue)?.onClick()}
          />
        </div>
        {props.searchError ? (
          <StateBlock
            status="error"
            title="搜索食物失败"
            description={props.searchError}
            actionLabel={props.onRetrySearch ? '重试搜索' : undefined}
            onAction={props.onRetrySearch}
            className="mobile-food-search-error"
          />
        ) : null}
        {props.mobileLibraryFoods.length > 0 ? (
          <div className="mobile-food-library-list" aria-label="食物库列表">
            {visibleFoods.map((food) => {
              const coverAsset = getFoodCoverAsset(food, props.recipes);
              const cover = resolveMediaUrl(coverAsset, 'card');
              const usageCount = countMealUsage(food, props.mealLogs);
              const tagLabels = props.getFoodSceneTags(food);
              const cookingSummary = props.getFoodCookingSummary(food);
              const expiryLabel = describeExpiry(food);
              const expiryTone = expiryLabel
                ? (expiryLabel.includes('已过期') || expiryLabel === '今天到期' ? 'danger' as const : 'warning' as const)
                : null;
              const badgeItems: Array<{ label: string; tone: StatusBadgeTone }> = (cookingSummary
                ? [
                    {
                      label: cookingSummary.availabilityLabel,
                      tone: getCookingAvailabilityTone(cookingSummary.availabilityLabel),
                    },
                    {
                      label: `${cookingSummary.linkedRecipeCard?.recipe.ingredient_items.length ?? 0} 种食材`,
                      tone: 'neutral' as const,
                    },
                  ]
                : (tagLabels.length > 0 ? tagLabels : food.suitable_meal_types.map((meal) => MEAL_TYPE_LABELS[meal]))
                    .map((label) => ({ label, tone: 'neutral' as const }))
              ).slice(0, expiryLabel ? 2 : 3);
              const shoppingEligible = ['readyMade', 'instant', 'packaged'].includes(food.type)
                || (food.type === 'selfMade' && Boolean(food.recipe_id));
              return (
                <article key={food.id} className="mobile-food-library-card">
                  <div className="mobile-food-library-top">
                    <div className="mobile-food-library-media">
                      <div className={`mobile-food-library-cover${cover ? '' : ' is-empty'}`}>
                        <MediaWithPlaceholder
                          src={cover}
                          srcSet={buildMediaSrcSet(coverAsset)}
                          sizes={buildMediaSizes('card')}
                          alt={food.name}
                          showLabel={false}
                        />
                      </div>
                    </div>
                    <div className="mobile-food-library-body">
                      <div className="mobile-food-library-title-row">
                        <h3>
                          <button
                            type="button"
                            className="mobile-food-card-trigger"
                            onClick={() => props.onOpenDetail(food)}
                          >
                            {food.name}
                          </button>
                        </h3>
                        <button
                          className={food.favorite ? 'food-favorite-chip mobile-food-favorite active' : 'food-favorite-chip mobile-food-favorite'}
                          type="button"
                          aria-label={`${food.favorite ? '取消收藏' : '收藏'}：${food.name}`}
                          disabled={props.isUpdatingFavorite}
                          onClick={() => props.onToggleFavorite(food)}
                        >
                          <FoodUiIcon name={food.favorite ? 'heartFilled' : 'heart'} />
                        </button>
                      </div>
                      <p>
                        {cookingSummary
                          ? ['家常菜谱', usageCount > 0 ? `做过 ${usageCount} 次` : cookingSummary.availabilityDetail].join(' · ')
                          : [FOOD_TYPE_LABELS[food.type === 'packaged' ? 'readyMade' : food.type], usageCount > 0 ? `吃过 ${usageCount} 次` : '还没有用餐记录'].join(' · ')}
                      </p>
                      {(expiryLabel || badgeItems.length > 0) ? (
                        <div className="mobile-food-badge-row">
                          {expiryLabel && expiryTone ? (
                            <StatusBadge tone={expiryTone} size="compact">{expiryLabel}</StatusBadge>
                          ) : null}
                          {badgeItems.map((badge) => (
                            <StatusBadge key={badge.label} tone={badge.tone} size="compact">{badge.label}</StatusBadge>
                          ))}
                        </div>
                      ) : null}
                    </div>
                  </div>
                  <div className={`mobile-food-card-actions${shoppingEligible ? ' has-shopping-action' : ''}`}>
                    <button
                      className="mobile-food-primary"
                      type="button"
                      disabled={props.isQuickAdding}
                      onClick={() => props.onHandleFoodCardPrimaryAction(food, props.getDefaultMealType(food))}
                    >
                      <FoodUiIcon name={food.type === 'selfMade' && food.recipe_id ? 'cloche' : 'bowl'} />
                      <span>{props.getFoodCardPrimaryActionLabel(food)}</span>
                    </button>
                    <button
                      className="mobile-food-plan-action"
                      type="button"
                      aria-label={`加入餐食计划：${food.name}`}
                      title="加入餐食计划"
                      onClick={() => props.onOpenPlanDialog(food)}
                    >
                      <FoodUiIcon name="calendar" />
                    </button>
                    {shoppingEligible ? (
                      <button
                        className="mobile-food-shopping-action"
                        type="button"
                        aria-label={`加入采购清单：${food.name}`}
                        title="加入采购清单"
                        onClick={() => props.onOpenShopping(food)}
                      >
                        <FoodUiIcon name="clipboard" />
                      </button>
                    ) : null}
                  </div>
                </article>
              );
            })}
            <div className="paged-list-status" ref={pager.sentinelRef}>
              {pager.isLoadingMore ? (
                <span role="status">正在加载更多食物…</span>
              ) : pager.hasMore ? (
                <button className="paged-list-load-more" type="button" onClick={pager.loadMore}>
                  加载更多食物
                </button>
              ) : (
                <span>已加载全部食物</span>
              )}
            </div>
          </div>
        ) : (
          <StateBlock
            status="empty"
            title={props.hasFoodFilters ? props.emptyTitle : '还没有食物'}
            description={props.hasFoodFilters ? '没有符合条件的食物，试试清空筛选后再看。' : '先添加常吃的家常菜、外卖或成品，方便安排每天三餐。'}
            actionLabel={props.hasFoodFilters ? '清空筛选' : '新增食物'}
            onAction={props.hasFoodFilters ? props.onClearFoodFilters : props.onOpenCreate}
            className="mobile-food-empty"
          />
        )}
      </section>
    </section>
  );
}
