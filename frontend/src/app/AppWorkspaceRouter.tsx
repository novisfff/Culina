import type { AppNavigationState } from './appNavigationModel';
import { resolveWorkspaceRoute, type WorkspaceRoute } from './appRouteEntries';
import { Suspense, type ReactNode } from 'react';
import { PageLoadingState } from '../components/ui-kit';
import { AppErrorBoundary } from './AppErrorBoundary';

export function WorkspaceLoadingFallback() {
  return <PageLoadingState title="家庭厨房" description="页面内容正在加载，请稍候。" eyebrow="正在准备" />;
}

export function WorkspaceRouteBoundary({
  children,
  resetKey,
}: {
  children: ReactNode;
  resetKey?: string;
}) {
  return (
    <AppErrorBoundary scope="route" resetKey={resetKey}>
      <Suspense fallback={<WorkspaceLoadingFallback />}>{children}</Suspense>
    </AppErrorBoundary>
  );
}

export function AppWorkspaceRouter({
  navigationState,
  render,
  routes,
  children,
}: {
  navigationState: AppNavigationState;
  render?: (route: ReturnType<typeof resolveWorkspaceRoute>) => ReactNode;
  routes?: Partial<Record<WorkspaceRoute['workspace'], ReactNode>>;
  children?: ReactNode;
}) {
  const route = resolveWorkspaceRoute(navigationState);
  const content = render ? render(route) : routes?.[route.workspace] ?? children;
  return (
    <WorkspaceRouteBoundary key={route.workspace} resetKey={route.workspace}>
      {content}
    </WorkspaceRouteBoundary>
  );
}
