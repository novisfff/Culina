import type { QueryClient, QueryKey } from '@tanstack/react-query';
import { isAiCacheScope } from './aiCacheScopes';
import { queryKeys } from './queryKeys';
import type { AiCacheScope, AiImageTargetEntityType, SearchEntityType } from './types';

function invalidateMany(queryClient: QueryClient, keys: QueryKey[]) {
  return Promise.all(keys.map((queryKey) => queryClient.invalidateQueries({ queryKey })));
}

export async function invalidateAfterSearchIndexJobChanged(
  queryClient: QueryClient,
  target?: { entity_type?: SearchEntityType | null; entity_id?: string | null }
) {
  await invalidateMany(queryClient, [queryKeys.searchIndexJobs, queryKeys.searchRoot]);
  switch (target?.entity_type) {
    case 'food':
      await invalidateAfterFoodChanged(queryClient, {
        wakeSearchIndexJobs: false,
        invalidateSearchRoot: false,
      });
      break;
    case 'ingredient':
      await invalidateAfterIngredientChanged(queryClient, {
        wakeSearchIndexJobs: false,
        invalidateSearchRoot: false,
      });
      break;
    case 'recipe':
      await invalidateAfterRecipeChanged(queryClient, {
        wakeSearchIndexJobs: false,
        invalidateSearchRoot: false,
      });
      break;
    default:
      break;
  }
}

export async function invalidateAfterMemberChanged(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.authMe,
    queryKeys.members,
    queryKeys.foodRecommendations,
    queryKeys.recipeDiscovery,
    queryKeys.activityLogs,
    queryKeys.activityHighlights,
  ]);
}

export async function invalidateAfterProfileChanged(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.authMe,
    queryKeys.members,
    queryKeys.foodRecommendations,
    queryKeys.recipeDiscovery,
    queryKeys.activityLogs,
  ]);
}

export async function invalidateAfterFamilyChanged(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.family,
    queryKeys.authMe,
    queryKeys.foodRecommendations,
    queryKeys.recipeDiscovery,
    queryKeys.activityLogs,
  ]);
}

export async function invalidateAfterFamilyMemoriesChanged(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.familyMemoriesRoot,
    queryKeys.activityLogs,
  ]);
}

export async function invalidateAfterFamilyModelSettingsChanged(
  queryClient: QueryClient,
  familyId: string,
) {
  await invalidateMany(queryClient, [
    queryKeys.familyModelSettingsRoot(familyId),
    queryKeys.modelUsageRoot(familyId),
    queryKeys.aiStatus(familyId),
  ]);
}

export async function invalidateAfterFamilySearchReplacementChanged(
  queryClient: QueryClient,
  familyId: string,
) {
  await invalidateMany(queryClient, [
    queryKeys.familySearchProfile(familyId),
    queryKeys.familySearchReplacementCurrent(familyId),
    queryKeys.familyModelSettings(familyId),
    queryKeys.searchRoot,
    queryKeys.searchIndexJobs,
    queryKeys.aiStatus(familyId),
  ]);
}

export async function invalidateAfterIngredientChanged(
  queryClient: QueryClient,
  options: { wakeSearchIndexJobs?: boolean; invalidateSearchRoot?: boolean } = {},
) {
  const keys: QueryKey[] = [
    queryKeys.ingredients,
    queryKeys.inventory,
    queryKeys.inventoryStates,
    queryKeys.inventoryOverviewRoot,
    queryKeys.recipes,
    queryKeys.recipeDiscovery,
    queryKeys.foodRecommendations,
  ];
  if (options.invalidateSearchRoot !== false) {
    keys.push(queryKeys.searchRoot);
  }
  keys.push(queryKeys.activityLogs);
  if (options.wakeSearchIndexJobs !== false) {
    keys.push(queryKeys.searchIndexJobs);
  }
  await invalidateMany(queryClient, keys);
}

export async function invalidateAfterIngredientArchived(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.ingredients,
    queryKeys.inventory,
    queryKeys.inventoryStates,
    queryKeys.inventoryOverviewRoot,
    queryKeys.recipes,
    queryKeys.recipeDiscovery,
    queryKeys.foodRecommendations,
    queryKeys.searchRoot,
    queryKeys.searchIndexJobs,
    queryKeys.activityLogs,
  ]);
}

export async function invalidateAfterIngredientDeleted(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.ingredients,
    queryKeys.inventory,
    queryKeys.inventoryStates,
    queryKeys.inventoryOverviewRoot,
    queryKeys.foods,
    queryKeys.shoppingList,
    queryKeys.recipes,
    queryKeys.recipeDiscovery,
    queryKeys.foodRecommendations,
    queryKeys.searchRoot,
    queryKeys.searchIndexJobs,
    queryKeys.activityLogs,
  ]);
}

export async function invalidateAfterInventoryChanged(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.inventory,
    queryKeys.inventoryStates,
    queryKeys.inventoryOverviewRoot,
    queryKeys.inventoryOperations,
    queryKeys.foods,
    queryKeys.recipes,
    queryKeys.recipeDiscovery,
    queryKeys.foodRecommendations,
    queryKeys.searchRoot,
    queryKeys.searchIndexJobs,
    queryKeys.activityLogs,
    queryKeys.activityHighlights,
  ]);
}


export async function invalidateAfterInventoryOperation(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.inventory,
    queryKeys.inventoryStates,
    queryKeys.inventoryOverviewRoot,
    queryKeys.inventoryOperations,
    queryKeys.ingredients,
    queryKeys.foods,
    queryKeys.shoppingList,
    queryKeys.foodPlanRoot,
    queryKeys.foodRecommendations,
    queryKeys.recipes,
    queryKeys.recipeDiscovery,
    queryKeys.searchRoot,
    queryKeys.searchIndexJobs,
    queryKeys.activityLogs,
    queryKeys.activityHighlights,
  ]);
}

export async function invalidateAfterInventoryOperationReverted(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.inventory,
    queryKeys.inventoryStates,
    queryKeys.inventoryOverviewRoot,
    queryKeys.inventoryOperations,
    queryKeys.ingredients,
    queryKeys.foods,
    queryKeys.shoppingList,
    queryKeys.foodPlanRoot,
    queryKeys.foodRecommendations,
    queryKeys.recipes,
    queryKeys.recipeDiscovery,
    queryKeys.searchRoot,
    queryKeys.searchIndexJobs,
    queryKeys.activityLogs,
    queryKeys.activityHighlights,
    queryKeys.aiConversations,
    queryKeys.aiMessagesRoot,
    queryKeys.aiConversationRevertibleOperationsRoot,
  ]);
}

export async function invalidateAfterShoppingChanged(queryClient: QueryClient) {
  await invalidateMany(queryClient, [queryKeys.shoppingList, queryKeys.activityLogs]);
}

export async function invalidateAfterRecipeChanged(
  queryClient: QueryClient,
  options: { wakeSearchIndexJobs?: boolean; invalidateSearchRoot?: boolean } = {},
) {
  const keys: QueryKey[] = [
    queryKeys.recipes,
    queryKeys.recipeDiscovery,
    queryKeys.recipeStats,
    queryKeys.foodPlanRoot,
    queryKeys.foods,
    queryKeys.foodRecommendations,
  ];
  if (options.invalidateSearchRoot !== false) {
    keys.push(queryKeys.searchRoot);
  }
  keys.push(queryKeys.activityLogs);
  if (options.wakeSearchIndexJobs !== false) {
    keys.push(queryKeys.searchIndexJobs);
  }
  await invalidateMany(queryClient, keys);
}

export async function invalidateAfterRecipeDeleted(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.recipes,
    queryKeys.recipeDiscovery,
    queryKeys.recipeStats,
    queryKeys.foodPlanRoot,
    queryKeys.foods,
    queryKeys.foodRecommendations,
    queryKeys.mealInsights,
    queryKeys.searchRoot,
    queryKeys.searchIndexJobs,
    queryKeys.activityLogs,
  ]);
}

export async function invalidateAfterRecipeArchived(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.recipes,
    queryKeys.recipeDiscovery,
    queryKeys.recipeStats,
    queryKeys.foodPlanRoot,
    queryKeys.foods,
    queryKeys.foodRecommendations,
    queryKeys.mealInsights,
    queryKeys.searchRoot,
    queryKeys.searchIndexJobs,
    queryKeys.activityLogs,
  ]);
}

export async function invalidateAfterRecipeCooked(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.inventory,
    queryKeys.inventoryStates,
    queryKeys.inventoryOverviewRoot,
    queryKeys.inventoryOperations,
    queryKeys.recipes,
    queryKeys.recipeDiscovery,
    queryKeys.recipeStats,
    queryKeys.foods,
    queryKeys.foodRecommendations,
    queryKeys.mealLogs,
    queryKeys.mealCandidatesRoot,
    queryKeys.mealInsights,
    queryKeys.foodPlanRoot,
    queryKeys.shoppingList,
    queryKeys.searchRoot,
    queryKeys.searchIndexJobs,
    queryKeys.activityLogs,
    queryKeys.activityHighlights,
  ]);
}

export async function invalidateAfterRecipeCookReverted(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.inventory,
    queryKeys.inventoryStates,
    queryKeys.inventoryOverviewRoot,
    queryKeys.inventoryOperations,
    queryKeys.ingredients,
    queryKeys.recipes,
    queryKeys.recipeDiscovery,
    queryKeys.recipeStats,
    queryKeys.foods,
    queryKeys.foodRecommendations,
    queryKeys.mealLogs,
    queryKeys.mealCandidatesRoot,
    queryKeys.mealInsights,
    queryKeys.mealRecordOperations(true),
    queryKeys.foodPlanRoot,
    queryKeys.shoppingList,
    queryKeys.searchRoot,
    queryKeys.searchIndexJobs,
    queryKeys.activityLogs,
    queryKeys.activityHighlights,
    queryKeys.aiConversations,
    queryKeys.aiMessagesRoot,
    queryKeys.aiConversationRevertibleOperationsRoot,
  ]);
}

export async function invalidateAfterFoodPlanChanged(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.foodPlanRoot,
    queryKeys.foodRecommendations,
    queryKeys.searchRoot,
    queryKeys.searchIndexJobs,
    queryKeys.activityLogs,
    queryKeys.activityHighlights,
  ]);
}

export async function invalidateAfterFoodSceneChanged(queryClient: QueryClient) {
  await invalidateMany(queryClient, [queryKeys.foodScenes, queryKeys.activityLogs]);
}

export async function invalidateAfterFoodChanged(
  queryClient: QueryClient,
  options: { wakeSearchIndexJobs?: boolean; invalidateSearchRoot?: boolean } = {},
) {
  const keys: QueryKey[] = [
    queryKeys.foods,
    queryKeys.foodPlanRoot,
    queryKeys.inventory,
    queryKeys.inventoryOverviewRoot,
    queryKeys.inventoryOperations,
    queryKeys.recipeDiscovery,
    queryKeys.foodRecommendations,
    queryKeys.mealInsights,
  ];
  if (options.invalidateSearchRoot !== false) {
    keys.push(queryKeys.searchRoot);
  }
  keys.push(queryKeys.activityLogs);
  if (options.wakeSearchIndexJobs !== false) {
    keys.push(queryKeys.searchIndexJobs);
  }
  await invalidateMany(queryClient, keys);
}

export async function invalidateAfterFoodArchived(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.foods,
    queryKeys.foodPlanRoot,
    queryKeys.inventory,
    queryKeys.inventoryOverviewRoot,
    queryKeys.recipeDiscovery,
    queryKeys.foodRecommendations,
    queryKeys.mealInsights,
    queryKeys.searchRoot,
    queryKeys.searchIndexJobs,
    queryKeys.activityLogs,
  ]);
}

export async function invalidateAfterFoodDeleted(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.foods,
    queryKeys.foodPlanRoot,
    queryKeys.inventory,
    queryKeys.inventoryOverviewRoot,
    queryKeys.shoppingList,
    queryKeys.recipeDiscovery,
    queryKeys.foodRecommendations,
    queryKeys.mealInsights,
    queryKeys.searchRoot,
    queryKeys.searchIndexJobs,
    queryKeys.activityLogs,
  ]);
}

export async function invalidateAfterMealLogDeleted(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.mealLogs,
    queryKeys.mealCandidatesRoot,
    queryKeys.mealInsights,
    queryKeys.mealRecordOperations(true),
    queryKeys.foods,
    queryKeys.recipes,
    queryKeys.recipeDiscovery,
    queryKeys.recipeStats,
    queryKeys.foodPlanRoot,
    queryKeys.foodRecommendations,
    queryKeys.searchRoot,
    queryKeys.searchIndexJobs,
    queryKeys.activityLogs,
    queryKeys.activityHighlights,
  ]);
}

export async function invalidateAfterMealLogChanged(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.mealLogs,
    queryKeys.mealCandidatesRoot,
    queryKeys.mealInsights,
    queryKeys.foodRecommendations,
    queryKeys.activityLogs,
    queryKeys.activityHighlights,
  ]);
}

export async function invalidateAfterMealRecorded(
  queryClient: QueryClient,
  options: { createdFood?: boolean; deductedStock?: boolean } = {},
) {
  const keys: QueryKey[] = [
    queryKeys.mealLogs,
    queryKeys.mealCandidatesRoot,
    queryKeys.mealInsights,
    queryKeys.mealRecordOperations(true),
    queryKeys.foodPlanRoot,
    queryKeys.foodRecommendations,
    queryKeys.searchIndexJobs,
    queryKeys.activityLogs,
    queryKeys.activityHighlights,
  ];
  if (options.createdFood || options.deductedStock) {
    keys.push(queryKeys.foods);
  }
  if (options.createdFood && !options.deductedStock) {
    keys.push(queryKeys.searchRoot);
  }
  if (options.deductedStock) {
    keys.push(
      queryKeys.ingredients,
      queryKeys.inventory,
      queryKeys.inventoryStates,
      queryKeys.inventoryOverviewRoot,
      queryKeys.inventoryOperations,
      queryKeys.recipes,
      queryKeys.recipeDiscovery,
      queryKeys.searchRoot,
    );
  }
  await invalidateMany(queryClient, keys);
}

export async function invalidateAfterMealCompositionChanged(queryClient: QueryClient) {
  await invalidateMany(queryClient, [
    queryKeys.mealLogs,
    queryKeys.mealCandidatesRoot,
    queryKeys.mealInsights,
    queryKeys.foodRecommendations,
    queryKeys.activityLogs,
    queryKeys.activityHighlights,
  ]);
}

export async function invalidateAfterMealRecordReverted(
  queryClient: QueryClient,
  options: { removedFood?: boolean; revertedStock?: boolean } = {},
) {
  const keys: QueryKey[] = [
    queryKeys.mealLogs,
    queryKeys.mealCandidatesRoot,
    queryKeys.mealInsights,
    queryKeys.mealRecordOperations(true),
    queryKeys.foodPlanRoot,
    queryKeys.foodRecommendations,
    queryKeys.searchIndexJobs,
    queryKeys.activityLogs,
    queryKeys.activityHighlights,
    queryKeys.aiConversations,
    queryKeys.aiMessagesRoot,
    queryKeys.aiConversationRevertibleOperationsRoot,
  ];
  if (options.removedFood || options.revertedStock) {
    keys.push(queryKeys.foods);
  }
  if (options.removedFood && !options.revertedStock) {
    keys.push(queryKeys.searchRoot);
  }
  if (options.revertedStock) {
    keys.push(
      queryKeys.ingredients,
      queryKeys.inventory,
      queryKeys.inventoryStates,
      queryKeys.inventoryOverviewRoot,
      queryKeys.inventoryOperations,
      queryKeys.recipes,
      queryKeys.recipeDiscovery,
      queryKeys.searchRoot,
    );
  }
  await invalidateMany(queryClient, keys);
}

export async function invalidateAfterFoodPlanCompleted(
  queryClient: QueryClient,
  options: { deductedStock?: boolean } = {},
) {
  const keys: QueryKey[] = [
    queryKeys.foodPlanRoot,
    queryKeys.mealLogs,
    queryKeys.mealCandidatesRoot,
    queryKeys.mealInsights,
    queryKeys.foodRecommendations,
    queryKeys.searchIndexJobs,
    queryKeys.activityLogs,
    queryKeys.activityHighlights,
  ];
  if (options.deductedStock) {
    keys.push(
      queryKeys.foods,
      queryKeys.ingredients,
      queryKeys.inventory,
      queryKeys.inventoryStates,
      queryKeys.inventoryOverviewRoot,
      queryKeys.inventoryOperations,
      queryKeys.recipes,
      queryKeys.recipeDiscovery,
      queryKeys.searchRoot,
    );
  } else {
    keys.push(queryKeys.searchRoot);
  }
  await invalidateMany(queryClient, keys);
}

export async function invalidateAfterAiApprovalSettled(
  queryClient: QueryClient,
  conversationId?: string | null,
) {
  const keys: QueryKey[] = [
    queryKeys.aiConversations,
    queryKeys.aiQualityMetrics,
    queryKeys.aiImageJobs,
    queryKeys.ingredients,
    queryKeys.inventory,
    queryKeys.inventoryStates,
    queryKeys.inventoryOverviewRoot,
    queryKeys.inventoryOperations,
    queryKeys.recipes,
    queryKeys.recipeDiscovery,
    queryKeys.recipeStats,
    queryKeys.shoppingList,
    queryKeys.foodPlanRoot,
    queryKeys.mealLogs,
    queryKeys.mealCandidatesRoot,
    queryKeys.mealInsights,
    queryKeys.foods,
    queryKeys.foodRecommendations,
    queryKeys.familyMemoriesRoot,
    queryKeys.searchRoot,
    queryKeys.searchIndexJobs,
    queryKeys.activityLogs,
    queryKeys.activityHighlights,
  ];
  if (conversationId) {
    keys.unshift(
      queryKeys.aiMessages(conversationId),
      queryKeys.aiConversationRevertibleOperations(conversationId),
    );
  }
  await invalidateMany(queryClient, keys);
}

type AiOperationSettlementInput = {
  conversationId: string;
  cacheScopes: AiCacheScope[];
};

type AiOperationScopeInvalidator = (
  queryClient: QueryClient,
  conversationId: string,
) => Promise<unknown>;

const aiOperationScopeInvalidators: Record<AiCacheScope, AiOperationScopeInvalidator> = {
  food: (queryClient) => invalidateAfterFoodChanged(queryClient),
  recipe: (queryClient) => invalidateAfterRecipeChanged(queryClient),
  meal_log: (queryClient) => invalidateAfterMealLogChanged(queryClient),
  meal_plan: (queryClient) => invalidateAfterFoodPlanChanged(queryClient),
  shopping_list: (queryClient) => invalidateAfterShoppingChanged(queryClient),
  inventory: (queryClient) => invalidateAfterInventoryOperation(queryClient),
  family_memories: (queryClient) => invalidateAfterFamilyMemoriesChanged(queryClient),
  ai_conversation: (queryClient, conversationId) => invalidateMany(queryClient, [
    queryKeys.aiMessages(conversationId),
    queryKeys.aiConversationRevertibleOperations(conversationId),
    queryKeys.aiConversations,
    queryKeys.aiQualityMetrics,
  ]),
};

export async function invalidateAfterAiOperationSettled(
  queryClient: QueryClient,
  input: AiOperationSettlementInput,
) {
  const scopes = new Set<AiCacheScope>(input.cacheScopes.filter(isAiCacheScope));
  const tasks: Array<Promise<unknown>> = Array.from(
    scopes,
    (scope) => aiOperationScopeInvalidators[scope](queryClient, input.conversationId),
  );
  if (scopes.has('food') || scopes.has('recipe') || scopes.has('inventory')) {
    tasks.push(queryClient.invalidateQueries({ queryKey: queryKeys.aiImageJobs }));
  }
  await Promise.all(tasks);
}

export async function invalidateAfterAiMessageSent(queryClient: QueryClient, conversationId: string) {
  await invalidateMany(queryClient, [
    queryKeys.aiConversations,
    queryKeys.aiQualityMetrics,
    queryKeys.aiMessages(conversationId),
    queryKeys.aiConversationRevertibleOperations(conversationId),
  ]);
}

export async function invalidateAfterAiImageJobChanged(
  queryClient: QueryClient,
  target?: { target_entity_type?: AiImageTargetEntityType | null; target_entity_id?: string | null }
) {
  await invalidateMany(queryClient, [queryKeys.aiImageJobs]);
  switch (target?.target_entity_type) {
    case 'food':
      await invalidateAfterFoodChanged(queryClient, { wakeSearchIndexJobs: false });
      break;
    case 'ingredient':
      await invalidateAfterIngredientChanged(queryClient, { wakeSearchIndexJobs: false });
      break;
    case 'recipe':
      await invalidateAfterRecipeChanged(queryClient, { wakeSearchIndexJobs: false });
      break;
    case 'food_scene':
      await invalidateAfterFoodSceneChanged(queryClient);
      break;
    case 'meal_log':
      await invalidateAfterMealLogChanged(queryClient);
      break;
    case 'family':
      await invalidateAfterFamilyChanged(queryClient);
      break;
    case 'user':
      await invalidateAfterProfileChanged(queryClient);
      break;
    default:
      break;
  }
}
