import { useEffect, useRef, useState, type ReactNode } from 'react';
import { DashboardIcon } from '../../app/shellIcons';
import type { CookingVoiceControlValue } from './useCookingVoiceControl';

const SVG_BASE = {
  className: 'recipe-cook-voice-icon',
  viewBox: '0 0 24 24',
  fill: 'none',
  stroke: 'currentColor',
  strokeLinecap: 'round' as const,
  strokeLinejoin: 'round' as const,
  'aria-hidden': true,
};

export function CookingVoiceMicIcon({ active = false }: { active?: boolean }) {
  return (
    <svg {...SVG_BASE} strokeWidth="1.9">
      <rect x="9" y="3.5" width="6" height="10.5" rx="3" />
      <path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3M9 21h6" />
      {active ? <path d="M2.5 9.5a10 10 0 0 0 0 4M21.5 9.5a10 10 0 0 1 0 4" /> : null}
    </svg>
  );
}

export function CookingVoiceWaveBars({ count = 4 }: { count?: 3 | 4 | 5 }) {
  return (
    <span className="recipe-cook-voice-wave" aria-hidden="true">
      <i /><i /><i />
      {count >= 4 ? <i /> : null}
      {count >= 5 ? <i /> : null}
    </span>
  );
}

function CookingVoiceAlertIcon() {
  return (
    <svg {...SVG_BASE} strokeWidth="2.1">
      <path d="M12 7v6.5M12 17.2h.01" />
    </svg>
  );
}

const TAIL_D = 'M0 1.5C3.2 2.2 4.4 5.4 4 9.1 3.8 11 5.5 11.6 6.8 10.4 11.8 5.2 17 1.8 24 1.5';

function CookingVoiceBubbleTail() {
  return (
    <svg className="recipe-cook-voice-bubble-tail" width="24" height="12" viewBox="0 0 24 12" fill="none" aria-hidden="true">
      <path className="recipe-cook-voice-bubble-tail-fill" d={`${TAIL_D}V0H0Z`} />
      <path className="recipe-cook-voice-bubble-tail-stroke" d={TAIL_D} strokeWidth="1" strokeLinecap="round" />
    </svg>
  );
}

const NON_RETRYABLE = new Set(['stt_unavailable', 'insecure_context', 'models_not_installed']);
export const isRetryableVoiceError = (code: CookingVoiceControlValue['errorCode']) => !code || !NON_RETRYABLE.has(code);

export type CookingVoiceDisplayMeta = {
  label: string;
  compact: string;
  tone: string;
  aria: string;
  live: string;
  dockTitle: string;
  dockSub: string;
  panelText: string;
};

export function resolveCookingVoiceDisplay(
  voice: CookingVoiceControlValue,
  isSending = false,
): CookingVoiceDisplayMeta {
  const s = voice.state;
  const tone = `is-${s === 'loading_models' ? 'loading' : s}`;
  const busySub = isSending ? '正在思考回复…' : '';
  const build = (
    label: string,
    compact: string,
    dockSub: string,
    extra: Partial<Pick<CookingVoiceDisplayMeta, 'aria' | 'live' | 'dockTitle' | 'panelText'>> = {},
  ): CookingVoiceDisplayMeta => ({
    label,
    compact,
    tone,
    aria: extra.aria ?? label,
    live: extra.live ?? compact,
    dockTitle: extra.dockTitle ?? compact,
    dockSub,
    panelText: extra.panelText ?? compact,
  });

  if (s === 'loading_models') {
    const pct = voice.loadProgress?.percent ?? 0;
    const suffix = pct > 0 ? ` ${pct}%` : '…';
    const text = `准备语音模型${suffix}`;
    return build(`准备模型${suffix}`, text, '首次下载后自动秒开');
  }
  if (s === 'standby') {
    return build('喊「小灶小灶」', '喊「小灶小灶」', busySub || '免提待命中 · 喊「小灶小灶」', {
      dockTitle: '小灶陪做',
      panelText: '喊「小灶小灶」唤醒',
    });
  }
  if (s === 'listening') return build('正在听你说…', '正在听你说…', '直接说“下一步”“倒计时3分钟”或问火候');
  if (s === 'processing') return build('正在处理…', '正在识别处理…', '正在理解语音指令');
  if (s === 'speaking') return build('播报中 · 停播', '小灶播报中', '喊「小灶小灶」或点停播可打断');
  if (s === 'followup') return build('还在听 · 继续说', '还在听，可直接继续说', '不用再喊「小灶小灶」');
  if (s === 'paused') {
    const r = voice.pauseReason;
    if (r === 'manual_mic') {
      const text = '手动录音中，结束后自动恢复免提监听';
      return build('手动录音中', '手动录音中 · 免提暂避', text, { dockTitle: '手动录音中', panelText: text });
    }
    const compact = r === 'background' ? '后台已暂停' : (r === 'ios_interrupted' || r === 'track_ended') ? '音频中断' : '免提已暂停';
    const sub = `${compact}，点恢复继续监听`;
    return build(`${compact} · 恢复`, compact, sub, { panelText: sub });
  }
  if (s === 'error') {
    const msg = voice.errorMessage || '免提语音不可用';
    return build('唤醒不可用 · 重试', msg, isRetryableVoiceError(voice.errorCode) ? '允许麦克风权限后可重试' : '仍可打字或点麦克风问小灶', {
      aria: msg,
      dockTitle: '免提语音不可用',
    });
  }
  const noStt = !voice.sttAvailable;
  const offAria = noStt ? '未配置语音识别，暂不可开启免提' : '开启做菜免提语音唤醒（喊小灶小灶）';
  return build('免提唤醒', '开启免提唤醒', busySub || '可开启免提唤醒，或随时问火候', {
    aria: offAria,
    live: '',
    dockTitle: '小灶陪做',
    panelText: noStt ? offAria : '免提唤醒未开启',
  });
}

export function CookingVoiceLeadCue({
  state,
  bars = 3,
  dotFallback = false,
}: {
  state: CookingVoiceControlValue['state'];
  bars?: 3 | 4 | 5;
  dotFallback?: boolean;
}) {
  if (state === 'listening' || state === 'followup') return <CookingVoiceWaveBars count={bars} />;
  if (state === 'standby') return <span className="recipe-cook-voice-dot is-breathe" aria-hidden="true" />;
  if (state === 'loading_models' || state === 'processing') return <span className="recipe-cook-voice-spinner" aria-hidden="true" />;
  if (dotFallback) return <span className={`recipe-cook-voice-panel-dot is-${state}`} aria-hidden="true" />;
  if (state === 'speaking') return <span className="recipe-cook-voice-icon" aria-hidden="true"><DashboardIcon name="speaker" /></span>;
  if (state === 'paused') return <span className="recipe-cook-voice-pause-glyph" aria-hidden="true"><i /><i /></span>;
  return <CookingVoiceMicIcon active={false} />;
}

function triggerVoiceAction(voice: CookingVoiceControlValue, mode: 'toggle' | 'pause') {
  if (!voice.sttAvailable && voice.state === 'off') return;
  if (voice.state === 'off' || voice.state === 'error') { void voice.enable(); return; }
  if (voice.state === 'speaking') { voice.stopSpeaking(); return; }
  if (voice.state === 'paused') { if (voice.pauseReason !== 'manual_mic') void voice.resume(); return; }
  if (mode === 'toggle' || voice.state === 'loading_models') { voice.disable(); return; }
  voice.pause('manual');
}

function CapBtn({ cls, capCls, ariaLabel, onClick, children }: {
  cls: string;
  capCls: string;
  ariaLabel?: string;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button type="button" className={cls} aria-label={ariaLabel} onClick={onClick}>
      <span className={capCls}>{children}</span>
    </button>
  );
}

function CloseCapBtn({ cls, capCls, label, onClick }: {
  cls: string;
  capCls: string;
  label: string;
  onClick: () => void;
}) {
  return (
    <button type="button" className={cls} aria-label={label} onClick={onClick}>
      <span className={capCls} aria-hidden="true"><DashboardIcon name="x" /></span>
    </button>
  );
}

export function CookingVoiceMobileHeaderButton({ voice }: { voice: CookingVoiceControlValue }) {
  const meta = resolveCookingVoiceDisplay(voice);
  const disabled = !voice.sttAvailable && voice.state === 'off';
  const showActiveRing = voice.isActive && voice.state !== 'paused';
  const actionLabel = voice.state === 'off' || voice.state === 'error'
    ? (disabled ? meta.aria : '开启免提语音唤醒（喊小灶小灶）')
    : voice.state === 'speaking' || voice.state === 'paused'
      ? meta.aria
      : '关闭免提语音唤醒';

  return (
    <button
      type="button"
      className={`recipe-cook-mobile-icon-btn recipe-cook-voice-mobile-btn ${meta.tone}${showActiveRing ? ' active' : ''}`}
      disabled={disabled}
      aria-pressed={voice.isActive}
      aria-label={actionLabel}
      title={voice.errorMessage || actionLabel}
      onClick={() => triggerVoiceAction(voice, 'toggle')}
    >
      <span className="recipe-cook-mobile-cap" aria-hidden="true">
        {voice.state === 'listening' ? <CookingVoiceWaveBars count={3} /> : <CookingVoiceMicIcon active={showActiveRing} />}
      </span>
    </button>
  );
}

const SENSITIVITY_MODES = [
  ['standard', '常规厨房'],
  ['noisy_kitchen', '油烟抗噪'],
] as const;

export function CookingVoiceStatusPill({
  voice,
  variant = 'desktop',
  wakeLockDisabledHint = false,
}: {
  voice: CookingVoiceControlValue;
  variant?: 'desktop' | 'mobile';
  wakeLockDisabledHint?: boolean;
}) {
  const meta = resolveCookingVoiceDisplay(voice);
  const disabled = !voice.sttAvailable && voice.state === 'off';
  const [popoverOpen, setPopoverOpen] = useState(false);
  const anchorRef = useRef<HTMLDivElement | null>(null);
  const moreBtnRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (!voice.isActive) setPopoverOpen(false);
  }, [voice.isActive]);

  useEffect(() => {
    if (!popoverOpen) return undefined;
    const onPointerDown = (e: PointerEvent) => {
      if (!anchorRef.current?.contains(e.target as Node)) setPopoverOpen(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        setPopoverOpen(false);
        moreBtnRef.current?.focus();
      }
    };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [popoverOpen]);

  if (!voice.isActive) {
    return (
      <div className={`recipe-cook-voice-control-group is-${variant}`}>
        <button
          type="button"
          className={`recipe-cook-status-chip recipe-cook-voice-chip ${meta.tone}`}
          disabled={disabled}
          aria-pressed={false}
          aria-label={meta.aria}
          title={voice.errorMessage || meta.aria}
          onClick={() => triggerVoiceAction(voice, 'pause')}
        >
          <CookingVoiceMicIcon active={false} />
          <span className="recipe-cook-voice-label">{meta.label}</span>
        </button>
      </div>
    );
  }

  return (
    <div ref={anchorRef} className={`recipe-cook-voice-control-group is-${variant}`}>
      <div className={`recipe-cook-voice-split-pill ${meta.tone}`}>
        <button
          type="button"
          className="recipe-cook-voice-split-main"
          aria-pressed={voice.isActive}
          aria-label={meta.aria}
          title={meta.aria}
          onClick={() => triggerVoiceAction(voice, 'pause')}
        >
          <CookingVoiceLeadCue state={voice.state} bars={3} />
          <span className="recipe-cook-voice-label">{meta.label}</span>
          {voice.sensitivity === 'noisy_kitchen' ? <span className="recipe-cook-voice-noisy-tag">抗噪</span> : null}
        </button>
        <span className="recipe-cook-voice-split-sep" aria-hidden="true" />
        <button
          ref={moreBtnRef}
          type="button"
          className="recipe-cook-voice-split-more"
          aria-label="免提语音设置与控制"
          aria-expanded={popoverOpen}
          aria-controls="recipe-cook-voice-popover"
          title="免提语音设置"
          onClick={() => setPopoverOpen((open) => !open)}
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="m6 9 6 6 6-6" />
          </svg>
        </button>
      </div>

      {meta.live ? <span className="recipe-cook-voice-sr-only" role="status" aria-live="polite">{meta.live}</span> : null}

      {popoverOpen ? (
        <div id="recipe-cook-voice-popover" className="recipe-cook-voice-popover" role="region" aria-label="免提语音设置">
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
              {SENSITIVITY_MODES.map(([mode, text]) => (
                <button
                  key={mode}
                  type="button"
                  role="radio"
                  aria-checked={voice.sensitivity === mode}
                  className={`recipe-cook-voice-popover-seg-btn${voice.sensitivity === mode ? ' is-selected' : ''}`}
                  onClick={() => voice.setSensitivity(mode)}
                >
                  {text}
                </button>
              ))}
            </div>
            <p className="recipe-cook-voice-popover-hint">
              {voice.sensitivity === 'noisy_kitchen' ? '抗油烟与爆炒背景误触发' : '适合安静备菜或中小火炖煮'}
            </p>
            {wakeLockDisabledHint ? <p className="recipe-cook-voice-popover-hint is-warn">建议开启屏幕常亮，锁屏后会暂停监听</p> : null}
          </div>
          <div className="recipe-cook-voice-popover-actions">
            {voice.pauseReason !== 'manual_mic' ? (
              <button
                type="button"
                className="recipe-cook-voice-popover-btn"
                onClick={() => {
                  setPopoverOpen(false);
                  if (voice.state === 'paused') void voice.resume();
                  else voice.pause('manual');
                }}
              >
                {voice.state === 'paused' ? '恢复监听' : '暂时暂停'}
              </button>
            ) : null}
            <button
              type="button"
              className="recipe-cook-voice-popover-btn is-danger"
              onClick={() => { setPopoverOpen(false); voice.disable(); }}
            >
              关闭免提
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}

function BubbleShell({
  role,
  live,
  hug,
  shadowClass,
  bubbleClass,
  children,
}: {
  role: 'status' | 'alert';
  live: 'polite' | 'assertive';
  hug?: boolean;
  shadowClass: string;
  bubbleClass: string;
  children: ReactNode;
}) {
  return (
    <div className={`recipe-cook-voice-bubble-slot${hug ? ' is-hug' : ''}`} role={role} aria-live={live}>
      <div className={`recipe-cook-voice-bubble-shadow ${shadowClass}`}>
        <div className={`recipe-cook-voice-bubble ${bubbleClass}`}>
          {children}
          <CookingVoiceBubbleTail />
        </div>
      </div>
    </div>
  );
}

const BUBBLE_CAP = 'recipe-cook-voice-bubble-cap';
const BUBBLE_CLOSE = 'recipe-cook-voice-bubble-close';
const BUBBLE_CLOSE_CAP = 'recipe-cook-voice-bubble-close-cap';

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

  if (voice.state === 'error' && voice.errorMessage) {
    return (
      <BubbleShell role="alert" live="assertive" shadowClass="is-error" bubbleClass="is-error">
        <div className="recipe-cook-voice-bubble-top">
          <div className="recipe-cook-voice-bubble-title-wrap">
            <span className="recipe-cook-voice-bubble-badge is-error" aria-hidden="true"><CookingVoiceAlertIcon /></span>
            <strong>免提语音不可用</strong>
          </div>
          <CloseCapBtn cls={BUBBLE_CLOSE} capCls={BUBBLE_CLOSE_CAP} label="关闭语音提醒" onClick={voice.disable} />
        </div>
        <p className="recipe-cook-voice-bubble-body">{voice.errorMessage}</p>
        <div className="recipe-cook-voice-bubble-footer-actions">
          <CapBtn cls="recipe-cook-voice-bubble-btn" capCls={BUBBLE_CAP} onClick={onOpenAssistant}>打字问小灶</CapBtn>
          {isRetryableVoiceError(voice.errorCode) ? (
            <CapBtn cls="recipe-cook-voice-bubble-btn is-danger" capCls={BUBBLE_CAP} onClick={() => void voice.enable()}>重新授权</CapBtn>
          ) : null}
        </div>
      </BubbleShell>
    );
  }

  if (voice.state === 'speaking') {
    const spoken = (voice.speakingText || '').trim();
    return (
      <BubbleShell role="status" live="polite" shadowClass="is-speaking" bubbleClass="is-speaking">
        <div className="recipe-cook-voice-bubble-top">
          <span className="recipe-cook-voice-bubble-speaking-pill">
            <CookingVoiceWaveBars count={4} />
            <span>小灶正在说</span>
          </span>
          <CapBtn cls="recipe-cook-voice-bubble-stop-btn" capCls={BUBBLE_CAP} onClick={voice.stopSpeaking}>
            <span className="recipe-cook-voice-stop-square" aria-hidden="true" />
            <span>停播</span>
          </CapBtn>
        </div>
        <p className="recipe-cook-voice-bubble-quote">{spoken || '正在语音播报当前步骤…'}</p>
        <div className="recipe-cook-voice-bubble-speaking-foot">
          <span>喊「小灶小灶」可随时打断</span>
          <button type="button" className="recipe-cook-voice-bubble-link" onClick={onOpenAssistant}>
            <span>展开完整对话</span>
            <DashboardIcon name="chevron" />
          </button>
        </div>
      </BubbleShell>
    );
  }

  if (voice.feedback && voice.state !== 'loading_models' && voice.state !== 'listening') {
    const fb = voice.feedback;
    const isAi = Boolean(fb.canOpenAssistant);
    const isDanger = fb.tone === 'danger';
    return (
      <BubbleShell
        key={`${isAi ? 'ai' : 'fb'}-${fb.transcript ?? ''}-${fb.text}`}
        role="status"
        live="polite"
        hug
        shadowClass="is-warm"
        bubbleClass={isAi ? 'is-ai' : isDanger ? 'is-error' : 'is-feedback'}
      >
        <div className={isAi ? 'recipe-cook-voice-bubble-ai-row' : 'recipe-cook-voice-bubble-fb-row'}>
          <span className={`recipe-cook-voice-bubble-badge ${isAi ? 'is-ai' : isDanger ? 'is-error' : 'is-success'}`} aria-hidden="true">
            {isAi ? <DashboardIcon name="sparkles" /> : isDanger ? <CookingVoiceAlertIcon /> : <DashboardIcon name="check" />}
          </span>
          <div className="recipe-cook-voice-bubble-copy">
            {fb.transcript ? <em>「{fb.transcript}」</em> : null}
            <strong>{fb.text}</strong>
          </div>
          {isAi ? (
            <CapBtn cls="recipe-cook-voice-bubble-btn is-accent" capCls={BUBBLE_CAP} onClick={onOpenAssistant}>
              <span>看回复</span>
              <DashboardIcon name="chevron" />
            </CapBtn>
          ) : null}
          <CloseCapBtn cls={BUBBLE_CLOSE} capCls={BUBBLE_CLOSE_CAP} label="关闭语音反馈" onClick={voice.dismissFeedback} />
        </div>
        {!isAi ? <div className="recipe-cook-voice-bubble-fadebar" aria-hidden="true"><span /></div> : null}
      </BubbleShell>
    );
  }

  return null;
}

const THUMB_BTN = 'recipe-cook-voice-thumb-btn';
const THUMB_CAP = 'recipe-cook-voice-thumb-btn-cap';
const THUMB_CLOSE = 'recipe-cook-voice-thumb-close';
const THUMB_CLOSE_CAP = 'recipe-cook-voice-thumb-close-cap';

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

  if (!voice.isActive && !showError && !showFeedback) return null;

  const meta = resolveCookingVoiceDisplay(voice);
  const fb = showFeedback ? voice.feedback : null;
  const pct = voice.loadProgress?.percent ?? 0;

  const toneClass = showError
    ? 'is-error'
    : fb
      ? (fb.tone === 'danger' ? 'is-error' : fb.tone === 'warning' ? 'is-listening' : 'is-standby')
      : meta.tone;

  const leadCue = showError
    ? null
    : fb
      ? <span className="recipe-cook-voice-dot" aria-hidden="true" />
      : <CookingVoiceLeadCue state={voice.state} bars={4} />;

  const leadText: ReactNode = showError
    ? voice.errorMessage
    : fb
      ? <>{fb.transcript ? <em>「{fb.transcript}」</em> : null}{fb.text}</>
      : meta.compact;

  let action: ReactNode = null;
  let closeBtn: ReactNode = <CloseCapBtn cls={THUMB_CLOSE} capCls={THUMB_CLOSE_CAP} label="关闭免提语音唤醒" onClick={voice.disable} />;

  if (showError) {
    action = isRetryableVoiceError(voice.errorCode) ? <CapBtn cls={`${THUMB_BTN} is-primary`} capCls={THUMB_CAP} onClick={() => void voice.enable()}>重试</CapBtn> : null;
    closeBtn = <CloseCapBtn cls={THUMB_CLOSE} capCls={THUMB_CLOSE_CAP} label="关闭语音提示" onClick={voice.disable} />;
  } else if (voice.state === 'loading_models') {
    action = <CapBtn cls={THUMB_BTN} capCls={THUMB_CAP} onClick={voice.disable}>取消</CapBtn>;
    closeBtn = null;
  } else if (fb) {
    action = fb.canOpenAssistant ? <CapBtn cls={`${THUMB_BTN} is-primary`} capCls={THUMB_CAP} onClick={onOpenAssistant}>看小灶</CapBtn> : null;
    closeBtn = <CloseCapBtn cls={THUMB_CLOSE} capCls={THUMB_CLOSE_CAP} label="关闭语音反馈" onClick={voice.dismissFeedback} />;
  } else if (voice.state === 'standby') {
    const noisy = voice.sensitivity === 'noisy_kitchen';
    action = (
      <CapBtn cls={`${THUMB_BTN}${noisy ? ' is-accent' : ''}`} capCls={THUMB_CAP} ariaLabel="切换厨房拾音模式" onClick={() => voice.setSensitivity(noisy ? 'standard' : 'noisy_kitchen')}>
        {noisy ? '抗噪中' : '常规'}
      </CapBtn>
    );
  } else if (voice.state === 'speaking') {
    action = (
      <CapBtn cls={THUMB_BTN} capCls={THUMB_CAP} onClick={voice.stopSpeaking}>
        <span className="recipe-cook-voice-stop-square" aria-hidden="true" />
        <span>停播</span>
      </CapBtn>
    );
  } else if (voice.state === 'listening' || voice.state === 'followup') {
    action = <CapBtn cls={THUMB_BTN} capCls={THUMB_CAP} onClick={() => voice.pause('manual')}>{voice.state === 'followup' ? '结束' : '取消'}</CapBtn>;
  } else if (voice.state === 'paused' && voice.pauseReason !== 'manual_mic') {
    action = <CapBtn cls={`${THUMB_BTN} is-primary`} capCls={THUMB_CAP} onClick={() => void voice.resume()}>恢复</CapBtn>;
  }

  return (
    <div className="recipe-cook-voice-mobile-dock" role={showError ? 'alert' : 'status'} aria-live={showError ? 'assertive' : 'polite'}>
      <div className={`recipe-cook-voice-thumb-capsule ${toneClass}`}>
        <div className="recipe-cook-voice-thumb-lead">
          {leadCue}
          <span className="recipe-cook-voice-thumb-text">{leadText}</span>
        </div>
        <div className="recipe-cook-voice-thumb-actions">
          {action}
          {closeBtn}
        </div>
        {voice.state === 'loading_models' ? (
          <div className="recipe-cook-voice-thumb-progress" aria-hidden="true">
            <span style={{ width: `${Math.max(8, Math.min(100, pct))}%` }} />
          </div>
        ) : voice.state === 'followup' && !fb ? (
          <div className="recipe-cook-voice-thumb-progress is-followup" aria-hidden="true"><span /></div>
        ) : null}
      </div>
    </div>
  );
}
