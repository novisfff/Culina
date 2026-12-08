import { useCallback, useEffect, useRef, useState } from 'react';

export type AiQueuedMessage = {
  id: string;
  content: string;
  createdAt: number;
  edited?: boolean;
};

export type AiRemovedQueuedMessage = {
  scope: string;
  item: AiQueuedMessage;
  index: number;
};

let queuedMessageCounter = 0;

function createQueuedMessageId() {
  queuedMessageCounter += 1;
  return `queued-msg-${Date.now()}-${queuedMessageCounter}`;
}

export function useAiQueuedMessages(initialScope: string) {
  const [scope, setScope] = useState(initialScope);
  const scopeRef = useRef(scope);
  const [queuesByScope, setQueuesByScope] = useState<Record<string, AiQueuedMessage[]>>({});
  const queuesRef = useRef(queuesByScope);
  queuesRef.current = queuesByScope;

  const items = queuesByScope[scope] ?? [];

  useEffect(() => {
    scopeRef.current = scope;
  }, [scope]);

  const selectScope = useCallback((nextScope: string | ((current: string) => string)) => {
    setScope((current) => {
      const resolved = typeof nextScope === 'function' ? nextScope(current) : nextScope;
      scopeRef.current = resolved;
      return resolved;
    });
  }, []);

  const enqueue = useCallback((rawContent: string, targetScope?: string): AiQueuedMessage | null => {
    const content = rawContent.trim();
    if (!content) return null;
    const key = targetScope ?? scopeRef.current;
    const item: AiQueuedMessage = {
      id: createQueuedMessageId(),
      content,
      createdAt: Date.now(),
    };
    setQueuesByScope((current) => {
      const existing = current[key] ?? [];
      const next = { ...current, [key]: [...existing, item] };
      queuesRef.current = next;
      return next;
    });
    return item;
  }, []);

  const updateItem = useCallback((id: string, rawNextContent: string, targetScope?: string): boolean => {
    const nextContent = rawNextContent.trim();
    const key = targetScope ?? scopeRef.current;
    const existing = queuesRef.current[key] ?? [];
    const index = existing.findIndex((item) => item.id === id);
    if (index === -1) return false;
    setQueuesByScope((current) => {
      const list = current[key] ?? [];
      const idx = list.findIndex((item) => item.id === id);
      if (idx === -1) return current;
      const updatedList = nextContent
        ? list.map((item) => (
            item.id === id
              ? { ...item, content: nextContent, edited: item.edited || item.content !== nextContent }
              : item
          ))
        : list.filter((item) => item.id !== id);
      const next = { ...current };
      if (updatedList.length > 0) {
        next[key] = updatedList;
      } else {
        delete next[key];
      }
      queuesRef.current = next;
      return next;
    });
    return true;
  }, []);

  const removeItem = useCallback((id: string, targetScope?: string): AiRemovedQueuedMessage | null => {
    const scopesToCheck = targetScope
      ? [targetScope]
      : [scopeRef.current, ...Object.keys(queuesRef.current).filter((key) => key !== scopeRef.current)];
    let found: AiRemovedQueuedMessage | null = null;
    for (const key of scopesToCheck) {
      const list = queuesRef.current[key] ?? [];
      const idx = list.findIndex((item) => item.id === id);
      if (idx !== -1) {
        found = { scope: key, item: list[idx], index: idx };
        break;
      }
    }
    if (!found) return null;
    const removed = found;
    setQueuesByScope((current) => {
      const list = current[removed.scope] ?? [];
      const nextList = list.filter((item) => item.id !== id);
      if (nextList.length === list.length) return current;
      const next = { ...current };
      if (nextList.length > 0) {
        next[removed.scope] = nextList;
      } else {
        delete next[removed.scope];
      }
      queuesRef.current = next;
      return next;
    });
    return removed;
  }, []);

  const restoreRemoved = useCallback((removed: AiRemovedQueuedMessage) => {
    setQueuesByScope((current) => {
      const list = current[removed.scope] ?? [];
      if (list.some((item) => item.id === removed.item.id)) return current;
      const insertAt = Math.max(0, Math.min(removed.index, list.length));
      const nextList = [...list.slice(0, insertAt), removed.item, ...list.slice(insertAt)];
      const next = { ...current, [removed.scope]: nextList };
      queuesRef.current = next;
      return next;
    });
  }, []);

  const shiftFirst = useCallback((targetScope?: string): AiQueuedMessage | null => {
    const key = targetScope ?? scopeRef.current;
    const list = queuesRef.current[key] ?? [];
    if (list.length === 0) return null;
    const head = list[0];
    setQueuesByScope((current) => {
      const currentList = current[key] ?? [];
      if (currentList.length === 0 || currentList[0].id !== head.id) return current;
      const rest = currentList.slice(1);
      const next = { ...current };
      if (rest.length > 0) {
        next[key] = rest;
      } else {
        delete next[key];
      }
      queuesRef.current = next;
      return next;
    });
    return head;
  }, []);

  const prependItem = useCallback((item: AiQueuedMessage, targetScope?: string) => {
    const key = targetScope ?? scopeRef.current;
    setQueuesByScope((current) => {
      const list = current[key] ?? [];
      if (list.some((existing) => existing.id === item.id)) return current;
      const next = { ...current, [key]: [item, ...list] };
      queuesRef.current = next;
      return next;
    });
  }, []);

  const moveScope = useCallback((from: string, to: string) => {
    if (!from || !to || from === to) return;
    setQueuesByScope((current) => {
      const sourceItems = current[from];
      if (!sourceItems || sourceItems.length === 0) return current;
      const destItems = current[to] ?? [];
      const seen = new Set(destItems.map((item) => item.id));
      const merged = [...destItems, ...sourceItems.filter((item) => !seen.has(item.id))];
      const next = { ...current, [to]: merged };
      delete next[from];
      queuesRef.current = next;
      return next;
    });
    setScope((current) => {
      if (current !== from) return current;
      scopeRef.current = to;
      return to;
    });
    if (scopeRef.current === from) {
      scopeRef.current = to;
    }
  }, []);

  const clearScope = useCallback((key: string) => {
    setQueuesByScope((current) => {
      if (!(key in current)) return current;
      const next = { ...current };
      delete next[key];
      queuesRef.current = next;
      return next;
    });
  }, []);

  const getItemsForScope = useCallback((key: string) => queuesRef.current[key] ?? [], []);

  return {
    scope,
    items,
    selectScope,
    enqueue,
    updateItem,
    removeItem,
    restoreRemoved,
    shiftFirst,
    prependItem,
    moveScope,
    clearScope,
    getItemsForScope,
  };
}
