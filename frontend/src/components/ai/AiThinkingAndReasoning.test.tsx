import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { AiMessage, AiTimelineEvent } from '../../api/types';
import { AiReasoningBlock, formatReasoningDuration } from './AiReasoningBlock';
import { AiThinkingTierSelector } from './AiThinkingTierSelector';
import {
  applyAiTimelineEvent,
  createAiTimelineState,
  selectAiTimelineMessages,
} from './aiTimelineReducer';
import { aiThreadAutoScrollKey } from './useAiThreadAutoScroll';

function makeTimelineEvent(
  sequence: number,
  eventType: AiTimelineEvent['event_type'],
  payload: Record<string, unknown>,
  extra: Partial<AiTimelineEvent> = {},
): AiTimelineEvent {
  return {
    event_id: `ev-${sequence}`,
    conversation_id: 'conv-1',
    run_id: 'run-1',
    message_id: 'msg-1',
    sequence,
    event_type: eventType,
    operation: eventType === 'part.delta' ? 'delta' : eventType === 'part.replaced' ? 'replace' : 'append',
    part_id: extra.part_id ?? null,
    payload,
    ...extra,
  };
}

describe('AiReasoningBlock', () => {
  it('stays expanded while thinking and auto-collapses when done with duration label', () => {
    const { rerender } = render(
      <AiReasoningBlock
        partId="r-1"
        text="先核对冰箱剩余番茄与鸡蛋"
        status="thinking"
        isMessageRunning
      />,
    );

    const toggle = screen.getByRole('button', { name: /正在思考/ });
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('先核对冰箱剩余番茄与鸡蛋')).toBeInTheDocument();

    rerender(
      <AiReasoningBlock
        partId="r-1"
        text="先核对冰箱剩余番茄与鸡蛋，决定推荐番茄炒蛋"
        status="done"
        durationMs={2450}
        isMessageRunning={false}
      />,
    );

    const doneToggle = screen.getByRole('button', { name: /已思考 2\.5 秒/ });
    expect(doneToggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText(/决定推荐番茄炒蛋/)).not.toBeInTheDocument();

    fireEvent.click(doneToggle);
    expect(doneToggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText(/决定推荐番茄炒蛋/)).toBeInTheDocument();
  });

  it('respects manual user collapse/expand preference across status updates', () => {
    const { rerender } = render(
      <AiReasoningBlock partId="r-2" text="思考中内容" status="thinking" isMessageRunning />,
    );
    const toggle = screen.getByRole('button', { name: /正在思考/ });
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'false');

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');

    rerender(
      <AiReasoningBlock partId="r-2" text="思考中内容" status="done" durationMs={600} isMessageRunning={false} />,
    );
    // Because user explicitly toggled open, stays open even after completion.
    expect(screen.getByRole('button', { name: /已思考不到 1 秒/ })).toHaveAttribute('aria-expanded', 'true');
  });

  it('formats durations >= 60s as minutes/seconds, renders compact Markdown, and marks cancelled reasoning interrupted', async () => {
    expect(formatReasoningDuration(119000)).toBe('已思考 1 分 59 秒');
    expect(formatReasoningDuration(120000)).toBe('已思考 2 分');
    expect(formatReasoningDuration(9960)).toBe('已思考 10 秒');

    await import('./entries/AiMarkdownEntry');
    const { container } = render(
      <AiReasoningBlock
        partId="r-md"
        text={'核查结果：\n\n- **番茄** 3 个\n- `鸡蛋` 12 个'}
        status="done"
        durationMs={125000}
        isMessageRunning={false}
        messageStatus="completed"
      />,
    );

    const toggle = screen.getByRole('button', { name: /已思考 2 分 5 秒/ });
    fireEvent.click(toggle);

    await waitFor(() => {
      const md = container.querySelector('.ai-reasoning-body .ai-message-markdown.is-compact');
      expect(md).not.toBeNull();
      expect(md?.querySelectorAll('ul li')).toHaveLength(2);
      expect(md?.querySelector('strong')?.textContent).toBe('番茄');
      expect(md?.querySelector('code')?.textContent).toBe('鸡蛋');
    });

    render(
      <AiReasoningBlock
        partId="r-cancelled"
        text="未完成的推理片段"
        status="done"
        isMessageRunning={false}
        messageStatus="cancelled"
      />,
    );
    expect(screen.getByRole('button', { name: /思考已中断/ })).toHaveAttribute('aria-expanded', 'false');
  });
});

describe('AiThinkingTierSelector', () => {
  it('hides itself when 0 or 1 tier is available', () => {
    const onChange = vi.fn();
    const { container: emptyContainer } = render(
      <AiThinkingTierSelector tiers={[]} value="standard" onChange={onChange} />,
    );
    expect(emptyContainer).toBeEmptyDOMElement();

    const { container: singleContainer } = render(
      <AiThinkingTierSelector tiers={['standard']} value="standard" onChange={onChange} />,
    );
    expect(singleContainer).toBeEmptyDOMElement();
  });

  it('renders inline dropdown trigger, opens upward listbox popover, and fires onChange on selection', () => {
    const onChange = vi.fn();
    render(
      <AiThinkingTierSelector
        tiers={['fast', 'standard', 'deep']}
        value="standard"
        onChange={onChange}
      />,
    );

    const trigger = screen.getByRole('button', { name: '思考强度：标准' });
    expect(trigger).toHaveAttribute('aria-haspopup', 'listbox');
    expect(trigger).toHaveAttribute('aria-expanded', 'false');

    fireEvent.click(trigger);
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('listbox', { name: '选择思考强度' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: /标准/ })).toHaveAttribute('aria-selected', 'true');

    fireEvent.click(screen.getByRole('option', { name: /深度思考/ }));
    expect(onChange).toHaveBeenCalledWith('deep');
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
  });

  it('supports compact trigger, Escape focus restoration, and pointerdown outside-dismiss', () => {
    const onChange = vi.fn();
    render(
      <div>
        <button type="button">outside</button>
        <AiThinkingTierSelector
          compact
          tiers={['fast', 'standard', 'deep']}
          value="standard"
          onChange={onChange}
        />
      </div>,
    );

    const trigger = screen.getByRole('button', { name: '思考强度：标准' });
    fireEvent.click(trigger);
    expect(screen.getByRole('listbox', { name: '选择思考强度' })).toBeInTheDocument();

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
    expect(document.activeElement).toBe(trigger);

    fireEvent.click(trigger);
    expect(screen.getByRole('listbox')).toBeInTheDocument();
    fireEvent.pointerDown(screen.getByRole('button', { name: 'outside' }));
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
  });
});

describe('aiTimelineReducer reasoning deltas', () => {
  it('applies part.appended + part.delta + part.replaced on reasoning parts without polluting message.content', () => {
    let state = createAiTimelineState({ conversation_id: 'conv-1', snapshot_sequence: 0, messages: [] });
    state = applyAiTimelineEvent(
      state,
      makeTimelineEvent(1, 'message.created', {
        message: {
          id: 'msg-1',
          conversation_id: 'conv-1',
          role: 'assistant',
          content: '',
          content_type: 'parts',
          parts: [],
          run_id: 'run-1',
          status: 'running',
          metadata: {},
          created_at: '2026-12-04T00:00:00Z',
        },
      }),
    ).state;

    state = applyAiTimelineEvent(
      state,
      makeTimelineEvent(
        2,
        'part.appended',
        { part: { id: 'reasoning-1', type: 'reasoning', text: '第一步', status: 'thinking' } },
        { part_id: 'reasoning-1' },
      ),
    ).state;

    const deltaRes = applyAiTimelineEvent(
      state,
      makeTimelineEvent(3, 'part.delta', { delta: '：核对库存' }, { part_id: 'reasoning-1' }),
    );
    expect(deltaRes.needsReplay).toBe(false);
    expect(deltaRes.state.integrityError).toBeNull();
    state = deltaRes.state;

    state = applyAiTimelineEvent(
      state,
      makeTimelineEvent(
        4,
        'part.replaced',
        { part: { id: 'reasoning-1', type: 'reasoning', text: '第一步：核对库存', status: 'done', duration_ms: 1200 } },
        { part_id: 'reasoning-1' },
      ),
    ).state;

    state = applyAiTimelineEvent(
      state,
      makeTimelineEvent(
        5,
        'part.appended',
        { part: { id: 'text-1', type: 'text', text: '今晚建议做番茄炒蛋。' } },
        { part_id: 'text-1' },
      ),
    ).state;

    const messages = selectAiTimelineMessages(state);
    expect(messages).toHaveLength(1);
    expect(messages[0].content).toBe('今晚建议做番茄炒蛋。');
    expect(messages[0].parts[0]).toEqual({
      id: 'reasoning-1',
      type: 'reasoning',
      text: '第一步：核对库存',
      status: 'done',
      duration_ms: 1200,
    });
  });

  it('closes lingering thinking reasoning parts on run.terminal and renders non-running thinking part collapsed', () => {
    let state = createAiTimelineState({ conversation_id: 'conv-1', snapshot_sequence: 0, messages: [] });
    state = applyAiTimelineEvent(
      state,
      makeTimelineEvent(1, 'message.created', {
        message: {
          id: 'msg-cancelled',
          conversation_id: 'conv-1',
          role: 'assistant',
          content: '',
          content_type: 'parts',
          parts: [],
          run_id: 'run-cancelled',
          status: 'running',
          metadata: {},
          created_at: '2026-12-04T00:00:00Z',
        },
      }),
    ).state;
    state = applyAiTimelineEvent(
      state,
      makeTimelineEvent(
        2,
        'part.appended',
        { part: { id: 'r-open', type: 'reasoning', text: '被中止前的推理', status: 'thinking' } },
        { part_id: 'r-open', message_id: 'msg-cancelled' },
      ),
    ).state;
    state = applyAiTimelineEvent(
      state,
      makeTimelineEvent(3, 'run.terminal', { status: 'cancelled' }, { message_id: 'msg-cancelled' }),
    ).state;

    const [msg] = selectAiTimelineMessages(state);
    expect(msg.parts[0].status).toBe('done');

    render(
      <AiReasoningBlock
        partId="r-stale"
        text="遗留状态推理"
        status="thinking"
        isMessageRunning={false}
      />,
    );
    const toggle = screen.getByRole('button', { name: /思考过程/ });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('正在思考…')).not.toBeInTheDocument();
  });

  it('supports Arrow-key keyboard navigation inside listbox and auto-scroll key tracking for reasoning', () => {
    const onChange = vi.fn();
    render(
      <AiThinkingTierSelector
        tiers={['fast', 'standard', 'deep']}
        value="standard"
        onChange={onChange}
      />,
    );
    const trigger = screen.getByRole('button', { name: '思考强度：标准' });
    fireEvent.keyDown(trigger, { key: 'ArrowDown' });
    const stdOption = screen.getByRole('option', { name: /标准/ });
    const deepOption = screen.getByRole('option', { name: /深度思考/ });
    fireEvent.keyDown(stdOption, { key: 'ArrowDown' });
    expect(document.activeElement).toBe(deepOption);
    fireEvent.click(deepOption);
    expect(onChange).toHaveBeenCalledWith('deep');

    const msgBase: AiMessage = {
      id: 'm1',
      conversation_id: 'c1',
      role: 'assistant',
      content: '',
      content_type: 'parts',
      parts: [{ id: 'r1', type: 'reasoning', text: '第一步', status: 'thinking' }],
      status: 'running',
      metadata: {},
      created_at: '2026-12-04T00:00:00Z',
    };
    const key1 = aiThreadAutoScrollKey([msgBase]);
    const key2 = aiThreadAutoScrollKey([
      {
        ...msgBase,
        parts: [{ id: 'r1', type: 'reasoning', text: '第一步，继续补充更多推演细节', status: 'thinking' }],
      },
    ]);
    expect(key2).not.toBe(key1);
  });
});
