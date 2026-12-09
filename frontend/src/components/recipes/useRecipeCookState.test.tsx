// @vitest-environment jsdom

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { ApiError } from '../../api/request';
import type { Recipe } from '../../api/types';
import {
  buildCookSessionV3Key,
  buildDefaultCookSessionV3,
  readActiveCook,
  saveCookSessionV3,
  type RecipeCookSessionScope,
} from './recipeCookSessionStorage';
import { useRecipeCookState } from './useRecipeCookState';
import type { RecipeCardViewModel } from './workspaceModel';

const SCOPE: RecipeCookSessionScope = { userId: 'u1', familyId: 'f1' };

function makeRecipe(overrides: Partial<Recipe> = {}): Recipe {
  return {
    id: 'recipe-1',
    family_id: 'f1',
    title: '番茄炒蛋',
    servings: 2,
    prep_minutes: 15,
    difficulty: 'easy',
    ingredient_items: [],
    steps: [{ id: 'step-1', title: '备菜', text: '备菜', icon: 'pan', summary: '', estimated_minutes: null, tip: '', key_points: [] }],
    tips: '',
    images: [],
    cook_logs: [],
    row_version: 1,
    created_at: '2026-07-01T00:00:00.000Z',
    updated_at: '2026-07-01T00:00:00.000Z',
    ...overrides,
  };
}

function makeCard(recipe: Recipe = makeRecipe()): RecipeCardViewModel {
  return {
    recipe,
    availability: 'ready',
    availabilityLabel: '可做',
    availabilityDetail: '',
    availabilityScore: 1,
    shortages: [],
    ingredientAvailability: [],
    ingredientPreview: [],
    hiddenIngredientCount: 0,
    linkedFood: null,
    mealUsageCount: 0,
    lastUsedAt: null,
    searchText: recipe.title,
    updatedAt: recipe.updated_at,
  };
}

function createWrapper() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

beforeEach(() => {
  // jsdom does not implement scrollTo; openCook uses it for focus reset.
  window.scrollTo = vi.fn() as unknown as typeof window.scrollTo;
  vi.spyOn(api, 'getMealCandidates').mockResolvedValue([]);
});

afterEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

describe('useRecipeCookState scoped v3', () => {
  it('restores the same scoped session and reuses completionRequestId', async () => {
    const recipe = makeRecipe();
    const card = makeCard(recipe);
    const session = buildDefaultCookSessionV3(recipe, {
      source: 'direct',
      planItemId: null,
      completionRequestId: 'cook-stable-restore',
      date: '2026-07-10',
      mealType: 'lunch',
      servings: 3,
    });
    session.currentStepIndex = 0;
    session.adjustments = '少盐';
    saveCookSessionV3({
      scope: SCOPE,
      recipeId: recipe.id,
      session,
      savedAt: new Date().toISOString(),
    });

    const { result } = renderHook(() =>
      useRecipeCookState({
        cards: [card],
        selectedCard: card,
        view: 'library',
        setView: vi.fn(),
        setSelectedRecipeId: vi.fn(),
        previewCookRecipe: vi.fn(async () => ({ preview_items: [], shortages: [] }) as never),
        cookRecipe: vi.fn(async () => ({}) as never),
        showRecipeNotice: vi.fn(),
        sessionScope: SCOPE,
        foodId: 'food-1',
        ownershipVerified: true,
        launchContext: {
          date: '2026-07-10',
          mealType: 'lunch',
          servings: 3,
          source: { kind: 'direct' },
        },
      }),
      { wrapper: createWrapper() },
    );

    act(() => {
      result.current.openCook(card);
    });

    expect(result.current.cookResumePrompt).not.toBeNull();
    act(() => {
      result.current.continueSavedCook();
    });

    await waitFor(() => {
      expect(result.current.cookSession).not.toBeNull();
    });
    expect(result.current.wasCookSessionRestored).toBe(true);
    expect((result.current.cookSession as { completionRequestId?: string })?.completionRequestId).toBe(
      'cook-stable-restore',
    );
    expect(result.current.cookSession?.date).toBe('2026-07-10');
    expect(result.current.cookSession?.mealType).toBe('lunch');
    expect(result.current.cookSession?.servings).toBe('3');
    expect(result.current.cookSession?.adjustments).toBe('少盐');
  });

  it('requires explicit continue or restart for the same recent meal session', () => {
    const recipe = makeRecipe();
    const card = makeCard(recipe);
    saveCookSessionV3({
      scope: SCOPE,
      recipeId: recipe.id,
      session: buildDefaultCookSessionV3(recipe, {
        source: 'direct',
        planItemId: null,
        completionRequestId: 'cook-same-meal',
        date: '2026-07-12',
        mealType: 'dinner',
      }),
      savedAt: new Date().toISOString(),
    });

    const { result } = renderHook(() =>
      useRecipeCookState({
        cards: [card],
        selectedCard: null,
        view: 'library',
        setView: vi.fn(),
        setSelectedRecipeId: vi.fn(),
        previewCookRecipe: vi.fn(async () => ({ preview_items: [], shortages: [] }) as never),
        cookRecipe: vi.fn(async () => ({}) as never),
        showRecipeNotice: vi.fn(),
        sessionScope: SCOPE,
        foodId: 'food-1',
        ownershipVerified: true,
        launchContext: {
          date: '2026-07-12',
          mealType: 'dinner',
          servings: 2,
          source: { kind: 'direct' },
        },
      }),
      { wrapper: createWrapper() },
    );

    act(() => {
      result.current.openCook(card);
    });

    expect(result.current.cookResumePrompt).not.toBeNull();
    expect(result.current.cookSession).toBeNull();
  });

  it('keeps another meal session and starts the requested meal independently', async () => {
    const recipe = makeRecipe();
    const card = makeCard(recipe);
    saveCookSessionV3({
      scope: SCOPE,
      recipeId: recipe.id,
      session: buildDefaultCookSessionV3(recipe, {
        source: 'direct',
        planItemId: null,
        completionRequestId: 'cook-lunch',
        date: '2026-07-12',
        mealType: 'lunch',
      }),
      savedAt: new Date().toISOString(),
    });

    const setView = vi.fn();
    const { result } = renderHook(() =>
      useRecipeCookState({
        cards: [card],
        selectedCard: null,
        view: 'library',
        setView,
        setSelectedRecipeId: vi.fn(),
        previewCookRecipe: vi.fn(async () => ({ preview_items: [], shortages: [] }) as never),
        cookRecipe: vi.fn(async () => ({}) as never),
        showRecipeNotice: vi.fn(),
        sessionScope: SCOPE,
        foodId: 'food-1',
        ownershipVerified: true,
        launchContext: {
          date: '2026-07-12',
          mealType: 'dinner',
          servings: 2,
          source: { kind: 'direct' },
        },
      }),
      { wrapper: createWrapper() },
    );

    act(() => {
      result.current.openCook(card);
    });

    await waitFor(() => {
      expect(result.current.cookSession).not.toBeNull();
    });
    expect(result.current.cookResumePrompt).toBeNull();
    expect(result.current.cookSession?.mealType).toBe('dinner');
    expect(localStorage.getItem(buildCookSessionV3Key(SCOPE, recipe.id, {
      kind: 'direct', date: '2026-07-12', mealType: 'lunch',
    }))).not.toBeNull();
    expect(localStorage.getItem(buildCookSessionV3Key(SCOPE, recipe.id, {
      kind: 'direct', date: '2026-07-12', mealType: 'dinner',
    }))).not.toBeNull();
  });

  it('restarts only the matching saved task after confirmation', async () => {
    const recipe = makeRecipe();
    const card = makeCard(recipe);
    const saved = buildDefaultCookSessionV3(recipe, {
      source: 'direct',
      planItemId: null,
      completionRequestId: 'cook-before-restart',
      date: '2026-07-12',
      mealType: 'dinner',
    });
    saved.currentStepIndex = 1;
    saveCookSessionV3({ scope: SCOPE, recipeId: recipe.id, session: saved });

    const { result } = renderHook(() =>
      useRecipeCookState({
        cards: [card],
        selectedCard: card,
        view: 'library',
        setView: vi.fn(),
        setSelectedRecipeId: vi.fn(),
        previewCookRecipe: vi.fn(async () => ({ preview_items: [], shortages: [] }) as never),
        cookRecipe: vi.fn(async () => ({}) as never),
        showRecipeNotice: vi.fn(),
        sessionScope: SCOPE,
        foodId: 'food-1',
        ownershipVerified: true,
        launchContext: {
          date: '2026-07-12',
          mealType: 'dinner',
          servings: 2,
          source: { kind: 'direct' },
        },
      }),
      { wrapper: createWrapper() },
    );

    act(() => result.current.openCook(card));
    expect(result.current.cookResumePrompt).not.toBeNull();
    act(() => result.current.restartSavedCook());

    await waitFor(() => expect(result.current.cookSession).not.toBeNull());
    expect(result.current.cookResumePrompt).toBeNull();
    expect(result.current.cookSession?.currentStepIndex).toBe(0);
    expect((result.current.cookSession as { completionRequestId?: string })?.completionRequestId)
      .not.toBe('cook-before-restart');
  });

  it('sends always-record payload with stable completion request id', async () => {
    const recipe = makeRecipe();
    const card = makeCard(recipe);
    const session = buildDefaultCookSessionV3(recipe, {
      source: 'plan',
      planItemId: 'plan-1',
      completionRequestId: 'cook-request-1',
      planItemRowVersion: 3,
      date: '2026-07-12',
      mealType: 'dinner',
      servings: 2,
    });
    saveCookSessionV3({
      scope: SCOPE,
      recipeId: recipe.id,
      session,
      savedAt: new Date().toISOString(),
    });
    const cookRecipe = vi.fn(async () => ({
      recipe_id: recipe.id,
      consumed_items: [],
      shortages: [],
      meal_log_id: 'meal-1',
      cook_log_id: 'cook-1',
    }));
    const { result } = renderHook(() =>
      useRecipeCookState({
        cards: [card],
        selectedCard: card,
        view: 'library',
        setView: vi.fn(),
        setSelectedRecipeId: vi.fn(),
        previewCookRecipe: vi.fn(async () => ({ recipe_id: recipe.id, preview_items: [], shortages: [] })),
        cookRecipe,
        showRecipeNotice: vi.fn(),
        sessionScope: SCOPE,
        foodId: 'food-1',
        ownershipVerified: true,
        launchContext: {
          date: '2026-07-12',
          mealType: 'dinner',
          servings: 2,
          source: { kind: 'plan', foodPlanItemId: 'plan-1', planItemRowVersion: 3 },
        },
      }),
      { wrapper: createWrapper() },
    );
    act(() => {
      result.current.openCook(card, 'plan-1');
    });
    act(() => {
      result.current.continueSavedCook();
    });
    await waitFor(() => expect(result.current.cookSession).not.toBeNull());
    act(() => {
      result.current.setIsCookFinishOpen(true);
    });
    // Finish open refetches candidates; wait until submit is enabled.
    await waitFor(() => expect(result.current.cookSubmitDisabled).toBe(false));
    await act(async () => {
      await result.current.submitCookRecipe({ preventDefault() {} } as never);
    });
    expect(cookRecipe).toHaveBeenCalledWith(
      recipe.id,
      expect.objectContaining({
        completion_request_id: 'cook-request-1',
        food_plan_item_id: 'plan-1',
        expected_food_plan_item_row_version: 3,
      }),
    );
    const submittedCall = cookRecipe.mock.calls.at(0) as unknown as [string, Record<string, unknown>] | undefined;
    expect(submittedCall).toBeDefined();
    expect(submittedCall?.[1]).not.toHaveProperty('create_meal_log');
    expect(result.current.cookCompletionResult?.mealLogId).toBe('meal-1');
    expect(localStorage.getItem(buildCookSessionV3Key(SCOPE, recipe.id, { kind: 'plan', foodPlanItemId: 'plan-1' }))).toBeNull();
  });

  it('does not resurrect a cleared session when a timer keeps ticking after success', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const recipe = makeRecipe();
    const card = makeCard(recipe);
    const sessionKey = buildCookSessionV3Key(SCOPE, recipe.id, {
      kind: 'direct',
      date: '2026-07-14',
      mealType: 'dinner',
    });
    const cookRecipe = vi.fn(async () => ({
      recipe_id: recipe.id,
      consumed_items: [],
      shortages: [],
      meal_log_id: 'meal-timer-1',
      cook_log_id: 'cook-timer-1',
    }));

    const { result, rerender } = renderHook(
      ({ view }: { view: 'library' | 'cook' }) =>
        useRecipeCookState({
          cards: [card],
          selectedCard: card,
          view,
          setView: vi.fn(),
          setSelectedRecipeId: vi.fn(),
          previewCookRecipe: vi.fn(async () => ({ recipe_id: recipe.id, preview_items: [], shortages: [] })),
          cookRecipe,
          showRecipeNotice: vi.fn(),
          sessionScope: SCOPE,
          foodId: 'food-1',
          ownershipVerified: true,
        }),
      { wrapper: createWrapper(), initialProps: { view: 'library' as 'library' | 'cook' } },
    );

    act(() => {
      result.current.openCook(card);
    });
    rerender({ view: 'cook' });
    await waitFor(() => expect(result.current.cookSession).not.toBeNull());

    act(() => {
      result.current.startTimerById();
    });
    expect(result.current.cookSession?.timers.some((timer) => timer.running)).toBe(true);

    act(() => {
      result.current.setIsCookFinishOpen(true);
    });
    await waitFor(() => expect(result.current.cookSubmitDisabled).toBe(false));
    await act(async () => {
      await result.current.submitCookRecipe({ preventDefault() {} } as never);
    });
    expect(result.current.cookCompletionResult?.mealLogId).toBe('meal-timer-1');
    expect(localStorage.getItem(sessionKey)).toBeNull();
    expect(readActiveCook(localStorage, SCOPE)).toBeNull();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
    });

    act(() => {
      result.current.dismissCookCompletion();
    });

    expect(localStorage.getItem(sessionKey)).toBeNull();
    expect(readActiveCook(localStorage, SCOPE)).toBeNull();
    vi.useRealTimers();
  });

  it('keeps the session when a nominal response is missing either result ID', async () => {
    const recipe = makeRecipe();
    const card = makeCard(recipe);
    const session = buildDefaultCookSessionV3(recipe, {
      source: 'direct',
      planItemId: null,
      completionRequestId: 'cook-incomplete-1',
      date: '2026-07-14',
      mealType: 'dinner',
    });
    saveCookSessionV3({
      scope: SCOPE,
      recipeId: recipe.id,
      session,
      savedAt: new Date().toISOString(),
    });
    const cookRecipe = vi.fn(async () => ({
      recipe_id: recipe.id,
      consumed_items: [],
      shortages: [],
      meal_log_id: null,
      cook_log_id: 'cook-1',
    }));
    const showRecipeNotice = vi.fn();
    const { result } = renderHook(() =>
      useRecipeCookState({
        cards: [card],
        selectedCard: card,
        view: 'library',
        setView: vi.fn(),
        setSelectedRecipeId: vi.fn(),
        previewCookRecipe: vi.fn(async () => ({ recipe_id: recipe.id, preview_items: [], shortages: [] })),
        cookRecipe,
        showRecipeNotice,
        sessionScope: SCOPE,
        foodId: 'food-1',
        ownershipVerified: true,
        launchContext: {
          date: '2026-07-14',
          mealType: 'dinner',
          servings: 2,
          source: { kind: 'direct' },
        },
      }),
      { wrapper: createWrapper() },
    );
    act(() => {
      result.current.openCook(card);
    });
    expect(result.current.cookResumePrompt).not.toBeNull();
    act(() => {
      result.current.continueSavedCook();
    });
    await waitFor(() => expect(result.current.cookSession).not.toBeNull());
    act(() => {
      result.current.setIsCookFinishOpen(true);
    });
    await waitFor(() => expect(result.current.cookSubmitDisabled).toBe(false));
    await act(async () => {
      await result.current.submitCookRecipe({ preventDefault() {} } as never);
    });
    expect(result.current.cookFinishStatusMessage).toContain('完成记录不完整');
    expect(result.current.cookCompletionResult).toBeNull();
    expect(localStorage.getItem(buildCookSessionV3Key(SCOPE, recipe.id, {
      kind: 'direct', date: '2026-07-14', mealType: 'dinner',
    }))).not.toBeNull();
    expect(showRecipeNotice).toHaveBeenCalledWith(expect.objectContaining({ tone: 'danger' }));
  });

  it('includes target meal fields in cook payload and preserves completion request id', async () => {
    const recipe = makeRecipe();
    const card = makeCard(recipe);
    const session = buildDefaultCookSessionV3(recipe, {
      source: 'direct',
      planItemId: null,
      completionRequestId: 'cook-target-request-1',
      date: '2026-07-15',
      mealType: 'dinner',
      servings: 2,
    });
    saveCookSessionV3({
      scope: SCOPE,
      recipeId: recipe.id,
      session,
      savedAt: new Date().toISOString(),
    });
    vi.spyOn(api, 'getMealCandidates').mockResolvedValue([
      {
        meal_log_id: 'meal-existing-1',
        row_version: 3,
        date: '2026-07-15',
        meal_type: 'dinner',
        created_at: '2026-07-15T10:00:00.000Z',
        foods: [{ food_id: 'food-x', name: '已有菜', food_type: 'selfMade' }],
        preview_media: null,
        photo_count: 0,
      },
    ]);
    const cookRecipe = vi.fn(async () => ({
      recipe_id: recipe.id,
      consumed_items: [],
      shortages: [],
      meal_log_id: 'meal-existing-1',
      cook_log_id: 'cook-1',
    }));
    const { result } = renderHook(
      () =>
        useRecipeCookState({
          cards: [card],
          selectedCard: card,
          view: 'library',
          setView: vi.fn(),
          setSelectedRecipeId: vi.fn(),
          previewCookRecipe: vi.fn(async () => ({ recipe_id: recipe.id, preview_items: [], shortages: [] })),
          cookRecipe,
          showRecipeNotice: vi.fn(),
          sessionScope: SCOPE,
          foodId: 'food-1',
          ownershipVerified: true,
          launchContext: {
            date: '2026-07-15',
            mealType: 'dinner',
            servings: 2,
            source: { kind: 'direct' },
          },
        }),
      { wrapper: createWrapper() },
    );
    act(() => {
      result.current.openCook(card);
    });
    act(() => {
      result.current.continueSavedCook();
    });
    await waitFor(() => expect(result.current.cookSession).not.toBeNull());
    expect((result.current.cookSession as { completionRequestId?: string })?.completionRequestId).toBe(
      'cook-target-request-1',
    );
    act(() => {
      result.current.setIsCookFinishOpen(true);
    });
    await waitFor(() => expect(result.current.cookCandidates.length).toBe(1));
    await waitFor(() => expect(result.current.cookSubmitDisabled).toBe(false));
    act(() => {
      result.current.setCookMealTarget(
        { kind: 'existing', meal_log_id: 'meal-existing-1', expected_row_version: 3 },
        'meal-existing-1',
      );
    });
    await act(async () => {
      await result.current.submitCookRecipe({ preventDefault() {} } as never);
    });
    expect(cookRecipe).toHaveBeenCalledWith(
      recipe.id,
      expect.objectContaining({
        completion_request_id: 'cook-target-request-1',
        target_meal_log_id: 'meal-existing-1',
        expected_meal_log_row_version: 3,
      }),
    );
    // Recipe cook never publishes ordinary record undo result bar state.
    expect(result.current.cookCompletionResult?.mealLogId).toBe('meal-existing-1');
  });

  it('resumes a pre-upgrade legacy planItemBaseUpdatedAt V3 session and submits hydrated expected_food_plan_item_row_version', async () => {
    const recipe = makeRecipe();
    const card = makeCard(recipe);
    const planKey = buildCookSessionV3Key(SCOPE, recipe.id, { kind: 'plan', foodPlanItemId: 'plan-legacy' });
    const legacySession = {
      ...buildDefaultCookSessionV3(recipe, {
        source: 'plan',
        planItemId: 'plan-legacy',
        completionRequestId: 'cook-legacy-hook-1',
        date: '2026-07-12',
        mealType: 'dinner',
        servings: 2,
      }),
      planItemBaseUpdatedAt: '2026-07-12T08:00:00Z',
    } as Record<string, unknown>;
    delete legacySession.planItemRowVersion;
    localStorage.setItem(
      planKey,
      JSON.stringify({
        version: 3,
        savedAt: new Date().toISOString(),
        source: 'plan',
        planItemId: 'plan-legacy',
        session: legacySession,
      }),
    );

    const cookRecipe = vi.fn(async () => ({
      recipe_id: recipe.id,
      consumed_items: [],
      shortages: [],
      meal_log_id: 'meal-legacy-1',
      cook_log_id: 'cook-legacy-1',
    }));

    const { result } = renderHook(
      () =>
        useRecipeCookState({
          cards: [card],
          selectedCard: card,
          view: 'library',
          setView: vi.fn(),
          setSelectedRecipeId: vi.fn(),
          previewCookRecipe: vi.fn(async () => ({ recipe_id: recipe.id, preview_items: [], shortages: [] })),
          cookRecipe,
          showRecipeNotice: vi.fn(),
          sessionScope: SCOPE,
          foodId: 'food-1',
          ownershipVerified: true,
          launchContext: {
            date: '2026-07-12',
            mealType: 'dinner',
            servings: 2,
            source: { kind: 'plan', foodPlanItemId: 'plan-legacy', planItemRowVersion: 6 },
          },
        }),
      { wrapper: createWrapper() },
    );

    act(() => {
      result.current.openCook(card, 'plan-legacy');
    });
    act(() => {
      result.current.continueSavedCook();
    });
    await waitFor(() => expect(result.current.cookSession).not.toBeNull());
    act(() => {
      result.current.setIsCookFinishOpen(true);
    });
    await waitFor(() => expect(result.current.cookSubmitDisabled).toBe(false));
    await act(async () => {
      await result.current.submitCookRecipe({ preventDefault() {} } as never);
    });

    expect(cookRecipe).toHaveBeenCalledWith(
      recipe.id,
      expect.objectContaining({
        completion_request_id: 'cook-legacy-hook-1',
        food_plan_item_id: 'plan-legacy',
        expected_food_plan_item_row_version: 6,
      }),
    );
  });

  it('refetches cook preview when re-opening or restarting the same recipe with unchanged servings', async () => {
    const recipe = makeRecipe({ id: 'r-preview-refresh' });
    const card = makeCard(recipe);
    const previewCookRecipe = vi.fn(async () => ({
      recipe_id: recipe.id,
      preview_items: [],
      shortages: [],
    }));

    const { result } = renderHook(
      () =>
        useRecipeCookState({
          cards: [card],
          selectedCard: card,
          view: 'cook',
          setView: vi.fn(),
          setSelectedRecipeId: vi.fn(),
          previewCookRecipe,
          cookRecipe: vi.fn(),
          showRecipeNotice: vi.fn(),
          sessionScope: SCOPE,
          foodId: 'food-1',
          ownershipVerified: true,
          launchContext: {
            date: '2026-07-12',
            mealType: 'dinner',
            servings: 2,
            source: { kind: 'direct' },
          },
        }),
      { wrapper: createWrapper() },
    );

    act(() => {
      result.current.openCook(card);
    });
    await waitFor(() => expect(previewCookRecipe).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(result.current.cookPreview).not.toBeNull());

    // Re-open with the same recipe + servings (triggers resume prompt -> restartSavedCook).
    act(() => {
      result.current.openCook(card);
    });
    act(() => {
      result.current.restartSavedCook();
    });

    await waitFor(() => expect(previewCookRecipe).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(result.current.cookPreview).not.toBeNull());
    expect(result.current.cookSubmitDisabled).toBe(false);
  });

  it('reverts a completed cook via onCookReverted without calling onCookFinished and emits notice', async () => {
    const recipe = makeRecipe();
    const card = makeCard(recipe);
    const futureDeadline = new Date(Date.now() + 30 * 60 * 1000).toISOString();
    const cookRecipe = vi.fn(async () => ({
      recipe_id: recipe.id,
      consumed_items: [],
      shortages: [],
      meal_log_id: 'meal-revert-1',
      cook_log_id: 'cook-revert-1',
      revertible_until: futureDeadline,
      can_revert: true,
    }));
    const revertRecipeCookLog = vi.fn(async () => ({
      cook_log_id: 'cook-revert-1',
      recipe_id: recipe.id,
      status: 'reverted' as const,
      reverted_at: new Date().toISOString(),
      reverted_inventory_operation_id: null,
      deleted_meal_log_id: 'meal-revert-1',
      updated_meal_log_id: null,
      restored_food_plan_item_id: null,
      replayed: false,
    }));
    const onCookFinished = vi.fn();
    const onCookReverted = vi.fn();
    const showRecipeNotice = vi.fn();

    const { result } = renderHook(
      () =>
        useRecipeCookState({
          cards: [card],
          selectedCard: card,
          view: 'library',
          setView: vi.fn(),
          setSelectedRecipeId: vi.fn(),
          previewCookRecipe: vi.fn(async () => ({ recipe_id: recipe.id, preview_items: [], shortages: [] })),
          cookRecipe,
          revertRecipeCookLog,
          showRecipeNotice,
          sessionScope: SCOPE,
          foodId: 'food-1',
          ownershipVerified: true,
          onCookFinished,
          onCookReverted,
          launchContext: {
            date: '2026-07-15',
            mealType: 'dinner',
            servings: 2,
            source: { kind: 'direct' },
          },
        }),
      { wrapper: createWrapper() },
    );

    act(() => result.current.openCook(card));
    await waitFor(() => expect(result.current.cookSession).not.toBeNull());
    act(() => result.current.setIsCookFinishOpen(true));
    await waitFor(() => expect(result.current.cookSubmitDisabled).toBe(false));
    await act(async () => {
      await result.current.submitCookRecipe({ preventDefault() {} } as never);
    });
    expect(result.current.cookCompletionResult?.cookLogId).toBe('cook-revert-1');

    await act(async () => {
      await result.current.revertCookCompletion();
    });
    expect(revertRecipeCookLog).toHaveBeenCalledWith('cook-revert-1');
    expect(onCookReverted).toHaveBeenCalledWith(recipe.id);
    expect(onCookFinished).not.toHaveBeenCalled();
    expect(showRecipeNotice).toHaveBeenCalledWith(
      expect.objectContaining({ tone: 'success', title: '已撤销本次做菜' }),
    );
  });

  it('rotates completionRequestId and allows immediate re-submit when zero candidates exist after 409 recipe_cook_reverted', async () => {
    const recipe = makeRecipe();
    const card = makeCard(recipe);
    const saved = buildDefaultCookSessionV3(recipe, {
      source: 'direct',
      planItemId: null,
      completionRequestId: 'stale-reverted-req-1',
      date: '2026-07-15',
      mealType: 'dinner',
      servings: 3,
    });
    saved.resultNote = '保留我的备注';
    saveCookSessionV3({
      scope: SCOPE,
      recipeId: recipe.id,
      session: saved,
      savedAt: new Date().toISOString(),
    });

    const cookRecipe = vi
      .fn()
      .mockRejectedValueOnce(
        new ApiError({
          status: 409,
          detail: '该做菜记录已被撤销',
          path: `/api/recipes/${recipe.id}/cook`,
          payload: { detail: { code: 'recipe_cook_reverted', message: '该做菜记录已被撤销' } },
        }),
      )
      .mockResolvedValueOnce({
        recipe_id: recipe.id,
        consumed_items: [],
        shortages: [],
        meal_log_id: 'meal-retry-2',
        cook_log_id: 'cook-retry-2',
      });

    const { result } = renderHook(
      () =>
        useRecipeCookState({
          cards: [card],
          selectedCard: card,
          view: 'library',
          setView: vi.fn(),
          setSelectedRecipeId: vi.fn(),
          previewCookRecipe: vi.fn(async () => ({ recipe_id: recipe.id, preview_items: [], shortages: [] })),
          cookRecipe,
          showRecipeNotice: vi.fn(),
          sessionScope: SCOPE,
          foodId: 'food-1',
          ownershipVerified: true,
          launchContext: {
            date: '2026-07-15',
            mealType: 'dinner',
            servings: 3,
            source: { kind: 'direct' },
          },
        }),
      { wrapper: createWrapper() },
    );

    act(() => result.current.openCook(card));
    act(() => result.current.continueSavedCook());
    await waitFor(() => expect(result.current.cookSession).not.toBeNull());
    act(() => result.current.setIsCookFinishOpen(true));
    await waitFor(() => expect(result.current.cookSubmitDisabled).toBe(false));

    await act(async () => {
      await result.current.submitCookRecipe({ preventDefault() {} } as never);
    });

    const nextReqId = (result.current.cookSession as { completionRequestId?: string })?.completionRequestId;
    expect(nextReqId).toBeTruthy();
    expect(nextReqId).not.toBe('stale-reverted-req-1');
    expect(result.current.cookSession?.resultNote).toBe('保留我的备注');
    // Zero candidate meals must NOT lock out submit button!
    expect(result.current.cookTargetNeedsReconfirm).toBe(false);
    expect(result.current.cookSubmitDisabled).toBe(false);

    // Second submit succeeds cleanly with the rotated completionRequestId.
    await act(async () => {
      await result.current.submitCookRecipe({ preventDefault() {} } as never);
    });
    expect(cookRecipe).toHaveBeenLastCalledWith(
      recipe.id,
      expect.objectContaining({
        completion_request_id: nextReqId,
        result_note: '保留我的备注',
      }),
    );
    expect(result.current.cookCompletionResult?.cookLogId).toBe('cook-retry-2');
  });

  it('handles quickToggleStepTimer parallel timers, countup reset, and finished countdown restart', async () => {
    const recipe = makeRecipe({
      steps: [
        { id: 'step-1', title: '处理配料', text: '切配', icon: 'tomato', estimated_minutes: 3 },
        { id: 'step-2', title: '大火翻炒', text: '翻炒', icon: 'pan', estimated_minutes: 5 },
      ],
    });
    const card = makeCard(recipe);
    const { result } = renderHook(
      () =>
        useRecipeCookState({
          cards: [card],
          selectedCard: card,
          view: 'cook',
          setView: vi.fn(),
          setSelectedRecipeId: vi.fn(),
          previewCookRecipe: vi.fn(async () => ({ recipe_id: recipe.id, preview_items: [], shortages: [] })),
          cookRecipe: vi.fn(async () => ({}) as never),
          showRecipeNotice: vi.fn(),
          sessionScope: SCOPE,
          foodId: 'food-1',
          ownershipVerified: true,
        }),
      { wrapper: createWrapper() },
    );

    act(() => result.current.openCook(card));
    await waitFor(() => expect(result.current.cookSession).not.toBeNull());

    // 1. Start step-1 timer via quickToggleStepTimer
    act(() => result.current.quickToggleStepTimer('step-1', 180, '处理配料'));
    const step1Timer = result.current.timers.find((t) => t.stepId === 'step-1');
    expect(step1Timer?.running).toBe(true);
    expect(step1Timer?.mode).toBe('countdown');
    expect(step1Timer?.durationSeconds).toBe(180);

    // 2. Starting step-2 timer while step-1 is running appends a parallel timer instead of overwriting step-1
    act(() => result.current.quickToggleStepTimer('step-2', 300, '大火翻炒'));
    expect(result.current.timers.length).toBeGreaterThanOrEqual(2);
    expect(result.current.timers.find((t) => t.stepId === 'step-1')?.running).toBe(true);
    expect(result.current.timers.find((t) => t.stepId === 'step-2')?.running).toBe(true);

    // 3. Pause step-1, switch it to countup with elapsed seconds, then quickToggleStepTimer resets seconds to 0
    act(() => result.current.quickToggleStepTimer('step-1', 180, '处理配料'));
    expect(result.current.timers.find((t) => t.stepId === 'step-1')?.running).toBe(false);
    act(() => {
      result.current.selectTimer(result.current.timers.find((t) => t.stepId === 'step-1')!.id);
    });
    act(() => {
      result.current.selectCookTimerDuration(null);
    });
    // Advance countup seconds by setting via updateCookSession-like state: toggle on, then quick toggle back to countdown
    act(() => {
      const id = result.current.timers.find((t) => t.stepId === 'step-1')!.id;
      result.current.addTimerSecondsById(id, 45);
    });
    const countupBefore = result.current.timers.find((t) => t.stepId === 'step-1')!;
    expect(countupBefore.mode).toBe('countup');
    act(() => result.current.quickToggleStepTimer('step-1', 180, '处理配料'));
    const resetBackToCountdown = result.current.timers.find((t) => t.stepId === 'step-1')!;
    expect(resetBackToCountdown.mode).toBe('countdown');
    expect(resetBackToCountdown.durationSeconds).toBe(180);
    expect(resetBackToCountdown.seconds).toBe(0);
    expect(resetBackToCountdown.running).toBe(true);

    // 4. Finished countdown restarts cleanly from seconds=0 via both toggleTimerById and quickToggleStepTimer
    const saved = buildDefaultCookSessionV3(recipe, {
      source: 'direct',
      planItemId: null,
      completionRequestId: 'cook-finished-timer',
      date: '2026-07-16',
      mealType: 'dinner',
    });
    saved.timers = [
      {
        id: 'timer-finished-1',
        name: '处理配料',
        mode: 'countdown',
        durationSeconds: 180,
        seconds: 180,
        running: false,
        lastTickedAt: null,
        source: 'step',
        stepId: 'step-1',
      },
      {
        id: 'timer-finished-2',
        name: '大火翻炒',
        mode: 'countdown',
        durationSeconds: 300,
        seconds: 300,
        running: false,
        lastTickedAt: null,
        source: 'step',
        stepId: 'step-2',
      },
    ];
    saved.activeTimerId = 'timer-finished-1';
    saveCookSessionV3({
      scope: SCOPE,
      recipeId: recipe.id,
      session: saved,
      savedAt: new Date().toISOString(),
    });

    const { result: finishedHook } = renderHook(
      () =>
        useRecipeCookState({
          cards: [card],
          selectedCard: card,
          view: 'library',
          setView: vi.fn(),
          setSelectedRecipeId: vi.fn(),
          previewCookRecipe: vi.fn(async () => ({ recipe_id: recipe.id, preview_items: [], shortages: [] })),
          cookRecipe: vi.fn(async () => ({}) as never),
          showRecipeNotice: vi.fn(),
          sessionScope: SCOPE,
          foodId: 'food-1',
          ownershipVerified: true,
          launchContext: {
            date: '2026-07-16',
            mealType: 'dinner',
            servings: 2,
            source: { kind: 'direct' },
          },
        }),
      { wrapper: createWrapper() },
    );

    act(() => finishedHook.current.openCook(card));
    act(() => finishedHook.current.continueSavedCook());
    await waitFor(() => expect(finishedHook.current.cookSession).not.toBeNull());

    act(() => finishedHook.current.quickToggleStepTimer('step-1', 180, '处理配料'));
    const restarted1 = finishedHook.current.timers.find((t) => t.id === 'timer-finished-1')!;
    expect(restarted1.seconds).toBe(0);
    expect(restarted1.running).toBe(true);

    act(() => finishedHook.current.toggleTimerById('timer-finished-2'));
    const restarted2 = finishedHook.current.timers.find((t) => t.id === 'timer-finished-2')!;
    expect(restarted2.seconds).toBe(0);
    expect(restarted2.running).toBe(true);
  });

});
