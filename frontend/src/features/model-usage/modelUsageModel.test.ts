import { describe, expect, it } from 'vitest';
import type { ModelUsagePersonalOverview } from '../../api/types';
import {
  buildModelUsageWorkspaceViewModel,
  capabilityMeterFallback,
  costDisplay,
  formatModelUsageCny,
} from './modelUsageModel';
import {
  MODEL_USAGE_CAPABILITY_METERS,
  MODEL_USAGE_CAPABILITY_OPTIONS,
  MODEL_USAGE_ERROR_OPTIONS,
  MODEL_USAGE_METER_OPTIONS,
} from './modelUsageOptions';

function personalOverview(overrides: Partial<ModelUsagePersonalOverview> = {}): ModelUsagePersonalOverview {
  return {
    family_id: 'family-1',
    scope: 'me',
    period: '2026-07',
    source: 'raw',
    usage_mode: 'simple',
    request_count: 0,
    known_priced_cost_cny: '0.000000000000',
    pricing_complete: true,
    unpriced_event_count: 0,
    total_cost_cny: '0.000000000000',
    meter_totals: [],
    ...overrides,
  };
}

describe('model usage display model', () => {
  it.each([
    ['0.000000000000', '¥0.00'],
    ['0.001000000000', '小于 ¥0.01'],
    ['12.345000000000', '¥12.35'],
  ])('formats CNY for display without floating-point rounding drift (%s)', (raw, expected) => {
    expect(formatModelUsageCny(raw)).toBe(expected);
  });

  it('distinguishes all-unpriced and partially priced cost summaries', () => {
    expect(costDisplay({
      request_count: 3,
      known_priced_cost_cny: '0.000000000000',
      pricing_complete: false,
      unpriced_event_count: 3,
    })).toBe('未定价');
    expect(costDisplay({
      request_count: 2,
      known_priced_cost_cny: '12.345000000000',
      pricing_complete: false,
      unpriced_event_count: 1,
    })).toBe('已记录 ¥12.35，另有未定价用量');
  });

  it('maps central labels instead of exposing backend enum text at call sites', () => {
    expect(MODEL_USAGE_CAPABILITY_OPTIONS.llm.label).toBe('文本与图片理解');
    expect(MODEL_USAGE_METER_OPTIONS.generated_images.label).toBe('生成图片');
    expect(MODEL_USAGE_ERROR_OPTIONS.model_usage_budget_exceeded.title).toBe('本月模型额度已用完');
    expect(MODEL_USAGE_ERROR_OPTIONS.model_usage_query_unavailable.title).toBe('模型用量暂不可用');
  });

  it('keeps capability meter choices aligned with production provider billing contracts', () => {
    expect(MODEL_USAGE_CAPABILITY_METERS.rerank).toEqual(['input_tokens']);
    expect(MODEL_USAGE_CAPABILITY_METERS.realtime_audio).toEqual([
      'audio_input_seconds',
      'tts_characters',
    ]);
  });

  it('uses overview meter totals only when the meter identifies one capability', () => {
    const totals = [
      { meter: 'input_tokens' as const, quantity: '120.000000000000' },
      { meter: 'generated_images' as const, quantity: '2.000000000000' },
    ];

    expect(capabilityMeterFallback(totals, 'llm')).toBeNull();
    expect(capabilityMeterFallback(totals, 'rerank')).toBeNull();
    expect(capabilityMeterFallback(totals, 'image_generation')).toEqual(totals[1]);
  });

  it('distinguishes first load, full error, empty data, ready data and stale refresh errors', () => {
    expect(buildModelUsageWorkspaceViewModel({
      overview: null,
      breakdown: null,
      dailyTrend: null,
      isInitialLoading: true,
      isRefreshing: false,
      isDailyTrendLoading: false,
      error: null,
    })).toMatchObject({ state: 'loading' });

    expect(buildModelUsageWorkspaceViewModel({
      overview: null,
      breakdown: null,
      dailyTrend: null,
      isInitialLoading: false,
      isRefreshing: false,
      isDailyTrendLoading: false,
      error: new Error('network down'),
    })).toMatchObject({ state: 'error', errorMessage: 'network down' });

    expect(buildModelUsageWorkspaceViewModel({
      overview: personalOverview(),
      breakdown: null,
      dailyTrend: null,
      isInitialLoading: false,
      isRefreshing: false,
      isDailyTrendLoading: false,
      error: null,
    })).toMatchObject({ state: 'empty', cost: '¥0.00' });

    const ready = buildModelUsageWorkspaceViewModel({
      overview: personalOverview({
        request_count: 1,
        known_priced_cost_cny: '1.000000000000',
        total_cost_cny: '1.000000000000',
        meter_totals: [{ meter: 'input_tokens', quantity: '100.000000000000' }],
      }),
      breakdown: null,
      dailyTrend: null,
      isInitialLoading: false,
      isRefreshing: true,
      isDailyTrendLoading: false,
      error: new Error('offline'),
    });
    expect(ready).toMatchObject({
      state: 'ready',
      cost: '¥1.00',
      isRefreshing: true,
      refreshError: 'offline',
    });
  });
});
