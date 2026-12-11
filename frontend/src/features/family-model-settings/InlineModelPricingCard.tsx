import { useEffect, useRef, useState } from 'react';
import type {
  FamilyModelBindingDraft,
  FamilyModelPriceRate,
} from '../../api/types/modelUsage';
import {
  currencySymbol,
  DEFAULT_USD_TO_CNY_FX,
  isCachedFallbackMeter,
  normalizeCanonicalMoneyValue,
  normalizeFamilyModelPriceRates,
  rateUnitShortLabel,
  requiredMetersForBinding,
  resolveFamilyFxRate,
  validateMoneyInput,
  validateNullableMoneyInput,
  validatePositiveMoney,
  type FamilyModelSettingsDraft,
} from './familyModelSettingsModel';
import { FAMILY_MODEL_METER_LABELS } from './familyModelSettingsOptions';

export type InlineModelPricingCardProps = {
  draft: FamilyModelSettingsDraft;
  binding: FamilyModelBindingDraft;
  disabled: boolean;
  onDraftChange: (draft: FamilyModelSettingsDraft) => void;
  title?: string;
};

type IndexedRate = {
  rate: FamilyModelPriceRate;
  index: number;
};

function computeLlmSampleCny(
  rates: readonly IndexedRate[],
  fxRate: number,
): number | null {
  const uncached = rates.find(({ rate }) => rate.meter === 'uncached_input_tokens')?.rate;
  const output = rates.find(({ rate }) => rate.meter === 'output_tokens')?.rate;
  if (!uncached || !output || uncached.unit_price === null || output.unit_price === null) return null;
  const inVal = Number(uncached.unit_price);
  const outVal = Number(output.unit_price);
  if (!Number.isFinite(inVal) || !Number.isFinite(outVal) || (inVal <= 0 && outVal <= 0)) return null;
  const inQty = Number(uncached.unit_quantity) || 1_000_000;
  const outQty = Number(output.unit_quantity) || 1_000_000;
  const sampleNative = (20_000 / inQty) * inVal + (2_000 / outQty) * outVal;
  return sampleNative * fxRate;
}

function PriceMoneyInput({
  label,
  ariaLabel,
  value,
  suffix,
  placeholder,
  allowNull,
  disabled,
  onCommit,
}: {
  label: string;
  ariaLabel: string;
  value: string | null;
  suffix: string;
  placeholder: string;
  allowNull: boolean;
  disabled: boolean;
  onCommit: (next: string | null) => void;
}) {
  const [text, setText] = useState(value ?? '');
  const isFocusedRef = useRef(false);
  const textRef = useRef(text);
  textRef.current = text;
  useEffect(() => {
    if (isFocusedRef.current && !allowNull && textRef.current.trim() === '' && value === '0') return;
    const nextText = value ?? '';
    textRef.current = nextText;
    setText(nextText);
  }, [allowNull, value]);

  const trimmed = text.trim();
  const error = trimmed === ''
    ? undefined
    : validateMoneyInput(trimmed);

  return (
    <label className="family-model-settings-field family-model-settings-price-input-field">
      <span>{label}</span>
      <div className={`family-model-settings-affix-input ${error ? 'is-invalid' : ''}`}>
        <input
          aria-label={ariaLabel}
          type="text"
          inputMode="decimal"
          value={text}
          placeholder={placeholder}
          disabled={disabled}
          aria-invalid={Boolean(error)}
          onFocus={() => {
            isFocusedRef.current = true;
          }}
          onChange={(event) => {
            const raw = event.target.value;
            textRef.current = raw;
            setText(raw);
            const candidate = raw.trim();
            if (candidate === '') {
              onCommit(allowNull ? null : '0');
              return;
            }
            if (!validateMoneyInput(candidate)) {
              onCommit(candidate);
            }
          }}
          onBlur={() => {
            isFocusedRef.current = false;
            const candidate = text.trim();
            if (candidate === '') {
              if (allowNull) {
                if (value !== null) onCommit(null);
              } else {
                textRef.current = '0';
                setText('0');
                if (value !== '0') onCommit('0');
              }
              return;
            }
            if (!validateMoneyInput(candidate) && candidate !== value) {
              onCommit(candidate);
            }
          }}
        />
        <span className="family-model-settings-affix-suffix" aria-hidden="true">{suffix}</span>
      </div>
      {error ? <small role="alert">{error}</small> : null}
    </label>
  );
}

export function InlineModelPricingCard({
  draft,
  binding,
  disabled,
  onDraftChange,
  title = '用量计价',
}: InlineModelPricingCardProps) {
  const meters = requiredMetersForBinding(binding);
  const indexedRates: IndexedRate[] = meters.map((meter) => {
    const index = draft.price_rates.findIndex((rate) => (
      rate.capability === binding.capability
      && rate.variant_key === binding.variant_key
      && rate.meter === meter
    ));
    return index >= 0 ? { rate: draft.price_rates[index], index } : null;
  }).filter((item): item is IndexedRate => item !== null);

  const currency = indexedRates[0]?.rate.source_currency?.trim().toUpperCase() || 'CNY';
  const sym = currencySymbol(currency);
  const sharedFxValue = resolveFamilyFxRate(
    draft.fx_rates,
    currency,
    indexedRates[0]?.rate.fx_to_cny,
  );
  const [fxText, setFxText] = useState(sharedFxValue);

  useEffect(() => {
    setFxText(sharedFxValue);
  }, [sharedFxValue]);

  const fxError = currency !== 'CNY'
    ? validatePositiveMoney(fxText.trim(), `${currency} 汇率`)
    : undefined;

  function updateSingleRate(targetIndex: number, unitPrice: string | null) {
    onDraftChange({
      ...draft,
      price_rates: draft.price_rates.map((rate, index) => (
        index === targetIndex ? { ...rate, unit_price: unitPrice } : rate
      )),
    });
  }

  function switchCurrency(nextCurrency: 'CNY' | 'USD') {
    if (nextCurrency === currency) return;
    const nextFxRates = { ...draft.fx_rates };
    let nextFx = '1';
    if (nextCurrency === 'USD') {
      nextFx = resolveFamilyFxRate(nextFxRates, 'USD');
      nextFxRates.USD = nextFx;
    }
    const targetIndexes = new Set(indexedRates.map((item) => item.index));
    onDraftChange({
      ...draft,
      fx_rates: nextFxRates,
      price_rates: draft.price_rates.map((rate, index) => (
        targetIndexes.has(index)
          ? { ...rate, source_currency: nextCurrency, fx_to_cny: nextFx }
          : rate
      )),
    });
  }

  function commitSharedFx(rawValue: string) {
    const trimmed = rawValue.trim();
    if (validatePositiveMoney(trimmed, `${currency} 汇率`)) return;
    const nextFxRates = { ...draft.fx_rates, [currency]: trimmed };
    onDraftChange({
      ...draft,
      fx_rates: nextFxRates,
      price_rates: draft.price_rates.map((rate) => (
        rate.source_currency.trim().toUpperCase() === currency
          ? { ...rate, fx_to_cny: trimmed }
          : rate
      )),
    });
  }

  function switchRerankBillingScheme(nextScheme: 'rerank-token-v1' | 'rerank-request-v1') {
    if (binding.capability !== 'rerank' || binding.billing_scheme_key === nextScheme) return;
    const nextBindings = draft.bindings.map((candidate) => (
      candidate.capability === 'rerank' && candidate.variant_key === binding.variant_key
        ? { ...candidate, billing_scheme_key: nextScheme }
        : candidate
    ));
    const nextRates = normalizeFamilyModelPriceRates(nextBindings, draft.price_rates, draft.fx_rates);
    onDraftChange({
      ...draft,
      bindings: nextBindings,
      price_rates: nextRates,
    });
  }

  const bindingInvalid = indexedRates.some(({ rate }) => Boolean(
    validateNullableMoneyInput(
      normalizeCanonicalMoneyValue(rate.unit_price, isCachedFallbackMeter(rate)),
      isCachedFallbackMeter(rate),
    ),
  ));

  const effectiveFxNumber = currency === 'CNY' ? 1 : (Number(sharedFxValue) || Number(DEFAULT_USD_TO_CNY_FX));
  const llmEstimateCny = binding.capability === 'llm'
    ? computeLlmSampleCny(indexedRates, effectiveFxNumber)
    : null;

  return (
    <section className="family-model-settings-sibling-card family-model-settings-inline-pricing" aria-label={title}>
      <div className="family-model-settings-pricing-head">
        <div className="family-model-settings-pricing-title-wrap">
          <div className="family-model-settings-pricing-title-row">
            <h4>{title}</h4>
            <span className="family-model-settings-optional-tag">可选</span>
          </div>
          <p>仅用于家庭 AI 费用估算，留空或填 0 不影响模型使用；实际费用以服务商账单为准。</p>
        </div>

        {binding.enabled && indexedRates.length > 0 ? (
          <div className="family-model-settings-segmented" role="group" aria-label="计价币种">
            <button
              type="button"
              className={`family-model-settings-segment-btn ${currency === 'CNY' ? 'is-active' : ''}`}
              aria-pressed={currency === 'CNY'}
              disabled={disabled}
              onClick={() => switchCurrency('CNY')}
            >
              ¥ 人民币
            </button>
            <button
              type="button"
              className={`family-model-settings-segment-btn ${currency === 'USD' ? 'is-active' : ''}`}
              aria-pressed={currency === 'USD'}
              disabled={disabled}
              onClick={() => switchCurrency('USD')}
            >
              $ 美元
            </button>
          </div>
        ) : null}
      </div>

      {!binding.enabled || indexedRates.length === 0 ? (
        <p className="family-model-settings-readonly-note">
          启用该能力后可在此直接维护单价；未填写时按 0 元计入费用估算。
        </p>
      ) : (
        <>
          {binding.capability === 'rerank' ? (
            <div className="family-model-settings-pricing-mode-row">
              <span className="family-model-settings-cap-group-label">计费方式</span>
              <div className="family-model-settings-segmented" role="group" aria-label="精排计费方式">
                <button
                  type="button"
                  className={`family-model-settings-segment-btn ${binding.billing_scheme_key === 'rerank-token-v1' ? 'is-active' : ''}`}
                  aria-pressed={binding.billing_scheme_key === 'rerank-token-v1'}
                  disabled={disabled}
                  onClick={() => switchRerankBillingScheme('rerank-token-v1')}
                >
                  按百万 Token
                </button>
                <button
                  type="button"
                  className={`family-model-settings-segment-btn ${binding.billing_scheme_key === 'rerank-request-v1' ? 'is-active' : ''}`}
                  aria-pressed={binding.billing_scheme_key === 'rerank-request-v1'}
                  disabled={disabled}
                  onClick={() => switchRerankBillingScheme('rerank-request-v1')}
                >
                  按千次请求
                </button>
              </div>
            </div>
          ) : null}

          {currency !== 'CNY' ? (
            <div className="family-model-settings-fx-bar">
              <div className="family-model-settings-fx-copy">
                <strong>家庭共用汇率</strong>
                <span>所有 {currency} 计价模型同步生效</span>
              </div>
              <label className="family-model-settings-fx-control">
                <span>1 {currency} =</span>
                <input
                  aria-label="家庭共用汇率"
                  type="text"
                  inputMode="decimal"
                  value={fxText}
                  disabled={disabled}
                  aria-invalid={Boolean(fxError)}
                  onChange={(event) => {
                    const next = event.target.value;
                    setFxText(next);
                    if (!validatePositiveMoney(next.trim(), `${currency} 汇率`)) {
                      commitSharedFx(next);
                    }
                  }}
                  onBlur={() => {
                    if (!validatePositiveMoney(fxText.trim(), `${currency} 汇率`)) {
                      commitSharedFx(fxText);
                    }
                  }}
                />
                <span>CNY</span>
              </label>
              {fxError ? <small className="family-model-settings-fx-error" role="alert">{fxError}</small> : null}
            </div>
          ) : null}

          <div className={`family-model-settings-inline-rate-grid ${binding.capability === 'llm' ? 'is-llm' : 'is-single'}`}>
            {indexedRates.map(({ rate, index }) => {
              const isCached = isCachedFallbackMeter(rate);
              const label = binding.capability === 'llm'
                ? (FAMILY_MODEL_METER_LABELS[rate.meter] ?? rate.meter)
                : '单价';
              const ariaLabel = `${FAMILY_MODEL_METER_LABELS[rate.meter] ?? rate.meter} 单价`;
              const unitSuffix = `${sym}/${rateUnitShortLabel(rate)}`;
              const placeholder = isCached ? '留空同输入' : '例如 0.44';
              return (
                <PriceMoneyInput
                  key={`${rate.capability}:${rate.variant_key}:${rate.meter}`}
                  label={label}
                  ariaLabel={ariaLabel}
                  value={rate.unit_price}
                  suffix={unitSuffix}
                  placeholder={placeholder}
                  allowNull={isCached}
                  disabled={disabled}
                  onCommit={(nextPrice) => updateSingleRate(index, nextPrice)}
                />
              );
            })}
          </div>

          {binding.capability === 'llm' ? (
            <div className="family-model-settings-pricing-foot">
              <span className="family-model-settings-pricing-rule">
                缓存输入留空时自动回退输入价格；填 <strong>0</strong> 表示缓存命中免费。
              </span>
              {llmEstimateCny !== null ? (
                <span className="family-model-settings-pricing-estimate">
                  参考单次（20K 输入 / 2K 输出）约 <strong>¥{llmEstimateCny.toFixed(4)}</strong>
                </span>
              ) : (
                <span className="family-model-settings-pricing-estimate is-empty">当前按 0 元估算</span>
              )}
            </div>
          ) : (
            <div className="family-model-settings-pricing-foot">
              <span className="family-model-settings-pricing-rule">
                {indexedRates.some(({ rate }) => rate.unit_price === '0' || /^0\.0+$/.test(rate.unit_price ?? ''))
                  ? '当前按 0 元计入费用估算，可在获取服务商报价后随时补充。'
                  : `按 ${currency} / ${rateUnitShortLabel(indexedRates[0].rate)} 计入家庭月度账单估算。`}
              </span>
            </div>
          )}

          {bindingInvalid ? (
            <p className="family-model-settings-field-error" role="alert">
              单价格式有误，请填写最多 12 位小数的非负数字。
            </p>
          ) : null}
        </>
      )}
    </section>
  );
}
