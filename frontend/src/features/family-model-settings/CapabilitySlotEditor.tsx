import { formatDateTime } from '../../lib/ui';
import { ComboboxField, DropdownSelect, StatusBadge } from '../../components/ui-kit';
import type {
  FamilyModelBindingDraft,
  FamilyModelLlmReasoningProfile,
  FamilyModelProviderProfile,
} from '../../api/types/modelUsage';
import type { CapabilityTestState } from './CapabilityTestState';
import {
  DEFAULT_RERANK_CANDIDATES,
  type FamilyModelSettingsDraft,
} from './familyModelSettingsModel';
import {
  EMBEDDING_DIMENSION_PRESETS,
  FAMILY_MODEL_ADAPTER_OPTIONS,
  FAMILY_MODEL_CAPABILITY_OPTIONS,
  familyModelSlotShortTitle,
  OPENAI_IMAGE_API_STYLE_OPTIONS,
  profileSupportsCapability,
  RERANK_ENDPOINT_PATH_OPTIONS,
} from './familyModelSettingsOptions';
import { InlineModelPricingCard } from './InlineModelPricingCard';
import { LlmTokenSpecsSection } from './LlmTokenSpecsSection';
import { ModelAudioOptions } from './ModelAudioOptions';
import { ModelBooleanField } from './ModelBooleanField';
import { ModelCapabilityPills } from './ModelCapabilityPills';
import { ModelIntegerField } from './ModelIntegerField';

export type ModelDiscoveryState =
  | { status: 'loading'; models: string[] }
  | { status: 'ready'; models: string[] }
  | { status: 'not_supported'; models: string[] }
  | { status: 'error'; models: string[] };

export type CapabilitySlotEditorProps = {
  draft: FamilyModelSettingsDraft;
  binding: FamilyModelBindingDraft;
  bindingIndex: number;
  profiles: FamilyModelProviderProfile[];
  busy: boolean;
  testBusy?: boolean;
  scope?: 'general' | 'search';
  embeddingLocked: boolean;
  testBlocked: boolean;
  invalidField: boolean;
  capabilityTest?: CapabilityTestState;
  testOutdated: boolean;
  discoveryState?: ModelDiscoveryState;
  onPatchBinding: (index: number, binding: FamilyModelBindingDraft, patch: Partial<FamilyModelBindingDraft>) => void;
  onDraftChange: (draft: FamilyModelSettingsDraft) => void;
  onDiscoverModels: (profileId: string) => void;
  onRunTest: (binding: FamilyModelBindingDraft) => void;
  onValidityChange: (valid: boolean) => void;
};

function formatEffortLabel(effort: string | null | undefined): string {
  if (
    effort === 'none'
    || effort === 'no_think'
    || effort === 'dashscope_off'
    || effort === 'enable_thinking_false'
  ) {
    return '关闭思考';
  }
  if (effort === 'dashscope_on') return '开启思考';
  return effort || '默认';
}

function summarizePersistedReasoningProfile(profile: FamilyModelLlmReasoningProfile): string {
  if (!profile.supported) {
    return '已探测：当前模型不支持思考强度调节，对话将按常规模式运行。';
  }
  const labels: string[] = [];
  for (const effort of [profile.fast_effort, profile.standard_effort, profile.deep_effort]) {
    if (!effort) continue;
    const label = formatEffortLabel(effort);
    if (!labels.length || labels[labels.length - 1] !== label) {
      labels.push(label);
    }
  }
  const tierSummary = labels.length > 0 ? labels.join(' / ') : '默认';
  const suffix = profile.returns_reasoning_text
    ? '支持展示思考过程'
    : '未返回可读思考文本，仅显示思考状态';
  return `已探测思考档位：${tierSummary}（${suffix}）。`;
}

function bindingDescription(binding: FamilyModelBindingDraft): string {
  if (binding.capability === 'llm') {
    if (binding.variant_key === 'fast') {
      return '可选低延迟/低成本模型，优先用于做菜页快捷问答与长对话后台摘要；未启用或不可用时自动回落到主用模型。';
    }
    return '处理家庭助手主对话、菜谱草稿与图片理解。';
  }
  if (binding.capability === 'image_generation') {
    return binding.variant_key === 'reference'
      ? '结合已有照片和文字要求生成图片。'
      : '根据文字描述生成菜谱、食物和家庭图片。';
  }
  if (binding.capability === 'embedding') {
    return '将家庭菜谱、食物和餐食语义向量化，支持口语化模糊搜索。';
  }
  if (binding.capability === 'rerank') {
    return '对召回结果按家庭饮食意图重排，内置中餐语义排序指令。';
  }
  return FAMILY_MODEL_CAPABILITY_OPTIONS[binding.capability].description;
}

function bindingCanRunDraftTest(binding: FamilyModelBindingDraft): boolean {
  return binding.enabled
    && Boolean(binding.provider_profile_id)
    && binding.requested_model.trim().length > 0;
}

export function CapabilitySlotEditor(props: CapabilitySlotEditorProps) {
  const { binding, bindingIndex, draft, capabilityTest, testOutdated, embeddingLocked, testBlocked } = props;
  const compatibleProfiles = props.profiles.filter((profile) => profileSupportsCapability(profile, binding.capability));
  const selectedProfile = props.profiles.find((item) => item.id === binding.provider_profile_id);
  const serviceAvailable = compatibleProfiles.some((item) => item.id === binding.provider_profile_id);
  const configurationIssue = !binding.provider_profile_id
    ? compatibleProfiles.length ? '请选择模型服务。' : '暂无兼容服务，请先在“模型服务”中添加或启用服务。'
    : !serviceAvailable
      ? '当前服务不可用，请重新选择模型服务。'
      : !binding.requested_model.trim()
        ? '请选择或输入模型名称。'
        : null;
  const canRunDraftTest = bindingCanRunDraftTest(binding)
    && serviceAvailable
    && !configurationIssue
    && !testBlocked
    && !embeddingLocked
    && !props.invalidField;
  const primary = draft.bindings.find((item) => item.capability === 'llm' && item.variant_key === 'primary');
  const slotTitle = familyModelSlotShortTitle(binding.capability, binding.variant_key);
  const isOptionalSlot = (binding.capability === 'llm' && binding.variant_key === 'fast')
    || binding.capability === 'rerank'
    || (binding.capability === 'image_generation' && binding.variant_key === 'reference');
  const isDashscope = selectedProfile?.adapter_kind === 'dashscope';
  const pricingTitle = binding.capability === 'embedding'
    ? '向量模型计价'
    : binding.capability === 'rerank'
      ? '精排模型计价'
      : '用量计价';

  return (
    <div className="family-model-settings-slot-cards" data-slot-key={`${binding.capability}:${binding.variant_key}`}>
      {/* Card 1: Connection, Model Binding & Probe */}
      <section className="family-model-settings-sibling-card family-model-settings-slot-connection-card">
        <div className="family-model-settings-slot-card-head">
          <div className="family-model-settings-slot-card-head-copy">
            <div className="family-model-settings-slot-card-title-row">
              <h3>{slotTitle}</h3>
              {isOptionalSlot ? <span className="family-model-settings-optional-tag">可选</span> : null}
              <StatusBadge
                tone={configurationIssue
                  ? (binding.enabled ? 'warning' : 'neutral')
                  : capabilityTest?.status === 'succeeded'
                    ? 'success'
                    : capabilityTest?.status === 'failed' || capabilityTest?.status === 'request-error'
                      ? 'danger'
                      : 'neutral'}
                size="compact"
              >
                {configurationIssue
                  ? (binding.enabled ? '待完善' : '未配置')
                  : capabilityTest?.status === 'succeeded'
                    ? '测试通过'
                    : capabilityTest?.status === 'running'
                      ? '测试中'
                      : capabilityTest?.status === 'blocked'
                        ? '用量受限'
                        : capabilityTest
                          ? '测试失败'
                          : testOutdated
                            ? '需重新测试'
                            : '尚未测试'}
              </StatusBadge>
            </div>
            <p>{bindingDescription(binding)}</p>
          </div>
          <label className="family-model-settings-switch">
            <input
              type="checkbox"
              checked={binding.enabled}
              disabled={props.busy || embeddingLocked}
              onChange={(event) => props.onPatchBinding(bindingIndex, binding, { enabled: event.target.checked })}
            />
            <span className="family-model-settings-switch-track" aria-hidden="true" />
            <span>{binding.enabled ? '已启用' : '未启用'}</span>
          </label>
        </div>

        {embeddingLocked ? (
          <p className="family-model-settings-readonly-note">
            搜索设置已生效。更换模型服务、模型或维度时，请通过上方的「更换搜索模型」流程安全重建。
          </p>
        ) : null}

        {binding.capability === 'llm' && binding.variant_key === 'fast' ? (
          !binding.enabled ? (
            <p className="family-model-settings-readonly-note">
              未启用时，做菜页快捷问答与跨轮对话摘要会自动回落到主用模型，无需额外配置。
            </p>
          ) : !primary?.enabled ? (
            <p className="family-model-settings-binding-notice" role="status">
              当前尚未启用主用模型。请同时启用主用模型后家庭 AI 对话才会就绪；你可以先在此独立测试快速模型。
            </p>
          ) : (
            <p className="family-model-settings-readonly-note">
              快速模型可独立选择服务商与请求协议；若该服务暂时不可用，运行时会自动回落到主用模型。
            </p>
          )
        ) : null}

        {configurationIssue ? (
          <p className="family-model-settings-binding-notice" role="status">{configurationIssue}</p>
        ) : null}

        <div className="family-model-settings-form-grid">
          <div className="family-model-settings-field">
            <span>模型服务</span>
            <DropdownSelect
              ariaLabel="模型服务选项"
              triggerAriaLabel="模型服务"
              placeholder="选择兼容服务"
              value={binding.provider_profile_id ?? ''}
              options={compatibleProfiles.map((profile) => ({
                value: profile.id,
                label: profile.display_name,
                description: FAMILY_MODEL_ADAPTER_OPTIONS.find((option) => option.value === profile.adapter_kind)?.label
                  ?? profile.adapter_kind,
              }))}
              clearOption={{
                value: '',
                label: '选择兼容服务',
                description: '先选择服务，再自动读取可用模型。',
              }}
              disabled={props.busy || embeddingLocked}
              className="family-model-settings-dropdown"
              onChange={(value) => props.onPatchBinding(bindingIndex, binding, {
                provider_profile_id: value || null,
                ...(binding.capability === 'llm' && props.profiles.find((item) => item.id === value)?.adapter_kind === 'dashscope'
                  ? { runtime_protocol: 'chat_completions' as const }
                  : {}),
              })}
            />
          </div>

          <div className="family-model-settings-field">
            <span>模型名称</span>
            <ComboboxField
              ariaLabel="模型名称"
              value={binding.requested_model}
              options={(binding.provider_profile_id ? props.discoveryState?.models ?? [] : [])
                .map((model) => ({ value: model, label: model }))}
              allowCustom
              disabled={props.busy || embeddingLocked}
              placeholder={binding.provider_profile_id ? '选择或输入模型名称' : '请先选择模型服务'}
              onChange={(value) => props.onPatchBinding(bindingIndex, binding, { requested_model: String(value) })}
            />
            {binding.provider_profile_id && serviceAvailable ? (
              <div
                className={`family-model-settings-model-discovery is-${props.discoveryState?.status ?? 'loading'}`}
                role="status"
              >
                <span>
                  {props.discoveryState?.status === 'ready'
                    ? props.discoveryState.models.length > 0
                      ? `已读取 ${props.discoveryState.models.length} 个模型，也可手动输入。`
                      : '服务连接正常，但未返回模型列表，请手动输入模型名称。'
                    : props.discoveryState?.status === 'not_supported'
                      ? '此服务不支持自动读取模型列表，请手动输入模型名称。'
                      : props.discoveryState?.status === 'error'
                        ? '自动读取模型列表失败，仍可手动输入。'
                        : '正在自动读取模型列表…'}
                </span>
                {props.discoveryState?.status === 'error' ? (
                  <button
                    type="button"
                    className="tertiary-button"
                    disabled={props.busy}
                    onClick={() => props.onDiscoverModels(binding.provider_profile_id as string)}
                  >
                    重新读取
                  </button>
                ) : null}
              </div>
            ) : (
              <div className="family-model-settings-model-discovery" role="status">
                <span>选择服务后会自动读取模型列表，也可以直接手动输入。</span>
              </div>
            )}
          </div>
        </div>

        {capabilityTest?.status === 'succeeded' && capabilityTest.audioPreview ? (
          <audio
            className="family-model-settings-audio-preview"
            controls
            preload="none"
            src={capabilityTest.audioPreview}
            aria-label="测试音色试听"
          />
        ) : null}

        <div className="family-model-settings-binding-test">
          <div className="family-model-settings-binding-test-copy">
            <strong>功能测试</strong>
            <p>
              {!binding.enabled
                ? '启用并补全配置后可测试。'
                : testOutdated
                  ? '配置已变更，请重新测试。测试可能产生模型费用。'
                  : '启用不代表测试通过。测试会发送真实请求，可能产生模型费用。'}
            </p>
            {capabilityTest && capabilityTest.status !== 'running' ? (
              <span className={`family-model-settings-test-detail is-${capabilityTest.status}`} role="status" aria-label="能力测试状态">
                {capabilityTest.message}
              </span>
            ) : binding.capability === 'llm' && binding.supports_reasoning_effort ? (
              <span className="family-model-settings-save-note" role="status">
                {binding.reasoning_profile
                  ? summarizePersistedReasoningProfile(binding.reasoning_profile)
                  : '尚未探测思考档位；请点击右侧“测试功能”自动识别并保存。'}
              </span>
            ) : null}
            {binding.capability === 'embedding'
              && !embeddingLocked
              && capabilityTest?.detectedEmbeddingDimensions
              && capabilityTest.detectedEmbeddingDimensions !== binding.dimensions ? (
                <button
                  type="button"
                  className="tertiary-button family-model-settings-adopt-dim-btn"
                  disabled={props.busy}
                  onClick={() => props.onPatchBinding(bindingIndex, binding, {
                    dimensions: capabilityTest.detectedEmbeddingDimensions,
                  })}
                >
                  采用实测维度（{capabilityTest.detectedEmbeddingDimensions} 维）
                </button>
              ) : null}
            {capabilityTest?.checkedAt ? (
              <span className="family-model-settings-save-note">
                最近测试：{formatDateTime(capabilityTest.checkedAt)}
              </span>
            ) : null}
          </div>
          <button
            className={`ghost-button family-model-settings-test-button ${capabilityTest ? `is-${capabilityTest.status}` : ''}`}
            type="button"
            title={testBlocked
              ? '请先确认搜索模型并开启智能搜索。'
              : embeddingLocked
                ? '当前搜索模型已生效，请在“智能搜索”中通过更换模型流程测试候选配置。'
                : !canRunDraftTest
                  ? '请先启用功能，并补全模型服务和模型名称。'
                  : capabilityTest?.message}
            aria-busy={capabilityTest?.status === 'running'}
            disabled={props.busy || props.testBusy || !canRunDraftTest || capabilityTest?.status === 'running'}
            onClick={() => props.onRunTest(binding)}
          >
            {capabilityTest?.status === 'running' ? (
              <span className="family-model-settings-test-spinner" aria-hidden="true" />
            ) : null}
            {capabilityTest?.status === 'succeeded' ? (
              <svg className="family-model-settings-test-result-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="m5 12 4 4 10-10" />
              </svg>
            ) : null}
            {capabilityTest?.status === 'running'
              ? '正在测试'
              : capabilityTest?.status === 'succeeded'
                ? '测试成功'
                : capabilityTest?.status === 'blocked'
                  ? '用量受限，重试'
                  : capabilityTest?.status === 'failed' || capabilityTest?.status === 'request-error'
                    ? '测试失败，重试'
                    : binding.capability === 'embedding'
                      ? '探测实测维度'
                      : '测试功能'}
          </button>
        </div>
      </section>

      {/* Card 2: Capability Specs & Parameters */}
      <section className="family-model-settings-sibling-card family-model-settings-slot-specs-card">
        {binding.capability === 'llm' ? (
          <>
            <ModelCapabilityPills
              binding={binding}
              disabled={props.busy}
              onChange={(patch) => props.onPatchBinding(bindingIndex, binding, patch)}
            />

            <div className="family-model-settings-card-divider" />

            <LlmTokenSpecsSection
              binding={binding}
              disabled={props.busy}
              onChange={(patch) => props.onPatchBinding(bindingIndex, binding, patch)}
              onValidityChange={props.onValidityChange}
            />

            <details className="family-model-settings-binding-advanced">
              <summary>
                <span>高级设置</span>
                <span className="family-model-settings-advanced-summary-note">请求协议、流式输出与提示词缓存</span>
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
                  <path d="m9 5 7 7-7 7" />
                </svg>
              </summary>
              <div className="family-model-settings-form-grid family-model-settings-advanced-fields">
                {!isDashscope ? (
                  <div className="family-model-settings-field">
                    <span>请求协议</span>
                    <DropdownSelect
                      ariaLabel="请求协议选项"
                      triggerAriaLabel="请求协议"
                      placeholder="选择请求协议"
                      className="family-model-settings-dropdown"
                      value={binding.runtime_protocol ?? 'chat_completions'}
                      disabled={props.busy}
                      options={[
                        { value: 'chat_completions', label: 'Chat Completions' },
                        { value: 'responses', label: 'Responses' },
                      ]}
                      onChange={(value) => props.onPatchBinding(bindingIndex, binding, {
                        runtime_protocol: value as 'chat_completions' | 'responses',
                      })}
                    />
                    <small>与模型服务支持的接口协议保持一致。</small>
                  </div>
                ) : null}

                <ModelBooleanField
                  label="支持增量文本输出"
                  hint="开启后逐字流式返回；如所选模型不支持流式响应，可关闭改用非流式兼容模式。"
                  checked={binding.supports_streaming ?? true}
                  disabled={props.busy}
                  onChange={(checked) => props.onPatchBinding(bindingIndex, binding, { supports_streaming: checked })}
                />

                <ModelBooleanField
                  label="提示词缓存"
                  hint={isDashscope
                    ? '百炼服务商使用平台隐式缓存，不再下发 OpenAI 专属缓存键。'
                    : '发送缓存标识，是否命中由服务决定。'}
                  checked={binding.prompt_cache_enabled}
                  disabled={props.busy}
                  onChange={(checked) => props.onPatchBinding(bindingIndex, binding, { prompt_cache_enabled: checked })}
                />
              </div>
            </details>
          </>
        ) : null}

        {binding.capability === 'image_generation' ? (
          <>
            <div className="family-model-settings-card-subhead">
              <h4>画面与协议</h4>
            </div>
            <p className="family-model-settings-readonly-note">
              图片尺寸跟随用途自动选择（4:3 家庭菜谱与食物成品构图），生成结果由系统统一保存至家庭相册，无需手动设置分辨率或返回格式。
            </p>
            {!isDashscope ? (
              <details className="family-model-settings-binding-advanced">
                <summary>
                  <span>高级设置</span>
                  <span className="family-model-settings-advanced-summary-note">OpenAI 兼容生图接口风格</span>
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
                    <path d="m9 5 7 7-7 7" />
                  </svg>
                </summary>
                <div className="family-model-settings-advanced-fields">
                  <div className="family-model-settings-field">
                    <span>生图接口风格</span>
                    <DropdownSelect
                      ariaLabel="生图接口风格选项"
                      triggerAriaLabel="生图接口风格"
                      placeholder="自动识别（推荐）"
                      className="family-model-settings-dropdown"
                      value={binding.openai_image_api_style ?? 'auto'}
                      disabled={props.busy}
                      options={OPENAI_IMAGE_API_STYLE_OPTIONS.map((option) => ({
                        value: option.value,
                        label: option.label,
                        description: option.description,
                      }))}
                      onChange={(value) => props.onPatchBinding(bindingIndex, binding, {
                        openai_image_api_style: value as 'auto' | 'gpt_image' | 'legacy_openai',
                      })}
                    />
                    <small>兼容 GPT Image、DALL-E 3、Flux、CogView 等 OpenAI 兼容图片网关。</small>
                  </div>
                </div>
              </details>
            ) : null}
          </>
        ) : null}

        {binding.capability === 'stt' || binding.capability === 'tts' ? (
          <>
            <div className="family-model-settings-card-subhead">
              <h4>{binding.capability === 'stt' ? '识别偏好' : '播报效果'}</h4>
            </div>
            <ModelAudioOptions
              key={`${binding.capability}:${binding.variant_key}:${binding.provider_profile_id}`}
              binding={binding}
              dashscope={isDashscope}
              disabled={props.busy}
              onChange={(patch) => props.onPatchBinding(bindingIndex, binding, patch)}
              onValidityChange={props.onValidityChange}
            />
          </>
        ) : null}

        {binding.capability === 'embedding' ? (
          <>
            <div className="family-model-settings-card-subhead">
              <h4>向量维度与兼容选项</h4>
            </div>
            <div className="family-model-settings-field">
              <span>常用维度快捷预设</span>
              <div className="family-model-settings-cap-pills" role="group" aria-label="常用向量维度">
                {EMBEDDING_DIMENSION_PRESETS.map((dim) => {
                  const active = binding.dimensions === dim;
                  return (
                    <button
                      key={dim}
                      type="button"
                      className={`family-model-settings-cap-pill ${active ? 'is-active' : ''}`}
                      aria-pressed={active}
                      disabled={props.busy || embeddingLocked}
                      onClick={() => props.onPatchBinding(bindingIndex, binding, { dimensions: dim })}
                    >
                      {dim} 维
                    </button>
                  );
                })}
              </div>
            </div>
            <div className="family-model-settings-form-grid">
              <ModelIntegerField
                label="模型维度"
                value={binding.dimensions}
                max={65536}
                disabled={props.busy || embeddingLocked}
                hint="维度必须与模型实际输出一致，不是越大越好；测试会核对返回维度。"
                onChange={(value) => props.onPatchBinding(bindingIndex, binding, { dimensions: value })}
                onValidityChange={props.onValidityChange}
              />
              <ModelBooleanField
                label="请求时显式传递 dimensions 参数"
                hint="本地 Ollama 或固定维度 BGE 模型不支持该参数时可关闭。"
                checked={binding.send_dimensions ?? true}
                disabled={props.busy || embeddingLocked}
                onChange={(checked) => props.onPatchBinding(bindingIndex, binding, { send_dimensions: checked })}
              />
            </div>
          </>
        ) : null}

        {binding.capability === 'rerank' ? (
          <>
            <div className="family-model-settings-card-subhead">
              <h4>精排参数</h4>
            </div>
            <div className="family-model-settings-form-grid">
              <ModelIntegerField
                label="参与排序的候选条数"
                value={binding.top_n}
                max={200}
                disabled={props.busy}
                hint={`默认 ${DEFAULT_RERANK_CANDIDATES} 条；增加候选可扩大排序范围，也会增加用量和等待时间。`}
                onChange={(value) => props.onPatchBinding(bindingIndex, binding, { top_n: value })}
                onValidityChange={props.onValidityChange}
              />
              {!isDashscope ? (
                <div className="family-model-settings-field">
                  <span>OpenAI 兼容路径</span>
                  <DropdownSelect
                    ariaLabel="精排接口路径选项"
                    triggerAriaLabel="精排接口路径"
                    placeholder="/rerank（默认）"
                    className="family-model-settings-dropdown"
                    value={binding.rerank_endpoint_path ?? '/rerank'}
                    disabled={props.busy}
                    options={RERANK_ENDPOINT_PATH_OPTIONS.map((option) => ({
                      value: option.value,
                      label: option.label,
                      description: option.description,
                    }))}
                    onChange={(value) => props.onPatchBinding(bindingIndex, binding, {
                      rerank_endpoint_path: value as '/rerank' | '/reranks',
                    })}
                  />
                  <small>适配不同兼容网关的精排路径（/rerank 或 /reranks）。</small>
                </div>
              ) : null}
            </div>
            <p className="family-model-settings-readonly-note">
              系统已内置面向中国家庭菜谱与食材场景的精排指令，并自动适配百炼 qwen3-rerank 与兼容接口。
            </p>
          </>
        ) : null}
      </section>

      {/* Card 3: Inline Flat Pricing */}
      <InlineModelPricingCard
        draft={draft}
        binding={binding}
        disabled={props.busy}
        onDraftChange={props.onDraftChange}
        title={pricingTitle}
      />
    </div>
  );
}
