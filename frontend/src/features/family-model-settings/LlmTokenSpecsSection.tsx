import { useState } from 'react';
import type { FamilyModelLlmBindingDraft } from '../../api/types/modelUsage';
import {
  DEFAULT_LLM_CONTEXT_WINDOW_TOKENS,
  DEFAULT_LLM_OUTPUT_TOKENS,
  MAX_LLM_CONTEXT_WINDOW_TOKENS,
  MAX_LLM_OUTPUT_TOKENS,
  MIN_LLM_CONTEXT_WINDOW_TOKENS,
  MIN_LLM_INPUT_TOKENS,
} from './familyModelSettingsModel';
import { ModelIntegerField } from './ModelIntegerField';

export type LlmTokenSpecsSectionProps = {
  binding: FamilyModelLlmBindingDraft;
  disabled: boolean;
  onChange: (patch: Partial<FamilyModelLlmBindingDraft>) => void;
  onValidityChange: (valid: boolean) => void;
};

export function LlmTokenSpecsSection({
  binding,
  disabled,
  onChange,
  onValidityChange,
}: LlmTokenSpecsSectionProps) {
  const [validity, setValidity] = useState({ context: true, input: true, output: true });
  const contextWindow = binding.context_window_tokens ?? DEFAULT_LLM_CONTEXT_WINDOW_TOKENS;
  const maxInput = binding.max_input_tokens ?? null;
  const maxOutput = binding.max_output_tokens ?? null;

  function reportFieldValidity(field: keyof typeof validity, valid: boolean) {
    setValidity((current) => {
      const next = { ...current, [field]: valid };
      onValidityChange(next.context && next.input && next.output);
      return next;
    });
  }

  return (
    <div className="family-model-settings-token-section">
      <div className="family-model-settings-card-subhead">
        <h4>上下文与长度限制</h4>
      </div>
      <div className="family-model-settings-token-grid">
        <ModelIntegerField
          label="上下文窗口"
          value={contextWindow}
          min={MIN_LLM_CONTEXT_WINDOW_TOKENS}
          max={MAX_LLM_CONTEXT_WINDOW_TOKENS}
          disabled={disabled}
          hint="控制长对话自动摘要阈值，默认 128000。"
          onChange={(value) => {
            const clampedInput = maxInput !== null && maxInput > value ? value : maxInput;
            onChange({
              context_window_tokens: value,
              ...(clampedInput !== maxInput ? { max_input_tokens: clampedInput } : {}),
            });
          }}
          onValidityChange={(valid) => reportFieldValidity('context', valid)}
        />
        <ModelIntegerField
          label="最大输入 Token"
          value={maxInput}
          min={MIN_LLM_INPUT_TOKENS}
          max={contextWindow}
          placeholder="留空按窗口估算"
          allowEmpty
          disabled={disabled}
          hint="可选，须不超过上下文窗口。"
          onChange={(value) => onChange({ max_input_tokens: value })}
          onValidityChange={(valid) => reportFieldValidity('input', valid)}
        />
        <ModelIntegerField
          label="最大输出 Token"
          value={maxOutput}
          min={1}
          max={MAX_LLM_OUTPUT_TOKENS}
          placeholder="留空遵循模型默认"
          allowEmpty
          disabled={disabled}
          hint={`默认 ${DEFAULT_LLM_OUTPUT_TOKENS}，最高 ${MAX_LLM_OUTPUT_TOKENS}；留空由服务商决定。`}
          onChange={(value) => onChange({ max_output_tokens: value })}
          onValidityChange={(valid) => reportFieldValidity('output', valid)}
        />
      </div>
    </div>
  );
}
