// @vitest-environment jsdom

import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AiComposerAttachments } from './AiComposerAttachments';
import type { AiComposerAttachment } from './useAiAttachmentState';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

function sampleAttachment(overrides: Partial<AiComposerAttachment> = {}): AiComposerAttachment {
  return {
    clientAttachmentId: 'att-1',
    fileName: 'groceries.jpg',
    previewUrl: 'blob:groceries',
    status: 'ready',
    ...overrides,
  };
}

describe('AiComposerAttachments', () => {
  it('opens a lightbox preview when clicking a ready attachment thumbnail', () => {
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);

    act(() => {
      root?.render(
        <AiComposerAttachments
          attachments={[sampleAttachment({ fileName: 'fridge.jpg', previewUrl: 'blob:fridge' })]}
          onRemove={vi.fn()}
        />,
      );
    });

    const previewBtn = container.querySelector<HTMLButtonElement>('button.ai-composer-attachment-preview-trigger');
    expect(previewBtn).not.toBeNull();
    expect(container.querySelector('.ai-composer-attachment-status.is-sr-only')?.textContent).toBe('已添加');

    act(() => previewBtn?.click());
    expect(document.body.querySelector('.ai-image-lightbox-img')?.getAttribute('src')).toBe('blob:fridge');

    const closeBtn = document.body.querySelector<HTMLButtonElement>('.ai-image-lightbox-close');
    act(() => closeBtn?.click());
    expect(document.body.querySelector('.ai-image-lightbox-img')).toBeNull();
  });

  it('shows spinner while uploading and inline recovery bar with retry for failed uploads', () => {
    const onRetry = vi.fn();
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);

    act(() => {
      root?.render(
        <AiComposerAttachments
          attachments={[
            sampleAttachment({ clientAttachmentId: 'att-up', fileName: 'soup.jpg', status: 'uploading' }),
            sampleAttachment({ clientAttachmentId: 'att-fail', fileName: 'receipt.jpg', status: 'failed', errorMessage: '上传超时' }),
          ]}
          onRemove={vi.fn()}
          onRetry={onRetry}
        />,
      );
    });

    expect(container.querySelector('.ai-composer-attachment.is-uploading .ai-composer-attachment-spinner')).not.toBeNull();
    const errorBar = container.querySelector('.ai-composer-attachment-error-bar');
    expect(errorBar?.getAttribute('role')).toBe('alert');
    expect(errorBar?.textContent).toContain('receipt.jpg');
    expect(errorBar?.textContent).toContain('上传超时');

    const retryAllBtn = container.querySelector<HTMLButtonElement>('.ai-composer-attachment-error-retry');
    expect(retryAllBtn?.textContent).toBe('一键重试');
    act(() => retryAllBtn?.click());
    expect(onRetry).toHaveBeenCalledWith('att-fail');
  });
});
