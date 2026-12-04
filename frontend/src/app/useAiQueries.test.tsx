import { describe, expect, it } from 'vitest';
import type { AiConversation } from '../api/types';
import {
  AI_CONVERSATIONS_IDLE_POLL_MS,
  AI_CONVERSATIONS_RUNNING_POLL_MS,
  AI_CONVERSATIONS_WAITING_POLL_MS,
  resolveAiConversationsRefetchInterval,
} from './useAiQueries';

function makeConversation(overrides: Partial<AiConversation> = {}): AiConversation {
  return {
    id: 'conv-1',
    family_id: 'family-1',
    owner_user_id: 'user-1',
    owner_display_name: '我',
    visibility: 'private',
    is_owner: true,
    mode: 'recommendation',
    prompt: '今晚吃什么',
    response: '番茄炒蛋',
    created_at: '2026-05-30T00:00:00Z',
    created_by: 'user-1',
    context: {},
    title: '今晚吃什么',
    summary: '番茄炒蛋',
    status: 'active',
    last_message_at: '2026-05-30T00:01:00Z',
    last_run_status: 'completed',
    ...overrides,
  };
}

describe('resolveAiConversationsRefetchInterval', () => {
  it('disables polling when inactive', () => {
    expect(resolveAiConversationsRefetchInterval([makeConversation({ last_run_status: 'running' })], false)).toBe(false);
  });

  it('uses running interval when any conversation is running or cancelling', () => {
    expect(resolveAiConversationsRefetchInterval([makeConversation({ last_run_status: 'running' })], true)).toBe(
      AI_CONVERSATIONS_RUNNING_POLL_MS,
    );
    expect(resolveAiConversationsRefetchInterval([makeConversation({ last_run_status: 'cancelling' })], true)).toBe(
      AI_CONVERSATIONS_RUNNING_POLL_MS,
    );
  });

  it('uses waiting interval when conversations are waiting for approval or human input', () => {
    expect(
      resolveAiConversationsRefetchInterval(
        [makeConversation({ last_run_status: 'waiting_approval', context: { activeRunId: 'run-wait' } })],
        true,
      ),
    ).toBe(AI_CONVERSATIONS_WAITING_POLL_MS);
    expect(
      resolveAiConversationsRefetchInterval([makeConversation({ last_run_status: 'waiting_input' })], true),
    ).toBe(AI_CONVERSATIONS_WAITING_POLL_MS);
  });

  it('uses idle interval when all conversations are settled', () => {
    expect(
      resolveAiConversationsRefetchInterval(
        [makeConversation({ last_run_status: 'completed', context: { activeRunId: 'stale-run' } })],
        true,
      ),
    ).toBe(AI_CONVERSATIONS_IDLE_POLL_MS);
    expect(resolveAiConversationsRefetchInterval([], true)).toBe(AI_CONVERSATIONS_IDLE_POLL_MS);
  });
});
