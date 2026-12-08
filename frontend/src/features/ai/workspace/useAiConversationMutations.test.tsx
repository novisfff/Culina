import { act } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, api } from '../../../api/client';
import { queryKeys, scopeFamilyQueryKey } from '../../../api/queryKeys';
import type { AiConversation } from '../../../api/types';
import { mutationOwnership } from '../../../app/appMutationOwnership';
import { cleanupTestDomAndMocks, renderWithQuery, waitForAsync } from '../../../test/renderWithQuery';
import { useAiConversationMutations, type AiConversationMutationOwner } from './useAiConversationMutations';

function makeConversation(id: string, overrides: Partial<AiConversation> = {}): AiConversation {
  return {
    id,
    family_id: 'fam-1',
    owner_user_id: 'user-1',
    owner_display_name: '小王',
    visibility: 'private',
    is_owner: true,
    prompt: `会话 ${id}`,
    response: '回复',
    created_at: '2026-06-01T10:00:00Z',
    created_by: 'user-1',
    context: {},
    title: `会话 ${id}`,
    summary: '摘要',
    status: 'active',
    last_message_at: '2026-06-01T10:00:00Z',
    last_run_status: 'completed',
    ...overrides,
  };
}

afterEach(() => {
  cleanupTestDomAndMocks();
});

describe('useAiConversationMutations', () => {
  it('assigns visibility and delete ownership to the AI conversation domain', () => {
    const owner: AiConversationMutationOwner = 'ai-conversation';
    expect(mutationOwnership.updateConversationVisibility).toBe(owner);
    expect(mutationOwnership.deleteConversation).toBe(owner);
  });

  it('deletes the active conversation, cleans up scopes/queries, and selects the next remaining conversation', async () => {
    const conv1 = makeConversation('conv-1');
    const conv2 = makeConversation('conv-2');
    const deleteSpy = vi.spyOn(api, 'deleteAiConversation').mockResolvedValue(undefined);
    const onActiveConversationDeleted = vi.fn();
    const onConversationDeletedCleanup = vi.fn();
    const onClearThinkingTierScope = vi.fn();
    const onFeedback = vi.fn();

    let hookResult!: ReturnType<typeof useAiConversationMutations>;
    function Harness() {
      hookResult = useAiConversationMutations({
        familyScope: 'fam-1',
        conversations: [conv1, conv2],
        activeConversationId: 'conv-1',
        onActiveConversationDeleted,
        onConversationDeletedCleanup,
        onClearThinkingTierScope,
        onFeedback,
      });
      return null;
    }

    const rendered = await renderWithQuery(<Harness />);
    rendered.queryClient.setQueryData(scopeFamilyQueryKey('fam-1', queryKeys.aiMessages('conv-1')), { messages: [] });
    rendered.queryClient.setQueryData(scopeFamilyQueryKey('fam-1', queryKeys.aiConversationRevertibleOperations('conv-1')), { items: [] });

    await act(async () => {
      hookResult.requestDeleteConversation(conv1);
    });
    expect(hookResult.pendingDeleteConversation?.id).toBe('conv-1');

    await act(async () => {
      hookResult.confirmDeleteConversation();
      await waitForAsync(20);
    });

    expect(deleteSpy).toHaveBeenCalledWith('conv-1', expect.anything());
    expect(onActiveConversationDeleted).toHaveBeenCalledWith('conv-2');
    expect(onConversationDeletedCleanup).toHaveBeenCalledWith('conv-1');
    expect(hookResult.pendingDeleteConversation).toBeNull();
    expect(rendered.queryClient.getQueryData(scopeFamilyQueryKey('fam-1', queryKeys.aiMessages('conv-1')))).toBeUndefined();
    expect(rendered.queryClient.getQueryData(scopeFamilyQueryKey('fam-1', queryKeys.aiConversationRevertibleOperations('conv-1')))).toBeUndefined();
    rendered.unmount();
  });

  it('closes delete confirmation and surfaces feedback when deleting a running conversation returns 409', async () => {
    const conv1 = makeConversation('conv-1', { last_run_status: 'running' });
    vi.spyOn(api, 'deleteAiConversation').mockRejectedValueOnce(
      new ApiError({ status: 409, detail: 'busy', path: '/api/ai/conversations/conv-1', payload: null }),
    );
    const onActiveConversationDeleted = vi.fn();
    const onConversationDeletedCleanup = vi.fn();
    const onFeedback = vi.fn();

    let hookResult!: ReturnType<typeof useAiConversationMutations>;
    function Harness() {
      hookResult = useAiConversationMutations({
        familyScope: 'fam-1',
        conversations: [conv1],
        activeConversationId: 'conv-1',
        onActiveConversationDeleted,
        onConversationDeletedCleanup,
        onClearThinkingTierScope: vi.fn(),
        onFeedback,
      });
      return null;
    }

    const rendered = await renderWithQuery(<Harness />);
    await act(async () => {
      hookResult.requestDeleteConversation(conv1);
    });
    expect(hookResult.pendingDeleteConversation?.id).toBe('conv-1');

    await act(async () => {
      hookResult.confirmDeleteConversation();
      await waitForAsync(20);
    });

    expect(hookResult.pendingDeleteConversation).toBeNull();
    expect(hookResult.updatingConversationId).toBeNull();
    expect(onActiveConversationDeleted).not.toHaveBeenCalled();
    expect(onConversationDeletedCleanup).not.toHaveBeenCalled();
    expect(onFeedback).toHaveBeenCalledWith('会话正在生成回复，请先等待完成或取消当前任务');
    rendered.unmount();
  });

  it('updates conversation visibility in cache and maps 409 conflicts to user feedback', async () => {
    const conv1 = makeConversation('conv-1', { visibility: 'private' });
    const updated = makeConversation('conv-1', { visibility: 'family' });
    vi.spyOn(api, 'updateAiConversationVisibility')
      .mockResolvedValueOnce(updated)
      .mockRejectedValueOnce(new ApiError({ status: 409, detail: 'busy', path: '/api/ai/conversations/conv-1/visibility', payload: null }));
    const onFeedback = vi.fn();

    let hookResult!: ReturnType<typeof useAiConversationMutations>;
    function Harness() {
      hookResult = useAiConversationMutations({
        familyScope: 'fam-1',
        conversations: [conv1],
        activeConversationId: 'conv-1',
        onActiveConversationDeleted: vi.fn(),
        onConversationDeletedCleanup: vi.fn(),
        onClearThinkingTierScope: vi.fn(),
        onFeedback,
      });
      return null;
    }

    const rendered = await renderWithQuery(<Harness />);
    const cacheKey = scopeFamilyQueryKey('fam-1', queryKeys.aiConversations);
    rendered.queryClient.setQueryData(cacheKey, [conv1]);

    await act(async () => {
      hookResult.changeConversationVisibility(conv1, 'family');
      await waitForAsync(20);
    });
    expect(rendered.queryClient.getQueryData<AiConversation[]>(cacheKey)?.[0]?.visibility).toBe('family');

    await act(async () => {
      hookResult.changeConversationVisibility(updated, 'private');
      await waitForAsync(20);
    });
    expect(onFeedback).toHaveBeenCalledWith('会话正在生成回复，请先等待完成或取消当前任务');
    rendered.unmount();
  });

  it('updates thinking tier in cache and clears local tier override on both success and 409 failure', async () => {
    const conv1 = makeConversation('conv-1', { context: { thinking_tier: 'standard' } });
    const updated = makeConversation('conv-1', { context: { thinking_tier: 'deep' } });
    vi.spyOn(api, 'updateAiConversationThinkingTier')
      .mockResolvedValueOnce(updated)
      .mockRejectedValueOnce(new ApiError({ status: 409, detail: 'conflict', path: '/api/ai/conversations/conv-1/thinking-tier', payload: null }));
    const onClearThinkingTierScope = vi.fn();
    const onFeedback = vi.fn();

    let hookResult!: ReturnType<typeof useAiConversationMutations>;
    function Harness() {
      hookResult = useAiConversationMutations({
        familyScope: 'fam-1',
        conversations: [conv1],
        activeConversationId: 'conv-1',
        onActiveConversationDeleted: vi.fn(),
        onConversationDeletedCleanup: vi.fn(),
        onClearThinkingTierScope,
        onFeedback,
      });
      return null;
    }

    const rendered = await renderWithQuery(<Harness />);
    const cacheKey = scopeFamilyQueryKey('fam-1', queryKeys.aiConversations);
    rendered.queryClient.setQueryData(cacheKey, [conv1]);

    await act(async () => {
      hookResult.updateThinkingTier('conv-1', 'deep');
      await waitForAsync(20);
    });
    expect(rendered.queryClient.getQueryData<AiConversation[]>(cacheKey)?.[0]?.context?.thinking_tier).toBe('deep');
    expect(onClearThinkingTierScope).toHaveBeenCalledWith('conv-1');

    await act(async () => {
      hookResult.updateThinkingTier('conv-1', 'fast');
      await waitForAsync(20);
    });
    expect(onClearThinkingTierScope).toHaveBeenCalledTimes(2);
    expect(onFeedback).toHaveBeenCalledWith('会话正在生成回复，请先等待完成或取消当前任务');
    rendered.unmount();
  });
});
