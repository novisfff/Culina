import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import type { AiQueuedMessage } from './useAiQueuedMessages';

export type AiQueueUndoNotice = {
  preview: string;
  onUndo: () => void;
};

type Props = {
  items: readonly AiQueuedMessage[];
  variant?: 'desktop' | 'mobile';
  isRunActive: boolean;
  canSteer: boolean;
  isPausedWaiting?: boolean;
  pauseHint?: string;
  steeringItemId: string | null;
  undoNotice?: AiQueueUndoNotice | null;
  onSteer: (item: AiQueuedMessage) => void;
  onDispatchNow?: (item: AiQueuedMessage) => void;
  onEdit: (id: string, nextContent: string) => void;
  onDelete: (id: string) => void;
  onEditingChange?: (isEditing: boolean) => void;
};

export function AiComposerQueueTray({
  items,
  variant = 'desktop',
  isRunActive,
  canSteer,
  isPausedWaiting = false,
  pauseHint,
  steeringItemId,
  undoNotice = null,
  onSteer,
  onDispatchNow,
  onEdit,
  onDelete,
  onEditingChange,
}: Props) {
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingDraft, setEditingDraft] = useState('');
  const [collapsed, setCollapsed] = useState(false);
  const editTextareaRef = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    if (editingId && !items.some((item) => item.id === editingId)) {
      setEditingId(null);
      setEditingDraft('');
    }
  }, [editingId, items]);

  useEffect(() => {
    if (items.length <= 1 && collapsed) {
      setCollapsed(false);
    }
  }, [collapsed, items.length]);

  useEffect(() => {
    onEditingChange?.(Boolean(editingId));
  }, [editingId, onEditingChange]);

  useEffect(() => {
    if (!editingId) return;
    const target = editTextareaRef.current;
    if (!target) return;
    target.focus();
    const len = target.value.length;
    target.setSelectionRange(len, len);
  }, [editingId]);

  if (items.length === 0 && !undoNotice) {
    return null;
  }

  const isMobile = variant === 'mobile';
  const visibleItems = collapsed ? items.slice(0, 1) : items;

  const startEdit = (item: AiQueuedMessage) => {
    if (steeringItemId === item.id) return;
    setEditingId(item.id);
    setEditingDraft(item.content);
    setCollapsed(false);
  };

  const cancelEdit = () => {
    setEditingId(null);
    setEditingDraft('');
  };

  const commitEdit = (id: string) => {
    const trimmed = editingDraft.trim();
    setEditingId(null);
    setEditingDraft('');
    if (!trimmed) {
      onDelete(id);
      return;
    }
    onEdit(id, trimmed);
  };

  const handleEditKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>, id: string) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      commitEdit(id);
    } else if (event.key === 'Escape') {
      event.preventDefault();
      cancelEdit();
    }
  };

  const headerHint = isPausedWaiting
    ? (pauseHint || '确认上方内容后按序自动发送')
    : !isRunActive
      ? '已暂停自动发送，可手动发送或编辑'
      : isMobile
        ? '回复完成后自动发送'
        : '回复完成后按序发出，或点「补充」插入当前回合';

  return (
    <section
      className={`ai-composer-queue-tray${isMobile ? ' is-mobile' : ''}${items.length === 0 ? ' is-undo-only' : ''}`}
      aria-label="待发送消息队列"
    >
      {items.length > 0 ? (
        <>
          <div className="ai-queue-tray-head">
            <div className="ai-queue-tray-title">
              <svg
                className="ai-queue-tray-icon"
                viewBox="0 0 24 24"
                width="13"
                height="13"
                fill="none"
                stroke="currentColor"
                strokeWidth="2.2"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <path d="M12 3 3 7.5 12 12l9-4.5L12 3Z" />
                <path d="m3 12 9 4.5 9-4.5" />
                <path d="m3 16.5 9 4.5 9-4.5" />
              </svg>
              <strong>待发送队列</strong>
              <span className="ai-queue-count">{items.length}</span>
              <span className="ai-queue-hint">· {headerHint}</span>
            </div>
            {items.length > 1 ? (
              <button
                type="button"
                className="ai-queue-collapse-btn"
                aria-expanded={!collapsed}
                onClick={() => setCollapsed((current) => !current)}
              >
                {collapsed ? `展开全部 (${items.length})` : '收起'}
              </button>
            ) : null}
          </div>

          <div className="ai-queue-list" role="list">
            {visibleItems.map((item, index) => {
              const isEditing = editingId === item.id;
              const isSteeringThis = steeringItemId === item.id;
              const canDispatchIdle = !isRunActive && !isPausedWaiting && Boolean(onDispatchNow);
              const showManualSend = canDispatchIdle;
              const primaryDisabled = isSteeringThis
                || Boolean(steeringItemId)
                || (showManualSend ? false : !canSteer);
              const primaryTitle = showManualSend
                ? '立即发送此条消息'
                : isPausedWaiting
                  ? '当前等待确认，确认后将按序自动发送'
                  : '立即补充到当前回复';
              const primaryAriaLabel = showManualSend
                ? `立即发送：${item.content}`
                : isSteeringThis
                  ? '正在补充到当前回复'
                  : `立即补充到当前回复：${item.content}`;

              if (isEditing) {
                return (
                  <div
                    key={item.id}
                    className={`ai-queue-row is-editing${isMobile ? ' is-mobile-row' : ''}`}
                    role="listitem"
                  >
                    <textarea
                      key="edit-input"
                      ref={editTextareaRef}
                      className="ai-queue-edit-input"
                      aria-label="编辑排队消息"
                      rows={2}
                      value={editingDraft}
                      placeholder="修改排队消息内容…"
                      onChange={(event) => setEditingDraft(event.target.value)}
                      onKeyDown={(event) => handleEditKeyDown(event, item.id)}
                    />
                    <div key="edit-footer" className="ai-queue-edit-footer">
                      <span className="ai-queue-edit-hint">
                        {isMobile ? '保存后保持原队列顺位' : 'Enter 保存 · Esc 取消'}
                      </span>
                      <div className="ai-queue-edit-actions">
                        <button
                          type="button"
                          className="ai-queue-edit-cancel"
                          onClick={cancelEdit}
                        >
                          取消
                        </button>
                        <button
                          type="button"
                          className="ai-queue-edit-save"
                          onClick={() => commitEdit(item.id)}
                        >
                          保存
                        </button>
                      </div>
                    </div>
                  </div>
                );
              }

              const actionControls = (
                <div key="view-actions" className="ai-queue-row-actions">
                  <button
                    type="button"
                    className={`ai-queue-steer-btn${isSteeringThis ? ' is-busy' : ''}`}
                    disabled={primaryDisabled}
                    aria-busy={isSteeringThis || undefined}
                    aria-label={primaryAriaLabel}
                    title={primaryTitle}
                    onClick={() => {
                      if (showManualSend) {
                        onDispatchNow?.(item);
                      } else {
                        onSteer(item);
                      }
                    }}
                  >
                    {showManualSend ? (
                      <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                        <line x1="12" y1="19" x2="12" y2="5" />
                        <polyline points="5 12 12 5 19 12" />
                      </svg>
                    ) : (
                      <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="2.3" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                        <polyline points="15 10 20 15 15 20" />
                        <path d="M4 4v7a4 4 0 0 0 4 4h12" />
                      </svg>
                    )}
                    <span>{isSteeringThis ? '发送中…' : showManualSend ? '发送' : '补充'}</span>
                  </button>
                  <div className="ai-queue-icon-actions">
                    <button
                      type="button"
                      className="ai-queue-icon-btn"
                      aria-label={`编辑排队消息：${item.content}`}
                      title="编辑"
                      disabled={isSteeringThis}
                      onClick={() => startEdit(item)}
                    >
                      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                        <path d="M12 20h9" />
                        <path d="M16.5 3.5a2.12 2.12 0 1 1 3 3L7 19l-4 1 1-4Z" />
                      </svg>
                    </button>
                    <button
                      type="button"
                      className="ai-queue-icon-btn is-danger"
                      aria-label={`删除排队消息：${item.content}`}
                      title="删除"
                      disabled={isSteeringThis}
                      onClick={() => onDelete(item.id)}
                    >
                      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                        <path d="M3 6h18" />
                        <path d="M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2" />
                        <path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" />
                      </svg>
                    </button>
                  </div>
                </div>
              );

              return (
                <div
                  key={item.id}
                  className={`ai-queue-row${isMobile ? ' is-mobile-row' : ''}${isSteeringThis ? ' is-steering' : ''}`}
                  role="listitem"
                >
                  <div key="view-content" className="ai-queue-row-content">
                    <span className="ai-queue-index" aria-hidden="true">{index + 1}</span>
                    <span className="ai-queue-item-text">
                      {item.content}
                      {item.edited ? <em className="ai-queue-edited-tag">已编辑</em> : null}
                    </span>
                  </div>
                  {actionControls}
                </div>
              );
            })}
          </div>
        </>
      ) : null}

      {undoNotice ? (
        <div className="ai-queue-undo-bar" role="status" aria-live="polite">
          <span>已删除「{undoNotice.preview}」</span>
          <button type="button" className="ai-queue-undo-btn" onClick={undoNotice.onUndo}>
            撤销
          </button>
        </div>
      ) : null}
    </section>
  );
}
