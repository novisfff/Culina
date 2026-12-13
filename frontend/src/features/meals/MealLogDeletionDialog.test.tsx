import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { MealLog, MealLogDeletionCheck } from '../../api/types';
import { MealLogDeletionDialog } from './MealLogDeletionDialog';

function makeMeal(): MealLog {
  return {
    id: 'meal-1',
    family_id: 'fam-1',
    date: '2026-07-15',
    meal_type: 'dinner',
    food_entries: [
      { id: 'e-1', food_id: 'f-1', food_name: '番茄炒蛋', servings: 1, note: '', rating: 5 },
    ],
    participant_user_ids: [],
    notes: '',
    mood: '',
    photos: [],
    row_version: 2,
    created_at: '2026-07-15T11:30:00Z',
    updated_at: '2026-07-15T11:30:00Z',
  };
}

function makeCheck(overrides: Partial<MealLogDeletionCheck> = {}): MealLogDeletionCheck {
  return {
    can_delete: true,
    has_active_revert_operation: false,
    revert_operation_id: null,
    revert_kind: null,
    revertible_until: null,
    linked_plan_count: 1,
    linked_cook_log_count: 0,
    photo_count: 2,
    food_count: 1,
    ...overrides,
  };
}

describe('MealLogDeletionDialog', () => {
  it('shows linked plan reset, photo cleanup, and confirms deletion', () => {
    const onConfirmDelete = vi.fn();
    render(
      <MealLogDeletionDialog
        open
        meal={makeMeal()}
        check={makeCheck()}
        onConfirmDelete={onConfirmDelete}
        onCancel={vi.fn()}
      />,
    );

    expect(screen.getByText(/包含 1 道食物记录/)).toBeInTheDocument();
    expect(screen.getByText(/1 条已完成餐食计划将自动还原为「待完成」/)).toBeInTheDocument();
    expect(screen.getByText(/2 张餐食照片将一并解绑清理/)).toBeInTheDocument();
    expect(screen.queryByText(/1 小时可撤回窗口内/)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '确认删除记录' }));
    expect(onConfirmDelete).toHaveBeenCalledTimes(1);
  });

  it('surfaces 1h revert hint banner and switches to revert cook log when clicked', () => {
    const onRevertInstead = vi.fn();
    render(
      <MealLogDeletionDialog
        open
        meal={makeMeal()}
        check={makeCheck({
          has_active_revert_operation: true,
          revert_operation_id: 'cook-log-9',
          revert_kind: 'recipe_cook',
          revertible_until: '2026-07-15T12:30:00Z',
          linked_cook_log_count: 1,
        })}
        onConfirmDelete={vi.fn()}
        onRevertInstead={onRevertInstead}
        onCancel={vi.fn()}
      />,
    );

    expect(screen.getByText('这顿饭仍在 1 小时可撤回窗口内')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '改用撤回做菜（同步退回库存）' }));
    expect(onRevertInstead).toHaveBeenCalledWith('recipe_cook', 'cook-log-9');
  });

  it('keeps revert button label accurate when submitting delete and renders stale conflict recovery', () => {
    const onCancel = vi.fn();
    const { rerender } = render(
      <MealLogDeletionDialog
        open
        meal={makeMeal()}
        check={makeCheck({
          has_active_revert_operation: true,
          revert_operation_id: 'cook-log-9',
          revert_kind: 'recipe_cook',
        })}
        isSubmitting
        submittingAction="delete"
        onConfirmDelete={vi.fn()}
        onRevertInstead={vi.fn()}
        onCancel={onCancel}
      />,
    );

    expect(screen.getByRole('button', { name: '处理中…' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '改用撤回做菜（同步退回库存）' })).toBeDisabled();
    expect(screen.queryByText('正在撤回…')).not.toBeInTheDocument();

    rerender(
      <MealLogDeletionDialog
        open
        meal={makeMeal()}
        check={makeCheck({
          has_active_revert_operation: true,
          revert_operation_id: 'cook-log-9',
          revert_kind: 'recipe_cook',
        })}
        isSubmitting
        submittingAction="revert"
        onConfirmDelete={vi.fn()}
        onRevertInstead={vi.fn()}
        onCancel={onCancel}
      />,
    );

    expect(screen.getByRole('button', { name: '正在撤回…' })).toBeDisabled();

    rerender(
      <MealLogDeletionDialog
        open
        meal={makeMeal()}
        check={makeCheck()}
        isStaleConflict
        actionError="餐食记录刚被修改，请刷新后重试"
        onConfirmDelete={vi.fn()}
        onCancel={onCancel}
      />,
    );

    expect(screen.getByText('这条餐食记录已更新')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '关闭并查看最新状态' }));
    expect(onCancel).toHaveBeenCalledTimes(1);
  });
});
