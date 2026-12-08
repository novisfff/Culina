import { describe, expect, it } from 'vitest';
import { render } from '@testing-library/react';
import { AiMessagePartRenderer } from '../timeline/AiMessagePartRenderer';
import { AiWorkspaceShell } from './AiWorkspaceShell';

describe('AI workspace view boundaries', () => {
  it('renders an understandable fallback for an unknown message part', () => {
    const rendered = render(<AiMessagePartRenderer part={{ type: 'future_part', id: 'part-1' }} />);
    expect(rendered.getByText('这条内容暂时无法显示')).toBeTruthy();
  });

  it('does not render internal draft parts in the conversation transcript', () => {
    const rendered = render(<AiMessagePartRenderer part={{ type: 'draft', id: 'draft-part', draft: { id: 'draft-1' } }} />);
    expect(rendered.container.textContent).toBe('');
  });

  it('keeps shell errors outside the message content region', () => {
    const rendered = render(<AiWorkspaceShell error="会话加载失败"><div data-testid="thread">已有消息</div></AiWorkspaceShell>);
    expect(rendered.getByRole('alert')).toHaveTextContent('会话加载失败');
    expect(rendered.getByTestId('thread')).toHaveTextContent('已有消息');
    expect(rendered.container.querySelector('.ai-workspace-route-shell')).not.toBeNull();
  });
});
