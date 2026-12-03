import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { HomeInventoryFeedback } from './HomeInventoryFeedback';

describe('HomeInventoryFeedback', () => {
  it('shows initial loading copy when home boots before inventory and shopping arrive', () => {
    render(
      <HomeInventoryFeedback
        state={{
          hasInventoryData: false,
          hasFoodsData: false,
          hasFoodsError: false,
          hasShoppingData: false,
          canSuggest: false,
          hasError: false,
          isFetching: true,
        }}
        onRetry={vi.fn()}
      />,
    );

    expect(screen.getByText('正在读取库存与采购数据')).toBeInTheDocument();
    expect(screen.queryByText('正在重新读取库存与采购数据')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重试库存与采购' })).not.toBeInTheDocument();
  });

  it('keeps initial loading copy when inventory and shopping resolve before foods during cold start', () => {
    render(
      <HomeInventoryFeedback
        state={{
          hasInventoryData: true,
          hasFoodsData: false,
          hasFoodsError: false,
          hasShoppingData: true,
          canSuggest: false,
          hasError: false,
          isFetching: true,
        }}
        onRetry={vi.fn()}
      />,
    );

    expect(screen.getByText('正在读取库存与采购数据')).toBeInTheDocument();
    expect(screen.queryByText('正在重新读取库存与采购数据')).not.toBeInTheDocument();
    expect(screen.getByText('未读取的数据以“—”显示，行动建议将在读取成功后恢复。')).toBeInTheDocument();
  });

  it('shows error state with retry action when initial load fails and switches to retrying copy while refetching', () => {
    const onRetry = vi.fn();
    const { rerender } = render(
      <HomeInventoryFeedback
        state={{
          hasInventoryData: false,
          hasFoodsData: false,
          hasFoodsError: true,
          hasShoppingData: false,
          canSuggest: false,
          hasError: true,
          isFetching: false,
        }}
        onRetry={onRetry}
      />,
    );

    expect(screen.getByText('库存与采购数据暂时无法读取')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试库存与采购' }));
    expect(onRetry).toHaveBeenCalledTimes(1);

    rerender(
      <HomeInventoryFeedback
        state={{
          hasInventoryData: false,
          hasFoodsData: false,
          hasFoodsError: true,
          hasShoppingData: false,
          canSuggest: false,
          hasError: true,
          isFetching: true,
        }}
        onRetry={onRetry}
      />,
    );
    expect(screen.getByText('正在重新读取库存与采购数据')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重试库存与采购' })).not.toBeInTheDocument();
  });

  it('shows refresh-failure copy when full cached data exists and a background refresh errors', () => {
    render(
      <HomeInventoryFeedback
        state={{
          hasInventoryData: true,
          hasFoodsData: true,
          hasFoodsError: false,
          hasShoppingData: true,
          canSuggest: false,
          hasError: true,
          isFetching: false,
        }}
        onRetry={vi.fn()}
      />,
    );

    expect(screen.getByText('库存与采购数据刷新失败')).toBeInTheDocument();
    expect(screen.getByText('统计保留上次成功读取的数据，行动建议将在刷新成功后恢复。')).toBeInTheDocument();
  });
});
