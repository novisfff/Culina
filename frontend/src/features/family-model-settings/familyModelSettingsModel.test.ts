import { describe, expect, it } from 'vitest';
import type { FamilyModelBindingDraft, FamilyModelConfigDraftPayload, FamilyModelPriceRate } from '../../api/types';
import {
  createEmptyFamilyModelDraft,
  createFamilyModelSettingsDraft,
  normalizeFamilyModelPriceRates,
  safeFamilyModelSettingsError,
  toSaveDraftPayload,
  validateFamilyModelPriceRates,
  validateMoneyInput,
} from './familyModelSettingsModel';

const embeddingBinding: FamilyModelBindingDraft = {
  capability: 'embedding',
  variant_key: 'search',
  enabled: true,
  provider_profile_id: 'profile-1',
  requested_model: 'text-embedding-3-small',
  billing_scheme_key: 'embedding-token-v1',
  dimensions: 1536,
  send_dimensions: true,
};

const embeddingRate: FamilyModelPriceRate = {
  capability: 'embedding',
  variant_key: 'search',
  meter: 'embedding_tokens',
  unit_quantity: '1000',
  unit_price: '0.02',
  source_currency: 'USD',
  fx_to_cny: '7.2',
  reported_model_aliases: [],
};

describe('familyModelSettingsModel', () => {
  it.each(['', '1.', '.5', '-1', 'NaN', '1e3', '0.1234567890123', ' 1'])
    ('rejects a non-canonical money string %s', (value) => {
      expect(validateMoneyInput(value)).toBeDefined();
    });

  it.each(['0', '0.02', '12.345000000000'])('accepts a canonical non-negative money string %s', (value) => {
    expect(validateMoneyInput(value)).toBeUndefined();
  });

  it('creates explicit defaults for every controlled capability variant', () => {
    const draft = createEmptyFamilyModelDraft();
    expect(draft.bindings.map((binding) => `${binding.capability}:${binding.variant_key}`)).toEqual([
      'llm:primary',
      'llm:fast',
      'image_generation:text',
      'image_generation:reference',
      'stt:default',
      'tts:default',
      'embedding:search',
      'rerank:search',
    ]);
    expect(draft.bindings.every((binding) => !binding.enabled)).toBe(true);
  });

  it('hydrates missing canonical variants like llm:fast when loading a legacy server draft', () => {
    const legacyDraft = createEmptyFamilyModelDraft();
    const withoutFast = legacyDraft.bindings
      .filter((binding) => !(binding.capability === 'llm' && binding.variant_key === 'fast'))
      .map((binding) => (binding.capability === 'llm' && binding.variant_key === 'primary'
        ? { ...binding, enabled: true, provider_profile_id: 'profile-1', requested_model: 'gpt-5', max_output_tokens: 40960 }
        : binding));

    const hydrated = createFamilyModelSettingsDraft({
      ...legacyDraft,
      bindings: withoutFast,
    }, 7);

    expect(hydrated.base_draft_version_number).toBe(7);
    expect(hydrated.bindings.slice(0, 2).map((binding) => `${binding.capability}:${binding.variant_key}`)).toEqual([
      'llm:primary',
      'llm:fast',
    ]);
    expect(hydrated.bindings[0]).toMatchObject({
      capability: 'llm',
      variant_key: 'primary',
      enabled: true,
      requested_model: 'gpt-5',
      max_output_tokens: 40960,
    });
    expect(hydrated.bindings[1]).toMatchObject({
      capability: 'llm',
      variant_key: 'fast',
      enabled: false,
      provider_profile_id: null,
      requested_model: '',
    });
  });

  it('treats omitted prices as zero while still rejecting overlapping rates', () => {
    const missing = validateFamilyModelPriceRates([embeddingBinding], []);
    expect(missing.valid).toBe(true);

    const overlap = validateFamilyModelPriceRates([embeddingBinding], [embeddingRate, { ...embeddingRate }]);
    expect(overlap.valid).toBe(false);
    expect(overlap.errors['price_rates.1']).toContain('重复');
  });

  it('normalizes enabled model meters to zero-priced defaults and removes disabled rates', () => {
    const normalized = normalizeFamilyModelPriceRates([embeddingBinding], []);
    expect(normalized).toEqual([{
      capability: 'embedding',
      variant_key: 'search',
      meter: 'embedding_tokens',
      unit_quantity: '1000000',
      unit_price: '0',
      source_currency: 'CNY',
      fx_to_cny: '1',
      reported_model_aliases: ['text-embedding-3-small'],
    }]);

    expect(normalizeFamilyModelPriceRates([{ ...embeddingBinding, enabled: false }], [embeddingRate])).toEqual([]);
  });

  it('keeps the server-owned active search identity unchanged in a normal draft payload', () => {
    const readyDraft: FamilyModelConfigDraftPayload = {
      base_config_revision_id: 'revision-1',
      search_profile_id: 'active-search-1',
      bindings: [embeddingBinding],
      price_rates: [embeddingRate],
      price_draft: null,
      change_note: '更新价格',
    };

    const payload = toSaveDraftPayload({
      ...readyDraft,
      bindings: [{ ...embeddingBinding, requested_model: 'different-model', dimensions: 3072 }],
      active_embedding_binding: embeddingBinding,
      base_draft_version_number: 3,
    }, 'save-draft-1');

    expect(payload.search_profile_id).toBe('active-search-1');
    expect(payload.bindings).toEqual([embeddingBinding]);
    expect(JSON.stringify(payload)).not.toContain('api_key');
  });

  it('projects unknown server failures to a safe recovery message', () => {
    const message = safeFamilyModelSettingsError({
      message: 'https://provider.example/v1 Authorization: Bearer secret-value',
    });
    expect(message).toEqual('操作未完成，请检查输入后重试。');
    expect(message).not.toContain('secret-value');
  });

  it.each([
    [
      'family_model_settings_not_configured',
      '当前家庭还没有可用的模型配置。请先启用功能，并补全模型服务和模型名称。',
    ],
    [
      'family_search_profile_identity_conflict',
      '这个搜索模型身份之前已经使用过，不能重复创建。请更换模型、维度或服务版本。',
    ],
    [
      'family_model_capability_disabled',
      '当前配置未启用此功能。请先在“功能设置”中启用并补全信息。',
    ],
    [
      'family_model_provider_disabled',
      '当前配置使用的服务已停用或已变更。请检查服务状态，修改会自动保存生效。',
    ],
    [
      'family_model_secret_unavailable',
      '当前服务的 API 密钥不可用。请修改密钥后重试。',
    ],
    [
      'family_model_operation_in_progress',
      '上一次功能测试仍在处理中。请稍候刷新结果，不要重复发起可能计费的请求。',
    ],
    [
      'family_model_capability_test_ledger_failed',
      '暂时无法创建模型用量记录，因此没有请求模型。请稍后重试。',
    ],
    [
      'family_model_capability_test_binding_incomplete',
      '当前功能信息不完整。请先启用功能，并补全模型服务和模型名称后再测试。',
    ],
    [
      'family_model_capability_test_transport_failed',
      '请求模型服务时连接中断，执行结果暂时无法确认。请先查看模型用量记录，不要立即重复测试。',
    ],
    [
      'family_model_endpoint_url_invalid',
      '服务地址格式不正确。请填写以 http://、https://、ws:// 或 wss:// 开头的完整地址。',
    ],
    [
      'family_model_endpoint_protocol_mismatch',
      '地址协议与模型服务类型不匹配。普通 API 请使用 HTTP(S)，实时服务请使用 WS(S)。',
    ],
    [
      'family_model_endpoint_dns_resolution_failed',
      '无法解析服务地址的域名。请检查域名拼写或 DNS 配置。',
    ],
    [
      'family_model_endpoint_address_forbidden',
      '服务地址指向系统禁止访问的本机、链路本地、云元数据或保留网络地址。',
    ],
    [
      'family_model_endpoint_private_target_not_allowed',
      '服务地址指向未获许可的私网地址。请联系部署管理员加入私网白名单。',
    ],
    [
      'family_model_endpoint_insecure_transport_not_allowed',
      '当前部署不允许公网明文 HTTP/WS。请改用 HTTPS/WSS，或由部署管理员开启不安全传输开关。',
    ],
    [
      'family_model_provider_protocol_unsupported',
      '当前模型服务不支持这种地址或验证方式。请检查服务类型、地址和验证方式。',
    ],
    [
      'family_model_audio_output_format_unsupported',
      '当前 CosyVoice 播报支持 MP3 和 WAV，请更换音频格式。',
    ],
  ])('maps %s to an actionable safe message', (code, expectedMessage) => {
    expect(safeFamilyModelSettingsError({ payload: { detail: { code } } })).toBe(expectedMessage);
  });
});

it('uses equal output budgets for new primary and fast models without replacing saved values', () => {
  const draft = createEmptyFamilyModelDraft();
  expect(draft.bindings.filter((binding) => binding.capability === 'llm').map((binding) => binding.max_output_tokens))
    .toEqual([32768, 32768]);
  expect(draft.bindings.find((binding) => binding.capability === 'rerank')).toMatchObject({
    top_n: 50,
    rerank_endpoint_path: '/rerank',
  });
  const saved = { ...draft, bindings: draft.bindings.map((binding) => binding.capability === 'llm'
    ? { ...binding, max_output_tokens: 40960 } : binding) };
  expect(createFamilyModelSettingsDraft(saved).bindings[0]).toMatchObject({ max_output_tokens: 40960 });
});

it('supports nullable llm cached input fallback, shared fx_rates, rerank request billing, and strips legacy dead fields', () => {
  const draft = createEmptyFamilyModelDraft();
  draft.bindings = draft.bindings.map((binding) => {
    if (binding.capability === 'llm' && binding.variant_key === 'primary') {
      return {
        ...binding,
        enabled: true,
        provider_profile_id: 'profile-1',
        requested_model: 'gpt-5',
        context_window_tokens: 256000,
        max_input_tokens: 200000,
        max_output_tokens: null,
        supports_streaming: false,
      };
    }
    if (binding.capability === 'rerank') {
      return {
        ...binding,
        enabled: true,
        provider_profile_id: 'profile-1',
        requested_model: 'rerank-v3',
        billing_scheme_key: 'rerank-request-v1',
        rerank_endpoint_path: '/reranks',
      };
    }
    return binding;
  });

  const normalizedRates = normalizeFamilyModelPriceRates(draft.bindings, [
    {
      capability: 'llm',
      variant_key: 'primary',
      meter: 'uncached_input_tokens',
      unit_quantity: '1000000',
      unit_price: '0.44',
      source_currency: 'USD',
      fx_to_cny: null,
      reported_model_aliases: [],
    },
    {
      capability: 'llm',
      variant_key: 'primary',
      meter: 'output_tokens',
      unit_quantity: '1000000',
      unit_price: '2.64',
      source_currency: 'USD',
      fx_to_cny: null,
      reported_model_aliases: [],
    },
  ], { USD: '7.25' });

  const cached = normalizedRates.find((rate) => rate.meter === 'cached_input_tokens');
  expect(cached).toMatchObject({
    unit_price: null,
    source_currency: 'USD',
    fx_to_cny: '7.25',
  });
  const rerankRate = normalizedRates.find((rate) => rate.capability === 'rerank');
  expect(rerankRate).toMatchObject({
    meter: 'rerank_requests',
    unit_quantity: '1000',
  });
  expect(validateFamilyModelPriceRates(draft.bindings, normalizedRates, { USD: '7.25' }).valid).toBe(true);

  const payload = toSaveDraftPayload({
    ...draft,
    price_rates: normalizedRates,
    fx_rates: { USD: '7.25' },
  }, 'save-route-a-1');
  expect(payload.fx_rates).toEqual({ USD: '7.25' });
  const imageText = payload.bindings.find((binding) => binding.capability === 'image_generation' && binding.variant_key === 'text')!;
  expect('image_size' in imageText).toBe(false);
  expect('response_format' in imageText).toBe(false);
  const rerankPayload = payload.bindings.find((binding) => binding.capability === 'rerank')!;
  expect('instruction' in rerankPayload).toBe(false);
});

it('normalizes scientific notation and empty non-cached prices to canonical fixed strings while preserving cached null', () => {
  const draft = createEmptyFamilyModelDraft();
  draft.bindings = draft.bindings.map((binding) => (
    binding.capability === 'llm' && binding.variant_key === 'primary'
      ? {
          ...binding,
          enabled: true,
          provider_profile_id: 'profile-1',
          requested_model: 'qwen-free',
        }
      : binding
  ));

  const normalizedRates = normalizeFamilyModelPriceRates(draft.bindings, [
    {
      capability: 'llm',
      variant_key: 'primary',
      meter: 'uncached_input_tokens',
      unit_quantity: '1E+6',
      unit_price: '0E-12',
      source_currency: 'CNY',
      fx_to_cny: '1.000000',
      reported_model_aliases: [],
    },
    {
      capability: 'llm',
      variant_key: 'primary',
      meter: 'cached_input_tokens',
      unit_quantity: '1E+6',
      unit_price: null,
      source_currency: 'CNY',
      fx_to_cny: '1',
      reported_model_aliases: [],
    },
    {
      capability: 'llm',
      variant_key: 'primary',
      meter: 'output_tokens',
      unit_quantity: '1E+6',
      unit_price: '',
      source_currency: 'CNY',
      fx_to_cny: '1',
      reported_model_aliases: [],
    },
  ], {});

  expect(normalizedRates.find((rate) => rate.meter === 'uncached_input_tokens')).toMatchObject({
    unit_quantity: '1000000',
    unit_price: '0',
    fx_to_cny: '1',
  });
  expect(normalizedRates.find((rate) => rate.meter === 'cached_input_tokens')).toMatchObject({
    unit_quantity: '1000000',
    unit_price: null,
  });
  expect(normalizedRates.find((rate) => rate.meter === 'output_tokens')).toMatchObject({
    unit_quantity: '1000000',
    unit_price: '0',
  });
  expect(validateFamilyModelPriceRates(draft.bindings, normalizedRates, {}).valid).toBe(true);

  const payload = toSaveDraftPayload({
    ...draft,
    price_rates: normalizedRates,
  }, 'save-zero-price-1');
  expect(payload.price_rates.find((rate) => rate.meter === 'uncached_input_tokens')?.unit_price).toBe('0');
  expect(payload.price_rates.find((rate) => rate.meter === 'output_tokens')?.unit_price).toBe('0');
  expect(payload.price_rates.find((rate) => rate.meter === 'cached_input_tokens')?.unit_price).toBeNull();
});
