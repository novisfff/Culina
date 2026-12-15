import { act, useEffect } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { aiVoiceApi } from '../../../api/aiVoiceApi';
import type { RecipeStep } from '../../../api/types/recipe';
import type { CookingAssistantActionHandlers } from '../../../components/recipes/cookingAssistantModel';
import type { useVoicePlayback } from '../../../hooks/useVoicePlayback';
import { COOKING_VOICE_SENSITIVITY_STORAGE_KEY } from '../../../lib/storage';
import { routeCookingVoiceCommand } from '../cookingVoiceCommandRouter';
import type { CookingVoiceEngineCallbacks, CookingVoiceWakeEngine } from '../types';
import {
  useCookingVoiceControl,
  type CookingVoiceAssistantBridge,
  type CookingVoiceControlValue,
} from '../useCookingVoiceControl';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const STEPS: RecipeStep[] = [
  { id: 's1', title: '打散鸡蛋', text: '鸡蛋加少许盐打匀。' },
  { id: 's2', title: '滑炒盛出', text: '热锅凉油炒嫩鸡蛋盛出。' },
];

type FakePlayback = ReturnType<typeof useVoicePlayback>;

let root: Root | null = null;
let container: HTMLDivElement | null = null;
let latest: CookingVoiceControlValue | null = null;
let latestCallbacks: CookingVoiceEngineCallbacks | null = null;
let fakeEngine: CookingVoiceWakeEngine;
let mockActions: CookingAssistantActionHandlers;
let mockPlayback: FakePlayback;
let mockBridge: { current: CookingVoiceAssistantBridge | null };

class FakeAudioContext {
  state: AudioContextState = 'running';
  resume = vi.fn(async () => {
    this.state = 'running';
  });
  close = vi.fn(async () => {
    this.state = 'closed';
  });
}

function Probe(props: {
  sttAvailable?: boolean;
  isPhoneViewport?: boolean;
  isSpeaking?: boolean;
  isAssistantSending?: boolean;
  playbackError?: string;
}) {
  mockPlayback.isSpeaking = props.isSpeaking ?? false;
  mockPlayback.error = props.playbackError ?? '';
  const control = useCookingVoiceControl({
    sttAvailable: props.sttAvailable ?? true,
    isPhoneViewport: props.isPhoneViewport ?? false,
    currentStepIndex: 0,
    cookSteps: STEPS,
    actions: mockActions,
    playback: mockPlayback,
    assistantBridgeRef: mockBridge,
    isAssistantSending: props.isAssistantSending ?? false,
    runtimeLoader: async () => ({
      createEngine: (callbacks) => {
        latestCallbacks = callbacks;
        return fakeEngine;
      },
      routeCommand: routeCookingVoiceCommand,
    }),
  });

  useEffect(() => {
    latest = control;
  }, [control]);

  return <span>{control.state}</span>;
}

function renderProbe(props?: {
  sttAvailable?: boolean;
  isPhoneViewport?: boolean;
  isSpeaking?: boolean;
  isAssistantSending?: boolean;
  playbackError?: string;
}) {
  act(() => {
    root?.render(<Probe {...props} />);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  window.localStorage.removeItem(COOKING_VOICE_SENSITIVITY_STORAGE_KEY);
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  latest = null;
  latestCallbacks = null;

  fakeEngine = {
    start: vi.fn(async () => undefined),
    pause: vi.fn(),
    resume: vi.fn(async () => true),
    enterStandby: vi.fn(),
    enterListening: vi.fn(),
    enterFollowup: vi.fn(),
    setPlaybackMuted: vi.fn(),
    setSensitivity: vi.fn(),
    playChime: vi.fn(),
    dispose: vi.fn(async () => undefined),
  };

  mockActions = {
    goNextStep: vi.fn(),
    goPreviousStep: vi.fn(),
    jumpToStep: vi.fn(),
    switchTab: vi.fn(),
    startTimer: vi.fn(),
    pauseTimer: vi.fn(),
    resetTimer: vi.fn(),
    addTimerSeconds: vi.fn(),
    setTimer: vi.fn(),
    resetCookSession: vi.fn(),
    deleteTimer: vi.fn(),
    finishCooking: vi.fn(),
    openShoppingDialog: vi.fn(),
  };

  mockPlayback = {
    available: true,
    isEnabled: true,
    setIsEnabled: vi.fn(),
    isSpeaking: false,
    speakingText: '',
    error: '',
    errorCode: null,
    speak: vi.fn(async () => true),
    stop: vi.fn(),
    unlock: vi.fn(async () => true),
  };

  mockBridge = {
    current: {
      sendMessage: vi.fn(async () => undefined),
      openPanel: vi.fn(),
    },
  };

  vi.stubGlobal('AudioContext', FakeAudioContext);
  Object.defineProperty(window, 'isSecureContext', {
    configurable: true,
    value: true,
  });
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: {
      getUserMedia: vi.fn(),
    },
  });
});

afterEach(() => {
  act(() => {
    root?.unmount();
  });
  root = null;
  container?.remove();
  container = null;
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('useCookingVoiceControl', () => {
  it('degrades cleanly when STT is unavailable or context is insecure', async () => {
    renderProbe({ sttAvailable: false });
    await act(async () => {
      await latest?.enable();
    });
    expect(latest?.state).toBe('error');
    expect(latest?.errorCode).toBe('stt_unavailable');
    expect(fakeEngine.start).not.toHaveBeenCalled();

    Object.defineProperty(window, 'isSecureContext', { configurable: true, value: false });
    renderProbe({ sttAvailable: true });
    await act(async () => {
      await latest?.enable();
    });
    expect(latest?.state).toBe('error');
    expect(latest?.errorCode).toBe('insecure_context');
  });

  it('unlocks playback, enters standby, handles wake -> STT -> fast local command -> TTS, and releases on unmount', async () => {
    vi.spyOn(aiVoiceApi, 'transcribeAudio').mockResolvedValue({
      text: '小灶小灶，下一步',
      language: 'zh',
      duration_seconds: 0.9,
    });

    renderProbe();
    await act(async () => {
      await latest?.enable();
    });

    expect(mockPlayback.unlock).toHaveBeenCalledTimes(1);
    expect(fakeEngine.start).toHaveBeenCalledTimes(1);
    expect(latest?.state).toBe('standby');

    act(() => {
      latestCallbacks?.onWakeDetected('小灶小灶');
    });
    expect(fakeEngine.playChime).toHaveBeenCalledWith('wake');
    expect(latest?.state).toBe('listening');

    await act(async () => {
      latestCallbacks?.onUtteranceWav(new Blob(['wav'], { type: 'audio/wav' }), {
        durationMs: 900,
        captureMode: 'one_shot',
      });
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(mockActions.goNextStep).toHaveBeenCalledTimes(1);
    expect(mockPlayback.speak).toHaveBeenCalledWith(expect.stringContaining('第 2 步'));
    expect(latest?.feedback?.tone).toBe('success');

    act(() => {
      root?.unmount();
    });
    expect(fakeEngine.dispose).toHaveBeenCalledTimes(1);
  });

  it('blocks high-risk spoken commands and delegates free-form questions to assistant bridge', async () => {
    const transcribeSpy = vi.spyOn(aiVoiceApi, 'transcribeAudio');
    renderProbe({ isPhoneViewport: false });
    await act(async () => {
      await latest?.enable();
    });

    transcribeSpy.mockResolvedValueOnce({ text: '小灶小灶，我做完了', language: 'zh', duration_seconds: 0.7 });
    await act(async () => {
      latestCallbacks?.onUtteranceWav(new Blob(['wav'], { type: 'audio/wav' }), {
        durationMs: 700,
        captureMode: 'two_step',
      });
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(mockActions.finishCooking).not.toHaveBeenCalled();
    expect(mockBridge.current?.sendMessage).toHaveBeenCalledWith('我做完了', { openPanel: true });

    transcribeSpy.mockResolvedValueOnce({ text: '油烧到几成热？', language: 'zh', duration_seconds: 1.1 });
    await act(async () => {
      latestCallbacks?.onUtteranceWav(new Blob(['wav'], { type: 'audio/wav' }), {
        durationMs: 1100,
        captureMode: 'two_step',
      });
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(mockBridge.current?.sendMessage).toHaveBeenCalledWith('油烧到几成热', { openPanel: true });
  });

  it('mutes worker during TTS playback and unmutes after 300ms tail cooldown', async () => {
    renderProbe({ isSpeaking: false });
    await act(async () => {
      await latest?.enable();
    });
    expect(latest?.state).toBe('standby');

    renderProbe({ isSpeaking: true });
    expect(fakeEngine.setPlaybackMuted).toHaveBeenCalledWith(true);
    expect(latest?.state).toBe('speaking');

    renderProbe({ isSpeaking: false });
    expect(fakeEngine.setPlaybackMuted).not.toHaveBeenCalledWith(false);

    act(() => {
      vi.advanceTimersByTime(300);
    });
    expect(fakeEngine.setPlaybackMuted).toHaveBeenCalledWith(false);
    expect(fakeEngine.enterStandby).toHaveBeenCalled();
    expect(latest?.state).toBe('standby');
  });

  it('coordinates mutual exclusion with manual microphone without overriding manual pause', async () => {
    renderProbe();
    await act(async () => {
      await latest?.enable();
    });

    act(() => {
      latest?.pauseForManualMic();
    });
    expect(latest?.state).toBe('paused');
    expect(latest?.pauseReason).toBe('manual_mic');

    await act(async () => {
      latest?.resumeFromManualMic();
      await Promise.resolve();
    });
    expect(fakeEngine.resume).toHaveBeenCalledTimes(1);
    expect(latest?.state).toBe('standby');

    // Manual pause should NOT be overridden by resumeFromManualMic().
    act(() => {
      latest?.pause('manual');
    });
    await act(async () => {
      latest?.resumeFromManualMic();
      await Promise.resolve();
    });
    expect(latest?.state).toBe('paused');
    expect(fakeEngine.resume).toHaveBeenCalledTimes(1);
  });

  it('keeps playback muted until isSpeaking finishes (even before React commits isSpeaking) and unmutes cleanly after pause-during-speaking', async () => {
    vi.spyOn(aiVoiceApi, 'transcribeAudio').mockResolvedValue({
      text: '小灶小灶',
      language: 'zh',
      duration_seconds: 0.4,
    });

    renderProbe({ isSpeaking: false });
    await act(async () => {
      await latest?.enable();
    });

    // Trigger empty_wake_only -> speak() resolves true BEFORE React commits isSpeaking=true.
    await act(async () => {
      latestCallbacks?.onUtteranceWav(new Blob(['wav'], { type: 'audio/wav' }), {
        durationMs: 400,
        captureMode: 'two_step',
      });
      await Promise.resolve();
      await Promise.resolve();
    });

    // Must remain muted & in speaking (NOT prematurely unmuted or enterListening).
    expect(latest?.state).toBe('speaking');
    expect(fakeEngine.setPlaybackMuted).toHaveBeenCalledWith(true);
    expect(fakeEngine.enterListening).not.toHaveBeenCalled();

    // Now React commits isSpeaking=true, then finishes -> 300ms cooldown -> enters listening!
    renderProbe({ isSpeaking: true });
    renderProbe({ isSpeaking: false });
    act(() => {
      vi.advanceTimersByTime(300);
    });
    expect(fakeEngine.setPlaybackMuted).toHaveBeenCalledWith(false);
    expect(fakeEngine.enterListening).toHaveBeenCalledTimes(1);
    expect(latest?.state).toBe('listening');

    // Simulate pause-during-speaking (manual mic interrupt) -> playback stops while paused -> resume must unmute!
    renderProbe({ isSpeaking: true });
    act(() => {
      latest?.pauseForManualMic();
    });
    renderProbe({ isSpeaking: false });
    expect(fakeEngine.setPlaybackMuted).toHaveBeenLastCalledWith(false);
    await act(async () => {
      latest?.resumeFromManualMic();
      await Promise.resolve();
    });
    expect(latest?.state).toBe('standby');
    expect(fakeEngine.setPlaybackMuted).toHaveBeenLastCalledWith(false);
  });

  it('keeps paused state when onListenTimeout fires in the same tick right after onInterrupted', async () => {
    renderProbe();
    await act(async () => {
      await latest?.enable();
    });

    act(() => {
      latestCallbacks?.onWakeDetected('小灶小灶');
    });
    expect(latest?.state).toBe('listening');

    // Both native callbacks fire before React commits the first setState('paused').
    act(() => {
      latestCallbacks?.onInterrupted('ios_interrupted');
      latestCallbacks?.onListenTimeout();
    });

    expect(latest?.state).toBe('paused');
    expect(latest?.pauseReason).toBe('ios_interrupted');
  });

  it('enters 7s followup window after spoken command TTS finishes, accepts followup speech, and times out cleanly', async () => {
    vi.spyOn(aiVoiceApi, 'transcribeAudio').mockResolvedValue({
      text: '小灶小灶，下一步',
      language: 'zh',
      duration_seconds: 0.8,
    });

    renderProbe({ isSpeaking: false });
    await act(async () => {
      await latest?.enable();
    });

    await act(async () => {
      latestCallbacks?.onUtteranceWav(new Blob(['wav'], { type: 'audio/wav' }), {
        durationMs: 800,
        captureMode: 'one_shot',
      });
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(latest?.state).toBe('speaking');

    // TTS plays and completes -> 300ms cooldown -> enters followup window
    renderProbe({ isSpeaking: true });
    renderProbe({ isSpeaking: false });
    act(() => {
      vi.advanceTimersByTime(300);
    });
    expect(latest?.state).toBe('followup');
    expect(fakeEngine.enterFollowup).toHaveBeenCalledTimes(1);

    // Speech inside followup window enters listening without repeating wake word
    act(() => {
      latestCallbacks?.onFollowupSpeechStarted?.();
    });
    expect(latest?.state).toBe('listening');

    // Trigger another command -> stopSpeaking() must cancel followup and go directly to standby
    await act(async () => {
      latestCallbacks?.onUtteranceWav(new Blob(['wav'], { type: 'audio/wav' }), {
        durationMs: 700,
        captureMode: 'followup',
      });
      await Promise.resolve();
      await Promise.resolve();
    });
    renderProbe({ isSpeaking: true });
    act(() => {
      latest?.stopSpeaking();
    });
    renderProbe({ isSpeaking: false });
    act(() => {
      vi.advanceTimersByTime(300);
    });
    expect(latest?.state).toBe('standby');
    expect(fakeEngine.enterFollowup).toHaveBeenCalledTimes(1);
  });

  it('persists kitchen sensitivity preset across mounts and hot-updates active engine', async () => {
    window.localStorage.setItem(COOKING_VOICE_SENSITIVITY_STORAGE_KEY, 'noisy_kitchen');
    renderProbe();
    expect(latest?.sensitivity).toBe('noisy_kitchen');

    await act(async () => {
      await latest?.enable();
    });
    expect(fakeEngine.start).toHaveBeenCalledWith(expect.objectContaining({ sensitivity: 'noisy_kitchen' }));

    act(() => {
      latest?.setSensitivity('standard');
    });
    expect(latest?.sensitivity).toBe('standard');
    expect(window.localStorage.getItem(COOKING_VOICE_SENSITIVITY_STORAGE_KEY)).toBe('standard');
    expect(fakeEngine.setSensitivity).toHaveBeenCalledWith('standard');
  });

  it('pauses on background visibilitychange, auto-resumes silently on non-Apple devices, and keeps paused on iOS Safari', async () => {
    const originalVisibility = Object.getOwnPropertyDescriptor(document, 'visibilityState');
    const originalUserAgent = Object.getOwnPropertyDescriptor(navigator, 'userAgent');
    const setVisibility = (value: DocumentVisibilityState) => {
      Object.defineProperty(document, 'visibilityState', { configurable: true, value });
      document.dispatchEvent(new Event('visibilitychange'));
    };

    try {
      // 1. Non-Apple browser: background pauses, foreground attempts silent resume (and stays paused if resume rejects)
      Object.defineProperty(navigator, 'userAgent', {
        configurable: true,
        value: 'Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/125.0.0.0 Mobile Safari/537.36',
      });
      renderProbe();
      await act(async () => {
        await latest?.enable();
      });

      act(() => setVisibility('hidden'));
      expect(latest?.state).toBe('paused');
      expect(latest?.pauseReason).toBe('background');

      // Simulate browser rejecting non-gesture resume -> must stay gracefully in paused (NOT error)
      vi.mocked(fakeEngine.resume).mockRejectedValueOnce(new DOMException('gesture required', 'NotAllowedError'));
      await act(async () => {
        setVisibility('visible');
        await Promise.resolve();
      });
      expect(latest?.state).toBe('paused');
      expect(latest?.pauseReason).toBe('background');

      // Next foreground resume succeeds cleanly
      await act(async () => {
        setVisibility('hidden');
        setVisibility('visible');
        await Promise.resolve();
      });
      expect(latest?.state).toBe('standby');

      // 2. iPhone Safari: background pauses, foreground stays paused waiting for one-tap gesture
      Object.defineProperty(navigator, 'userAgent', {
        configurable: true,
        value: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1',
      });
      const resumeCallsBefore = vi.mocked(fakeEngine.resume).mock.calls.length;
      act(() => setVisibility('hidden'));
      expect(latest?.state).toBe('paused');
      await act(async () => {
        setVisibility('visible');
        await Promise.resolve();
      });
      expect(latest?.state).toBe('paused');
      expect(latest?.pauseReason).toBe('background');
      expect(vi.mocked(fakeEngine.resume).mock.calls.length).toBe(resumeCallsBefore);
    } finally {
      if (originalVisibility) {
        Object.defineProperty(document, 'visibilityState', originalVisibility);
      }
      if (originalUserAgent) {
        Object.defineProperty(navigator, 'userAgent', originalUserAgent);
      }
    }
  });

  it('skips redundant setSensitivity calls and syncs sensitivity switched during loading_models', async () => {
    let resolveStart: (() => void) | null = null;
    fakeEngine.start = vi.fn(() => new Promise<void>((resolve) => {
      resolveStart = resolve;
    }));

    renderProbe();
    expect(latest?.sensitivity).toBe('standard');

    // Start enable() -> sits in loading_models awaiting engine.start()
    let enablePromise: Promise<void> | undefined;
    await act(async () => {
      enablePromise = latest?.enable();
      await Promise.resolve();
    });
    expect(latest?.state).toBe('loading_models');

    // Switch sensitivity while Worker INIT is still in flight
    act(() => {
      latest?.setSensitivity('noisy_kitchen');
      // Redundant click on the same sensitivity is a no-op
      latest?.setSensitivity('noisy_kitchen');
    });
    expect(latest?.sensitivity).toBe('noisy_kitchen');

    // Finish engine.start() -> hook must push the updated sensitivity once the engine is ready
    await act(async () => {
      resolveStart?.();
      await enablePromise;
    });
    expect(latest?.state).toBe('standby');
    expect(fakeEngine.setSensitivity).toHaveBeenLastCalledWith('noisy_kitchen');

    // Same-value click after standby must NOT rebuild worker sessions
    const callCountBefore = vi.mocked(fakeEngine.setSensitivity).mock.calls.length;
    act(() => {
      latest?.setSensitivity('noisy_kitchen');
    });
    expect(vi.mocked(fakeEngine.setSensitivity).mock.calls.length).toBe(callCountBefore);
  });

  it('aborts in-flight resume and stays paused if tab becomes hidden before engine.resume resolves', async () => {
    const originalVisibility = Object.getOwnPropertyDescriptor(document, 'visibilityState');
    const originalUserAgent = Object.getOwnPropertyDescriptor(navigator, 'userAgent');
    const setVisibility = (value: DocumentVisibilityState) => {
      Object.defineProperty(document, 'visibilityState', { configurable: true, value });
      document.dispatchEvent(new Event('visibilitychange'));
    };

    try {
      Object.defineProperty(navigator, 'userAgent', {
        configurable: true,
        value: 'Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/125.0.0.0 Mobile Safari/537.36',
      });

      let resolveResume: ((resumed: boolean) => void) | null = null;
      fakeEngine.resume = vi.fn(() => new Promise<boolean>((resolve) => {
        resolveResume = resolve;
      }));

      renderProbe();
      await act(async () => {
        await latest?.enable();
      });

      act(() => setVisibility('hidden'));
      expect(latest?.state).toBe('paused');

      // Foreground triggers async resume(), then user backgrounds BEFORE resume() resolves
      act(() => setVisibility('visible'));
      const pauseCallsBefore = vi.mocked(fakeEngine.pause).mock.calls.length;
      act(() => setVisibility('hidden'));
      expect(vi.mocked(fakeEngine.pause).mock.calls.length).toBe(pauseCallsBefore + 1);

      // Even if a mock engine resolves true late, hidden guard keeps state paused & re-pauses engine
      await act(async () => {
        resolveResume?.(true);
        await Promise.resolve();
      });
      expect(latest?.state).toBe('paused');
      expect(latest?.pauseReason).toBe('background');

      // Overlapping resume race: Resume #1 cancelled by hidden -> Resume #2 starts ->
      // Resume #1 settles late (must NOT clear active resume token!) -> second hidden MUST still pause Resume #2
      let resolveResume1: ((resumed: boolean) => void) | null = null;
      let resolveResume2: ((resumed: boolean) => void) | null = null;
      fakeEngine.resume = vi.fn()
        .mockImplementationOnce(() => new Promise<boolean>((resolve) => {
          resolveResume1 = resolve;
        }))
        .mockImplementationOnce(() => new Promise<boolean>((resolve) => {
          resolveResume2 = resolve;
        }));

      act(() => setVisibility('visible')); // starts Resume #1
      act(() => setVisibility('hidden'));  // cancels Resume #1
      act(() => setVisibility('visible')); // starts Resume #2

      // Resume #1 finishes late with false while Resume #2 is still in flight
      await act(async () => {
        resolveResume1?.(false);
        await Promise.resolve();
      });

      // Second hidden MUST still invoke engine.pause() to abort Resume #2
      const pauseCallsBeforeSecondHidden = vi.mocked(fakeEngine.pause).mock.calls.length;
      act(() => setVisibility('hidden'));
      expect(vi.mocked(fakeEngine.pause).mock.calls.length).toBe(pauseCallsBeforeSecondHidden + 1);

      await act(async () => {
        resolveResume2?.(false);
        await Promise.resolve();
      });
      expect(latest?.state).toBe('paused');
      expect(latest?.pauseReason).toBe('background');
    } finally {
      if (originalVisibility) {
        Object.defineProperty(document, 'visibilityState', originalVisibility);
      }
      if (originalUserAgent) {
        Object.defineProperty(navigator, 'userAgent', originalUserAgent);
      }
    }
  });

  it('disarms followup after failed/silent ai_fallback TTS so later manual turns never open followup unexpectedly', async () => {
    vi.spyOn(aiVoiceApi, 'transcribeAudio').mockResolvedValue({
      text: '油烧到几成热',
      language: 'zh',
      duration_seconds: 0.9,
    });

    renderProbe({ isSpeaking: false, playbackError: '' });
    await act(async () => {
      await latest?.enable();
    });

    // AI fallback sends message with TTS enabled, but AI/TTS never speaks (e.g. stream cancelled/empty)
    await act(async () => {
      latestCallbacks?.onUtteranceWav(new Blob(['wav'], { type: 'audio/wav' }), {
        durationMs: 900,
        captureMode: 'two_step',
      });
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(latest?.state).toBe('standby');

    // After FOLLOWUP_ARM_TTL_MS (8s) without TTS starting, followup arming expires automatically
    act(() => {
      vi.advanceTimersByTime(8100);
    });

    // Later manual panel question plays TTS and finishes -> must return to standby (NOT followup!)
    renderProbe({ isSpeaking: true });
    renderProbe({ isSpeaking: false });
    act(() => {
      vi.advanceTimersByTime(300);
    });
    expect(latest?.state).toBe('standby');
    expect(fakeEngine.enterFollowup).not.toHaveBeenCalled();

    // Also test immediate disarm when playback.error is reported right after ai_fallback
    await act(async () => {
      latestCallbacks?.onUtteranceWav(new Blob(['wav'], { type: 'audio/wav' }), {
        durationMs: 900,
        captureMode: 'two_step',
      });
      await Promise.resolve();
      await Promise.resolve();
    });
    renderProbe({ isSpeaking: false, playbackError: '语音播报失败' });
    renderProbe({ isSpeaking: true, playbackError: '' });
    renderProbe({ isSpeaking: false, playbackError: '' });
    act(() => {
      vi.advanceTimersByTime(300);
    });
    expect(latest?.state).toBe('standby');
    expect(fakeEngine.enterFollowup).not.toHaveBeenCalled();
  });
});
