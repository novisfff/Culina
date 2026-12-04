// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { Food, Recipe } from '../../api/types';
import { buildRecipeCards } from '../recipes/workspaceModel';
import { buildFoodDetailDrawerProps, FoodDetailOverlay } from './FoodDetailOverlay';
import { FoodWorkspaceOperationalOverlays } from './FoodWorkspaceOperationalOverlays';

const linkedRecipe: Recipe = {
  id: 'rec-1',
  family_id: 'fam-1',
  title: '番茄炒蛋',
  servings: 2,
  prep_minutes: 15,
  difficulty: 'easy',
  ingredient_items: [
    { id: 'ri-1', ingredient_id: 'ing-1', ingredient_name: '鸡蛋', quantity: 2, unit: '个', note: '' },
  ],
  steps: [{ id: 'step-1', title: '炒蛋', text: '炒熟鸡蛋', key_points: [] }],
  tips: '大火快炒',
  scene_tags: ['快手'],
  images: [],
  cook_logs: [],
  availability: {
    recipe_id: 'rec-1',
    availability: 'ready',
    availability_score: 1,
    ready_count: 1,
    total_count: 1,
    shortages: [],
  },
  row_version: 1,
  created_at: '2026-08-01T00:00:00Z',
  updated_at: '2026-08-01T00:00:00Z',
};

const selfMadeFood: Food = {
  id: 'food-1',
  family_id: 'fam-1',
  name: '番茄炒蛋',
  type: 'selfMade',
  recipe_id: 'rec-1',
  category: '家常菜',
  suitable_meal_types: ['lunch', 'dinner'],
  flavor_tags: [],
  scene_tags: ['快手'],
  images: [],
  routine_note: '',
  notes: '',
  scene: '',
  source_name: '',
  purchase_source: '',
  stock_quantity: null,
  stock_unit: '',
  default_unit: '份',
  default_storage: '冷藏',
  unit_conversions: [],
  storage_location: '',
  expiry_date: null,
  favorite: true,
  row_version: 1,
  created_at: '2026-08-01T00:00:00Z',
  updated_at: '2026-08-01T00:00:00Z',
};

describe('FoodDetailOverlay', () => {
  it('derives identical FoodDetailDrawer props from backend recipe.availability with or without prebuilt recipeCards', () => {
    const common = {
      food: selfMadeFood,
      recipes: [linkedRecipe],
      mealLogs: [],
      todayDate: '2026-08-30',
      onClose: vi.fn(),
      onEdit: vi.fn(),
      onEditRecipe: vi.fn(),
      onOpenPlanDialog: vi.fn(),
      onStartCook: vi.fn(),
      onQuickAdd: vi.fn(),
      resolveAssetUrl: (url: string) => url,
    };

    const fromRecipes = buildFoodDetailDrawerProps({
      ...common,
      ingredients: [],
      foods: [selfMadeFood],
    });
    const fromCards = buildFoodDetailDrawerProps({
      ...common,
      recipeCards: buildRecipeCards([linkedRecipe], [], [], [selfMadeFood]),
    });

    expect(fromRecipes.recipe?.id).toBe('rec-1');
    expect(fromRecipes.relation.linkedRecipeCard?.availability).toBe('ready');
    expect(fromRecipes.relation.linkedRecipeCard?.availabilityLabel).toBe('可直接做');
    expect(fromCards.relation.linkedRecipeCard?.availability).toBe(fromRecipes.relation.linkedRecipeCard?.availability);
    expect(fromCards.relation.relationFacts).toEqual(fromRecipes.relation.relationFacts);
  });

  it('renders null when food is null and mounts FoodDetailDrawer when food is provided', () => {
    const { rerender, container } = render(
      <FoodDetailOverlay
        food={null}
        recipes={[linkedRecipe]}
        mealLogs={[]}
        todayDate="2026-08-30"
        onClose={vi.fn()}
        onEdit={vi.fn()}
        onEditRecipe={vi.fn()}
        onOpenPlanDialog={vi.fn()}
        onStartCook={vi.fn()}
        onQuickAdd={vi.fn()}
        resolveAssetUrl={(url) => url}
      />,
    );
    expect(container.firstChild).toBeNull();

    rerender(
      <FoodDetailOverlay
        food={selfMadeFood}
        recipes={[linkedRecipe]}
        mealLogs={[]}
        todayDate="2026-08-30"
        overlayRootClassName="home-dashboard-overlay-root"
        onClose={vi.fn()}
        onEdit={vi.fn()}
        onEditRecipe={vi.fn()}
        onOpenPlanDialog={vi.fn()}
        onStartCook={vi.fn()}
        onQuickAdd={vi.fn()}
        resolveAssetUrl={(url) => url}
      />,
    );
    expect(screen.getAllByText('番茄炒蛋').length).toBeGreaterThan(0);
    expect(screen.getByText('食材齐全')).toBeInTheDocument();
  });

  it('keeps FoodDetailDrawer mounted before FoodPlanDialog in FoodWorkspaceOperationalOverlays so plan dialogs stack on top', () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const { container } = render(
      <QueryClientProvider client={queryClient}>
        <FoodWorkspaceOperationalOverlays
        mealOverlays={{
          resultBar: { result: null },
          quickRecord: {
            record: null,
            recipes: [linkedRecipe],
            dateOptions: ['2026-08-30'],
            onClose: vi.fn(),
            onDateChange: vi.fn(),
            onMealTypeChange: vi.fn(),
            onTargetChange: vi.fn(),
            onSubmit: vi.fn(),
          },
          quickMeal: null,
        }}
        detail={{
          food: selfMadeFood,
          recipes: [linkedRecipe],
          mealLogs: [],
          recipeCards: buildRecipeCards([linkedRecipe], [], [], [selfMadeFood]),
          todayDate: '2026-08-30',
          onClose: vi.fn(),
          onEdit: vi.fn(),
          onEditRecipe: vi.fn(),
          onOpenPlanDialog: vi.fn(),
          onStartCook: vi.fn(),
          onQuickAdd: vi.fn(),
          resolveAssetUrl: (url) => url,
        }}
        planOverlays={{
          planDialog: {
            isOpen: true,
            selectedPlanFood: selfMadeFood,
            foods: [selfMadeFood],
            recipes: [linkedRecipe],
            planFoodSearch: '',
            planForm: { foodId: selfMadeFood.id, planDate: '2026-08-30', mealType: 'dinner', note: '' },
            todayDate: '2026-08-30',
            onClose: vi.fn(),
            onSubmit: vi.fn(),
            onClearPlanFoodSelection: vi.fn(),
            onPlanFoodSearchChange: vi.fn(),
            onSelectPlanFood: vi.fn(),
            onPlanDateChange: vi.fn(),
            onMealTypeChange: vi.fn(),
            onPlanNoteChange: vi.fn(),
            resolveFoodAssetUrl: (url) => url,
            getFoodCover: () => undefined,
            getFoodCoverAsset: () => undefined,
            getDefaultMealType: () => 'dinner',
            getPlanDateParts: () => ({ month: 8, day: 30, weekday: '周日' }),
            normalizeFoodType: () => 'selfMade',
          },
          planDetail: null,
        }}
        enrichment={{
          open: false,
          meal: null,
          members: [],
          isUpdating: false,
          updateMealLog: vi.fn(),
          onClose: vi.fn(),
          overlayRootClassName: 'food-workspace-overlay-root',
          formId: 'test-enrichment-form',
        }}
        scenes={{
          isSceneManagerOpen: false,
          sceneFormMode: null,
          sceneCards: [],
          sceneDraft: { name: '', description: '', imagePrompt: '' },
          sceneImageState: { isGenerating: false, errorMessage: null },
          onCloseManager: vi.fn(),
          onOpenCreateScene: vi.fn(),
          onOpenEditScene: vi.fn(),
          onDeleteScene: vi.fn(),
          onCloseSceneForm: vi.fn(),
          onSubmitScene: vi.fn(),
          onGenerateSceneImage: vi.fn(),
          onSceneDraftChange: vi.fn(),
          resolveFoodAssetUrl: (url) => url,
        }}
      />
      </QueryClientProvider>,
    );

    const detailDrawer = container.querySelector('.food-detail-drawer');
    const planDialog = container.querySelector('.food-plan-modal, [aria-label="加入餐食计划"], .workspace-modal');
    expect(detailDrawer).not.toBeNull();
    expect(planDialog).not.toBeNull();
    expect(
      Boolean(
        detailDrawer &&
          planDialog &&
          (detailDrawer.compareDocumentPosition(planDialog) & Node.DOCUMENT_POSITION_FOLLOWING),
      ),
    ).toBe(true);
  });

  it('mounts FoodDetailDrawer before FoodQuickMealDialog so cook confirmation stacks on top', () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const { container } = render(
      <QueryClientProvider client={queryClient}>
        <FoodWorkspaceOperationalOverlays
          mealOverlays={{
            resultBar: { result: null },
            quickRecord: {
              record: null,
              recipes: [linkedRecipe],
              dateOptions: ['2026-08-30'],
              onClose: vi.fn(),
              onDateChange: vi.fn(),
              onMealTypeChange: vi.fn(),
              onTargetChange: vi.fn(),
              onSubmit: vi.fn(),
            },
            quickMeal: {
              dialog: {
                action: 'cook',
                date: '2026-08-30',
                food: selfMadeFood,
                mealType: 'dinner',
                recipeId: linkedRecipe.id,
                servings: 2,
              },
              dateOptions: ['2026-08-30'],
              todayDate: '2026-08-30',
              isQuickAdding: false,
              isUpdatingPlan: false,
              recipes: [linkedRecipe],
              onChange: vi.fn(),
              onClose: vi.fn(),
              onSubmit: vi.fn(),
            },
          }}
          detail={{
            food: selfMadeFood,
            recipes: [linkedRecipe],
            mealLogs: [],
            recipeCards: buildRecipeCards([linkedRecipe], [], [], [selfMadeFood]),
            todayDate: '2026-08-30',
            onClose: vi.fn(),
            onEdit: vi.fn(),
            onEditRecipe: vi.fn(),
            onOpenPlanDialog: vi.fn(),
            onStartCook: vi.fn(),
            onQuickAdd: vi.fn(),
            resolveAssetUrl: (url) => url,
          }}
          planOverlays={{
            planDialog: {
              isOpen: false,
              selectedPlanFood: selfMadeFood,
              foods: [selfMadeFood],
              recipes: [linkedRecipe],
              planFoodSearch: '',
              planForm: { foodId: selfMadeFood.id, planDate: '2026-08-30', mealType: 'dinner', note: '' },
              todayDate: '2026-08-30',
              onClose: vi.fn(),
              onSubmit: vi.fn(),
              onClearPlanFoodSelection: vi.fn(),
              onPlanFoodSearchChange: vi.fn(),
              onSelectPlanFood: vi.fn(),
              onPlanDateChange: vi.fn(),
              onMealTypeChange: vi.fn(),
              onPlanNoteChange: vi.fn(),
              resolveFoodAssetUrl: (url) => url,
              getFoodCover: () => undefined,
              getFoodCoverAsset: () => undefined,
              getDefaultMealType: () => 'dinner',
              getPlanDateParts: () => ({ month: 8, day: 30, weekday: '周日' }),
              normalizeFoodType: () => 'selfMade',
            },
            planDetail: null,
          }}
          enrichment={{
            open: false,
            meal: null,
            members: [],
            isUpdating: false,
            updateMealLog: vi.fn(),
            onClose: vi.fn(),
            overlayRootClassName: 'food-workspace-overlay-root',
            formId: 'test-enrichment-form',
          }}
          scenes={{
            isSceneManagerOpen: false,
            sceneFormMode: null,
            sceneCards: [],
            sceneDraft: { name: '', description: '', imagePrompt: '' },
            sceneImageState: { isGenerating: false, errorMessage: null },
            onCloseManager: vi.fn(),
            onOpenCreateScene: vi.fn(),
            onOpenEditScene: vi.fn(),
            onDeleteScene: vi.fn(),
            onCloseSceneForm: vi.fn(),
            onSubmitScene: vi.fn(),
            onGenerateSceneImage: vi.fn(),
            onSceneDraftChange: vi.fn(),
            resolveFoodAssetUrl: (url) => url,
          }}
        />
      </QueryClientProvider>,
    );

    const detailDrawer = container.querySelector('.food-detail-drawer');
    const cookDialog = container.querySelector('.food-quick-meal-modal');
    expect(detailDrawer).not.toBeNull();
    expect(cookDialog).not.toBeNull();
    expect(
      Boolean(
        detailDrawer &&
          cookDialog &&
          (detailDrawer.compareDocumentPosition(cookDialog) & Node.DOCUMENT_POSITION_FOLLOWING),
      ),
    ).toBe(true);
  });
});
