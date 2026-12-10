import type {
  ModelUsageBreakdownItem,
  ModelUsageFamilyOverview,
  ModelUsageMode,
  ModelUsagePersonalOverview,
} from '../../api/types/modelUsage';
import { DashboardIcon } from '../../app/shellIcons';
import { StateBlock, StatusBadge } from '../../components/ui-kit';
import {
  buildModelUsageKpiSummary,
  formatCompactModelUsageCount,
} from './modelUsageChartModel';
import { formatModelUsageCny } from './modelUsageModel';

type ModelUsageOverview = ModelUsagePersonalOverview | ModelUsageFamilyOverview;

function periodMonth(period: string): string {
  const match = /^(\d{4})-(\d{2})$/.exec(period);
  return match ? `${Number(match[2])} 月` : period;
}

export function ModelUsageSummary(props: {
  overview: ModelUsageOverview;
  dailyTrendItems?: ModelUsageBreakdownItem[];
  capabilityItems?: ModelUsageBreakdownItem[];
  isPhoneViewport?: boolean;
  onOpenPriceSettings?: () => void;
}) {
  const month = periodMonth(props.overview.period);
  const recordedCost = formatModelUsageCny(props.overview.known_priced_cost_cny);
  const isUsageOff = props.overview.usage_mode === 'off';
  const isPhone = Boolean(props.isPhoneViewport);
  const kpi = buildModelUsageKpiSummary({
    overview: props.overview,
    dailyTrendItems: props.dailyTrendItems ?? [],
    capabilityItems: props.capabilityItems ?? [],
  });
  const showUnpricedBanner = !props.overview.pricing_complete
    && props.overview.scope === 'family'
    && props.overview.unpriced_event_count > 0;

  const costBadgeLabel = isUsageOff
    ? '记录已关闭'
    : !props.overview.pricing_complete
      ? (isPhone ? `${props.overview.unpriced_event_count} 未定价` : `${props.overview.unpriced_event_count} 次未定价`)
      : kpi.hasRecordedCost
        ? '已定价'
        : '无计费';
  const costBadgeTone = isUsageOff
    ? 'neutral'
    : !props.overview.pricing_complete
      ? 'warning'
      : kpi.hasRecordedCost
        ? 'success'
        : 'neutral';

  const costSubline = !props.overview.pricing_complete
    ? `另有 ${props.overview.unpriced_event_count} 次请求尚未定价`
    : kpi.hasRecordedCost
      ? (kpi.avgDailyCostDecimal ? `日均 ${formatModelUsageCny(kpi.avgDailyCostDecimal)}` : '已记录的模型费用')
      : (props.overview.request_count > 0 ? '免费或零单价模型' : '当前周期暂无费用');

  const requestSubline = kpi.activeDaysInPeriod > 0 && kpi.avgDailyRequests !== null
    ? `活跃 ${kpi.activeDaysInPeriod} 天 · 日均 ${kpi.avgDailyRequests.toLocaleString('zh-CN')} 次`
    : (props.overview.request_count > 0 ? '本周期累计模型调用' : '当前周期暂无调用');

  const tokenSubline = kpi.totalTokens > 0
    ? (kpi.inputTokens > 0 || kpi.outputTokens > 0
      ? (isPhone
        ? `入 ${formatCompactModelUsageCount(kpi.inputTokens)} · 出 ${formatCompactModelUsageCount(kpi.outputTokens)}`
        : `输入 ${formatCompactModelUsageCount(kpi.inputTokens)} · 输出 ${formatCompactModelUsageCount(kpi.outputTokens)}`)
      : '本周期文本模型累计 Token')
    : '本周期暂无文本 Token';

  const secondarySubline = isPhone && kpi.secondary.mobileSubline
    ? kpi.secondary.mobileSubline
    : kpi.secondary.subline;

  return (
    <section
      className={`model-usage-summary-wrap ${props.overview.scope === 'family' ? 'model-usage-summary-family' : 'model-usage-summary-personal'}`}
      aria-label={`${month}用量概览`}
    >
      {showUnpricedBanner ? (
        <div className="model-usage-notice-strip" role="status">
          <div className="model-usage-notice-strip-copy">
            <span className="model-usage-notice-dot" aria-hidden="true" />
            <span>
              本周期有 <strong>{props.overview.unpriced_event_count} 次</strong> 请求尚未配置单价，已计入费用暂不包含这些记录。
            </span>
          </div>
          {props.onOpenPriceSettings ? (
            <button
              type="button"
              className="tertiary-button model-usage-summary-price-link"
              onClick={props.onOpenPriceSettings}
            >
              前往配置价格
            </button>
          ) : null}
        </div>
      ) : null}

      <div className="model-usage-kpi-grid">
        <article className={`model-usage-kpi-card${kpi.hasRecordedCost ? ' is-highlight' : ''}`}>
          <div className="model-usage-kpi-top">
            <span className="model-usage-kpi-label">{month}费用</span>
            <StatusBadge tone={costBadgeTone} size="compact">{costBadgeLabel}</StatusBadge>
          </div>
          <strong className="model-usage-kpi-value model-usage-number">{recordedCost}</strong>
          <small className="model-usage-kpi-sub model-usage-number">{costSubline}</small>
        </article>

        <article className={`model-usage-kpi-card${!kpi.hasRecordedCost && props.overview.request_count > 0 ? ' is-highlight' : ''}`}>
          <div className="model-usage-kpi-top">
            <span className="model-usage-kpi-label">调用总次数</span>
            {!kpi.hasRecordedCost && props.overview.request_count > 0 ? (
              <span className="model-usage-kpi-pill is-accent">主用量</span>
            ) : null}
          </div>
          <strong className="model-usage-kpi-value model-usage-number">
            {props.overview.request_count.toLocaleString('zh-CN')}
            <span className="model-usage-kpi-unit">次</span>
          </strong>
          <small className="model-usage-kpi-sub model-usage-number">{requestSubline}</small>
        </article>

        <article className="model-usage-kpi-card">
          <div className="model-usage-kpi-top">
            <span className="model-usage-kpi-label">{isPhone ? '文本 Token' : '文本总 Token'}</span>
            {kpi.cacheHitPercent !== null ? (
              <span className="model-usage-kpi-pill is-success">缓存 {kpi.cacheHitPercent}%</span>
            ) : null}
          </div>
          <strong className="model-usage-kpi-value model-usage-number">
            {kpi.totalTokens > 0 ? formatCompactModelUsageCount(kpi.totalTokens) : '0'}
          </strong>
          <small className="model-usage-kpi-sub model-usage-number">{tokenSubline}</small>
        </article>

        <article className="model-usage-kpi-card">
          <div className="model-usage-kpi-top">
            <span className="model-usage-kpi-label">{kpi.secondary.label}</span>
          </div>
          <strong className={`model-usage-kpi-value model-usage-number${kpi.secondary.unit ? '' : ' is-text-value'}`}>
            {kpi.secondary.value}
            {kpi.secondary.unit ? <span className="model-usage-kpi-unit">{kpi.secondary.unit}</span> : null}
          </strong>
          <small className="model-usage-kpi-sub model-usage-number">{secondarySubline}</small>
        </article>
      </div>
    </section>
  );
}

export function ModelUsageEmptyState(props: { usageMode?: ModelUsageMode }) {
  const isOff = props.usageMode === 'off';
  return (
    <section className="model-usage-empty" role="status" aria-labelledby="model-usage-empty-heading">
      <span className="model-usage-empty-icon"><DashboardIcon name="bar-chart" /></span>
      <div>
        <h2 id="model-usage-empty-heading">
          {isOff ? '当前未开启模型用量记录' : '当前统计周期还没有模型使用记录'}
        </h2>
        <p>
          {isOff
            ? '当前服务已关闭模型用量记录，如需查看费用与使用统计，请联系管理员在服务端开启用量统计。'
            : '使用菜谱生成、图片识别等功能后，费用和用量会自动记录在这里。'}
        </p>
      </div>
    </section>
  );
}

export function ModelUsageDisabledState(props: { onBack: () => void }) {
  return (
    <StateBlock
      status="empty"
      title="已关闭模型用量记录"
      description="当前服务已关闭模型用量记录，如需查看费用与使用统计，请联系管理员在服务端开启用量统计。"
      actionLabel="返回家庭"
      onAction={props.onBack}
    />
  );
}
