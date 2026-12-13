import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { FoodRecipeDeletionCheck, IngredientDeletionCheck } from '../../api/types';
import { SmartEntityDeletionDialog } from './SmartEntityDeletionDialog';

function makeFoodCheck(overrides: Partial<FoodRecipeDeletionCheck> = {}): FoodRecipeDeletionCheck {
  return {
    can_hard_delete: true,
    can_archive: true,
    is_archived: false,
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
    ...overrides,
  };
}

function makeIngredientCheck(overrides: Partial<IngredientDeletionCheck> = {}): IngredientDeletionCheck {
  return {
    can_hard_delete: false,
    can_archive: false,
    is_archived: false,
    recommended_action: 'blocked',
    reason: '检测到在库库存与待购清单项',
    active_blockers: {
      active_inventory_count: 2,
      present_state: false,
      open_shopping_count: 1,
    },
    history_references: {
      recipe_count: 1,
      linked_food_count: 0,
      inventory_batch_count: 3,
      completed_shopping_count: 0,
    },
    ...overrides,
  };
}

describe('SmartEntityDeletionDialog', () => {
  it('renders danger hard-delete confirmation when clean and confirms deletion', () => {
    const onConfirmHardDelete = vi.fn();
    render(
      <SmartEntityDeletionDialog
        open
        entityLabel="食物"
        entityName="测试便当"
        check={makeFoodCheck()}
        onConfirmHardDelete={onConfirmHardDelete}
        onConfirmArchive={vi.fn()}
        onCancel={vi.fn()}
      />,
    );

    expect(screen.getByText('彻底删除「测试便当」？')).toBeInTheDocument();
    expect(screen.getByText(/无法恢复/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '确认彻底删除' }));
    expect(onConfirmHardDelete).toHaveBeenCalledTimes(1);
  });

  it('redirects to archive with family history chips and points to Family archived items', () => {
    const onConfirmArchive = vi.fn();
    render(
      <SmartEntityDeletionDialog
        open
        entityLabel="食物"
        entityName="番茄炒蛋"
        check={makeFoodCheck({
          can_hard_delete: false,
          can_archive: true,
          recommended_action: 'archive',
          history_references: {
            meal_log_count: 4,
            cook_log_count: 2,
            food_plan_count: 1,
            inventory_batch_count: 0,
            completed_shopping_count: 0,
          },
        })}
        onConfirmHardDelete={vi.fn()}
        onConfirmArchive={onConfirmArchive}
        onCancel={vi.fn()}
      />,
    );

    expect(screen.getByText('「番茄炒蛋」有家庭历史记录，建议改用归档')).toBeInTheDocument();
    expect(screen.getByText('餐食记录 4 次')).toBeInTheDocument();
    expect(screen.getByText('做菜记录 2 次')).toBeInTheDocument();
    expect(screen.getByText(/我的家庭 → 已归档条目/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '改用归档隐藏' }));
    expect(onConfirmArchive).toHaveBeenCalledTimes(1);
  });

  it('renders structured ingredient blockers when active stock or open shopping blocks deletion', () => {
    const onCancel = vi.fn();
    render(
      <SmartEntityDeletionDialog
        open
        entityLabel="食材"
        entityName="鸡蛋"
        check={makeIngredientCheck()}
        onConfirmHardDelete={vi.fn()}
        onConfirmArchive={vi.fn()}
        onCancel={onCancel}
      />,
    );

    expect(screen.getByText('暂时无法删除或归档「鸡蛋」')).toBeInTheDocument();
    expect(screen.getByText('在库库存批次')).toBeInTheDocument();
    expect(screen.getByText(/2 批/)).toBeInTheDocument();
    expect(screen.getByText('待购购物清单')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '我知道了' }));
    expect(onCancel).toHaveBeenCalledTimes(1);
  });
});
