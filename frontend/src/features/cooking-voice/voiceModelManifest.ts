import type {
  CookingVoiceSensitivity,
  VoiceModelFileRole,
  VoiceModelManifest,
  VoiceModelManifestFile,
} from './types';

export const VOICE_MODEL_VERSION = 'v1';
export const VOICE_MODEL_CACHE_PREFIX = 'culina-voice-models-';
export const VOICE_MODEL_MANIFEST_URL = `/voice-models/${VOICE_MODEL_VERSION}/manifest.json`;
export const VOICE_WORKLET_URL = '/worklets/cooking-voice-capture.worklet.js';
export const VOICE_WORKLET_PROCESSOR_NAME = 'culina-cooking-voice-capture';

export const REQUIRED_MODEL_ROLES: readonly VoiceModelFileRole[] = [
  'wasm_glue',
  'wasm_binary',
  'kws_encoder',
  'kws_decoder',
  'kws_joiner',
  'kws_tokens',
  'kws_keywords',
  'vad_model',
];

const VALID_ROLES = new Set<string>(REQUIRED_MODEL_ROLES);
const SHA256_HEX_PATTERN = /^[a-f0-9]{64}$/i;
const SAFE_MODEL_PATH_PATTERN = /^\/voice-models\/v[0-9]+\/[A-Za-z0-9._-]+$/;

export type SensitivityPresetConfig = {
  keywordsScore: number;
  keywordsThreshold: number;
  vadThreshold: number;
  vadMinSpeechDurationSec: number;
  vadMinSilenceDurationSec: number;
  vadHangoverMs: number;
  followupMinSpeechMs: number;
};

export const COOKING_VOICE_SENSITIVITY_PRESETS: Record<CookingVoiceSensitivity, SensitivityPresetConfig> = {
  standard: {
    keywordsScore: 1.5,
    keywordsThreshold: 0.25,
    vadThreshold: 0.5,
    vadMinSpeechDurationSec: 0.16,
    vadMinSilenceDurationSec: 0.5,
    vadHangoverMs: 650,
    followupMinSpeechMs: 250,
  },
  noisy_kitchen: {
    keywordsScore: 1.5,
    keywordsThreshold: 0.35,
    vadThreshold: 0.65,
    vadMinSpeechDurationSec: 0.24,
    vadMinSilenceDurationSec: 0.55,
    vadHangoverMs: 650,
    followupMinSpeechMs: 300,
  },
};

export function isSafeVoiceModelPath(assetPath: string): boolean {
  return SAFE_MODEL_PATH_PATTERN.test(assetPath) && !assetPath.includes('..');
}

export function validateVoiceModelManifest(raw: unknown): VoiceModelManifest {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new Error('语音模型清单格式无效');
  }
  const candidate = raw as Record<string, unknown>;
  const version = typeof candidate.version === 'string' ? candidate.version.trim() : '';
  const wakeWord = typeof candidate.wakeWord === 'string' ? candidate.wakeWord.trim() : '';
  if (!/^v[0-9]+$/.test(version) || !wakeWord || !Array.isArray(candidate.files)) {
    throw new Error('语音模型清单缺少版本或文件列表');
  }

  const seenRoles = new Set<VoiceModelFileRole>();
  const files: VoiceModelManifestFile[] = [];

  for (const item of candidate.files) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) {
      throw new Error('语音模型清单包含无效文件项');
    }
    const entry = item as Record<string, unknown>;
    const name = typeof entry.name === 'string' ? entry.name.trim() : '';
    const role = typeof entry.role === 'string' ? entry.role.trim() : '';
    const assetPath = typeof entry.path === 'string' ? entry.path.trim() : '';
    const bytes = typeof entry.bytes === 'number' ? entry.bytes : -1;
    const sha256 = typeof entry.sha256 === 'string' ? entry.sha256.trim().toLowerCase() : '';

    if (
      !name
      || !VALID_ROLES.has(role)
      || !isSafeVoiceModelPath(assetPath)
      || !Number.isInteger(bytes)
      || bytes <= 0
      || !SHA256_HEX_PATTERN.test(sha256)
    ) {
      throw new Error(`语音模型清单文件项校验失败: ${name || role || 'unknown'}`);
    }

    const typedRole = role as VoiceModelFileRole;
    if (seenRoles.has(typedRole)) {
      throw new Error(`语音模型清单存在重复角色: ${typedRole}`);
    }
    seenRoles.add(typedRole);
    files.push({
      name,
      role: typedRole,
      path: assetPath,
      bytes,
      sha256,
    });
  }

  for (const requiredRole of REQUIRED_MODEL_ROLES) {
    if (!seenRoles.has(requiredRole)) {
      throw new Error(`语音模型清单缺少必要文件: ${requiredRole}`);
    }
  }

  return {
    version,
    wakeWord,
    generatedAt: typeof candidate.generatedAt === 'string' ? candidate.generatedAt : undefined,
    files,
  };
}
