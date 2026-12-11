import { describe, expect, it } from 'vitest';
import { initialNavigationState, type AppNavigationState } from './appNavigationModel';
import { decodeUrlToNavigation, encodeNavigationToUrl } from './appUrlCodec';

function splitUrl(url: string): [string, string] {
  const idx = url.indexOf('?');
  if (idx < 0) return [url, ''];
  return [url.slice(0, idx), url.slice(idx)];
}

describe('appUrlCodec', () => {
  it('round-trips all primary tabs and family subviews', () => {
    const cases: Array<{ url: string; state: AppNavigationState }> = [
      { url: '/', state: initialNavigationState },
      {
        url: '/eat',
        state: {
          ...initialNavigationState,
          primaryTab: 'eat',
          eat: { baseView: 'discover', task: null, discoverSection: 'all' },
        },
      },
      {
        url: '/eat?section=selfMade',
        state: {
          ...initialNavigationState,
          primaryTab: 'eat',
          eat: { baseView: 'discover', task: null, discoverSection: 'selfMade' },
        },
      },
      {
        url: '/eat/history',
        state: {
          ...initialNavigationState,
          primaryTab: 'eat',
          eat: { baseView: 'history', task: null, discoverSection: 'all' },
        },
      },
      {
        url: '/ingredients',
        state: { ...initialNavigationState, primaryTab: 'ingredients' },
      },
      {
        url: '/ai',
        state: { ...initialNavigationState, primaryTab: 'ai' },
      },
      {
        url: '/ai/conv-42',
        state: {
          ...initialNavigationState,
          primaryTab: 'ai',
          ai: { view: 'conversation', conversationId: 'conv-42' },
        },
      },
      {
        url: '/family',
        state: {
          ...initialNavigationState,
          primaryTab: 'family',
          family: { view: 'profile', period: null },
        },
      },
      {
        url: '/family/model-usage?period=2026-08',
        state: {
          ...initialNavigationState,
          primaryTab: 'family',
          family: { view: 'modelUsage', period: '2026-08' },
        },
      },
      {
        url: '/family/model-usage/requests?period=2026-08',
        state: {
          ...initialNavigationState,
          primaryTab: 'family',
          family: { view: 'modelUsageRequests', period: '2026-08' },
        },
      },
      {
        url: '/family/ai-services',
        state: {
          ...initialNavigationState,
          primaryTab: 'family',
          family: { view: 'aiServices', period: null },
        },
      },
    ];

    for (const entry of cases) {
      expect(encodeNavigationToUrl(entry.state)).toBe(entry.url);
      const [pathname, search] = splitUrl(entry.url);
      const decoded = decodeUrlToNavigation(pathname, search);
      expect(decoded.recognized).toBe(true);
      expect(decoded.state).toEqual(entry.state);
      expect(decoded.canonicalUrl).toBe(entry.url);
    }
  });

  it('round-trips EatTask routes including cook and meal-create with plan sources', () => {
    const foodDetail: AppNavigationState = {
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: {
        baseView: 'discover',
        discoverSection: 'all',
        task: { kind: 'food-detail', foodId: 'food-1', returnTo: 'discover' },
      },
    };
    const recipeEdit: AppNavigationState = {
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: {
        baseView: 'history',
        discoverSection: 'all',
        task: { kind: 'recipe-target', recipeId: 'rec-2', mode: 'edit', returnTo: 'history' },
      },
    };
    const planDetail: AppNavigationState = {
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: {
        baseView: 'discover',
        discoverSection: 'all',
        task: { kind: 'plan-detail', foodPlanItemId: 'plan-9', returnTo: 'discover' },
      },
    };
    const mealDetail: AppNavigationState = {
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: {
        baseView: 'history',
        discoverSection: 'all',
        task: { kind: 'meal-detail', mealLogId: 'meal-7', returnTo: 'history' },
      },
    };
    const cookPlan: AppNavigationState = {
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: {
        baseView: 'discover',
        discoverSection: 'all',
        task: {
          kind: 'cook',
          foodId: 'food-3',
          recipeId: 'rec-3',
          launchContext: {
            date: '2026-08-30',
            mealType: 'dinner',
            servings: 2,
            source: { kind: 'plan', foodPlanItemId: 'plan-3', planItemRowVersion: 4 },
          },
          returnTo: 'discover',
        },
      },
    };
    const mealCreateDirect: AppNavigationState = {
      ...initialNavigationState,
      primaryTab: 'eat',
      eat: {
        baseView: 'history',
        discoverSection: 'all',
        task: {
          kind: 'meal-create',
          source: { kind: 'direct' },
          foodId: 'food-4',
          date: '2026-08-30',
          mealType: 'lunch',
          returnTo: 'history',
        },
      },
    };

    for (const state of [foodDetail, recipeEdit, planDetail, mealDetail, cookPlan, mealCreateDirect]) {
      const url = encodeNavigationToUrl(state);
      const [pathname, search] = splitUrl(url);
      const decoded = decodeUrlToNavigation(pathname, search);
      expect(decoded.recognized).toBe(true);
      expect(decoded.state).toEqual(state);
      expect(decoded.canonicalUrl).toBe(url);
    }
  });

  it('degrades incomplete cook URLs to recipe view and unrecognized paths to home', () => {
    const degradedCook = decodeUrlToNavigation('/eat/cook/rec-99', '?foodId=food-99');
    expect(degradedCook.recognized).toBe(true);
    expect(degradedCook.canonicalUrl).toBe('/eat/recipes/rec-99');
    expect(degradedCook.state.eat.task).toEqual({
      kind: 'recipe-target',
      recipeId: 'rec-99',
      mode: 'view',
      returnTo: 'discover',
    });

    const malformedSegment = decodeUrlToNavigation('/eat/foods/%E0%A4%A', '');
    expect(malformedSegment.canonicalUrl).toBe('/eat');
    expect(malformedSegment.state.eat.task).toBeNull();

    const malformedAiSegment = decodeUrlToNavigation('/ai/%E0%A4%A', '');
    expect(malformedAiSegment.canonicalUrl).toBe('/ai');
    expect(malformedAiSegment.state.primaryTab).toBe('ai');
    expect(malformedAiSegment.state.ai.conversationId).toBeNull();

    const extraAiSegments = decodeUrlToNavigation('/ai/conv-1/extra', '');
    expect(extraAiSegments.recognized).toBe(false);
    expect(extraAiSegments.canonicalUrl).toBe('/');

    const unknown = decodeUrlToNavigation('/not-a-real-route/foo', '');
    expect(unknown.recognized).toBe(false);
    expect(unknown.isRoot).toBe(false);
    expect(unknown.canonicalUrl).toBe('/');
    expect(unknown.state).toEqual(initialNavigationState);
  });
});
