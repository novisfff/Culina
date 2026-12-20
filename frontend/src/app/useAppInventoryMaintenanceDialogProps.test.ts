import { describe, expect, it, vi } from 'vitest';
import { useAppInventoryMaintenanceDialogProps } from './useAppInventoryMaintenanceDialogProps';

function buildArgs(overrides: {
  historyError?: string | null;
  queryError?: unknown;
} = {}) {
  return {
    shoppingIntakeState: { open: false } as never,
    reconciliationController: {
      state: { open: false },
      actions: {},
      changeScope: vi.fn(),
    } as never,
    operationHistory: {
      open: true,
      selectedOperationId: null,
      initialOperationId: null,
      detail: null,
      detailLoading: false,
      detailError: null,
      error: overrides.historyError ?? null,
      conflict: null,
      setSelectedOperationId: vi.fn(),
      setError: vi.fn(),
      setConflict: vi.fn(),
      setDetail: vi.fn(),
      openHistory: vi.fn(),
      closeHistory: vi.fn(),
      loadDetail: vi.fn(),
    },
    inventoryOperations: [],
    inventoryOperationsQuery: {
      isLoading: false,
      isFetching: false,
      data: [],
      error: overrides.queryError ?? null,
      refetch: vi.fn(),
    },
    referenceDate: '2026-12-18',
    familyId: 'fam-1',
    userId: 'user-1',
    isRevertPending: false,
    setRecentBannerOverride: vi.fn(),
    handleRevertInventoryOperation: vi.fn(),
    openOperationHistory: vi.fn(),
    closeOperationHistory: vi.fn(),
    loadOperationDetail: vi.fn(),
  };
}

describe('useAppInventoryMaintenanceDialogProps', () => {
  it('leaves operationHistory.errorMessage null when neither history nor query failed', () => {
    const props = useAppInventoryMaintenanceDialogProps(buildArgs());
    expect(props.operationHistory?.errorMessage).toBeNull();
  });

  it('surfaces inventoryOperationsQuery error message when query fails', () => {
    const props = useAppInventoryMaintenanceDialogProps(
      buildArgs({ queryError: new Error('网络超时，请稍后再试') }),
    );
    expect(props.operationHistory?.errorMessage).toBe('网络超时，请稍后再试');
  });

  it('falls back to default Chinese error copy for non-Error query failures', () => {
    const props = useAppInventoryMaintenanceDialogProps(
      buildArgs({ queryError: { code: 500 } }),
    );
    expect(props.operationHistory?.errorMessage).toBe('加载库存变更记录失败');
  });

  it('prefers explicit history.error over query error', () => {
    const props = useAppInventoryMaintenanceDialogProps(
      buildArgs({
        historyError: '手动触发的历史错误',
        queryError: new Error('查询失败'),
      }),
    );
    expect(props.operationHistory?.errorMessage).toBe('手动触发的历史错误');
  });
});
