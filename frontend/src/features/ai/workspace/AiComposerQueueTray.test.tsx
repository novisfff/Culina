import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AiComposerQueueTray } from './AiComposerQueueTray';
import type { AiQueuedMessage } from './useAiQueuedMessages';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

function setTextareaValue(textarea: HTMLTextAreaElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')?.set;
  act(() => {
    setter?.call(textarea, value);
    textarea.dispatchEvent(new Event('input', { bubbles: true }));
    textarea.dispatchEvent(new Event('change', { bubbles: true }));
  });
}

const sampleItems: AiQueuedMessage[] = [
  { id: 'q-1', content: '不要放香菜，偏清淡', createdAt: 1 },
  { id: 'q-2', content: '顺便列出明天早餐牛奶补货清单', createdAt: 2 },
];

describe('AiComposerQueueTray', () => {
  function mountTray(overrides: Partial<React.ComponentProps<typeof AiComposerQueueTray>> = {}) {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    const props: React.ComponentProps<typeof AiComposerQueueTray> = {
      items: sampleItems,
      isRunActive: true,
      canSteer: true,
      steeringItemId: null,
      onSteer: vi.fn(),
      onEdit: vi.fn(),
      onDelete: vi.fn(),
      ...overrides,
    };
    act(() => {
      root?.render(<AiComposerQueueTray {...props} />);
    });
    return { view: container, props };
  }

  it('renders queued messages with concise 2-char 补充 steer action, edit, and delete controls', () => {
    const { view, props } = mountTray();

    expect(view.textContent).toContain('待发送队列');
    expect(view.querySelector('.ai-queue-count')?.textContent).toBe('2');
    const steerBtns = Array.from(view.querySelectorAll<HTMLButtonElement>('.ai-queue-steer-btn'));
    expect(steerBtns).toHaveLength(2);
    expect(steerBtns[0].textContent?.trim()).toBe('补充');

    act(() => steerBtns[0].click());
    expect(props.onSteer).toHaveBeenCalledWith(sampleItems[0]);

    const deleteBtn = view.querySelector<HTMLButtonElement>('button[aria-label^="删除排队消息"]');
    act(() => deleteBtn?.click());
    expect(props.onDelete).toHaveBeenCalledWith('q-1');
  });

  it('supports inline editing with keyboard Enter to save and Escape to cancel', () => {
    const onEdit = vi.fn();
    const onDelete = vi.fn();
    const { view } = mountTray({ onEdit, onDelete });

    const editBtn = view.querySelector<HTMLButtonElement>('button[aria-label^="编辑排队消息"]');
    act(() => editBtn?.click());

    const textarea = view.querySelector<HTMLTextAreaElement>('textarea.ai-queue-edit-input') as HTMLTextAreaElement;
    expect(textarea).not.toBeNull();
    expect(textarea.value).toBe('不要放香菜，偏清淡');

    setTextareaValue(textarea, '不要放香菜和葱花');
    act(() => {
      textarea.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
    });
    expect(onEdit).toHaveBeenCalledWith('q-1', '不要放香菜和葱花');
    expect(view.querySelector('textarea.ai-queue-edit-input')).toBeNull();

    // Cancel edit via Escape does not commit
    act(() => {
      view.querySelector<HTMLButtonElement>('button[aria-label^="编辑排队消息"]')?.click();
    });
    const secondTextarea = view.querySelector<HTMLTextAreaElement>('textarea.ai-queue-edit-input') as HTMLTextAreaElement;
    setTextareaValue(secondTextarea, '放弃的改动');
    act(() => {
      secondTextarea.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
    });
    expect(onEdit).toHaveBeenCalledTimes(1);
    expect(view.querySelector('textarea.ai-queue-edit-input')).toBeNull();
  });

  it('switches the action to manual 发送 when idle after stop and disables steer while waiting for approval', () => {
    const onDispatchNow = vi.fn();
    const { view } = mountTray({
      isRunActive: false,
      canSteer: false,
      onDispatchNow,
    });

    const sendBtn = view.querySelector<HTMLButtonElement>('.ai-queue-steer-btn');
    expect(sendBtn?.textContent?.trim()).toBe('发送');
    expect(sendBtn?.disabled).toBe(false);
    act(() => sendBtn?.click());
    expect(onDispatchNow).toHaveBeenCalledWith(sampleItems[0]);

    // Waiting for approval disables steer while preserving edit & delete
    act(() => {
      root?.render(
        <AiComposerQueueTray
          items={sampleItems}
          isRunActive={false}
          canSteer={false}
          isPausedWaiting
          steeringItemId={null}
          onSteer={vi.fn()}
          onDispatchNow={onDispatchNow}
          onEdit={vi.fn()}
          onDelete={vi.fn()}
        />,
      );
    });
    const waitingBtn = view.querySelector<HTMLButtonElement>('.ai-queue-steer-btn');
    expect(waitingBtn?.disabled).toBe(true);
    expect(view.querySelector<HTMLButtonElement>('button[aria-label^="编辑排队消息"]')?.disabled).toBe(false);
    expect(view.querySelector<HTMLButtonElement>('button[aria-label^="删除排队消息"]')?.disabled).toBe(false);
  });

  it('renders undo bar even when the last queued item was just removed', () => {
    const onUndo = vi.fn();
    const { view } = mountTray({
      items: [],
      undoNotice: { preview: '不要放香菜', onUndo },
    });

    expect(view.textContent).toContain('已删除「不要放香菜」');
    act(() => view.querySelector<HTMLButtonElement>('.ai-queue-undo-btn')?.click());
    expect(onUndo).toHaveBeenCalledTimes(1);
  });
});
