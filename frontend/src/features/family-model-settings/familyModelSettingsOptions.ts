import type {
  FamilyModelAdapterKind,
  FamilyModelCapability,
  FamilyModelDashScopeRegion,
  FamilyModelProviderProfile,
  ModelUsageMeter,
} from '../../api/types/modelUsage';

export const TOTAL_FAMILY_MODEL_CAPABILITIES = 6;

export const FAMILY_MODEL_CAPABILITY_OPTIONS: Record<FamilyModelCapability, {
  label: string;
  description: string;
}> = {
  llm: { label: '对话与图片理解', description: '用于家庭助手、菜谱草稿和图片理解。' },
  image_generation: { label: '图片生成', description: '用于菜谱、食物和家庭图片。' },
  stt: { label: '语音识别', description: '把做菜时的语音转成文字。' },
  tts: { label: '语音播报', description: '朗读步骤和助手回复。' },
  embedding: { label: '智能搜索', description: '让搜索理解家庭里的食材、菜谱等内容。' },
  rerank: { label: '搜索排序', description: '调整家庭搜索结果的先后顺序。' },
};

export const FAMILY_MODEL_SLOT_SHORT_TITLES: Record<string, string> = {
  'llm:primary': '主用对话',
  'llm:fast': '快速对话',
  'image_generation:text': '文生图',
  'image_generation:reference': '参考图生图',
  'stt:default': '语音识别',
  'tts:default': '语音播报',
  'embedding:search': '向量检索',
  'rerank:search': '结果精排',
};

export const FAMILY_MODEL_ADAPTER_OPTIONS: ReadonlyArray<{
  value: FamilyModelAdapterKind;
  label: string;
  description: string;
}> = [
  { value: 'openai_compatible_http', label: 'OpenAI 兼容 HTTP', description: '支持对话、图片、语音和搜索功能。' },
  { value: 'dashscope', label: 'DashScope（通义千问）', description: '统一支持对话、图片和语音功能。只需配置一个 API 密钥。' },
];

export const FAMILY_MODEL_METER_LABELS: Partial<Record<ModelUsageMeter, string>> = {
  uncached_input_tokens: '输入价格',
  cached_input_tokens: '缓存输入',
  output_tokens: '输出价格',
  generated_images: '生成图片',
  audio_input_seconds: '音频输入',
  tts_characters: '语音合成',
  embedding_tokens: '向量检索',
  input_tokens: '精排输入',
  rerank_requests: '精排请求',
};

export const FAMILY_MODEL_VARIANT_LABELS: Record<string, string> = {
  primary: '主用',
  fast: '快速',
  text: '文字生成',
  reference: '参考图',
  search: '搜索',
  default: '默认',
};

export const STT_LANGUAGE_PRESETS: ReadonlyArray<{ value: string; label: string }> = [
  { value: '', label: '自动识别' },
  { value: 'zh', label: '普通话' },
  { value: 'yue', label: '粤语' },
  { value: 'en', label: '英语' },
];

export const EMBEDDING_DIMENSION_PRESETS: readonly number[] = [512, 768, 1024, 1536];

export const OPENAI_IMAGE_API_STYLE_OPTIONS: ReadonlyArray<{
  value: 'auto' | 'gpt_image' | 'legacy_openai';
  label: string;
  description: string;
}> = [
  { value: 'auto', label: '自动识别（推荐）', description: '按模型名称自动切换 GPT Image 与传统 OpenAI 接口。' },
  { value: 'gpt_image', label: 'GPT Image 风格', description: '传递 output_format 与 image[] 参数。' },
  { value: 'legacy_openai', label: '传统 OpenAI / DALL-E / Flux', description: '传递 response_format=b64_json 与单图 image 参数。' },
];

export const RERANK_ENDPOINT_PATH_OPTIONS: ReadonlyArray<{
  value: '/rerank' | '/reranks';
  label: string;
  description: string;
}> = [
  { value: '/rerank', label: '/rerank（默认）', description: 'SiliconFlow、Jina、Cohere 兼容默认路径。' },
  { value: '/reranks', label: '/reranks', description: '部分中转网关使用的复数路径。' },
];

export function familyModelVariantLabel(variantKey: string): string {
  return FAMILY_MODEL_VARIANT_LABELS[variantKey] ?? variantKey;
}

export function familyModelCapabilityLabel(capability: FamilyModelCapability): string {
  return FAMILY_MODEL_CAPABILITY_OPTIONS[capability].label;
}

export function familyModelSlotShortTitle(capability: FamilyModelCapability, variantKey: string): string {
  return FAMILY_MODEL_SLOT_SHORT_TITLES[`${capability}:${variantKey}`]
    ?? `${familyModelCapabilityLabel(capability)} · ${familyModelVariantLabel(variantKey)}`;
}

export const DASHSCOPE_REGION_PRESETS: ReadonlyArray<{
  value: FamilyModelDashScopeRegion;
  label: string;
  apiBaseUrl: string;
  websocketBaseUrl: string;
}> = [
  {
    value: 'cn-beijing',
    label: '中国北京',
    apiBaseUrl: 'https://dashscope.aliyuncs.com/api/v1',
    websocketBaseUrl: 'wss://dashscope.aliyuncs.com/api-ws/v1',
  },
  {
    value: 'intl-singapore',
    label: '国际新加坡',
    apiBaseUrl: 'https://dashscope-intl.aliyuncs.com/api/v1',
    websocketBaseUrl: 'wss://dashscope-intl.aliyuncs.com/api-ws/v1',
  },
  {
    value: 'custom',
    label: '自定义代理',
    apiBaseUrl: '',
    websocketBaseUrl: '',
  },
];

export function deriveDashScopeWebSocketUrl(apiBaseUrl: string): string {
  const trimmed = apiBaseUrl.trim();
  if (!trimmed) return '';
  try {
    const parsed = new URL(trimmed);
    const wsProtocol = parsed.protocol === 'http:' ? 'ws:' : 'wss:';
    const basePath = parsed.pathname.replace(/\/+$/, '');
    let wsPath = '/api-ws/v1';
    if (basePath.endsWith('/api/v1')) {
      wsPath = `${basePath.slice(0, -'/api/v1'.length)}/api-ws/v1`;
    } else if (basePath.endsWith('/compatible-mode/v1')) {
      wsPath = `${basePath.slice(0, -'/compatible-mode/v1'.length)}/api-ws/v1`;
    } else if (basePath.endsWith('/api-ws/v1')) {
      wsPath = basePath;
    } else if (basePath) {
      wsPath = `${basePath}/api-ws/v1`;
    }
    return `${wsProtocol}//${parsed.host}${wsPath}`;
  } catch {
    return '';
  }
}

export function describeDashScopeRegion(apiBaseUrl: string): string {
  const normalized = apiBaseUrl.trim().toLowerCase();
  if (normalized.includes('dashscope-intl.aliyuncs.com')) return '国际新加坡';
  if (normalized.includes('dashscope.aliyuncs.com')) return '中国北京';
  return '自定义代理';
}

export function profileSupportsCapability(
  profile: Pick<FamilyModelProviderProfile, 'adapter_kind' | 'status' | 'archived'>,
  _capability: FamilyModelCapability,
): boolean {
  return !profile.archived && profile.status === 'active';
}
