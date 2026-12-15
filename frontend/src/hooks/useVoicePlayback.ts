import { useCallback, useEffect, useRef, useState } from 'react';
import { aiVoiceApi } from '../api/aiVoiceApi';
import {
  hasOnsiteModelUsageOption,
  modelUsageErrorCodeFromReason,
} from '../features/model-usage/ModelUsageDegradationNotice';

// Matches backend SpeechRequest.text max_length=300 in backend/app/schemas/ai_audio.py.
const MAX_SPEECH_TEXT_LENGTH = 300;
// 46-byte silent 8kHz 16-bit mono PCM WAV used to prime a fallback <audio> element on iOS Safari.
const SILENT_WAV_DATA_URI =
  'data:audio/wav;base64,UklGRiYAAABXQVZFZm10IBAAAAABAAEARKwAAIhYAQACABAAZGF0YQIAAAAAAA==';

type WebkitAudioWindow = Window & typeof globalThis & {
  webkitAudioContext?: typeof AudioContext;
};

function normalizeSpeechText(raw: string): string {
  const collapsed = raw.replace(/\s+/g, ' ').trim();
  if (!collapsed) return '';
  const chars = Array.from(collapsed);
  if (chars.length <= MAX_SPEECH_TEXT_LENGTH) return collapsed;
  return chars.slice(0, MAX_SPEECH_TEXT_LENGTH).join('').trimEnd();
}

async function readBlobArrayBuffer(blob: Blob): Promise<ArrayBuffer> {
  if (typeof blob.arrayBuffer === 'function') {
    return blob.arrayBuffer();
  }
  return new Response(blob).arrayBuffer();
}

function getAudioContextCtor(): typeof AudioContext | null {
  if (typeof window === 'undefined') return null;
  const win = window as WebkitAudioWindow;
  return win.AudioContext ?? win.webkitAudioContext ?? null;
}

export function useVoicePlayback(options?: { available?: boolean }) {
  const available = options?.available ?? true;
  const [isSpeaking, setIsSpeaking] = useState(false);
  const [speakingText, setSpeakingText] = useState('');
  const [isEnabledState, setIsEnabledState] = useState(() => available);
  const [error, setError] = useState('');
  const [errorCode, setErrorCode] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const primedAudioRef = useRef<HTMLAudioElement | null>(null);
  const objectUrlRef = useRef<string>('');
  const audioContextRef = useRef<AudioContext | null>(null);
  const ownsAudioContextRef = useRef(false);
  const bufferSourceRef = useRef<AudioBufferSourceNode | null>(null);
  const speechAbortRef = useRef<AbortController | null>(null);
  const playbackIdRef = useRef(0);
  const isEnabled = available && isEnabledState;

  const setIsEnabled = useCallback((next: boolean | ((current: boolean) => boolean)) => {
    if (!available) {
      setIsEnabledState(false);
      return;
    }
    setIsEnabledState(next);
  }, [available]);

  const clearBufferSource = useCallback(() => {
    const source = bufferSourceRef.current;
    if (source) {
      source.onended = null;
      try {
        source.stop();
      } catch {
        // Ignore if source already finished or was not started.
      }
      try {
        source.disconnect();
      } catch {
        // Ignore disconnect errors on torn-down audio graphs.
      }
      bufferSourceRef.current = null;
    }
  }, []);

  const clearObjectAudio = useCallback(() => {
    const audio = audioRef.current;
    if (audio) {
      audio.onended = null;
      audio.onerror = null;
      audio.pause();
      audioRef.current = null;
    }
    if (objectUrlRef.current) {
      URL.revokeObjectURL(objectUrlRef.current);
      objectUrlRef.current = '';
    }
  }, []);

  const stop = useCallback(() => {
    playbackIdRef.current += 1;
    if (speechAbortRef.current) {
      speechAbortRef.current.abort();
      speechAbortRef.current = null;
    }
    clearBufferSource();
    clearObjectAudio();
    if (mountedRef.current) {
      setIsSpeaking(false);
      setSpeakingText('');
    }
  }, [clearBufferSource, clearObjectAudio]);

  const unlock = useCallback(async (externalAudioContext?: AudioContext | null): Promise<boolean> => {
    if (!mountedRef.current) return false;
    let unlocked = false;

    if (externalAudioContext && externalAudioContext.state !== 'closed') {
      if (ownsAudioContextRef.current && audioContextRef.current && audioContextRef.current !== externalAudioContext) {
        const previousOwned = audioContextRef.current;
        if (previousOwned.state !== 'closed') {
          void previousOwned.close().catch(() => undefined);
        }
      }
      audioContextRef.current = externalAudioContext;
      ownsAudioContextRef.current = false;
    } else if (!audioContextRef.current || audioContextRef.current.state === 'closed') {
      const AudioCtx = getAudioContextCtor();
      if (AudioCtx) {
        try {
          audioContextRef.current = new AudioCtx();
          ownsAudioContextRef.current = true;
        } catch {
          audioContextRef.current = null;
          ownsAudioContextRef.current = false;
        }
      }
    }

    // Kick off BOTH WebAudio resume and unmuted silent-WAV HTMLAudio play synchronously
    // inside the user gesture stack so iOS Safari grants playback permission to both paths.
    const ctx = audioContextRef.current;
    const resumePromise = (ctx && ctx.state !== 'closed' && (ctx.state === 'suspended' || (ctx.state as string) === 'interrupted'))
      ? Promise.resolve(ctx.resume()).catch(() => undefined)
      : Promise.resolve();

    let candidateAudio: HTMLAudioElement | null = null;
    let primeAudioPromise: Promise<boolean> = Promise.resolve(Boolean(primedAudioRef.current));
    if (typeof Audio !== 'undefined' && !primedAudioRef.current) {
      try {
        candidateAudio = new Audio(SILENT_WAV_DATA_URI);
        // SILENT_WAV_DATA_URI is already zero-amplitude silence; keep unmuted so iOS Safari
        // grants audible playback permission on this reusable fallback element.
        primeAudioPromise = Promise.resolve(candidateAudio.play()).then(
          () => true,
          () => false,
        );
      } catch {
        candidateAudio = null;
        primeAudioPromise = Promise.resolve(false);
      }
    }

    if (ctx && ctx.state !== 'closed') {
      try {
        if (typeof ctx.createBuffer === 'function' && typeof ctx.createBufferSource === 'function') {
          const silentBuffer = ctx.createBuffer(1, 1, 22050);
          const source = ctx.createBufferSource();
          source.buffer = silentBuffer;
          source.connect(ctx.destination);
          source.start(0);
        }
      } catch {
        // Ignore silent buffer unlock failure; resumePromise + HTMLAudio still run.
      }
    }

    const [, audioPrimed] = await Promise.all([resumePromise, primeAudioPromise]);
    if (!mountedRef.current) {
      candidateAudio?.pause();
      return false;
    }

    if (ctx && (ctx.state as string) === 'running') {
      unlocked = true;
    }
    if (candidateAudio) {
      if (audioPrimed) {
        candidateAudio.pause();
        primedAudioRef.current = candidateAudio;
        unlocked = true;
      } else {
        candidateAudio.pause();
      }
    } else if (primedAudioRef.current) {
      unlocked = true;
    }

    return unlocked;
  }, []);

  useEffect(() => {
    if (!available) {
      setIsEnabledState(false);
      stop();
    }
  }, [available, stop]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      stop();
      primedAudioRef.current = null;
      if (ownsAudioContextRef.current && audioContextRef.current && audioContextRef.current.state !== 'closed') {
        void audioContextRef.current.close().catch(() => undefined);
      }
      audioContextRef.current = null;
      ownsAudioContextRef.current = false;
    };
  }, [stop]);

  const speak = useCallback(async (text: string): Promise<boolean> => {
    if (!mountedRef.current || !available || !isEnabled) return false;
    const normalized = normalizeSpeechText(text);
    if (!normalized) return false;

    stop();
    const playbackId = playbackIdRef.current;
    const controller = new AbortController();
    speechAbortRef.current = controller;
    setError('');
    setErrorCode(null);

    try {
      const blob = await aiVoiceApi.synthesizeSpeech({
        surface: 'recipe_cook_page',
        text: normalized,
        signal: controller.signal,
      });
      if (speechAbortRef.current === controller) {
        speechAbortRef.current = null;
      }
      if (!mountedRef.current || playbackIdRef.current !== playbackId || controller.signal.aborted) {
        return false;
      }

      const ctx = audioContextRef.current;
      if (ctx && ctx.state !== 'closed' && typeof ctx.decodeAudioData === 'function') {
        try {
          if (ctx.state === 'suspended' || (ctx.state as string) === 'interrupted') {
            await ctx.resume();
          }
          if (!mountedRef.current || playbackIdRef.current !== playbackId || controller.signal.aborted) {
            return false;
          }
          // Only play through WebAudio if the context is actually running; otherwise
          // source.start(0) would stall silently and keep isSpeaking=true indefinitely.
          if ((ctx.state as string) === 'running') {
            const rawBytes = await readBlobArrayBuffer(blob);
            if (!mountedRef.current || playbackIdRef.current !== playbackId || controller.signal.aborted) {
              return false;
            }
            const decoded = await ctx.decodeAudioData(rawBytes.slice(0));
            if (!mountedRef.current || playbackIdRef.current !== playbackId || controller.signal.aborted) {
              return false;
            }
            if ((ctx.state as string) === 'running') {
              const source = ctx.createBufferSource();
              source.buffer = decoded;
              source.connect(ctx.destination);
              bufferSourceRef.current = source;
              source.onended = () => {
                if (mountedRef.current && playbackIdRef.current === playbackId) {
                  stop();
                }
              };
              setSpeakingText(normalized);
              setIsSpeaking(true);
              source.start(0);
              return true;
            }
          }
        } catch {
          if (!mountedRef.current || playbackIdRef.current !== playbackId || controller.signal.aborted) {
            return false;
          }
          clearBufferSource();
          // Fall back to HTMLAudio playback when WebAudio cannot decode or resume.
        }
      }

      const url = URL.createObjectURL(blob);
      objectUrlRef.current = url;
      const primed = primedAudioRef.current;
      const audio = primed ?? new Audio(url);
      if (primed) {
        primed.src = url;
      }
      audioRef.current = audio;
      audio.onended = () => {
        if (mountedRef.current && playbackIdRef.current === playbackId) {
          stop();
        }
      };
      audio.onerror = () => {
        if (mountedRef.current && playbackIdRef.current === playbackId) {
          setError('语音播报失败');
          stop();
        }
      };
      setSpeakingText(normalized);
      setIsSpeaking(true);
      await audio.play();
      if (!mountedRef.current || playbackIdRef.current !== playbackId || controller.signal.aborted) {
        return false;
      }
      return true;
    } catch (reason) {
      if (speechAbortRef.current === controller) {
        speechAbortRef.current = null;
      }
      if (!mountedRef.current || playbackIdRef.current !== playbackId || controller.signal.aborted) {
        return false;
      }
      const nextErrorCode = modelUsageErrorCodeFromReason(reason);
      setErrorCode(nextErrorCode);
      setError(
        hasOnsiteModelUsageOption(nextErrorCode, 'tts')
          ? ''
          : reason instanceof Error ? reason.message : '语音播报失败',
      );
      stop();
      return false;
    }
  }, [available, clearBufferSource, isEnabled, stop]);

  return {
    available,
    isEnabled,
    setIsEnabled,
    isSpeaking,
    speakingText,
    error,
    errorCode,
    speak,
    stop,
    unlock,
  };
}
