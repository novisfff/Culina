import { useRef, useEffect, useLayoutEffect, type ClipboardEventHandler, type DragEventHandler, type FormEventHandler, type ReactNode, type RefObject } from 'react';
import type {
  AiConversation,
  AiConversationVisibility,
  AiInventoryCardAction,
  AiInventoryResultItem,
  AiMessage,
  AiProductLoopPrompt,
  AiResultCard,
  AiThinkingTier,
  AiTodayRecommendationItem,
  UserSummary,
} from '../../api/types';
import type { AppNavigationTarget } from '../../app/appNavigationModel';
import { MessageBubble, type AiApprovalDecisionSubmit, type AiHumanInputResponseSubmit, type AiResourceOptionLoader } from './AiConversationThread';
import { AiComposerAttachments } from './AiComposerAttachments';
import { AiComposerQueueTray, type AiQueueUndoNotice } from './AiComposerQueueTray';
import { AiMobileChrome } from './AiMobileChrome';
import { AiThinkingTierSelector } from './AiThinkingTierSelector';
import { AiVoiceInputButton } from './AiVoiceInputButton';
import { AiWelcomePrompt } from './AiWelcomePrompt';
import type { AiWelcomeSuggestionAction } from './AiWorkspaceOptions';
import { resolveMessageBubbleState } from './aiWorkspaceHelpers';
import type { AiComposerAttachment } from './useAiAttachmentState';
import type { AiQueuedMessage } from './useAiQueuedMessages';
import { aiThreadAutoScrollKey, latestUserMessageScrollKey, useAiThreadAutoScroll } from './useAiThreadAutoScroll';

type Props = {
  conversations: AiConversation[];
  isLoading: boolean;
  activeConversationKey: string | null;
  runningConversationKeys: Set<string>;
  waitingConversationKeys: Set<string>;
  updatingConversationId: string | null;
  isMobileHistoryOpen: boolean;
  aiStatusLabel?: string;
  isAiUnavailable?: boolean;
  isVisionUnavailableForAttachments?: boolean;
  onOpenQualityDiagnostics?: () => void;
  currentUser: UserSummary | null;
  resourceOptionLoader: AiResourceOptionLoader;
  messages: AiMessage[];
  thinkingRunIds: Set<string>;
  thinkingMessageIds: Set<string>;
  activeAssistantRunId: string | null;
  activeStreamRunId: string | null;
  submittingApprovalId: string | null;
  draft: string;
  attachments: AiComposerAttachment[];
  canAddAttachment: boolean;
  hasUploadingAttachment: boolean;
  hasFailedAttachment: boolean;
  isSending: boolean;
  isPromptActionPending?: boolean;
  canSteerActiveRun?: boolean;
  isSteering?: boolean;
  steerFeedback?: string;
  steerError?: string;
  queuedMessages?: readonly AiQueuedMessage[];
  steeringQueueItemId?: string | null;
  queueUndoNotice?: AiQueueUndoNotice | null;
  isQueuePausedWaiting?: boolean;
  queuePauseHint?: string;
  onSteerQueuedMessage?: (item: AiQueuedMessage) => void;
  onDispatchQueuedMessage?: (item: AiQueuedMessage) => void;
  onEditQueuedMessage?: (id: string, nextContent: string) => void;
  onDeleteQueuedMessage?: (id: string) => void;
  onQueueEditingChange?: (isEditing: boolean) => void;
  liveSyncNotice?: string;
  onRetryLiveSync?: () => void;
  isCancellationInFlight: boolean;
  cancellationError?: string;
  voiceInputStatus: 'idle' | 'recording' | 'recognizing';
  availableThinkingTiers?: readonly AiThinkingTier[];
  thinkingTier?: AiThinkingTier;
  thinkingTierDisabled?: boolean;
  onThinkingTierChange?: (tier: AiThinkingTier) => void;
  isComposerPaused: boolean;
  composerPauseMessage?: string;
  messagesLoading: boolean;
  messagesError?: string;
  onRetryMessages: () => void;
  onBackHome?: () => void;
  onOpenMobileHistory: () => void;
  onCloseMobileHistory: () => void;
  onOpenMemories?: () => void;
  onStartNewConversation: () => void;
  onSelectConversation: (conversationId: string) => void;
  onChangeVisibility: (conversation: AiConversation, visibility: AiConversationVisibility) => void;
  onDeleteConversation: (conversation: AiConversation) => void;
  onDraftChange: (value: string) => void;
  onAttachmentFiles: (files: File[]) => void;
  onRemoveAttachment: (clientAttachmentId: string) => void;
  onRetryAttachment?: (clientAttachmentId: string) => void;
  voiceButtonRef?: RefObject<HTMLButtonElement>;
  onVoiceTranscript?: (text: string, context?: { interaction: 'tap' | 'hold' }) => void;
  onVoiceStateChange?: (state: { status: 'idle' | 'recording' | 'recognizing'; interaction: 'tap' | 'hold' | null }) => void;
  onPasteFiles: ClipboardEventHandler<HTMLTextAreaElement>;
  onDropFiles: DragEventHandler<HTMLFormElement>;
  onPickSuggestion: (value: string, mode?: AiWelcomeSuggestionAction) => void;
  onSubmit: FormEventHandler<HTMLFormElement>;
  onApprovalDecision: AiApprovalDecisionSubmit;
  onHumanInputResponse?: AiHumanInputResponseSubmit;
  onAddRecommendationToPlan: (item: AiTodayRecommendationItem, card: AiResultCard, messageId: string, partId: string) => void;
  onInventoryAction: (
    item: AiInventoryResultItem,
    action: AiInventoryCardAction,
    card: AiResultCard,
    messageId: string,
    partId: string,
  ) => void;
  isInventoryActionPending: boolean;
  onPromptAction: (prompt: string) => void;
  onProductLoopPrompt?: (prompt: AiProductLoopPrompt) => void;
  onCancelSending: () => void;
  onRetryRun?: (runId: string) => void;
  retryingRunIds?: Set<string>;
  isRetryDisabled?: boolean;
  onOpenRunDebug?: (runId: string) => void;
  onNavigate?: (target: AppNavigationTarget) => void;
  recentRevertibleBar?: ReactNode;
};

function setPixelVariable(element: HTMLElement, name: string, value: number) {
  element.style.setProperty(name, `${Math.max(0, Math.round(value))}px`);
}

function isTextEntryElement(element: Element | null) {
  if (!(element instanceof HTMLElement)) return false;
  if (element.isContentEditable) return true;
  return element.matches('input, textarea, select');
}

function useAiMobileViewport(
  composerDockRef: RefObject<HTMLDivElement>,
  onKeyboardOpen?: () => void,
) {
  const pageRef = useRef<HTMLElement | null>(null);
  const onKeyboardOpenRef = useRef(onKeyboardOpen);
  onKeyboardOpenRef.current = onKeyboardOpen;

  useLayoutEffect(() => {
    const page = pageRef.current;
    if (!page) return undefined;

    const viewport = window.visualViewport;
    const raf = window.requestAnimationFrame ?? ((callback: FrameRequestCallback) => window.setTimeout(callback, 16));
    const cancelRaf = window.cancelAnimationFrame ?? window.clearTimeout;
    let frameId: number | undefined;
    let transitionTimers: number[] = [];
    let wasKeyboardOpen = false;

    const clearTransitionTimers = () => {
      for (const timerId of transitionTimers) {
        window.clearTimeout(timerId);
      }
      transitionTimers = [];
    };

    const updateViewportVars = () => {
      if (frameId !== undefined) {
        cancelRaf(frameId);
      }
      frameId = raf(() => {
        frameId = undefined;
        const currentViewport = window.visualViewport;
        const layoutHeight = window.innerHeight || document.documentElement.clientHeight || 0;
        const viewportHeight = currentViewport?.height ?? layoutHeight;
        const rawKeyboardInset = currentViewport
          ? Math.max(0, layoutHeight - currentViewport.height - currentViewport.offsetTop)
          : 0;
        const isKeyboardOpen = rawKeyboardInset > 80 && page.contains(document.activeElement) && isTextEntryElement(document.activeElement);
        const keyboardInset = isKeyboardOpen ? rawKeyboardInset : 0;
        const measuredComposerHeight = composerDockRef.current?.getBoundingClientRect().height ?? 0;
        const composerHeight = measuredComposerHeight > 0 ? measuredComposerHeight : 88;

        setPixelVariable(page, '--ai-mobile-viewport-height', viewportHeight || layoutHeight);
        setPixelVariable(page, '--ai-mobile-viewport-top', currentViewport?.offsetTop ?? 0);
        setPixelVariable(page, '--ai-mobile-keyboard-inset', keyboardInset);
        setPixelVariable(page, '--ai-mobile-page-height', (viewportHeight || layoutHeight) + keyboardInset);
        setPixelVariable(page, '--ai-mobile-composer-height', composerHeight);
        page.style.setProperty(
          '--ai-mobile-composer-safe-bottom',
          isKeyboardOpen ? '0px' : 'env(safe-area-inset-bottom, 0px)',
        );
        if (isKeyboardOpen && !wasKeyboardOpen) {
          onKeyboardOpenRef.current?.();
        }
        wasKeyboardOpen = isKeyboardOpen;
      });
    };

    const updateAfterKeyboardTransition = () => {
      clearTransitionTimers();
      updateViewportVars();
      transitionTimers = [
        window.setTimeout(updateViewportVars, 80),
        window.setTimeout(updateViewportVars, 260),
      ];
    };

    updateViewportVars();
    window.addEventListener('resize', updateViewportVars);
    window.addEventListener('orientationchange', updateAfterKeyboardTransition);
    viewport?.addEventListener('resize', updateViewportVars);
    viewport?.addEventListener('scroll', updateViewportVars);
    document.addEventListener('focusin', updateAfterKeyboardTransition, true);
    document.addEventListener('focusout', updateAfterKeyboardTransition, true);

    const resizeObserver = typeof ResizeObserver === 'undefined'
      ? null
      : new ResizeObserver(updateViewportVars);
    if (composerDockRef.current) {
      resizeObserver?.observe(composerDockRef.current);
    }

    return () => {
      clearTransitionTimers();
      if (frameId !== undefined) {
        cancelRaf(frameId);
      }
      resizeObserver?.disconnect();
      window.removeEventListener('resize', updateViewportVars);
      window.removeEventListener('orientationchange', updateAfterKeyboardTransition);
      viewport?.removeEventListener('resize', updateViewportVars);
      viewport?.removeEventListener('scroll', updateViewportVars);
      document.removeEventListener('focusin', updateAfterKeyboardTransition, true);
      document.removeEventListener('focusout', updateAfterKeyboardTransition, true);
      page.style.removeProperty('--ai-mobile-viewport-height');
      page.style.removeProperty('--ai-mobile-viewport-top');
      page.style.removeProperty('--ai-mobile-keyboard-inset');
      page.style.removeProperty('--ai-mobile-page-height');
      page.style.removeProperty('--ai-mobile-composer-height');
      page.style.removeProperty('--ai-mobile-composer-safe-bottom');
    };
  }, [composerDockRef]);

  return pageRef;
}

export function AiMobilePage(props: Props) {
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const composerDockRef = useRef<HTMLDivElement | null>(null);
  const threadAutoScroll = useAiThreadAutoScroll({
    contentKey: aiThreadAutoScrollKey(
      props.messages,
      new Set([...props.thinkingRunIds, ...props.thinkingMessageIds]),
    ),
    resetKey: props.activeConversationKey,
    activeOutputKey: props.activeStreamRunId ?? props.activeAssistantRunId,
    forceScrollKey: latestUserMessageScrollKey(props.messages),
    enabled: props.messages.length > 0,
  });
  const pageRef = useAiMobileViewport(composerDockRef, threadAutoScroll.scrollToBottomIfPinned);
  const latestAssistantMessageId = [...props.messages].reverse().find((message) => message.role === 'assistant')?.id ?? null;
  const queuedMessages = props.queuedMessages ?? [];
  const hasQueueTrayContent = queuedMessages.length > 0 || Boolean(props.queueUndoNotice);
  const hasAttachments = props.attachments.length > 0;
  const hasComposerShelf = hasAttachments || hasQueueTrayContent;
  const hasDraftText = Boolean(props.draft.trim());
  const isEnqueueSubmitMode = props.isSending && !props.isComposerPaused && hasDraftText;
  const isStopButtonMode = props.isSending && !isEnqueueSubmitMode;

  const handlePickSuggestion = (value: string, mode?: AiWelcomeSuggestionAction) => {
    props.onPickSuggestion(value, mode);
    if (mode !== 'send') {
      window.requestAnimationFrame(() => {
        const el = textareaRef.current;
        if (!el || el.disabled) return;
        el.focus();
        const len = el.value.length;
        el.setSelectionRange(len, len);
      });
    }
  };

  useEffect(() => {
    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto';
      textareaRef.current.style.height = `${Math.min(textareaRef.current.scrollHeight, 120)}px`;
    }
  }, [props.draft]);

  return (
    <section className="ai-mobile-page" ref={pageRef}>
      <AiMobileChrome
        conversations={props.conversations}
        isLoading={props.isLoading}
        activeConversationKey={props.activeConversationKey}
        runningConversationKeys={props.runningConversationKeys}
        waitingConversationKeys={props.waitingConversationKeys}
        updatingConversationId={props.updatingConversationId}
        isMobileHistoryOpen={props.isMobileHistoryOpen}
        aiStatusLabel={props.aiStatusLabel}
        isAiUnavailable={props.isAiUnavailable}
        onOpenQualityDiagnostics={props.onOpenQualityDiagnostics}
        onBackHome={props.onBackHome}
        onOpenMobileHistory={props.onOpenMobileHistory}
        onCloseMobileHistory={props.onCloseMobileHistory}
        onOpenMemories={props.onOpenMemories}
        onStartNewConversation={props.onStartNewConversation}
        onSelectConversation={props.onSelectConversation}
        onChangeVisibility={props.onChangeVisibility}
        onDeleteConversation={props.onDeleteConversation}
      />

      {props.recentRevertibleBar}

      <div className="ai-thread-scroll" ref={threadAutoScroll.threadScrollRef}>
        {props.messagesLoading ? (
          <p className="subtle">正在加载消息…</p>
        ) : props.messages.length > 0 ? (
          <>
            {props.messagesError ? (
              <p className="ai-composer-pause-note ai-message-refresh-error" role="alert">
                <span>历史消息刷新失败：{props.messagesError}</span>
                {' '}
                <button className="ghost-button" type="button" onClick={props.onRetryMessages}>重新加载</button>
              </p>
            ) : null}
            {props.messages.map((message) => {
              const bubbleState = resolveMessageBubbleState({
                message,
                latestAssistantMessageId,
                activeVisibleRunId: props.activeAssistantRunId,
                thinkingRunIds: props.thinkingRunIds,
                thinkingMessageIds: props.thinkingMessageIds,
              });
              return (
                <MessageBubble
                  key={message.id}
                  message={message}
                  user={props.currentUser}
                  resourceOptionLoader={props.resourceOptionLoader}
                  isThinking={bubbleState.isThinking}
                  isLatestAssistant={bubbleState.isLatestAssistant}
                  activeStreamRunId={props.activeStreamRunId}
                  submittingApprovalId={props.submittingApprovalId}
                  isAssistantResponseActive={bubbleState.isAssistantResponseActive}
                  onApprovalDecision={props.onApprovalDecision}
                  onHumanInputResponse={props.onHumanInputResponse}
                  onAddRecommendationToPlan={props.onAddRecommendationToPlan}
                  onInventoryAction={props.onInventoryAction}
                  isInventoryActionPending={props.isInventoryActionPending}
                  onPromptAction={props.onPromptAction}
                  onProductLoopPrompt={props.onProductLoopPrompt}
                  isPromptActionPending={props.isPromptActionPending ?? props.isSending}
                  onRetryRun={props.onRetryRun}
                  isRetryingRun={Boolean(message.run_id && props.retryingRunIds?.has(message.run_id))}
                  isRetryDisabled={props.isRetryDisabled}
                  onOpenRunDebug={props.onOpenRunDebug}
                  onNavigate={props.onNavigate}
                />
              );
            })}
          </>
        ) : props.messagesError ? (
          <div className="ai-query-empty ai-message-load-error">
            <strong>历史消息加载失败</strong>
            <span>{props.messagesError}</span>
            <button className="ghost-button" type="button" onClick={props.onRetryMessages}>重新加载</button>
          </div>
        ) : (
          <AiWelcomePrompt onPickSuggestion={handlePickSuggestion} />
        )}
      </div>

      {threadAutoScroll.showScrollToBottom ? (
        <button
          className={`ai-thread-follow-button${threadAutoScroll.isAutoScrollPaused ? ' has-new-reply' : ' is-circle'}`}
          type="button"
          aria-label={threadAutoScroll.isAutoScrollPaused ? '回到底部查看有新回复' : '回到底部'}
          title={threadAutoScroll.isAutoScrollPaused ? '有新回复，点击回到底部' : '回到底部'}
          onClick={threadAutoScroll.resumeAutoScroll}
        >
          {threadAutoScroll.isAutoScrollPaused ? (
            <span className="ai-thread-follow-pulse" aria-hidden="true" />
          ) : null}
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M12 5v14" />
            <path d="m6 13 6 6 6-6" />
          </svg>
          <span className={threadAutoScroll.isAutoScrollPaused ? 'ai-thread-follow-label' : 'ai-thread-follow-label is-sr-only'}>
            {threadAutoScroll.isAutoScrollPaused ? '有新回复' : '回到底部'}
          </span>
        </button>
      ) : null}

      <div className="ai-composer-dock" ref={composerDockRef}>
        {props.cancellationError ? (
          <p className="ai-composer-pause-note" role="alert" aria-live="assertive">{props.cancellationError}</p>
        ) : null}
        {props.steerError ? (
          <p className="ai-composer-pause-note" role="alert" aria-live="assertive">{props.steerError}</p>
        ) : null}
        {props.steerFeedback ? (
          <p className="ai-composer-steer-note" role="status" aria-live="polite">{props.steerFeedback}</p>
        ) : null}
        {props.liveSyncNotice ? (
          <p className="ai-composer-steer-note" role="status" aria-live="polite">
            <span>{props.liveSyncNotice}</span>
            {props.onRetryLiveSync ? (
              <>
                {' '}
                <button type="button" className="ghost-button" onClick={props.onRetryLiveSync}>立即重连</button>
              </>
            ) : null}
          </p>
        ) : null}
        {props.isVisionUnavailableForAttachments ? (
          <p className="ai-composer-pause-note" role="alert">当前 AI 模型暂不支持图片识别，请移除图片或切换支持视觉输入的模型。</p>
        ) : null}
        <div className={`ai-composer-shell${hasQueueTrayContent ? ' has-queue' : ''}${hasComposerShelf ? ' has-shelf' : ''}`}>
          <AiComposerAttachments
            attachments={props.attachments}
            disabled={props.isComposerPaused || props.isSending}
            onRemove={props.onRemoveAttachment}
            onRetry={props.onRetryAttachment}
          />
          <AiComposerQueueTray
            items={queuedMessages}
            variant="mobile"
            isRunActive={props.isSending}
            canSteer={Boolean(props.canSteerActiveRun)}
            isPausedWaiting={Boolean(props.isQueuePausedWaiting)}
            pauseHint={props.queuePauseHint}
            steeringItemId={props.steeringQueueItemId ?? null}
            undoNotice={props.queueUndoNotice ?? null}
            onSteer={(item) => props.onSteerQueuedMessage?.(item)}
            onDispatchNow={props.onDispatchQueuedMessage}
            onEdit={(id, nextContent) => props.onEditQueuedMessage?.(id, nextContent)}
            onDelete={(id) => props.onDeleteQueuedMessage?.(id)}
            onEditingChange={props.onQueueEditingChange}
          />
          <form className="ai-composer" onSubmit={props.onSubmit} onDrop={props.onDropFiles} onDragOver={(event) => event.preventDefault()}>
            <input
              ref={fileInputRef}
              type="file"
              accept="image/png,image/jpeg,image/webp,image/bmp"
              multiple
              hidden
              onChange={(event) => {
                props.onAttachmentFiles(Array.from(event.target.files ?? []));
                event.currentTarget.value = '';
              }}
            />
            <textarea
              ref={textareaRef}
              className="text-input"
              aria-label="输入消息"
              rows={1}
              value={props.draft}
              placeholder={
                props.isComposerPaused
                  ? props.composerPauseMessage ?? '等待你确认草稿…'
                  : props.isSending
                    ? (queuedMessages.length > 0 ? '继续输入下一条待发送消息…' : 'AI 正在回复，输入内容可加入排队…')
                    : '问问 AI 厨房助手…'
              }
              disabled={props.isComposerPaused}
              onChange={(event) => props.onDraftChange(event.target.value)}
              onPaste={props.onPasteFiles}
            />
            <div className="ai-composer-toolbar">
              <div className="ai-composer-toolbar-start">
                <button
                  type="button"
                  className="ai-attachment-button"
                  title="添加图片"
                  aria-label="添加图片"
                  disabled={props.isComposerPaused || props.isSending || !props.canAddAttachment}
                  onClick={() => fileInputRef.current?.click()}
                >
                  <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2.3" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><line x1="12" y1="5" x2="12" y2="19"></line><line x1="5" y1="12" x2="19" y2="12"></line></svg>
                </button>
                {(props.availableThinkingTiers?.length ?? 0) > 1 && props.onThinkingTierChange ? (
                  <AiThinkingTierSelector
                    compact
                    tiers={props.availableThinkingTiers ?? []}
                    value={props.thinkingTier ?? 'standard'}
                    disabled={Boolean(props.thinkingTierDisabled)}
                    onChange={props.onThinkingTierChange}
                  />
                ) : null}
                {isEnqueueSubmitMode ? (
                  <button
                    type="button"
                    className="ai-composer-quiet-stop"
                    disabled={props.isCancellationInFlight}
                    aria-label={props.isCancellationInFlight ? '正在停止生成' : '中止生成'}
                    aria-busy={props.isCancellationInFlight || undefined}
                    title="保留输入并停止当前生成"
                    onClick={props.onCancelSending}
                  >
                    <span className="ai-composer-quiet-stop-mark" aria-hidden="true" />
                    <span>{props.isCancellationInFlight ? '停止中…' : '停止'}</span>
                  </button>
                ) : null}
              </div>
              <div className="ai-composer-actions">
                {!isEnqueueSubmitMode || props.voiceInputStatus !== 'idle' ? (
                  <AiVoiceInputButton
                    surface="main_ai"
                    className="ai-composer-voice-button ai-mobile-voice-button"
                    disabled={props.isComposerPaused || props.isSending}
                    buttonRef={props.voiceButtonRef}
                    enableHoldToSend
                    onStateChange={props.onVoiceStateChange}
                    onTranscript={(text, context) => {
                      props.onVoiceTranscript?.(text, context);
                      if (context?.interaction !== 'hold') {
                        window.requestAnimationFrame(() => textareaRef.current?.focus());
                      }
                    }}
                  />
                ) : null}
                <button
                  className={`ai-send-button ${isStopButtonMode ? 'is-sending' : ''}`}
                  type={isStopButtonMode ? 'button' : 'submit'}
                  disabled={
                    isStopButtonMode
                      ? props.isCancellationInFlight
                      : isEnqueueSubmitMode
                        ? false
                        : (
                          props.isComposerPaused
                          || props.hasUploadingAttachment
                          || props.hasFailedAttachment
                          || (props.voiceInputStatus !== 'recording' && props.voiceInputStatus !== 'recognizing' && !hasDraftText && props.attachments.every((item) => item.status !== 'ready'))
                        )
                  }
                  aria-label={
                    isStopButtonMode
                      ? (props.isCancellationInFlight ? '正在停止生成' : '中止生成')
                      : isEnqueueSubmitMode
                        ? '加入待发送队列'
                        : '发送消息'
                  }
                  title={
                    isStopButtonMode
                      ? (props.isCancellationInFlight ? '正在停止生成' : '停止生成')
                      : isEnqueueSubmitMode
                        ? '加入待发送队列'
                        : '发送消息'
                  }
                  aria-busy={isStopButtonMode && props.isCancellationInFlight ? true : undefined}
                  onClick={isStopButtonMode ? props.onCancelSending : undefined}
                >
                  {isStopButtonMode ? (
                    <svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor" aria-hidden="true"><rect x="4" y="4" width="16" height="16" rx="2.5"></rect></svg>
                  ) : (
                    <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><line x1="12" y1="19" x2="12" y2="5"></line><polyline points="5 12 12 5 19 12"></polyline></svg>
                  )}
                </button>
              </div>
            </div>
          </form>
        </div>
      </div>
    </section>
  );
}
