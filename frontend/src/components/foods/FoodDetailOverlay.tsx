import type { ComponentProps } from 'react';
import type { Food, Ingredient, MealLog, Recipe } from '../../api/types';
import { getFoodCoverAsset } from '../../lib/ui';
import { buildRecipeCards, type RecipeCardViewModel } from '../recipes/workspaceModel';
import { FoodDetailDrawer } from './FoodDetailDrawer';
import {
  buildFoodRelationViewModelFromRecipeCards,
  describeExpiry,
  getDefaultMealType,
  getFoodAudienceText,
  getFoodFactRows,
  getFoodInventoryConfirmation,
  getFoodMealHistory,
  getFoodSceneTags,
  getFoodStatus,
  getMealUsage,
  getPrimaryFoodActionLabel,
  getRepurchaseLabel,
  getSecondaryFoodActionLabel,
  isOutsideFood,
  isReadyLikeFood,
  normalizeFoodType,
} from './FoodWorkspaceHelpers';
import { MEAL_OPTIONS } from './FoodWorkspaceOptions';

type DrawerProps = ComponentProps<typeof FoodDetailDrawer>;

export type FoodDetailOverlayProps = {
  food: Food | null;
  recipes: Recipe[];
  mealLogs: MealLog[];
  todayDate: string;
  recipeCards?: RecipeCardViewModel[];
  ingredients?: Ingredient[];
  foods?: Food[];
  isQuickAdding?: boolean;
  isArchiving?: boolean;
  isRevertingCookLog?: boolean;
  isRestoreLoading?: boolean;
  restoreUnavailableMessage?: string | null;
  overlayRootClassName?: string;
  onClose: DrawerProps['onClose'];
  onEdit: DrawerProps['onEdit'];
  onArchive?: DrawerProps['onArchive'];
  onRestore?: DrawerProps['onRestore'];
  onRevertCookLog?: DrawerProps['onRevertCookLog'];
  onEditRecipe: DrawerProps['onEditRecipe'];
  onOpenPlanDialog: DrawerProps['onOpenPlanDialog'];
  onStartCook: DrawerProps['onStartCook'];
  onQuickAdd: DrawerProps['onQuickAdd'];
  resolveAssetUrl: DrawerProps['resolveAssetUrl'];
};

export function buildFoodDetailDrawerProps(
  props: Omit<FoodDetailOverlayProps, 'food'> & { food: Food },
): DrawerProps {
  const { food } = props;
  const usage = getMealUsage(food, props.mealLogs);
  const expiry = describeExpiry(food);
  const normalizedType = normalizeFoodType(food);
  const status = getFoodStatus(food, usage, expiry, props.recipes);
  const factRows = getFoodFactRows(food, usage, expiry);
  const history = getFoodMealHistory(food, props.mealLogs);
  const resolvedRecipeCards =
    props.recipeCards ??
    buildRecipeCards(
      props.recipes,
      props.ingredients ?? [],
      props.mealLogs,
      props.foods ?? [food],
    );
  const relation = buildFoodRelationViewModelFromRecipeCards(
    food,
    resolvedRecipeCards,
    props.mealLogs,
  );
  const recipe =
    relation.linkedRecipeCard?.recipe ??
    (food.recipe_id ? props.recipes.find((item) => item.id === food.recipe_id) ?? null : null);
  const coverAsset = getFoodCoverAsset(food, props.recipes);
  const detailMealOptions =
    food.suitable_meal_types.length > 0
      ? MEAL_OPTIONS.filter((meal) => food.suitable_meal_types.includes(meal.value))
      : MEAL_OPTIONS;

  return {
    food,
    audienceText: getFoodAudienceText(food, props.mealLogs),
    cover: coverAsset?.url,
    coverAsset,
    detailMealOptions,
    expiry,
    factRows,
    history,
    inventoryConfirmation: isReadyLikeFood(food)
      ? getFoodInventoryConfirmation(food, props.todayDate)
      : null,
    isOutsideFood: isOutsideFood(food),
    isQuickAdding: props.isQuickAdding,
    isArchiving: props.isArchiving,
    isRevertingCookLog: props.isRevertingCookLog,
    isRestoreLoading: props.isRestoreLoading,
    restoreUnavailableMessage: props.restoreUnavailableMessage,
    isReadyLikeFood: isReadyLikeFood(food),
    normalizedType,
    recipe,
    relation,
    status,
    usage,
    getDefaultMealType,
    getPrimaryFoodActionLabel,
    getRepurchaseLabel,
    getSceneTags: getFoodSceneTags,
    getSecondaryFoodActionLabel,
    onClose: props.onClose,
    onEdit: props.onEdit,
    onArchive: props.onArchive,
    onRestore: props.onRestore,
    onRevertCookLog: props.onRevertCookLog,
    onEditRecipe: props.onEditRecipe,
    onOpenPlanDialog: props.onOpenPlanDialog,
    onStartCook: props.onStartCook,
    onQuickAdd: props.onQuickAdd,
    resolveAssetUrl: props.resolveAssetUrl,
    overlayRootClassName: props.overlayRootClassName,
  };
}

export function FoodDetailOverlay(props: FoodDetailOverlayProps) {
  if (!props.food) return null;
  const drawerProps = buildFoodDetailDrawerProps({ ...props, food: props.food });
  return <FoodDetailDrawer {...drawerProps} />;
}
