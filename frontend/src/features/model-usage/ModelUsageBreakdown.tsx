import type {
  ModelUsageBreakdownItem,
  ModelUsageFamilyBreakdownItem,
  ModelUsageFamilyGroupBy,
  ModelUsageFamilyOverview,
  ModelUsageGroupBy,
  ModelUsagePersonalBreakdownItem,
  ModelUsagePersonalGroupBy,
  ModelUsagePersonalOverview,
} from '../../api/types/modelUsage';
import { buildModelUsageMeterGroups } from './modelUsageChartModel';
import { ModelUsageBreakdownTable } from './ModelUsageBreakdownTable';
import type { ModelUsageWorkspaceViewProps } from './modelUsageWorkspaceViewModel';

type ModelUsageOverview = ModelUsagePersonalOverview | ModelUsageFamilyOverview;

const FAMILY_TAB_OPTIONS: ReadonlyArray<{ value: ModelUsageFamilyGroupBy; label: string }> = [
  { value: 'capability', label: '按功能' },
  { value: 'provider_model', label: '按模型' },
  { value: 'subject', label: '按成员' },
  { value: 'meter', label: '按计量单位' },
  { value: 'daily_capability_cost', label: '按日期' },
];

const PERSONAL_TAB_OPTIONS: ReadonlyArray<{ value: ModelUsagePersonalGroupBy; label: string }> = [
  { value: 'capability', label: '按功能' },
  { value: 'meter', label: '按计量单位' },
  { value: 'daily_capability_cost', label: '按日期' },
];

function MeterGroupsOverview(props: { overview: ModelUsageOverview }) {
  const groups = buildModelUsageMeterGroups(props.overview.meter_totals);
  if (!groups.length) return null;
  const tokenGroup = groups.find((group) => group.unit === 'tokens') ?? null;
  const otherGroups = groups.filter((group) => group.unit !== 'tokens');

  return (
    <div className={`model-usage-meter-cards${tokenGroup && otherGroups.length ? '' : ' is-single'}`}>
      {tokenGroup ? (
        <section className="model-usage-meter-box" aria-label={tokenGroup.label}>
          <div className="model-usage-meter-box-head">
            <h4>{tokenGroup.label}</h4>
            <span>缓存属于输入的一部分，不重复相加</span>
          </div>
          <dl className="model-usage-meter-rows">
            {tokenGroup.items.map((item) => (
              <div key={item.meter} className={`model-usage-meter-row${item.meter === 'total_tokens' ? ' is-total' : ''}`}>
                <dt>{item.label}</dt>
                <dd className="model-usage-number">
                  <strong>{item.quantityText}</strong>
                  {item.unitLabel ? <span className="model-usage-meter-unit">{item.unitLabel}</span> : null}
                </dd>
              </div>
            ))}
          </dl>
        </section>
      ) : null}

      {otherGroups.length ? (
        <section className="model-usage-meter-box" aria-label="其他计量单位汇总">
          <div className="model-usage-meter-box-head">
            <h4>其他计量与产出</h4>
            <span>按原始单位汇总</span>
          </div>
          <dl className="model-usage-meter-rows">
            {otherGroups.flatMap((group) =>
              group.items.map((item) => (
                <div key={item.meter} className="model-usage-meter-row">
                  <dt>{item.label}</dt>
                  <dd className="model-usage-number">
                    <strong>{item.quantityText}</strong>
                    {item.unitLabel ? <span className="model-usage-meter-unit">{item.unitLabel}</span> : null}
                  </dd>
                </div>
              )),
            )}
          </dl>
        </section>
      ) : null}
    </div>
  );
}

export function ModelUsageBreakdown(props: Pick<ModelUsageWorkspaceViewProps, 'groupBy' | 'scope' | 'isOwner' | 'actions' | 'isBreakdownLoading'> & {
  overview: ModelUsageOverview;
  items: ModelUsageBreakdownItem[] | null;
}) {
  const tabOptions = props.scope === 'family' ? FAMILY_TAB_OPTIONS : PERSONAL_TAB_OPTIONS;
  const meterGroups = buildModelUsageMeterGroups(props.overview.meter_totals);

  return (
    <section className="model-usage-breakdown model-usage-breakdown-ledger" aria-labelledby="model-usage-breakdown-heading">
      <div className="model-usage-section-head model-usage-breakdown-head">
        <div>
          <h2 id="model-usage-breakdown-heading">使用明细</h2>
          <p>按不同维度核对本周期调用、原始用量与定价状态。</p>
        </div>
        <div className="model-usage-breakdown-tabs" role="tablist" aria-label="查看方式">
          {tabOptions.map((option) => (
            <button
              key={option.value}
              type="button"
              role="tab"
              aria-selected={props.groupBy === option.value}
              onClick={() => props.actions.setGroupBy(option.value as ModelUsageGroupBy)}
            >
              {option.label}
            </button>
          ))}
        </div>
      </div>

      {props.groupBy === 'meter' && meterGroups.length > 0 ? (
        <MeterGroupsOverview overview={props.overview} />
      ) : props.isBreakdownLoading && !props.items ? (
        <div className="model-usage-breakdown-loading" role="status">正在加载使用明细。</div>
      ) : props.items?.length ? (
        props.scope === 'family' ? (
          <ModelUsageBreakdownTable
            scope="family"
            items={props.items as ModelUsageFamilyBreakdownItem[]}
            groupBy={props.groupBy as ModelUsageFamilyGroupBy}
            meterTotals={props.overview.meter_totals}
          />
        ) : (
          <ModelUsageBreakdownTable
            scope="me"
            items={props.items as ModelUsagePersonalBreakdownItem[]}
            groupBy={props.groupBy as ModelUsagePersonalGroupBy}
            meterTotals={props.overview.meter_totals}
          />
        )
      ) : (
        <p className="model-usage-breakdown-empty">这个统计周期还没有可展示的使用明细。</p>
      )}
    </section>
  );
}
