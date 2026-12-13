import { isApiError } from '../../api/request';
import type {
  FoodRecipeDeletionCheck,
  IngredientDeletionCheck,
} from '../../api/types';

export type DeletionBlockerRow = {
  label: string;
  detail: string;
  tone: 'danger' | 'warning';
};

export function extractDeletionErrorMessage(reason: unknown, fallback: string): string {
  if (isApiError(reason) && reason.detail) {
    return reason.detail;
  }
  if (reason instanceof Error && reason.message.trim()) {
    return reason.message;
  }
  return fallback;
}

export function isIngredientDeletionCheck(
  check: FoodRecipeDeletionCheck | IngredientDeletionCheck,
): check is IngredientDeletionCheck {
  return 'present_state' in check.active_blockers;
}

export function buildFoodRecipeHistoryChips(check: FoodRecipeDeletionCheck): string[] {
  const chips: string[] = [];
  const refs = check.history_references;
  if (refs.meal_log_count > 0) chips.push(`餐食记录 ${refs.meal_log_count} 次`);
  if (refs.cook_log_count > 0) chips.push(`做菜记录 ${refs.cook_log_count} 次`);
  if (refs.food_plan_count > 0) chips.push(`餐食计划 ${refs.food_plan_count} 条`);
  if (refs.inventory_batch_count > 0) chips.push(`历史库存批次 ${refs.inventory_batch_count} 批`);
  return chips;
}

export function buildFoodRecipeBlockerRows(check: FoodRecipeDeletionCheck): DeletionBlockerRow[] {
  const rows: DeletionBlockerRow[] = [];
  const blockers = check.active_blockers;
  if (blockers.active_inventory_count > 0) {
    rows.push({
      label: '在库库存',
      detail: `${blockers.active_inventory_count} 批（需先扣减或丢弃）`,
      tone: 'danger',
    });
  }
  if (blockers.open_shopping_count > 0) {
    rows.push({
      label: '待购购物清单',
      detail: `${blockers.open_shopping_count} 条（需先勾选或删除）`,
      tone: 'warning',
    });
  }
  if (blockers.planned_meal_count > 0) {
    rows.push({
      label: '待完成餐食计划',
      detail: `${blockers.planned_meal_count} 条（需先完成或移除）`,
      tone: 'warning',
    });
  }
  return rows;
}

export function buildIngredientHistoryChips(check: IngredientDeletionCheck): string[] {
  const chips: string[] = [];
  const refs = check.history_references;
  if (refs.recipe_count > 0) chips.push(`菜谱配料引用 ${refs.recipe_count} 道`);
  if (refs.linked_food_count > 0) chips.push(`关联食物 ${refs.linked_food_count} 个`);
  if (refs.inventory_batch_count > 0) chips.push(`历史库存批次 ${refs.inventory_batch_count} 批`);
  return chips;
}

export function buildIngredientBlockerRows(check: IngredientDeletionCheck): DeletionBlockerRow[] {
  const rows: DeletionBlockerRow[] = [];
  const blockers = check.active_blockers;
  if (blockers.active_inventory_count > 0) {
    rows.push({
      label: '在库库存批次',
      detail: `${blockers.active_inventory_count} 批（需先记录用量或丢弃）`,
      tone: 'danger',
    });
  }
  if (blockers.present_state) {
    rows.push({
      label: '当前在库状态',
      detail: '需先标记为“已没有”后再操作',
      tone: 'danger',
    });
  }
  if (blockers.open_shopping_count > 0) {
    rows.push({
      label: '待购购物清单',
      detail: `${blockers.open_shopping_count} 条（需先勾选或删除）`,
      tone: 'warning',
    });
  }
  return rows;
}
