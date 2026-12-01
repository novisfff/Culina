import type {
  ModelUsageFamilyOverview,
  ModelUsageMode,
  ModelUsagePersonalOverview,
} from '../../api/types/modelUsage';
import { DashboardIcon } from '../../app/shellIcons';
import { StateBlock, StatusBadge } from '../../components/ui-kit';
import { formatModelUsageCny } from './modelUsageModel';

type ModelUsageOverview = ModelUsagePersonalOverview | ModelUsageFamilyOverview;

function periodMonth(period: string): string {
  const match = /^(\d{4})-(\d{2})$/.exec(period);
  return match ? `${Number(match[2])} 月` : period;
}

export function ModelUsageSummary(props: { overview: ModelUsageOverview }) {
  const month = periodMonth(props.overview.period);
  const recordedCost = formatModelUsageCny(props.overview.known_priced_cost_cny);
  const isUsageOff = props.overview.usage_mode === 'off';

  return (
    <section
      className={`model-usage-summary ${props.overview.scope === 'family' ? 'model-usage-summary-family' : 'model-usage-summary-personal'}`}
      aria-labelledby="model-usage-summary-heading"
    >
      <div className="model-usage-summary-primary">
        <p id="model-usage-summary-heading">{month}已计入费用</p>
        <strong className="model-usage-number">{recordedCost}</strong>
        <small>
          {props.overview.pricing_complete
            ? '已记录的模型费用'
            : `另有 ${props.overview.unpriced_event_count} 次请求尚未定价`}
        </small>
      </div>
      <div className="model-usage-summary-stats">
        <div className="model-usage-summary-stats-head">
          <span>{props.overview.scope === 'family' ? '家庭使用概览' : '个人使用概览'}</span>
          <StatusBadge tone={isUsageOff ? 'neutral' : 'info'}>
            {isUsageOff ? '记录已关闭' : '简单记账'}
          </StatusBadge>
        </div>
        <div className="model-usage-summary-request-count">
          <span>本周期请求次数</span>
          <strong className="model-usage-number">{props.overview.request_count} 次</strong>
        </div>
        <p className="model-usage-summary-caption">
          {isUsageOff
            ? '当前已关闭新增模型用量记录，仅展示历史统计。'
            : '按请求实际结果自动记录，不拦截模型调用。'}
        </p>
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
            ? '服务器已将模型用量记录设为关闭，如需统计请在部署配置中将 MODEL_USAGE_MODE 设为 simple。'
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
      description="当前服务已关闭模型用量记录，如需查看统计请在部署配置中将 MODEL_USAGE_MODE 设为 simple。"
      actionLabel="返回家庭"
      onAction={props.onBack}
    />
  );
}
