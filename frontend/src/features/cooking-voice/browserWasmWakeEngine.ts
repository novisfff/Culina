import type {
  CookingVoiceEngineCallbacks,
  CookingVoiceEngineStartOptions,
  CookingVoiceErrorCode,
  CookingVoiceSensitivity,
  CookingVoiceWakeEngine,
  CookingVoiceWorkerInboundMessage,
  CookingVoiceWorkerOutboundMessage,
} from './types';
import { playVoiceChime, type VoiceChimeKind } from './voiceChimePlayer';
import { loadVoiceModelAssets, VoiceModelCacheError } from './voiceModelCache';
import { VOICE_WORKLET_PROCESSOR_NAME, VOICE_WORKLET_URL } from './voiceModelManifest';

function copyToArrayBuffer(bytes: Uint8Array): ArrayBuffer {
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  return copy.buffer;
}

function stopMediaStream(stream: MediaStream | null): void {
  if (!stream) return;
  for (const track of stream.getTracks()) {
    try {
      track.stop();
    } catch {
      // Ignore track stop errors.
    }
  }
}

function classifyMediaError(reason: unknown): { code: CookingVoiceErrorCode; message: string } {
  if (reason instanceof VoiceModelCacheError) {
    return { code: reason.code, message: reason.message };
  }
  if (reason instanceof DOMException) {
    if (reason.name === 'NotAllowedError' || reason.name === 'PermissionDeniedError') {
      return { code: 'permission_denied', message: '未获得麦克风权限，请在浏览器设置中允许麦克风访问' };
    }
    if (reason.name === 'NotFoundError' || reason.name === 'DevicesNotFoundError') {
      return { code: 'unsupported_browser', message: '未检测到可用的麦克风设备' };
    }
    if (reason.name === 'AbortError') {
      return { code: 'aborted', message: '已取消启动语音唤醒' };
    }
  }
  return {
    code: 'worker_init_failed',
    message: reason instanceof Error ? reason.message : '启动语音唤醒引擎失败',
  };
}

export class BrowserWasmWakeEngine implements CookingVoiceWakeEngine {
  private readonly callbacks: CookingVoiceEngineCallbacks;
  private audioContext: AudioContext | null = null;
  private mediaStream: MediaStream | null = null;
  private sourceNode: MediaStreamAudioSourceNode | null = null;
  private workletNode: AudioWorkletNode | null = null;
  private silentGainNode: GainNode | null = null;
  private worker: Worker | null = null;
  private workletModuleLoadedFor = new WeakSet<AudioContext>();
  private stateChangeListener: (() => void) | null = null;
  private trackEndedListener: (() => void) | null = null;
  private activeTrack: MediaStreamTrack | null = null;
  private rejectPendingInit: ((reason: unknown) => void) | null = null;
  private resumePromise: Promise<boolean> | null = null;
  private pauseGeneration = 0;
  private paused = false;
  private disposed = false;

  constructor(callbacks: CookingVoiceEngineCallbacks) {
    this.callbacks = callbacks;
  }

  private postToWorker(message: CookingVoiceWorkerInboundMessage, transfer?: Transferable[]): void {
    if (!this.worker || this.disposed) return;
    if (transfer && transfer.length > 0) {
      this.worker.postMessage(message, transfer);
      return;
    }
    this.worker.postMessage(message);
  }

  private async acquireMicrophone(): Promise<MediaStream> {
    if (typeof navigator === 'undefined' || !navigator.mediaDevices?.getUserMedia) {
      throw new VoiceModelCacheError('unsupported_browser', '当前浏览器不支持麦克风采集');
    }
    return navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
      video: false,
    });
  }

  private detachAudioGraph(): void {
    if (this.activeTrack && this.trackEndedListener) {
      this.activeTrack.removeEventListener('ended', this.trackEndedListener);
    }
    this.activeTrack = null;
    this.trackEndedListener = null;

    if (this.workletNode) {
      try {
        this.workletNode.port.postMessage({ type: 'DISPOSE' });
      } catch {
        // Ignore postMessage failure on torn-down port.
      }
      this.workletNode.port.onmessage = null;
      if (typeof this.workletNode.port.close === 'function') {
        try {
          this.workletNode.port.close();
        } catch {
          // Ignore close errors.
        }
      }
      try {
        this.workletNode.disconnect();
      } catch {
        // Ignore disconnect errors during cleanup.
      }
      this.workletNode = null;
    }
    if (this.sourceNode) {
      try {
        this.sourceNode.disconnect();
      } catch {
        // Ignore disconnect errors during cleanup.
      }
      this.sourceNode = null;
    }
    if (this.silentGainNode) {
      try {
        this.silentGainNode.disconnect();
      } catch {
        // Ignore disconnect errors during cleanup.
      }
      this.silentGainNode = null;
    }
    stopMediaStream(this.mediaStream);
    this.mediaStream = null;
  }

  private async attachAudioGraph(
    audioContext: AudioContext,
    stream: MediaStream,
    signal?: AbortSignal,
  ): Promise<void> {
    // Track stream immediately so any failure or concurrent dispose stops its tracks.
    this.mediaStream = stream;

    if (!audioContext.audioWorklet || typeof AudioWorkletNode === 'undefined') {
      throw new VoiceModelCacheError('unsupported_browser', '当前浏览器不支持 AudioWorklet，无法启用免提唤醒');
    }

    if (!this.workletModuleLoadedFor.has(audioContext)) {
      await audioContext.audioWorklet.addModule(VOICE_WORKLET_URL);
      this.workletModuleLoadedFor.add(audioContext);
    }

    if (this.disposed || signal?.aborted || this.mediaStream !== stream) {
      stopMediaStream(stream);
      throw new VoiceModelCacheError('aborted', '已取消启动语音唤醒');
    }

    const sourceNode = audioContext.createMediaStreamSource(stream);
    const workletNode = new AudioWorkletNode(audioContext, VOICE_WORKLET_PROCESSOR_NAME, {
      numberOfInputs: 1,
      numberOfOutputs: 1,
      channelCount: 1,
    });
    // Connect through a zero-gain node so WebKit/Blink always schedules process() without acoustic feedback.
    const silentGain = audioContext.createGain();
    silentGain.gain.value = 0;

    sourceNode.connect(workletNode);
    workletNode.connect(silentGain);
    silentGain.connect(audioContext.destination);

    workletNode.port.onmessage = (event: MessageEvent<{ type?: string; samples?: Float32Array; rms?: number }>) => {
      if (this.disposed || this.paused) return;
      const data = event.data;
      if (!data || data.type !== 'AUDIO_FRAME' || !(data.samples instanceof Float32Array)) return;
      if (typeof data.rms === 'number' && data.rms >= 0) {
        this.callbacks.onLevel?.(data.rms);
      }
      this.postToWorker(
        { type: 'AUDIO_FRAME', samples: data.samples },
        [data.samples.buffer],
      );
    };

    const track = stream.getAudioTracks()[0] ?? null;
    if (track) {
      const onTrackEnded = () => {
        if (this.disposed || this.paused) return;
        this.paused = true;
        this.postToWorker({ type: 'SET_MODE', mode: 'paused' });
        this.callbacks.onInterrupted('track_ended');
      };
      track.addEventListener('ended', onTrackEnded);
      this.activeTrack = track;
      this.trackEndedListener = onTrackEnded;
    }

    this.sourceNode = sourceNode;
    this.workletNode = workletNode;
    this.silentGainNode = silentGain;
    if (this.paused) {
      workletNode.port.postMessage({ type: 'SET_PAUSED', paused: true });
    }
  }

  private attachContextInterruptListener(audioContext: AudioContext): void {
    if (this.disposed) return;
    if (this.stateChangeListener) {
      audioContext.removeEventListener('statechange', this.stateChangeListener);
      this.stateChangeListener = null;
    }
    const onStateChange = () => {
      if (this.disposed || this.paused) return;
      const state = audioContext.state as string;
      if (state === 'interrupted') {
        this.paused = true;
        this.workletNode?.port.postMessage({ type: 'SET_PAUSED', paused: true });
        this.postToWorker({ type: 'SET_MODE', mode: 'paused' });
        this.callbacks.onInterrupted('ios_interrupted');
      }
    };
    audioContext.addEventListener('statechange', onStateChange);
    this.stateChangeListener = onStateChange;
  }

  async start(options: CookingVoiceEngineStartOptions): Promise<void> {
    if (this.disposed) {
      throw new VoiceModelCacheError('aborted', '语音引擎已释放');
    }
    this.audioContext = options.audioContext;
    this.paused = false;

    try {
      // 1. Load & SHA-256 verify cached/downloaded voice models.
      const assets = await loadVoiceModelAssets({
        onProgress: this.callbacks.onModelProgress,
        signal: options.signal,
      });

      if (options.signal?.aborted || this.disposed) {
        throw new VoiceModelCacheError('aborted', '已取消启动语音唤醒');
      }

      // 2. Spawn Web Worker and initialize unified single-threaded SIMD WASM KWS+VAD.
      const worker = new Worker(new URL('./cookingVoiceWorker.ts', import.meta.url), {
        type: 'module',
      });
      this.worker = worker;

      await new Promise<void>((resolve, reject) => {
        let settled = false;
        const finishResolve = () => {
          if (settled) return;
          settled = true;
          this.rejectPendingInit = null;
          options.signal?.removeEventListener('abort', onAbort);
          resolve();
        };
        const finishReject = (error: unknown) => {
          if (settled) return;
          settled = true;
          this.rejectPendingInit = null;
          options.signal?.removeEventListener('abort', onAbort);
          reject(error);
        };
        const onAbort = () => {
          finishReject(new VoiceModelCacheError('aborted', '已取消启动语音唤醒'));
        };

        this.rejectPendingInit = finishReject;
        options.signal?.addEventListener('abort', onAbort, { once: true });

        worker.onerror = (event) => {
          const message = event.message || '语音唤醒 Worker 运行异常';
          if (!settled) {
            finishReject(new VoiceModelCacheError('worker_init_failed', message));
          } else if (!this.disposed) {
            this.callbacks.onError('worker_init_failed', message);
          }
        };

        worker.onmessage = (event: MessageEvent<CookingVoiceWorkerOutboundMessage>) => {
          const payload = event.data;
          if (!payload || this.disposed) return;

          if (payload.type === 'READY') {
            finishResolve();
            return;
          }
          if (payload.type === 'ERROR') {
            if (!settled) {
              finishReject(new VoiceModelCacheError(payload.code, payload.message));
            } else {
              this.callbacks.onError(payload.code, payload.message);
            }
            return;
          }
          if (payload.type === 'WAKE_DETECTED') {
            this.callbacks.onWakeDetected(payload.keyword);
            return;
          }
          if (payload.type === 'FOLLOWUP_SPEECH_STARTED') {
            this.callbacks.onFollowupSpeechStarted?.();
            return;
          }
          if (payload.type === 'UTTERANCE_WAV') {
            const blob = new Blob([payload.wavBuffer], { type: 'audio/wav' });
            this.callbacks.onUtteranceWav(blob, {
              durationMs: payload.durationMs,
              captureMode: payload.captureMode,
            });
            return;
          }
          if (payload.type === 'LISTEN_TIMEOUT') {
            this.callbacks.onListenTimeout();
            return;
          }
          if (payload.type === 'FOLLOWUP_TIMEOUT') {
            this.callbacks.onFollowupTimeout?.();
          }
        };

        const wasmBinary = copyToArrayBuffer(assets.filesByRole.wasm_binary);
        const encoder = copyToArrayBuffer(assets.filesByRole.kws_encoder);
        const decoder = copyToArrayBuffer(assets.filesByRole.kws_decoder);
        const joiner = copyToArrayBuffer(assets.filesByRole.kws_joiner);
        const tokens = copyToArrayBuffer(assets.filesByRole.kws_tokens);
        const keywords = copyToArrayBuffer(assets.filesByRole.kws_keywords);
        const vadModel = copyToArrayBuffer(assets.filesByRole.vad_model);

        worker.postMessage(
          {
            type: 'INIT',
            glueUrl: assets.glueUrl,
            wasmBinary,
            encoder,
            decoder,
            joiner,
            tokens,
            keywords,
            vadModel,
            sensitivity: options.sensitivity,
          } satisfies CookingVoiceWorkerInboundMessage,
          [wasmBinary, encoder, decoder, joiner, tokens, keywords, vadModel],
        );
      });

      if (options.signal?.aborted || this.disposed) {
        throw new VoiceModelCacheError('aborted', '已取消启动语音唤醒');
      }

      // 3. Acquire microphone and attach AudioWorklet capture graph.
      const stream = await this.acquireMicrophone();
      this.mediaStream = stream;
      if (options.signal?.aborted || this.disposed) {
        stopMediaStream(stream);
        this.mediaStream = null;
        throw new VoiceModelCacheError('aborted', '已取消启动语音唤醒');
      }

      if (options.audioContext.state === 'suspended' || (options.audioContext.state as string) === 'interrupted') {
        await options.audioContext.resume();
      }
      if (options.signal?.aborted || this.disposed) {
        throw new VoiceModelCacheError('aborted', '已取消启动语音唤醒');
      }

      await this.attachAudioGraph(options.audioContext, stream, options.signal);
      if (options.signal?.aborted || this.disposed) {
        throw new VoiceModelCacheError('aborted', '已取消启动语音唤醒');
      }

      this.attachContextInterruptListener(options.audioContext);
    } catch (reason) {
      await this.dispose();
      const classified = classifyMediaError(reason);
      throw new VoiceModelCacheError(classified.code, classified.message);
    }
  }

  pause(): void {
    if (this.disposed) return;
    this.pauseGeneration += 1;
    this.resumePromise = null;
    this.paused = true;
    this.workletNode?.port.postMessage({ type: 'SET_PAUSED', paused: true });
    this.postToWorker({ type: 'SET_MODE', mode: 'paused' });
  }

  async resume(): Promise<boolean> {
    if (this.disposed || !this.audioContext) return false;
    if (this.resumePromise) {
      return this.resumePromise;
    }

    const audioContext = this.audioContext;
    const startPauseGeneration = this.pauseGeneration;
    const task = (async (): Promise<boolean> => {
      if (audioContext.state === 'suspended' || (audioContext.state as string) === 'interrupted') {
        await audioContext.resume();
      }
      if (this.disposed || this.pauseGeneration !== startPauseGeneration) return false;

      const trackLive = this.activeTrack !== null && this.activeTrack.readyState === 'live';
      if (!trackLive) {
        this.detachAudioGraph();
        const stream = await this.acquireMicrophone();
        if (this.disposed || this.pauseGeneration !== startPauseGeneration) {
          stopMediaStream(stream);
          return false;
        }
        try {
          await this.attachAudioGraph(audioContext, stream);
        } catch (reason) {
          this.detachAudioGraph();
          throw reason;
        }
      }

      if (this.disposed || this.pauseGeneration !== startPauseGeneration) return false;
      this.paused = false;
      this.workletNode?.port.postMessage({ type: 'SET_PAUSED', paused: false });
      this.postToWorker({ type: 'SET_MODE', mode: 'standby' });
      return true;
    })();

    this.resumePromise = task;
    try {
      return await task;
    } finally {
      if (this.resumePromise === task) {
        this.resumePromise = null;
      }
    }
  }

  enterStandby(): void {
    if (this.disposed || this.paused) return;
    this.postToWorker({ type: 'SET_MODE', mode: 'standby' });
  }

  enterListening(): void {
    if (this.disposed || this.paused) return;
    this.postToWorker({ type: 'SET_MODE', mode: 'listening' });
  }

  enterFollowup(): void {
    if (this.disposed || this.paused) return;
    this.postToWorker({ type: 'SET_MODE', mode: 'followup' });
  }

  setPlaybackMuted(muted: boolean): void {
    if (this.disposed) return;
    this.postToWorker({ type: 'SET_PLAYBACK_MUTED', muted });
  }

  setSensitivity(sensitivity: CookingVoiceSensitivity): void {
    if (this.disposed) return;
    this.postToWorker({ type: 'SET_SENSITIVITY', sensitivity });
  }

  playChime(kind: VoiceChimeKind): void {
    if (this.disposed) return;
    playVoiceChime(this.audioContext, kind);
  }

  async dispose(): Promise<void> {
    if (this.disposed) return;
    this.disposed = true;
    this.paused = true;

    const rejectInit = this.rejectPendingInit;
    this.rejectPendingInit = null;
    if (rejectInit) {
      rejectInit(new VoiceModelCacheError('aborted', '已释放语音唤醒引擎'));
    }

    if (this.audioContext && this.stateChangeListener) {
      this.audioContext.removeEventListener('statechange', this.stateChangeListener);
    }
    this.stateChangeListener = null;

    this.detachAudioGraph();

    if (this.worker) {
      try {
        this.worker.postMessage({ type: 'DISPOSE' } satisfies CookingVoiceWorkerInboundMessage);
      } catch {
        // Ignore postMessage failure on already terminated worker.
      }
      this.worker.onmessage = null;
      this.worker.onerror = null;
      this.worker.terminate();
      this.worker = null;
    }

    this.audioContext = null;
  }
}
