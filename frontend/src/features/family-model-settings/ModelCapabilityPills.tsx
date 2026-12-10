import type { FamilyModelLlmBindingDraft } from '../../api/types/modelUsage';

export type ModelCapabilityPillsProps = {
  binding: FamilyModelLlmBindingDraft;
  disabled: boolean;
  onChange: (patch: Partial<FamilyModelLlmBindingDraft>) => void;
};

function BrainIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M9.5 2A2.5 2.5 0 0 1 12 4.5v15a2.5 2.5 0 0 1-4.96.44 2.5 2.5 0 0 1-2.96-3.08 3 3 0 0 1-.34-5.58 2.5 2.5 0 0 1 1.32-4.24 2.5 2.5 0 0 1 1.98-3A2.5 2.5 0 0 1 9.5 2Z" />
      <path d="M14.5 2A2.5 2.5 0 0 0 12 4.5v15a2.5 2.5 0 0 0 4.96.44 2.5 2.5 0 0 0 2.96-3.08 3 3 0 0 0 .34-5.58 2.5 2.5 0 0 0-1.32-4.24 2.5 2.5 0 0 0-1.98-3A2.5 2.5 0 0 0 14.5 2Z" />
    </svg>
  );
}

function WrenchIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76Z" />
    </svg>
  );
}

function TextIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <polyline points="4 7 4 4 20 4 20 7" />
      <line x1="9" y1="20" x2="15" y2="20" />
      <line x1="12" y1="4" x2="12" y2="20" />
    </svg>
  );
}

function EyeIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z" />
      <circle cx="12" cy="12" r="3" />
    </svg>
  );
}

function InfoIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <line x1="12" y1="16" x2="12" y2="12" />
      <line x1="12" y1="8" x2="12.01" y2="8" />
    </svg>
  );
}

export function ModelCapabilityPills({ binding, disabled, onChange }: ModelCapabilityPillsProps) {
  const reasoningEnabled = Boolean(binding.supports_reasoning_effort);
  const visionEnabled = Boolean(binding.supports_vision);
  const showFastVisionNotice = binding.variant_key === 'fast' && !visionEnabled;

  return (
    <div className="family-model-settings-cap-section">
      <div className="family-model-settings-card-subhead">
        <h4>能力与输入模态</h4>
      </div>
      <div className="family-model-settings-cap-groups">
        <div className="family-model-settings-cap-group">
          <span className="family-model-settings-cap-group-label">模型能力</span>
          <div className="family-model-settings-cap-pills">
            <button
              type="button"
              className={`family-model-settings-cap-pill ${reasoningEnabled ? 'is-active' : ''}`}
              aria-pressed={reasoningEnabled}
              aria-label="思考强度调节"
              disabled={disabled}
              onClick={() => onChange({
                supports_reasoning_effort: !reasoningEnabled,
                reasoning_profile: !reasoningEnabled ? (binding.reasoning_profile ?? null) : null,
              })}
            >
              <BrainIcon />
              <span>推理</span>
            </button>
            <span
              className="family-model-settings-cap-pill is-locked"
              title="家庭菜谱与库存草稿交互默认依赖工具调用"
            >
              <WrenchIcon />
              <span>工具</span>
              <small>内置</small>
            </span>
          </div>
          <small className="family-model-settings-cap-hint">
            开启推理后，点「测试功能」会自动探测快速 / 标准 / 深度思考档位并保存。
          </small>
        </div>

        <div className="family-model-settings-cap-group">
          <span className="family-model-settings-cap-group-label">输入模态</span>
          <div className="family-model-settings-cap-pills">
            <span className="family-model-settings-cap-pill is-locked">
              <TextIcon />
              <span>文本</span>
            </span>
            <button
              type="button"
              className={`family-model-settings-cap-pill ${visionEnabled ? 'is-active' : ''}`}
              aria-pressed={visionEnabled}
              aria-label="图片理解"
              disabled={disabled}
              onClick={() => onChange({ supports_vision: !visionEnabled })}
            >
              <EyeIcon />
              <span>视觉</span>
            </button>
          </div>
          <small className="family-model-settings-cap-hint">
            模型支持食材、菜谱照片输入时开启视觉。
          </small>
        </div>
      </div>

      {showFastVisionNotice ? (
        <div className="family-model-settings-info-note" role="status">
          <InfoIcon />
          <span>快速模型未开启视觉：成员发送食材或菜谱照片时，系统会自动使用已开启视觉的主用对话模型处理。</span>
        </div>
      ) : null}
    </div>
  );
}
