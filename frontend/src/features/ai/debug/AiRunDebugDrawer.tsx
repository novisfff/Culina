import { useEffect, useMemo, useState, type CSSProperties } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '../../../api/client';
import { isApiError } from '../../../api/request';
import { queryKeys, scopeFamilyQueryKey } from '../../../api/queryKeys';
import type { AiRunLLMExchange, AiRunTraceTreeNode } from '../../../api/types';
import { useFamilyIdScope } from '../../../auth/AuthContext';
import { WorkspaceDrawer, WorkspaceOverlayFrame } from '../../../components/ui-kit';

function formatDebugReasoningDuration(durationMs?: number | null): string {
  if (typeof durationMs !== 'number' || !Number.isFinite(durationMs) || durationMs < 0) {
    return '已完成思考';
  }
  const seconds = Math.max(0.1, durationMs / 1000);
  if (seconds < 10) {
    return `已思考 ${seconds.toFixed(1)} 秒`;
  }
  return `已思考 ${Math.round(seconds)} 秒`;
}

export type AiDebugReasoningEntry = {
  id: string;
  text: string;
  status?: string | null;
  durationMs?: number | null;
};

type AiRunDebugDrawerProps = {
  runId: string | null;
  familyId?: string | null;
  open: boolean;
  onClose: () => void;
  reasoningEntries?: AiDebugReasoningEntry[];
};

type DebugTab = 'timeline' | 'errors';

type ExchangeDisplayInfo = {
  title: string;
  providerLabel: string;
  runtimeLabel: string;
  spanLabel: string;
  compactLabel: string;
};

type TokenUsageSummary = {
  inputTokens: number;
  outputTokens: number;
  totalTokens: number;
  cachedTokens: number;
  estimatedCostUsd: number | null;
  hasUsage: boolean;
};

const DEBUG_TABS: Array<{ key: DebugTab; label: string }> = [
  { key: 'timeline', label: '流程' },
  { key: 'errors', label: '异常' },
];

const STATUS_LABELS: Record<string, string> = {
  running: '运行中',
  queued: '排队中',
  pending: '等待处理',
  in_progress: '处理中',
  completed: '完成',
  failed: '失败',
  waiting: '等待',
  cancelled: '已取消',
  skipped: '已跳过',
  timeout: '已超时',
  partial: '部分完成',
  partially_completed: '部分完成',
};

function statusLabel(status: string, options?: { isTerminalRun?: boolean }) {
  if (status === 'waiting' && options?.isTerminalRun) return '曾等待确认';
  return STATUS_LABELS[status] ?? '状态未知';
}

function formatJson(value: unknown) {
  if (value === undefined || value === null || value === '') return 'null';
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

const TRACE_SPAN_TYPE_LABELS: Record<string, string> = {
  run: '整次处理',
  graph_node: '处理入口',
  orchestrator_round: '决策步骤',
  approval_wait: '等待用户确认',
  approval_resume: '确认后继续',
  approval_followup: '确认后的处理',
  human_input_wait: '等待补充信息',
  human_input_resume: '补充后继续',
  draft_publish: '生成确认内容',
  skill_execution: '能力处理',
  tool_call: '工具处理',
  script_call: '自动处理',
  provider_round: '模型处理阶段',
  provider_attempt: '模型重试',
  skill_injection: '准备功能',
};

const SUMMARY_KEY_LABELS: Record<string, string> = {
  status: '状态',
  routeStatus: '处理路由',
  executionRoute: '执行方式',
  policyKey: '命中策略',
  intentClarity: '意图清晰度',
  policyReasonCodes: '路由原因',
  operationId: '操作记录',
  agentRounds: '处理轮次',
  injectedSkills: '使用的功能',
  initialInjectedSkills: '初始功能',
  historicalArtifactCount: '历史结果',
  runArtifactCount: '本次结果',
  conversationMessageCount: '对话条数',
  pendingApprovalId: '待确认内容',
  terminalStatus: '最终状态',
  approvalId: '确认记录',
  decision: '处理决定',
  model: '模型',
  draftCount: '待确认草稿',
  cardCount: '结果卡片',
  toolCallCount: '工具处理数',
  readTools: '读取操作',
  draftType: '内容类型',
  schemaVersion: '数据格式',
  tool: '处理方式',
  alreadyInjected: '已准备',
  availableTools: '可用处理方式',
  requested: '请求',
  added: '新增',
  messageId: '消息记录',
  inputKeys: '涉及输入',
  outputKeys: '产生输出',
  sideEffect: '影响范围',
  permission: '访问范围',
  requiresConfirmation: '需要确认',
  functionName: '处理名称',
  scriptPath: '处理步骤',
  timeoutSeconds: '最长等待',
};

const EXCHANGE_MODE_LABELS: Record<string, string> = {
  tools: '操作模式',
  chat: '对话模式',
  completion: '回复模式',
  stream: '流式模式',
  responses: 'Responses 模式',
  responses_stream: 'Responses 流式',
};

const PROVIDER_ERROR_LABELS: Record<string, string> = {
  family_model_provider_response_invalid: '模型服务返回内容格式异常',
  family_model_provider_http_rejected: '模型服务拒绝了本次请求',
  family_model_provider_stream_incomplete: '模型流式响应在结束前中断',
  family_model_provider_stream_rejected: '模型服务在流式响应中返回了错误',
  family_model_provider_encoding_unsupported: '模型服务返回了不支持的内容压缩格式',
  family_model_provider_transport_failed: '连接模型服务失败或网络超时',
};

const INVALID_RESPONSE_REASON_LABELS: Record<string, string> = {
  non_sse_empty_body: '上游返回了空响应体',
  non_sse_invalid_json: '上游返回了非 JSON 响应',
  non_sse_non_object: '上游 JSON 响应不是对象',
  sse_utf8_invalid: '流式响应 UTF-8 解码失败',
  sse_invalid_json: '流式事件数据不是合法 JSON',
  sse_non_object: '流式事件数据不是 JSON 对象',
};

function formatDebugErrorMessage(message: string | null | undefined): string | null {
  if (!message) return null;
  const trimmed = message.trim();
  if (!trimmed) return null;
  const match = trimmed.match(/^(family_model_provider_[a-z_]+)(?:\s*\(([^)]+)\))?$/);
  if (!match) return trimmed;
  const [, code, rawMeta] = match;
  const baseLabel = PROVIDER_ERROR_LABELS[code];
  if (!baseLabel) return trimmed;
  if (!rawMeta) return `${baseLabel}（${code}）`;
  const details: string[] = [];
  for (const part of rawMeta.split(',')) {
    const [key, value] = part.split('=').map((item) => item.trim());
    if (!key || !value) continue;
    if (key === 'reason') {
      details.push(INVALID_RESPONSE_REASON_LABELS[value] ?? value);
    } else if (key === 'http_status') {
      details.push(`HTTP ${value}`);
    } else if (key === 'content_type') {
      details.push(`Content-Type: ${value}`);
    } else if (key === 'events') {
      details.push(`已收到 ${value} 条事件`);
    }
  }
  return details.length > 0 ? `${baseLabel}（${details.join('，')}）` : `${baseLabel}（${code}）`;
}

const SUMMARY_VALUE_LABELS: Record<string, Record<string, string>> = {
  sideEffect: {
    read: '只读取',
    draft: '生成草稿',
    control: '流程控制',
    write: '会保存',
    update: '会更新',
    delete: '会删除',
    none: '无副作用',
  },
  permission: {
    member: '家庭成员',
    owner: '家庭主理人',
    admin: '家庭管理员',
    'family:read': '读取家庭数据',
    'family:write': '写入家庭数据',
    'family:draft': '生成家庭草稿',
    'family:control': '会话流程控制',
    'owner:write': '主理人配置权限',
    'member:read': '读取成员数据',
    'member:write': '写入成员数据',
  },
  routeStatus: {
    waiting_approval: '等待人工确认',
    auto_executed: '自动执行完成',
    no_change: '已是目标状态',
    execution_failed: '自动执行失败',
  },
  executionRoute: {
    manual_confirmation: '人工确认',
    policy_auto: '策略自动执行',
    policy_no_change: '策略判定无需变更',
  },
  intentClarity: {
    explicit_complete: '指令明确完整',
    explicit_context_resolved: '明确指令+上下文解析',
    explicit_incomplete: '明确指令但缺少参数',
    inferred: '推断意图',
  },
  policyKey: {
    'food.set_favorite': '食物收藏状态',
    'meal_log.rate_food': '餐食评分',
    'shopping_list.safe_write': '购物清单安全操作',
    'meal_log.simple_create': '简单餐食记录',
    'meal_plan.simple_create': '餐食计划安全操作',
  },
  policyReasonCodes: {
    action_not_allowed: '动作不在免确认白名单',
    skill_requires_confirmation: '能力固定需人工确认',
    intent_not_explicit: '意图清晰度未达标',
    intent_evidence_missing: '缺少关键意图证据',
    source_quote_mismatch: '原文引用未命中当前消息',
    source_value_mismatch: '引用值与草稿字段不一致',
    source_value_unverifiable: '引用原文无法验证目标值',
    resolution_source_untrusted: '实体来源不可信或受限',
    critical_default_used: '关键字段使用了默认值',
    ambiguity_present: '存在未消解歧义',
    batch_limit_exceeded: '超出自动执行数量上限',
    domain_constraint_failed: '未满足领域约束',
    revert_adapter_missing: '缺少可撤销适配器',
    continuation_not_allowed: '包含后续续跑步骤',
    composite_not_allowed: '包含组合变更',
    auto_execution_already_attempted: '本轮已触发过自动执行',
    target_already_satisfied: '目标已满足无需变更',
    target_changed_before_no_change: '加锁复核时目标已变化',
    no_change_target_lock_unavailable: '无法安全锁定目标复核',
    policy_commit_conflict_degraded: '提交冲突降级人工确认',
    policy_commit_validation_degraded: '校验失败降级人工确认',
    member_auto_execution_disabled: '已关闭低风险操作自动执行',
    member_inactive: '当前成员不可用',
  },
  draftType: {
    recipe: '菜谱',
    recipe_cook: '按菜谱做菜',
    meal_log: '餐食记录',
    meal_plan: '餐食计划',
    shopping_list: '采购清单',
    inventory_intake: '加入库存',
    inventory_operation: '库存变更',
    ingredient_profile: '食材信息',
    food_profile: '食物信息',
    family_memory: '家庭记忆',
  },
};

const SKILL_NAME_LABELS: Record<string, string> = {
  inventory: '库存分析',
  inventory_analysis: '库存查看与处理',
  'inventory-analysis': '库存查看与处理',
  meal_plan: '餐食安排',
  meal_planning: '餐食安排',
  'meal-planning': '餐食安排',
  shopping_list: '采购清单',
  'shopping-list': '采购清单',
  meal_log: '用餐记录',
  meal_record: '用餐记录',
  'meal-record': '用餐记录',
  food_profile: '食物资料',
  'food-profile': '食物资料',
  ingredient_profile: '食材资料',
  'ingredient-profile': '食材资料',
  recipe_draft: '菜谱整理',
  'recipe-draft': '菜谱整理',
  recipe_cook: '按菜谱做菜',
  'recipe-cook': '按菜谱做菜',
  cooking_assistant: '烹饪助手',
  'cooking-assistant': '烹饪助手',
  family_memory: '家庭记忆',
  'family-memory': '家庭记忆',
};

const TOOL_NAME_LABELS: Record<string, string> = {
  'skill.inject': '加载专项能力',
  'human.request_input': '向用户确认信息',
  'plan.update': '更新处理计划',
  'family.read_context': '读取家庭概况',
  'family_memory.read': '读取家庭记忆',
  'family_memory.create_draft': '生成家庭记忆草稿',
  'kitchen.read_planning_snapshot': '读取厨房安排快照',
  'inventory.read': '查询家庭库存',
  'inventory.read_summary': '查询家庭库存概览',
  'inventory.read_available_items': '查询可用库存',
  'inventory.read_expiring_items': '查询临期食材',
  'inventory.read_expired_items': '查询已过期食材',
  'inventory.read_low_stock_items': '查询低库存食材',
  'inventory.create_intake_draft': '生成加入库存草稿',
  'inventory.create_operation_draft': '生成库存变更草稿',
  'meal_plan.read_existing': '读取餐食计划',
  'meal_plan.read_by_id': '读取餐食计划详情',
  'meal_plan.recommend_today': '推荐今日餐食',
  'meal_plan.propose_from_inventory': '按库存生成菜单方案',
  'meal_plan.create_draft': '生成餐食计划草稿',
  'shopping.read': '读取购物清单',
  'shopping.read_pending': '读取待买清单',
  'shopping.read_by_id': '读取待买清单详情',
  'shopping.create_draft': '生成采购清单草稿',
  'meal_log.read_recent': '读取近期餐食记录',
  'meal_log.read_by_id': '读取餐食记录详情',
  'meal_log.create_draft': '生成餐食记录草稿',
  'recipe.search': '搜索菜谱',
  'recipe.read_by_id': '读取菜谱详情',
  'recipe.create_draft': '生成菜谱草稿',
  'recipe.preview_cook': '检查做菜所需库存',
  'recipe.batch_preview_cook': '批量检查做菜库存',
  'recipe.create_cook_draft': '生成做菜扣减草稿',
  'catalog.resolve': '批量匹配食材/食物',
  'food.search': '搜索食物',
  'food.read_by_id': '读取食物详情',
  'food.batch_resolve': '匹配家庭食物',
  'food_profile.create_draft': '生成食物资料草稿',
  'ingredient.search': '搜索食材',
  'ingredient.read_by_id': '读取食材详情',
  'ingredient.resolve_candidates': '匹配候选食材',
  'ingredient.batch_resolve': '批量匹配食材',
  'ingredient_profile.create_draft': '生成食材资料草稿',
  'purchasable.resolve_candidates': '匹配可购买项',
  'changeset.update_item': '更新组合方案条目',
  'changeset.remove_item': '移除组合方案条目',
  'changeset.submit': '提交组合方案草稿',
  'ui.propose_actions': '推荐页面操作',
  'workspace.read_artifact': '读取处理结果',
  'workspace.read_tape_entry': '读取会话记录',
};

const OPERATION_AND_APPROVAL_NAME_LABELS: Record<string, string> = {
  'changeset.generic_ref_dag': '组合方案单',
  'changeset.plan_and_shopping': '餐食计划与采购组合单',
  'approval.decision.followup': '确认后的回复',
  recorded_approval_decision: '记录确认结果',
  'meal_log.create': '创建餐食记录',
  'meal_log.update': '更新餐食记录',
  'meal_log.update_details': '更新餐食详情',
  'meal_log.rate_food': '评价餐食',
  'meal_log.update_composition': '修正餐食内容',
  'food_profile.create': '创建食物档案',
  'food.update': '更新食物档案',
  'food.favorite': '更新食物收藏',
  'ingredient_profile.create': '创建食材档案',
  'ingredient.create': '创建食材档案',
  'ingredient.update': '更新食材档案',
  'ingredient.transition_tracking_mode': '切换食材库存计量方式',
  'meal_plan.create': '安排餐食计划',
  'meal_plan.update': '调整餐食计划',
  'meal_plan.apply': '更新餐食计划',
  'shopping_list.create': '更新购物清单',
  'shopping_list.apply': '更新购物清单',
  'inventory_intake.apply': '入库与库存更新',
  'inventory.operation': '库存变更',
  'recipe.create': '保存菜谱',
  'recipe.update': '更新菜谱',
  'recipe.delete': '删除菜谱',
  'recipe.cook': '按菜谱做菜',
  'family_memory.create': '保存家庭记忆',
  'family_memory.update': '更新家庭记忆',
  'family_memory.delete': '删除家庭记忆',
};

const TOOL_NAME_UNDERSCORE_LABELS: Record<string, string> = Object.fromEntries(
  Object.entries(TOOL_NAME_LABELS).map(([dotName, label]) => [dotName.replace(/\./g, '_'), label]),
);

const IO_KEY_LABELS: Record<string, string> = {
  query: '关键词',
  q: '关键词',
  limit: '数量上限',
  offset: '偏移量',
  items: '条目列表',
  total: '总数',
  count: '数量',
  summary: '概览',
  draft: '草稿',
  draft_id: '草稿记录',
  draftId: '草稿记录',
  approval_id: '确认记录',
  approvalId: '确认记录',
  operations: '变更列表',
  action: '操作类型',
  date: '日期',
  start_date: '开始日期',
  end_date: '结束日期',
  target_date: '目标日期',
  targetDate: '目标日期',
  meal_type: '餐别',
  mealType: '餐别',
  food_id: '食物',
  foodId: '食物',
  food_ids: '食物列表',
  recipe_id: '菜谱',
  recipeId: '菜谱',
  ingredient_id: '食材',
  ingredientId: '食材',
  ingredient_ids: '食材列表',
  servings: '份数',
  shortages: '缺料清单',
  allow_partial_deduction: '允许按现有库存扣减',
  allowPartialInventoryDeduction: '允许按现有库存扣减',
  storage_location: '存放位置',
  status: '状态',
  cards: '结果卡片',
  card: '结果卡片',
  question: '确认问题',
  options: '候选项',
  steps: '步骤列表',
  title: '标题',
  skills: '专项能力',
  skill_names: '专项能力',
  names: '名称列表',
  candidates: '候选列表',
  matched: '已匹配',
  unmatched: '未匹配',
  memories: '家庭记忆',
  scope: '可见范围',
  content: '内容',
  notes: '备注',
  mood: '心情',
  rating: '评分',
  reason: '原因',
  message: '提示信息',
  message_id: '消息记录',
  run_id: '运行记录',
  changeset_id: '组合方案',
  intent_clarity: '意图清晰度',
  intentClarity: '意图清晰度',
  intent_evidence: '意图证据',
  intentEvidence: '意图证据',
  include_expired: '包含已过期',
  days_ahead: '提前天数',
  low_stock_only: '仅低库存',
  category: '分类',
  food_type: '食物类型',
  warnings: '提示',
  errors: '错误',
  recommendations: '推荐结果',
  inventory: '库存',
  meal_plans: '餐食计划',
  meal_logs: '餐食记录',
  shopping_items: '待买项',
};

function localizeIoKey(value: string) {
  const trimmed = value.trim();
  if (!trimmed) return value;
  return IO_KEY_LABELS[trimmed] ?? SUMMARY_KEY_LABELS[trimmed] ?? trimmed;
}

function localizeSkillOrToolName(value: string) {
  const trimmed = value.trim();
  if (!trimmed) return value;
  if (/^human_input(?:[-_]|$)/i.test(trimmed)) return '补充信息确认';
  if (trimmed.endsWith('.retry')) {
    const base = trimmed.slice(0, -'.retry'.length);
    const baseLabel = OPERATION_AND_APPROVAL_NAME_LABELS[base];
    if (baseLabel) return `重试${baseLabel}`;
  }
  return (
    TOOL_NAME_LABELS[trimmed]
    ?? OPERATION_AND_APPROVAL_NAME_LABELS[trimmed]
    ?? TOOL_NAME_UNDERSCORE_LABELS[trimmed]
    ?? SKILL_NAME_LABELS[trimmed]
    ?? trimmed
  );
}

const TOOL_SPAN_TYPES = new Set(['tool_call', 'script_call', 'skill_execution', 'skill_injection']);

function formatDuration(durationMs: number) {
  if (!Number.isFinite(durationMs) || durationMs <= 0) return '0ms';
  if (durationMs < 1000) return `${durationMs}ms`;
  if (durationMs < 60000) return `${(durationMs / 1000).toFixed(durationMs < 10000 ? 1 : 0)}s`;
  const minutes = Math.floor(durationMs / 60000);
  const seconds = Math.round((durationMs % 60000) / 1000);
  return `${minutes}m ${String(seconds).padStart(2, '0')}s`;
}

function formatTokenCount(value: number | null | undefined) {
  if (value === null || value === undefined || !Number.isFinite(value)) return '未记录';
  return new Intl.NumberFormat('zh-CN').format(value);
}

function formatCost(value: number | null | undefined) {
  if (value === null || value === undefined || !Number.isFinite(value)) return '未记录';
  return `$${value.toFixed(value < 0.01 ? 6 : 4)}`;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === 'object' && !Array.isArray(value));
}

function stringField(value: unknown, key: string): string | null {
  if (!isRecord(value)) return null;
  const field = value[key];
  return typeof field === 'string' && field.trim() ? field.trim() : null;
}

function uniqueStrings(values: Array<string | null | undefined>) {
  return Array.from(new Set(values.filter((value): value is string => Boolean(value))));
}

function toolNameFromItem(item: unknown): string | null {
  if (!isRecord(item)) return null;
  const direct = stringField(item, 'name')
    ?? stringField(item, 'tool')
    ?? stringField(item, 'functionName')
    ?? stringField(item, 'internal_code');
  if (direct) return direct;
  const fn = item.function;
  if (isRecord(fn)) return stringField(fn, 'name');
  return null;
}

function toolNamesFromItems(items: unknown[]) {
  return uniqueStrings(items.map(toolNameFromItem));
}

function isToolSpan(span: AiRunTraceTreeNode) {
  return TOOL_SPAN_TYPES.has(span.spanType);
}

function emptyTokenSummary(): TokenUsageSummary {
  return { inputTokens: 0, outputTokens: 0, totalTokens: 0, cachedTokens: 0, estimatedCostUsd: null, hasUsage: false };
}

function summarizeUsage(exchanges: AiRunLLMExchange[]): TokenUsageSummary {
  return exchanges.reduce<TokenUsageSummary>((summary, exchange) => {
    const inputTokens = exchange.inputTokens ?? 0;
    const outputTokens = exchange.outputTokens ?? 0;
    const totalTokens = exchange.totalTokens ?? inputTokens + outputTokens;
    const cachedTokens = exchange.cachedTokens ?? 0;
    const estimatedCostUsd = exchange.estimatedCostUsd ?? null;
    summary.inputTokens += inputTokens;
    summary.outputTokens += outputTokens;
    summary.totalTokens += totalTokens;
    summary.cachedTokens += cachedTokens;
    if (estimatedCostUsd !== null) {
      summary.estimatedCostUsd = (summary.estimatedCostUsd ?? 0) + estimatedCostUsd;
    }
    summary.hasUsage = summary.hasUsage
      || (exchange.inputTokens !== null && exchange.inputTokens !== undefined)
      || (exchange.outputTokens !== null && exchange.outputTokens !== undefined)
      || (exchange.totalTokens !== null && exchange.totalTokens !== undefined)
      || (exchange.cachedTokens !== null && exchange.cachedTokens !== undefined)
      || estimatedCostUsd !== null;
    return summary;
  }, emptyTokenSummary());
}

function TokenUsageChips({ summary, compact = false }: { summary: TokenUsageSummary; compact?: boolean }) {
  const cacheLabel = summary.cachedTokens > 0 ? `缓存 ${formatTokenCount(summary.cachedTokens)}` : '缓存未命中';
  return (
    <div className={`ai-debug-token-chips${compact ? ' is-compact' : ''}`} aria-label="文本用量">
      <span>输入 {summary.hasUsage ? formatTokenCount(summary.inputTokens) : '未记录'}</span>
      <span>输出 {summary.hasUsage ? formatTokenCount(summary.outputTokens) : '未记录'}</span>
      <span>总计 {summary.hasUsage ? formatTokenCount(summary.totalTokens) : '未记录'}</span>
      <span className={summary.cachedTokens > 0 ? 'is-cache-hit' : undefined}>{cacheLabel}</span>
      {!compact ? <span>费用 {formatCost(summary.estimatedCostUsd)}</span> : null}
    </div>
  );
}

function roundLabel(span: AiRunTraceTreeNode) {
  return span.roundIndex !== null && span.roundIndex !== undefined ? `第 ${span.roundIndex} 轮` : null;
}

function traceStepTitle(span: AiRunTraceTreeNode) {
  const round = roundLabel(span);
  const friendlyName = localizeSkillOrToolName(span.name);
  if (span.spanType === 'run') return span.name === 'initialize' ? '初始化处理' : '整次处理';
  if (span.spanType === 'graph_node') return `${round ? `${round} ` : ''}${span.name === 'orchestrator' ? '处理入口' : friendlyName}`;
  if (span.spanType === 'orchestrator_round') return `${round ? `${round} ` : ''}AI 决策`;
  if (span.spanType === 'approval_wait') return `等待用户确认：${friendlyName}`;
  if (span.spanType === 'approval_resume') return `确认后继续：${friendlyName}`;
  if (span.spanType === 'approval_followup') return '确认后的回复';
  if (span.spanType === 'human_input_wait') return '等待补充信息';
  if (span.spanType === 'human_input_resume') return '补充后继续处理';
  if (span.spanType === 'draft_publish') return '生成确认内容';
  if (span.spanType === 'tool_call') return `工具处理：${friendlyName}`;
  if (span.spanType === 'script_call') return `自动处理：${friendlyName}`;
  return `${TRACE_SPAN_TYPE_LABELS[span.spanType] ?? '处理步骤'}：${friendlyName}`;
}

function spanMeta(span: AiRunTraceTreeNode) {
  return [
    roundLabel(span),
    span.attemptIndex !== null && span.attemptIndex !== undefined ? `第 ${span.attemptIndex} 次` : null,
    formatDuration(span.durationMs),
  ].filter(Boolean).join(' · ');
}

function spanDisplayName(span: AiRunTraceTreeNode | undefined) {
  if (!span) return '未关联步骤';
  return traceStepTitle(span);
}

const LOCALIZABLE_SUMMARY_KEYS = new Set([
  'injectedSkills',
  'initialInjectedSkills',
  'readTools',
  'availableTools',
  'tool',
  'requested',
  'added',
  'alreadyInjected',
  'functionName',
]);

function formatSummaryValue(value: unknown, key?: string, options?: { isTerminalRun?: boolean }): string {
  if (key === 'status' || key === 'terminalStatus') return statusLabel(String(value), options);
  if (key && /(?:Id|ID|_id)$/.test(key)) return value ? '已关联' : '无';
  if (key && typeof value === 'string' && SUMMARY_VALUE_LABELS[key]?.[value]) return SUMMARY_VALUE_LABELS[key][value];
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (typeof value === 'number') return String(value);
  if (typeof value === 'string') {
    const trimmed = value.trim();
    if (!trimmed) return '空';
    return key && LOCALIZABLE_SUMMARY_KEYS.has(key) ? localizeSkillOrToolName(trimmed) : trimmed;
  }
  if (Array.isArray(value)) {
    if (value.length === 0) return '无';
    const simpleItems = value.filter((item) => ['string', 'number', 'boolean'].includes(typeof item));
    const maxInlineItems = key === 'policyReasonCodes' ? 8 : 3;
    if (simpleItems.length === value.length && simpleItems.length <= maxInlineItems) {
      return simpleItems
        .map((item) => {
          if (typeof item === 'string' && key) {
            if (key === 'inputKeys' || key === 'outputKeys') return localizeIoKey(item);
            if (SUMMARY_VALUE_LABELS[key]?.[item]) return SUMMARY_VALUE_LABELS[key][item];
            if (LOCALIZABLE_SUMMARY_KEYS.has(key)) return localizeSkillOrToolName(item);
          }
          return String(item);
        })
        .join('、');
    }
    return `${value.length} 项`;
  }
  if (value && typeof value === 'object') return `${Object.keys(value).length} 项`;
  return '无';
}

function summaryItems(summary: Record<string, unknown>, options?: { isTerminalRun?: boolean }) {
  // Iterate canonical `SUMMARY_KEY_LABELS` order rather than `Object.entries(summary)`
  // because MySQL JSON columns reorder object keys by `(len(key), key)`, which would
  // otherwise push longer policy telemetry keys (e.g. `policyReasonCodes`) past `.slice(0, 6)`.
  return Object.keys(SUMMARY_KEY_LABELS)
    .filter((key) => Object.prototype.hasOwnProperty.call(summary, key))
    .map((key) => [key, summary[key]] as const)
    .filter(([, value]) => value !== undefined && value !== null && value !== '')
    .slice(0, 6)
    .map(([key, value]) => ({
      key,
      label: SUMMARY_KEY_LABELS[key] ?? key,
      value: formatSummaryValue(value, key, options),
    }));
}

function buildExchangeDisplayInfo(
  exchange: AiRunLLMExchange,
  index: number,
  span?: AiRunTraceTreeNode,
): ExchangeDisplayInfo {
  const providerLabel = `第 ${exchange.providerRound} 轮处理 · 第 ${exchange.attemptIndex} 次`;
  const modeLabel = EXCHANGE_MODE_LABELS[exchange.mode] ?? '处理模式';
  const runtimeLabel = `${modeLabel} · ${exchange.model} · ${formatDuration(exchange.durationMs)}`;
  const spanLabel = spanDisplayName(span);
  const totalTokens = exchange.totalTokens ?? ((exchange.inputTokens ?? 0) + (exchange.outputTokens ?? 0));
  const tokenLabel = exchange.totalTokens !== null && exchange.totalTokens !== undefined ? ` · 用量 ${formatTokenCount(totalTokens)}` : '';
  return {
    title: `模型处理 ${index + 1}`,
    providerLabel,
    runtimeLabel,
    spanLabel,
    compactLabel: `模型处理 ${index + 1} · ${providerLabel}${tokenLabel} · ${statusLabel(exchange.status)}`,
  };
}

function flattenTraceTree(nodes: AiRunTraceTreeNode[]): AiRunTraceTreeNode[] {
  const items: AiRunTraceTreeNode[] = [];
  const walk = (node: AiRunTraceTreeNode) => {
    items.push(node);
    node.children.forEach(walk);
  };
  nodes.forEach(walk);
  return items;
}

function downloadTraceJson(runId: string, payload: unknown) {
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = `ai-run-trace-${runId}.json`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

function JsonBlock({ title, value }: { title: string; value: unknown }) {
  return (
    <details className="ai-debug-json-block">
      <summary>{title}</summary>
      <pre>{formatJson(value)}</pre>
    </details>
  );
}

function TraceSummary({
  inputSummary,
  outputSummary,
  isTerminalRun = false,
}: {
  inputSummary: Record<string, unknown>;
  outputSummary: Record<string, unknown>;
  isTerminalRun?: boolean;
}) {
  const inputItems = summaryItems(inputSummary, { isTerminalRun });
  const outputItems = summaryItems(outputSummary, { isTerminalRun });
  if (inputItems.length === 0 && outputItems.length === 0) return null;
  return (
    <div className="ai-debug-step-summary">
      {inputItems.length > 0 ? (
        <div>
          <strong>触发条件</strong>
          <div className="ai-debug-summary-chips">
            {inputItems.map((item) => (
              <span key={`input-${item.key}`}>{item.label}: {item.value}</span>
            ))}
          </div>
        </div>
      ) : null}
      {outputItems.length > 0 ? (
        <div>
          <strong>执行结果</strong>
          <div className="ai-debug-summary-chips">
            {outputItems.map((item) => (
              <span key={`output-${item.key}`}>{item.label}: {item.value}</span>
            ))}
          </div>
        </div>
      ) : null}
    </div>
  );
}

function ToolSpanSummary({ node, isTerminalRun = false }: { node: AiRunTraceTreeNode; isTerminalRun?: boolean }) {
  const inputKeys = Array.isArray(node.inputSummary['inputKeys'])
    ? node.inputSummary['inputKeys'].map((item) => localizeIoKey(String(item)))
    : [];
  const outputKeys = Array.isArray(node.outputSummary['outputKeys'])
    ? node.outputSummary['outputKeys'].map((item) => localizeIoKey(String(item)))
    : [];
  const sideEffect = formatSummaryValue(node.inputSummary['sideEffect'], 'sideEffect', { isTerminalRun });
  const permission = formatSummaryValue(node.inputSummary['permission'], 'permission', { isTerminalRun });
  const status = formatSummaryValue(node.outputSummary['status'] ?? node.status, 'status', { isTerminalRun });
  return (
    <div className="ai-debug-tool-run" aria-label={`${traceStepTitle(node)} 自动处理信息`}>
      <span>{node.spanType === 'script_call' ? '自动处理' : node.spanType === 'skill_injection' ? '功能' : '工具处理'}：{localizeSkillOrToolName(node.name)}</span>
      {inputKeys.length > 0 ? <span>涉及输入：{inputKeys.slice(0, 6).join('、')}{inputKeys.length > 6 ? ` +${inputKeys.length - 6}` : ''}</span> : null}
      {outputKeys.length > 0 ? <span>产生输出：{outputKeys.slice(0, 6).join('、')}{outputKeys.length > 6 ? ` +${outputKeys.length - 6}` : ''}</span> : null}
      <span>状态：{status}</span>
      {node.inputSummary['sideEffect'] ? <span>额外影响：{sideEffect}</span> : null}
      {node.inputSummary['permission'] ? <span>权限：{permission}</span> : null}
      {node.inputSummary['requiresConfirmation'] !== undefined ? <span>需要确认：{formatSummaryValue(node.inputSummary['requiresConfirmation'])}</span> : null}
    </div>
  );
}

function computeRunDurationMs(roots: AiRunTraceTreeNode[], spans: AiRunTraceTreeNode[]): number {
  const enclosingRun = spans.find((span) => span.spanType === 'run' && span.name !== 'initialize');
  if (enclosingRun) return enclosingRun.durationMs;
  const rootDurationSum = roots.reduce((total, node) => total + Math.max(0, node.durationMs), 0);
  const maxSpanDuration = spans.reduce((max, span) => Math.max(max, span.durationMs), 0);
  return Math.max(rootDurationSum, maxSpanDuration);
}

function TraceOverview({
  roots,
  spans,
  exchanges,
  isTerminalRun = false,
}: {
  roots: AiRunTraceTreeNode[];
  spans: AiRunTraceTreeNode[];
  exchanges: AiRunLLMExchange[];
  isTerminalRun?: boolean;
}) {
  const failedSpanCount = spans.filter((span) => span.status === 'failed' || span.errorCode || span.errorMessage).length;
  const failedExchangeCount = exchanges.filter((exchange) => exchange.status === 'failed' || exchange.errorCode || exchange.errorMessage).length;
  const failedCount = failedSpanCount + failedExchangeCount;
  const waitingCount = isTerminalRun ? 0 : spans.filter((span) => span.status === 'waiting').length;
  const toolCount = spans.filter((span) => span.spanType === 'tool_call' || span.spanType === 'script_call').length;
  const tokenSummary = summarizeUsage(exchanges);
  const runDuration = computeRunDurationMs(roots, spans);
  return (
    <div className="ai-debug-overview-panel" aria-label="处理流程概览">
      <div className="ai-debug-overview-section">
        <strong className="ai-debug-overview-label">执行概览</strong>
        <div className="ai-debug-overview">
          <span>总耗时 {formatDuration(runDuration)}</span>
          <span>处理步骤 {spans.length}</span>
          <span>模型处理 {exchanges.length}</span>
          <span>工具处理 {toolCount}</span>
          {waitingCount > 0 ? <span>等待 {waitingCount}</span> : null}
          <span className={failedCount > 0 ? 'is-danger' : 'is-muted'}>异常 {failedCount}</span>
        </div>
      </div>
      <div className="ai-debug-overview-section">
        <strong className="ai-debug-overview-label">文本用量</strong>
        <TokenUsageChips summary={tokenSummary} />
      </div>
    </div>
  );
}

function ModelTraceSummaryState({ loading, error }: { loading: boolean; error: unknown }) {
  if (loading) {
    return <div className="ai-debug-lazy-panel">正在加载模型处理摘要…</div>;
  }
  if (!error) return null;
  const isPermissionDenied = isApiError(error) && error.status === 403;
  return (
    <div className="ai-debug-lazy-panel is-error">
      <div>
        <strong>{isPermissionDenied ? '当前账号无权查看模型处理摘要' : '模型处理摘要加载失败'}</strong>
        <span>{isPermissionDenied ? '模型处理详情仅限家庭主理人查看。' : error instanceof Error ? error.message : '请稍后重试。'}</span>
      </div>
    </div>
  );
}

function TraceNode({
  runId,
  familyScope,
  node,
  exchangesBySpanId,
  exchangeDisplayById,
  isTerminalRun = false,
  depth = 0,
}: {
  runId: string;
  familyScope: string | null;
  node: AiRunTraceTreeNode;
  exchangesBySpanId: Map<string, AiRunLLMExchange[]>;
  exchangeDisplayById: Map<string, ExchangeDisplayInfo>;
  isTerminalRun?: boolean;
  depth?: number;
}) {
  const linkedExchanges = exchangesBySpanId.get(node.spanId) ?? [];
  const hasDetails = Object.keys(node.inputSummary ?? {}).length > 0 || Object.keys(node.outputSummary ?? {}).length > 0;
  const isErrorNode = Boolean(node.status === 'failed' || node.errorCode || node.errorMessage);
  const isHistoricalWaiting = isTerminalRun && node.status === 'waiting';
  const dotStatusClass = isHistoricalWaiting ? 'is-historical-waiting' : `is-${node.status}`;
  return (
    <li className={`ai-debug-span is-${node.status}${isHistoricalWaiting ? ' is-historical-waiting' : ''}${isErrorNode ? ' is-error-node' : ''}`} style={{ '--ai-debug-depth': depth } as CSSProperties}>
      <div className="ai-debug-span-main">
        <span className={`ai-debug-status-dot ${dotStatusClass}`} aria-hidden="true" />
        <div>
          <strong>{traceStepTitle(node)}</strong>
          <span>{spanMeta(node)}</span>
        </div>
        <em>{statusLabel(node.status, { isTerminalRun })}</em>
      </div>
      {node.errorCode || node.errorMessage ? (
        <p className="ai-debug-error-line">
          {node.errorCode ? <code>{node.errorCode}</code> : null}
          {node.errorMessage ? <span>{formatDebugErrorMessage(node.errorMessage)}</span> : null}
        </p>
      ) : null}
      {hasDetails ? (
        <details className="ai-debug-step-disclosure" open={isErrorNode}>
          <summary className="ai-debug-step-disclosure-summary">
            <span>{isToolSpan(node) ? '查看输入与结果明细' : '查看步骤明细'}</span>
            <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <polyline points="6 9 12 15 18 9" />
            </svg>
          </summary>
          <div className="ai-debug-span-details">
            {isToolSpan(node) ? <ToolSpanSummary node={node} isTerminalRun={isTerminalRun} /> : null}
            <TraceSummary inputSummary={node.inputSummary} outputSummary={node.outputSummary} isTerminalRun={isTerminalRun} />
            <div className="ai-debug-span-json">
              <JsonBlock title="触发信息" value={node.inputSummary} />
              <JsonBlock title="结果信息" value={node.outputSummary} />
            </div>
          </div>
        </details>
      ) : null}
      {linkedExchanges.length > 0 ? (
        <div className="ai-debug-inline-exchanges" aria-label="相关模型处理">
          {linkedExchanges.map((exchange) => (
            <details key={exchange.id} className={`ai-debug-inline-exchange is-${exchange.status}`}>
              <summary>
                <span>{exchangeDisplayById.get(exchange.id)?.compactLabel ?? `模型处理 · ${statusLabel(exchange.status, { isTerminalRun })}`}</span>
                <em>展开明细</em>
              </summary>
              <ExchangeCard
                runId={runId}
                familyScope={familyScope}
                exchange={exchange}
                display={exchangeDisplayById.get(exchange.id) ?? buildExchangeDisplayInfo(exchange, 0)}
              />
            </details>
          ))}
        </div>
      ) : null}
      {node.children.length > 0 ? (
        <ol className="ai-debug-tree">
          {node.children.map((child) => (
            <TraceNode key={child.id} runId={runId} familyScope={familyScope} node={child} exchangesBySpanId={exchangesBySpanId} exchangeDisplayById={exchangeDisplayById} isTerminalRun={isTerminalRun} depth={depth + 1} />
          ))}
        </ol>
      ) : null}
    </li>
  );
}

function ToolSummaryList({ title, names, count, emptyLabel }: { title: string; names: string[]; count: number; emptyLabel: string }) {
  return (
    <div className="ai-debug-tool-list">
      <strong>{title}</strong>
      {count > 0 ? (
        <div className="ai-debug-tool-pills">
          {names.slice(0, 10).map((name) => <span key={name}>{localizeSkillOrToolName(name)}</span>)}
          {names.length === 0 ? <span>{count} 项</span> : null}
          {count > Math.max(names.length, 10) ? <em>还有 {count - Math.max(names.length, 10)} 个</em> : null}
        </div>
      ) : (
        <p>{emptyLabel}</p>
      )}
    </div>
  );
}

function LazyExchangeJsonBlock({
  runId,
  familyScope,
  exchangeId,
  title,
  selectValue,
}: {
  runId: string;
  familyScope: string | null;
  exchangeId: string;
  title: string;
  selectValue: (exchange: AiRunLLMExchange) => unknown;
}) {
  const [open, setOpen] = useState(false);
  const detailQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.aiRunLlmExchange(runId, exchangeId)),
    queryFn: ({ signal }) => api.getAiRunLlmExchange(runId, exchangeId, signal ? { signal } : undefined),
    enabled: open,
    staleTime: 5 * 60 * 1000,
  });
  let content: string;
  if (!open) {
    content = '展开后加载。';
  } else if (detailQuery.isLoading) {
    content = '正在加载…';
  } else if (detailQuery.error) {
    content = detailQuery.error instanceof Error ? detailQuery.error.message : '加载失败，请稍后重试。';
  } else {
    content = formatJson(detailQuery.data ? selectValue(detailQuery.data) : null);
  }
  return (
    <details className="ai-debug-json-block" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>{title}</summary>
      <pre>{content}</pre>
    </details>
  );
}

function ExchangeCard({
  runId,
  familyScope,
  exchange,
  display,
}: {
  runId: string;
  familyScope: string | null;
  exchange: AiRunLLMExchange;
  display: ExchangeDisplayInfo;
}) {
  const tokenSummary = summarizeUsage([exchange]);
  const requestToolNames = exchange.requestToolNames.length > 0 ? exchange.requestToolNames : toolNamesFromItems(exchange.requestTools);
  const responseToolNames = exchange.responseToolCallNames.length > 0 ? exchange.responseToolCallNames : toolNamesFromItems(exchange.responseToolCalls);
  const requestToolCount = exchange.requestToolCount ?? requestToolNames.length;
  const responseToolCallCount = exchange.responseToolCallCount ?? responseToolNames.length;
  return (
    <article className={`ai-debug-exchange is-${exchange.status}`}>
      <header>
        <div>
          <strong>{display.title}</strong>
          <span>{display.runtimeLabel}</span>
          <span>{display.providerLabel}</span>
          <span>{display.spanLabel}</span>
          <span>
            请求 {exchange.requestBytes} 字节{exchange.requestTruncated ? ' · 已截断' : ''}
            {' · '}
            响应 {exchange.responseBytes} 字节{exchange.responseTruncated ? ' · 已截断' : ''}
          </span>
        </div>
        <em>{statusLabel(exchange.status)}</em>
      </header>
      <TokenUsageChips summary={tokenSummary} />
      {exchange.errorCode || exchange.errorMessage ? (
        <p className="ai-debug-error-line">
          {exchange.errorCode ? <code>{exchange.errorCode}</code> : null}
          {exchange.errorMessage ? <span>{formatDebugErrorMessage(exchange.errorMessage)}</span> : null}
        </p>
      ) : null}
      <div className="ai-debug-exchange-tool-summary">
        <span>可用处理方式 {requestToolCount}</span>
        <span>AI 生成的操作 {responseToolCallCount}</span>
        {responseToolNames.length > 0 ? <strong>{responseToolNames.slice(0, 4).map(localizeSkillOrToolName).join('、')}{responseToolNames.length > 4 ? ` +${responseToolNames.length - 4}` : ''}</strong> : null}
      </div>
      <div className="ai-debug-tool-grid">
        <ToolSummaryList title="可用处理方式" names={requestToolNames} count={requestToolCount} emptyLabel="本轮没有可用处理方式。" />
        <ToolSummaryList title="AI 生成的操作" names={responseToolNames} count={responseToolCallCount} emptyLabel="本轮没有生成操作。" />
      </div>
      <details className="ai-debug-raw-group">
        <summary className="ai-debug-raw-group-summary">原始调试数据（10 项）</summary>
        <div className="ai-debug-json-grid">
          <LazyExchangeJsonBlock runId={runId} familyScope={familyScope} exchangeId={exchange.id} title="请求消息" selectValue={(detail) => detail.requestMessages} />
          <LazyExchangeJsonBlock runId={runId} familyScope={familyScope} exchangeId={exchange.id} title="可用处理方式详情" selectValue={(detail) => detail.requestTools} />
          <LazyExchangeJsonBlock runId={runId} familyScope={familyScope} exchangeId={exchange.id} title="请求设置详情" selectValue={(detail) => detail.requestOptions} />
          <JsonBlock title="请求内容概览" value={{
            originalDigest: exchange.requestOriginalDigest,
            originalBytes: exchange.requestOriginalBytes,
            storedDigest: exchange.requestDigest,
            storedBytes: exchange.requestBytes,
            truncated: exchange.requestTruncated,
          }} />
          <LazyExchangeJsonBlock runId={runId} familyScope={familyScope} exchangeId={exchange.id} title="响应消息详情" selectValue={(detail) => detail.responseMessage} />
          <LazyExchangeJsonBlock runId={runId} familyScope={familyScope} exchangeId={exchange.id} title="响应文本详情" selectValue={(detail) => detail.responseText} />
          <LazyExchangeJsonBlock runId={runId} familyScope={familyScope} exchangeId={exchange.id} title="AI 生成的操作详情" selectValue={(detail) => detail.responseToolCalls} />
          <LazyExchangeJsonBlock runId={runId} familyScope={familyScope} exchangeId={exchange.id} title="文本用量详情" selectValue={(detail) => detail.tokenUsage} />
          <JsonBlock title="回复内容概览" value={{
            originalDigest: exchange.responseOriginalDigest,
            originalBytes: exchange.responseOriginalBytes,
            storedDigest: exchange.responseDigest,
            storedBytes: exchange.responseBytes,
            truncated: exchange.responseTruncated,
          }} />
          <LazyExchangeJsonBlock runId={runId} familyScope={familyScope} exchangeId={exchange.id} title="分段响应详情" selectValue={(detail) => detail.streamChunks} />
        </div>
      </details>
    </article>
  );
}

export function AiRunDebugDrawer({ runId, familyId, open, onClose, reasoningEntries = [] }: AiRunDebugDrawerProps) {
  const familyScope = useFamilyIdScope(familyId?.trim() || undefined);
  const [activeTab, setActiveTab] = useState<DebugTab>('timeline');

  useEffect(() => {
    setActiveTab('timeline');
  }, [runId, open]);
  const enabled = Boolean(open && runId);
  const traceQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.aiRunTraceTree(runId)),
    queryFn: ({ signal }) => api.getAiRunTraceTree(runId as string, signal ? { signal } : undefined),
    enabled,
  });
  const exchangesQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.aiRunLlmExchanges(runId, false)),
    queryFn: ({ signal }) => api.getAiRunLlmExchanges(runId as string, { includePayload: false, ...(signal ? { signal } : {}) }),
    enabled,
  });
  const spans = useMemo(() => flattenTraceTree(traceQuery.data?.tree ?? []), [traceQuery.data?.tree]);
  const spanBySpanId = useMemo(() => new Map(spans.map((span) => [span.spanId, span])), [spans]);
  const exchangesBySpanId = useMemo(() => {
    const grouped = new Map<string, AiRunLLMExchange[]>();
    for (const exchange of exchangesQuery.data?.exchanges ?? []) {
      if (!exchange.spanId) continue;
      const list = grouped.get(exchange.spanId) ?? [];
      list.push(exchange);
      grouped.set(exchange.spanId, list);
    }
    return grouped;
  }, [exchangesQuery.data?.exchanges]);
  const exchanges = exchangesQuery.data?.exchanges ?? [];
  const exchangeDisplayById = useMemo(() => {
    const displayById = new Map<string, ExchangeDisplayInfo>();
    (exchangesQuery.data?.exchanges ?? []).forEach((exchange, index) => {
      displayById.set(
        exchange.id,
        buildExchangeDisplayInfo(exchange, index, exchange.spanId ? spanBySpanId.get(exchange.spanId) : undefined),
      );
    });
    return displayById;
  }, [exchangesQuery.data?.exchanges, spanBySpanId]);
  const failedSpans = useMemo(() => spans.filter((span) => span.status === 'failed' || span.errorCode || span.errorMessage), [spans]);
  const failedExchanges = useMemo(
    () => (exchangesQuery.data?.exchanges ?? []).filter((exchange) => exchange.status === 'failed' || exchange.errorCode || exchange.errorMessage),
    [exchangesQuery.data?.exchanges],
  );
  const isLoading = traceQuery.isLoading;
  const error = traceQuery.error ?? null;
  const isPermissionDenied = isApiError(error) && error.status === 403;
  const exchangeError = exchangesQuery.error ?? null;
  const normalizedRunStatus = (traceQuery.data?.status ?? '').toLowerCase();
  const isTerminalRun = normalizedRunStatus === 'completed' || normalizedRunStatus === 'failed' || normalizedRunStatus === 'cancelled';
  const tracePayload = {
    runId,
    exportedAt: new Date().toISOString(),
    traceTree: traceQuery.data ?? null,
    traceSpans: spans,
    llmExchanges: exchangesQuery.data ?? null,
    reasoningEntries,
    traceConfig: {
      traceId: traceQuery.data?.traceId || exchangesQuery.data?.traceId || '',
      spanCount: spans.length,
      toolSpanCount: spans.filter(isToolSpan).length,
      llmExchangeCount: exchanges.length,
      reasoningCount: reasoningEntries.length,
      tokenUsage: summarizeUsage(exchanges),
    },
  };
  const totalReasoningDurationMs = useMemo(() => {
    let total = 0;
    let hasDuration = false;
    for (const entry of reasoningEntries) {
      if (typeof entry.durationMs === 'number' && Number.isFinite(entry.durationMs) && entry.durationMs >= 0) {
        total += entry.durationMs;
        hasDuration = true;
      }
    }
    return hasDuration ? total : null;
  }, [reasoningEntries]);

  if (!open || !runId) return null;

  return (
    <WorkspaceOverlayFrame portal rootClassName="ai-debug-drawer-root" onClose={onClose}>
      <WorkspaceDrawer
        title="处理详情"
        eyebrow="AI 处理记录"
        description="查看本次 AI 处理过程和结果。"
        closeLabel="关闭"
        closeAriaLabel="关闭处理详情"
        className="ai-debug-drawer"
        onClose={onClose}
      >
        <div className="ai-debug-toolbar">
          <div className="ai-debug-tabs" role="tablist" aria-label="处理详情视图">
            {DEBUG_TABS.map((tab) => (
              <button
                key={tab.key}
                className={activeTab === tab.key ? 'active' : ''}
                type="button"
                role="tab"
                aria-selected={activeTab === tab.key}
                onClick={() => setActiveTab(tab.key)}
              >
                {tab.label}
              </button>
            ))}
          </div>
          <button className="ghost-button ai-debug-export" type="button" disabled={isLoading || Boolean(error)} onClick={() => downloadTraceJson(runId, tracePayload)}>
            导出处理记录
          </button>
        </div>
        {isLoading ? (
          <div className="ai-debug-state">正在加载处理详情…</div>
        ) : error ? (
          <div className="ai-debug-state is-error">
            <strong>{isPermissionDenied ? '当前账号无权查看完整处理详情' : '处理详情加载失败'}</strong>
            <span>{isPermissionDenied ? '完整 AI 处理记录仅限家庭主理人查看。' : error instanceof Error ? error.message : '请稍后重试。'}</span>
          </div>
        ) : activeTab === 'timeline' ? (
          (traceQuery.data?.tree.length || reasoningEntries.length > 0) ? (
            <div className="ai-debug-timeline">
              {traceQuery.data?.tree.length ? <TraceOverview roots={traceQuery.data.tree} spans={spans} exchanges={exchanges} isTerminalRun={isTerminalRun} /> : null}
              {(failedSpans.length > 0 || failedExchanges.length > 0) ? (
                <div className="ai-debug-error-pin" role="alert">
                  <span>
                    <strong>发现 {failedSpans.length + failedExchanges.length} 处异常：</strong>
                    {formatDebugErrorMessage(failedSpans.find((span) => span.errorMessage)?.errorMessage ?? failedExchanges.find((exchange) => exchange.errorMessage)?.errorMessage) || '部分步骤未能顺利完成'}
                  </span>
                  <button
                    type="button"
                    className="ghost-button ai-debug-error-pin-btn"
                    onClick={() => setActiveTab('errors')}
                  >
                    查看异常
                  </button>
                </div>
              ) : null}
              {reasoningEntries.length > 0 ? (
                <details className="ai-debug-reasoning-panel">
                  <summary className="ai-debug-reasoning-summary">
                    <span>
                      模型原始思考（{reasoningEntries.length} 段
                      {totalReasoningDurationMs !== null ? ` · ${formatDebugReasoningDuration(totalReasoningDurationMs)}` : ''}）
                    </span>
                    <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <polyline points="6 9 12 15 18 9" />
                    </svg>
                  </summary>
                  <div className="ai-debug-reasoning-list">
                    {reasoningEntries.map((entry, index) => (
                      <article key={entry.id} className="ai-debug-reasoning-item" data-debug-reasoning-id={entry.id}>
                        <div className="ai-debug-reasoning-item-head">
                          <strong>第 {index + 1} 段思考</strong>
                          <span>
                            {entry.status === 'thinking'
                              ? '思考中'
                              : entry.durationMs != null
                                ? formatDebugReasoningDuration(entry.durationMs)
                                : '思考记录'}
                          </span>
                        </div>
                        <pre className="ai-debug-reasoning-text">{entry.text}</pre>
                      </article>
                    ))}
                  </div>
                </details>
              ) : null}
              {traceQuery.data?.tree.length ? (
                <>
                  <ModelTraceSummaryState loading={exchangesQuery.isLoading} error={exchangeError} />
                  <ol className="ai-debug-tree">
                    {traceQuery.data.tree.map((node) => (
                      <TraceNode key={node.id} runId={runId} familyScope={familyScope} node={node} exchangesBySpanId={exchangesBySpanId} exchangeDisplayById={exchangeDisplayById} isTerminalRun={isTerminalRun} />
                    ))}
                  </ol>
                </>
              ) : null}
            </div>
          ) : (
            <div className="ai-debug-state">还没有处理步骤。</div>
          )
        ) : (
          <div className="ai-debug-errors">
            {failedSpans.length === 0 && failedExchanges.length === 0 ? (
              <div className="ai-debug-state">没有发现异常。</div>
            ) : null}
            {failedSpans.map((span) => (
              <article key={span.id} className="ai-debug-error-card">
                <strong>{localizeSkillOrToolName(span.name)}</strong>
                <span>{TRACE_SPAN_TYPE_LABELS[span.spanType] ?? '处理步骤'} · {statusLabel(span.status)} · {span.durationMs}ms</span>
                {span.errorCode ? <code>{span.errorCode}</code> : null}
                {span.errorMessage ? <p>{formatDebugErrorMessage(span.errorMessage)}</p> : null}
              </article>
            ))}
            {failedExchanges.map((exchange) => (
              <article key={exchange.id} className="ai-debug-error-card">
                <strong>{exchangeDisplayById.get(exchange.id)?.title ?? '模型处理'}</strong>
                <span>{EXCHANGE_MODE_LABELS[exchange.mode] ?? '处理模式'} · {exchange.model} · {exchange.durationMs}ms</span>
                <span>{exchangeDisplayById.get(exchange.id)?.providerLabel ?? `第 ${exchange.providerRound} 轮处理 · 第 ${exchange.attemptIndex} 次`}</span>
                {exchange.errorCode ? <code>{exchange.errorCode}</code> : null}
                {exchange.errorMessage ? <p>{formatDebugErrorMessage(exchange.errorMessage)}</p> : null}
              </article>
            ))}
          </div>
        )}
      </WorkspaceDrawer>
    </WorkspaceOverlayFrame>
  );
}
