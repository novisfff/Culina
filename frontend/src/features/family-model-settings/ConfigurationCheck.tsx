import { useMemo } from 'react';
import {
  isBindingPriced,
  isCachedFallbackMeter,
  normalizeCanonicalMoneyValue,
  requiredMetersForBinding,
  resolveFamilyFxRate,
  validateNullableMoneyInput,
} from './familyModelSettingsModel';
import {
  FAMILY_MODEL_CAPABILITY_OPTIONS,
  familyModelVariantLabel,
  profileSupportsCapability,
} from './familyModelSettingsOptions';
import type { FamilyModelSettingsSection } from './useFamilyModelSettingsState';
import type { FamilyModelSettingsSurfaceProps } from './familyModelSettingsViewTypes';

type ConfigurationCheckProps = Pick<FamilyModelSettingsSurfaceProps,
  | 'settings'
  | 'serverDraft'
  | 'draft'
  | 'validation'
  | 'busyAction'
  | 'errorMessage'
  | 'onValidate'
> & {
  onSelectSection?: FamilyModelSettingsSurfaceProps['onSelectSection'];
};

type DescribedValidationIssue = {
  key: string;
  message: string;
  section: FamilyModelSettingsSection;
  sectionLabel: string;
  capabilityKey?: string | null;
};

function describeValidationIssue(
  issue: { code: string; field?: string | null },
  bindings: ConfigurationCheckProps['draft']['bindings'],
  priceRates: ConfigurationCheckProps['draft']['price_rates'],
  index: number,
): DescribedValidationIssue {
  const field = issue.field ?? '';
  const bindingMatch = /^bindings\.(\d+)/.exec(field);
  const priceRateMatch = /^price_rates\.(\d+)/.exec(field);
  const binding = bindingMatch ? bindings[Number(bindingMatch[1])] : undefined;
  const priceRate = priceRateMatch ? priceRates[Number(priceRateMatch[1])] : undefined;
  const resolvedCapability = binding?.capability ?? priceRate?.capability;
  const resolvedVariant = binding?.variant_key ?? priceRate?.variant_key;
  const bindingPrefix = resolvedCapability && resolvedVariant
    ? `${FAMILY_MODEL_CAPABILITY_OPTIONS[resolvedCapability].label}（${familyModelVariantLabel(resolvedVariant)}）：`
    : '';
  const isSearchBinding = resolvedCapability === 'embedding' || resolvedCapability === 'rerank';
  const targetCapabilityKey = resolvedCapability && resolvedVariant && !isSearchBinding
    ? `${resolvedCapability}:${resolvedVariant}`
    : null;

  let section: FamilyModelSettingsSection = isSearchBinding ? 'search' : 'capabilities';
  let sectionLabel = isSearchBinding ? '智能搜索' : '功能设置';

  if (field.startsWith('price_rates') || field.startsWith('price_draft') || field.startsWith('fx_rates') || issue.code.includes('price')) {
    section = isSearchBinding ? 'search' : 'capabilities';
    sectionLabel = isSearchBinding ? '智能搜索' : '功能设置';
  } else if (
    issue.code.startsWith('family_search_')
    || issue.code === 'family_model_embedding_dimensions_required'
    || field.includes('search')
  ) {
    section = 'search';
    sectionLabel = '智能搜索';
  } else if (
    issue.code === 'family_model_credentials_missing'
    || issue.code === 'family_model_provider_not_found'
    || issue.code === 'family_model_provider_disabled'
    || issue.code === 'family_model_provider_scope_change_requires_new_profile'
  ) {
    section = 'providers';
    sectionLabel = '模型服务';
  }

  let detail = '该项配置需要完善后才能生效。';
  switch (issue.code) {
    case 'family_model_provider_required':
      detail = '尚未选择可用的模型服务。';
      break;
    case 'family_model_provider_not_found':
    case 'family_model_provider_disabled':
      detail = '所选模型服务不存在或已停用，请重新选择或启用。';
      break;
    case 'family_model_credentials_missing':
      detail = '模型服务尚未配置 API 密钥。';
      break;
    case 'family_model_provider_scope_change_requires_new_profile':
      detail = '该模型服务范围变更需要新建服务配置后再重新绑定。';
      break;
    case 'family_model_provider_protocol_unsupported':
      detail = '所选模型服务不支持当前功能协议。';
      break;
    case 'family_model_audio_output_format_unsupported':
      detail = '当前语音播报格式不受所选服务支持，请调整输出格式。';
      break;
    case 'family_model_billing_scheme_unsupported':
      detail = '当前计费方案不受所选模型服务支持，请调整功能配置。';
      break;
    case 'family_model_requested_model_required':
      detail = '尚未填写模型名称。';
      break;
    case 'family_model_embedding_dimensions_required':
      detail = '请为智能搜索填写有效的向量维度。';
      break;
    case 'family_model_price_incomplete':
      detail = '价格信息不完整或格式有误，请检查模型下的单价、币种与汇率。';
      break;
    case 'family_search_profile_locked':
      detail = '当前搜索配置已锁定，如需更改请前往智能搜索通过更换模型流程操作。';
      break;
    case 'family_search_profile_not_found':
      detail = '智能搜索尚未完成配置或原配置不可用，请前往智能搜索确认建立索引。';
      break;
    case 'family_model_draft_invalid':
      detail = '草稿配置项存在不完整或冲突，请检查后重试。';
      break;
    default:
      if (field.startsWith('price_') || field.startsWith('fx_rates')) {
        detail = '价格配置格式有误，请检查模型下的单价、币种与汇率。';
      } else if (bindingPrefix) {
        detail = '配置项格式或依赖不完整，请核对服务与模型参数。';
      }
      break;
  }

  return {
    key: `${issue.code}:${field}:${index}`,
    message: `${bindingPrefix}${detail}`,
    section,
    sectionLabel,
    capabilityKey: section === 'capabilities' ? targetCapabilityKey : null,
  };
}

type BindingPriceStatus = {
  label: string;
  detail: string;
  tone: 'ready' | 'partial' | 'zero' | 'disabled';
};

function CheckIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="m7 12 3 3 7-7" />
      <circle cx="12" cy="12" r="9" />
    </svg>
  );
}

function AlertIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 9v4" />
      <path d="M12 17h.01" />
      <path d="M10.3 4.3 2.8 17.2A2 2 0 0 0 4.5 20h15a2 2 0 0 0 1.7-2.8L13.7 4.3a2 2 0 0 0-3.4 0Z" />
    </svg>
  );
}

function ClockIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7v5l3 2" />
    </svg>
  );
}

function priceStatusForBinding(
  binding: ConfigurationCheckProps['draft']['bindings'][number],
  rates: ConfigurationCheckProps['draft']['price_rates'],
): BindingPriceStatus {
  if (!binding.enabled) {
    return { label: '未启用', detail: '启用后计算费用', tone: 'disabled' };
  }

  const expectedMeters = requiredMetersForBinding(binding);
  const bindingRates = rates.filter((candidate) => (
    candidate.capability === binding.capability
    && candidate.variant_key === binding.variant_key
    && expectedMeters.includes(candidate.meter)
  ));
  const invalidCount = bindingRates.filter((rate) => (
    validateNullableMoneyInput(
      normalizeCanonicalMoneyValue(rate.unit_price, isCachedFallbackMeter(rate)),
      isCachedFallbackMeter(rate),
    )
  )).length;
  if (invalidCount > 0) {
    return { label: '价格需要调整', detail: `${invalidCount} 项格式有误`, tone: 'partial' };
  }

  if (isBindingPriced(binding, rates)) {
    if (binding.capability === 'llm') {
      const cached = bindingRates.find((rate) => rate.meter === 'cached_input_tokens');
      if (!cached || cached.unit_price === null) {
        return { label: '价格已填写', detail: '缓存同输入价', tone: 'ready' };
      }
      if (cached.unit_price === '0' || /^0\.0+$/.test(cached.unit_price)) {
        return { label: '价格已填写', detail: '缓存免费', tone: 'ready' };
      }
      return { label: '价格已填写', detail: '3/3 项', tone: 'ready' };
    }
    return { label: '价格已填写', detail: `${expectedMeters.length}/${expectedMeters.length} 项`, tone: 'ready' };
  }

  const positiveCount = expectedMeters.filter((meter) => {
    const rate = bindingRates.find((candidate) => candidate.meter === meter);
    if (!rate || rate.unit_price === null) return false;
    const value = Number(rate.unit_price);
    return Number.isFinite(value) && value > 0;
  }).length;
  const detail = `${positiveCount}/${expectedMeters.length} 项`;
  if (positiveCount === 0) {
    return { label: '按 0 元计入费用', detail, tone: 'zero' };
  }
  return { label: '部分已填写', detail, tone: 'partial' };
}

export function ConfigurationCheck(props: ConfigurationCheckProps) {
  const busy = props.busyAction !== null && props.busyAction !== 'autosave';
  const availableProfiles = useMemo(
    () => props.settings.provider_profiles.filter((profile) => (
      !profile.archived && profile.status === 'active' && profile.credential.configured
    )),
    [props.settings.provider_profiles],
  );
  const enabledBindings = useMemo(
    () => props.draft.bindings.filter((binding) => binding.enabled),
    [props.draft.bindings],
  );
  const readyBindings = useMemo(
    () => enabledBindings.filter((binding) => (
      binding.requested_model.trim().length > 0
      && availableProfiles.some((profile) => (
        profile.id === binding.provider_profile_id && profileSupportsCapability(profile, binding.capability)
      ))
    )),
    [availableProfiles, enabledBindings],
  );
  const pricedBindings = useMemo(
    () => enabledBindings.filter((binding) => priceStatusForBinding(binding, props.draft.price_rates).tone === 'ready'),
    [enabledBindings, props.draft.price_rates],
  );
  const usesUsdPricing = useMemo(
    () => props.draft.price_rates.some((rate) => rate.source_currency.trim().toUpperCase() === 'USD'),
    [props.draft.price_rates],
  );
  const sharedUsdFx = useMemo(
    () => resolveFamilyFxRate(props.draft.fx_rates, 'USD'),
    [props.draft.fx_rates],
  );

  const validationStatus = props.validation
    ? (props.validation.valid ? 'valid' : 'invalid')
    : props.serverDraft.validation_status;
  const validationErrors = props.validation?.errors ?? props.serverDraft.validation_errors;
  const hasValidationResult = validationStatus === 'valid' || validationStatus === 'invalid';
  const isValid = validationStatus === 'valid';
  const statusTone = !hasValidationResult ? 'pending' : isValid ? 'ready' : 'warning';
  const statusTitle = !hasValidationResult
    ? '未检查配置'
    : isValid
      ? '配置状态良好'
      : validationErrors.length > 0
        ? `还有 ${validationErrors.length} 项需要完善`
        : '还有配置需要完善';

  return (
    <section className="family-model-settings-editor family-model-settings-review" aria-labelledby="family-model-settings-review-title">
      <div className="family-model-settings-section-head">
        <div>
          <h2 id="family-model-settings-review-title">配置检查</h2>
          <p>检查结果只用于提醒，不会阻止保存。信息完整后会自动生效，未填写的价格按 0 元计入费用。</p>
        </div>
      </div>

      <section className={`family-model-settings-review-status is-${statusTone}`} aria-labelledby="family-model-settings-review-status-title" aria-live="polite">
        <div className="family-model-settings-review-status-main">
          <span className="family-model-settings-review-status-icon">
            {statusTone === 'ready' ? <CheckIcon /> : statusTone === 'warning' ? <AlertIcon /> : <ClockIcon />}
          </span>
          <div className="family-model-settings-review-status-copy">
            <span className="family-model-settings-review-eyebrow">当前配置状态</span>
            <h3 id="family-model-settings-review-status-title">{statusTitle}</h3>
            <p>{statusTone === 'warning'
              ? '检查只做提醒，当前可用配置不会被覆盖。'
              : statusTone === 'ready'
                ? '配置检查已通过，后续修改仍会自动保存，并在信息完整后生效。'
                : '配置会自动保存；你可以随时运行检查，确认还有哪些信息需要补充。'}</p>
          </div>
          <button className="ghost-button family-model-settings-review-check-button" type="button" disabled={busy} onClick={() => { void props.onValidate(); }}>
            {busy ? '正在检查…' : hasValidationResult ? '重新检查' : '立即检查'}
          </button>
        </div>
        <dl className="family-model-settings-review-metrics">
          <div>
            <dt>可用服务</dt>
            <dd>{availableProfiles.length} 个</dd>
          </div>
          <div>
            <dt>功能状态</dt>
            <dd>{readyBindings.length} 项功能已就绪</dd>
          </div>
          <div>
            <dt>价格已填</dt>
            <dd>{pricedBindings.length} 个模型</dd>
          </div>
        </dl>
        {!isValid && validationErrors.length > 0 ? (
          <ul className="family-model-settings-validation-issues" aria-label="需要完善的配置项">
            {validationErrors.map((issue, index) => {
              const validationBindings = props.serverDraft.payload.bindings.length > 0
                ? props.serverDraft.payload.bindings
                : props.draft.bindings;
              const validationRates = props.serverDraft.payload.price_rates.length > 0
                ? props.serverDraft.payload.price_rates
                : props.draft.price_rates;
              const described = describeValidationIssue(issue, validationBindings, validationRates, index);
              return (
                <li key={described.key} className="family-model-settings-validation-issue">
                  <span>{described.message}</span>
                  {props.onSelectSection ? (
                    <button
                      type="button"
                      className="tertiary-button family-model-settings-validation-action"
                      onClick={() => {
                        if (described.capabilityKey) {
                          props.onSelectSection?.(described.section, described.capabilityKey);
                        } else {
                          props.onSelectSection?.(described.section);
                        }
                      }}
                    >
                      前往修改
                    </button>
                  ) : null}
                </li>
              );
            })}
          </ul>
        ) : null}
      </section>

      <div className="family-model-settings-review-groups">
        <section className="family-model-settings-review-group family-model-settings-review-provider-summary" aria-labelledby="family-model-settings-review-providers">
          <div className="family-model-settings-group-head">
            <div className="family-model-settings-group-head-title">
              <span className="family-model-settings-review-group-icon is-provider" aria-hidden="true">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                  <rect x="3" y="4" width="18" height="6" rx="2" />
                  <rect x="3" y="14" width="18" height="6" rx="2" />
                  <circle cx="7" cy="7" r="1" fill="currentColor" />
                  <circle cx="7" cy="17" r="1" fill="currentColor" />
                </svg>
              </span>
              <h3 id="family-model-settings-review-providers">模型服务</h3>
            </div>
            <span>{availableProfiles.length} 个可用服务</span>
          </div>
          <p>{availableProfiles.length > 0
            ? '服务密钥已配置，可以为下方启用的模型提供连接。'
            : '还没有配置密钥的可用服务，请先完善服务设置。'}</p>
        </section>

        <section className="family-model-settings-review-group" aria-labelledby="family-model-settings-review-capabilities">
          <div className="family-model-settings-group-head">
            <div className="family-model-settings-group-head-title">
              <span className="family-model-settings-review-group-icon is-capability" aria-hidden="true">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M12 3l1.8 4.6L18.5 9.5l-4.7 1.9L12 16l-1.8-4.6L5.5 9.5l4.7-1.9L12 3Z" />
                </svg>
              </span>
              <h3 id="family-model-settings-review-capabilities">功能与价格</h3>
            </div>
            <span>
              {enabledBindings.length} 项启用
              {usesUsdPricing ? ` · 家庭共用汇率 1 USD = ${sharedUsdFx} CNY` : ''}
            </span>
          </div>
          <div className="family-model-settings-review-list">
            {props.draft.bindings.map((binding) => {
              const profile = props.settings.provider_profiles.find((candidate) => candidate.id === binding.provider_profile_id);
              const bindingReady = binding.enabled
                && binding.requested_model.trim().length > 0
                && Boolean(
                  profile
                  && profile.credential.configured
                  && profileSupportsCapability(profile, binding.capability),
                );
              const priceStatus = priceStatusForBinding(binding, props.draft.price_rates);
              const capabilityLabel = FAMILY_MODEL_CAPABILITY_OPTIONS[binding.capability].label;
              const variantLabel = familyModelVariantLabel(binding.variant_key);
              return (
                <article
                  className={binding.enabled ? 'is-enabled' : 'is-disabled'}
                  key={`${binding.capability}:${binding.variant_key}`}
                  aria-label={`${capabilityLabel} ${variantLabel}`}
                >
                  <div className="family-model-settings-review-model-name">
                    <span className={`family-model-settings-review-model-indicator ${bindingReady ? 'is-ready' : binding.enabled ? 'is-warning' : 'is-muted'}`} aria-hidden="true">
                      {bindingReady ? <CheckIcon /> : binding.enabled ? <AlertIcon /> : <ClockIcon />}
                    </span>
                    <div>
                      <strong>{capabilityLabel}</strong>
                      <span>{variantLabel}</span>
                    </div>
                  </div>
                  <p className="family-model-settings-review-model-service">{binding.enabled
                    ? `${profile?.display_name ?? '未选择服务'} · ${binding.requested_model || '未填写模型名称'}`
                    : binding.capability === 'llm' && binding.variant_key === 'fast'
                      ? '未启用（将自动回落主用模型）'
                      : '启用后可配置服务与模型'}</p>
                  <span className={`family-model-settings-review-model-state ${bindingReady ? 'is-ready' : binding.enabled ? 'is-warning' : 'is-muted'}`}>
                    {bindingReady ? '已就绪' : binding.enabled ? '需要完善' : '未启用'}
                  </span>
                  <div className={`family-model-settings-review-price-state is-${priceStatus.tone}`}>
                    <span>价格</span>
                    <strong>{priceStatus.label}</strong>
                    <small>{priceStatus.detail}</small>
                  </div>
                </article>
              );
            })}
          </div>
        </section>

        <section className="family-model-settings-review-group family-model-settings-review-search-summary" aria-labelledby="family-model-settings-review-search">
          <div className="family-model-settings-group-head">
            <div className="family-model-settings-group-head-title">
              <span className="family-model-settings-review-group-icon is-search" aria-hidden="true">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                  <circle cx="11" cy="11" r="8" />
                  <line x1="21" y1="21" x2="16.65" y2="16.65" />
                </svg>
              </span>
              <h3 id="family-model-settings-review-search">智能搜索</h3>
            </div>
            <span>{props.settings.active_search_profile_id ? '已启用' : '未启用'}</span>
          </div>
          <p>{props.settings.active_search_profile_id
            ? '当前搜索会继续使用，普通配置修改不会更换搜索模型。'
            : '当前未开启家庭智能搜索。'}</p>
        </section>
      </div>
      {props.errorMessage ? <p className="family-model-settings-field-error" role="alert">{props.errorMessage}</p> : null}
    </section>
  );
}
