import React, { act } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../../api/client';
import { mediaApi } from '../../../api/mediaApi';
import type { AiApprovalRequest, AiResultCard, Food, Ingredient, MediaAsset, Member } from '../../../api/types';
import { cleanupTestDomAndMocks, flushAsync, renderWithQuery, waitForAsync } from '../../../test/renderWithQuery';
import { AiConversationMediaProvider } from '../draft-ui/AiConversationMediaContext';
import { ResultCard } from '../timeline/AiResultCards';
import { MessageBubble } from '../timeline/AiConversationThread';
import { ApprovalPanel } from './AiApprovalPanel';
import { approval, mealPlanApproval, qualityMetrics, recipeDraft, shoppingApproval } from '../workspace/aiWorkspaceTestFixtures';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function recipeOperationApproval(action: 'update' | 'delete', overrides: Partial<AiApprovalRequest> = {}): AiApprovalRequest {
  const beforeRecipe = recipeDraft('番茄鸡蛋面');
  const draft = {
    draftType: 'recipe',
    schemaVersion: 'recipe_operation.v1',
    action,
    targetId: 'recipe-tomato-noodle',
    before: {
      ...beforeRecipe,
      favorite: false,
      media_ids: ['media-recipe-1'],
      deleteImpact: {
        linkedFoodCount: 1,
        planItemCount: 2,
        cookLogCount: 3,
        mediaCount: 1,
      },
    },
    payload: action === 'delete'
        ? { reason: '重复菜谱' }
        : {
            ...recipeDraft('番茄鸡蛋面升级版'),
            ingredient_items: [
              { ingredient_id: 'ingredient-tomato', ingredient_name: '番茄', quantity: 2, unit: '个', note: '切块' },
            ],
            steps: [
              { title: '备菜', text: '番茄切块。', icon: 'bowl', summary: '备菜', estimated_minutes: 5, tip: '', key_points: ['切块'] },
              { title: '烹调', text: '中火煮熟。', icon: 'pan', summary: '烹调', estimated_minutes: 10, tip: '', key_points: ['中火'] },
            ],
          },
  };
  return approval({
    approval_type: `recipe.${action}`,
    title: action === 'delete' ? '确认删除菜谱' : '确认修改菜谱',
    approve_label: action === 'delete' ? '删除菜谱' : '修改菜谱',
    reject_label: '暂不处理',
    draft_schema_version: 'recipe_operation.v1',
    field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
    initial_values: { draft },
    submitted_values: {},
    ...overrides,
  });
}

function recipeCookApproval(
  draftOverrides: Record<string, unknown> = {},
  overrides: Partial<AiApprovalRequest> = {},
  schemaVersion: 'recipe_cook_operation.v2' | 'unknown' = 'recipe_cook_operation.v2',
): AiApprovalRequest {
  const draft = {
    draftType: 'recipe_cook',
    ...(schemaVersion === 'recipe_cook_operation.v2' ? { schemaVersion } : {}),
    recipeId: 'recipe-tomato-egg',
    title: '番茄炒蛋',
    expectedRowVersion: 1,
    before: {
      recipeId: 'recipe-tomato-egg',
      title: '番茄炒蛋',
      defaultServings: 2,
      updatedAt: '2026-06-10T00:00:00Z',
      linkedPlanItem: {
        plan_date: '2026-06-12',
        meal_type: 'dinner',
        food_name: '番茄炒蛋',
        status: 'planned',
      },
    },
    servings: 2,
    date: '2026-06-12',
    mealType: 'dinner',
    participantUserIds: ['user-1'],
    notes: '少油',
    planItemId: 'plan-item-1',
    expectedPlanItemRowVersion: 1,
    resultNote: '口味刚好',
    adjustments: '鸡蛋多加一个',
    rating: 5,
    previewItems: [
      {
        ingredient_id: 'ingredient-tomato',
        ingredient_name: '番茄',
        requested_quantity: 2,
        unit: '个',
        batches: [
          {
            inventory_item_id: 'inventory-tomato-1',
            quantity: 2,
            unit: '个',
            purchase_date: '2026-06-08',
            expiry_date: '2026-06-15',
            storage_location: '冷藏',
          },
        ],
      },
    ],
    shortages: [],
    ...draftOverrides,
  };
  return approval({
    approval_type: 'recipe.cook',
    title: '确认做菜执行',
    approve_label: '确认做菜',
    reject_label: '暂不执行',
    draft_schema_version: schemaVersion === 'recipe_cook_operation.v2' ? schemaVersion : null,
    field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
    initial_values: { draft },
    submitted_values: {},
    ...overrides,
  });
}

function makeRecipeCookApproval(
  schemaVersion: 'recipe_cook_operation.v2' | 'unknown',
  draftOverrides: Record<string, unknown> = {},
) {
  return recipeCookApproval(draftOverrides, {}, schemaVersion);
}

function mealPlanOperationApproval(overrides: Partial<AiApprovalRequest> = {}): AiApprovalRequest {
  const draft = {
    draftType: 'meal_plan',
    schemaVersion: 'meal_plan_operation.v1',
    operations: [
      {
        operationId: 'ai-op-create',
        action: 'create',
        payload: {
          date: '2026-06-11',
          mealType: 'breakfast',
          title: '蓝莓酸奶',
          foodId: 'food-yogurt',
          reason: '快手早餐',
          missingIngredients: [],
        },
      },
      {
        operationId: 'ai-op-update',
        action: 'update',
        targetId: 'plan-item-1',
        expectedRowVersion: 1,
        before: {
          date: '2026-06-12',
          mealType: 'dinner',
          title: '番茄炒蛋',
          foodId: 'food-tomato-egg',
          status: 'planned',
        },
        payload: {
          date: '2026-06-12',
          mealType: 'lunch',
          title: '牛肉面',
          foodId: 'food-noodle',
          reason: '中午更合适',
          missingIngredientItems: [{ ingredientId: 'ingredient-beef', name: '牛肉', quantity: 200, unit: 'g' }],
        },
      },
      {
        operationId: 'ai-op-status',
        action: 'set_status',
        targetId: 'plan-item-2',
        expectedRowVersion: 1,
        before: {
          date: '2026-06-13',
          mealType: 'dinner',
          title: '白粥',
          status: 'planned',
        },
        payload: { status: 'cooked', reason: '已经做完' },
      },
      {
        operationId: 'ai-op-delete',
        action: 'delete',
        targetId: 'plan-item-3',
        expectedRowVersion: 1,
        before: {
          date: '2026-06-14',
          mealType: 'lunch',
          title: '蔬菜沙拉',
          foodId: 'food-salad',
          status: 'planned',
        },
        payload: { reason: '当天外出' },
      },
    ],
  };
  return approval({
    approval_type: 'meal_plan.apply',
    title: '确认修改餐食计划',
    approve_label: '修改计划',
    reject_label: '暂不修改',
    draft_schema_version: 'meal_plan_operation.v1',
    field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
    initial_values: { draft },
    submitted_values: {},
    ...overrides,
  });
}

function mealLogApproval(payloadOverrides: Record<string, unknown> = {}, overrides: Partial<AiApprovalRequest> = {}): AiApprovalRequest {
  const draft = {
    draftType: 'meal_log',
    schemaVersion: 'meal_log_operation.v1',
    action: 'create',
    payload: {
      date: '2026-06-10',
      mealType: 'dinner',
      foods: [{ foodId: 'food-tomato-egg', name: '番茄炒蛋', servings: 1, note: '少油' }],
      participantUserIds: ['user-1'],
      mediaIds: ['media-1'],
      mood: '满足',
      notes: '晚餐记录',
      ...payloadOverrides,
    },
  };
  return approval({
    approval_type: 'meal_log.create',
    title: '确认创建餐食记录',
    approve_label: '写入餐食记录',
    reject_label: '暂不写入',
    draft_schema_version: 'meal_log_operation.v1',
    field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
    initial_values: { draft },
    submitted_values: {},
    ...overrides,
  });
}

function mealLogOperationCreateApproval(): AiApprovalRequest {
  return mealLogApproval({
    date: '2026-06-11',
    mealType: 'breakfast',
    foods: [{ foodId: 'food-yogurt', name: '蓝莓酸奶', servings: 1, note: '加坚果' }],
    participantUserIds: ['user-1'],
    mediaIds: [],
    mood: '清淡',
    notes: '早餐记录',
  });
}

function mealLogUpdateDetailsApproval(): AiApprovalRequest {
  const draft = {
    draftType: 'meal_log',
    schemaVersion: 'meal_log_operation.v1',
    action: 'update_details',
    targetId: 'meal-log-1',
    before: {
      id: 'meal-log-1',
      date: '2026-06-10',
      mealType: 'dinner',
      foods: [{ id: 'entry-tomato-egg', foodName: '番茄炒蛋', servings: 1 }],
      participantUserIds: ['user-1'],
      mediaIds: [],
      mood: '',
      notes: '原备注',
    },
    payload: {
      participantUserIds: ['user-1', 'user-friend'],
      notes: '补充后的备注',
      mood: '聚餐',
      mediaIds: ['media-dinner-1'],
    },
  };
  return approval({
    approval_type: 'meal_log.update',
    title: '确认补充餐食记录',
    approve_label: '更新餐食记录',
    reject_label: '暂不更新',
    draft_schema_version: 'meal_log_operation.v1',
    field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
    initial_values: { draft },
    submitted_values: {},
  });
}

function mealLogRatingApproval(): AiApprovalRequest {
  const draft = {
    draftType: 'meal_log',
    schemaVersion: 'meal_log_operation.v1',
    action: 'rate_food',
    targetId: 'meal-log-1',
    before: {
      id: 'meal-log-1',
      date: '2026-06-10',
      mealType: 'dinner',
      foods: [{ id: 'entry-tomato-egg', foodName: '番茄炒蛋', rating: 4 }],
    },
    payload: {
      foodEntryRatings: [{ id: 'entry-tomato-egg', rating: 4, note: '口味稳定' }],
    },
  };
  return approval({
    approval_type: 'meal_log.rate_food',
    title: '确认更新餐食评分',
    approve_label: '更新评分',
    reject_label: '暂不更新',
    draft_schema_version: 'meal_log_operation.v1',
    field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
    initial_values: { draft },
    submitted_values: {},
  });
}

function foodProfileApproval(): AiApprovalRequest {
  const draft = {
    draftType: 'food_profile',
    schemaVersion: 'food_profile_operation.v1',
    action: 'create',
    payload: {
      name: '蓝莓酸奶',
      type: 'readyMade',
      category: '饮品',
      flavor_tags: ['酸甜'],
      suitable_meal_types: ['breakfast'],
      source_name: '常买品牌',
      notes: '冷藏食用',
    },
  };
  return approval({
    approval_type: 'food_profile.create',
    title: '确认创建食物资料',
    approve_label: '创建食物资料',
    reject_label: '暂不创建',
    draft_schema_version: 'food_profile_operation.v1',
    field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
    initial_values: { draft },
    submitted_values: {},
  });
}

function foodProfileUpdateApproval(): AiApprovalRequest {
  const draft = {
    draftType: 'food_profile',
    schemaVersion: 'food_profile_operation.v1',
    action: 'update',
    targetId: 'food-yogurt',
    expectedRowVersion: 1,
    before: {
      id: 'food-yogurt',
      name: '蓝莓酸奶',
      type: 'readyMade',
      category: '饮品',
    },
    payload: {
      name: '蓝莓酸奶',
      type: 'readyMade',
      category: '饮品',
      flavor_tags: ['酸甜'],
      suitable_meal_types: ['breakfast'],
      source_name: '旧品牌',
      notes: '旧备注',
      favorite: false,
    },
  };
  return approval({
    approval_type: 'food.update',
    title: '确认更新食物资料',
    approve_label: '更新食物',
    reject_label: '暂不更新',
    draft_schema_version: 'food_profile_operation.v1',
    field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
    initial_values: { draft },
    submitted_values: {},
  });
}

function foodProfileFavoriteApproval(): AiApprovalRequest {
  const draft = {
    draftType: 'food_profile',
    schemaVersion: 'food_profile_operation.v1',
    action: 'set_favorite',
    targetId: 'food-yogurt',
    before: {
      id: 'food-yogurt',
      name: '蓝莓酸奶',
      type: 'readyMade',
      category: '饮品',
      favorite: false,
    },
    payload: {
      favorite: true,
    },
  };
  return approval({
    approval_type: 'food.favorite',
    title: '确认收藏食物',
    approve_label: '更新收藏',
    reject_label: '暂不更新',
    draft_schema_version: 'food_profile_operation.v1',
    field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
    initial_values: { draft },
    submitted_values: {},
  });
}

function ingredientProfileApproval(overrides: Partial<AiApprovalRequest> = {}): AiApprovalRequest {
  const draft = {
    draftType: 'ingredient_profile',
    schemaVersion: 'ingredient_profile_operation.v1',
    operations: [
      {
        operationId: 'op-ing-1',
        action: 'create',
        payload: {
          name: '梅干菜',
          category: '干货/腌制菜',
          default_unit: '克',
          unit_conversions: [{ unit: '斤', ratio_to_default: 500 }],
          default_storage: '常温',
          default_expiry_mode: 'days',
          default_expiry_days: 180,
          default_low_stock_threshold: 50,
          notes: '用于榨菜咸肉炒丝瓜等菜谱，使用前可简单冲洗。',
        },
      },
    ],
  };
  return approval({
    approval_type: 'ingredient.create',
    title: '确认创建食材档案',
    instruction: '确认后会创建当前家庭的食材档案。',
    approve_label: '创建食材',
    reject_label: '暂不创建',
    draft_schema_version: 'ingredient_profile_operation.v1',
    field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
    initial_values: { draft },
    submitted_values: {},
    ...overrides,
  });
}

function unitMismatchInventoryApproval(): AiApprovalRequest {
  const draft = {
    draftType: 'inventory_operation',
    schemaVersion: 'inventory_operation.v1',
    operations: [
      {
        action: 'consume',
        ingredientId: 'ingredient-egg',
        ingredientName: '鸡蛋',
        quantity: 20,
        unit: '个',
        purchaseDate: '2026-06-16',
        expiryDate: null,
        storageLocation: '冷藏',
        status: 'fresh',
        notes: '',
        reason: '',
        sourceQuantity: 2,
        sourceUnit: '盒',
        conversionRatioToDefault: 10,
        conversionNote: '来自 2 盒，按 1 盒 = 10 个换算。',
      },
    ],
  };
  return approval({
    approval_type: 'inventory.operation',
    title: '确认处理库存',
    instruction: '确认后会正式修改家庭库存。',
    approve_label: '确认处理库存',
    reject_label: '暂不执行',
    draft_schema_version: 'inventory_operation.v1',
    field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
    initial_values: { draft },
    submitted_values: {},
  });
}

function changeInput(input: HTMLInputElement | HTMLTextAreaElement, value: string) {
  act(() => {
    const prototype = input instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const valueSetter = Object.getOwnPropertyDescriptor(prototype, 'value')?.set;
    valueSetter?.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

async function chooseSingleSelectOption(field: HTMLElement | undefined | null, optionText: string) {
  const trigger = field?.querySelector<HTMLButtonElement>('.ai-single-select-trigger');
  await act(async () => {
    trigger?.click();
  });
  const menuId = trigger?.getAttribute('aria-controls');
  const menu = (menuId ? document.getElementById(menuId) : null) ?? document.querySelector<HTMLElement>('.ai-single-select-menu');
  const option = Array.from(menu?.querySelectorAll<HTMLButtonElement>('button') ?? [])
    .find((button) => button.textContent?.includes(optionText));
  expect(option).toBeTruthy();
  await act(async () => {
    option?.click();
  });
}

afterEach(() => {
  cleanupTestDomAndMocks();
});

beforeEach(() => {
  vi.spyOn(api, 'getAiStatus').mockResolvedValue({
    configured: true,
    enabled: true,
    supports_vision: true,
    status: 'ready',
    detail: 'AI 已就绪。',
    capabilities: {
      llm: 'available',
      image_generation: 'available',
      stt: 'available',
      tts: 'available',
      embedding: 'available',
      rerank: 'available',
    },
  });
  vi.spyOn(api, 'getAiQualityMetrics').mockResolvedValue(qualityMetrics());
  vi.spyOn(api, 'getFoods').mockResolvedValue([]);
  vi.spyOn(api, 'getIngredients').mockResolvedValue([]);
});

describe('ApprovalPanel', () => {
  it('renders clarification progress as waiting instead of completed', async () => {
    const rendered = await renderWithQuery(
      <MessageBubble
        message={{
          id: 'message-waiting',
          conversation_id: 'conversation-1',
          role: 'assistant',
          content: '购物清单里有 4 条“三文鱼”，请问要删除哪一条？',
          content_type: 'parts',
          parts: [
            { id: 'progress-start-part', type: 'run_activity', activity: { id: 'progress-start', run_id: 'run-waiting', type: 'skill', internal_code: 'shopping_list.start', user_message: '调用「购物清单」技能', status: 'running', created_at: '2026-05-30T00:00:00Z' } },
            { id: 'progress-tool-waiting-part', type: 'run_activity', activity: { id: 'progress-tool-waiting', run_id: 'run-waiting', type: 'tool', internal_code: 'human.request_input', user_message: '等待用户补充信息', status: 'waiting', created_at: '2026-05-30T00:00:01Z' } },
            { id: 'progress-skill-waiting-part', type: 'run_activity', activity: { id: 'progress-skill-waiting', run_id: 'run-waiting', type: 'skill', internal_code: 'shopping_list.waiting_clarification', user_message: '购物清单等待补充信息', status: 'waiting', created_at: '2026-05-30T00:00:02Z' } },
            { id: 'part-text', type: 'text', text: '购物清单里有 4 条“三文鱼”，请问要删除哪一条？' },
            {
              id: 'part-human-input',
              type: 'human_input_request',
              status: 'pending',
              request: {
                id: 'req-salmon',
                question: '购物清单里有 4 条“三文鱼”，请问要删除哪一条？也可以回复“全部删除”。',
                inputMode: 'text',
                options: [],
                allowMultiple: false,
                required: true,
                sourceSkills: ['shopping_list'],
                resumeHint: {},
              },
            },
          ],
          run_id: 'run-waiting',
          status: 'completed',
          metadata: {},
          created_at: '2026-05-30T00:00:00Z',
        }}
        user={{ id: 'user-1', username: 'me', display_name: '我', avatar_seed: 'seed', avatar_image: null }}
        onApprovalDecision={() => undefined}
      />,
    );

    const processText = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-process-block')).map((item) => item.textContent).join('\n');
    expect(processText).toContain('等你补充');
    expect(processText).toContain('购物清单');
    expect(processText).toContain('等待用户补充信息');
    expect(processText).not.toContain('已完成');
    const skillRows = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-process-step.kind-skill'));
    expect(skillRows.some((row) => row.textContent === '正在处理：购物清单')).toBe(true);
    expect(skillRows.some((row) => row.querySelector('.ai-process-step-icon.icon-skill'))).toBe(true);
    expect(skillRows.some((row) => row.className.includes('status-waiting'))).toBe(false);
    rendered.unmount();
  });

  it('shows submitted recipe values after approval is resolved', async () => {
    const resolvedApproval = approval({
      status: 'approved',
      submitted_values: {
        draft: {
          draftType: 'recipe',
          schemaVersion: 'recipe_operation.v1',
          action: 'create',
          payload: recipeDraft('最终提交菜谱'),
        },
      },
      decision: 'approved',
    });
    const rendered = await renderWithQuery(<ApprovalPanel approval={resolvedApproval} onDecision={() => undefined} />);
    expect(rendered.container.querySelector('.ai-recipe-summary-card')?.textContent).toContain('最终提交菜谱');
    expect(rendered.container.querySelector('.ai-recipe-summary-card')?.textContent).toContain('2 人份');
    expect(rendered.container.querySelector('.ai-recipe-summary-card input')).toBeNull();
    expect(rendered.container.textContent).toContain('已确认');
    rendered.unmount();
  });

  it('renders rejected approval status in Chinese', async () => {
    const rendered = await renderWithQuery(
      <ApprovalPanel
        approval={approval({ status: 'rejected', decision: 'rejected' })}
        onDecision={() => undefined}
      />,
    );
    expect(rendered.container.textContent).toContain('已拒绝');
    rendered.unmount();
  });

  it('renders cancelled approval status in Chinese', async () => {
    const rendered = await renderWithQuery(
      <ApprovalPanel
        approval={ingredientProfileApproval({ status: 'cancelled', decision: 'rejected' })}
        onDecision={() => undefined}
      />,
    );

    expect(rendered.container.querySelector('.ai-approval-status')?.textContent).toBe('已取消');
    expect(rendered.container.textContent).not.toContain('cancelled');
    rendered.unmount();
  });

  it('separates the ingredient name from compact collapsed-summary badges', async () => {
    const rendered = await renderWithQuery(
      <ApprovalPanel
        approval={ingredientProfileApproval({
          status: 'cancelled',
          decision: 'rejected',
          initial_values: {
            draft: {
              draftType: 'ingredient_profile',
              schemaVersion: 'ingredient_profile_operation.v1',
              operations: [
                {
                  operationId: 'op-salad',
                  action: 'create',
                  payload: {
                    name: '沙拉',
                    category: '其他',
                    default_unit: '份',
                    unit_conversions: [],
                    default_storage: '冷藏',
                    default_expiry_mode: 'none',
                    default_expiry_days: null,
                    default_low_stock_threshold: null,
                    notes: '',
                  },
                },
              ],
            },
          },
        })}
        onDecision={() => undefined}
      />,
    );

    const summary = rendered.container.querySelector('.ai-approval-brief-badges.draft-ingredient-profile');
    expect(summary).not.toBeNull();
    const badges = Array.from(summary?.querySelectorAll('.ai-approval-brief-badge') ?? []);
    expect(badges.map((badge) => badge.textContent)).toEqual(['沙拉', '新增', '其他', '单位：份']);
    expect(summary?.querySelector('.ingredient-profile-part.part-name')?.textContent).toBe('沙拉');
    expect(summary?.querySelector('.ingredient-profile-part.part-unit')?.textContent).toBe('单位：份');

    await act(async () => {
      rendered.container.querySelector<HTMLElement>('.ai-approval-head')?.click();
    });

    expect(rendered.container.querySelector('.ai-approval-panel.is-expanded')).not.toBeNull();
    expect(
      Array.from(rendered.container.querySelectorAll('.ai-approval-brief-badge')).map((badge) => badge.textContent),
    ).toEqual(['沙拉', '新增', '其他', '单位：份']);
    rendered.unmount();
  });

  it('shows structured failure summary for retry approvals', async () => {
    const rendered = await renderWithQuery(
      <ApprovalPanel
        approval={shoppingApproval({
          approval_type: 'shopping_list.apply.retry',
          title: '重试购物清单写入',
          instruction: '上次写入失败：操作 ai_op_item_1 失败：版本冲突。',
          failure_summary: {
            errorMessage: '操作 ai_op_item_1 失败：版本冲突，当前购物项已变更。',
            failedOperationIds: ['ai_op_item_1'],
            failedOperationSummaries: [
              {
                operationId: 'ai_op_item_1',
                action: 'set_done',
                targetId: 'shopping-item-1',
                summary: '状态变更 鸡蛋',
                currentValue: {
                  id: 'shopping-item-1',
                  label: '鸡蛋',
                  summary: '1 盒 · 待购买',
                  payload: {
                    id: 'shopping-item-1',
                    title: '鸡蛋',
                    quantity: 1,
                    unit: '盒',
                    done: false,
                  },
                },
                recoveryHint: '当前业务值已经变化，建议先核对下面的最新内容；如果只是时间或状态被别人改过，请按最新值调整草稿后重试。',
              },
            ],
          },
        })}
        onDecision={() => undefined}
      />,
    );
    expect(rendered.container.textContent).toContain('以下 1 项需要重新确认');
    expect(rendered.container.textContent).toContain('状态变更 鸡蛋');
    expect(rendered.container.textContent).not.toContain('操作 ID · ai_op_item_1');
    expect(rendered.container.textContent).toContain('检测到内容已被更新');
    expect(rendered.container.textContent).toContain('最新内容');
    expect(rendered.container.textContent).toContain('鸡蛋');
    expect(rendered.container.textContent).toContain('1 盒 · 待购买');
    expect(rendered.container.textContent).toContain('内容已更新，请按最新内容调整草稿后重试');
    expect(rendered.container.querySelector('[role="alert"]')?.textContent).toContain('上次保存失败');
    rendered.unmount();
  });

  it('does not ask for a reason when confirming shopping item deletion', async () => {
    const rendered = await renderWithQuery(
      <ApprovalPanel
        approval={shoppingApproval({
          approval_type: 'shopping_list.apply',
          title: '确认应用购物清单变更',
          approve_label: '确认删除',
          draft_schema_version: 'shopping_list_operation.v1',
          initial_values: {
            draft: {
              draftType: 'shopping_list',
              schemaVersion: 'shopping_list_operation.v1',
              operations: [
                {
                  operationId: 'ai_op_item_1',
                  action: 'delete',
                  targetId: 'shopping-salmon-4',
                  expectedRowVersion: 1,
                  before: {
                    id: 'shopping-salmon-4',
                    title: '三文鱼',
                    quantity: 1,
                    unit: '块',
                    done: false,
                  },
                  payload: {},
                },
              ],
            },
          },
        })}
        onDecision={() => undefined}
      />,
    );

    expect(rendered.container.textContent).toContain('删除待买内容');
    expect(rendered.container.textContent).toContain('删除待买内容：三文鱼 · 1 块 · 待买');
    expect(rendered.container.textContent).toContain('不会删除食材，也不会调整库存数量');
    expect(rendered.container.querySelector('[role="alert"]')?.textContent).toContain('删除影响');
    expect(rendered.container.textContent).not.toContain('删除原因');
    expect(rendered.container.textContent).not.toContain('为什么需要采购');
    expect(rendered.container.querySelector('textarea.text-input')).toBeNull();
    rendered.unmount();
  });

  it('renders temporary unit conversion inventory approval with converted and source quantities', async () => {
    const rendered = await renderWithQuery(
      <ApprovalPanel approval={unitMismatchInventoryApproval()} onDecision={() => undefined} />,
    );

    expect(rendered.container.textContent).toContain('变更内容');
    expect(rendered.container.textContent).toContain('鸡蛋');
    expect(rendered.container.querySelector('.ai-draft-summary-card.ai-inventory-operation-summary-card')).not.toBeNull();
    expect(rendered.container.querySelector('.ai-draft-section.ai-inventory-operation-items-section')).not.toBeNull();
    expect(rendered.container.querySelector('.ai-draft-item-card.ai-inventory-operation-item')).not.toBeNull();
    expect((rendered.container.querySelector('.quantity-input') as HTMLInputElement | null)?.value).toBe('20');
    expect(
      Array.from(rendered.container.querySelectorAll<HTMLInputElement>('input[role="combobox"]'))
        .some((input) => input.value === '个'),
    ).toBe(true);
    expect(rendered.container.textContent).toContain('来自 2 盒，按 1 盒 = 10 个换算。');
    rendered.unmount();
  });

  it('submits edited recipe values and keeps the returned values visible', async () => {
    const pending = approval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);
    const titleInput = rendered.container.querySelector<HTMLInputElement>('input.text-input');
    expect(titleInput).not.toBeNull();
    changeInput(titleInput as HTMLInputElement, '用户编辑后的菜谱');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('button.solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          action: 'create',
          payload: expect.objectContaining({ title: '用户编辑后的菜谱' }),
        }),
      },
      '',
    );
    expect((rendered.container.querySelector('input.text-input') as HTMLInputElement).value).toBe('用户编辑后的菜谱');
    rendered.unmount();
  });

  it('keeps the editor retryable when parent submission fails', async () => {
    const pending = approval();
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={() => Promise.reject(new Error('sync failed'))} />);
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('button.solid-button')?.click();
    });
    await flushAsync();
    const titleInput = rendered.container.querySelector<HTMLInputElement>('input.text-input');
    expect(rendered.container.textContent).toContain('sync failed');
    expect(rendered.container.querySelector('[role="alert"]')?.textContent).toContain('sync failed');
    expect(titleInput?.disabled).toBe(false);
    rendered.unmount();
  });

  it('submits rejection without validating edited draft contents', async () => {
    const pending = unitMismatchInventoryApproval();
    pending.initial_values = {
      draft: {
        ...pending.initial_values.draft,
        operations: [
          {
            ...((pending.initial_values.draft as { operations: Array<Record<string, unknown>> }).operations[0]),
            action: 'dispose',
            reason: '',
          },
        ],
      },
    };
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);
    expect(rendered.container.querySelector('.ai-approval-actions .solid-button.danger-button')?.textContent).toContain('确认处理库存');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .ghost-button')?.click();
    });
    await flushAsync();
    expect(rendered.container.querySelector('.form-error')?.textContent ?? '').not.toContain('丢弃库存必须填写原因');
    expect(decideSpy).toHaveBeenCalledWith(pending, 'rejected', {}, '');
    rendered.unmount();
  });

  it('submits shopping list drafts from structured fields instead of raw JSON', async () => {
    const pending = shoppingApproval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const ingredients = [
      { id: 'ingredient-egg', name: '鸡蛋', category: '蛋奶', default_unit: '盒', image: { url: '/ingredient-egg.jpg' } },
      { id: 'ingredient-milk', name: '牛奶', category: '蛋奶', default_unit: '瓶', image: { url: '/ingredient-milk.jpg' } },
    ] as Ingredient[];
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} ingredients={ingredients} onDecision={decideSpy} />);
    const titleInput = rendered.container.querySelector<HTMLInputElement>('.ai-shopping-list-draft-editor .ai-resource-field-ingredient input');
    expect(titleInput?.value).toBe('鸡蛋');
    await act(async () => {
      titleInput?.focus();
    });
    await waitForAsync();
    const milkOption = Array.from(document.querySelectorAll<HTMLButtonElement>('.ai-draft-resource-list button')).find((button) => button.textContent?.includes('牛奶'));
    expect(milkOption).toBeTruthy();
    await act(async () => {
      milkOption?.click();
    });
    const unitInput = rendered.container.querySelector<HTMLInputElement>('.ai-shopping-list-draft-editor .ai-resource-field-combobox input');
    expect(unitInput?.value).toBe('瓶');
    await act(async () => {
      unitInput?.focus();
    });
    changeInput(unitInput as HTMLInputElement, '箱');
    expect(document.querySelector('.ai-combobox-menu')?.textContent).toContain('使用自定义：箱');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('button.solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          operations: [
            expect.objectContaining({
              action: 'create',
              payload: expect.objectContaining({ title: '牛奶', unit: '箱' }),
            }),
          ],
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('keeps numeric draft inputs empty while users replace an existing value', async () => {
    const pending = shoppingApproval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const ingredients = [
      { id: 'ingredient-egg', name: '鸡蛋', category: '蛋奶', default_unit: '盒' },
    ] as Ingredient[];
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} ingredients={ingredients} onDecision={decideSpy} />);
    const quantityInput = rendered.container.querySelector<HTMLInputElement>('.ai-shopping-list-draft-editor input[type="number"]');

    expect(quantityInput?.value).toBe('1');
    changeInput(quantityInput as HTMLInputElement, '');
    expect(quantityInput?.value).toBe('');
    changeInput(quantityInput as HTMLInputElement, '2');
    expect(quantityInput?.value).toBe('2');

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('button.solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          operations: [
            expect.objectContaining({
              action: 'create',
              payload: expect.objectContaining({ quantity: 2 }),
            }),
          ],
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('renders shopping list drafts with summary, quantity mode dropdown, and unit combobox', async () => {
    const pending = shoppingApproval({
      initial_values: {
        draft: {
          draftType: 'shopping_list',
          schemaVersion: 'shopping_list_operation.v1',
          operations: [
            {
              operationId: 'op-1',
              action: 'create',
              payload: { title: '鸡蛋', ingredient_id: 'ingredient-egg', quantityMode: 'track_quantity', quantity: 1, unit: '盒', reason: '补充早餐' },
            },
            {
              operationId: 'op-2',
              action: 'create',
              payload: { title: '盐', ingredient_id: 'ingredient-salt', quantity_mode: 'not_track_quantity', display_label: '家里快没了', reason: '调味常用' },
            },
          ],
        },
      },
    });
    const ingredients = [
      { id: 'ingredient-egg', name: '鸡蛋', category: '蛋奶', default_unit: '盒' },
      { id: 'ingredient-salt', name: '盐', category: '调味', default_unit: '袋' },
    ] as Ingredient[];
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} ingredients={ingredients} onDecision={() => undefined} />);

    expect(rendered.container.querySelector('.ai-shopping-list-summary-card')?.textContent).toContain('待确认采购清单');
    expect(rendered.container.querySelector('.ai-shopping-list-summary-card')?.textContent).toContain('已选择食材2 项');
    expect(rendered.container.querySelector('.ai-shopping-list-summary-card')?.textContent).toContain('只记录是否有库存1 项');
    expect(rendered.container.querySelector('.ai-draft-summary-card.ai-shopping-list-summary-card')).not.toBeNull();
    expect(rendered.container.querySelector('.ai-draft-section')?.textContent).toContain('待买内容');
    const quantityModeField = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-shopping-list-draft-editor .ai-resource-field-choice'))
      .find((field) => field.textContent?.includes('数量填写方式'));
    expect(quantityModeField?.textContent).toContain('记录数量');
    expect(rendered.container.querySelector<HTMLInputElement>('.ai-shopping-list-draft-editor .ai-resource-field-combobox input')?.value).toBe('盒');
    await chooseSingleSelectOption(quantityModeField, '只记录是否有库存');
    expect(quantityModeField?.textContent).toContain('只记录是否有库存');
    rendered.unmount();
  });

  it('allows editing and submitting free-text shopping list drafts labeled 其他采购', async () => {
    const pending = shoppingApproval({
      initial_values: {
        draft: {
          draftType: 'shopping_list',
          schemaVersion: 'shopping_list_operation.v1',
          operations: [
            {
              operationId: 'op-free-1',
              action: 'create',
              payload: { title: '保鲜膜', quantityMode: 'track_quantity', quantity: 1, unit: '卷', reason: '厨房消耗品' },
            },
          ],
        },
      },
    });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    expect(rendered.container.querySelector('.ai-shopping-list-summary-card')?.textContent).toContain('其他采购1 项');
    expect(rendered.container.querySelector('.ai-shopping-list-item-card')?.textContent).toContain('其他采购');
    const titleField = Array.from(rendered.container.querySelectorAll<HTMLLabelElement>('.ai-shopping-list-item-card label.ai-resource-field'))
      .find((label) => label.textContent?.includes('待买名称'));
    const titleInput = titleField?.querySelector<HTMLInputElement>('input');
    expect(titleInput?.value).toBe('保鲜膜');

    changeInput(titleInput!, '加厚保鲜膜');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    expect(rendered.container.querySelector('[role="alert"]')).toBeNull();
    expect(decideSpy).toHaveBeenCalledTimes(1);
    expect(decideSpy.mock.calls[0]?.[1]).toBe('approved');
    expect(decideSpy.mock.calls[0]?.[2]?.draft).toMatchObject({
      operations: [
        expect.objectContaining({
          action: 'create',
          payload: expect.objectContaining({ title: '加厚保鲜膜', quantity: 1, unit: '卷' }),
        }),
      ],
    });
    rendered.unmount();
  });

  it('blocks shopping list approval when a free-text item has an empty title', async () => {
    const pending = shoppingApproval({
      initial_values: {
        draft: {
          draftType: 'shopping_list',
          schemaVersion: 'shopping_list_operation.v1',
          operations: [
            {
              operationId: 'op-empty-1',
              action: 'create',
              payload: { title: '   ', quantityMode: 'track_quantity', quantity: 1, unit: '份', reason: '' },
            },
          ],
        },
      },
    });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    expect(rendered.container.querySelector('[role="alert"]')?.textContent).toContain('请填写采购名称或选择采购食材');
    expect(decideSpy).not.toHaveBeenCalled();
    rendered.unmount();
  });

  it('supports unbinding an ingredient shopping update operation into 其他采购 without leaking before target', async () => {
    const pending = shoppingApproval({
      approval_type: 'shopping_list.update',
      title: '确认修改采购清单',
      approve_label: '确认修改',
      draft_schema_version: 'shopping_list_operation.v1',
      initial_values: {
        draft: {
          draftType: 'shopping_list',
          schemaVersion: 'shopping_list_operation.v1',
          operations: [
            {
              operationId: 'op-update-1',
              action: 'update',
              targetId: 'shop-1',
              expectedRowVersion: 1,
              before: {
                id: 'shop-1',
                ingredientId: 'ingredient-egg',
                foodId: null,
                targetType: 'ingredient',
                title: '鸡蛋',
                quantity: 1,
                unit: '盒',
                quantityMode: 'track_quantity',
                displayLabel: null,
                reason: '早餐用',
                done: false,
              },
              payload: {
                ingredient_id: 'ingredient-egg',
                food_id: null,
                title: '鸡蛋',
                quantity: 1,
                unit: '盒',
                quantity_mode: 'track_quantity',
                display_label: null,
                reason: '早餐用',
              },
            },
          ],
        },
      },
    });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const ingredients = [
      { id: 'ingredient-egg', name: '鸡蛋', category: '蛋奶', default_unit: '盒', quantity_tracking_mode: 'track_quantity' },
    ] as Ingredient[];
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} ingredients={ingredients} onDecision={decideSpy} />);

    expect(rendered.container.querySelector('.ai-shopping-list-summary-card')?.textContent).toContain('已选择食材1 项');
    const unbindButton = Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-shopping-list-item-card button'))
      .find((button) => button.textContent?.includes('改为其他采购'));
    expect(unbindButton).toBeTruthy();

    await act(async () => {
      unbindButton?.click();
    });

    expect(rendered.container.querySelector('.ai-shopping-list-summary-card')?.textContent).toContain('已选择食材0 项');
    expect(rendered.container.querySelector('.ai-shopping-list-summary-card')?.textContent).toContain('其他采购1 项');
    expect(rendered.container.querySelector('.ai-shopping-list-item-card')?.textContent).toContain('修改 · 其他采购');

    const titleField = Array.from(rendered.container.querySelectorAll<HTMLLabelElement>('.ai-shopping-list-item-card label.ai-resource-field'))
      .find((label) => label.textContent?.includes('待买名称'));
    const titleInput = titleField?.querySelector<HTMLInputElement>('input');
    expect(titleInput?.value).toBe('鸡蛋');
    changeInput(titleInput!, '厨房吸油纸');

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    expect(rendered.container.querySelector('[role="alert"]')).toBeNull();
    expect(decideSpy).toHaveBeenCalledTimes(1);
    expect(decideSpy.mock.calls[0]?.[1]).toBe('approved');
    expect(decideSpy.mock.calls[0]?.[2]?.draft).toMatchObject({
      operations: [
        expect.objectContaining({
          action: 'update',
          payload: expect.objectContaining({
            title: '厨房吸油纸',
            ingredient_id: null,
            food_id: null,
          }),
        }),
      ],
    });
    rendered.unmount();
  });

  it('syncs quantityMode from the selected ingredient profile when binding a free-text shopping item', async () => {
    const pending = shoppingApproval({
      initial_values: {
        draft: {
          draftType: 'shopping_list',
          schemaVersion: 'shopping_list_operation.v1',
          operations: [
            {
              operationId: 'op-salt-1',
              action: 'create',
              payload: { title: '海盐', quantityMode: 'track_quantity', quantity: 3, unit: '袋', reason: '调味' },
            },
          ],
        },
      },
    });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const ingredients = [
      {
        id: 'ingredient-salt',
        name: '食盐',
        category: '调味',
        default_unit: '袋',
        quantity_tracking_mode: 'not_track_quantity',
      },
    ] as Ingredient[];
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} ingredients={ingredients} onDecision={decideSpy} />);

    expect(rendered.container.querySelector('.ai-shopping-list-item-card input[type="number"]')?.getAttribute('value')).toBe('3');
    const ingredientInput = rendered.container.querySelector<HTMLInputElement>('.ai-shopping-list-draft-editor .ai-resource-field-ingredient input');
    await act(async () => {
      ingredientInput?.focus();
    });
    await waitForAsync();

    const saltOption = Array.from(document.querySelectorAll<HTMLButtonElement>('.ai-draft-resource-list button'))
      .find((button) => button.textContent?.includes('食盐'));
    expect(saltOption).toBeTruthy();
    await act(async () => {
      saltOption?.click();
    });

    expect(rendered.container.querySelector('.ai-shopping-list-summary-card')?.textContent).toContain('只记录是否有库存1 项');
    expect(rendered.container.querySelector('.ai-shopping-list-item-card input[type="number"]')).toBeNull();
    expect(rendered.container.querySelector('.ai-shopping-list-item-card')?.textContent).toContain('需要补充');

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    expect(decideSpy).toHaveBeenCalledTimes(1);
    expect(decideSpy.mock.calls[0]?.[2]?.draft).toMatchObject({
      operations: [
        expect.objectContaining({
          action: 'create',
          payload: expect.objectContaining({
            ingredient_id: 'ingredient-salt',
            title: '食盐',
            quantity_mode: 'not_track_quantity',
            quantity: 1,
            display_label: '需要补充',
          }),
        }),
      ],
    });
    rendered.unmount();
  });

  it('shows resolved shopping list approvals as compact summaries without disabled forms', async () => {
    const resolved = shoppingApproval({
      status: 'approved',
      decision: 'approved',
      submitted_values: {
        draft: {
          draftType: 'shopping_list',
          schemaVersion: 'shopping_list_operation.v1',
          operations: [
            {
              operationId: 'op-resolved-1',
              action: 'create',
              payload: { title: '鸡蛋', ingredient_id: 'ingredient-egg', quantityMode: 'track_quantity', quantity: 1, unit: '盒', reason: '补充常用食材' },
            },
          ],
        },
      },
    });
    const rendered = await renderWithQuery(<ApprovalPanel approval={resolved} onDecision={() => undefined} />);

    expect(rendered.container.querySelector('.ai-shopping-list-summary-card')?.textContent).toContain('采购清单已确认');
    expect(rendered.container.querySelector('.ai-draft-resolved-summary.ai-shopping-list-summary-card')).not.toBeNull();
    expect(rendered.container.textContent).toContain('采购内容预览');
    expect(rendered.container.querySelector('.ai-shopping-list-draft-editor input')).toBeNull();
    rendered.unmount();
  });

  it('uses the shared card layout and dropdowns for recipe confirmations', async () => {
    const pending = approval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const ingredients = [
      { id: 'ingredient-tomato', name: '番茄', category: '蔬菜', default_unit: '个', image: { url: '/ingredient-tomato.jpg' } },
    ] as Ingredient[];
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} ingredients={ingredients} onDecision={decideSpy} />);

    expect(rendered.container.textContent).toContain('确认创建菜谱');
    expect(rendered.container.querySelector('.ai-approval-actions .solid-button')?.textContent).toContain('创建菜谱');
    expect(rendered.container.querySelectorAll('button[type="submit"]')).toHaveLength(0);
    expect(rendered.container.querySelectorAll('.ai-recipe-draft-editor .ai-confirmation-item')).toHaveLength(0);
    expect(rendered.container.textContent).toContain('菜谱信息');
    expect(rendered.container.textContent).toContain('食材');
    expect(rendered.container.textContent).toContain('烹饪步骤');
    expect(rendered.container.textContent).toContain('补充信息');
    expect(rendered.container.querySelector('.ai-recipe-ingredient-card h4')?.textContent).not.toBe('食材 1');
    expect(rendered.container.querySelector('.ai-recipe-ingredient-card .ai-draft-item-card-copy')?.textContent).toContain('食材 1');

    const difficultyField = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-recipe-draft-editor .ai-resource-field-choice'))
      .find((field) => field.textContent?.includes('难度'));
    const stepIconField = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-recipe-draft-editor .ai-resource-field-choice'))
      .find((field) => field.textContent?.includes('步骤图标'));
    expect(difficultyField?.textContent).toContain('简单');
    expect(stepIconField?.textContent).toContain('调味');
    const stepIconTrigger = stepIconField?.querySelector<HTMLButtonElement>('.ai-single-select-trigger');
    expect(stepIconTrigger?.querySelector('.ai-recipe-step-icon-bowl')).not.toBeNull();
    await act(async () => {
      stepIconTrigger?.click();
    });
    for (const icon of ['pan', 'tomato', 'bowl', 'timer', 'tip', 'plate']) {
      expect(document.querySelector(`.ui-dropdown-select-option-icon .ai-recipe-step-icon-${icon}`)).not.toBeNull();
    }
    await act(async () => {
      stepIconTrigger?.click();
    });
    await chooseSingleSelectOption(difficultyField, '适中');
    await chooseSingleSelectOption(stepIconField, '计时');
    expect(stepIconTrigger?.querySelector('.ai-recipe-step-icon-timer')).not.toBeNull();

    const ingredientInput = rendered.container.querySelector<HTMLInputElement>('.ai-recipe-draft-editor .ai-resource-field-ingredient input');
    await act(async () => {
      ingredientInput?.focus();
    });
    await waitForAsync();
    const tomatoOption = Array.from(document.querySelectorAll<HTMLButtonElement>('.ai-draft-resource-list button')).find((button) => button.textContent?.includes('番茄'));
    expect(tomatoOption).toBeTruthy();
    await act(async () => {
      tomatoOption?.click();
    });
    await flushAsync();
    const ingredientQuantityInput = rendered.container.querySelector<HTMLInputElement>('.ai-recipe-ingredient-card input[type="number"]');
    changeInput(ingredientQuantityInput as HTMLInputElement, '3');
    const stepKeyPointsField = rendered.container.querySelector<HTMLElement>('.ai-recipe-step-card .ai-tag-input-field');
    act(() => stepKeyPointsField?.querySelector<HTMLButtonElement>('.ai-draft-tag-add')?.click());
    const stepKeyPointsInput = stepKeyPointsField?.querySelector<HTMLInputElement>('input[aria-label="添加关键点"]');
    changeInput(stepKeyPointsInput as HTMLInputElement, '中火、收汁');
    act(() => stepKeyPointsInput?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })));
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          action: 'create',
          payload: expect.objectContaining({
            difficulty: 'medium',
            ingredient_items: [expect.objectContaining({ ingredient_id: 'ingredient-tomato', ingredient_name: '番茄', quantity: 3 })],
            steps: expect.arrayContaining([expect.objectContaining({ icon: 'timer', key_points: ['中火', '收汁'] })]),
          }),
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('blocks recipe approval when an ingredient is not bound to the ingredient library', async () => {
    const pending = approval({
      initial_values: {
        draft: {
          draftType: 'recipe',
          schemaVersion: 'recipe_operation.v1',
          action: 'create',
          payload: {
            ...recipeDraft('未绑定食材菜谱'),
            ingredient_items: [{ ingredient_id: null, ingredient_name: '番茄', quantity: 2, unit: '个', note: '切块' }],
          },
        },
      },
    });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    expect(rendered.container.textContent).toContain('待选择食材');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    expect(rendered.container.querySelector('[role="alert"]')?.textContent).toContain('请选择菜谱中的食材；找不到的食材请先添加');
    expect(decideSpy).not.toHaveBeenCalled();
    rendered.unmount();
  });

  it('renders recipe update operations with full ingredient and step editors', async () => {
    const pending = recipeOperationApproval('update');
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    expect(rendered.container.textContent).toContain('修改菜谱');
    expect(rendered.container.textContent).toContain('食材匹配');
    expect(rendered.container.textContent).toContain('烹饪步骤');
    expect(rendered.container.textContent).toContain('关键点');
    expect(rendered.container.textContent).toContain('当前：番茄鸡蛋面 · 2 人份 · 简单');
    expect(rendered.container.textContent).toContain('调整后：番茄鸡蛋面升级版 · 2 人份 · 简单');
    expect(rendered.container.textContent).not.toContain('食材和步骤变更会在摘要里计数');
    expect(rendered.container.querySelector<HTMLInputElement>('input[role="combobox"]')?.value).toBe('个');

    const stepIconField = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-recipe-draft-editor .ai-resource-field-choice'))
      .find((field) => field.textContent?.includes('步骤图标'));
    await chooseSingleSelectOption(stepIconField, '计时');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          action: 'update',
          payload: expect.objectContaining({
            ingredient_items: [expect.objectContaining({ ingredient_id: 'ingredient-tomato', unit: '个' })],
            steps: expect.arrayContaining([expect.objectContaining({ icon: 'timer' })]),
          }),
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('blocks recipe update operations when an ingredient is not bound', async () => {
    const invalid = recipeOperationApproval('update');
    const draft = invalid.initial_values.draft as Record<string, unknown>;
    const payload = draft.payload as Record<string, unknown>;
    const pending = {
      ...invalid,
      initial_values: {
        draft: {
          ...draft,
          payload: {
            ...payload,
            ingredient_items: [{ ingredient_id: null, ingredient_name: '番茄', quantity: 2, unit: '个', note: '' }],
          },
        },
      },
    };
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    expect(rendered.container.textContent).toContain('待选择食材');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    expect(rendered.container.querySelector('[role="alert"]')?.textContent).toContain('请选择菜谱中的食材；找不到的食材请先添加');
    expect(decideSpy).not.toHaveBeenCalled();
    rendered.unmount();
  });

  it('renders recipe delete operations as danger impact cards', async () => {
    const pending = recipeOperationApproval('delete');
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={() => undefined} />);

    expect(rendered.container.querySelector('.ai-recipe-danger-impact')?.textContent).toContain('要删除的菜谱：番茄鸡蛋面');
    expect(rendered.container.querySelector('.ai-recipe-danger-impact')?.textContent).toContain('关联食物：1 项');
    expect(rendered.container.querySelector('.ai-recipe-danger-impact')?.textContent).toContain('关联计划：2 条');
    expect(rendered.container.querySelector('.ai-recipe-danger-impact')?.textContent).toContain('做菜记录：3 条');
    expect(rendered.container.querySelector('.ai-recipe-danger-impact')?.textContent).toContain('相关图片：1 张');
    expect(rendered.container.querySelector('[role="alert"]')?.textContent).toContain('删除影响');
    expect(rendered.container.querySelector('.ai-approval-actions .solid-button.danger-button')?.textContent).toContain('删除菜谱');
    rendered.unmount();
  });

  it('blocks retired recipe favorite operations from being approved', async () => {
    const original = recipeOperationApproval('update');
    const legacyDraft = original.initial_values.draft as Record<string, unknown>;
    const pending = {
      ...original,
      approval_type: 'recipe.favorite',
      initial_values: {
        draft: {
          ...legacyDraft,
          action: 'set_favorite',
          payload: { favorite: true },
        },
      },
    };
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    expect(rendered.container.querySelector('.ai-recipe-favorite-card')).toBeNull();
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    expect(decideSpy).not.toHaveBeenCalled();
    rendered.unmount();
  });

  it('renders recipe cook approvals as summary sections with readable inventory preview', async () => {
    const rendered = await renderWithQuery(<ApprovalPanel approval={recipeCookApproval()} onDecision={() => undefined} />);

    expect(rendered.container.querySelector('.ai-recipe-cook-summary-card')?.textContent).toContain('番茄炒蛋');
    expect(rendered.container.querySelector('.ai-draft-summary-card.ai-recipe-cook-summary-card')?.textContent).toContain('日期');
    expect(rendered.container.textContent).toContain('做菜结果');
    expect(rendered.container.textContent).toContain('食材与库存');
    expect(rendered.container.textContent).toContain('做菜设置');
    expect(rendered.container.textContent).toContain('库存扣减预览');
    expect(rendered.container.textContent).toContain('缺少食材提醒');
    expect(rendered.container.textContent).toContain('餐食记录补充');
    expect(rendered.container.textContent).toContain('完成后会记录这餐');
    expect(rendered.container.textContent).toContain('关联计划：2026-06-12 · 晚餐 · 番茄炒蛋 · 计划中');
    expect(rendered.container.textContent).toContain('需要 2 个');
    expect(rendered.container.textContent).toContain('库存明细 1：扣减 2 个 · 冷藏 · 购于 2026-06-08 · 到期 2026-06-15');
    expect(rendered.container.querySelector<HTMLInputElement>('.ai-recipe-cook-draft-editor input[type="number"]')?.disabled).toBe(true);
    expect(rendered.container.textContent).toContain('份数会改变库存扣减预览，如需调整请重新生成做菜安排');
    rendered.unmount();
  });

  it('shows unversioned recipe cook drafts as requiring regeneration', async () => {
    const rendered = await renderWithQuery(
      <ApprovalPanel approval={makeRecipeCookApproval('unknown', { createMealLog: true })} onDecision={() => undefined} />,
    );

    expect(rendered.container.textContent).toContain('这份做菜建议已过期，请刷新后重新生成');
    expect(rendered.container.textContent).toContain('这份做菜建议需要刷新后重新确认');
    expect(rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.disabled).toBe(true);
    rendered.unmount();
  });

  it('never renders or submits createMealLog for v2', async () => {
    const pending = makeRecipeCookApproval('recipe_cook_operation.v2', { createMealLog: false });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    expect(rendered.container.textContent).not.toMatch(/createMealLog|只扣库存|不同步/);
    expect(rendered.container.textContent).toContain('完成后会记录这餐');

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    expect(decideSpy).toHaveBeenCalledTimes(1);
    const submittedDraft = decideSpy.mock.calls[0]?.[2]?.draft as Record<string, unknown>;
    expect(submittedDraft).not.toHaveProperty('createMealLog');
    expect(submittedDraft.schemaVersion).toBe('recipe_cook_operation.v2');
    rendered.unmount();
  });

  it('blocks submission for unknown recipe cook schema versions instead of making it editable', async () => {
    const pending = makeRecipeCookApproval('unknown', { createMealLog: false });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    expect(rendered.container.textContent).toContain('这份做菜建议已过期，请刷新后重新生成');
    expect(rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.disabled).toBe(true);

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    expect(decideSpy).not.toHaveBeenCalled();
    rendered.unmount();
  });

  it('submits recipe cook approvals with always-record semantics for v2', async () => {
    const pending = makeRecipeCookApproval('recipe_cook_operation.v2');
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          draftType: 'recipe_cook',
          schemaVersion: 'recipe_cook_operation.v2',
          mealType: 'dinner',
          previewItems: [expect.objectContaining({ ingredient_name: '番茄' })],
        }),
      },
      '',
    );
    const submittedDraft = decideSpy.mock.calls[0]?.[2]?.draft as Record<string, unknown>;
    expect(submittedDraft).not.toHaveProperty('createMealLog');
    rendered.unmount();
  });

  it('blocks recipe cook approval when shortages are present', async () => {
    const pending = recipeCookApproval({
      shortages: [
        {
          ingredient_id: 'ingredient-egg',
          ingredient_name: '鸡蛋',
          required_quantity: 3,
          available_quantity: 1,
          missing_quantity: 2,
          unit: '个',
        },
      ],
    });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    expect(rendered.container.textContent).toContain('当前安排还不能确认');
    expect(rendered.container.textContent).toContain('鸡蛋');
    expect(Array.from(rendered.container.querySelectorAll('[role="note"]')).some((note) => note.textContent?.includes('库存提醒'))).toBe(true);
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    expect(rendered.container.querySelector('[role="alert"]')?.textContent).toContain('这份做菜安排还缺食材');
    expect(decideSpy).not.toHaveBeenCalled();
    rendered.unmount();
  });

  it('shows resolved recipe cook Drafts as compact summaries', async () => {
    const pending = recipeCookApproval();
    const resolved = {
      ...pending,
      status: 'approved',
      decision: 'approved' as const,
      submitted_values: pending.initial_values,
    };
    const rendered = await renderWithQuery(<ApprovalPanel approval={resolved} onDecision={() => undefined} isLatest />);
    await act(async () => {
      rendered.container.querySelector<HTMLElement>('.ai-approval-head')?.click();
    });

    expect(rendered.container.querySelector('.ai-draft-resolved-summary.ai-recipe-cook-summary-card')?.textContent).toContain('做菜安排已确认');
    expect(rendered.container.querySelector('.ai-recipe-cook-draft-editor input, .ai-recipe-cook-draft-editor textarea')).toBeNull();
    rendered.unmount();
  });

  it('shows resource images and submits meal plan ingredient quantities', async () => {
    const pending = mealPlanApproval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const foods = [
      { id: 'food-tomato-egg', name: '番茄炒蛋', category: '家常菜', type: 'selfMade', images: [{ url: '/food-tomato-egg.jpg' }] },
      { id: 'food-noodle', name: '牛肉面', category: '主食', type: 'selfMade', images: [{ url: '/food-noodle.jpg' }] },
    ] as Food[];
    const ingredients = [
      { id: 'ingredient-beef', name: '牛肉', category: '肉类', default_unit: 'g', image: { url: '/ingredient-beef.jpg' } },
      { id: 'ingredient-potato', name: '土豆', category: '蔬菜', default_unit: '个', image: { url: '/ingredient-potato.jpg' } },
      { id: 'ingredient-tomato', name: '番茄', category: '蔬菜', default_unit: '个', image: { url: '/ingredient-tomato.jpg' } },
    ] as Ingredient[];
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} foods={foods} ingredients={ingredients} onDecision={decideSpy} />);

    const planDateTrigger = rendered.container.querySelector<HTMLButtonElement>('.ai-meal-plan-draft-editor .ui-date-picker-trigger');
    expect(planDateTrigger?.getAttribute('aria-label')).toContain('计划日期');
    expect(planDateTrigger?.textContent).toContain('2026年6月10日');
    expect(rendered.container.querySelector('.ai-meal-plan-draft-editor input[type="date"]')).toBeNull();

    expect(Array.from(rendered.container.querySelectorAll<HTMLInputElement>('.ai-meal-plan-ingredient-row .ai-resource-field-ingredient input')).map((input) => input.value)).toEqual(['牛肉', '土豆']);
    expect(rendered.container.querySelector<HTMLImageElement>('.ai-resource-field-food .ai-resource-thumbnail')?.src).toContain('/food-tomato-egg.jpg');
    expect(Array.from(rendered.container.querySelectorAll<HTMLImageElement>('.ai-meal-plan-ingredient-row .ai-resource-thumbnail')).map((image) => image.src)).toEqual(
      expect.arrayContaining([expect.stringContaining('/ingredient-beef.jpg'), expect.stringContaining('/ingredient-potato.jpg')]),
    );
    const firstIngredientRow = rendered.container.querySelector('.ai-meal-plan-ingredient-row');
    const ingredientActions = firstIngredientRow?.querySelector('.ai-meal-plan-ingredient-actions');
    expect(ingredientActions).not.toBeNull();
    expect(ingredientActions?.querySelector('.ai-ingredient-quantity-field')).not.toBeNull();
    expect(ingredientActions?.querySelector('.ai-ingredient-unit-combobox')).not.toBeNull();
    expect(ingredientActions?.querySelector('.ai-ingredient-remove-button')?.textContent).toBe('移除');

    const beefQuantityInput = rendered.container.querySelector<HTMLInputElement>('input[aria-label="牛肉数量"]');
    expect(beefQuantityInput).not.toBeNull();
    changeInput(beefQuantityInput as HTMLInputElement, '250');
    const beefUnitInput = rendered.container.querySelector<HTMLInputElement>('input[aria-label="牛肉单位"]');
    expect(beefUnitInput).not.toBeNull();
    await act(async () => {
      beefUnitInput?.focus();
    });
    const kgOption = Array.from(document.querySelectorAll<HTMLButtonElement>('.ai-ingredient-unit-menu button')).find((button) => button.textContent?.includes('kg'));
    expect(kgOption).toBeTruthy();
    await act(async () => {
      kgOption?.click();
    });
    expect(beefUnitInput?.value).toBe('kg');

    const foodInput = rendered.container.querySelector<HTMLInputElement>('.ai-resource-field-food input');
    expect(foodInput).not.toBeNull();
    await act(async () => {
      foodInput?.focus();
    });
    await waitForAsync();
    expect(rendered.container.textContent).toContain('家常菜 · 自制食物');
    changeInput(foodInput as HTMLInputElement, '牛肉');
    await waitForAsync(240);
    expect(document.querySelector('.ai-draft-resource-list')?.textContent).toContain('牛肉面');

    const ingredientInput = Array.from(rendered.container.querySelectorAll<HTMLInputElement>('.ai-resource-field-ingredient input')).find((input) => input.placeholder.includes('继续') || input.placeholder.includes('搜索'));
    expect(ingredientInput).not.toBeNull();
    await act(async () => {
      ingredientInput?.focus();
    });
    await waitForAsync();
    changeInput(ingredientInput as HTMLInputElement, '番茄');
    await waitForAsync(240);
    expect(document.querySelector('.ai-draft-resource-list')?.textContent).toContain('番茄');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          operations: [
            expect.objectContaining({
              action: 'create',
              payload: expect.objectContaining({
                missingIngredients: ['牛肉', '土豆'],
                missingIngredientItems: [
                  { ingredientId: 'ingredient-beef', name: '牛肉', quantity: 250, unit: 'kg' },
                  { ingredientId: 'ingredient-potato', name: '土豆', quantity: 1, unit: '个' },
                ],
              }),
            }),
          ],
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('uses the local resource thumbnail fallback when selected food and ingredients have no media', async () => {
    const pending = mealPlanApproval();
    const foods = [
      { id: 'food-tomato-egg', name: '番茄炒蛋', category: '家常菜', type: 'selfMade', images: [] },
      { id: 'food-noodle', name: '牛肉面', category: '主食', type: 'selfMade', images: [] },
    ] as unknown as Food[];
    const ingredients = [
      { id: 'ingredient-beef', name: '牛肉', category: '肉类', default_unit: 'g', image: null },
      { id: 'ingredient-potato', name: '土豆', category: '蔬菜', default_unit: '个', image: null },
    ] as Ingredient[];

    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} foods={foods} ingredients={ingredients} onDecision={() => undefined} />);
    const thumbnails = Array.from(rendered.container.querySelectorAll<HTMLImageElement>('.ai-resource-thumbnail'));

    expect(thumbnails.length).toBeGreaterThanOrEqual(3);
    expect(thumbnails.map((image) => image.getAttribute('src'))).toEqual(
      expect.arrayContaining([
        '/assets/ai-food-ingredient-placeholder.png',
        '/assets/ai-food-ingredient-placeholder.png',
        '/assets/ai-food-ingredient-placeholder.png',
      ]),
    );
    rendered.unmount();
  });

  it('blocks a legacy status-only completion draft until a record flow is used', async () => {
    const pending = mealPlanOperationApproval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    expect(rendered.container.textContent).toContain('请通过做菜完成或记录这餐来完成计划');
    expect(decideSpy).not.toHaveBeenCalled();
    rendered.unmount();
  });

  it('renders meal plan operation drafts with summary, before-after, status, and delete impact', async () => {
    const pending = mealPlanOperationApproval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const foods = [
      { id: 'food-yogurt', name: '蓝莓酸奶', category: '早餐', type: 'readyMade', images: [{ url: '/food-yogurt.jpg' }] },
      { id: 'food-noodle', name: '牛肉面', category: '主食', type: 'selfMade', images: [{ url: '/food-noodle.jpg' }] },
    ] as Food[];
    const ingredients = [
      { id: 'ingredient-beef', name: '牛肉', category: '肉类', default_unit: 'g', image: { url: '/ingredient-beef.jpg' } },
    ] as Ingredient[];
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} foods={foods} ingredients={ingredients} onDecision={decideSpy} />);

    expect(rendered.container.querySelector('.ai-meal-plan-summary-card')?.textContent).toContain('待确认餐食计划变更');
    expect(rendered.container.querySelector('.ai-draft-summary-card.ai-meal-plan-summary-card')?.textContent).toContain('变更');
    // 4 operations > compact threshold (3): delete is auto-expanded while normal ops start collapsed
    const disclosureTriggers = Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-draft-disclosure-trigger'));
    expect(disclosureTriggers).toHaveLength(4);
    expect(disclosureTriggers[0]?.getAttribute('aria-expanded')).toBe('false');
    expect(disclosureTriggers[3]?.getAttribute('aria-expanded')).toBe('true');
    expect(Array.from(rendered.container.querySelectorAll('[role="alert"]')).some((note) => note.textContent?.includes('删除影响'))).toBe(true);

    // Click "展开全部" to inspect all 4 operations inline
    const expandAllBtn = rendered.container.querySelector<HTMLButtonElement>('.ai-draft-expand-all-button');
    expect(expandAllBtn?.textContent).toBe('展开全部');
    await act(async () => {
      expandAllBtn?.click();
    });
    expect(expandAllBtn?.textContent).toBe('收起全部');

    expect(Array.from(rendered.container.querySelectorAll('[role="note"]')).some((note) => note.textContent?.includes('缺少食材提醒'))).toBe(true);
    expect(rendered.container.textContent).toContain('变更新增 1 项、修改 1 项、更新状态 1 项、删除 1 项');
    expect(rendered.container.textContent).toContain('当前：2026-06-12 · 晚餐 · 番茄炒蛋');
    expect(rendered.container.textContent).toContain('调整后：2026-06-12 · 午餐 · 牛肉面');
    expect(rendered.container.textContent).toContain('状态：计划中 → 已完成');
    expect(rendered.container.textContent).toContain('删除影响');
    expect(rendered.container.textContent).toContain('不会删除食物');

    const statusField = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-meal-plan-draft-editor .ai-resource-field-choice'))
      .find((field) => field.textContent?.includes('计划状态'));
    await chooseSingleSelectOption(statusField, '已跳过');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          operations: expect.arrayContaining([
            expect.objectContaining({
              action: 'set_status',
              payload: expect.objectContaining({ status: 'skipped' }),
            }),
          ]),
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('collapses large shopping list drafts (> 3 items) into disclosure rows while auto-expanding items needing attention or newly added', async () => {
    const pending = shoppingApproval({
      initial_values: {
        draft: {
          draftType: 'shopping_list',
          schemaVersion: 'shopping_list_operation.v1',
          operations: [
            { operationId: 'op-1', action: 'create', payload: { title: '白味噌', ingredient_id: 'ing-1', quantity: 200, unit: 'g', reason: '味噌汤' } },
            { operationId: 'op-2', action: 'create', payload: { title: '嫩豆腐', ingredient_id: 'ing-2', quantity: 1, unit: '盒', reason: '味噌汤' } },
            { operationId: 'op-3', action: 'create', payload: { title: '鸡蛋', ingredient_id: 'ing-3', quantity: 12, unit: '个', reason: '常备' } },
            { operationId: 'op-4', action: 'create', payload: { title: '', ingredient_id: null, quantity: 1, unit: '份', reason: '待补充名称' } },
          ],
        },
      },
    });
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={vi.fn()} />);

    const triggers = Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-draft-disclosure-trigger'));
    expect(triggers).toHaveLength(4);
    expect(triggers[0]?.getAttribute('aria-expanded')).toBe('false');
    expect(triggers[1]?.getAttribute('aria-expanded')).toBe('false');
    expect(triggers[2]?.getAttribute('aria-expanded')).toBe('false');
    expect(triggers[3]?.getAttribute('aria-expanded')).toBe('true');

    // Clicking a collapsed row opens its editor
    await act(async () => {
      triggers[0]?.click();
    });
    expect(triggers[0]?.getAttribute('aria-expanded')).toBe('true');

    // Adding a new shopping item auto-expands the new row
    const addBtn = rendered.container.querySelector<HTMLButtonElement>('.ai-draft-add-button');
    expect(addBtn).toBeTruthy();
    await act(async () => {
      addBtn?.click();
    });
    const updatedTriggers = Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-draft-disclosure-trigger'));
    expect(updatedTriggers).toHaveLength(5);
    expect(updatedTriggers[4]?.getAttribute('aria-expanded')).toBe('true');
    rendered.unmount();
  });

  it('allows adding and removing rows on pure-create meal_plan_operation.v1 drafts but hides add on mutation drafts', async () => {
    const pureCreate = mealPlanApproval();
    const renderedPure = await renderWithQuery(<ApprovalPanel approval={pureCreate} onDecision={vi.fn()} />);
    const addPlanBtn = renderedPure.container.querySelector<HTMLButtonElement>('.ai-meal-plan-draft-editor .ai-draft-add-button');
    expect(addPlanBtn?.textContent).toContain('添加餐食安排');
    await act(async () => {
      addPlanBtn?.click();
    });
    expect(renderedPure.container.querySelectorAll('.ai-meal-plan-item-card')).toHaveLength(2);
    const removeButtons = Array.from(renderedPure.container.querySelectorAll<HTMLButtonElement>('.ai-meal-plan-item-card button'))
      .filter((button) => button.textContent?.includes('移除这项安排'));
    expect(removeButtons).toHaveLength(2);
    await act(async () => {
      removeButtons[1]?.click();
    });
    expect(renderedPure.container.querySelectorAll('.ai-meal-plan-item-card')).toHaveLength(1);
    renderedPure.unmount();

    const mixedOp = mealPlanOperationApproval();
    const renderedMixed = await renderWithQuery(<ApprovalPanel approval={mixedOp} onDecision={vi.fn()} />);
    expect(renderedMixed.container.querySelector('.ai-meal-plan-draft-editor .ai-draft-add-button')).toBeNull();
    renderedMixed.unmount();
  });

  it('blocks meal plan approval when a plan item is not bound to the food library', async () => {
    const pending = mealPlanApproval({}, {
      operations: [
        {
          operationId: 'op-unbound-1',
          action: 'create',
          payload: {
            date: '2026-06-10',
            mealType: 'dinner',
            title: '新菜',
            foodId: '',
            reason: 'AI 推荐',
            missingIngredients: [],
          },
        },
      ],
    });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(rendered.container.querySelector('[role="alert"]')?.textContent).toContain('请选择餐食安排中的食物；找不到的食物请先添加');
    expect(decideSpy).not.toHaveBeenCalled();
    rendered.unmount();
  });

  it('shows resolved meal plan approvals as compact summaries without disabled forms', async () => {
    const resolved = mealPlanApproval({
      status: 'approved',
      decision: 'approved',
      submitted_values: {
        draft: {
          draftType: 'meal_plan',
          schemaVersion: 'meal_plan_operation.v1',
          operations: [
            {
              operationId: 'op-resolved-plan-1',
              action: 'create',
              payload: {
                date: '2026-06-10',
                mealType: 'dinner',
                title: '番茄炒蛋',
                foodId: 'food-tomato-egg',
                reason: '已确认',
                missingIngredients: [],
              },
            },
          ],
        },
      },
    });
    const rendered = await renderWithQuery(<ApprovalPanel approval={resolved} onDecision={() => undefined} />);

    expect(rendered.container.querySelector('.ai-meal-plan-summary-card')?.textContent).toContain('餐食计划已确认');
    expect(rendered.container.textContent).toContain('餐食安排预览');
    expect(rendered.container.querySelector('.ai-meal-plan-draft-editor input')).toBeNull();
    rendered.unmount();
  });

  it('hydrates the selected resource image before the searchable field is changed', async () => {
    const pending = shoppingApproval();
    const loader = vi.fn(async (kind: 'food' | 'ingredient', params: { query: string; offset: number; limit: number }) => (
      kind === 'ingredient' && params.query === '鸡蛋'
        ? [
            { id: 'ingredient-other-egg', label: '鸡蛋', imageUrl: '/ingredient-other-egg.jpg' },
            { id: 'ingredient-egg', label: '鸡蛋', imageUrl: '/ingredient-egg.jpg' },
          ]
        : []
    ));
    const rendered = await renderWithQuery(
      <ApprovalPanel approval={pending} resourceOptionLoader={loader} onDecision={() => undefined} />,
    );

    await waitForAsync();

    const resourceField = rendered.container.querySelector<HTMLElement>('.ai-shopping-list-draft-editor .ai-resource-field-ingredient');
    expect(loader).toHaveBeenCalledWith('ingredient', { query: '鸡蛋', offset: 0, limit: 6 });
    expect(resourceField?.querySelector<HTMLInputElement>('[role="searchbox"]')?.value).toBe('鸡蛋');
    expect(resourceField?.querySelector<HTMLImageElement>('.ai-resource-thumbnail[src="/ingredient-egg.jpg"]')).not.toBeNull();
    expect(resourceField?.querySelector<HTMLImageElement>('.ai-resource-thumbnail[src="/ingredient-other-egg.jpg"]')).toBeNull();
    rendered.unmount();
  });

  it('loads resource options in pages and resets pagination for search', async () => {
    const pending = mealPlanApproval();
    const foodOptions = Array.from({ length: 14 }, (_, index) => ({
      id: `food-${index + 1}`,
      label: index === 12 ? '番茄烩饭' : `食物 ${index + 1}`,
      description: '家常菜',
      imageUrl: `/food-${index + 1}.jpg`,
    }));
    const loader = vi.fn(async (kind: 'food' | 'ingredient', params: { query: string; offset: number; limit: number }) => {
      const source = kind === 'food' ? foodOptions : [];
      return source
        .filter((option) => !params.query || option.label.includes(params.query))
        .slice(params.offset, params.offset + params.limit);
    });
    const rendered = await renderWithQuery(
      <ApprovalPanel approval={pending} resourceOptionLoader={loader} onDecision={() => undefined} />,
    );
    const foodInput = rendered.container.querySelector<HTMLInputElement>('.ai-resource-field-food input');
    expect(foodInput).not.toBeNull();

    await act(async () => {
      foodInput?.focus();
    });
    await waitForAsync();
    expect(loader).toHaveBeenCalledWith('food', { query: '', offset: 0, limit: 6 });
    expect(document.querySelectorAll('.ai-draft-resource-list [role="option"]')).toHaveLength(6);

    const menu = document.querySelector<HTMLElement>('.ai-draft-resource-list');
    expect(menu).not.toBeNull();
    Object.defineProperties(menu as HTMLElement, {
      scrollHeight: { configurable: true, value: 300 },
      clientHeight: { configurable: true, value: 100 },
      scrollTop: { configurable: true, value: 200, writable: true },
    });
    await act(async () => {
      menu?.dispatchEvent(new Event('scroll', { bubbles: true }));
    });
    await waitForAsync();
    expect(loader).toHaveBeenCalledWith('food', { query: '', offset: 6, limit: 6 });
    expect(document.querySelectorAll('.ai-draft-resource-list [role="option"]')).toHaveLength(12);

    changeInput(foodInput as HTMLInputElement, '番茄');
    await waitForAsync(240);
    expect(loader).toHaveBeenLastCalledWith('food', { query: '番茄', offset: 0, limit: 6 });
    expect(document.querySelectorAll('.ai-draft-resource-list [role="option"]')).toHaveLength(1);
    expect(document.querySelector('.ai-draft-resource-list')?.textContent).toContain('番茄烩饭');
    rendered.unmount();
  });

  it('closes AI resource candidates when focus leaves the field without changing the draft', async () => {
    const pending = mealPlanApproval();
    const loader = vi.fn(async () => [{ id: 'food-tomato-egg', label: '番茄炒蛋', description: '家常菜' }]);
    const rendered = await renderWithQuery(
      <ApprovalPanel approval={pending} resourceOptionLoader={loader} onDecision={() => undefined} />,
    );
    const foodInput = rendered.container.querySelector<HTMLInputElement>('.ai-resource-field-food input');
    const approvalAction = rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button');

    await act(async () => {
      foodInput?.focus();
    });
    await waitForAsync();
    expect(document.querySelector('.ai-draft-resource-list[role="listbox"]')).not.toBeNull();

    await act(async () => {
      approvalAction?.focus();
    });
    expect(document.querySelector('.ai-draft-resource-list[role="listbox"]')).toBeNull();
    expect(foodInput?.value).toBe('番茄炒蛋');
    rendered.unmount();
  });

  it('closes AI resource candidates with Escape without changing the draft', async () => {
    const pending = mealPlanApproval();
    const loader = vi.fn(async () => [{ id: 'food-tomato-egg', label: '番茄炒蛋', description: '家常菜' }]);
    const rendered = await renderWithQuery(
      <ApprovalPanel approval={pending} resourceOptionLoader={loader} onDecision={() => undefined} />,
    );
    const foodInput = rendered.container.querySelector<HTMLInputElement>('.ai-resource-field-food input');

    await act(async () => {
      foodInput?.focus();
    });
    await waitForAsync();
    expect(document.querySelector('.ai-draft-resource-list[role="listbox"]')).not.toBeNull();

    await act(async () => {
      foodInput?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    });
    expect(document.querySelector('.ai-draft-resource-list[role="listbox"]')).toBeNull();
    expect(foodInput?.value).toBe('番茄炒蛋');
    rendered.unmount();
  });

  it('uses food dropdowns and meal type selection for meal log confirmations', async () => {
    const pending = mealLogApproval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const foods = [
      { id: 'food-tomato-egg', name: '番茄炒蛋', category: '家常菜', type: 'selfMade', images: [{ url: '/food-tomato-egg.jpg' }] },
      { id: 'food-noodle', name: '牛肉面', category: '主食', type: 'selfMade', images: [{ url: '/food-noodle.jpg' }] },
    ] as Food[];
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} foods={foods} onDecision={decideSpy} />);
    expect(rendered.container.querySelectorAll('.ai-meal-log-draft-editor .ai-confirmation-item')).toHaveLength(0);
    expect(rendered.container.querySelector('.ai-draft-summary-card.ai-meal-log-summary-card')).not.toBeNull();
    const mealLogSections = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-draft-section h3')).map((heading) => heading.textContent);
    expect(mealLogSections).toEqual(expect.arrayContaining(['餐食信息', '食物项', '参与家人和照片', '备注与心情']));
    expect(rendered.container.textContent).toContain('2026-06-10');
    expect(rendered.container.textContent).toContain('晚餐');
    expect(rendered.container.textContent).toContain('食物1 项');
    expect(rendered.container.textContent).toContain('总份数1 份');
    expect(rendered.container.textContent).toContain('参与家人1 人');
    expect(rendered.container.textContent).toContain('照片1 张');
    expect(rendered.container.textContent).toContain('餐食安排同步到当日安排');
    expect(rendered.container.textContent).toContain('心情满足');
    expect(rendered.container.textContent).toContain('晚餐记录');
    const foodCard = rendered.container.querySelector('.ai-meal-log-food-item');
    const foodCardCopy = foodCard?.querySelector('.ai-draft-item-card-copy');
    const foodCardStatus = foodCard?.querySelector('.ai-draft-item-card-status');
    expect(foodCardCopy?.textContent).toContain('食物 1');
    expect(foodCardCopy?.textContent).not.toContain('1 份');
    expect(foodCardStatus?.textContent).toBe('1 份');
    expect(rendered.container.textContent).toContain('家常菜 · 自制食物');
    expect(rendered.container.textContent).toContain('1 份');
    expect(rendered.container.textContent).toContain('参与家人和照片');
    expect(rendered.container.textContent).toContain('家庭成员');
    expect(rendered.container.textContent).toContain('照片 1');
    expect(rendered.container.textContent).not.toContain('media-1');
    expect(rendered.container.textContent).not.toContain('user-1');
    const mealField = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-meal-log-draft-editor .ai-resource-field-choice'))
      .find((field) => field.textContent?.includes('餐别'));
    await chooseSingleSelectOption(mealField, '午餐');
    const foodInput = rendered.container.querySelector<HTMLInputElement>('.ai-meal-log-draft-editor .ai-resource-field-food input');
    await act(async () => {
      foodInput?.focus();
    });
    await waitForAsync();
    const noodleOption = Array.from(document.querySelectorAll<HTMLButtonElement>('.ai-draft-resource-list button')).find((button) => button.textContent?.includes('牛肉面'));
    expect(noodleOption).toBeTruthy();
    await act(async () => {
      noodleOption?.click();
    });
    await flushAsync();
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          action: 'create',
          payload: expect.objectContaining({
            mealType: 'lunch',
            foods: [expect.objectContaining({ foodId: 'food-noodle', name: '牛肉面' })],
          }),
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('offers opt-in stock deduction only for ready-like meal log foods', async () => {
    const pending = mealLogApproval({
      foods: [
        {
          foodId: 'food-yogurt',
          name: '蓝莓酸奶',
          foodType: 'readyMade',
          servings: 1,
          note: '',
          deductStock: false,
          stockCurrentQuantity: '3',
          stockUnit: '盒',
        },
        {
          foodId: 'food-noodle',
          name: '牛肉面',
          foodType: 'selfMade',
          servings: 1,
          note: '',
          deductStock: false,
        },
      ],
    });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const foods = [
      { id: 'food-yogurt', name: '蓝莓酸奶', category: '早餐', type: 'readyMade', stock_quantity: 3, stock_unit: '盒', images: [] },
      { id: 'food-noodle', name: '牛肉面', category: '主食', type: 'selfMade', stock_quantity: null, stock_unit: '', images: [] },
    ] as unknown as Food[];
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} foods={foods} onDecision={decideSpy} />);

    const stockToggles = rendered.container.querySelectorAll<HTMLInputElement>('.ai-meal-log-stock-toggle input[type="checkbox"]');
    expect(stockToggles).toHaveLength(1);
    expect(rendered.container.querySelector('[role="note"][aria-label="库存扣减说明"]')).not.toBeNull();
    expect(rendered.container.querySelector('.ai-meal-log-stock-header')).not.toBeNull();
    expect(rendered.container.querySelector('.ai-meal-log-stock-current')?.textContent).toContain('当前库存 3 盒');
    expect(rendered.container.textContent).toContain('当前库存 3 盒');
    expect(rendered.container.querySelector('.ai-meal-log-stock-fields')).toBeNull();

    await act(async () => {
      stockToggles[0]?.click();
    });
    expect(rendered.container.querySelector('.ai-meal-log-stock-footer strong')).not.toBeNull();
    const quantityInput = rendered.container.querySelector<HTMLInputElement>('.ai-meal-log-stock-fields input[type="number"]');
    expect(quantityInput?.value).toBe('1');
    expect(rendered.container.textContent).toContain('确认后预计剩余 2 盒');
    changeInput(quantityInput as HTMLInputElement, '1.5');

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          action: 'create',
          payload: expect.objectContaining({
            foods: [
              expect.objectContaining({
                foodId: 'food-yogurt',
                deductStock: true,
                stockQuantity: '1.5',
                stockUnit: '盒',
              }),
              expect.objectContaining({ foodId: 'food-noodle', deductStock: false }),
            ],
          }),
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('defaults meal log create syncToPlan to checked, lets user disable it, and hides toggle when planItemId is bound', async () => {
    const pending = mealLogApproval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const foods = [
      { id: 'food-tomato-egg', name: '番茄炒蛋', category: '家常菜', type: 'selfMade', images: [] },
    ] as unknown as Food[];
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} foods={foods} onDecision={decideSpy} />);

    const syncToggle = rendered.container.querySelector<HTMLInputElement>('.ai-meal-log-plan-sync-toggle input[type="checkbox"]');
    expect(syncToggle).not.toBeNull();
    expect(syncToggle?.checked).toBe(true);
    expect(rendered.container.textContent).toContain('餐食安排同步到当日安排');
    expect(rendered.container.textContent).toContain('并同步到当日餐食安排（已吃）');

    await act(async () => {
      syncToggle?.click();
    });
    expect(syncToggle?.checked).toBe(false);
    expect(rendered.container.textContent).toContain('餐食安排不同步');
    expect(rendered.container.textContent).not.toContain('并同步到当日餐食安排（已吃）');

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          action: 'create',
          payload: expect.objectContaining({
            syncToPlan: false,
          }),
        }),
      },
      '',
    );
    rendered.unmount();

    const boundPending = mealLogApproval({ planItemId: 'food-plan-1' });
    const boundRendered = await renderWithQuery(<ApprovalPanel approval={boundPending} foods={foods} onDecision={vi.fn()} />);
    expect(boundRendered.container.querySelector('.ai-meal-log-plan-sync-toggle')).toBeNull();
    expect(boundRendered.container.textContent).toContain('餐食安排已关联');
    expect(boundRendered.container.textContent).toContain('餐食安排：已关联（确认后将自动标为已吃）');
    boundRendered.unmount();
  });

  it('edits operation-create meal log drafts with the same structured sections', async () => {
    const pending = mealLogOperationCreateApproval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const foods = [
      { id: 'food-yogurt', name: '蓝莓酸奶', category: '早餐', type: 'readyMade', images: [{ url: '/food-yogurt.jpg' }] },
      { id: 'food-noodle', name: '牛肉面', category: '主食', type: 'selfMade', images: [{ url: '/food-noodle.jpg' }] },
    ] as Food[];
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} foods={foods} onDecision={decideSpy} />);

    expect(rendered.container.textContent).toContain('餐食信息');
    expect(rendered.container.textContent).toContain('食物项');
    expect(rendered.container.textContent).toContain('参与家人和照片');
    expect(rendered.container.textContent).toContain('备注与心情');
    expect(rendered.container.textContent).toContain('蓝莓酸奶');
    const foodInput = rendered.container.querySelector<HTMLInputElement>('.ai-meal-log-draft-editor .ai-resource-field-food input');
    await act(async () => {
      foodInput?.focus();
    });
    await waitForAsync();
    const noodleOption = Array.from(document.querySelectorAll<HTMLButtonElement>('.ai-draft-resource-list button')).find((button) => button.textContent?.includes('牛肉面'));
    expect(noodleOption).toBeTruthy();
    await act(async () => {
      noodleOption?.click();
    });
    await flushAsync();
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          action: 'create',
          payload: expect.objectContaining({
            foods: [expect.objectContaining({ foodId: 'food-noodle', name: '牛肉面' })],
          }),
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('shows meal log update references as read-only chips and edits mood through a combobox', async () => {
    const pending = mealLogUpdateDetailsApproval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    expect(rendered.container.textContent).toContain('补充餐食记录');
    expect(rendered.container.textContent).toContain('参与家人和照片');
    expect(rendered.container.textContent).toContain('家庭成员 1');
    expect(rendered.container.textContent).toContain('家庭成员 2');
    expect(rendered.container.textContent).toContain('照片 1');
    expect(rendered.container.textContent).not.toContain('user-friend');
    expect(rendered.container.textContent).not.toContain('user-1');
    expect(rendered.container.textContent).not.toContain('media-dinner-1');
    expect(rendered.container.textContent).not.toContain('参与人 ID');
    expect(rendered.container.textContent).not.toContain('媒体 ID');
    const moodField = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-meal-log-draft-editor .ai-resource-field-combobox'))
      .find((field) => field.textContent?.includes('心情'));
    const moodInput = moodField?.querySelector<HTMLInputElement>('input');
    expect(moodInput?.value).toBe('聚餐');
    await act(async () => {
      moodInput?.focus();
    });
    changeInput(moodInput as HTMLInputElement, '孩子喜欢');
    await flushAsync();
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          action: 'update_details',
          payload: expect.objectContaining({
            mood: '孩子喜欢',
            participantUserIds: ['user-1', 'user-friend'],
            mediaIds: ['media-dinner-1'],
          }),
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('uses the shared star rating input for meal log rating confirmations', async () => {
    const pending = mealLogRatingApproval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);
    expect(rendered.container.textContent).toContain('2026-06-10 · 晚餐');
    expect(rendered.container.textContent).not.toContain('2026-06-10 · dinner');
    expect(rendered.container.textContent).toContain('番茄炒蛋 · 当前评分 4');
    expect(rendered.container.textContent).not.toContain('评分备注');
    expect(rendered.container.querySelector('.ai-draft-item-card.ai-meal-log-rating-card')).not.toBeNull();
    expect(rendered.container.querySelector<HTMLInputElement>('.ai-rating-field input[type="number"]')).toBeNull();
    const ratingSlider = rendered.container.querySelector<HTMLDivElement>('.ai-rating-field .ui-star-rating-stars');
    expect(ratingSlider).not.toBeNull();
    expect(ratingSlider?.getAttribute('aria-valuenow')).toBe('4');
    expect(rendered.container.querySelector<HTMLTextAreaElement>('.ai-meal-log-rating-card textarea')).toBeNull();

    await act(async () => {
      ratingSlider?.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowUp', bubbles: true }));
    });
    await flushAsync();
    expect(rendered.container.textContent).toContain('4.5 分');

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          payload: {
            foodEntryRatings: [{ id: 'entry-tomato-egg', rating: 4.5, note: '口味稳定' }],
          },
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('uses dropdowns for food type and multi-select meal types', async () => {
    const pending = foodProfileApproval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);
    const typeField = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-food-profile-draft-editor .ai-resource-field-choice'))
      .find((field) => field.textContent?.includes('类型'));
    expect(typeField?.textContent).toContain('成品');
    await chooseSingleSelectOption(typeField, '外卖');
    const mealTrigger = rendered.container.querySelector<HTMLButtonElement>('.ai-food-profile-draft-editor .ai-multi-select-trigger');
    await act(async () => {
      mealTrigger?.click();
    });
    const dinnerOption = Array.from(document.querySelectorAll<HTMLButtonElement>('.ai-choice-menu button')).find((button) => button.textContent?.includes('晚餐'));
    expect(dinnerOption).toBeTruthy();
    await act(async () => {
      dinnerOption?.click();
    });
    await flushAsync();
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          action: 'create',
          payload: expect.objectContaining({
            type: 'takeout',
            suitable_meal_types: ['breakfast', 'dinner'],
          }),
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('renders food profile drafts with summary sections, category combobox, and tag chips', async () => {
    const pending = foodProfileApproval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const foods = [
      { id: 'food-dessert', name: '布丁', category: '甜品', type: 'readyMade' },
    ] as Food[];
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} foods={foods} onDecision={decideSpy} />);

    expect(rendered.container.querySelector('.ai-draft-summary-card.ai-food-profile-summary-card')?.textContent).toContain('蓝莓酸奶');
    expect(rendered.container.querySelector('.ai-draft-summary-card.ai-food-profile-summary-card')?.textContent).toContain('来源常买品牌');
    expect(Array.from(rendered.container.querySelectorAll('.ai-draft-section h3')).map((heading) => heading.textContent)).toEqual(
      expect.arrayContaining(['核心信息', '适用场景', '来源与备注']),
    );
    expect(rendered.container.textContent).toContain('核心信息');
    expect(rendered.container.textContent).toContain('适用场景');
    expect(rendered.container.textContent).toContain('来源与备注');
    const categoryField = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-food-profile-draft-editor .ai-resource-field-combobox'))
      .find((field) => field.textContent?.includes('分类'));
    const categoryInput = categoryField?.querySelector<HTMLInputElement>('input');
    expect(categoryInput?.value).toBe('饮品');
    await act(async () => {
      categoryInput?.focus();
    });
    expect(document.querySelector('.ai-combobox-menu')?.textContent).toContain('甜品');
    changeInput(categoryInput as HTMLInputElement, '甜品');
    const flavorPreset = Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('.ai-food-profile-tag-presets button'))
      .find((button) => button.textContent?.includes('奶香'));
    expect(flavorPreset).toBeTruthy();
    await act(async () => {
      flavorPreset?.click();
    });
    expect(rendered.container.querySelectorAll('[data-draft-tag="酸甜"]')).toHaveLength(1);
    expect(rendered.container.querySelectorAll('[data-draft-tag="奶香"]')).toHaveLength(1);
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          action: 'create',
          payload: expect.objectContaining({
            category: '甜品',
            flavor_tags: ['酸甜', '奶香'],
          }),
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('submits food profile update operations with nested payload changes', async () => {
    const pending = foodProfileUpdateApproval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);
    const nameInput = rendered.container.querySelector<HTMLInputElement>('.ai-food-profile-draft-editor input.text-input');
    expect(nameInput?.value).toBe('蓝莓酸奶');
    changeInput(nameInput as HTMLInputElement, '蓝莓酸奶升级版');
    const noteField = Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-food-profile-draft-editor textarea.text-input')).at(-1);
    changeInput(noteField as HTMLTextAreaElement, '新的备注');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          action: 'update',
          targetId: 'food-yogurt',
          payload: expect.objectContaining({
            name: '蓝莓酸奶升级版',
            notes: '新的备注',
          }),
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('renders food favorite operations as compact status cards', async () => {
    const pending = foodProfileFavoriteApproval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    expect(rendered.container.querySelector('.ai-draft-summary-card.ai-food-profile-summary-card')?.textContent).toContain('蓝莓酸奶');
    expect(rendered.container.querySelector('.ai-draft-item-card.ai-food-profile-favorite-card')).not.toBeNull();
    expect(rendered.container.textContent).toContain('当前：未收藏');
    expect(rendered.container.textContent).toContain('调整后：已收藏');
    expect(rendered.container.textContent).not.toContain('核心信息');
    const favoriteField = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-food-profile-draft-editor .ai-resource-field-choice'))
      .find((field) => field.textContent?.includes('收藏状态'));
    expect(favoriteField?.textContent).toContain('加入收藏');
    await chooseSingleSelectOption(favoriteField, '移出收藏');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          action: 'set_favorite',
          payload: expect.objectContaining({ favorite: false }),
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('blocks food profile approval when meal types are outside fixed options', async () => {
    const pending = foodProfileApproval();
    pending.initial_values = {
      draft: {
        draftType: 'food_profile',
        schemaVersion: 'food_profile_operation.v1',
        action: 'create',
        payload: {
          name: '蓝莓酸奶',
          type: 'readyMade',
          category: '饮品',
          flavor_tags: ['酸甜'],
          suitable_meal_types: ['brunch'],
        },
      },
    };
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(rendered.container.querySelector('[role="alert"]')?.textContent).toContain('请选择有效的餐别');
    expect(decideSpy).not.toHaveBeenCalled();
    rendered.unmount();
  });

  it('shows resolved food profile approvals as compact summaries without disabled forms', async () => {
    const resolved = foodProfileApproval();
    resolved.status = 'approved';
    resolved.decision = 'approved';
    resolved.submitted_values = {
      draft: {
        draftType: 'food_profile',
        schemaVersion: 'food_profile_operation.v1',
        action: 'create',
        payload: {
          name: '蓝莓酸奶',
          type: 'readyMade',
          category: '饮品',
          flavor_tags: ['酸甜'],
          suitable_meal_types: ['breakfast'],
          source_name: '常买品牌',
        },
      },
    };
    const rendered = await renderWithQuery(<ApprovalPanel approval={resolved} onDecision={() => undefined} />);

    expect(rendered.container.querySelector('.ai-draft-resolved-summary.ai-food-profile-summary-card')?.textContent).toContain('新增食物信息已确认');
    expect(rendered.container.querySelector('.ai-food-profile-draft-editor input')).toBeNull();
    expect(rendered.container.textContent).not.toContain('核心信息');
    rendered.unmount();
  });

  it('migrates legacy food profile draft keys, warns about legacy stock, validates decimal thresholds, and displays before/after profile fields', async () => {
    const pending = foodProfileApproval();
    pending.initial_values = {
      draft: {
        draftType: 'food_profile',
        schemaVersion: 'food_profile_operation.v1',
        action: 'update',
        targetId: 'food-yogurt',
        expectedRowVersion: 2,
        before: {
          name: '燕麦酸奶',
          default_unit: '盒',
          default_storage: '常温',
          default_low_stock_threshold: 2,
          linked_ingredient_id: 'ing-milk',
          linked_ingredient_name: '鲜牛奶',
          unit_conversions: [{ unit: '箱', ratio_to_default: 6 }],
        },
        payload: {
          name: '燕麦酸奶',
          type: 'readyMade',
          category: '饮品',
          flavor_tags: ['酸甜'],
          suitable_meal_types: ['breakfast'],
          stock_unit: '瓶',
          storage_location: '冷藏',
          stock_quantity: 4,
          expiry_date: '2026-12-30',
          default_low_stock_threshold: 1,
          linked_ingredient_id: 'ing-milk',
          unit_conversions: [{ unit: '箱', ratio_to_default: 12 }],
        },
      },
    };
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    // Displays legacy stock non-write warning and before/after profile diffs + resolved ingredient name
    expect(rendered.container.textContent).toContain('旧版库存字段不会写入');
    expect(rendered.container.textContent).toContain('瓶（原：盒）');
    expect(rendered.container.textContent).toContain('冷藏（原：常温）');
    expect(rendered.container.textContent).toContain('鲜牛奶');
    expect(rendered.container.textContent).toContain('1 箱 = 12 瓶');

    // Invalid threshold (0) shows inline error and blocks submit
    const thresholdField = Array.from(rendered.container.querySelectorAll<HTMLLabelElement>('.ai-food-profile-draft-editor label.ai-resource-field'))
      .find((label) => label.textContent?.includes('默认低库存提醒'))
      ?.querySelector<HTMLInputElement>('input');
    expect(thresholdField).toBeTruthy();
    changeInput(thresholdField as HTMLInputElement, '0');
    expect(rendered.container.textContent).toContain('默认低库存提醒值必须大于 0');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).not.toHaveBeenCalled();

    // Valid fractional threshold (< 1) succeeds and submits normalized profile keys without legacy stock keys
    changeInput(thresholdField as HTMLInputElement, '0.5');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledTimes(1);
    const submittedPayload = (decideSpy.mock.calls[0][2] as { draft: { payload: Record<string, unknown> } }).draft.payload;
    expect(submittedPayload).toMatchObject({
      default_unit: '瓶',
      default_storage: '冷藏',
      default_low_stock_threshold: 0.5,
    });
    for (const legacyKey of ['stock_quantity', 'stock_unit', 'expiry_date', 'storage_location']) {
      expect(submittedPayload).not.toHaveProperty(legacyKey);
    }
    rendered.unmount();
  });

  it('preserves historical legacy stock_unit on resolved food profile drafts', async () => {
    const resolved = foodProfileApproval();
    resolved.status = 'approved';
    resolved.decision = 'approved';
    resolved.submitted_values = {
      draft: {
        draftType: 'food_profile',
        schemaVersion: 'food_profile_operation.v1',
        action: 'create',
        payload: {
          name: '盒装牛奶',
          type: 'readyMade',
          category: '饮品',
          default_unit: '盒',
          default_storage: '冷藏',
          stock_quantity: 1,
          stock_unit: '箱',
        },
      },
    };
    const rendered = await renderWithQuery(<ApprovalPanel approval={resolved} onDecision={() => undefined} />);
    expect(rendered.container.textContent).toContain('1 箱');
    expect(rendered.container.textContent).not.toContain('1 盒');
    rendered.unmount();
  });

  it('uses before.default_unit when update draft omits default_unit, blocks conflicts against before.unit_conversions, resolves linked_ingredient via loader, and preserves legacy stock warning while editing', async () => {
    // 1. Update draft omits default_unit while updating unit_conversions -> succeeds via before.default_unit
    const pendingUpdate = foodProfileApproval();
    pendingUpdate.initial_values = {
      draft: {
        draftType: 'food_profile',
        schemaVersion: 'food_profile_operation.v1',
        action: 'update',
        targetId: 'food-yogurt',
        expectedRowVersion: 2,
        before: {
          name: '燕麦酸奶',
          type: 'readyMade',
          category: '饮品',
          default_unit: '盒',
          default_storage: '冷藏',
          unit_conversions: [{ unit: '箱', ratio_to_default: 6 }],
        },
        payload: {
          name: '燕麦酸奶',
          type: 'readyMade',
          category: '饮品',
          unit_conversions: [{ unit: '箱', ratio_to_default: 12 }],
          linked_ingredient_id: 'ing-loaded',
          stock_quantity: 2,
        },
      },
    };
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const loader = vi.fn().mockResolvedValue([{ id: 'ing-loaded', label: '有机鲜奶' }]);
    const rendered = await renderWithQuery(
      <ApprovalPanel approval={pendingUpdate} resourceOptionLoader={loader} onDecision={decideSpy} />,
    );
    await flushAsync();
    // Newly linked ingredient resolves via resourceOptionLoader instead of raw ID
    expect(rendered.container.textContent).toContain('有机鲜奶');
    expect(rendered.container.textContent).toContain('旧版库存字段不会写入');

    // Editing notes preserves the legacy-stock warning banner
    const noteField = Array.from(rendered.container.querySelectorAll<HTMLTextAreaElement>('.ai-food-profile-draft-editor textarea.text-input')).at(-1);
    changeInput(noteField as HTMLTextAreaElement, '只改备注');
    expect(rendered.container.textContent).toContain('旧版库存字段不会写入');

    // Clicking approve succeeds (no false "默认单位不能为空" error)
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledTimes(1);
    rendered.unmount();

    // 2. Reverse conflict: payload changes default_unit to match before.unit_conversions -> blocked before submit
    const conflictDraft = foodProfileApproval();
    conflictDraft.initial_values = {
      draft: {
        draftType: 'food_profile',
        schemaVersion: 'food_profile_operation.v1',
        action: 'update',
        targetId: 'food-yogurt',
        expectedRowVersion: 2,
        before: {
          name: '燕麦酸奶',
          type: 'readyMade',
          category: '饮品',
          default_unit: '盒',
          unit_conversions: [{ unit: '箱', ratio_to_default: 6 }],
        },
        payload: {
          name: '燕麦酸奶',
          type: 'readyMade',
          category: '饮品',
          default_unit: '箱',
        },
      },
    };
    const conflictSpy = vi.fn().mockResolvedValue(undefined);
    const conflictRendered = await renderWithQuery(
      <ApprovalPanel approval={conflictDraft} onDecision={conflictSpy} />,
    );
    await act(async () => {
      conflictRendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(conflictRendered.container.querySelector('[role="alert"]')?.textContent).toContain('不能与现有换算单位重复');
    expect(conflictSpy).not.toHaveBeenCalled();
    conflictRendered.unmount();
  });

  it('renders ingredient profile updates with structured before/after fields', async () => {
    const pending = approval({
      approval_type: 'ingredient.update',
      title: '确认更新食材档案',
      approve_label: '更新食材',
      reject_label: '暂不更新',
      draft_schema_version: 'ingredient_profile_operation.v1',
      field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
      initial_values: {
        draft: {
          draftType: 'ingredient_profile',
          schemaVersion: 'ingredient_profile_operation.v1',
          operations: [
            {
              operationId: 'op-egg-update',
              action: 'update',
              targetId: 'ingredient-egg',
              expectedRowVersion: 1,
              before: {
                id: 'ingredient-egg',
                name: '鸡蛋',
                category: '蛋奶',
                default_unit: '盒',
                default_storage: '冷藏',
              },
              payload: {
                name: '鸡蛋',
                category: '蛋奶',
                default_unit: '盒',
                unit_conversions: [{ unit: '枚', ratio_to_default: 10 }],
                default_storage: '冷藏',
                default_expiry_mode: 'days',
                default_expiry_days: 14,
                default_low_stock_threshold: 1,
                notes: '优先买土鸡蛋',
              },
            },
          ],
        },
      },
      submitted_values: {},
    });

    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={() => undefined} />);

    expect(rendered.container.textContent).toContain('修改食材');
    expect(rendered.container.textContent).toContain('当前：鸡蛋 · 蛋奶 · 盒 · 冷藏');
    expect(rendered.container.textContent).toContain('调整后：鸡蛋 · 蛋奶 · 盒 · 冷藏');
    expect(rendered.container.textContent).toContain('只更新食材的默认设置，不直接修改已有库存。');
    expect(rendered.container.querySelector('.ai-draft-summary-card.ai-ingredient-profile-summary-card')).not.toBeNull();
    expect(Array.from(rendered.container.querySelectorAll('.ai-draft-section h3')).map((heading) => heading.textContent)).toEqual(
      expect.arrayContaining(['核心信息', '库存与到期提醒', '高级设置']),
    );
    expect(rendered.container.textContent).toContain('核心信息');
    expect(rendered.container.textContent).toContain('库存与到期提醒');
    expect(rendered.container.textContent).toContain('高级设置');
    expect(rendered.container.textContent).toContain('默认单位');
    expect(rendered.container.textContent).toContain('默认存放');
    expect(rendered.container.textContent).toContain('保质期');
    expect(rendered.container.textContent).toContain('其他单位');
    expect(rendered.container.textContent).toContain('换算为多少默认单位');
    expect(rendered.container.querySelector<HTMLTextAreaElement>('.ai-ingredient-profile-draft-editor textarea.text-input')?.value).toContain('优先买土鸡蛋');
    rendered.unmount();
  });

  it('submits ingredient profile drafts from grouped fields with unit conversion rows', async () => {
    const pending = ingredientProfileApproval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    expect(rendered.container.textContent).toContain('确认后会把食材添加到当前家庭的食材库，不会记录库存数量。');
    expect(rendered.container.textContent).toContain('核心信息');
    expect(rendered.container.textContent).toContain('库存与到期提醒');
    expect(rendered.container.textContent).toContain('高级设置');
    expect(rendered.container.textContent).toContain('低库存提醒值');
    expect(rendered.container.textContent).toContain('当可用库存低于这个数量时提醒');
    expect(rendered.container.querySelectorAll('.ai-ingredient-profile-draft-editor .ai-resource-field-combobox').length).toBeGreaterThanOrEqual(4);

    const conversionRows = rendered.container.querySelectorAll('.ai-ingredient-profile-conversion-row');
    expect(conversionRows).toHaveLength(1);
    expect(conversionRows[0]?.classList.contains('ai-draft-item-card')).toBe(true);
    const conversionUnitInput = conversionRows[0]?.querySelector<HTMLInputElement>('.ai-resource-field-combobox input[role="combobox"]');
    const conversionRatioInput = conversionRows[0]?.querySelector<HTMLInputElement>('input.text-input');
    changeInput(conversionUnitInput as HTMLInputElement, '袋');
    changeInput(conversionRatioInput as HTMLInputElement, '250');

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          operations: [
            expect.objectContaining({
              action: 'create',
              payload: expect.objectContaining({
                name: '梅干菜',
                default_unit: '克',
                default_low_stock_threshold: 50,
                unit_conversions: [{ unit: '袋', ratio_to_default: 250 }],
              }),
            }),
          ],
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('selects ingredient storage from the approval combobox while keeping custom choices available', async () => {
    const pending = ingredientProfileApproval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);
    const storageField = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-resource-field-combobox'))
      .find((field) => field.textContent?.includes('默认存放'));
    const storageInput = storageField?.querySelector<HTMLInputElement>('input[role="combobox"]');
    expect(storageInput?.value).toBe('常温');

    changeInput(storageInput as HTMLInputElement, '冷');
    const chilledOption = Array.from(document.querySelectorAll<HTMLButtonElement>('.ai-combobox-menu button'))
      .find((button) => button.textContent?.includes('冷藏'));
    expect(chilledOption).toBeTruthy();
    await act(async () => {
      chilledOption?.click();
    });
    expect(storageInput?.value).toBe('冷藏');

    changeInput(storageInput as HTMLInputElement, '阳台储物柜');
    expect(document.querySelector('.ai-combobox-menu')?.textContent).toContain('使用自定义：阳台储物柜');

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          operations: [
            expect.objectContaining({
              payload: expect.objectContaining({
                default_storage: '阳台储物柜',
              }),
            }),
          ],
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('renders and submits batch ingredient profile drafts through shared item cards', async () => {
    const pending = ingredientProfileApproval({
      initial_values: {
        draft: {
          draftType: 'ingredient_profile',
          schemaVersion: 'ingredient_profile_operation.v1',
          operations: [
            {
              operationId: 'ingredient-egg',
              action: 'create',
              payload: {
                name: '鸡蛋',
                category: '蛋奶',
                default_unit: '盒',
                unit_conversions: [],
                default_storage: '冷藏',
                default_expiry_mode: 'none',
                default_expiry_days: null,
                default_low_stock_threshold: null,
                notes: '',
              },
            },
            {
              operationId: 'ingredient-milk',
              action: 'create',
              payload: {
                name: '牛奶',
                category: '乳制品',
                default_unit: '盒',
                unit_conversions: [],
                default_storage: '冷藏',
                default_expiry_mode: 'days',
                default_expiry_days: 7,
                default_low_stock_threshold: 1,
                notes: '',
              },
            },
          ],
        },
      },
    });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    expect(rendered.container.querySelector('.ai-draft-summary-card.ai-ingredient-profile-summary-card')).not.toBeNull();
    expect(rendered.container.querySelectorAll('.ai-draft-item-card.ai-ingredient-profile-batch-item')).toHaveLength(2);
    const firstNameInput = Array.from(rendered.container.querySelectorAll<HTMLInputElement>('.ai-ingredient-profile-batch-item input.text-input'))
      .find((input) => input.closest('label')?.textContent?.includes('食材名称'));
    changeInput(firstNameInput as HTMLInputElement, '土鸡蛋');

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          operations: [
            expect.objectContaining({ payload: expect.objectContaining({ name: '土鸡蛋' }) }),
            expect.objectContaining({ payload: expect.objectContaining({ name: '牛奶' }) }),
          ],
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('validates ingredient low stock and unit conversion values before submit', async () => {
    const pending = ingredientProfileApproval();
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);
    const lowStockInput = rendered.container.querySelector<HTMLInputElement>('.ai-ingredient-profile-low-stock input.text-input');
    changeInput(lowStockInput as HTMLInputElement, '0');

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();

    expect(rendered.container.textContent).toContain('低库存提醒值需要大于 0');
    expect(decideSpy).not.toHaveBeenCalled();
    rendered.unmount();
  });

  it('requires ingredient profile name, default unit and default storage before submit', async () => {
    const pending = ingredientProfileApproval({
      initial_values: {
        draft: {
          draftType: 'ingredient_profile',
          schemaVersion: 'ingredient_profile_operation.v1',
          operations: [
            {
              operationId: 'op-empty',
              action: 'create',
              payload: {
                name: '',
                category: '干货',
                default_unit: '',
                unit_conversions: [],
                default_storage: '',
                default_expiry_mode: 'none',
                default_expiry_days: null,
                default_low_stock_threshold: null,
                notes: '',
              },
            },
          ],
        },
      },
    });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(rendered.container.querySelector('[role="alert"]')?.textContent).toContain('食材名称不能为空');

    const nameInput = Array.from(rendered.container.querySelectorAll<HTMLInputElement>('.ai-ingredient-profile-draft-editor input.text-input'))
      .find((input) => input.closest('label')?.textContent?.includes('食材名称'));
    changeInput(nameInput as HTMLInputElement, '梅干菜');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(rendered.container.querySelector('[role="alert"]')?.textContent).toContain('默认单位不能为空');

    const unitInput = rendered.container.querySelector<HTMLInputElement>('.ai-ingredient-profile-draft-editor input[aria-label="默认单位"]');
    changeInput(unitInput as HTMLInputElement, '克');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(rendered.container.querySelector('[role="alert"]')?.textContent).toContain('默认存放位置不能为空');
    expect(decideSpy).not.toHaveBeenCalled();
    rendered.unmount();
  });

  it('shows approved ingredient profile drafts as a compact summary', async () => {
    const resolved = ingredientProfileApproval({
      status: 'approved',
      decision: 'approved',
      submitted_values: {
        draft: {
          draftType: 'ingredient_profile',
          schemaVersion: 'ingredient_profile_operation.v1',
          operations: [
            {
              operationId: 'op-meigancai',
              action: 'create',
              payload: {
                name: '梅干菜',
                category: '干货/腌制菜',
                default_unit: '克',
                unit_conversions: [{ unit: '斤', ratio_to_default: 500 }],
                default_storage: '常温',
                default_expiry_mode: 'days',
                default_expiry_days: 180,
                default_low_stock_threshold: 50,
                notes: '用于榨菜咸肉炒丝瓜等菜谱，使用前可简单冲洗。',
              },
            },
          ],
        },
      },
      resolved_at: '2026-06-14T12:00:00Z',
    });

    const rendered = await renderWithQuery(<ApprovalPanel approval={resolved} onDecision={() => undefined} isLatest />);
    await act(async () => {
      rendered.container.querySelector<HTMLElement>('.ai-approval-head')?.click();
    });

    expect(rendered.container.textContent).toContain('已添加食材信息');
    expect(rendered.container.textContent).toContain('梅干菜');
    expect(rendered.container.textContent).toContain('180 天');
    expect(rendered.container.textContent).toContain('50 克');
    expect(rendered.container.textContent).toContain('斤 = 500 克');
    expect(rendered.container.querySelector('.ai-draft-resolved-summary.ai-ingredient-profile-summary-card')).not.toBeNull();
    expect(rendered.container.querySelector('.ai-ingredient-profile-summary-card input')).toBeNull();
    rendered.unmount();
  });

  it('renders inventory intake grouped by business impact', async () => {
    const pending = approval({
      approval_type: 'inventory_intake.apply',
      title: '确认入库',
      instruction: '确认后会统一登记库存，并按草稿更新关联采购项。',
      approve_label: '确认入库',
      reject_label: '暂不处理',
      draft_schema_version: 'inventory_intake.v1',
      field_schema: [{ name: 'draft', label: '统一入库草稿', type: 'object', widget: 'inventory_intake_editor', required: true }],
      initial_values: {
        draft: {
          draftType: 'inventory_intake',
          schemaVersion: 'inventory_intake.v1',
          clientRequestId: 'ai-inventory-intake-test',
          sourceType: 'receipt_image',
          sourceReference: { mediaId: 'media-1' },
          intakeDate: '2026-07-21',
          intakeDateSource: 'receipt',
          items: [
            {
              lineId: 'egg',
              sourceLineId: 'receipt-1',
              sourceText: '鸡蛋 2个',
              sourceKind: 'shopping_item',
              action: 'stock_and_fulfill',
              shoppingItemId: 'shopping-egg',
              title: '鸡蛋',
              expectedShoppingItemRowVersion: 2,
              targetKind: 'exact_ingredient',
              targetId: 'ingredient-egg',
              expectedIngredientRowVersion: 4,
              plannedQuantity: '2',
              plannedUnit: '个',
              enteredQuantity: '2',
              enteredUnit: '个',
              packageConversion: null,
              inventoryStatus: 'fresh',
              storageLocation: '冷藏',
              notes: '',
              before: { shoppingDone: false },
            },
            {
              lineId: 'salmon',
              sourceLineId: 'receipt-2',
              sourceText: '三文鱼 1公斤',
              sourceKind: 'shopping_item',
              action: 'stock_and_fulfill',
              shoppingItemId: 'shopping-salmon',
              title: '三文鱼',
              expectedShoppingItemRowVersion: 1,
              targetKind: 'exact_ingredient',
              targetId: 'ingredient-salmon',
              expectedIngredientRowVersion: 1,
              plannedQuantity: '1',
              plannedUnit: '公斤',
              enteredQuantity: '1',
              enteredUnit: '公斤',
              packageConversion: { ratio: '2', targetUnit: '块', evidence: 'user_confirmed_once' },
              inventoryStatus: 'fresh',
              storageLocation: '冷藏',
              notes: '',
              before: {},
            },
            {
              lineId: 'milk',
              sourceLineId: 'receipt-3',
              sourceText: '牛奶 1袋',
              sourceKind: 'direct',
              action: 'stock_only',
              shoppingItemId: null,
              title: '牛奶',
              expectedShoppingItemRowVersion: null,
              targetKind: 'food',
              targetId: 'food-milk',
              expectedFoodRowVersion: 3,
              plannedQuantity: null,
              plannedUnit: null,
              enteredQuantity: null,
              enteredUnit: '袋',
              packageConversion: null,
              storageLocation: '冷藏',
              notes: '',
              before: {},
            },
          ],
          ignoredItems: [
            {
              sourceLineId: 'receipt-4',
              sourceText: '垃圾袋 1个',
              displayName: '垃圾袋',
              reasonCode: 'non_inventory_item',
              reason: '非食品库存对象，本次不会入库',
            },
          ],
          summary: {},
        },
      },
    });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    expect(rendered.container.querySelector('.ai-inventory-intake-editor')).not.toBeNull();
    expect(rendered.container.querySelector('.ai-draft-summary-card.ai-inventory-intake-summary-card')?.textContent).toContain('本次库存更新概览');
    expect(Array.from(rendered.container.querySelectorAll('.ai-draft-section h3')).map((heading) => heading.textContent)).toEqual(
      expect.arrayContaining(['采购清单内容', '直接加入库存']),
    );
    expect(rendered.container.querySelector('[role="note"][aria-label="还需要补充"]')).not.toBeNull();
    expect(rendered.container.textContent).toContain('采购清单内容');
    expect(rendered.container.textContent).toContain('直接加入库存');
    expect(rendered.container.textContent).toContain('已忽略');
    expect(rendered.container.textContent).toContain('这里只会加入库存，不会新增或完成采购清单内容');
    expect(rendered.container.textContent).toContain('非食品库存对象');
    expect(rendered.container.textContent).not.toContain('还需确认');
    expect(rendered.container.textContent).toContain('确认加入库存');
    expect(rendered.container.querySelector('.ai-approval-actions .solid-button')?.textContent).toContain('确认加入库存');
    expect(rendered.container.querySelectorAll('button[type="submit"]')).toHaveLength(0);
    expect(rendered.container.querySelectorAll('.ai-approval-actions .solid-button')).toHaveLength(1);

    // ignored rows have no editable controls
    const ignoredSection = rendered.container.querySelector('.ai-inventory-intake-ignored');
    expect(ignoredSection).not.toBeNull();
    expect(ignoredSection?.querySelector('input, select, textarea')).toBeNull();

    // source-compatible actions only
    const shoppingSelect = rendered.container.querySelector<HTMLSelectElement>('select[aria-label="鸡蛋处理方式"]')
      ?? Array.from(rendered.container.querySelectorAll('select')).find((el) => el.closest('*')?.textContent?.includes('鸡蛋'));
    // direct row explanation present; milk missing quantity should block submit
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(rendered.container.querySelector('[role="alert"]')?.textContent).toMatch(/牛奶/);
    expect(decideSpy).not.toHaveBeenCalled();

    const milkToggle = Array.from(rendered.container.querySelectorAll('button')).find((button) => button.textContent?.includes('牛奶'));
    if (milkToggle && !rendered.container.querySelector('input[aria-label="牛奶实际数量"]')) {
      await act(async () => milkToggle.click());
      await flushAsync();
    }
    const milkQty = rendered.container.querySelector<HTMLInputElement>('input[aria-label="牛奶实际数量"]');
    expect(milkQty).not.toBeNull();
    changeInput(milkQty as HTMLInputElement, '1');
    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          draftType: 'inventory_intake',
          schemaVersion: 'inventory_intake.v1',
          items: expect.arrayContaining([
            expect.objectContaining({
              lineId: 'egg',
              shoppingItemId: 'shopping-egg',
              expectedShoppingItemRowVersion: 2,
              targetId: 'ingredient-egg',
              expectedIngredientRowVersion: 4,
            }),
            expect.objectContaining({
              lineId: 'milk',
              sourceKind: 'direct',
              action: 'stock_only',
              enteredQuantity: '1',
            }),
          ]),
          ignoredItems: expect.arrayContaining([
            expect.objectContaining({ displayName: '垃圾袋', reasonCode: 'non_inventory_item' }),
          ]),
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('edits shopping and direct rows through the existing approval payload', async () => {
    const pending = approval({
      approval_type: 'inventory_intake.apply',
      title: '确认入库',
      approve_label: '确认入库',
      reject_label: '暂不处理',
      draft_schema_version: 'inventory_intake.v1',
      field_schema: [{ name: 'draft', label: '统一入库草稿', type: 'object', widget: 'inventory_intake_editor', required: true }],
      initial_values: {
        draft: {
          draftType: 'inventory_intake',
          schemaVersion: 'inventory_intake.v1',
          clientRequestId: 'ai-inventory-intake-edit',
          sourceType: 'manual_text',
          sourceReference: null,
          intakeDate: '2026-07-21',
          intakeDateSource: 'user',
          items: [
            {
              lineId: 'egg',
              sourceLineId: 'line-egg',
              sourceText: '鸡蛋',
              sourceKind: 'shopping_item',
              action: 'stock_and_fulfill',
              shoppingItemId: 'shopping-egg',
              title: '鸡蛋',
              expectedShoppingItemRowVersion: 1,
              targetKind: 'exact_ingredient',
              targetId: 'ingredient-egg',
              expectedIngredientRowVersion: 1,
              plannedQuantity: '6',
              plannedUnit: '个',
              enteredQuantity: '6',
              enteredUnit: '个',
              packageConversion: null,
              inventoryStatus: 'fresh',
              storageLocation: '冷藏',
              notes: '',
              before: {},
            },
            {
              lineId: 'milk',
              sourceLineId: 'line-milk',
              sourceText: '牛奶',
              sourceKind: 'direct',
              action: 'stock_only',
              shoppingItemId: null,
              title: '牛奶',
              expectedShoppingItemRowVersion: null,
              targetKind: 'food',
              targetId: 'food-milk',
              expectedFoodRowVersion: 1,
              plannedQuantity: null,
              plannedUnit: null,
              enteredQuantity: '1',
              enteredUnit: '袋',
              packageConversion: null,
              storageLocation: '冷藏',
              notes: '',
              before: {},
            },
          ],
          ignoredItems: [],
          summary: {},
        },
      },
    });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    // expand the egg row if collapsed
    const eggToggle = Array.from(rendered.container.querySelectorAll('button')).find((button) => button.textContent?.includes('鸡蛋'));
    if (eggToggle && !rendered.container.querySelector('input[aria-label="鸡蛋实际数量"]')) {
      await act(async () => eggToggle.click());
      await flushAsync();
    }
    const eggQty = rendered.container.querySelector<HTMLInputElement>('input[aria-label="鸡蛋实际数量"]');
    expect(eggQty).not.toBeNull();
    changeInput(eggQty as HTMLInputElement, '4');

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          items: expect.arrayContaining([
            expect.objectContaining({ lineId: 'egg', enteredQuantity: '4', shoppingItemId: 'shopping-egg', expectedShoppingItemRowVersion: 1 }),
            expect.objectContaining({ lineId: 'milk', sourceKind: 'direct', targetId: 'food-milk' }),
          ]),
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('renders approved inventory intake read only', async () => {
    const approved = approval({
      approval_type: 'inventory_intake.apply',
      title: '确认入库',
      approve_label: '确认入库',
      reject_label: '暂不处理',
      status: 'approved',
      draft_schema_version: 'inventory_intake.v1',
      field_schema: [{ name: 'draft', label: '统一入库草稿', type: 'object', widget: 'inventory_intake_editor', required: true }],
      initial_values: {
        draft: {
          draftType: 'inventory_intake',
          schemaVersion: 'inventory_intake.v1',
          clientRequestId: 'ai-inventory-intake-readonly',
          sourceType: 'gift',
          sourceReference: null,
          intakeDate: '2026-07-21',
          intakeDateSource: 'user',
          items: [{
            lineId: 'milk',
            sourceLineId: 'line-milk',
            sourceText: '牛奶',
            sourceKind: 'direct',
            action: 'stock_only',
            shoppingItemId: null,
            title: '牛奶',
            expectedShoppingItemRowVersion: null,
            targetKind: 'food',
            targetId: 'food-milk',
            expectedFoodRowVersion: 1,
            plannedQuantity: null,
            plannedUnit: null,
            enteredQuantity: '1',
            enteredUnit: '袋',
            packageConversion: null,
            storageLocation: '冷藏',
            notes: '',
            before: {},
          }],
          ignoredItems: [],
          summary: {},
        },
      },
      submitted_values: {
        draft: {
          draftType: 'inventory_intake',
          schemaVersion: 'inventory_intake.v1',
          clientRequestId: 'ai-inventory-intake-readonly',
          sourceType: 'gift',
          sourceReference: null,
          intakeDate: '2026-07-21',
          intakeDateSource: 'user',
          items: [{
            lineId: 'milk',
            sourceLineId: 'line-milk',
            sourceText: '牛奶',
            sourceKind: 'direct',
            action: 'stock_only',
            shoppingItemId: null,
            title: '牛奶',
            expectedShoppingItemRowVersion: null,
            targetKind: 'food',
            targetId: 'food-milk',
            expectedFoodRowVersion: 1,
            plannedQuantity: null,
            plannedUnit: null,
            enteredQuantity: '1',
            enteredUnit: '袋',
            packageConversion: null,
            storageLocation: '冷藏',
            notes: '',
            before: {},
          }],
          ignoredItems: [],
          summary: {},
        },
      },
    });
    const rendered = await renderWithQuery(<ApprovalPanel approval={approved} onDecision={() => undefined} />);
    expect(rendered.container.textContent).toContain('直接加入库存');
    expect(rendered.container.textContent).toContain('牛奶');
    expect(rendered.container.querySelector('.ai-inventory-intake-editor input:not([disabled])')).toBeNull();
    rendered.unmount();
  });

  it('renders and submits the dedicated ingredient tracking transition form', async () => {
    const pending = approval({
      approval_type: 'ingredient.transition_tracking_mode',
      title: '确认切换数量追踪方式',
      approve_label: '确认切换',
      reject_label: '暂不切换',
      draft_schema_version: 'ingredient_profile_operation.v1',
      field_schema: [{ name: 'draft', label: '追踪方式切换', type: 'object', widget: 'textarea', required: true }],
      initial_values: {
        draft: {
          draftType: 'ingredient_profile',
          schemaVersion: 'ingredient_profile_operation.v1',
          operations: [
            {
              operationId: 'op-transition-1',
              action: 'transition_tracking_mode',
              targetId: 'ingredient-eggs',
              before: { name: '鸡蛋', quantity_tracking_mode: 'track_quantity' },
              payload: {
                target_mode: 'not_track_quantity',
                expected_ingredient_row_version: 3,
                expected_state_row_version: null,
                observed_batches: [{ inventory_item_id: 'inventory-eggs', expected_row_version: 2 }],
                presence_resolution: {
                  availability_level: 'sufficient',
                  inventory_status: 'fresh',
                  purchase_date: '2026-07-20',
                  expiry_date: null,
                  storage_location: '冷藏',
                  notes: '',
                  mark_inventory_confirmed: false,
                },
                exact_resolution: null,
              },
            },
          ],
        },
      },
    });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    expect(rendered.container.querySelector('.ai-ingredient-tracking-transition')).not.toBeNull();
    expect(rendered.container.querySelector('[role="alert"][aria-label="切换库存管理方式的影响"]')).not.toBeNull();
    expect(rendered.container.textContent).toContain('具体数量');
    expect(rendered.container.textContent).toContain('只记录是否有库存');
    expect(rendered.container.textContent).toContain('现有库存会改为只记录是否有库存');

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          operations: [expect.objectContaining({ action: 'transition_tracking_mode' })],
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('renders meal composition correction with a fixed no-inventory-adjustment warning', async () => {
    const pending = approval({
      approval_type: 'meal_log.update_composition',
      title: '确认纠正餐食内容',
      approve_label: '确认纠正',
      reject_label: '暂不修改',
      draft_schema_version: 'meal_log_operation.v1',
      field_schema: [{ name: 'draft', label: '餐食组成', type: 'object', widget: 'textarea', required: true }],
      initial_values: {
        draft: {
          draftType: 'meal_log',
          schemaVersion: 'meal_log_operation.v1',
          action: 'update_composition',
          targetId: 'meal-log-dinner',
          expectedRowVersion: 2,
          before: {
            date: '2026-07-20',
            mealType: 'dinner',
            foods: [{ entryId: 'entry-milk', foodId: 'food-milk', name: '牛奶', servings: 1, note: '' }],
          },
          payload: {
            foods: [
              { entryId: 'entry-bread', foodId: 'food-bread', name: '全麦面包', servings: 0.5, note: '实际半份' },
            ],
            inventoryAdjustment: 'none',
          },
        },
      },
    });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={pending} onDecision={decideSpy} />);

    expect(rendered.container.querySelector('.ai-meal-composition-correction')).not.toBeNull();
    expect(rendered.container.textContent).toContain('牛奶');
    expect(rendered.container.textContent).toContain('全麦面包');
    expect(rendered.container.textContent).toContain('不会补回、追加或重新计算历史库存');
    expect(rendered.container.querySelector('.ai-draft-impact-note.tone-warning.ai-meal-composition-inventory-boundary')).not.toBeNull();

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      pending,
      'approved',
      {
        draft: expect.objectContaining({
          action: 'update_composition',
          payload: expect.objectContaining({ inventoryAdjustment: 'none' }),
        }),
      },
      '',
    );
    rendered.unmount();
  });

  it('uses a native button for approval header, marks collapsed body inert, and hides empty readonly comments', async () => {
    const resolved = approval({
      status: 'rejected',
      comment: '',
    });
    const rendered = await renderWithQuery(<ApprovalPanel approval={resolved} isLatest={false} onDecision={() => undefined} />);
    const heading = rendered.container.querySelector('h3.ai-approval-heading');
    const head = heading?.querySelector('button.ai-approval-head');
    expect(heading).not.toBeNull();
    expect(head).not.toBeNull();
    expect(head?.querySelector('div, h3, p')).toBeNull();
    expect(head?.getAttribute('aria-expanded')).toBe('false');
    const wrapper = rendered.container.querySelector('.ai-approval-body-wrapper');
    expect(wrapper?.hasAttribute('inert')).toBe(true);
    expect(rendered.container.querySelector('.ai-approval-comment-field')).toBeNull();

    await act(async () => {
      (head as HTMLButtonElement).click();
    });
    expect(head?.getAttribute('aria-expanded')).toBe('true');
    expect(wrapper?.hasAttribute('inert')).toBe(false);
    rendered.unmount();
  });

  it('allows 0.5 half-star and cleared null ratings in meal_log rate_food approvals', async () => {
    const baseRating = mealLogRatingApproval();
    const baseDraft = baseRating.initial_values.draft as Record<string, unknown>;
    const halfStarApproval = approval({
      ...baseRating,
      initial_values: {
        draft: {
          ...baseDraft,
          payload: {
            foodEntryRatings: [{ id: 'entry-tomato-egg', rating: 0.5 }],
          },
        },
      },
    });
    const decideHalfStar = vi.fn().mockResolvedValue(undefined);
    const halfRendered = await renderWithQuery(<ApprovalPanel approval={halfStarApproval} onDecision={decideHalfStar} />);
    await act(async () => {
      halfRendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideHalfStar).toHaveBeenCalledWith(
      halfStarApproval,
      'approved',
      expect.objectContaining({
        draft: expect.objectContaining({
          payload: { foodEntryRatings: [{ id: 'entry-tomato-egg', rating: 0.5 }] },
        }),
      }),
      '',
    );
    halfRendered.unmount();

    const clearedApproval = approval({
      ...baseRating,
      initial_values: {
        draft: {
          ...baseDraft,
          payload: {
            foodEntryRatings: [{ id: 'entry-tomato-egg', rating: null }],
          },
        },
      },
    });
    const decideCleared = vi.fn().mockResolvedValue(undefined);
    const clearedRendered = await renderWithQuery(<ApprovalPanel approval={clearedApproval} onDecision={decideCleared} />);
    await act(async () => {
      clearedRendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideCleared).toHaveBeenCalledWith(
      clearedApproval,
      'approved',
      expect.objectContaining({
        draft: expect.objectContaining({
          payload: { foodEntryRatings: [{ id: 'entry-tomato-egg', rating: null }] },
        }),
      }),
      '',
    );
    clearedRendered.unmount();
  });

  it('displays persisted approval.comment on resolved readonly approvals', async () => {
    const resolved = approval({
      status: 'approved',
      comment: '按晚饭人数确认执行',
    });
    const rendered = await renderWithQuery(<ApprovalPanel approval={resolved} isLatest={false} onDecision={() => undefined} />);
    const head = rendered.container.querySelector<HTMLButtonElement>('button.ai-approval-head');
    await act(async () => {
      head?.click();
    });
    const commentInput = rendered.container.querySelector<HTMLInputElement>('.ai-approval-comment-field input');
    expect(commentInput?.value).toBe('按晚饭人数确认执行');
    expect(commentInput?.disabled).toBe(true);
    rendered.unmount();
  });

  it('normalizes food_profile items in changeset submit values while keeping set_favorite intact and renders family_memory items', async () => {
    const bundleApproval = approval({
      id: 'approval-bundle-food-memory',
      approval_type: 'changeset.commit',
      changeset_id: 'cs-food-memory-1',
      changeset_version: 1,
      title: '确认多项更新',
      field_schema: [{ name: 'changeset', label: '变更包', type: 'object', widget: 'changeset_bundle_editor', required: true }],
      initial_values: {
        changeset: {
          schemaVersion: 'changeset_bundle.v1',
          changesetId: 'cs-food-memory-1',
          changesetVersion: 1,
          bundleKind: 'mixed',
          items: [
            {
              draftId: 'draft-food-update',
              draftVersion: 1,
              seq: 1,
              draftType: 'food_profile',
              selected: true,
              payload: {
                draftType: 'food_profile',
                schemaVersion: 'food_profile_operation.v1',
                action: 'update',
                targetId: 'food-1',
                expectedRowVersion: 1,
                before: { name: '酸奶', type: 'readyMade', category: '饮品' },
                payload: {
                  name: '酸奶',
                  type: 'readyMade',
                  category: '饮品',
                  stock_unit: '杯',
                  stock_quantity: 2,
                },
              },
            },
            {
              draftId: 'draft-food-fav',
              draftVersion: 1,
              seq: 2,
              draftType: 'food_profile',
              selected: true,
              payload: {
                draftType: 'food_profile',
                schemaVersion: 'food_profile_operation.v1',
                action: 'set_favorite',
                targetId: 'food-2',
                expectedRowVersion: 1,
                before: { name: '番茄炒蛋', favorite: false },
                payload: { favorite: true },
              },
            },
            {
              draftId: 'draft-memory-1',
              draftVersion: 1,
              seq: 3,
              draftType: 'family_memory',
              selected: true,
              payload: {
                draftType: 'family_memory',
                schemaVersion: 'family_memory.v1',
                action: 'create',
                category: 'dietary_preference',
                scope: 'family',
                content: '家人晚饭偏好少油清淡',
              },
            },
          ],
        },
      },
    });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const rendered = await renderWithQuery(<ApprovalPanel approval={bundleApproval} onDecision={decideSpy} />);
    expect(rendered.container.textContent).toContain('家庭记忆');

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledTimes(1);
    const submitted = decideSpy.mock.calls[0]?.[2] as { changeset: { items: Array<{ draftId: string; payload: Record<string, unknown> }> } };
    const foodUpdate = submitted.changeset.items.find((item) => item.draftId === 'draft-food-update');
    const foodFav = submitted.changeset.items.find((item) => item.draftId === 'draft-food-fav');
    expect((foodUpdate?.payload.payload as Record<string, unknown>).default_unit).toBe('杯');
    expect((foodUpdate?.payload.payload as Record<string, unknown>).stock_quantity).toBeUndefined();
    expect(foodFav?.payload.payload).toEqual({ favorite: true });
    rendered.unmount();
  });

  it('routes recipe.cook to recipe_cook instead of recipe and handles mixed create/update ingredient_profile operations[]', async () => {
    const cookPending = approval({
      approval_type: 'recipe.cook',
      title: '确认做菜扣库存',
      approve_label: '确认做菜',
      reject_label: '取消',
      draft_schema_version: 'recipe_cook_operation.v2',
      initial_values: {
        draft: {
          schemaVersion: 'recipe_cook_operation.v2',
          recipeId: 'recipe-1',
          title: '番茄炒蛋',
          date: '2026-07-20',
          mealType: 'dinner',
          servings: 2,
          previewItems: [],
          shortages: [],
        },
      },
    });
    const cookRendered = await renderWithQuery(<ApprovalPanel approval={cookPending} onDecision={() => undefined} />);
    expect(cookRendered.container.textContent).toContain('番茄炒蛋');
    expect(cookRendered.container.textContent).not.toContain('菜谱信息');
    cookRendered.unmount();

    const mixedIngredientPending = ingredientProfileApproval({
      initial_values: {
        draft: {
          draftType: 'ingredient_profile',
          schemaVersion: 'ingredient_profile_operation.v1',
          operations: [
            {
              operationId: 'op-create-1',
              action: 'create',
              payload: {
                name: '海盐',
                category: '调味品',
                default_unit: '克',
                unit_conversions: [],
                default_storage: '常温',
                default_expiry_mode: 'none',
                default_expiry_days: null,
                default_low_stock_threshold: null,
                notes: '',
              },
            },
            {
              operationId: 'op-update-2',
              action: 'update',
              targetId: 'ing-pepper',
              expectedRowVersion: 2,
              before: { id: 'ing-pepper', name: '黑胡椒', category: '调味品', default_unit: '克', default_storage: '常温' },
              payload: {
                name: '黑胡椒碎',
                category: '调味品',
                default_unit: '克',
                unit_conversions: [],
                default_storage: '常温',
                default_expiry_mode: 'none',
                default_expiry_days: null,
                default_low_stock_threshold: null,
                notes: '现磨',
              },
            },
          ],
        },
      },
    });
    const decideSpy = vi.fn().mockResolvedValue(undefined);
    const mixedRendered = await renderWithQuery(<ApprovalPanel approval={mixedIngredientPending} onDecision={decideSpy} />);
    expect(mixedRendered.container.querySelectorAll('.ai-ingredient-profile-batch-item')).toHaveLength(2);
    await act(async () => {
      mixedRendered.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(decideSpy).toHaveBeenCalledWith(
      mixedIngredientPending,
      'approved',
      {
        draft: expect.objectContaining({
          schemaVersion: 'ingredient_profile_operation.v1',
          operations: [
            expect.objectContaining({ action: 'create', payload: expect.objectContaining({ name: '海盐' }) }),
            expect.objectContaining({ action: 'update', targetId: 'ing-pepper', payload: expect.objectContaining({ name: '黑胡椒碎' }) }),
          ],
        }),
      },
      '',
    );
    mixedRendered.unmount();
  });

  it('renders 已确认 · 未写入 with failed status styling when an approved draft failed execution', async () => {
    const approvedFailed = approval({
      status: 'approved',
      decision: 'approved',
      title: '确认加入库存',
    });
    const rendered = await renderWithQuery(
      <ApprovalPanel approval={approvedFailed} executionFailed onDecision={() => undefined} />,
    );
    const badge = rendered.container.querySelector('.ai-approval-status');
    expect(badge).not.toBeNull();
    expect(badge?.className).toContain('status-failed');
    expect(badge?.textContent).toBe('已确认 · 未写入');
    rendered.unmount();
  });

  it('allows submitting recipe_cook approval with shortages only when allowPartialInventoryDeduction is true', async () => {
    const shortages = [
      {
        ingredient_id: 'ingredient-salt',
        ingredient_name: '细盐',
        required_quantity: 3,
        available_quantity: 0,
        missing_quantity: 3,
        unit: '克',
      },
    ];

    const blockedApproval = recipeCookApproval({
      shortages,
      allowPartialInventoryDeduction: false,
    });
    const blockedDecide = vi.fn().mockResolvedValue(undefined);
    const blockedView = await renderWithQuery(
      <ApprovalPanel approval={blockedApproval} onDecision={blockedDecide} />,
    );
    await act(async () => {
      blockedView.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(blockedDecide).not.toHaveBeenCalled();
    expect(blockedView.container.textContent).toContain('这份做菜安排还缺食材，暂时不能确认');
    blockedView.unmount();

    const partialApproval = recipeCookApproval({
      shortages,
      allowPartialInventoryDeduction: true,
    });
    const partialDecide = vi.fn().mockResolvedValue(undefined);
    const partialView = await renderWithQuery(
      <ApprovalPanel approval={partialApproval} onDecision={partialDecide} />,
    );
    expect(partialView.container.textContent).toContain('跳过 1 项缺料，扣减现有库存');
    expect(partialView.container.textContent).toContain('将跳过缺料项');
    expect(partialView.container.textContent).toContain('本次做菜将跳过该项，不扣减库存');

    await act(async () => {
      partialView.container.querySelector<HTMLButtonElement>('.ai-approval-actions .solid-button')?.click();
    });
    await flushAsync();
    expect(partialDecide).toHaveBeenCalledTimes(1);
    expect(partialDecide).toHaveBeenCalledWith(
      partialApproval,
      'approved',
      {
        draft: expect.objectContaining({
          allowPartialInventoryDeduction: true,
          shortages,
        }),
      },
      '',
    );
    partialView.unmount();
  });

  it('deduplicates repeated category and food type text in food_profile brief summary', async () => {
    const foodProfilePending = approval({
      approval_type: 'food_profile.create',
      title: '确认创建食物档案',
      draft_schema_version: 'food_profile_operation.v1',
      initial_values: {
        draft: {
          draftType: 'food_profile',
          schemaVersion: 'food_profile_operation.v1',
          action: 'create',
          payload: {
            name: '番茄炒蛋',
            type: 'selfMade',
            category: '家常菜',
          },
        },
      },
    });
    const rendered = await renderWithQuery(
      <ApprovalPanel approval={foodProfilePending} onDecision={() => undefined} />,
    );
    expect(rendered.container.textContent).toContain('番茄炒蛋 · 家常菜');
    expect(rendered.container.textContent).not.toContain('家常菜 · 家常菜');
    rendered.unmount();
  });

  it('distinguishes partial available stock deduction from zero-stock skip in recipe_cook approval view', async () => {
    const mixedShortages = [
      {
        ingredient_id: 'ingredient-tomato',
        ingredient_name: '番茄',
        required_quantity: 5,
        available_quantity: 2,
        missing_quantity: 3,
        unit: '个',
      },
      {
        ingredient_id: 'ingredient-salt',
        ingredient_name: '细盐',
        required_quantity: 3,
        available_quantity: 0,
        missing_quantity: 3,
        unit: '克',
      },
    ];
    const mixedApproval = recipeCookApproval({
      allowPartialInventoryDeduction: true,
      previewItems: [
        {
          ingredient_id: 'ingredient-tomato',
          ingredient_name: '番茄',
          requested_quantity: 5,
          unit: '个',
          deduction_note: '库存不足，已扣减现有库存，缺少部分仅记录提醒',
          batches: [
            {
              inventory_item_id: 'inventory-tomato-1',
              quantity: 2,
              unit: '个',
              purchase_date: '2026-06-08',
              expiry_date: '2026-06-15',
              storage_location: '冷藏',
            },
          ],
        },
      ],
      shortages: mixedShortages,
    });

    const rendered = await renderWithQuery(
      <ApprovalPanel approval={mixedApproval} onDecision={() => undefined} />,
    );
    expect(rendered.container.textContent).toContain('按现有库存扣减（含 2 项缺口）');
    expect(rendered.container.textContent).toContain('部分扣减与跳过说明');
    expect(rendered.container.textContent).toContain('本次做菜将先扣减现有可用库存，缺少部分跳过不补扣。');
    expect(rendered.container.textContent).toContain('本次做菜将跳过该项，不扣减库存。');
    expect(rendered.container.textContent).toContain('库存不足，已扣减现有库存，缺少部分仅记录提醒');
    rendered.unmount();
  });

  it('excludes not_track_quantity items from recipe_cook deduction count and hides scaled quantities', async () => {
    const approval = recipeCookApproval({
      previewItems: [
        {
          ingredient_id: 'ingredient-tomato',
          ingredient_name: '番茄',
          requested_quantity: 2,
          unit: '个',
          quantity_tracking_mode: 'track_quantity',
          batches: [
            {
              inventory_item_id: 'inventory-tomato-1',
              quantity: 2,
              unit: '个',
              purchase_date: '2026-06-08',
              expiry_date: '2026-06-15',
              storage_location: '冷藏',
            },
          ],
        },
        {
          ingredient_id: 'ingredient-soy',
          ingredient_name: '生抽',
          requested_quantity: 0.67,
          unit: '瓶',
          quantity_tracking_mode: 'not_track_quantity',
          deduction_note: '仅确认有库存，未扣减数量',
          batches: [],
        },
      ],
      shortages: [
        {
          ingredient_id: 'ingredient-pepper',
          ingredient_name: '白胡椒粉',
          required_quantity: 0.67,
          available_quantity: 0,
          missing_quantity: 0.67,
          unit: '瓶',
          shortage_type: 'presence',
        },
      ],
    });

    const rendered = await renderWithQuery(
      <ApprovalPanel approval={approval} onDecision={() => undefined} />,
    );
    expect(rendered.container.textContent).toContain('1 种食材');
    expect(rendered.container.textContent).toContain('1 种（不扣减）');
    expect(rendered.container.textContent).toContain('以下常备食材已确认在库，本次不会扣减数量：生抽');
    expect(rendered.container.textContent).toContain('家里暂无可用库存 · 仅记有无（不会扣减）');
    expect(rendered.container.textContent).not.toContain('0.67 瓶');
    rendered.unmount();
  });

  it('resolves meal log participant names lazily and renders photo thumbnails from conversation context or mediaApi without exposing raw IDs', async () => {
    vi.spyOn(api, 'getMembers').mockResolvedValue([
      {
        id: 'user-linran',
        username: 'linran',
        display_name: '林然',
        avatar_seed: 'linran',
        role: 'Owner',
        status: 'active',
      } as Member,
    ]);
    const mediaAccessSpy = vi.spyOn(mediaApi, 'getMediaAccess').mockResolvedValue({
      id: 'photo-remote-2',
      url: '/media/remote-2.jpg',
      thumb_url: '/media/remote-2-thumb.jpg',
      alt: '蒜蓉西兰花',
      source: 'upload',
      created_at: '2026-06-10T00:00:00Z',
    } as unknown as MediaAsset);
    const localMediaMap = new Map<string, MediaAsset>([
      [
        'photo-local-1',
        {
          id: 'photo-local-1',
          url: '/media/local-1.jpg',
          thumb_url: '/media/local-1-thumb.jpg',
          alt: '番茄炒蛋成菜',
          source: 'upload',
          created_at: '2026-06-10T00:00:00Z',
        } as unknown as MediaAsset,
      ],
    ]);
    const pending = mealLogApproval({
      participantUserIds: ['user-linran', 'user-unknown-99'],
      mediaIds: ['photo-local-1', 'photo-remote-2'],
    });

    const rendered = await renderWithQuery(
      <AiConversationMediaProvider mediaById={localMediaMap}>
        <ApprovalPanel approval={pending} onDecision={vi.fn()} />
      </AiConversationMediaProvider>,
    );
    await waitForAsync();

    expect(rendered.container.textContent).toContain('林然');
    expect(rendered.container.textContent).toContain('家庭成员');
    expect(rendered.container.textContent).toContain('番茄炒蛋成菜');
    expect(rendered.container.textContent).toContain('蒜蓉西兰花');
    expect(rendered.container.textContent).not.toContain('user-linran');
    expect(rendered.container.textContent).not.toContain('user-unknown-99');
    expect(rendered.container.textContent).not.toContain('photo-local-1');
    expect(rendered.container.textContent).not.toContain('photo-remote-2');
    expect(mediaAccessSpy).toHaveBeenCalledTimes(1);
    expect(mediaAccessSpy).toHaveBeenCalledWith('photo-remote-2');
    expect(rendered.container.querySelectorAll('.ai-meal-log-media-chip-thumb')).toHaveLength(2);
    rendered.unmount();
  });

  it('places approval actions in a non-scrolling footer, localizes legacy meal plan title, trims favorite redundancy, and shows inventory remaining preview', async () => {
    // 1. Footer sits outside .ai-approval-body-content and localizes legacy meal plan title.
    const planPending = mealPlanOperationApproval({ title: '确认应用餐食计划变更' });
    const planRendered = await renderWithQuery(<ApprovalPanel approval={planPending} onDecision={vi.fn()} />);
    await waitForAsync();
    expect(planRendered.container.textContent).toContain('确认调整餐食计划');
    const bodyContent = planRendered.container.querySelector('.ai-approval-body-content');
    const footer = planRendered.container.querySelector('.ai-approval-footer');
    expect(bodyContent).not.toBeNull();
    expect(footer).not.toBeNull();
    expect(bodyContent?.contains(footer)).toBe(false);
    expect(footer?.querySelector('.ai-approval-actions')).not.toBeNull();
    planRendered.unmount();

    // 2. food_profile set_favorite uses a compact 2-item summary and omits duplicate <p> lines inside the card body.
    const favPending = foodProfileFavoriteApproval();
    const favRendered = await renderWithQuery(<ApprovalPanel approval={favPending} onDecision={vi.fn()} />);
    await waitForAsync();
    expect(favRendered.container.querySelectorAll('.ai-food-profile-summary-card .ai-draft-summary-item')).toHaveLength(2);
    expect(favRendered.container.textContent).toContain('未收藏 → 已收藏');
    const favCard = favRendered.container.querySelector('.ai-food-profile-favorite-card');
    expect(favCard).not.toBeNull();
    // Only the card header summary <p> remains; the redundant before/after body <p> lines are gone.
    expect(favCard?.querySelectorAll('p')).toHaveLength(1);
    favRendered.unmount();

    // 3. inventory consume editor removes duplicate inline image and renders remaining preview.
    const invConsumePending = approval({
      approval_type: 'inventory.apply',
      title: '确认核销库存',
      approve_label: '确认消耗',
      reject_label: '暂不处理',
      draft_schema_version: 'inventory_operation.v1',
      field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
      initial_values: {
        draft: {
          draftType: 'inventory_operation',
          schemaVersion: 'inventory_operation.v1',
          operations: [
            {
              operationId: 'op-inv-consume-1',
              action: 'consume',
              summary: '消耗鲜牛奶',
              ingredientId: 'ing-milk',
              ingredientName: '鲜牛奶',
              quantity: 1,
              unit: '盒',
              remainingQuantity: 3,
              imageUrl: '/media/milk.jpg',
            },
          ],
        },
      },
      submitted_values: {},
    });
    const invRendered = await renderWithQuery(<ApprovalPanel approval={invConsumePending} onDecision={vi.fn()} />);
    await waitForAsync();
    expect(invRendered.container.querySelector('.ai-inventory-operation-img')).toBeNull();
    expect(invRendered.container.textContent).toContain('当前 3 盒 → 预计剩余 2 盒');
    invRendered.unmount();

    // 4. Switching unit away from selected batch unit omits mismatched remaining preview instead of subtracting incompatible units.
    const invMismatchPending = approval({
      approval_type: 'inventory.apply',
      title: '确认丢弃库存',
      approve_label: '确认丢弃',
      reject_label: '暂不处理',
      draft_schema_version: 'inventory_operation.v1',
      field_schema: [{ name: 'draft', label: '草稿内容', type: 'object', widget: 'textarea', required: true }],
      initial_values: {
        draft: {
          draftType: 'inventory_operation',
          schemaVersion: 'inventory_operation.v1',
          operations: [
            {
              operationId: 'op-inv-mismatch-1',
              action: 'dispose',
              summary: '丢弃鲜牛奶',
              ingredientId: 'ing-milk',
              ingredientName: '鲜牛奶',
              inventoryItemId: 'batch-1',
              quantity: 500,
              unit: '毫升',
              remainingQuantity: 3,
              batchOptions: [
                { id: 'batch-1', label: '冷藏批次', remainingQuantity: 3, unit: '盒' },
              ],
            },
          ],
        },
      },
      submitted_values: {},
    });
    const invMismatchRendered = await renderWithQuery(
      <ApprovalPanel approval={invMismatchPending} onDecision={vi.fn()} />,
    );
    await waitForAsync();
    expect(invMismatchRendered.container.textContent).not.toContain('预计剩余');
    invMismatchRendered.unmount();
  });
});
