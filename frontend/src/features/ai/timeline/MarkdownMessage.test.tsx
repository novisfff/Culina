import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import MarkdownMessage from './MarkdownMessage';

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

describe('MarkdownMessage streaming stability', () => {
  beforeEach(() => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });

  afterEach(() => {
    document.body.innerHTML = '';
  });

  it('preserves DOM element identity for settled prefix blocks while streaming appends new lines', async () => {
    const rendered = await mount(
      <MarkdownMessage
        text={'### 今晚菜单\n\n第一段稳定正文。\n\n- 番茄炒蛋\n- 清炒时蔬'}
        isStreaming
      />,
    );

    const headingBefore = rendered.container.querySelector('h3');
    const paragraphBefore = rendered.container.querySelector('p');
    const listBefore = rendered.container.querySelector('ul');
    expect(headingBefore?.textContent).toBe('今晚菜单');
    expect(paragraphBefore?.textContent).toBe('第一段稳定正文。');

    await rendered.rerender(
      <MarkdownMessage
        text={'### 今晚菜单\n\n第一段稳定正文。\n\n- 番茄炒蛋\n- 清炒时蔬\n- 紫菜蛋花汤'}
        isStreaming
      />,
    );

    const headingAfter = rendered.container.querySelector('h3');
    const paragraphAfter = rendered.container.querySelector('p');
    const listAfter = rendered.container.querySelector('ul');

    // Keys anchored on block startIndex prevent DOM node unmount/remount as lines grow.
    expect(headingAfter).toBe(headingBefore);
    expect(paragraphAfter).toBe(paragraphBefore);
    expect(listAfter).toBe(listBefore);
    expect(Array.from(listAfter?.querySelectorAll('li') ?? []).map((item) => item.textContent)).toEqual([
      '番茄炒蛋',
      '清炒时蔬',
      '紫菜蛋花汤',
    ]);

    await rendered.unmount();
  });

  it('stabilizes unclosed bold, inline code, strikethrough, and partial links across streaming steps', async () => {
    const rendered = await mount(
      <MarkdownMessage text={'建议准备 **番茄鸡蛋面'} isStreaming />,
    );
    expect(rendered.container.querySelector('strong')?.textContent).toBe('番茄鸡蛋面');
    expect(rendered.container.textContent).not.toContain('**');

    await rendered.rerender(
      <MarkdownMessage text={'建议准备 **番茄鸡蛋面**，搭配 `小火'} isStreaming />,
    );
    expect(rendered.container.querySelector('strong')?.textContent).toBe('番茄鸡蛋面');
    expect(rendered.container.querySelector('code')?.textContent).toBe('小火');

    await rendered.rerender(
      <MarkdownMessage text={'建议准备 **番茄鸡蛋面**，搭配 `小火` 和 ~~油腻'} isStreaming />,
    );
    expect(rendered.container.querySelector('del')?.textContent).toBe('油腻');

    await rendered.rerender(
      <MarkdownMessage
        text={'建议准备 **番茄鸡蛋面**，搭配 `小火` 和 ~~油腻~~ 以及 [查看做法](https://example.com/rec'}
        isStreaming
      />,
    );
    expect(rendered.container.textContent).toContain('查看做法');
    expect(rendered.container.textContent).not.toContain('https://example.com/rec');

    // Once streaming ends with complete syntax, normal link renders cleanly.
    await rendered.rerender(
      <MarkdownMessage
        text={'建议准备 **番茄鸡蛋面**，搭配 `小火` 和 ~~油腻~~ 以及 [查看做法](https://example.com/recipe)'}
        isStreaming={false}
      />,
    );
    expect(rendered.container.querySelector('a')?.getAttribute('href')).toBe('https://example.com/recipe');
    expect(rendered.container.querySelector('del')?.textContent).toBe('油腻');

    await rendered.unmount();
  });

  it('keeps unclosed fenced code block DOM node stable as lines stream in', async () => {
    const rendered = await mount(
      <MarkdownMessage
        text={'示例步骤：\n\n```json\n{"step": 1'}
        isStreaming
      />,
    );

    const codeContainerBefore = rendered.container.querySelector('.ai-code-block-container');
    expect(codeContainerBefore?.querySelector('code')?.textContent).toContain('"step": 1');

    await rendered.rerender(
      <MarkdownMessage
        text={'示例步骤：\n\n```json\n{"step": 1,\n "name": "切番茄"}\n```'}
        isStreaming={false}
      />,
    );

    const codeContainerAfter = rendered.container.querySelector('.ai-code-block-container');
    expect(codeContainerAfter).toBe(codeContainerBefore);
    expect(codeContainerAfter?.querySelector('code')?.textContent).toContain('"name": "切番茄"');

    await rendered.unmount();
  });

  it('handles streaming markdown table smoothly from partial header separator to complete table', async () => {
    const rendered = await mount(
      <MarkdownMessage
        text={'| 菜名 | 用时 |\n| ---'}
        isStreaming
      />,
    );

    // Partial separator line does not flicker raw "| ---" garbage text.
    expect(rendered.container.textContent).not.toContain('| ---');

    await rendered.rerender(
      <MarkdownMessage
        text={'| 菜名 | 用时 |\n| --- | --- |\n| 番茄炒蛋 | 10 分钟 |'}
        isStreaming
      />,
    );

    const tableBefore = rendered.container.querySelector('table');
    expect(tableBefore).not.toBeNull();
    expect(tableBefore?.querySelectorAll('tbody tr')).toHaveLength(1);

    await rendered.rerender(
      <MarkdownMessage
        text={'| 菜名 | 用时 |\n| --- | --- |\n| 番茄炒蛋 | 10 分钟 |\n| 清炒油麦菜 | 6 分钟 |'}
        isStreaming={false}
      />,
    );

    const tableAfter = rendered.container.querySelector('table');
    expect(tableAfter).toBe(tableBefore);
    expect(tableAfter?.querySelectorAll('tbody tr')).toHaveLength(2);

    await rendered.unmount();
  });

  it('does not hang on empty single-space list markers during streaming', async () => {
    const rendered = await mount(
      <MarkdownMessage
        text={'做法如下：\n1. \n   先切番茄\n- \n再打鸡蛋'}
        isStreaming
      />,
    );

    expect(rendered.container.textContent).toContain('做法如下：');
    expect(rendered.container.textContent).toContain('先切番茄');
    expect(rendered.container.textContent).toContain('再打鸡蛋');
    await rendered.unmount();
  });

  it('stabilizes the active rightmost streamed cell in a partial multi-column table row', async () => {
    const rendered = await mount(
      <MarkdownMessage
        text={'| 菜名 | 主料 | 用时 |\n| --- | --- | --- |\n| **番茄炒蛋'}
        isStreaming
      />,
    );

    const firstCell = rendered.container.querySelector('tbody tr td');
    expect(firstCell?.querySelector('strong')?.textContent).toBe('番茄炒蛋');
    expect(firstCell?.textContent).not.toContain('**');

    await rendered.rerender(
      <MarkdownMessage
        text={'| 菜名 | 主料 | 用时 |\n| --- | --- | --- |\n| **番茄炒蛋** | 番茄和 `鸡蛋'}
        isStreaming
      />,
    );
    const cells = rendered.container.querySelectorAll('tbody tr td');
    expect(cells[1]?.querySelector('code')?.textContent).toBe('鸡蛋');

    await rendered.unmount();
  });

  it('adds is-compact modifier class when compact prop is enabled for reasoning surfaces', async () => {
    const rendered = await mount(
      <MarkdownMessage text={'- **鸡蛋** 27 个\n- `米饭` 4 份'} compact />,
    );
    const root = rendered.container.querySelector('.ai-message-markdown');
    expect(root?.classList.contains('is-compact')).toBe(true);
    expect(root?.querySelectorAll('ul li')).toHaveLength(2);
    expect(root?.querySelector('strong')?.textContent).toBe('鸡蛋');
    expect(root?.querySelector('code')?.textContent).toBe('米饭');
    await rendered.unmount();
  });
});
