import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockRequest = vi.fn();

vi.mock('./request', () => ({
  request: (...args: unknown[]) => mockRequest(...args),
}));

import { api } from './client';
import { modelUsageApi } from './modelUsageApi';

describe('modelUsageApi transport', () => {
  beforeEach(() => {
    mockRequest.mockReset();
  });

  it('loads personal and family overviews for an explicit billing period', async () => {
    mockRequest.mockResolvedValue({});

    await modelUsageApi.getMyModelUsageOverview('2026-07');
    expect(mockRequest).toHaveBeenLastCalledWith('/api/model-usage/me/overview?period=2026-07');

    await modelUsageApi.getFamilyModelUsageOverview('2026-07');
    expect(mockRequest).toHaveBeenLastCalledWith('/api/model-usage/family/overview?period=2026-07');
  });

  it('loads scoped breakdowns with the selected grouping', async () => {
    mockRequest.mockResolvedValue({});

    await modelUsageApi.getMyModelUsageBreakdown('2026-06', 'meter');
    expect(mockRequest).toHaveBeenLastCalledWith(
      '/api/model-usage/me/breakdown?period=2026-06&group_by=meter',
    );

    await modelUsageApi.getFamilyModelUsageBreakdown('2026-06', 'daily_capability_cost');
    expect(mockRequest).toHaveBeenLastCalledWith(
      '/api/model-usage/family/breakdown?period=2026-06&group_by=daily_capability_cost',
    );
  });

  it('loads request logs by an explicit date range without a billing period', async () => {
    mockRequest.mockResolvedValue({});

    await modelUsageApi.getFamilyModelUsageRequests({
      date_from: '2026-07-28',
      date_to: '2026-08-03',
      limit: 20,
      offset: 0,
    });

    const url = String(mockRequest.mock.calls.at(-1)?.[0]);
    expect(url).toContain('/api/model-usage/family/requests?');
    expect(url).toContain('date_from=2026-07-28');
    expect(url).toContain('date_to=2026-08-03');
    expect(url).not.toContain('period=');
  });

  it('never serializes provider or model filters into a personal request-log query', async () => {
    mockRequest.mockResolvedValue({});

    await (modelUsageApi.getMyModelUsageRequests as unknown as (filters: Record<string, string | number>) => Promise<unknown>)({
      date_from: '2026-07-28',
      date_to: '2026-08-03',
      provider: 'family-provider',
      model: 'family-model',
      limit: 20,
      offset: 0,
    });

    const url = String(mockRequest.mock.calls.at(-1)?.[0]);
    expect(url).toContain('/api/model-usage/me/requests?');
    expect(url).not.toContain('provider=');
    expect(url).not.toContain('model=');
  });

  it('is exposed through the central API client', async () => {
    mockRequest.mockResolvedValue({});

    await api.getMyModelUsageOverview('2026-07');

    expect(mockRequest).toHaveBeenCalledWith('/api/model-usage/me/overview?period=2026-07');
  });
});
