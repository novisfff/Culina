export type CookingVoiceState =
  | 'off'
  | 'loading_models'
  | 'standby'
  | 'listening'
  | 'processing'
  | 'speaking'
  | 'followup'
  | 'paused'
  | 'error';

export type CookingVoiceSensitivity = 'standard' | 'noisy_kitchen';

export type CookingVoicePauseReason =
  | 'manual'
  | 'background'
  | 'ios_interrupted'
  | 'track_ended'
  | 'manual_mic';

export type CookingVoiceErrorCode =
  | 'insecure_context'
  | 'unsupported_browser'
  | 'stt_unavailable'
  | 'permission_denied'
  | 'models_not_installed'
  | 'model_download_failed'
  | 'model_integrity_failed'
  | 'worker_init_failed'
  | 'transcription_failed'
  | 'aborted';

export type VoiceModelFileRole =
  | 'wasm_glue'
  | 'wasm_binary'
  | 'kws_encoder'
  | 'kws_decoder'
  | 'kws_joiner'
  | 'kws_tokens'
  | 'kws_keywords'
  | 'vad_model';

export type VoiceModelManifestFile = {
  name: string;
  role: VoiceModelFileRole;
  path: string;
  bytes: number;
  sha256: string;
};

export type VoiceModelManifest = {
  version: string;
  wakeWord: string;
  generatedAt?: string;
  files: VoiceModelManifestFile[];
};

export type VoiceModelLoadProgress = {
  loadedBytes: number;
  totalBytes: number;
  percent: number;
  currentFile?: string;
  fromCache: boolean;
};

export type VoiceModelAssets = {
  manifest: VoiceModelManifest;
  glueUrl: string;
  filesByRole: Record<VoiceModelFileRole, Uint8Array>;
};

export type CookingVoiceWorkerMode =
  | 'standby'
  | 'listening'
  | 'followup'
  | 'paused';

export type CookingVoiceCaptureMode = 'one_shot' | 'two_step' | 'followup';

export type CookingVoiceWorkerInboundMessage =
  | {
      type: 'INIT';
      glueUrl: string;
      wasmBinary: ArrayBuffer;
      encoder: ArrayBuffer;
      decoder: ArrayBuffer;
      joiner: ArrayBuffer;
      tokens: ArrayBuffer;
      keywords: ArrayBuffer;
      vadModel: ArrayBuffer;
      sensitivity: CookingVoiceSensitivity;
    }
  | {
      type: 'AUDIO_FRAME';
      samples: Float32Array;
    }
  | {
      type: 'SET_MODE';
      mode: CookingVoiceWorkerMode;
    }
  | {
      type: 'SET_PLAYBACK_MUTED';
      muted: boolean;
    }
  | {
      type: 'SET_SENSITIVITY';
      sensitivity: CookingVoiceSensitivity;
    }
  | {
      type: 'DISPOSE';
    };

export type CookingVoiceWorkerOutboundMessage =
  | {
      type: 'READY';
    }
  | {
      type: 'WAKE_DETECTED';
      keyword: string;
    }
  | {
      type: 'FOLLOWUP_SPEECH_STARTED';
    }
  | {
      type: 'UTTERANCE_WAV';
      wavBuffer: ArrayBuffer;
      durationMs: number;
      captureMode: CookingVoiceCaptureMode;
    }
  | {
      type: 'LISTEN_TIMEOUT';
    }
  | {
      type: 'FOLLOWUP_TIMEOUT';
    }
  | {
      type: 'ERROR';
      code: CookingVoiceErrorCode;
      message: string;
    };

export type CookingVoiceEngineCallbacks = {
  onModelProgress?: (progress: VoiceModelLoadProgress) => void;
  onWakeDetected: (keyword: string) => void;
  onFollowupSpeechStarted?: () => void;
  onUtteranceWav: (wavBlob: Blob, meta: { durationMs: number; captureMode: CookingVoiceCaptureMode }) => void;
  onListenTimeout: () => void;
  onFollowupTimeout?: () => void;
  onLevel?: (rms: number) => void;
  onInterrupted: (reason: CookingVoicePauseReason) => void;
  onError: (code: CookingVoiceErrorCode, message: string) => void;
};

export type CookingVoiceEngineStartOptions = {
  audioContext: AudioContext;
  sensitivity: CookingVoiceSensitivity;
  signal?: AbortSignal;
};

/**
 * Engine boundary decoupling useCookingVoiceControl from the underlying wake
 * detector implementation (browser WASM vs. optional future server-side KWS).
 */
export interface CookingVoiceWakeEngine {
  start(options: CookingVoiceEngineStartOptions): Promise<void>;
  pause(): void;
  resume(): Promise<boolean>;
  enterStandby(): void;
  enterListening(): void;
  enterFollowup(): void;
  setPlaybackMuted(muted: boolean): void;
  setSensitivity(sensitivity: CookingVoiceSensitivity): void;
  playChime(kind: 'wake' | 'timeout' | 'error'): void;
  dispose(): Promise<void>;
}
