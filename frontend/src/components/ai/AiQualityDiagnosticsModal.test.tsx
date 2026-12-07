import React, { act } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createRoot, type Root } from 'react-dom/client';
import { AiQualityDiagnosticsModal } from './AiQualityDiagnosticsModal';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

function renderModal(overrides: { isError?: boolean; isLoading?: boolean } = {}) {
  const onClose = vi.fn();
  const onRetry = vi.fn();
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => {
    root?.render(
      <AiQualityDiagnosticsModal
        metrics={null}
        isLoading={overrides.isLoading ?? false}
        isError={overrides.isError ?? false}
        onRetry={onRetry}
        onClose={onClose}
      />,
    );
  });
  return { onClose, onRetry, view: container };
}

describe('AiQualityDiagnosticsModal', () => {
  it('uses the shared workspace overlay frame and closes from overlay controls', () => {
    const { onClose, view } = renderModal();

    expect(view.querySelector('.workspace-overlay-root.ai-quality-modal-root')).not.toBeNull();
    expect(view.textContent).toContain('AI 使用情况');
    expect(view.textContent).toContain('还没有 AI 处理记录');

    act(() => view.querySelector<HTMLDivElement>('.workspace-overlay-backdrop')?.click());
    act(() => view.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.click());

    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it('renders diagnostic fetch failures with a semantic error state block and retry action', () => {
    const { onRetry, view } = renderModal({ isError: true });

    expect(view.querySelector('.ai-quality-card.is-warning')).toBeNull();
    expect(view.querySelector('.ai-quality-card.is-error [role="alert"]')?.textContent).toContain('暂时读不到指标');
    const retryButton = Array.from(view.querySelectorAll<HTMLButtonElement>('button')).find(
      (button) => button.textContent?.includes('重新读取'),
    );
    expect(retryButton).toBeTruthy();
    act(() => retryButton?.click());
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it('renders and toggles the member auto-execution preference switch even with empty metrics', () => {
    const onToggle = vi.fn();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    act(() => {
      root?.render(
        <AiQualityDiagnosticsModal
          metrics={null}
          isLoading={false}
          isError={false}
          autoExecutionEnabled={true}
          onToggleAutoExecution={onToggle}
          onRetry={vi.fn()}
          onClose={vi.fn()}
        />,
      );
    });

    const toggle = container.querySelector<HTMLButtonElement>('button[role="switch"]');
    expect(toggle).not.toBeNull();
    expect(toggle?.getAttribute('aria-checked')).toBe('true');
    expect(toggle?.textContent).toContain('已开启');

    act(() => toggle?.click());
    expect(onToggle).toHaveBeenCalledWith(false);

    // Rerender with updating & error state
    act(() => {
      root?.render(
        <AiQualityDiagnosticsModal
          metrics={null}
          isLoading={false}
          isError={false}
          autoExecutionEnabled={false}
          autoExecutionUpdating={true}
          autoExecutionError="保存失败，请重试"
          onToggleAutoExecution={onToggle}
          onRetry={vi.fn()}
          onClose={vi.fn()}
        />,
      );
    });
    const busyToggle = container.querySelector<HTMLButtonElement>('button[role="switch"]');
    expect(busyToggle?.disabled).toBe(true);
    expect(busyToggle?.getAttribute('aria-checked')).toBe('false');
    expect(busyToggle?.textContent).toContain('保存中…');
    expect(container.querySelector('.ai-auto-exec-pref-error[role="alert"]')?.textContent).toContain('保存失败');
  });

  it('disables switch, avoids faking ON, and exposes retry when auto-execution preference fails to load', () => {
    const onToggle = vi.fn();
    const onRetryPref = vi.fn();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    act(() => {
      root?.render(
        <AiQualityDiagnosticsModal
          metrics={null}
          isLoading={false}
          isError={false}
          autoExecutionEnabled={undefined}
          autoExecutionIsError={true}
          autoExecutionLoadError="网络连接中断"
          onToggleAutoExecution={onToggle}
          onRetryAutoExecution={onRetryPref}
          onRetry={vi.fn()}
          onClose={vi.fn()}
        />,
      );
    });

    const toggle = container.querySelector<HTMLButtonElement>('button[role="switch"]');
    expect(toggle).not.toBeNull();
    expect(toggle?.disabled).toBe(true);
    expect(toggle?.getAttribute('aria-checked')).toBe('false');
    expect(toggle?.textContent).toContain('读取失败');
    expect(toggle?.textContent).not.toContain('已开启');
    expect(container.querySelector('.ai-auto-exec-pref-error[role="alert"]')?.textContent).toContain('网络连接中断');

    act(() => toggle?.click());
    expect(onToggle).not.toHaveBeenCalled();

    const retryBtn = container.querySelector<HTMLButtonElement>('.ai-auto-exec-pref-retry');
    expect(retryBtn).not.toBeNull();
    act(() => retryBtn?.click());
    expect(onRetryPref).toHaveBeenCalledTimes(1);
  });
});
