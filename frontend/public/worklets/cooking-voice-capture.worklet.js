/* Culina Cooking Voice AudioWorkletProcessor
 * Captures mono microphone audio at hardware sampleRate (e.g. 48kHz / 44.1kHz),
 * applies a lightweight 1st-order low-pass pre-filter + linear downsampling to
 * 16,000 Hz mono Float32, and emits 512-sample (32ms) frames via Transferable
 * ArrayBuffer so the main thread and Worker perform zero extra copies.
 */

const TARGET_SAMPLE_RATE = 16000;
const FRAME_SAMPLES = 512;
const LEVEL_EMIT_INTERVAL_FRAMES = 3; // ~96ms (~10fps)

class CulinaCookingVoiceCaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this._sourceRate = typeof sampleRate === 'number' && sampleRate > 0 ? sampleRate : 48000;
    this._ratio = this._sourceRate / TARGET_SAMPLE_RATE;
    this._phase = 0;
    this._prevSample = 0;
    this._lpState = 0;
    // 1st-order low-pass alpha roughly cutting near 7.2kHz before 16kHz downsampling.
    const cutoffHz = Math.min(7200, this._sourceRate * 0.45);
    const rc = 1 / (2 * Math.PI * cutoffHz);
    const dt = 1 / this._sourceRate;
    this._lpAlpha = dt / (rc + dt);

    this._pending = new Float32Array(FRAME_SAMPLES);
    this._pendingOffset = 0;
    this._frameCounter = 0;
    this._paused = false;
    this._disposed = false;

    this.port.onmessage = (event) => {
      const data = event.data;
      if (!data) return;
      if (data.type === 'DISPOSE') {
        this._disposed = true;
        this._paused = true;
        this._pendingOffset = 0;
        if (typeof this.port.close === 'function') {
          this.port.close();
        }
        return;
      }
      if (data.type === 'SET_PAUSED') {
        this._paused = Boolean(data.paused);
        if (this._paused) {
          this._pendingOffset = 0;
          this._phase = 0;
        }
      }
    };
  }

  _pushOutputSample(sample) {
    this._pending[this._pendingOffset] = sample;
    this._pendingOffset += 1;
    if (this._pendingOffset < FRAME_SAMPLES) {
      return;
    }

    const frame = this._pending;
    this._pending = new Float32Array(FRAME_SAMPLES);
    this._pendingOffset = 0;
    this._frameCounter += 1;

    let rms = -1;
    if (this._frameCounter % LEVEL_EMIT_INTERVAL_FRAMES === 0) {
      let sumSquares = 0;
      for (let index = 0; index < frame.length; index += 1) {
        const value = frame[index];
        sumSquares += value * value;
      }
      rms = Math.sqrt(sumSquares / frame.length);
    }

    this.port.postMessage(
      {
        type: 'AUDIO_FRAME',
        samples: frame,
        rms,
      },
      [frame.buffer],
    );
  }

  process(inputs) {
    if (this._disposed) {
      return false;
    }
    if (this._paused) {
      return true;
    }
    const input = inputs[0];
    if (!input || input.length === 0) {
      return true;
    }
    const channel = input[0];
    if (!channel || channel.length === 0) {
      return true;
    }

    if (Math.abs(this._sourceRate - TARGET_SAMPLE_RATE) < 1) {
      for (let index = 0; index < channel.length; index += 1) {
        this._pushOutputSample(channel[index]);
      }
      return true;
    }

    // Apply 1st-order low-pass pre-filter and linear interpolation resampling.
    const alpha = this._lpAlpha;
    const ratio = this._ratio;
    let lp = this._lpState;
    let prev = this._prevSample;
    let phase = this._phase;

    for (let index = 0; index < channel.length; index += 1) {
      lp += alpha * (channel[index] - lp);
      while (phase < 1) {
        const interpolated = prev + (lp - prev) * phase;
        this._pushOutputSample(interpolated);
        phase += ratio;
      }
      phase -= 1;
      prev = lp;
    }

    this._lpState = lp;
    this._prevSample = prev;
    this._phase = phase;
    return true;
  }
}

registerProcessor('culina-cooking-voice-capture', CulinaCookingVoiceCaptureProcessor);
