import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import type { AiRunEvent } from '../../../api/types';
import {
  AiCancelledRunNotice,
  AiExecutionProcessBlock,
  AiSteerNotice,
  classifyProcessStepFailureRecovery,
  resolveActiveReasoningLabel,
  runActivityEventLabel,
  runActivityKind,
  type AiProcessStep,
} from './AiExecutionProcessBlock';

function makeActivityStep(
  overrides: Partial<AiRunEvent> & { id: string; user_message: string },
): Extract<AiProcessStep, { kind: 'activity' }> {
  const event: AiRunEvent = {
    run_id: 'run-1',
    type: 'tool',
    internal_code: 'inventory.read_available_items',
    status: 'completed',
    created_at: '2026-12-04T00:00:00Z',
    ...overrides,
  };
  return {
    kind: 'activity',
    key: event.id,
    event,
    activityKind: runActivityKind(event),
    label: runActivityEventLabel(event),
  };
}

function makeReasoningStep(overrides: Partial<Extract<AiProcessStep, { kind: 'reasoning' }>> = {}): AiProcessStep {
  return {
    kind: 'reasoning',
    key: 'reasoning:r1',
    partId: 'r1',
    text: '先检查冰箱里的蔬菜库存，再规划晚餐。',
    status: 'done',
    durationMs: 3800,
    ...overrides,
  };
}

async function mount(node: React.ReactElement) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () => {
    root.render(node);
  });
  return {
    container,
    rerender: async (next: React.ReactElement) => {
      await act(async () => {
        root.render(next);
      });
    },
    unmount: async () => {
      await act(async () => {
        root.unmount();
      });
      container.remove();
    },
  };
}

describe('AiExecutionProcessBlock', () => {
  beforeEach(() => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });

  afterEach(() => {
    document.body.innerHTML = '';
  });

  it('starts expanded while active, shows live progress, and auto-collapses when all steps complete', async () => {
    const runningSteps: AiProcessStep[] = [
      makeReasoningStep({ status: 'thinking', durationMs: undefined }),
      makeActivityStep({
        id: 'evt-1',
        user_message: '调用「可用库存」',
        status: 'running',
      }),
    ];
    const rendered = await mount(
      <AiExecutionProcessBlock steps={runningSteps} isMessageRunning hasFollowingContent={false} />,
    );

    const toggle = rendered.container.querySelector<HTMLButtonElement>('.ai-process-toggle');
    expect(toggle?.getAttribute('aria-expanded')).toBe('true');
    expect(toggle?.textContent).toContain('正在处理：调用「可用库存」');
    expect(rendered.container.querySelector('.ai-process-body')).not.toBeNull();
    expect(rendered.container.querySelector('.ai-process-step.is-active')).not.toBeNull();

    const completedSteps: AiProcessStep[] = [
      makeReasoningStep({ status: 'done', durationMs: 3800 }),
      makeActivityStep({
        id: 'evt-1',
        user_message: '调用「可用库存」',
        status: 'completed',
      }),
      makeActivityStep({
        id: 'evt-2',
        internal_code: 'meal_plan.create_draft',
        user_message: '生成「餐食计划确认表单」',
        status: 'completed',
      }),
    ];
    await rendered.rerender(
      <AiExecutionProcessBlock steps={completedSteps} isMessageRunning={false} hasFollowingContent />,
    );

    expect(toggle?.getAttribute('aria-expanded')).toBe('false');
    expect(toggle?.textContent).toContain('已思考 3.8 秒 · 完成 2 步处理');
    expect(rendered.container.querySelector('.ai-process-body')).toBeNull();

    await act(async () => {
      toggle?.click();
    });
    expect(toggle?.getAttribute('aria-expanded')).toBe('true');
    // Raw reasoning text is archived in the debug drawer instead of leaking into chat.
    expect(rendered.container.querySelector('.ai-process-reasoning-box')).toBeNull();
    expect(rendered.container.querySelector('.ai-process-body')?.textContent).not.toContain('先检查冰箱里的蔬菜库存');
    expect(rendered.container.querySelector('.ai-process-body')?.textContent).toContain('已完成：调用「可用库存」');
    expect(rendered.container.querySelector('.ai-process-body')?.textContent).toContain('已生成「餐食计划确认表单」');

    await rendered.unmount();
  });

  it('respects user manual toggle and does not override it on subsequent state transitions', async () => {
    const runningSteps: AiProcessStep[] = [
      makeActivityStep({ id: 'evt-1', user_message: '调用「可用库存」', status: 'running' }),
    ];
    const rendered = await mount(
      <AiExecutionProcessBlock steps={runningSteps} isMessageRunning hasFollowingContent={false} />,
    );

    const toggle = rendered.container.querySelector<HTMLButtonElement>('.ai-process-toggle') as HTMLButtonElement;
    expect(toggle.getAttribute('aria-expanded')).toBe('true');

    await act(async () => {
      toggle.click();
    });
    expect(toggle.getAttribute('aria-expanded')).toBe('false');

    const nextRunningSteps: AiProcessStep[] = [
      makeActivityStep({ id: 'evt-1', user_message: '调用「可用库存」', status: 'completed' }),
      makeActivityStep({ id: 'evt-2', user_message: '调用「菜谱资料」', status: 'running' }),
    ];
    await rendered.rerender(
      <AiExecutionProcessBlock steps={nextRunningSteps} isMessageRunning hasFollowingContent={false} />,
    );
    expect(toggle.getAttribute('aria-expanded')).toBe('false');

    await rendered.unmount();
  });

  it('stays expanded when any step is waiting or failed even after message stops running', async () => {
    const waitingSteps: AiProcessStep[] = [
      makeActivityStep({ id: 'evt-skill', type: 'skill', internal_code: 'shopping_list', user_message: '购物清单', status: 'running' }),
      makeActivityStep({ id: 'evt-wait', user_message: '等待用户补充信息', status: 'waiting' }),
    ];
    const rendered = await mount(
      <AiExecutionProcessBlock steps={waitingSteps} isMessageRunning={false} hasFollowingContent />,
    );

    expect(rendered.container.querySelector('.ai-process-block')?.className).toContain('is-waiting');
    expect(rendered.container.querySelector('.ai-process-toggle')?.getAttribute('aria-expanded')).toBe('true');
    expect(rendered.container.querySelector('.ai-process-body')?.textContent).toContain('等你补充：等待用户补充信息');

    const failedSteps: AiProcessStep[] = [
      makeActivityStep({ id: 'evt-fail', user_message: '库存服务超时', status: 'failed' }),
    ];
    await rendered.rerender(
      <AiExecutionProcessBlock steps={failedSteps} isMessageRunning={false} hasFollowingContent />,
    );

    expect(rendered.container.querySelector('.ai-process-block')?.className).toContain('is-failed');
    expect(rendered.container.querySelector('.ai-process-toggle')?.getAttribute('aria-expanded')).toBe('true');
    expect(rendered.container.querySelector('.ai-process-body')?.textContent).toContain('处理失败：库存服务超时');

    await rendered.unmount();
  });

  it('renders single-step settled summary cleanly without hiding the action label', async () => {
    const singleStep: AiProcessStep[] = [
      makeActivityStep({
        id: 'evt-single',
        internal_code: 'meal_plan.create_draft',
        user_message: '生成「餐食计划确认表单」',
        status: 'completed',
      }),
    ];
    const rendered = await mount(
      <AiExecutionProcessBlock steps={singleStep} isMessageRunning={false} hasFollowingContent />,
    );
    const toggle = rendered.container.querySelector<HTMLButtonElement>('.ai-process-toggle');
    expect(toggle?.getAttribute('aria-expanded')).toBe('false');
    expect(toggle?.textContent).toContain('已生成「餐食计划确认表单」');
    await rendered.unmount();
  });

  it('renders interrupted non-skill steps neutrally instead of a completed green checkmark', async () => {
    const interruptedSteps: AiProcessStep[] = [
      makeActivityStep({ id: 'evt-1', user_message: '调用「可用库存」', status: 'completed' }),
      makeActivityStep({ id: 'evt-2', user_message: '调用「菜谱资料」', status: 'running' }),
    ];
    const rendered = await mount(
      <AiExecutionProcessBlock steps={interruptedSteps} isMessageRunning={false} hasFollowingContent />,
    );
    expect(rendered.container.querySelector('.ai-process-block')?.className).toContain('is-interrupted');
    expect(rendered.container.querySelector('.ai-process-summary-icon.is-completed')).toBeNull();
    expect(rendered.container.querySelector('.ai-process-summary-icon.is-interrupted')).not.toBeNull();
    expect(rendered.container.querySelector('.ai-process-toggle')?.textContent).toContain('处理已中断 · 已完成 1/2 步');
    await rendered.unmount();
  });

  it('prefers non-skill waiting step labels over waiting skill steps in the summary', async () => {
    const mixedWaiting: AiProcessStep[] = [
      makeActivityStep({ id: 'evt-tool-wait', user_message: '等待用户补充信息', status: 'waiting' }),
      makeActivityStep({ id: 'evt-skill-wait', type: 'skill', internal_code: 'shopping_list', user_message: '购物清单', status: 'waiting' }),
    ];
    const rendered = await mount(
      <AiExecutionProcessBlock steps={mixedWaiting} isMessageRunning={false} hasFollowingContent />,
    );
    expect(rendered.container.querySelector('.ai-process-toggle')?.textContent).toContain('等你补充：等待用户补充信息');
    await rendered.unmount();
  });

  it('avoids duplicate 已完成：已 / 正在处理：正在 prefixes on verifiable tool progress messages', () => {
    const completedVerified = makeActivityStep({
      id: 'evt-verified-done',
      user_message: '已读取可用库存 11 项',
      status: 'completed',
    });
    const runningVerified = makeActivityStep({
      id: 'evt-verified-running',
      user_message: '正在读取可用库存',
      status: 'running',
    });
    const completedGeneric = makeActivityStep({
      id: 'evt-generic-done',
      user_message: '调用「可用库存」',
      status: 'completed',
    });
    expect(completedVerified.kind === 'activity' && completedVerified.label).toBe('已读取可用库存 11 项');
    expect(runningVerified.kind === 'activity' && runningVerified.label).toBe('正在读取可用库存');
    expect(completedGeneric.kind === 'activity' && completedGeneric.label).toBe('已完成：调用「可用库存」');
  });

  it('formats long reasoning durations in minutes and seconds, hides raw reasoning body, and embeds honest plan checklist', async () => {
    const steps: AiProcessStep[] = [
      makeReasoningStep({
        text: 'call_abc123 ingredient-xyz 库存情况明确了：\n\n- **鸡蛋**：27 个（`冷藏`）\n- 米饭：4 份',
        status: 'done',
        durationMs: 119000,
      }),
      makeActivityStep({
        id: 'evt-inv',
        user_message: '已读取可用库存 11 项',
        status: 'completed',
      }),
    ];
    const plan = {
      title: '周末两天午晚餐搭配思路分析',
      completedCount: 0,
      totalCount: 4,
      updatedAt: '2026-12-04T00:00:00Z',
      steps: [
        { id: 's1', label: '核查库存、临期与待买清单', status: 'in_progress' as const, detail: null },
        { id: 's2', label: '核查菜谱库可用候选', status: 'pending' as const, detail: null },
        { id: 's3', label: '按四餐整理搭配思路', status: 'pending' as const, detail: null },
        { id: 's4', label: '输出方案', status: 'pending' as const, detail: null },
      ],
    };
    const rendered = await mount(
      <AiExecutionProcessBlock
        steps={steps}
        plan={plan}
        isMessageRunning={false}
        hasFollowingContent
        messageStatus="completed"
      />,
    );

    const toggle = rendered.container.querySelector<HTMLButtonElement>('.ai-process-toggle') as HTMLButtonElement;
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(toggle.textContent).toContain('已思考 1 分 59 秒 · 完成 1 步处理');

    await act(async () => {
      toggle.click();
    });
    await act(async () => {
      await Promise.resolve();
    });

    const planNode = rendered.container.querySelector('.ai-process-plan');
    expect(planNode?.textContent).toContain('周末两天午晚餐搭配思路分析');
    expect(planNode?.textContent).toContain('规划 4 项');
    expect(planNode?.textContent).not.toContain('已完成 0/4');
    // Stale in_progress step is demoted to neutral pending once run is settled.
    expect(planNode?.querySelector('.ai-process-plan-step.is-in_progress')).toBeNull();

    expect(rendered.container.querySelector('.ai-process-reasoning-box')).toBeNull();
    expect(rendered.container.querySelector('.ai-process-body')?.textContent).not.toContain('call_abc123');
    expect(rendered.container.querySelector('.ai-process-body')?.textContent).toContain('已读取可用库存 11 项');
    expect(rendered.container.querySelector('.ai-process-body')?.textContent).not.toContain('已完成：已读取');

    await rendered.unmount();
  });

  it('derives honest Chinese progress labels during thinking gaps from active plan, skill, or read context', async () => {
    const plan = {
      title: '五天晚餐规划',
      completedCount: 1,
      totalCount: 3,
      updatedAt: '2026-12-06T00:00:00Z',
      steps: [
        { id: 's1', label: '核查库存与菜谱', status: 'completed' as const, detail: null },
        { id: 's2', label: '核对缺料并起草 5 天晚餐', status: 'in_progress' as const, detail: null },
        { id: 's3', label: '等待确认写入', status: 'pending' as const, detail: null },
      ],
    };
    const thinkingStep = makeReasoningStep({ status: 'thinking', durationMs: undefined, text: 'Let me build draft items foodId=food-1' });
    const skillStep = makeActivityStep({ id: 'evt-skill', type: 'skill', internal_code: 'meal_plan', user_message: '餐食规划', status: 'completed' });
    const readStep = makeActivityStep({ id: 'evt-read', user_message: '已读取可用库存 11 项', status: 'completed' });

    // Priority 1: active plan in_progress step
    expect(resolveActiveReasoningLabel({ steps: [skillStep, readStep, thinkingStep], plan })).toBe('正在推进：核对缺料并起草 5 天晚餐');
    // Priority 2a: active skill + completed read step
    expect(resolveActiveReasoningLabel({ steps: [skillStep, readStep, thinkingStep] })).toBe('正在结合已查信息整理餐食规划…');
    // Priority 2a dedupe: skill name already ending with 整理 uses 推进 instead of repeating 整理
    const shoppingSkillStep = makeActivityStep({
      id: 'evt-skill-shopping',
      type: 'skill',
      internal_code: 'shopping_list',
      user_message: '采购清单整理',
      status: 'completed',
    });
    expect(resolveActiveReasoningLabel({ steps: [shoppingSkillStep, readStep, thinkingStep] })).toBe(
      '正在结合已查信息推进采购清单整理…',
    );
    // Priority 2b: active skill before tools complete
    expect(resolveActiveReasoningLabel({ steps: [skillStep, thinkingStep] })).toBe('正在处理餐食规划…');
    // Priority 2c: completed read step without skill
    expect(resolveActiveReasoningLabel({ steps: [readStep, thinkingStep] })).toBe('正在结合已查信息分析…');
    // Priority 3: initial turn without plan/skill/tools
    expect(resolveActiveReasoningLabel({ steps: [thinkingStep] })).toBe('正在思考…');

    const rendered = await mount(
      <AiExecutionProcessBlock
        steps={[skillStep, readStep, thinkingStep]}
        plan={plan}
        isMessageRunning
        hasFollowingContent={false}
      />,
    );
    const toggle = rendered.container.querySelector<HTMLButtonElement>('.ai-process-toggle');
    expect(toggle?.textContent).toContain('正在推进：核对缺料并起草 5 天晚餐');
    expect(rendered.container.textContent).not.toContain('foodId=food-1');
    expect(rendered.container.querySelector('.ai-process-step.kind-reasoning.is-active')?.textContent).toContain('正在推进：核对缺料并起草 5 天晚餐');

    // Pure settled reasoning-only block renders as a calm non-expandable status header (no empty dropdown).
    await rendered.rerender(
      <AiExecutionProcessBlock
        steps={[makeReasoningStep({ status: 'done', durationMs: 2400 }), makeReasoningStep({ key: 'reasoning:r2', partId: 'r2', status: 'done', durationMs: 1100 })]}
        isMessageRunning={false}
        hasFollowingContent
      />,
    );
    expect(rendered.container.querySelector('button.ai-process-toggle')).toBeNull();
    expect(rendered.container.querySelector('.ai-process-toggle.is-static')?.textContent).toContain('已思考 3.5 秒');
    expect(rendered.container.querySelector('.ai-process-body')).toBeNull();

    await rendered.unmount();
  });

  it('marks reasoning without duration as interrupted when message failed or was cancelled', async () => {
    const steps: AiProcessStep[] = [
      makeActivityStep({ id: 'evt-1', user_message: '已读取可用库存 11 项', status: 'completed' }),
      makeReasoningStep({ status: 'done', durationMs: undefined }),
    ];
    const rendered = await mount(
      <AiExecutionProcessBlock
        steps={steps}
        isMessageRunning={false}
        hasFollowingContent={false}
        messageStatus="cancelled"
      />,
    );

    expect(rendered.container.querySelector('.ai-process-block')?.className).toContain('is-interrupted');
    expect(rendered.container.querySelector('.ai-process-summary-icon.is-completed')).toBeNull();
    expect(rendered.container.querySelector('.ai-process-toggle')?.textContent).toContain('处理已取消 · 已完成 1 步');

    await act(async () => {
      rendered.container.querySelector<HTMLButtonElement>('.ai-process-toggle')?.click();
    });
    expect(rendered.container.querySelector('.ai-process-body')?.textContent).toContain('思考已中断');
    await rendered.unmount();
  });

  it('clears active waiting state when a human_input message is cancelled or failed', async () => {
    const waitingSteps: AiProcessStep[] = [
      makeActivityStep({ id: 'evt-1', user_message: '已查询可用库存', status: 'completed' }),
      makeActivityStep({ id: 'evt-wait', user_message: '等待用户补充信息', status: 'waiting' }),
    ];

    const cancelledView = await mount(
      <AiExecutionProcessBlock
        steps={waitingSteps}
        isMessageRunning={false}
        hasFollowingContent
        messageStatus="cancelled"
      />,
    );
    expect(cancelledView.container.querySelector('.ai-process-block')?.className).toContain('is-interrupted');
    expect(cancelledView.container.querySelector('.ai-process-block')?.className).not.toContain('is-waiting');
    expect(cancelledView.container.querySelector('.ai-process-body')).toBeNull();
    expect(cancelledView.container.querySelector('.ai-process-toggle')?.textContent).toContain('处理已取消 · 已完成 1/2 步');
    expect(cancelledView.container.textContent).not.toContain('等你补充');

    await act(async () => {
      cancelledView.container.querySelector<HTMLButtonElement>('.ai-process-toggle')?.click();
    });
    expect(cancelledView.container.querySelector('.ai-process-body')?.textContent).toContain('已取消：等待用户补充信息');
    expect(cancelledView.container.querySelector('.ai-process-step-icon.icon-waiting')).toBeNull();
    expect(cancelledView.container.querySelector('.ai-process-step-icon.icon-interrupted')).not.toBeNull();
    await cancelledView.unmount();

    const failedView = await mount(
      <AiExecutionProcessBlock
        steps={waitingSteps}
        isMessageRunning={false}
        hasFollowingContent
        messageStatus="failed"
      />,
    );
    expect(failedView.container.querySelector('.ai-process-block')?.className).toContain('is-interrupted');
    expect(failedView.container.querySelector('.ai-process-block')?.className).not.toContain('is-waiting');
    expect(failedView.container.querySelector('.ai-process-toggle')?.textContent).toContain('处理已中断 · 已完成 1/2 步');
    await failedView.unmount();
  });

  it('de-escalates recovered local failures into a calm settled summary with transparent retry/skip tags', async () => {
    const steps: AiProcessStep[] = [
      makeReasoningStep({ status: 'done', durationMs: 4400 }),
      makeActivityStep({
        id: 'evt-inv',
        internal_code: 'inventory.read_available_items',
        user_message: '已读取可用库存 11 项',
        status: 'completed',
      }),
      {
        ...makeActivityStep({
          id: 'evt-plan-fail',
          internal_code: 'plan.update',
          user_message: '「更新任务进度清单」调用失败',
          status: 'failed',
        }),
        retriedSucceeded: true,
      },
      makeActivityStep({
        id: 'evt-tape-fail',
        internal_code: 'workspace.read_tape_entry',
        user_message: '「读取草稿上下文」调用失败',
        status: 'failed',
      }),
      makeActivityStep({
        id: 'evt-draft-ok',
        internal_code: 'meal_plan.create_draft',
        user_message: '生成「餐食计划确认表单」',
        status: 'completed',
      }),
    ];

    expect(classifyProcessStepFailureRecovery(steps, 2, 'waiting_approval')).toBe('retried');
    expect(classifyProcessStepFailureRecovery(steps, 3, 'waiting_approval')).toBe('skipped');
    expect(classifyProcessStepFailureRecovery(steps, 2, 'failed')).toBe('none');

    const rendered = await mount(
      <AiExecutionProcessBlock
        steps={steps}
        isMessageRunning={false}
        hasFollowingContent
        messageStatus="waiting_approval"
      />,
    );

    const block = rendered.container.querySelector('.ai-process-block');
    const toggle = rendered.container.querySelector<HTMLButtonElement>('.ai-process-toggle') as HTMLButtonElement;
    expect(block?.className).toContain('is-settled');
    expect(block?.className).not.toContain('is-failed');
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    // Counts only the 2 completed activity steps, never counting failed steps as completed.
    expect(toggle.textContent).toContain('已思考 4.4 秒 · 完成 2 步处理');
    expect(toggle.querySelector('.ai-process-meta.is-recovered')?.textContent).toBe('含 2 步异常');
    expect(toggle.querySelector('.ai-process-summary-icon.is-completed')).not.toBeNull();

    await act(async () => {
      toggle.click();
    });

    const recoveredRows = Array.from(rendered.container.querySelectorAll<HTMLElement>('.ai-process-step.status-recovered-failure'));
    expect(recoveredRows).toHaveLength(2);
    expect(recoveredRows[0]?.textContent).toContain('处理失败：「更新任务进度清单」调用失败');
    expect(recoveredRows[0]?.querySelector('.ai-process-step-tag')?.textContent).toBe('已重试');
    expect(recoveredRows[1]?.textContent).toContain('处理失败：「读取草稿上下文」调用失败');
    expect(recoveredRows[1]?.querySelector('.ai-process-step-tag')?.textContent).toBe('已跳过');

    await rendered.unmount();
  });

  it('keeps unrecovered and terminal failures highlighted in red and auto-expanded', async () => {
    const circuitBreakerSteps: AiProcessStep[] = [
      makeActivityStep({
        id: 'evt-inv',
        internal_code: 'inventory.read_available_items',
        user_message: '已读取可用库存 11 项',
        status: 'completed',
      }),
      makeActivityStep({
        id: 'evt-fail-1',
        internal_code: 'meal_recommendation.recommend_now',
        user_message: '「即时餐食推荐卡」调用失败',
        status: 'failed',
      }),
      makeActivityStep({
        id: 'evt-fail-2',
        internal_code: 'meal_recommendation.recommend_now',
        user_message: '「即时餐食推荐卡」调用失败',
        status: 'failed',
      }),
      // A trailing skill event alone must NOT count as recovery for a failed tool.
      makeActivityStep({
        id: 'evt-skill',
        type: 'skill',
        internal_code: 'meal_recommendation',
        user_message: '即时餐食推荐',
        status: 'completed',
      }),
    ];

    expect(classifyProcessStepFailureRecovery(circuitBreakerSteps, 1, 'completed')).toBe('none');
    expect(classifyProcessStepFailureRecovery(circuitBreakerSteps, 2, 'completed')).toBe('none');

    const rendered = await mount(
      <AiExecutionProcessBlock
        steps={circuitBreakerSteps}
        isMessageRunning={false}
        hasFollowingContent={false}
        messageStatus="completed"
      />,
    );

    expect(rendered.container.querySelector('.ai-process-block')?.className).toContain('is-failed');
    expect(rendered.container.querySelector('.ai-process-toggle')?.getAttribute('aria-expanded')).toBe('true');
    expect(rendered.container.querySelector('.ai-process-toggle')?.textContent).toContain('处理失败：「即时餐食推荐卡」调用失败');
    expect(rendered.container.querySelectorAll('.ai-process-step.status-failed')).toHaveLength(2);
    expect(rendered.container.querySelector('.ai-process-step.status-recovered-failure')).toBeNull();

    // Even when a later step completed, a message with status="failed" must never de-escalate failures.
    const failedMessageSteps: AiProcessStep[] = [
      makeActivityStep({
        id: 'evt-fail-draft',
        internal_code: 'meal_plan.create_draft',
        user_message: '「餐食计划确认表单」调用失败',
        status: 'failed',
      }),
      makeActivityStep({
        id: 'evt-later-ok',
        internal_code: 'meal_plan.create_draft',
        user_message: '生成「餐食计划确认表单」',
        status: 'completed',
      }),
    ];
    await rendered.rerender(
      <AiExecutionProcessBlock
        steps={failedMessageSteps}
        isMessageRunning={false}
        hasFollowingContent={false}
        messageStatus="failed"
      />,
    );
    expect(rendered.container.querySelector('.ai-process-block')?.className).toContain('is-failed');
    expect(rendered.container.querySelector('.ai-process-step.status-failed .ai-process-step-icon.icon-failed')).not.toBeNull();
    expect(rendered.container.querySelector('.ai-process-step.status-recovered-failure')).toBeNull();

    await rendered.unmount();
  });

  it('renders folded narration steps inside the expanded body without inflating activity counts', async () => {
    await import('../entries/AiMarkdownEntry');
    const steps: AiProcessStep[] = [
      makeActivityStep({
        id: 'evt-inv',
        user_message: '已读取可用库存 11 项',
        status: 'completed',
      }),
      {
        kind: 'narration',
        key: 'narration:t1',
        partId: 't1',
        text: '先按 **库存优先** 整理候选，再生成计划草稿。',
      },
      makeActivityStep({
        id: 'evt-draft',
        internal_code: 'meal_plan.create_draft',
        user_message: '生成「餐食计划确认表单」',
        status: 'completed',
      }),
    ];

    const rendered = await mount(
      <AiExecutionProcessBlock
        steps={steps}
        isMessageRunning={false}
        hasFollowingContent
        messageStatus="completed"
      />,
    );

    const toggle = rendered.container.querySelector<HTMLButtonElement>('.ai-process-toggle') as HTMLButtonElement;
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(toggle.textContent).toContain('已完成 2 步处理');

    await act(async () => {
      toggle.click();
    });
    await act(async () => {
      await Promise.resolve();
    });

    const narrationStep = rendered.container.querySelector<HTMLElement>('.ai-process-step.kind-narration');
    expect(narrationStep).not.toBeNull();
    expect(narrationStep?.getAttribute('data-narration-part-id')).toBe('t1');
    expect(narrationStep?.querySelector('.ai-process-step-label')?.textContent).toBe('阶段说明');
    expect(narrationStep?.querySelector('.ai-process-narration-box .ai-message-markdown.is-compact strong')?.textContent).toBe('库存优先');

    await rendered.unmount();
  });
});

describe('AiSteerNotice and AiCancelledRunNotice', () => {
  beforeEach(() => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });

  afterEach(() => {
    document.body.innerHTML = '';
  });

  it('renders steer notice with payload quotes instead of tool wrench or completed prefix', async () => {
    const steerEvent: AiRunEvent = {
      id: 'evt-steer-1',
      run_id: 'run-1',
      type: 'steer',
      internal_code: 'run.steer_consumed',
      user_message: '已接收 1 条补充说明，正在按最新要求继续',
      status: 'completed',
      created_at: '2026-12-04T00:00:00Z',
      payload: {
        count: 1,
        steers: [{ content: '不要放香菜，偏清淡一点' }],
      },
    };
    const rendered = await mount(<AiSteerNotice event={steerEvent} />);
    const notice = rendered.container.querySelector<HTMLElement>('.ai-steer-notice');
    expect(notice?.textContent).toContain('已采纳运行中补充');
    expect(notice?.textContent).toContain('「不要放香菜，偏清淡一点」');
    expect(notice?.textContent).not.toContain('已完成：');
    expect(notice?.querySelector('.icon-tool')).toBeNull();
    await rendered.unmount();
  });

  it('falls back gracefully to user_message when legacy steer event has no payload', async () => {
    const legacySteer: AiRunEvent = {
      id: 'evt-steer-legacy',
      run_id: 'run-1',
      type: 'steer',
      internal_code: 'run.steer_consumed',
      user_message: '已接收 1 条补充说明，正在按最新要求继续',
      status: 'completed',
      created_at: '2026-12-04T00:00:00Z',
    };
    const rendered = await mount(<AiSteerNotice event={legacySteer} />);
    expect(rendered.container.textContent).toContain('已采纳运行中补充');
    expect(rendered.container.textContent).toContain('已接收 1 条补充说明，正在按最新要求继续');
    await rendered.unmount();
  });

  it('renders cancelled run notice neutrally without danger classes', async () => {
    const cancelEvent: AiRunEvent = {
      id: 'evt-cancel-1',
      run_id: 'run-1',
      type: 'cancel',
      internal_code: 'user_cancel',
      user_message: '已取消这次任务',
      status: 'cancelled',
      created_at: '2026-12-04T00:00:00Z',
    };
    const rendered = await mount(<AiCancelledRunNotice event={cancelEvent} />);
    const notice = rendered.container.querySelector<HTMLElement>('.ai-run-cancelled-notice');
    expect(notice?.textContent).toContain('已取消这次任务');
    expect(notice?.className).toContain('status-cancelled');
    expect(notice?.className).not.toContain('danger');
    await rendered.unmount();
  });
});
