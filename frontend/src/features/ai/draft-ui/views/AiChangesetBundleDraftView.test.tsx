// @vitest-environment jsdom

import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { aiApi, aiChangesetCommitConflictFromError } from '../../../../api/aiApi';
import { ApiError } from '../../../../api/request';
import type { AiApprovalRequest, AiChangesetBundle, AiResultCard } from '../../../../api/types';
import { cleanupTestDomAndMocks, renderWithQuery, waitForAsync } from '../../../../test/renderWithQuery';
import { api } from '../../../../api/client';
import { ApprovalPanel } from '../../approvals/AiApprovalPanel';
import { AiMobilePage } from '../../workspace/AiMobilePage';
import { AiWorkspace } from '../../workspace/AiWorkspace';
import { ResultCard } from '../../timeline/AiResultCards';
import { AiChangesetBundleDraftView } from './AiChangesetBundleDraftView';
import {
  deselectConflictingItems,
  toggleBundleItemSelectionWithDependencies,
  validateChangesetBundleForSubmit,
} from './changesetApprovalModel';

function makeChangesetBundle(overrides: Partial<AiChangesetBundle> = {}): AiChangesetBundle {
  return {
    schemaVersion: 'changeset_bundle.v1',
    changesetId: 'ai_changeset-1',
    changesetVersion: 2,
    bundleKind: 'plan_and_shopping',
    summary: '已整理好五天晚餐与缺料待买方案。',
    items: [
      {
        draftId: 'draft-meal-1',
        draftVersion: 1,
        seq: 1,
        draftType: 'meal_plan',
        previewSummary: '下周 2 天晚餐计划',
        selected: true,
        dryRunStatus: 'valid',
        diagnostics: [],
        payload: {
          draftType: 'meal_plan',
          schemaVersion: 'meal_plan_operation.v1',
          source: {},
          operations: [
            {
              operationId: 'op-meal-1',
              action: 'create',
              payload: {
                date: '2026-12-08',
                mealType: 'dinner',
                title: '番茄炒蛋',
                foodId: 'food-tomato',
                recipeId: null,
                reason: '周一晚餐',
                usedInventory: [],
                missingIngredients: [],
                missingIngredientItems: [],
                source: {},
              },
            },
          ],
        },
      },
      {
        draftId: 'draft-shop-1',
        draftVersion: 1,
        seq: 2,
        draftType: 'shopping_list',
        previewSummary: '缺料待买清单（番茄 4 个）',
        selected: true,
        dryRunStatus: 'valid',
        diagnostics: [],
        payload: {
          draftType: 'shopping_list',
          schemaVersion: 'shopping_list_operation.v1',
          sourceDraftId: null,
          operations: [
            {
              operationId: 'op-shop-1',
              action: 'update',
              targetId: 'shop-item-1',
              expectedRowVersion: 1,
              before: { title: '番茄', quantity: 2, unit: '个' },
              payload: {
                title: '番茄',
                ingredient_id: 'ingredient-tomato',
                food_id: null,
                quantity_mode: 'track_quantity',
                quantity: 4,
                unit: '个',
                display_label: '需要补充',
                reason: '周三加量',
              },
            },
          ],
        },
      },
    ],
    ...overrides,
  };
}

function makeChangesetApproval(overrides: Partial<AiApprovalRequest> = {}): AiApprovalRequest {
  const bundle = makeChangesetBundle();
  return {
    id: 'approval-cs-1',
    conversation_id: 'conv-1',
    message_id: 'msg-1',
    run_id: 'run-1',
    draft_id: null,
    draft_version: null,
    draft_schema_version: 'changeset_bundle.v1',
    changeset_id: bundle.changesetId,
    changeset_version: bundle.changesetVersion,
    approval_type: 'changeset.plan_and_shopping',
    status: 'pending',
    title: '下周五天晚餐与缺料待买方案',
    instruction: '确认后将一次性原子写入已勾选的变更。',
    approve_label: '确认执行',
    reject_label: '暂不执行',
    require_reject_comment: false,
    field_schema: [
      {
        name: 'changeset',
        label: '组合方案单',
        type: 'object',
        widget: 'changeset_bundle_editor',
        required: true,
      },
    ],
    initial_values: { changeset: bundle },
    submitted_values: {},
    decision: null,
    comment: null,
    resolved_at: null,
    created_at: '2026-12-03T08:00:00Z',
    ...overrides,
  };
}

function setInputValue(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
  setter?.call(input, value);
  input.dispatchEvent(new Event('input', { bubbles: true }));
  input.dispatchEvent(new Event('change', { bubbles: true }));
}

describe('PR-H2-02 Composite Changeset Bundle Approval & Revert', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;
  const actEnvironment = globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean };
  const previousActEnvironment = actEnvironment.IS_REACT_ACT_ENVIRONMENT;

  beforeAll(() => {
    actEnvironment.IS_REACT_ACT_ENVIRONMENT = true;
  });

  afterAll(() => {
    actEnvironment.IS_REACT_ACT_ENVIRONMENT = previousActEnvironment;
  });

  afterEach(() => {
    act(() => root?.unmount());
    container?.remove();
    root = null;
    container = null;
    cleanupTestDomAndMocks();
  });

  function mount(node: JSX.Element) {
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
    act(() => {
      root?.render(node);
    });
    return container;
  }

  it('preserves user edits and selections on 409 changeset_commit_conflict and supports recovery actions', async () => {
    const approvalReq = makeChangesetApproval();
    const conflictError = new ApiError({
      status: 409,
      detail: '部分条目状态已变化，未写入任何数据。',
      path: '/api/ai/conversations/conv-1/approvals/approval-cs-1/decision/stream',
      payload: {
        detail: {
          code: 'changeset_commit_conflict',
          message: '部分条目状态已变化，未写入任何数据。',
          changesetId: 'ai_changeset-1',
          changesetVersion: 2,
          conflicts: [
            {
              draftId: 'draft-shop-1',
              draftType: 'shopping_list',
              seq: 2,
              code: 'stale_row_version',
              message: '目标记录版本已变化，请确认最新内容后再提交。',
              targetId: 'shop-item-1',
              operationId: 'op-shop-1',
              expectedRowVersion: 1,
              currentRowVersion: 3,
              currentValue: {
                id: 'shop-item-1',
                label: '番茄',
                summary: '当前数量 6 个（已由家人更新）',
                row_version: 3,
                payload: { title: '番茄', quantity: 6, unit: '个' },
              },
              recoveryHint: '请取消勾选冲突项或应用最新状态后再提交。',
            },
          ],
        },
      },
    });

    const onDecision = vi.fn()
      .mockRejectedValueOnce(conflictError)
      .mockResolvedValueOnce(undefined);

    const el = mount(
      <ApprovalPanel
        approval={approvalReq}
        onDecision={onDecision}
      />,
    );

    // Multi-item changesets default to collapsed rows; expand the shopping item before editing quantity 4 -> 5.
    expect(el.querySelector('.ai-approval-comment-toggle')?.textContent).toContain('添加确认备注');
    expect(el.querySelector('.ai-approval-comment-field')).toBeNull();
    const expandShoppingBtn = el.querySelector<HTMLButtonElement>('button[aria-label="展开 2. 采购清单"]');
    expect(expandShoppingBtn).toBeTruthy();
    act(() => {
      expandShoppingBtn?.click();
    });
    expect(el.querySelector('.ai-changeset-guided-editor-bar')?.textContent).toContain('正在微调第 2 步');

    // Edit shopping quantity from 4 -> 5 before submitting.
    const numberInputs = Array.from(el.querySelectorAll<HTMLInputElement>('input[type="number"]'));
    expect(numberInputs.length).toBeGreaterThan(0);
    act(() => {
      setInputValue(numberInputs[0], '5');
    });

    const approveBtn = Array.from(el.querySelectorAll<HTMLButtonElement>('button'))
      .find((btn) => btn.textContent?.includes('确认执行'));
    expect(approveBtn).toBeTruthy();

    // First submit triggers 409 conflict.
    await act(async () => {
      approveBtn?.click();
      await Promise.resolve();
    });

    // Conflict banner rendered with role="alert", AND user's edited quantity (5) + checkboxes are preserved!
    expect(el.textContent).toContain('检测到内容变化，未写入任何数据');
    expect(el.textContent).toContain('当前数量 6 个（已由家人更新）');
    const numberInputAfterConflict = el.querySelector<HTMLInputElement>('input[type="number"]');
    expect(numberInputAfterConflict?.value).toBe('5');

    // Click "应用最新状态" -> patches expectedRowVersion to 3 while preserving quantity=5!
    const applyLatestBtn = Array.from(el.querySelectorAll<HTMLButtonElement>('button'))
      .find((btn) => btn.textContent?.includes('应用最新状态'));
    expect(applyLatestBtn).toBeTruthy();
    act(() => {
      applyLatestBtn?.click();
    });
    expect(el.textContent).not.toContain('检测到内容变化，未写入任何数据');
    expect(el.querySelector<HTMLInputElement>('input[type="number"]')?.value).toBe('5');

    // Second submit succeeds with patched expectedRowVersion=3 and preserved user quantity=5!
    await act(async () => {
      approveBtn?.click();
      await Promise.resolve();
    });
    expect(onDecision).toHaveBeenCalledTimes(2);
    const secondSubmitted = onDecision.mock.calls[1][2] as { changeset: AiChangesetBundle };
    const shopOp = (secondSubmitted.changeset.items[1].payload.operations as Array<Record<string, unknown>>)[0];
    expect(shopOp.expectedRowVersion).toBe(3);
    expect((shopOp.payload as Record<string, unknown>).quantity).toBe(5);
  });

  it('supports deselecting conflicting items via recovery button and validates at least one selected item', async () => {
    const approvalReq = makeChangesetApproval();
    const conflictError = new ApiError({
      status: 409,
      detail: '冲突',
      path: '/decision',
      payload: {
        detail: {
          code: 'changeset_commit_conflict',
          message: '采购项版本已变化',
          changesetId: 'ai_changeset-1',
          changesetVersion: 2,
          conflicts: [
            {
              draftId: 'draft-shop-1',
              draftType: 'shopping_list',
              code: 'stale_row_version',
              message: '采购项已被更新',
            },
          ],
        },
      },
    });
    const onDecision = vi.fn()
      .mockRejectedValueOnce(conflictError)
      .mockResolvedValueOnce(undefined);

    const el = mount(<ApprovalPanel approval={approvalReq} onDecision={onDecision} />);
    const approveBtn = Array.from(el.querySelectorAll<HTMLButtonElement>('button'))
      .find((btn) => btn.textContent?.includes('确认执行'))!;

    await act(async () => {
      approveBtn.click();
      await Promise.resolve();
    });

    const deselectBtn = Array.from(el.querySelectorAll<HTMLButtonElement>('button'))
      .find((btn) => btn.textContent?.includes('取消勾选冲突项'));
    expect(deselectBtn).toBeTruthy();
    act(() => {
      deselectBtn?.click();
    });

    const shopCheckbox = el.querySelector<HTMLInputElement>('input[aria-label="勾选执行 采购清单"]');
    const mealCheckbox = el.querySelector<HTMLInputElement>('input[aria-label="勾选执行 餐食计划"]');
    expect(shopCheckbox?.checked).toBe(false);
    expect(mealCheckbox?.checked).toBe(true);

    // Unchecking the last remaining item triggers client-side validation error.
    act(() => {
      mealCheckbox?.click();
    });
    await act(async () => {
      approveBtn.click();
      await Promise.resolve();
    });
    expect(el.textContent).toContain('请至少勾选一项要执行的方案内容');
    expect(onDecision).toHaveBeenCalledTimes(1);
  });

  it('renders resolved summary when changeset approval is no longer pending', () => {
    const bundle = makeChangesetBundle();
    bundle.items[1].selected = false;
    const el = mount(
      <AiChangesetBundleDraftView
        bundle={bundle}
        readonly
        status="approved"
        foodOptions={[]}
        foodCategoryOptions={[]}
        ingredientOptions={[]}
        ingredients={[]}
        onBundleChange={vi.fn()}
        onLoadResourceOptions={async () => []}
      />,
    );
    expect(el.textContent).toContain('组合方案单');
    expect(el.textContent).toContain('已按确认执行 1 / 2 组变更');
    expect(el.textContent).toContain('已跳过');
  });

  it('reverts a committed changeset result card via POST /api/ai/changesets/{id}/revert', async () => {
    const initialCard: AiResultCard = {
      id: 'operation-result:ai_changeset-1',
      type: 'operation_result',
      title: '下周五天晚餐与缺料待买方案',
      data: {
        draft_id: 'draft-meal-1',
        operation_id: 'op-meal-1',
        changesetId: 'ai_changeset-1',
        result_status: 'completed',
        execution_mode: 'manual_approval',
        operation_status: 'completed',
        execution_explanation: '已按你的确认执行组合方案（共 2 组变更）。',
        revert_availability: 'available',
        revertible_until: '2099-01-01T00:00:00Z',
        revert_blocked_code: null,
        server_now: '2026-12-03T08:00:00Z',
        entities: [{ id: 'plan-1', label: '番茄炒蛋', operation: 'create' }],
        cache_scopes: ['meal_plan', 'shopping_list', 'ai_conversation'],
        childOperations: [
          { draftId: 'draft-meal-1', operationId: 'op-meal-1', draftType: 'meal_plan', seq: 1, previewSummary: '餐食计划', entityCount: 5 },
          { draftId: 'draft-shop-1', operationId: 'op-shop-1', draftType: 'shopping_list', seq: 2, previewSummary: '采购清单', entityCount: 1 },
        ],
      },
    };
    const revertedCard: AiResultCard = {
      ...initialCard,
      data: {
        ...initialCard.data,
        result_status: 'reverted',
        operation_status: 'reverted',
        revert_availability: 'reverted',
        revertible_until: null,
        entities: [],
      },
    };
    const revertChangesetSpy = vi.spyOn(aiApi, 'revertAiChangeset').mockResolvedValue({
      changeset_id: 'ai_changeset-1',
      status: 'reverted',
      reverted_operation_ids: ['op-shop-1', 'op-meal-1'],
      result_card: revertedCard,
      cache_scopes: ['meal_plan', 'shopping_list', 'ai_conversation'],
      server_now: '2026-12-03T08:01:00Z',
      replayed: false,
    });
    const onResultCard = vi.fn();

    const rendered = await renderWithQuery(
      <ResultCard card={initialCard} conversationId="conv-1" onResultCard={onResultCard} />,
    );
    expect(rendered.container.textContent).toContain('餐食计划 · 5 项');
    const revertBtn = rendered.container.querySelector<HTMLButtonElement>('.ai-operation-revert-button');
    expect(revertBtn).toBeTruthy();

    // Changeset revert is high-impact: first click enters inline confirmation.
    await act(async () => {
      revertBtn?.click();
      await waitForAsync(10);
    });
    expect(revertChangesetSpy).not.toHaveBeenCalled();
    const confirmBtn = rendered.container.querySelector<HTMLButtonElement>('.ai-operation-revert-button.is-confirming-danger');
    expect(confirmBtn?.textContent).toBe('确认撤销');

    await act(async () => {
      confirmBtn?.click();
      await waitForAsync(30);
    });

    expect(revertChangesetSpy).toHaveBeenCalledWith(
      'ai_changeset-1',
      expect.objectContaining({ client_request_id: expect.any(String) }),
    );
    expect(onResultCard).toHaveBeenCalledWith(revertedCard);
    expect(rendered.container.textContent).toContain('组合方案已全部撤销');
    rendered.unmount();
  });

  it('shows mid-run steer submit button alongside stop button on mobile without disabling composer', async () => {
    const onSubmit = vi.fn((event: React.FormEvent<HTMLFormElement>) => event.preventDefault());
    const onCancel = vi.fn();
    const rendered = await renderWithQuery(
      <AiMobilePage
        history={{
          conversations: [],
          isLoading: false,
          activeConversationKey: 'conv-1',
          runningConversationKeys: new Set(['conv-1']),
          waitingConversationKeys: new Set(),
          updatingConversationId: null,
          onStartNewConversation: () => undefined,
          onSelectConversation: () => undefined,
          onChangeVisibility: () => undefined,
          onDeleteConversation: () => undefined,
        }}
        thread={{
          activeConversationKey: 'conv-1',
          currentUser: null,
          resourceOptionLoader: async () => [],
          messages: [],
          messagesLoading: false,
          onRetryMessages: () => undefined,
          thinkingRunIds: new Set(['run-1']),
          thinkingMessageIds: new Set(),
          activeAssistantRunId: 'run-1',
          activeStreamRunId: 'run-1',
          submittingApprovalId: null,
          isPromptActionPending: true,
          isInventoryActionPending: false,
          onApprovalDecision: () => undefined,
          onAddRecommendationToPlan: () => undefined,
          onInventoryAction: () => undefined,
          onPromptAction: () => undefined,
        }}
        composer={{
          draft: '把周三改成两人份',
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
          onSubmit,
          isSending: true,
          isComposerPaused: false,
          isCancellationInFlight: false,
          onCancelSending: onCancel,
          canSteerActiveRun: true,
          steerFeedback: '补充指令已加入队列，将在下一步生效',
          voiceInputStatus: 'idle',
        }}
        status={{}}
        isMobileHistoryOpen={false}
        onOpenMobileHistory={() => undefined}
        onCloseMobileHistory={() => undefined}
      />,
    );

    const textarea = rendered.container.querySelector<HTMLTextAreaElement>('textarea');
    expect(textarea?.disabled).toBe(false);
    const enqueueBtn = rendered.container.querySelector<HTMLButtonElement>('button[aria-label="加入待发送队列"]');
    const stopBtn = rendered.container.querySelector<HTMLButtonElement>('button[aria-label="中止生成"]');
    expect(enqueueBtn).toBeTruthy();
    expect(stopBtn).toBeTruthy();
    expect(rendered.container.textContent).toContain('补充指令已加入队列，将在下一步生效');
    rendered.unmount();
  });

  it('extracts structured 409 changeset_commit_conflict from streamAiApprovalDecision HTTP 409 response', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(
        JSON.stringify({
          detail: {
            code: 'changeset_commit_conflict',
            message: '部分条目状态已变化，未写入任何数据。',
            changesetId: 'ai_changeset-1',
            changesetVersion: 2,
            conflicts: [
              {
                draftId: 'draft-shop-1',
                draftType: 'shopping_list',
                code: 'stale_row_version',
                message: '版本冲突',
                currentRowVersion: 4,
              },
            ],
          },
        }),
        { status: 409, headers: { 'Content-Type': 'application/json' } },
      ),
    );

    let caught: unknown = null;
    try {
      await aiApi.streamAiApprovalDecision('conv-1', 'approval-1', {
        decision: 'approved',
        draft_version: 1,
        changeset_version: 2,
        values: { changeset: makeChangesetBundle() },
      });
    } catch (err) {
      caught = err;
    }
    const parsed = aiChangesetCommitConflictFromError(caught);
    expect(parsed).not.toBeNull();
    expect(parsed?.changesetId).toBe('ai_changeset-1');
    expect(parsed?.conflicts[0]?.currentRowVersion).toBe(4);
  });

  it('allows desktop AiWorkspace to send mid-run steer without cancelling the active stream', async () => {
    vi.spyOn(api, 'getAiStatus').mockResolvedValue({
      configured: true,
      enabled: true,
      supports_vision: false,
      status: 'ready',
      detail: '',
      capabilities: {
        llm: 'available',
        embedding: 'unavailable',
        rerank: 'unavailable',
        stt: 'unavailable',
        tts: 'unavailable',
        image_generation: 'unavailable',
      },
    });
    vi.spyOn(api, 'getAiMessages').mockResolvedValue({
      conversation_id: 'conv-steer-1',
      snapshot_sequence: 1,
      messages: [],
    });

    let capturedRunId = '';
    const neverEndingStream = new Promise<never>(() => undefined);
    vi.spyOn(api, 'streamChatAi').mockImplementation((payload) => {
      capturedRunId = payload.client_run_id ?? '';
      return neverEndingStream;
    });
    const steerSpy = vi.spyOn(api, 'steerAiRun').mockResolvedValue({
      outcome: 'queued',
      steer: {
        id: 'steer-row-1',
        run_id: 'run-live',
        conversation_id: 'conv-1',
        user_id: 'user-1',
        client_message_id: 'steer-1',
        content: '补充说明',
        status: 'queued',
        created_at: '2026-12-03T08:00:00Z',
      },
      run: {
        id: 'run-live',
        agent_key: 'workspace_assistant',
        intent: 'meal_planning',
        status: 'running',
        model: 'test-model',
        created_at: '2026-12-03T08:00:00Z',
      },
    });
    const cancelSpy = vi.spyOn(api, 'cancelAiRun').mockResolvedValue({
      outcome: 'cancelled',
      request: { run_id: 'run-live', status: 'applied', requested_at: '2026-12-03T08:00:00Z' },
      run: null,
      events: [],
    });

    const rendered = await renderWithQuery(
      <AiWorkspace
        conversations={[
          {
            id: 'conv-steer-1',
            family_id: 'fam-1',
            owner_user_id: 'user-1',
            owner_display_name: '测试成员',
            visibility: 'family',
            is_owner: true,
            prompt: '',
            response: '',
            created_at: '2026-12-03T08:00:00Z',
            context: {},
            title: '下周晚餐计划',
            summary: '',
            status: 'active',
            last_run_status: 'completed',
          },
        ]}
        isLoading={false}
      />,
    );
    await waitForAsync(30);

    const desktopForm = rendered.container.querySelector<HTMLFormElement>('.ai-desktop-view .ai-composer')!;
    const desktopTextarea = desktopForm.querySelector<HTMLTextAreaElement>('textarea')!;
    const setTextareaValue = (value: string) => {
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')?.set;
      setter?.call(desktopTextarea, value);
      desktopTextarea.dispatchEvent(new Event('input', { bubbles: true }));
      desktopTextarea.dispatchEvent(new Event('change', { bubbles: true }));
    };

    // Start initial chat run (stays in-flight).
    act(() => {
      setTextareaValue('帮我排下周一到周五晚餐并列待买清单');
    });
    await act(async () => {
      desktopForm.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await waitForAsync(30);
    });
    expect(capturedRunId).toBeTruthy();

    // While running, type follow-up text -> primary button morphs to enqueue alongside quiet stop button
    act(() => {
      setTextareaValue('把周三改成两人份');
    });
    const enqueueBtn = desktopForm.querySelector<HTMLButtonElement>('button[aria-label="加入待发送队列"]');
    const stopBtn = desktopForm.querySelector<HTMLButtonElement>('button[aria-label="中止生成"]');
    expect(enqueueBtn).toBeTruthy();
    expect(stopBtn).toBeTruthy();

    await act(async () => {
      desktopForm.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await waitForAsync(30);
    });

    expect(steerSpy).not.toHaveBeenCalled();
    expect(cancelSpy).not.toHaveBeenCalled();
    expect(desktopTextarea.value).toBe('');
    const queueSteerBtn = rendered.container.querySelector<HTMLButtonElement>('.ai-desktop-view .ai-queue-steer-btn');
    expect(queueSteerBtn?.textContent?.trim()).toBe('补充');

    await act(async () => {
      queueSteerBtn?.click();
      await waitForAsync(30);
    });

    expect(steerSpy).toHaveBeenCalledWith(
      capturedRunId,
      expect.objectContaining({
        content: '把周三改成两人份',
        client_message_id: expect.any(String),
      }),
    );
    expect(cancelSpy).not.toHaveBeenCalled();
    expect(rendered.container.textContent).toContain('补充指令已发送，将在本轮下一步生效');
    rendered.unmount();
  });

  it('parses camelCase 409 conflict payloads and dryRunDiagnostics items cleanly', () => {
    const conflictErr = new ApiError({
      status: 409,
      detail: '冲突',
      path: '/decision',
      payload: {
        detail: {
          code: 'changeset_commit_conflict',
          message: '条目已变更',
          changesetId: 'ai_changeset-camel-1',
          changesetVersion: 3,
          conflicts: [
            {
              draftId: 'draft-shop-1',
              draftType: 'shopping_list',
              code: 'stale_row_version',
              message: '版本已变化',
              currentRowVersion: 5,
            },
          ],
        },
      },
    });
    const parsed = aiChangesetCommitConflictFromError(conflictErr);
    expect(parsed).not.toBeNull();
    expect(parsed?.changesetId).toBe('ai_changeset-camel-1');
    expect(parsed?.changesetVersion).toBe(3);

    const approvalWithDryRunDiag = makeChangesetApproval();
    const rawItems = (
      approvalWithDryRunDiag.initial_values.changeset as unknown as { items: Array<Record<string, unknown>> }
    ).items;
    delete rawItems[0].diagnostics;
    rawItems[0].dryRunDiagnostics = [
      { code: 'duplicate_meal_plan_slot', severity: 'warning', message: '该餐次已存在相同计划' },
    ];
    const el = mount(<ApprovalPanel approval={approvalWithDryRunDiag} onDecision={vi.fn()} />);
    expect(el.textContent).toContain('该餐次已存在相同计划');
  });

  it('converges changeset revert button to disabled terminal state on permanent 409 revert error', async () => {
    const initialCard: AiResultCard = {
      id: 'operation-result:ai_changeset-perm-1',
      type: 'operation_result',
      title: '组合方案执行结果',
      data: {
        draft_id: 'draft-meal-1',
        operation_id: 'op-meal-1',
        changesetId: 'ai_changeset-perm-1',
        result_status: 'completed',
        execution_mode: 'manual_approval',
        operation_status: 'completed',
        execution_explanation: '已执行组合方案。',
        revert_availability: 'available',
        revertible_until: '2099-01-01T00:00:00Z',
        revert_blocked_code: null,
        server_now: '2026-12-03T08:00:00Z',
        entities: [{ id: 'plan-1', label: '番茄炒蛋', operation: 'create' }],
        cache_scopes: ['meal_plan', 'ai_conversation'],
      },
    };
    vi.spyOn(aiApi, 'revertAiChangeset').mockRejectedValue(
      new ApiError({
        status: 409,
        detail: '已超过可撤销时间',
        path: '/api/ai/changesets/ai_changeset-perm-1/revert',
        payload: {
          detail: {
            code: 'revert_expired',
            message: '该操作已超过 1 小时可撤销窗口',
          },
        },
      }),
    );

    const rendered = await renderWithQuery(
      <ResultCard card={initialCard} conversationId="conv-1" onResultCard={vi.fn()} />,
    );
    const revertBtn = rendered.container.querySelector<HTMLButtonElement>('.ai-operation-revert-button')!;
    expect(revertBtn.textContent).toBe('撤销');

    await act(async () => {
      revertBtn.click();
      await waitForAsync(10);
    });
    const confirmBtn = rendered.container.querySelector<HTMLButtonElement>('.ai-operation-revert-button.is-confirming-danger')!;
    expect(confirmBtn.textContent).toBe('确认撤销');

    await act(async () => {
      confirmBtn.click();
      await waitForAsync(30);
    });

    const updatedBtn = rendered.container.querySelector<HTMLButtonElement>('.ai-operation-revert-button')!;
    expect(updatedBtn.textContent).toBe('无法撤销');
    expect(updatedBtn.getAttribute('aria-disabled')).toBe('true');
    expect(rendered.container.textContent).toContain('该操作已超过 1 小时可撤销窗口');
    rendered.unmount();
  });

  it('renders generic_ref_dag ref badges and cascades upstream/downstream checkbox selection', () => {
    const dagBundle: AiChangesetBundle = {
      schemaVersion: 'changeset_bundle.v1',
      changesetId: 'ai_changeset-dag-1',
      changesetVersion: 4,
      bundleKind: 'generic_ref_dag',
      summary: '创建白味噌食材、味噌汤菜谱并排入晚餐与待买清单。',
      items: [
        {
          draftId: 'draft-ing-1',
          draftVersion: 1,
          seq: 1,
          draftType: 'ingredient_profile',
          previewSummary: '创建食材 · 白味噌',
          selected: true,
          dryRunStatus: 'valid',
          diagnostics: [],
          tempRefKey: 'ing_miso',
          dependsOnRefs: [],
          payload: {
            draftType: 'ingredient_profile',
            schemaVersion: 'ingredient_profile_operation.v1',
            operations: [{
              operationId: 'op-ing-miso',
              action: 'create',
              payload: {
                name: '白味噌',
                category: '调味',
                default_unit: 'g',
                default_storage: '冷藏',
                default_expiry_mode: 'none',
              },
            }],
          },
        },
        {
          draftId: 'draft-recipe-1',
          draftVersion: 1,
          seq: 2,
          draftType: 'recipe',
          previewSummary: '创建菜谱 · 味噌汤',
          selected: true,
          dryRunStatus: 'valid',
          diagnostics: [],
          tempRefKey: 'recipe_miso',
          dependsOnRefs: ['ing_miso'],
          payload: {
            draftType: 'recipe',
            schemaVersion: 'recipe_operation.v1',
            action: 'create',
            payload: {
              title: '味噌汤',
              servings: 2,
              prep_minutes: 15,
              difficulty: 'easy',
              ingredient_items: [{ ingredient_id: '$ref:ing_miso', ingredient_name: '白味噌', quantity: 30, unit: 'g', note: '' }],
              steps: [],
              tips: '',
              scene_tags: ['汤羹'],
            },
          },
        },
        {
          draftId: 'draft-plan-1',
          draftVersion: 1,
          seq: 3,
          draftType: 'meal_plan',
          previewSummary: '下周 1 餐晚餐计划',
          selected: true,
          dryRunStatus: 'valid',
          diagnostics: [],
          tempRefKey: null,
          dependsOnRefs: ['recipe_miso'],
          payload: {
            draftType: 'meal_plan',
            schemaVersion: 'meal_plan_operation.v1',
            operations: [
              {
                operationId: 'op-dag-plan-1',
                action: 'create',
                payload: { date: '2026-07-20', mealType: 'dinner', title: '味噌汤', foodId: '$ref:recipe_miso', recipeId: '$ref:recipe_miso' },
              },
            ],
          },
        },
        {
          draftId: 'draft-shop-1',
          draftVersion: 1,
          seq: 4,
          draftType: 'shopping_list',
          previewSummary: '待买清单 1 项',
          selected: true,
          dryRunStatus: 'valid',
          diagnostics: [],
          tempRefKey: null,
          dependsOnRefs: ['ing_miso'],
          payload: {
            draftType: 'shopping_list',
            schemaVersion: 'shopping_list_operation.v1',
            operations: [
              {
                operationId: 'op-dag-shop-1',
                action: 'create',
                payload: { title: '白味噌', ingredient_id: '$ref:ing_miso', quantity: 200, unit: 'g' },
              },
            ],
          },
        },
      ],
    };

    let latestBundle = dagBundle;
    const onBundleChange = vi.fn((next: AiChangesetBundle) => {
      latestBundle = next;
    });

    const el = mount(
      <AiChangesetBundleDraftView
        bundle={dagBundle}
        readonly={false}
        status="pending"
        foodOptions={[]}
        foodCategoryOptions={[]}
        ingredientOptions={[]}
        ingredients={[]}
        onBundleChange={onBundleChange}
        onLoadResourceOptions={vi.fn(async () => [])}
      />,
    );

    expect(el.textContent).toContain('跨模块联动方案概览');
    expect(el.textContent).toContain('按依赖顺序一并保存');
    expect(el.textContent).toContain('依赖 1. 白味噌');
    expect(el.textContent).toContain('依赖 2. 味噌汤');
    expect(el.textContent).not.toContain('产出 #ing_miso');
    expect(el.textContent).not.toContain('依赖 #ing_miso');
    expect(el.textContent).not.toContain('依赖 #recipe_miso');

    // Unchecking upstream `ing_miso` cascades to uncheck recipe_miso, meal_plan, and shopping_list!
    const checkboxes = Array.from(el.querySelectorAll<HTMLInputElement>('input[type="checkbox"]'));
    expect(checkboxes).toHaveLength(4);
    act(() => {
      checkboxes[0].click();
    });
    expect(onBundleChange).toHaveBeenCalledTimes(1);
    expect(latestBundle.items.map((item) => [item.draftId, item.selected])).toEqual([
      ['draft-ing-1', false],
      ['draft-recipe-1', false],
      ['draft-plan-1', false],
      ['draft-shop-1', false],
    ]);

    // Checking downstream `meal_plan` cascades to re-check `recipe_miso` and `ing_miso`,
    // while leaving unrelated sibling `shopping_list` unchecked!
    const rechecked = toggleBundleItemSelectionWithDependencies(latestBundle, 'draft-plan-1', true);
    expect(rechecked.items.map((item) => [item.draftId, item.selected])).toEqual([
      ['draft-ing-1', true],
      ['draft-recipe-1', true],
      ['draft-plan-1', true],
      ['draft-shop-1', false],
    ]);

    // Conflict deselection on `recipe_miso` cascades to `meal_plan` while keeping `ing_miso` & `shopping_list`.
    const afterConflictDeselect = deselectConflictingItems(dagBundle, new Set(['draft-recipe-1']));
    expect(afterConflictDeselect.items.map((item) => [item.draftId, item.selected])).toEqual([
      ['draft-ing-1', true],
      ['draft-recipe-1', false],
      ['draft-plan-1', false],
      ['draft-shop-1', true],
    ]);

    // Client-side validation catches manually broken dependency selection.
    const invalidSelection: AiChangesetBundle = {
      ...dagBundle,
      items: dagBundle.items.map((item) => (item.draftId === 'draft-ing-1' ? { ...item, selected: false } : item)),
    };
    expect(validateChangesetBundleForSubmit(invalidSelection, () => '')).toContain('#ing_miso');
  });

  it('renders and validates single-track recipe_operation.v1 & deferred inventory_intake $ref items through ApprovalPanel, and clears stale deps on payload edit', async () => {
    const { updateBundleItemPayload } = await import('./changesetApprovalModel');

    const bundleWithRecipeAndIntake: AiChangesetBundle = {
      schemaVersion: 'changeset_bundle.v1',
      changesetId: 'cs-dag-r1',
      changesetVersion: 1,
      bundleKind: 'generic_ref_dag',
      summary: '新增食材并入库 + 新建菜谱 + 加入计划',
      items: [
        {
          draftId: 'draft-ing-r1',
          draftVersion: 1,
          seq: 1,
          draftType: 'ingredient_profile',
          previewSummary: '创建食材 · 白味噌',
          selected: true,
          dryRunStatus: 'valid',
          diagnostics: [],
          tempRefKey: 'ing_miso',
          dependsOnRefs: [],
          explicitDependsOnRefs: [],
          payload: {
            draftType: 'ingredient_profile',
            schemaVersion: 'ingredient_profile_operation.v1',
            operations: [{
              operationId: 'op-ing-miso-r1',
              action: 'create',
              payload: {
                name: '白味噌',
                category: '调味',
                default_unit: 'g',
                default_storage: '冷藏',
                default_expiry_mode: 'none',
              },
            }],
          },
        },
        {
          draftId: 'draft-recipe-r1',
          draftVersion: 1,
          seq: 2,
          draftType: 'recipe',
          previewSummary: '创建菜谱 · 味噌豆腐汤',
          selected: true,
          dryRunStatus: 'valid',
          diagnostics: [],
          tempRefKey: 'recipe_miso',
          dependsOnRefs: ['ing_miso'],
          explicitDependsOnRefs: [],
          payload: {
            draftType: 'recipe',
            schemaVersion: 'recipe_operation.v1',
            action: 'create',
            payload: {
              title: '味噌豆腐汤',
              servings: 2,
              prep_minutes: 15,
              difficulty: 'easy',
              ingredient_items: [
                { ingredient_id: '$ref:ing_miso', ingredient_name: '白味噌', quantity: 30, unit: 'g', note: '' },
              ],
              steps: [
                { title: '融化味噌', text: '小火化开白味噌', icon: 'bowl', summary: '融化味噌', estimated_minutes: 5, tip: '', key_points: ['小火'] },
              ],
              tips: '不要大火久煮',
              scene_tags: ['汤羹'],
            },
          },
        },
        {
          draftId: 'draft-intake-r1',
          draftVersion: 1,
          seq: 3,
          draftType: 'inventory_intake',
          previewSummary: '入库 1 项',
          selected: true,
          dryRunStatus: 'valid',
          diagnostics: [],
          tempRefKey: null,
          dependsOnRefs: ['ing_miso'],
          explicitDependsOnRefs: [],
          payload: {
            draftType: 'inventory_intake',
            schemaVersion: 'inventory_intake.v1',
            sourceType: 'manual_text',
            intakeDate: '2026-07-20',
            items: [
              {
                sourceKind: 'direct',
                action: 'stock_only',
                rawName: '白味噌',
                targetKind: 'exact_ingredient',
                targetId: '$ref:ing_miso',
                targetName: '白味噌',
                enteredQuantity: 200,
                enteredUnit: 'g',
                expectedIngredientRowVersion: null,
                storageLocation: '冷藏',
              },
            ],
            ignoredItems: [],
          },
        },
      ],
    };

    const approval = makeChangesetApproval({
      id: 'app-dag-r1',
      changeset_id: 'cs-dag-r1',
      changeset_version: 1,
      approval_type: 'changeset.generic_ref_dag',
      initial_values: { changeset: bundleWithRecipeAndIntake },
    });
    const onDecision = vi.fn(async () => undefined);

    const el = mount(
      <ApprovalPanel
        approval={approval}
        foods={[]}
        ingredients={[]}
        onDecision={onDecision}
      />,
    );

    // Expand the recipe item to inspect its inline single-track recipe_operation.v1 editor
    const expandRecipeBtn = el.querySelector<HTMLButtonElement>('button[aria-label="展开 2. 菜谱"]');
    expect(expandRecipeBtn).toBeTruthy();
    act(() => {
      expandRecipeBtn?.click();
    });

    // Single-track recipe_operation.v1 renders its real title, ingredients, and steps instead of blank fallback
    expect(el.textContent).toContain('味噌豆腐汤');
    expect(el.textContent).toContain('食材1 种');
    expect(el.textContent).toContain('步骤1 步');
    expect(el.textContent).toContain('小火化开白味噌');

    // Clicking the real approve button passes both recipe_operation.v1 & $ref inventory_intake validation!
    const approveBtn = Array.from(el.querySelectorAll('button')).find((b) => b.textContent?.includes('确认执行'));
    expect(approveBtn).toBeTruthy();
    await act(async () => {
      approveBtn!.click();
    });
    expect(el.querySelector('[role="alert"]')).toBeNull();
    expect(onDecision).toHaveBeenCalledTimes(1);
    expect((onDecision.mock.calls[0] as unknown[])[1]).toBe('approved');

    // Editing payload to replace `$ref:ing_miso` with a concrete ID clears stale payload-derived dependsOnRefs
    const edited = updateBundleItemPayload(bundleWithRecipeAndIntake, 'draft-intake-r1', {
      ...bundleWithRecipeAndIntake.items[2].payload,
      items: [
        {
          ...(bundleWithRecipeAndIntake.items[2].payload.items as Record<string, unknown>[])[0],
          targetId: 'ing-real-123',
          expectedIngredientRowVersion: 2,
        },
      ],
    });
    expect(edited.items[2].dependsOnRefs).toEqual([]);
    const afterUncheckProducer = toggleBundleItemSelectionWithDependencies(edited, 'draft-ing-r1', false);
    // Recipe still depends on ing_miso so it unchecks, but edited intake no longer depends on ing_miso!
    expect(afterUncheckProducer.items.map((item) => [item.draftId, item.selected])).toEqual([
      ['draft-ing-r1', false],
      ['draft-recipe-r1', false],
      ['draft-intake-r1', true],
    ]);
  });

  it('defaults multi-item changeset rows to collapsed, auto-expands warnings/conflicts/single-item, and supports expand-all', () => {
    const bundleWithWarning = makeChangesetBundle();
    bundleWithWarning.items[1] = {
      ...bundleWithWarning.items[1],
      dryRunStatus: 'warning',
      diagnostics: [{ code: 'duplicate_shopping', severity: 'warning', message: '清单中已有同名待买项' }],
    };

    const el = mount(
      <AiChangesetBundleDraftView
        bundle={bundleWithWarning}
        readonly={false}
        status="pending"
        foodOptions={[]}
        foodCategoryOptions={[]}
        ingredientOptions={[]}
        ingredients={[]}
        onBundleChange={vi.fn()}
        onLoadResourceOptions={async () => []}
      />,
    );

    const disclosures = Array.from(el.querySelectorAll<HTMLButtonElement>('.ai-changeset-item-disclosure'));
    expect(disclosures).toHaveLength(2);
    expect(disclosures[0]?.getAttribute('aria-expanded')).toBe('false');
    expect(disclosures[1]?.getAttribute('aria-expanded')).toBe('true');
    expect(el.querySelectorAll('.ai-changeset-item-editor')).toHaveLength(1);

    // Click "展开全部" -> both items expand
    const toggleAllBtn = el.querySelector<HTMLButtonElement>('.ai-draft-expand-all-button');
    expect(toggleAllBtn?.textContent).toBe('展开全部');
    act(() => {
      toggleAllBtn?.click();
    });
    expect(el.querySelectorAll('.ai-changeset-item-editor')).toHaveLength(2);
    expect(toggleAllBtn?.textContent).toBe('收起全部');

    // Click "收起全部" -> all editors collapse while diagnostics stay visible
    act(() => {
      toggleAllBtn?.click();
    });
    expect(el.querySelectorAll('.ai-changeset-item-editor')).toHaveLength(0);
    expect(el.textContent).toContain('清单中已有同名待买项');

    // Single-item changeset auto-expands by default without an expand-all toggle
    const singleBundle: AiChangesetBundle = {
      ...makeChangesetBundle(),
      items: [makeChangesetBundle().items[0]],
    };
    const singleEl = mount(
      <AiChangesetBundleDraftView
        bundle={singleBundle}
        readonly={false}
        status="pending"
        foodOptions={[]}
        foodCategoryOptions={[]}
        ingredientOptions={[]}
        ingredients={[]}
        onBundleChange={vi.fn()}
        onLoadResourceOptions={async () => []}
      />,
    );
    expect(singleEl.querySelector('.ai-draft-expand-all-button')).toBeNull();
    expect(singleEl.querySelectorAll('.ai-changeset-item-editor')).toHaveLength(1);
  });

  it('renders meal_log $ref placeholders without exposing raw tokens, cascades meal_plan dependency, and passes ApprovalPanel validation', async () => {
    const bundleWithMealLog: AiChangesetBundle = {
      schemaVersion: 'changeset_bundle.v1',
      changesetId: 'cs-dag-meal-log',
      changesetVersion: 1,
      bundleKind: 'generic_ref_dag',
      summary: '建档、入库、安排晚餐并记录已吃',
      items: [
        {
          draftId: 'draft-food-kk',
          draftVersion: 1,
          seq: 1,
          draftType: 'food_profile',
          previewSummary: '新增食物 · 空刻意面',
          selected: true,
          dryRunStatus: 'valid',
          diagnostics: [],
          tempRefKey: 'food_kongke',
          dependsOnRefs: [],
          explicitDependsOnRefs: [],
          payload: {
            draftType: 'food_profile',
            schemaVersion: 'food_profile_operation.v1',
            action: 'create',
            payload: {
              name: '空刻意面',
              type: 'readyMade',
              category: '主食',
              suitable_meal_types: ['dinner'],
              default_unit: '份',
              default_storage: '冷藏',
            },
          },
        },
        {
          draftId: 'draft-plan-kk',
          draftVersion: 1,
          seq: 2,
          draftType: 'meal_plan',
          previewSummary: '安排今日晚餐 · 空刻意面',
          selected: true,
          dryRunStatus: 'valid',
          diagnostics: [],
          tempRefKey: 'plan_kongke',
          dependsOnRefs: ['food_kongke'],
          explicitDependsOnRefs: [],
          payload: {
            draftType: 'meal_plan',
            schemaVersion: 'meal_plan_operation.v1',
            operations: [
              {
                operationId: 'op-plan-kk',
                action: 'create',
                payload: {
                  date: '2026-12-10',
                  mealType: 'dinner',
                  title: '空刻意面',
                  foodId: '$ref:food_kongke',
                },
              },
            ],
          },
        },
        {
          draftId: 'draft-log-kk',
          draftVersion: 1,
          seq: 3,
          draftType: 'meal_log',
          previewSummary: '记录今日晚餐 · 空刻意面 2 份',
          selected: true,
          dryRunStatus: 'valid',
          diagnostics: [],
          tempRefKey: null,
          dependsOnRefs: ['food_kongke', 'plan_kongke'],
          explicitDependsOnRefs: [],
          payload: {
            draftType: 'meal_log',
            schemaVersion: 'meal_log_operation.v1',
            action: 'create',
            payload: {
              date: '2026-12-10',
              mealType: 'dinner',
              planItemId: '$ref:plan_kongke',
              syncToPlan: false,
              foods: [
                {
                  foodId: '$ref:food_kongke',
                  servings: 2,
                  note: '',
                  deductStock: true,
                  stockQuantity: '2',
                  stockUnit: '份',
                },
              ],
              participantUserIds: ['user-1'],
              notes: '吃了两份',
              mood: '',
              mediaIds: [],
            },
          },
        },
      ],
    };

    const approval = makeChangesetApproval({
      id: 'app-dag-meal-log',
      changeset_id: 'cs-dag-meal-log',
      changeset_version: 1,
      approval_type: 'changeset.generic_ref_dag',
      initial_values: { changeset: bundleWithMealLog },
    });
    const onDecision = vi.fn(async () => undefined);

    const el = mount(
      <ApprovalPanel
        approval={approval}
        foods={[]}
        ingredients={[]}
        onDecision={onDecision}
      />,
    );

    const expandLogBtn = el.querySelector<HTMLButtonElement>('button[aria-label="展开 3. 餐食记录"]');
    expect(expandLogBtn).toBeTruthy();
    act(() => {
      expandLogBtn?.click();
    });

    expect(el.textContent).toContain('餐食安排关联前置安排');
    expect(el.textContent).toContain('餐食安排：将自动关联前置新建餐食安排（确认后自动标为已吃）');
    expect(el.textContent).toContain('将自动关联前置新建食物');
    expect(el.textContent).toContain('将按前置入库后的库存扣减');
    expect(el.textContent).not.toContain('$ref:food_kongke');
    expect(el.textContent).not.toContain('$ref:plan_kongke');
    expect(el.querySelector('.ai-meal-log-plan-sync-toggle')).toBeNull();

    // Unchecking meal_plan cascades to uncheck meal_log, while re-checking meal_log restores upstream items.
    const afterUncheckPlan = toggleBundleItemSelectionWithDependencies(bundleWithMealLog, 'draft-plan-kk', false);
    expect(afterUncheckPlan.items.map((item) => [item.draftId, item.selected])).toEqual([
      ['draft-food-kk', true],
      ['draft-plan-kk', false],
      ['draft-log-kk', false],
    ]);
    const afterRecheckLog = toggleBundleItemSelectionWithDependencies(afterUncheckPlan, 'draft-log-kk', true);
    expect(afterRecheckLog.items.map((item) => [item.draftId, item.selected])).toEqual([
      ['draft-food-kk', true],
      ['draft-plan-kk', true],
      ['draft-log-kk', true],
    ]);

    // Submitting passes frontend validation without blocking deferred $ref foodId/deductStock.
    const approveBtn = Array.from(el.querySelectorAll('button')).find((b) => b.textContent?.includes('确认执行'));
    expect(approveBtn).toBeTruthy();
    await act(async () => {
      approveBtn!.click();
    });
    expect(el.querySelector('[role="alert"]')).toBeNull();
    expect(onDecision).toHaveBeenCalledTimes(1);
    expect((onDecision.mock.calls[0] as unknown[])[1]).toBe('approved');
  });

  it('TC-27 regression: renders upstream $ref producer names on inventory_intake & meal_plan without title and submits cleanly', async () => {
    const bundle: AiChangesetBundle = {
      schemaVersion: 'changeset_bundle.v1',
      changesetId: 'cs-tc27',
      changesetVersion: 1,
      bundleKind: 'generic_ref_dag',
      summary: '新建测试海鲜意面并安排今晚晚餐',
      items: [
        {
          draftId: 'draft-food-pasta',
          draftVersion: 1,
          seq: 1,
          draftType: 'food_profile',
          previewSummary: '创建食物 · 测试海鲜意面',
          selected: true,
          dryRunStatus: 'valid',
          diagnostics: [],
          tempRefKey: 'food_pasta',
          dependsOnRefs: [],
          explicitDependsOnRefs: [],
          payload: {
            draftType: 'food_profile',
            schemaVersion: 'food_profile_operation.v1',
            action: 'create',
            payload: {
              name: '测试海鲜意面',
              type: 'instant',
              category: '主食',
              defaultUnit: '份',
              defaultStorage: 'refrigerated',
            },
          },
        },
        {
          draftId: 'draft-intake-pasta',
          draftVersion: 1,
          seq: 2,
          draftType: 'inventory_intake',
          previewSummary: '1 项统一入库',
          selected: true,
          dryRunStatus: 'valid',
          diagnostics: [],
          tempRefKey: null,
          dependsOnRefs: ['food_pasta'],
          explicitDependsOnRefs: [],
          payload: {
            draftType: 'inventory_intake',
            schemaVersion: 'inventory_intake.v1',
            intakeDate: '2026-12-11',
            intakeDateSource: 'family_today',
            items: [
              {
                lineId: 'line-1',
                sourceLineId: 'line-1',
                sourceText: '测试海鲜意面 5 份',
                sourceKind: 'direct',
                action: 'stock_only',
                title: '',
                targetKind: 'food',
                targetId: '$ref:food_pasta',
                plannedQuantity: 5,
                plannedUnit: '份',
                enteredQuantity: 5,
                enteredUnit: '份',
                storageLocation: 'refrigerated',
                inventoryStatus: 'fresh',
              },
            ],
            ignoredItems: [],
          },
        },
        {
          draftId: 'draft-plan-pasta',
          draftVersion: 1,
          seq: 3,
          draftType: 'meal_plan',
          previewSummary: '1 条计划项',
          selected: true,
          dryRunStatus: 'valid',
          diagnostics: [],
          tempRefKey: null,
          dependsOnRefs: ['food_pasta'],
          explicitDependsOnRefs: [],
          payload: {
            draftType: 'meal_plan',
            schemaVersion: 'meal_plan_operation.v1',
            operations: [
              {
                operationId: 'op-1',
                action: 'create',
                payload: {
                  date: '2026-12-11',
                  mealType: 'dinner',
                  title: '',
                  foodId: '$ref:food_pasta',
                },
              },
            ],
          },
        },
      ],
    };

    const approval = makeChangesetApproval({
      id: 'app-tc27',
      changeset_id: 'cs-tc27',
      changeset_version: 1,
      approval_type: 'changeset.generic_ref_dag',
      initial_values: { changeset: bundle },
    });
    const onDecision = vi.fn(async () => undefined);
    const el = mount(<ApprovalPanel approval={approval} foods={[]} ingredients={[]} onDecision={onDecision} />);

    // Expand Step 2 & Step 3: verify upstream name & friendly deferred-ref copy (zero 未命名食物 / 未选择食物 / $ref:).
    act(() => {
      el.querySelector<HTMLButtonElement>('button[aria-label="展开 2. 加入库存"]')?.click();
      el.querySelector<HTMLButtonElement>('button[aria-label="展开 3. 餐食计划"]')?.click();
    });
    expect(el.textContent).toContain('测试海鲜意面');
    expect(el.textContent).toContain('将自动关联前置新建食物');
    expect(el.textContent).not.toContain('未命名食物');
    expect(el.textContent).not.toContain('未选择食物');
    expect(el.textContent).not.toContain('$ref:food_pasta');

    const approveBtn = Array.from(el.querySelectorAll('button')).find((b) => b.textContent?.includes('确认执行'));
    await act(async () => {
      approveBtn!.click();
    });
    expect(el.querySelector('[role="alert"]')).toBeNull();
    expect(onDecision).toHaveBeenCalledTimes(1);
    expect((onDecision.mock.calls[0] as unknown[])[1]).toBe('approved');
  });

  it('TC-28/29 regression: normalizes meal_log submit payload (strips foodType, keeps OCC baselines) and handles numeric stockQuantity + foodOptions lookup', async () => {
    const bundle: AiChangesetBundle = {
      schemaVersion: 'changeset_bundle.v1',
      changesetId: 'cs-tc28-29',
      changesetVersion: 1,
      bundleKind: 'generic_ref_dag',
      summary: '明天午餐安排并记录',
      items: [
        {
          draftId: 'draft-plan-dumpling',
          draftVersion: 1,
          seq: 1,
          draftType: 'meal_plan',
          previewSummary: '1 条计划项',
          selected: true,
          dryRunStatus: 'valid',
          diagnostics: [],
          tempRefKey: 'plan_dumpling',
          dependsOnRefs: [],
          explicitDependsOnRefs: [],
          payload: {
            draftType: 'meal_plan',
            schemaVersion: 'meal_plan_operation.v1',
            operations: [
              {
                operationId: 'op-p-1',
                action: 'create',
                payload: {
                  date: '2026-12-12',
                  mealType: 'lunch',
                  title: '',
                  foodId: 'food-dumpling-1',
                },
              },
            ],
          },
        },
        {
          draftId: 'draft-log-dumpling',
          draftVersion: 1,
          seq: 2,
          draftType: 'meal_log',
          previewSummary: '创建餐食记录',
          selected: true,
          dryRunStatus: 'valid',
          diagnostics: [],
          tempRefKey: null,
          dependsOnRefs: ['plan_dumpling'],
          explicitDependsOnRefs: [],
          payload: {
            draftType: 'meal_log',
            schemaVersion: 'meal_log_operation.v1',
            action: 'create',
            payload: {
              date: '2026-12-12',
              mealType: 'lunch',
              planItemId: '$ref:plan_dumpling',
              syncToPlan: false,
              foods: [
                {
                  foodId: 'food-dumpling-1',
                  name: '',
                  foodType: '',
                  servings: 1,
                  note: '',
                  deductStock: true,
                  stockQuantity: 1,
                  stockUnit: '袋',
                  stockDefaultUnit: '袋',
                  stockConversionRatio: '1',
                  stockCurrentQuantity: '',
                  stockAfterQuantity: '',
                },
              ],
              participantUserIds: ['user-1'],
              notes: '',
              mood: '',
              mediaIds: [],
            },
          },
        },
      ],
    };

    const approval = makeChangesetApproval({
      id: 'app-tc28-29',
      changeset_id: 'cs-tc28-29',
      changeset_version: 1,
      approval_type: 'changeset.generic_ref_dag',
      initial_values: { changeset: bundle },
    });
    const onDecision = vi.fn(async () => undefined);
    const foods = [
      {
        id: 'food-dumpling-1',
        family_id: 'fam-1',
        name: '测试装牛肉水饺',
        type: 'instant' as const,
        category: '主食',
        default_unit: '袋',
        default_storage: 'frozen' as const,
        stock_quantity: 0,
        images: [],
        favorite: false,
        tags: [],
        suitable_meal_types: ['lunch', 'dinner'],
        row_version: 1,
        created_at: '2026-12-11T00:00:00Z',
        updated_at: '2026-12-11T00:00:00Z',
      },
    ];
    const el = mount(<ApprovalPanel approval={approval} foods={foods as never} ingredients={[]} onDecision={onDecision} />);

    // Untouched submit succeeds even though name is empty, stockQuantity is numeric 1, and current stock is 0 (upstream restock).
    const approveBtn = Array.from(el.querySelectorAll('button')).find((b) => b.textContent?.includes('确认执行'));
    await act(async () => {
      approveBtn!.click();
    });
    expect(el.querySelector('[role="alert"]')).toBeNull();
    expect(onDecision).toHaveBeenCalledTimes(1);
    const submittedValues = (onDecision.mock.calls[0] as unknown[])[2] as { changeset: AiChangesetBundle };
    const submittedLogPayload = submittedValues.changeset.items[1].payload.payload as { foods: Array<Record<string, unknown>> };
    const submittedFood = submittedLogPayload.foods[0];
    expect(submittedFood).not.toHaveProperty('foodType');
    expect(submittedFood).not.toHaveProperty('food_id');
    expect(submittedFood).not.toHaveProperty('stockCurrentQuantity');
    expect(submittedFood).not.toHaveProperty('stockAfterQuantity');
    expect(submittedFood.stockQuantity).toBe('1');
    expect(submittedFood.stockDefaultUnit).toBe('袋');
    expect(submittedFood.stockConversionRatio).toBe('1');
  });

  it('production foods=[] parity: keeps stock controls alive across edits, preserves stockUnit on toggle, strips OCC keys when deductStock=false, and passes validation', async () => {
    const bundle: AiChangesetBundle = {
      schemaVersion: 'changeset_bundle.v1',
      changesetId: 'cs-prod-empty-foods',
      changesetVersion: 1,
      bundleKind: 'generic_ref_dag',
      summary: '明天午餐安排并记录',
      items: [
        {
          draftId: 'draft-plan-prod',
          draftVersion: 1,
          seq: 1,
          draftType: 'meal_plan',
          previewSummary: '1 条计划项',
          selected: true,
          dryRunStatus: 'valid',
          diagnostics: [],
          tempRefKey: 'plan_prod',
          dependsOnRefs: [],
          explicitDependsOnRefs: [],
          payload: {
            draftType: 'meal_plan',
            schemaVersion: 'meal_plan_operation.v1',
            operations: [
              {
                operationId: 'op-p-1',
                action: 'create',
                payload: {
                  date: '2026-12-12',
                  mealType: 'lunch',
                  title: '',
                  foodId: 'food-dumpling-prod',
                },
              },
            ],
          },
        },
        {
          draftId: 'draft-log-prod',
          draftVersion: 1,
          seq: 2,
          draftType: 'meal_log',
          previewSummary: '创建餐食记录',
          selected: true,
          dryRunStatus: 'valid',
          diagnostics: [],
          tempRefKey: null,
          dependsOnRefs: ['plan_prod'],
          explicitDependsOnRefs: [],
          payload: {
            draftType: 'meal_log',
            schemaVersion: 'meal_log_operation.v1',
            action: 'create',
            payload: {
              date: '2026-12-12',
              mealType: 'lunch',
              planItemId: '$ref:plan_prod',
              syncToPlan: false,
              foods: [
                {
                  foodId: 'food-dumpling-prod',
                  name: '',
                  foodType: 'instant',
                  servings: 1,
                  note: '',
                  deductStock: true,
                  stockQuantity: 1,
                  stockUnit: '袋',
                  stockDefaultUnit: '盒',
                  stockConversionRatio: 0.5,
                  stockCurrentQuantity: '4',
                },
              ],
              participantUserIds: ['user-1'],
              notes: '',
              mood: '',
              mediaIds: [],
            },
          },
        },
      ],
    };

    const approval = makeChangesetApproval({
      id: 'app-prod-empty-foods',
      changeset_id: 'cs-prod-empty-foods',
      changeset_version: 1,
      approval_type: 'changeset.generic_ref_dag',
      initial_values: { changeset: bundle },
    });
    const onDecision = vi.fn(async () => undefined);
    // Exact production rendering: AiConversationThread passes foods=[]!
    const el = mount(<ApprovalPanel approval={approval} foods={[]} ingredients={[]} onDecision={onDecision} />);

    act(() => {
      el.querySelector<HTMLButtonElement>('button[aria-label="展开 2. 餐食记录"]')?.click();
    });
    const stockCheckbox = el.querySelector<HTMLInputElement>('.ai-meal-log-stock-toggle input[type="checkbox"]');
    expect(stockCheckbox).toBeTruthy();
    expect(stockCheckbox?.checked).toBe(true);

    // Unchecking deductStock MUST NOT vanish the stock control panel or disable re-checking.
    act(() => {
      stockCheckbox?.click();
    });
    const afterUncheckCheckbox = el.querySelector<HTMLInputElement>('.ai-meal-log-stock-toggle input[type="checkbox"]');
    expect(afterUncheckCheckbox).toBeTruthy();
    expect(afterUncheckCheckbox?.checked).toBe(false);
    expect(afterUncheckCheckbox?.disabled).toBe(false);

    // Submit with deductStock=false -> OCC baselines (stockDefaultUnit/stockConversionRatio) MUST be stripped too.
    const approveBtn = Array.from(el.querySelectorAll('button')).find((b) => b.textContent?.includes('确认执行'));
    await act(async () => {
      approveBtn!.click();
    });
    expect(el.querySelector('[role="alert"]')).toBeNull();
    expect(onDecision).toHaveBeenCalledTimes(1);
    const submittedValues = (onDecision.mock.calls[0] as unknown[])[2] as { changeset: AiChangesetBundle };
    const submittedFood = (submittedValues.changeset.items[1].payload.payload as { foods: Array<Record<string, unknown>> }).foods[0];
    expect(submittedFood.deductStock).toBe(false);
    expect(submittedFood).not.toHaveProperty('foodType');
    expect(submittedFood).not.toHaveProperty('stockUnit');
    expect(submittedFood).not.toHaveProperty('stockDefaultUnit');
    expect(submittedFood).not.toHaveProperty('stockConversionRatio');
    expect(submittedFood).not.toHaveProperty('stockCurrentQuantity');
  });
});
