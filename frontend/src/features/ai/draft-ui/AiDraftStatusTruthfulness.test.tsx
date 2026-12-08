import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AiApprovalRequest, AiChangesetBundle, AiGeneratedRecipeDraft } from '../../../api/types';
import { AiDraftRenderer } from './AiDraftRenderer';

const NON_APPROVED_STATUSES = ['rejected', 'expired', 'cancelled', 'canceled'] as const;
const ALL_RESOLVED_STATUSES = ['approved', ...NON_APPROVED_STATUSES] as const;

const FORBIDDEN_NON_APPROVED_PHRASES = [
  '已按确认内容完成',
  '已按确认执行',
  '待确认变更',
  '待确认采购清单',
  '待确认餐食计划',
  '确认后会保存',
  '确认后只更新',
  '已执行',
  '已勾选',
];

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const emptyRecipe: AiGeneratedRecipeDraft = {
  title: '番茄炒蛋',
  servings: 2,
  prep_minutes: 15,
  difficulty: 'easy',
  ingredient_items: [{ ingredient_name: '番茄', quantity: 2, unit: '个', note: '' }],
  steps: [{ title: '切番茄', text: '把番茄切块' }, { title: '炒鸡蛋', text: '热锅下油炒匀' }],
  tips: '',
  scene_tags: ['快手'],
  media_ids: [],
};

const sampleChangesetBundle: AiChangesetBundle = {
  schemaVersion: 'changeset_bundle.v1',
  changesetId: 'changeset-1',
  changesetVersion: 1,
  bundleKind: 'staging_changeset_v1',
  summary: '下周晚餐和采购清单',
  items: [
    {
      draftId: 'draft-1',
      draftType: 'meal_plan',
      draftVersion: 1,
      seq: 1,
      selected: true,
      previewSummary: '周一晚餐：番茄炒蛋',
      dryRunStatus: 'ok',
      payload: {
        draftType: 'meal_plan',
        schemaVersion: 'meal_plan_operation.v1',
        operations: [{
          operationId: 'op-cs-plan-1',
          action: 'create',
          payload: { date: '2026-12-07', mealType: 'dinner', title: '番茄炒蛋', foodId: 'food-1' },
        }],
      },
    },
    {
      draftId: 'draft-2',
      draftType: 'shopping_list',
      draftVersion: 1,
      seq: 2,
      selected: false,
      previewSummary: '采购番茄 4 个',
      dryRunStatus: 'ok',
      payload: {
        draftType: 'shopping_list',
        schemaVersion: 'shopping_list_operation.v1',
        operations: [{
          operationId: 'op-cs-shop-1',
          action: 'create',
          payload: { title: '番茄', quantity: 4, unit: '个' },
        }],
      },
    },
  ],
};

type DraftCase = {
  name: string;
  draftType: string;
  changesetApproval?: boolean;
  changesetBundle?: AiChangesetBundle | null;
  structuredDraft: Record<string, unknown>;
};

const DRAFT_CASES: DraftCase[] = [
  {
    name: 'changeset_bundle',
    draftType: 'changeset_bundle',
    changesetApproval: true,
    changesetBundle: sampleChangesetBundle,
    structuredDraft: {},
  },
  {
    name: 'recipe_create',
    draftType: 'recipe',
    structuredDraft: {
      draftType: 'recipe',
      schemaVersion: 'recipe_operation.v1',
      action: 'create',
      payload: emptyRecipe,
    },
  },
  {
    name: 'recipe_operation',
    draftType: 'recipe',
    structuredDraft: {
      draftType: 'recipe',
      schemaVersion: 'recipe_operation.v1',
      action: 'update',
      before: { title: '番茄炒蛋', servings: 2, difficulty: 'easy' },
      payload: { title: '番茄滑蛋', servings: 3, difficulty: 'easy', ingredient_items: [], steps: [] },
    },
  },
  {
    name: 'recipe_cook',
    draftType: 'recipe_cook',
    structuredDraft: {
      title: '番茄炒蛋',
      date: '2026-12-03',
      mealType: 'dinner',
      servings: 2,
      previewItems: [],
      shortages: [],
    },
  },
  {
    name: 'meal_plan',
    draftType: 'meal_plan',
    structuredDraft: {
      draftType: 'meal_plan',
      schemaVersion: 'meal_plan_operation.v1',
      operations: [{
        operationId: 'op-plan-1',
        action: 'create',
        payload: { date: '2026-12-03', mealType: 'dinner', title: '番茄炒蛋', foodId: 'food-1' },
      }],
    },
  },
  {
    name: 'shopping_list',
    draftType: 'shopping_list',
    structuredDraft: {
      draftType: 'shopping_list',
      schemaVersion: 'shopping_list_operation.v1',
      operations: [{
        operationId: 'op-shop-1',
        action: 'create',
        payload: { title: '番茄', quantity: 4, unit: '个' },
      }],
    },
  },
  {
    name: 'inventory_intake',
    draftType: 'inventory_intake',
    structuredDraft: {
      intakeDate: '2026-12-03',
      intakeDateSource: 'today_default',
      items: [{
        lineId: 'line-1',
        title: '鸡蛋',
        action: 'stock_only',
        sourceKind: 'direct',
        targetKind: 'exact_ingredient',
        enteredQuantity: 10,
        enteredUnit: '个',
        storageLocation: '冷藏',
      }],
      ignoredItems: [],
    },
  },
  {
    name: 'inventory_operation',
    draftType: 'inventory_operation',
    structuredDraft: {
      operations: [{
        action: 'consume',
        targetType: 'ingredient',
        ingredientId: 'ing-1',
        ingredientName: '鸡蛋',
        quantity: 2,
        unit: '个',
      }],
    },
  },
  {
    name: 'meal_log',
    draftType: 'meal_log',
    structuredDraft: {
      draftType: 'meal_log',
      schemaVersion: 'meal_log_operation.v1',
      action: 'create',
      payload: {
        date: '2026-12-03',
        mealType: 'dinner',
        foods: [{ foodId: 'food-1', name: '番茄炒蛋', servings: 1 }],
      },
    },
  },
  {
    name: 'meal_composition_correction',
    draftType: 'meal_log',
    structuredDraft: {
      action: 'update_composition',
      before: { foods: [{ foodId: 'food-1', name: '牛奶', servings: 1 }] },
      payload: { foods: [{ foodId: 'food-2', name: '豆浆', servings: 1 }], inventoryAdjustment: 'none' },
    },
  },
  {
    name: 'food_profile',
    draftType: 'food_profile',
    structuredDraft: {
      draftType: 'food_profile',
      schemaVersion: 'food_profile_operation.v1',
      action: 'create',
      payload: { name: '全麦面包', type: 'packaged', category: '主食' },
    },
  },
  {
    name: 'ingredient_profile',
    draftType: 'ingredient_profile',
    structuredDraft: {
      draftType: 'ingredient_profile',
      schemaVersion: 'ingredient_profile_operation.v1',
      operations: [{
        operationId: 'op-ing-1',
        action: 'create',
        payload: { name: '黑胡椒', category: '调味品', default_unit: '克', default_storage: '常温' },
      }],
    },
  },
  {
    name: 'ingredient_profile_batch',
    draftType: 'ingredient_profile',
    structuredDraft: {
      draftType: 'ingredient_profile',
      schemaVersion: 'ingredient_profile_operation.v1',
      operations: [
        { operationId: 'op-1', action: 'create', payload: { name: '黑胡椒', category: '调味品', default_unit: '克' } },
        { operationId: 'op-2', action: 'create', payload: { name: '白胡椒', category: '调味品', default_unit: '克' } },
      ],
    },
  },
  {
    name: 'ingredient_tracking_transition',
    draftType: 'ingredient_profile',
    structuredDraft: {
      draftType: 'ingredient_profile',
      schemaVersion: 'ingredient_profile_operation.v1',
      operations: [{
        operationId: 'op-transition-1',
        action: 'transition_tracking_mode',
        before: { name: '鸡蛋', quantity_tracking_mode: 'track_quantity' },
        payload: {
          target_mode: 'not_track_quantity',
          observed_batches: [],
          presence_resolution: { availability_level: 'sufficient', storage_location: '冷藏' },
        },
      }],
    },
  },
];

let container: HTMLDivElement | null = null;
let root: Root | null = null;

afterEach(() => {
  act(() => {
    root?.unmount();
  });
  root = null;
  container?.remove();
  container = null;
});

function renderDraft(draftCase: DraftCase, status: string) {
  if (!container) {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  }
  const approval: AiApprovalRequest = {
    id: `approval-${draftCase.name}-${status}`,
    conversation_id: 'conv-1',
    run_id: 'run-1',
    draft_id: 'draft-1',
    draft_version: 1,
    draft_schema_version: 'v1',
    approval_type: draftCase.draftType,
    title: '审批标题',
    instruction: '请确认',
    approve_label: '确认',
    reject_label: '拒绝',
    require_reject_comment: false,
    status: status as AiApprovalRequest['status'],
    field_schema: [],
    initial_values: {},
    submitted_values: {},
    created_at: '2026-12-03T10:00:00Z',
  };
  act(() => {
    root?.render(
      <AiDraftRenderer
        approval={approval}
        draftType={draftCase.draftType}
        changesetApproval={Boolean(draftCase.changesetApproval)}
        changesetBundle={draftCase.changesetBundle ?? null}
        structuredDraft={draftCase.structuredDraft}
        readonly={status !== 'pending'}
        foodOptions={[]}
        foodCategoryOptions={[]}
        ingredientOptions={[]}
        ingredients={[]}
        recipeCookSchemaVersion="recipe_cook_operation.v2"
        recipeCookRequiresRegeneration={false}
        onStructuredDraftChange={vi.fn()}
        onChangesetBundleChange={vi.fn()}
        onLoadResourceOptions={vi.fn(async () => [])}
      />,
    );
  });
  return container;
}

describe('AI draft status truthfulness across all 14 views and 5 states', () => {
  for (const draftCase of DRAFT_CASES) {
    it.each(NON_APPROVED_STATUSES)(
      `${draftCase.name} never shows misleading approval/pending copy or success badges when %s`,
      (status) => {
        const view = renderDraft(draftCase, status);
        const text = view.textContent ?? '';
        for (const phrase of FORBIDDEN_NON_APPROVED_PHRASES) {
          expect(text, `${draftCase.name} (${status}) leaked "${phrase}"`).not.toContain(phrase);
        }
        expect(view.querySelector('.ai-draft-resolved-summary.tone-success')).toBeNull();
        expect(view.querySelector('.ui-status-badge.tone-success')).toBeNull();
        expect(view.querySelector('input, select, textarea')).toBeNull();
        if (status === 'cancelled' || status === 'canceled') {
          expect(text).toContain('已取消');
        }
        if (status === 'expired') {
          expect(text).toContain('已失效');
        }
        if (status === 'rejected') {
          expect(text).toContain('已拒绝');
        }
      },
    );

    it.each(ALL_RESOLVED_STATUSES)(
      `${draftCase.name} renders a compact resolved summary when %s`,
      (status) => {
        const view = renderDraft(draftCase, status);
        expect(view.querySelector('.ai-draft-resolved-summary')).not.toBeNull();
        expect(view.querySelector('input, select, textarea')).toBeNull();
      },
    );
  }

  it('migrates specialized editors into draft-ui without bare native <select> controls', () => {
    const trackingPending = renderDraft(
      DRAFT_CASES.find((item) => item.name === 'ingredient_tracking_transition')!,
      'pending',
    );
    expect(trackingPending.querySelector('select')).toBeNull();
    expect(trackingPending.querySelector('.ai-draft-summary-card')).not.toBeNull();
    expect(trackingPending.querySelector('.ai-draft-section')).not.toBeNull();

    const compositionPending = renderDraft(
      DRAFT_CASES.find((item) => item.name === 'meal_composition_correction')!,
      'pending',
    );
    expect(compositionPending.querySelector('.ai-draft-summary-card')).not.toBeNull();
    expect(compositionPending.querySelector('.ai-draft-section')).not.toBeNull();
    expect(compositionPending.querySelector('.ai-draft-item-card')).not.toBeNull();
  });

  it('shows pending-locked copy instead of 变更结果 when inventory_operation is readonly while pending', () => {
    const inventoryCase = DRAFT_CASES.find((item) => item.name === 'inventory_operation')!;
    const approval: AiApprovalRequest = {
      id: 'approval-inventory-locked',
      conversation_id: 'conv-1',
      run_id: 'run-1',
      draft_id: 'draft-1',
      draft_version: 1,
      draft_schema_version: 'v1',
      approval_type: inventoryCase.draftType,
      title: '库存变更',
      instruction: '请确认',
      approve_label: '确认',
      reject_label: '拒绝',
      require_reject_comment: false,
      status: 'pending',
      field_schema: [],
      initial_values: {},
      submitted_values: {},
      created_at: '2026-12-03T10:00:00Z',
    };
    if (!container || !root) {
      container = document.createElement('div');
      document.body.appendChild(container);
      root = createRoot(container);
    }
    act(() => {
      root?.render(
        <AiDraftRenderer
          approval={approval}
          draftType={inventoryCase.draftType}
          changesetApproval={false}
          changesetBundle={null}
          structuredDraft={inventoryCase.structuredDraft}
          readonly
          foodOptions={[]}
          foodCategoryOptions={[]}
          ingredientOptions={[]}
          ingredients={[]}
          recipeCookSchemaVersion="recipe_cook_operation.v2"
          recipeCookRequiresRegeneration={false}
          onStructuredDraftChange={vi.fn()}
          onChangesetBundleChange={vi.fn()}
          onLoadResourceOptions={vi.fn(async () => [])}
        />,
      );
    });
    expect(container.textContent).toContain('待确认变更内容');
    expect(container.textContent).not.toContain('变更结果');
  });
});
