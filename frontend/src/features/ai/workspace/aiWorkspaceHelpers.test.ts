import { describe, expect, it } from 'vitest';
import type { AiChatResponse, AiMessage, AiResultCard } from '../../../api/types';
import {
  collectSettledOperationCacheScopes,
  operationResultDisplayParts,
} from './aiWorkspaceHelpers';

describe('aiWorkspaceHelpers', () => {
  it('lets the successful operation card own an identical confirmation acknowledgement', () => {
    const operationCardPart: AiMessage['parts'][number] = {
      id: 'operation-result',
      type: 'result_card',
      card: {
        id: 'operation-result-card',
        type: 'operation_result',
        title: '已更新收藏状态',
        data: {
          result_status: 'completed',
          operation_status: 'completed',
          actionSummary: '已按你的确认执行。',
          execution_explanation: '已按你的确认执行。',
        },
      } as AiResultCard,
    };
    const parts: AiMessage['parts'] = [
      { id: 'approval-summary-a', type: 'text', text: '已按你的确认执行。' },
      { id: 'approval-summary-b', type: 'text', text: '已按你的确认执行' },
      { id: 'follow-up', type: 'text', text: '已按你的确认执行。你还可以继续调整菜谱。' },
      operationCardPart,
    ];

    expect(operationResultDisplayParts(parts)).toEqual([
      parts[2],
      operationCardPart,
    ]);
  });

  it('keeps repeated short text when there is no matching successful operation result', () => {
    const parts: AiMessage['parts'] = [
      { id: 'short-a', type: 'text', text: '好的。' },
      { id: 'short-b', type: 'text', text: '好的。' },
    ];

    expect(operationResultDisplayParts(parts)).toBe(parts);
  });

  it('collects valid cache_scopes only from settled operation_result cards', () => {
    const response = {
      conversation_id: 'conversation-1',
      run: { id: 'run-1' },
      message: {
        id: 'message-1',
        conversation_id: 'conversation-1',
        role: 'assistant',
        content: '',
        content_type: 'parts',
        parts: [
          {
            id: 'part-completed',
            type: 'result_card',
            card: {
              id: 'card-completed',
              type: 'operation_result',
              title: '已更新评分',
              data: {
                result_status: 'completed',
                operation_status: 'completed',
                cache_scopes: ['meal_log', 'recipe', 'ai_conversation', 'unknown_scope'],
              },
            },
          },
          {
            id: 'part-failed',
            type: 'result_card',
            card: {
              id: 'card-failed',
              type: 'operation_result',
              title: '失败操作',
              data: {
                result_status: 'failed',
                operation_status: 'failed',
                cache_scopes: ['inventory'],
              },
            },
          },
          {
            id: 'part-pending',
            type: 'result_card',
            card: {
              id: 'card-pending',
              type: 'operation_result',
              title: '处理中',
              data: {
                result_status: 'completed',
                operation_status: 'pending',
                cache_scopes: ['shopping_list'],
              },
            },
          },
        ],
      },
      included: {
        result_cards: [
          {
            id: 'card-included-reverted',
            type: 'operation_result',
            title: '已撤销',
            data: {
              result_status: 'reverted',
              operation_status: 'reverted',
              cache_scopes: ['food', 'ai_conversation'],
            },
          },
        ],
        drafts: [],
        approvals: [],
      },
      events: [],
      timeline_events: [
        {
          id: 'evt-1',
          conversation_id: 'conversation-1',
          run_id: 'run-1',
          message_id: 'message-1',
          sequence: 1,
          event_type: 'part.upserted',
          payload: {
            part: {
              id: 'part-timeline',
              type: 'result_card',
              card: {
                id: 'card-timeline',
                type: 'operation_result',
                title: '已更新计划',
                data: {
                  result_status: 'completed',
                  operation_status: 'completed',
                  cache_scopes: ['meal_plan'],
                },
              },
            },
          },
          created_at: '2026-05-30T00:00:00Z',
        },
      ],
    } as unknown as AiChatResponse;

    expect(collectSettledOperationCacheScopes(response)).toEqual([
      'meal_log',
      'recipe',
      'ai_conversation',
      'food',
      'meal_plan',
    ]);
  });
});
