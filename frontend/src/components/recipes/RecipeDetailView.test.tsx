// @vitest-environment jsdom

import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/request';
import type { Member, Recipe } from '../../api/types';
import { RecipeDetailView } from './RecipeDetailView';
import type { RecipeCardViewModel } from './workspaceModel';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  cleanup();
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

function makeRecipe(overrides: Partial<Recipe> = {}): Recipe {
  return {
    id: 'recipe-1',
    family_id: 'family-1',
    title: '红烧肉',
    servings: 3,
    prep_minutes: 45,
    difficulty: 'medium',
    ingredient_items: [
      {
        id: 'ri-1',
        ingredient_id: 'ing-1',
        ingredient_name: '五花肉',
        quantity: 500,
        unit: '克',
        note: '切块',
      },
    ],
    steps: [{ id: 'step-1', title: '焯水', text: '冷水下锅焯水。', key_points: [] }],
    tips: '小火慢炖更软烂',
    images: [],
    cook_logs: [],
    created_by: 'user-uuid-1234',
    row_version: 1,
    created_at: '2026-07-01T00:00:00.000Z',
    updated_at: '2026-07-02T00:00:00.000Z',
    ...overrides,
  };
}

function makeCard(overrides: Partial<RecipeCardViewModel> = {}): RecipeCardViewModel {
  const recipe = overrides.recipe ?? makeRecipe();
  return {
    recipe,
    availability: 'missing',
    availabilityLabel: '缺少 4 项',
    availabilityDetail: '',
    availabilityScore: 0,
    shortages: [
      { ingredientId: 'i1', ingredientName: '五花肉', requiredQuantity: 500, availableQuantity: 0, missingQuantity: 500, unit: '克' },
      { ingredientId: 'i2', ingredientName: '冰糖', requiredQuantity: 20, availableQuantity: 0, missingQuantity: 20, unit: '克' },
      { ingredientId: 'i3', ingredientName: '生抽', requiredQuantity: 2, availableQuantity: 0, missingQuantity: 2, unit: '勺' },
      { ingredientId: 'i4', ingredientName: '姜片', requiredQuantity: 4, availableQuantity: 0, missingQuantity: 4, unit: '片' },
    ],
    ingredientAvailability: [
      {
        item: recipe.ingredient_items[0]!,
        ingredient: null,
        requiredQuantity: 500,
        availableQuantity: 0,
        missingQuantity: 500,
        unit: '克',
        ready: false,
      },
    ],
    ingredientPreview: ['五花肉'],
    hiddenIngredientCount: 0,
    linkedFood: null,
    mealUsageCount: 0,
    lastUsedAt: null,
    searchText: recipe.title,
    updatedAt: recipe.updated_at,
    ...overrides,
  };
}

function buildRevertCard(cookLogs: Recipe['cook_logs']): RecipeCardViewModel {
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

describe('RecipeDetailView', () => {
  it('resolves member display_name instead of exposing raw UUIDs, renders StatusBadge, shows shortage overflow, and avoids nested main', () => {
    const members: Member[] = [
      {
        id: 'user-uuid-1234',
        username: 'mom',
        display_name: '妈妈',
        role: 'Owner',
        status: 'active',
        avatar_seed: 'mom',
      },
    ];

    const view = render(
      <RecipeDetailView
        selectedCard={makeCard()}
        selectedReadyCount={0}
        selectedIngredientCount={1}
        selectedShortageCount={4}
        selectedRecentCookLog={null}
        selectedRecipePlanItems={[]}
        members={members}
        onBack={vi.fn()}
        onCook={vi.fn()}
        onPlan={vi.fn()}
        onShopping={vi.fn()}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
      />,
    );

    expect(view.container.querySelector('main')).toBeNull();
    expect(screen.getByText('妈妈')).toBeInTheDocument();
    expect(view.container.textContent).not.toContain('user-uuid-1234');
    expect(screen.getByText('等 4 项缺料')).toBeInTheDocument();
    expect(view.container.querySelectorAll('.ui-status-badge').length).toBeGreaterThanOrEqual(2);
  });

  it('falls back to 家庭成员 when creator id does not match any loaded member', () => {
    const view = render(
      <RecipeDetailView
        selectedCard={makeCard()}
        selectedReadyCount={0}
        selectedIngredientCount={1}
        selectedShortageCount={4}
        selectedRecentCookLog={null}
        selectedRecipePlanItems={[]}
        members={[]}
        onBack={vi.fn()}
        onCook={vi.fn()}
        onPlan={vi.fn()}
        onShopping={vi.fn()}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
      />,
    );

    expect(screen.getByText('家庭成员')).toBeInTheDocument();
    expect(view.container.textContent).not.toContain('user-uuid-1234');
  });

  it('renders neutral status instead of contradictory ready or shortage badges when availability is unknown', () => {
    const unknownCard = makeCard({
      availability: 'missing',
      availabilityKnown: false,
      availabilityLabel: '暂无法判断',
      availabilityDetail: '库存状态待更新',
      shortages: [],
      ingredientAvailability: [
        {
          item: makeRecipe().ingredient_items[0]!,
          ingredient: null,
          requiredQuantity: 500,
          availableQuantity: 0,
          missingQuantity: 0,
          unit: '克',
          ready: false,
        },
      ],
    });

    const view = render(
      <RecipeDetailView
        selectedCard={unknownCard}
        selectedReadyCount={0}
        selectedIngredientCount={1}
        selectedShortageCount={0}
        selectedRecentCookLog={null}
        selectedRecipePlanItems={[]}
        members={[]}
        onBack={vi.fn()}
        onCook={vi.fn()}
        onPlan={vi.fn()}
        onShopping={vi.fn()}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
      />,
    );

    expect(view.container.textContent).toContain('库存状态暂无法判断');
    expect(view.container.textContent).toContain('待确认');
    expect(view.container.textContent).not.toContain('可以立即开始');
    expect(view.container.textContent).not.toContain('当前库存已备齐');
    expect(view.container.textContent).not.toContain('缺少 500 克');
  });
});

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
    const card = buildRevertCard(cookLogs);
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
    const card = buildRevertCard(cookLogs);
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
