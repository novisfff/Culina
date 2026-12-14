/// <reference lib="webworker" />

import {
  CookingVoiceWorkerCore,
  WORKER_SAMPLE_RATE,
  type KwsEngineAdapter,
  type VadEngineAdapter,
} from './cookingVoiceWorkerCore';
import type {
  CookingVoiceSensitivity,
  CookingVoiceWorkerInboundMessage,
  CookingVoiceWorkerOutboundMessage,
} from './types';
import { COOKING_VOICE_SENSITIVITY_PRESETS } from './voiceModelManifest';

type SherpaKwsStream = {
  acceptWaveform: (sampleRate: number, samples: Float32Array) => void;
  free?: () => void;
};

type SherpaKwsInstance = {
  createStream: () => SherpaKwsStream;
  isReady: (stream: SherpaKwsStream) => boolean;
  decode: (stream: SherpaKwsStream) => void;
  getResult: (stream: SherpaKwsStream) => { keyword?: string } | string;
  reset: (stream: SherpaKwsStream) => void;
  free?: () => void;
};

type SherpaVadInstance = {
  acceptWaveform: (samples: Float32Array) => void;
  isDetected: () => boolean;
  clear?: () => void;
  reset?: () => void;
  free?: () => void;
};

type SherpaEmscriptenModule = {
  FS: {
    mkdirTree?: (path: string) => void;
    mkdir: (path: string) => void;
    writeFile: (path: string, data: Uint8Array) => void;
  };
  createKws?: (config: Record<string, unknown>) => SherpaKwsInstance;
  createVad?: (config: Record<string, unknown>) => SherpaVadInstance;
};

type SherpaModuleFactory = (options: {
  wasmBinary: ArrayBuffer;
  locateFile?: (path: string) => string;
}) => Promise<SherpaEmscriptenModule>;

type SherpaGlueExports = {
  default?: SherpaModuleFactory;
  createSherpaOnnxKwsVadModule?: SherpaModuleFactory;
  createKws?: (module: SherpaEmscriptenModule, config: Record<string, unknown>) => SherpaKwsInstance;
  createVad?: (module: SherpaEmscriptenModule, config: Record<string, unknown>) => SherpaVadInstance;
};

const MODEL_DIR = '/models';
const MODEL_PATHS = {
  encoder: `${MODEL_DIR}/encoder.int8.onnx`,
  decoder: `${MODEL_DIR}/decoder.int8.onnx`,
  joiner: `${MODEL_DIR}/joiner.int8.onnx`,
  tokens: `${MODEL_DIR}/tokens.txt`,
  keywords: `${MODEL_DIR}/keywords.txt`,
  vad: `${MODEL_DIR}/silero_vad.onnx`,
};

function postOutbound(message: CookingVoiceWorkerOutboundMessage): void {
  if (message.type === 'UTTERANCE_WAV') {
    self.postMessage(message, [message.wavBuffer]);
    return;
  }
  self.postMessage(message);
}

function buildKwsConfig(threshold: number, score: number): Record<string, unknown> {
  return {
    featConfig: {
      sampleRate: WORKER_SAMPLE_RATE,
      featureDim: 80,
    },
    modelConfig: {
      transducer: {
        encoder: MODEL_PATHS.encoder,
        decoder: MODEL_PATHS.decoder,
        joiner: MODEL_PATHS.joiner,
      },
      tokens: MODEL_PATHS.tokens,
      numThreads: 1,
      debug: 0,
      provider: 'cpu',
    },
    maxActivePaths: 4,
    numTrailingBlanks: 1,
    keywordsScore: score,
    keywordsThreshold: threshold,
    keywordsFile: MODEL_PATHS.keywords,
  };
}

function buildVadConfig(threshold: number, minSpeechDuration: number, minSilenceDuration: number): Record<string, unknown> {
  return {
    sileroVad: {
      model: MODEL_PATHS.vad,
      threshold,
      minSpeechDuration,
      minSilenceDuration,
      maxSpeechDuration: 15.0,
      windowSize: 512,
    },
    sampleRate: WORKER_SAMPLE_RATE,
    numThreads: 1,
    provider: 'cpu',
    debug: 0,
  };
}

function createKwsAdapter(
  createInstance: (config: Record<string, unknown>) => SherpaKwsInstance,
  sensitivity: CookingVoiceSensitivity,
): KwsEngineAdapter {
  let preset = COOKING_VOICE_SENSITIVITY_PRESETS[sensitivity];
  let spotter = createInstance(buildKwsConfig(preset.keywordsThreshold, preset.keywordsScore));
  let stream = spotter.createStream();
  let disposed = false;

  return {
    acceptWaveform(samples: Float32Array): string | null {
      if (disposed) return null;
      stream.acceptWaveform(WORKER_SAMPLE_RATE, samples);
      while (spotter.isReady(stream)) {
        spotter.decode(stream);
      }
      const raw = spotter.getResult(stream);
      const keyword = typeof raw === 'string' ? raw.trim() : (raw?.keyword ?? '').trim();
      return keyword || null;
    },
    reset(): void {
      if (disposed) return;
      spotter.reset(stream);
    },
    setThreshold(threshold: number): void {
      if (disposed) return;
      const previousStream = stream;
      const previousSpotter = spotter;
      preset = { ...preset, keywordsThreshold: threshold };
      spotter = createInstance(buildKwsConfig(threshold, preset.keywordsScore));
      stream = spotter.createStream();
      try {
        previousStream.free?.();
      } catch {
        // Ignore cleanup errors on superseded stream.
      }
      try {
        previousSpotter.free?.();
      } catch {
        // Ignore cleanup errors on superseded spotter.
      }
    },
    dispose(): void {
      if (disposed) return;
      disposed = true;
      try {
        stream.free?.();
      } catch {
        // Ignore stream free errors.
      }
      try {
        spotter.free?.();
      } catch {
        // Ignore spotter free errors.
      }
    },
  };
}

function createVadAdapter(
  createInstance: (config: Record<string, unknown>) => SherpaVadInstance,
  sensitivity: CookingVoiceSensitivity,
): VadEngineAdapter {
  let preset = COOKING_VOICE_SENSITIVITY_PRESETS[sensitivity];
  let vad = createInstance(
    buildVadConfig(preset.vadThreshold, preset.vadMinSpeechDurationSec, preset.vadMinSilenceDurationSec),
  );
  let disposed = false;

  return {
    isSpeech(samples: Float32Array): boolean {
      if (disposed) return false;
      vad.acceptWaveform(samples);
      const detected = Boolean(vad.isDetected());
      // Drain internal completed-segment queue so WASM heap does not accumulate segments.
      vad.clear?.();
      return detected;
    },
    reset(): void {
      if (disposed) return;
      if (typeof vad.reset === 'function') {
        vad.reset();
      } else {
        vad.clear?.();
      }
    },
    setThreshold(threshold: number): void {
      if (disposed) return;
      const previousVad = vad;
      preset = { ...preset, vadThreshold: threshold };
      vad = createInstance(
        buildVadConfig(threshold, preset.vadMinSpeechDurationSec, preset.vadMinSilenceDurationSec),
      );
      try {
        previousVad.free?.();
      } catch {
        // Ignore cleanup errors on superseded VAD.
      }
    },
    dispose(): void {
      if (disposed) return;
      disposed = true;
      try {
        vad.free?.();
      } catch {
        // Ignore VAD free errors.
      }
    },
  };
}

let core: CookingVoiceWorkerCore | null = null;

async function handleInit(message: Extract<CookingVoiceWorkerInboundMessage, { type: 'INIT' }>): Promise<void> {
  if (core) {
    core.dispose();
    core = null;
  }

  try {
    const resolvedGlueUrl = new URL(message.glueUrl, self.location.origin).href;
    if (!resolvedGlueUrl.startsWith(`${self.location.origin}/voice-models/`)) {
      throw new Error('非法的语音运行时模块路径');
    }

    const glueModule = (await import(/* @vite-ignore */ resolvedGlueUrl)) as SherpaGlueExports;
    const factory = glueModule.default ?? glueModule.createSherpaOnnxKwsVadModule;
    if (typeof factory !== 'function') {
      throw new Error('语音 WASM 胶水脚本缺少初始化入口');
    }

    const emModule = await factory({
      wasmBinary: message.wasmBinary,
    });

    if (typeof emModule.FS.mkdirTree === 'function') {
      emModule.FS.mkdirTree(MODEL_DIR);
    } else {
      try {
        emModule.FS.mkdir(MODEL_DIR);
      } catch {
        // Directory already exists.
      }
    }

    emModule.FS.writeFile(MODEL_PATHS.encoder, new Uint8Array(message.encoder));
    emModule.FS.writeFile(MODEL_PATHS.decoder, new Uint8Array(message.decoder));
    emModule.FS.writeFile(MODEL_PATHS.joiner, new Uint8Array(message.joiner));
    emModule.FS.writeFile(MODEL_PATHS.tokens, new Uint8Array(message.tokens));
    emModule.FS.writeFile(MODEL_PATHS.keywords, new Uint8Array(message.keywords));
    emModule.FS.writeFile(MODEL_PATHS.vad, new Uint8Array(message.vadModel));

    const kwsFactory = typeof emModule.createKws === 'function'
      ? (cfg: Record<string, unknown>) => emModule.createKws!(cfg)
      : typeof glueModule.createKws === 'function'
        ? (cfg: Record<string, unknown>) => glueModule.createKws!(emModule, cfg)
        : null;

    const vadFactory = typeof emModule.createVad === 'function'
      ? (cfg: Record<string, unknown>) => emModule.createVad!(cfg)
      : typeof glueModule.createVad === 'function'
        ? (cfg: Record<string, unknown>) => glueModule.createVad!(emModule, cfg)
        : null;

    if (!kwsFactory || !vadFactory) {
      throw new Error('语音 WASM 运行时缺少 KWS 或 VAD 接口');
    }

    const kwsAdapter = createKwsAdapter(kwsFactory, message.sensitivity);
    let vadAdapter: VadEngineAdapter;
    try {
      vadAdapter = createVadAdapter(vadFactory, message.sensitivity);
    } catch (error) {
      kwsAdapter.dispose();
      throw error;
    }

    core = new CookingVoiceWorkerCore({
      kws: kwsAdapter,
      vad: vadAdapter,
      sensitivity: message.sensitivity,
      onEvent: postOutbound,
    });

    postOutbound({ type: 'READY' });
  } catch (reason) {
    postOutbound({
      type: 'ERROR',
      code: 'worker_init_failed',
      message: reason instanceof Error ? reason.message : '初始化语音唤醒引擎失败',
    });
  }
}

self.onmessage = (event: MessageEvent<CookingVoiceWorkerInboundMessage>) => {
  const message = event.data;
  if (!message) return;

  switch (message.type) {
    case 'INIT':
      void handleInit(message);
      break;
    case 'AUDIO_FRAME':
      core?.processFrame(message.samples);
      break;
    case 'SET_MODE':
      core?.setMode(message.mode);
      break;
    case 'SET_PLAYBACK_MUTED':
      core?.setPlaybackMuted(message.muted);
      break;
    case 'SET_SENSITIVITY':
      core?.setSensitivity(message.sensitivity);
      break;
    case 'DISPOSE':
      core?.dispose();
      core = null;
      break;
  }
};
