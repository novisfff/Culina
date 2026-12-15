import { Component, type ErrorInfo, type ReactNode } from 'react';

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

function RefreshGlyph() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M20 12a8 8 0 0 1-13.5 5.8" />
      <path d="M4 12A8 8 0 0 1 17.5 6.2" />
      <path d="M17 3v4h-4" />
      <path d="M7 21v-4h4" />
    </svg>
  );
}

function AlertGlyph() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <path d="M12 8v4.5" />
      <path d="M12 16h.01" />
    </svg>
  );
}

function ShieldCheckGlyph() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 3 19 6v5c0 4.5-2.8 8-7 10-4.2-2-7-5.5-7-10V6l7-3Z" />
      <path d="m9 12 2 2 4-5" />
    </svg>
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
    const isRouteScope = this.props.scope === 'route';
    const title = chunkError ? '页面版本已更新' : '页面暂时遇到一点问题';
    const description = chunkError
      ? '刚刚发布的页面资源需要重新加载，刷新后即可恢复正常使用。'
      : '请尝试重新加载当前页面；如果问题持续，请刷新整个应用。';
    const primaryLabel = isRouteScope && !chunkError ? '重试当前页面' : '刷新页面';
    const primaryAction = isRouteScope && !chunkError ? this.handleReset : this.handleReload;
    const toneClass = chunkError ? 'is-update' : 'is-error';

    return (
      <main className={`app-error-boundary ${isRouteScope ? 'is-route' : 'is-root'}`}>
        <section
          className={`app-error-boundary-card ${toneClass}`}
          role={chunkError ? 'status' : 'alert'}
          aria-live={chunkError ? 'polite' : 'assertive'}
        >
          <div className="app-error-boundary-icon" aria-hidden="true">
            {chunkError ? <RefreshGlyph /> : <AlertGlyph />}
          </div>

          <span className="app-error-boundary-tag">
            {chunkError ? '发现新版本' : '页面加载异常'}
          </span>

          <div className="app-error-boundary-copy">
            <h1>{title}</h1>
            <p>{description}</p>
          </div>

          <div className="app-error-boundary-actions">
            <button
              className="solid-button app-error-boundary-primary"
              type="button"
              onClick={primaryAction}
            >
              <RefreshGlyph />
              <span>{primaryLabel}</span>
            </button>
            {isRouteScope && !chunkError ? (
              <button
                className="ghost-button app-error-boundary-secondary"
                type="button"
                onClick={this.handleReload}
              >
                刷新整个应用
              </button>
            ) : null}
          </div>

          {chunkError ? (
            <div className="app-error-boundary-note">
              <ShieldCheckGlyph />
              <span>已保存的数据和登录状态不会丢失</span>
            </div>
          ) : null}
        </section>
      </main>
    );
  }
}
