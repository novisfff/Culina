// @vitest-environment jsdom

import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/request';
import type { Recipe } from '../../api/types/recipe';
import { RecipeDetailView } from './RecipeDetailView';
import type { RecipeCardViewModel } from './workspaceModel';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

function attachRoot() {
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
  return container;
}

function buildCard(cookLogs: Recipe['cook_logs']): RecipeCardViewModel {
  const recipe: Recipe = {
    id: 'recipe-1',
    family_id: 'fam-1',
    title: '番茄炒蛋',
    servings: 2,
    prep_minutes: 15,
    difficulty: 'easy',
    ingredient_items: [],
    steps: [{ id: 's1', title: '下锅', text: '翻炒出锅', icon: 'pan', summary: '', estimated_minutes: 5, tip: '', key_points: [] }],
    tips: '少放盐',
    scene_tags: [],
    images: [],
    cook_logs: cookLogs,
    row_version: 1,
    created_at: '2026-07-01T00:00:00Z',
    updated_at: '2026-07-01T00:00:00Z',
  };
  return {
    recipe,
    availability: 'ready',
    availabilityLabel: '食材齐全',
    missingCount: 0,
    expiringCount: 0,
    expiringIngredientNames: [],
    ingredientAvailability: [],
    shortages: [],
    cookCount: cookLogs.length,
    averageRating: null,
    lastCookedAt: cookLogs[0]?.created_at ?? null,
    favorite: false,
    foodId: 'food-1',
    coverUrl: null,
  } as unknown as RecipeCardViewModel;
}

function findButton(view: HTMLElement, text: string) {
  return Array.from(view.querySelectorAll<HTMLButtonElement>('button')).find((button) =>
    button.textContent?.includes(text),
  );
}

describe('RecipeDetailView cook revert actions', () => {
  it('renders full-size revert buttons for both latest and older revertible cook logs and shows success notice', async () => {
    const futureDeadline = new Date(Date.now() + 30 * 60 * 1000).toISOString();
    const cookLogs: Recipe['cook_logs'] = [
      {
        id: 'cook-other-member',
        family_id: 'fam-1',
        recipe_id: 'recipe-1',
        meal_log_id: 'meal-2',
        cook_date: '2026-07-10',
        meal_type: 'dinner',
        servings: 2,
        adjustments: '他人做的',
        result_note: '',
        rating: null,
        created_at: '2026-07-10T12:00:00Z',
        updated_at: '2026-07-10T12:00:00Z',
        status: 'applied',
        revertible_until: futureDeadline,
        can_revert: false,
      },
      {
        id: 'cook-mine-older',
        family_id: 'fam-1',
        recipe_id: 'recipe-1',
        meal_log_id: 'meal-1',
        cook_date: '2026-07-10',
        meal_type: 'lunch',
        servings: 2,
        adjustments: '我做的',
        result_note: '',
        rating: 5,
        created_at: '2026-07-10T11:50:00Z',
        updated_at: '2026-07-10T11:50:00Z',
        status: 'applied',
        revertible_until: futureDeadline,
        can_revert: true,
      },
    ];
    const onRevertCookLog = vi.fn(async () => undefined);
    const card = buildCard(cookLogs);
    const view = attachRoot();

    act(() => {
      root?.render(
        <RecipeDetailView
          selectedCard={card}
          selectedReadyCount={0}
          selectedIngredientCount={0}
          selectedShortageCount={0}
          selectedRecentCookLog={cookLogs[0]}
          selectedRecipePlanItems={[]}
          onBack={vi.fn()}
          onCook={vi.fn()}
          onPlan={vi.fn()}
          onShopping={vi.fn()}
          onEdit={vi.fn()}
          onDelete={vi.fn()}
          onRevertCookLog={onRevertCookLog}
        />,
      );
    });

    // Latest belongs to another member (can_revert=false), so older revertible cook log is still exposed!
    expect(findButton(view, '撤销本次做菜')).toBeUndefined();
    const olderRevertBtn = findButton(view, '撤销该次做菜');
    expect(olderRevertBtn).not.toBeUndefined();
    expect(olderRevertBtn?.className).not.toContain('compact');

    await act(async () => {
      olderRevertBtn?.click();
    });
    expect(onRevertCookLog).toHaveBeenCalledWith('cook-mine-older');
    expect(view.querySelector('[role="status"]')?.textContent).toContain('已撤销本次做菜');
  });

  it('keeps revert button retryable on transient 409 and hides it only on permanent non-revertible codes', async () => {
    const futureDeadline = new Date(Date.now() + 30 * 60 * 1000).toISOString();
    const cookLogs: Recipe['cook_logs'] = [
      {
        id: 'cook-1',
        family_id: 'fam-1',
        recipe_id: 'recipe-1',
        meal_log_id: 'meal-1',
        cook_date: '2026-07-10',
        meal_type: 'dinner',
        servings: 2,
        adjustments: '',
        result_note: '',
        rating: null,
        created_at: '2026-07-10T12:00:00Z',
        updated_at: '2026-07-10T12:00:00Z',
        status: 'applied',
        revertible_until: futureDeadline,
        can_revert: true,
      },
    ];
    const onRevertCookLog = vi
      .fn()
      .mockRejectedValueOnce(
        new ApiError({
          status: 409,
          detail: '当前请求繁忙，请稍后重试',
          path: '/api/recipes/cook-logs/cook-1/revert',
          payload: { detail: { code: 'recipe_cook_revert_retryable', message: '当前请求繁忙，请稍后重试' } },
        }),
      )
      .mockRejectedValueOnce(
        new ApiError({
          status: 409,
          detail: '撤销时限已过',
          path: '/api/recipes/cook-logs/cook-1/revert',
          payload: { detail: { code: 'recipe_cook_revert_expired', message: '撤销时限已过' } },
        }),
      );
    const card = buildCard(cookLogs);
    const view = attachRoot();

    act(() => {
      root?.render(
        <RecipeDetailView
          selectedCard={card}
          selectedReadyCount={0}
          selectedIngredientCount={0}
          selectedShortageCount={0}
          selectedRecentCookLog={cookLogs[0]}
          selectedRecipePlanItems={[]}
          onBack={vi.fn()}
          onCook={vi.fn()}
          onPlan={vi.fn()}
          onShopping={vi.fn()}
          onEdit={vi.fn()}
          onDelete={vi.fn()}
          onRevertCookLog={onRevertCookLog}
        />,
      );
    });

    await act(async () => {
      findButton(view, '撤销本次做菜')?.click();
    });
    expect(view.querySelector('[role="alert"]')?.textContent).toContain('当前请求繁忙');
    expect(findButton(view, '撤销本次做菜')).not.toBeUndefined();

    await act(async () => {
      findButton(view, '撤销本次做菜')?.click();
    });
    expect(view.querySelector('[role="alert"]')?.textContent).toContain('撤销时限已过');
    expect(findButton(view, '撤销本次做菜')).toBeUndefined();
  });
});
