import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '../api/client';
import { invalidateAfterAiImageJobChanged, invalidateAfterSearchIndexJobChanged } from '../api/cacheInvalidation';
import { queryKeys, scopeFamilyQueryKey } from '../api/queryKeys';
import type { AiRenderResponse, SearchIndexJobResponse } from '../api/types';
import type { BackgroundTaskNotification } from '../app/appNotificationModel';
import { useOptionalAuthScope } from '../auth/AuthContext';
import { readJsonStorage, writeJsonStorage } from '../lib/storage';
import type { NoticeState } from './useNotice';

const TARGET_LABELS: Record<string, string> = {
  food: '食物',
  ingredient: '食材',
  recipe: '菜谱',
  food_scene: '食物场景',
  meal_log: '餐食记录',
  user: '头像',
  family: '家庭头像',
};

const DISMISSED_AI_IMAGE_JOB_KEY = 'culina-dismissed-ai-image-jobs-v1';

type RetryNotificationResult =
  | { kind: 'image'; job: AiRenderResponse }
  | { kind: 'search-index'; job: SearchIndexJobResponse };

function imageNotificationId(jobId: string) {
  return `image:${jobId}`;
}

function searchIndexNotificationId(jobId: string) {
  return `search-index:${jobId}`;
}

function isTerminalImageJob(job: AiRenderResponse) {
  return job.status === 'succeeded' || job.status === 'failed';
}

function isTerminalSearchIndexJob(job: SearchIndexJobResponse) {
  return job.status === 'succeeded'
    || job.status === 'failed'
    || job.status === 'budget_blocked'
    || job.status === 'cancelled';
}

export function hasActiveBackgroundJobs(
  jobs: ReadonlyArray<{ status: string }> | undefined,
): boolean {
  return Boolean(jobs?.some((job) => job.status === 'queued' || job.status === 'running'));
}

function isModelUsageLimitCode(errorCode: string | null | undefined) {
  return errorCode === 'model_usage_budget_exceeded' || errorCode === 'model_usage_capability_limit_exceeded';
}

function isSearchIndexJobRetryable(job: SearchIndexJobResponse): boolean {
  if (job.status !== 'failed') {
    return false;
  }
  if (typeof job.can_retry === 'boolean') {
    return job.can_retry;
  }
  return (
    job.error_code !== 'embedding_output_unavailable_after_provider_success'
    && job.error_code !== 'search_index_target_missing'
  );
}

function buildImageJobNotice(job: AiRenderResponse): NoticeState {
  const targetLabel = job.target_entity_type ? TARGET_LABELS[job.target_entity_type] ?? '图片' : '图片';
  if (job.status === 'failed') {
    return {
      tone: 'danger',
      title: 'AI 图片生成失败',
      message: job.error || (job.can_retry
        ? `${targetLabel}主图没有生成成功，可以稍后重试。`
        : `${targetLabel}主图没有生成成功；为避免重复生成，当前不能直接重试。`),
    };
  }
  if (job.bind_status === 'skipped') {
    return {
      tone: 'warning',
      title: 'AI 图片已生成',
      message: `${targetLabel}已有新图片，已保留生成图但没有替换当前图片。`,
    };
  }
  if (job.bind_status === 'bound') {
    return {
      tone: 'success',
      title: 'AI 图片已更新',
      message: `${targetLabel}主图已生成并自动更新。`,
    };
  }
  return {
    tone: 'success',
    title: 'AI 图片已生成',
    message: `${targetLabel}主图已生成，可以在对应页面继续使用。`,
  };
}

function buildSearchIndexJobNotice(job: SearchIndexJobResponse): NoticeState {
  const targetLabel = SEARCH_TARGET_LABELS[job.entity_type] ?? '内容';
  if (job.status === 'budget_blocked') {
    return {
      tone: 'warning',
      title: '搜索更新等待模型额度恢复',
      message: '额度或策略变化后，系统会自动继续处理。',
    };
  }
  if (job.status === 'failed' && job.error_code === 'search_vector_unavailable') {
    return {
      tone: 'danger',
      title: '向量索引写入失败',
      message: job.error || `${targetLabel}已保存，但向量库暂时不可用；服务恢复后会自动补写。`,
    };
  }
  if (job.status === 'failed') {
    const canRetry = isSearchIndexJobRetryable(job);
    return {
      tone: 'danger',
      title: '搜索更新失败',
      message: job.error || (canRetry
        ? `${targetLabel}没有完成搜索更新，可以稍后重试。`
        : `${targetLabel}没有完成搜索更新，请更新内容后重试。`),
    };
  }
  if (job.vector_status === 'keyword_only') {
    return {
      tone: 'success',
      title: '关键词搜索已更新',
      message: `${targetLabel}已可用于关键词搜索。`,
    };
  }
  return {
    tone: 'success',
    title: '搜索已更新',
    message: `${targetLabel}已经可以用于搜索和 AI 推荐。`,
  };
}

const SEARCH_TARGET_LABELS: Record<string, string> = {
  food: '食物',
  ingredient: '食材',
  recipe: '菜谱',
  meal_plan: '餐食计划',
};

export function imageJobNotification(job: AiRenderResponse): BackgroundTaskNotification | null {
  if (!job.job_id) return null;
  const targetLabel = job.target_entity_type ? TARGET_LABELS[job.target_entity_type] ?? '图片' : '图片';
  const targetName = job.target_entity_name?.trim();
  let description = '生成图已保留，可以在对应页面继续使用';
  if (job.status === 'queued') {
    description = '已加入队列，稍后开始生成';
  } else if (job.status === 'running') {
    description = '正在生成图片，可以先处理其他内容';
  } else if (job.status === 'failed') {
    description = isModelUsageLimitCode(job.error_code)
      ? '图片生成额度已达到限制，本次未请求模型服务。'
      : job.error?.trim() || (job.can_retry
      ? '生成失败，可以直接重试'
        : '生成失败，当前不能安全地直接重试');
  } else if (job.bind_status === 'skipped') {
    description = '已有用户图片，生成图已保留';
  } else if (job.bind_status === 'bound') {
    description = '主图已自动更新';
  }
  return {
    notification_id: imageNotificationId(job.job_id),
    kind: 'background_task',
    task_kind: 'image',
    status: job.status,
    title: targetName ? `${targetName}的${targetLabel}图片生成` : `${targetLabel}图片生成`,
    description,
    can_retry: job.can_retry === true,
    can_dismiss: isTerminalImageJob(job),
    error_code: job.error_code ?? null,
    occurred_at: job.completed_at ?? job.created_at ?? null,
  };
}

export function searchJobNotification(job: SearchIndexJobResponse): BackgroundTaskNotification {
  const targetLabel = SEARCH_TARGET_LABELS[job.entity_type] ?? '内容';
  const targetName = job.target_name?.trim();
  let description =
    job.vector_status === 'indexed'
      ? '搜索和语义理解已更新'
      : job.vector_status === 'keyword_only'
        ? '关键词搜索已更新'
        : '搜索已更新';
  const isBudgetBlocked = job.status === 'budget_blocked';
  const status: BackgroundTaskNotification['status'] = job.status === 'budget_blocked' ? 'failed' : job.status;
  const canRetry = isSearchIndexJobRetryable(job);
  if (job.status === 'queued') {
    description = '已加入队列，稍后更新搜索';
  } else if (job.status === 'running') {
    description = '正在更新搜索能力';
  } else if (isBudgetBlocked) {
    description = '额度或策略变化后，系统会自动继续处理。';
  } else if (job.status === 'failed' && job.error_code === 'search_vector_unavailable') {
    description = job.error?.trim() || '搜索向量库暂时不可用，内容已保存，服务恢复后会自动补写';
  } else if (job.status === 'failed') {
    description = job.error?.trim() || (canRetry ? '搜索更新失败，可以直接重试' : '搜索更新失败，请更新内容后重试');
  } else if (job.status === 'cancelled') {
    description = '搜索更新已取消，当前搜索保持不变。';
  }
  return {
    notification_id: searchIndexNotificationId(job.job_id),
    kind: 'background_task',
    task_kind: 'search_index',
    status,
    title: isBudgetBlocked
      ? '搜索更新等待模型额度恢复'
      : targetName ? `${targetName}的${targetLabel}搜索更新` : `${targetLabel}搜索更新`,
    description,
    can_retry: canRetry,
    can_dismiss: isTerminalSearchIndexJob(job),
    error_code: job.error_code ?? null,
    occurred_at: job.completed_at ?? job.created_at ?? null,
  };
}

export type BackgroundNotificationSource = {
  items: BackgroundTaskNotification[];
  isLoading: boolean;
  dismissJob: (notificationId: string) => void;
  dismissCompletedJobs?: () => string[];
  restoreDismissedJobs?: (notificationIds: readonly string[]) => void;
  retryJob: (notificationId: string) => void;
  retryingJobId: string | null;
};

export function useAiImageJobMonitor(
  enabled: boolean,
  options: {
    onNotice?: (notice: NoticeState) => void;
    sessionScope?: { userId?: string | null; familyId?: string | null } | null;
  } = {},
) {
  const { onNotice, sessionScope } = options;
  const authScope = useOptionalAuthScope();
  const effectiveUserId = sessionScope?.userId ?? authScope.userId ?? null;
  const effectiveFamilyId = sessionScope?.familyId ?? authScope.familyId ?? null;
  const storageKey =
    effectiveUserId && effectiveFamilyId
      ? `${DISMISSED_AI_IMAGE_JOB_KEY}:${effectiveUserId}:${effectiveFamilyId}`
      : effectiveFamilyId
        ? `${DISMISSED_AI_IMAGE_JOB_KEY}:family:${effectiveFamilyId}`
        : DISMISSED_AI_IMAGE_JOB_KEY;
  const aiImageJobsKey = useMemo(
    () => scopeFamilyQueryKey(effectiveFamilyId, queryKeys.aiImageJobs),
    [effectiveFamilyId],
  );
  const searchIndexJobsKey = useMemo(
    () => scopeFamilyQueryKey(effectiveFamilyId, queryKeys.searchIndexJobs),
    [effectiveFamilyId],
  );
  const queryClient = useQueryClient();
  const handledJobsRef = useRef<Set<string>>(new Set());
  const notifiedVectorFailureJobsRef = useRef<Set<string>>(new Set());
  const previousStatusesRef = useRef<Map<string, AiRenderResponse['status'] | SearchIndexJobResponse['status']>>(new Map());
  const imageJobsInitializedRef = useRef(false);
  const searchJobsInitializedRef = useRef(false);
  const lastStorageKeyRef = useRef(storageKey);
  const [dismissedJobIds, setDismissedJobIds] = useState<Set<string>>(
    () => new Set(readJsonStorage<string[]>(storageKey, [])),
  );
  const dismissedJobIdsRef = useRef<Set<string>>(dismissedJobIds);
  dismissedJobIdsRef.current = dismissedJobIds;

  useEffect(() => {
    if (lastStorageKeyRef.current === storageKey) {
      return;
    }
    lastStorageKeyRef.current = storageKey;
    handledJobsRef.current = new Set();
    notifiedVectorFailureJobsRef.current = new Set();
    previousStatusesRef.current = new Map();
    imageJobsInitializedRef.current = false;
    searchJobsInitializedRef.current = false;
    const loaded = new Set(readJsonStorage<string[]>(storageKey, []));
    dismissedJobIdsRef.current = loaded;
    setDismissedJobIds(loaded);
  }, [storageKey]);

  const activeJobsQuery = useQuery({
    queryKey: aiImageJobsKey,
    queryFn: api.getActiveAiRenderJobs,
    enabled,
    refetchInterval: (query) => (enabled && hasActiveBackgroundJobs(query.state.data) ? 3000 : false),
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: true,
  });
  const activeSearchIndexJobsQuery = useQuery({
    queryKey: searchIndexJobsKey,
    queryFn: api.getActiveSearchIndexJobs,
    enabled,
    refetchInterval: (query) => (enabled && hasActiveBackgroundJobs(query.state.data) ? 3000 : false),
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: true,
  });
  const retryJobMutation = useMutation<RetryNotificationResult, Error, string>({
    mutationFn: (notificationId: string) => {
      const [kind, taskId] = notificationId.split(':', 2);
      if (kind === 'search-index') {
        return api.retrySearchIndexJob(taskId).then((job) => ({ kind: 'search-index' as const, job }));
      }
      return api.retryAiRenderJob(taskId).then((job) => ({ kind: 'image' as const, job }));
    },
    onSuccess: (retriedJob) => {
      const notificationId =
        retriedJob.kind === 'search-index' ? searchIndexNotificationId(retriedJob.job.job_id) : retriedJob.job.job_id ? imageNotificationId(retriedJob.job.job_id) : null;
      if (notificationId) {
        handledJobsRef.current.delete(notificationId);
        notifiedVectorFailureJobsRef.current.delete(notificationId);
        previousStatusesRef.current.set(notificationId, retriedJob.job.status);
        setDismissedJobIds((current) => {
          if (!current.has(notificationId)) {
            return current;
          }
          const next = new Set(current);
          next.delete(notificationId);
          writeJsonStorage(storageKey, Array.from(next));
          return next;
        });
      }
      if (retriedJob.kind === 'search-index') {
        queryClient.setQueryData<SearchIndexJobResponse[]>(searchIndexJobsKey, (current) => {
          const jobs = current ?? [];
          if (jobs.some((job) => job.job_id === retriedJob.job.job_id)) {
            return jobs.map((job) => (job.job_id === retriedJob.job.job_id ? retriedJob.job : job));
          }
          return [retriedJob.job, ...jobs];
        });
        void activeSearchIndexJobsQuery.refetch();
      } else if (retriedJob.job.job_id) {
        queryClient.setQueryData<AiRenderResponse[]>(aiImageJobsKey, (current) => {
          const jobs = current ?? [];
          if (!retriedJob.job.job_id) {
            return jobs;
          }
          if (jobs.some((job) => job.job_id === retriedJob.job.job_id)) {
            return jobs.map((job) => (job.job_id === retriedJob.job.job_id ? retriedJob.job : job));
          }
          return [retriedJob.job, ...jobs];
        });
        void activeJobsQuery.refetch();
      }
    },
    onError: (reason) => {
      onNotice?.({
        tone: 'danger',
        title: '重试失败',
        message: reason instanceof Error && reason.message ? reason.message : '任务没有重新提交成功，请稍后再试。',
      });
    },
  });

  useEffect(() => {
    if (!activeJobsQuery.data && !activeSearchIndexJobsQuery.data) {
      return;
    }
    const restoreIfRequeued = (notificationId: string, status: AiRenderResponse['status'] | SearchIndexJobResponse['status']) => {
      if (status !== 'queued' && status !== 'running') return;
      handledJobsRef.current.delete(notificationId);
      setDismissedJobIds((current) => {
        if (!current.has(notificationId)) return current;
        const next = new Set(current);
        next.delete(notificationId);
        writeJsonStorage(storageKey, Array.from(next));
        return next;
      });
    };
    if (activeJobsQuery.data !== undefined) {
      activeJobsQuery.data.forEach((job) => {
        if (!job.job_id) return;
        const notificationId = imageNotificationId(job.job_id);
        restoreIfRequeued(notificationId, job.status);
        if (handledJobsRef.current.has(notificationId)) {
          return;
        }
        if (job.status === 'succeeded' || job.status === 'failed') {
          handledJobsRef.current.add(notificationId);
          const previousStatus = previousStatusesRef.current.get(notificationId);
          if ((imageJobsInitializedRef.current && !previousStatus) || (previousStatus && previousStatus !== job.status)) {
            void invalidateAfterAiImageJobChanged(queryClient, job);
            onNotice?.(buildImageJobNotice(job));
          }
        }
        previousStatusesRef.current.set(notificationId, job.status);
      });
      imageJobsInitializedRef.current = true;
    }
    if (activeSearchIndexJobsQuery.data !== undefined) {
      let emittedVectorUnavailableNoticeInBatch = false;
      activeSearchIndexJobsQuery.data.forEach((job) => {
        const notificationId = searchIndexNotificationId(job.job_id);
        const isVectorUnavailableFailure =
          job.status === 'failed' && job.error_code === 'search_vector_unavailable';
        if (job.status === 'queued' || job.status === 'running') {
          handledJobsRef.current.delete(notificationId);
          if (!notifiedVectorFailureJobsRef.current.has(notificationId)) {
            restoreIfRequeued(notificationId, job.status);
          }
        }
        if (handledJobsRef.current.has(notificationId)) {
          return;
        }
        if (isTerminalSearchIndexJob(job)) {
          handledJobsRef.current.add(notificationId);
          const previousStatus = previousStatusesRef.current.get(notificationId);
          const shouldAnnounce =
            (searchJobsInitializedRef.current && !previousStatus)
            || Boolean(previousStatus && previousStatus !== job.status);
          if (isVectorUnavailableFailure) {
            const alreadyNotified = notifiedVectorFailureJobsRef.current.has(notificationId);
            notifiedVectorFailureJobsRef.current.add(notificationId);
            if (shouldAnnounce && !alreadyNotified) {
              void invalidateAfterSearchIndexJobChanged(queryClient, job);
              if (!emittedVectorUnavailableNoticeInBatch) {
                emittedVectorUnavailableNoticeInBatch = true;
                onNotice?.(buildSearchIndexJobNotice(job));
              }
            }
          } else {
            notifiedVectorFailureJobsRef.current.delete(notificationId);
            if (shouldAnnounce) {
              void invalidateAfterSearchIndexJobChanged(queryClient, job);
              onNotice?.(buildSearchIndexJobNotice(job));
            }
          }
        }
        previousStatusesRef.current.set(notificationId, job.status);
      });
      searchJobsInitializedRef.current = true;
    }
  }, [activeJobsQuery.data, activeSearchIndexJobsQuery.data, onNotice, queryClient, storageKey]);

  const dismissJob = useCallback((notificationId: string) => {
    const visibleJob = [
      ...(activeJobsQuery.data ?? []).map(imageJobNotification).filter((job): job is BackgroundTaskNotification => job !== null),
      ...(activeSearchIndexJobsQuery.data ?? []).map(searchJobNotification),
    ].find((item) => item.notification_id === notificationId);
    if (!visibleJob || !visibleJob.can_dismiss) {
      return;
    }
    setDismissedJobIds((current) => {
      if (current.has(notificationId)) {
        return current;
      }
      const next = new Set(current);
      next.add(notificationId);
      dismissedJobIdsRef.current = next;
      writeJsonStorage(storageKey, Array.from(next));
      return next;
    });
  }, [activeJobsQuery.data, activeSearchIndexJobsQuery.data, storageKey]);

  const dismissCompletedJobs = useCallback((): string[] => {
    const allJobs = [
      ...(activeJobsQuery.data ?? []).map(imageJobNotification).filter((job): job is BackgroundTaskNotification => job !== null),
      ...(activeSearchIndexJobsQuery.data ?? []).map(searchJobNotification),
    ];
    const eligibleIds = allJobs
      .filter((item) => item.can_dismiss && item.status === 'succeeded')
      .map((item) => item.notification_id);
    const currentSet = dismissedJobIdsRef.current;
    const newlyDismissed = Array.from(new Set(eligibleIds.filter((id) => !currentSet.has(id))));
    if (newlyDismissed.length === 0) {
      return [];
    }
    const next = new Set(currentSet);
    newlyDismissed.forEach((id) => next.add(id));
    dismissedJobIdsRef.current = next;
    writeJsonStorage(storageKey, Array.from(next));
    setDismissedJobIds(next);
    return newlyDismissed;
  }, [activeJobsQuery.data, activeSearchIndexJobsQuery.data, storageKey]);

  const restoreDismissedJobs = useCallback((notificationIds: readonly string[]) => {
    if (notificationIds.length === 0) {
      return;
    }
    setDismissedJobIds((current) => {
      let changed = false;
      const next = new Set(current);
      notificationIds.forEach((id) => {
        if (next.delete(id)) {
          changed = true;
        }
      });
      if (!changed) {
        return current;
      }
      dismissedJobIdsRef.current = next;
      writeJsonStorage(storageKey, Array.from(next));
      return next;
    });
  }, [storageKey]);

  const retryJob = useCallback((notificationId: string) => {
    void retryJobMutation.mutateAsync(notificationId).catch(() => undefined);
  }, [retryJobMutation]);

  const items = useMemo(
    () => [
      ...(activeJobsQuery.data ?? []).map(imageJobNotification).filter((job): job is BackgroundTaskNotification => job !== null),
      ...(activeSearchIndexJobsQuery.data ?? []).map(searchJobNotification),
    ].filter((job) => !job.can_dismiss || !dismissedJobIds.has(job.notification_id)),
    [activeJobsQuery.data, activeSearchIndexJobsQuery.data, dismissedJobIds]
  );

  return {
    items,
    isLoading: activeJobsQuery.isLoading || activeSearchIndexJobsQuery.isLoading,
    dismissJob,
    dismissCompletedJobs,
    restoreDismissedJobs,
    retryJob,
    retryingJobId: retryJobMutation.isPending ? retryJobMutation.variables ?? null : null,
  };
}
