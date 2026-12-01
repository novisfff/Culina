import type {
  ModelUsageCapability,
  ModelUsageErrorCode,
  ModelUsageFamilyGroupBy,
  ModelUsageMeter,
  ModelUsagePersonalGroupBy,
  ModelUsageScope,
} from '../../api/types/modelUsage';

export const MODEL_USAGE_CAPABILITY_OPTIONS: Record<
  ModelUsageCapability,
  { label: string; description: string }
> = {
  llm: { label: '文本与图片理解', description: '对话、菜谱建议和图片理解' },
  embedding: { label: '智能搜索', description: '让搜索理解食材和菜谱内容' },
  rerank: { label: '搜索排序', description: '调整搜索结果的先后顺序' },
  stt: { label: '语音转文字', description: '把语音记录转换为文字' },
  tts: { label: '文字转语音', description: '把内容转换为语音播报' },
  realtime_audio: { label: '实时语音', description: '进行实时语音交流' },
  image_generation: { label: '图片生成', description: '生成菜谱和食物图片' },
};

export const MODEL_USAGE_CAPABILITY_METERS: Record<
  ModelUsageCapability,
  readonly ModelUsageMeter[]
> = {
  llm: ['input_tokens', 'uncached_input_tokens', 'cached_input_tokens', 'output_tokens', 'total_tokens'],
  embedding: ['embedding_tokens'],
  rerank: ['input_tokens'],
  stt: ['audio_input_seconds', 'audio_input_tokens'],
  tts: ['audio_output_seconds', 'audio_output_tokens', 'tts_characters', 'tts_tokens'],
  realtime_audio: ['audio_input_seconds', 'tts_characters'],
  image_generation: ['generated_images'],
};

export const MODEL_USAGE_METER_OPTIONS: Record<ModelUsageMeter, { label: string }> = {
  input_tokens: { label: '输入 Token' },
  uncached_input_tokens: { label: '未缓存输入 Token' },
  cached_input_tokens: { label: '缓存输入 Token' },
  output_tokens: { label: '输出 Token' },
  total_tokens: { label: '总文本用量' },
  embedding_tokens: { label: '智能搜索用量（Token）' },
  rerank_requests: { label: '排序请求' },
  rerank_documents: { label: '参与排序的内容' },
  audio_input_seconds: { label: '音频输入时长' },
  audio_output_seconds: { label: '音频输出时长' },
  audio_input_tokens: { label: '音频输入 Token' },
  audio_output_tokens: { label: '音频输出 Token' },
  tts_characters: { label: '语音合成字符' },
  tts_tokens: { label: '语音合成 Token' },
  generated_images: { label: '生成图片' },
  request_units: { label: '请求单位' },
};

export const MODEL_USAGE_PERSONAL_GROUP_OPTIONS: ReadonlyArray<{
  value: ModelUsagePersonalGroupBy;
  label: string;
}> = [
  { value: 'capability', label: '按功能' },
  { value: 'meter', label: '按用量类型' },
  { value: 'daily_capability_cost', label: '按日期与功能' },
];

export const MODEL_USAGE_FAMILY_GROUP_OPTIONS: ReadonlyArray<{
  value: ModelUsageFamilyGroupBy;
  label: string;
}> = [
  { value: 'capability', label: '按功能' },
  { value: 'provider_model', label: '按模型服务 / 模型' },
  { value: 'meter', label: '按用量类型' },
  { value: 'subject', label: '按家庭成员' },
  { value: 'daily_capability_cost', label: '按日期与功能' },
];

export function modelUsageGroupOptions(scope: ModelUsageScope) {
  return scope === 'family' ? MODEL_USAGE_FAMILY_GROUP_OPTIONS : MODEL_USAGE_PERSONAL_GROUP_OPTIONS;
}

export const MODEL_USAGE_ERROR_OPTIONS: Record<ModelUsageErrorCode, { title: string; message: string }> = {
  model_usage_budget_exceeded: { title: '本月模型额度已用完', message: '本次没有向模型服务发起请求。' },
  model_usage_capability_limit_exceeded: { title: '这项模型功能已达上限', message: '本次已使用可用的基础方式处理。' },
  model_usage_future_period_not_allowed: { title: '统计周期未开始', message: '请选择当前或已结束的月份。' },
  model_usage_invalid_group_by: { title: '统计方式不可用', message: '请刷新后重新选择统计方式。' },
  model_usage_invalid_period: { title: '统计周期格式不正确', message: '请选择一个有效的月份。' },
  model_usage_ledger_unavailable: { title: '暂时无法确认模型用量', message: '请稍后重试。' },
  model_usage_query_unavailable: { title: '模型用量暂不可用', message: '请稍后刷新再试。' },
};
