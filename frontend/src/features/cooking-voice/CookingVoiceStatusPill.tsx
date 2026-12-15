import { useEffect, useRef, useState } from 'react';
import { DashboardIcon } from '../../app/shellIcons';
import type { CookingVoiceControlValue } from './useCookingVoiceControl';

export function CookingVoiceMicIcon({ active = false }: { active?: boolean }) {
  return (
    <svg
      className="recipe-cook-voice-icon"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.9"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <rect x="9" y="3.5" width="6" height="10.5" rx="3" />
      <path d="M5.5 11.5a6.5 6.5 0 0 0 13 0" />
      <path d="M12 18v3" />
      <path d="M9 21h6" />
      {active ? (
        <>
          <path d="M2.5 9.5a10 10 0 0 0 0 4" />
          <path d="M21.5 9.5a10 10 0 0 1 0 4" />
        </>
      ) : null}
    </svg>
  );
}

export function CookingVoiceWaveBars({ count = 4 }: { count?: 3 | 4 | 5 }) {
  return (
    <span className="recipe-cook-voice-wave" aria-hidden="true">
      <i />
      <i />
      <i />
      {count >= 4 ? <i /> : null}
      {count >= 5 ? <i /> : null}
    </span>
  );
}

function CookingVoiceSpeakerIcon() {
  return (
    <svg
      className="recipe-cook-voice-icon"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.9"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M11 5 6 9H2v6h4l5 4V5Z" />
      <path d="M15.5 8.5a5 5 0 0 1 0 7" />
      <path d="M19 5.5a9.5 9.5 0 0 1 0 13" />
    </svg>
  );
}

function CookingVoiceAlertIcon() {
  return (
    <svg
      className="recipe-cook-voice-icon"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.1"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M12 7v6.5" />
      <path d="M12 17.2h.01" />
    </svg>
  );
}

function CookingVoiceBubbleTail() {
  return (
    <svg
      className="recipe-cook-voice-bubble-tail"
      width="24"
      height="12"
      viewBox="0 0 24 12"
      fill="none"
      aria-hidden="true"
    >
      <path
        className="recipe-cook-voice-bubble-tail-fill"
        d="M 0 0 L 24 0 L 24 1.5 C 17 1.8 11.8 5.2 6.8 10.4 C 5.5 11.6 3.8 11.0 4.0 9.1 C 4.4 5.4 3.2 2.2 0 1.5 Z"
      />
      <path
        className="recipe-cook-voice-bubble-tail-stroke"
        d="M 0 1.5 C 3.2 2.2 4.4 5.4 4.0 9.1 C 3.8 11.0 5.5 11.6 6.8 10.4 C 11.8 5.2 17 1.8 24 1.5"
        strokeWidth="1"
        strokeLinecap="round"
      />
    </svg>
  );
}

function isRetryableVoiceError(errorCode: CookingVoiceControlValue['errorCode']): boolean {
  return errorCode !== 'stt_unavailable' && errorCode !== 'insecure_context' && errorCode !== 'models_not_installed';
}

function resolveStatusMeta(voice: CookingVoiceControlValue): {
  label: string;
  compactLabel: string;
  toneClass: string;
  ariaLabel: string;
  liveAnnouncement: string;
} {
  switch (voice.state) {
    case 'loading_models': {
      const pct = voice.loadProgress?.percent ?? 0;
      const suffix = pct > 0 ? ` ${pct}%` : '…';
      return {
        label: `准备模型${suffix}`,
        compactLabel: `准备语音模型${suffix}`,
        toneClass: 'is-loading',
        ariaLabel: `正在准备语音唤醒模型${suffix}，点击取消`,
        liveAnnouncement: `正在准备语音唤醒模型${suffix}`,
      };
    }
    case 'standby':
      return {
        label: '喊「小灶小灶」',
        compactLabel: '喊「小灶小灶」',
        toneClass: 'is-standby',
        ariaLabel: '免提语音已就绪，喊小灶小灶唤醒，点击可暂停',
        liveAnnouncement: '免提语音已就绪，喊小灶小灶即可唤醒',
      };
    case 'listening':
      return {
        label: '正在听你说…',
        compactLabel: '正在听你说…',
        toneClass: 'is-listening',
        ariaLabel: '正在聆听语音指令，点击可暂停',
        liveAnnouncement: '正在听你说',
      };
    case 'processing':
      return {
        label: '正在处理…',
        compactLabel: '正在识别处理…',
        toneClass: 'is-processing',
        ariaLabel: '正在识别与处理语音指令，点击可暂停',
        liveAnnouncement: '正在识别处理语音指令',
      };
    case 'speaking':
      return {
        label: '播报中 · 停播',
        compactLabel: '小灶播报中',
        toneClass: 'is-speaking',
        ariaLabel: '小灶正在语音播报，点击停止播报',
        liveAnnouncement: '小灶正在语音播报',
      };
    case 'followup':
      return {
        label: '还在听 · 继续说',
        compactLabel: '还在听，可继续说…',
        toneClass: 'is-followup',
        ariaLabel: '追问窗口已开启，可直接继续说话，点击可暂停',
        liveAnnouncement: '可直接继续说话',
      };
    case 'paused': {
      const pauseLabel = voice.pauseReason === 'manual_mic'
        ? '手动录音中'
        : voice.pauseReason === 'background'
          ? '后台已暂停 · 恢复'
          : voice.pauseReason === 'ios_interrupted' || voice.pauseReason === 'track_ended'
            ? '音频中断 · 恢复'
            : '已暂停 · 恢复';
      const mobilePauseLabel = voice.pauseReason === 'manual_mic'
        ? '手动录音中 · 免提暂避'
        : voice.pauseReason === 'background'
          ? '后台已暂停'
          : voice.pauseReason === 'ios_interrupted' || voice.pauseReason === 'track_ended'
            ? '音频中断'
            : '免提已暂停';
      return {
        label: pauseLabel,
        compactLabel: mobilePauseLabel,
        toneClass: 'is-paused',
        ariaLabel: voice.pauseReason === 'manual_mic' ? '正在手动语音输入' : pauseLabel,
        liveAnnouncement: voice.pauseReason === 'manual_mic' ? '正在手动语音输入' : '免提语音已暂停',
      };
    }
    case 'error':
      return {
        label: '唤醒不可用 · 重试',
        compactLabel: voice.errorMessage || '唤醒不可用',
        toneClass: 'is-error',
        ariaLabel: voice.errorMessage || '免提语音唤醒不可用，点击重试',
        liveAnnouncement: voice.errorMessage || '免提语音唤醒不可用',
      };
    default:
      return {
        label: '免提唤醒',
        compactLabel: '开启免提唤醒',
        toneClass: 'is-off',
        ariaLabel: voice.sttAvailable ? '开启做菜免提语音唤醒（喊小灶小灶）' : '语音识别未配置，无法开启免提唤醒',
        liveAnnouncement: '',
      };
  }
}

function renderVoiceLeadCue(state: CookingVoiceControlValue['state'], bars: 3 | 4 = 3) {
  if (state === 'listening' || state === 'followup') {
    return <CookingVoiceWaveBars count={bars} />;
  }
  if (state === 'standby') {
    return <span className="recipe-cook-voice-dot is-breathe" aria-hidden="true" />;
  }
  if (state === 'loading_models' || state === 'processing') {
    return <span className="recipe-cook-voice-spinner" aria-hidden="true" />;
  }
  if (state === 'speaking') {
    return <CookingVoiceSpeakerIcon />;
  }
  if (state === 'paused') {
    return (
      <span className="recipe-cook-voice-pause-glyph" aria-hidden="true">
        <i />
        <i />
      </span>
    );
  }
  return <CookingVoiceMicIcon active={false} />;
}

function resolveMobileHeaderActionLabel(voice: CookingVoiceControlValue): string {
  if (!voice.sttAvailable && voice.state === 'off') {
    return '语音识别未配置，无法开启免提唤醒';
  }
  if (voice.state === 'off' || voice.state === 'error') {
    return '开启免提语音唤醒（喊小灶小灶）';
  }
  if (voice.state === 'speaking') {
    return '停止小灶语音播报';
  }
  if (voice.state === 'paused') {
    return voice.pauseReason === 'manual_mic' ? '正在手动语音输入' : '恢复免提语音唤醒';
  }
  return '关闭免提语音唤醒';
}

export function CookingVoiceMobileHeaderButton({
  voice,
}: {
  voice: CookingVoiceControlValue;
}) {
  const meta = resolveStatusMeta(voice);
  const actionLabel = resolveMobileHeaderActionLabel(voice);
  const disabled = !voice.sttAvailable && voice.state === 'off';
  const showActiveRing = voice.isActive && voice.state !== 'paused';

  const handleClick = () => {
    if (disabled) return;
    if (voice.state === 'off' || voice.state === 'error') {
      void voice.enable();
      return;
    }
    if (voice.state === 'speaking') {
      voice.stopSpeaking();
      return;
    }
    if (voice.state === 'paused') {
      if (voice.pauseReason !== 'manual_mic') {
        void voice.resume();
      }
      return;
    }
    voice.disable();
  };

  return (
    <button
      type="button"
      className={`recipe-cook-mobile-icon-btn recipe-cook-voice-mobile-btn ${meta.toneClass}${showActiveRing ? ' active' : ''}`}
      disabled={disabled}
      aria-pressed={voice.isActive}
      aria-label={actionLabel}
      title={voice.errorMessage || actionLabel}
      onClick={handleClick}
    >
      <span className="recipe-cook-mobile-cap" aria-hidden="true">
        {voice.state === 'listening' ? (
          <CookingVoiceWaveBars count={3} />
        ) : (
          <CookingVoiceMicIcon active={showActiveRing} />
        )}
      </span>
    </button>
  );
}

/**
 * Desktop / Tablet unified header split-capsule with integrated voice settings popover.
 * Eliminates the legacy detached external `×` button.
 */
export function CookingVoiceStatusPill({
  voice,
  variant = 'desktop',
  wakeLockDisabledHint = false,
}: {
  voice: CookingVoiceControlValue;
  variant?: 'desktop' | 'mobile';
  wakeLockDisabledHint?: boolean;
}) {
  const meta = resolveStatusMeta(voice);
  const disabled = !voice.sttAvailable && voice.state === 'off';
  const [popoverOpen, setPopoverOpen] = useState(false);
  const anchorRef = useRef<HTMLDivElement | null>(null);
  const moreBtnRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (!voice.isActive) {
      setPopoverOpen(false);
    }
  }, [voice.isActive]);

  useEffect(() => {
    if (!popoverOpen) return undefined;
    const handlePointerDown = (event: PointerEvent) => {
      if (!anchorRef.current?.contains(event.target as Node)) {
        setPopoverOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        setPopoverOpen(false);
        moreBtnRef.current?.focus();
      }
    };
    document.addEventListener('pointerdown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [popoverOpen]);

  const handlePrimaryClick = () => {
    if (disabled) return;
    if (voice.state === 'off' || voice.state === 'error') {
      void voice.enable();
      return;
    }
    if (voice.state === 'speaking') {
      voice.stopSpeaking();
      return;
    }
    if (voice.state === 'paused') {
      if (voice.pauseReason !== 'manual_mic') {
        void voice.resume();
      }
      return;
    }
    if (voice.state === 'loading_models') {
      voice.disable();
      return;
    }
    voice.pause('manual');
  };

  if (!voice.isActive) {
    return (
      <div className={`recipe-cook-voice-control-group is-${variant}`}>
        <button
          type="button"
          className={`recipe-cook-status-chip recipe-cook-voice-chip ${meta.toneClass}`}
          disabled={disabled}
          aria-pressed={false}
          aria-label={meta.ariaLabel}
          title={voice.errorMessage || meta.ariaLabel}
          onClick={handlePrimaryClick}
        >
          <CookingVoiceMicIcon active={false} />
          <span className="recipe-cook-voice-label">{meta.label}</span>
        </button>
      </div>
    );
  }

  return (
    <div ref={anchorRef} className={`recipe-cook-voice-control-group is-${variant}`}>
      <div className={`recipe-cook-voice-split-pill ${meta.toneClass}`}>
        <button
          type="button"
          className="recipe-cook-voice-split-main"
          aria-pressed={voice.isActive}
          aria-label={meta.ariaLabel}
          title={meta.ariaLabel}
          onClick={handlePrimaryClick}
        >
          {renderVoiceLeadCue(voice.state, 3)}
          <span className="recipe-cook-voice-label">{meta.label}</span>
          {voice.sensitivity === 'noisy_kitchen' ? (
            <span className="recipe-cook-voice-noisy-tag">抗噪</span>
          ) : null}
        </button>
        <span className="recipe-cook-voice-split-sep" aria-hidden="true" />
        <button
          ref={moreBtnRef}
          type="button"
          className="recipe-cook-voice-split-more"
          aria-label="免提语音设置与控制"
          aria-expanded={popoverOpen}
          aria-controls="recipe-cook-voice-popover"
          title="语音设置与控制"
          onClick={() => setPopoverOpen((open) => !open)}
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="m6 9 6 6 6-6" />
          </svg>
        </button>
      </div>

      {meta.liveAnnouncement ? (
        <span className="recipe-cook-voice-sr-only" role="status" aria-live="polite">
          {meta.liveAnnouncement}
        </span>
      ) : null}

      {popoverOpen ? (
        <div
          id="recipe-cook-voice-popover"
          className="recipe-cook-voice-popover"
          role="region"
          aria-label="免提语音设置"
        >
          <div className="recipe-cook-voice-popover-head">
            <div className="recipe-cook-voice-popover-title">
              <span className={`recipe-cook-voice-panel-dot is-${voice.state}`} aria-hidden="true" />
              <strong>免提语音设置</strong>
            </div>
            <span className="recipe-cook-voice-popover-wake">喊「小灶小灶」唤醒</span>
          </div>

          <div className="recipe-cook-voice-popover-section">
            <span className="recipe-cook-voice-popover-label">厨房拾音环境</span>
            <div className="recipe-cook-voice-popover-seg" role="radiogroup" aria-label="厨房拾音环境">
              <button
                type="button"
                role="radio"
                aria-checked={voice.sensitivity === 'standard'}
                className={`recipe-cook-voice-popover-seg-btn${voice.sensitivity === 'standard' ? ' is-selected' : ''}`}
                onClick={() => voice.setSensitivity('standard')}
              >
                常规厨房
              </button>
              <button
                type="button"
                role="radio"
                aria-checked={voice.sensitivity === 'noisy_kitchen'}
                className={`recipe-cook-voice-popover-seg-btn${voice.sensitivity === 'noisy_kitchen' ? ' is-selected' : ''}`}
                onClick={() => voice.setSensitivity('noisy_kitchen')}
              >
                油烟抗噪
              </button>
            </div>
            <p className="recipe-cook-voice-popover-hint">
              {voice.sensitivity === 'noisy_kitchen'
                ? '已提高抽油烟机与爆炒背景抗误触发阈值'
                : '适合安静备菜或中小火炖煮环境'}
            </p>
            {wakeLockDisabledHint ? (
              <p className="recipe-cook-voice-popover-hint is-warn">建议开启屏幕常亮，锁屏后会暂停监听</p>
            ) : null}
          </div>

          <div className="recipe-cook-voice-popover-actions">
            {voice.pauseReason !== 'manual_mic' ? (
              <button
                type="button"
                className="recipe-cook-voice-popover-btn"
                onClick={() => {
                  setPopoverOpen(false);
                  if (voice.state === 'paused') {
                    void voice.resume();
                  } else {
                    voice.pause('manual');
                  }
                }}
              >
                {voice.state === 'paused' ? '恢复监听' : '暂时暂停'}
              </button>
            ) : null}
            <button
              type="button"
              className="recipe-cook-voice-popover-btn is-danger"
              onClick={() => {
                setPopoverOpen(false);
                voice.disable();
              }}
            >
              关闭免提
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}

/**
 * V3 Sculptural Curved-Tail Speech Bubble Pop anchored directly above the collapsed
 * bottom-right Xiaozao Companion Dock on Desktop & Tablet.
 * Never rendered on the left recipe step stage and suppressed when the panel is open.
 */
export function CookingVoiceSpeechBubble({
  voice,
  isAssistantOpen,
  onOpenAssistant,
}: {
  voice: CookingVoiceControlValue;
  isAssistantOpen: boolean;
  onOpenAssistant: () => void;
}) {
  if (isAssistantOpen) return null;

  // 1) Error speech bubble
  if (voice.state === 'error' && voice.errorMessage) {
    const canRetry = isRetryableVoiceError(voice.errorCode);
    return (
      <div className="recipe-cook-voice-bubble-slot" role="alert" aria-live="assertive">
        <div className="recipe-cook-voice-bubble-shadow is-error">
          <div className="recipe-cook-voice-bubble is-error">
            <div className="recipe-cook-voice-bubble-top">
              <div className="recipe-cook-voice-bubble-title-wrap">
                <span className="recipe-cook-voice-bubble-badge is-error" aria-hidden="true">
                  <CookingVoiceAlertIcon />
                </span>
                <strong>免提语音不可用</strong>
              </div>
              <button
                type="button"
                className="recipe-cook-voice-bubble-close"
                aria-label="关闭语音提醒"
                onClick={voice.disable}
              >
                <span className="recipe-cook-voice-bubble-close-cap" aria-hidden="true">
                  <DashboardIcon name="x" />
                </span>
              </button>
            </div>
            <p className="recipe-cook-voice-bubble-body">{voice.errorMessage}</p>
            <div className="recipe-cook-voice-bubble-footer-actions">
              <button
                type="button"
                className="recipe-cook-voice-bubble-btn"
                onClick={onOpenAssistant}
              >
                <span className="recipe-cook-voice-bubble-cap">打字问小灶</span>
              </button>
              {canRetry ? (
                <button
                  type="button"
                  className="recipe-cook-voice-bubble-btn is-danger"
                  onClick={() => void voice.enable()}
                >
                  <span className="recipe-cook-voice-bubble-cap">重新授权</span>
                </button>
              ) : null}
            </div>
            <CookingVoiceBubbleTail />
          </div>
        </div>
      </div>
    );
  }

  // 2) Live Speaking speech bubble
  if (voice.state === 'speaking') {
    const spoken = (voice.speakingText || '').trim();
    return (
      <div className="recipe-cook-voice-bubble-slot" role="status" aria-live="polite">
        <div className="recipe-cook-voice-bubble-shadow is-speaking">
          <div className="recipe-cook-voice-bubble is-speaking">
            <div className="recipe-cook-voice-bubble-top">
              <span className="recipe-cook-voice-bubble-speaking-pill">
                <CookingVoiceWaveBars count={4} />
                <span>小灶正在说</span>
              </span>
              <button
                type="button"
                className="recipe-cook-voice-bubble-stop-btn"
                onClick={voice.stopSpeaking}
              >
                <span className="recipe-cook-voice-bubble-cap">
                  <span className="recipe-cook-voice-stop-square" aria-hidden="true" />
                  <span>停播</span>
                </span>
              </button>
            </div>
            <p className="recipe-cook-voice-bubble-quote">
              {spoken || '正在为你语音播报当前步骤与建议…'}
            </p>
            <div className="recipe-cook-voice-bubble-speaking-foot">
              <span>喊「小灶小灶」可随时打断</span>
              <button
                type="button"
                className="recipe-cook-voice-bubble-link"
                onClick={onOpenAssistant}
              >
                <span>展开完整对话</span>
                <DashboardIcon name="chevron" />
              </button>
            </div>
            <CookingVoiceBubbleTail />
          </div>
        </div>
      </div>
    );
  }

  // 3) Transient Command / AI-Routed Feedback Bubble (suppressed during loading/listening/paused)
  if (
    voice.feedback
    && voice.state !== 'loading_models'
    && voice.state !== 'listening'
  ) {
    const fb = voice.feedback;
    const isAiRouted = Boolean(fb.canOpenAssistant);
    const toneClass = isAiRouted ? 'is-ai' : fb.tone === 'danger' ? 'is-error' : 'is-feedback';

    if (isAiRouted) {
      return (
        <div
          key={`ai-${fb.transcript ?? ''}-${fb.text}`}
          className="recipe-cook-voice-bubble-slot is-hug"
          role="status"
          aria-live="polite"
        >
          <div className="recipe-cook-voice-bubble-shadow is-warm">
            <div className={`recipe-cook-voice-bubble ${toneClass}`}>
              <div className="recipe-cook-voice-bubble-ai-row">
                <span className="recipe-cook-voice-bubble-badge is-ai" aria-hidden="true">
                  <DashboardIcon name="sparkles" />
                </span>
                <div className="recipe-cook-voice-bubble-copy">
                  {fb.transcript ? <em>「{fb.transcript}」</em> : null}
                  <strong>{fb.text}</strong>
                </div>
                <button
                  type="button"
                  className="recipe-cook-voice-bubble-btn is-accent"
                  onClick={onOpenAssistant}
                >
                  <span className="recipe-cook-voice-bubble-cap">
                    <span>看回复</span>
                    <DashboardIcon name="chevron" />
                  </span>
                </button>
                <button
                  type="button"
                  className="recipe-cook-voice-bubble-close"
                  aria-label="关闭语音反馈"
                  onClick={voice.dismissFeedback}
                >
                  <span className="recipe-cook-voice-bubble-close-cap" aria-hidden="true">
                    <DashboardIcon name="x" />
                  </span>
                </button>
              </div>
              <CookingVoiceBubbleTail />
            </div>
          </div>
        </div>
      );
    }

    return (
      <div
        key={`fb-${fb.transcript ?? ''}-${fb.text}`}
        className="recipe-cook-voice-bubble-slot is-hug"
        role="status"
        aria-live="polite"
      >
        <div className="recipe-cook-voice-bubble-shadow is-warm">
          <div className={`recipe-cook-voice-bubble ${toneClass}`}>
            <div className="recipe-cook-voice-bubble-fb-row">
              <span className={`recipe-cook-voice-bubble-badge ${fb.tone === 'danger' ? 'is-error' : 'is-success'}`} aria-hidden="true">
                {fb.tone === 'danger' ? <CookingVoiceAlertIcon /> : <DashboardIcon name="check" />}
              </span>
              <div className="recipe-cook-voice-bubble-copy">
                {fb.transcript ? <em>「{fb.transcript}」</em> : null}
                <strong>{fb.text}</strong>
              </div>
              <button
                type="button"
                className="recipe-cook-voice-bubble-close"
                aria-label="关闭语音反馈"
                onClick={voice.dismissFeedback}
              >
                <span className="recipe-cook-voice-bubble-close-cap" aria-hidden="true">
                  <DashboardIcon name="x" />
                </span>
              </button>
            </div>
            <div className="recipe-cook-voice-bubble-fadebar" aria-hidden="true">
              <span />
            </div>
            <CookingVoiceBubbleTail />
          </div>
        </div>
      </div>
    );
  }

  return null;
}

/**
 * Mobile-only single morphing thumb-zone voice capsule placed directly above bottom step actions.
 * Replaces the legacy double stacked green strips at the top of the mobile cooking screen.
 */
export function CookingVoiceMobileThumbBar({
  voice,
  onOpenAssistant,
}: {
  voice: CookingVoiceControlValue;
  onOpenAssistant: () => void;
}) {
  const showError = voice.state === 'error' && Boolean(voice.errorMessage);
  const showFeedback = !showError
    && voice.state !== 'loading_models'
    && voice.state !== 'listening'
    && voice.state !== 'speaking'
    && Boolean(voice.feedback);

  if (!voice.isActive && !showError && !showFeedback) {
    return null;
  }

  const meta = resolveStatusMeta(voice);

  if (showError) {
    return (
      <div className="recipe-cook-voice-mobile-dock" role="alert" aria-live="assertive">
        <div className="recipe-cook-voice-thumb-capsule is-error">
          <div className="recipe-cook-voice-thumb-lead">
            <span className="recipe-cook-voice-thumb-text">{voice.errorMessage}</span>
          </div>
          <div className="recipe-cook-voice-thumb-actions">
            {isRetryableVoiceError(voice.errorCode) ? (
              <button
                type="button"
                className="recipe-cook-voice-thumb-btn is-primary"
                onClick={() => void voice.enable()}
              >
                <span className="recipe-cook-voice-thumb-btn-cap">重试</span>
              </button>
            ) : null}
            <button
              type="button"
              className="recipe-cook-voice-thumb-close"
              aria-label="关闭语音提示"
              onClick={voice.disable}
            >
              <span className="recipe-cook-voice-thumb-close-cap" aria-hidden="true">
                <DashboardIcon name="x" />
              </span>
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (voice.state === 'loading_models') {
    const pct = voice.loadProgress?.percent ?? 0;
    return (
      <div className="recipe-cook-voice-mobile-dock" role="status" aria-live="polite">
        <div className="recipe-cook-voice-thumb-capsule is-loading">
          <div className="recipe-cook-voice-thumb-lead">
            <span className="recipe-cook-voice-spinner" aria-hidden="true" />
            <span className="recipe-cook-voice-thumb-text">
              准备语音模型{pct > 0 ? ` ${pct}%` : '…'}
            </span>
          </div>
          <div className="recipe-cook-voice-thumb-actions">
            <button
              type="button"
              className="recipe-cook-voice-thumb-btn"
              onClick={voice.disable}
            >
              <span className="recipe-cook-voice-thumb-btn-cap">取消</span>
            </button>
          </div>
          <div className="recipe-cook-voice-thumb-progress" aria-hidden="true">
            <span style={{ width: `${Math.max(8, Math.min(100, pct))}%` }} />
          </div>
        </div>
      </div>
    );
  }

  if (showFeedback && voice.feedback) {
    const fb = voice.feedback;
    const toneClass = fb.tone === 'danger' ? 'is-error' : fb.tone === 'warning' ? 'is-listening' : 'is-standby';
    return (
      <div className="recipe-cook-voice-mobile-dock" role="status" aria-live="polite">
        <div className={`recipe-cook-voice-thumb-capsule ${toneClass}`}>
          <div className="recipe-cook-voice-thumb-lead">
            <span className="recipe-cook-voice-dot" aria-hidden="true" />
            <span className="recipe-cook-voice-thumb-text">
              {fb.transcript ? <em>「{fb.transcript}」</em> : null}
              {fb.text}
            </span>
          </div>
          <div className="recipe-cook-voice-thumb-actions">
            {fb.canOpenAssistant ? (
              <button
                type="button"
                className="recipe-cook-voice-thumb-btn is-primary"
                onClick={onOpenAssistant}
              >
                <span className="recipe-cook-voice-thumb-btn-cap">看小灶</span>
              </button>
            ) : null}
            <button
              type="button"
              className="recipe-cook-voice-thumb-close"
              aria-label="关闭语音反馈"
              onClick={voice.dismissFeedback}
            >
              <span className="recipe-cook-voice-thumb-close-cap" aria-hidden="true">
                <DashboardIcon name="x" />
              </span>
            </button>
          </div>
        </div>
      </div>
    );
  }

  const isStandby = voice.state === 'standby';
  const isPausedResumable = voice.state === 'paused' && voice.pauseReason !== 'manual_mic';

  return (
    <div className="recipe-cook-voice-mobile-dock" role="status" aria-live="polite">
      <div className={`recipe-cook-voice-thumb-capsule ${meta.toneClass}`}>
        <div className="recipe-cook-voice-thumb-lead">
          {renderVoiceLeadCue(voice.state, 4)}
          <span className="recipe-cook-voice-thumb-text">{meta.compactLabel}</span>
        </div>
        <div className="recipe-cook-voice-thumb-actions">
          {isStandby ? (
            <button
              type="button"
              className={`recipe-cook-voice-thumb-btn${voice.sensitivity === 'noisy_kitchen' ? ' is-accent' : ''}`}
              aria-label="切换厨房拾音模式"
              onClick={() => voice.setSensitivity(voice.sensitivity === 'noisy_kitchen' ? 'standard' : 'noisy_kitchen')}
            >
              <span className="recipe-cook-voice-thumb-btn-cap">
                {voice.sensitivity === 'noisy_kitchen' ? '抗噪中' : '常规'}
              </span>
            </button>
          ) : null}
          {voice.state === 'speaking' ? (
            <button
              type="button"
              className="recipe-cook-voice-thumb-btn"
              onClick={voice.stopSpeaking}
            >
              <span className="recipe-cook-voice-thumb-btn-cap">
                <span className="recipe-cook-voice-stop-square" aria-hidden="true" />
                <span>停播</span>
              </span>
            </button>
          ) : null}
          {voice.state === 'listening' || voice.state === 'followup' ? (
            <button
              type="button"
              className="recipe-cook-voice-thumb-btn"
              onClick={() => voice.pause('manual')}
            >
              <span className="recipe-cook-voice-thumb-btn-cap">
                {voice.state === 'followup' ? '结束' : '取消'}
              </span>
            </button>
          ) : null}
          {isPausedResumable ? (
            <button
              type="button"
              className="recipe-cook-voice-thumb-btn is-primary"
              onClick={() => void voice.resume()}
            >
              <span className="recipe-cook-voice-thumb-btn-cap">恢复</span>
            </button>
          ) : null}
          <button
            type="button"
            className="recipe-cook-voice-thumb-close"
            aria-label="关闭免提语音唤醒"
            onClick={voice.disable}
          >
            <span className="recipe-cook-voice-thumb-close-cap" aria-hidden="true">
              <DashboardIcon name="x" />
            </span>
          </button>
        </div>
        {voice.state === 'followup' ? (
          <div className="recipe-cook-voice-thumb-progress is-followup" aria-hidden="true">
            <span />
          </div>
        ) : null}
      </div>
    </div>
  );
}
