import { useEffect, useId, useState } from 'react';
import type { ModelUsageBreakdownItem } from '../../api/types/modelUsage';
import { formatModelUsageCny } from './modelUsageModel';
import {
  buildModelUsageTrendPoints,
  modelUsageScaledIntegerToDecimal,
  type ModelUsageInsightMetric,
  type ModelUsageTrendWindow,
} from './modelUsageChartModel';

function monthDayLabel(date: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date);
  return match ? `${Number(match[2])} 月 ${Number(match[3])} 日` : date;
}

function shortDayLabel(date: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date);
  return match ? `${Number(match[2])}/${Number(match[3])}` : date;
}

export interface ModelUsageTrendProps {
  items: ModelUsageBreakdownItem[];
  window: ModelUsageTrendWindow;
  metric?: ModelUsageInsightMetric;
  isLoading?: boolean;
  isPhoneViewport?: boolean;
  onSwitchMetric?: (metric: ModelUsageInsightMetric) => void;
}

export function ModelUsageTrend(props: ModelUsageTrendProps) {
  const metric: ModelUsageInsightMetric = props.metric ?? 'cost';
  const chartId = useId();
  const [selectedDate, setSelectedDate] = useState<string | null>(null);
  useEffect(() => {
    setSelectedDate(null);
  }, [props.window.startDate, props.window.endDate, metric]);

  const points = buildModelUsageTrendPoints(props.items, props.window);
  if (props.isLoading) {
    return <div className="model-usage-trend-empty" role="status">正在加载每日趋势。</div>;
  }

  const totalRequests = points.reduce((sum, point) => sum + point.requestCount, 0);
  const highestCostPoint = points.reduce<(typeof points)[number] | undefined>(
    (current, point) => !current || point.amount > current.amount ? point : current,
    undefined,
  );
  const highestCountPoint = points.reduce<(typeof points)[number] | undefined>(
    (current, point) => !current || point.requestCount > current.requestCount ? point : current,
    undefined,
  );

  const isCostMode = metric === 'cost';
  const highest = isCostMode ? highestCostPoint : highestCountPoint;
  const hasValue = isCostMode
    ? Boolean(highestCostPoint && highestCostPoint.amount > 0n)
    : Boolean(highestCountPoint && highestCountPoint.requestCount > 0);
  const recordedDayCount = points.filter((point) => point.hasRecord).length;
  const activeDayCount = isCostMode
    ? points.filter((point) => point.amount > 0n).length
    : points.filter((point) => point.requestCount > 0).length;

  const highestLabel = isCostMode
    ? formatModelUsageCny(modelUsageScaledIntegerToDecimal(highestCostPoint?.amount ?? 0n))
    : `${(highestCountPoint?.requestCount ?? 0).toLocaleString('zh-CN')} 次`;

  const summary = isCostMode
    ? (hasValue && highest
      ? `最近 30 天中有 ${activeDayCount} 天产生了费用。最高单日费用出现在 ${monthDayLabel(highest.date)}，为 ${highestLabel}。`
      : recordedDayCount
        ? `最近 30 天共记录 ${totalRequests.toLocaleString('zh-CN')} 次模型调用，已计入费用为 ¥0.00。`
        : '有已计入费用的记录后，将在这里显示每日变化。')
    : (hasValue && highest
      ? `最近 30 天中有 ${activeDayCount} 天发生模型调用。峰值出现在 ${monthDayLabel(highest.date)}，共 ${highestLabel}。`
      : '最近 30 天还没有模型调用记录。');

  const chartTitle = isCostMode ? '最近 30 天每日模型费用趋势' : '最近 30 天每日模型调用趋势';

  if (!hasValue) {
    const emptyTitle = isCostMode
      ? (recordedDayCount ? '这 30 天已计入费用为 ¥0.00' : '这 30 天还没有已计入费用的记录')
      : '这 30 天还没有模型调用记录';
    return (
      <div className="model-usage-trend">
        <div className="model-usage-chart-zero-box" role="status">
          <strong>{emptyTitle}</strong>
          <p>{summary}</p>
          {isCostMode && totalRequests > 0 && props.onSwitchMetric ? (
            <button
              type="button"
              className="model-usage-switch-inline"
              onClick={() => props.onSwitchMetric?.('count')}
            >
              切换查看调用次数趋势
            </button>
          ) : null}
        </div>
      </div>
    );
  }

  const maxCost = highestCostPoint && highestCostPoint.amount > 0n ? highestCostPoint.amount : 1n;
  const maxCount = Math.max(1, highestCountPoint?.requestCount ?? 1);
  const chartWidth = props.isPhoneViewport ? 360 : 620;
  const chartHeight = props.isPhoneViewport ? 174 : 204;
  const padding = { top: 22, right: 16, bottom: 30, left: props.isPhoneViewport ? 48 : 66 };
  const plotHeight = chartHeight - padding.top - padding.bottom;

  const midCost = formatModelUsageCny(modelUsageScaledIntegerToDecimal(maxCost / 2n));
  const midCount = Math.round(maxCount / 2);
  const yAxisTicks: Array<{ fraction: number; label: string | null }> = isCostMode
    ? [
        { fraction: 0, label: highestLabel },
        { fraction: 0.5, label: midCost !== highestLabel && midCost !== '¥0.00' ? midCost : null },
        { fraction: 1, label: '¥0' },
      ]
    : [
        { fraction: 0, label: `${maxCount}` },
        { fraction: 0.5, label: midCount > 0 && midCount < maxCount ? `${midCount}` : null },
        { fraction: 1, label: '0' },
      ];

  const step = (chartWidth - padding.left - padding.right) / Math.max(1, points.length - 1);
  const plotted = points.map((point, index) => {
    const ratio = isCostMode
      ? Number(point.amount * 10000n / maxCost) / 10000
      : point.requestCount / maxCount;
    return {
      ...point,
      x: padding.left + step * index,
      y: padding.top + plotHeight - ratio * plotHeight,
    };
  });

  const activePoint = plotted.find((point) => point.date === selectedDate)
    ?? plotted.find((point) => point.date === highest?.date)
    ?? plotted[plotted.length - 1]
    ?? null;
  const activeIndex = activePoint ? plotted.findIndex((point) => point.date === activePoint.date) : -1;
  const line = plotted.map((point) => `${point.x.toFixed(1)},${point.y.toFixed(1)}`).join(' ');
  const area = plotted.length
    ? `M ${plotted[0]!.x.toFixed(1)} ${(padding.top + plotHeight).toFixed(1)} L ${line.replace(/,/g, ' ')} L ${plotted.at(-1)!.x.toFixed(1)} ${(padding.top + plotHeight).toFixed(1)} Z`
    : '';
  const gradId = `${chartId}-grad`;

  const activePrimary = activePoint
    ? (isCostMode
      ? formatModelUsageCny(modelUsageScaledIntegerToDecimal(activePoint.amount))
      : `${activePoint.requestCount.toLocaleString('zh-CN')} 次`)
    : '';
  const activeSecondary = activePoint
    ? (isCostMode
      ? `${activePoint.requestCount.toLocaleString('zh-CN')} 次调用`
      : `费用 ${formatModelUsageCny(modelUsageScaledIntegerToDecimal(activePoint.amount))}`)
    : '';

  return (
    <div className="model-usage-trend">
      {activePoint ? (
        <div className="model-usage-trend-readout">
          <div className="model-usage-trend-readout-copy" role="status" aria-live="polite">
            <span>单日查看 · {monthDayLabel(activePoint.date)}</span>
            <strong className="model-usage-number">{activePrimary}</strong>
            <small className="model-usage-trend-readout-sub model-usage-number">{activeSecondary}</small>
          </div>
          <div className="model-usage-trend-readout-nav" role="group" aria-label="切换查看日期">
            <button
              type="button"
              className="ghost-button model-usage-trend-step"
              aria-label="查看前一天"
              disabled={activeIndex <= 0}
              onClick={() => {
                const previous = plotted[activeIndex - 1];
                if (previous) setSelectedDate(previous.date);
              }}
            >
              ‹
            </button>
            <button
              type="button"
              className="ghost-button model-usage-trend-step"
              aria-label="查看后一天"
              disabled={activeIndex < 0 || activeIndex >= plotted.length - 1}
              onClick={() => {
                const next = plotted[activeIndex + 1];
                if (next) setSelectedDate(next.date);
              }}
            >
              ›
            </button>
          </div>
        </div>
      ) : null}

      <div className="model-usage-trend-chart-wrapper">
        <svg
          className="model-usage-trend-chart"
          role="img"
          aria-labelledby={`${chartId}-title`}
          aria-describedby={`${chartId}-desc`}
          viewBox={`0 0 ${chartWidth} ${chartHeight}`}
        >
          <title id={`${chartId}-title`}>{chartTitle}</title>
          <desc id={`${chartId}-desc`}>{summary}</desc>
          <defs>
            <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" className="model-usage-trend-grad-top" />
              <stop offset="100%" className="model-usage-trend-grad-bottom" />
            </linearGradient>
          </defs>
          {yAxisTicks.map(({ fraction, label }) => {
            const y = padding.top + plotHeight * fraction;
            return (
              <g key={fraction}>
                <line
                  className={`model-usage-trend-gridline${fraction === 1 ? ' is-baseline' : ''}`}
                  x1={padding.left}
                  x2={chartWidth - padding.right}
                  y1={y}
                  y2={y}
                />
                {label ? (
                  <text className="model-usage-trend-axis-label" x={padding.left - 8} y={y + 4} textAnchor="end">
                    {label}
                  </text>
                ) : null}
              </g>
            );
          })}
          <path className="model-usage-trend-area" style={{ fill: `url(#${gradId})` }} d={area} />
          <polyline className="model-usage-trend-line" points={line} />
          {activePoint ? (
            <line
              className="model-usage-trend-guide"
              x1={activePoint.x}
              x2={activePoint.x}
              y1={padding.top}
              y2={padding.top + plotHeight}
            />
          ) : null}
          {plotted.map((point, index) => {
            const pointLabel = isCostMode
              ? formatModelUsageCny(modelUsageScaledIntegerToDecimal(point.amount))
              : `${point.requestCount.toLocaleString('zh-CN')} 次`;
            const isActive = activePoint?.date === point.date;
            const hasPointVal = isCostMode ? point.amount > 0n : point.requestCount > 0;
            const showDate = index === 0
              || index === plotted.length - 1
              || (props.isPhoneViewport
                ? (index % 9 === 0 && index < plotted.length - 4)
                : (index % 6 === 0 && index < plotted.length - 3));
            return (
              <g key={point.date}>
                <title>{monthDayLabel(point.date)}：{pointLabel}</title>
                <g
                  className={`model-usage-trend-point-group ${isActive ? 'is-active' : ''}`}
                  data-trend-date={point.date}
                  onClick={() => setSelectedDate(point.date)}
                >
                  <circle className="model-usage-trend-hit" cx={point.x} cy={point.y} r="10" />
                  {isActive ? (
                    <>
                      <circle className="model-usage-trend-point-halo" cx={point.x} cy={point.y} r="7" />
                      <circle className="model-usage-trend-point" cx={point.x} cy={point.y} r="4" />
                    </>
                  ) : hasPointVal ? (
                    <circle className="model-usage-trend-point-subtle" cx={point.x} cy={point.y} r="2.2" />
                  ) : null}
                </g>
                {showDate ? (
                  <text className="model-usage-trend-label" x={point.x} y={chartHeight - 8} textAnchor="middle">
                    {shortDayLabel(point.date)}
                  </text>
                ) : null}
              </g>
            );
          })}
        </svg>
      </div>
      <p className="model-usage-trend-summary">{summary}</p>
    </div>
  );
}
