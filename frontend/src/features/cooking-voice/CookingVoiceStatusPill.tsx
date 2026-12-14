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
        label: `准备语音模型${suffix}`,
        compactLabel: `准备语音模型${suffix}`,
        toneClass: 'is-loading',
        ariaLabel: `正在准备语音唤醒模型${suffix}，点击取消`,
        liveAnnouncement: `正在准备语音唤醒模型${suffix}`,
      };
    }
    case 'standby':
      return {
        label: '喊「小灶小灶」',
        compactLabel: '免提待命中 · 喊「小灶小灶」',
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
        label: '播报中 · 点此停播',
        compactLabel: '小灶播报中 · 点此停播',
        toneClass: 'is-speaking',
        ariaLabel: '小灶正在语音播报，点击停止播报',
        liveAnnouncement: '小灶正在语音播报',
      };
    case 'followup':
      return {
        label: '可继续说话…',
        compactLabel: '可继续说话…',
        toneClass: 'is-followup',
        ariaLabel: '追问窗口已开启，可直接继续说话，点击可暂停',
        liveAnnouncement: '可直接继续说话',
      };
    case 'paused': {
      const pauseLabel = voice.pauseReason === 'manual_mic'
        ? '手动录音中'
        : voice.pauseReason === 'background'
          ? '后台已暂停 · 点此恢复'
          : voice.pauseReason === 'ios_interrupted' || voice.pauseReason === 'track_ended'
            ? '音频中断 · 点此恢复'
            : '已暂停 · 点此恢复';
      return {
        label: pauseLabel,
        compactLabel: pauseLabel,
        toneClass: 'is-paused',
        ariaLabel: voice.pauseReason === 'manual_mic' ? '正在手动语音输入' : `${pauseLabel}`,
        liveAnnouncement: voice.pauseReason === 'manual_mic' ? '正在手动语音输入' : '免提语音已暂停',
      };
    }
    case 'error':
      return {
        label: '唤醒不可用 · 重试',
        compactLabel: '唤醒不可用 · 点此重试',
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
      <CookingVoiceMicIcon active={showActiveRing} />
    </button>
  );
}

export function CookingVoiceStatusPill({
  voice,
  variant,
}: {
  voice: CookingVoiceControlValue;
  variant: 'desktop' | 'mobile';
}) {
  const meta = resolveStatusMeta(voice);
  const disabled = !voice.sttAvailable && voice.state === 'off';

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

  // Mobile pill intentionally avoids `.recipe-cook-util-pill` so `@layer responsive`
  // utility styles cannot override the 8 semantic voice state colors.
  const baseClass = variant === 'desktop'
    ? `recipe-cook-status-chip recipe-cook-voice-chip ${meta.toneClass}`
    : `recipe-cook-voice-pill ${meta.toneClass}`;

  return (
    <div className={`recipe-cook-voice-control-group is-${variant}`}>
      <button
        type="button"
        className={baseClass}
        disabled={disabled}
        aria-pressed={voice.isActive}
        aria-label={meta.ariaLabel}
        title={voice.errorMessage || meta.ariaLabel}
        onClick={handlePrimaryClick}
      >
        {voice.state === 'standby' ? (
          <span className="recipe-cook-voice-dot" aria-hidden="true" />
        ) : (
          <CookingVoiceMicIcon active={voice.state === 'listening' || voice.state === 'speaking' || voice.state === 'followup'} />
        )}
        <span className="recipe-cook-voice-label">
          {variant === 'desktop' ? meta.label : meta.compactLabel}
        </span>
      </button>

      {meta.liveAnnouncement ? (
        <span className="recipe-cook-voice-sr-only" role="status" aria-live="polite">
          {meta.liveAnnouncement}
        </span>
      ) : null}

      {voice.isActive ? (
        <button
          type="button"
          className={`recipe-cook-voice-close-btn is-${variant}`}
          aria-label="关闭免提语音唤醒"
          title="关闭免提唤醒"
          onClick={voice.disable}
        >
          ×
        </button>
      ) : null}
    </div>
  );
}

export function CookingVoiceFeedbackBanner({
  voice,
  onOpenAssistant,
}: {
  voice: CookingVoiceControlValue;
  onOpenAssistant?: () => void;
}) {
  const showError = voice.state === 'error' && Boolean(voice.errorMessage);
  const showLoading = voice.state === 'loading_models' && voice.loadProgress && !voice.loadProgress.fromCache;
  const showFeedback = !showError && !showLoading && Boolean(voice.feedback);

  if (!showError && !showLoading && !showFeedback) {
    return null;
  }

  if (showLoading && voice.loadProgress) {
    return (
      <div className="recipe-cook-voice-banner is-loading" role="status" aria-live="polite">
        <div className="recipe-cook-voice-banner-copy">
          <strong>正在准备本地唤醒模型（{voice.loadProgress.percent}%）</strong>
          <span>仅首次开启需要下载，后续自动秒开</span>
        </div>
        <button
          type="button"
          className="recipe-cook-voice-banner-action"
          onClick={voice.disable}
        >
          取消
        </button>
      </div>
    );
  }

  if (showError) {
    return (
      <div className="recipe-cook-voice-banner is-danger" role="alert" aria-live="assertive">
        <div className="recipe-cook-voice-banner-copy">
          <strong>{voice.errorMessage}</strong>
        </div>
        <div className="recipe-cook-voice-banner-actions">
          {voice.errorCode !== 'stt_unavailable' && voice.errorCode !== 'insecure_context' && voice.errorCode !== 'models_not_installed' ? (
            <button
              type="button"
              className="recipe-cook-voice-banner-action"
              onClick={() => void voice.enable()}
            >
              重试
            </button>
          ) : null}
          <button
            type="button"
            className="recipe-cook-voice-banner-close"
            aria-label="关闭语音提示"
            onClick={voice.disable}
          >
            ×
          </button>
        </div>
      </div>
    );
  }

  const feedback = voice.feedback!;
  return (
    <div className={`recipe-cook-voice-banner is-${feedback.tone}`} role="status" aria-live="polite">
      <div className="recipe-cook-voice-banner-copy">
        {feedback.transcript ? <em>「{feedback.transcript}」</em> : null}
        <strong>{feedback.text}</strong>
      </div>
      <div className="recipe-cook-voice-banner-actions">
        {feedback.canOpenAssistant && onOpenAssistant ? (
          <button
            type="button"
            className="recipe-cook-voice-banner-action"
            onClick={onOpenAssistant}
          >
            看小灶
          </button>
        ) : null}
        <button
          type="button"
          className="recipe-cook-voice-banner-close"
          aria-label="关闭语音反馈"
          onClick={voice.dismissFeedback}
        >
          ×
        </button>
      </div>
    </div>
  );
}
