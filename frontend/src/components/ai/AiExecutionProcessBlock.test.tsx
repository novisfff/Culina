import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import type { AiRunEvent } from '../../api/types';
import {
  AiCancelledRunNotice,
  AiExecutionProcessBlock,
  AiSteerNotice,
  runActivityEventLabel,
  runActivityKind,
  type AiProcessStep,
} from './AiExecutionProcessBlock';

function makeActivityStep(overrides: Partial<AiRunEvent> & { id: string; user_message: string }): AiProcessStep {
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
    expect(rendered.container.querySelector('.ai-process-body')?.textContent).toContain('先检查冰箱里的蔬菜库存');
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
