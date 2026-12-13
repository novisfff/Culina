import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { ApiError } from '../../api/request';
import type { Food, Ingredient, Recipe } from '../../api/types';
import { ArchivedItemsModal } from './ArchivedItemsModal';

function makeArchivedFood(overrides: Partial<Food> = {}): Food {
  return {
    id: 'food-arch-1',
    family_id: 'fam-1',
    name: '红油抄手',
    type: 'takeout',
    category: '面食',
    source_name: '楼下小馆',
    purchase_source: '',
    suitable_meal_types: ['lunch'],
    flavor_tags: [],
    scene_tags: [],
    scene: '',
    notes: '',
    routine_note: '',
    stock_unit: '份',
    storage_location: '',
    favorite: false,
    row_version: 2,
    archived_at: '2026-07-02T08:00:00Z',
    images: [],
    created_at: '2026-07-01T08:00:00Z',
    updated_at: '2026-07-02T08:00:00Z',
    ...overrides,
  };
}

function makeArchivedIngredient(overrides: Partial<Ingredient> = {}): Ingredient {
  return {
    id: 'ing-arch-1',
    family_id: 'fam-1',
    name: '老豆腐',
    category: '豆制品',
    default_unit: '块',
    quantity_tracking_mode: 'track_quantity',
    unit_conversions: [],
    default_storage: '冷藏',
    default_expiry_mode: 'none',
    notes: '',
    row_version: 3,
    archived_at: '2026-07-02T08:00:00Z',
    image: null,
    created_at: '2026-07-01T08:00:00Z',
    updated_at: '2026-07-02T08:00:00Z',
    ...overrides,
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('ArchivedItemsModal', () => {
  it('loads archived foods and ingredients, restores an item, and supports smart hard delete', async () => {
    const food = makeArchivedFood();
    const ingredient = makeArchivedIngredient();

    vi.spyOn(api, 'getFoods').mockResolvedValue([food]);
    vi.spyOn(api, 'getRecipes').mockResolvedValue([] as Recipe[]);
    vi.spyOn(api, 'getIngredients').mockResolvedValue([ingredient]);
    const restoreFood = vi.spyOn(api, 'restoreFood').mockResolvedValue({ ...food, archived_at: null });
    const getIngCheck = vi.spyOn(api, 'getIngredientDeletionCheck').mockResolvedValue({
      can_hard_delete: true,
      can_archive: false,
      is_archived: true,
      recommended_action: 'hard_delete',
      reason: null,
      active_blockers: {
        active_inventory_count: 0,
        present_state: false,
        open_shopping_count: 0,
      },
      history_references: {
        recipe_count: 0,
        linked_food_count: 0,
        inventory_batch_count: 0,
        completed_shopping_count: 0,
      },
    });
    const deleteIngredient = vi.spyOn(api, 'deleteIngredient').mockResolvedValue(undefined);

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });

    render(
      <QueryClientProvider client={queryClient}>
        <ArchivedItemsModal open familyId="fam-1" onClose={vi.fn()} />
      </QueryClientProvider>,
    );

    expect(await screen.findByText('红油抄手')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '恢复' }));
    await waitFor(() => {
      expect(restoreFood).toHaveBeenCalledWith('food-arch-1', 2);
    });

    fireEvent.click(screen.getByRole('radio', { name: /食材 \(1\)/ }));
    expect(await screen.findByText('老豆腐')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '彻底删除' }));
    await waitFor(() => {
      expect(getIngCheck).toHaveBeenCalledWith('ing-arch-1');
    });
    expect(await screen.findByText('彻底删除「老豆腐」？')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '确认彻底删除' }));
    await waitFor(() => {
      expect(deleteIngredient).toHaveBeenCalledWith('ing-arch-1', 3);
    });
  });

  it('clears stale feedback when closed and reopened, and refreshes row_version on 409 retry', async () => {
    const foodV2 = makeArchivedFood({ row_version: 2 });
    const foodV3 = makeArchivedFood({ row_version: 3 });

    vi.spyOn(api, 'getFoods')
      .mockResolvedValueOnce([foodV2])
      .mockResolvedValue([foodV3]);
    vi.spyOn(api, 'getRecipes').mockResolvedValue([] as Recipe[]);
    vi.spyOn(api, 'getIngredients').mockResolvedValue([] as Ingredient[]);
    vi.spyOn(api, 'getFoodDeletionCheck').mockResolvedValue({
      can_hard_delete: true,
      can_archive: false,
      is_archived: true,
      recommended_action: 'hard_delete',
      reason: null,
      managed_by_recipe_id: null,
      managed_recipe_row_version: null,
      active_blockers: {
        active_inventory_count: 0,
        open_shopping_count: 0,
        planned_meal_count: 0,
      },
      history_references: {
        meal_log_count: 0,
        cook_log_count: 0,
        food_plan_count: 0,
        inventory_batch_count: 0,
        completed_shopping_count: 0,
      },
    });
    const deleteFood = vi
      .spyOn(api, 'deleteFood')
      .mockRejectedValueOnce(
        new ApiError({
          status: 409,
          detail: '版本冲突，请重试',
          path: '/api/foods/food-arch-1',
          payload: { detail: { code: 'stale_version' } },
        }),
      )
      .mockResolvedValueOnce(undefined);

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });

    const { rerender } = render(
      <QueryClientProvider client={queryClient}>
        <ArchivedItemsModal open familyId="fam-1" onClose={vi.fn()} />
      </QueryClientProvider>,
    );

    expect(await screen.findByText('红油抄手')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '彻底删除' }));
    expect(await screen.findByText('彻底删除「红油抄手」？')).toBeInTheDocument();

    // First delete hits 409 -> refetches foodV3 (row_version=3)
    fireEvent.click(screen.getByRole('button', { name: '确认彻底删除' }));
    expect(await screen.findByText('版本冲突，请重试')).toBeInTheDocument();
    expect(deleteFood).toHaveBeenNthCalledWith(1, 'food-arch-1', 2);

    // Retry uses refreshed row_version=3
    fireEvent.click(screen.getByRole('button', { name: '确认彻底删除' }));
    await waitFor(() => {
      expect(deleteFood).toHaveBeenNthCalledWith(2, 'food-arch-1', 3);
    });
    expect(await screen.findByText('已彻底删除「红油抄手」。')).toBeInTheDocument();

    // Close and reopen clears stale feedback banner
    rerender(
      <QueryClientProvider client={queryClient}>
        <ArchivedItemsModal open={false} familyId="fam-1" onClose={vi.fn()} />
      </QueryClientProvider>,
    );
    rerender(
      <QueryClientProvider client={queryClient}>
        <ArchivedItemsModal open familyId="fam-1" onClose={vi.fn()} />
      </QueryClientProvider>,
    );
    expect(screen.queryByText('已彻底删除「红油抄手」。')).not.toBeInTheDocument();
  });
});
