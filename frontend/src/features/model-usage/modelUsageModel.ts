import type {
  ModelUsageBreakdown,
  ModelUsageCapability,
  ModelUsageCostSummary,
  ModelUsageFamilyOverview,
  ModelUsageMeterTotal,
  ModelUsagePersonalOverview,
} from '../../api/types/modelUsage';
import { MODEL_USAGE_CAPABILITY_METERS } from './modelUsageOptions';

type ModelUsageOverview = ModelUsagePersonalOverview | ModelUsageFamilyOverview;

type ParsedDecimal = {
  integer: string;
  fraction: string;
  isZero: boolean;
};

function parseNonNegativeDecimal(value: string | null | undefined): ParsedDecimal | null {
  if (typeof value !== 'string') return null;
  const match = /^(\d+)(?:\.(\d+))?$/.exec(value.trim());
  if (!match) return null;
  const integer = match[1] ?? '0';
  const fraction = match[2] ?? '';
  return {
    integer,
    fraction,
    isZero: /^0*$/.test(integer) && /^0*$/.test(fraction),
  };
}

function hasNonZeroDecimal(value: string | null | undefined) {
  return parseNonNegativeDecimal(value)?.isZero === false;
}

function roundedCents(decimal: ParsedDecimal): bigint {
  const hundredths = `${decimal.fraction}00`.slice(0, 2);
  const thirdDecimal = decimal.fraction[2] ?? '0';
  let cents = BigInt(decimal.integer) * 100n + BigInt(hundredths || '0');
  if (thirdDecimal >= '5') cents += 1n;
  return cents;
}

/** Formats a server Decimal only for display without passing through floating point. */
export function formatModelUsageCny(value: string | null | undefined): string {
  const decimal = parseNonNegativeDecimal(value);
  if (!decimal) return '—';
  const cents = roundedCents(decimal);
  if (!decimal.isZero && cents === 0n) return '小于 ¥0.01';
  const yuan = cents / 100n;
  const centPart = String(cents % 100n).padStart(2, '0');
  return `¥${yuan}.${centPart}`;
}

export function costDisplay(summary: ModelUsageCostSummary): string {
  if (!summary.pricing_complete && !hasNonZeroDecimal(summary.known_priced_cost_cny)) return '未定价';
  const known = formatModelUsageCny(summary.known_priced_cost_cny);
  return summary.pricing_complete ? known : `已记录 ${known}，另有未定价用量`;
}

export function formatModelUsageQuantity(value: string): string {
  return value.replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '');
}

export function capabilityMeterFallback(
  meterTotals: ModelUsageMeterTotal[],
  capability: ModelUsageCapability,
): ModelUsageMeterTotal | null {
  for (const total of meterTotals) {
    if (!MODEL_USAGE_CAPABILITY_METERS[capability].includes(total.meter)) continue;
    const matchingCapabilities = (Object.keys(MODEL_USAGE_CAPABILITY_METERS) as ModelUsageCapability[])
      .filter((candidate) => MODEL_USAGE_CAPABILITY_METERS[candidate].includes(total.meter));
    if (matchingCapabilities.length === 1) return total;
  }
  return null;
}

function hasMeasuredUsage(
  overview: ModelUsageOverview,
  breakdown: ModelUsageBreakdown | null,
  dailyTrend: ModelUsageBreakdown | null,
  capabilityBreakdown: ModelUsageBreakdown | null,
): boolean {
  return Boolean(
    overview.request_count > 0 ||
      hasNonZeroDecimal(overview.known_priced_cost_cny) ||
      overview.unpriced_event_count > 0 ||
      overview.meter_totals.some((item) => hasNonZeroDecimal(item.quantity)) ||
      breakdown?.items.length ||
      dailyTrend?.items.length ||
      capabilityBreakdown?.items.length,
  );
}

function errorMessage(reason: unknown): string {
  return reason instanceof Error && reason.message ? reason.message : '暂时无法加载模型用量';
}

type WorkspaceDataState = {
  overview: ModelUsageOverview;
  breakdown: ModelUsageBreakdown | null;
  dailyTrend: ModelUsageBreakdown | null;
  capabilityBreakdown: ModelUsageBreakdown | null;
  cost: string;
  isRefreshing: boolean;
  isDailyTrendLoading: boolean;
  isCapabilityBreakdownLoading: boolean;
  refreshError: string | null;
};

export type ModelUsageWorkspaceViewModel =
  | { state: 'loading' }
  | { state: 'error'; errorMessage: string }
  | ({ state: 'empty' | 'ready' } & WorkspaceDataState);

export function buildModelUsageWorkspaceViewModel(args: {
  overview: ModelUsageOverview | null;
  breakdown: ModelUsageBreakdown | null;
  dailyTrend: ModelUsageBreakdown | null;
  capabilityBreakdown?: ModelUsageBreakdown | null;
  isInitialLoading: boolean;
  isRefreshing: boolean;
  isDailyTrendLoading: boolean;
  isCapabilityBreakdownLoading?: boolean;
  error: unknown;
}): ModelUsageWorkspaceViewModel {
  if (!args.overview) {
    if (args.isInitialLoading) return { state: 'loading' };
    return { state: 'error', errorMessage: errorMessage(args.error) };
  }

  const data: WorkspaceDataState = {
    overview: args.overview,
    breakdown: args.breakdown,
    dailyTrend: args.dailyTrend,
    capabilityBreakdown: args.capabilityBreakdown ?? null,
    cost: costDisplay(args.overview),
    isRefreshing: args.isRefreshing,
    isDailyTrendLoading: args.isDailyTrendLoading,
    isCapabilityBreakdownLoading: args.isCapabilityBreakdownLoading ?? false,
    refreshError: args.error ? errorMessage(args.error) : null,
  };
  return {
    state: hasMeasuredUsage(
      args.overview,
      args.breakdown,
      args.dailyTrend,
      args.capabilityBreakdown ?? null,
    ) ? 'ready' : 'empty',
    ...data,
  };
}
