// @vitest-environment jsdom

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { Member, Recipe } from '../../api/types';
import { RecipeDetailView } from './RecipeDetailView';
import type { RecipeCardViewModel } from './workspaceModel';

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
});
