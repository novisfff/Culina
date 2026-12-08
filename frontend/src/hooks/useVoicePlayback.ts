import { useCallback, useEffect, useRef, useState } from 'react';
import { aiVoiceApi } from '../api/aiVoiceApi';
import {
  hasOnsiteModelUsageOption,
  modelUsageErrorCodeFromReason,
} from '../features/model-usage/ModelUsageDegradationNotice';

// Matches backend SpeechRequest.text max_length=300 in backend/app/schemas/ai_audio.py.
const MAX_SPEECH_TEXT_LENGTH = 300;

function normalizeSpeechText(raw: string): string {
  const collapsed = raw.replace(/\s+/g, ' ').trim();
  if (!collapsed) return '';
  const chars = Array.from(collapsed);
  if (chars.length <= MAX_SPEECH_TEXT_LENGTH) return collapsed;
  return chars.slice(0, MAX_SPEECH_TEXT_LENGTH).join('').trimEnd();
}

function isAbortError(reason: unknown): boolean {
  return reason instanceof DOMException && reason.name === 'AbortError';
}

export function useVoicePlayback() {
  const [isSpeaking, setIsSpeaking] = useState(false);
  const [isEnabled, setIsEnabled] = useState(true);
  const [error, setError] = useState('');
  const [errorCode, setErrorCode] = useState<string | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const objectUrlRef = useRef<string>('');
  const speechAbortRef = useRef<AbortController | null>(null);
  const playbackIdRef = useRef(0);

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
    clearObjectAudio();
    setIsSpeaking(false);
  }, [clearObjectAudio]);

  useEffect(() => () => {
    stop();
  }, [stop]);

  const speak = useCallback(async (text: string) => {
    if (!isEnabled) return;
    const normalized = normalizeSpeechText(text);
    if (!normalized) return;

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
      if (playbackIdRef.current !== playbackId || controller.signal.aborted) {
        return;
      }
      if (speechAbortRef.current === controller) {
        speechAbortRef.current = null;
      }
      const url = URL.createObjectURL(blob);
      objectUrlRef.current = url;
      const audio = new Audio(url);
      audioRef.current = audio;
      audio.onended = () => {
        if (playbackIdRef.current === playbackId) {
          stop();
        }
      };
      audio.onerror = () => {
        if (playbackIdRef.current === playbackId) {
          setError('语音播报失败');
          stop();
        }
      };
      setIsSpeaking(true);
      await audio.play();
    } catch (reason) {
      if (speechAbortRef.current === controller) {
        speechAbortRef.current = null;
      }
      if (playbackIdRef.current !== playbackId || controller.signal.aborted || isAbortError(reason)) {
        return;
      }
      const nextErrorCode = modelUsageErrorCodeFromReason(reason);
      setErrorCode(nextErrorCode);
      setError(
        hasOnsiteModelUsageOption(nextErrorCode, 'tts')
          ? ''
          : reason instanceof Error ? reason.message : '语音播报失败',
      );
      stop();
    }
  }, [isEnabled, stop]);

  return {
    isEnabled,
    setIsEnabled,
    isSpeaking,
    error,
    errorCode,
    speak,
    stop,
  };
}
