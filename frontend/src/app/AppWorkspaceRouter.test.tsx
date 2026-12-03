import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { AppWorkspaceRouter } from './AppWorkspaceRouter';
import { resolveWorkspaceRoute } from './appRouteEntries';
import { initialNavigationState } from './appNavigationModel';

describe('AppWorkspaceRouter route contract', () => {
  it('owns the shared workspace loading fallback in the app composition layer', () => {
    const appSource = readFileSync(resolve(__dirname, '../App.tsx'), 'utf8');
    const routerSource = readFileSync(resolve(__dirname, './AppWorkspaceRouter.tsx'), 'utf8');
    const entriesSource = readFileSync(resolve(__dirname, './AppWorkspaceEntries.ts'), 'utf8');
    expect(appSource).not.toContain('function WorkspaceLoadingFallback');
    expect(appSource).not.toContain('fallback={<WorkspaceLoadingFallback />');
    expect(appSource).not.toContain('<AiWorkspace');
    expect(appSource).not.toContain('<FoodWorkspace');
    expect(appSource).not.toContain('<IngredientWorkspace');
    expect(appSource).not.toContain('<HomeDashboard');
    expect(appSource).not.toContain('<EatWorkspace');
    expect(appSource).not.toContain('<MealLogWorkspace');
    expect(appSource).not.toContain('<AppFamilyWorkspace\n');
    expect(routerSource).toContain('WorkspaceLoadingFallback');
    expect(routerSource).toContain('WorkspaceRouteBoundary');
    expect(appSource).not.toContain("import('./features/eat/EatWorkspace')");
    expect(appSource).not.toContain("import('./components/ingredients/IngredientWorkspace')");
    expect(entriesSource).toContain('AppAiWorkspace');
    expect(entriesSource).toContain('AppIngredientWorkspace');
  });

  it('selects one route for each primary workspace', () => {
    for (const workspace of ['home', 'eat', 'ingredients', 'ai', 'family'] as const) {
      const state = { ...initialNavigationState, primaryTab: workspace };
      expect(resolveWorkspaceRoute(state).workspace).toBe(workspace);
    }
  });

  it('uses lazy route rendering in AppWorkspaceRouteComposition without untyped route bags', () => {
    const routerSource = readFileSync(resolve(__dirname, './AppWorkspaceRouter.tsx'), 'utf8');
    const compositionSource = readFileSync(resolve(__dirname, './AppWorkspaceRouteComposition.tsx'), 'utf8');
    expect(routerSource).toContain('routes?: Partial<Record<WorkspaceRoute[\'workspace\'], ReactNode>>');
    expect(routerSource).toContain('render ? render(route) : routes?.[route.workspace]');
    expect(compositionSource).toContain('<AppWorkspaceRouter');
    expect(compositionSource).toContain('render={(route) =>');
    expect(compositionSource).not.toContain('context: any');
  });

  it('invokes render lazily for the active workspace only', () => {
    const renderSpy = vi.fn((route: ReturnType<typeof resolveWorkspaceRoute>) => (
      <div data-testid="active-workspace">{route.workspace}</div>
    ));
    const { rerender } = render(
      <AppWorkspaceRouter
        navigationState={{ ...initialNavigationState, primaryTab: 'home' }}
        render={renderSpy}
      />,
    );
    expect(screen.getByTestId('active-workspace')).toHaveTextContent('home');
    expect(renderSpy).toHaveBeenCalledTimes(1);

    rerender(
      <AppWorkspaceRouter
        navigationState={{ ...initialNavigationState, primaryTab: 'eat' }}
        render={renderSpy}
      />,
    );
    expect(screen.getByTestId('active-workspace')).toHaveTextContent('eat');
    expect(renderSpy).toHaveBeenCalledTimes(2);
  });
});
