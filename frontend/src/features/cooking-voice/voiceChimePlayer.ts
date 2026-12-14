export type VoiceChimeKind = 'wake' | 'timeout' | 'error';

type ToneSegment = {
  frequencyHz: number;
  startOffsetSec: number;
  durationSec: number;
  peakGain: number;
};

const CHIME_SEQUENCES: Record<VoiceChimeKind, readonly ToneSegment[]> = {
  // Crisp warm two-note chime (~95ms total) so it does not mask one-shot speech.
  wake: [
    { frequencyHz: 659.25, startOffsetSec: 0, durationSec: 0.045, peakGain: 0.14 },
    { frequencyHz: 880, startOffsetSec: 0.045, durationSec: 0.055, peakGain: 0.16 },
  ],
  // Soft descending exit cue when listening times out without speech.
  timeout: [
    { frequencyHz: 523.25, startOffsetSec: 0, durationSec: 0.055, peakGain: 0.1 },
    { frequencyHz: 392, startOffsetSec: 0.055, durationSec: 0.07, peakGain: 0.08 },
  ],
  // Brief neutral low prompt for recoverable voice errors.
  error: [
    { frequencyHz: 349.23, startOffsetSec: 0, durationSec: 0.09, peakGain: 0.1 },
  ],
};

/**
 * Synthesizes short feedback chimes directly on the gesture-unlocked AudioContext.
 * Zero audio asset fetches, zero iOS HTMLAudio autoplay restrictions.
 */
export function playVoiceChime(audioContext: AudioContext | null | undefined, kind: VoiceChimeKind): boolean {
  if (
    !audioContext
    || audioContext.state !== 'running'
    || typeof audioContext.createOscillator !== 'function'
    || typeof audioContext.createGain !== 'function'
  ) {
    return false;
  }

  const tones = CHIME_SEQUENCES[kind];
  const baseTime = audioContext.currentTime;

  try {
    for (const tone of tones) {
      const oscillator = audioContext.createOscillator();
      const gain = audioContext.createGain();
      const startTime = baseTime + tone.startOffsetSec;
      const endTime = startTime + tone.durationSec;

      oscillator.type = 'sine';
      oscillator.frequency.setValueAtTime(tone.frequencyHz, startTime);

      gain.gain.setValueAtTime(0.0001, startTime);
      gain.gain.exponentialRampToValueAtTime(tone.peakGain, startTime + Math.min(0.012, tone.durationSec * 0.3));
      gain.gain.exponentialRampToValueAtTime(0.0001, endTime);

      oscillator.connect(gain);
      gain.connect(audioContext.destination);

      oscillator.start(startTime);
      oscillator.stop(endTime + 0.005);
      oscillator.onended = () => {
        try {
          oscillator.disconnect();
          gain.disconnect();
        } catch {
          // Ignore cleanup errors on already-closed contexts.
        }
      };
    }
    return true;
  } catch {
    return false;
  }
}
