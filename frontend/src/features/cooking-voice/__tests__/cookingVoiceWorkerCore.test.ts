import { describe, expect, it, vi } from 'vitest';
import {
  AudioRingBuffer,
  CookingVoiceWorkerCore,
  WORKER_SAMPLE_RATE,
  type KwsEngineAdapter,
  type VadEngineAdapter,
} from '../cookingVoiceWorkerCore';
import type { CookingVoiceWorkerOutboundMessage } from '../types';

const FRAME = 512; // 32ms at 16kHz

function makeFrame(amplitude: number): Float32Array {
  const frame = new Float32Array(FRAME);
  frame.fill(amplitude);
  return frame;
}

function createHarness(options?: {
  wakeOnKwsFrame?: number;
}) {
  let kwsFramesSeen = 0;
  const kws: KwsEngineAdapter = {
    acceptWaveform: vi.fn(() => {
      kwsFramesSeen += 1;
      if (options?.wakeOnKwsFrame && kwsFramesSeen === options.wakeOnKwsFrame) {
        return '小灶小灶';
      }
      return null;
    }),
    reset: vi.fn(),
    setThreshold: vi.fn(),
    dispose: vi.fn(),
  };

  let nextSpeech = false;
  const vad: VadEngineAdapter = {
    isSpeech: vi.fn(() => nextSpeech),
    reset: vi.fn(),
    setThreshold: vi.fn(),
    dispose: vi.fn(),
  };

  const events: CookingVoiceWorkerOutboundMessage[] = [];
  const core = new CookingVoiceWorkerCore({
    kws,
    vad,
    sensitivity: 'standard',
    onEvent: (event) => events.push(event),
  });

  const feedFrames = (count: number, speech: boolean, amplitude = speech ? 0.4 : 0.0) => {
    nextSpeech = speech;
    for (let index = 0; index < count; index += 1) {
      core.processFrame(makeFrame(amplitude));
    }
  };

  return { core, kws, vad, events, feedFrames };
}

describe('AudioRingBuffer', () => {
  it('wraps cleanly and slices exact sample ranges', () => {
    const ring = new AudioRingBuffer(10);
    ring.write(new Float32Array([0, 1, 2, 3, 4, 5]));
    ring.write(new Float32Array([6, 7, 8, 9, 10, 11, 12]));

    expect(ring.totalSamples).toBe(13);
    // Available range is [3, 13)
    expect(Array.from(ring.sliceRange(1, 7))).toEqual([3, 4, 5, 6]);
    expect(Array.from(ring.sliceRange(9, 13))).toEqual([9, 10, 11, 12]);
  });

  it('tracks bufferedSamples accurately after clear() before capacity is reached', () => {
    const ring = new AudioRingBuffer(20);
    ring.write(new Float32Array([1, 2, 3, 4, 5]));
    ring.clear();
    expect(Array.from(ring.sliceRange(0, 5))).toEqual([]);

    ring.write(new Float32Array([10, 20, 30, 40]));
    expect(ring.totalSamples).toBe(9);
    expect(Array.from(ring.sliceRange(5, 9))).toEqual([10, 20, 30, 40]);
    expect(Array.from(ring.sliceRange(2, 9))).toEqual([10, 20, 30, 40]);
  });
});

describe('CookingVoiceWorkerCore', () => {
  it('gates KWS behind VAD in standby, prepends 300ms onset pre-roll, holds 650ms hangover for Zipformer lookahead, and resets when idle', () => {
    const { kws, feedFrames } = createHarness();
    feedFrames(20, false, 0.05);
    expect(kws.acceptWaveform).not.toHaveBeenCalled();

    // First speech frame receives 300ms pre-roll (4800 samples) + current frame (512 samples) = 5312 samples
    feedFrames(3, true, 0.4);
    expect(kws.acceptWaveform).toHaveBeenCalledTimes(3);
    const firstChunk = vi.mocked(kws.acceptWaveform).mock.calls[0]?.[0];
    expect(firstChunk?.length).toBe(4800 + FRAME);
    const secondChunk = vi.mocked(kws.acceptWaveform).mock.calls[1]?.[0];
    expect(secondChunk?.length).toBe(FRAME);

    // Silence within 650ms hangover (~20 frames = 640ms) keeps feeding trailing frames so Zipformer2 flushes
    feedFrames(20, false, 0.0);
    expect(kws.acceptWaveform).toHaveBeenCalledTimes(23);
    expect(kws.reset).not.toHaveBeenCalled();

    // Once hangover expires (> 650ms), KWS resets and returns to zero-CPU sleep
    feedFrames(2, false, 0.0);
    expect(kws.acceptWaveform).toHaveBeenCalledTimes(23);
    expect(kws.reset).toHaveBeenCalledTimes(1);
  });

  it('captures one-shot utterance ("小灶小灶，帮我计时五分钟") including 500ms lookahead pre-roll and 200ms post-roll', () => {
    const { core, events, feedFrames } = createHarness({ wakeOnKwsFrame: 25 });

    // 25 speech frames (~800ms) trigger wake at 25*512 = 12800 samples so full 500ms pre-roll is available.
    feedFrames(25, true, 0.2);
    expect(events).toEqual([{ type: 'WAKE_DETECTED', keyword: '小灶小灶' }]);
    expect(core.currentMode).toBe('listening');

    // User keeps speaking continuously for ~640ms (20 frames), then pauses for 1.2s (38 frames).
    feedFrames(20, true, 0.5);
    feedFrames(38, false, 0.0);

    const wavEvent = events.find((item) => item.type === 'UTTERANCE_WAV');
    expect(wavEvent).toBeDefined();
    if (wavEvent && wavEvent.type === 'UTTERANCE_WAV') {
      expect(wavEvent.captureMode).toBe('one_shot');
      expect(wavEvent.wavBuffer.byteLength).toBeGreaterThan(44);
      // 500ms pre-roll + 640ms speech + 200ms post-roll ~= 1340ms
      expect(wavEvent.durationMs).toBeGreaterThanOrEqual(1200);
      expect(wavEvent.durationMs).toBeLessThanOrEqual(1500);
    }
    expect(core.currentMode).toBe('paused');
  });

  it('captures two-step utterance ("小灶小灶" -> pause -> "下一步") after the 600ms one-shot window', () => {
    const { events, feedFrames } = createHarness({ wakeOnKwsFrame: 2 });

    feedFrames(2, true, 0.2);
    expect(events[0]).toEqual({ type: 'WAKE_DETECTED', keyword: '小灶小灶' });

    // Silence for ~960ms (30 frames > 600ms one-shot window, < 5000ms listen timeout).
    feedFrames(30, false, 0.0);
    // User speaks command (~480ms = 15 frames), then pauses 1.2s (38 frames).
    feedFrames(15, true, 0.6);
    feedFrames(38, false, 0.0);

    const wavEvent = events.find((item) => item.type === 'UTTERANCE_WAV');
    expect(wavEvent).toBeDefined();
    if (wavEvent && wavEvent.type === 'UTTERANCE_WAV') {
      expect(wavEvent.captureMode).toBe('two_step');
      // 350ms pre-roll + 480ms speech + 200ms post-roll ~= 1030ms
      expect(wavEvent.durationMs).toBeGreaterThanOrEqual(900);
      expect(wavEvent.durationMs).toBeLessThanOrEqual(1200);
    }
  });

  it('emits LISTEN_TIMEOUT and returns to standby if user says nothing for 5 seconds after wake', () => {
    const { core, events, feedFrames } = createHarness({ wakeOnKwsFrame: 1 });

    feedFrames(1, true);
    expect(events[0]).toEqual({ type: 'WAKE_DETECTED', keyword: '小灶小灶' });

    // 5s = 80,000 samples -> 157 frames of 512 samples
    feedFrames(158, false);
    expect(events[1]).toEqual({ type: 'LISTEN_TIMEOUT' });
    expect(core.currentMode).toBe('standby');
  });

  it('enforces 12s max utterance cap so continuous kitchen speech cannot grow memory unbounded', () => {
    const { events, feedFrames } = createHarness({ wakeOnKwsFrame: 1 });

    feedFrames(1, true);
    // 13 seconds of continuous speech = ~407 frames
    feedFrames(410, true, 0.4);

    const wavEvent = events.find((item) => item.type === 'UTTERANCE_WAV');
    expect(wavEvent).toBeDefined();
    if (wavEvent && wavEvent.type === 'UTTERANCE_WAV') {
      expect(wavEvent.durationMs).toBeLessThanOrEqual(12000);
      expect(wavEvent.wavBuffer.byteLength).toBeLessThanOrEqual(44 + WORKER_SAMPLE_RATE * 12 * 2);
    }
  });

  it('ignores audio while playbackMuted is true to prevent TTS echo self-wake', () => {
    const { core, kws, vad, events, feedFrames } = createHarness({ wakeOnKwsFrame: 1 });

    core.setPlaybackMuted(true);
    feedFrames(10, true, 0.8);
    expect(vad.isSpeech).not.toHaveBeenCalled();
    expect(kws.acceptWaveform).not.toHaveBeenCalled();
    expect(events).toHaveLength(0);

    core.setPlaybackMuted(false);
    expect(kws.reset).toHaveBeenCalled();
    expect(vad.reset).toHaveBeenCalled();
  });

  it('supports 7s follow-up window without repeating wake word and times out cleanly', () => {
    const { core, events, feedFrames } = createHarness();

    core.setMode('followup');
    // Continuous speech >= 250ms (8 frames = 256ms) triggers follow-up capture
    feedFrames(12, true, 0.5);
    expect(events[0]).toEqual({ type: 'FOLLOWUP_SPEECH_STARTED' });
    feedFrames(38, false, 0.0);

    const wavEvent = events.find((item) => item.type === 'UTTERANCE_WAV');
    expect(wavEvent).toBeDefined();
    if (wavEvent && wavEvent.type === 'UTTERANCE_WAV') {
      expect(wavEvent.captureMode).toBe('followup');
    }

    // Re-enter followup and stay silent for 7s (219 frames) -> FOLLOWUP_TIMEOUT
    core.setMode('followup');
    feedFrames(220, false, 0.0);
    expect(events[events.length - 1]).toEqual({ type: 'FOLLOWUP_TIMEOUT' });
    expect(core.currentMode).toBe('standby');
  });

  it('hot-updates sensitivity thresholds, skips redundant same-value updates, and disposes idempotently', () => {
    const { core, kws, vad, feedFrames } = createHarness();
    // Initial sensitivity is 'standard'; re-setting 'standard' is a no-op.
    core.setSensitivity('standard');
    expect(kws.setThreshold).not.toHaveBeenCalled();
    expect(vad.setThreshold).not.toHaveBeenCalled();

    core.setSensitivity('noisy_kitchen');
    expect(kws.setThreshold).toHaveBeenCalledTimes(1);
    expect(kws.setThreshold).toHaveBeenCalledWith(0.35);
    expect(vad.setThreshold).toHaveBeenCalledTimes(1);
    expect(vad.setThreshold).toHaveBeenCalledWith(0.65);

    // Repeating 'noisy_kitchen' does not rebuild KWS/VAD sessions.
    core.setSensitivity('noisy_kitchen');
    expect(kws.setThreshold).toHaveBeenCalledTimes(1);
    expect(vad.setThreshold).toHaveBeenCalledTimes(1);

    core.dispose();
    core.dispose();
    expect(kws.dispose).toHaveBeenCalledTimes(1);
    expect(vad.dispose).toHaveBeenCalledTimes(1);

    // Post-dispose frames are safely ignored
    feedFrames(5, true);
    expect(vad.isSpeech).not.toHaveBeenCalled();
  });
});
