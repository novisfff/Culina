import { useEffect, useState, type CSSProperties } from 'react';
import type {
  ModelUsageBreakdownItem,
  ModelUsageCapability,
  ModelUsageFamilyOverview,
  ModelUsagePersonalOverview,
} from '../../api/types/modelUsage';
import {
  buildCapabilityCostDistribution,
  buildCapabilityRequestDistribution,
  buildModelUsageTrendPoints,
  formatCompactModelUsageCount,
  modelUsageDecimalToScaledInteger,
  modelUsageScaledIntegerToDecimal,
  type ModelUsageInsightMetric,
  type ModelUsageTrendWindow,
} from './modelUsageChartModel';
import {
  capabilityMeterFallback,
  formatModelUsageCny,
  formatModelUsageQuantity,
} from './modelUsageModel';
import { MODEL_USAGE_METER_UNIT_LABELS } from './modelUsageChartModel';
import { ModelUsageTrend } from './ModelUsageTrend';

type ModelUsageOverview = ModelUsagePersonalOverview | ModelUsageFamilyOverview;

function shortDayLabel(date: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date);
  return match ? `${Number(match[2])}/${Number(match[3])}` : date;
}

function monthDayLabel(date: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date);
  return match ? `${Number(match[2])} 月 ${Number(match[3])} 日` : date;
}

function capabilityMeterText(
  overview: ModelUsageOverview,
  capability: ModelUsageCapability,
): string | null {
  const fallback = capabilityMeterFallback(overview.meter_totals, capability);
  if (!fallback) return null;
  const numeric = Number(fallback.quantity);
  const unitLabel = MODEL_USAGE_METER_UNIT_LABELS[fallback.meter];
  if (unitLabel === '') {
    if (!Number.isFinite(numeric) || numeric <= 0) return null;
    return `${formatCompactModelUsageCount(numeric)} Token`;
  }
  const formatted = formatModelUsageQuantity(fallback.quantity);
  return formatted === '0' ? null : `${formatted} ${unitLabel}`;
}

function CapabilityDistribution(props: {
  overview: ModelUsageOverview;
  items: ModelUsageBreakdownItem[];
  metric: ModelUsageInsightMetric;
  isLoading: boolean;
  onSwitchMetric: (metric: ModelUsageInsightMetric) => void;
}) {
  const isCostMode = props.metric === 'cost';
  const distribution = isCostMode
    ? buildCapabilityCostDistribution(props.items)
    : buildCapabilityRequestDistribution(props.items);
  const totalRequests = props.items.reduce((sum, item) => sum + item.request_count, 0);

  if (props.isLoading && props.items.length === 0) {
    return <div className="model-usage-insight-empty" role="status">正在加载功能分布。</div>;
  }

  if (distribution.entries.length === 0) {
    return (
      <div className="model-usage-chart-zero-box">
        <strong>{isCostMode ? (props.items.length ? '暂无可分配的费用' : '暂无功能费用记录') : '暂无功能调用记录'}</strong>
        <p>
          {isCostMode
            ? '本周期已计入费用为 ¥0.00，切换「按次数」可立即查看各功能真实使用占比。'
            : '产生模型调用记录后，会在这里展示各功能的占比排行。'}
        </p>
        {isCostMode && totalRequests > 0 ? (
          <button
            type="button"
            className="model-usage-switch-inline"
            onClick={() => props.onSwitchMetric('count')}
          >
            查看调用次数占比
          </button>
        ) : null}
      </div>
    );
  }

  const stackSegments = distribution.entries.filter((entry) => entry.sharePercent > 0);

  return (
    <div className="model-usage-capability-distribution">
      {stackSegments.length > 0 ? (
        <div className="model-usage-stack-bar" aria-hidden="true">
          {stackSegments.map((entry) => (
            <span
              key={entry.capability}
              className={`model-usage-stack-seg capability-tone-${entry.capability}`}
              style={{ '--model-usage-share': `${Math.max(entry.sharePercent, 2)}%` } as CSSProperties}
            />
          ))}
        </div>
      ) : null}

      <ol className="model-usage-capability-ranking">
        {distribution.entries.map((entry) => {
          const costText = entry.sharePercent > 0 || entry.pricingComplete
            ? formatModelUsageCny(entry.costCny)
            : '未定价';
          const primaryValue = isCostMode
            ? costText
            : `${entry.requestCount.toLocaleString('zh-CN')} 次`;
          const meterHint = capabilityMeterText(props.overview, entry.capability);
          const leftMetaParts = isCostMode
            ? [`${entry.requestCount.toLocaleString('zh-CN')} 次`, meterHint].filter(Boolean)
            : [
                meterHint,
                !entry.pricingComplete && entry.unpricedEventCount > 0
                  ? `${entry.unpricedEventCount} 次未定价`
                  : null,
              ].filter(Boolean);
          const rightMeta = isCostMode
            ? (!entry.pricingComplete && entry.unpricedEventCount > 0
              ? `${entry.unpricedEventCount} 次未定价`
              : '')
            : (entry.pricingComplete || (modelUsageDecimalToScaledInteger(entry.costCny) ?? 0n) > 0n
              ? formatModelUsageCny(entry.costCny)
              : '未定价');

          return (
            <li key={entry.capability} className="model-usage-capability-item">
              <div className="model-usage-capability-row-top">
                <span className="model-usage-capability-name">
                  <span className={`model-usage-capability-dot capability-tone-${entry.capability}`} aria-hidden="true" />
                  <strong>{entry.label}</strong>
                </span>
                <span className="model-usage-capability-nums model-usage-number">
                  <strong>{primaryValue}</strong>
                  <span>{entry.sharePercent > 0 ? `${entry.sharePercent}%` : '0%'}</span>
                </span>
              </div>
              <span className="model-usage-capability-share-track" aria-hidden="true">
                <span
                  className={`capability-tone-${entry.capability}`}
                  style={{ '--model-usage-share': `${entry.sharePercent}%` } as CSSProperties}
                />
              </span>
              <div className="model-usage-capability-row-sub model-usage-number">
                <span>{leftMetaParts.join(' · ') || (entry.sharePercent > 0 ? `占 ${entry.sharePercent}%` : '暂不计入占比')}</span>
                {rightMeta ? <span>{rightMeta}</span> : null}
              </div>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

export function ModelUsageInsights(props: {
  overview: ModelUsageOverview;
  trendWindow: ModelUsageTrendWindow;
  dailyTrendItems: ModelUsageBreakdownItem[];
  capabilityItems: ModelUsageBreakdownItem[];
  isDailyTrendLoading: boolean;
  isCapabilityBreakdownLoading: boolean;
  isPhoneViewport?: boolean;
}) {
  const [metricOverride, setMetricOverride] = useState<ModelUsageInsightMetric | null>(null);
  useEffect(() => {
    setMetricOverride(null);
  }, [props.overview.period, props.overview.scope]);

  const hasRecordedCost = (modelUsageDecimalToScaledInteger(props.overview.known_priced_cost_cny) ?? 0n) > 0n;
  const defaultMetric: ModelUsageInsightMetric = hasRecordedCost ? 'cost' : 'count';
  const metric: ModelUsageInsightMetric = metricOverride ?? defaultMetric;
  const isCostMode = metric === 'cost';

  const trendPoints = buildModelUsageTrendPoints(props.dailyTrendItems, props.trendWindow);
  const peakPoint = trendPoints.reduce<(typeof trendPoints)[number] | undefined>((best, point) => {
    if (!best) return point;
    return isCostMode
      ? (point.amount > best.amount ? point : best)
      : (point.requestCount > best.requestCount ? point : best);
  }, undefined);
  const hasPeak = Boolean(
    peakPoint && (isCostMode ? peakPoint.amount > 0n : peakPoint.requestCount > 0),
  );
  const peakSubtitle = hasPeak && peakPoint
    ? (props.isPhoneViewport
      ? `${shortDayLabel(props.trendWindow.startDate)} – ${shortDayLabel(props.trendWindow.endDate)} · 峰值 ${shortDayLabel(peakPoint.date)}（${isCostMode ? formatModelUsageCny(modelUsageScaledIntegerToDecimal(peakPoint.amount)) : `${peakPoint.requestCount} 次`}）`
      : `${props.trendWindow.startDate} 至 ${props.trendWindow.endDate} · 峰值 ${monthDayLabel(peakPoint.date)}（${isCostMode ? formatModelUsageCny(modelUsageScaledIntegerToDecimal(peakPoint.amount)) : `${peakPoint.requestCount} 次`}）`)
    : `${props.trendWindow.startDate} 至 ${props.trendWindow.endDate}`;

  const autoHintText = metricOverride === null && !hasRecordedCost
    ? '本月费用为 ¥0.00，已自动按「调用次数」展示'
    : '近 30 天趋势与功能构成联动切换';

  return (
    <section className="model-usage-insights" aria-labelledby="model-usage-insights-heading">
      <div className="model-usage-insights-head">
        <h2 id="model-usage-insights-heading">趋势与构成</h2>
        <div className="model-usage-insights-controls">
          <span className="model-usage-auto-hint">{autoHintText}</span>
          <div className="model-usage-metric-toggle" role="group" aria-label="图表指标维度">
            <button
              type="button"
              aria-pressed={metric === 'count'}
              onClick={() => setMetricOverride('count')}
            >
              按次数
            </button>
            <button
              type="button"
              aria-pressed={metric === 'cost'}
              onClick={() => setMetricOverride('cost')}
            >
              按费用
            </button>
          </div>
        </div>
      </div>

      <div className="model-usage-insights-grid">
        <article className="model-usage-insight-card model-usage-trend-panel" aria-labelledby="model-usage-trend-heading">
          <div className="model-usage-insight-card-head">
            <div>
              <h3 id="model-usage-trend-heading">{isCostMode ? '每日费用趋势' : '每日调用趋势'}</h3>
              <p className="model-usage-number">{peakSubtitle}</p>
            </div>
            <span>近 30 天</span>
          </div>
          <ModelUsageTrend
            items={props.dailyTrendItems}
            window={props.trendWindow}
            metric={metric}
            isLoading={props.isDailyTrendLoading}
            isPhoneViewport={props.isPhoneViewport}
            onSwitchMetric={setMetricOverride}
          />
        </article>

        <article className="model-usage-insight-card model-usage-capability-panel" aria-labelledby="model-usage-capability-heading">
          <div className="model-usage-insight-card-head">
            <div>
              <h3 id="model-usage-capability-heading">{isCostMode ? '功能费用分布' : '功能调用分布'}</h3>
              <p>{isCostMode ? '按已计入费用排序，看清费用主要来源' : '按请求次数排序，看清高频使用的能力'}</p>
            </div>
          </div>
          <CapabilityDistribution
            overview={props.overview}
            items={props.capabilityItems}
            metric={metric}
            isLoading={props.isCapabilityBreakdownLoading}
            onSwitchMetric={setMetricOverride}
          />
        </article>
      </div>
    </section>
  );
}
