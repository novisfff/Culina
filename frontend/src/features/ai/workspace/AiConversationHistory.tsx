import { useMemo, useState, type RefObject } from 'react';
import type { AiConversation, AiConversationVisibility, AiMessage } from '../../../api/types';
import { EmptyState } from '../../../components/ui-kit';
import { AiConversationActions, AiConversationSharingMeta } from './AiConversationActions';

export function createPendingConversationKey(runId: string) {
  return `pending-conversation-${runId}`;
}

export function isPendingConversationKey(conversationKey: string | null | undefined) {
  return Boolean(conversationKey?.startsWith('pending-conversation-'));
}

export function getConversationTitleFromMessages(messages: AiMessage[]) {
  const userMessage = messages.find((message) => message.role === 'user');
  return userMessage?.content?.trim() || userMessage?.parts.find((part) => part.type === 'text')?.text?.trim() || '新会话生成中';
}

export type AiHistoryFilter = 'all' | 'waiting' | 'family';

export function filterConversationsByQuery(conversations: AiConversation[], query: string): AiConversation[] {
  const normalized = query.trim().toLowerCase();
  if (!normalized) return conversations;
  return conversations.filter((conversation) => {
    const fields = [
      conversation.title,
      conversation.prompt,
      conversation.summary,
      conversation.owner_display_name,
    ];
    return fields.some((field) => typeof field === 'string' && field.toLowerCase().includes(normalized));
  });
}

export function filterConversations(
  conversations: AiConversation[],
  options: {
    query: string;
    filter: AiHistoryFilter;
    waitingConversationKeys?: Set<string>;
  },
): AiConversation[] {
  const queryMatches = filterConversationsByQuery(conversations, options.query);
  if (options.filter === 'waiting') {
    const waitingKeys = options.waitingConversationKeys;
    return queryMatches.filter((conversation) => Boolean(waitingKeys?.has(conversation.id)));
  }
  if (options.filter === 'family') {
    return queryMatches.filter((conversation) => conversation.visibility === 'family');
  }
  return queryMatches;
}

export function AiHistoryFilterPills(props: {
  value: AiHistoryFilter;
  waitingCount: number;
  familyCount: number;
  onChange: (nextFilter: AiHistoryFilter) => void;
}) {
  return (
    <div className="ai-history-filters" role="group" aria-label="按状态筛选会话">
      <button
        type="button"
        className={`ai-history-filter-chip${props.value === 'all' ? ' is-active' : ''}`}
        aria-pressed={props.value === 'all'}
        onClick={() => props.onChange('all')}
      >
        全部
      </button>
      <button
        type="button"
        className={`ai-history-filter-chip${props.value === 'waiting' ? ' is-active' : ''}`}
        aria-pressed={props.value === 'waiting'}
        onClick={() => props.onChange('waiting')}
      >
        待确认{props.waitingCount > 0 ? ` ${props.waitingCount}` : ''}
      </button>
      <button
        type="button"
        className={`ai-history-filter-chip${props.value === 'family' ? ' is-active' : ''}`}
        aria-pressed={props.value === 'family'}
        onClick={() => props.onChange('family')}
      >
        家庭公开{props.familyCount > 0 ? ` ${props.familyCount}` : ''}
      </button>
    </div>
  );
}

export function AiHistoryStatusIcon(props: { status: 'running' | 'waiting' }) {
  if (props.status === 'waiting') {
    return (
      <span className="ai-history-status-badge ai-history-waiting-icon tone-warning" aria-label="等待确认" title="等待确认">
        待确认
      </span>
    );
  }

  return (
    <span className="ai-history-status-badge tone-accent" aria-label="正在输出" title="正在输出">
      <i className="ai-history-spinner" aria-hidden="true" />
      <span>回复中</span>
    </span>
  );
}

function conversationActivityTime(conversation: AiConversation) {
  const lastMessageTime = Date.parse(conversation.last_message_at || '');
  if (Number.isFinite(lastMessageTime)) return lastMessageTime;
  const createdTime = Date.parse(conversation.created_at || '');
  return Number.isFinite(createdTime) ? createdTime : Number.NEGATIVE_INFINITY;
}

/** Groups history while keeping the newest activity first within every group. */
export function groupConversationsByDate(conversations: AiConversation[]) {
  const today: AiConversation[] = [];
  const yesterday: AiConversation[] = [];
  const previous7Days: AiConversation[] = [];
  const older: AiConversation[] = [];

  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startOfYesterday = startOfToday - 24 * 60 * 60 * 1000;
  const startOf7DaysAgo = startOfToday - 7 * 24 * 60 * 60 * 1000;

  for (const conversation of conversations) {
    const time = conversationActivityTime(conversation);
    if (!Number.isFinite(time)) {
      older.push(conversation);
    } else if (time >= startOfToday) {
      today.push(conversation);
    } else if (time >= startOfYesterday) {
      yesterday.push(conversation);
    } else if (time >= startOf7DaysAgo) {
      previous7Days.push(conversation);
    } else {
      older.push(conversation);
    }
  }

  const sortNewestFirst = (items: AiConversation[]) => items
    .map((conversation, index) => ({ conversation, index }))
    .sort((a, b) => conversationActivityTime(b.conversation) - conversationActivityTime(a.conversation) || a.index - b.index)
    .map(({ conversation }) => conversation);

  return [
    { title: '今天', items: sortNewestFirst(today) },
    { title: '昨天', items: sortNewestFirst(yesterday) },
    { title: '前 7 天', items: sortNewestFirst(previous7Days) },
    { title: '更早', items: sortNewestFirst(older) },
  ].filter((group) => group.items.length > 0);
}

export function AiDesktopConversationHistory(props: {
  conversations: AiConversation[];
  isLoading: boolean;
  activeConversationKey: string | null;
  runningConversationKeys: Set<string>;
  waitingConversationKeys: Set<string>;
  updatingConversationId: string | null;
  onToggleSidebar: (collapsed: boolean) => void;
  onStartNewConversation: () => void;
  onSelectConversation: (conversationKey: string) => void;
  onChangeVisibility: (conversation: AiConversation, visibility: AiConversationVisibility) => void;
  onDeleteConversation: (conversation: AiConversation) => void;
  onOpenMemories?: () => void;
  isCollapsed?: boolean;
  isTabletDrawerOpen?: boolean;
  panelRef?: RefObject<HTMLElement>;
  closeButtonRef?: RefObject<HTMLButtonElement>;
}) {
  const [searchQuery, setSearchQuery] = useState('');
  const [activeFilter, setActiveFilter] = useState<AiHistoryFilter>('all');
  const waitingCount = useMemo(
    () => props.conversations.filter((conversation) => props.waitingConversationKeys.has(conversation.id)).length,
    [props.conversations, props.waitingConversationKeys],
  );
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

  return (
    <aside
      ref={props.panelRef}
      className="ai-side-panel"
      role={props.isTabletDrawerOpen ? 'dialog' : undefined}
      aria-modal={props.isTabletDrawerOpen ? true : undefined}
      aria-label={props.isTabletDrawerOpen ? '历史会话' : undefined}
      aria-hidden={props.isCollapsed ? true : undefined}
      tabIndex={props.isTabletDrawerOpen ? -1 : undefined}
    >
      <div className="ai-side-head">
        <button className="ai-new-chat" type="button" onClick={props.onStartNewConversation}>
          <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" aria-hidden="true">
            <path d="M12 5v14M5 12h14" />
          </svg>
          <span>新会话</span>
        </button>
        <button
          ref={props.closeButtonRef}
          className="ai-sidebar-toggle-btn"
          type="button"
          title="收起侧边栏"
          aria-label="收起侧边栏"
          onClick={() => props.onToggleSidebar(true)}
        >
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <rect x="3" y="3" width="18" height="18" rx="3" />
            <line x1="9" y1="3" x2="9" y2="21" />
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

      <div className="ai-conversation-list">
        {props.isLoading ? (
          <p className="subtle">正在加载会话…</p>
        ) : groupedConversations.length > 0 ? (
          groupedConversations.map((group) => (
            <div key={group.title} className="ai-history-group">
              <h3 className="ai-history-group-title">{group.title}</h3>
              <div className="ai-history-group-items">
                {group.items.map((conversation) => {
                  const isWaiting = props.waitingConversationKeys.has(conversation.id);
                  const isRunning = !isWaiting && props.runningConversationKeys.has(conversation.id);
                  const hasMetaRow = isWaiting || isRunning || conversation.visibility === 'family';
                  return (
                    <div
                      key={conversation.id}
                      data-conversation-id={conversation.id}
                      className={[
                        'ai-conversation-item',
                        conversation.id === props.activeConversationKey ? 'active' : '',
                        isRunning ? 'is-running' : '',
                        isWaiting ? 'is-waiting' : '',
                      ].filter(Boolean).join(' ')}
                    >
                      <button className="ai-conversation-main" type="button" onClick={() => props.onSelectConversation(conversation.id)}>
                        <strong>
                          <span className="ai-history-title-text">{conversation.title || conversation.prompt || 'AI 会话'}</span>
                        </strong>
                        {hasMetaRow ? (
                          <span className="ai-history-item-meta">
                            {isWaiting ? <AiHistoryStatusIcon status="waiting" /> : isRunning ? <AiHistoryStatusIcon status="running" /> : null}
                            <AiConversationSharingMeta conversation={conversation} />
                          </span>
                        ) : null}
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
        <div className="ai-side-foot">
          <button
            className="ai-side-memory-btn"
            type="button"
            aria-label="管理小灶记住的事"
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
  );
}
