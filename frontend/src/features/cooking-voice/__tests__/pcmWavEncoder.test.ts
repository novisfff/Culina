import { describe, expect, it } from 'vitest';
import { encodePcm16WavBlob, encodePcm16WavBuffer } from '../pcmWavEncoder';

function readAscii(view: DataView, offset: number, length: number): string {
  let result = '';
  for (let index = 0; index < length; index += 1) {
    result += String.fromCharCode(view.getUint8(offset + index));
  }
  return result;
}

describe('pcmWavEncoder', () => {
  it('encodes 16kHz mono PCM16 WAV header and clamped sample values', () => {
    const samples = new Float32Array([-1.5, -1.0, 0.0, 0.5, 1.0, 2.5, Number.NaN]);
    const buffer = encodePcm16WavBuffer(samples, 16000);
    const view = new DataView(buffer);

    expect(buffer.byteLength).toBe(44 + samples.length * 2);
    expect(readAscii(view, 0, 4)).toBe('RIFF');
    expect(view.getUint32(4, true)).toBe(36 + samples.length * 2);
    expect(readAscii(view, 8, 4)).toBe('WAVE');
    expect(readAscii(view, 12, 4)).toBe('fmt ');
    expect(view.getUint32(16, true)).toBe(16);
    expect(view.getUint16(20, true)).toBe(1); // PCM
    expect(view.getUint16(22, true)).toBe(1); // mono
    expect(view.getUint32(24, true)).toBe(16000);
    expect(view.getUint32(28, true)).toBe(32000);
    expect(view.getUint16(32, true)).toBe(2);
    expect(view.getUint16(34, true)).toBe(16);
    expect(readAscii(view, 36, 4)).toBe('data');
    expect(view.getUint32(40, true)).toBe(samples.length * 2);

    expect(view.getInt16(44, true)).toBe(-32768);
    expect(view.getInt16(46, true)).toBe(-32768);
    expect(view.getInt16(48, true)).toBe(0);
    expect(view.getInt16(50, true)).toBe(16384);
    expect(view.getInt16(52, true)).toBe(32767);
    expect(view.getInt16(54, true)).toBe(32767);
    expect(view.getInt16(56, true)).toBe(0);
  });

  it('produces an audio/wav Blob', () => {
    const blob = encodePcm16WavBlob(new Float32Array(160), 16000);
    expect(blob.type).toBe('audio/wav');
    expect(blob.size).toBe(44 + 320);
  });
});
