// @vitest-environment jsdom

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/request';
import { useFoodPlanMutations } from './useFoodPlanMutations';

const {
  mockCreateFoodPlanItem,
  mockUpdateFoodPlanItem,
  mockDeleteFoodPlanItem,
  mockCompleteFoodPlanItem,
  mockInvalidateAfterFoodPlanChanged,
} = vi.hoisted(() => ({
  mockCreateFoodPlanItem: vi.fn(),
  mockUpdateFoodPlanItem: vi.fn(),
  mockDeleteFoodPlanItem: vi.fn(),
  mockCompleteFoodPlanItem: vi.fn(),
  mockInvalidateAfterFoodPlanChanged: vi.fn(async () => undefined),
}));

vi.mock('../../api/client', () => ({
  api: {
    createFoodPlanItem: mockCreateFoodPlanItem,
    updateFoodPlanItem: mockUpdateFoodPlanItem,
    deleteFoodPlanItem: mockDeleteFoodPlanItem,
    createFoodScene: vi.fn(),
    updateFoodScene: vi.fn(),
    deleteFoodScene: vi.fn(),
    completeFoodPlanItem: mockCompleteFoodPlanItem,
  },
}));

vi.mock('../../api/cacheInvalidation', () => ({
  invalidateAfterFoodPlanChanged: mockInvalidateAfterFoodPlanChanged,
  invalidateAfterFoodPlanCompleted: vi.fn(async () => undefined),
  invalidateAfterFoodSceneChanged: vi.fn(async () => undefined),
}));

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;
let mutations: ReturnType<typeof useFoodPlanMutations> | null = null;

function Harness() {
  mutations = useFoodPlanMutations();
  return null;
}

beforeEach(() => {
  mockCreateFoodPlanItem.mockReset();
  mockUpdateFoodPlanItem.mockReset();
  mockDeleteFoodPlanItem.mockReset();
  mockCompleteFoodPlanItem.mockReset();
  mockInvalidateAfterFoodPlanChanged.mockReset();
  mutations = null;
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  const queryClient = new QueryClient();
  act(() => {
    root?.render(
      <QueryClientProvider client={queryClient}>
        <Harness />
      </QueryClientProvider>,
    );
  });
});

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
  mutations = null;
});

describe('useFoodPlanMutations', () => {
  it('passes expectedRowVersion to api.deleteFoodPlanItem and refreshes cache on success', async () => {
    mockDeleteFoodPlanItem.mockResolvedValueOnce(undefined);

    await act(async () => {
      await mutations!.deleteFoodPlanItemMutation.mutateAsync({ itemId: 'plan-1', expectedRowVersion: 4 });
    });

    expect(mockDeleteFoodPlanItem).toHaveBeenCalledWith('plan-1', 4);
    expect(mockInvalidateAfterFoodPlanChanged).toHaveBeenCalledTimes(1);
  });

  it('invalidates food plan queries when update or delete hits 409 conflict', async () => {
    const conflict = new ApiError({
      status: 409,
      detail: '菜单计划已被其他修改更新，请刷新后重试',
      path: '/api/food-plan/plan-1',
      payload: { detail: { code: 'food_plan_item_stale' } },
    });
    mockUpdateFoodPlanItem.mockRejectedValueOnce(conflict);
    mockDeleteFoodPlanItem.mockRejectedValueOnce(conflict);

    await act(async () => {
      await expect(
        mutations!.updateFoodPlanItemMutation.mutateAsync({
          itemId: 'plan-1',
          payload: { note: '新备注', expected_row_version: 1 },
        }),
      ).rejects.toThrow('菜单计划已被其他修改更新，请刷新后重试');
    });
    expect(mockInvalidateAfterFoodPlanChanged).toHaveBeenCalledTimes(1);

    await act(async () => {
      await expect(
        mutations!.deleteFoodPlanItemMutation.mutateAsync({ itemId: 'plan-1', expectedRowVersion: 1 }),
      ).rejects.toThrow('菜单计划已被其他修改更新，请刷新后重试');
    });
    expect(mockInvalidateAfterFoodPlanChanged).toHaveBeenCalledTimes(2);

    mockCompleteFoodPlanItem.mockRejectedValueOnce(conflict);
    await act(async () => {
      await expect(
        mutations!.completeFoodPlanItemMutation.mutateAsync({
          itemId: 'plan-1',
          payload: { expected_food_plan_item_row_version: 1 },
        }),
      ).rejects.toThrow('菜单计划已被其他修改更新，请刷新后重试');
    });
    expect(mockInvalidateAfterFoodPlanChanged).toHaveBeenCalledTimes(3);
  });

  it('does not invalidate food plan queries on non-409 errors', async () => {
    const networkError = new ApiError({
      status: 500,
      detail: '服务器开小差了',
      path: '/api/food-plan/plan-1',
      payload: null,
    });
    mockUpdateFoodPlanItem.mockRejectedValueOnce(networkError);

    await act(async () => {
      await expect(
        mutations!.updateFoodPlanItemMutation.mutateAsync({
          itemId: 'plan-1',
          payload: { note: '新备注', expected_row_version: 1 },
        }),
      ).rejects.toThrow('服务器开小差了');
    });
    expect(mockInvalidateAfterFoodPlanChanged).not.toHaveBeenCalled();
  });
});
