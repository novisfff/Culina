import type { CSSProperties, ReactNode } from 'react';
import type {
  ModelUsageCapability,
  ModelUsageFamilyBreakdownItem,
  ModelUsageFamilyGroupBy,
  ModelUsageMeterTotal,
  ModelUsagePersonalBreakdownItem,
  ModelUsagePersonalGroupBy,
} from '../../api/types/modelUsage';
import { StatusBadge } from '../../components/ui-kit';
import {
  formatCompactModelUsageCount,
  MODEL_USAGE_METER_UNIT_LABELS,
} from './modelUsageChartModel';
import {
  capabilityMeterFallback,
  costDisplay,
  formatModelUsageQuantity,
} from './modelUsageModel';
import { MODEL_USAGE_CAPABILITY_OPTIONS, MODEL_USAGE_METER_OPTIONS } from './modelUsageOptions';

type PersonalProps = {
  scope: 'me';
  groupBy: ModelUsagePersonalGroupBy;
  items: ModelUsagePersonalBreakdownItem[];
  meterTotals?: ModelUsageMeterTotal[];
};

type FamilyProps = {
  scope: 'family';
  groupBy: ModelUsageFamilyGroupBy;
  items: ModelUsageFamilyBreakdownItem[];
  meterTotals?: ModelUsageMeterTotal[];
};

type ModelUsageBreakdownTableProps = PersonalProps | FamilyProps;

type Column<Item> = {
  key: string;
  label: string;
  render: (item: Item) => ReactNode;
  className?: string;
};

function personalDimensionLabel(item: ModelUsagePersonalBreakdownItem, groupBy: ModelUsagePersonalGroupBy): string {
  if (groupBy === 'capability' && item.capability) return MODEL_USAGE_CAPABILITY_OPTIONS[item.capability].label;
  if (groupBy === 'meter' && item.meter) return MODEL_USAGE_METER_OPTIONS[item.meter].label;
  return item.label;
}

function usageValue(item: ModelUsagePersonalBreakdownItem): string {
  if (!item.meter || !item.meter_total) return '—';
  return `${formatModelUsageQuantity(item.meter_total)} ${MODEL_USAGE_METER_OPTIONS[item.meter].label}`;
}

function capabilityUsageFallbackText(
  capability: ModelUsageCapability | null | undefined,
  meterTotals: ModelUsageMeterTotal[] | undefined,
): string {
  if (!capability || !meterTotals?.length) return '—';
  const fallback = capabilityMeterFallback(meterTotals, capability);
  if (!fallback) return '—';
  const unitLabel = MODEL_USAGE_METER_UNIT_LABELS[fallback.meter];
  if (unitLabel === '') {
    const numeric = Number(fallback.quantity);
    if (!Number.isFinite(numeric) || numeric <= 0) return '—';
    return `${formatCompactModelUsageCount(numeric)} Token`;
  }
  const formatted = formatModelUsageQuantity(fallback.quantity);
  return formatted === '0' ? '—' : `${formatted} ${unitLabel}`;
}

function pricingStatus(item: ModelUsagePersonalBreakdownItem): ReactNode {
  if (item.pricing_complete) {
    return <StatusBadge tone="success" size="compact" className="model-usage-table-status is-good">已定价</StatusBadge>;
  }
  if (item.unpriced_event_count > 0) {
    return <StatusBadge tone="warning" size="compact" className="model-usage-table-status is-warning">{item.unpriced_event_count} 次未定价</StatusBadge>;
  }
  return <StatusBadge tone="warning" size="compact" className="model-usage-table-status is-warning">待定价</StatusBadge>;
}

function requestCountColumn<Item extends ModelUsagePersonalBreakdownItem>(maxRequests: number): Column<Item> {
  return {
    key: 'requests',
    label: '请求次数',
    className: 'is-numeric',
    render: (item) => {
      const share = maxRequests > 0 ? Math.max(4, Math.round((item.request_count / maxRequests) * 100)) : 0;
      const toneClass = item.capability ? ` capability-tone-${item.capability}` : '';
      return (
        <span className="model-usage-table-bar-cell">
          {maxRequests > 0 ? (
            <span className="model-usage-mini-bar" aria-hidden="true">
              <span className={`model-usage-mini-bar-fill${toneClass}`} style={{ '--model-usage-share': `${share}%` } as CSSProperties} />
            </span>
          ) : null}
          <span className="model-usage-number">{item.request_count.toLocaleString('zh-CN')} 次</span>
        </span>
      );
    },
  };
}

function costColumn<Item extends ModelUsagePersonalBreakdownItem>(): Column<Item> {
  return {
    key: 'cost',
    label: '已计入费用',
    className: 'is-numeric',
    render: (item) => <span className="model-usage-breakdown-cost model-usage-number">{costDisplay(item)}</span>,
  };
}

function personalColumnsFor(
  groupBy: ModelUsagePersonalGroupBy,
  maxRequests: number,
  meterTotals?: ModelUsageMeterTotal[],
): Column<ModelUsagePersonalBreakdownItem>[] {
  switch (groupBy) {
    case 'meter':
      return [
        { key: 'meter', label: '用量类型', render: (item) => personalDimensionLabel(item, groupBy) },
        { key: 'usage', label: '总用量', className: 'is-numeric', render: usageValue },
        costColumn(),
        { key: 'pricing', label: '定价状态', className: 'is-numeric', render: pricingStatus },
      ];
    case 'daily_capability_cost':
      return [
        {
          key: 'day',
          label: '日期与功能',
          render: (item) => (
            <span className="model-usage-dim-cell">
              {item.capability ? <span className={`model-usage-capability-dot capability-tone-${item.capability}`} aria-hidden="true" /> : null}
              <span className="model-usage-dim-copy">
                <strong className="model-usage-provider-name">{item.local_day || item.label}</strong>
                {item.capability ? <small>{MODEL_USAGE_CAPABILITY_OPTIONS[item.capability].label}</small> : null}
              </span>
            </span>
          ),
        },
        requestCountColumn(maxRequests),
        costColumn(),
        { key: 'pricing', label: '定价状态', className: 'is-numeric', render: pricingStatus },
      ];
    case 'capability':
    default:
      return [
        {
          key: 'capability',
          label: '功能',
          render: (item) => (
            <span className="model-usage-dim-cell">
              {item.capability ? <span className={`model-usage-capability-dot capability-tone-${item.capability}`} aria-hidden="true" /> : null}
              <span className="model-usage-dim-copy">
                <strong className="model-usage-provider-name">{personalDimensionLabel(item, groupBy)}</strong>
                {item.capability ? <small>{MODEL_USAGE_CAPABILITY_OPTIONS[item.capability].description}</small> : null}
              </span>
            </span>
          ),
        },
        requestCountColumn(maxRequests),
        ...(meterTotals?.length
          ? [{
              key: 'raw-usage',
              label: '原始用量',
              className: 'is-numeric',
              render: (item: ModelUsagePersonalBreakdownItem) => (
                <span className="model-usage-table-muted model-usage-number">
                  {capabilityUsageFallbackText(item.capability, meterTotals)}
                </span>
              ),
            }]
          : []),
        costColumn(),
        { key: 'pricing', label: '定价状态', className: 'is-numeric', render: pricingStatus },
      ];
  }
}

function familyColumnsFor(
  groupBy: ModelUsageFamilyGroupBy,
  maxRequests: number,
  meterTotals?: ModelUsageMeterTotal[],
): Column<ModelUsageFamilyBreakdownItem>[] {
  if (groupBy === 'provider_model') {
    return [
      { key: 'provider', label: '模型服务', render: (item) => <strong className="model-usage-provider-name">{item.provider || '—'}</strong> },
      { key: 'model', label: '模型', render: (item) => <span className="model-usage-provider-name">{item.billing_model || item.label || '—'}</span> },
      requestCountColumn(maxRequests),
      costColumn(),
      { key: 'pricing', label: '定价状态', className: 'is-numeric', render: pricingStatus },
    ];
  }
  if (groupBy === 'subject') {
    return [
      {
        key: 'subject',
        label: '成员',
        render: (item) => (
          <span className="model-usage-dim-cell">
            <span className="model-usage-member-avatar" aria-hidden="true">{(item.label || '成').slice(0, 1)}</span>
            <strong className="model-usage-provider-name">{item.label}</strong>
          </span>
        ),
      },
      requestCountColumn(maxRequests),
      costColumn(),
      { key: 'pricing', label: '定价状态', className: 'is-numeric', render: pricingStatus },
    ];
  }
  return personalColumnsFor(groupBy, maxRequests, meterTotals);
}

function BreakdownRows<Item extends ModelUsagePersonalBreakdownItem>(props: {
  items: Item[];
  columns: Column<Item>[];
}) {
  return (
    <tbody>
      {props.items.map((item) => (
        <tr key={`${item.label}-${item.local_day ?? ''}`}>
          {props.columns.map((column, index) => {
            const value = column.render(item);
            const isDimension = index === 0;
            return isDimension ? (
              <th key={column.key} scope="row" data-label={column.label} className={column.className}>
                {value}
              </th>
            ) : (
              <td key={column.key} data-label={column.label} className={column.className}>{value}</td>
            );
          })}
        </tr>
      ))}
    </tbody>
  );
}

function Table<Item extends ModelUsagePersonalBreakdownItem>(props: {
  className: string;
  columns: Column<Item>[];
  items: Item[];
}) {
  return (
    <table className={props.className} aria-label="使用明细">
      <thead>
        <tr>
          {props.columns.map((column) => <th key={column.key} scope="col" className={column.className}>{column.label}</th>)}
        </tr>
      </thead>
      <BreakdownRows items={props.items} columns={props.columns} />
    </table>
  );
}

export function ModelUsageBreakdownTable(props: ModelUsageBreakdownTableProps) {
  const maxRequests = props.items.reduce((max, item) => Math.max(max, item.request_count), 0);

  if (props.scope === 'me') {
    return (
      <Table
        className={`model-usage-breakdown-table model-usage-breakdown-table--${props.groupBy}`}
        columns={personalColumnsFor(props.groupBy, maxRequests, props.meterTotals)}
        items={props.items}
      />
    );
  }

  return (
    <Table
      className={`model-usage-breakdown-table model-usage-breakdown-table--${props.groupBy}`}
      columns={familyColumnsFor(props.groupBy, maxRequests, props.meterTotals)}
      items={props.items}
    />
  );
}
