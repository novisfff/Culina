import type { AiApprovalRequest, AiConversation, AiConversationSnapshot, AiGeneratedRecipeDraft, AiMessage, AiQualityMetrics } from '../../../api/types';

export function recipeDraft(title = '番茄鸡蛋面'): AiGeneratedRecipeDraft {
  return {
    title,
    servings: 2,
    prep_minutes: 20,
    difficulty: 'easy',
    ingredient_items: [{ ingredient_id: 'ingredient-tomato', ingredient_name: '番茄', quantity: 2, unit: '个', note: '切块' }],
    steps: [
      { title: '备菜', text: '番茄切块。', icon: 'bowl', summary: '备菜', estimated_minutes: 5, tip: '', key_points: [] },
      { title: '烹调', text: '中火煮熟。', icon: 'pan', summary: '烹调', estimated_minutes: 10, tip: '', key_points: [] },
    ],
    tips: '少油少盐',
    scene_tags: ['家常菜'],
    media_ids: [],
  };
}

export function approval(overrides: Partial<AiApprovalRequest> = {}): AiApprovalRequest {
  const initial = recipeDraft('原始草稿');
  return {
    id: 'approval-1',
    conversation_id: 'conversation-1',
    message_id: 'message-1',
    run_id: 'run-1',
    draft_id: 'draft-1',
    draft_version: 1,
    draft_schema_version: 'recipe_operation.v1',
    approval_type: 'recipe.create',
    status: 'pending',
    title: '确认创建菜谱',
    instruction: '确认后会创建菜谱。',
    approve_label: '创建菜谱',
    reject_label: '暂不创建',
    require_reject_comment: false,
    field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
    initial_values: {
      draft: {
        draftType: 'recipe',
        schemaVersion: 'recipe_operation.v1',
        action: 'create',
        payload: initial,
      },
    },
    submitted_values: {},
    decision: null,
    comment: null,
    resolved_at: null,
    created_at: '2026-05-30T00:00:00Z',
    ...overrides,
  };
}

export function shoppingApproval(overrides: Partial<AiApprovalRequest> = {}): AiApprovalRequest {
  const draft = {
    draftType: 'shopping_list',
    schemaVersion: 'shopping_list_operation.v1',
    operations: [
      {
        operationId: 'ai_op_item_1',
        action: 'create',
        payload: { title: '鸡蛋', ingredient_id: 'ingredient-egg', quantityMode: 'track_quantity', quantity: 1, unit: '盒', reason: '补充常用食材' },
      },
    ],
  };
  return approval({
    approval_type: 'shopping_list.apply',
    title: '确认创建采购清单',
    approve_label: '加入采购清单',
    reject_label: '暂不加入',
    draft_schema_version: 'shopping_list_operation.v1',
    field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
    initial_values: { draft },
    submitted_values: {},
    ...overrides,
  });
}

export function mealPlanApproval(overrides: Partial<AiApprovalRequest> = {}, draftOverrides: Record<string, unknown> = {}): AiApprovalRequest {
  const draft = {
    draftType: 'meal_plan',
    schemaVersion: 'meal_plan_operation.v1',
    operations: [
      {
        operationId: 'ai_op_plan_1',
        action: 'create',
        payload: {
          date: '2026-06-10',
          mealType: 'dinner',
          title: '番茄炒蛋',
          foodId: 'food-tomato-egg',
          reason: '快手晚餐',
          missingIngredients: [{ name: '牛肉' }, { ingredient_name: '土豆' }],
        },
      },
    ],
    ...draftOverrides,
  };
  return approval({
    approval_type: 'meal_plan.apply',
    title: '确认创建餐食计划',
    approve_label: '加入计划',
    reject_label: '暂不加入',
    draft_schema_version: 'meal_plan_operation.v1',
    field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
    initial_values: { draft },
    submitted_values: {},
    ...overrides,
  });
}

export function conversation(overrides: Partial<AiConversation> = {}): AiConversation {
  return {
    id: 'conversation-1',
    family_id: 'family-1',
    owner_user_id: 'user-1',
    owner_display_name: '小林',
    visibility: 'private',
    is_owner: true,
    prompt: '帮我生成菜谱',
    response: '',
    created_at: '2026-05-30T00:00:00Z',
    created_by: 'user-1',
    context: {},
    title: '帮我生成菜谱',
    summary: '',
    status: 'active',
    last_message_at: '2026-05-30T00:00:00Z',
    last_run_status: 'completed',
    ...overrides,
  };
}

export function messagesSnapshot(
  messages: AiMessage[] = [],
  conversationId?: string,
  snapshotSequence?: number,
): AiConversationSnapshot {
  const resolvedConversationId = conversationId ?? messages[0]?.conversation_id ?? 'conversation-1';
  const resolvedSequence = snapshotSequence ?? Math.max(
    0,
    ...messages.map((message) => Number(message.snapshot_sequence ?? 0)),
  );
  return {
    conversation_id: resolvedConversationId,
    snapshot_sequence: resolvedSequence,
    messages,
  };
}

export function qualityMetrics(overrides: Partial<AiQualityMetrics> = {}): AiQualityMetrics {
  return {
    family_id: 'family-1',
    window: { limit: 50, days: null },
    run_count: 3,
    status_counts: { completed: 2, failed: 1 },
    intent_counts: { meal_plan: 2, recipe_draft: 1 },
    routing_skill_counts: { meal_plan: 2, shopping_list: 1 },
    clarification_reasons: { missing_date: 1 },
    clarification_by_skill: { meal_plan: 1 },
    approval_by_draft_type: { meal_plan: { approved: 1 }, shopping_list: { pending: 1 } },
    skill_diagnostics: { 'shopping_list:missing ingredient ids': 1 },
    skill_status_counts: { 'meal_plan:completed': 2, 'shopping_list:failed': 1 },
    totals: {
      skillExecutionCount: 3,
      completedSkillExecutionCount: 2,
      toolCallCount: 6,
      draftCount: 2,
      approvalRequestCount: 2,
      clarificationCount: 1,
      approvalApprovedCount: 1,
      approvalRejectedCount: 0,
      routeSelectionCount: 3,
      draftValidationCandidateCount: 5,
      draftValidationAttemptCount: 5,
      draftFirstPassSuccessCount: 4,
      invalidIdentityRejectedCount: 2,
      toolBudgetExhaustedCount: 1,
      continuationStartedCount: 3,
      continuationCompletedCount: 2,
      continuationRejectedCount: 1,
      totalDurationMs: 2400,
      averageDurationMs: 800,
    },
    operational_metrics: {
      draftFirstPassRate: { numerator: 4, denominator: 5, rate: 0.8 },
      continuationCompletionRate: { numerator: 2, denominator: 3, rate: 0.6667 },
      approvalUneditedRate: { numerator: 1, denominator: 2, rate: 0.5 },
      invalidIdentityRejectedCount: 2,
      toolBudgetExhaustedCount: 1,
      continuationRejectedCount: 1,
    },
    token_usage: {
      windows: {
        '24h': {
          hours: 24,
          exchangeCount: 4,
          inputTokens: 12000,
          outputTokens: 3200,
          totalTokens: 15200,
          cachedTokens: 1800,
          estimatedCostUsd: 0.042,
        },
        '7d': {
          hours: 168,
          exchangeCount: 18,
          inputTokens: 64000,
          outputTokens: 15000,
          totalTokens: 79000,
          cachedTokens: 9200,
          estimatedCostUsd: 0.21,
        },
        '30d': {
          hours: 720,
          exchangeCount: 61,
          inputTokens: 210000,
          outputTokens: 52000,
          totalTokens: 262000,
          cachedTokens: 31000,
          estimatedCostUsd: 0.74,
        },
      },
    },
    trace_metrics: {
      traceSpanCount: 4,
      llmExchangeCount: 2,
      failedSpanCount: 1,
      failedExchangeCount: 1,
      averageProviderDurationMs: 610,
      averageToolDurationMs: 120,
      averageScriptDurationMs: 40,
      averageProviderRounds: 1,
      errorCodes: { provider_stream_failed: 1, tool_input_validation_failed: 1 },
      spanTypeCounts: { tool_call: 2, script_call: 1, provider_round: 1 },
      spanStatusCounts: { completed: 3, failed: 1 },
      exchangeStatusCounts: { completed: 1, failed: 1 },
    },
    recent_runs: [],
    ...overrides,
  };
}
