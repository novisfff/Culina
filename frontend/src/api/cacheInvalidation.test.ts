import type { QueryClient } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';
import {
  invalidateAfterAiApprovalSettled,
  invalidateAfterAiOperationSettled,
  invalidateAfterAiImageJobChanged,
  invalidateAfterFoodArchived,
  invalidateAfterFoodChanged,
  invalidateAfterFoodPlanChanged,
  invalidateAfterFoodPlanCompleted,
  invalidateAfterIngredientArchived,
  invalidateAfterIngredientChanged,
  invalidateAfterInventoryChanged,
  invalidateAfterInventoryOperation,
  invalidateAfterMealCompositionChanged,
  invalidateAfterMealLogChanged,
  invalidateAfterMealRecorded,
  invalidateAfterMealRecordReverted,
  invalidateAfterMemberChanged,
  invalidateAfterFamilyModelSettingsChanged,
  invalidateAfterFamilySearchReplacementChanged,
  invalidateAfterRecipeArchived,
  invalidateAfterRecipeChanged,
  invalidateAfterRecipeCooked,
  invalidateAfterRecipeCookReverted,
  invalidateAfterRecipeDeleted,
  invalidateAfterSearchIndexJobChanged,
  invalidateAfterShoppingChanged,
} from './cacheInvalidation';
import { queryKeys } from './queryKeys';

function fakeQueryClient() {
  return {
    invalidateQueries: vi.fn(async () => undefined),
  } as unknown as QueryClient & { invalidateQueries: ReturnType<typeof vi.fn> };
}

function invalidatedKeys(queryClient: ReturnType<typeof fakeQueryClient>) {
  return queryClient.invalidateQueries.mock.calls.map(([args]) => args?.queryKey);
}

function containsKey(keys: unknown[], expected: unknown) {
  return keys.some((key) => JSON.stringify(key) === JSON.stringify(expected));
}

describe('cacheInvalidation', () => {
  it('invalidates search root and affected domain when a search index job changes', async () => {
    const queryClient = fakeQueryClient();

    await invalidateAfterSearchIndexJobChanged(queryClient, { entity_type: 'recipe', entity_id: 'recipe-1' });

    expect(invalidatedKeys(queryClient)).toEqual([
      ['search-index-jobs'],
      ['search'],
      ['recipes'],
      ['recipe-discovery'],
      ['recipe-stats'],
      ['food-plan'],
      ['foods'],
      ['food-recommendations'],
      ['activity-logs'],
    ]);
  });

  it('invalidates meal, inventory and plan data after cooking a recipe', async () => {
    const queryClient = fakeQueryClient();

    await invalidateAfterRecipeCooked(queryClient);

    expect(invalidatedKeys(queryClient)).toEqual([
      ['inventory'],
      ['inventory', 'states'],
      ['inventory', 'overview'],
      ['inventory', 'operations'],
      ['recipes'],
      ['recipe-discovery'],
      ['recipe-stats'],
      ['foods'],
      ['food-recommendations'],
      ['meal-logs'],
      ['meal-logs', 'candidates'],
      ['meal-logs', 'insights'],
      ['food-plan'],
      ['shopping-list'],
      ['search'],
      ['search-index-jobs'],
      ['activity-logs'],
      ['activity-highlights'],
    ]);
  });

  it('invalidates inventory, meal, plan, search and recipe caches after reverting a recipe cook', async () => {
    const queryClient = fakeQueryClient();

    await invalidateAfterRecipeCookReverted(queryClient);

    expect(invalidatedKeys(queryClient)).toEqual([
      ['inventory'],
      ['inventory', 'states'],
      ['inventory', 'overview'],
      ['inventory', 'operations'],
      ['ingredients'],
      ['recipes'],
      ['recipe-discovery'],
      ['recipe-stats'],
      ['foods'],
      ['food-recommendations'],
      ['meal-logs'],
      ['meal-logs', 'candidates'],
      ['meal-logs', 'insights'],
      ['meal-logs', 'record-operations', true],
      ['food-plan'],
      ['shopping-list'],
      ['search'],
      ['search-index-jobs'],
      ['activity-logs'],
      ['activity-highlights'],
      ['ai-conversations'],
      ['ai-messages'],
      ['ai-conversation-revertible-operations'],
    ]);
  });

  it('invalidates the inventory overview root for food changes', async () => {
    const foodQueryClient = fakeQueryClient();
    await invalidateAfterFoodChanged(foodQueryClient);

    expect(invalidatedKeys(foodQueryClient)).toEqual([
      ['foods'],
      ['food-plan'],
      ['inventory'],
      ['inventory', 'overview'],
      ['inventory', 'operations'],
      ['recipe-discovery'],
      ['food-recommendations'],
      ['meal-logs', 'insights'],
      ['search'],
      ['activity-logs'],
      ['search-index-jobs'],
    ]);
  });

  it('waits for every inventory invalidation key before completing', async () => {
    const queryClient = fakeQueryClient();
    let resolveFourth: (() => void) | undefined;
    const fourth = new Promise<void>((resolve) => {
      resolveFourth = resolve;
    });
    let callIndex = 0;
    queryClient.invalidateQueries.mockImplementation(async () => {
      callIndex += 1;
      if (callIndex === 5) {
        await fourth;
      }
    });

    let settled = false;
    const pending = invalidateAfterInventoryChanged(queryClient).then(() => {
      settled = true;
    });

    await Promise.resolve();
    expect(settled).toBe(false);
    expect(invalidatedKeys(queryClient)).toEqual([
      ['inventory'],
      ['inventory', 'states'],
      ['inventory', 'overview'],
      ['inventory', 'operations'],
      ['foods'],
      ['recipes'],
      ['recipe-discovery'],
      ['food-recommendations'],
      ['search'],
      ['search-index-jobs'],
      ['activity-logs'],
      ['activity-highlights'],
    ]);

    resolveFourth?.();
    await pending;
    expect(settled).toBe(true);
  });

  it('invalidates the inventory overview root after inventory changes', async () => {
    const queryClient = fakeQueryClient();

    await invalidateAfterInventoryChanged(queryClient);

    expect(invalidatedKeys(queryClient)).toEqual([
      ['inventory'],
      ['inventory', 'states'],
      ['inventory', 'overview'],
      ['inventory', 'operations'],
      ['foods'],
      ['recipes'],
      ['recipe-discovery'],
      ['food-recommendations'],
      ['search'],
      ['search-index-jobs'],
      ['activity-logs'],
      ['activity-highlights'],
    ]);
  });

  it('invalidates active conversation contracts after an AI approval settles', async () => {
    const queryClient = fakeQueryClient();

    await invalidateAfterAiApprovalSettled(queryClient, 'conversation-1');

    expect(invalidatedKeys(queryClient)).toEqual([
      ['ai-messages', 'conversation-1'],
      ['ai-conversation-revertible-operations', 'conversation-1'],
      ['ai-conversations'],
      ['ai-quality-metrics'],
      ['ai-image-jobs'],
      ['ingredients'],
      ['inventory'],
      ['inventory', 'states'],
      ['inventory', 'overview'],
      ['inventory', 'operations'],
      ['recipes'],
      ['recipe-discovery'],
      ['recipe-stats'],
      ['shopping-list'],
      ['food-plan'],
      ['meal-logs'],
      ['meal-logs', 'candidates'],
      ['meal-logs', 'insights'],
      ['foods'],
      ['food-recommendations'],
      ['family-memories'],
      ['search'],
      ['search-index-jobs'],
      ['activity-logs'],
      ['activity-highlights'],
    ]);
  });

  it('invalidates target-specific data after an AI image job changes', async () => {
    const queryClient = fakeQueryClient();

    await invalidateAfterAiImageJobChanged(queryClient, { target_entity_type: 'family', target_entity_id: 'family-1' });

    expect(invalidatedKeys(queryClient)).toEqual([
      ['ai-image-jobs'],
      ['family'],
      ['auth', 'me'],
      ['food-recommendations'],
      ['recipe-discovery'],
      ['activity-logs'],
    ]);
  });

  it('invalidates inventory maintenance consumers after an inventory operation', async () => {
    const queryClient = fakeQueryClient();

    await invalidateAfterInventoryOperation(queryClient);

    expect(invalidatedKeys(queryClient)).toEqual([
      ['inventory'],
      ['inventory', 'states'],
      ['inventory', 'overview'],
      ['inventory', 'operations'],
      ['ingredients'],
      ['foods'],
      ['shopping-list'],
      ['food-plan'],
      ['food-recommendations'],
      ['recipes'],
      ['recipe-discovery'],
      ['search'],
      ['search-index-jobs'],
      ['activity-logs'],
      ['activity-highlights'],
    ]);
  });

  it.each([
    invalidateAfterInventoryOperation,
    invalidateAfterFoodPlanChanged,
    invalidateAfterRecipeCooked,
    invalidateAfterMealLogChanged,
    invalidateAfterMealRecorded,
  ])('invalidates the activity-highlight prefix for eligible outcomes', async (invalidate) => {
    const queryClient = fakeQueryClient();
    await invalidate(queryClient);
    expect(queryClient.invalidateQueries).toHaveBeenCalledWith({
      queryKey: queryKeys.activityHighlights,
    });
  });

  it('invalidates the activity-highlight prefix after inventory changes including disposal', async () => {
    const queryClient = fakeQueryClient();
    await invalidateAfterInventoryChanged(queryClient);
    expect(queryClient.invalidateQueries).toHaveBeenCalledWith({
      queryKey: queryKeys.activityHighlights,
    });
  });

  it('covers food plan detail under foodPlanRoot invalidation', async () => {
    const queryClient = fakeQueryClient();
    await invalidateAfterFoodPlanChanged(queryClient);
    expect(queryClient.invalidateQueries).toHaveBeenCalledWith({
      queryKey: queryKeys.foodPlanRoot,
    });
    expect(queryKeys.foodPlanDetail('plan-1').slice(0, 1)).toEqual(queryKeys.foodPlanRoot);
  });

  it('invalidates the activity-highlight prefix after member changes', async () => {
    const queryClient = fakeQueryClient();
    await invalidateAfterMemberChanged(queryClient);
    expect(queryClient.invalidateQueries).toHaveBeenCalledWith({
      queryKey: queryKeys.activityHighlights,
    });
  });

  it('invalidates the activity-highlight prefix after AI approval settles', async () => {
    const queryClient = fakeQueryClient();
    await invalidateAfterAiApprovalSettled(queryClient, 'conversation-1');
    expect(queryClient.invalidateQueries).toHaveBeenCalledWith({
      queryKey: queryKeys.activityHighlights,
    });
  });

  it('does not add highlight invalidation to ordinary shopping-list changes', async () => {
    const queryClient = fakeQueryClient();
    await invalidateAfterShoppingChanged(queryClient);
    expect(queryClient.invalidateQueries).not.toHaveBeenCalledWith({
      queryKey: queryKeys.activityHighlights,
    });
  });

  it('record invalidation refreshes food plans but excludes inventory', async () => {
    const queryClient = fakeQueryClient();
    await invalidateAfterMealRecorded(queryClient, { createdFood: true });
    const keys = invalidatedKeys(queryClient);

    expect(containsKey(keys, queryKeys.mealLogs)).toBe(true);
    expect(containsKey(keys, queryKeys.mealCandidatesRoot)).toBe(true);
    expect(containsKey(keys, queryKeys.mealInsights)).toBe(true);
    expect(containsKey(keys, queryKeys.mealRecordOperations(true))).toBe(true);
    expect(containsKey(keys, queryKeys.foods)).toBe(true);
    expect(containsKey(keys, queryKeys.foodRecommendations)).toBe(true);
    expect(containsKey(keys, queryKeys.activityLogs)).toBe(true);
    expect(containsKey(keys, queryKeys.activityHighlights)).toBe(true);
    expect(containsKey(keys, queryKeys.inventory)).toBe(false);
    expect(containsKey(keys, queryKeys.foodPlanRoot)).toBe(true);
  });

  it('record without created food skips foods invalidation', async () => {
    const queryClient = fakeQueryClient();
    await invalidateAfterMealRecorded(queryClient, { createdFood: false });
    const keys = invalidatedKeys(queryClient);

    expect(containsKey(keys, queryKeys.mealLogs)).toBe(true);
    expect(containsKey(keys, queryKeys.mealCandidatesRoot)).toBe(true);
    expect(containsKey(keys, queryKeys.mealInsights)).toBe(true);
    expect(containsKey(keys, queryKeys.foods)).toBe(false);
    expect(containsKey(keys, queryKeys.inventory)).toBe(false);
    expect(containsKey(keys, queryKeys.foodPlanRoot)).toBe(true);
  });

  it('composition and rating invalidate meal candidates and insights without inventory or plan', async () => {
    const queryClient = fakeQueryClient();
    await invalidateAfterMealCompositionChanged(queryClient);
    const keys = invalidatedKeys(queryClient);

    expect(containsKey(keys, queryKeys.mealLogs)).toBe(true);
    expect(containsKey(keys, queryKeys.mealCandidatesRoot)).toBe(true);
    expect(containsKey(keys, queryKeys.mealInsights)).toBe(true);
    expect(containsKey(keys, queryKeys.foodRecommendations)).toBe(true);
    expect(containsKey(keys, queryKeys.activityLogs)).toBe(true);
    expect(containsKey(keys, queryKeys.activityHighlights)).toBe(true);
    expect(containsKey(keys, queryKeys.inventory)).toBe(false);
    expect(containsKey(keys, queryKeys.foodPlanRoot)).toBe(false);
  });

  it('revert with removed food invalidates foods and restored plans but not inventory', async () => {
    const withFood = fakeQueryClient();
    await invalidateAfterMealRecordReverted(withFood, { removedFood: true });
    const withFoodKeys = invalidatedKeys(withFood);

    expect(containsKey(withFoodKeys, queryKeys.mealLogs)).toBe(true);
    expect(containsKey(withFoodKeys, queryKeys.mealCandidatesRoot)).toBe(true);
    expect(containsKey(withFoodKeys, queryKeys.mealInsights)).toBe(true);
    expect(containsKey(withFoodKeys, queryKeys.mealRecordOperations(true))).toBe(true);
    expect(containsKey(withFoodKeys, queryKeys.foods)).toBe(true);
    expect(containsKey(withFoodKeys, queryKeys.inventory)).toBe(false);
    expect(containsKey(withFoodKeys, queryKeys.foodPlanRoot)).toBe(true);

    const withoutFood = fakeQueryClient();
    await invalidateAfterMealRecordReverted(withoutFood, { removedFood: false });
    const withoutFoodKeys = invalidatedKeys(withoutFood);
    expect(containsKey(withoutFoodKeys, queryKeys.mealLogs)).toBe(true);
    expect(containsKey(withoutFoodKeys, queryKeys.foods)).toBe(false);
  });

  it('food name or cover changes invalidate meal insights', async () => {
    const queryClient = fakeQueryClient();
    await invalidateAfterFoodChanged(queryClient);
    const keys = invalidatedKeys(queryClient);
    expect(containsKey(keys, queryKeys.mealInsights)).toBe(true);
    expect(containsKey(keys, queryKeys.foods)).toBe(true);
  });

  it('recipe cook invalidates candidates and insights plus real domain keys', async () => {
    const queryClient = fakeQueryClient();
    await invalidateAfterRecipeCooked(queryClient);
    const keys = invalidatedKeys(queryClient);

    expect(containsKey(keys, queryKeys.mealLogs)).toBe(true);
    expect(containsKey(keys, queryKeys.mealCandidatesRoot)).toBe(true);
    expect(containsKey(keys, queryKeys.mealInsights)).toBe(true);
    expect(containsKey(keys, queryKeys.inventory)).toBe(true);
    expect(containsKey(keys, queryKeys.inventoryOperations)).toBe(true);
    expect(containsKey(keys, queryKeys.foodPlanRoot)).toBe(true);
    expect(containsKey(keys, queryKeys.recipes)).toBe(true);
  });

  it('record with stock deduction invalidates inventory, overview, operations, foods, and recipes', async () => {
    const queryClient = fakeQueryClient();
    await invalidateAfterMealRecorded(queryClient, { createdFood: false, deductedStock: true });
    const keys = invalidatedKeys(queryClient);

    expect(containsKey(keys, queryKeys.foods)).toBe(true);
    expect(containsKey(keys, queryKeys.inventory)).toBe(true);
    expect(containsKey(keys, queryKeys.inventoryOverviewRoot)).toBe(true);
    expect(containsKey(keys, queryKeys.inventoryOperations)).toBe(true);
    expect(containsKey(keys, queryKeys.recipes)).toBe(true);
  });

  it('revert with stock rollback invalidates inventory, overview, operations, foods, and recipes', async () => {
    const queryClient = fakeQueryClient();
    await invalidateAfterMealRecordReverted(queryClient, { removedFood: false, revertedStock: true });
    const keys = invalidatedKeys(queryClient);

    expect(containsKey(keys, queryKeys.foods)).toBe(true);
    expect(containsKey(keys, queryKeys.inventory)).toBe(true);
    expect(containsKey(keys, queryKeys.inventoryOverviewRoot)).toBe(true);
    expect(containsKey(keys, queryKeys.inventoryOperations)).toBe(true);
    expect(containsKey(keys, queryKeys.recipes)).toBe(true);
  });

  it('plan completion with stock deduction invalidates inventory, foods, and recipes', async () => {
    const queryClient = fakeQueryClient();
    await invalidateAfterFoodPlanCompleted(queryClient, { deductedStock: true });
    const keys = invalidatedKeys(queryClient);

    expect(containsKey(keys, queryKeys.foods)).toBe(true);
    expect(containsKey(keys, queryKeys.ingredients)).toBe(true);
    expect(containsKey(keys, queryKeys.inventory)).toBe(true);
    expect(containsKey(keys, queryKeys.inventoryOverviewRoot)).toBe(true);
    expect(containsKey(keys, queryKeys.inventoryOperations)).toBe(true);
    expect(containsKey(keys, queryKeys.recipes)).toBe(true);
    expect(containsKey(keys, queryKeys.recipeDiscovery)).toBe(true);
    expect(containsKey(keys, queryKeys.searchRoot)).toBe(true);
  });

  it('plan completion invalidates candidates and insights plus plan domain keys', async () => {
    const queryClient = fakeQueryClient();
    await invalidateAfterFoodPlanCompleted(queryClient);
    const keys = invalidatedKeys(queryClient);

    expect(containsKey(keys, queryKeys.mealLogs)).toBe(true);
    expect(containsKey(keys, queryKeys.mealCandidatesRoot)).toBe(true);
    expect(containsKey(keys, queryKeys.mealInsights)).toBe(true);
    expect(containsKey(keys, queryKeys.foodPlanRoot)).toBe(true);
    expect(containsKey(keys, queryKeys.foodRecommendations)).toBe(true);
    expect(containsKey(keys, queryKeys.activityHighlights)).toBe(true);
    expect(containsKey(keys, queryKeys.inventory)).toBe(false);
  });

  it('AI approval invalidates meal candidates and insights with real domain keys', async () => {
    const queryClient = fakeQueryClient();
    await invalidateAfterAiApprovalSettled(queryClient, 'conversation-1');
    const keys = invalidatedKeys(queryClient);

    expect(containsKey(keys, queryKeys.mealLogs)).toBe(true);
    expect(containsKey(keys, queryKeys.mealCandidatesRoot)).toBe(true);
    expect(containsKey(keys, queryKeys.mealInsights)).toBe(true);
    expect(containsKey(keys, queryKeys.inventory)).toBe(true);
    expect(containsKey(keys, queryKeys.inventoryOperations)).toBe(true);
    expect(containsKey(keys, queryKeys.foodPlanRoot)).toBe(true);
  });

  it('invalidates settings, usage and safe AI status only for the changed family', async () => {
    const queryClient = fakeQueryClient();

    await invalidateAfterFamilyModelSettingsChanged(queryClient, 'family-a');

    expect(invalidatedKeys(queryClient)).toEqual([
      queryKeys.familyModelSettingsRoot('family-a'),
      queryKeys.modelUsageRoot('family-a'),
      queryKeys.aiStatus('family-a'),
    ]);
    expect(invalidatedKeys(queryClient)).not.toContainEqual(queryKeys.familyModelSettingsRoot('family-b'));
    expect(invalidatedKeys(queryClient)).not.toContainEqual(queryKeys.foods);
  });

  it('keeps search replacement invalidation within the current family settings cache', async () => {
    const queryClient = fakeQueryClient();

    await invalidateAfterFamilySearchReplacementChanged(queryClient, 'family-a');

    expect(invalidatedKeys(queryClient)).toEqual([
      queryKeys.familySearchProfile('family-a'),
      queryKeys.familySearchReplacementCurrent('family-a'),
      queryKeys.familyModelSettings('family-a'),
      queryKeys.searchRoot,
      queryKeys.searchIndexJobs,
      queryKeys.aiStatus('family-a'),
    ]);
    expect(invalidatedKeys(queryClient)).not.toContainEqual(queryKeys.familyModelSettings('family-b'));
  });

  it('invalidates only AI conversation data for policy no-change scopes', async () => {
    const queryClient = fakeQueryClient();

    await invalidateAfterAiOperationSettled(queryClient, {
      conversationId: 'conversation-1',
      cacheScopes: ['ai_conversation'],
    });

    expect(invalidatedKeys(queryClient)).toEqual([
      queryKeys.aiMessages('conversation-1'),
      queryKeys.aiConversationRevertibleOperations('conversation-1'),
      queryKeys.aiConversations,
      queryKeys.aiQualityMetrics,
    ]);
    expect(invalidatedKeys(queryClient)).not.toContainEqual(queryKeys.foods);
    expect(invalidatedKeys(queryClient)).not.toContainEqual(queryKeys.mealLogs);
  });

  it.each([
    ['food', queryKeys.foods],
    ['recipe', queryKeys.recipes],
    ['meal_log', queryKeys.mealLogs],
    ['meal_plan', queryKeys.foodPlanRoot],
    ['shopping_list', queryKeys.shoppingList],
    ['inventory', queryKeys.inventoryOperations],
  ] as const)('maps the %s server scope without losing the supplied AI refresh', async (scope, businessKey) => {
    const queryClient = fakeQueryClient();

    await invalidateAfterAiOperationSettled(queryClient, {
      conversationId: 'conversation-1',
      cacheScopes: [scope, 'ai_conversation'],
    });

    const keys = invalidatedKeys(queryClient);
    expect(containsKey(keys, businessKey)).toBe(true);
    expect(containsKey(keys, queryKeys.aiMessages('conversation-1'))).toBe(true);
    expect(containsKey(keys, queryKeys.aiConversations)).toBe(true);
    expect(containsKey(keys, queryKeys.aiQualityMetrics)).toBe(true);
  });

  it('deduplicates repeated server scopes and reuses the complete inventory-operation invalidation', async () => {
    const queryClient = fakeQueryClient();

    await invalidateAfterAiOperationSettled(queryClient, {
      conversationId: 'conversation-1',
      cacheScopes: ['inventory', 'inventory'],
    });

    expect(invalidatedKeys(queryClient)).toEqual([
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
      queryKeys.aiImageJobs,
    ]);
  });

  it('ignores unknown runtime scopes without aborting valid invalidations', async () => {
    const queryClient = fakeQueryClient();

    await invalidateAfterAiOperationSettled(queryClient, {
      conversationId: 'conversation-1',
      cacheScopes: ['unknown_scope' as never, 'recipe', 'ai_conversation'],
    });

    const keys = invalidatedKeys(queryClient);
    expect(containsKey(keys, queryKeys.recipes)).toBe(true);
    expect(containsKey(keys, queryKeys.recipeDiscovery)).toBe(true);
    expect(containsKey(keys, queryKeys.recipeStats)).toBe(true);
    expect(containsKey(keys, queryKeys.aiMessages('conversation-1'))).toBe(true);
    expect(containsKey(keys, queryKeys.aiConversationRevertibleOperations('conversation-1'))).toBe(true);
  });

  it('invalidates domain lists, search root, and activity logs after soft-archiving food, ingredient, or recipe', async () => {
    const foodClient = fakeQueryClient();
    await invalidateAfterFoodArchived(foodClient);
    expect(invalidatedKeys(foodClient)).toEqual([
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

    const ingredientClient = fakeQueryClient();
    await invalidateAfterIngredientArchived(ingredientClient);
    expect(invalidatedKeys(ingredientClient)).toEqual([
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

    const recipeClient = fakeQueryClient();
    await invalidateAfterRecipeArchived(recipeClient);
    expect(invalidatedKeys(recipeClient)).toEqual([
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
  });

  it('closes cross-domain invalidation gaps across ingredient, recipe, plan, and meal stock flows', async () => {
    const ingredientClient = fakeQueryClient();
    await invalidateAfterIngredientChanged(ingredientClient);
    const ingredientKeys = invalidatedKeys(ingredientClient);
    expect(containsKey(ingredientKeys, queryKeys.inventory)).toBe(true);
    expect(containsKey(ingredientKeys, queryKeys.inventoryStates)).toBe(true);
    expect(containsKey(ingredientKeys, queryKeys.inventoryOverviewRoot)).toBe(true);
    expect(containsKey(ingredientKeys, queryKeys.recipes)).toBe(true);
    expect(containsKey(ingredientKeys, queryKeys.recipeDiscovery)).toBe(true);
    expect(containsKey(ingredientKeys, queryKeys.foodRecommendations)).toBe(true);
    expect(containsKey(ingredientKeys, queryKeys.searchRoot)).toBe(true);

    const recipeClient = fakeQueryClient();
    await invalidateAfterRecipeChanged(recipeClient);
    const recipeKeys = invalidatedKeys(recipeClient);
    expect(containsKey(recipeKeys, queryKeys.foodPlanRoot)).toBe(true);
    expect(containsKey(recipeKeys, queryKeys.searchRoot)).toBe(true);

    const deletedRecipeClient = fakeQueryClient();
    await invalidateAfterRecipeDeleted(deletedRecipeClient);
    const deletedRecipeKeys = invalidatedKeys(deletedRecipeClient);
    expect(containsKey(deletedRecipeKeys, queryKeys.foodPlanRoot)).toBe(true);
    expect(containsKey(deletedRecipeKeys, queryKeys.mealInsights)).toBe(true);
    expect(containsKey(deletedRecipeKeys, queryKeys.searchRoot)).toBe(true);

    const planClient = fakeQueryClient();
    await invalidateAfterFoodPlanChanged(planClient);
    const planKeys = invalidatedKeys(planClient);
    expect(containsKey(planKeys, queryKeys.foodRecommendations)).toBe(true);
    expect(containsKey(planKeys, queryKeys.searchRoot)).toBe(true);

    const recordWithFoodClient = fakeQueryClient();
    await invalidateAfterMealRecorded(recordWithFoodClient, { createdFood: true, deductedStock: false });
    expect(containsKey(invalidatedKeys(recordWithFoodClient), queryKeys.searchRoot)).toBe(true);

    const recordWithStockClient = fakeQueryClient();
    await invalidateAfterMealRecorded(recordWithStockClient, { createdFood: false, deductedStock: true });
    expect(containsKey(invalidatedKeys(recordWithStockClient), queryKeys.inventoryStates)).toBe(true);
    expect(containsKey(invalidatedKeys(recordWithStockClient), queryKeys.searchRoot)).toBe(true);

    const revertWithFoodClient = fakeQueryClient();
    await invalidateAfterMealRecordReverted(revertWithFoodClient, { removedFood: true, revertedStock: false });
    expect(containsKey(invalidatedKeys(revertWithFoodClient), queryKeys.searchRoot)).toBe(true);

    const revertWithStockClient = fakeQueryClient();
    await invalidateAfterMealRecordReverted(revertWithStockClient, { removedFood: false, revertedStock: true });
    expect(containsKey(invalidatedKeys(revertWithStockClient), queryKeys.inventoryStates)).toBe(true);
    expect(containsKey(invalidatedKeys(revertWithStockClient), queryKeys.searchRoot)).toBe(true);
  });

  it('wakes searchIndexJobs and aiImageJobs on search- and image-producing writes without double-invalidating on job completion', async () => {
    const createdClient = fakeQueryClient();
    await invalidateAfterMealRecorded(createdClient, { createdFood: false });
    expect(containsKey(invalidatedKeys(createdClient), queryKeys.searchIndexJobs)).toBe(true);

    const removedClient = fakeQueryClient();
    await invalidateAfterMealRecordReverted(removedClient, { removedFood: false });
    expect(containsKey(invalidatedKeys(removedClient), queryKeys.searchIndexJobs)).toBe(true);

    const planClient = fakeQueryClient();
    await invalidateAfterFoodPlanChanged(planClient);
    expect(containsKey(invalidatedKeys(planClient), queryKeys.searchIndexJobs)).toBe(true);

    const planCompleteClient = fakeQueryClient();
    await invalidateAfterFoodPlanCompleted(planCompleteClient);
    expect(containsKey(invalidatedKeys(planCompleteClient), queryKeys.searchIndexJobs)).toBe(true);

    const aiFoodOpClient = fakeQueryClient();
    await invalidateAfterAiOperationSettled(aiFoodOpClient, {
      conversationId: 'conv-1',
      cacheScopes: ['food', 'recipe', 'inventory'],
    });
    const aiImageCalls = invalidatedKeys(aiFoodOpClient).filter(
      (key) => JSON.stringify(key) === JSON.stringify(queryKeys.aiImageJobs),
    );
    expect(aiImageCalls).toHaveLength(1);

    const aiPlanOpClient = fakeQueryClient();
    await invalidateAfterAiOperationSettled(aiPlanOpClient, {
      conversationId: 'conv-1',
      cacheScopes: ['meal_plan', 'ai_conversation'],
    });
    expect(containsKey(invalidatedKeys(aiPlanOpClient), queryKeys.aiImageJobs)).toBe(false);

    const jobDoneClient = fakeQueryClient();
    await invalidateAfterSearchIndexJobChanged(jobDoneClient, { entity_type: 'food', entity_id: 'food-1' });
    const searchJobCalls = invalidatedKeys(jobDoneClient).filter(
      (key) => JSON.stringify(key) === JSON.stringify(queryKeys.searchIndexJobs),
    );
    expect(searchJobCalls).toHaveLength(1);
  });
});
