import type { Dispatch, MutableRefObject, SetStateAction } from 'react';
import type { MealType } from '../api/types/meal';
import type {
  AppNavigationTarget,
  CookLaunchContext,
  MealCreateSource,
} from './appNavigationModel';
import type { IngredientNavigationRequest } from './useAppGlobalSearchNavigation';
import type { FamilyOverlayMode } from '../features/family/FamilySettings';

export const homeTargets = {
  food: (foodId: string): AppNavigationTarget => ({ workspace: 'eat', view: 'food', foodId }),
  plan: (foodPlanItemId: string): AppNavigationTarget => ({ workspace: 'eat', view: 'plan', foodPlanItemId }),
  history: (mealLogId?: string): AppNavigationTarget => ({ workspace: 'eat', view: 'history', mealLogId }),
  mealCreate: (source: MealCreateSource, foodId?: string): AppNavigationTarget => ({
    workspace: 'eat',
    view: 'meal-create',
    source,
    foodId,
  }),
  ingredients: (): AppNavigationTarget => ({ workspace: 'ingredients' }),
};

export type HomeRecommendedCookArgs = {
  foodId: string;
  recipeId: string;
  date: string;
  mealType: MealType;
  servings: number;
};

export type HomePlanCookArgs = {
  foodId: string;
  recipeId: string;
  foodPlanItemId: string;
  planDate: string;
  mealType: MealType;
  servings?: number;
  planItemRowVersion: number;
};

type UseAppHomeHandlersArgs = {
  ingredientNavigationRequestIdRef: MutableRefObject<number>;
  setIngredientNavigationRequest: Dispatch<SetStateAction<IngredientNavigationRequest | null>>;
  navigate: (target: AppNavigationTarget) => void;
  openIngredientShoppingDialog: (ingredientId: string) => void;
  setFamilyOverlayMode?: (mode: FamilyOverlayMode) => void;
};

/** Pure helper for tests and callers that need the target without side effects. */
export function buildHomeHandlers(args: Pick<UseAppHomeHandlersArgs, 'navigate'> & Partial<UseAppHomeHandlersArgs>) {
  const navigate = args.navigate;

  function openFood(foodId: string) {
    navigate(homeTargets.food(foodId));
  }

  function openPlan(foodPlanItemId: string) {
    navigate(homeTargets.plan(foodPlanItemId));
  }

  function openHistory(mealLogId?: string) {
    navigate(homeTargets.history(mealLogId));
  }

  function openMealCreate(source: MealCreateSource, foodId?: string) {
    navigate(homeTargets.mealCreate(source, foodId));
  }

  function openFamilyActivity() {
    args.setFamilyOverlayMode?.('activity');
    navigate({ workspace: 'family' });
  }

  function startRecommendedRecipe(input: HomeRecommendedCookArgs) {
    const launchContext: CookLaunchContext = {
      date: input.date,
      mealType: input.mealType,
      servings: input.servings,
      source: { kind: 'direct' },
    };
    navigate({
      workspace: 'eat',
      view: 'cook',
      foodId: input.foodId,
      recipeId: input.recipeId,
      launchContext,
    });
  }

  function startPlanRecipe(input: HomePlanCookArgs) {
    const launchContext: CookLaunchContext = {
      date: input.planDate,
      mealType: input.mealType,
      servings: input.servings ?? 1,
      source: {
        kind: 'plan',
        foodPlanItemId: input.foodPlanItemId,
        planItemRowVersion: input.planItemRowVersion,
      },
    };
    navigate({
      workspace: 'eat',
      view: 'cook',
      foodId: input.foodId,
      recipeId: input.recipeId,
      launchContext,
    });
  }

  return {
    openFood,
    openPlan,
    openHistory,
    openMealCreate,
    openFamilyActivity,
    startRecommendedRecipe,
    startPlanRecipe,
  };
}

export function useAppHomeHandlers(args: UseAppHomeHandlersArgs) {
  const semantic = buildHomeHandlers({ navigate: args.navigate, setFamilyOverlayMode: args.setFamilyOverlayMode });

  function nextIngredientRequestId() {
    args.ingredientNavigationRequestIdRef.current += 1;
    return args.ingredientNavigationRequestIdRef.current;
  }

  function openIngredientsCatalog() {
    args.setIngredientNavigationRequest({
      target: 'catalog',
      requestId: nextIngredientRequestId(),
    });
    args.navigate(homeTargets.ingredients());
  }

  function openIngredientCreate() {
    args.setIngredientNavigationRequest({
      target: 'create',
      requestId: nextIngredientRequestId(),
    });
    args.navigate(homeTargets.ingredients());
  }

  function openIngredientDetail(ingredientId: string) {
    args.setIngredientNavigationRequest({
      target: 'detail',
      ingredientId,
      requestId: nextIngredientRequestId(),
    });
    args.navigate(homeTargets.ingredients());
  }

  function openIngredientShopping(ingredientId: string) {
    args.openIngredientShoppingDialog(ingredientId);
  }

  function openIngredientPriority() {
    args.setIngredientNavigationRequest({
      target: 'priority',
      requestId: nextIngredientRequestId(),
    });
    args.navigate(homeTargets.ingredients());
  }

  return {
    ...semantic,
    openIngredientsCatalog,
    openIngredientCreate,
    openIngredientDetail,
    openIngredientShopping,
    openIngredientPriority,
  };
}
