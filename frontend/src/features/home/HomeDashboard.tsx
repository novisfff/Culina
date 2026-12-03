import { useEffect, useState, type ReactNode } from 'react';
import type {
  Food,
  FoodPlanItem,
  FoodRecommendations,
  Ingredient,
  IngredientInventoryState,
  InventoryItem,
  MealLog,
  MealLogCandidate,
  MealType,
  Recipe,
  RecordMealPayload,
  RecordMealResponse,
} from '../../api/types';
import type { AppNavigationTarget } from '../../app/appNavigationModel';
import type { HomeRecommendedCookArgs } from '../../app/useAppHomeHandlers';
import { DashboardIcon } from '../../app/shellIcons';
import { MediaWithPlaceholder } from '../../components/MediaPlaceholder';
import { isFoodPlanRecorded } from '../../lib/foodPlan';
import {
  Badge,
  PageHeader,
  StateBlock,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../../components/ui-kit';
import { FoodQuickMealDialog } from '../../components/foods/FoodQuickMealDialog';
import { MEAL_OPTIONS } from '../../components/foods/FoodWorkspaceOptions';
import { FoodDetailDrawer } from '../../components/foods/FoodDetailDrawer';
import {
  normalizeFoodType,
  isReadyLikeFood,
  isOutsideFood,
  getFoodSceneTags,
  describeExpiry,
  getFoodStatus,
  getFoodFactRows,
  getFoodInventoryConfirmation,
  getFoodMealHistory,
  getFoodAudienceText,
  getMealUsage,
  getDefaultMealType,
  getPrimaryFoodActionLabel,
  getRepurchaseLabel,
  getSecondaryFoodActionLabel,
  buildFoodRelationViewModel,
} from '../../components/foods/FoodWorkspaceHelpers';
import { FOOD_TYPE_LABELS, formatDate, getFoodCover, getFoodCoverAsset, MEAL_TYPE_LABELS } from '../../lib/ui';
import { getActionGroupTargetType, type InventoryActionGroup } from '../inventory/inventoryActionModel';
import { canSubmitWithCandidateResolution } from '../meals/MealComposerModel';
import { MealQuickRecordView } from '../meals/MealQuickRecordView';
import { MealRecordResultBar } from '../meals/MealRecordResultBar';
import type { MealRecordResult } from '../meals/useMealRecordResultState';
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
import { HomeMobileDashboard } from './HomeMobileDashboard';
import { HomeRequiredActions } from './HomeRequiredActions';
import { useHomeQuickRecordState } from './useHomeQuickRecordState';

export type HomeDashboardProps = {
  /** Single-tree switch from shell viewport listener; defaults to desktop in unit tests. */
  isPhoneViewport?: boolean;
  sidebarFamilyName: string;
  sidebarMotto: string;
  sidebarLocation: string;
  sidebarMemberLabel: string;
  sidebarActivityLabel: string;
  inventoryAlerts: HomeInventoryAlert[];
  inventoryFeedback?: ReactNode;
  notificationCenter?: ReactNode;
  dashboardStats: DashboardStat[];
  desktopRecommendations: DashboardRecommendation[];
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
  foods: Food[];
  recipes: Recipe[];
  ingredients: Ingredient[];
  mealLogs: MealLog[];
  inventoryItems: InventoryItem[];
  inventoryStates?: IngredientInventoryState[];
  isQuickAdding: boolean;
  isCreatingFoodPlanItem: boolean;
  resolveAssetUrl: (url?: string) => string | undefined;
  /** Asia/Shanghai business date for meal defaults (injected from App). */
  businessDateKey: string;
  /** Ordinary Home recommendation/direct Food record owner. */
  recordMeal: (payload: RecordMealPayload) => Promise<RecordMealResponse>;
  /** Injectable candidate loader (defaults unused; App/tests pass this). */
  loadMealCandidates?: (date: string, mealType: MealType) => Promise<MealLogCandidate[]>;
  /** Publish ordinary record result into App-level shared state. */
  onRecordSuccess?: (response: RecordMealResponse) => void;
  /** Shared ordinary-record result bar contract from App. */
  recordResult?: MealRecordResult | null;
  isRevertingRecord?: boolean;
  isRatingRecord?: boolean;
  recordRevertError?: string | null;
  recordRateError?: string | null;
  onRevertRecord?: () => void | Promise<void>;
  onViewRecord?: () => void;
  onRateRecord?: (rating: number | null | undefined) => void | boolean | Promise<void | boolean>;
  onDismissRecord?: () => void;
  onNavigate: (target: AppNavigationTarget) => void;
  onOpenGlobalSearch: () => void;
  onNextDesktopRecommendations: () => void;
  onNextMobileRecommendation: () => void;
  /** Direct cook from recommendation/detail — never creates a plan item. */
  onStartRecommendedRecipe: (input: HomeRecommendedCookArgs) => void;
  onSelectedPlanDateChange: (date: string) => void;
  onHomePlanAddDialogOpen: (food: Food, fallbackMealType?: MealType) => void;
  onHomePlanAddEmptyDialogOpen: (planDate: string, mealType: MealType) => void;
  onHomePlanDetailOpen: (item: FoodPlanItem) => void;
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
  /** Optional: open inventory reconciliation, typically with scope=suggested for long-unconfirmed. */
  onOpenReconciliation?: (args?: { scope?: 'suggested' | 'refrigerated' | 'frozen' | 'room_temperature' | 'all' }) => void;
  onFoodPlanPreviousWeek: () => void;
  onFoodPlanCurrentWeek: () => void;
  onFoodPlanNextWeek: () => void;
  onOverlayDataNeedsChange?: (needs: { needsRecipes: boolean; needsMealLogs: boolean }) => void;
};

export function HomeDashboard(props: HomeDashboardProps) {
  const {
    isPhoneViewport = false,
    sidebarFamilyName,
    sidebarMotto,
    sidebarLocation,
    sidebarMemberLabel,
    sidebarActivityLabel,
    inventoryAlerts,
    dashboardStats,
    desktopRecommendations,
    mobileRecommendations,
    recommendationCount,
    foodRecommendations,
    requiredActions,
    hasMoreHomeActions,
    compactPlanDays,
    selectedDashboardPlanDay,
    selectedPlanSummary,
    foods,
    recipes,
    ingredients,
    mealLogs,
    inventoryItems,
    inventoryStates = [],
    homeHighlights,
    isQuickAdding,
    isCreatingFoodPlanItem,
    resolveAssetUrl,
    businessDateKey,
    recordMeal,
    loadMealCandidates,
    onRecordSuccess,
    recordResult = null,
    isRevertingRecord = false,
    isRatingRecord = false,
    recordRevertError = null,
    recordRateError = null,
    onRevertRecord,
    onViewRecord,
    onRateRecord,
    onDismissRecord,
    onNavigate,
    onOpenGlobalSearch,
    onNextDesktopRecommendations,
    onNextMobileRecommendation,
    onStartRecommendedRecipe,
    onSelectedPlanDateChange,
    onHomePlanAddDialogOpen: openHomePlanAddDialog,
    onHomePlanAddEmptyDialogOpen: openHomePlanAddEmptyDialog,
    onHomePlanDetailOpen: openHomePlanDetail,
    onOpenActionGroup,
    onOpenIngredientsCatalog,
    onOpenIngredientShopping,
    onOpenFoodShopping,
    onOpenIngredientCreate,
    onOpenIngredientPriority,
    onOpenShoppingIntake,
    onOpenFamilyActivity,
    onOpenFullWeek,
    onRetryHighlights,
    onRetryRecommendations,
    onRetryFoodPlan,
    onOpenReconciliation,
    onFoodPlanPreviousWeek,
    onFoodPlanCurrentWeek,
    onFoodPlanNextWeek,
    onOverlayDataNeedsChange,
  } = props;

  const [detailFood, setDetailFood] = useState<Food | null>(null);
  const [morePlansPopover, setMorePlansPopover] = useState<{
    date: string;
    mealType: MealType;
    items: FoodPlanItem[];
  } | null>(null);

  const {
    mealBusinessDate,
    quickMealDateOptions,
    quickMealDialog,
    quickRecord,
    openQuickMealDialog,
    updateQuickMealDialog,
    closeQuickMealDialog,
    closeQuickRecord,
    changeQuickRecordDate,
    changeQuickRecordMealType,
    changeQuickRecordTarget,
    submitCookConfirmDialog,
    submitCompactRecord,
  } = useHomeQuickRecordState({
    businessDateKey,
    recipes,
    recordMeal,
    loadMealCandidates,
    onRecordSuccess,
    onStartRecommendedRecipe,
  });

  const needsDetailRecipes = Boolean(detailFood || quickMealDialog || quickRecord);
  const needsDetailMealLogs = Boolean(detailFood);

  useEffect(() => {
    onOverlayDataNeedsChange?.({
      needsRecipes: needsDetailRecipes,
      needsMealLogs: needsDetailMealLogs,
    });
    return () => {
      onOverlayDataNeedsChange?.({ needsRecipes: false, needsMealLogs: false });
    };
  }, [needsDetailMealLogs, needsDetailRecipes, onOverlayDataNeedsChange]);

  function openDetail(food: Food) {
    setDetailFood(food);
  }

  function handleOpenInventoryAction(group: InventoryActionGroup) {
    if (group.kind === 'low_stock') {
      if (getActionGroupTargetType(group) === 'food' && group.foodId) {
        onOpenFoodShopping?.(group.foodId);
        return;
      }
      onOpenIngredientShopping(group.ingredientId);
      return;
    }
    onOpenActionGroup(group);
  }

  const selectedPlanDate = selectedDashboardPlanDay?.date ?? compactPlanDays[0]?.date ?? '';
  const resolvePlanItemCoverUrl = (item: FoodPlanItem) => {
    const planFood = foods.find((food) => food.id === item.food_id);
    return resolveAssetUrl(planFood ? getFoodCover(planFood, recipes) : undefined);
  };

  const recommendationsState: HomeRecommendationsState = props.recommendationsState ?? {
    phase: desktopRecommendations.length > 0 ? 'ready' : 'empty',
    hasRefreshError: false,
    isRefreshing: false,
  };

  function handleStatClick(stat: DashboardStat) {
    if (stat.label === '在库食材') {
      if (onOpenIngredientsCatalog) {
        onOpenIngredientsCatalog();
      } else {
        onNavigate({ workspace: 'ingredients' });
      }
      return;
    }
    if (stat.label === '需要处理的食材') {
      onOpenIngredientPriority();
      return;
    }
    if (stat.label === '待采购') {
      if (Number(stat.value) > 0) {
        onOpenShoppingIntake();
      } else {
        onNavigate({ workspace: 'ingredients' });
      }
      return;
    }
    onOpenFullWeek(selectedPlanDate);
  }

  return (
    <>
      {isPhoneViewport ? (
        <HomeMobileDashboard
          inventoryFeedback={props.inventoryFeedback}
          sidebarFamilyName={sidebarFamilyName}
          sidebarMotto={sidebarMotto}
          sidebarLocation={sidebarLocation}
          sidebarMemberLabel={sidebarMemberLabel}
          sidebarActivityLabel={sidebarActivityLabel}
          inventoryAlerts={inventoryAlerts}
          notificationCenter={props.notificationCenter}
          dashboardStats={dashboardStats}
          mobileRecommendations={mobileRecommendations}
          recommendationCount={recommendationCount}
          foodRecommendations={foodRecommendations}
          recommendationsState={props.recommendationsState}
          weekPlanState={props.weekPlanState}
          requiredActions={requiredActions}
          hasMoreHomeActions={hasMoreHomeActions}
          compactPlanDays={compactPlanDays}
          selectedDashboardPlanDay={selectedDashboardPlanDay}
          selectedPlanSummary={selectedPlanSummary}
          homeHighlights={homeHighlights}
          isQuickAdding={isQuickAdding}
          isCreatingFoodPlanItem={isCreatingFoodPlanItem}
          resolveAssetUrl={resolveAssetUrl}
          resolvePlanItemCoverUrl={resolvePlanItemCoverUrl}
          onNavigate={onNavigate}
          onOpenGlobalSearch={onOpenGlobalSearch}
          onNextMobileRecommendation={onNextMobileRecommendation}
          onSelectedPlanDateChange={onSelectedPlanDateChange}
          onFoodPlanPreviousWeek={onFoodPlanPreviousWeek}
          onFoodPlanCurrentWeek={onFoodPlanCurrentWeek}
          onFoodPlanNextWeek={onFoodPlanNextWeek}
          onQuickStartFood={openQuickMealDialog}
          onHomePlanAddDialogOpen={openHomePlanAddDialog}
          onHomePlanAddEmptyDialogOpen={openHomePlanAddEmptyDialog}
          onHomePlanDetailOpen={openHomePlanDetail}
          onOpenMealPlans={(date, mealType, items) => setMorePlansPopover({ date, mealType, items })}
          onOpenActionGroup={onOpenActionGroup}
          onOpenIngredientsCatalog={onOpenIngredientsCatalog}
          onOpenIngredientShopping={onOpenIngredientShopping}
          onOpenFoodShopping={onOpenFoodShopping}
          onOpenIngredientCreate={onOpenIngredientCreate}
          onOpenIngredientPriority={onOpenIngredientPriority}
          onOpenShoppingIntake={onOpenShoppingIntake}
          onOpenFamilyActivity={onOpenFamilyActivity}
          onOpenFullWeek={onOpenFullWeek}
          onRetryHighlights={onRetryHighlights}
          onRetryRecommendations={onRetryRecommendations}
          onRetryFoodPlan={onRetryFoodPlan}
          onOpenDetail={openDetail}
          onOpenReconciliation={onOpenReconciliation}
        />
      ) : (
        <main className="dashboard-page">
          <PageHeader
            title="首页"
            headingLevel={1}
            description="今天吃什么、买什么、先处理什么，都在这里。"
            actions={
              <div className="dashboard-hero-actions">
                <button
                  className="dashboard-search-trigger"
                  type="button"
                  aria-label="全局搜索"
                  onClick={onOpenGlobalSearch}
                >
                  <DashboardIcon name="search" />
                  <span>搜索食材、菜谱、餐食计划…</span>
                </button>
              </div>
            }
          />

          <div className="dashboard-stat-grid" aria-label="厨房状态">
            {dashboardStats.map((item) => (
              <button
                key={item.label}
                type="button"
                className={`dashboard-stat-card card-tone-${item.tone}`}
                aria-label={`${item.label}，${item.value}${item.unit}，${item.detail}`}
                onClick={() => handleStatClick(item)}
              >
                <span className={`dashboard-stat-icon tone-${item.tone}`} aria-hidden="true">
                  <DashboardIcon name={item.icon} />
                </span>
                <span className="dashboard-stat-copy">
                  <span className="dashboard-stat-label">{item.label}</span>
                  <strong>
                    {item.value}
                    {item.unit ? <small>{item.unit}</small> : null}
                  </strong>
                  <p>{item.detail}</p>
                </span>
              </button>
            ))}
          </div>

          <section
            className="home-question-one home-recommendations-section"
            data-testid="home-recommendations-section"
          >
            <header className="home-question-head home-question-one-head">
              <div>
                <div className="home-question-title-line">
                  <h2>今天吃什么</h2>
                  <span>为你推荐</span>
                </div>
                <p>结合家里的食材和常用菜谱，挑一份适合今天的建议。</p>
              </div>
              <button
                className="ghost-button button-compact"
                type="button"
                onClick={onNextDesktopRecommendations}
                disabled={recommendationCount <= 3 || recommendationsState.phase === 'loading'}
              >
                <DashboardIcon name="refresh" />
                换一批
              </button>
            </header>

            {recommendationsState.phase === 'loading' ? (
              <div className="home-recommendation-skeleton" aria-label="今日推荐加载中">
                {[0, 1, 2].map((index) => (
                  <span key={index} aria-hidden="true" />
                ))}
              </div>
            ) : recommendationsState.phase === 'error' ? (
              <StateBlock
                status="error"
                title="今日推荐暂时加载失败"
                description="稍后重试；你也可以直接查看下方餐食计划或前往食物库挑选。"
                actionLabel={onRetryRecommendations ? '重试今日推荐' : undefined}
                onAction={onRetryRecommendations}
              />
            ) : desktopRecommendations.length > 0 ? (
              <div className="dashboard-food-row" data-testid="home-recommendation-row">
                {desktopRecommendations.map(({ recommendation, coverUrl }, index) => {
                  const food = recommendation.food;
                  const canStartRecipe = Boolean(food.recipe_id);
                  const primaryActionLabel = canStartRecipe ? '开始做' : '记录吃了';
                  const isPrimaryCta = index === 0;
                  return (
                    <article
                      key={food.id}
                      className="dashboard-food-card"
                      data-testid="home-recommendation-card"
                    >
                      <div className="dashboard-food-cover">
                        <MediaWithPlaceholder src={resolveAssetUrl(coverUrl)} alt="" loading="eager" />
                      </div>
                      <div className="dashboard-food-body">
                        <h3>
                          <button
                            type="button"
                            className="dashboard-food-card-link"
                            aria-label={`查看食物详情：${food.name}`}
                            onClick={() => openDetail(food)}
                          >
                            {food.name}
                          </button>
                        </h3>
                        <div className="dashboard-badge-row">
                          <Badge>{FOOD_TYPE_LABELS[food.type]}</Badge>
                          <Badge>{food.routine_note || `适合 ${food.suitable_meal_types.length || 1} 个餐别`}</Badge>
                        </div>
                        <p>{recommendation.reasons[0] ?? food.notes ?? '适合今天安排'}</p>
                        <div className="dashboard-food-actions">
                          <button
                            className={
                              isPrimaryCta
                                ? 'solid-button button-compact dashboard-food-primary-cta'
                                : 'ghost-button button-compact dashboard-food-soft-cta'
                            }
                            type="button"
                            onClick={() => openQuickMealDialog(food, foodRecommendations?.target_meal_type)}
                            disabled={isQuickAdding || isCreatingFoodPlanItem}
                          >
                            {primaryActionLabel}
                          </button>
                          <button
                            className="dashboard-icon-button"
                            type="button"
                            onClick={() => openHomePlanAddDialog(food, foodRecommendations?.target_meal_type ?? 'dinner')}
                            disabled={isCreatingFoodPlanItem}
                            aria-label={`加入餐食计划：${food.name}`}
                            title="加入餐食计划"
                          >
                            <DashboardIcon name="calendar" />
                          </button>
                        </div>
                      </div>
                    </article>
                  );
                })}
              </div>
            ) : (
              <StateBlock
                status="empty"
                title="还没有今日推荐"
                description="补充食材或菜谱后，这里会出现今日建议。"
                actionLabel="去看看吃什么"
                onAction={() => onNavigate({ workspace: 'eat', view: 'discover' })}
              />
            )}

            {recommendationsState.hasRefreshError && onRetryRecommendations ? (
              <button
                className="home-highlight-refresh-warning"
                type="button"
                onClick={onRetryRecommendations}
              >
                今日推荐暂时无法更新，请重试
              </button>
            ) : null}
          </section>

          <HomeCompactCalendar
            days={compactPlanDays}
            selectedDate={selectedPlanDate}
            selectedSummary={selectedPlanSummary}
            weekPlanState={props.weekPlanState}
            onSelectDate={onSelectedPlanDateChange}
            onPreviousWeek={onFoodPlanPreviousWeek}
            onCurrentWeek={onFoodPlanCurrentWeek}
            onNextWeek={onFoodPlanNextWeek}
            onOpenFullWeek={onOpenFullWeek}
            onAddMeal={openHomePlanAddEmptyDialog}
            onOpenPlanDetail={openHomePlanDetail}
            onOpenMealPlans={(date, mealType, items) => setMorePlansPopover({ date, mealType, items })}
            onRetry={onRetryFoodPlan}
            resolvePlanItemCoverUrl={resolvePlanItemCoverUrl}
          />

          <div className="home-dashboard-lower-grid" data-testid="home-lower-grid">
            <HomeRequiredActions
              actions={requiredActions}
              hasMore={hasMoreHomeActions}
              inventoryFeedback={props.inventoryFeedback}
              onOpenInventory={handleOpenInventoryAction}
              onOpenShoppingIntake={onOpenShoppingIntake}
              onOpenReconciliation={() => onOpenReconciliation?.({ scope: 'suggested' })}
              onViewAll={onOpenIngredientPriority}
            />
            <HomeHighlightTimeline
              viewModel={homeHighlights}
              limit={5}
              onRetry={onRetryHighlights}
              onViewAll={onOpenFamilyActivity}
            />
          </div>
        </main>
      )}

      <MealRecordResultBar
        result={recordResult ?? null}
        isReverting={isRevertingRecord}
        isRating={isRatingRecord}
        revertError={recordRevertError}
        rateError={recordRateError}
        onRevert={onRevertRecord}
        onView={onViewRecord}
        onRate={onRateRecord}
        onDismiss={onDismissRecord}
      />

      {quickRecord ? (
        <MealQuickRecordView
          open
          prefilledFood={{
            food_id: quickRecord.food.id,
            name: quickRecord.food.name,
            cover: getFoodCoverAsset(quickRecord.food, recipes) ?? null,
            servings: 1,
          }}
          date={quickRecord.date}
          mealType={quickRecord.mealType}
          dateOptions={quickMealDateOptions}
          candidates={quickRecord.candidates}
          selectedCandidateId={quickRecord.selectedCandidateId}
          candidateMode={quickRecord.candidateMode}
          target={quickRecord.target}
          busy={quickRecord.busy || isQuickAdding}
          submitDisabled={!canSubmitWithCandidateResolution(quickRecord.candidateResolution)}
          error={quickRecord.error}
          overlayRootClassName="home-dashboard-overlay-root"
          onClose={closeQuickRecord}
          onDateChange={changeQuickRecordDate}
          onMealTypeChange={changeQuickRecordMealType}
          onTargetChange={changeQuickRecordTarget}
          onSubmit={() => {
            void submitCompactRecord();
          }}
        />
      ) : null}

      {quickMealDialog && (() => {
        const isCookAction = quickMealDialog.action === 'cook' && quickMealDialog.recipeId;
        const isSubmitting = Boolean(isQuickAdding || (isCookAction && isCreatingFoodPlanItem));

        return (
          <FoodQuickMealDialog
            dialog={quickMealDialog}
            dateOptions={quickMealDateOptions}
            todayDate={mealBusinessDate}
            recipes={recipes}
            isSubmitting={isSubmitting}
            overlayRootClassName="home-dashboard-overlay-root"
            onChange={updateQuickMealDialog}
            onClose={closeQuickMealDialog}
            onSubmit={submitCookConfirmDialog}
          />
        );
      })()}

      {detailFood && (() => {
        const usage = getMealUsage(detailFood, mealLogs);
        const expiry = describeExpiry(detailFood);
        const normalizedType = normalizeFoodType(detailFood);
        const status = getFoodStatus(detailFood, usage, expiry, recipes);
        const factRows = getFoodFactRows(detailFood, usage, expiry);
        const history = getFoodMealHistory(detailFood, mealLogs);
        const relation = buildFoodRelationViewModel(detailFood, recipes, ingredients, inventoryItems, mealLogs, foods, inventoryStates);
        const linkedRecipeCard = relation.linkedRecipeCard;
        const recipe = linkedRecipeCard?.recipe ?? (detailFood.recipe_id ? recipes.find((item) => item.id === detailFood.recipe_id) ?? null : null);
        const coverAsset = getFoodCoverAsset(detailFood, recipes);
        const cover = coverAsset?.url;
        const detailMealOptions = detailFood.suitable_meal_types.length > 0
          ? MEAL_OPTIONS.filter((meal) => detailFood.suitable_meal_types.includes(meal.value))
          : MEAL_OPTIONS;

        return (
          <FoodDetailDrawer
            food={detailFood}
            audienceText={getFoodAudienceText(detailFood, mealLogs)}
            cover={cover}
            coverAsset={coverAsset}
            detailMealOptions={detailMealOptions}
            expiry={expiry}
            factRows={factRows}
            history={history}
            inventoryConfirmation={isReadyLikeFood(detailFood) ? getFoodInventoryConfirmation(detailFood, mealBusinessDate) : null}
            isOutsideFood={isOutsideFood(detailFood)}
            isQuickAdding={isQuickAdding}
            isReadyLikeFood={isReadyLikeFood(detailFood)}
            normalizedType={normalizedType}
            recipe={recipe}
            relation={relation}
            status={status}
            usage={usage}
            getDefaultMealType={getDefaultMealType}
            getPrimaryFoodActionLabel={getPrimaryFoodActionLabel}
            getRepurchaseLabel={getRepurchaseLabel}
            getSceneTags={getFoodSceneTags}
            getSecondaryFoodActionLabel={getSecondaryFoodActionLabel}
            onClose={() => setDetailFood(null)}
            onEdit={() => {
              onNavigate({ workspace: 'eat', view: 'food', foodId: detailFood.id });
              setDetailFood(null);
            }}
            onEditRecipe={() => {
              if (detailFood.recipe_id) {
                onNavigate({ workspace: 'eat', view: 'recipe', recipeId: detailFood.recipe_id });
              } else {
                onNavigate({ workspace: 'eat', view: 'food', foodId: detailFood.id });
              }
              setDetailFood(null);
            }}
            onOpenPlanDialog={(food) => {
              openHomePlanAddDialog(food, foodRecommendations?.target_meal_type ?? 'dinner');
              setDetailFood(null);
            }}
            onStartCook={() => {
              // Same confirmation dialog as Discover / primary recommendation cook.
              openQuickMealDialog(detailFood, foodRecommendations?.target_meal_type, {
                date: foodRecommendations?.target_date,
                preferFallbackMealType: true,
              });
              setDetailFood(null);
            }}
            onQuickAdd={(food, mealType) => {
              openQuickMealDialog(food, mealType);
              setDetailFood(null);
            }}
            resolveAssetUrl={(url) => resolveAssetUrl(url) ?? url}
            overlayRootClassName="home-dashboard-overlay-root"
          />
        );
      })()}

      {morePlansPopover && (
        <WorkspaceOverlayFrame
          rootClassName="home-dashboard-overlay-root"
          onClose={() => setMorePlansPopover(null)}
        >
          <WorkspaceModal
            title={`${formatDate(morePlansPopover.date)} · ${MEAL_TYPE_LABELS[morePlansPopover.mealType]}餐食安排`}
            description={`共 ${morePlansPopover.items.length} 项餐食安排`}
            eyebrow="餐食清单"
            className="home-more-plans-modal"
            onClose={() => setMorePlansPopover(null)}
          >
            <div className="home-more-plans-grid">
              {morePlansPopover.items.map((item) => {
                const planFood = foods.find((food) => food.id === item.food_id);
                const planCoverUrl = resolveAssetUrl(planFood ? getFoodCover(planFood, recipes) : undefined);
                const planTitle = item.recipe_title || item.food_name || planFood?.name || '未命名食物';
                return (
                  <button
                    key={item.id}
                    className={isFoodPlanRecorded(item) ? 'dashboard-plan-dish is-cooked' : 'dashboard-plan-dish'}
                    type="button"
                    onClick={() => {
                      openHomePlanDetail(item);
                      setMorePlansPopover(null);
                    }}
                    title={planTitle}
                  >
                    <MediaWithPlaceholder src={planCoverUrl} alt="" />
                    <span>{planTitle}</span>
                  </button>
                );
              })}
            </div>
          </WorkspaceModal>
        </WorkspaceOverlayFrame>
      )}
    </>
  );
}
