// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Food, Recipe } from '../../../api/types/food';
import {
  activateHistoryBackStack,
  resetHistoryBackStackForTests,
  runTaskBackGuards,
} from '../../../lib/historyBackStack';
import { EatCookTaskBody } from './EatCookTaskBody';

function makeRecipe(): Recipe {
  return {
    id: 'recipe-1',
    family_id: 'family-1',
    title: '番茄炒蛋',
    servings: 2,
    prep_minutes: 10,
    difficulty: 'easy',
    ingredient_items: [],
    steps: [
      { id: 'step-1', title: '炒蛋', text: '炒蛋 3 分钟', estimated_minutes: 3, key_points: [] },
    ],
    tips: '',
    images: [],
    cook_logs: [],
    row_version: 1,
    created_at: '2026-07-01T00:00:00.000Z',
    updated_at: '2026-07-01T00:00:00.000Z',
  };
}

function makeFood(): Food {
  return {
    id: 'food-1',
    family_id: 'family-1',
    name: '番茄炒蛋',
    type: 'selfMade',
    category: 'home',
    flavor_tags: [],
    suitable_meal_types: ['dinner'],
    source_name: '',
    purchase_source: '',
    scene: '',
    images: [],
    notes: '',
    routine_note: '',
    stock_unit: '份',
    storage_location: '',
    favorite: false,
    recipe_id: 'recipe-1',
    row_version: 1,
    created_at: '2026-07-01T00:00:00.000Z',
    updated_at: '2026-07-01T00:00:00.000Z',
  };
}

describe('EatCookTaskBody back guard', () => {
  beforeEach(() => {
    resetHistoryBackStackForTests();
    window.history.replaceState(null, '', '/eat/cook/recipe-1');
    localStorage.clear();
  });

  afterEach(() => {
    resetHistoryBackStackForTests();
    vi.restoreAllMocks();
  });

  it('intercepts Back only while a cook timer is running and warns that timers pause on exit', async () => {
    const release = activateHistoryBackStack();
    const user = userEvent.setup();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const onClose = vi.fn();
    const recipe = makeRecipe();
    const food = makeFood();

    render(
      <QueryClientProvider client={queryClient}>
        <EatCookTaskBody
          food={food}
          recipe={recipe}
          launchContext={{
            source: { kind: 'direct' },
            date: '2026-07-12',
            mealType: 'dinner',
            servings: 2,
          }}
          recipes={[recipe]}
          foods={[food]}
          ingredients={[]}
          inventoryItems={[]}
          mealLogs={[]}
          cookRecipe={vi.fn().mockResolvedValue({})}
          previewCookRecipe={vi.fn().mockResolvedValue({
            recipe_id: recipe.id,
            servings: 2,
            preview_items: [],
            shortages: [],
            items: [],
            can_cook: true,
            missing_count: 0,
            shortage_count: 0,
          })}
          createShoppingItem={vi.fn().mockResolvedValue({})}
          onClose={onClose}
          onCompleted={vi.fn()}
        />
      </QueryClientProvider>,
    );

    // Without a running timer, Back is not intercepted.
    expect(runTaskBackGuards()).toBe(false);

    // Start the cook timer.
    const startTimerBtn = screen.getByRole('button', { name: '开始' });
    await user.click(startTimerBtn);

    // Now Back is intercepted and opens the leave confirm dialog.
    let intercepted = false;
    act(() => {
      intercepted = runTaskBackGuards();
    });
    expect(intercepted).toBe(true);
    expect(screen.getByText('计时器正在运行，确定离开做菜页？')).toBeInTheDocument();
    expect(
      screen.getByText('离开后计时器会暂停，已完成的步骤与勾选项会自动保留，稍后可继续。'),
    ).toBeInTheDocument();

    // Confirming leave exits cook mode and closes task.
    await user.click(screen.getByRole('button', { name: '确认离开' }));
    expect(onClose).toHaveBeenCalledTimes(1);

    release();
  });
});
