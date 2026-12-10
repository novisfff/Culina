// @vitest-environment jsdom

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import { queryKeys } from '../api/queryKeys';
import type { AiRenderResponse, SearchIndexJobResponse } from '../api/types';
import { hasActiveBackgroundJobs, imageJobNotification, searchJobNotification, useAiImageJobMonitor } from './useAiImageJobMonitor';

function budgetBlockedSearchIndexJob(): SearchIndexJobResponse {
  return {
    job_id: 'search-index-job-1',
    status: 'budget_blocked',
    error: '当前家庭的模型用量预算已到上限',
    error_code: 'model_usage_budget_exceeded',
    entity_type: 'ingredient',
    entity_id: 'ingredient-1',
    target_name: '酱油',
    vector_status: 'pending',
    created_at: '2026-07-30T00:00:00Z',
    completed_at: null,
  };
}

function cancelledSearchIndexJob(): SearchIndexJobResponse {
  return {
    job_id: 'search-index-job-cancelled',
    status: 'cancelled',
    error: null,
    error_code: null,
    entity_type: 'recipe',
    entity_id: 'recipe-1',
    target_name: '番茄炒蛋',
    vector_status: 'point_delete_pending',
    created_at: '2026-07-30T00:00:00Z',
    completed_at: '2026-07-30T00:01:00Z',
  };
}

function nonRetryableFailedImageJob(): AiRenderResponse & { can_retry: boolean } {
  return {
    job_id: 'image-job-uncertain-1',
    status: 'failed',
    error: '图片生成服务的执行结果暂时无法确认；为避免重复生成，本次不会自动重试。',
    error_code: 'image_provider_outcome_uncertain',
    can_retry: false,
    generation_mode: 'text',
    target_entity_type: 'food',
    bind_status: 'pending',
    created_at: '2026-07-30T00:00:00Z',
    completed_at: '2026-07-30T00:01:00Z',
  };
}

describe('useAiImageJobMonitor', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('normalizes a budget-blocked search index job into non-retryable attention', async () => {
    vi.spyOn(api, 'getActiveAiRenderJobs').mockResolvedValue([]);
    vi.spyOn(api, 'getActiveSearchIndexJobs').mockResolvedValue([budgetBlockedSearchIndexJob()]);
    const client = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );

    const { result, unmount } = renderHook(() => useAiImageJobMonitor(true), { wrapper });

    await waitFor(() => expect(result.current.items).toHaveLength(1));

    expect(result.current.items[0]).toMatchObject({
      kind: 'background_task',
      task_kind: 'search_index',
      status: 'failed',
      can_retry: false,
      can_dismiss: true,
      error_code: 'model_usage_budget_exceeded',
    });

    unmount();
    client.clear();
  });

  it('does not offer retry for an image job with an uncertain provider outcome', async () => {
    vi.spyOn(api, 'getActiveAiRenderJobs').mockResolvedValue([nonRetryableFailedImageJob()]);
    vi.spyOn(api, 'getActiveSearchIndexJobs').mockResolvedValue([]);
    const client = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );

    const { result, unmount } = renderHook(() => useAiImageJobMonitor(true), { wrapper });

    await waitFor(() => expect(result.current.items).toHaveLength(1));

    expect(result.current.items[0]).toMatchObject({
      status: 'failed',
      can_retry: false,
      description: '图片生成服务的执行结果暂时无法确认；为避免重复生成，本次不会自动重试。',
    });

    unmount();
    client.clear();
  });

  it('exposes cancelled search cleanup as a terminal notification', async () => {
    vi.spyOn(api, 'getActiveAiRenderJobs').mockResolvedValue([]);
    vi.spyOn(api, 'getActiveSearchIndexJobs').mockResolvedValue([cancelledSearchIndexJob()]);
    const client = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );

    const { result, unmount } = renderHook(() => useAiImageJobMonitor(true), { wrapper });

    await waitFor(() => expect(result.current.items).toHaveLength(1));
    expect(result.current.items[0]).toMatchObject({
      status: 'cancelled',
      can_retry: false,
      can_dismiss: true,
    });

    unmount();
    client.clear();
  });

  it('keeps a non-limit model-usage image failure distinct from an exhausted quota', () => {
    const item = imageJobNotification({
      job_id: 'image-job-usage-config-1',
      status: 'failed',
      error: '图片生成的计量服务暂不可用，请稍后再试。',
      error_code: 'model_usage_contract_error',
      can_retry: false,
      generation_mode: 'text',
      target_entity_type: 'food',
      bind_status: 'pending',
      created_at: '2026-07-30T00:00:00Z',
      completed_at: '2026-07-30T00:01:00Z',
    });

    expect(item?.description).toBe('图片生成的计量服务暂不可用，请稍后再试。');
    expect(item?.description).not.toContain('额度达到限制');
  });

  it('does not emit an initial-load toast when one active-job endpoint resolves before the other', async () => {
    let resolveSearchJobs: ((jobs: SearchIndexJobResponse[]) => void) | undefined;
    vi.spyOn(api, 'getActiveAiRenderJobs').mockResolvedValue([]);
    vi.spyOn(api, 'getActiveSearchIndexJobs').mockImplementation(
      () => new Promise<SearchIndexJobResponse[]>((resolve) => {
        resolveSearchJobs = resolve;
      }),
    );
    const onNotice = vi.fn();
    const client = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );

    const { result, unmount } = renderHook(() => useAiImageJobMonitor(true, { onNotice }), { wrapper });

    await waitFor(() => expect(api.getActiveAiRenderJobs).toHaveBeenCalledTimes(1));
    resolveSearchJobs?.([budgetBlockedSearchIndexJob()]);

    await waitFor(() => expect(result.current.items).toHaveLength(1));
    expect(onNotice).not.toHaveBeenCalled();

    unmount();
    client.clear();
  });

  it('does not poll when jobs are empty, terminal, or budget_blocked', async () => {
    vi.useFakeTimers();
    try {
      const imageSpy = vi.spyOn(api, 'getActiveAiRenderJobs').mockResolvedValue([nonRetryableFailedImageJob()]);
      const searchSpy = vi.spyOn(api, 'getActiveSearchIndexJobs').mockResolvedValue([
        budgetBlockedSearchIndexJob(),
        cancelledSearchIndexJob(),
      ]);
      const client = new QueryClient({
        defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
      });
      const wrapper = ({ children }: { children: React.ReactNode }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      );

      const { unmount } = renderHook(() => useAiImageJobMonitor(true), { wrapper });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(100);
      });
      expect(imageSpy).toHaveBeenCalledTimes(1);
      expect(searchSpy).toHaveBeenCalledTimes(1);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_000);
      });
      expect(imageSpy).toHaveBeenCalledTimes(1);
      expect(searchSpy).toHaveBeenCalledTimes(1);

      unmount();
      client.clear();
    } finally {
      vi.useRealTimers();
    }
  });

  it('polls every 3s while queued/running and stops automatically once jobs reach terminal status', async () => {
    vi.useFakeTimers();
    try {
      const runningImageJob: AiRenderResponse = {
        ...nonRetryableFailedImageJob(),
        job_id: 'image-job-active-1',
        status: 'running',
        completed_at: null,
      };
      const doneImageJob: AiRenderResponse = {
        ...runningImageJob,
        status: 'succeeded',
        completed_at: '2026-07-30T00:02:00Z',
      };
      const imageSpy = vi.spyOn(api, 'getActiveAiRenderJobs')
        .mockResolvedValueOnce([runningImageJob])
        .mockResolvedValue([doneImageJob]);
      const searchSpy = vi.spyOn(api, 'getActiveSearchIndexJobs').mockResolvedValue([]);
      const client = new QueryClient({
        defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
      });
      const wrapper = ({ children }: { children: React.ReactNode }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      );

      const { unmount } = renderHook(() => useAiImageJobMonitor(true), { wrapper });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(100);
      });
      expect(imageSpy).toHaveBeenCalledTimes(1);
      expect(searchSpy).toHaveBeenCalledTimes(1);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(3100);
      });
      // Poll #2 observes succeeded and triggers invalidateAfterAiImageJobChanged (1 follow-up fetch).
      const callsAfterSettled = imageSpy.mock.calls.length;
      expect(callsAfterSettled).toBeGreaterThanOrEqual(2);

      // Now terminal: advancing another 10s must not trigger further image or search polls.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_000);
      });
      expect(imageSpy).toHaveBeenCalledTimes(callsAfterSettled);
      expect(searchSpy).toHaveBeenCalledTimes(1);

      // Invalidating aiImageJobs wakes a fetch and resumes polling when a queued job appears.
      imageSpy.mockResolvedValueOnce([{ ...runningImageJob, job_id: 'image-job-active-2', status: 'queued' }]);
      await act(async () => {
        await client.invalidateQueries({ queryKey: queryKeys.aiImageJobs });
        await vi.advanceTimersByTimeAsync(100);
      });
      expect(imageSpy).toHaveBeenCalledTimes(callsAfterSettled + 1);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(3100);
      });
      expect(imageSpy.mock.calls.length).toBeGreaterThanOrEqual(callsAfterSettled + 2);

      unmount();
      client.clear();
    } finally {
      vi.useRealTimers();
    }
  });

  it('classifies only queued and running jobs as active for polling', () => {
    expect(hasActiveBackgroundJobs(undefined)).toBe(false);
    expect(hasActiveBackgroundJobs([])).toBe(false);
    expect(hasActiveBackgroundJobs([{ status: 'succeeded' }, { status: 'failed' }, { status: 'budget_blocked' }, { status: 'cancelled' }])).toBe(false);
    expect(hasActiveBackgroundJobs([{ status: 'succeeded' }, { status: 'queued' }])).toBe(true);
    expect(hasActiveBackgroundJobs([{ status: 'running' }])).toBe(true);
  });

  it('isolates dismissed notifications and query cache per user and family session scope', async () => {
    window.localStorage.clear();
    const jobA = { ...nonRetryableFailedImageJob(), job_id: 'shared-job-1' };
    vi.spyOn(api, 'getActiveAiRenderJobs').mockResolvedValue([jobA]);
    vi.spyOn(api, 'getActiveSearchIndexJobs').mockResolvedValue([]);
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );

    const { result, rerender, unmount } = renderHook(
      ({ scope }: { scope: { userId: string; familyId: string } }) =>
        useAiImageJobMonitor(true, { sessionScope: scope }),
      {
        wrapper,
        initialProps: { scope: { userId: 'user-a', familyId: 'family-a' } },
      },
    );

    await waitFor(() => expect(result.current.items).toHaveLength(1));
    act(() => {
      result.current.dismissJob(result.current.items[0]!.notification_id);
    });
    expect(result.current.items).toHaveLength(0);

    // Switching to another family must not inherit Family A's dismissed notification list.
    rerender({ scope: { userId: 'user-b', familyId: 'family-b' } });
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    expect(result.current.items[0]?.notification_id).toBe('image:shared-job-1');

    // Switching back to Family A restores Family A's dismissed set.
    rerender({ scope: { userId: 'user-a', familyId: 'family-a' } });
    await waitFor(() => expect(result.current.items).toHaveLength(0));

    unmount();
    client.clear();
    window.localStorage.clear();
  });

  it('announces vector write failure once without spamming across automatic handoff retries and announces recovery', async () => {
    window.localStorage.clear();
    const baseJob: SearchIndexJobResponse = {
      job_id: 'search-index-job-qdrant-1',
      status: 'running',
      error: null,
      error_code: null,
      entity_type: 'recipe',
      entity_id: 'recipe-1',
      target_name: '葱烧大排',
      vector_status: 'pending',
      created_at: '2026-12-09T07:49:39Z',
      completed_at: null,
    };
    const failedJob: SearchIndexJobResponse = {
      ...baseJob,
      status: 'failed',
      error: '搜索向量服务暂时不可用，内容已保存，服务恢复后会自动补写',
      error_code: 'search_vector_unavailable',
      completed_at: '2026-12-09T07:49:50Z',
    };
    const retryingJob: SearchIndexJobResponse = {
      ...failedJob,
      status: 'running',
      completed_at: null,
    };
    const failedAgainJob: SearchIndexJobResponse = {
      ...failedJob,
      completed_at: '2026-12-09T07:50:30Z',
    };
    const recoveredJob: SearchIndexJobResponse = {
      ...baseJob,
      status: 'succeeded',
      vector_status: 'indexed',
      completed_at: '2026-12-09T07:51:00Z',
    };

    let currentJobs: SearchIndexJobResponse[] = [baseJob];
    vi.spyOn(api, 'getActiveAiRenderJobs').mockResolvedValue([]);
    vi.spyOn(api, 'getActiveSearchIndexJobs').mockImplementation(async () => currentJobs);
    const onNotice = vi.fn();
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );

    const { result, unmount } = renderHook(() => useAiImageJobMonitor(true, { onNotice }), { wrapper });
    await waitFor(() => expect(result.current.items[0]?.status).toBe('running'));
    expect(onNotice).not.toHaveBeenCalled();

    // First failure emits one danger notice and surfaces failed notification.
    currentJobs = [failedJob];
    await act(async () => {
      await client.invalidateQueries();
    });
    await waitFor(() => expect(result.current.items[0]?.status).toBe('failed'));
    expect(onNotice).toHaveBeenCalledTimes(1);
    expect(onNotice).toHaveBeenLastCalledWith(
      expect.objectContaining({
        tone: 'danger',
        title: '向量索引写入失败',
      }),
    );

    // User dismisses the failed card; automatic retry cycle must neither un-dismiss nor spam toasts.
    act(() => {
      result.current.dismissJob('search-index:search-index-job-qdrant-1');
    });
    expect(result.current.items).toHaveLength(0);

    currentJobs = [retryingJob];
    await act(async () => {
      await client.invalidateQueries();
    });
    await waitFor(() => expect(result.current.items[0]?.status).toBe('running'));
    expect(result.current.items).toHaveLength(1);

    currentJobs = [failedAgainJob];
    await act(async () => {
      await client.invalidateQueries();
    });
    await waitFor(() => expect(result.current.items).toHaveLength(0));
    expect(onNotice).toHaveBeenCalledTimes(1);

    // When Qdrant recovers and the job succeeds, announce recovery.
    currentJobs = [retryingJob];
    await act(async () => {
      await client.invalidateQueries();
    });
    await waitFor(() => expect(result.current.items[0]?.status).toBe('running'));
    currentJobs = [recoveredJob];
    await act(async () => {
      await client.invalidateQueries();
    });
    await waitFor(() => expect(onNotice).toHaveBeenCalledTimes(2));
    expect(onNotice).toHaveBeenLastCalledWith(
      expect.objectContaining({
        tone: 'success',
        title: '搜索已更新',
      }),
    );

    unmount();
    client.clear();
    window.localStorage.clear();
  });

  it('formats keyword_only and meal_plan search index notifications accurately', () => {
    const notification = searchJobNotification({
      job_id: 'search-index-job-keyword-only',
      status: 'succeeded',
      error: null,
      error_code: null,
      entity_type: 'meal_plan',
      entity_id: 'plan-1',
      target_name: '番茄炒蛋',
      vector_status: 'keyword_only',
      created_at: '2026-12-09T07:49:39Z',
      completed_at: '2026-12-09T07:49:40Z',
    });

    expect(notification.title).toBe('番茄炒蛋的餐食计划搜索更新');
    expect(notification.description).toBe('关键词搜索已更新');
  });

  it('disables retry on unrecoverable search index failures and respects server can_retry', () => {
    const unrecoverable = searchJobNotification({
      job_id: 'search-index-job-unrecoverable',
      status: 'failed',
      error: '嵌入结果无法恢复，请更新内容后重试',
      error_code: 'embedding_output_unavailable_after_provider_success',
      entity_type: 'recipe',
      entity_id: 'recipe-1',
      target_name: '虫草花蒸鸡翅',
      vector_status: 'failed',
      created_at: '2026-12-09T07:32:30Z',
      completed_at: '2026-12-09T07:32:35Z',
    });
    expect(unrecoverable.can_retry).toBe(false);
    expect(unrecoverable.can_dismiss).toBe(true);

    const serverBlocked = searchJobNotification({
      job_id: 'search-index-job-server-blocked',
      status: 'failed',
      error: null,
      error_code: 'search_index_failed',
      can_retry: false,
      entity_type: 'recipe',
      entity_id: 'recipe-2',
      target_name: '家常可乐鸡翅',
      vector_status: 'failed',
      created_at: '2026-12-09T07:32:30Z',
      completed_at: '2026-12-09T07:32:35Z',
    });
    expect(serverBlocked.can_retry).toBe(false);
    expect(serverBlocked.description).toBe('搜索更新失败，请更新内容后重试');

    const retryableHandoff = searchJobNotification({
      job_id: 'search-index-job-retryable',
      status: 'failed',
      error: '搜索向量服务暂时不可用，内容已保存，服务恢复后会自动补写',
      error_code: 'search_vector_unavailable',
      can_retry: true,
      entity_type: 'recipe',
      entity_id: 'recipe-3',
      target_name: '糖醋里脊',
      vector_status: 'pending',
      created_at: '2026-12-09T07:32:30Z',
      completed_at: '2026-12-09T07:32:35Z',
    });
    expect(retryableHandoff.can_retry).toBe(true);
  });

  it('dismissCompletedJobs clears only succeeded notifications including beyond display cap while keeping failed, cancelled, and active tasks', async () => {
    window.localStorage.clear();
    const searchJobs: SearchIndexJobResponse[] = [
      {
        job_id: 'run-1',
        status: 'running',
        error: null,
        error_code: null,
        entity_type: 'recipe',
        entity_id: 'r-run',
        target_name: '番茄炒蛋',
        vector_status: 'pending',
        created_at: '2026-12-10T01:00:00Z',
        completed_at: null,
      },
      {
        job_id: 'fail-1',
        status: 'failed',
        error: '模型超时',
        error_code: 'search_index_failed',
        entity_type: 'recipe',
        entity_id: 'r-fail',
        target_name: '板栗烧鸡',
        vector_status: 'failed',
        created_at: '2026-12-10T00:55:00Z',
        completed_at: '2026-12-10T00:55:10Z',
      },
      {
        job_id: 'cancel-1',
        status: 'cancelled',
        error: null,
        error_code: null,
        entity_type: 'food',
        entity_id: 'f-cancel',
        target_name: '清炒生菜',
        vector_status: 'pending',
        created_at: '2026-12-10T00:50:00Z',
        completed_at: '2026-12-10T00:50:10Z',
      },
      ...Array.from({ length: 7 }, (_, idx) => ({
        job_id: `ok-${idx + 1}`,
        status: 'succeeded' as const,
        error: null,
        error_code: null,
        entity_type: 'food' as const,
        entity_id: `f-${idx + 1}`,
        target_name: `菜品 ${idx + 1}`,
        vector_status: 'indexed' as const,
        created_at: `2026-12-10T00:0${idx}:00Z`,
        completed_at: `2026-12-10T00:0${idx}:10Z`,
      })),
    ];

    vi.spyOn(api, 'getActiveAiRenderJobs').mockResolvedValue([]);
    vi.spyOn(api, 'getActiveSearchIndexJobs').mockResolvedValue(searchJobs);
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );

    const { result, unmount } = renderHook(
      () => useAiImageJobMonitor(true, { sessionScope: { userId: 'u1', familyId: 'f1' } }),
      { wrapper },
    );

    await waitFor(() => expect(result.current.items).toHaveLength(10));

    let clearedIds: string[] = [];
    act(() => {
      clearedIds = result.current.dismissCompletedJobs();
    });

    // Only the 7 succeeded jobs are dismissed atomically; running, failed, and cancelled stay visible
    expect(clearedIds).toHaveLength(7);
    expect(result.current.items.map((item) => item.notification_id)).toEqual([
      'search-index:run-1',
      'search-index:fail-1',
      'search-index:cancel-1',
    ]);

    // Restoring brings all 7 completed jobs back
    act(() => {
      result.current.restoreDismissedJobs(clearedIds);
    });
    expect(result.current.items).toHaveLength(10);

    unmount();
    client.clear();
    window.localStorage.clear();
  });
});
