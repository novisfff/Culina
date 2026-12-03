import type { FormEvent } from 'react';
import type { FoodPayload, Ingredient, Recipe, UpdateRecipePayload } from '../../api/types';
import { getMediaIds, getPendingImageJobId } from '../../lib/aiImages';
import { buildRecipePayload, type RecipeDraftIngredient, type RecipeFormState } from '../recipes/RecipeWorkspaceModel';
import {
  buildFoodPayloadFromForm,
  parseOptionalFoodThreshold,
  validateFoodDefaultUnitAgainstConversions,
  type FoodFormState,
} from './FoodWorkspaceModel';
import { resolveErrorMessage } from '../recipes/RecipeWorkspaceModel';

type Args = {
  event: FormEvent<HTMLFormElement>;
  canSubmit: boolean;
  form: Pick<FoodFormState, 'type' | 'defaultLowStockThreshold' | 'recipeId' | 'name'> & FoodFormState;
  isReadyLike: boolean;
  isSelfMade: boolean;
  recipeForm: RecipeFormState;
  ingredientRows: RecipeDraftIngredient[];
  ingredients: Ingredient[];
  recipes: Recipe[];
  selectedRecipeId: string | null;
  selectedRecipeRowVersion?: number | null;
  onRecipeSaved?: (recipe: Recipe) => void;
  submitFood: (event: FormEvent<HTMLFormElement>, canSubmit: boolean, payloadOverride?: FoodPayload) => Promise<void>;
  updateRecipe: (recipeId: string, payload: UpdateRecipePayload) => Promise<Recipe | unknown>;
  createRecipe: (payload: ReturnType<typeof buildRecipePayload>) => Promise<Recipe>;
  setView: (view: 'list' | 'create' | 'edit') => void;
  resetFoodImage: () => void;
  resetRecipeImage: () => void;
  showNotice: (notice: { tone: 'success' | 'warning' | 'danger'; title: string; message: string }) => void;
};

export async function submitFoodFormAction(args: Args) {
  args.event.preventDefault();
  if (!args.canSubmit) return;
  if (args.isReadyLike) {
    const unitError = validateFoodDefaultUnitAgainstConversions(
      args.form.defaultUnit ?? '',
      args.form.unitConversions ?? [],
    );
    if (unitError) {
      args.showNotice({ tone: 'warning', title: '默认单位与换算规则冲突', message: unitError });
      return;
    }
    const threshold = parseOptionalFoodThreshold(args.form.defaultLowStockThreshold ?? '');
    if (threshold.error) {
      args.showNotice({ tone: 'warning', title: '低库存提醒值格式不对', message: threshold.error });
      return;
    }
  }
  if (!args.isSelfMade) {
    await args.submitFood(args.event, true);
    args.resetFoodImage();
    return;
  }
  const recipePayload = buildRecipePayload(args.recipeForm, args.ingredientRows, args.ingredients, getPendingImageJobId(args.recipeForm.images));
  if (!recipePayload.title || recipePayload.ingredient_items.length === 0) {
    args.showNotice({ tone: 'warning', title: '暂时无法保存菜谱', message: '家常菜谱至少要有名称和一种食材。' });
    return;
  }
  try {
    const recipeId = args.form.recipeId || args.selectedRecipeId;
    if (recipeId) {
      const matchedEditorVersion =
        args.selectedRecipeId === recipeId ? args.selectedRecipeRowVersion : null;
      const expectedRowVersion =
        matchedEditorVersion ?? args.recipes.find((entry) => entry.id === recipeId)?.row_version ?? null;
      if (expectedRowVersion == null || !Number.isInteger(expectedRowVersion) || expectedRowVersion < 1) {
        args.showNotice({ tone: 'warning', title: '保存菜谱失败', message: '菜谱版本信息缺失，请刷新后重试。' });
        return;
      }
      const updated = await args.updateRecipe(recipeId, {
        ...recipePayload,
        expected_row_version: expectedRowVersion,
      });
      if (updated && typeof updated === 'object' && 'row_version' in updated) {
        args.onRecipeSaved?.(updated as Recipe);
      }
      const payload = buildFoodPayloadFromForm({ ...args.form, recipeId, name: recipePayload.title }, args.recipes, getMediaIds(args.form.images), getPendingImageJobId(args.form.images));
      await args.submitFood(args.event, true, payload);
      args.showNotice({ tone: 'success', title: '家常菜谱已更新', message: `${recipePayload.title} 的菜谱和食物信息已保存。` });
    } else {
      await args.createRecipe(recipePayload);
      args.setView('list');
      args.showNotice({ tone: 'success', title: '家常菜谱已保存', message: `${recipePayload.title} 已出现在食物库。` });
    }
    args.resetFoodImage();
    args.resetRecipeImage();
  } catch (reason) {
    args.showNotice({ tone: 'danger', title: '保存菜谱失败', message: resolveErrorMessage(reason, '保存菜谱失败') });
  }
}
