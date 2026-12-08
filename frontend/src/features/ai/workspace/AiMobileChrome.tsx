import { useId, useMemo, useRef, useState } from 'react';
import type { AiConversation, AiConversationVisibility } from '../../../api/types';
import { EmptyState, WorkspaceOverlayFrame } from '../../../components/ui-kit';
import { AiConversationActions, AiConversationSharingMeta } from './AiConversationActions';
import {
  AiHistoryFilterPills,
  AiHistoryStatusIcon,
  filterConversations,
  groupConversationsByDate,
  type AiHistoryFilter,
} from './AiConversationHistory';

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
  const [searchQuery, setSearchQuery] = useState('');
  const [activeFilter, setActiveFilter] = useState<AiHistoryFilter>('all');
  const waitingCount = useMemo(
    () => props.conversations.filter((conversation) => props.waitingConversationKeys.has(conversation.id)).length,
    [props.conversations, props.waitingConversationKeys],
  );
  const badgeWaitingCount = Math.max(waitingCount, props.waitingConversationKeys.size);
  const familyCount = useMemo(
    () => props.conversations.filter((conversation) => conversation.visibility === 'family').length,
    [props.conversations],
  );
  const filteredConversations = useMemo(
    () => filterConversations(props.conversations, {
      query: searchQuery,
      filter: activeFilter,
      waitingConversationKeys: props.waitingConversationKeys,
    }),
    [activeFilter, props.conversations, props.waitingConversationKeys, searchQuery],
  );
  const groupedConversations = useMemo(
    () => groupConversationsByDate(filteredConversations),
    [filteredConversations],
  );
  const hasSearchQuery = searchQuery.trim().length > 0;
  const hasActiveFilter = hasSearchQuery || activeFilter !== 'all';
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
              <h2 id={historyTitleId} className="ai-mobile-history-title">历史会话</h2>
              <button
                ref={historyCloseButtonRef}
                className="ai-mobile-icon-button is-outlined"
                type="button"
                aria-label="关闭历史记录"
                onClick={props.onCloseMobileHistory}
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M18 6 6 18M6 6l12 12" />
                </svg>
              </button>
            </div>
            <div className="ai-history-search">
              <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" aria-hidden="true">
                <circle cx="11" cy="11" r="7" />
                <path d="m20 20-3.5-3.5" />
              </svg>
              <input
                type="search"
                value={searchQuery}
                placeholder="搜索历史会话…"
                aria-label="搜索历史会话"
                onChange={(event) => setSearchQuery(event.target.value)}
              />
            </div>
            <AiHistoryFilterPills
              value={activeFilter}
              waitingCount={waitingCount}
              familyCount={familyCount}
              onChange={setActiveFilter}
            />
            <div className="ai-mobile-conversation-list">
              {props.isLoading ? (
                <p className="subtle">正在加载会话…</p>
              ) : groupedConversations.length > 0 ? (
                groupedConversations.map((group) => (
                  <div key={group.title} className="ai-mobile-history-group">
                    <h3 className="ai-mobile-history-group-title">{group.title}</h3>
                    <div className="ai-mobile-history-group-items">
                      {group.items.map((conversation) => {
                        const isWaiting = props.waitingConversationKeys.has(conversation.id);
                        const isRunning = !isWaiting && props.runningConversationKeys.has(conversation.id);
                        const hasMetaRow = isWaiting || isRunning || conversation.visibility === 'family';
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
                                <span className="ai-history-title-text">{conversation.title || conversation.prompt || 'AI 会话'}</span>
                              </strong>
                              {hasMetaRow ? (
                                <span className="ai-history-item-meta">
                                  {isWaiting ? <AiHistoryStatusIcon status="waiting" /> : isRunning ? <AiHistoryStatusIcon status="running" /> : null}
                                  <AiConversationSharingMeta conversation={conversation} />
                                </span>
                              ) : null}
                              <span className="ai-mobile-conversation-summary">{conversation.summary || conversation.response || '等待继续对话'}</span>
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
              ) : hasActiveFilter ? (
                <EmptyState
                  title="没有匹配的会话"
                  description={hasSearchQuery ? '试试换一个关键词，或清空搜索与筛选。' : '当前状态下没有符合条件的会话。'}
                  action={
                    <button
                      type="button"
                      className="ghost-button ai-history-reset-btn"
                      onClick={() => {
                        setSearchQuery('');
                        setActiveFilter('all');
                      }}
                    >
                      查看全部会话
                    </button>
                  }
                />
              ) : (
                <EmptyState title="还没有会话" description="先发起一个问题。" />
              )}
            </div>
            {props.onOpenMemories ? (
              <div className="ai-mobile-history-foot">
                <button
                  className="ai-side-memory-btn is-mobile-foot"
                  type="button"
                  onClick={props.onOpenMemories}
                >
                  <span className="ai-side-memory-icon" aria-hidden="true">
                    <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M19 21l-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z" />
                    </svg>
                  </span>
                  <span className="ai-side-memory-copy">
                    <strong>小灶记住的事</strong>
                    <span>厨具、忌口补充与习惯</span>
                  </span>
                </button>
              </div>
            ) : null}
          </aside>
        </WorkspaceOverlayFrame>
      )}

      <div className="ai-mobile-topbar">
        <button className="ai-mobile-icon-button" type="button" aria-label="返回首页" onClick={props.onBackHome}>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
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
          {props.onOpenMemories ? (
            <button
              className="ai-mobile-icon-button is-outlined"
              type="button"
              aria-label="管理小灶记住的事"
              title="小灶记住的事"
              onClick={props.onOpenMemories}
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M19 21l-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z" />
              </svg>
            </button>
          ) : null}
          <button
            ref={historyTriggerRef}
            className="ai-mobile-history-trigger"
            type="button"
            aria-label="打开历史记录"
            title={badgeWaitingCount > 0 ? `历史会话（${badgeWaitingCount} 条待确认）` : '历史会话'}
            data-waiting-count={badgeWaitingCount > 0 ? badgeWaitingCount : undefined}
            onClick={props.onOpenMobileHistory}
          >
            <span className="ai-mobile-menu-mark" aria-hidden="true" />
            {badgeWaitingCount > 0 ? (
              <span className="ai-mobile-history-badge-dot" aria-hidden="true" />
            ) : null}
          </button>
          <button
            className="ai-mobile-new-session"
            type="button"
            aria-label="新会话"
            title="新会话"
            onClick={props.onStartNewConversation}
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M12 5v14M5 12h14" />
            </svg>
          </button>
        </div>
      </div>
    </>
  );
}
