import type {
  ModelUsageBreakdownItem,
  ModelUsageCapability,
  ModelUsageFamilyOverview,
  ModelUsageMeter,
  ModelUsageMeterTotal,
  ModelUsagePersonalOverview,
} from '../../api/types/modelUsage';
import {
  addCalendarDaysToDateKey,
  calendarDaysBetweenDateKeys,
  dateKeyFromUtcParts,
} from '../../lib/date';
import {
  MODEL_USAGE_CAPABILITY_OPTIONS,
  MODEL_USAGE_METER_OPTIONS,
} from './modelUsageOptions';

export type ModelUsageInsightMetric = 'cost' | 'count';

const DECIMAL_SCALE = 12;
const DECIMAL_FACTOR = 10n ** BigInt(DECIMAL_SCALE);
export const MODEL_USAGE_TREND_DAY_COUNT = 30;
export const MODEL_USAGE_TREND_VISIBLE_DAY_COUNT = 7;

export function modelUsageDecimalToScaledInteger(value: string | null | undefined): bigint | null {
  if (typeof value !== 'string') return null;
  const match = /^(\d+)(?:\.(\d+))?$/.exec(value.trim());
  if (!match) return null;
  const integer = match[1] ?? '0';
  const fraction = (match[2] ?? '').slice(0, DECIMAL_SCALE).padEnd(DECIMAL_SCALE, '0');
  return BigInt(integer) * DECIMAL_FACTOR + BigInt(fraction);
}

export function modelUsageScaledIntegerToDecimal(value: bigint): string {
  const integer = value / DECIMAL_FACTOR;
  const fraction = String(value % DECIMAL_FACTOR).padStart(DECIMAL_SCALE, '0');
  return `${integer}.${fraction}`;
}

export function formatCompactModelUsageCount(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return '0';
  if (value >= 100_000_000) return `${(value / 100_000_000).toFixed(2).replace(/\.?0+$/, '')} 亿`;
  if (value >= 10_000) return `${(value / 10_000).toFixed(1).replace(/\.0$/, '')} 万`;
  return Math.round(value).toLocaleString('zh-CN');
}

export interface ModelUsageTrendWindow {
  startDate: string;
  endDate: string;
  periods: string[];
}

export interface ModelUsageTrendPoint {
  date: string;
  amount: bigint;
  requestCount: number;
  hasRecord: boolean;
}

export function buildModelUsageTrendWindow(
  period: string,
  currentDate: string,
): ModelUsageTrendWindow {
  const match = /^(\d{4})-(\d{2})$/.exec(period);
  if (!match) throw new Error('Invalid model usage period');
  const year = Number(match[1]);
  const month = Number(match[2]);
  const selectedPeriodEnd = dateKeyFromUtcParts(year, month + 1, 0);
  const endDate = currentDate.slice(0, 7) === period ? currentDate : selectedPeriodEnd;
  const startDate = addCalendarDaysToDateKey(endDate, -(MODEL_USAGE_TREND_DAY_COUNT - 1));
  const startPeriod = startDate.slice(0, 7);
  const endPeriod = endDate.slice(0, 7);
  return {
    startDate,
    endDate,
    periods: startPeriod === endPeriod ? [endPeriod] : [startPeriod, endPeriod],
  };
}

export function buildModelUsageTrendPoints(
  items: ModelUsageBreakdownItem[],
  window: Pick<ModelUsageTrendWindow, 'startDate' | 'endDate'>,
): ModelUsageTrendPoint[] {
  const amountsByDate = new Map<string, bigint>();
  const requestsByDate = new Map<string, number>();
  const recordedDates = new Set<string>();
  for (const item of items) {
    if (!item.local_day || item.local_day < window.startDate || item.local_day > window.endDate) continue;
    const amount = modelUsageDecimalToScaledInteger(item.known_priced_cost_cny);
    const reqs = Number.isFinite(item.request_count) && item.request_count > 0 ? item.request_count : 0;
    if (amount === null && reqs <= 0) continue;
    recordedDates.add(item.local_day);
    if (amount !== null) {
      amountsByDate.set(item.local_day, (amountsByDate.get(item.local_day) ?? 0n) + amount);
    }
    if (reqs > 0) {
      requestsByDate.set(item.local_day, (requestsByDate.get(item.local_day) ?? 0) + reqs);
    }
  }

  const dayCount = calendarDaysBetweenDateKeys(window.endDate, window.startDate) + 1;
  if (dayCount <= 0) return [];
  return Array.from({ length: dayCount }, (_, index) => {
    const date = addCalendarDaysToDateKey(window.startDate, index);
    return {
      date,
      amount: amountsByDate.get(date) ?? 0n,
      requestCount: requestsByDate.get(date) ?? 0,
      hasRecord: recordedDates.has(date),
    };
  });
}

function formatScaledQuantity(value: bigint): string {
  const decimal = modelUsageScaledIntegerToDecimal(value);
  const concise = decimal.replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '');
  const [integer = '0', fraction] = concise.split('.');
  const groupedInteger = integer.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  return fraction ? `${groupedInteger}.${fraction}` : groupedInteger;
}

export interface CapabilityCostDistributionEntry {
  capability: ModelUsageCapability;
  label: string;
  costCny: string;
  requestCount: number;
  sharePercent: number;
  pricingComplete: boolean;
  unpricedEventCount: number;
}

export interface CapabilityCostDistribution {
  totalCostCny: string;
  totalRequests: number;
  entries: CapabilityCostDistributionEntry[];
}

type CapabilityAccumulator = {
  amount: bigint;
  requestCount: number;
  pricingComplete: boolean;
  unpricedEventCount: number;
};

function accumulateCapabilities(items: ModelUsageBreakdownItem[]) {
  const byCapability = new Map<ModelUsageCapability, CapabilityAccumulator>();

  for (const item of items) {
    if (!item.capability) continue;
    const amount = modelUsageDecimalToScaledInteger(item.known_priced_cost_cny);
    const reqs = Number.isFinite(item.request_count) && item.request_count > 0 ? item.request_count : 0;
    if (amount === null && item.unpriced_event_count <= 0 && reqs <= 0) continue;
    const current = byCapability.get(item.capability) ?? {
      amount: 0n,
      requestCount: 0,
      pricingComplete: true,
      unpricedEventCount: 0,
    };
    current.amount += amount ?? 0n;
    current.requestCount += reqs;
    current.pricingComplete &&= item.pricing_complete;
    current.unpricedEventCount += item.unpriced_event_count;
    byCapability.set(item.capability, current);
  }

  return byCapability;
}

export function buildCapabilityCostDistribution(
  items: ModelUsageBreakdownItem[],
): CapabilityCostDistribution {
  const byCapability = accumulateCapabilities(items);

  const total = [...byCapability.values()].reduce((sum, entry) => sum + entry.amount, 0n);
  const totalRequests = [...byCapability.values()].reduce((sum, entry) => sum + entry.requestCount, 0);
  const entries = [...byCapability.entries()]
    .filter(([, entry]) => entry.amount > 0n || entry.unpricedEventCount > 0)
    .sort(([, left], [, right]) => {
      if (left.amount !== right.amount) return left.amount > right.amount ? -1 : 1;
      if (left.unpricedEventCount !== right.unpricedEventCount) return right.unpricedEventCount - left.unpricedEventCount;
      return right.requestCount - left.requestCount;
    })
    .map(([capability, entry]) => {
      const shareTenths = total > 0n
        ? Number((entry.amount * 1000n + total / 2n) / total)
        : 0;
      return {
        capability,
        label: MODEL_USAGE_CAPABILITY_OPTIONS[capability].label,
        costCny: modelUsageScaledIntegerToDecimal(entry.amount),
        requestCount: entry.requestCount,
        sharePercent: shareTenths / 10,
        pricingComplete: entry.pricingComplete,
        unpricedEventCount: entry.unpricedEventCount,
      };
    });

  return {
    totalCostCny: modelUsageScaledIntegerToDecimal(total),
    totalRequests,
    entries,
  };
}

export function buildCapabilityRequestDistribution(
  items: ModelUsageBreakdownItem[],
): CapabilityCostDistribution {
  const byCapability = accumulateCapabilities(items);

  const totalCost = [...byCapability.values()].reduce((sum, entry) => sum + entry.amount, 0n);
  const totalRequests = [...byCapability.values()].reduce((sum, entry) => sum + entry.requestCount, 0);
  const entries = [...byCapability.entries()]
    .filter(([, entry]) => entry.requestCount > 0 || entry.amount > 0n || entry.unpricedEventCount > 0)
    .sort(([, left], [, right]) => {
      if (left.requestCount !== right.requestCount) return right.requestCount - left.requestCount;
      if (left.amount !== right.amount) return left.amount > right.amount ? -1 : 1;
      return right.unpricedEventCount - left.unpricedEventCount;
    })
    .map(([capability, entry]) => {
      const shareTenths = totalRequests > 0
        ? Math.round((entry.requestCount * 1000) / totalRequests)
        : 0;
      return {
        capability,
        label: MODEL_USAGE_CAPABILITY_OPTIONS[capability].label,
        costCny: modelUsageScaledIntegerToDecimal(entry.amount),
        requestCount: entry.requestCount,
        sharePercent: shareTenths / 10,
        pricingComplete: entry.pricingComplete,
        unpricedEventCount: entry.unpricedEventCount,
      };
    });

  return {
    totalCostCny: modelUsageScaledIntegerToDecimal(totalCost),
    totalRequests,
    entries,
  };
}

export type ModelUsageKpiSecondary = {
  label: string;
  value: string;
  unit?: string;
  subline: string;
  mobileSubline?: string;
};

export type ModelUsageKpiSummary = {
  hasRecordedCost: boolean;
  defaultMetric: ModelUsageInsightMetric;
  activeDaysInPeriod: number;
  avgDailyRequests: number | null;
  avgDailyCostDecimal: string | null;
  totalTokens: number;
  inputTokens: number;
  outputTokens: number;
  cachedTokens: number;
  cacheHitPercent: number | null;
  secondary: ModelUsageKpiSecondary;
};

function meterNumericTotal(totals: ModelUsageMeterTotal[], meter: ModelUsageMeter): number {
  let sum = 0;
  for (const item of totals) {
    if (item.meter !== meter) continue;
    const parsed = Number(item.quantity);
    if (Number.isFinite(parsed) && parsed > 0) sum += parsed;
  }
  return sum;
}

export function buildModelUsageKpiSummary(args: {
  overview: ModelUsagePersonalOverview | ModelUsageFamilyOverview;
  dailyTrendItems: ModelUsageBreakdownItem[];
  capabilityItems: ModelUsageBreakdownItem[];
}): ModelUsageKpiSummary {
  const { overview, dailyTrendItems, capabilityItems } = args;
  const costScaled = modelUsageDecimalToScaledInteger(overview.known_priced_cost_cny) ?? 0n;
  const hasRecordedCost = costScaled > 0n;
  const defaultMetric: ModelUsageInsightMetric = hasRecordedCost ? 'cost' : 'count';

  const periodPrefix = `${overview.period}-`;
  const activeDaysSet = new Set<string>();
  for (const item of dailyTrendItems) {
    if (!item.local_day || !item.local_day.startsWith(periodPrefix)) continue;
    if (item.request_count > 0 || (modelUsageDecimalToScaledInteger(item.known_priced_cost_cny) ?? 0n) > 0n) {
      activeDaysSet.add(item.local_day);
    }
  }
  const activeDaysInPeriod = activeDaysSet.size;
  const avgDailyRequests = activeDaysInPeriod > 0
    ? Math.max(1, Math.round(overview.request_count / activeDaysInPeriod))
    : null;
  const avgDailyCostDecimal = hasRecordedCost && activeDaysInPeriod > 0
    ? modelUsageScaledIntegerToDecimal(costScaled / BigInt(activeDaysInPeriod))
    : null;

  const inputTokens = meterNumericTotal(overview.meter_totals, 'input_tokens');
  const outputTokens = meterNumericTotal(overview.meter_totals, 'output_tokens');
  const cachedTokens = meterNumericTotal(overview.meter_totals, 'cached_input_tokens');
  const explicitTotalTokens = meterNumericTotal(overview.meter_totals, 'total_tokens');
  const totalTokens = explicitTotalTokens > 0 ? explicitTotalTokens : (inputTokens + outputTokens);
  const cacheHitPercent = inputTokens > 0 && cachedTokens > 0
    ? Math.min(100, Math.round((cachedTokens / inputTokens) * 100))
    : null;

  const generatedImages = Math.round(meterNumericTotal(overview.meter_totals, 'generated_images'));
  const audioSeconds = meterNumericTotal(overview.meter_totals, 'audio_input_seconds')
    + meterNumericTotal(overview.meter_totals, 'audio_output_seconds');
  const embeddingTokens = meterNumericTotal(overview.meter_totals, 'embedding_tokens');
  const ttsChars = Math.round(meterNumericTotal(overview.meter_totals, 'tts_characters'));
  const rerankRequests = Math.round(meterNumericTotal(overview.meter_totals, 'rerank_requests'));

  const secondary = buildSecondaryKpi({
    generatedImages,
    audioSeconds,
    embeddingTokens,
    ttsChars,
    rerankRequests,
    capabilityItems,
  });

  return {
    hasRecordedCost,
    defaultMetric,
    activeDaysInPeriod,
    avgDailyRequests,
    avgDailyCostDecimal,
    totalTokens,
    inputTokens,
    outputTokens,
    cachedTokens,
    cacheHitPercent,
    secondary,
  };
}

function buildSecondaryKpi(args: {
  generatedImages: number;
  audioSeconds: number;
  embeddingTokens: number;
  ttsChars: number;
  rerankRequests: number;
  capabilityItems: ModelUsageBreakdownItem[];
}): ModelUsageKpiSecondary {
  const { generatedImages, audioSeconds, embeddingTokens, ttsChars, rerankRequests, capabilityItems } = args;
  const audioMinText = audioSeconds >= 60
    ? `${(audioSeconds / 60).toFixed(1).replace(/\.0$/, '')} 分钟`
    : `${Math.round(audioSeconds)} 秒`;
  const audioMobileText = audioSeconds >= 60
    ? `${(audioSeconds / 60).toFixed(1).replace(/\.0$/, '')}分`
    : `${Math.round(audioSeconds)}秒`;

  if (generatedImages > 0) {
    const parts: string[] = [];
    const mobileParts: string[] = [];
    if (audioSeconds > 0) {
      parts.push(`语音 ${audioMinText}`);
      mobileParts.push(`语音 ${audioMobileText}`);
    }
    if (embeddingTokens > 0) {
      parts.push(`搜索 ${formatCompactModelUsageCount(embeddingTokens)}`);
      mobileParts.push(`搜 ${formatCompactModelUsageCount(embeddingTokens)}`);
    } else if (rerankRequests > 0) {
      parts.push(`排序 ${rerankRequests} 次`);
      mobileParts.push(`排序 ${rerankRequests}次`);
    }
    return {
      label: '多媒体与搜索',
      value: generatedImages.toLocaleString('zh-CN'),
      unit: '张图',
      subline: parts.length ? parts.join(' · ') : '菜谱与食物生图产出',
      mobileSubline: mobileParts.length ? mobileParts.join(' · ') : '生图产出',
    };
  }

  if (audioSeconds > 0) {
    const parts: string[] = [];
    if (embeddingTokens > 0) parts.push(`搜索 ${formatCompactModelUsageCount(embeddingTokens)}`);
    if (ttsChars > 0) parts.push(`播报 ${formatCompactModelUsageCount(ttsChars)} 字`);
    return {
      label: '语音与搜索',
      value: audioSeconds >= 60 ? (audioSeconds / 60).toFixed(1).replace(/\.0$/, '') : String(Math.round(audioSeconds)),
      unit: audioSeconds >= 60 ? '分钟' : '秒',
      subline: parts.length ? parts.join(' · ') : '语音转写与播报时长',
    };
  }

  if (embeddingTokens > 0) {
    return {
      label: '智能搜索',
      value: formatCompactModelUsageCount(embeddingTokens),
      unit: 'Token',
      subline: rerankRequests > 0 ? `含 ${rerankRequests} 次搜索排序` : '家庭食材与菜谱语义索引',
    };
  }

  if (ttsChars > 0) {
    return {
      label: '语音播报',
      value: formatCompactModelUsageCount(ttsChars),
      unit: '字',
      subline: '本周期文字转语音字符数',
    };
  }

  const reqDist = buildCapabilityRequestDistribution(capabilityItems);
  const top = reqDist.entries[0];
  if (top) {
    return {
      label: '最常用功能',
      value: top.label,
      subline: `${top.requestCount.toLocaleString('zh-CN')} 次 · 占 ${top.sharePercent}%`,
    };
  }

  return {
    label: '其他产出',
    value: '—',
    subline: '暂无图片、语音或搜索用量',
  };
}

export type ModelUsageMeterUnit = 'tokens' | 'seconds' | 'characters' | 'counts';

export interface ModelUsageMeterChartItem {
  meter: ModelUsageMeter;
  label: string;
  quantity: string;
  quantityText: string;
  unitLabel: string;
}

export interface ModelUsageMeterGroup {
  unit: ModelUsageMeterUnit;
  label: string;
  items: ModelUsageMeterChartItem[];
}

const METER_UNIT: Record<ModelUsageMeter, ModelUsageMeterUnit> = {
  input_tokens: 'tokens',
  uncached_input_tokens: 'tokens',
  cached_input_tokens: 'tokens',
  output_tokens: 'tokens',
  total_tokens: 'tokens',
  embedding_tokens: 'tokens',
  audio_input_tokens: 'tokens',
  audio_output_tokens: 'tokens',
  tts_tokens: 'tokens',
  audio_input_seconds: 'seconds',
  audio_output_seconds: 'seconds',
  tts_characters: 'characters',
  rerank_requests: 'counts',
  rerank_documents: 'counts',
  generated_images: 'counts',
  request_units: 'counts',
};

export const MODEL_USAGE_METER_UNIT_LABELS: Record<ModelUsageMeter, string> = {
  input_tokens: '',
  uncached_input_tokens: '',
  cached_input_tokens: '',
  output_tokens: '',
  total_tokens: '',
  embedding_tokens: '',
  audio_input_tokens: '',
  audio_output_tokens: '',
  tts_tokens: '',
  audio_input_seconds: '秒',
  audio_output_seconds: '秒',
  tts_characters: '字',
  rerank_requests: '次',
  rerank_documents: '篇',
  generated_images: '张',
  request_units: '次',
};

const METER_GROUPS: ReadonlyArray<{ unit: ModelUsageMeterUnit; label: string }> = [
  { unit: 'tokens', label: '文本用量（Token）' },
  { unit: 'seconds', label: '音频时长' },
  { unit: 'characters', label: '内容规模' },
  { unit: 'counts', label: '次数与产出' },
];

const METER_DISPLAY_ORDER: readonly ModelUsageMeter[] = [
  'total_tokens', 'input_tokens', 'output_tokens', 'cached_input_tokens', 'uncached_input_tokens',
  'embedding_tokens', 'audio_input_tokens', 'audio_output_tokens', 'tts_tokens',
  'audio_input_seconds', 'audio_output_seconds', 'tts_characters', 'generated_images',
  'request_units', 'rerank_requests', 'rerank_documents',
];

export function buildModelUsageMeterGroups(totals: ModelUsageMeterTotal[]): ModelUsageMeterGroup[] {
  const quantities = new Map<ModelUsageMeter, bigint>();
  for (const total of totals) {
    const quantity = modelUsageDecimalToScaledInteger(total.quantity);
    if (quantity === null) continue;
    quantities.set(total.meter, (quantities.get(total.meter) ?? 0n) + quantity);
  }

  return METER_GROUPS.map(({ unit, label }) => ({
    unit,
    label,
    items: [...quantities.entries()]
      .filter(([meter, quantity]) => METER_UNIT[meter] === unit && quantity > 0n)
      .sort(([left], [right]) => METER_DISPLAY_ORDER.indexOf(left) - METER_DISPLAY_ORDER.indexOf(right))
      .map(([meter, quantity]) => ({
        meter,
        // The group heading supplies Token once; avoid repeating units in every cell.
        label: unit === 'tokens' ? MODEL_USAGE_METER_OPTIONS[meter].label.replace(/\s*（?Token）?$/, '') : MODEL_USAGE_METER_OPTIONS[meter].label,
        quantity: modelUsageScaledIntegerToDecimal(quantity),
        quantityText: formatScaledQuantity(quantity),
        unitLabel: MODEL_USAGE_METER_UNIT_LABELS[meter],
      })),
  })).filter((group) => group.items.length > 0);
}
