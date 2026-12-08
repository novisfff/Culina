import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it } from 'vitest';
import { useAiQueuedMessages, type AiQueuedMessage } from './useAiQueuedMessages';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

function mountHook(initialScope = 'conv-1') {
  let api!: ReturnType<typeof useAiQueuedMessages>;
  function Harness() {
    api = useAiQueuedMessages(initialScope);
    return null;
  }
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => {
    root?.render(<Harness />);
  });
  return {
    get current() {
      return api;
    },
  };
}

describe('useAiQueuedMessages', () => {
  it('enqueues, edits in place, removes, and restores queued items per conversation scope', () => {
    const hook = mountHook('conv-1');

    let firstId = '';
    let secondId = '';
    act(() => {
      firstId = hook.current.enqueue('  不要放香菜  ')?.id ?? '';
      secondId = hook.current.enqueue('顺便看看鸡蛋够不够')?.id ?? '';
      expect(hook.current.enqueue('   ')).toBeNull();
    });

    expect(hook.current.items.map((item) => item.content)).toEqual(['不要放香菜', '顺便看看鸡蛋够不够']);

    act(() => {
      hook.current.updateItem(firstId, '不要放香菜，偏清淡');
    });
    expect(hook.current.items[0].content).toBe('不要放香菜，偏清淡');
    expect(hook.current.items[0].edited).toBe(true);
    expect(hook.current.items[1].id).toBe(secondId);

    let removed: ReturnType<typeof hook.current.removeItem> = null;
    act(() => {
      removed = hook.current.removeItem(firstId);
    });
    expect(hook.current.items.map((item) => item.id)).toEqual([secondId]);

    act(() => {
      if (removed) hook.current.restoreRemoved(removed);
    });
    expect(hook.current.items.map((item) => item.id)).toEqual([firstId, secondId]);

    // Switching scopes isolates queues independently
    act(() => {
      hook.current.selectScope('conv-2');
    });
    expect(hook.current.items).toEqual([]);
    act(() => {
      hook.current.selectScope('conv-1');
    });
    expect(hook.current.items).toHaveLength(2);
  });

  it('migrates queued messages when a pending conversation resolves to a server conversation id', () => {
    const hook = mountHook('pending-conversation-run-1');

    act(() => {
      hook.current.enqueue('补一条待发送消息');
    });
    expect(hook.current.items).toHaveLength(1);

    act(() => {
      hook.current.moveScope('pending-conversation-run-1', 'conv-server-1');
    });
    expect(hook.current.scope).toBe('conv-server-1');
    expect(hook.current.items.map((item) => item.content)).toEqual(['补一条待发送消息']);

    let shifted: AiQueuedMessage | null = null;
    act(() => {
      shifted = hook.current.shiftFirst();
    });
    expect(shifted).not.toBeNull();
    expect((shifted as AiQueuedMessage | null)?.content).toBe('补一条待发送消息');
    expect(hook.current.items).toEqual([]);

    act(() => {
      if (shifted) hook.current.prependItem(shifted);
    });
    expect(hook.current.items).toHaveLength(1);

    act(() => {
      hook.current.clearScope('conv-server-1');
    });
    expect(hook.current.items).toEqual([]);
  });
});
