import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanupTestDomAndMocks, renderWithQuery, waitForAsync } from '../../../test/renderWithQuery';
import { AiMobileChrome } from './AiMobileChrome';
import { AiMobilePage, type AiMobilePageProps } from './AiMobilePage';

function makeMobilePageProps(overrides: {
  history?: Partial<AiMobilePageProps['history']>;
  thread?: Partial<AiMobilePageProps['thread']>;
  composer?: Partial<AiMobilePageProps['composer']>;
  status?: Partial<AiMobilePageProps['status']>;
  isMobileHistoryOpen?: boolean;
} = {}): AiMobilePageProps {
  return {
    history: {
      conversations: [],
      isLoading: false,
      activeConversationKey: null,
      runningConversationKeys: new Set(),
      waitingConversationKeys: new Set(),
      updatingConversationId: null,
      onStartNewConversation: () => undefined,
      onSelectConversation: () => undefined,
      onChangeVisibility: () => undefined,
      onDeleteConversation: () => undefined,
      ...overrides.history,
    },
    thread: {
      activeConversationKey: null,
      currentUser: null,
      resourceOptionLoader: async () => [],
      messages: [],
      messagesLoading: false,
      onRetryMessages: () => undefined,
      thinkingRunIds: new Set(),
      thinkingMessageIds: new Set(),
      activeAssistantRunId: null,
      activeStreamRunId: null,
      submittingApprovalId: null,
      isPromptActionPending: false,
      isInventoryActionPending: false,
      onApprovalDecision: () => undefined,
      onAddRecommendationToPlan: () => undefined,
      onInventoryAction: () => undefined,
      onPromptAction: () => undefined,
      ...overrides.thread,
    },
    composer: {
      draft: '',
      onDraftChange: () => undefined,
      attachments: [],
      canAddAttachment: true,
      hasUploadingAttachment: false,
      hasFailedAttachment: false,
      onAttachmentFiles: () => undefined,
      onRemoveAttachment: () => undefined,
      onPasteFiles: () => undefined,
      onDropFiles: () => undefined,
      onPickSuggestion: () => undefined,
      onSubmit: (event) => event.preventDefault(),
      isSending: false,
      isComposerPaused: false,
      isCancellationInFlight: false,
      onCancelSending: () => undefined,
      voiceInputStatus: 'idle',
      ...overrides.composer,
    },
    status: {
      ...overrides.status,
    },
    isMobileHistoryOpen: overrides.isMobileHistoryOpen ?? false,
    onOpenMobileHistory: () => undefined,
    onCloseMobileHistory: () => undefined,
  };
}

function mockVisualViewport({ height, offsetTop }: { height: number; offsetTop: number }) {
  const originalDescriptor = Object.getOwnPropertyDescriptor(window, 'visualViewport');
  const viewport = new EventTarget() as VisualViewport;
  Object.defineProperties(viewport, {
    height: { value: height, writable: true, configurable: true },
    offsetTop: { value: offsetTop, writable: true, configurable: true },
    width: { value: 390, writable: true, configurable: true },
    offsetLeft: { value: 0, writable: true, configurable: true },
    pageLeft: { value: 0, writable: true, configurable: true },
    pageTop: { value: 0, writable: true, configurable: true },
    scale: { value: 1, writable: true, configurable: true },
  });
  Object.defineProperty(window, 'visualViewport', { value: viewport, configurable: true });

  return {
    viewport,
    restore() {
      if (originalDescriptor) {
        Object.defineProperty(window, 'visualViewport', originalDescriptor);
      } else {
        delete (window as unknown as Record<string, unknown>).visualViewport;
      }
    },
  };
}

afterEach(() => {
  cleanupTestDomAndMocks();
});

describe('AiMobilePage viewport', () => {
  it('anchors the AI page to the Safari visual viewport while tracking the keyboard inset', async () => {
    const visualViewport = mockVisualViewport({ height: 520, offsetTop: 0 });
    vi.spyOn(window, 'innerHeight', 'get').mockReturnValue(900);
    let rendered: Awaited<ReturnType<typeof renderWithQuery>> | null = null;
    try {
      rendered = await renderWithQuery(<AiMobilePage {...makeMobilePageProps()} />);

      await waitForAsync(30);
      rendered.container.querySelector<HTMLTextAreaElement>('.ai-composer textarea')?.focus();
      visualViewport.viewport.dispatchEvent(new Event('resize'));
      await waitForAsync(300);

      const page = rendered.container.querySelector<HTMLElement>('.ai-mobile-page');
      expect(page?.style.getPropertyValue('--ai-mobile-viewport-height')).toBe('520px');
      expect(page?.style.getPropertyValue('--ai-mobile-viewport-top')).toBe('0px');
      expect(page?.style.getPropertyValue('--ai-mobile-keyboard-inset')).toBe('380px');
      expect(page?.style.getPropertyValue('--ai-mobile-page-height')).toBe('900px');
      expect(page?.style.getPropertyValue('--ai-mobile-composer-height')).toBe('88px');
      expect(page?.style.getPropertyValue('--ai-mobile-composer-safe-bottom')).toBe('0px');
    } finally {
      rendered?.unmount();
      visualViewport.restore();
    }
  });
});

describe('AiMobileChrome touch targets', () => {
  it('gives automatic-execution settings an independent mobile target', async () => {
    const rendered = await renderWithQuery(
      <AiMobileChrome
        conversations={[]}
        isLoading={false}
        activeConversationKey={null}
        runningConversationKeys={new Set()}
        waitingConversationKeys={new Set()}
        updatingConversationId={null}
        isMobileHistoryOpen={false}
        onOpenMobileHistory={() => undefined}
        onCloseMobileHistory={() => undefined}
        onStartNewConversation={() => undefined}
        onSelectConversation={() => undefined}
        onChangeVisibility={() => undefined}
        onDeleteConversation={() => undefined}
      />,
    );

    const history = rendered.container.querySelector<HTMLButtonElement>(
      'button[aria-label="打开历史记录"]',
    );
    expect(rendered.container.querySelector('button[aria-label="AI 自动执行设置"]')).toBeNull();
    expect(history?.classList.contains('ai-mobile-auto-execution-trigger')).toBe(false);
    rendered.unmount();
  });

  it('renders mobile history drawer inside an accessible dialog overlay with real status label', async () => {
    const onClose = vi.fn();
    const onOpenDiagnostics = vi.fn();
    const rendered = await renderWithQuery(
      <AiMobileChrome
        conversations={[]}
        isLoading={false}
        activeConversationKey={null}
        runningConversationKeys={new Set()}
        waitingConversationKeys={new Set()}
        updatingConversationId={null}
        isMobileHistoryOpen
        aiStatusLabel="已就绪"
        onOpenQualityDiagnostics={onOpenDiagnostics}
        onOpenMobileHistory={() => undefined}
        onCloseMobileHistory={onClose}
        onStartNewConversation={() => undefined}
        onSelectConversation={() => undefined}
        onChangeVisibility={() => undefined}
        onDeleteConversation={() => undefined}
      />,
    );

    const dialog = rendered.container.querySelector('[role="dialog"][aria-modal="true"]');
    expect(dialog).not.toBeNull();
    const statusButton = rendered.container.querySelector<HTMLButtonElement>('.ai-mobile-status-trigger');
    expect(statusButton?.textContent).toContain('已就绪');
    statusButton?.click();
    expect(onOpenDiagnostics).toHaveBeenCalledTimes(1);

    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    expect(onClose).toHaveBeenCalledTimes(1);
    rendered.unmount();
  });
});
