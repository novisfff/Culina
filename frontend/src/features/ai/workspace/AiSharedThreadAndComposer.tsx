import { useEffect, useMemo, useRef, type KeyboardEvent, type RefObject } from 'react';
import type { MediaAsset } from '../../../api/types';
import { AiConversationMediaProvider } from '../draft-ui/AiConversationMediaContext';
import { MessageBubble } from '../timeline/AiConversationThread';
import { AiComposerAttachments } from './AiComposerAttachments';
import { AiComposerQueueTray } from './AiComposerQueueTray';
import { AiThinkingTierSelector } from './AiThinkingTierSelector';
import { AiVoiceInputButton } from './AiVoiceInputButton';
import { AiWelcomePrompt } from './AiWelcomePrompt';
import type { AiWelcomeSuggestionAction } from './AiWorkspaceOptions';
import { resolveMessageBubbleState } from './aiWorkspaceHelpers';
import type {
  AiWorkspaceComposerSlice,
  AiWorkspaceStatusSlice,
  AiWorkspaceThreadSlice,
} from './aiWorkspaceSlices';
import {
  aiThreadAutoScrollKey,
  latestUserMessageScrollKey,
  useAiThreadAutoScroll,
} from './useAiThreadAutoScroll';

export function useAiSharedThreadAutoScroll(thread: AiWorkspaceThreadSlice) {
  const thinkingKeys = useMemo(
    () => (
      thread.thinkingMessageIds.size === 0
        ? thread.thinkingRunIds
        : new Set([...thread.thinkingRunIds, ...thread.thinkingMessageIds])
    ),
    [thread.thinkingMessageIds, thread.thinkingRunIds],
  );
  return useAiThreadAutoScroll({
    contentKey: aiThreadAutoScrollKey(thread.messages, thinkingKeys),
    resetKey: thread.activeConversationKey,
    activeOutputKey: thread.activeThreadOutputKey ?? thread.activeStreamRunId ?? thread.activeAssistantRunId,
    forceScrollKey: latestUserMessageScrollKey(thread.messages),
    enabled: thread.messages.length > 0,
  });
}

type AiSharedThreadAndComposerProps = {
  variant: 'desktop' | 'mobile';
  thread: AiWorkspaceThreadSlice;
  composer: AiWorkspaceComposerSlice;
  status: AiWorkspaceStatusSlice;
  threadAutoScroll: ReturnType<typeof useAiThreadAutoScroll>;
  composerDockRef?: RefObject<HTMLDivElement>;
};

export function AiSharedThreadAndComposer({
  variant,
  thread,
  composer,
  status,
  threadAutoScroll,
  composerDockRef,
}: AiSharedThreadAndComposerProps) {
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const isMobile = variant === 'mobile';
  const maxTextareaHeight = isMobile ? 120 : 180;

  useEffect(() => {
    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto';
      textareaRef.current.style.height = `${Math.min(textareaRef.current.scrollHeight, maxTextareaHeight)}px`;
    }
  }, [composer.draft, maxTextareaHeight]);

  const latestAssistantMessageId = useMemo(
    () => [...thread.messages].reverse().find((message) => message.role === 'assistant')?.id ?? null,
    [thread.messages],
  );
  const conversationMediaById = useMemo(() => {
    const map = new Map<string, MediaAsset>();
    for (const message of thread.messages) {
      for (const part of message.parts ?? []) {
        if (part.type === 'image' && part.image?.media_id && part.image.asset) {
          map.set(part.image.media_id, part.image.asset);
        }
      }
    }
    return map;
  }, [thread.messages]);
  const queuedMessages = composer.queuedMessages ?? [];
  const hasQueueTrayContent = queuedMessages.length > 0 || Boolean(composer.queueUndoNotice);
  const hasAttachments = composer.attachments.length > 0;
  const hasComposerShelf = hasAttachments || hasQueueTrayContent;
  const hasDraftText = Boolean(composer.draft.trim());
  const isEnqueueSubmitMode = composer.isSending && !composer.isComposerPaused && hasDraftText;
  const canShowStopButton = composer.canCancelGeneration ?? (composer.isSending && !composer.isComposerPaused);
  const isStopButtonMode = canShowStopButton && !isEnqueueSubmitMode;
  const hasReadyAttachment = composer.attachments.some((item) => item.status === 'ready');
  const isAttachmentBlocked =
    composer.hasUploadingAttachment
    || composer.hasFailedAttachment
    || Boolean(composer.isVisionUnavailableForAttachments);
  const isSendButtonDisabled = isStopButtonMode
    ? composer.isCancellationInFlight
    : isEnqueueSubmitMode
      ? false
      : (
        Boolean(status.isAiUnavailable)
        || composer.isComposerPaused
        || isAttachmentBlocked
        || (
          composer.voiceInputStatus !== 'recording'
          && composer.voiceInputStatus !== 'recognizing'
          && !hasDraftText
          && !hasReadyAttachment
        )
      );

  const handleDesktopKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) {
      return;
    }
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      const form = event.currentTarget.form;
      if (form) {
        form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
      }
    }
  };

  const handlePickSuggestion = (value: string, mode?: AiWelcomeSuggestionAction) => {
    const didSubmit = composer.onPickSuggestion(value, mode);
    if (didSubmit === false || (didSubmit === undefined && mode !== 'send')) {
      window.requestAnimationFrame(() => {
        const target = textareaRef.current;
        if (!target || target.disabled) return;
        target.focus();
        const len = target.value.length;
        target.setSelectionRange(len, len);
      });
    }
  };

  return (
    <>
      <div className="ai-thread-scroll" ref={threadAutoScroll.threadScrollRef}>
        {thread.messagesLoading ? (
          <p className="subtle">正在加载消息…</p>
        ) : thread.messages.length > 0 ? (
          <>
            {thread.messagesError ? (
              <p className="ai-composer-pause-note ai-message-refresh-error" role="alert">
                <span>历史消息刷新失败：{thread.messagesError}</span>
                {' '}
                <button className="ghost-button" type="button" onClick={thread.onRetryMessages}>
                  重新加载
                </button>
              </p>
            ) : null}
            <AiConversationMediaProvider mediaById={conversationMediaById}>
              {thread.messages.map((message) => {
                const bubbleState = resolveMessageBubbleState({
                  message,
                  latestAssistantMessageId,
                  activeVisibleRunId: thread.activeAssistantRunId,
                  thinkingRunIds: thread.thinkingRunIds,
                  thinkingMessageIds: thread.thinkingMessageIds,
                });
                return (
                  <MessageBubble
                    key={message.id}
                    message={message}
                    user={thread.currentUser}
                    resourceOptionLoader={thread.resourceOptionLoader}
                    isThinking={bubbleState.isThinking}
                    isLatestAssistant={bubbleState.isLatestAssistant}
                    activeStreamRunId={thread.activeStreamRunId}
                    submittingApprovalId={thread.submittingApprovalId}
                    isAssistantResponseActive={bubbleState.isAssistantResponseActive}
                    onApprovalDecision={thread.onApprovalDecision}
                    onHumanInputResponse={thread.onHumanInputResponse}
                    onCancelRun={thread.onCancelRun}
                    isCancellingRun={thread.isCancellingRun}
                    onAddRecommendationToPlan={thread.onAddRecommendationToPlan}
                    onInventoryAction={thread.onInventoryAction}
                    isInventoryActionPending={thread.isInventoryActionPending}
                    onPromptAction={thread.onPromptAction}
                    onProductLoopPrompt={thread.onProductLoopPrompt}
                    isPromptActionPending={thread.isPromptActionPending}
                    onRetryRun={thread.onRetryRun}
                    isRetryingRun={Boolean(message.run_id && thread.retryingRunIds?.has(message.run_id))}
                    isRetryDisabled={thread.isRetryDisabled}
                    onOpenRunDebug={thread.onOpenRunDebug}
                    onNavigate={thread.onNavigate}
                    onResultCard={thread.onResultCard}
                  />
                );
              })}
            </AiConversationMediaProvider>
          </>
        ) : thread.messagesError ? (
          <div className="ai-query-empty ai-message-load-error">
            <strong>历史消息加载失败</strong>
            <span>{thread.messagesError}</span>
            <button className="ghost-button" type="button" onClick={thread.onRetryMessages}>
              重新加载
            </button>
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
        {composer.cancellationError ? (
          <p className="ai-composer-pause-note" role="alert" aria-live="assertive">{composer.cancellationError}</p>
        ) : null}
        {composer.steerError ? (
          <p className="ai-composer-pause-note" role="alert" aria-live="assertive">{composer.steerError}</p>
        ) : null}
        {composer.steerFeedback ? (
          <p className="ai-composer-steer-note" role="status" aria-live="polite">{composer.steerFeedback}</p>
        ) : null}
        {composer.liveSyncNotice ? (
          <p className="ai-composer-steer-note" role="status" aria-live="polite">
            <span>{composer.liveSyncNotice}</span>
            {composer.onRetryLiveSync ? (
              <>
                {' '}
                <button type="button" className="ghost-button" onClick={composer.onRetryLiveSync}>立即重连</button>
              </>
            ) : null}
          </p>
        ) : null}
        {composer.isVisionUnavailableForAttachments ? (
          <p className="ai-composer-pause-note" role="alert">当前 AI 模型暂不支持图片识别，请移除图片或切换支持视觉输入的模型。</p>
        ) : null}
        <div className={`ai-composer-shell${hasQueueTrayContent ? ' has-queue' : ''}${hasComposerShelf ? ' has-shelf' : ''}`}>
          <AiComposerAttachments
            attachments={composer.attachments}
            disabled={composer.isComposerPaused || composer.isSending}
            onRemove={composer.onRemoveAttachment}
            onRetry={composer.onRetryAttachment}
          />
          <AiComposerQueueTray
            items={queuedMessages}
            variant={variant}
            isRunActive={composer.isSending}
            canSteer={Boolean(composer.canSteerActiveRun)}
            isPausedWaiting={Boolean(composer.isQueuePausedWaiting)}
            pauseHint={composer.queuePauseHint}
            steeringItemId={composer.steeringQueueItemId ?? null}
            undoNotice={composer.queueUndoNotice ?? null}
            onSteer={(item) => composer.onSteerQueuedMessage?.(item)}
            onDispatchNow={composer.onDispatchQueuedMessage}
            onEdit={(id, nextContent) => composer.onEditQueuedMessage?.(id, nextContent)}
            onDelete={(id) => composer.onDeleteQueuedMessage?.(id)}
            onEditingChange={composer.onQueueEditingChange}
          />
          <form
            className="ai-composer"
            onSubmit={composer.onSubmit}
            onDrop={composer.onDropFiles}
            onDragOver={(event) => event.preventDefault()}
          >
            <input
              ref={fileInputRef}
              type="file"
              accept="image/png,image/jpeg,image/webp,image/bmp"
              multiple
              hidden
              onChange={(event) => {
                composer.onAttachmentFiles(Array.from(event.target.files ?? []));
                event.currentTarget.value = '';
              }}
            />
            <textarea
              ref={textareaRef}
              className="text-input"
              aria-label="输入消息"
              rows={1}
              value={composer.draft}
              placeholder={
                composer.isComposerPaused
                  ? composer.composerPauseMessage ?? '等待你确认草稿…'
                  : composer.isSending
                    ? (queuedMessages.length > 0 ? '继续输入下一条待发送消息…' : 'AI 正在回复，输入内容可加入排队…')
                    : isMobile
                      ? '问问 AI 厨房助手…'
                      : '输入你的问题，或让 AI 帮你安排一餐…'
              }
              disabled={composer.isComposerPaused}
              onChange={(event) => composer.onDraftChange(event.target.value)}
              onKeyDown={isMobile ? undefined : handleDesktopKeyDown}
              onPaste={composer.onPasteFiles}
            />
            <div className="ai-composer-toolbar">
              <div className="ai-composer-toolbar-start">
                <button
                  type="button"
                  className="ai-attachment-button"
                  title="添加图片"
                  aria-label="添加图片"
                  disabled={composer.isComposerPaused || composer.isSending || !composer.canAddAttachment}
                  onClick={() => fileInputRef.current?.click()}
                >
                  <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2.3" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <line x1="12" y1="5" x2="12" y2="19" />
                    <line x1="5" y1="12" x2="19" y2="12" />
                  </svg>
                </button>
                {(composer.availableThinkingTiers?.length ?? 0) > 1 && composer.onThinkingTierChange ? (
                  <AiThinkingTierSelector
                    compact={isMobile}
                    tiers={composer.availableThinkingTiers ?? []}
                    value={composer.thinkingTier ?? 'standard'}
                    disabled={Boolean(composer.thinkingTierDisabled)}
                    onChange={composer.onThinkingTierChange}
                  />
                ) : null}
                {isEnqueueSubmitMode ? (
                  <button
                    type="button"
                    className="ai-composer-quiet-stop"
                    disabled={composer.isCancellationInFlight}
                    aria-label={composer.isCancellationInFlight ? '正在停止生成' : '中止生成'}
                    aria-busy={composer.isCancellationInFlight || undefined}
                    title="保留输入并停止当前生成"
                    onClick={composer.onCancelSending}
                  >
                    <span className="ai-composer-quiet-stop-mark" aria-hidden="true" />
                    <span>{composer.isCancellationInFlight ? '停止中…' : '停止'}</span>
                  </button>
                ) : null}
              </div>
              <div className="ai-composer-actions">
                {!isEnqueueSubmitMode || composer.voiceInputStatus !== 'idle' ? (
                  <AiVoiceInputButton
                    surface="main_ai"
                    className={isMobile ? 'ai-composer-voice-button ai-mobile-voice-button' : 'ai-composer-voice-button'}
                    disabled={composer.isComposerPaused || composer.isSending}
                    buttonRef={composer.voiceButtonRef}
                    enableHoldToSend
                    onStateChange={composer.onVoiceStateChange}
                    onTranscript={(text, context) => {
                      const didSubmit = composer.onVoiceTranscript?.(text, context);
                      if (didSubmit !== true && context?.interaction !== 'hold') {
                        window.requestAnimationFrame(() => textareaRef.current?.focus());
                      }
                    }}
                  />
                ) : null}
                <button
                  className={`ai-send-button ${isStopButtonMode ? 'is-sending' : ''}`}
                  type={isStopButtonMode ? 'button' : 'submit'}
                  disabled={isSendButtonDisabled}
                  aria-label={
                    isStopButtonMode
                      ? (composer.isCancellationInFlight ? '正在停止生成' : '中止生成')
                      : isEnqueueSubmitMode
                        ? '加入待发送队列'
                        : '发送消息'
                  }
                  title={
                    isStopButtonMode
                      ? (composer.isCancellationInFlight ? '正在停止生成' : '停止生成')
                      : isEnqueueSubmitMode
                        ? '加入待发送队列'
                        : '发送消息'
                  }
                  aria-busy={isStopButtonMode && composer.isCancellationInFlight ? true : undefined}
                  onClick={isStopButtonMode ? composer.onCancelSending : undefined}
                >
                  {isStopButtonMode ? (
                    <svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor" aria-hidden="true">
                      <rect x="4" y="4" width="16" height="16" rx="2.5" />
                    </svg>
                  ) : (
                    <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <line x1="12" y1="19" x2="12" y2="5" />
                      <polyline points="5 12 12 5 19 12" />
                    </svg>
                  )}
                </button>
              </div>
            </div>
          </form>
        </div>
      </div>
    </>
  );
}
