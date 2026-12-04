import { describe, expect, it } from 'vitest';
import { ApiError } from '../api/request';
import { createAppQueryClient, shouldRetryAppQuery } from './queryClient';

describe('createAppQueryClient', () => {
  it('configures networkMode always for queries and mutations so offline SW reads and write errors never pause', () => {
    const client = createAppQueryClient();
    const defaults = client.getDefaultOptions();

    expect(defaults.queries?.networkMode).toBe('always');
    expect(defaults.mutations?.networkMode).toBe('always');
    expect(defaults.queries?.refetchOnWindowFocus).toBe(false);
  });

  it('skips retries on offline status-0 ApiError while retrying transient server errors once', () => {
    const offlineErr = new ApiError({
      status: 0,
      detail: '当前处于离线状态，暂无已缓存的最新数据，请联网后重试。',
      path: '/api/shopping-list',
      payload: { offline: true },
    });
    const transientErr = new ApiError({
      status: 503,
      detail: 'Service Unavailable',
      path: '/api/shopping-list',
      payload: null,
    });

    expect(shouldRetryAppQuery(0, offlineErr)).toBe(false);
    expect(shouldRetryAppQuery(0, transientErr)).toBe(true);
    expect(shouldRetryAppQuery(1, transientErr)).toBe(false);
  });
});
