// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import { createElement, type ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import type { Food } from '../../api/types/food';
import { useFoodWorkspaceSearch } from './useFoodWorkspaceSearch';

function createWrapper() {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
    },
  });
  return ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children);
}

describe('useFoodWorkspaceSearch', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('stops loading and exposes errorMessage and retry when search request fails', async () => {
    const searchSpy = vi.spyOn(api, 'getFoods').mockRejectedValueOnce(new Error('服务暂时不可用'));
    const fallbackFood = {
      id: 'food-1',
      name: '番茄炒蛋',
    } as unknown as Food;

    const { result } = renderHook(
      () => useFoodWorkspaceSearch('番茄'),
      { wrapper: createWrapper() },
    );

    await waitFor(() => {
      expect(result.current.isError).toBe(true);
    });

    expect(result.current.isFetching).toBe(false);
    expect(result.current.errorMessage).toContain('服务暂时不可用');
    expect(searchSpy).toHaveBeenCalledTimes(1);

    searchSpy.mockResolvedValueOnce([fallbackFood]);

    act(() => {
      result.current.retry();
    });

    await waitFor(() => {
      expect(result.current.isError).toBe(false);
    });
    expect(searchSpy).toHaveBeenCalledTimes(2);
    expect(result.current.appliedResults).toEqual([fallbackFood]);
  });
});
