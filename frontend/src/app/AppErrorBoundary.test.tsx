import { render, screen, fireEvent } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { AppErrorBoundary } from './AppErrorBoundary';
import { AppWorkspaceRouter } from './AppWorkspaceRouter';
import { initialNavigationState } from './appNavigationModel';

function ThrowingChild({ message }: { message: string }): JSX.Element {
  throw new Error(message);
}

describe('AppErrorBoundary', () => {
  it('renders a recoverable route error state instead of white-screening', () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    try {
      render(
        <AppErrorBoundary scope="route">
          <ThrowingChild message="unexpected render error" />
        </AppErrorBoundary>,
      );
      expect(screen.getByRole('alert')).toBeInTheDocument();
      expect(screen.getByText('页面暂时遇到一点问题')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: '重试当前页面' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: '刷新整个应用' })).toBeInTheDocument();
    } finally {
      spy.mockRestore();
    }
  });

  it('recognizes stale chunk failures and offers reload recovery', () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    try {
      render(
        <AppErrorBoundary scope="route">
          <ThrowingChild message="Failed to fetch dynamically imported module /assets/chunk.js" />
        </AppErrorBoundary>,
      );
      expect(screen.getByRole('status')).toHaveClass('is-update');
      expect(screen.getByText('发现新版本')).toBeInTheDocument();
      expect(screen.getByText('页面版本已更新')).toBeInTheDocument();
      expect(screen.getByText('已保存的数据和登录状态不会丢失')).toBeInTheDocument();
      const button = screen.getByRole('button', { name: '刷新页面' });
      expect(button).toBeInTheDocument();
      fireEvent.click(button);
    } finally {
      spy.mockRestore();
    }
  });

  it('resets route error boundary when switching workspaces and isolates family route errors', () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    try {
      const { rerender } = render(
        <AppWorkspaceRouter
          navigationState={{ ...initialNavigationState, primaryTab: 'ingredients' }}
          routes={{
            home: <div>首页内容正常</div>,
            ingredients: <ThrowingChild message="ingredients crashed" />,
            family: <ThrowingChild message="family crashed" />,
          }}
        />,
      );
      expect(screen.getByText('页面暂时遇到一点问题')).toBeInTheDocument();

      rerender(
        <AppWorkspaceRouter
          navigationState={{ ...initialNavigationState, primaryTab: 'home' }}
          routes={{
            home: <div>首页内容正常</div>,
            ingredients: <ThrowingChild message="ingredients crashed" />,
            family: <ThrowingChild message="family crashed" />,
          }}
        />,
      );
      expect(screen.getByText('首页内容正常')).toBeInTheDocument();

      rerender(
        <AppWorkspaceRouter
          navigationState={{ ...initialNavigationState, primaryTab: 'family' }}
          routes={{
            home: <div>首页内容正常</div>,
            ingredients: <ThrowingChild message="ingredients crashed" />,
            family: <ThrowingChild message="family crashed" />,
          }}
        />,
      );
      expect(screen.getByText('页面暂时遇到一点问题')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: '重试当前页面' })).toBeInTheDocument();
    } finally {
      spy.mockRestore();
    }
  });
});
