import { useId, useMemo, useRef } from 'react';
import type { AiConversation, AiConversationVisibility } from '../../api/types';
import { EmptyState, WorkspaceOverlayFrame } from '../ui-kit';
import { AiConversationActions, AiConversationSharingMeta } from './AiConversationActions';
import { AiHistoryStatusIcon, groupConversationsByDate } from './AiConversationHistory';

export function AiMobileChrome(props: {
  conversations: AiConversation[];
  isLoading: boolean;
  activeConversationKey: string | null;
  runningConversationKeys: Set<string>;
  waitingConversationKeys: Set<string>;
  updatingConversationId: string | null;
  isMobileHistoryOpen: boolean;
  aiStatusLabel?: string;
  isAiUnavailable?: boolean;
  onOpenQualityDiagnostics?: () => void;
  onBackHome?: () => void;
  onOpenMobileHistory: () => void;
  onCloseMobileHistory: () => void;
  onOpenMemories?: () => void;
  onStartNewConversation: () => void;
  onSelectConversation: (conversationId: string) => void;
  onChangeVisibility: (conversation: AiConversation, visibility: AiConversationVisibility) => void;
  onDeleteConversation: (conversation: AiConversation) => void;
}) {
  const groupedConversations = useMemo(() => groupConversationsByDate(props.conversations), [props.conversations]);
  const historyTitleId = useId();
  const historyCloseButtonRef = useRef<HTMLButtonElement | null>(null);
  const historyTriggerRef = useRef<HTMLButtonElement | null>(null);
  const statusLabel = props.aiStatusLabel || 'AI 助手';

  return (
    <>
      {props.isMobileHistoryOpen && (
        <WorkspaceOverlayFrame
          onClose={props.onCloseMobileHistory}
          labelledBy={historyTitleId}
          initialFocusRef={historyCloseButtonRef}
          restoreFocusTo={historyTriggerRef.current}
          rootClassName="ai-mobile-history-root"
          backdropClassName="ai-mobile-history-backdrop"
        >
          <aside
            className="ai-mobile-history-panel"
            data-workspace-overlay-panel="true"
            aria-label="AI 历史记录"
          >
            <span className="ai-mobile-history-handle" aria-hidden="true" />
            <div className="ai-mobile-history-head">
              <div>
                <span id={historyTitleId}>历史记录</span>
                <strong>AI 厨房助手</strong>
              </div>
              <button
                ref={historyCloseButtonRef}
                className="ai-mobile-icon-button"
                type="button"
                aria-label="关闭历史记录"
                onClick={props.onCloseMobileHistory}
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M18 6 6 18M6 6l12 12" />
                </svg>
              </button>
            </div>
            <div className="ai-mobile-history-actions">
              <button className="ai-mobile-new-chat" type="button" onClick={props.onStartNewConversation}>
                新会话
              </button>
              {props.onOpenMemories ? (
                <button
                  className="ai-mobile-memory-trigger"
                  type="button"
                  onClick={props.onOpenMemories}
                >
                  <span>小灶记住的事</span>
                  <small>厨具、习惯与临时约束</small>
                </button>
              ) : null}
            </div>
            <div className="ai-mobile-conversation-list">
              {props.isLoading ? (
                <p className="subtle">正在加载会话…</p>
              ) : props.conversations.length > 0 ? (
                groupedConversations.map((group) => (
                  <div key={group.title} className="ai-mobile-history-group">
                    <h3 className="ai-mobile-history-group-title">{group.title}</h3>
                    <div className="ai-mobile-history-group-items">
                      {group.items.map((conversation) => {
                        const isWaiting = props.waitingConversationKeys.has(conversation.id);
                        const isRunning = !isWaiting && props.runningConversationKeys.has(conversation.id);
                        return (
                          <div
                            key={conversation.id}
                            data-conversation-id={conversation.id}
                            className={[
                              'ai-mobile-conversation',
                              conversation.id === props.activeConversationKey ? 'active' : '',
                              isRunning ? 'is-running' : '',
                              isWaiting ? 'is-waiting' : '',
                            ].filter(Boolean).join(' ')}
                          >
                            <button
                              className="ai-mobile-conversation-main"
                              type="button"
                              onClick={() => props.onSelectConversation(conversation.id)}
                            >
                              <strong>
                                {isWaiting ? <AiHistoryStatusIcon status="waiting" /> : isRunning ? <AiHistoryStatusIcon status="running" /> : null}
                                <span className="ai-history-title-text">{conversation.title || conversation.prompt || 'AI 会话'}</span>
                              </strong>
                              <AiConversationSharingMeta conversation={conversation} />
                              <span>{conversation.summary || conversation.response || '等待继续对话'}</span>
                            </button>
                            <AiConversationActions
                              conversation={conversation}
                              isUpdating={props.updatingConversationId === conversation.id}
                              activeConversationKey={props.activeConversationKey}
                              onChangeVisibility={props.onChangeVisibility}
                              onDelete={props.onDeleteConversation}
                            />
                          </div>
                        );
                      })}
                    </div>
                  </div>
                ))
              ) : (
                <EmptyState title="还没有会话" description="先发起一个问题。" />
              )}
            </div>
          </aside>
        </WorkspaceOverlayFrame>
      )}

      <div className="ai-mobile-topbar">
        <button className="ai-mobile-icon-button" type="button" aria-label="返回首页" onClick={props.onBackHome}>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="m15 18-6-6 6-6" />
          </svg>
        </button>
        <div className="ai-mobile-title">
          {props.onOpenQualityDiagnostics ? (
            <button
              type="button"
              className={`ai-mobile-status-trigger${props.isAiUnavailable ? ' is-disabled' : ''}`}
              aria-label={`查看 AI 使用情况（${statusLabel}）`}
              onClick={props.onOpenQualityDiagnostics}
            >
              <strong>AI 厨房助手</strong>
              <span className="ai-mobile-status-line">
                <i aria-hidden="true" />
                <span className="ai-mobile-status-text">{statusLabel}</span>
              </span>
            </button>
          ) : (
            <>
              <strong>AI 厨房助手</strong>
              <span className={props.isAiUnavailable ? 'is-disabled' : undefined}>
                <i aria-hidden="true" />
                {statusLabel}
              </span>
            </>
          )}
        </div>
        <div className="ai-mobile-actions">
          <button
            ref={historyTriggerRef}
            className="ai-mobile-history-trigger"
            type="button"
            aria-label="打开历史记录"
            onClick={props.onOpenMobileHistory}
          >
            <span className="ai-mobile-menu-mark" aria-hidden="true" />
          </button>
          <button className="ai-mobile-new-session" type="button" aria-label="新会话" onClick={props.onStartNewConversation}>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M12 5v14M5 12h14" />
            </svg>
            新会话
          </button>
        </div>
      </div>
    </>
  );
}
