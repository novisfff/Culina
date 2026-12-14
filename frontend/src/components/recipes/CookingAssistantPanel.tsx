import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import type {
  CookRecipePreviewResponse,
  RecipeStep,
} from '../../api/types/recipe';
import type {
  AiResultCard,
} from '../../api/types';
import { resolveAssetUrl } from '../../lib/assets';
import { ActionButton, ConfirmDialog } from '../ui-kit';
import { DashboardIcon } from '../../app/shellIcons';
import { AiVoiceInputButton } from '../../features/ai/workspace/AiVoiceInputButton';
import { useAiThreadAutoScroll } from '../../features/ai/workspace/useAiThreadAutoScroll';
import { CookingVoiceMicIcon } from '../../features/cooking-voice/CookingVoiceStatusPill';
import type {
  CookingVoiceAssistantBridge,
  CookingVoiceControlValue,
} from '../../features/cooking-voice/useCookingVoiceControl';
import { useVoicePlayback } from '../../hooks/useVoicePlayback';
import {
  hasOnsiteModelUsageOption,
  ModelUsageDegradationNotice,
} from '../../features/model-usage/ModelUsageDegradationNotice';
import {
  buildCookingAssistantRuntimeState,
  buildCookingAssistantSubject,
  describeCookingAction,
  executeCookingUiActions,
  parseCookingUiActionsCard,
  type CookingAssistantActionHandlers,
  type CookingAssistantMobileTab,
} from './cookingAssistantModel';
import type { CookTimerState, RecipeCookAssistantMessage, RecipeCookAssistantMessagePart, RecipeCookSessionState } from './RecipeWorkspaceModel';
import type { RecipeCardViewModel } from './workspaceModel';
import { useCookingAssistantState } from './useCookingAssistantState';
import { useCookingAssistantStream } from './useCookingAssistantStream';

type CookingAssistantPanelProps = {
  activeCookCard: RecipeCardViewModel;
  cookSession: RecipeCookSessionState;
  cookSteps: RecipeStep[];
  currentCookStep: RecipeStep | null;
  cookPreview: CookRecipePreviewResponse | null;
  timers: CookTimerState[];
  activeTimerId: string;
  activeMobileTab: CookingAssistantMobileTab;
  actions: CookingAssistantActionHandlers;
  onMessagesChange: (messages: RecipeCookAssistantMessage[]) => void;
  dockMode?: 'floating' | 'docked';
  openSignal?: number;
  hideTrigger?: boolean;
  ttsAvailable?: boolean;
  sharedPlayback?: ReturnType<typeof useVoicePlayback>;
  voiceControl?: CookingVoiceControlValue;
  wakeLockDisabledHint?: boolean;
  assistantBridgeRef?: { current: CookingVoiceAssistantBridge | null };
  onSendingChange?: (isSending: boolean) => void;
  onOpenChange?: (isOpen: boolean) => void;
};

function CookingAssistantTypingCue() {
  return (
    <span className="recipe-cook-ai-typing" aria-label="小灶正在回复">
      小灶正在回复
      <span aria-hidden="true">
        <i />
        <i />
        <i />
      </span>
    </span>
  );
}

function isFixedCookingSkillToolCard(part: RecipeCookAssistantMessagePart) {
  return part.type === 'tool_card' && (part.label === '步骤建议' || part.label === '处理步骤');
}

function cookingAssistantPartScrollKey(part: RecipeCookAssistantMessagePart) {
  if (part.type === 'text') return `${part.id}:text:${part.text.length}`;
  return `${part.id}:tool:${part.label}:${part.detail.length}:${part.status}`;
}

function cookingAssistantAutoScrollKey(messages: RecipeCookAssistantMessage[], isSending: boolean) {
  return messages
    .map((message) => `${message.id}:${message.role}:${message.text.length}:${message.tone ?? ''}:${message.parts?.map(cookingAssistantPartScrollKey).join(',') ?? ''}`)
    .join('|')
    + `::sending:${isSending ? '1' : '0'}`;
}

function latestCookingUserMessageKey(messages: RecipeCookAssistantMessage[]) {
  return [...messages].reverse().find((message) => message.role === 'user')?.id ?? null;
}

export function CookingAssistantPanel({
  activeCookCard,
  cookSession,
  cookSteps,
  currentCookStep,
  cookPreview,
  timers,
  activeTimerId,
  activeMobileTab,
  actions,
  onMessagesChange,
  dockMode = 'floating',
  openSignal = 0,
  hideTrigger = false,
  ttsAvailable = true,
  sharedPlayback,
  voiceControl,
  wakeLockDisabledHint = false,
  assistantBridgeRef,
  onSendingChange,
  onOpenChange,
}: CookingAssistantPanelProps) {
  const assistantState = useCookingAssistantState();
  const [clearConfirmOpen, setClearConfirmOpen] = useState(false);
  const localPlayback = useVoicePlayback({ available: sharedPlayback ? false : ttsAvailable });
  const playback = sharedPlayback ?? localPlayback;
  const isVoiceAvailable = ttsAvailable && (playback.available ?? true);
  const isVoiceEnabled = isVoiceAvailable && playback.isEnabled;
  const avatarSrc = resolveAssetUrl('/assets/ai-tab-chef-bot-active.webp') ?? '/assets/ai-tab-chef-bot-active.webp';

  const [voiceInputStatus, setVoiceInputStatus] = useState<'idle' | 'recording' | 'recognizing'>('idle');
  const prevVoiceInputStatusRef = useRef<'idle' | 'recording' | 'recognizing'>('idle');
  const manualMicFallbackTimerRef = useRef<number | null>(null);
  const shouldSendImmediatelyRef = useRef(false);
  const voiceButtonRef = useRef<HTMLButtonElement>(null);
  const voiceControlRef = useRef(voiceControl);
  voiceControlRef.current = voiceControl;
  const isVoiceRecording = voiceInputStatus === 'recording';
  const isVoiceRecognizing = voiceInputStatus === 'recognizing';

  const subjectArgs = useMemo(() => ({
    activeCookCard,
    cookSession,
    cookSteps,
    currentCookStep,
    cookPreview,
    timers,
    activeTimerId,
    activeMobileTab,
  }), [activeCookCard, activeMobileTab, activeTimerId, cookPreview, cookSession, cookSteps, currentCookStep, timers]);
  const runtimeState = useMemo(() => buildCookingAssistantRuntimeState(subjectArgs), [subjectArgs]);
  const runtimeStateRef = useRef(runtimeState);
  runtimeStateRef.current = runtimeState;

  const { stop: stopPlayback } = playback;
  useEffect(() => {
    stopPlayback();
  }, [runtimeState.cookSessionId, stopPlayback]);

  const handleActionCard = useCallback((card: AiResultCard) => {
    const data = parseCookingUiActionsCard(card);
    if (!data) return null;
    const result = executeCookingUiActions(data, runtimeStateRef.current, actions);
    if (result.status === 'needs_confirmation') {
      assistantState.setPendingActionCard(data);
    }
    return result;
  }, [actions, assistantState]);

  const assistant = useCookingAssistantStream({
    buildSubject: () => buildCookingAssistantSubject(subjectArgs),
    onActionCard: handleActionCard,
    initialMessagesKey: runtimeState.cookSessionId,
    initialMessages: cookSession.aiAssistantMessages,
    onMessagesChange,
    onReplyComplete: (text) => {
      if (!isVoiceAvailable) return;
      void playback.speak(text);
    },
    onCancellationAccepted: () => {
      if (voiceControlRef.current) {
        voiceControlRef.current.stopSpeaking();
      } else {
        playback.stop();
      }
    },
  });
  const isCancellationInFlight = assistant.cancellationPhase === 'requesting' || assistant.cancellationPhase === 'cancelling';
  const hasTtsDegradationNotice = hasOnsiteModelUsageOption(playback.errorCode, 'tts');

  function mergeVoiceTranscript(current: string, text: string) {
    const transcript = text.trim();
    if (!transcript) return current;
    return current.trim() ? `${current.trimEnd()} ${transcript}` : transcript;
  }

  function handleVoiceTranscript(text: string, context?: { interaction: 'tap' | 'hold' }) {
    const nextDraft = mergeVoiceTranscript(assistantState.draftMessage, text);
    if (!nextDraft.trim()) return;
    const shouldSubmit = context?.interaction === 'hold' || shouldSendImmediatelyRef.current;
    shouldSendImmediatelyRef.current = false;
    if (shouldSubmit) {
      handleUserMessage(nextDraft);
    } else {
      assistantState.setDraftMessage(nextDraft);
    }
  }

  function submitMessage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (isVoiceRecording) {
      shouldSendImmediatelyRef.current = true;
      voiceButtonRef.current?.click();
      return;
    }
    if (isVoiceRecognizing) {
      shouldSendImmediatelyRef.current = true;
      return;
    }
    const message = assistantState.draftMessage.trim();
    if (!message) return;
    assistantState.setDraftMessage('');
    handleUserMessage(message);
  }

  function handleUserMessage(message: string) {
    assistantState.clearTransientNotice();
    assistantState.openPanel();
    if (voiceControlRef.current) {
      voiceControlRef.current.stopSpeaking();
    } else {
      playback.stop();
    }
    void assistant.sendMessage(message);
  }

  const sendMessageFromVoiceRef = useRef(assistant.sendMessage);
  sendMessageFromVoiceRef.current = assistant.sendMessage;
  const openPanelFromVoiceRef = useRef(assistantState.openPanel);
  openPanelFromVoiceRef.current = assistantState.openPanel;
  const clearNoticeFromVoiceRef = useRef(assistantState.clearTransientNotice);
  clearNoticeFromVoiceRef.current = assistantState.clearTransientNotice;
  const stopPlaybackFromVoiceRef = useRef(playback.stop);
  stopPlaybackFromVoiceRef.current = playback.stop;

  useEffect(() => {
    if (!assistantBridgeRef) return;
    const bridge: CookingVoiceAssistantBridge = {
      sendMessage: (text, opts) => {
        clearNoticeFromVoiceRef.current();
        if (opts?.openPanel) {
          openPanelFromVoiceRef.current();
        }
        stopPlaybackFromVoiceRef.current();
        return sendMessageFromVoiceRef.current(text);
      },
      openPanel: () => {
        openPanelFromVoiceRef.current();
      },
    };
    assistantBridgeRef.current = bridge;
    return () => {
      if (assistantBridgeRef.current === bridge) {
        assistantBridgeRef.current = null;
      }
    };
  }, [assistantBridgeRef]);

  const clearManualMicFallbackTimer = useCallback(() => {
    if (manualMicFallbackTimerRef.current !== null) {
      window.clearTimeout(manualMicFallbackTimerRef.current);
      manualMicFallbackTimerRef.current = null;
    }
  }, []);

  useEffect(() => () => {
    const hadPendingManualMic = prevVoiceInputStatusRef.current !== 'idle' || manualMicFallbackTimerRef.current !== null;
    clearManualMicFallbackTimer();
    if (hadPendingManualMic) {
      voiceControlRef.current?.resumeFromManualMic();
    }
  }, [clearManualMicFallbackTimer]);

  // Keep manual voice callbacks referentially stable so AiVoiceInputButton's
  // inputStatus effect never fires mid-preparation when voiceControl state changes.
  const handleManualVoiceStart = useCallback(() => {
    stopPlaybackFromVoiceRef.current();
    const control = voiceControlRef.current;
    if (!control) return;
    control.pauseForManualMic();
    clearManualMicFallbackTimer();
    manualMicFallbackTimerRef.current = window.setTimeout(() => {
      manualMicFallbackTimerRef.current = null;
      if (prevVoiceInputStatusRef.current === 'idle') {
        voiceControlRef.current?.resumeFromManualMic();
      }
    }, 2500);
  }, [clearManualMicFallbackTimer]);

  const handleManualVoiceStateChange = useCallback((nextState: { status: 'idle' | 'recording' | 'recognizing' }) => {
    const prev = prevVoiceInputStatusRef.current;
    prevVoiceInputStatusRef.current = nextState.status;
    setVoiceInputStatus(nextState.status);
    if (nextState.status !== 'idle') {
      clearManualMicFallbackTimer();
      voiceControlRef.current?.pauseForManualMic();
    } else if (prev !== 'idle') {
      clearManualMicFallbackTimer();
      voiceControlRef.current?.resumeFromManualMic();
    }
  }, [clearManualMicFallbackTimer]);

  function confirmPendingAction() {
    if (!assistantState.pendingActionCard) return;
    const result = executeCookingUiActions(assistantState.pendingActionCard, runtimeStateRef.current, actions, { confirmed: true });
    assistantState.setPendingActionCard(null);
    assistantState.setConfirmationNotice(result.message);
  }

  const pendingActionCard = assistantState.pendingActionCard;
  const hasClearableMessages = assistant.messages.some((message) => message.id !== 'assistant-welcome');

  function requestClearConversation() {
    if (!hasClearableMessages || assistant.isSending) return;
    setClearConfirmOpen(true);
  }

  function confirmClearConversation() {
    if (assistant.isSending) return;
    assistant.clearMessages();
    assistantState.setPendingActionCard(null);
    assistantState.clearTransientNotice();
    setClearConfirmOpen(false);
  }

  const lastAssistantMessageId = [...assistant.messages].reverse().find((message) => message.role === 'assistant')?.id ?? '';
  const messagesAutoScroll = useAiThreadAutoScroll({
    contentKey: cookingAssistantAutoScrollKey(assistant.messages, assistant.isSending),
    resetKey: runtimeState.cookSessionId,
    activeOutputKey: assistant.isSending ? lastAssistantMessageId : null,
    forceScrollKey: latestCookingUserMessageKey(assistant.messages),
  });
  const lastOpenSignalRef = useRef(openSignal);
  useEffect(() => {
    if (openSignal !== lastOpenSignalRef.current) {
      lastOpenSignalRef.current = openSignal;
      if (openSignal > 0) {
        assistantState.togglePanel();
      }
    }
  }, [assistantState, openSignal]);

  useEffect(() => {
    onSendingChange?.(assistant.isSending);
  }, [assistant.isSending, onSendingChange]);

  useEffect(() => {
    onOpenChange?.(assistantState.isOpen && !assistantState.isClosing);
  }, [assistantState.isClosing, assistantState.isOpen, onOpenChange]);

  const quickPrompts = useMemo(() => {
    const prompts: string[] = ['这一步火候怎么判断？'];
    const firstShortage = cookPreview?.shortages?.[0];
    if (firstShortage) {
      prompts.push(`缺${firstShortage.ingredient_name}能用什么替代？`);
    } else {
      prompts.push('这一步容易翻车的点是什么？');
    }
    if (currentCookStep?.estimated_minutes && currentCookStep.estimated_minutes > 0) {
      prompts.push(`帮我倒计时 ${currentCookStep.estimated_minutes} 分钟`);
    }
    return prompts;
  }, [cookPreview?.shortages, currentCookStep?.estimated_minutes]);

  const assistantClassName = [
    'recipe-cook-ai-assistant',
    dockMode === 'docked' ? 'is-docked' : '',
    hideTrigger ? 'hide-trigger' : '',
    assistantState.isOpen ? 'open' : 'collapsed',
    assistantState.isClosing ? 'closing' : '',
    assistantState.isFloatingPositioned && dockMode === 'floating' ? 'floating-positioned' : '',
    assistantState.isFloatingDragging && dockMode === 'floating' ? 'dragging' : '',
  ].filter(Boolean).join(' ');

  const isPanelHidden = !assistantState.isOpen || assistantState.isClosing;

  const clearConfirmDialog = (
    <ConfirmDialog
      open={clearConfirmOpen}
      portal
      title="清除小灶对话？"
      description="只会清空这次做菜里的聊天记录，不影响步骤、计时器和做菜进度。"
      confirmLabel="清除"
      cancelLabel="先留着"
      tone="danger"
      onCancel={() => setClearConfirmOpen(false)}
      onClose={() => setClearConfirmOpen(false)}
      onConfirm={confirmClearConversation}
    />
  );

  return (
    <>
      <section ref={assistantState.floatingRef} className={assistantClassName} aria-label="小灶">
      {hideTrigger ? null : dockMode === 'docked' ? (
        <div className="recipe-cook-ai-dock-bar">
          <div className="recipe-cook-ai-dock-lead">
            <span className="recipe-cook-ai-avatar-ring">
              <span className="recipe-cook-ai-avatar-clip">
                <img src={avatarSrc} alt="小灶头像" draggable={false} />
              </span>
              <span className={`recipe-cook-ai-avatar-dot${assistant.isSending ? ' is-busy' : ''}`} aria-hidden="true" />
            </span>
            <div className="recipe-cook-ai-dock-copy">
              <span>小灶实时陪做</span>
              <small>{assistant.isSending ? '正在思考回复…' : '支持语音问答、火候判断与控制计时'}</small>
            </div>
          </div>
          <button
            className="recipe-cook-ai-toggle is-docked-trigger"
            type="button"
            onClick={assistantState.togglePanel}
            aria-expanded={!isPanelHidden}
          >
            <strong>问小灶</strong>
            {assistant.isSending ? <small className="busy">回复中</small> : null}
          </button>
        </div>
      ) : (
        <button
          className="recipe-cook-ai-toggle"
          type="button"
          onPointerDown={assistantState.startFloatingDrag}
          onPointerMove={assistantState.moveFloatingDrag}
          onPointerUp={assistantState.endFloatingDrag}
          onPointerCancel={assistantState.endFloatingDrag}
          onClick={(event) => {
            if (assistantState.consumeFloatingDragClick()) {
              event.preventDefault();
              return;
            }
            assistantState.togglePanel();
          }}
          aria-expanded={!isPanelHidden}
        >
          <span><img src={avatarSrc} alt="小灶头像" draggable={false} /></span>
          <strong>问小灶</strong>
          {assistant.isSending ? <small className="busy">回复中</small> : null}
        </button>
      )}

      <div
        className="recipe-cook-ai-panel"
        aria-hidden={isPanelHidden}
        {...(isPanelHidden ? { inert: '' } as Record<string, string> : {})}
      >
        <div
          className="recipe-cook-ai-drag-bar"
          onPointerDown={(event) => {
            assistantState.startMobileSheetDrag(event);
            assistantState.startFloatingDrag(event);
          }}
          onPointerMove={assistantState.moveFloatingDrag}
          onPointerUp={assistantState.endFloatingDrag}
          onPointerCancel={assistantState.endFloatingDrag}
          aria-label="拖动小灶窗口，向下拖动可收起"
        />
        <div className="recipe-cook-ai-head">
          <div className="recipe-cook-ai-head-logo recipe-cook-ai-avatar-ring is-head">
            <span className="recipe-cook-ai-avatar-clip">
              <img src={avatarSrc} alt="小灶头像" draggable={false} />
            </span>
            <span className={`recipe-cook-ai-avatar-dot${assistant.isSending ? ' is-busy' : ''}`} aria-hidden="true" />
          </div>
          <div className="recipe-cook-ai-head-copy">
            <span>小灶 · 烹饪助手</span>
            <strong role="status" aria-live="polite">{assistant.progressText || `步骤 ${cookSession.currentStepIndex + 1}/${cookSteps.length} · 可以问火候、食材和计时`}</strong>
          </div>
          <div className="recipe-cook-ai-head-actions">
            <button
              className={`recipe-cook-ai-icon-btn voice ${isVoiceEnabled ? 'active' : ''}`}
              type="button"
              disabled={!isVoiceAvailable}
              onClick={() => {
                if (!isVoiceAvailable) return;
                if (isVoiceEnabled) {
                  if (voiceControl) {
                    voiceControl.stopSpeaking();
                  } else {
                    playback.stop();
                  }
                }
                playback.setIsEnabled(!isVoiceEnabled);
              }}
              aria-label={!isVoiceAvailable ? '语音播报暂未配置' : isVoiceEnabled ? '关闭小灶播报' : '打开小灶播报'}
              title={!isVoiceAvailable ? '语音播报暂未配置' : isVoiceEnabled ? '关闭播报' : '打开播报'}
            >
              <DashboardIcon name={isVoiceEnabled ? 'speaker' : 'speaker-off'} />
            </button>
            <button
              className="recipe-cook-ai-icon-btn clear"
              type="button"
              onClick={requestClearConversation}
              disabled={!hasClearableMessages || assistant.isSending}
              aria-label="清除小灶对话记录"
              title="清除对话"
            >
              <DashboardIcon name="trash" />
            </button>
            <button className="recipe-cook-ai-icon-btn close" type="button" onClick={assistantState.closePanel} aria-label="收起小灶" title="收起">
              <DashboardIcon name="x" />
            </button>
          </div>
        </div>

        {voiceControl ? (
          <div className={`recipe-cook-voice-panel-guide${voiceControl.isActive ? ' is-active' : ''}`}>
            <div className="recipe-cook-voice-panel-top">
              <span className={`recipe-cook-voice-panel-dot is-${voiceControl.state}`} aria-hidden="true" />
              <span className="recipe-cook-voice-panel-text">
                {!voiceControl.sttAvailable && voiceControl.state === 'off'
                  ? '尚未配置语音识别模型，暂不可开启免提唤醒'
                  : voiceControl.state === 'off'
                    ? '免提唤醒 · 开启后喊「小灶小灶」免手触操控'
                    : voiceControl.state === 'error'
                      ? voiceControl.errorMessage || '免提语音唤醒不可用'
                      : voiceControl.state === 'loading_models'
                        ? `正在准备本地唤醒模型（${voiceControl.loadProgress?.percent ?? 0}%）`
                        : voiceControl.state === 'paused'
                          ? (voiceControl.pauseReason === 'manual_mic'
                            ? '手动录音中，结束后自动恢复免提监听'
                            : voiceControl.pauseReason === 'background'
                              ? '已从后台返回，点恢复继续免提监听'
                              : '免提唤醒已暂停，点击恢复后继续监听')
                          : voiceControl.state === 'followup'
                            ? '追问窗口已开启，可直接继续说话'
                            : '喊「小灶小灶」即可唤醒，收起面板也能继续用'}
              </span>
              <div className="recipe-cook-voice-panel-actions">
                {voiceControl.state === 'paused' && voiceControl.pauseReason !== 'manual_mic' ? (
                  <button
                    type="button"
                    className="recipe-cook-voice-panel-btn is-primary"
                    onClick={() => void voiceControl.resume()}
                  >
                    恢复
                  </button>
                ) : null}
                <button
                  type="button"
                  className={`recipe-cook-voice-panel-btn${voiceControl.isActive ? '' : ' is-primary'}`}
                  disabled={!voiceControl.sttAvailable && voiceControl.state === 'off'}
                  aria-pressed={voiceControl.isActive}
                  onClick={() => {
                    if (voiceControl.isActive) {
                      voiceControl.disable();
                    } else {
                      void voiceControl.enable();
                    }
                  }}
                >
                  <CookingVoiceMicIcon active={voiceControl.isActive} />
                  <span>{voiceControl.isActive ? '关闭' : voiceControl.state === 'error' ? '重试' : '开启'}</span>
                </button>
              </div>
            </div>
            {voiceControl.isActive ? (
              <div className="recipe-cook-voice-panel-subrow">
                <div className="recipe-cook-voice-sensitivity-group" role="radiogroup" aria-label="厨房抗噪档位">
                  <button
                    type="button"
                    role="radio"
                    aria-checked={voiceControl.sensitivity === 'standard'}
                    className={`recipe-cook-voice-sensitivity-btn${voiceControl.sensitivity === 'standard' ? ' is-selected' : ''}`}
                    onClick={() => voiceControl.setSensitivity('standard')}
                  >
                    常规
                  </button>
                  <button
                    type="button"
                    role="radio"
                    aria-checked={voiceControl.sensitivity === 'noisy_kitchen'}
                    className={`recipe-cook-voice-sensitivity-btn${voiceControl.sensitivity === 'noisy_kitchen' ? ' is-selected' : ''}`}
                    onClick={() => voiceControl.setSensitivity('noisy_kitchen')}
                  >
                    油烟抗噪
                  </button>
                </div>
                {wakeLockDisabledHint ? (
                  <span className="recipe-cook-voice-wakelock-hint">建议保持屏幕常亮，锁屏会暂停监听</span>
                ) : null}
              </div>
            ) : null}
          </div>
        ) : null}

        <div className="recipe-cook-ai-messages-wrap">
          <div className="recipe-cook-ai-messages" ref={messagesAutoScroll.threadScrollRef}>
            {assistant.messages.map((message) => {
              if (message.role === 'system') {
                const lines = message.text.split('\n');
                const hasLegacyLabel = lines.length >= 3;
                const label = hasLegacyLabel ? lines[0] : '';
                const detail = hasLegacyLabel ? lines[1] : lines[0] || message.text;
                const status = hasLegacyLabel ? lines[2] : lines[1] || '已完成';
                return (
                  <div key={message.id} className={`recipe-cook-ai-tool-card ${message.tone ?? 'normal'}`} role="status">
                    {label ? <span>{label}</span> : null}
                    <strong>{detail}</strong>
                    <small>{status}</small>
                  </div>
                );
              }
              const visibleParts = message.parts?.filter((part) => !isFixedCookingSkillToolCard(part)) ?? [];
              if (message.parts?.length && visibleParts.length === 0) return null;
              const parts = visibleParts.length ? visibleParts : null;
              return (
                <div key={message.id} className={`recipe-cook-ai-message ${message.role} ${message.tone ?? 'normal'} ${parts ? 'has-parts' : ''}`}>
                  {parts ? (
                    <>
                      {parts.map((part) => {
                        if (part.type === 'tool_card') {
                          return (
                            <div key={part.id} className={`recipe-cook-ai-tool-card ${part.tone ?? message.tone ?? 'normal'}`} role="status">
                              {part.label ? <span>{part.label}</span> : null}
                              <strong>{part.detail}</strong>
                              <small>{part.status}</small>
                            </div>
                          );
                        }
                        return <span key={part.id} className="recipe-cook-ai-message-text">{part.text}</span>;
                      })}
                      {assistant.isSending && message.id === lastAssistantMessageId ? <CookingAssistantTypingCue /> : null}
                    </>
                  ) : message.text ? (
                    <>
                      {message.text}
                      {assistant.isSending && message.id === lastAssistantMessageId ? (
                        <span className="recipe-cook-ai-stream-cursor" aria-hidden="true" />
                      ) : null}
                    </>
                  ) : message.role === 'assistant' ? (
                    <CookingAssistantTypingCue />
                  ) : null}
                </div>
              );
            })}
          </div>
          {messagesAutoScroll.isAutoScrollPaused ? (
            <button className="recipe-cook-ai-follow-button" type="button" onClick={messagesAutoScroll.resumeAutoScroll}>
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M12 5v14" />
                <path d="m6 13 6 6 6-6" />
              </svg>
              <span>最新回复</span>
            </button>
          ) : null}
        </div>

        <div className="recipe-cook-ai-footer">
          {pendingActionCard ? (
            <div className="recipe-cook-ai-confirm">
              <span>需要确认</span>
              <strong>{pendingActionCard.actions.map(describeCookingAction).join('、')}</strong>
              <div>
                <ActionButton tone="secondary" type="button" onClick={() => assistantState.setPendingActionCard(null)}>
                  先不做
                </ActionButton>
                <ActionButton tone="primary" type="button" onClick={confirmPendingAction}>
                  确认
                </ActionButton>
              </div>
            </div>
          ) : null}

          {assistantState.confirmationNotice ? (
            <div className="recipe-cook-ai-confirm-note" role="status" aria-live="polite">{assistantState.confirmationNotice}</div>
          ) : null}

          {hasTtsDegradationNotice ? (
            <ModelUsageDegradationNotice capability="tts" code={playback.errorCode} />
          ) : playback.error ? (
            <div className="recipe-cook-ai-confirm-note" role="status" aria-live="polite">{playback.error}</div>
          ) : null}

          {assistant.cancellationError ? (
            <div className="recipe-cook-ai-confirm-note" role="alert" aria-live="assertive">
              {assistant.cancellationError}
            </div>
          ) : null}

          <div className="recipe-cook-ai-quick-row" aria-label="快捷提问">
            {quickPrompts.map((prompt) => (
              <button
                key={prompt}
                type="button"
                className="recipe-cook-ai-quick-chip"
                disabled={assistant.isSending || isCancellationInFlight}
                onClick={() => {
                  if (voiceControl) {
                    voiceControl.stopSpeaking();
                  } else {
                    playback.stop();
                  }
                  void assistant.sendMessage(prompt);
                }}
              >
                {prompt}
              </button>
            ))}
          </div>

          <form className="recipe-cook-ai-composer" onSubmit={submitMessage}>
            <input
              value={assistantState.draftMessage}
              onChange={(event) => assistantState.setDraftMessage(event.target.value)}
              placeholder="问这一步、食材或计时…"
              aria-label="向小灶提问"
              disabled={assistant.isSending || isCancellationInFlight}
            />
            <AiVoiceInputButton
              surface="recipe_cook_page"
              className="recipe-cook-ai-voice-btn"
              disabled={assistant.isSending || isCancellationInFlight}
              buttonRef={voiceButtonRef}
              enableHoldToSend
              onStateChange={handleManualVoiceStateChange}
              onStartRecording={handleManualVoiceStart}
              onTranscript={handleVoiceTranscript}
            />
            {assistant.isSending || isCancellationInFlight ? (
              <button
                className="recipe-cook-ai-send-btn stop-mode"
                type="button"
                onClick={() => void assistant.stop()}
                title={isCancellationInFlight ? '正在停止' : '停止'}
                aria-label={isCancellationInFlight ? '正在停止小灶回复' : '停止小灶回复'}
                aria-busy={isCancellationInFlight}
                disabled={isCancellationInFlight}
              >
                <DashboardIcon name="x" />
              </button>
            ) : (
              <button
                className="recipe-cook-ai-send-btn"
                type="submit"
                disabled={!isVoiceRecording && !isVoiceRecognizing && !assistantState.draftMessage.trim()}
                aria-label="发送给小灶"
                title="发送"
              >
                <DashboardIcon name="chevron" />
              </button>
            )}
          </form>
        </div>
      </div>
      </section>
      {clearConfirmDialog}
    </>
  );
}
