import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import { queryKeys } from '../api/queryKeys';
export function useEatQueries(args: {
  isAuthenticated: boolean;
  needsRecipes: boolean;
  needsInsights: boolean;
  needsFoods: boolean;
  needsMealLogs: boolean;
  needsMealInsights: boolean;
  detailFoodId?: string | null;
  detailRecipeId?: string | null;
}) {
  const recipesQuery = useQuery({ queryKey: queryKeys.recipes, queryFn: () => api.getRecipes(), enabled: args.isAuthenticated && args.needsRecipes });
  const recipeDiscoveryQuery = useQuery({ queryKey: queryKeys.recipeDiscovery, queryFn: () => api.getRecipeDiscovery(8), enabled: args.isAuthenticated && args.needsInsights });
  const recipeStatsQuery = useQuery({ queryKey: queryKeys.recipeStats, queryFn: () => api.getRecipeStats(undefined, undefined, 10), enabled: args.isAuthenticated && args.needsInsights });
  const foodsQuery = useQuery({ queryKey: queryKeys.foods, queryFn: () => api.getFoods(), enabled: args.isAuthenticated && args.needsFoods });
  const activeFoods = foodsQuery.data ?? [];
  const activeRecipes = recipesQuery.data ?? [];
  const needsArchivedFoodFallback = Boolean(
    args.isAuthenticated
    && foodsQuery.isSuccess
    && (
      (args.detailFoodId && !activeFoods.some((item) => item.id === args.detailFoodId))
      || (args.detailRecipeId && !activeFoods.some((item) => item.recipe_id === args.detailRecipeId))
    )
  );
  const needsArchivedRecipeFallback = Boolean(
    args.isAuthenticated
    && (
      (args.detailRecipeId && recipesQuery.isSuccess && !activeRecipes.some((item) => item.id === args.detailRecipeId))
      || (args.detailFoodId && foodsQuery.isSuccess && !activeFoods.some((item) => item.id === args.detailFoodId))
    )
  );
  const foodsWithArchivedQuery = useQuery({
    queryKey: queryKeys.foodsWithArchived,
    queryFn: () => api.getFoods({ include_archived: true }),
    enabled: needsArchivedFoodFallback,
  });
  const recipesWithArchivedQuery = useQuery({
    queryKey: queryKeys.recipesWithArchived,
    queryFn: () => api.getRecipes({ include_archived: true }),
    enabled: needsArchivedRecipeFallback,
  });
  const mealLogsQuery = useQuery({ queryKey: queryKeys.mealLogs, queryFn: api.getMealLogs, enabled: args.isAuthenticated && args.needsMealLogs });
  const mealInsightsQuery = useQuery({ queryKey: queryKeys.mealInsights, queryFn: api.getMealInsights, enabled: args.isAuthenticated && args.needsMealInsights });
  return {
    recipesQuery,
    recipeDiscoveryQuery,
    recipeStatsQuery,
    foodsQuery,
    foodsWithArchivedQuery,
    recipesWithArchivedQuery,
    needsArchivedFoodFallback,
    needsArchivedRecipeFallback,
    mealLogsQuery,
    mealInsightsQuery,
  };
}
