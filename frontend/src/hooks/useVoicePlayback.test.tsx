import { act, useEffect } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { aiVoiceApi } from '../api/aiVoiceApi';
import { ApiError } from '../api/request';
import { useVoicePlayback } from './useVoicePlayback';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

type PlaybackProbeValue = ReturnType<typeof useVoicePlayback>;

let root: Root | null = null;
let container: HTMLDivElement | null = null;
let latest: PlaybackProbeValue | null = null;
let createdAudioInstances: FakeAudioElement[] = [];
const createObjectUrlSpy = vi.fn(() => 'blob:voice-test');
const revokeObjectUrlSpy = vi.fn();
const originalCreateObjectUrlDescriptor = Object.getOwnPropertyDescriptor(URL, 'createObjectURL');
const originalRevokeObjectUrlDescriptor = Object.getOwnPropertyDescriptor(URL, 'revokeObjectURL');

let nextPlayError: unknown = null;

class FakeAudioElement {
  onended: (() => void) | null = null;
  onerror: (() => void) | null = null;
  paused = false;
  playCalls = 0;

  constructor(public src: string) {
    createdAudioInstances.push(this);
  }

  play() {
    this.playCalls += 1;
    if (nextPlayError) {
      const error = nextPlayError;
      nextPlayError = null;
      return Promise.reject(error);
    }
    return Promise.resolve();
  }

  pause() {
    this.paused = true;
  }
}

function Probe({ available }: { available?: boolean }) {
  const playback = useVoicePlayback(available === undefined ? undefined : { available });
  useEffect(() => {
    latest = playback;
  }, [playback]);
  return <span>{playback.isSpeaking ? 'speaking' : 'idle'}</span>;
}

function renderProbe(props?: { available?: boolean }) {
  act(() => {
    root?.render(<Probe {...props} />);
  });
}

beforeEach(() => {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  latest = null;
  createdAudioInstances = [];
  nextPlayError = null;
  createObjectUrlSpy.mockClear();
  revokeObjectUrlSpy.mockClear();
  vi.stubGlobal('Audio', FakeAudioElement);
  Object.defineProperty(URL, 'createObjectURL', {
    configurable: true,
    writable: true,
    value: createObjectUrlSpy,
  });
  Object.defineProperty(URL, 'revokeObjectURL', {
    configurable: true,
    writable: true,
    value: revokeObjectUrlSpy,
  });
});

afterEach(() => {
  act(() => {
    root?.unmount();
  });
  root = null;
  container?.remove();
  container = null;
  latest = null;
  if (originalCreateObjectUrlDescriptor) {
    Object.defineProperty(URL, 'createObjectURL', originalCreateObjectUrlDescriptor);
  } else {
    Reflect.deleteProperty(URL, 'createObjectURL');
  }
  if (originalRevokeObjectUrlDescriptor) {
    Object.defineProperty(URL, 'revokeObjectURL', originalRevokeObjectUrlDescriptor);
  } else {
    Reflect.deleteProperty(URL, 'revokeObjectURL');
  }
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('useVoicePlayback', () => {
  it('synthesizes speech via standard TTS, plays it, and cleans up on end', async () => {
    const synthSpy = vi.spyOn(aiVoiceApi, 'synthesizeSpeech').mockResolvedValue(
      new Blob(['audio'], { type: 'audio/mpeg' }),
    );
    renderProbe();

    await act(async () => {
      await latest?.speak('  先炒鸡蛋，   盛出备用。 ');
    });

    expect(synthSpy).toHaveBeenCalledWith({
      surface: 'recipe_cook_page',
      text: '先炒鸡蛋， 盛出备用。',
      signal: expect.any(AbortSignal),
    });
    expect(latest?.isSpeaking).toBe(true);
    expect(createdAudioInstances).toHaveLength(1);
    expect(createdAudioInstances[0]?.playCalls).toBe(1);

    act(() => {
      createdAudioInstances[0]?.onended?.();
    });

    expect(latest?.isSpeaking).toBe(false);
    expect(revokeObjectUrlSpy).toHaveBeenCalledWith('blob:voice-test');
  });

  it('truncates long assistant replies to the 300-character backend TTS limit', async () => {
    const synthSpy = vi.spyOn(aiVoiceApi, 'synthesizeSpeech').mockResolvedValue(
      new Blob(['audio'], { type: 'audio/mpeg' }),
    );
    renderProbe();

    const longText = '炖'.repeat(350);
    await act(async () => {
      await latest?.speak(longText);
    });

    expect(synthSpy).toHaveBeenCalledTimes(1);
    const sentText = synthSpy.mock.calls[0]?.[0]?.text ?? '';
    expect(Array.from(sentText)).toHaveLength(300);
  });

  it('aborts an in-flight TTS request when stop() is called and does not surface a stale error', async () => {
    let capturedSignal: AbortSignal | undefined;
    vi.spyOn(aiVoiceApi, 'synthesizeSpeech').mockImplementation(({ signal }) => new Promise((_resolve, reject) => {
      capturedSignal = signal;
      signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
    }));
    renderProbe();

    let speakPromise: Promise<boolean> | undefined;
    act(() => {
      speakPromise = latest?.speak('请继续下一步。');
    });

    expect(capturedSignal?.aborted).toBe(false);

    await act(async () => {
      latest?.stop();
      await speakPromise;
    });

    expect(capturedSignal?.aborted).toBe(true);
    expect(latest?.isSpeaking).toBe(false);
    expect(latest?.error).toBe('');
    expect(latest?.errorCode).toBeNull();
    expect(createdAudioInstances).toHaveLength(0);
  });

  it('keeps a stable usage-limit code when speech synthesis is blocked before provider dispatch', async () => {
    renderProbe();
    vi.spyOn(aiVoiceApi, 'synthesizeSpeech').mockRejectedValue(new ApiError({
      status: 429,
      detail: '当前语音额度受限，请改用文字阅读。',
      path: '/api/ai/audio/speech',
      payload: {
        detail: {
          code: 'model_usage_capability_limit_exceeded',
          message: '当前语音额度受限，请改用文字阅读。',
        },
      },
    }));

    await act(async () => {
      await latest?.speak('请继续下一步。');
    });

    expect(latest?.errorCode).toBe('model_usage_capability_limit_exceeded');
    expect(latest?.error).toBe('');
  });

  it('keeps a non-degradation model-usage error from speech synthesis', async () => {
    renderProbe();
    const message = '暂时无法确认语音用量，请稍后再试。';
    vi.spyOn(aiVoiceApi, 'synthesizeSpeech').mockRejectedValue(new ApiError({
      status: 503,
      detail: message,
      path: '/api/ai/audio/speech',
      payload: {
        detail: {
          code: 'model_usage_guardrail_quantity_unavailable',
          message,
        },
      },
    }));

    await act(async () => {
      await latest?.speak('请继续下一步。');
    });

    expect(latest?.errorCode).toBe('model_usage_guardrail_quantity_unavailable');
    expect(latest?.error).toBe(message);
  });

  it('cleans up isSpeaking and revokes object URL when audio.play() rejects with an external AbortError', async () => {
    vi.spyOn(aiVoiceApi, 'synthesizeSpeech').mockResolvedValue(
      new Blob(['audio'], { type: 'audio/mpeg' }),
    );
    nextPlayError = new DOMException('Playback interrupted by system', 'AbortError');
    renderProbe();

    await act(async () => {
      await latest?.speak('先小火慢炖。');
    });

    expect(latest?.isSpeaking).toBe(false);
    expect(revokeObjectUrlSpy).toHaveBeenCalledWith('blob:voice-test');
    expect(latest?.error).toBe('语音播报失败');
  });

  it('ignores speak() after unmount so no billable TTS request or object URL is created', async () => {
    const synthSpy = vi.spyOn(aiVoiceApi, 'synthesizeSpeech').mockResolvedValue(
      new Blob(['audio'], { type: 'audio/mpeg' }),
    );
    renderProbe();
    const speakAfterUnmount = latest?.speak;

    act(() => {
      root?.unmount();
    });

    await act(async () => {
      await speakAfterUnmount?.('收汁装盘。');
    });

    expect(synthSpy).not.toHaveBeenCalled();
    expect(createObjectUrlSpy).not.toHaveBeenCalled();
  });

  it('defaults disabled and skips TTS requests when available is false', async () => {
    const synthSpy = vi.spyOn(aiVoiceApi, 'synthesizeSpeech').mockResolvedValue(
      new Blob(['audio'], { type: 'audio/mpeg' }),
    );
    renderProbe({ available: false });

    expect(latest?.available).toBe(false);
    expect(latest?.isEnabled).toBe(false);

    act(() => {
      latest?.setIsEnabled(true);
    });
    expect(latest?.isEnabled).toBe(false);

    await act(async () => {
      await latest?.speak('先热锅凉油。');
    });
    expect(synthSpy).not.toHaveBeenCalled();

    // Transitioning from available=true to available=false disables playback and stops active audio.
    renderProbe({ available: true });
    act(() => {
      latest?.setIsEnabled(true);
    });
    expect(latest?.isEnabled).toBe(true);
    renderProbe({ available: false });
    expect(latest?.isEnabled).toBe(false);
    expect(latest?.isSpeaking).toBe(false);
  });

  it('unlocks a caller-owned AudioContext and plays TTS via decodeAudioData without closing caller context on unmount', async () => {
    const startedSources: Array<{
      buffer: unknown;
      onended: (() => void) | null;
      start: ReturnType<typeof vi.fn>;
      stop: ReturnType<typeof vi.fn>;
      disconnect: ReturnType<typeof vi.fn>;
    }> = [];
    const fakeBuffer = { duration: 1.2 };
    const fakeContext = {
      state: 'suspended' as AudioContextState,
      destination: {},
      resume: vi.fn(async () => {
        fakeContext.state = 'running';
      }),
      close: vi.fn(async () => {
        fakeContext.state = 'closed';
      }),
      createBuffer: vi.fn(() => ({ duration: 0.0001 })),
      decodeAudioData: vi.fn(async () => fakeBuffer),
      createBufferSource: vi.fn(() => {
        const source = {
          buffer: null as unknown,
          onended: null as (() => void) | null,
          connect: vi.fn(),
          start: vi.fn(),
          stop: vi.fn(),
          disconnect: vi.fn(),
        };
        startedSources.push(source);
        return source;
      }),
    };
    vi.spyOn(aiVoiceApi, 'synthesizeSpeech').mockResolvedValue(
      new Blob([new Uint8Array([1, 2, 3, 4])], { type: 'audio/mpeg' }),
    );
    renderProbe();

    await act(async () => {
      const unlocked = await latest?.unlock(fakeContext as unknown as AudioContext);
      expect(unlocked).toBe(true);
    });
    expect(fakeContext.resume).toHaveBeenCalledTimes(1);

    await act(async () => {
      await latest?.speak('翻炒两分钟出锅。');
    });

    expect(fakeContext.decodeAudioData).toHaveBeenCalledTimes(1);
    expect(latest?.isSpeaking).toBe(true);
    expect(createObjectUrlSpy).not.toHaveBeenCalled();

    const ttsSource = startedSources[startedSources.length - 1];
    expect(ttsSource?.buffer).toBe(fakeBuffer);
    expect(ttsSource?.start).toHaveBeenCalledWith(0);

    act(() => {
      ttsSource?.onended?.();
    });
    expect(latest?.isSpeaking).toBe(false);

    act(() => {
      root?.unmount();
    });
    expect(fakeContext.close).not.toHaveBeenCalled();
  });

  it('falls back to the primed HTMLAudio element if WebAudio decodeAudioData fails', async () => {
    const fakeContext = {
      state: 'running' as AudioContextState,
      destination: {},
      resume: vi.fn(async () => undefined),
      close: vi.fn(async () => undefined),
      createBuffer: vi.fn(() => ({ duration: 0.0001 })),
      decodeAudioData: vi.fn(async () => {
        throw new Error('EncodingError');
      }),
      createBufferSource: vi.fn(() => ({
        buffer: null as unknown,
        onended: null as (() => void) | null,
        connect: vi.fn(),
        start: vi.fn(),
        stop: vi.fn(),
        disconnect: vi.fn(),
      })),
    };
    vi.spyOn(aiVoiceApi, 'synthesizeSpeech').mockResolvedValue(
      new Blob([new Uint8Array([5, 6, 7, 8])], { type: 'audio/mpeg' }),
    );
    renderProbe();

    await act(async () => {
      await latest?.unlock(fakeContext as unknown as AudioContext);
    });
    expect(createdAudioInstances).toHaveLength(1);

    await act(async () => {
      await latest?.speak('加少许生抽提鲜。');
    });

    expect(fakeContext.decodeAudioData).toHaveBeenCalledTimes(1);
    expect(latest?.isSpeaking).toBe(true);
    // Reuses the gesture-primed audio element instead of constructing a second blocked Audio().
    expect(createdAudioInstances).toHaveLength(1);
    expect(createdAudioInstances[0]?.src).toBe('blob:voice-test');
    expect(createdAudioInstances[0]?.playCalls).toBe(2);

    act(() => {
      createdAudioInstances[0]?.onended?.();
    });
    expect(latest?.isSpeaking).toBe(false);
    expect(revokeObjectUrlSpy).toHaveBeenCalledWith('blob:voice-test');
  });

  it('falls back to HTMLAudio instead of stalling if AudioContext remains suspended after resume()', async () => {
    const fakeContext = {
      state: 'suspended' as AudioContextState,
      destination: {},
      resume: vi.fn(async () => undefined), // stays suspended
      close: vi.fn(async () => undefined),
      createBuffer: vi.fn(() => ({ duration: 0.0001 })),
      decodeAudioData: vi.fn(async () => ({ duration: 1.0 })),
      createBufferSource: vi.fn(() => ({
        buffer: null as unknown,
        onended: null as (() => void) | null,
        connect: vi.fn(),
        start: vi.fn(),
        stop: vi.fn(),
        disconnect: vi.fn(),
      })),
    };
    vi.spyOn(aiVoiceApi, 'synthesizeSpeech').mockResolvedValue(
      new Blob([new Uint8Array([9, 10, 11, 12])], { type: 'audio/mpeg' }),
    );
    renderProbe();

    await act(async () => {
      await latest?.unlock(fakeContext as unknown as AudioContext);
    });
    await act(async () => {
      await latest?.speak('关火盛出。');
    });

    expect(fakeContext.decodeAudioData).not.toHaveBeenCalled();
    expect(latest?.isSpeaking).toBe(true);
    expect(createdAudioInstances).toHaveLength(1);
    expect(createdAudioInstances[0]?.src).toBe('blob:voice-test');

    act(() => {
      createdAudioInstances[0]?.onended?.();
    });
    expect(latest?.isSpeaking).toBe(false);
  });
});
