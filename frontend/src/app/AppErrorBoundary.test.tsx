import { render, screen, fireEvent } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { AppErrorBoundary } from './AppErrorBoundary';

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
      expect(screen.getByText('页面版本已更新')).toBeInTheDocument();
      const button = screen.getByRole('button', { name: '刷新页面' });
      expect(button).toBeInTheDocument();
      fireEvent.click(button);
    } finally {
      spy.mockRestore();
    }
  });
});
