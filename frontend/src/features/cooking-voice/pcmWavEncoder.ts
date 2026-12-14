export const DEFAULT_WAV_SAMPLE_RATE = 16000;
const WAV_HEADER_BYTES = 44;

function writeAscii(view: DataView, offset: number, text: string): void {
  for (let index = 0; index < text.length; index += 1) {
    view.setUint8(offset + index, text.charCodeAt(index));
  }
}

/**
 * Encodes mono Float32 PCM samples (normalized in [-1, 1]) into a standard
 * 44-byte RIFF/WAVE PCM16 ArrayBuffer accepted directly by Culina's STT API.
 */
export function encodePcm16WavBuffer(
  samples: Float32Array,
  sampleRate = DEFAULT_WAV_SAMPLE_RATE,
): ArrayBuffer {
  const safeSampleRate = Number.isFinite(sampleRate) && sampleRate > 0
    ? Math.round(sampleRate)
    : DEFAULT_WAV_SAMPLE_RATE;
  const dataBytes = samples.length * 2;
  const buffer = new ArrayBuffer(WAV_HEADER_BYTES + dataBytes);
  const view = new DataView(buffer);

  writeAscii(view, 0, 'RIFF');
  view.setUint32(4, 36 + dataBytes, true);
  writeAscii(view, 8, 'WAVE');
  writeAscii(view, 12, 'fmt ');
  view.setUint32(16, 16, true); // PCM fmt chunk size
  view.setUint16(20, 1, true); // PCM audio format
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, safeSampleRate, true);
  view.setUint32(28, safeSampleRate * 2, true); // byte rate = sampleRate * channels * bytesPerSample
  view.setUint16(32, 2, true); // block align
  view.setUint16(34, 16, true); // bits per sample
  writeAscii(view, 36, 'data');
  view.setUint32(40, dataBytes, true);

  let offset = WAV_HEADER_BYTES;
  for (let index = 0; index < samples.length; index += 1) {
    const raw = samples[index];
    const clamped = Number.isFinite(raw) ? Math.max(-1, Math.min(1, raw)) : 0;
    const pcm16 = clamped < 0 ? Math.round(clamped * 0x8000) : Math.round(clamped * 0x7fff);
    view.setInt16(offset, pcm16, true);
    offset += 2;
  }

  return buffer;
}

export function encodePcm16WavBlob(
  samples: Float32Array,
  sampleRate = DEFAULT_WAV_SAMPLE_RATE,
): Blob {
  return new Blob([encodePcm16WavBuffer(samples, sampleRate)], { type: 'audio/wav' });
}
