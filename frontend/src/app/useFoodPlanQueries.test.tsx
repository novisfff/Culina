// @vitest-environment jsdom

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import type { FoodPlanItem } from '../api/types';
import { useFoodPlanQueries } from './useFoodPlanQueries';

function makePlanItem(id: string, foodName: string): FoodPlanItem {
  return {
    id,
    family_id: id.startsWith('a') ? 'family-a' : 'family-b',
    food_id: `food-${id}`,
    food_name: foodName,
    food_type: 'selfMade',
    recipe_id: null,
    planned_date: '2026-06-01',
    meal_type: 'dinner',
    status: 'planned',
    servings: 1,
    notes: '',
    row_version: 1,
    created_at: '2026-06-01T00:00:00Z',
    updated_at: '2026-06-01T00:00:00Z',
  } as unknown as FoodPlanItem;
}

describe('useFoodPlanQueries family-scoped placeholderData', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('keeps previous week data within the same family but clears placeholder data across family switch and logout->login', async () => {
    let resolveNextWeek: ((items: FoodPlanItem[]) => void) | undefined;
    let resolveFamilyB: ((items: FoodPlanItem[]) => void) | undefined;
    const getFoodPlanSpy = vi
      .spyOn(api, 'getFoodPlan')
      .mockResolvedValueOnce([makePlanItem('a-1', '家庭A晚餐')])
      .mockImplementationOnce(
        () =>
          new Promise<FoodPlanItem[]>((resolve) => {
            resolveNextWeek = resolve;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise<FoodPlanItem[]>((resolve) => {
            resolveFamilyB = resolve;
          }),
      );

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );

    const { result, rerender, unmount } = renderHook(
      (props: {
        isAuthenticated: boolean;
        enabled: boolean;
        familyId: string | null;
        weekRange: { start: string; end: string };
      }) =>
        useFoodPlanQueries({
          isAuthenticated: props.isAuthenticated,
          enabled: props.enabled,
          needsDetail: false,
          needsScenes: false,
          needsRecommendations: false,
          weekRange: props.weekRange,
          planDetailId: null,
          familyId: props.familyId,
        }),
      {
        wrapper,
        initialProps: {
          isAuthenticated: true,
          enabled: true,
          familyId: 'family-a' as string | null,
          weekRange: { start: '2026-06-01', end: '2026-06-07' },
        },
      },
    );

    await waitFor(() => expect(result.current.foodPlanQuery.data).toHaveLength(1));
    expect(result.current.foodPlanQuery.data?.[0]?.food_name).toBe('家庭A晚餐');

    // Same-family week change preserves previous data smoothly while loading next week.
    rerender({
      isAuthenticated: true,
      enabled: true,
      familyId: 'family-a',
      weekRange: { start: '2026-06-08', end: '2026-06-14' },
    });
    expect(result.current.foodPlanQuery.data?.[0]?.food_name).toBe('家庭A晚餐');
    expect(result.current.foodPlanQuery.isPlaceholderData).toBe(true);

    resolveNextWeek?.([makePlanItem('a-2', '家庭A下周晚餐')]);
    await waitFor(() => expect(result.current.foodPlanQuery.data?.[0]?.food_name).toBe('家庭A下周晚餐'));
    expect(result.current.foodPlanQuery.isPlaceholderData).toBe(false);

    // Logout clears cache and must not retain Family A's placeholder data on the mounted observer.
    queryClient.clear();
    rerender({
      isAuthenticated: false,
      enabled: false,
      familyId: null,
      weekRange: { start: '2026-06-08', end: '2026-06-14' },
    });
    expect(result.current.foodPlanQuery.data).toBeUndefined();

    // Logging into Family B with enabled: false (e.g. Home tab) must stay undefined.
    rerender({
      isAuthenticated: true,
      enabled: false,
      familyId: 'family-b',
      weekRange: { start: '2026-06-08', end: '2026-06-14' },
    });
    expect(result.current.foodPlanQuery.data).toBeUndefined();

    // Enabling Family B while fetch is pending must stay undefined (isLoading: true) and never leak Family A.
    rerender({
      isAuthenticated: true,
      enabled: true,
      familyId: 'family-b',
      weekRange: { start: '2026-06-08', end: '2026-06-14' },
    });
    expect(result.current.foodPlanQuery.data).toBeUndefined();
    expect(result.current.foodPlanQuery.isLoading).toBe(true);
    expect(getFoodPlanSpy).toHaveBeenCalledTimes(3);

    resolveFamilyB?.([makePlanItem('b-1', '家庭B晚餐')]);
    await waitFor(() => expect(result.current.foodPlanQuery.data?.[0]?.food_name).toBe('家庭B晚餐'));

    unmount();
    queryClient.clear();
  });

  it('drops placeholder data immediately on direct family switch while Family B fetch is pending', async () => {
    let resolveFamilyB: ((items: FoodPlanItem[]) => void) | undefined;
    vi.spyOn(api, 'getFoodPlan')
      .mockResolvedValueOnce([makePlanItem('a-1', '家庭A晚餐')])
      .mockImplementationOnce(
        () =>
          new Promise<FoodPlanItem[]>((resolve) => {
            resolveFamilyB = resolve;
          }),
      );

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );

    const { result, rerender, unmount } = renderHook(
      (props: { familyId: string }) =>
        useFoodPlanQueries({
          isAuthenticated: true,
          enabled: true,
          needsDetail: false,
          needsScenes: false,
          needsRecommendations: false,
          weekRange: { start: '2026-06-01', end: '2026-06-07' },
          planDetailId: null,
          familyId: props.familyId,
        }),
      { wrapper, initialProps: { familyId: 'family-a' } },
    );

    await waitFor(() => expect(result.current.foodPlanQuery.data?.[0]?.food_name).toBe('家庭A晚餐'));

    queryClient.clear();
    rerender({ familyId: 'family-b' });
    expect(result.current.foodPlanQuery.data).toBeUndefined();
    expect(result.current.foodPlanQuery.isLoading).toBe(true);

    resolveFamilyB?.([makePlanItem('b-1', '家庭B晚餐')]);
    await waitFor(() => expect(result.current.foodPlanQuery.data?.[0]?.food_name).toBe('家庭B晚餐'));

    unmount();
    queryClient.clear();
  });
});
