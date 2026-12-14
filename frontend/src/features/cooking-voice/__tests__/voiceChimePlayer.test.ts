import { describe, expect, it, vi } from 'vitest';
import { playVoiceChime } from '../voiceChimePlayer';

describe('voiceChimePlayer', () => {
  it('returns false when AudioContext is missing, closed, suspended, or interrupted', () => {
    expect(playVoiceChime(null, 'wake')).toBe(false);
    expect(playVoiceChime({ state: 'closed' } as unknown as AudioContext, 'wake')).toBe(false);
    expect(playVoiceChime({ state: 'suspended' } as unknown as AudioContext, 'wake')).toBe(false);
    expect(playVoiceChime({ state: 'interrupted' } as unknown as AudioContext, 'wake')).toBe(false);
  });

  it('synthesizes wake two-note chime and disconnects nodes onended', () => {
    const oscillators: Array<{
      type: OscillatorType;
      onended: (() => void) | null;
      frequency: { setValueAtTime: ReturnType<typeof vi.fn> };
      connect: ReturnType<typeof vi.fn>;
      disconnect: ReturnType<typeof vi.fn>;
      start: ReturnType<typeof vi.fn>;
      stop: ReturnType<typeof vi.fn>;
    }> = [];
    const gains: Array<{
      gain: {
        setValueAtTime: ReturnType<typeof vi.fn>;
        exponentialRampToValueAtTime: ReturnType<typeof vi.fn>;
      };
      connect: ReturnType<typeof vi.fn>;
      disconnect: ReturnType<typeof vi.fn>;
    }> = [];

    const fakeContext = {
      state: 'running',
      currentTime: 10,
      destination: {},
      createOscillator: vi.fn(() => {
        const osc = {
          type: 'sine' as OscillatorType,
          onended: null as (() => void) | null,
          frequency: { setValueAtTime: vi.fn() },
          connect: vi.fn(),
          disconnect: vi.fn(),
          start: vi.fn(),
          stop: vi.fn(),
        };
        oscillators.push(osc);
        return osc;
      }),
      createGain: vi.fn(() => {
        const gain = {
          gain: {
            setValueAtTime: vi.fn(),
            exponentialRampToValueAtTime: vi.fn(),
          },
          connect: vi.fn(),
          disconnect: vi.fn(),
        };
        gains.push(gain);
        return gain;
      }),
    };

    const ok = playVoiceChime(fakeContext as unknown as AudioContext, 'wake');
    expect(ok).toBe(true);
    expect(oscillators).toHaveLength(2);
    expect(gains).toHaveLength(2);
    expect(oscillators[0]?.start).toHaveBeenCalledWith(10);
    expect(oscillators[1]?.start).toHaveBeenCalledWith(10.045);

    oscillators[0]?.onended?.();
    expect(oscillators[0]?.disconnect).toHaveBeenCalledTimes(1);
    expect(gains[0]?.disconnect).toHaveBeenCalledTimes(1);
  });
});
