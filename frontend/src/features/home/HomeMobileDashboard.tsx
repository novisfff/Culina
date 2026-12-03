import type { ReactNode } from 'react';
import type { Food, FoodPlanItem, FoodRecommendations, MealType } from '../../api/types';
import type { AppNavigationTarget } from '../../app/appNavigationModel';
import { DashboardIcon, ShellIcon } from '../../app/shellIcons';
import { MediaWithPlaceholder } from '../../components/MediaPlaceholder';
import { Badge, StateBlock } from '../../components/ui-kit';
import { FOOD_TYPE_LABELS } from '../../lib/ui';
import { getActionGroupTargetType, type InventoryActionGroup } from '../inventory/inventoryActionModel';
import {
  type DashboardPlanDay,
  type DashboardRecommendation,
  type DashboardStat,
  type HomeHighlightsViewModel,
  type HomeInventoryAlert,
  type HomeRecommendationsState,
  type HomeRequiredAction,
  type HomeWeekPlanState,
} from './homeDashboardModel';
import { HomeCompactCalendar } from './HomeCompactCalendar';
import { HomeHighlightTimeline } from './HomeHighlightTimeline';
import { HomeRequiredActions } from './HomeRequiredActions';

function MobileQuestionHeading(props: { title: string; hint?: string }) {
  return (
    <div className="mobile-dashboard-section-head">
      <h2>{props.title}</h2>
      {props.hint && <span>{props.hint}</span>}
    </div>
  );
}

const MOBILE_STAT_COPY: Record<string, { label: string; detail: string }> = {
  '在库食材': { label: '库存', detail: '库存充足' },
  '需要处理的食材': { label: '待处理', detail: '过期或待补' },
  '待采购': { label: '待采购', detail: '建议补齐' },
  '本周已安排': { label: '本周安排', detail: '按节奏规划' },
  '本周已安排餐食': { label: '本周安排', detail: '按节奏规划' },
};

function mobileStatCopy(stat: DashboardStat) {
  return MOBILE_STAT_COPY[stat.label] ?? { label: stat.label, detail: stat.detail };
}

function HomeRecommendationCards(props: {
  items: DashboardRecommendation[];
  state: HomeRecommendationsState;
  resolveAssetUrl: (url?: string) => string | undefined;
  targetMealType?: MealType;
  isQuickAdding: boolean;
  isCreatingFoodPlanItem: boolean;
  onOpenDetail: (food: Food) => void;
  onQuickStartFood: (food: Food, fallbackMealType?: MealType) => void;
  onHomePlanAddDialogOpen: (food: Food, fallbackMealType?: MealType) => void;
  onRetryRecommendations?: () => void;
  onOpenEatDiscover: () => void;
}) {
  if (props.state.phase === 'loading') {
    return (
      <div className="home-recommendation-skeleton is-mobile" aria-label="今日推荐加载中">
        <span aria-hidden="true" />
      </div>
    );
  }

  if (props.state.phase === 'error') {
    return (
      <StateBlock
        status="error"
        title="今日推荐暂时加载失败"
        description="稍后重试；也可以直接看餐食计划或食物库。"
        actionLabel={props.onRetryRecommendations ? '重试今日推荐' : undefined}
        onAction={props.onRetryRecommendations}
      />
    );
  }

  const refreshErrorButton =
    props.state.hasRefreshError && props.onRetryRecommendations ? (
      <button
        className="home-highlight-refresh-warning"
        type="button"
        onClick={props.onRetryRecommendations}
      >
        今日推荐暂时无法更新，请重试
      </button>
    ) : null;

  if (props.items.length === 0) {
    return (
      <div className="mobile-dashboard-recommendation-list">
        <StateBlock
          status="empty"
          title="还没有今日推荐"
          description="补充食材或菜谱后，这里会出现今日建议。"
          actionLabel="去看看吃什么"
          onAction={props.onOpenEatDiscover}
        />
        {refreshErrorButton}
      </div>
    );
  }

  return (
    <div className="mobile-dashboard-recommendation-list">
      {props.items.map(({ recommendation, coverUrl }, index) => {
        const food = recommendation.food;
        const foodCoverUrl = props.resolveAssetUrl(coverUrl);
        const canStartRecipe = Boolean(food.recipe_id);
        const isPrimaryCta = index === 0;
        return (
          <article
            key={food.id}
            className="mobile-dashboard-food-card"
            data-testid="home-recommendation-card"
          >
            <div className="mobile-dashboard-food-cover">
              <MediaWithPlaceholder src={foodCoverUrl} alt="" loading="eager" />
            </div>
            <div className="mobile-dashboard-food-body">
              <h3>
                <button
                  type="button"
                  className="mobile-dashboard-food-card-link"
                  aria-label={`查看食物详情：${food.name}`}
                  onClick={() => props.onOpenDetail(food)}
                >
                  {food.name}
                </button>
              </h3>
              <div className="mobile-dashboard-badge-row">
                <Badge>{FOOD_TYPE_LABELS[food.type]}</Badge>
                <Badge>{food.routine_note || `适合 ${food.suitable_meal_types.length || 1} 个餐别`}</Badge>
              </div>
              <p>{recommendation.reasons[0] ?? food.notes ?? '适合今天安排'}</p>
              <div className="mobile-dashboard-food-actions">
                <button
                  className={isPrimaryCta ? 'mobile-dashboard-primary compact' : 'mobile-dashboard-soft-action compact'}
                  type="button"
                  onClick={() => props.onQuickStartFood(food, props.targetMealType)}
                  disabled={props.isQuickAdding || props.isCreatingFoodPlanItem}
                >
                  {canStartRecipe ? '开始做' : '记录吃了'}
                </button>
                <button
                  className="mobile-dashboard-plan-icon-button"
                  type="button"
                  onClick={() => props.onHomePlanAddDialogOpen(food, props.targetMealType ?? 'dinner')}
                  disabled={props.isCreatingFoodPlanItem}
                  aria-label={`加入餐食计划：${food.name}`}
                >
                  <DashboardIcon name="calendar" />
                </button>
              </div>
            </div>
          </article>
        );
      })}
      {refreshErrorButton}
    </div>
  );
}

export type HomeMobileDashboardProps = {
  sidebarFamilyName: string;
  sidebarMotto: string;
  sidebarLocation: string;
  sidebarMemberLabel: string;
  sidebarActivityLabel: string;
  inventoryAlerts: HomeInventoryAlert[];
  inventoryFeedback?: ReactNode;
  notificationCenter?: ReactNode;
  dashboardStats: DashboardStat[];
  mobileRecommendations: DashboardRecommendation[];
  recommendationCount: number;
  foodRecommendations?: FoodRecommendations | null;
  recommendationsState?: HomeRecommendationsState;
  weekPlanState?: HomeWeekPlanState;
  requiredActions: HomeRequiredAction[];
  hasMoreHomeActions: boolean;
  compactPlanDays: DashboardPlanDay[];
  selectedDashboardPlanDay?: DashboardPlanDay;
  selectedPlanSummary: string;
  homeHighlights: HomeHighlightsViewModel;
  isQuickAdding: boolean;
  isCreatingFoodPlanItem: boolean;
  resolveAssetUrl: (url?: string) => string | undefined;
  resolvePlanItemCoverUrl?: (item: FoodPlanItem) => string | undefined;
  onNavigate: (target: AppNavigationTarget) => void;
  onOpenGlobalSearch: () => void;
  onNextMobileRecommendation: () => void;
  onSelectedPlanDateChange: (date: string) => void;
  onFoodPlanPreviousWeek: () => void;
  onFoodPlanCurrentWeek: () => void;
  onFoodPlanNextWeek: () => void;
  onQuickStartFood: (food: Food, fallbackMealType?: MealType) => void;
  onHomePlanAddDialogOpen: (food: Food, fallbackMealType?: MealType) => void;
  onHomePlanAddEmptyDialogOpen: (planDate: string, mealType: MealType) => void;
  onHomePlanDetailOpen: (item: FoodPlanItem) => void;
  onOpenMealPlans: (planDate: string, mealType: MealType, items: FoodPlanItem[]) => void;
  onOpenActionGroup: (group: InventoryActionGroup) => void;
  onOpenIngredientsCatalog?: () => void;
  onOpenIngredientShopping: (ingredientId: string) => void;
  onOpenFoodShopping?: (foodId: string) => void;
  onOpenIngredientCreate: () => void;
  onOpenIngredientPriority: () => void;
  onOpenShoppingIntake: () => void;
  onOpenFamilyActivity: () => void;
  onOpenFullWeek: (planDate: string) => void;
  onRetryHighlights: () => void;
  onRetryRecommendations?: () => void;
  onRetryFoodPlan?: () => void;
  onOpenDetail: (food: Food) => void;
  onOpenReconciliation?: (args?: {
    scope?: 'suggested' | 'refrigerated' | 'frozen' | 'room_temperature' | 'all';
  }) => void;
};

export function HomeMobileDashboard(props: HomeMobileDashboardProps) {
  const selectedPlanDate = props.selectedDashboardPlanDay?.date ?? props.compactPlanDays[0]?.date ?? '';
  const recommendationsState: HomeRecommendationsState = props.recommendationsState ?? {
    phase: props.mobileRecommendations.length > 0 ? 'ready' : 'empty',
    hasRefreshError: false,
    isRefreshing: false,
  };
  const prioritizeRequiredActions =
    Boolean(props.inventoryFeedback) || props.requiredActions.length > 0;

  function handleOpenInventoryAction(group: InventoryActionGroup) {
    if (group.kind === 'low_stock') {
      if (getActionGroupTargetType(group) === 'food' && group.foodId) {
        props.onOpenFoodShopping?.(group.foodId);
        return;
      }
      props.onOpenIngredientShopping(group.ingredientId);
      return;
    }
    props.onOpenActionGroup(group);
  }

  function handleStatClick(stat: DashboardStat) {
    if (stat.label === '在库食材') {
      if (props.onOpenIngredientsCatalog) {
        props.onOpenIngredientsCatalog();
      } else {
        props.onNavigate({ workspace: 'ingredients' });
      }
      return;
    }
    if (stat.label === '需要处理的食材') {
      props.onOpenIngredientPriority();
      return;
    }
    if (stat.label === '待采购') {
      if (Number(stat.value) > 0) {
        props.onOpenShoppingIntake();
      } else {
        props.onNavigate({ workspace: 'ingredients' });
      }
      return;
    }
    props.onOpenFullWeek(selectedPlanDate);
  }

  const requiredActionsNode = (
    <div className="mobile-home-question" data-testid="mobile-home-question" data-question="2">
      <HomeRequiredActions
        actions={props.requiredActions}
        hasMore={props.hasMoreHomeActions}
        inventoryFeedback={props.inventoryFeedback}
        onOpenInventory={handleOpenInventoryAction}
        onOpenShoppingIntake={props.onOpenShoppingIntake}
        onOpenReconciliation={() => props.onOpenReconciliation?.({ scope: 'suggested' })}
        onViewAll={props.onOpenIngredientPriority}
      />
    </div>
  );

  const calendarNode = (
    <HomeCompactCalendar
      days={props.compactPlanDays}
      selectedDate={selectedPlanDate}
      selectedSummary={props.selectedPlanSummary}
      weekPlanState={props.weekPlanState}
      onSelectDate={props.onSelectedPlanDateChange}
      onPreviousWeek={props.onFoodPlanPreviousWeek}
      onCurrentWeek={props.onFoodPlanCurrentWeek}
      onNextWeek={props.onFoodPlanNextWeek}
      onOpenFullWeek={props.onOpenFullWeek}
      onAddMeal={props.onHomePlanAddEmptyDialogOpen}
      onOpenPlanDetail={props.onHomePlanDetailOpen}
      onOpenMealPlans={props.onOpenMealPlans}
      onRetry={props.onRetryFoodPlan}
      resolvePlanItemCoverUrl={props.resolvePlanItemCoverUrl}
      mobile
    />
  );

  return (
    <main className="mobile-dashboard-page" aria-label="首页">
      <section className="mobile-dashboard-hero">
        <div className="mobile-dashboard-kitchen" aria-hidden="true">
          <img
            src="/assets/kitchen_transparent.webp"
            alt=""
          />
        </div>
        <div className="mobile-dashboard-topbar">
          <div className="mobile-dashboard-brand">
            <span className="mobile-dashboard-logo">
              <ShellIcon name="logo" />
            </span>
            <span>
              <strong>Culina</strong>
              <small>家庭厨房工作台</small>
            </span>
          </div>
          <div className="mobile-dashboard-icon-actions">
            <button type="button" onClick={props.onOpenGlobalSearch} aria-label="全局搜索">
              <DashboardIcon name="search" />
            </button>
            {props.notificationCenter ?? (
              <button type="button" onClick={() => props.onNavigate({ workspace: 'ingredients' })} aria-label="查看提醒">
                <DashboardIcon name="bell" />
                {props.inventoryAlerts.length > 0 && <i aria-hidden="true" />}
              </button>
            )}
          </div>
        </div>

        <div className="mobile-dashboard-family">
          <div className="mobile-dashboard-family-copy">
            <h1>{props.sidebarFamilyName}</h1>
            <p>{props.sidebarMotto || '把每一餐都安排得更从容。'}</p>
            <div className="mobile-dashboard-meta-row" aria-label="家庭信息">
              <span>
                <DashboardIcon name="map-pin" />
                {props.sidebarLocation}
              </span>
              <span>
                <DashboardIcon name="family" />
                {props.sidebarMemberLabel}
              </span>
              <span>
                <DashboardIcon name="check" />
                {props.sidebarActivityLabel}
              </span>
            </div>
          </div>
        </div>

        <div className="mobile-dashboard-actions">
          <button className="mobile-dashboard-secondary" type="button" onClick={props.onOpenIngredientCreate}>
            <DashboardIcon name="plus" />
            新增食材
          </button>
          <button className="mobile-dashboard-secondary" type="button" onClick={() => props.onNavigate({ workspace: 'eat', view: 'history' })}>
            <DashboardIcon name="receipt" />
            查看记录
          </button>
        </div>
      </section>

      <section className="mobile-dashboard-stat-strip" aria-label="厨房状态">
        {props.dashboardStats.map((item) => {
          const copy = mobileStatCopy(item);
          const statDetail = item.value === '—' || item.detail === '上次读取的数据' ? item.detail : copy.detail;
          return (
            <button
              key={item.label}
              type="button"
              className="mobile-dashboard-stat-card"
              data-testid="mobile-home-stat"
              aria-label={`${copy.label}，${item.value}${item.unit}，${statDetail}`}
              onClick={() => handleStatClick(item)}
            >
              <span className={`mobile-dashboard-stat-icon tone-${item.tone}`} aria-hidden="true">
                <DashboardIcon name={item.icon} />
              </span>
              <span className="mobile-dashboard-stat-copy">
                <span className="mobile-dashboard-stat-label">{copy.label}</span>
                <strong>
                  {item.value}
                  {item.unit ? <small>{item.unit}</small> : null}
                </strong>
                <p>{statDetail}</p>
              </span>
            </button>
          );
        })}
      </section>

      <section
        className="mobile-dashboard-panel mobile-home-question"
        data-testid="mobile-home-question"
        data-home-section="recommendations"
        data-question="1"
      >
        <div className="mobile-home-question-head">
          <MobileQuestionHeading title="今天吃什么" hint="为你推荐" />
          <button
            type="button"
            onClick={props.onNextMobileRecommendation}
            disabled={props.recommendationCount <= 1 || recommendationsState.phase === 'loading'}
          >
            <DashboardIcon name="refresh" />
            换一个
          </button>
        </div>
        <HomeRecommendationCards
          items={props.mobileRecommendations}
          state={recommendationsState}
          resolveAssetUrl={props.resolveAssetUrl}
          targetMealType={props.foodRecommendations?.target_meal_type}
          isQuickAdding={props.isQuickAdding}
          isCreatingFoodPlanItem={props.isCreatingFoodPlanItem}
          onOpenDetail={props.onOpenDetail}
          onQuickStartFood={props.onQuickStartFood}
          onHomePlanAddDialogOpen={props.onHomePlanAddDialogOpen}
          onRetryRecommendations={props.onRetryRecommendations}
          onOpenEatDiscover={() => props.onNavigate({ workspace: 'eat', view: 'discover' })}
        />
      </section>

      {prioritizeRequiredActions ? (
        <>
          {requiredActionsNode}
          {calendarNode}
        </>
      ) : (
        <>
          {calendarNode}
          {requiredActionsNode}
        </>
      )}

      <div className="mobile-home-question" data-testid="mobile-home-question" data-question="3">
        <HomeHighlightTimeline
          viewModel={props.homeHighlights}
          limit={3}
          onRetry={props.onRetryHighlights}
          onViewAll={props.onOpenFamilyActivity}
        />
      </div>
    </main>
  );
}
