import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockRequest = vi.fn();
const mockRequestWithHeaders = vi.fn();

vi.mock('./request', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./request')>();
  return {
    ...actual,
    request: (...args: unknown[]) => mockRequest(...args),
    requestWithHeaders: (...args: unknown[]) => mockRequestWithHeaders(...args),
  };
});

import { readPaginationMeta } from './request';
import { mealLogsApi } from './mealLogsApi';

describe('mealLogsApi transport', () => {
  beforeEach(() => {
    mockRequest.mockReset();
    mockRequestWithHeaders.mockReset();
  });

  it('encodes authoritative candidate query parameters', async () => {
    mockRequest.mockResolvedValueOnce([]);
    await mealLogsApi.getMealCandidates('2026-07-15', 'dinner');
    expect(mockRequest).toHaveBeenCalledWith(
      '/api/meal-logs/candidates?date=2026-07-15&meal_type=dinner',
    );
  });

  it('records a meal against a new target', async () => {
    mockRequest.mockResolvedValueOnce({ outcome: 'created' });
    await mealLogsApi.recordMeal({
      client_request_id: 'req-1',
      date: '2026-07-15',
      meal_type: 'dinner',
      target: { kind: 'new' },
      new_foods: [{ client_food_id: 'tmp-1', name: '番茄炒蛋', type: 'selfMade' }],
      entries: [{ client_food_id: 'tmp-1', servings: 1 }],
    });
    expect(mockRequest).toHaveBeenCalledWith('/api/meal-logs/record', {
      method: 'POST',
      body: JSON.stringify({
        client_request_id: 'req-1',
        date: '2026-07-15',
        meal_type: 'dinner',
        target: { kind: 'new' },
        new_foods: [{ client_food_id: 'tmp-1', name: '番茄炒蛋', type: 'selfMade' }],
        entries: [{ client_food_id: 'tmp-1', servings: 1 }],
      }),
    });
  });

  it('records a meal against an existing target with row version', async () => {
    mockRequest.mockResolvedValueOnce({ outcome: 'appended' });
    await mealLogsApi.recordMeal({
      client_request_id: 'req-2',
      date: '2026-07-15',
      meal_type: 'lunch',
      target: { kind: 'existing', meal_log_id: 'meal-1', expected_row_version: 3 },
      entries: [{ food_id: 'food-1', servings: 1.5 }],
    });
    expect(mockRequest).toHaveBeenCalledWith('/api/meal-logs/record', {
      method: 'POST',
      body: JSON.stringify({
        client_request_id: 'req-2',
        date: '2026-07-15',
        meal_type: 'lunch',
        target: { kind: 'existing', meal_log_id: 'meal-1', expected_row_version: 3 },
        entries: [{ food_id: 'food-1', servings: 1.5 }],
      }),
    });
  });

  it('patches meal composition with expected row version', async () => {
    mockRequest.mockResolvedValueOnce({ id: 'meal-1' });
    await mealLogsApi.updateMealComposition('meal-1', {
      expected_row_version: 2,
      food_entries: [
        { id: 'entry-1', food_id: 'food-1', servings: 1, note: '' },
        { food_id: 'food-2', servings: 2, note: 'extra' },
      ],
    });
    expect(mockRequest).toHaveBeenCalledWith('/api/meal-logs/meal-1/composition', {
      method: 'PATCH',
      body: JSON.stringify({
        expected_row_version: 2,
        food_entries: [
          { id: 'entry-1', food_id: 'food-1', servings: 1, note: '' },
          { food_id: 'food-2', servings: 2, note: 'extra' },
        ],
      }),
    });
  });

  it('loads active meal record operations', async () => {
    mockRequest.mockResolvedValueOnce([]);
    await mealLogsApi.getActiveMealRecordOperations(true);
    expect(mockRequest).toHaveBeenCalledWith('/api/meal-logs/record-operations?active=true');
  });

  it('reverts a meal record operation by id', async () => {
    mockRequest.mockResolvedValueOnce({ status: 'reverted', replayed: false });
    await mealLogsApi.revertMealRecordOperation('op-1');
    expect(mockRequest).toHaveBeenCalledWith('/api/meal-logs/record-operations/op-1/revert', {
      method: 'POST',
    });
  });

  it('loads meal insights without query parameters', async () => {
    mockRequest.mockResolvedValueOnce([]);
    await mealLogsApi.getMealInsights();
    expect(mockRequest).toHaveBeenCalledWith('/api/meal-logs/insights');
  });

  it('completes a food plan item with optional meal target lock', async () => {
    mockRequest.mockResolvedValueOnce({ id: 'meal-1' });
    await mealLogsApi.completeFoodPlanItem('plan-1', {
      expected_food_plan_item_row_version: 2,
      target_meal_log_id: 'meal-1',
      expected_meal_log_row_version: 4,
    });
    expect(mockRequest).toHaveBeenCalledWith('/api/food-plan/plan-1/complete', {
      method: 'POST',
      body: JSON.stringify({
        expected_food_plan_item_row_version: 2,
        target_meal_log_id: 'meal-1',
        expected_meal_log_row_version: 4,
      }),
    });
  });

  it('keeps legacy meal log list and rating update transport', async () => {
    const emptyItems: unknown[] = [];
    mockRequestWithHeaders.mockResolvedValueOnce({
      data: emptyItems,
      headers: new Headers({ 'X-Total-Count': '0', 'X-Has-More': 'false' }),
    });
    const list = await mealLogsApi.getMealLogs();
    expect(mockRequestWithHeaders).toHaveBeenCalledWith('/api/meal-logs');
    expect(list).toBe(emptyItems);
    expect(readPaginationMeta(list)).toEqual({ total: 0, hasMore: false });

    mockRequest.mockResolvedValueOnce({ id: 'meal-1' });
    await mealLogsApi.updateMealLog('meal-1', {
      expected_row_version: 5,
      food_entry_ratings: [{ id: 'entry-1', rating: 4 }],
    });
    expect(mockRequest).toHaveBeenCalledWith('/api/meal-logs/meal-1', {
      method: 'PATCH',
      body: JSON.stringify({
        expected_row_version: 5,
        food_entry_ratings: [{ id: 'entry-1', rating: 4 }],
      }),
    });
  });

  it('encodes pagination and date window query parameters and parses headers', async () => {
    const sample = [{ id: 'meal-51' }];
    mockRequestWithHeaders.mockResolvedValueOnce({
      data: sample,
      headers: new Headers({ 'X-Total-Count': '120', 'X-Has-More': 'true' }),
    });
    const page = await mealLogsApi.getMealLogsPage({
      date_from: '2026-06-01',
      date_to: '2026-07-15',
      limit: 50,
      offset: 50,
    });
    expect(mockRequestWithHeaders).toHaveBeenCalledWith(
      '/api/meal-logs?date_from=2026-06-01&date_to=2026-07-15&limit=50&offset=50',
    );
    expect(page).toEqual({ items: sample, total: 120, hasMore: true });
    expect(readPaginationMeta(page.items)).toEqual({ total: 120, hasMore: true });
  });

  it('fetches a single authoritative meal log by id', async () => {
    mockRequest.mockResolvedValueOnce({ id: 'meal-55' });
    await mealLogsApi.getMealLog('meal-55');
    expect(mockRequest).toHaveBeenCalledWith('/api/meal-logs/meal-55');
  });
});
