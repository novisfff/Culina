import {
  attachPaginationMeta,
  parsePaginationHeaders,
  request,
  requestWithHeaders,
} from './request';
import type {
  CompleteFoodPlanItemPayload,
  MealInsight,
  MealLog,
  MealLogCandidate,
  MealLogDeletionCheck,
  MealLogRecordOperationSummary,
  MealType,
  RecordMealPayload,
  RecordMealResponse,
  RevertMealRecordResponse,
  UpdateMealCompositionPayload,
  UpdateMealLogPayload,
} from './types';

export type MealLogsQueryParams = {
  date_from?: string;
  date_to?: string;
  limit?: number;
  offset?: number;
};

export type MealLogsPage = {
  items: MealLog[];
  total: number;
  hasMore: boolean;
};

function buildMealLogsPath(params: MealLogsQueryParams = {}): string {
  const search = new URLSearchParams();
  if (params.date_from) search.set('date_from', params.date_from);
  if (params.date_to) search.set('date_to', params.date_to);
  if (params.limit !== undefined) search.set('limit', String(params.limit));
  if (params.offset !== undefined) search.set('offset', String(params.offset));
  const suffix = search.size > 0 ? `?${search.toString()}` : '';
  return `/api/meal-logs${suffix}`;
}

export const mealLogsApi = {
  getMealLogsPage: async (params: MealLogsQueryParams = {}): Promise<MealLogsPage> => {
    const { data, headers } = await requestWithHeaders<MealLog[]>(buildMealLogsPath(params));
    const meta = parsePaginationHeaders(headers, data.length);
    attachPaginationMeta(data, meta);
    return { items: data, ...meta };
  },
  getMealLogs: async (params: MealLogsQueryParams = {}): Promise<MealLog[]> => {
    const page = await mealLogsApi.getMealLogsPage(params);
    return page.items;
  },
  getMealLog: (mealLogId: string) => request<MealLog>(`/api/meal-logs/${mealLogId}`),
  getMealCandidates: (date: string, mealType: MealType) => {
    const search = new URLSearchParams({
      date,
      meal_type: mealType,
    });
    return request<MealLogCandidate[]>(`/api/meal-logs/candidates?${search.toString()}`);
  },
  recordMeal: (payload: RecordMealPayload) =>
    request<RecordMealResponse>('/api/meal-logs/record', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateMealComposition: (mealLogId: string, payload: UpdateMealCompositionPayload) =>
    request<MealLog>(`/api/meal-logs/${mealLogId}/composition`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  getActiveMealRecordOperations: (active = true) =>
    request<MealLogRecordOperationSummary[]>(
      `/api/meal-logs/record-operations?active=${encodeURIComponent(String(active))}`,
    ),
  revertMealRecordOperation: (operationId: string) =>
    request<RevertMealRecordResponse>(`/api/meal-logs/record-operations/${operationId}/revert`, {
      method: 'POST',
    }),
  getMealInsights: () => request<MealInsight[]>('/api/meal-logs/insights'),
  completeFoodPlanItem: (itemId: string, payload: CompleteFoodPlanItemPayload) =>
    request<MealLog>(`/api/food-plan/${itemId}/complete`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateMealLog: (mealLogId: string, payload: UpdateMealLogPayload) =>
    request<MealLog>(`/api/meal-logs/${mealLogId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  getMealLogDeletionCheck: (mealLogId: string) =>
    request<MealLogDeletionCheck>(`/api/meal-logs/${mealLogId}/deletion-check`),
  deleteMealLog: (mealLogId: string, expectedRowVersion: number) =>
    request<void>(
      `/api/meal-logs/${mealLogId}?expected_row_version=${encodeURIComponent(String(expectedRowVersion))}`,
      {
        method: 'DELETE',
      },
    ),
};
