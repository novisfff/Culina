import { useId, useState, type MouseEvent, type ReactNode } from 'react';
import type {
  ModelUsageFamilyRequestLog,
  ModelUsageMeter,
  ModelUsagePersonalRequestLog,
  ModelUsageRequestLogPage,
} from '../../api/types/modelUsage';
import { StateBlock, StatusBadge } from '../../components/ui-kit';
import { MODEL_USAGE_CAPABILITY_OPTIONS, MODEL_USAGE_METER_OPTIONS } from './modelUsageOptions';
import { MODEL_USAGE_METER_UNIT_LABELS } from './modelUsageChartModel';
import { formatModelUsageCny, formatModelUsageQuantity } from './modelUsageModel';

const compactMeterLabels: Partial<Record<ModelUsageMeter, string>> = {
  input_tokens: '↑ 输入',
  output_tokens: '↓ 输出',
  cached_input_tokens: '缓存',
  uncached_input_tokens: '未缓存',
  embedding_tokens: 'Token',
  generated_images: '图片',
  rerank_requests: '重排',
};

const INTERNAL_IDENTIFIER_PATTERN = /^(mus_|family-model-profile|usr_|fam_|req_)/i;

function readableDiagnosticText(value?: string | null): string | null {
  const trimmed = value?.trim();
  if (!trimmed || INTERNAL_IDENTIFIER_PATTERN.test(trimmed)) return null;
  return trimmed;
}

function formatMeterValue(meter: ModelUsageMeter, quantity: string): string {
  const formatted = formatModelUsageQuantity(quantity);
  const unitLabel = MODEL_USAGE_METER_UNIT_LABELS[meter];
  return unitLabel ? `${formatted} ${unitLabel}` : formatted;
}

type FormattedTimestamp = {
  dateShort: string;
  clock: string;
  full: string;
};

function formatRequestTimestamp(value: string): FormattedTimestamp {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return { dateShort: '', clock: '时间待确认', full: '时间待确认' };
  }
  const parts = new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
    timeZone: 'Asia/Shanghai',
  }).formatToParts(date);
  const pick = (type: Intl.DateTimeFormatPartTypes) => parts.find((part) => part.type === type)?.value ?? '';
  const year = pick('year');
  const month = pick('month');
  const day = pick('day');
  const hour = pick('hour');
  const minute = pick('minute');
  const second = pick('second');
  const dateShort = `${month}-${day}`;
  const clock = `${hour}:${minute}:${second}`;
  return {
    dateShort,
    clock,
    full: `${year}-${month}-${day} ${clock}`,
  };
}

function RequestLogEntry(props: {
  item: ModelUsagePersonalRequestLog;
  familyItem?: ModelUsageFamilyRequestLog;
  providerNames?: Record<string, string>;
}) {
  const { item, familyItem } = props;
  const [isExpanded, setIsExpanded] = useState(false);
  const detailId = useId();
  const pricingKnown = item.pricing_status === 'priced';
  const subjectLabel = familyItem ? readableDiagnosticText(familyItem.subject_label) : null;
  const resolvedProviderName = familyItem?.provider
    ? (props.providerNames?.[familyItem.provider]?.trim() || readableDiagnosticText(familyItem.provider))
    : null;
  const requestedModelLabel = familyItem && resolvedProviderName
    ? readableDiagnosticText(familyItem.requested_model)
    : null;
  const billingModelLabel = familyItem && resolvedProviderName
    ? readableDiagnosticText(familyItem.billing_model)
    : null;
  const modelLabel = billingModelLabel || requestedModelLabel;
  const modelMeta = [resolvedProviderName, modelLabel].filter(Boolean).join(' · ');
  const timestamp = formatRequestTimestamp(item.occurred_at);
  const isZeroCost = familyItem?.cost_cny != null && Number(familyItem.cost_cny) === 0;

  function handleRowClick(event: MouseEvent<HTMLDivElement>) {
    if ((event.target as HTMLElement).closest('button, a, input, select')) return;
    if (typeof window !== 'undefined' && window.getSelection?.()?.toString()) return;
    setIsExpanded((current) => !current);
  }

  return (
    <article
      className={`model-usage-request-record ${familyItem ? 'is-family' : 'is-personal'} ${isExpanded ? 'is-expanded' : ''}`}
      role="listitem"
    >
      <div className="model-usage-request-record-row" onClick={handleRowClick}>
        <time className="model-usage-request-record-time" dateTime={item.occurred_at} title={timestamp.full}>
          {timestamp.dateShort ? <span className="model-usage-request-time-date">{timestamp.dateShort}</span> : null}
          <span className="model-usage-request-time-clock">{timestamp.clock}</span>
        </time>

        <div className="model-usage-request-record-identity">
          <div className="model-usage-request-record-identity-head">
            <span
              className={`model-usage-request-cap-dot capability-tone-${item.capability}`}
              aria-hidden="true"
            />
            <strong>{MODEL_USAGE_CAPABILITY_OPTIONS[item.capability].label}</strong>
            {subjectLabel ? <span className="model-usage-request-record-subject">{subjectLabel}</span> : null}
          </div>
          {modelMeta ? (
            <small className="model-usage-request-record-model" title={modelMeta}>{modelMeta}</small>
          ) : null}
        </div>

        {item.meters.length ? (
          <dl className="model-usage-request-record-meters">
            {item.meters.map((meter, index) => (
              <div
                key={`${meter.meter}:${index}`}
                data-meter={meter.meter}
                title={MODEL_USAGE_METER_OPTIONS[meter.meter].label}
              >
                <dt>{compactMeterLabels[meter.meter] ?? MODEL_USAGE_METER_OPTIONS[meter.meter].label}</dt>
                <dd>{formatMeterValue(meter.meter, meter.quantity)}</dd>
              </div>
            ))}
          </dl>
        ) : <span className="model-usage-request-record-empty">用量待确认</span>}

        {familyItem ? (
          <div className="model-usage-request-record-fee">
            {pricingKnown && familyItem.cost_cny != null ? (
              <strong className={`model-usage-request-record-cost ${isZeroCost ? 'is-zero' : ''}`}>
                {formatModelUsageCny(familyItem.cost_cny)}
              </strong>
            ) : pricingKnown ? (
              <span className="model-usage-request-fee-pending">费用待确认</span>
            ) : (
              <StatusBadge tone="warning" size="compact" className="model-usage-request-fee-unpriced">
                未定价
              </StatusBadge>
            )}
          </div>
        ) : null}

        <div className="model-usage-request-record-statuses">
          <span className="model-usage-request-status-badges">
            {item.measurement_status === 'exact' && pricingKnown ? (
              <span className="model-usage-request-record-normal">已记录</span>
            ) : null}
            {item.measurement_status === 'estimated' ? (
              <StatusBadge tone="neutral" size="compact">估算用量</StatusBadge>
            ) : null}
            {!familyItem && !pricingKnown ? (
              <StatusBadge tone="warning" size="compact">未定价</StatusBadge>
            ) : null}
          </span>
          <button
            type="button"
            className="model-usage-request-expand-button"
            aria-expanded={isExpanded}
            aria-controls={detailId}
            aria-label={isExpanded ? '收起请求详情' : '展开请求详情'}
            onClick={() => setIsExpanded((current) => !current)}
          >
            <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2.2" aria-hidden="true">
              <path d="M6 9l6 6 6-6" />
            </svg>
          </button>
        </div>
      </div>

      {isExpanded ? (
        <div id={detailId} className="model-usage-request-record-detail-wrap">
          <div className={`model-usage-request-record-detail capability-tone-${item.capability}`}>
            <dl className={`model-usage-request-detail-grid ${familyItem ? 'is-family' : 'is-personal'}`}>
              <div>
                <dt>完整时间</dt>
                <dd className="model-usage-number">{timestamp.full}</dd>
              </div>
              <div>
                <dt>统计方式</dt>
                <dd>{item.measurement_status === 'exact' ? '精确统计' : '估算用量'}</dd>
              </div>
              <div>
                <dt>计费状态</dt>
                <dd>{pricingKnown ? '已定价' : '未定价'}</dd>
              </div>
              {resolvedProviderName ? (
                <div>
                  <dt>模型服务</dt>
                  <dd>{resolvedProviderName}</dd>
                </div>
              ) : null}
              {requestedModelLabel ? (
                <div>
                  <dt>请求模型</dt>
                  <dd>{requestedModelLabel}</dd>
                </div>
              ) : null}
              {billingModelLabel && billingModelLabel !== requestedModelLabel ? (
                <div>
                  <dt>计费模型</dt>
                  <dd>{billingModelLabel}</dd>
                </div>
              ) : null}
              {subjectLabel ? (
                <div>
                  <dt>使用成员</dt>
                  <dd>{subjectLabel}</dd>
                </div>
              ) : null}
            </dl>
            {item.meters.length > 0 ? (
              <div className="model-usage-request-detail-meters-block">
                <span className="model-usage-request-detail-meters-title">完整用量明细</span>
                <dl className="model-usage-request-detail-meters">
                  {item.meters.map((meter, index) => (
                    <div key={`detail:${meter.meter}:${index}`}>
                      <dt>{MODEL_USAGE_METER_OPTIONS[meter.meter].label}</dt>
                      <dd className="model-usage-number">{formatMeterValue(meter.meter, meter.quantity)}</dd>
                    </div>
                  ))}
                </dl>
              </div>
            ) : null}
          </div>
        </div>
      ) : null}
    </article>
  );
}

export function ModelUsageRequestLogs(props: {
  page: ModelUsageRequestLogPage | null;
  providerNames?: Record<string, string>;
  onResetFilters?: () => void;
  footer?: ReactNode;
}) {
  const page = props.page;
  const items = page?.items ?? [];
  const totalCount = page?.total ?? 0;

  return (
    <section
      className={`model-usage-request-results ${page?.scope === 'family' ? 'is-family' : 'is-personal'}`}
      aria-labelledby="model-usage-request-results-heading"
    >
      <div className="model-usage-request-results-head">
        <div className="model-usage-request-results-head-left">
          <h2 id="model-usage-request-results-heading">请求明细</h2>
          <span className="model-usage-request-count-pill model-usage-number">
            共 {totalCount.toLocaleString('zh-CN')} 次
          </span>
        </div>
        <span className="model-usage-request-results-meta model-usage-number">
          {items.length > 0 ? `本页 ${items.length} 条 · 点击展开详情` : '本页 0 条'}
        </span>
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
            <span>请求时间</span>
            <span>{page.scope === 'family' ? '功能与来源' : '功能'}</span>
            <span>用量 / Tokens</span>
            {page.scope === 'family' ? <span className="is-right">费用</span> : null}
            <span className="is-right">状态</span>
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

      {props.footer ?? null}
    </section>
  );
}
