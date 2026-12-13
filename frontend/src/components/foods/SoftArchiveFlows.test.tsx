import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { Food, Ingredient, Recipe } from '../../api/types';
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

describe('Soft-archive & restore UI flows (PR-M2-05A + edit-embedded v3)', () => {
  it('hides Level-1 archive button on active food detail, and renders archived badge + restore action on archived deep links', async () => {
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
      onRestore,
      resolveAssetUrl: (url: string) => url,
    };

    const { rerender } = render(<FoodDetailDrawer {...baseProps} food={makeFood()} />);
    expect(screen.queryByRole('button', { name: '归档' })).not.toBeInTheDocument();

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

  it('hides Level-1 archive button on active ingredient detail and supports restoring archived ingredient', async () => {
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
      onRestoreIngredient,
      renderIcon: () => null,
      formatExpiryRuleLabel: () => '无',
      formatLowStockRuleLabel: () => '无',
    };

    const { rerender } = render(
      <IngredientDetailView {...baseProps} selectedIngredient={makeSummary(makeIngredient())} />,
    );
    expect(screen.queryByRole('button', { name: '归档食材' })).not.toBeInTheDocument();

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

  it('hides Level-1 archive/delete buttons on active recipe detail and supports restoring archived recipe', async () => {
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
      onRestore,
    };

    const { rerender } = render(
      <RecipeDetailView {...baseProps} selectedCard={makeCard(makeRecipe())} />,
    );
    expect(screen.queryByRole('button', { name: '归档' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '删除菜谱' })).not.toBeInTheDocument();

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
