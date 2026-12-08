// @vitest-environment jsdom

import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { aiVoiceApi } from '../../../api/aiVoiceApi';
import { ApiError } from '../../../api/request';
import { AiVoiceInputButton } from './AiVoiceInputButton';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

class FakeMediaRecorder {
  static isTypeSupported() {
    return true;
  }

  mimeType = 'audio/webm';
  state: 'inactive' | 'recording' = 'inactive';
  ondataavailable: ((event: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;

  start() {
    this.state = 'recording';
  }

  stop() {
    this.state = 'inactive';
    this.ondataavailable?.({ data: new Blob(['audio'], { type: this.mimeType }) });
    this.onstop?.();
  }
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((promiseResolve, promiseReject) => {
    resolve = promiseResolve;
    reject = promiseReject;
  });
  return { promise, resolve, reject };
}

function fakeStream() {
  return {
    getTracks: () => [{ stop: vi.fn() }],
  } as unknown as MediaStream;
}

describe('AiVoiceInputButton', () => {
  let container: HTMLDivElement;
  let root: Root;
  const originalMediaRecorder = globalThis.MediaRecorder;

  beforeAll(() => {
    Object.defineProperty(globalThis, 'MediaRecorder', {
      configurable: true,
      value: FakeMediaRecorder,
    });
  });

  beforeEach(() => {
    vi.useFakeTimers();
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.useRealTimers();
    vi.restoreAllMocks();
    Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: undefined });
  });

  afterAll(() => {
    Object.defineProperty(globalThis, 'MediaRecorder', {
      configurable: true,
      value: originalMediaRecorder,
    });
  });

  function renderButton(props: Partial<Parameters<typeof AiVoiceInputButton>[0]> = {}) {
    act(() => {
      root.render(
        <AiVoiceInputButton
          surface="main_ai"
          onTranscript={() => undefined}
          {...props}
        />,
      );
    });
    const button = container.querySelector<HTMLButtonElement>('.ai-voice-input-button');
    expect(button).not.toBeNull();
    return button as HTMLButtonElement;
  }

  it('shows a preparing state as soon as the user presses before the recorder is ready', async () => {
    const media = deferred<MediaStream>();
    const getUserMedia = vi.fn().mockReturnValue(media.promise);
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia },
    });
    const button = renderButton({ enableHoldToSend: true });

    act(() => {
      button.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }));
    });

    expect(getUserMedia).toHaveBeenCalledTimes(1);
    expect(button.classList.contains('preparing')).toBe(true);
    expect(button.querySelector('.ai-voice-preparing-ui')?.textContent).toContain('准备听');

    await act(async () => {
      media.resolve(fakeStream());
      await Promise.resolve();
    });
  });

  it('clears the immediate preparing state when microphone permission fails', async () => {
    const getUserMedia = vi.fn().mockRejectedValue(new Error('denied'));
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia },
    });
    const button = renderButton({ enableHoldToSend: true });

    await act(async () => {
      button.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }));
      await Promise.resolve();
    });

    expect(button.classList.contains('preparing')).toBe(false);
    expect(button.title).toBe('麦克风权限没有打开');
  });

  it('shows the text-entry alternative when transcription is blocked by a stable model-usage code', async () => {
    const getUserMedia = vi.fn().mockResolvedValue(fakeStream());
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia },
    });
    vi.spyOn(aiVoiceApi, 'transcribeAudio').mockRejectedValue(new ApiError({
      status: 429,
      detail: '当前语音额度受限，请改用文字输入。',
      path: '/api/ai/audio/transcriptions',
      payload: {
        detail: {
          code: 'model_usage_capability_limit_exceeded',
          message: '当前语音额度受限，请改用文字输入。',
        },
      },
    }));
    const button = renderButton({ interactionMode: 'hold' });

    await act(async () => {
      button.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }));
      await Promise.resolve();
    });
    await act(async () => {
      button.dispatchEvent(new MouseEvent('pointerup', { bubbles: true }));
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(container.textContent).toContain('语音转文字额度达到限制，可以直接输入文字继续。');
    expect(container.textContent).not.toMatch(/¥|预算比例|家庭已用/);
  });

  it('keeps a non-degradation model-usage transcription error accessible', async () => {
    const getUserMedia = vi.fn().mockResolvedValue(fakeStream());
    const message = '暂时无法确认语音用量，请稍后再试。';
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia },
    });
    vi.spyOn(aiVoiceApi, 'transcribeAudio').mockRejectedValue(new ApiError({
      status: 503,
      detail: message,
      path: '/api/ai/audio/transcriptions',
      payload: {
        detail: {
          code: 'model_usage_guardrail_quantity_unavailable',
          message,
        },
      },
    }));
    const button = renderButton({ interactionMode: 'hold' });

    await act(async () => {
      button.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }));
      await Promise.resolve();
    });
    await act(async () => {
      button.dispatchEvent(new MouseEvent('pointerup', { bubbles: true }));
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(button.title).toBe(message);
    expect(button.getAttribute('aria-label')).toBe(message);
    expect(container.querySelector('[role="status"]')).toBeNull();
  });

  it('shows an explicit cancel button while tap-recording and discards audio without transcribing', async () => {
    const getUserMedia = vi.fn().mockResolvedValue(fakeStream());
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia },
    });
    const transcribeSpy = vi.spyOn(aiVoiceApi, 'transcribeAudio');
    const onTranscript = vi.fn();
    const button = renderButton({ onTranscript });

    expect(container.querySelector('.ai-voice-cancel-button')).toBeNull();

    await act(async () => {
      button.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }));
      await Promise.resolve();
    });

    const cancelButton = container.querySelector<HTMLButtonElement>('.ai-voice-cancel-button');
    expect(cancelButton).not.toBeNull();
    expect(cancelButton?.getAttribute('aria-label')).toBe('取消录音');

    await act(async () => {
      cancelButton?.click();
      await Promise.resolve();
    });

    expect(container.querySelector('.ai-voice-cancel-button')).toBeNull();
    expect(button.classList.contains('recording')).toBe(false);
    expect(transcribeSpy).not.toHaveBeenCalled();
    expect(onTranscript).not.toHaveBeenCalled();
  });
});
