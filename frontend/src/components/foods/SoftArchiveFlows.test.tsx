import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { Food, Ingredient, Recipe } from '../../api/types';
import { ApiError } from '../../api/request';
import { FoodDetailDrawer } from './FoodDetailDrawer';
import { buildFoodWorkspaceData } from './useFoodWorkspaceData';
import { IngredientDetailView } from '../ingredients/IngredientDetailView';
import { buildIngredientSummaries } from '../ingredients/workspaceModel';
import { RecipeDetailView } from '../recipes/RecipeDetailView';
import { buildRecipeCards } from '../recipes/workspaceModel';
import { EatRecipeTaskBody } from '../../features/eat/taskBodies/EatRecipeTaskBody';

function makeFood(overrides: Partial<Food> = {}): Food {
  return {
    id: 'food-1',
    family_id: 'fam-1',
    name: '招牌烤鸭',
    type: 'takeout',
    category: '烧腊',
    source_name: '烤鸭店',
    purchase_source: '',
    suitable_meal_types: ['dinner'],
    flavor_tags: [],
    scene_tags: [],
    scene: '',
    notes: '',
    routine_note: '',
    stock_unit: '份',
    storage_location: '',
    favorite: false,
    row_version: 3,
    archived_at: null,
    images: [],
    created_at: '2026-07-01T08:00:00Z',
    updated_at: '2026-07-01T08:00:00Z',
    ...overrides,
  };
}

function makeIngredient(overrides: Partial<Ingredient> = {}): Ingredient {
  return {
    id: 'ing-1',
    family_id: 'fam-1',
    name: '有机青菜',
    category: '蔬菜',
    default_unit: '把',
    quantity_tracking_mode: 'track_quantity',
    unit_conversions: [],
    default_storage: '冷藏',
    default_expiry_mode: 'none',
    notes: '',
    row_version: 2,
    archived_at: null,
    image: null,
    created_at: '2026-07-01T08:00:00Z',
    updated_at: '2026-07-01T08:00:00Z',
    ...overrides,
  };
}

function makeRecipe(overrides: Partial<Recipe> = {}): Recipe {
  return {
    id: 'rec-1',
    family_id: 'fam-1',
    title: '番茄炒蛋',
    servings: 2,
    prep_minutes: 15,
    difficulty: 'easy',
    tips: '',
    scene_tags: ['家常菜'],
    ingredient_items: [],
    steps: [{ id: 'step-1', title: '翻炒', text: '翻炒出锅', summary: '翻炒', key_points: [] }],
    cook_logs: [],
    images: [],
    row_version: 4,
    archived_at: null,
    created_at: '2026-07-01T08:00:00Z',
    updated_at: '2026-07-01T08:00:00Z',
    ...overrides,
  };
}

function makeConflictError(detail: string, path: string): ApiError {
  return new ApiError({ status: 409, detail, path, payload: { detail } });
}

describe('Soft-archive & restore UI flows (PR-M2-05A)', () => {
  it('confirms food archive, surfaces 409 conflict error, and renders archived badge + restore action', async () => {
    const onArchive = vi
      .fn()
      .mockRejectedValueOnce(makeConflictError('该食物仍有待完成菜单计划，无法归档', '/api/foods/food-1/archive'))
      .mockResolvedValueOnce(undefined);
    const onRestore = vi.fn().mockResolvedValue(undefined);
    const baseProps = {
      audienceText: '家庭共享',
      detailMealOptions: [{ value: 'dinner' as const, label: '晚餐' }],
      expiry: null,
      factRows: [],
      history: [],
      inventoryConfirmation: null,
      isOutsideFood: true,
      isReadyLikeFood: false,
      normalizedType: 'takeout' as const,
      recipe: null,
      relation: {
        linkedRecipeCard: null,
        lastMealLog: null,
        relationFacts: [],
        shortagePreview: [],
        summary: '',
        detail: '',
      },
      status: { label: '可安排', detail: '随时可吃', tone: 'stable' },
      usage: { count: 0, last: null },
      getDefaultMealType: () => 'dinner' as const,
      getPrimaryFoodActionLabel: () => '记一餐',
      getRepurchaseLabel: () => '常吃',
      getSecondaryFoodActionLabel: () => '编辑',
      getSceneTags: () => [],
      onClose: vi.fn(),
      onOpenPlanDialog: vi.fn(),
      onStartCook: vi.fn(),
      onEditRecipe: vi.fn(),
      onQuickAdd: vi.fn(),
      onEdit: vi.fn(),
      onArchive,
      onRestore,
      resolveAssetUrl: (url: string) => url,
    };

    const { rerender } = render(<FoodDetailDrawer {...baseProps} food={makeFood()} />);
    fireEvent.click(screen.getByRole('button', { name: '归档' }));
    fireEvent.click(screen.getByRole('button', { name: '确认归档' }));

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('该食物仍有待完成菜单计划，无法归档');
    });
    expect(screen.getByRole('alert')).toHaveClass('food-detail-archive-error');
    expect(onArchive).toHaveBeenCalledTimes(1);

    rerender(
      <FoodDetailDrawer
        {...baseProps}
        food={makeFood({ type: 'selfMade', recipe_id: 'rec-1', archived_at: '2026-07-02T08:00:00Z' })}
        normalizedType="selfMade"
        onRestore={undefined}
        isRestoreLoading
      />,
    );
    expect(screen.getAllByText('已归档').length).toBeGreaterThan(0);
    expect(screen.queryByRole('button', { name: '加入餐食计划' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '查看关联做法' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '加载关联做法中…' })).toBeDisabled();

    rerender(<FoodDetailDrawer {...baseProps} food={makeFood({ archived_at: '2026-07-02T08:00:00Z' })} />);
    fireEvent.click(screen.getByRole('button', { name: '恢复食物' }));
    await waitFor(() => {
      expect(onRestore).toHaveBeenCalledTimes(1);
    });

    const unknownRecipe = makeRecipe({
      archived_at: '2026-07-02T08:00:00Z',
      availability: null,
      ingredient_items: [
        { id: 'ri-unknown-1', ingredient_id: 'ing-1', ingredient_name: '鸡蛋', quantity: 2, unit: '个', note: '' },
      ],
    });
    const unknownCard = buildRecipeCards([unknownRecipe], [], [], [])[0];
    const { container } = render(
      <FoodDetailDrawer
        {...baseProps}
        food={makeFood({ type: 'selfMade', recipe_id: unknownRecipe.id, archived_at: '2026-07-02T08:00:00Z' })}
        normalizedType="selfMade"
        isOutsideFood={false}
        recipe={unknownRecipe}
        relation={{
          linkedRecipeCard: unknownCard,
          lastMealLog: null,
          relationFacts: [],
          shortagePreview: [],
          summary: `${unknownRecipe.title} · ${unknownCard.availabilityLabel}`,
          detail: unknownCard.availabilityDetail,
        }}
      />,
    );
    expect(container.textContent).toContain('暂无法判断');
    expect(container.textContent).toContain('2 个');
    expect(container.textContent).not.toContain('食材齐全');
    expect(container.textContent).not.toContain('缺少 2 个');
  });

  it('excludes archived foods from repeatFoods, repeatFoodCount, and needsInfo lens while updating resetKey', () => {
    const activeFood = makeFood({ id: 'food-active', name: '红烧肉', favorite: true, archived_at: null });
    const archivedFav = makeFood({ id: 'food-arch', name: '归档甜点', favorite: true, archived_at: '2026-07-02T08:00:00Z', category: '', source_name: '', suitable_meal_types: [] });
    const result = buildFoodWorkspaceData({
      foods: [activeFood, archivedFav],
      searchAwareFoods: [activeFood, archivedFav],
      recipes: [],
      ingredients: [],
      inventoryItems: [],
      mealLogs: [],
      appliedFoodSearch: '',
      matchedFoodIds: [],
      typeFilter: 'all',
      mealFilter: 'all',
      lensFilter: 'needsInfo',
      sceneFilter: 'all',
      governanceIssueFilter: 'all',
      showArchived: true,
    });
    expect(result.repeatFoodCount).toBe(1);
    expect(result.repeatFoods.map((item) => item.food.id)).toEqual(['food-active']);
    expect(result.filteredFoods.map((item) => item.id)).not.toContain('food-arch');
    expect(result.foodCardResetKey).toContain('archived');
  });

  it('confirms ingredient archive, surfaces 409 error, and supports restoring archived ingredient', async () => {
    const onArchiveIngredient = vi
      .fn()
      .mockRejectedValueOnce(makeConflictError('该食材仍有可用库存，无法归档', '/api/ingredients/ing-1/archive'));
    const onRestoreIngredient = vi.fn().mockResolvedValue(undefined);

    const makeSummary = (ing: Ingredient) =>
      buildIngredientSummaries({
        ingredients: [ing],
        inventoryItems: [],
        recipes: [],
        referenceDate: '2026-07-02',
      })[0];

    const baseProps = {
      activePanelBackLabel: '返回食材库',
      detailStorageLabel: '冷藏',
      detailMetricItems: [],
      recipes: [],
      goBackToWorkspace: vi.fn(),
      openInventoryOverlay: vi.fn(),
      openConsumeOverlay: vi.fn(),
      openShoppingOverlay: vi.fn(),
      openEditView: vi.fn(),
      onArchiveIngredient,
      onRestoreIngredient,
      renderIcon: () => null,
      formatExpiryRuleLabel: () => '无',
      formatLowStockRuleLabel: () => '无',
    };

    const { rerender } = render(
      <IngredientDetailView {...baseProps} selectedIngredient={makeSummary(makeIngredient())} />,
    );
    fireEvent.click(screen.getByRole('button', { name: '归档食材' }));
    fireEvent.click(screen.getByRole('button', { name: '确认归档' }));

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('该食材仍有可用库存，无法归档');
    });
    expect(screen.getByRole('alert')).toHaveClass('ingredient-detail-archive-error');

    rerender(
      <IngredientDetailView
        {...baseProps}
        selectedIngredient={makeSummary(makeIngredient({ archived_at: '2026-07-02T08:00:00Z' }))}
      />,
    );
    expect(screen.getAllByText('已归档').length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole('button', { name: '恢复食材' }));
    await waitFor(() => {
      expect(onRestoreIngredient).toHaveBeenCalledTimes(1);
    });
  });

  it('confirms recipe archive, surfaces 409 error, and supports restoring archived recipe', async () => {
    const onArchive = vi
      .fn()
      .mockRejectedValueOnce(makeConflictError('关联食物仍有待完成菜单计划，无法归档', '/api/recipes/rec-1/archive'));
    const onRestore = vi.fn().mockResolvedValue(undefined);

    const makeCard = (recipe: Recipe) => buildRecipeCards([recipe], [], [], [])[0];

    const baseProps = {
      selectedReadyCount: 0,
      selectedIngredientCount: 0,
      selectedShortageCount: 0,
      selectedRecentCookLog: null,
      selectedRecipePlanItems: [],
      showPlanAction: true,
      showShoppingAction: false,
      showEditAction: true,
      showDeleteAction: false,
      onBack: vi.fn(),
      onCook: vi.fn(),
      onPlan: vi.fn(),
      onShopping: vi.fn(),
      onEdit: vi.fn(),
      onDelete: vi.fn(),
      onArchive,
      onRestore,
    };

    const { rerender } = render(
      <RecipeDetailView {...baseProps} selectedCard={makeCard(makeRecipe())} />,
    );
    fireEvent.click(screen.getByRole('button', { name: '归档' }));
    fireEvent.click(screen.getByRole('button', { name: '确认归档' }));

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('关联食物仍有待完成菜单计划，无法归档');
    });

    rerender(
      <RecipeDetailView
        {...baseProps}
        selectedCard={makeCard(makeRecipe({ archived_at: '2026-07-02T08:00:00Z' }))}
      />,
    );
    expect(screen.getAllByText('已归档').length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole('button', { name: '恢复做法' }));
    await waitFor(() => {
      expect(onRestore).toHaveBeenCalledTimes(1);
    });
  });

  it('forces read-only restore view in EatRecipeTaskBody even when opened in edit mode for an archived recipe', async () => {
    const archivedRecipe = makeRecipe({ archived_at: '2026-07-02T08:00:00Z' });
    const restoreRecipe = vi.fn().mockResolvedValue(undefined);
    render(
      <EatRecipeTaskBody
        foodId="food-1"
        recipeId={archivedRecipe.id}
        mode="edit"
        recipes={[archivedRecipe]}
        foods={[makeFood({ type: 'selfMade', recipe_id: archivedRecipe.id, archived_at: '2026-07-02T08:00:00Z' })]}
        ingredients={[]}
        inventoryItems={[]}
        mealLogs={[]}
        updateRecipe={vi.fn()}
        restoreRecipe={restoreRecipe}
        onClose={vi.fn()}
        onCook={vi.fn()}
        onEdit={vi.fn()}
      />,
    );
    expect(screen.queryByRole('button', { name: '保存做法' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '恢复做法' }));
    await waitFor(() => {
      expect(restoreRecipe).toHaveBeenCalledWith(archivedRecipe.id, archivedRecipe.row_version);
    });
  });
});
