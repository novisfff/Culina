import { useCallback, useEffect, useRef, useState } from 'react';
import { aiVoiceApi } from '../../api/aiVoiceApi';
import type { RecipeStep } from '../../api/types/recipe';
import type { CookingAssistantActionHandlers } from '../../components/recipes/cookingAssistantModel';
import type { useVoicePlayback } from '../../hooks/useVoicePlayback';
import {
  COOKING_VOICE_SENSITIVITY_STORAGE_KEY,
  readStringStorage,
  writeStringStorage,
} from '../../lib/storage';
import { loadCookingVoiceRuntime, type CookingVoiceRuntimeBundle } from './cookingVoiceRuntimeLoader';
import type {
  CookingVoiceErrorCode,
  CookingVoicePauseReason,
  CookingVoiceSensitivity,
  CookingVoiceState,
  CookingVoiceWakeEngine,
  VoiceModelLoadProgress,
} from './types';

const POST_SPEECH_COOLDOWN_MS = 300;
const FEEDBACK_AUTO_DISMISS_MS = 4500;
const FOLLOWUP_ARM_TTL_MS = 8000;

type WebkitAudioWindow = Window & typeof globalThis & {
  webkitAudioContext?: typeof AudioContext;
};

export type CookingVoiceAssistantBridge = {
  sendMessage: (text: string, options?: { openPanel?: boolean }) => Promise<void> | void;
  openPanel: () => void;
};

export type CookingVoiceFeedback = {
  tone: 'neutral' | 'success' | 'warning' | 'danger';
  text: string;
  transcript?: string;
  canOpenAssistant?: boolean;
};

export type UseCookingVoiceControlOptions = {
  sttAvailable: boolean;
  isPhoneViewport: boolean;
  currentStepIndex: number;
  cookSteps: RecipeStep[];
  activeTimerMode?: 'countup' | 'countdown';
  actions: CookingAssistantActionHandlers;
  playback: ReturnType<typeof useVoicePlayback>;
  assistantBridgeRef: { current: CookingVoiceAssistantBridge | null };
  isAssistantSending: boolean;
  runtimeLoader?: () => Promise<CookingVoiceRuntimeBundle>;
};

export type CookingVoiceControlValue = {
  state: CookingVoiceState;
  isActive: boolean;
  sttAvailable: boolean;
  sensitivity: CookingVoiceSensitivity;
  pauseReason: CookingVoicePauseReason | null;
  loadProgress: VoiceModelLoadProgress | null;
  level: number;
  errorCode: CookingVoiceErrorCode | null;
  errorMessage: string;
  feedback: CookingVoiceFeedback | null;
  speakingText?: string;
  enable: () => Promise<void>;
  disable: () => void;
  pause: (reason?: CookingVoicePauseReason) => void;
  resume: (options?: { silentOnError?: boolean }) => Promise<void>;
  stopSpeaking: () => void;
  setSensitivity: (next: CookingVoiceSensitivity) => void;
  pauseForManualMic: () => void;
  resumeFromManualMic: () => void;
  dismissFeedback: () => void;
};

function getAudioContextCtor(): typeof AudioContext | null {
  if (typeof window === 'undefined') return null;
  const win = window as WebkitAudioWindow;
  return win.AudioContext ?? win.webkitAudioContext ?? null;
}

function isAbortError(reason: unknown): boolean {
  return (
    (reason instanceof DOMException && reason.name === 'AbortError')
    || (reason instanceof Error && reason.name === 'AbortError')
  );
}

function extractErrorCode(reason: unknown): CookingVoiceErrorCode {
  if (reason && typeof reason === 'object' && 'code' in reason && typeof (reason as { code?: unknown }).code === 'string') {
    return (reason as { code: CookingVoiceErrorCode }).code;
  }
  return 'worker_init_failed';
}

function readStoredSensitivity(): CookingVoiceSensitivity {
  const stored = readStringStorage(COOKING_VOICE_SENSITIVITY_STORAGE_KEY, 'standard');
  return stored === 'noisy_kitchen' ? 'noisy_kitchen' : 'standard';
}

function isAppleMobileWebKit(): boolean {
  if (typeof navigator === 'undefined') return false;
  const ua = navigator.userAgent || '';
  if (/iP(?:hone|ad|od)/i.test(ua)) return true;
  // iPadOS 13+ Safari reports MacIntel with multi-touch support.
  return navigator.platform === 'MacIntel' && (navigator.maxTouchPoints ?? 0) > 1;
}

export function useCookingVoiceControl(options: UseCookingVoiceControlOptions): CookingVoiceControlValue {
  const {
    sttAvailable,
    isPhoneViewport,
    currentStepIndex,
    cookSteps,
    activeTimerMode,
    actions,
    playback,
    assistantBridgeRef,
    isAssistantSending,
    runtimeLoader = loadCookingVoiceRuntime,
  } = options;

  const [state, setState] = useState<CookingVoiceState>('off');
  const [sensitivity, setSensitivityState] = useState<CookingVoiceSensitivity>(() => readStoredSensitivity());
  const [pauseReason, setPauseReason] = useState<CookingVoicePauseReason | null>(null);
  const [loadProgress, setLoadProgress] = useState<VoiceModelLoadProgress | null>(null);
  const [level, setLevel] = useState(0);
  const [errorCode, setErrorCode] = useState<CookingVoiceErrorCode | null>(null);
  const [errorMessage, setErrorMessage] = useState('');
  const [feedback, setFeedback] = useState<CookingVoiceFeedback | null>(null);

  const mountedRef = useRef(true);
  const stateRef = useRef<CookingVoiceState>('off');
  const sensitivityRef = useRef<CookingVoiceSensitivity>(sensitivity);
  sensitivityRef.current = sensitivity;
  const pauseReasonRef = useRef<CookingVoicePauseReason | null>(pauseReason);

  // Update refs synchronously alongside React state so native callbacks firing in
  // the same tick (before React 18 commits) never observe a stale stateRef.
  const setVoiceState = useCallback((next: CookingVoiceState) => {
    stateRef.current = next;
    setState(next);
  }, []);

  const setVoicePauseReason = useCallback((next: CookingVoicePauseReason | null) => {
    pauseReasonRef.current = next;
    setPauseReason(next);
  }, []);

  // Keep latest cook context & handlers in refs so Worker callbacks never capture stale closures.
  const latestContextRef = useRef({
    currentStepIndex,
    cookSteps,
    activeTimerMode,
    isPhoneViewport,
    actions,
    playback,
  });
  latestContextRef.current = {
    currentStepIndex,
    cookSteps,
    activeTimerMode,
    isPhoneViewport,
    actions,
    playback,
  };

  const sessionEpochRef = useRef(0);
  const engineRef = useRef<CookingVoiceWakeEngine | null>(null);
  const runtimeRef = useRef<CookingVoiceRuntimeBundle | null>(null);
  const audioContextRef = useRef<AudioContext | null>(null);
  const startAbortRef = useRef<AbortController | null>(null);
  const sttAbortRef = useRef<AbortController | null>(null);
  const cooldownTimerRef = useRef<number | null>(null);
  const feedbackTimerRef = useRef<number | null>(null);
  const followupArmTimerRef = useRef<number | null>(null);
  const resumeTokenRef = useRef(0);
  const activeResumeTokenRef = useRef<number | null>(null);
  const wasSpeakingRef = useRef(false);
  const wasAssistantSendingRef = useRef(false);
  const awaitingAiReplyRef = useRef(false);
  const relistenAfterSpeechRef = useRef(false);
  const enterFollowupAfterTurnRef = useRef(false);

  const clearCooldownTimer = useCallback(() => {
    if (cooldownTimerRef.current !== null) {
      window.clearTimeout(cooldownTimerRef.current);
      cooldownTimerRef.current = null;
    }
  }, []);

  const clearFeedbackTimer = useCallback(() => {
    if (feedbackTimerRef.current !== null) {
      window.clearTimeout(feedbackTimerRef.current);
      feedbackTimerRef.current = null;
    }
  }, []);

  const clearFollowupArmTimer = useCallback(() => {
    if (followupArmTimerRef.current !== null) {
      window.clearTimeout(followupArmTimerRef.current);
      followupArmTimerRef.current = null;
    }
  }, []);

  const disarmFollowup = useCallback(() => {
    clearFollowupArmTimer();
    enterFollowupAfterTurnRef.current = false;
  }, [clearFollowupArmTimer]);

  const armFollowupTtl = useCallback((epoch: number) => {
    clearFollowupArmTimer();
    if (!enterFollowupAfterTurnRef.current) return;
    followupArmTimerRef.current = window.setTimeout(() => {
      followupArmTimerRef.current = null;
      if (!mountedRef.current || sessionEpochRef.current !== epoch) return;
      if (!latestContextRef.current.playback.isSpeaking) {
        enterFollowupAfterTurnRef.current = false;
      }
    }, FOLLOWUP_ARM_TTL_MS);
  }, [clearFollowupArmTimer]);

  const showTransientFeedback = useCallback((next: CookingVoiceFeedback, autoDismiss = true) => {
    clearFeedbackTimer();
    setFeedback(next);
    if (autoDismiss) {
      feedbackTimerRef.current = window.setTimeout(() => {
        feedbackTimerRef.current = null;
        if (mountedRef.current) {
          setFeedback((current) => (current === next ? null : current));
        }
      }, FEEDBACK_AUTO_DISMISS_MS);
    }
  }, [clearFeedbackTimer]);

  const dismissFeedback = useCallback(() => {
    clearFeedbackTimer();
    setFeedback(null);
  }, [clearFeedbackTimer]);

  const teardownResources = useCallback(() => {
    sessionEpochRef.current += 1;
    clearCooldownTimer();
    resumeTokenRef.current += 1;
    activeResumeTokenRef.current = null;
    awaitingAiReplyRef.current = false;
    relistenAfterSpeechRef.current = false;
    disarmFollowup();

    if (startAbortRef.current) {
      startAbortRef.current.abort();
      startAbortRef.current = null;
    }
    if (sttAbortRef.current) {
      sttAbortRef.current.abort();
      sttAbortRef.current = null;
    }

    const engine = engineRef.current;
    engineRef.current = null;
    if (engine) {
      void engine.dispose().catch(() => undefined);
    }

    const ctx = audioContextRef.current;
    audioContextRef.current = null;
    if (ctx && ctx.state !== 'closed') {
      void ctx.close().catch(() => undefined);
    }
  }, [clearCooldownTimer, disarmFollowup]);

  const disable = useCallback(() => {
    teardownResources();
    if (!mountedRef.current) return;
    setVoiceState('off');
    setVoicePauseReason(null);
    setLoadProgress(null);
    setLevel(0);
    setErrorCode(null);
    setErrorMessage('');
  }, [setVoicePauseReason, setVoiceState, teardownResources]);

  const pause = useCallback((reason: CookingVoicePauseReason = 'manual') => {
    const current = stateRef.current;
    if (current === 'off' || current === 'error' || current === 'loading_models') return;
    clearCooldownTimer();
    resumeTokenRef.current += 1;
    activeResumeTokenRef.current = null;
    if (sttAbortRef.current) {
      sttAbortRef.current.abort();
      sttAbortRef.current = null;
    }
    awaitingAiReplyRef.current = false;
    relistenAfterSpeechRef.current = false;
    disarmFollowup();
    engineRef.current?.pause();
    if (!latestContextRef.current.playback.isSpeaking) {
      engineRef.current?.setPlaybackMuted(false);
    }
    setVoicePauseReason(reason);
    setLevel(0);
    setVoiceState('paused');
  }, [clearCooldownTimer, disarmFollowup, setVoicePauseReason, setVoiceState]);

  const resume = useCallback(async (resumeOptions?: { silentOnError?: boolean }) => {
    const engine = engineRef.current;
    if (!engine || stateRef.current !== 'paused') return;
    const epoch = sessionEpochRef.current;
    const resumeToken = ++resumeTokenRef.current;
    activeResumeTokenRef.current = resumeToken;
    try {
      const ctx = audioContextRef.current;
      if (ctx) {
        void latestContextRef.current.playback.unlock(ctx);
      }
      // Sync playback mute bit before resuming so a pause-during-speaking transition
      // can never leave workerCore.playbackMuted stuck at true.
      engine.setPlaybackMuted(latestContextRef.current.playback.isSpeaking);
      const resumed = await engine.resume();
      if (
        !mountedRef.current
        || sessionEpochRef.current !== epoch
        || resumeTokenRef.current !== resumeToken
        || !resumed
      ) {
        return;
      }
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
        engine.pause();
        setVoicePauseReason('background');
        setVoiceState('paused');
        return;
      }
      engine.setPlaybackMuted(latestContextRef.current.playback.isSpeaking);
      setVoicePauseReason(null);
      setErrorCode(null);
      setErrorMessage('');
      setVoiceState(latestContextRef.current.playback.isSpeaking ? 'speaking' : 'standby');
    } catch (reason) {
      if (
        !mountedRef.current
        || sessionEpochRef.current !== epoch
        || resumeTokenRef.current !== resumeToken
      ) {
        return;
      }
      if (resumeOptions?.silentOnError) {
        // Stay gracefully in paused state so user can tap once to resume with a user gesture.
        return;
      }
      const code = extractErrorCode(reason);
      const message = reason instanceof Error ? reason.message : '恢复语音唤醒失败';
      setErrorCode(code);
      setErrorMessage(message);
      setVoiceState('error');
    } finally {
      if (activeResumeTokenRef.current === resumeToken) {
        activeResumeTokenRef.current = null;
      }
    }
  }, [setVoicePauseReason, setVoiceState]);

  const stopSpeaking = useCallback(() => {
    disarmFollowup();
    relistenAfterSpeechRef.current = false;
    latestContextRef.current.playback.stop();
  }, [disarmFollowup]);

  const setSensitivity = useCallback((next: CookingVoiceSensitivity) => {
    if (next === sensitivityRef.current) return;
    setSensitivityState(next);
    sensitivityRef.current = next;
    writeStringStorage(COOKING_VOICE_SENSITIVITY_STORAGE_KEY, next);
    engineRef.current?.setSensitivity(next);
  }, []);

  const pauseForManualMic = useCallback(() => {
    const current = stateRef.current;
    if (
      current === 'standby'
      || current === 'listening'
      || current === 'processing'
      || current === 'speaking'
      || current === 'followup'
    ) {
      pause('manual_mic');
    }
  }, [pause]);

  const resumeFromManualMic = useCallback(() => {
    if (stateRef.current === 'paused' && pauseReasonRef.current === 'manual_mic') {
      void resume();
    }
  }, [resume]);

  const returnToStandby = useCallback((epoch: number) => {
    if (!mountedRef.current || sessionEpochRef.current !== epoch) return;
    if (stateRef.current === 'off' || stateRef.current === 'paused' || stateRef.current === 'error') {
      return;
    }
    setLevel(0);
    setVoiceState('standby');
    engineRef.current?.enterStandby();
  }, [setVoiceState]);

  const finishTurnToNextMode = useCallback((epoch: number) => {
    if (!mountedRef.current || sessionEpochRef.current !== epoch) return;
    if (stateRef.current === 'off' || stateRef.current === 'paused' || stateRef.current === 'error') {
      return;
    }
    setLevel(0);
    if (relistenAfterSpeechRef.current) {
      relistenAfterSpeechRef.current = false;
      setVoiceState('listening');
      engineRef.current?.enterListening();
      return;
    }
    if (enterFollowupAfterTurnRef.current) {
      disarmFollowup();
      setVoiceState('followup');
      engineRef.current?.enterFollowup();
      return;
    }
    setVoiceState('standby');
    engineRef.current?.enterStandby();
  }, [disarmFollowup, setVoiceState]);

  const speakWithEchoGuard = useCallback(async (
    epoch: number,
    speechText: string,
    options?: { relistenAfter?: boolean; followupAfter?: boolean },
  ) => {
    const latest = latestContextRef.current;
    clearFollowupArmTimer();
    relistenAfterSpeechRef.current = Boolean(options?.relistenAfter);
    enterFollowupAfterTurnRef.current = Boolean(options?.followupAfter);

    if (!speechText || !latest.playback.isEnabled || !latest.playback.available) {
      finishTurnToNextMode(epoch);
      return;
    }

    engineRef.current?.setPlaybackMuted(true);
    setVoiceState('speaking');

    const started = await latest.playback.speak(speechText);
    if (!mountedRef.current || sessionEpochRef.current !== epoch) return;
    if (stateRef.current === 'off' || stateRef.current === 'paused' || stateRef.current === 'error') {
      if (!started) {
        engineRef.current?.setPlaybackMuted(false);
        relistenAfterSpeechRef.current = false;
        disarmFollowup();
      }
      return;
    }

    // When `started === true`, playback is active (even before React commits isSpeaking=true);
    // the isSpeaking true->false effect owns the 300ms cooldown unmute + standby/followup/relisten transition.
    if (!started) {
      engineRef.current?.setPlaybackMuted(false);
      finishTurnToNextMode(epoch);
    }
  }, [clearFollowupArmTimer, disarmFollowup, finishTurnToNextMode, setVoiceState]);

  const isStoppedOrPaused = () => stateRef.current === 'off' || stateRef.current === 'paused';

  const handleUtteranceWav = useCallback(async (epoch: number, wavBlob: Blob) => {
    if (!mountedRef.current || sessionEpochRef.current !== epoch) return;
    if (isStoppedOrPaused()) return;

    disarmFollowup();
    relistenAfterSpeechRef.current = false;
    if (sttAbortRef.current) {
      sttAbortRef.current.abort();
    }
    const controller = new AbortController();
    sttAbortRef.current = controller;
    setLevel(0);
    setVoiceState('processing');

    try {
      const response = await aiVoiceApi.transcribeAudio({
        file: wavBlob,
        filename: 'cooking-voice.wav',
        surface: 'recipe_cook_page',
        languageHint: 'zh',
        signal: controller.signal,
      });

      if (sttAbortRef.current === controller) {
        sttAbortRef.current = null;
      }
      if (
        !mountedRef.current
        || sessionEpochRef.current !== epoch
        || controller.signal.aborted
        || isStoppedOrPaused()
      ) {
        return;
      }

      const rawText = (response.text ?? '').trim();
      const runtime = runtimeRef.current;
      if (!rawText || !runtime) {
        showTransientFeedback({ tone: 'neutral', text: '没听清，可以再喊一次「小灶小灶」' });
        returnToStandby(epoch);
        return;
      }

      const latest = latestContextRef.current;
      const decision = runtime.routeCommand(rawText, {
        currentStepIndex: latest.currentStepIndex,
        stepCount: latest.cookSteps.length,
        cookSteps: latest.cookSteps,
        isPhoneViewport: latest.isPhoneViewport,
        activeTimerMode: latest.activeTimerMode,
      });

      if (decision.kind === 'empty_wake_only') {
        showTransientFeedback({ tone: 'neutral', text: decision.toastText });
        await speakWithEchoGuard(epoch, decision.speechText, { relistenAfter: true });
        return;
      }

      if (decision.kind === 'local_action') {
        if (decision.action === 'stop_speaking') {
          disarmFollowup();
          relistenAfterSpeechRef.current = false;
          latest.playback.stop();
          showTransientFeedback({ tone: 'neutral', text: decision.toastText, transcript: decision.cleanedText });
          returnToStandby(epoch);
          return;
        }
        if (decision.action === 'pause_voice') {
          showTransientFeedback({ tone: 'neutral', text: decision.toastText, transcript: decision.cleanedText });
          pause('manual');
          return;
        }
        if (decision.action === 'disable_voice') {
          showTransientFeedback({ tone: 'neutral', text: decision.toastText, transcript: decision.cleanedText });
          disable();
          return;
        }

        decision.execute(latest.actions);
        showTransientFeedback({
          tone: 'success',
          text: decision.toastText,
          transcript: decision.cleanedText,
        });

        await speakWithEchoGuard(epoch, decision.speechText, { followupAfter: true });
        return;
      }

      if (decision.kind === 'high_risk_guard') {
        showTransientFeedback({
          tone: 'warning',
          text: decision.toastText,
          transcript: decision.cleanedText,
          canOpenAssistant: true,
        }, false);
        const bridge = assistantBridgeRef.current;
        if (bridge) {
          awaitingAiReplyRef.current = true;
          void Promise.resolve(bridge.sendMessage(decision.cleanedText, { openPanel: true }))
            .finally(() => {
              if (!mountedRef.current || sessionEpochRef.current !== epoch) return;
              if (awaitingAiReplyRef.current) {
                awaitingAiReplyRef.current = false;
                if (!latestContextRef.current.playback.isSpeaking) {
                  returnToStandby(epoch);
                }
              }
            });
        } else {
          await speakWithEchoGuard(epoch, decision.speechText);
        }
        return;
      }

      // ai_fallback -> delegate to CookingAssistantPanel stream
      const bridge = assistantBridgeRef.current;
      if (!bridge) {
        showTransientFeedback({ tone: 'warning', text: '小灶助手暂未就绪，请先打开烹饪助手重试' });
        returnToStandby(epoch);
        return;
      }

      showTransientFeedback({
        tone: 'neutral',
        text: `已问小灶：${decision.cleanedText}`,
        transcript: decision.cleanedText,
        canOpenAssistant: true,
      }, false);
      clearFollowupArmTimer();
      enterFollowupAfterTurnRef.current = true;
      awaitingAiReplyRef.current = true;
      let aiSendFailed = false;
      void Promise.resolve(
        bridge.sendMessage(decision.cleanedText, { openPanel: !latest.isPhoneViewport }),
      ).catch(() => {
        aiSendFailed = true;
        disarmFollowup();
      }).finally(() => {
        if (!mountedRef.current || sessionEpochRef.current !== epoch) return;
        if (awaitingAiReplyRef.current) {
          awaitingAiReplyRef.current = false;
          const currentPlayback = latestContextRef.current.playback;
          if (!currentPlayback.isSpeaking) {
            if (aiSendFailed) {
              returnToStandby(epoch);
            } else if (currentPlayback.isEnabled && currentPlayback.available) {
              // Keep enterFollowupAfterTurnRef bounded while async TTS synthesizes; stay in standby until speaking starts.
              armFollowupTtl(epoch);
              returnToStandby(epoch);
            } else {
              finishTurnToNextMode(epoch);
            }
          }
        }
      });
    } catch (reason) {
      if (sttAbortRef.current === controller) {
        sttAbortRef.current = null;
      }
      if (
        !mountedRef.current
        || sessionEpochRef.current !== epoch
        || controller.signal.aborted
        || isAbortError(reason)
        || isStoppedOrPaused()
      ) {
        return;
      }
      engineRef.current?.playChime('error');
      const message = reason instanceof Error && reason.message ? reason.message : '语音识别失败，请再试一次';
      showTransientFeedback({ tone: 'danger', text: message });
      returnToStandby(epoch);
    }
  }, [armFollowupTtl, assistantBridgeRef, clearFollowupArmTimer, disable, disarmFollowup, finishTurnToNextMode, pause, returnToStandby, setVoiceState, showTransientFeedback, speakWithEchoGuard]);

  const enable = useCallback(async () => {
    if (!mountedRef.current) return;
    if (stateRef.current === 'loading_models' || stateRef.current === 'standby' || stateRef.current === 'listening') {
      return;
    }

    if (!sttAvailable) {
      setErrorCode('stt_unavailable');
      setErrorMessage('尚未配置语音识别模型，请在家庭模型设置中配置后使用');
      setVoiceState('error');
      return;
    }

    if (typeof window !== 'undefined' && window.isSecureContext === false) {
      setErrorCode('insecure_context');
      setErrorMessage('免提语音唤醒需要 HTTPS 安全连接');
      setVoiceState('error');
      return;
    }

    const AudioCtx = getAudioContextCtor();
    if (!AudioCtx || typeof navigator === 'undefined' || !navigator.mediaDevices?.getUserMedia) {
      setErrorCode('unsupported_browser');
      setErrorMessage('当前浏览器不支持免提语音唤醒，可继续点击麦克风手动提问');
      setVoiceState('error');
      return;
    }

    // Tear down any previous stale attempt before allocating new resources.
    teardownResources();
    const epoch = sessionEpochRef.current;

    // Create & unlock AudioContext + playback synchronously inside the user gesture stack (iOS Safari).
    let sharedContext: AudioContext;
    try {
      sharedContext = new AudioCtx();
      audioContextRef.current = sharedContext;
    } catch {
      setErrorCode('unsupported_browser');
      setErrorMessage('无法初始化音频上下文');
      setVoiceState('error');
      return;
    }
    void latestContextRef.current.playback.unlock(sharedContext);

    const startController = new AbortController();
    startAbortRef.current = startController;
    setErrorCode(null);
    setErrorMessage('');
    setVoicePauseReason(null);
    setLoadProgress({ loadedBytes: 0, totalBytes: 0, percent: 0, fromCache: true });
    setVoiceState('loading_models');

    try {
      const runtime = await runtimeLoader();
      if (!mountedRef.current || sessionEpochRef.current !== epoch || startController.signal.aborted) {
        return;
      }
      runtimeRef.current = runtime;

      const engine = runtime.createEngine({
        onModelProgress: (progress) => {
          if (!mountedRef.current || sessionEpochRef.current !== epoch) return;
          setLoadProgress(progress);
        },
        onWakeDetected: () => {
          if (!mountedRef.current || sessionEpochRef.current !== epoch) return;
          if (stateRef.current === 'paused' || stateRef.current === 'off') return;
          disarmFollowup();
          latestContextRef.current.playback.stop();
          engineRef.current?.playChime('wake');
          setVoiceState('listening');
        },
        onFollowupSpeechStarted: () => {
          if (!mountedRef.current || sessionEpochRef.current !== epoch) return;
          if (stateRef.current !== 'followup') return;
          setVoiceState('listening');
        },
        onUtteranceWav: (wavBlob) => {
          void handleUtteranceWav(epoch, wavBlob);
        },
        onListenTimeout: () => {
          if (!mountedRef.current || sessionEpochRef.current !== epoch) return;
          if (stateRef.current !== 'listening') return;
          engineRef.current?.playChime('timeout');
          setLevel(0);
          setVoiceState('standby');
        },
        onFollowupTimeout: () => {
          if (!mountedRef.current || sessionEpochRef.current !== epoch) return;
          if (stateRef.current !== 'followup') return;
          setLevel(0);
          setVoiceState('standby');
        },
        onLevel: (rms) => {
          if (!mountedRef.current || sessionEpochRef.current !== epoch) return;
          if (stateRef.current === 'listening') {
            setLevel(Math.min(1, rms * 6));
          }
        },
        onInterrupted: (reason) => {
          if (!mountedRef.current || sessionEpochRef.current !== epoch) return;
          clearCooldownTimer();
          if (sttAbortRef.current) {
            sttAbortRef.current.abort();
            sttAbortRef.current = null;
          }
          awaitingAiReplyRef.current = false;
          relistenAfterSpeechRef.current = false;
          disarmFollowup();
          if (!latestContextRef.current.playback.isSpeaking) {
            engineRef.current?.setPlaybackMuted(false);
          }
          setVoicePauseReason(reason);
          setLevel(0);
          setVoiceState('paused');
        },
        onError: (code, message) => {
          if (!mountedRef.current || sessionEpochRef.current !== epoch) return;
          teardownResources();
          setErrorCode(code);
          setErrorMessage(message);
          setVoiceState('error');
        },
      });
      engineRef.current = engine;

      const startSensitivity = sensitivityRef.current;
      await engine.start({
        audioContext: sharedContext,
        sensitivity: startSensitivity,
        signal: startController.signal,
      });

      if (startAbortRef.current === startController) {
        startAbortRef.current = null;
      }
      if (!mountedRef.current || sessionEpochRef.current !== epoch || startController.signal.aborted) {
        return;
      }

      if (sensitivityRef.current !== startSensitivity) {
        engine.setSensitivity(sensitivityRef.current);
      }

      setLoadProgress(null);
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
        engine.pause();
        setVoicePauseReason('background');
        setVoiceState('paused');
        return;
      }

      setVoiceState('standby');
      showTransientFeedback({ tone: 'success', text: '免提唤醒已开启，喊「小灶小灶」即可说话' });
    } catch (reason) {
      if (startAbortRef.current === startController) {
        startAbortRef.current = null;
      }
      if (!mountedRef.current || sessionEpochRef.current !== epoch || startController.signal.aborted || isAbortError(reason)) {
        return;
      }
      const code = extractErrorCode(reason);
      const message = reason instanceof Error ? reason.message : '启动免提语音唤醒失败';
      teardownResources();
      setLoadProgress(null);
      setErrorCode(code);
      setErrorMessage(message);
      setVoiceState('error');
    }
  }, [clearCooldownTimer, disarmFollowup, handleUtteranceWav, runtimeLoader, setVoicePauseReason, setVoiceState, showTransientFeedback, sttAvailable, teardownResources]);

  // Synchronize playback.isSpeaking with Worker echo-suppression mute & 300ms tail cooldown.
  useEffect(() => {
    const isSpeaking = playback.isSpeaking;
    const wasSpeaking = wasSpeakingRef.current;
    wasSpeakingRef.current = isSpeaking;

    const current = stateRef.current;
    if (current === 'off' || current === 'error' || current === 'loading_models') {
      return;
    }

    // Even while paused (e.g. interrupted by manual mic during playback), always
    // unmute the worker once TTS stops so resuming later never stays silently muted.
    if (current === 'paused') {
      if (!isSpeaking && wasSpeaking) {
        clearCooldownTimer();
        engineRef.current?.setPlaybackMuted(false);
      }
      return;
    }

    if (isSpeaking && !wasSpeaking) {
      clearCooldownTimer();
      clearFollowupArmTimer();
      engineRef.current?.setPlaybackMuted(true);
      setLevel(0);
      setVoiceState('speaking');
      return;
    }

    if (!isSpeaking && wasSpeaking) {
      const epoch = sessionEpochRef.current;
      clearCooldownTimer();
      cooldownTimerRef.current = window.setTimeout(() => {
        cooldownTimerRef.current = null;
        if (!mountedRef.current || sessionEpochRef.current !== epoch) return;
        if (latestContextRef.current.playback.isSpeaking) return;
        if (stateRef.current === 'off' || stateRef.current === 'error') {
          return;
        }
        engineRef.current?.setPlaybackMuted(false);
        if (stateRef.current === 'paused') {
          return;
        }
        finishTurnToNextMode(epoch);
      }, POST_SPEECH_COOLDOWN_MS);
    }
  }, [clearCooldownTimer, clearFollowupArmTimer, finishTurnToNextMode, playback.isSpeaking, setVoiceState]);

  // Disarm pending follow-up if TTS fails or gets muted before speaking starts.
  useEffect(() => {
    if (!playback.isSpeaking && (playback.error || playback.errorCode || !playback.isEnabled)) {
      disarmFollowup();
    }
  }, [disarmFollowup, playback.error, playback.errorCode, playback.isEnabled, playback.isSpeaking]);

  // Sync AI stream completion when TTS is off so state transitions cleanly into followup or standby.
  useEffect(() => {
    const wasSending = wasAssistantSendingRef.current;
    wasAssistantSendingRef.current = isAssistantSending;
    if (wasSending && !isAssistantSending && awaitingAiReplyRef.current) {
      awaitingAiReplyRef.current = false;
      if (!playback.isSpeaking && stateRef.current === 'processing') {
        if (playback.isEnabled && playback.available) {
          armFollowupTtl(sessionEpochRef.current);
          returnToStandby(sessionEpochRef.current);
        } else {
          finishTurnToNextMode(sessionEpochRef.current);
        }
      }
    }
  }, [armFollowupTtl, finishTurnToNextMode, isAssistantSending, playback.available, playback.isEnabled, playback.isSpeaking, returnToStandby]);

  // Pause cleanly when backgrounded (iOS Safari cuts mic in background); auto-resume on non-Apple foreground.
  useEffect(() => {
    if (typeof document === 'undefined') return undefined;
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'hidden') {
        const current = stateRef.current;
        if (
          current === 'standby'
          || current === 'listening'
          || current === 'processing'
          || current === 'speaking'
          || current === 'followup'
        ) {
          pause('background');
        } else if (current === 'paused' && activeResumeTokenRef.current !== null) {
          resumeTokenRef.current += 1;
          activeResumeTokenRef.current = null;
          engineRef.current?.pause();
          setVoicePauseReason('background');
        }
        return;
      }
      if (
        document.visibilityState === 'visible'
        && stateRef.current === 'paused'
        && pauseReasonRef.current === 'background'
        && !isAppleMobileWebKit()
      ) {
        void resume({ silentOnError: true });
      }
    };
    document.addEventListener('visibilitychange', handleVisibilityChange);
    return () => document.removeEventListener('visibilitychange', handleVisibilityChange);
  }, [pause, resume, setVoicePauseReason]);

  // Disable if STT capability turns unavailable mid-session.
  useEffect(() => {
    if (!sttAvailable && stateRef.current !== 'off') {
      disable();
    }
  }, [disable, sttAvailable]);

  // Cleanly release microphone, Worker, AudioContext, and timers on unmount.
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearFeedbackTimer();
      teardownResources();
    };
  }, [clearFeedbackTimer, teardownResources]);

  const isActive = state !== 'off' && state !== 'error';

  return {
    state,
    isActive,
    sttAvailable,
    sensitivity,
    pauseReason,
    loadProgress,
    level,
    errorCode,
    errorMessage,
    feedback,
    speakingText: playback.speakingText ?? '',
    enable,
    disable,
    pause,
    resume,
    stopSpeaking,
    setSensitivity,
    pauseForManualMic,
    resumeFromManualMic,
    dismissFeedback,
  };
}
