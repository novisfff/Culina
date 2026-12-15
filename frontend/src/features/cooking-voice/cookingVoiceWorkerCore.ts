import { encodePcm16WavBuffer } from './pcmWavEncoder';
import type {
  CookingVoiceCaptureMode,
  CookingVoiceSensitivity,
  CookingVoiceWorkerMode,
  CookingVoiceWorkerOutboundMessage,
} from './types';
import { COOKING_VOICE_SENSITIVITY_PRESETS } from './voiceModelManifest';

export const WORKER_SAMPLE_RATE = 16000;

const RING_BUFFER_SAMPLES = WORKER_SAMPLE_RATE * 2; // 2.0s rolling audio history
const ONE_SHOT_WINDOW_SAMPLES = Math.round(WORKER_SAMPLE_RATE * 0.6); // 600ms
const ONE_SHOT_CONFIRM_SAMPLES = Math.round(WORKER_SAMPLE_RATE * 0.128); // 4 frames (128ms)
const STANDBY_KWS_PRE_ROLL_SAMPLES = Math.round(WORKER_SAMPLE_RATE * 0.3); // 300ms pre-roll before VAD onset
const ONE_SHOT_PRE_ROLL_SAMPLES = Math.round(WORKER_SAMPLE_RATE * 0.35); // 350ms captures command onset without grabbing trailing "灶" tail
const TWO_STEP_PRE_ROLL_SAMPLES = Math.round(WORKER_SAMPLE_RATE * 0.35); // 350ms (> max noisy_kitchen 240ms onset)
const POST_ROLL_SAMPLES = Math.round(WORKER_SAMPLE_RATE * 0.2); // 200ms
const END_SILENCE_SAMPLES = Math.round(WORKER_SAMPLE_RATE * 1.1); // 1100ms
const LISTEN_TIMEOUT_SAMPLES = WORKER_SAMPLE_RATE * 5; // 5000ms
const MAX_UTTERANCE_SAMPLES = WORKER_SAMPLE_RATE * 12; // 12000ms
const FOLLOWUP_WINDOW_SAMPLES = WORKER_SAMPLE_RATE * 7; // 7000ms

export interface KwsEngineAdapter {
  acceptWaveform(samples: Float32Array): string | null;
  reset(): void;
  setThreshold(threshold: number): void;
  dispose(): void;
}

export interface VadEngineAdapter {
  isSpeech(samples: Float32Array): boolean;
  reset(): void;
  setThreshold(threshold: number): void;
  dispose(): void;
}

export class AudioRingBuffer {
  private readonly buffer: Float32Array;
  private writeIndex = 0;
  private bufferedSamples = 0;
  private totalWritten = 0;

  constructor(private readonly capacity: number) {
    this.buffer = new Float32Array(capacity);
  }

  get totalSamples(): number {
    return this.totalWritten;
  }

  clear(): void {
    this.buffer.fill(0);
    this.writeIndex = 0;
    this.bufferedSamples = 0;
  }

  write(samples: Float32Array): void {
    const length = samples.length;
    if (length === 0) return;

    if (length >= this.capacity) {
      const tail = samples.subarray(length - this.capacity);
      this.buffer.set(tail, 0);
      this.writeIndex = 0;
      this.bufferedSamples = this.capacity;
      this.totalWritten += length;
      return;
    }

    const firstPart = Math.min(length, this.capacity - this.writeIndex);
    this.buffer.set(samples.subarray(0, firstPart), this.writeIndex);
    const remaining = length - firstPart;
    if (remaining > 0) {
      this.buffer.set(samples.subarray(firstPart), 0);
    }
    this.writeIndex = (this.writeIndex + length) % this.capacity;
    this.bufferedSamples = Math.min(this.capacity, this.bufferedSamples + length);
    this.totalWritten += length;
  }

  sliceRange(startSample: number, endSample: number): Float32Array {
    if (this.bufferedSamples === 0) {
      return new Float32Array(0);
    }
    const earliestAvailable = this.totalWritten - this.bufferedSamples;
    const clampedStart = Math.max(earliestAvailable, Math.min(startSample, this.totalWritten));
    const clampedEnd = Math.max(clampedStart, Math.min(endSample, this.totalWritten));
    const count = clampedEnd - clampedStart;
    if (count <= 0) {
      return new Float32Array(0);
    }

    const result = new Float32Array(count);
    const oldestIndex = (this.writeIndex - this.bufferedSamples + this.capacity) % this.capacity;
    const startOffset = (oldestIndex + (clampedStart - earliestAvailable)) % this.capacity;
    const firstPart = Math.min(count, this.capacity - startOffset);
    result.set(this.buffer.subarray(startOffset, startOffset + firstPart), 0);
    const remaining = count - firstPart;
    if (remaining > 0) {
      result.set(this.buffer.subarray(0, remaining), firstPart);
    }
    return result;
  }
}

export type CookingVoiceWorkerCoreOptions = {
  kws: KwsEngineAdapter;
  vad: VadEngineAdapter;
  sensitivity: CookingVoiceSensitivity;
  onEvent: (message: CookingVoiceWorkerOutboundMessage) => void;
};

/**
 * Pure, deterministic audio state machine executed inside the Web Worker.
 * Decoupled from Worker globals so acoustic slicing, wake gating, follow-up,
 * and echo-mute behavior are 100% unit-testable.
 */
export class CookingVoiceWorkerCore {
  private readonly kws: KwsEngineAdapter;
  private readonly vad: VadEngineAdapter;
  private readonly onEvent: (message: CookingVoiceWorkerOutboundMessage) => void;
  private readonly ringBuffer = new AudioRingBuffer(RING_BUFFER_SAMPLES);

  private mode: CookingVoiceWorkerMode = 'standby';
  private sensitivity: CookingVoiceSensitivity;
  private playbackMuted = false;
  private disposed = false;

  // Standby VAD hangover tracking
  private lastStandbySpeechSample = -Infinity;
  private standbyKwsActive = false;

  // Listening & capture state
  private listenStartSample = 0;
  private wakeTriggeredAtSample: number | null = null;
  private pendingSpeechStartSample: number | null = null;
  private pendingSpeechSamples = 0;

  private isCapturing = false;
  private captureMode: CookingVoiceCaptureMode = 'two_step';
  private captureChunks: Float32Array[] = [];
  private capturedSamples = 0;
  private captureStartSample = 0;
  private lastCaptureSpeechSample = 0;

  // Follow-up window tracking
  private followupStartSample = 0;
  private followupSpeechStartSample: number | null = null;
  private followupSpeechSamples = 0;

  constructor(options: CookingVoiceWorkerCoreOptions) {
    this.kws = options.kws;
    this.vad = options.vad;
    this.sensitivity = options.sensitivity;
    this.onEvent = options.onEvent;
  }

  get currentMode(): CookingVoiceWorkerMode {
    return this.mode;
  }

  private get preset() {
    return COOKING_VOICE_SENSITIVITY_PRESETS[this.sensitivity];
  }

  private resetCaptureState(): void {
    this.isCapturing = false;
    this.captureChunks = [];
    this.capturedSamples = 0;
    this.captureStartSample = 0;
    this.lastCaptureSpeechSample = 0;
    this.pendingSpeechStartSample = null;
    this.pendingSpeechSamples = 0;
  }

  setMode(nextMode: CookingVoiceWorkerMode): void {
    if (this.disposed) return;
    this.mode = nextMode;
    this.resetCaptureState();
    this.wakeTriggeredAtSample = null;
    this.followupSpeechStartSample = null;
    this.followupSpeechSamples = 0;

    if (nextMode === 'standby') {
      this.kws.reset();
      this.vad.reset();
      this.lastStandbySpeechSample = -Infinity;
      this.standbyKwsActive = false;
    } else if (nextMode === 'listening') {
      this.listenStartSample = this.ringBuffer.totalSamples;
      this.vad.reset();
      this.standbyKwsActive = false;
    } else if (nextMode === 'followup') {
      this.followupStartSample = this.ringBuffer.totalSamples;
      this.vad.reset();
      this.standbyKwsActive = false;
    } else if (nextMode === 'paused') {
      this.kws.reset();
      this.vad.reset();
      this.standbyKwsActive = false;
    }
  }

  setPlaybackMuted(muted: boolean): void {
    if (this.disposed) return;
    if (this.playbackMuted === muted) return;
    this.playbackMuted = muted;
    if (!muted) {
      // Clear residual audio history when unmuting after TTS playback so speaker tail cannot leak in.
      this.ringBuffer.clear();
      this.kws.reset();
      this.vad.reset();
      this.lastStandbySpeechSample = -Infinity;
      this.standbyKwsActive = false;
    }
  }

  setSensitivity(sensitivity: CookingVoiceSensitivity): void {
    if (this.disposed || this.sensitivity === sensitivity) return;
    this.sensitivity = sensitivity;
    const preset = COOKING_VOICE_SENSITIVITY_PRESETS[sensitivity];
    this.kws.setThreshold(preset.keywordsThreshold);
    this.vad.setThreshold(preset.vadThreshold);
  }

  processFrame(samples: Float32Array): void {
    if (this.disposed || this.playbackMuted || this.mode === 'paused' || samples.length === 0) {
      return;
    }

    const frameStartSample = this.ringBuffer.totalSamples;
    this.ringBuffer.write(samples);
    const frameEndSample = this.ringBuffer.totalSamples;
    const isSpeech = this.vad.isSpeech(samples);

    if (this.mode === 'standby') {
      this.handleStandbyFrame(samples, isSpeech, frameStartSample, frameEndSample);
      return;
    }

    if (this.mode === 'followup') {
      this.handleFollowupFrame(samples, isSpeech, frameStartSample, frameEndSample);
      return;
    }

    if (this.mode === 'listening') {
      this.handleListeningFrame(samples, isSpeech, frameStartSample, frameEndSample);
    }
  }

  private handleStandbyFrame(
    samples: Float32Array,
    isSpeech: boolean,
    frameStartSample: number,
    frameEndSample: number,
  ): void {
    const hangoverSamples = Math.round((this.preset.vadHangoverMs / 1000) * WORKER_SAMPLE_RATE);
    if (isSpeech) {
      this.lastStandbySpeechSample = frameEndSample;
    }
    const withinHangover = frameEndSample - this.lastStandbySpeechSample <= hangoverSamples;
    if (!isSpeech && !withinHangover) {
      if (this.standbyKwsActive) {
        this.standbyKwsActive = false;
        this.kws.reset();
      }
      return;
    }

    let kwsInput = samples;
    if (!this.standbyKwsActive) {
      this.standbyKwsActive = true;
      const preRoll = this.ringBuffer.sliceRange(
        Math.max(0, frameStartSample - STANDBY_KWS_PRE_ROLL_SAMPLES),
        frameStartSample,
      );
      if (preRoll.length > 0) {
        const merged = new Float32Array(preRoll.length + samples.length);
        merged.set(preRoll, 0);
        merged.set(samples, preRoll.length);
        kwsInput = merged;
      }
    }

    const keyword = this.kws.acceptWaveform(kwsInput);
    if (!keyword) {
      return;
    }

    this.standbyKwsActive = false;
    this.kws.reset();
    // Reset VAD state on wake so Silero's internal silence hysteresis from the
    // wake word itself cannot masquerade as continuing one-shot command speech.
    this.vad.reset();
    this.resetCaptureState();
    this.mode = 'listening';
    this.wakeTriggeredAtSample = frameEndSample;
    this.listenStartSample = frameEndSample;
    this.onEvent({ type: 'WAKE_DETECTED', keyword });
  }

  private handleFollowupFrame(
    samples: Float32Array,
    isSpeech: boolean,
    frameStartSample: number,
    frameEndSample: number,
  ): void {
    if (isSpeech) {
      if (this.followupSpeechStartSample === null) {
        this.followupSpeechStartSample = frameStartSample;
        this.followupSpeechSamples = 0;
      }
      this.followupSpeechSamples += samples.length;
      const requiredSamples = Math.round((this.preset.followupMinSpeechMs / 1000) * WORKER_SAMPLE_RATE);
      if (this.followupSpeechSamples >= requiredSamples) {
        const start = Math.max(0, this.followupSpeechStartSample - TWO_STEP_PRE_ROLL_SAMPLES);
        this.mode = 'listening';
        this.wakeTriggeredAtSample = null;
        this.followupSpeechStartSample = null;
        this.followupSpeechSamples = 0;
        this.onEvent({ type: 'FOLLOWUP_SPEECH_STARTED' });
        this.beginCapture('followup', start, frameEndSample);
        return;
      }
    } else {
      this.followupSpeechStartSample = null;
      this.followupSpeechSamples = 0;
    }

    if (frameEndSample - this.followupStartSample >= FOLLOWUP_WINDOW_SAMPLES) {
      this.mode = 'standby';
      this.kws.reset();
      this.vad.reset();
      this.onEvent({ type: 'FOLLOWUP_TIMEOUT' });
    }
  }

  private beginCapture(captureMode: CookingVoiceCaptureMode, startSample: number, currentEndSample: number): void {
    this.isCapturing = true;
    this.captureMode = captureMode;
    const preRoll = this.ringBuffer.sliceRange(startSample, currentEndSample);
    this.captureStartSample = currentEndSample - preRoll.length;
    this.captureChunks = preRoll.length > 0 ? [preRoll] : [];
    this.capturedSamples = preRoll.length;
    this.lastCaptureSpeechSample = currentEndSample;
  }

  private handleListeningFrame(
    samples: Float32Array,
    isSpeech: boolean,
    frameStartSample: number,
    frameEndSample: number,
  ): void {
    if (!this.isCapturing) {
      if (isSpeech) {
        if (this.pendingSpeechStartSample === null) {
          this.pendingSpeechStartSample = frameStartSample;
          this.pendingSpeechSamples = 0;
        }
        this.pendingSpeechSamples += samples.length;

        const withinOneShotWindow = this.wakeTriggeredAtSample !== null
          && frameStartSample - this.wakeTriggeredAtSample <= ONE_SHOT_WINDOW_SAMPLES;

        if (withinOneShotWindow) {
          if (this.pendingSpeechSamples >= ONE_SHOT_CONFIRM_SAMPLES && this.wakeTriggeredAtSample !== null) {
            const start = Math.max(0, this.wakeTriggeredAtSample - ONE_SHOT_PRE_ROLL_SAMPLES);
            this.beginCapture('one_shot', start, frameEndSample);
          }
          return;
        }

        const minSpeechSamples = Math.round(this.preset.vadMinSpeechDurationSec * WORKER_SAMPLE_RATE);
        if (this.pendingSpeechSamples >= minSpeechSamples) {
          const start = Math.max(0, this.pendingSpeechStartSample - TWO_STEP_PRE_ROLL_SAMPLES);
          this.beginCapture('two_step', start, frameEndSample);
        }
        return;
      }

      this.pendingSpeechStartSample = null;
      this.pendingSpeechSamples = 0;

      if (frameEndSample - this.listenStartSample >= LISTEN_TIMEOUT_SAMPLES) {
        this.mode = 'standby';
        this.wakeTriggeredAtSample = null;
        this.kws.reset();
        this.vad.reset();
        this.onEvent({ type: 'LISTEN_TIMEOUT' });
      }
      return;
    }

    // Active utterance recording
    const copy = new Float32Array(samples.length);
    copy.set(samples);
    this.captureChunks.push(copy);
    this.capturedSamples += copy.length;

    if (isSpeech) {
      this.lastCaptureSpeechSample = frameEndSample;
    }

    const silenceElapsed = frameEndSample - this.lastCaptureSpeechSample;
    if (silenceElapsed >= END_SILENCE_SAMPLES || this.capturedSamples >= MAX_UTTERANCE_SAMPLES) {
      const targetEndSample = Math.min(
        frameEndSample,
        this.lastCaptureSpeechSample + POST_ROLL_SAMPLES,
      );
      const desiredLength = Math.min(
        MAX_UTTERANCE_SAMPLES,
        Math.max(0, targetEndSample - this.captureStartSample),
      );
      this.finalizeUtterance(desiredLength);
    }
  }

  private finalizeUtterance(desiredLength: number): void {
    const merged = new Float32Array(Math.min(desiredLength, this.capturedSamples));
    let offset = 0;
    for (const chunk of this.captureChunks) {
      if (offset >= merged.length) break;
      const take = Math.min(chunk.length, merged.length - offset);
      merged.set(chunk.subarray(0, take), offset);
      offset += take;
    }

    const captureMode = this.captureMode;
    const durationMs = Math.round((merged.length / WORKER_SAMPLE_RATE) * 1000);
    const wavBuffer = encodePcm16WavBuffer(merged, WORKER_SAMPLE_RATE);

    this.resetCaptureState();
    this.wakeTriggeredAtSample = null;
    // Pause detection until main thread finishes STT + routing/TTS and sets the next mode.
    this.mode = 'paused';
    this.kws.reset();
    this.vad.reset();

    this.onEvent({
      type: 'UTTERANCE_WAV',
      wavBuffer,
      durationMs,
      captureMode,
    });
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.mode = 'paused';
    this.resetCaptureState();
    this.ringBuffer.clear();
    try {
      this.kws.dispose();
    } catch {
      // Ignore disposal errors during worker shutdown.
    }
    try {
      this.vad.dispose();
    } catch {
      // Ignore disposal errors during worker shutdown.
    }
  }
}
