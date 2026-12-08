// @vitest-environment jsdom

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AiHumanInputRequest, AiMessage } from '../../api/types';
import { HumanInputRequestPanel } from './AiHumanInputRequestPanel';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

const sampleMessage: AiMessage = {
  id: 'msg-1',
  conversation_id: 'conv-1',
  role: 'assistant',
  content: '需要你确认',
  content_type: 'markdown',
  status: 'completed',
  metadata: {},
  created_at: '2026-07-10T10:00:00Z',
  parts: [],
};

const sampleRequest: AiHumanInputRequest = {
  id: 'req-1',
  question: '今晚想吃清淡还是下饭？',
  reason: '帮你缩小推荐范围',
  inputMode: 'choice_or_text',
  allowMultiple: false,
  required: true,
  sourceSkills: [],
  resumeHint: {},
  options: [
    { id: 'opt-1', label: '清淡一点' },
    { id: 'opt-2', label: '下饭硬菜' },
  ],
};

describe('HumanInputRequestPanel', () => {
  it('uses a single native disclosure button when resolved and reveals selected choice cleanly', () => {
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
    act(() => {
      root?.render(
        <HumanInputRequestPanel
          message={sampleMessage}
          request={sampleRequest}
          isLatest={false}
          isPending={false}
          isCancelled={false}
          response={{ selectedOptionIds: ['opt-1'], text: '', summary: '清淡一点' }}
        />,
      );
    });

    expect(container.querySelector('div[role="button"]')).toBeNull();
    expect(container.querySelector('.ai-human-input-resolved-mark')).not.toBeNull();
    expect(container.querySelector('.ai-approval-status.status-approved')?.textContent).toBe('已提交');
    expect(container.querySelector('.ai-human-input-answer-summary')?.textContent).toContain('清淡一点');
    const toggleButtons = container.querySelectorAll<HTMLButtonElement>('.ai-human-input-resolved-head button');
    expect(toggleButtons).toHaveLength(1);
    const toggleButton = container.querySelector<HTMLButtonElement>('button.ai-approval-head.ai-human-input-toggle-btn');
    const expandCue = container.querySelector<HTMLElement>('.ai-human-input-expand-cue');
    expect(toggleButton).not.toBeNull();
    expect(expandCue?.textContent).toContain('查看选项');
    expect(toggleButton?.getAttribute('aria-expanded')).toBe('false');
    expect(toggleButton?.textContent).toContain('今晚想吃清淡还是下饭？');

    act(() => toggleButton?.click());
    expect(toggleButton?.getAttribute('aria-expanded')).toBe('true');
    expect(expandCue?.textContent).toContain('收起');
    const selectedOption = container.querySelector<HTMLElement>('.ai-clarification-option.is-resolved-choice');
    expect(selectedOption?.textContent).toContain('清淡一点');
    expect(selectedOption?.textContent).toContain('已选');
    expect(container.querySelector('.ai-clarification-manual-trigger')).toBeNull();
  });

  it('shows submitted custom manual text inside expanded options when no preset option was selected', () => {
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
    act(() => {
      root?.render(
        <HumanInputRequestPanel
          message={sampleMessage}
          request={sampleRequest}
          isLatest={false}
          isPending={false}
          isCancelled={false}
          response={{ selectedOptionIds: [], text: '少放油，多加绿叶菜', summary: '少放油，多加绿叶菜' }}
        />,
      );
    });

    const toggleButton = container.querySelector<HTMLButtonElement>('button.ai-human-input-toggle-btn');
    act(() => toggleButton?.click());
    const manualNote = container.querySelector('.ai-human-input-resolved-manual-note');
    expect(manualNote?.textContent).toContain('手动补充');
    expect(manualNote?.textContent).toContain('少放油，多加绿叶菜');
  });

  it('uses text-only pending copy and detail toggle label when request has no preset options', () => {
    const textOnlyRequest: AiHumanInputRequest = {
      ...sampleRequest,
      id: 'req-text-only',
      inputMode: 'text',
      options: [],
      required: false,
    };
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
    act(() => {
      root?.render(
        <HumanInputRequestPanel
          message={sampleMessage}
          request={textOnlyRequest}
          isLatest
          isPending
          isCancelled={false}
          onResponse={vi.fn().mockResolvedValue(undefined)}
        />,
      );
    });

    expect(container.querySelector('.ai-human-input-eyebrow')?.textContent).toBe('需要你补充');
    expect(container.querySelector('.ai-human-input-meta')?.textContent).toBe('选填');
    expect(container.querySelector('.ai-human-input-manual-panel textarea.text-input')).not.toBeNull();

    act(() => {
      root?.render(
        <HumanInputRequestPanel
          message={sampleMessage}
          request={textOnlyRequest}
          isLatest={false}
          isPending={false}
          isCancelled={false}
          response={{ selectedOptionIds: [], text: '不吃香菜', summary: '不吃香菜' }}
        />,
      );
    });
    expect(container.querySelector('.ai-human-input-expand-cue')?.textContent).toContain('查看详情');
  });

  it('announces submission errors with role=alert', async () => {
    const onResponse = vi.fn(async () => {
      throw new Error('提交回答超时');
    });
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
    act(() => {
      root?.render(
        <HumanInputRequestPanel
          message={sampleMessage}
          request={sampleRequest}
          isLatest
          isPending
          isCancelled={false}
          onResponse={onResponse}
        />,
      );
    });

    const optionButton = Array.from(container.querySelectorAll<HTMLButtonElement>('button.ai-clarification-option'))[0];
    expect(optionButton).toBeTruthy();
    await act(async () => {
      optionButton?.click();
    });

    const alert = container.querySelector('[role="alert"]');
    expect(alert?.textContent).toContain('提交回答超时');
  });

  it('keeps 09-ai-workspace.css free of duplicate embedded :root declarations and prevents collapsed button background leaks', () => {
    const css = readFileSync(resolve(__dirname, '../../styles/09-ai-workspace.css'), 'utf8');
    expect(css).not.toMatch(/^\s*:root\s*\{/m);
    expect(css).not.toContain('--line-normal');
    expect(css).not.toContain('--ai-card-');
    expect(css).toContain('button.ai-human-input-toggle-btn');
    expect(css).not.toMatch(/\.ai-human-input-resolved-head\s+\.ai-approval-status\.status-approved\s*\{\s*display:\s*none;/);
  });

  it('supports multi-select options with optional text and marks collapsed resolved body inert', async () => {
    const onResponse = vi.fn(async () => undefined);
    const multiRequest: AiHumanInputRequest = {
      ...sampleRequest,
      id: 'req-multi',
      allowMultiple: true,
    };
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
    act(() => {
      root?.render(
        <HumanInputRequestPanel
          message={sampleMessage}
          request={multiRequest}
          isLatest
          isPending
          isCancelled={false}
          onResponse={onResponse}
        />,
      );
    });

    const optionButtons = Array.from(container.querySelectorAll<HTMLButtonElement>('button.ai-clarification-option.is-interactive'));
    expect(optionButtons).toHaveLength(2);
    act(() => {
      optionButtons[0]?.click();
      optionButtons[1]?.click();
    });
    expect(onResponse).not.toHaveBeenCalled();
    expect(optionButtons[0]?.getAttribute('aria-pressed')).toBe('true');
    expect(optionButtons[1]?.getAttribute('aria-pressed')).toBe('true');

    const manualTrigger = container.querySelector<HTMLButtonElement>('.ai-clarification-manual-trigger');
    act(() => {
      manualTrigger?.click();
    });
    expect(optionButtons[0]?.getAttribute('aria-pressed')).toBe('true');

    const textarea = container.querySelector<HTMLTextAreaElement>('textarea.text-input');
    expect(textarea).not.toBeNull();
    act(() => {
      if (textarea) {
        const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')?.set;
        setter?.call(textarea, '少放盐');
        textarea.dispatchEvent(new Event('input', { bubbles: true }));
      }
    });

    const submitButton = container.querySelector<HTMLButtonElement>('button.ai-human-input-submit');
    await act(async () => {
      submitButton?.click();
    });
    expect(onResponse).toHaveBeenCalledWith(sampleMessage, multiRequest, {
      selected_option_ids: ['opt-1', 'opt-2'],
      text: '少放盐',
    });

    const bodyWrapper = container.querySelector<HTMLDivElement>('.ai-approval-body-wrapper');
    expect(bodyWrapper?.hasAttribute('inert')).toBe(true);
    const toggleBtn = container.querySelector<HTMLButtonElement>('button.ai-human-input-toggle-btn');
    act(() => toggleBtn?.click());
    expect(bodyWrapper?.hasAttribute('inert')).toBe(false);
  });

  it('keeps multi-select submit disabled after collapsing manual text with no options selected and omits trailing semicolons in summary', async () => {
    const onResponse = vi.fn(async () => undefined);
    const multiRequest: AiHumanInputRequest = {
      ...sampleRequest,
      id: 'req-multi-edge',
      allowMultiple: true,
      required: true,
    };
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
    act(() => {
      root?.render(
        <HumanInputRequestPanel
          message={sampleMessage}
          request={multiRequest}
          isLatest
          isPending
          isCancelled={false}
          onResponse={onResponse}
        />,
      );
    });

    const manualTrigger = container.querySelector<HTMLButtonElement>('.ai-clarification-manual-trigger');
    act(() => manualTrigger?.click());
    const textarea = container.querySelector<HTMLTextAreaElement>('textarea.text-input');
    act(() => {
      if (textarea) {
        const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')?.set;
        setter?.call(textarea, '不要香菜');
        textarea.dispatchEvent(new Event('input', { bubbles: true }));
      }
    });
    // Collapse manual input without selecting any option: submit button must remain disabled.
    act(() => manualTrigger?.click());
    const submitWhenNoneSelected = container.querySelector<HTMLButtonElement>('button.ai-human-input-submit');
    expect(submitWhenNoneSelected?.disabled).toBe(true);

    const optionButtons = Array.from(container.querySelectorAll<HTMLButtonElement>('button.ai-clarification-option.is-interactive'));
    act(() => {
      optionButtons[0]?.click();
      optionButtons[1]?.click();
    });
    const submitSelected = container.querySelector<HTMLButtonElement>('button.ai-human-input-submit');
    expect(submitSelected?.disabled).toBe(false);
    await act(async () => {
      submitSelected?.click();
    });
    expect(onResponse).toHaveBeenCalledWith(sampleMessage, multiRequest, {
      selected_option_ids: ['opt-1', 'opt-2'],
      text: undefined,
    });
    expect(container.querySelector('.ai-human-input-answer-value')?.textContent).toBe('清淡一点；下饭硬菜');
  });
});
