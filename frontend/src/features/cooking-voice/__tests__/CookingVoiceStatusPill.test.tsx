// @vitest-environment jsdom

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import {
  CookingVoiceMobileThumbBar,
  CookingVoiceSpeechBubble,
  CookingVoiceStatusPill,
} from '../CookingVoiceStatusPill';
import type { CookingVoiceControlValue } from '../useCookingVoiceControl';

function makeVoice(overrides: Partial<CookingVoiceControlValue> = {}): CookingVoiceControlValue {
  const state = overrides.state ?? 'standby';
  return {
    state,
    isActive: overrides.isActive ?? (state !== 'off' && state !== 'error'),
    sttAvailable: true,
    sensitivity: 'standard',
    pauseReason: null,
    loadProgress: null,
    level: 0,
    errorCode: null,
    errorMessage: '',
    feedback: null,
    speakingText: '',
    enable: vi.fn(async () => undefined),
    disable: vi.fn(),
    pause: vi.fn(),
    resume: vi.fn(async () => undefined),
    stopSpeaking: vi.fn(),
    setSensitivity: vi.fn(),
    pauseForManualMic: vi.fn(),
    resumeFromManualMic: vi.fn(),
    dismissFeedback: vi.fn(),
    ...overrides,
  };
}

describe('CookingVoiceStatusPill V3 redesigned voice surfaces', () => {
  it('renders desktop unified split-capsule with settings popover and keyboard Escape close', async () => {
    const setSensitivity = vi.fn();
    const pause = vi.fn();
    const disable = vi.fn();
    const voice = makeVoice({ state: 'standby', setSensitivity, pause, disable });

    const view = render(<CookingVoiceStatusPill voice={voice} variant="desktop" wakeLockDisabledHint />);
    expect(view.container.querySelector('.recipe-cook-voice-close-btn')).toBeNull();
    expect(view.container.querySelector('.recipe-cook-voice-split-pill')).not.toBeNull();

    const moreBtn = screen.getByRole('button', { name: '免提语音设置与控制' });
    await userEvent.click(moreBtn);

    const popover = screen.getByRole('region', { name: '免提语音设置' });
    expect(within(popover).getByText(/建议开启屏幕常亮/)).toBeInTheDocument();

    await userEvent.click(within(popover).getByRole('radio', { name: '油烟抗噪' }));
    expect(setSensitivity).toHaveBeenCalledWith('noisy_kitchen');

    await userEvent.keyboard('{Escape}');
    expect(screen.queryByRole('region', { name: '免提语音设置' })).toBeNull();
    expect(document.activeElement).toBe(moreBtn);

    await userEvent.click(moreBtn);
    await userEvent.click(screen.getByRole('button', { name: '暂时暂停' }));
    expect(pause).toHaveBeenCalledWith('manual');

    await userEvent.click(moreBtn);
    await userEvent.click(screen.getByRole('button', { name: '关闭免提' }));
    expect(disable).toHaveBeenCalledTimes(1);
  });

  it('renders curved-tail speech bubbles above docked Xiaozao only for feedback, speaking, and error while panel is collapsed', async () => {
    const onOpenAssistant = vi.fn();
    const stopSpeaking = vi.fn();
    const dismissFeedback = vi.fn();
    const enable = vi.fn(async () => undefined);

    // Silent states render no bubble (7s followup & listening animate on the dock itself)
    const silentStates: CookingVoiceControlValue['state'][] = ['off', 'standby', 'listening', 'followup', 'loading_models', 'paused'];
    for (const state of silentStates) {
      const { container, unmount } = render(
        <CookingVoiceSpeechBubble voice={makeVoice({ state })} isAssistantOpen={false} onOpenAssistant={onOpenAssistant} />,
      );
      expect(container.firstChild).toBeNull();
      unmount();
    }

    // Suppressed whenever Xiaozao panel is expanded
    const suppressed = render(
      <CookingVoiceSpeechBubble
        voice={makeVoice({ state: 'speaking', speakingText: '油温六成热下蛋液。' })}
        isAssistantOpen
        onOpenAssistant={onOpenAssistant}
      />,
    );
    expect(suppressed.container.firstChild).toBeNull();
    suppressed.unmount();

    // Local command feedback bubble with curved SVG tail
    const fbView = render(
      <CookingVoiceSpeechBubble
        voice={makeVoice({
          state: 'followup',
          feedback: { tone: 'success', transcript: '倒计时3分钟', text: '已开始倒计时 3 分钟' },
          dismissFeedback,
        })}
        isAssistantOpen={false}
        onOpenAssistant={onOpenAssistant}
      />,
    );
    expect(fbView.container.querySelector('.recipe-cook-voice-bubble-tail')).not.toBeNull();
    expect(screen.getByText('「倒计时3分钟」')).toBeInTheDocument();
    expect(screen.getByText('已开始倒计时 3 分钟')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '关闭语音反馈' }));
    expect(dismissFeedback).toHaveBeenCalledTimes(1);
    fbView.unmount();

    // Speaking bubble with real speakingText, stop square button, and expand link
    const speakView = render(
      <CookingVoiceSpeechBubble
        voice={makeVoice({
          state: 'speaking',
          speakingText: '油面微冒青烟下蛋液，两秒边缘起泡。',
          stopSpeaking,
        })}
        isAssistantOpen={false}
        onOpenAssistant={onOpenAssistant}
      />,
    );
    expect(screen.getByText('小灶正在说')).toBeInTheDocument();
    expect(screen.getByText('油面微冒青烟下蛋液，两秒边缘起泡。')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '停播' }));
    expect(stopSpeaking).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole('button', { name: /展开完整对话/ }));
    expect(onOpenAssistant).toHaveBeenCalledTimes(1);
    speakView.unmount();

    // Error bubble hides retry for non-retryable stt_unavailable and shows retry for mic_permission_denied
    const nonRetryView = render(
      <CookingVoiceSpeechBubble
        voice={makeVoice({
          state: 'error',
          errorCode: 'stt_unavailable',
          errorMessage: '尚未配置语音识别模型',
          enable,
        })}
        isAssistantOpen={false}
        onOpenAssistant={onOpenAssistant}
      />,
    );
    expect(screen.queryByRole('button', { name: '重新授权' })).toBeNull();
    nonRetryView.unmount();

    const retryView = render(
      <CookingVoiceSpeechBubble
        voice={makeVoice({
          state: 'error',
          errorCode: 'permission_denied',
          errorMessage: '未能获取麦克风权限',
          enable,
        })}
        isAssistantOpen={false}
        onOpenAssistant={onOpenAssistant}
      />,
    );
    await userEvent.click(screen.getByRole('button', { name: '重新授权' }));
    expect(enable).toHaveBeenCalledTimes(1);
    retryView.unmount();
  });

  it('morphs mobile thumb-zone single voice capsule across standby, followup, paused, and error without stacking', async () => {
    const setSensitivity = vi.fn();
    const resume = vi.fn(async () => undefined);
    const disable = vi.fn();
    const onOpenAssistant = vi.fn();

    const offView = render(
      <CookingVoiceMobileThumbBar voice={makeVoice({ state: 'off' })} onOpenAssistant={onOpenAssistant} />,
    );
    expect(offView.container.firstChild).toBeNull();
    offView.unmount();

    const standbyView = render(
      <CookingVoiceMobileThumbBar
        voice={makeVoice({ state: 'standby', sensitivity: 'standard', setSensitivity, disable })}
        onOpenAssistant={onOpenAssistant}
      />,
    );
    expect(screen.getByText('喊「小灶小灶」')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '切换厨房拾音模式' }));
    expect(setSensitivity).toHaveBeenCalledWith('noisy_kitchen');
    await userEvent.click(screen.getByRole('button', { name: '关闭免提语音唤醒' }));
    expect(disable).toHaveBeenCalledTimes(1);
    standbyView.unmount();

    const pausedView = render(
      <CookingVoiceMobileThumbBar
        voice={makeVoice({ state: 'paused', pauseReason: 'background', resume })}
        onOpenAssistant={onOpenAssistant}
      />,
    );
    expect(screen.getByText('后台已暂停')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '恢复' }));
    expect(resume).toHaveBeenCalledTimes(1);
    pausedView.unmount();
  });
});
