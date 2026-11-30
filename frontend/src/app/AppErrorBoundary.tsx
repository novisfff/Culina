import { Component, type ErrorInfo, type ReactNode } from 'react';
import { StateBlock } from '../components/ui-kit';

type AppErrorBoundaryProps = {
  children: ReactNode;
  scope?: 'root' | 'route';
  resetKey?: string;
};

type AppErrorBoundaryState = {
  error: Error | null;
};

function isChunkLoadFailure(error: Error | null): boolean {
  if (!error) return false;
  const text = `${error.name} ${error.message}`.toLowerCase();
  return (
    text.includes('chunkloaderror') ||
    text.includes('loading chunk') ||
    text.includes('failed to fetch dynamically imported module') ||
    text.includes('importing a module script failed')
  );
}

export class AppErrorBoundary extends Component<AppErrorBoundaryProps, AppErrorBoundaryState> {
  state: AppErrorBoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): AppErrorBoundaryState {
    return { error };
  }

  componentDidCatch(_error: Error, _info: ErrorInfo) {
    // Error UI provides explicit reload / retry recovery without white-screening.
  }

  componentDidUpdate(prevProps: AppErrorBoundaryProps) {
    if (this.state.error && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ error: null });
    }
  }

  private handleReset = () => {
    this.setState({ error: null });
  };

  private handleReload = () => {
    if (typeof window !== 'undefined') {
      window.location.reload();
    }
  };

  render() {
    const { error } = this.state;
    if (!error) {
      return this.props.children;
    }

    const chunkError = isChunkLoadFailure(error);
    const title = chunkError ? '页面版本已更新' : '页面暂时遇到一点问题';
    const description = chunkError
      ? '刚刚发布的页面资源需要重新加载，刷新后即可恢复正常使用。'
      : '请尝试重新加载当前页面；如果问题持续，请刷新整个应用。';

    return (
      <main className="app-error-boundary">
        <StateBlock
          status="error"
          title={title}
          description={description}
          actionLabel={this.props.scope === 'route' && !chunkError ? '重试当前页面' : '刷新页面'}
          onAction={this.props.scope === 'route' && !chunkError ? this.handleReset : this.handleReload}
        />
      </main>
    );
  }
}
