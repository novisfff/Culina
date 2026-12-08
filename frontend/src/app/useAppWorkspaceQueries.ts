import type { AppNavigationState } from './appNavigationModel';
import { deriveAppQueryScope } from './appNavigationModel';
import { useAiQueries } from './useAiQueries';
import { useAppShellQueries } from './useAppShellQueries';
import { useEatQueries } from './useEatQueries';
import { useFamilyQueries } from './useFamilyQueries';
import { useFoodPlanQueries } from './useFoodPlanQueries';
import { useHomeQueries } from './useHomeQueries';
import { useIngredientQueries } from './useIngredientQueries';
import { deriveHomeInventoryReadState } from '../features/home/homeInventoryReadState';

type WeekRange = { start: string; end: string };

export type HomeOverlayQueryNeeds = {
  needsRecipes?: boolean;
  needsMealLogs?: boolean;
  detailMealLogId?: string | null;
};

export function useAppWorkspaceQueries(args: {
  navigationState: AppNavigationState;
  isAuthenticated: boolean;
  isOwner?: boolean;
  familyId?: string | null;
  foodPlanWeekRange: WeekRange;
  homeOverlayNeeds?: HomeOverlayQueryNeeds;
}) {
  const scope = deriveAppQueryScope(args.navigationState, { isOwner: args.isOwner });
  const primary = args.navigationState.primaryTab;
  const planDetailId = args.navigationState.eat.task?.kind === 'plan-detail' ? args.navigationState.eat.task.foodPlanItemId : args.navigationState.eat.task?.kind === 'meal-create' && args.navigationState.eat.task.source.kind === 'plan' ? args.navigationState.eat.task.source.foodPlanItemId : null;
  const shell = useAppShellQueries({ isAuthenticated: args.isAuthenticated, familyId: args.familyId });
  const home = useHomeQueries({ isAuthenticated: args.isAuthenticated, enabled: primary === 'home' || primary === 'ingredients' || primary === 'eat', familyId: args.familyId });
  const shoppingCollaborativeRefresh = primary === 'ingredients' || primary === 'home';
  const ingredients = useIngredientQueries({
    isAuthenticated: args.isAuthenticated,
    enabled: scope.needsIngredients,
    needsInventory: scope.needsInventory,
    needsShopping: scope.needsShopping,
    includeOperations: primary === 'ingredients',
    collaborativeRefresh: shoppingCollaborativeRefresh,
    familyId: args.familyId,
  });
  const eatTask = args.navigationState.eat.task;
  const detailFoodId =
    eatTask?.kind === 'food-detail'
      ? eatTask.foodId
      : eatTask?.kind === 'recipe'
        ? eatTask.foodId
        : null;
  const detailRecipeId =
    eatTask?.kind === 'recipe' || eatTask?.kind === 'recipe-target'
      ? eatTask.recipeId
      : null;
  const eatDetailMealLogId = eatTask?.kind === 'meal-detail' ? eatTask.mealLogId : null;
  const detailMealLogId = eatDetailMealLogId ?? args.homeOverlayNeeds?.detailMealLogId ?? null;
  const effectiveNeedsRecipes = scope.needsRecipes || Boolean(args.homeOverlayNeeds?.needsRecipes);
  const effectiveNeedsMealLogs = scope.needsMealLogs || Boolean(args.homeOverlayNeeds?.needsMealLogs);
  const eat = useEatQueries({
    isAuthenticated: args.isAuthenticated,
    needsRecipes: effectiveNeedsRecipes,
    needsInsights: scope.needsRecipeInsights,
    needsFoods: scope.needsFoods,
    needsMealLogs: effectiveNeedsMealLogs,
    needsMealInsights: primary === 'eat' && args.navigationState.eat.baseView === 'history',
    detailFoodId,
    detailRecipeId,
    detailMealLogId,
    familyId: args.familyId,
  });
  const activeFoods = eat.foodsQuery.data ?? [];
  const activeRecipes = eat.recipesQuery.data ?? [];
  const eatTaskFoods = eat.needsArchivedFoodFallback
    ? (eat.foodsWithArchivedQuery.data ?? [])
    : activeFoods;
  const eatTaskRecipes = eat.needsArchivedRecipeFallback
    ? (eat.recipesWithArchivedQuery.data ?? [])
    : activeRecipes;
  const eatTaskFoodsQuery = eat.needsArchivedFoodFallback ? eat.foodsWithArchivedQuery : eat.foodsQuery;
  const eatTaskRecipesQuery = eat.needsArchivedRecipeFallback ? eat.recipesWithArchivedQuery : eat.recipesQuery;
  const foodPlanCollaborativeRefresh =
    primary === 'home'
    || (
      primary === 'eat'
      && (
        (!eatTask && (args.navigationState.eat.baseView === 'discover' || args.navigationState.eat.baseView === 'plan'))
        || eatTask?.kind === 'plan-detail'
      )
    );
  const foodPlan = useFoodPlanQueries({
    isAuthenticated: args.isAuthenticated,
    enabled: scope.needsFoodPlan,
    needsDetail: scope.needsFoodPlanDetail,
    needsScenes: scope.needsFoodScenes,
    needsRecommendations: scope.needsFoodRecommendations,
    weekRange: args.foodPlanWeekRange,
    planDetailId,
    collaborativeRefresh: foodPlanCollaborativeRefresh,
    familyId: args.familyId,
  });
  const family = useFamilyQueries({ isAuthenticated: args.isAuthenticated, enabled: scope.needsActivityLogs, familyId: args.familyId });
  const ai = useAiQueries({ isAuthenticated: args.isAuthenticated, enabled: scope.needsAiConversations, familyId: args.familyId });
  const isShellBootLoading = shell.familyQuery.isLoading || shell.membersQuery.isLoading;
  const isHomePrimary = primary === 'home';
  const isEatDiscoverPrimary = primary === 'eat' && args.navigationState.eat.baseView === 'discover';
  const isBootLoading = isShellBootLoading || (!isHomePrimary && (
    (scope.needsIngredients && ingredients.ingredientsQuery.isLoading)
    || (scope.needsInventory && (ingredients.inventoryQuery.isLoading || ingredients.inventoryStatesQuery.isLoading))
    || (scope.needsShopping && ingredients.shoppingQuery.isLoading)
    || (scope.needsRecipes && eat.recipesQuery.isLoading)
    || (scope.needsRecipeInsights && (eat.recipeDiscoveryQuery.isLoading || eat.recipeStatsQuery.isLoading))
    || (scope.needsFoodPlan && foodPlan.foodPlanQuery.isLoading && !foodPlan.foodPlanQuery.data)
    || (scope.needsFoodScenes && foodPlan.foodScenesQuery.isLoading)
    || (!isEatDiscoverPrimary && scope.needsFoods && eat.foodsQuery.isLoading)
    || (scope.needsFoodRecommendations && foodPlan.foodRecommendationsQuery.isLoading)
    || (scope.needsMealLogs && eat.mealLogsQuery.isLoading)
    || (scope.needsAiConversations && ai.aiConversationsQuery.isLoading)
  ));
  return {
    homeInventoryReadState: deriveHomeInventoryReadState(
      [ingredients.ingredientsQuery, ingredients.inventoryQuery, ingredients.inventoryStatesQuery],
      ingredients.shoppingQuery,
      eat.foodsQuery,
    ),
    retryHomeInventory: () => Promise.all(
      [
        ingredients.ingredientsQuery,
        ingredients.inventoryQuery,
        ingredients.inventoryStatesQuery,
        eat.foodsQuery,
        ingredients.shoppingQuery,
      ]
        .filter((query) => query.isError || query.data === undefined)
        .map((query) => query.refetch()),
    ),
    ...shell, ...ingredients, ...eat, ...foodPlan, ...family, ...ai, ...home, isShellBootLoading, isBootLoading,
    eatTaskFoods, eatTaskRecipes, eatTaskFoodsQuery, eatTaskRecipesQuery,
    members: shell.membersQuery.data ?? [], ingredients: ingredients.ingredientsQuery.data ?? [], inventoryItems: ingredients.inventoryQuery.data ?? [], inventoryStates: ingredients.inventoryStatesQuery.data ?? [], shoppingItems: ingredients.shoppingItems, inventoryOperations: ingredients.inventoryOperationsQuery.data ?? [], recipes: eat.recipesQuery.data ?? [], recipeDiscovery: eat.recipeDiscoveryQuery.data ?? null, recipeStats: eat.recipeStatsQuery.data ?? null, foodPlanItems: foodPlan.foodPlanQuery.data ?? [], foodPlanDetail: foodPlan.foodPlanDetailQuery.data ?? null, foodScenes: foodPlan.foodScenesQuery.data ?? [], foods: eat.foodsQuery.data ?? [], foodRecommendations: foodPlan.foodRecommendationsQuery.data ?? null, mealLogs: eat.mealLogs, mealInsights: eat.mealInsightsQuery.data ?? [], activeMealRecordOperations: home.activeMealRecordOperationsQuery.data ?? [], aiConversations: ai.aiConversationsQuery.data ?? [], family: shell.familyQuery.data,
  };
}
