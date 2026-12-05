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
  it('uses a native button toggle instead of div role=button when resolved', () => {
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
    const toggleButton = container.querySelector<HTMLButtonElement>('button.ai-approval-head');
    const expandPill = container.querySelector<HTMLButtonElement>('button.ai-human-input-expand-pill');
    expect(toggleButton).not.toBeNull();
    expect(expandPill?.textContent).toContain('查看选项');
    expect(toggleButton?.getAttribute('aria-expanded')).toBe('false');
    expect(toggleButton?.textContent).toContain('今晚想吃清淡还是下饭？');

    act(() => toggleButton?.click());
    expect(toggleButton?.getAttribute('aria-expanded')).toBe('true');
    expect(expandPill?.textContent).toContain('收起');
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

  it('keeps 09-ai-workspace.css free of duplicate embedded :root declarations', () => {
    const css = readFileSync(resolve(__dirname, '../../styles/09-ai-workspace.css'), 'utf8');
    expect(css).not.toMatch(/^\s*:root\s*\{/m);
    expect(css).not.toContain('--line-normal');
    expect(css).not.toContain('--ai-card-');
  });
});
