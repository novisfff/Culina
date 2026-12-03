import type {
  ModelUsageFamilyRequestLog,
  ModelUsageMeter,
  ModelUsagePersonalRequestLog,
  ModelUsageRequestLogPage,
} from '../../api/types/modelUsage';
import { StateBlock, StatusBadge } from '../../components/ui-kit';
import { MODEL_USAGE_CAPABILITY_OPTIONS, MODEL_USAGE_METER_OPTIONS } from './modelUsageOptions';
import { formatModelUsageCny, formatModelUsageQuantity } from './modelUsageModel';

const compactMeterLabels: Partial<Record<ModelUsageMeter, string>> = {
  input_tokens: '↑ 输入', output_tokens: '↓ 输出', cached_input_tokens: '缓存',
  uncached_input_tokens: '未缓存', embedding_tokens: 'Token',
};

const INTERNAL_IDENTIFIER_PATTERN = /^(mus_|family-model-profile|usr_|fam_|req_)/i;

function readableDiagnosticText(value?: string | null): string | null {
  const trimmed = value?.trim();
  if (!trimmed || INTERNAL_IDENTIFIER_PATTERN.test(trimmed)) return null;
  return trimmed;
}

function dateTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '时间待确认';
  return new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false, timeZone: 'Asia/Shanghai',
  }).format(date);
}

function RequestLogEntry(props: {
  item: ModelUsagePersonalRequestLog;
  familyItem?: ModelUsageFamilyRequestLog;
  providerNames?: Record<string, string>;
}) {
  const { item, familyItem } = props;
  const pricingKnown = item.pricing_status === 'priced';
  const subjectLabel = familyItem ? readableDiagnosticText(familyItem.subject_label) : null;
  const resolvedProviderName = familyItem?.provider
    ? (props.providerNames?.[familyItem.provider]?.trim() || readableDiagnosticText(familyItem.provider))
    : null;
  const modelLabel = familyItem && resolvedProviderName
    ? readableDiagnosticText(familyItem.billing_model || familyItem.requested_model)
    : null;
  const modelMeta = [resolvedProviderName, modelLabel].filter(Boolean).join(' · ');

  return (
    <article className={`model-usage-request-record ${familyItem ? 'is-family' : 'is-personal'}`} role="listitem">
      <time className="model-usage-request-record-time" dateTime={item.occurred_at}>{dateTime(item.occurred_at)}</time>
      <div className="model-usage-request-record-identity">
        <div className="model-usage-request-record-identity-head">
          <strong>{MODEL_USAGE_CAPABILITY_OPTIONS[item.capability].label}</strong>
          {subjectLabel ? <span className="model-usage-request-record-subject">{subjectLabel}</span> : null}
        </div>
        {modelMeta ? <small className="model-usage-request-record-model">{modelMeta}</small> : null}
      </div>
      {item.meters.length ? (
        <dl className="model-usage-request-record-meters">
          {item.meters.map((meter, index) => (
            <div key={`${meter.meter}:${index}`} data-meter={meter.meter} title={MODEL_USAGE_METER_OPTIONS[meter.meter].label}>
              <dt>{compactMeterLabels[meter.meter] ?? MODEL_USAGE_METER_OPTIONS[meter.meter].label}</dt>
              <dd>{formatModelUsageQuantity(meter.quantity)}{meter.meter === 'generated_images' ? ' 张' : meter.meter === 'audio_input_seconds' || meter.meter === 'audio_output_seconds' ? ' 秒' : ''}</dd>
            </div>
          ))}
        </dl>
      ) : <span className="model-usage-request-record-empty">用量待确认</span>}
      {familyItem ? <div className="model-usage-request-record-fee">
        {pricingKnown && familyItem.cost_cny != null
          ? <strong className="model-usage-request-record-cost">{formatModelUsageCny(familyItem.cost_cny)}</strong>
          : <span>{pricingKnown ? '费用待确认' : '未定价'}</span>}
      </div> : null}
      <div className="model-usage-request-record-statuses">
        {item.measurement_status === 'exact' && pricingKnown
          ? <StatusBadge tone="success" className="model-usage-request-record-normal">已记录</StatusBadge> : null}
        {item.measurement_status === 'estimated' ? <StatusBadge tone="neutral">估算用量</StatusBadge> : null}
        {!familyItem && !pricingKnown ? <StatusBadge tone="warning">未定价</StatusBadge> : null}
      </div>
    </article>
  );
}

export function ModelUsageRequestLogs(props: {
  page: ModelUsageRequestLogPage | null;
  providerNames?: Record<string, string>;
  onResetFilters?: () => void;
}) {
  const page = props.page;
  const items = page?.items ?? [];
  return (
    <section className={`model-usage-request-results ${page?.scope === 'family' ? 'is-family' : 'is-personal'}`} aria-labelledby="model-usage-request-results-heading">
      <div className="model-usage-request-results-head">
        <div>
          <h2 id="model-usage-request-results-heading">请求记录</h2>
          <p>共 {page?.total ?? 0} 次请求</p>
        </div>
        <span>本页 {items.length} 条</span>
      </div>
      {!page || items.length === 0 ? (
        <div className="model-usage-request-empty">
          <StateBlock
            status="empty"
            title={props.onResetFilters ? '没有符合当前条件的请求记录' : '当前时间范围还没有请求记录'}
            description={props.onResetFilters
              ? '可以调整日期范围或筛选条件，或重置筛选查看全部记录。'
              : '使用菜谱生成、图片识别等功能后，请求明细会显示在这里。'}
            actionLabel={props.onResetFilters ? '重置筛选条件' : undefined}
            onAction={props.onResetFilters}
          />
        </div>
      ) : (
        <>
        <div className="model-usage-request-columns" aria-hidden="true">
          <span>请求时间</span><span>{page.scope === 'family' ? '功能与成员' : '功能'}</span><span>用量 / Tokens</span>{page.scope === 'family' ? <span>费用</span> : null}<span>状态</span>
        </div>
        <div className="model-usage-request-log-list" role="list">
          {page.scope === 'family'
            ? page.items.map((item) => (
              <RequestLogEntry
                key={item.id}
                item={item}
                familyItem={item}
                providerNames={props.providerNames}
              />
            ))
            : page.items.map((item) => <RequestLogEntry key={item.id} item={item} />)}
        </div>
        </>
      )}
    </section>
  );
}
