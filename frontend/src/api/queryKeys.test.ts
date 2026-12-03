import { QueryClient } from '@tanstack/react-query';
import { describe, expect, it } from 'vitest';
import {
  extractQueryKeyFamilyId,
  isQueryKeyFromOtherFamily,
  keepPreviousDataForFamily,
  queryKeys,
  scopeFamilyQueryKey,
} from './queryKeys';

describe('queryKeys', () => {
  it('normalizes search-oriented keys', () => {
    expect(queryKeys.ingredientSearch('  番茄  ')).toEqual(['ingredients', 'search', '番茄']);
    expect(queryKeys.foodPlan('2026-06-01', '2026-06-07', ' 晚餐 ')).toEqual([
      'food-plan',
      '2026-06-01',
      '2026-06-07',
      '晚餐',
    ]);
    expect(queryKeys.inventoryOverviewRoot).toEqual(['inventory', 'overview']);
    expect(queryKeys.inventoryStates).toEqual(['inventory', 'states']);
    expect(queryKeys.inventoryReconciliation('suggested')).toEqual(['inventory', 'reconciliation', 'suggested', '']);
    expect(queryKeys.inventoryReconciliation('refrigerated', '冷藏')).toEqual([
      'inventory',
      'reconciliation',
      'refrigerated',
      '冷藏',
    ]);
    expect(queryKeys.inventoryOperations).toEqual(['inventory', 'operations']);
    expect(queryKeys.inventoryOperationList(20)).toEqual(['inventory', 'operations', 'list', 20]);
    expect(queryKeys.inventoryOperationDetail('op-1')).toEqual(['inventory', 'operations', 'detail', 'op-1']);
    expect(queryKeys.inventoryOverview('food', ' 酸奶 ')).toEqual(['inventory', 'overview', 'food', '酸奶']);
    expect(queryKeys.activityLogList({ family_id: 'fam-1', actor_id: 'user-1', limit: 50, offset: 0 })).toEqual([
      'activity-logs',
      'fam-1',
      '',
      '',
      'user-1',
      '',
      '',
      50,
      0,
    ]);
  });

  it('sorts global search scopes without mutating the input', () => {
    const scopes = ['recipe', 'ingredient', 'food'] as const;

    expect(queryKeys.search(' 番茄 ', scopes, 10, 5)).toEqual([
      'search',
      '番茄',
      'food,ingredient,recipe',
      10,
      5,
    ]);
    expect(scopes).toEqual(['recipe', 'ingredient', 'food']);
  });

  it('keeps highlight limits and audit logs in separate caches', () => {
    expect(queryKeys.activityHighlights).toEqual(['activity-highlights']);
    expect(queryKeys.activityHighlightList(5)).toEqual(['activity-highlights', 'list', 5]);
    expect(queryKeys.activityHighlightList(3)).not.toEqual(queryKeys.activityHighlightList(5));
    expect(queryKeys.activityHighlightList(5)).not.toEqual(queryKeys.activityLogs);
  });

  it('nests food plan detail under the FoodPlan root', () => {
    expect(queryKeys.foodPlanDetail('plan-1')).toEqual(['food-plan', 'detail', 'plan-1']);
    expect(queryKeys.foodPlanDetail('plan-1')[0]).toBe(queryKeys.foodPlanRoot[0]);
  });

  it('centralizes meal candidate, record-operation and insight keys', () => {
    expect(queryKeys.mealLogs).toEqual(['meal-logs']);
    expect(queryKeys.mealLogDetail('meal-55')).toEqual(['meal-logs', 'detail', 'meal-55']);
    expect(queryKeys.mealLogDetail('meal-55')[0]).toBe(queryKeys.mealLogs[0]);
    expect(queryKeys.mealCandidatesRoot).toEqual(['meal-logs', 'candidates']);
    expect(queryKeys.mealCandidates('2026-07-15', 'dinner')).toEqual([
      'meal-logs',
      'candidates',
      '2026-07-15',
      'dinner',
    ]);
    expect(queryKeys.mealCandidates('2026-07-15', 'dinner')[0]).toBe(queryKeys.mealCandidatesRoot[0]);
    expect(queryKeys.mealCandidates('2026-07-15', 'dinner').slice(0, 2)).toEqual(
      queryKeys.mealCandidatesRoot,
    );
    expect(queryKeys.mealRecordOperations(true)).toEqual(['meal-logs', 'record-operations', true]);
    expect(queryKeys.mealRecordOperations(false)).toEqual(['meal-logs', 'record-operations', false]);
    expect(queryKeys.mealInsights).toEqual(['meal-logs', 'insights']);
  });

  it('isolates model usage caches by family, scope, period and grouping', () => {
    const familyAOverview = queryKeys.modelUsageOverview('family-a', 'family', '2026-07');
    const familyBOverview = queryKeys.modelUsageOverview('family-b', 'family', '2026-07');
    const personalOverview = queryKeys.modelUsageOverview('family-a', 'me', '2026-07');
    const capabilityBreakdown = queryKeys.modelUsageBreakdown(
      'family-a',
      'family',
      '2026-07',
      'capability',
    );
    const meterBreakdown = queryKeys.modelUsageBreakdown('family-a', 'family', '2026-07', 'meter');

    expect(queryKeys.modelUsageRoot('family-a')).toEqual(['model-usage', 'family-a']);
    expect(familyAOverview).toEqual(['model-usage', 'family-a', 'overview', 'family', '2026-07']);
    expect(familyBOverview).not.toEqual(familyAOverview);
    expect(personalOverview).not.toEqual(familyAOverview);
    expect(capabilityBreakdown).not.toEqual(meterBreakdown);
  });

  it('scopes every family model settings key by family', () => {
    expect(queryKeys.familyModelSettingsRoot('family-a')).toEqual(['family-model-settings', 'family-a']);
    expect(queryKeys.familyModelSettings('family-a')).toEqual([
      'family-model-settings',
      'family-a',
      'settings',
    ]);
    expect(queryKeys.familyModelSettingsDraft('family-a')).toEqual([
      'family-model-settings',
      'family-a',
      'draft',
    ]);
    expect(queryKeys.familyModelPriceVersions('family-a')).toEqual([
      'family-model-settings',
      'family-a',
      'prices',
    ]);
    expect(queryKeys.familyProviderModels('family-a', 'profile-a')).toEqual([
      'family-model-settings',
      'family-a',
      'providers',
      'profile-a',
      'models',
    ]);
    expect(queryKeys.familySearchProfile('family-a')).toEqual([
      'family-model-settings',
      'family-a',
      'search',
    ]);
    expect(queryKeys.familyModelSettingsRoot('family-a')).not.toEqual(
      queryKeys.familyModelSettingsRoot('family-b'),
    );
    expect(queryKeys.familyProviderModels('family-a', 'profile-a')).not.toEqual(
      queryKeys.familyProviderModels('family-b', 'profile-a'),
    );
    expect(queryKeys.aiStatus('family-a')).toEqual(['ai-status', 'family-a']);
    expect(queryKeys.aiStatus('family-a')).not.toEqual(queryKeys.aiStatus('family-b'));
  });

  it('scopes family query keys at the leaf while preserving TanStack Query prefix matching', async () => {
    const familyAFoods = scopeFamilyQueryKey('family-a', queryKeys.foods);
    const familyBFoods = scopeFamilyQueryKey('family-b', queryKeys.foods);
    const familyAMealLogs = scopeFamilyQueryKey(' family-a ', queryKeys.mealLogs);
    const familyAShopping = scopeFamilyQueryKey('family-a', queryKeys.shoppingList);

    expect(familyAFoods).toEqual(['foods', { familyId: 'family-a' }]);
    expect(familyBFoods).toEqual(['foods', { familyId: 'family-b' }]);
    expect(familyAFoods).not.toEqual(familyBFoods);
    expect(scopeFamilyQueryKey(null, queryKeys.foods)).toEqual(queryKeys.foods);
    expect(scopeFamilyQueryKey('   ', queryKeys.foods)).toEqual(queryKeys.foods);
    expect(scopeFamilyQueryKey('family-a', familyAFoods)).toEqual(familyAFoods);

    expect(isQueryKeyFromOtherFamily(familyAFoods, 'family-b')).toBe(true);
    expect(isQueryKeyFromOtherFamily(familyBFoods, 'family-b')).toBe(false);
    expect(isQueryKeyFromOtherFamily(queryKeys.authMe, 'family-b')).toBe(false);
    expect(isQueryKeyFromOtherFamily(queryKeys.aiStatus('family-a'), 'family-b')).toBe(true);
    expect(isQueryKeyFromOtherFamily(queryKeys.familyModelSettings('family-a'), 'family-b')).toBe(true);
    expect(isQueryKeyFromOtherFamily(queryKeys.modelUsageOverview('family-a', 'family', '2026-07'), 'family-b')).toBe(true);
    expect(isQueryKeyFromOtherFamily(queryKeys.activityLogList({ family_id: 'family-a' }), 'family-b')).toBe(true);
    expect(isQueryKeyFromOtherFamily(queryKeys.activityLogList({ family_id: 'family-b' }), 'family-b')).toBe(false);

    const queryClient = new QueryClient();
    queryClient.setQueryDefaults(queryKeys.mealLogs, { structuralSharing: false });
    queryClient.setQueryDefaults(queryKeys.shoppingList, { structuralSharing: false });

    expect(queryClient.getQueryDefaults(familyAMealLogs).structuralSharing).toBe(false);
    expect(queryClient.getQueryDefaults(familyAShopping).structuralSharing).toBe(false);

    queryClient.setQueryData(familyAFoods, ['dish-a']);
    queryClient.setQueryData(familyBFoods, ['dish-b']);
    expect(queryClient.getQueryData(familyAFoods)).toEqual(['dish-a']);
    expect(queryClient.getQueryData(familyBFoods)).toEqual(['dish-b']);

    await queryClient.invalidateQueries({ queryKey: queryKeys.foods });
    expect(queryClient.getQueryState(familyAFoods)?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(familyBFoods)?.isInvalidated).toBe(true);
    queryClient.clear();
  });

  it('keeps previous placeholder data only within the same family scope', () => {
    const familyAQuery = { queryKey: scopeFamilyQueryKey('family-a', queryKeys.foodPlan('2026-06-01', '2026-06-07')) };
    const unscopedQuery = { queryKey: queryKeys.foodPlan('2026-06-01', '2026-06-07') };
    const activityFamilyAQuery = { queryKey: queryKeys.activityLogList({ family_id: 'family-a' }) };
    const payload = [{ id: 'plan-a' }];

    expect(extractQueryKeyFamilyId(familyAQuery.queryKey)).toBe('family-a');
    expect(extractQueryKeyFamilyId(activityFamilyAQuery.queryKey)).toBe('family-a');
    expect(extractQueryKeyFamilyId(unscopedQuery.queryKey)).toBeNull();

    expect(keepPreviousDataForFamily('family-a')(payload, familyAQuery)).toBe(payload);
    expect(keepPreviousDataForFamily('family-a')(payload, activityFamilyAQuery)).toBe(payload);
    expect(keepPreviousDataForFamily('family-b')(payload, familyAQuery)).toBeUndefined();
    expect(keepPreviousDataForFamily('family-b')(payload, activityFamilyAQuery)).toBeUndefined();
    expect(keepPreviousDataForFamily(null)(payload, familyAQuery)).toBeUndefined();
    expect(keepPreviousDataForFamily('family-b')(payload, unscopedQuery)).toBeUndefined();
    expect(keepPreviousDataForFamily(null)(payload, unscopedQuery)).toBe(payload);
  });
});
