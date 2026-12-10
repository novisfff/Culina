import { createContext, useContext, useState, type Dispatch, type PropsWithChildren, type SetStateAction } from 'react';
import type { FamilyModelBindingDraft, FamilyModelProviderProfile } from '../../api/types/modelUsage';
import { DEFAULT_LLM_CONTEXT_WINDOW_TOKENS, DEFAULT_TTS_SPEED } from './familyModelSettingsModel';

export type CapabilityTestState = {
  fingerprint: string;
  requestId: number;
  status: 'running' | 'succeeded' | 'blocked' | 'failed' | 'request-error';
  message: string;
  checkedAt?: string;
  audioPreview?: string;
  detectedEmbeddingDimensions?: number;
};

type TestStates = Record<string, CapabilityTestState>;
const TestContext = createContext<[TestStates, Dispatch<SetStateAction<TestStates>>] | null>(null);

/** Scoped to one family workspace, including section and viewport changes. */
export function CapabilityTestProvider({ children }: PropsWithChildren) {
  const state = useState<TestStates>({});
  return <TestContext.Provider value={state}>{children}</TestContext.Provider>;
}

export function useCapabilityTestState() {
  const shared = useContext(TestContext);
  const local = useState<TestStates>({});
  return shared ?? local;
}

export function capabilityTestFingerprint(binding: FamilyModelBindingDraft, profile?: FamilyModelProviderProfile) {
  let normalizedBinding: Record<string, unknown> = binding as unknown as Record<string, unknown>;
  if (binding.capability === 'llm') {
    const { reasoning_profile: _ignored, ...rest } = binding;
    normalizedBinding = {
      ...rest,
      context_window_tokens: binding.context_window_tokens ?? DEFAULT_LLM_CONTEXT_WINDOW_TOKENS,
      max_input_tokens: binding.max_input_tokens ?? null,
      max_output_tokens: binding.max_output_tokens ?? null,
      supports_reasoning_effort: Boolean(binding.supports_reasoning_effort),
      supports_streaming: binding.supports_streaming ?? true,
      runtime_protocol: binding.runtime_protocol ?? 'chat_completions',
    };
  } else if (binding.capability === 'image_generation') {
    normalizedBinding = {
      ...binding,
      openai_image_api_style: binding.openai_image_api_style ?? 'auto',
    };
  } else if (binding.capability === 'tts') {
    normalizedBinding = {
      ...binding,
      speed: binding.speed ?? DEFAULT_TTS_SPEED,
    };
  } else if (binding.capability === 'embedding') {
    normalizedBinding = {
      ...binding,
      send_dimensions: binding.send_dimensions ?? true,
    };
  } else if (binding.capability === 'rerank') {
    normalizedBinding = {
      ...binding,
      rerank_endpoint_path: binding.rerank_endpoint_path ?? '/rerank',
    };
  }
  return JSON.stringify([normalizedBinding, profile?.profile_version_number, profile?.version_number, profile?.credential.version_number]);
}
