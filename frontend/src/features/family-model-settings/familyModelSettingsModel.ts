import type {
  FamilyModelBindingDraft,
  FamilyModelConfigDraftPayload,
  FamilyModelEmbeddingBindingDraft,
  FamilyModelImageGenerationBindingDraft,
  FamilyModelLlmBindingDraft,
  FamilyModelPriceRate,
  FamilyModelRerankBindingDraft,
  FamilyModelTtsBindingDraft,
  ModelUsageMeter,
  SaveFamilyModelConfigDraftPayload,
} from '../../api/types/modelUsage';

export type FamilyModelSettingsDraft = FamilyModelConfigDraftPayload & {
  base_draft_version_number: number;
  fx_rates?: Record<string, string>;
  /** The active vector identity can only change through a replacement workflow. */
  active_embedding_binding?: FamilyModelEmbeddingBindingDraft;
};

export type FamilyModelFormValidation = {
  valid: boolean;
  errors: Record<string, string>;
};

export const FAMILY_MODEL_REQUIRED_METERS: Record<FamilyModelBindingDraft['capability'], readonly ModelUsageMeter[]> = {
  llm: ['uncached_input_tokens', 'cached_input_tokens', 'output_tokens'],
  image_generation: ['generated_images'],
  stt: ['audio_input_seconds'],
  tts: ['tts_characters'],
  embedding: ['embedding_tokens'],
  rerank: ['input_tokens'],
};

export const DEFAULT_LLM_CONTEXT_WINDOW_TOKENS = 128000;
export const MIN_LLM_CONTEXT_WINDOW_TOKENS = 4096;
export const MAX_LLM_CONTEXT_WINDOW_TOKENS = 10_000_000;
export const MIN_LLM_INPUT_TOKENS = 1024;
export const DEFAULT_LLM_OUTPUT_TOKENS = 32768;
export const MAX_LLM_OUTPUT_TOKENS = 524288;
export const DEFAULT_RERANK_CANDIDATES = 50;
export const DEFAULT_TTS_SPEED = 1.0;
export const DEFAULT_USD_TO_CNY_FX = '7.25';

const CANONICAL_MONEY = /^(?:0|[1-9]\d*)(?:\.\d{1,12})?$/;
const CANONICAL_QUANTITY = /^(?:0|[1-9]\d*)(?:\.\d{1,6})?$/;
const ZERO_SCIENTIFIC_OR_DECIMAL = /^0(?:\.0+)?(?:[eE][+-]?\d+)?$/;
const SCIENTIFIC_NUMBER = /^(?:0|[1-9]\d*)(?:\.\d+)?[eE][+-]?\d+$/;

export function normalizeCanonicalMoneyValue(
  value: string | null | undefined,
  allowNull: boolean,
): string | null {
  if (value === null || value === undefined) {
    return allowNull ? null : '0';
  }
  const trimmed = String(value).trim();
  if (trimmed === '') {
    return allowNull ? null : '0';
  }
  if (ZERO_SCIENTIFIC_OR_DECIMAL.test(trimmed)) {
    return '0';
  }
  if (SCIENTIFIC_NUMBER.test(trimmed)) {
    const parsed = Number(trimmed);
    if (Number.isFinite(parsed) && parsed >= 0) {
      const fixed = parsed.toFixed(12).replace(/\.?0+$/, '');
      if (CANONICAL_MONEY.test(fixed)) return fixed;
    }
  }
  return trimmed;
}

export function requiredMetersForBinding(binding: Pick<FamilyModelBindingDraft, 'capability' | 'billing_scheme_key'>): readonly ModelUsageMeter[] {
  if (binding.capability === 'rerank') {
    return binding.billing_scheme_key === 'rerank-request-v1'
      ? ['rerank_requests']
      : ['input_tokens'];
  }
  return FAMILY_MODEL_REQUIRED_METERS[binding.capability];
}

export function isCachedFallbackMeter(
  rate: Pick<FamilyModelPriceRate, 'capability' | 'meter'>,
): boolean {
  return rate.capability === 'llm' && rate.meter === 'cached_input_tokens';
}

function normalizeTtsOutputFormat(value: unknown): FamilyModelTtsBindingDraft['output_format'] {
  if (value === 'mp3' || value === 'opus' || value === 'wav' || value === 'flac') {
    return value;
  }
  return 'mp3';
}

function cloneBinding<T extends FamilyModelBindingDraft>(binding: T): T {
  if (binding.capability === 'stt') {
    return {
      capability: 'stt',
      variant_key: binding.variant_key,
      enabled: binding.enabled,
      provider_profile_id: binding.provider_profile_id,
      requested_model: binding.requested_model,
      billing_scheme_key: 'stt-seconds-v1',
      language_hint: binding.language_hint ?? null,
      hotwords: [...binding.hotwords],
    } as T;
  }
  if (binding.capability === 'llm') {
    const llm = binding as FamilyModelLlmBindingDraft;
    return {
      capability: 'llm',
      variant_key: llm.variant_key,
      enabled: llm.enabled,
      provider_profile_id: llm.provider_profile_id,
      requested_model: llm.requested_model,
      billing_scheme_key: 'llm-split-v1',
      context_window_tokens: typeof llm.context_window_tokens === 'number'
        ? llm.context_window_tokens
        : DEFAULT_LLM_CONTEXT_WINDOW_TOKENS,
      max_input_tokens: llm.max_input_tokens ?? null,
      max_output_tokens: llm.max_output_tokens === undefined ? null : llm.max_output_tokens,
      supports_vision: Boolean(llm.supports_vision),
      supports_reasoning_effort: Boolean(llm.supports_reasoning_effort),
      reasoning_profile: llm.reasoning_profile ? { ...llm.reasoning_profile } : null,
      prompt_cache_enabled: Boolean(llm.prompt_cache_enabled),
      supports_streaming: llm.supports_streaming ?? true,
      runtime_protocol: llm.runtime_protocol ?? 'chat_completions',
    } as T;
  }
  if (binding.capability === 'image_generation') {
    const img = binding as FamilyModelImageGenerationBindingDraft;
    return {
      capability: 'image_generation',
      variant_key: img.variant_key,
      enabled: img.enabled,
      provider_profile_id: img.provider_profile_id,
      requested_model: img.requested_model,
      billing_scheme_key: 'image-count-v1',
      openai_image_api_style: img.openai_image_api_style ?? 'auto',
    } as T;
  }
  if (binding.capability === 'tts') {
    const tts = binding as FamilyModelTtsBindingDraft;
    return {
      capability: 'tts',
      variant_key: tts.variant_key,
      enabled: tts.enabled,
      provider_profile_id: tts.provider_profile_id,
      requested_model: tts.requested_model,
      billing_scheme_key: 'tts-characters-v1',
      voice: tts.voice ?? null,
      speed: typeof tts.speed === 'number' && Number.isFinite(tts.speed) ? tts.speed : DEFAULT_TTS_SPEED,
      output_format: normalizeTtsOutputFormat(tts.output_format),
    } as T;
  }
  if (binding.capability === 'embedding') {
    const emb = binding as FamilyModelEmbeddingBindingDraft;
    return {
      capability: 'embedding',
      variant_key: emb.variant_key,
      enabled: emb.enabled,
      provider_profile_id: emb.provider_profile_id,
      requested_model: emb.requested_model,
      billing_scheme_key: 'embedding-token-v1',
      dimensions: emb.dimensions,
      send_dimensions: emb.send_dimensions ?? true,
    } as T;
  }
  const rerank = binding as FamilyModelRerankBindingDraft;
  return {
    capability: 'rerank',
    variant_key: rerank.variant_key,
    enabled: rerank.enabled,
    provider_profile_id: rerank.provider_profile_id,
    requested_model: rerank.requested_model,
    billing_scheme_key: rerank.billing_scheme_key === 'rerank-request-v1'
      ? 'rerank-request-v1'
      : 'rerank-token-v1',
    top_n: rerank.top_n,
    rerank_endpoint_path: rerank.rerank_endpoint_path === '/reranks' ? '/reranks' : '/rerank',
  } as T;
}

function emptyBindings(): FamilyModelBindingDraft[] {
  return [
    {
      capability: 'llm',
      variant_key: 'primary',
      enabled: false,
      provider_profile_id: null,
      requested_model: '',
      billing_scheme_key: 'llm-split-v1',
      context_window_tokens: DEFAULT_LLM_CONTEXT_WINDOW_TOKENS,
      max_input_tokens: null,
      max_output_tokens: DEFAULT_LLM_OUTPUT_TOKENS,
      supports_vision: false,
      supports_reasoning_effort: false,
      reasoning_profile: null,
      prompt_cache_enabled: true,
      supports_streaming: true,
      runtime_protocol: 'chat_completions',
    },
    {
      capability: 'llm',
      variant_key: 'fast',
      enabled: false,
      provider_profile_id: null,
      requested_model: '',
      billing_scheme_key: 'llm-split-v1',
      context_window_tokens: DEFAULT_LLM_CONTEXT_WINDOW_TOKENS,
      max_input_tokens: null,
      max_output_tokens: DEFAULT_LLM_OUTPUT_TOKENS,
      supports_vision: false,
      supports_reasoning_effort: false,
      reasoning_profile: null,
      prompt_cache_enabled: true,
      supports_streaming: true,
      runtime_protocol: 'chat_completions',
    },
    {
      capability: 'image_generation',
      variant_key: 'text',
      enabled: false,
      provider_profile_id: null,
      requested_model: '',
      billing_scheme_key: 'image-count-v1',
      openai_image_api_style: 'auto',
    },
    {
      capability: 'image_generation',
      variant_key: 'reference',
      enabled: false,
      provider_profile_id: null,
      requested_model: '',
      billing_scheme_key: 'image-count-v1',
      openai_image_api_style: 'auto',
    },
    {
      capability: 'stt',
      variant_key: 'default',
      enabled: false,
      provider_profile_id: null,
      requested_model: '',
      billing_scheme_key: 'stt-seconds-v1',
      language_hint: null,
      hotwords: [],
    },
    {
      capability: 'tts',
      variant_key: 'default',
      enabled: false,
      provider_profile_id: null,
      requested_model: '',
      billing_scheme_key: 'tts-characters-v1',
      voice: null,
      speed: DEFAULT_TTS_SPEED,
      output_format: 'mp3',
    },
    {
      capability: 'embedding',
      variant_key: 'search',
      enabled: false,
      provider_profile_id: null,
      requested_model: '',
      billing_scheme_key: 'embedding-token-v1',
      dimensions: 1536,
      send_dimensions: true,
    },
    {
      capability: 'rerank',
      variant_key: 'search',
      enabled: false,
      provider_profile_id: null,
      requested_model: '',
      billing_scheme_key: 'rerank-token-v1',
      top_n: DEFAULT_RERANK_CANDIDATES,
      rerank_endpoint_path: '/rerank',
    },
  ];
}

export function createEmptyFamilyModelDraft(): FamilyModelSettingsDraft {
  return {
    base_config_revision_id: null,
    search_profile_id: null,
    bindings: emptyBindings(),
    price_rates: [],
    fx_rates: {},
    price_draft: null,
    change_note: '',
    base_draft_version_number: 0,
  };
}

function mergeCanonicalBindings(sourceBindings: readonly FamilyModelBindingDraft[]): FamilyModelBindingDraft[] {
  const existingById = new Map<string, FamilyModelBindingDraft>();
  for (const binding of sourceBindings) {
    existingById.set(bindingIdentity(binding), cloneBinding(binding));
  }
  const merged: FamilyModelBindingDraft[] = [];
  const seen = new Set<string>();
  for (const fallback of emptyBindings()) {
    const id = bindingIdentity(fallback);
    seen.add(id);
    merged.push(existingById.get(id) ?? fallback);
  }
  for (const binding of sourceBindings) {
    const id = bindingIdentity(binding);
    if (!seen.has(id)) {
      seen.add(id);
      merged.push(cloneBinding(binding));
    }
  }
  return merged;
}

export function normalizeFamilyModelFxRates(
  fxRates: Record<string, string> | undefined | null,
  rates: readonly FamilyModelPriceRate[] = [],
): Record<string, string> {
  const result: Record<string, string> = {};
  if (fxRates) {
    for (const [currency, value] of Object.entries(fxRates)) {
      const code = currency.trim().toUpperCase();
      if (!code || code === 'CNY') continue;
      result[code] = normalizeCanonicalMoneyValue(String(value), true) ?? String(value).trim();
    }
  }
  for (const rate of rates) {
    const code = rate.source_currency.trim().toUpperCase();
    if (!code || code === 'CNY' || result[code]) continue;
    const normalizedFx = normalizeCanonicalMoneyValue(rate.fx_to_cny, true);
    if (normalizedFx && !validatePositiveMoney(normalizedFx, '汇率')) {
      result[code] = normalizedFx;
    }
  }
  return result;
}

export function resolveFamilyFxRate(
  fxRates: Record<string, string> | undefined | null,
  currency: string,
  fallbackRate?: string | null,
): string {
  const code = currency.trim().toUpperCase();
  if (code === 'CNY') return '1';
  const configured = fxRates?.[code];
  if (configured && configured.trim().length > 0) return configured.trim();
  if (fallbackRate && fallbackRate.trim().length > 0) return fallbackRate.trim();
  if (code === 'USD') return DEFAULT_USD_TO_CNY_FX;
  return '1';
}

export function createFamilyModelSettingsDraft(
  source: FamilyModelConfigDraftPayload | null | undefined,
  baseDraftVersionNumber = 0,
): FamilyModelSettingsDraft {
  if (!source) return createEmptyFamilyModelDraft();
  const activeEmbedding = source.search_profile_id
    ? source.bindings.find(
      (binding): binding is FamilyModelEmbeddingBindingDraft =>
        binding.capability === 'embedding' && binding.variant_key === 'search',
    )
    : undefined;
  const bindings = mergeCanonicalBindings(source.bindings);
  const fxRates = normalizeFamilyModelFxRates(source.fx_rates, source.price_rates);
  return {
    ...source,
    bindings,
    fx_rates: fxRates,
    price_rates: normalizeFamilyModelPriceRates(bindings, source.price_rates, fxRates),
    price_draft: source.price_draft
      ? {
        ...source.price_draft,
        fx_rates: source.price_draft.fx_rates ? { ...source.price_draft.fx_rates } : undefined,
        rates: source.price_draft.rates.map((rate) => ({ ...rate, reported_model_aliases: [...rate.reported_model_aliases] })),
      }
      : null,
    base_draft_version_number: baseDraftVersionNumber,
    active_embedding_binding: activeEmbedding ? cloneBinding(activeEmbedding) : undefined,
  };
}

export function validateMoneyInput(value: string): string | undefined {
  if (!CANONICAL_MONEY.test(value)) return '金额请使用最多 12 位小数的非负数字。';
  return undefined;
}

export function validateNullableMoneyInput(value: string | null | undefined, allowNull: boolean): string | undefined {
  if (value === null || value === undefined) {
    return allowNull ? undefined : '金额请使用最多 12 位小数的非负数字。';
  }
  return validateMoneyInput(value);
}

function validatePositiveQuantity(value: string): string | undefined {
  if (!CANONICAL_QUANTITY.test(value) || value === '0' || /^0\.0+$/.test(value)) {
    return '数量请使用最多 6 位小数的正数。';
  }
  return undefined;
}

export function validatePositiveMoney(value: string, label: string): string | undefined {
  const invalid = validateMoneyInput(value);
  if (invalid || value === '0' || /^0\.0+$/.test(value)) return `${label}请填写大于 0 的金额。`;
  return undefined;
}

function rateIdentity(rate: Pick<FamilyModelPriceRate, 'capability' | 'variant_key' | 'meter'>): string {
  return `${rate.capability}:${rate.variant_key}:${rate.meter}`;
}

export function bindingIdentity(binding: Pick<FamilyModelBindingDraft, 'capability' | 'variant_key'>): string {
  return `${binding.capability}:${binding.variant_key}`;
}

export function defaultUnitQuantity(meter: ModelUsageMeter): string {
  if (meter === 'generated_images') return '1';
  if (meter === 'audio_input_seconds') return '60';
  if (meter === 'tts_characters') return '10000';
  if (meter === 'rerank_requests') return '1000';
  return '1000000';
}

export function normalizeFamilyModelPriceRates(
  bindings: readonly FamilyModelBindingDraft[],
  rates: readonly FamilyModelPriceRate[],
  fxRates?: Record<string, string>,
): FamilyModelPriceRate[] {
  const existing = new Map(rates.map((rate) => [rateIdentity(rate), rate]));
  const existingByBinding = new Map<string, FamilyModelPriceRate>();
  for (const rate of rates) {
    const key = `${rate.capability}:${rate.variant_key}`;
    if (!existingByBinding.has(key)) existingByBinding.set(key, rate);
  }
  return bindings.flatMap((binding) => {
    if (!binding.enabled) return [];
    const siblingRate = existingByBinding.get(bindingIdentity(binding));
    return requiredMetersForBinding(binding).map((meter) => {
      const identity = `${bindingIdentity(binding)}:${meter}`;
      const current = existing.get(identity);
      if (current) {
        const currency = current.source_currency.trim().toUpperCase() || 'CNY';
        const allowNullPrice = isCachedFallbackMeter(current);
        const normalizedQuantity = normalizeCanonicalMoneyValue(current.unit_quantity, true) ?? defaultUnitQuantity(meter);
        const normalizedPrice = normalizeCanonicalMoneyValue(current.unit_price, allowNullPrice);
        const normalizedFx = normalizeCanonicalMoneyValue(current.fx_to_cny, true);
        const resolvedFx = currency === 'CNY'
          ? '1'
          : (normalizedFx ?? resolveFamilyFxRate(fxRates, currency));
        return {
          ...current,
          unit_quantity: normalizedQuantity,
          unit_price: normalizedPrice,
          source_currency: currency,
          fx_to_cny: resolvedFx,
          reported_model_aliases: [...current.reported_model_aliases],
        };
      }
      const requestedModel = binding.requested_model.trim();
      const currency = siblingRate?.source_currency?.trim().toUpperCase() || 'CNY';
      const resolvedFx = currency === 'CNY'
        ? '1'
        : (siblingRate?.fx_to_cny ?? resolveFamilyFxRate(fxRates, currency));
      return {
        capability: binding.capability,
        variant_key: binding.variant_key,
        meter,
        unit_quantity: defaultUnitQuantity(meter),
        unit_price: binding.capability === 'llm' && meter === 'cached_input_tokens' ? null : '0',
        source_currency: currency,
        fx_to_cny: resolvedFx,
        reported_model_aliases: requestedModel ? [requestedModel] : [],
      };
    });
  });
}

export function isBindingPriced(
  binding: FamilyModelBindingDraft,
  rates: readonly FamilyModelPriceRate[],
): boolean {
  if (!binding.enabled) return false;
  const meters = requiredMetersForBinding(binding);
  if (meters.length === 0) return false;
  const bindingRates = rates.filter((candidate) => (
    candidate.capability === binding.capability
    && candidate.variant_key === binding.variant_key
    && meters.includes(candidate.meter)
  ));
  if (bindingRates.some((rate) => validateNullableMoneyInput(rate.unit_price, isCachedFallbackMeter(rate)))) {
    return false;
  }
  if (binding.capability === 'llm') {
    const uncached = bindingRates.find((rate) => rate.meter === 'uncached_input_tokens');
    const output = bindingRates.find((rate) => rate.meter === 'output_tokens');
    return Boolean(
      uncached
      && output
      && uncached.unit_price !== null
      && output.unit_price !== null
      && Number(uncached.unit_price) > 0
      && Number(output.unit_price) > 0,
    );
  }
  return meters.every((meter) => {
    const rate = bindingRates.find((candidate) => candidate.meter === meter);
    return Boolean(
      rate
      && rate.unit_price !== null
      && !validateMoneyInput(rate.unit_price)
      && Number(rate.unit_price) > 0,
    );
  });
}

export function currencySymbol(currency: string): string {
  const code = currency.trim().toUpperCase();
  if (code === 'CNY') return '¥';
  if (code === 'USD') return '$';
  return `${code} `;
}

export function rateUnitShortLabel(rate: Pick<FamilyModelPriceRate, 'meter' | 'unit_quantity'>): string {
  const { meter, unit_quantity: quantity } = rate;
  if (meter === 'generated_images') return quantity === '1' ? '张' : `${quantity}张`;
  if (meter === 'audio_input_seconds') {
    if (quantity === '60') return '分钟';
    if (quantity === '1') return '秒';
    return `${quantity}秒`;
  }
  if (meter === 'tts_characters') {
    if (quantity === '10000') return '万字';
    if (quantity === '1000') return '千字';
    return `${quantity}字`;
  }
  if (meter === 'rerank_requests') {
    if (quantity === '1000') return '千次';
    if (quantity === '1') return '次';
    return `${quantity}次`;
  }
  if (quantity === '1000000') return '百万';
  if (quantity === '1000') return '千';
  return quantity;
}

export function formatBindingPriceChip(
  binding: FamilyModelBindingDraft,
  rates: readonly FamilyModelPriceRate[],
): string {
  if (!binding.enabled) return '未启用';
  const meters = requiredMetersForBinding(binding);
  const bindingRates = rates.filter((candidate) => (
    candidate.capability === binding.capability
    && candidate.variant_key === binding.variant_key
    && meters.includes(candidate.meter)
  ));
  if (!isBindingPriced(binding, rates)) return '未定价';
  const primaryRate = binding.capability === 'llm'
    ? bindingRates.find((rate) => rate.meter === 'uncached_input_tokens')
    : bindingRates[0];
  if (!primaryRate || primaryRate.unit_price === null) return '未定价';
  const sym = currencySymbol(primaryRate.source_currency);
  const compactPrice = String(Number(primaryRate.unit_price));
  const unit = rateUnitShortLabel(primaryRate);
  if (binding.capability === 'llm') {
    return `${sym}${compactPrice}/M`;
  }
  return `${sym}${compactPrice}/${unit}`;
}

/**
 * Checks only client-visible form facts. The server remains the authoritative
 * validator for adapter compatibility, credential state and price checksums.
 */
export function validateFamilyModelPriceRates(
  bindings: readonly FamilyModelBindingDraft[],
  rates: readonly FamilyModelPriceRate[],
  fxRates?: Record<string, string>,
): FamilyModelFormValidation {
  const errors: Record<string, string> = {};
  const expected = new Set<string>();
  for (const binding of bindings) {
    if (!binding.enabled) continue;
    for (const meter of requiredMetersForBinding(binding)) {
      expected.add(`${binding.capability}:${binding.variant_key}:${meter}`);
    }
  }

  const seen = new Set<string>();
  rates.forEach((rate, index) => {
    const identity = rateIdentity(rate);
    if (seen.has(identity)) {
      errors[`price_rates.${index}`] = '同一功能、类型和用量类型的价格重复了。';
    }
    seen.add(identity);
    if (!expected.has(identity)) {
      errors[`price_rates.${index}`] = '这条价格不属于当前启用的模型功能。';
    }
    const quantityError = validatePositiveQuantity(rate.unit_quantity);
    if (quantityError) errors[`price_rates.${index}.unit_quantity`] = quantityError;
    const priceError = validateNullableMoneyInput(rate.unit_price, isCachedFallbackMeter(rate));
    if (priceError) errors[`price_rates.${index}.unit_price`] = priceError;
    if (!/^[A-Z]{3,8}$/.test(rate.source_currency)) {
      errors[`price_rates.${index}.source_currency`] = '币种请使用 3 到 8 位大写字母。';
    } else if (rate.source_currency === 'CNY') {
      if (rate.fx_to_cny !== null) {
        const fxError = validatePositiveMoney(rate.fx_to_cny, '汇率');
        if (fxError) errors[`price_rates.${index}.fx_to_cny`] = fxError;
      }
    } else {
      const effectiveFx = rate.fx_to_cny ?? fxRates?.[rate.source_currency] ?? '';
      const fxError = validatePositiveMoney(effectiveFx, '汇率');
      if (fxError) errors[`price_rates.${index}.fx_to_cny`] = fxError;
    }
  });

  if (fxRates) {
    for (const [currency, fxValue] of Object.entries(fxRates)) {
      const code = currency.trim().toUpperCase();
      if (!code || code === 'CNY') continue;
      const fxError = validatePositiveMoney(fxValue, `${code} 汇率`);
      if (fxError) errors[`fx_rates.${code}`] = fxError;
    }
  }

  return { valid: Object.keys(errors).length === 0, errors };
}

function savedBindings(draft: FamilyModelSettingsDraft): FamilyModelBindingDraft[] {
  return draft.bindings.map((binding) => {
    if (binding.capability !== 'embedding' || binding.variant_key !== 'search' || !draft.active_embedding_binding) {
      return cloneBinding(binding);
    }
    return cloneBinding(draft.active_embedding_binding);
  });
}

/** Converts a local edit state into the only server-accepted non-secret draft. */
export function toSaveDraftPayload(
  draft: FamilyModelSettingsDraft,
  idempotencyKey: string,
  options: { confirmInitialSearchIndex?: boolean } = {},
): SaveFamilyModelConfigDraftPayload {
  const bindings = savedBindings(draft);
  const fxRates = normalizeFamilyModelFxRates(draft.fx_rates, draft.price_rates);
  return {
    base_config_revision_id: draft.base_config_revision_id,
    search_profile_id: draft.search_profile_id,
    bindings,
    price_rates: normalizeFamilyModelPriceRates(bindings, draft.price_rates, fxRates),
    fx_rates: fxRates,
    price_draft: draft.price_draft
      ? {
        ...draft.price_draft,
        fx_rates: draft.price_draft.fx_rates ? { ...draft.price_draft.fx_rates } : undefined,
        rates: draft.price_draft.rates.map((rate) => ({
          ...rate,
          reported_model_aliases: [...rate.reported_model_aliases],
        })),
      }
      : null,
    change_note: draft.change_note,
    base_draft_version_number: draft.base_draft_version_number,
    idempotency_key: idempotencyKey,
    ...(options.confirmInitialSearchIndex ? { confirm_initial_search_index: true } : {}),
  };
}

function safeErrorCode(reason: unknown): string | null {
  if (!reason || typeof reason !== 'object') return null;
  const payload = 'payload' in reason ? (reason as { payload?: unknown }).payload : undefined;
  if (!payload || typeof payload !== 'object') return null;
  const detail = 'detail' in payload ? (payload as { detail?: unknown }).detail : undefined;
  if (!detail || typeof detail !== 'object') return null;
  const code = 'code' in detail ? (detail as { code?: unknown }).code : undefined;
  return typeof code === 'string' ? code : null;
}

const SAFE_ERROR_MESSAGES: Record<string, string> = {
  family_search_initial_confirmation_required: '首次配置搜索模型前需要确认。确认后系统会为家庭内容生成搜索数据并开启搜索；今后更换模型服务、模型或维度时，需要重新生成全部搜索数据。',
  family_search_profile_locked: '搜索设置已生效。请前往“智能搜索”，通过确认流程更换模型服务、模型或维度。',
  family_search_profile_identity_conflict: '这个搜索模型身份之前已经使用过，不能重复创建。请更换模型、维度或服务版本。',
  family_model_settings_version_conflict: '配置已在别处更新，请刷新后继续编辑。',
  family_model_settings_not_configured: '当前家庭还没有可用的模型配置。请先启用功能，并补全模型服务和模型名称。',
  family_model_config_pointer_invalid: '当前配置数据不一致，请刷新后重试；如果仍然失败，需要管理员修复配置。',
  family_model_price_pointer_invalid: '当前价格配置与模型配置不一致，请刷新后重试；如果仍然失败，需要管理员修复配置。',
  family_model_search_profile_pointer_invalid: '当前搜索配置数据不一致，请刷新后重试；如果仍然失败，需要管理员修复配置。',
  family_model_capability_disabled: '当前配置未启用此功能。请先在“功能设置”中启用并补全信息。',
  family_model_provider_disabled: '当前配置使用的服务已停用或已变更。请检查服务状态，修改会自动保存生效。',
  family_model_secret_unavailable: '当前服务的 API 密钥不可用。请修改密钥后重试。',
  family_model_operation_in_progress: '上一次功能测试仍在处理中。请稍候刷新结果，不要重复发起可能计费的请求。',
  family_model_capability_test_ledger_failed: '暂时无法创建模型用量记录，因此没有请求模型。请稍后重试。',
  family_model_capability_test_binding_incomplete: '当前功能信息不完整。请先启用功能，并补全模型服务和模型名称后再测试。',
  family_model_capability_test_transport_failed: '请求模型服务时连接中断，执行结果暂时无法确认。请先查看模型用量记录，不要立即重复测试。',
  family_model_publish_checksum_mismatch: '配置内容已变化，请刷新后重试。',
  family_model_owner_reauthentication_failed: '当前密码不正确，请重新输入后继续。',
  family_model_provider_scope_change_requires_new_profile: '连接范围已变化，请新增服务并重新关联功能。',
  family_model_operation_idempotency_conflict: '本次操作内容已变化，请重新提交。',
  family_model_endpoint_blocked: '服务地址无法使用，请检查后重试。',
  family_model_endpoint_url_invalid: '服务地址格式不正确。请填写以 http://、https://、ws:// 或 wss:// 开头的完整地址。',
  family_model_endpoint_protocol_mismatch: '地址协议与模型服务类型不匹配。普通 API 请使用 HTTP(S)，实时服务请使用 WS(S)。',
  family_model_endpoint_dns_resolution_failed: '无法解析服务地址的域名。请检查域名拼写或 DNS 配置。',
  family_model_endpoint_address_forbidden: '服务地址指向系统禁止访问的本机、链路本地、云元数据或保留网络地址。',
  family_model_endpoint_private_target_not_allowed: '服务地址指向未获许可的私网地址。请联系部署管理员加入私网白名单。',
  family_model_endpoint_insecure_transport_not_allowed: '当前部署不允许公网明文 HTTP/WS。请改用 HTTPS/WSS，或由部署管理员开启不安全传输开关。',
  family_model_provider_protocol_unsupported: '当前模型服务不支持这种地址或验证方式。请检查服务类型、地址和验证方式。',
  family_model_audio_output_format_unsupported: '当前 CosyVoice 播报支持 MP3 和 WAV，请更换音频格式。',
  family_model_max_input_exceeds_context: '最大输入 Token 不能超过上下文窗口长度。',
  family_model_tts_speed_invalid: '播报语速需在 0.5 到 2.0 之间。',
};

/** Never projects provider response bodies, endpoints, headers or stack details into the UI. */
export function safeFamilyModelSettingsError(reason: unknown): string {
  const code = safeErrorCode(reason);
  return (code && SAFE_ERROR_MESSAGES[code]) || '操作未完成，请检查输入后重试。';
}

export function findFamilyModelBinding(
  bindings: readonly FamilyModelBindingDraft[],
  capability: FamilyModelBindingDraft['capability'],
  variantKey: string,
): FamilyModelBindingDraft | undefined {
  return bindings.find((binding) => bindingIdentity(binding) === `${capability}:${variantKey}`);
}
