import React, { act } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { aiApi } from '../../../api/aiApi';
import type { AiMessage, AiMessagePart, AiOperationResultProjection, AiOperationRevertResponse, AiResultCard, AiRunEvent } from '../../../api/types';
import { changeInputValue, cleanupTestDomAndMocks, flushAsync, renderWithQuery } from '../../../test/renderWithQuery';
import { MessageBubble } from './AiConversationThread';
import { approval, mealPlanApproval, shoppingApproval } from '../workspace/aiWorkspaceTestFixtures';

afterEach(() => {
  cleanupTestDomAndMocks();
});

const testUser = { id: 'user-1', username: 'me', display_name: '我', avatar_seed: 'seed', avatar_image: null };

function humanInputMessage(overrides: Partial<AiMessagePart> = {}): AiMessage {
  return {
    id: 'message-human-input',
    conversation_id: 'conversation-1',
    role: 'assistant',
    content: '你想怎么处理缺少的青椒？',
    content_type: 'parts',
    parts: [
      {
        id: 'human-input-part',
        type: 'human_input_request',
        status: 'pending',
        request: {
          id: 'human-input-1',
          question: '你想怎么处理缺少的青椒？',
          inputMode: 'choice_or_text',
          options: [{ id: 'restock', label: '先补青椒库存后再做' }],
          allowMultiple: false,
          required: true,
          reason: null,
          sourceSkills: ['recipe_draft'],
          resumeHint: {},
        },
        ...overrides,
      },
    ],
    run_id: 'run-human-input',
    status: 'completed',
    metadata: {},
    created_at: '2026-05-30T00:00:00Z',
  };
}

function operationMessage(projectionOverrides: Partial<AiOperationResultProjection> = {}): AiMessage {
  const projection: AiOperationResultProjection = {
    draft_id: 'draft-auto-1',
    operation_id: 'operation-auto-1',
    result_status: 'completed',
    execution_mode: 'policy_auto',
    operation_status: 'completed',
    execution_explanation: '已自动收藏番茄炒蛋。',
    revert_availability: 'available',
    revertible_until: '2026-08-24T16:00:00+08:00',
    revert_blocked_code: null,
    server_now: '2026-08-24T15:30:00+08:00',
    entities: [{ id: 'food-1', label: '食物', operation: 'food', operationLabel: '收藏' }],
    cache_scopes: ['food', 'ai_conversation'],
    ...projectionOverrides,
  };
  return {
    id: 'message-operation-result',
    conversation_id: 'conversation-1',
    role: 'assistant',
    content: '',
    content_type: 'parts',
    parts: [{
      id: 'operation-result-part',
      type: 'result_card',
      card: { id: 'operation-result-card', type: 'operation_result', title: '已收藏番茄炒蛋', data: projection as unknown as AiResultCard['data'] },
    }],
    run_id: 'run-operation-result',
    status: 'completed',
    metadata: {},
    created_at: '2026-08-24T15:30:00+08:00',
  };
}

describe('MessageBubble operation result replacement', () => {
  it('removes the draft placeholder when auto-execution produces its result card', async () => {
    const baseMessage = operationMessage();
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          ...baseMessage,
          status: 'running',
          parts: [
            {
              id: 'part-auto-execution-draft',
              type: 'run_activity',
              activity: {
                id: 'event-auto-execution-draft',
                run_id: 'run-operation-result',
                type: 'tool',
                internal_code: 'food_profile.create_draft',
                user_message: '生成「食物资料确认表单」',
                status: 'completed',
                created_at: '2026-08-24T15:29:59+08:00',
              },
            },
            ...baseMessage.parts,
          ],
        }}
        user={testUser}
        onApprovalDecision={() => undefined}
      />,
    );

    expect(rendered.container.querySelector('.ai-operation-result-card')).not.toBeNull();
    expect(rendered.container.querySelector('.ai-draft-generating-cue')).toBeNull();
    expect(rendered.container.textContent).not.toContain('正在准备待确认草稿');
    rendered.unmount();
  });

  it('passes stable message/part context when the HTTP response replaces the result card', async () => {
    const updated = operationMessage({
      result_status: 'reverted',
      operation_status: 'reverted',
      execution_explanation: '已撤销自动收藏。',
      revert_availability: 'reverted',
      server_now: '2026-08-24T15:31:00+08:00',
    });
    const resultCard = updated.parts[0]?.card;
    const response: AiOperationRevertResponse = {
      projection: resultCard?.data as AiOperationResultProjection,
      result_card: resultCard!,
      cache_scopes: ['food', 'ai_conversation'],
      server_now: '2026-08-24T15:31:00+08:00',
      replayed: false,
    };
    vi.spyOn(aiApi, 'revertAiOperation').mockResolvedValue(response);
    const replacements: unknown[] = [];
    const rendered = await renderWithQuery(
      <MessageBubble
        message={operationMessage()}
        user={testUser}
        onApprovalDecision={() => undefined}
        onResultCard={(card, messageId, partId) => replacements.push({ card, messageId, partId })}
      />,
    );

    await act(async () => {
      Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('button')).find((button) => button.textContent === '撤销')?.click();
    });
    await flushAsync();

    expect(replacements).toEqual([{ card: resultCard, messageId: 'message-operation-result', partId: 'operation-result-part' }]);
    expect(rendered.container.textContent).toContain('已撤销');
    rendered.unmount();
  });

  it('hydrates an already expired persisted card without calling the mutation', async () => {
    const apiSpy = vi.spyOn(aiApi, 'revertAiOperation');
    const rendered = await renderWithQuery(
      <MessageBubble
        message={operationMessage({
          server_now: '2026-08-24T16:00:00.001+08:00',
          revertible_until: '2026-08-24T16:00:00+08:00',
          revert_availability: 'expired',
        })}
        user={testUser}
        onApprovalDecision={() => undefined}
      />,
    );

    expect(rendered.container.textContent).toContain('撤销时间已过，可前往页面修改');
    expect(Array.from(rendered.container.querySelectorAll('button')).some((button) => button.textContent === '撤销')).toBe(false);
    expect(apiSpy).not.toHaveBeenCalled();
    rendered.unmount();
  });

  it('renders the post-approval explanation after the operation result card', async () => {
    const resolvedApproval = approval({
      status: 'approved',
      decision: 'approved',
      submitted_values: approval().initial_values,
    });
    const operationCard: AiResultCard = {
      id: 'operation-result-order-card',
      type: 'operation_result',
      title: '已更新收藏状态',
      data: {
        result_status: 'completed',
        operation_status: 'completed',
        execution_explanation: '已按你的确认执行。',
        actionSummary: '已按你的确认执行。',
        entities: [{ id: 'food-1', label: '板栗烧鸡', operation: '收藏' }],
      },
    } as AiResultCard;
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-operation-result-order',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '已按你的确认，将选中的“板栗烧鸡”（家庭厨房、自制家常菜）加入收藏。',
          content_type: 'parts',
          parts: [
            { id: 'approval-order', type: 'approval_request', approval: resolvedApproval },
            { id: 'operation-result-order', type: 'result_card', card: operationCard },
            {
              id: 'text-operation-summary',
              type: 'text',
              text: '已按你的确认，将选中的“板栗烧鸡”（家庭厨房、自制家常菜）加入收藏。',
            },
          ],
          run_id: 'run-operation-result-order',
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={testUser}
        onApprovalDecision={() => undefined}
      />,
    );

    const messageBody = rendered.container.querySelector<HTMLElement>('.ai-message-body') as HTMLElement;
    const operationCardElement = messageBody.querySelector<HTMLElement>('.ai-operation-result-card') as HTMLElement;
    const explanation = Array.from(messageBody.querySelectorAll<HTMLElement>('.ai-message-text-block'))
      .find((block) => block.textContent?.includes('将选中的')) as HTMLElement;
    expect(operationCardElement.compareDocumentPosition(explanation) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    rendered.unmount();
  });
});

describe('MessageBubble footer and media rendering', () => {
  it('hides assistant footer actions until the message finishes loading', async () => {
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-running',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '我正在整理建议。',
          content_type: 'parts',
          parts: [{ id: 'part-running', type: 'text', text: '我正在整理建议。' }],
          run_id: 'run-running',
          status: 'running',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={{ id: 'user-1', username: 'me', display_name: '我', avatar_seed: 'seed', avatar_image: null }}
        onApprovalDecision={() => undefined}
      />,
    );

    expect(rendered.container.querySelector('.ai-message-footer')).toBeNull();
    expect(rendered.container.querySelector('.ai-message-actions-bar')).toBeNull();
    rendered.unmount();
  });

  it('opens run debug from assistant footer when a run id is available', async () => {
    const onOpenRunDebug = vi.fn();
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-debug',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '已经整理好了。',
          content_type: 'parts',
          parts: [{ id: 'part-debug', type: 'text', text: '已经整理好了。' }],
          run_id: 'run-debug-1',
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={{ id: 'user-1', username: 'me', display_name: '我', avatar_seed: 'seed', avatar_image: null }}
        onApprovalDecision={() => undefined}
        onOpenRunDebug={onOpenRunDebug}
      />,
    );

    const button = rendered.container.querySelector<HTMLButtonElement>('[aria-label="查看调试信息"]');
    expect(button).not.toBeNull();
    await act(async () => {
      button?.click();
    });

    expect(onOpenRunDebug).toHaveBeenCalledWith('run-debug-1');
    rendered.unmount();
  });

  it('hides assistant footer actions while waiting for approval', async () => {
    const pendingApproval = approval({ id: 'approval-waiting-footer', status: 'pending' });
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-waiting-approval',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '请先确认这个计划。',
          content_type: 'parts',
          parts: [
            { id: 'part-text-waiting-approval', type: 'text', text: '请先确认这个计划。' },
            { id: 'part-approval-waiting', type: 'approval_request', approval: pendingApproval },
          ],
          run_id: 'run-waiting-approval',
          status: 'waiting_approval',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={{ id: 'user-1', username: 'me', display_name: '我', avatar_seed: 'seed', avatar_image: null }}
        onApprovalDecision={() => undefined}
      />,
    );

    expect(rendered.container.querySelector('.ai-message-footer')).toBeNull();
    expect(rendered.container.querySelector('.ai-message-actions-bar')).toBeNull();
    rendered.unmount();
  });

  it('hides assistant footer actions while waiting for human input', async () => {
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-waiting-human-input-footer',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '你想安排几天晚餐？',
          content_type: 'parts',
          parts: [
            { id: 'part-text-waiting-human-input', type: 'text', text: '你想安排几天晚餐？' },
            {
              id: 'part-human-input-waiting',
              type: 'human_input_request',
              status: 'pending',
              request: {
                id: 'human-input-waiting-footer',
                question: '你想安排几天晚餐？',
                inputMode: 'choice_or_text',
                options: [{ id: 'three-days', label: '三天' }],
                allowMultiple: false,
                required: true,
                reason: null,
                sourceSkills: ['meal_plan'],
                resumeHint: {},
              },
            },
          ],
          run_id: 'run-waiting-human-input',
          status: 'waiting_input',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={{ id: 'user-1', username: 'me', display_name: '我', avatar_seed: 'seed', avatar_image: null }}
        isLatestAssistant
        onApprovalDecision={() => undefined}
        onHumanInputResponse={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    expect(rendered.container.querySelector('.ai-message-footer')).toBeNull();
    expect(rendered.container.querySelector('.ai-message-actions-bar')).toBeNull();
    rendered.unmount();
  });

  it('shows assistant footer actions after the message is complete', async () => {
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-completed',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '建议今晚做番茄鸡蛋面。',
          content_type: 'parts',
          parts: [{ id: 'part-completed', type: 'text', text: '建议今晚做番茄鸡蛋面。' }],
          run_id: 'run-completed',
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={{ id: 'user-1', username: 'me', display_name: '我', avatar_seed: 'seed', avatar_image: null }}
        onApprovalDecision={() => undefined}
      />,
    );

    expect(rendered.container.querySelector('.ai-message-footer')).not.toBeNull();
    expect(rendered.container.querySelectorAll('.ai-message-action-btn')).toHaveLength(1);
    expect(rendered.container.querySelector('.ai-message-action-btn')?.getAttribute('aria-label')).toBe('复制回复');
    rendered.unmount();
  });

  it('hides assistant footer actions while the same run is still streaming', async () => {
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-completed-but-active-run',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '已创建白切鸡，接下来继续整理第二份菜谱。',
          content_type: 'parts',
          parts: [
            { id: 'part-completed-but-active-run', type: 'text', text: '已创建白切鸡，接下来继续整理第二份菜谱。' },
            {
              id: 'part-completed-draft',
              type: 'run_activity',
              activity: {
                id: 'event-completed-draft',
                run_id: 'run-still-streaming',
                type: 'tool',
                internal_code: 'recipe.create_draft',
                user_message: '生成「菜谱确认表单」',
                status: 'completed',
                created_at: '2026-05-30T00:00:01Z',
              },
            },
          ],
          run_id: 'run-still-streaming',
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={{ id: 'user-1', username: 'me', display_name: '我', avatar_seed: 'seed', avatar_image: null }}
        isAssistantResponseActive
        onApprovalDecision={() => undefined}
      />,
    );

    expect(rendered.container.querySelector('.ai-message-footer')).toBeNull();
    expect(rendered.container.querySelector('.ai-message-actions-bar')).toBeNull();
    rendered.unmount();
  });

  it('hides assistant footer actions while a run activity is still active', async () => {
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-active-run-event',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '接下来继续整理第二份菜谱。',
          content_type: 'parts',
          parts: [
            { id: 'part-active-run-event', type: 'text', text: '接下来继续整理第二份菜谱。' },
            {
              id: 'part-running-draft',
              type: 'run_activity',
              activity: {
                id: 'event-running-draft',
                run_id: 'run-active-event',
                type: 'tool',
                internal_code: 'recipe.create_draft',
                user_message: '生成「菜谱确认表单」',
                status: 'running',
                created_at: '2026-05-30T00:00:01Z',
              },
            },
          ],
          run_id: 'run-active-event',
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={{ id: 'user-1', username: 'me', display_name: '我', avatar_seed: 'seed', avatar_image: null }}
        onApprovalDecision={() => undefined}
      />,
    );

    expect(rendered.container.querySelector('.ai-message-footer')).toBeNull();
    expect(rendered.container.querySelector('.ai-message-actions-bar')).toBeNull();
    rendered.unmount();
  });

  it('renders image parts in message bubbles', async () => {
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-image',
          conversation_id: 'conversation-1',
          role: 'user',
          content: '上传了 1 张图片',
          content_type: 'parts',
          parts: [
            {
              id: 'part-image',
              type: 'image',
              image: {
                media_id: 'media-image-1',
                alt: '冰箱里的蔬菜',
                asset: {
                  id: 'media-image-1',
                  name: 'fridge.jpg',
                  url: '/media/family-1/fridge.jpg',
                  source: 'upload',
                  alt: '冰箱里的蔬菜',
                  variants: {
                    thumb: {
                      url: '/media/family-1/variants/media-image-1/thumb.webp',
                      width: 240,
                      height: 180,
                      content_type: 'image/webp',
                      byte_size: 1024,
                    },
                  },
                  created_at: '2026-05-30T00:00:00Z',
                },
              },
            },
          ],
          run_id: 'run-image',
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={{ id: 'user-1', username: 'me', display_name: '我', avatar_seed: 'seed', avatar_image: null }}
        onApprovalDecision={() => undefined}
      />,
    );

    const image = rendered.container.querySelector<HTMLImageElement>('.ai-message-image-grid img');
    expect(image?.alt).toBe('冰箱里的蔬菜');
    expect(image?.src).toContain('/media/family-1/variants/media-image-1/thumb.webp');
    rendered.unmount();
  });
});

describe('MessageBubble human input rendering', () => {
  it('renders cancelled human input without a submitted answer', async () => {
    const respond = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{ ...humanInputMessage({ status: 'cancelled' }), status: 'cancelled' }}
        user={testUser}
        isLatestAssistant
        onApprovalDecision={() => undefined}
        onHumanInputResponse={respond}
      />,
    );

    await vi.waitFor(() => {
      expect(rendered.container.textContent).toContain('这次处理已取消，回答未提交');
    });
    expect(rendered.container.textContent).not.toContain('回答已提交');
    expect(rendered.container.querySelector('.ai-human-input-answer-summary')).toBeNull();
    expect(
      Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-human-input-option'))
        .every((button) => button.disabled),
    ).toBe(true);
    expect(respond).not.toHaveBeenCalled();
    rendered.unmount();
  });

  it('submits a preset human input option directly and collapses with the answer summary', async () => {
    const respond = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(
      <MessageBubble
        message={humanInputMessage()}
        user={testUser}
        isLatestAssistant
        onApprovalDecision={() => undefined}
        onHumanInputResponse={respond}
      />,
    );

    expect(rendered.container.querySelector('.ai-approval-panel.is-expanded')).not.toBeNull();
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-human-input-option')?.click();
    });
    await flushAsync();

    expect(respond).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'message-human-input' }),
      expect.objectContaining({ id: 'human-input-1' }),
      { selected_option_ids: ['restock'], text: undefined },
    );
    expect(rendered.container.querySelector('.ai-approval-panel.is-human-input-resolved')).not.toBeNull();
    expect(rendered.container.querySelector('.ai-approval-body-wrapper')?.getAttribute('aria-hidden')).toBe('true');
    expect(rendered.container.textContent).toContain('已提交');
    expect(rendered.container.textContent).toContain('回答');
    expect(rendered.container.textContent).toContain('先补青椒库存后再做');

    await act(async () => {
      rendered.container.querySelector<HTMLElement>('.ai-approval-head')?.click();
    });
    expect(rendered.container.querySelector('.ai-approval-panel.is-expanded')).not.toBeNull();
    expect(rendered.container.querySelector('.ai-approval-body-wrapper')?.getAttribute('aria-hidden')).toBe('false');
    rendered.unmount();
  });

  it('marks a human input answer submitted before the response stream resolves', async () => {
    const respond = vi.fn(() => new Promise<void>(() => undefined));
    const rendered = await renderWithQuery(
      <MessageBubble
        message={humanInputMessage({
          id: 'human-input-part-pending-submit',
          request: {
            id: 'human-input-pending-submit',
            question: '你想安排几天晚餐？',
            inputMode: 'choice',
            options: [{ id: 'three-days', label: '三天' }],
            allowMultiple: false,
            required: true,
            reason: null,
            sourceSkills: ['meal_plan'],
            resumeHint: {},
          },
        })}
        user={testUser}
        isLatestAssistant
        onApprovalDecision={() => undefined}
        onHumanInputResponse={respond}
      />,
    );

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-human-input-option')?.click();
      await Promise.resolve();
    });

    expect(respond).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'message-human-input' }),
      expect.objectContaining({ id: 'human-input-pending-submit' }),
      { selected_option_ids: ['three-days'], text: undefined },
    );
    expect(rendered.container.querySelector('.ai-approval-panel.is-human-input-resolved')).not.toBeNull();
    expect(rendered.container.querySelector('.ai-approval-body-wrapper')?.getAttribute('aria-hidden')).toBe('true');
    expect(rendered.container.textContent).toContain('已提交');
    expect(rendered.container.textContent).toContain('三天');
    rendered.unmount();
  });

  it('renders persisted human input answers after reloading messages', async () => {
    const respond = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(
      <MessageBubble
        message={humanInputMessage({
          status: 'completed',
          responded_at: '2026-05-30T00:01:00Z',
          response: {
            selectedOptionIds: ['three-days'],
            text: '',
            summary: '三天',
          },
        })}
        user={testUser}
        isLatestAssistant
        onApprovalDecision={() => undefined}
        onHumanInputResponse={respond}
      />,
    );

    expect(rendered.container.querySelector('.ai-approval-panel.is-human-input-resolved')).not.toBeNull();
    expect(rendered.container.querySelector('.ai-approval-body-wrapper')?.getAttribute('aria-hidden')).toBe('true');
    expect(rendered.container.textContent).toContain('回答');
    expect(rendered.container.textContent).toContain('三天');
    expect(respond).not.toHaveBeenCalled();
    rendered.unmount();
  });

  it('shows manual input only after choosing the manual option', async () => {
    const respond = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(
      <MessageBubble
        message={humanInputMessage()}
        user={testUser}
        isLatestAssistant
        onApprovalDecision={() => undefined}
        onHumanInputResponse={respond}
      />,
    );

    expect(rendered.container.querySelector('.ai-human-input-manual-panel')).toBeNull();
    const options = rendered.container.querySelectorAll<HTMLButtonElement>('.ai-human-input-option');
    expect(options).toHaveLength(2);
    expect(options[1].textContent).toContain('手动输入');

    await act(async () => {
      options[1].click();
    });
    const textarea = rendered.container.querySelector<HTMLTextAreaElement>('.ai-human-input-manual-panel textarea.text-input') as HTMLTextAreaElement;
    expect(textarea).not.toBeNull();
    changeInputValue(textarea, '先把菜谱改成不需要青椒');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-human-input-submit')?.click();
    });
    await flushAsync();

    expect(respond).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'message-human-input' }),
      expect.objectContaining({ id: 'human-input-1' }),
      { selected_option_ids: [], text: '先把菜谱改成不需要青椒' },
    );
    expect(rendered.container.textContent).toContain('先把菜谱改成不需要青椒');
    rendered.unmount();
  });

  it('warns before replacing a drafted manual input with a preset option', async () => {
    const respond = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(
      <MessageBubble
        message={humanInputMessage()}
        user={testUser}
        isLatestAssistant
        onApprovalDecision={() => undefined}
        onHumanInputResponse={respond}
      />,
    );

    const options = rendered.container.querySelectorAll<HTMLButtonElement>('.ai-human-input-option');
    await act(async () => {
      options[1].click();
    });
    const textarea = rendered.container.querySelector<HTMLTextAreaElement>('.ai-human-input-manual-panel textarea.text-input') as HTMLTextAreaElement;
    changeInputValue(textarea, '我想先改菜谱');
    await act(async () => {
      options[0].click();
    });
    await flushAsync();

    expect(respond).not.toHaveBeenCalled();
    expect(rendered.container.textContent).toContain('手动输入还没提交');
    expect(textarea.value).toBe('我想先改菜谱');

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-human-input-switch-warning .solid-button')?.click();
    });
    await flushAsync();

    expect(respond).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'message-human-input' }),
      expect.objectContaining({ id: 'human-input-1' }),
      { selected_option_ids: ['restock'], text: undefined },
    );
    expect(rendered.container.textContent).toContain('先补青椒库存后再做');
    rendered.unmount();
  });
});

describe('MessageBubble run activity rendering', () => {
  it('keeps persisted cards in their durable order when historical run events hydrate', async () => {
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          ...operationMessage(),
          id: 'message-history-order',
          run_id: 'run-history-order',
          content: '先说明结果。\n\n结果之后还有补充。',
          parts: [
            { id: 'history-text-before', type: 'text', text: '先说明结果。' },
            { id: 'history-activity', type: 'run_activity', activity: {
              id: 'history-tool', run_id: 'run-history-order', type: 'tool', internal_code: 'food_profile.lookup',
              user_message: '调用「食物资料」', status: 'completed', created_at: '2026-08-24T15:29:59+08:00',
            } },
            operationMessage().parts[0],
            { id: 'history-text-after', type: 'text', text: '结果之后还有补充。' },
          ],
        }}
        user={testUser}
        onApprovalDecision={() => undefined}
      />,
    );

    const body = rendered.container.querySelector('.ai-message-body') as HTMLElement;
    const resultCard = body.querySelector('.ai-operation-result-card') as HTMLElement;
    const activity = body.querySelector('.ai-process-block') as HTMLElement;
    const trailingText = Array.from(body.querySelectorAll<HTMLElement>('.ai-message-text-block'))
      .find((block) => block.textContent?.includes('结果之后还有补充')) as HTMLElement;
    expect(activity.compareDocumentPosition(resultCard) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(resultCard.compareDocumentPosition(trailingText) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    rendered.unmount();
  });

  it('renders cancelled run activity separately from failure', async () => {
    const cancelledEvent: AiRunEvent = {
      id: 'event-user-cancel',
      run_id: 'run-user-cancel',
      type: 'cancel',
      internal_code: 'user_cancel',
      user_message: '已取消这次任务',
      status: 'cancelled',
      created_at: '2026-07-23T00:00:00Z',
    };
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-user-cancel',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '',
          content_type: 'parts',
          parts: [{ id: 'cancel-activity', type: 'run_activity', activity: cancelledEvent }],
          run_id: 'run-user-cancel',
          status: 'cancelled',
          metadata: {},
          created_at: '2026-07-23T00:00:00Z',
        }}
        user={testUser}
        onApprovalDecision={() => undefined}
      />,
    );

    const notice = rendered.container.querySelector<HTMLElement>('.ai-run-cancelled-notice');
    expect(notice?.textContent).toContain('已取消这次任务');
    expect(notice?.textContent).not.toContain('执行失败');
    expect(notice?.textContent).not.toContain('调用「');
    expect(notice?.classList.contains('status-cancelled')).toBe(true);
    expect(notice?.className).not.toContain('danger');
    expect(rendered.container.querySelector('.ai-process-block')).toBeNull();
    rendered.unmount();
  });

  it('keeps streamed content append-only when activity arrives between text parts', async () => {
    const updateApproval = approval({
      id: 'approval-ingredient-update',
      title: '确认更新食材档案',
      instruction: '确认后会更新当前家庭的食材档案。',
      approval_type: 'ingredient_profile.update',
      draft_schema_version: 'ingredient_profile_operation.v1',
      field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
      initial_values: {
        draft: {
          draftType: 'ingredient_profile',
          schemaVersion: 'ingredient_profile_operation.v1',
          operations: [{
            operationId: 'op-ing-update-1',
            action: 'update',
            targetId: 'ing-okra',
            payload: {
              name: '秋葵自动测0622010623',
              category: '蔬菜',
              default_unit: '根',
              default_storage: '常温',
              default_expiry_mode: 'none',
            },
          }],
        },
      },
      submitted_values: {},
    });
    const renderMessage = (parts: Parameters<typeof MessageBubble>[0]['message']['parts']) => (
      <MessageBubble
        message={{
          id: 'message-append-only',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: parts.filter((part) => part.type === 'text').map((part) => part.text).filter(Boolean).join('\n\n'),
          content_type: 'parts',
          parts,
          run_id: 'run-append-only',
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={testUser}
        isLatestAssistant
        onApprovalDecision={() => undefined}
        onHumanInputResponse={vi.fn().mockResolvedValue(undefined)}
      />
    );
    const parts = {
      firstText: { id: 'text-before-tool', type: 'text' as const, text: '我先看一下当前食材。' },
      secondText: { id: 'text-after-tool', type: 'text' as const, text: '已经查到同名食材，继续生成确认草稿。' },
      approval: { id: 'approval-part', type: 'approval_request' as const, approval: updateApproval },
    };
    const events = {
      lookup: {
        id: 'progress-lookup',
        run_id: 'run-append-only',
        type: 'tool',
        internal_code: 'ingredient_profile.lookup',
        user_message: '调用「食材资料」',
        status: 'completed',
        created_at: '2026-05-30T00:00:01Z',
      } as const,
      draft: {
        id: 'progress-draft',
        run_id: 'run-append-only',
        type: 'tool',
        internal_code: 'ingredient_profile.create_draft',
        user_message: '生成「食材档案确认表单」',
        status: 'completed',
        created_at: '2026-05-30T00:00:02Z',
      } as const,
    };
    const rendered = await renderWithQuery(
      renderMessage([parts.firstText]),
    );

    await flushAsync();
    await rendered.rerender(renderMessage([parts.firstText, { id: 'activity-lookup', type: 'run_activity', activity: events.lookup }]));
    await flushAsync();
    await rendered.rerender(renderMessage([parts.firstText, { id: 'activity-lookup', type: 'run_activity', activity: events.lookup }, parts.secondText]));
    await flushAsync();
    await rendered.rerender(renderMessage([
      parts.firstText,
      { id: 'activity-lookup', type: 'run_activity', activity: events.lookup },
      parts.secondText,
      { id: 'activity-draft', type: 'run_activity', activity: events.draft },
      parts.approval,
    ]));
    await flushAsync();
    const messageBody = rendered.container.querySelector('.ai-message-body') as HTMLElement;
    await vi.waitFor(() => {
      expect(Array.from(messageBody.querySelectorAll('h3')).some((title) => title.textContent === '确认更新食材信息')).toBe(true);
    });
    const textBlocks = Array.from(messageBody.querySelectorAll<HTMLElement>('.ai-message-text-block'));
    const processBlocks = Array.from(messageBody.querySelectorAll<HTMLElement>('.ai-process-block'));
    const approvalTitle = Array.from(messageBody.querySelectorAll('h3')).find((title) => title.textContent === '确认更新食材信息') as HTMLElement;
    const approvalPanel = approvalTitle.closest('.ai-approval-panel') as HTMLElement;
    // Leading text stays outside; the intermediate narration between lookup and draft folds into one unified process block.
    expect(textBlocks).toHaveLength(1);
    expect(processBlocks).toHaveLength(1);
    expect(textBlocks[0]?.textContent).toContain('我先看一下当前食材。');
    expect(textBlocks[0]?.compareDocumentPosition(processBlocks[0] as HTMLElement) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(processBlocks[0]?.compareDocumentPosition(approvalPanel) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    const toggle = processBlocks[0]?.querySelector<HTMLButtonElement>('.ai-process-toggle') as HTMLButtonElement;
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    await act(async () => {
      toggle.click();
    });
    await flushAsync();
    const steps = Array.from(processBlocks[0]?.querySelectorAll<HTMLElement>('.ai-process-body .ai-process-step') ?? []);
    expect(steps).toHaveLength(3);
    expect(steps[0]?.textContent).toContain('调用「食材资料」');
    expect(steps[1]?.className).toContain('kind-narration');
    expect(steps[1]?.textContent).toContain('已经查到同名食材');
    expect(steps[2]?.textContent).toContain('生成「食材档案确认表单」');
    expect(steps[0]?.compareDocumentPosition(steps[1] as HTMLElement) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(steps[1]?.compareDocumentPosition(steps[2] as HTMLElement) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    rendered.unmount();
  });

  it('deduplicates script and tool activity status updates', async () => {
    const scriptRunning = {
      id: 'script-running',
      run_id: 'run-dedup',
      type: 'script',
      internal_code: 'script.lint_recipe_draft',
      user_message: '调用脚本「lint_recipe_draft」',
      status: 'running',
      created_at: '2026-05-30T00:00:01Z',
    } as const;
    const scriptCompleted = {
      ...scriptRunning,
      user_message: '脚本「lint_recipe_draft」执行完成',
      status: 'completed',
      created_at: '2026-05-30T00:00:02Z',
    } as const;
    const toolRunning = {
      id: 'tool-running',
      run_id: 'run-dedup',
      type: 'tool',
      internal_code: 'inventory.read_available_items',
      user_message: '调用「可用库存」',
      status: 'running',
      created_at: '2026-05-30T00:00:03Z',
    } as const;
    const toolCompleted = {
      ...toolRunning,
      user_message: '调用「可用库存」执行完成',
      status: 'completed',
      created_at: '2026-05-30T00:00:04Z',
    } as const;
    const renderMessage = (parts: Parameters<typeof MessageBubble>[0]['message']['parts']) => (
      <MessageBubble
        message={{
          id: 'message-dedup',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '我会先检查菜谱草稿。',
          content_type: 'parts',
          parts,
          run_id: 'run-dedup',
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={testUser}
        onApprovalDecision={() => undefined}
      />
    );
    const rendered = await renderWithQuery(
      renderMessage([
        { id: 'script-running-part', type: 'run_activity', activity: scriptRunning },
        { id: 'script-completed-part', type: 'run_activity', activity: scriptCompleted },
        { id: 'tool-running-part', type: 'run_activity', activity: toolRunning },
        { id: 'tool-completed-part', type: 'run_activity', activity: toolCompleted },
      ]),
    );
    await flushAsync();
    const toggle = rendered.container.querySelector<HTMLButtonElement>('.ai-process-toggle') as HTMLButtonElement;
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(toggle.textContent).toContain('已完成 2 步处理');
    await act(async () => {
      toggle.click();
    });
    let activityRows = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-process-body .ai-process-step'));
    expect(activityRows.map((row) => row.textContent)).toEqual(['自动处理已完成', '已完成：调用「可用库存」']);
    expect(rendered.container.textContent).not.toContain('执行完成');

    await rendered.rerender(renderMessage([
      { id: 'dedup-text', type: 'text', text: '我会先检查菜谱草稿。' },
      { id: 'script-completed-part', type: 'run_activity', activity: scriptCompleted },
      { id: 'tool-completed-part', type: 'run_activity', activity: toolCompleted },
    ]));
    await flushAsync();
    const rerenderedToggle = rendered.container.querySelector<HTMLButtonElement>('.ai-process-toggle') as HTMLButtonElement;
    if (rerenderedToggle.getAttribute('aria-expanded') === 'false') {
      await act(async () => {
        rerenderedToggle.click();
      });
    }
    activityRows = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-process-body .ai-process-step'));
    expect(activityRows.map((row) => row.textContent)).toEqual(['自动处理已完成', '已完成：调用「可用库存」']);
    expect(rendered.container.textContent).not.toContain('执行完成');
    rendered.unmount();
  });

  it('keeps repeated non-draft tool calls visible when they are different events', async () => {
    const firstLookup = {
      id: 'food-lookup-first',
      run_id: 'run-repeated-food-lookup',
      type: 'tool',
      internal_code: 'food.search',
      user_message: '调用「食物资料」',
      status: 'completed',
      created_at: '2026-05-30T00:00:01Z',
    } as const;
    const secondLookup = {
      ...firstLookup,
      id: 'food-lookup-second',
      created_at: '2026-05-30T00:00:02Z',
    } as const;
    const thirdLookup = {
      ...firstLookup,
      id: 'food-lookup-third',
      created_at: '2026-05-30T00:00:03Z',
    } as const;
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-repeated-food-lookup',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '',
          content_type: 'parts',
          parts: [
            { id: 'activity-food-lookup-first', type: 'run_activity', activity: firstLookup },
            { id: 'activity-food-lookup-second', type: 'run_activity', activity: secondLookup },
            { id: 'activity-food-lookup-third', type: 'run_activity', activity: thirdLookup },
          ],
          run_id: 'run-repeated-food-lookup',
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={testUser}
        onApprovalDecision={() => undefined}
      />,
    );
    await flushAsync();
    const toggle = rendered.container.querySelector<HTMLButtonElement>('.ai-process-toggle') as HTMLButtonElement;
    expect(toggle.textContent).toContain('已完成 3 步处理');
    await act(async () => {
      toggle.click();
    });
    const activityRows = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-process-body .ai-process-step'));
    expect(activityRows.map((row) => row.textContent)).toEqual(['已完成：调用「食物资料」', '已完成：调用「食物资料」', '已完成：调用「食物资料」']);
    rendered.unmount();
  });

  it('marks running tool activity rows as active and auto-collapses when completed', async () => {
    const toolRunning: AiRunEvent = {
      id: 'tool-running-active',
      run_id: 'run-active-tool',
      type: 'tool',
      internal_code: 'recipe.create_draft',
      user_message: '生成「菜谱确认表单」',
      status: 'running',
      created_at: '2026-05-30T00:00:03Z',
    };
    const renderMessage = (activity = toolRunning) => (
      <MessageBubble
        message={{
          id: 'message-active-tool',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '',
          content_type: 'parts',
          parts: [{ id: 'tool-running-active-part', type: 'run_activity', activity }],
          run_id: 'run-active-tool',
          status: activity.status === 'running' ? 'running' : 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={testUser}
        onApprovalDecision={() => undefined}
      />
    );
    const rendered = await renderWithQuery(renderMessage());
    await flushAsync();
    let row = rendered.container.querySelector<HTMLElement>('.ai-process-step');
    expect(row?.className).toContain('is-active');
    expect(row?.className).toContain('kind-draft');

    await rendered.rerender(renderMessage({ ...toolRunning, status: 'completed', created_at: '2026-05-30T00:00:04Z' }));
    await flushAsync();
    const toggle = rendered.container.querySelector<HTMLButtonElement>('.ai-process-toggle') as HTMLButtonElement;
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    await act(async () => {
      toggle.click();
    });
    row = rendered.container.querySelector<HTMLElement>('.ai-process-step');
    expect(row?.className).not.toContain('is-active');
    rendered.unmount();
  });

  it('keeps repeated draft tool calls visible when they are different events', async () => {
    const firstDraft = {
      id: 'draft-tool-first',
      run_id: 'run-repeated-draft',
      type: 'tool',
      internal_code: 'recipe.create_draft',
      user_message: '生成「菜谱确认表单」',
      status: 'completed',
      created_at: '2026-05-30T00:00:01Z',
    } as const;
    const secondDraft = {
      ...firstDraft,
      id: 'draft-tool-second',
      created_at: '2026-05-30T00:01:01Z',
    } as const;
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-repeated-draft',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '',
          content_type: 'parts',
          parts: [
            { id: 'activity-first-draft', type: 'run_activity', activity: firstDraft },
            { id: 'activity-second-draft', type: 'run_activity', activity: secondDraft },
          ],
          run_id: 'run-repeated-draft',
          status: 'waiting_approval',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={testUser}
        onApprovalDecision={() => undefined}
      />,
    );
    await flushAsync();
    const toggle = rendered.container.querySelector<HTMLButtonElement>('.ai-process-toggle') as HTMLButtonElement;
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    await act(async () => {
      toggle.click();
    });
    const activityRows = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-process-body .ai-process-step'));
    expect(activityRows.map((row) => row.textContent)).toEqual(['已生成「菜谱确认表单」', '已生成「菜谱确认表单」']);
    rendered.unmount();
  });

  it('renders mid-run steer notices inline without wrench icons and tags steered user messages', async () => {
    const steerEvent: AiRunEvent = {
      id: 'evt-steer-inline',
      run_id: 'run-steer',
      type: 'steer',
      internal_code: 'run.steer_consumed',
      user_message: '已接收 1 条补充说明，正在按最新要求继续',
      status: 'completed',
      created_at: '2026-12-04T00:00:01Z',
      payload: {
        count: 1,
        steers: [{ content: '不要放香菜，加一道清汤' }],
      },
    };
    const rendered = await renderWithQuery(
      <>
        <MessageBubble
          message={{
            id: 'user-steer-msg',
            conversation_id: 'conversation-1',
            role: 'user',
            content: '不要放香菜，加一道清汤',
            content_type: 'parts',
            parts: [{ id: 'user-steer-text', type: 'text', text: '不要放香菜，加一道清汤' }],
            run_id: null,
            status: 'completed',
            metadata: { steer: true, steerRunId: 'run-steer' },
            created_at: '2026-12-04T00:00:00Z',
          }}
          user={testUser}
          onApprovalDecision={() => undefined}
        />
        <MessageBubble
          message={{
            id: 'assistant-steer-msg',
            conversation_id: 'conversation-1',
            role: 'assistant',
            content: '好的，已调整为不放香菜并加上紫菜蛋花汤。',
            content_type: 'parts',
            parts: [
              { id: 'part-reasoning', type: 'reasoning', text: '先查看当前库存。', status: 'done', duration_ms: 1400 },
              {
                id: 'part-tool',
                type: 'run_activity',
                activity: {
                  id: 'evt-inv',
                  run_id: 'run-steer',
                  type: 'tool',
                  internal_code: 'inventory.read_available_items',
                  user_message: '调用「可用库存」',
                  status: 'completed',
                  created_at: '2026-12-04T00:00:00Z',
                },
              },
              { id: 'part-steer', type: 'run_activity', activity: steerEvent },
              { id: 'part-final-text', type: 'text', text: '好的，已调整为不放香菜并加上紫菜蛋花汤。' },
            ],
            run_id: 'run-steer',
            status: 'completed',
            metadata: {},
            created_at: '2026-12-04T00:00:02Z',
          }}
          user={testUser}
          onApprovalDecision={() => undefined}
        />
      </>,
    );
    await flushAsync();

    expect(rendered.container.querySelector('.ai-message-steer-tag')?.textContent).toBe('运行中补充');
    const processToggle = rendered.container.querySelector<HTMLButtonElement>('.ai-process-toggle');
    expect(processToggle?.textContent).toContain('已思考 1.4 秒 · 完成 1 步处理');
    const steerNotice = rendered.container.querySelector<HTMLElement>('.ai-steer-notice');
    expect(steerNotice?.textContent).toContain('已采纳运行中补充');
    expect(steerNotice?.textContent).toContain('「不要放香菜，加一道清汤」');
    expect(steerNotice?.textContent).not.toContain('已完成：');
    expect(steerNotice?.querySelector('.icon-tool')).toBeNull();
    rendered.unmount();
  });
});

describe('MessageBubble approval gating', () => {
  it('enables the first streamed approval immediately without a generic waiting hint', async () => {
    const firstApproval = mealPlanApproval();
    const secondApproval = shoppingApproval({ id: 'approval-shopping', draft_id: 'draft-shopping' });
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-running-approvals',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '',
          content_type: 'parts',
          parts: [
            { id: 'approval-part-meal', type: 'approval_request', approval: firstApproval },
            { id: 'approval-part-shopping', type: 'approval_request', approval: secondApproval },
          ],
          run_id: 'run-running-approvals',
          status: 'running',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={testUser}
        isLatestAssistant
        onApprovalDecision={vi.fn()}
      />,
    );
    await flushAsync();
    expect(rendered.container.textContent).toContain('确认创建餐食计划');
    expect(rendered.container.textContent).toContain('确认创建采购清单');
    expect(rendered.container.textContent).toContain('草稿生成中，完成后即可确认…');
    expect(rendered.container.textContent).not.toContain('AI 还在整理后续草稿');
    expect(rendered.container.textContent).not.toContain('这个草稿还不能确认，请稍后再试。');
    expect(rendered.container.textContent).toContain('请先完成上一个草稿的确认，再处理这一项。');
    expect(rendered.container.querySelectorAll('.ai-approval-actions .solid-button')).toHaveLength(0);
    rendered.unmount();
  });

  it('only enables the first pending approval when the assistant is waiting for approval', async () => {
    const firstApproval = mealPlanApproval();
    const secondApproval = shoppingApproval({ id: 'approval-shopping', draft_id: 'draft-shopping' });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-waiting-approvals',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '',
          content_type: 'parts',
          parts: [
            { id: 'approval-part-meal', type: 'approval_request', approval: firstApproval },
            { id: 'approval-part-shopping', type: 'approval_request', approval: secondApproval },
          ],
          run_id: 'run-waiting-approvals',
          status: 'waiting_approval',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={testUser}
        isLatestAssistant
        onApprovalDecision={decideSpy}
      />,
    );
    await flushAsync();
    expect(rendered.container.textContent).toContain('请先完成上一个草稿的确认，再处理这一项。');
    const submitButtons = rendered.container.querySelectorAll<HTMLButtonElement>('.ai-approval-actions .solid-button');
    expect(submitButtons).toHaveLength(1);
    await act(async () => {
      submitButtons[0]?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledTimes(1);
    expect(decideSpy.mock.calls[0]?.[0].id).toBe(firstApproval.id);
    rendered.unmount();
  });

  it('renders a queue stepper bar, collapses locked queued approvals, and auto-expands the next approval when active completes', async () => {
    const firstApproval = mealPlanApproval({ id: 'approval-q-1', draft_id: 'draft-q-1' });
    const secondApproval = shoppingApproval({ id: 'approval-q-2', draft_id: 'draft-q-2' });
    const thirdApproval = shoppingApproval({ id: 'approval-q-3', draft_id: 'draft-q-3', title: '确认补充调料清单' });

    const makeMessage = (statuses: Array<'pending' | 'approved'>): AiMessage => ({
      id: 'message-queue-approvals',
      conversation_id: 'conversation-1',
      role: 'assistant',
      content: '',
      content_type: 'parts',
      parts: [
        { id: 'part-q-1', type: 'approval_request', approval: { ...firstApproval, status: statuses[0] } },
        { id: 'part-q-2', type: 'approval_request', approval: { ...secondApproval, status: statuses[1] } },
        { id: 'part-q-3', type: 'approval_request', approval: { ...thirdApproval, status: statuses[2] } },
      ],
      run_id: 'run-queue-approvals',
      status: statuses.includes('pending') ? 'waiting_approval' : 'completed',
      metadata: {},
      created_at: '2026-05-30T00:00:00Z',
    });

    const rendered = await renderWithQuery(
      <MessageBubble
        message={makeMessage(['pending', 'pending', 'pending'])}
        user={testUser}
        isLatestAssistant
        onApprovalDecision={vi.fn()}
      />,
    );
    await flushAsync();

    // Queue stepper bar renders above the approvals
    const queueBar = rendered.container.querySelector('.ai-approval-queue-bar');
    expect(queueBar?.textContent).toContain('共 3 项待确认 · 当前第 1 项');
    expect(rendered.container.querySelectorAll('.ai-approval-queue-step')).toHaveLength(3);
    expect(rendered.container.querySelectorAll('.ai-approval-queue-step.is-active')).toHaveLength(1);

    // Only #1 is expanded; #2 and #3 start collapsed & queued-locked
    const panels = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-approval-panel'));
    expect(panels).toHaveLength(3);
    expect(panels[0]?.classList.contains('is-expanded')).toBe(true);
    expect(panels[1]?.classList.contains('is-collapsed')).toBe(true);
    expect(panels[1]?.classList.contains('is-queued-locked')).toBe(true);
    expect(panels[1]?.textContent).toContain('排队中');
    expect(panels[2]?.classList.contains('is-collapsed')).toBe(true);
    expect(panels[2]?.classList.contains('is-queued-locked')).toBe(true);

    // Advance queue: #1 becomes approved -> #1 collapses, #2 auto-expands into focus, #3 stays collapsed
    await rendered.rerender(
      <MessageBubble
        message={makeMessage(['approved', 'pending', 'pending'])}
        user={testUser}
        isLatestAssistant
        onApprovalDecision={vi.fn()}
      />,
    );
    await flushAsync();

    expect(rendered.container.querySelector('.ai-approval-queue-bar')?.textContent).toContain('已处理 1/3 · 当前第 2 项');
    const updatedPanels = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-approval-panel'));
    expect(updatedPanels[0]?.classList.contains('is-collapsed')).toBe(true);
    expect(updatedPanels[1]?.classList.contains('is-expanded')).toBe(true);
    expect(updatedPanels[1]?.classList.contains('is-queued-locked')).toBe(false);
    expect(updatedPanels[2]?.classList.contains('is-collapsed')).toBe(true);
    expect(updatedPanels[2]?.classList.contains('is-queued-locked')).toBe(true);

    // Complete all -> queue bar disappears cleanly
    await rendered.rerender(
      <MessageBubble
        message={makeMessage(['approved', 'approved', 'approved'])}
        user={testUser}
        isLatestAssistant
        onApprovalDecision={vi.fn()}
      />,
    );
    await flushAsync();
    expect(rendered.container.querySelector('.ai-approval-queue-bar')).toBeNull();
    rendered.unmount();
  });

  it('keeps approval actions locked while the same run is still the active stream', async () => {
    const pending = approval({ run_id: 'run-waiting-approval' });
    const message: AiMessage = {
      id: 'message-waiting-approval',
      conversation_id: 'conversation-1',
      role: 'assistant',
      content: '',
      content_type: 'parts',
      parts: [{ id: 'approval-part', type: 'approval_request', approval: pending }],
      run_id: 'run-waiting-approval',
      status: 'waiting_approval',
      metadata: {},
      created_at: '2026-05-30T00:00:00Z',
    };
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(
      <MessageBubble
        message={message}
        user={testUser}
        isLatestAssistant
        activeStreamRunId="run-waiting-approval"
        onApprovalDecision={decideSpy}
      />,
    );
    await flushAsync();

    expect(rendered.container.textContent).toContain('草稿生成中，完成后即可确认…');
    expect(rendered.container.querySelector('.ai-approval-actions .solid-button')).toBeNull();

    await rendered.rerender(
      <MessageBubble
        message={message}
        user={testUser}
        isLatestAssistant
        activeStreamRunId={null}
        onApprovalDecision={decideSpy}
      />,
    );
    await flushAsync();

    expect(rendered.container.textContent).not.toContain('确认入口正在准备，稍后即可确认。');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledTimes(1);
    rendered.unmount();
  });

  it('keeps the current approval in submitting state while its resume stream is active', async () => {
    const pending = approval({ run_id: 'run-waiting-approval' });
    const decideSpy = vi.fn(() => new Promise<void>(() => undefined));
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-waiting-approval',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '',
          content_type: 'parts',
          parts: [{ id: 'approval-part', type: 'approval_request', approval: pending }],
          run_id: 'run-waiting-approval',
          status: 'waiting_approval',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={testUser}
        isLatestAssistant
        activeStreamRunId="run-waiting-approval"
        submittingApprovalId="approval-1"
        onApprovalDecision={decideSpy}
      />,
    );
    await flushAsync();

    expect(rendered.container.textContent).not.toContain('确认入口正在准备，稍后即可确认。');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
      await Promise.resolve();
    });
    await flushAsync();

    expect(rendered.container.textContent).toContain('正在提交…');
    expect(rendered.container.textContent).not.toContain('确认入口正在准备，稍后即可确认。');
    expect(decideSpy).toHaveBeenCalledTimes(1);
    rendered.unmount();
  });
});

describe('MessageBubble error recovery rendering', () => {
  it('renders upgrade error_recovery parts as non-editable guidance', async () => {
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-upgrade',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '',
          content_type: 'parts',
          parts: [{
            id: 'upgrade-part',
            type: 'error_recovery',
            status: 'blocked',
            text: '当前应用版本不支持新的做菜确认，请刷新并更新后继续。原草稿仍会安全保留。',
          }],
          run_id: 'run-upgrade',
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={testUser}
        isLatestAssistant
        onApprovalDecision={() => undefined}
      />,
    );
    await flushAsync();

    expect(rendered.container.textContent).toContain('需要更新后继续');
    expect(rendered.container.textContent).toContain('当前应用版本不支持新的做菜确认');
    expect(rendered.container.querySelector('.ai-approval-actions')).toBeNull();
    rendered.unmount();
  });

  it('renders plan_progress parts with step statuses and completion count', async () => {
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-plan-progress',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '',
          content_type: 'parts',
          parts: [{
            id: 'plan:run-plan-1',
            type: 'plan_progress',
            plan: {
              title: '本周菜单与采购规划',
              completedCount: 1,
              totalCount: 2,
              updatedAt: '2026-12-03T12:00:00Z',
              steps: [
                { id: 'step-1', label: '检查当前冰箱库存', status: 'completed', detail: '可用库存 12 项' },
                { id: 'step-2', label: '生成菜单与缺料清单', status: 'in_progress', detail: null },
              ],
            },
          }],
          run_id: 'run-plan-1',
          status: 'running',
          metadata: {},
          created_at: '2026-12-03T12:00:00Z',
        }}
        user={testUser}
        isLatestAssistant
        onApprovalDecision={() => undefined}
      />,
    );
    await flushAsync();

    expect(rendered.container.querySelector('.ai-plan-progress')).not.toBeNull();
    expect(rendered.container.textContent).toContain('本周菜单与采购规划');
    expect(rendered.container.textContent).toContain('已完成 1/2');
    expect(rendered.container.textContent).toContain('检查当前冰箱库存');
    expect(rendered.container.textContent).toContain('可用库存 12 项');
    expect(rendered.container.textContent).toContain('生成菜单与缺料清单');
    rendered.unmount();
  });

  it('collapses settled PlanProgressCard by default and toggles on click', async () => {
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-plan-done',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '',
          content_type: 'parts',
          parts: [{
            id: 'plan:run-plan-done',
            type: 'plan_progress',
            plan: {
              title: '本周规划',
              completedCount: 2,
              totalCount: 2,
              updatedAt: '2026-12-03T12:00:00Z',
              steps: [
                { id: 'step-1', label: '核对库存', status: 'completed', detail: null },
                { id: 'step-2', label: '生成菜单', status: 'completed', detail: null },
              ],
            },
          }],
          run_id: 'run-plan-done',
          status: 'completed',
          metadata: {},
          created_at: '2026-12-03T12:00:00Z',
        }}
        user={testUser}
        onApprovalDecision={() => undefined}
      />,
    );
    await flushAsync();

    const toggle = rendered.container.querySelector<HTMLButtonElement>('.ai-plan-progress-toggle');
    expect(toggle?.getAttribute('aria-expanded')).toBe('false');
    expect(rendered.container.querySelector('.ai-plan-progress-list')).toBeNull();

    await act(async () => {
      toggle?.click();
    });
    expect(toggle?.getAttribute('aria-expanded')).toBe('true');
    expect(rendered.container.querySelector('.ai-plan-progress-list')?.textContent).toContain('核对库存');
    rendered.unmount();
  });

  it('keeps fenced code blocks with blank lines intact and renders GFM tables inside scroll wrapper', async () => {
    await import('./MarkdownMessage');
    const markdownText = [
      '```python',
      'def cook():',
      '',
      '    return "done"',
      '```',
      '',
      '| 食材 | 数量 |',
      '| --- | ---: |',
      '| 番茄 | 2 个 |',
      '| 鸡蛋 | 3 个 |',
    ].join('\n');

    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-md-code-table',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: markdownText,
          content_type: 'parts',
          parts: [{ id: 'part-md-1', type: 'text', text: markdownText }],
          run_id: 'run-md-1',
          status: 'completed',
          metadata: {},
          created_at: '2026-12-03T12:00:00Z',
        }}
        user={testUser}
        onApprovalDecision={() => undefined}
      />,
    );
    await flushAsync();
    await flushAsync();

    const codeBlocks = rendered.container.querySelectorAll('.ai-code-block-container');
    expect(codeBlocks).toHaveLength(1);
    expect(codeBlocks[0]?.textContent).toContain('def cook():');
    expect(codeBlocks[0]?.textContent).toContain('return "done"');

    const tableWrap = rendered.container.querySelector('.ai-markdown-table-wrap');
    expect(tableWrap).not.toBeNull();
    const headers = Array.from(tableWrap?.querySelectorAll('th') ?? []).map((th) => th.textContent);
    const cells = Array.from(tableWrap?.querySelectorAll('td') ?? []).map((td) => td.textContent);
    expect(headers).toEqual(['食材', '数量']);
    expect(cells).toEqual(['番茄', '2 个', '鸡蛋', '3 个']);
    rendered.unmount();
  });

  it('merges adjacent image parts into a single AiMessageImageGrid', async () => {
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-multi-img',
          conversation_id: 'conversation-1',
          role: 'user',
          content: '上传两张图',
          content_type: 'parts',
          parts: [
            { id: 'img-1', type: 'image', image: { media_id: 'm1', asset: { id: 'm1', name: 'img1.jpg', source: 'upload', url: '/img1.jpg', alt: '图一', created_at: '2026-12-03T12:00:00Z' }, alt: '图一' } },
            { id: 'img-2', type: 'image', image: { media_id: 'm2', asset: { id: 'm2', name: 'img2.jpg', source: 'upload', url: '/img2.jpg', alt: '图二', created_at: '2026-12-03T12:00:00Z' }, alt: '图二' } },
          ],
          status: 'completed',
          metadata: {},
          created_at: '2026-12-03T12:00:00Z',
        }}
        user={testUser}
        onApprovalDecision={() => undefined}
      />,
    );
    await flushAsync();

    expect(rendered.container.querySelectorAll('.ai-message-image-grid')).toHaveLength(1);
    expect(rendered.container.querySelectorAll('.ai-message-image-grid img')).toHaveLength(2);
    const firstThumb = rendered.container.querySelector<HTMLButtonElement>('.ai-message-image-link');
    expect(firstThumb).not.toBeNull();
    firstThumb?.click();
    await flushAsync();
    const lightbox = document.querySelector<HTMLElement>('.ai-image-lightbox-card');
    expect(lightbox).not.toBeNull();
    lightbox?.querySelector<HTMLButtonElement>('.ai-image-lightbox-close')?.click();
    await flushAsync();
    expect(document.querySelector('.ai-image-lightbox-card')).toBeNull();
    rendered.unmount();
  });

  it('preserves multiple consecutive skill entries when adjacent run_activity parts are grouped', async () => {
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-multi-skill',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '已综合整理计划与购物清单。',
          content_type: 'parts',
          parts: [
            {
              id: 'act-1',
              type: 'run_activity',
              activity: {
                id: 'evt-skill-1',
                run_id: 'run-multi',
                type: 'skill',
                internal_code: 'meal_plan',
                user_message: '餐食计划',
                status: 'completed',
                created_at: '2026-12-03T12:00:00Z',
              },
            },
            {
              id: 'act-2',
              type: 'run_activity',
              activity: {
                id: 'evt-skill-2',
                run_id: 'run-multi',
                type: 'skill',
                internal_code: 'shopping_list',
                user_message: '购物清单',
                status: 'completed',
                created_at: '2026-12-03T12:00:01Z',
              },
            },
            { id: 'txt-1', type: 'text', text: '已综合整理计划与购物清单。' },
          ],
          run_id: 'run-multi',
          status: 'completed',
          metadata: {},
          created_at: '2026-12-03T12:00:02Z',
        }}
        user={testUser}
        onApprovalDecision={() => undefined}
      />,
    );
    await flushAsync();

    const toggle = rendered.container.querySelector<HTMLButtonElement>('.ai-process-toggle') as HTMLButtonElement;
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    await act(async () => {
      toggle.click();
    });
    const rows = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-process-step')).map((row) => row.textContent);
    expect(rows.some((text) => text?.includes('餐食计划'))).toBe(true);
    expect(rows.some((text) => text?.includes('购物清单'))).toBe(true);
    rendered.unmount();
  });
});

describe('MessageBubble status strip and in-place retry', () => {
  it('renders failed and cancelled status strips with retry action only on the latest persisted assistant message', async () => {
    const onRetryRun = vi.fn();
    const failedRendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'assistant-failed-1',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: 'AI 处理失败：服务超时',
          content_type: 'parts',
          parts: [{ id: 'txt-fail', type: 'text', text: 'AI 处理失败：服务超时' }],
          run_id: 'run-failed-1',
          status: 'failed',
          metadata: {},
          created_at: '2026-12-04T00:00:00Z',
        }}
        user={testUser}
        isLatestAssistant
        onApprovalDecision={() => undefined}
        onRetryRun={onRetryRun}
      />,
    );
    await flushAsync();

    const strip = failedRendered.container.querySelector<HTMLElement>('.ai-message-status-strip');
    expect(strip?.className).toContain('tone-failed');
    expect(strip?.textContent).toContain('本次生成未完成');
    const retryBtn = strip?.querySelector<HTMLButtonElement>('.ai-message-retry-btn') as HTMLButtonElement;
    expect(retryBtn.textContent).toContain('重试');
    expect(retryBtn.disabled).toBe(false);
    await act(async () => {
      retryBtn.click();
    });
    expect(onRetryRun).toHaveBeenCalledWith('run-failed-1');
    failedRendered.unmount();

    const cancelledRendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'assistant-cancelled-1',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '',
          content_type: 'parts',
          parts: [
            {
              id: 'cancel-part',
              type: 'run_activity',
              activity: {
                id: 'evt-cancel',
                run_id: 'run-cancelled-1',
                type: 'cancel',
                internal_code: 'user_cancel',
                user_message: '已取消这次任务',
                status: 'cancelled',
                created_at: '2026-12-04T00:00:00Z',
              },
            },
          ],
          run_id: 'run-cancelled-1',
          status: 'cancelled',
          metadata: {},
          created_at: '2026-12-04T00:00:00Z',
        }}
        user={testUser}
        isLatestAssistant
        isRetryingRun
        onApprovalDecision={() => undefined}
        onRetryRun={onRetryRun}
      />,
    );
    await flushAsync();
    const cancelStrip = cancelledRendered.container.querySelector<HTMLElement>('.ai-message-status-strip');
    expect(cancelStrip?.className).toContain('tone-cancelled');
    expect(cancelStrip?.textContent).toContain('可以随时重试这次请求');
    const cancelBtn = cancelStrip?.querySelector<HTMLButtonElement>('.ai-message-retry-btn') as HTMLButtonElement;
    expect(cancelBtn.disabled).toBe(true);
    expect(cancelBtn.getAttribute('aria-busy')).toBe('true');
    expect(cancelBtn.textContent).toContain('正在重试…');
    cancelledRendered.unmount();
  });

  it('hides status retry strip on non-latest, completed, or local-only failure messages', async () => {
    const onRetryRun = vi.fn();
    const rendered = await renderWithQuery(
      <>
        <MessageBubble
          message={{
            id: 'assistant-older-failed',
            conversation_id: 'conversation-1',
            role: 'assistant',
            content: '旧失败消息',
            content_type: 'parts',
            parts: [{ id: 'p-1', type: 'text', text: '旧失败消息' }],
            run_id: 'run-old',
            status: 'failed',
            metadata: {},
            created_at: '2026-12-04T00:00:00Z',
          }}
          user={testUser}
          isLatestAssistant={false}
          onApprovalDecision={() => undefined}
          onRetryRun={onRetryRun}
        />
        <MessageBubble
          message={{
            id: 'assistant-completed',
            conversation_id: 'conversation-1',
            role: 'assistant',
            content: '已完成回复',
            content_type: 'parts',
            parts: [{ id: 'p-2', type: 'text', text: '已完成回复' }],
            run_id: 'run-completed',
            status: 'completed',
            metadata: {},
            created_at: '2026-12-04T00:00:01Z',
          }}
          user={testUser}
          isLatestAssistant
          onApprovalDecision={() => undefined}
          onRetryRun={onRetryRun}
        />
        <MessageBubble
          message={{
            id: 'local-failure-agent_run-local-1',
            conversation_id: 'conversation-1',
            role: 'assistant',
            content: '网络中断',
            content_type: 'parts',
            parts: [{ id: 'p-3', type: 'text', text: '网络中断' }],
            run_id: 'agent_run-local-1',
            status: 'failed',
            metadata: { localOnlyFailure: true },
            created_at: '2026-12-04T00:00:02Z',
          }}
          user={testUser}
          isLatestAssistant
          onApprovalDecision={() => undefined}
          onRetryRun={onRetryRun}
        />
      </>,
    );
    await flushAsync();
    expect(rendered.container.querySelector('.ai-message-status-strip')).toBeNull();
    rendered.unmount();
  });

  it('unifies reasoning, plan_progress, and activities into one process block and filters redundant plan.update activity', async () => {
    await import('../entries/AiMarkdownEntry');
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'assistant-unified-process',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '周末搭配方案如下。',
          content_type: 'parts',
          parts: [
            {
              id: 'r-1',
              type: 'reasoning',
              text: '先读取可用库存与菜谱。',
              status: 'done',
              duration_ms: 119000,
            },
            {
              id: 'act-plan-update',
              type: 'run_activity',
              activity: {
                id: 'evt-plan-update',
                run_id: 'run-unified',
                type: 'tool',
                internal_code: 'plan.update',
                user_message: '已更新任务进度（已完成 0/4 步）',
                status: 'completed',
                created_at: '2026-12-04T00:00:01Z',
              },
            },
            {
              id: 'act-inv',
              type: 'run_activity',
              activity: {
                id: 'evt-inv',
                run_id: 'run-unified',
                type: 'tool',
                internal_code: 'inventory.read_available_items',
                user_message: '已读取可用库存 11 项',
                status: 'completed',
                created_at: '2026-12-04T00:00:02Z',
              },
            },
            {
              id: 'plan-1',
              type: 'plan_progress',
              plan: {
                title: '周末两天午晚餐搭配思路分析',
                completedCount: 0,
                totalCount: 4,
                updatedAt: '2026-12-04T00:00:02Z',
                steps: [
                  { id: 's1', label: '核查库存与待买清单', status: 'in_progress', detail: null },
                  { id: 's2', label: '核查菜谱库候选', status: 'pending', detail: null },
                  { id: 's3', label: '整理四餐搭配', status: 'pending', detail: null },
                  { id: 's4', label: '输出方案', status: 'pending', detail: null },
                ],
              },
            },
            {
              id: 'r-2',
              type: 'reasoning',
              text: '库存情况明确了：\n\n- **鸡蛋**：27 个\n- 米饭：4 份',
              status: 'done',
            },
            {
              id: 'text-1',
              type: 'text',
              text: '周末搭配方案如下。',
            },
          ],
          run_id: 'run-unified',
          status: 'completed',
          metadata: {},
          created_at: '2026-12-04T00:00:05Z',
        }}
        user={testUser}
        onApprovalDecision={() => undefined}
      />,
    );
    await flushAsync();

    // Collapsed into ONE unified process block — no fragmented plan card or narrow reasoning box.
    expect(rendered.container.querySelectorAll('.ai-process-block')).toHaveLength(1);
    expect(rendered.container.querySelector('.ai-plan-progress')).toBeNull();
    expect(rendered.container.querySelector('.ai-reasoning-block')).toBeNull();

    const toggle = rendered.container.querySelector<HTMLButtonElement>('.ai-process-toggle') as HTMLButtonElement;
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(toggle.textContent).toContain('已思考 1 分 59 秒 · 完成 1 步处理');

    await act(async () => {
      toggle.click();
    });
    await flushAsync();

    const bodyText = rendered.container.querySelector('.ai-process-body')?.textContent ?? '';
    expect(bodyText).toContain('周末两天午晚餐搭配思路分析');
    expect(bodyText).toContain('规划 4 项');
    expect(bodyText).toContain('已读取可用库存 11 项');
    expect(bodyText).not.toContain('已更新任务进度');
    expect(bodyText).not.toContain('已完成：已读取');
    expect(rendered.container.querySelector('.ai-process-reasoning-box')).toBeNull();
    expect(bodyText).not.toContain('库存情况明确了');
    rendered.unmount();
  });

  it('folds intermediate narrations and recovered failures per execution phase while keeping user-facing text outside', async () => {
    const planApproval = approval({
      id: 'approval-meal-plan-1',
      title: '确认创建餐食计划',
      instruction: '确认后会把计划项写入餐食计划。',
      approval_type: 'meal_plan.apply',
      status: 'rejected',
      decision: 'rejected',
      draft_schema_version: 'meal_plan_operation.v1',
      field_schema: [],
      initial_values: {},
      submitted_values: {},
    });
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-multi-phase',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '这份五天晚餐计划已被你拒绝，想先按哪个方向重排？\n\n已经按你的选择重排过两版。',
          content_type: 'parts',
          parts: [
            // Phase 1: reasoning -> tool -> narration -> failed plan.update -> script -> redundant ok plan.update -> plan -> narration -> draft tool -> invisible draft -> approval
            { id: 'p0', type: 'reasoning', text: '先检查家庭偏好与库存。', status: 'done', duration_ms: 2100 },
            {
              id: 'p1',
              type: 'run_activity',
              activity: {
                id: 'evt-inv',
                run_id: 'run-multi',
                type: 'tool',
                internal_code: 'inventory.read_available_items',
                user_message: '已读取可用库存 11 项',
                status: 'completed',
                created_at: '2026-12-05T08:00:01Z',
              },
            },
            { id: 'p2', type: 'text', text: '家庭偏好里没有记录忌口，我先从菜谱库找候选。' },
            {
              id: 'p3',
              type: 'run_activity',
              activity: {
                id: 'evt-plan-fail',
                run_id: 'run-multi',
                type: 'tool',
                internal_code: 'plan.update',
                user_message: '「更新任务进度清单」调用失败',
                status: 'failed',
                created_at: '2026-12-05T08:00:02Z',
              },
            },
            {
              id: 'p4',
              type: 'run_activity',
              activity: {
                id: 'evt-script-ok',
                run_id: 'run-multi',
                type: 'script',
                internal_code: 'script.rank_candidates',
                user_message: '自动处理已完成',
                status: 'completed',
                created_at: '2026-12-05T08:00:03Z',
              },
            },
            {
              id: 'p5',
              type: 'run_activity',
              activity: {
                id: 'evt-plan-ok',
                run_id: 'run-multi',
                type: 'tool',
                internal_code: 'plan.update',
                user_message: '已更新任务进度',
                status: 'completed',
                created_at: '2026-12-05T08:00:04Z',
              },
            },
            {
              id: 'p6',
              type: 'plan_progress',
              plan: {
                title: '五天晚餐规划',
                completedCount: 2,
                totalCount: 2,
                updatedAt: '2026-12-05T08:00:04Z',
                steps: [
                  { id: 's1', label: '核查库存与菜谱', status: 'completed', detail: null },
                  { id: 's2', label: '生成晚餐草稿', status: 'completed', detail: null },
                ],
              },
            },
            { id: 'p7', type: 'text', text: '现在生成这份 5 天晚餐计划草稿，等你确认后再正式写入。' },
            {
              id: 'p8',
              type: 'run_activity',
              activity: {
                id: 'evt-draft-ok',
                run_id: 'run-multi',
                type: 'tool',
                internal_code: 'meal_plan.create_draft',
                user_message: '生成「餐食计划确认表单」',
                status: 'completed',
                created_at: '2026-12-05T08:00:05Z',
              },
            },
            { id: 'p9', type: 'draft', draft: { id: 'draft-1', title: '草稿' } as never },
            { id: 'p10', type: 'approval_request', approval: planApproval },

            // Phase 2: reasoning -> waiting human_input -> user-facing text -> human_input_request
            { id: 'p11', type: 'reasoning', text: '用户拒绝了方案，询问偏好方向。', status: 'done', duration_ms: 900 },
            {
              id: 'p12',
              type: 'run_activity',
              activity: {
                id: 'evt-wait-hi',
                run_id: 'run-multi',
                type: 'tool',
                internal_code: 'human_input.request',
                user_message: '等待用户补充信息',
                status: 'waiting',
                created_at: '2026-12-05T08:00:06Z',
              },
            },
            { id: 'p13', type: 'text', text: '这份五天晚餐计划已被你拒绝，想先按哪个方向重排？' },
            {
              id: 'p14',
              type: 'human_input_request',
              status: 'answered',
              request: {
                id: 'hi-1',
                question: '你想怎么调整？',
                input_type: 'single_choice',
                options: [{ id: 'opt-1', label: '更清淡快手' }],
              } as never,
              response: { selected_option_ids: ['opt-1'], text: '更清淡快手' } as never,
            },

            // Phase 3: final user-facing summary before result card stays outside
            { id: 'p15', type: 'reasoning', text: '汇总结果。', status: 'done', duration_ms: 800 },
            {
              id: 'p16',
              type: 'run_activity',
              activity: {
                id: 'evt-summary-tool',
                run_id: 'run-multi',
                type: 'tool',
                internal_code: 'meal_plan.list',
                user_message: '已查询餐食计划',
                status: 'completed',
                created_at: '2026-12-05T08:00:07Z',
              },
            },
            { id: 'p17', type: 'text', text: '已经按你的选择重排过两版。' },
          ],
          run_id: 'run-multi',
          status: 'completed',
          metadata: {},
          created_at: '2026-12-05T08:00:08Z',
        }}
        user={testUser}
        onApprovalDecision={() => undefined}
        onHumanInputResponse={vi.fn().mockResolvedValue(undefined)}
      />,
    );
    await flushAsync();

    const body = rendered.container.querySelector('.ai-message-body') as HTMLElement;
    const processBlocks = Array.from(body.querySelectorAll<HTMLElement>('.ai-process-block'));
    const mainTextBlocks = Array.from(body.querySelectorAll<HTMLElement>('.ai-message-text-block'));

    // Exactly 3 process blocks (Phase 1 unified, Phase 2 waiting, Phase 3 settled) instead of 5+ fragments.
    expect(processBlocks).toHaveLength(3);
    // Only the 2 real user-facing texts stay outside; the 2 mid-workflow narrations folded into Phase 1.
    expect(mainTextBlocks.map((el) => el.textContent?.trim())).toEqual([
      '这份五天晚餐计划已被你拒绝，想先按哪个方向重排？',
      '已经按你的选择重排过两版。',
    ]);

    // Phase 1 block is calm settled (NOT red is-failed) with subtle recovered meta.
    const phase1Block = processBlocks[0] as HTMLElement;
    expect(phase1Block.className).toContain('is-settled');
    expect(phase1Block.className).not.toContain('is-failed');
    const phase1Toggle = phase1Block.querySelector<HTMLButtonElement>('.ai-process-toggle') as HTMLButtonElement;
    expect(phase1Toggle.getAttribute('aria-expanded')).toBe('false');
    expect(phase1Toggle.textContent).toContain('已思考 2.1 秒 · 完成 3 步处理');
    expect(phase1Toggle.querySelector('.ai-process-meta.is-recovered')?.textContent).toBe('含 1 步异常');

    // Expand Phase 1 and verify chronological steps, narrations, and retried tag (even though completed plan.update was filtered).
    await act(async () => {
      phase1Toggle.click();
    });
    await flushAsync();
    const phase1Steps = Array.from(phase1Block.querySelectorAll<HTMLElement>('.ai-process-body .ai-process-step'));
    expect(phase1Steps.map((step) => step.className)).toEqual([
      expect.stringContaining('kind-tool'),
      expect.stringContaining('kind-narration'),
      expect.stringContaining('status-recovered-failure'),
      expect.stringContaining('kind-tool'),
      expect.stringContaining('kind-narration'),
      expect.stringContaining('kind-draft'),
    ]);
    expect(phase1Steps[1]?.textContent).toContain('家庭偏好里没有记录忌口');
    expect(phase1Steps[2]?.querySelector('.ai-process-step-tag')?.textContent).toBe('已重试');
    expect(phase1Steps[4]?.textContent).toContain('现在生成这份 5 天晚餐计划草稿');

    // Copying message text copies only visible main texts (excluding folded mid-workflow narrations).
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    });
    const copyBtn = rendered.container.querySelector<HTMLButtonElement>('button[aria-label="复制回复"]') as HTMLButtonElement;
    await act(async () => {
      copyBtn.click();
    });
    expect(writeText).toHaveBeenCalledWith('这份五天晚餐计划已被你拒绝，想先按哪个方向重排？\n\n已经按你的选择重排过两版。');

    rendered.unmount();
  });

  it('keeps user-facing text directly before approval_request or steer_notice outside and preserves process block identity while streaming', async () => {
    const planApproval = approval({
      id: 'approval-preface',
      title: '确认创建餐食计划',
      instruction: '确认后会写入餐食计划。',
      approval_type: 'meal_plan.apply',
      draft_schema_version: 'meal_plan_operation.v1',
      field_schema: [],
      initial_values: {},
      submitted_values: {},
    });
    const renderStreaming = (parts: Parameters<typeof MessageBubble>[0]['message']['parts'], status: string) => (
      <MessageBubble
        message={{
          id: 'message-stream-stability',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '',
          content_type: 'parts',
          parts,
          run_id: 'run-stability',
          status,
          metadata: {},
          created_at: '2026-12-05T08:00:00Z',
        }}
        user={testUser}
        isLatestAssistant
        onApprovalDecision={() => undefined}
        onHumanInputResponse={vi.fn().mockResolvedValue(undefined)}
      />
    );

    const tool1 = {
      id: 'act-1',
      type: 'run_activity' as const,
      activity: {
        id: 'evt-1',
        run_id: 'run-stability',
        type: 'tool' as const,
        internal_code: 'inventory.read_available_items',
        user_message: '已读取可用库存 11 项',
        status: 'completed' as const,
        created_at: '2026-12-05T08:00:01Z',
      },
    };
    const narration = { id: 'txt-mid', type: 'text' as const, text: '库存看完了，再查下菜谱。' };
    const tool2 = {
      id: 'act-2',
      type: 'run_activity' as const,
      activity: {
        id: 'evt-2',
        run_id: 'run-stability',
        type: 'tool' as const,
        internal_code: 'recipe.search',
        user_message: '正在查询菜谱库',
        status: 'running' as const,
        created_at: '2026-12-05T08:00:02Z',
      },
    };
    const approvalPreface = { id: 'txt-preface', type: 'text' as const, text: '草稿已准备好，请核对后确认。' };

    const rendered = await renderWithQuery(renderStreaming([tool1, narration], 'running'));
    await flushAsync();

    // While narration is still at the tail, it renders as live main text and process block has 1 instance.
    const initialBlock = rendered.container.querySelector('.ai-process-block');
    expect(rendered.container.querySelectorAll('.ai-message-text-block')).toHaveLength(1);

    // Once tool2 arrives, narration folds into the SAME process block DOM node (key preserved).
    await rendered.rerender(renderStreaming([tool1, narration, tool2], 'running'));
    await flushAsync();
    expect(rendered.container.querySelector('.ai-process-block')).toBe(initialBlock);
    expect(rendered.container.querySelectorAll('.ai-message-text-block')).toHaveLength(0);
    expect(rendered.container.querySelector('.ai-process-step.kind-narration')?.textContent).toContain('库存看完了，再查下菜谱。');

    // Text directly before approval_request (with no tool call after) must stay OUTSIDE as main text.
    await rendered.rerender(renderStreaming([
      tool1,
      narration,
      { ...tool2, activity: { ...tool2.activity, status: 'completed', user_message: '已查询菜谱库' } },
      approvalPreface,
      { id: 'app-1', type: 'approval_request', approval: planApproval },
    ], 'waiting_approval'));
    await flushAsync();
    const visibleTexts = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-message-text-block'));
    expect(visibleTexts.map((el) => el.textContent?.trim())).toEqual(['草稿已准备好，请核对后确认。']);
    rendered.unmount();
  });

  it('falls back to message.content when parts is empty and parses naive UTC created_at consistently', async () => {
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'msg-steer-legacy',
          conversation_id: 'conversation-1',
          role: 'user',
          content: '把周三改成少油清淡的',
          content_type: 'text',
          parts: [],
          status: 'completed',
          metadata: { steer: true },
          created_at: '2026-08-24T04:15:00',
        }}
        user={testUser}
        onApprovalDecision={vi.fn()}
      />,
    );
    await flushAsync();
    expect(rendered.container.textContent).toContain('把周三改成少油清淡的');
    expect(rendered.container.textContent).toContain('运行中补充');
    const expectedTime = new Date('2026-08-24T04:15:00Z').toLocaleTimeString('zh-CN', {
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    });
    expect(rendered.container.querySelector('.ai-message-time')?.textContent).toBe(expectedTime);
    rendered.unmount();
  });
});
