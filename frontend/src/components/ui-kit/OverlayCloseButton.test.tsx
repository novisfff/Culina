// @vitest-environment jsdom
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { act, createRef } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { OverlayCloseButton } from './OverlayCloseButton';
import { WorkspaceModal } from './WorkspaceOverlay';

describe('OverlayCloseButton foundation primitive', () => {
  let root: Root | null = null;
  let container: HTMLDivElement | null = null;
  const actEnv = globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean };
  const prevActEnv = actEnv.IS_REACT_ACT_ENVIRONMENT;

  beforeAll(() => {
    actEnv.IS_REACT_ACT_ENVIRONMENT = true;
  });

  afterAll(() => {
    actEnv.IS_REACT_ACT_ENVIRONMENT = prevActEnv;
  });

  afterEach(() => {
    if (root) {
      act(() => root?.unmount());
      root = null;
    }
    container?.remove();
    container = null;
  });

  function mount(node: JSX.Element) {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    act(() => {
      root?.render(node);
    });
    return container;
  }

  it('renders a two-layer button with default accessible label, ref forwarding, and SVG icon', () => {
    const buttonRef = createRef<HTMLButtonElement>();
    const onClick = vi.fn();
    const view = mount(
      <OverlayCloseButton
        ref={buttonRef}
        surface="dark"
        edgeAlign="header"
        className="custom-close"
        iconClassName="custom-cap"
        aria-label="关闭大图"
        onClick={onClick}
      />,
    );

    const button = view.querySelector<HTMLButtonElement>('button.ui-overlay-close-btn');
    expect(button).not.toBeNull();
    expect(buttonRef.current).toBe(button);
    expect(button?.type).toBe('button');
    expect(button?.getAttribute('aria-label')).toBe('关闭大图');
    expect(button?.className).toContain('is-dark');
    expect(button?.className).toContain('is-edge-header');
    expect(button?.className).toContain('custom-close');
    expect(button?.textContent).toBe('');

    const cap = button?.querySelector<HTMLSpanElement>('.ui-overlay-close-cap');
    expect(cap).not.toBeNull();
    expect(cap?.className).toContain('custom-cap');
    expect(cap?.getAttribute('aria-hidden')).toBe('true');
    expect(cap?.querySelector('svg')).not.toBeNull();

    act(() => button?.click());
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it('powers WorkspaceModal header close without rendering legacy visible text labels', () => {
    const onClose = vi.fn();
    const view = mount(
      <WorkspaceModal title="测试弹窗" closeLabel="关闭" onClose={onClose}>
        <p>内容</p>
      </WorkspaceModal>,
    );

    const button = view.querySelector<HTMLButtonElement>('.workspace-overlay-close');
    expect(button).not.toBeNull();
    expect(button?.className).toContain('ui-overlay-close-btn');
    expect(button?.className).toContain('is-light');
    expect(button?.className).toContain('is-edge-header');
    expect(button?.getAttribute('aria-label')).toBe('关闭');
    expect(button?.querySelector('.ui-overlay-close-cap.workspace-overlay-close-icon svg')).not.toBeNull();
    expect(button?.querySelector('.workspace-overlay-close-label')).toBeNull();
    expect(button?.textContent).toBe('');

    act(() => button?.click());
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('locks canonical 44px hit target + 36px/34px circular cap contract and guards against domain CSS drift', () => {
    const repoRoot = resolve(__dirname, '../../..');
    const uiKitCss = readFileSync(resolve(repoRoot, 'src/styles/00-ui-kit.css'), 'utf8');
    const compatCss = readFileSync(resolve(repoRoot, 'src/styles/compatibility-responsive.css'), 'utf8');
    const inventoryMobileCss = readFileSync(resolve(repoRoot, 'src/styles/inventory-responsive.css'), 'utf8');
    const mealMobileCss = readFileSync(resolve(repoRoot, 'src/styles/meal-responsive.css'), 'utf8');
    const mealLogCss = readFileSync(resolve(repoRoot, 'src/styles/08-meal-log.css'), 'utf8');
    const foodDetailCss = readFileSync(resolve(repoRoot, 'src/styles/06-food-detail-overlay.css'), 'utf8');
    const aiCss = readFileSync(resolve(repoRoot, 'src/styles/09-ai-workspace.css'), 'utf8');

    expect(uiKitCss).toMatch(/\.ui-overlay-close-btn\s*\{[\s\S]*?width:\s*var\(--tap-min\);[\s\S]*?height:\s*var\(--tap-min\);/);
    expect(uiKitCss).toMatch(/\.ui-overlay-close-cap\s*\{[\s\S]*?width:\s*36px;[\s\S]*?height:\s*36px;/);
    expect(compatCss).toMatch(/\.ui-overlay-close-btn\.is-light > \.ui-overlay-close-cap\s*\{[\s\S]*?width:\s*34px;[\s\S]*?height:\s*34px;/);
    expect(compatCss).not.toContain('.workspace-overlay-close-label');
    expect(compatCss).not.toContain('--home-sheet-close-width');

    // Domain sheets must not re-introduce divergent close button overrides.
    expect(inventoryMobileCss).not.toContain('.workspace-overlay-close');
    expect(mealMobileCss).not.toContain('.workspace-overlay-close');
    expect(mealLogCss).not.toContain('.meal-log-preview-modal .workspace-overlay-close');
    expect(foodDetailCss).not.toContain('.food-detail-drawer .workspace-overlay-close');
    expect(aiCss).not.toContain('.ai-recommendation-plan-modal > .workspace-overlay-head > .workspace-overlay-close');
  });

  it('is reused across standalone overlay shells outside WorkspaceOverlay', () => {
    const repoRoot = resolve(__dirname, '../../..');
    const consumers = [
      'src/components/ui-kit/WorkspaceOverlay.tsx',
      'src/components/ui-kit/DatePickerField.tsx',
      'src/features/eat/EatWorkspace.tsx',
      'src/features/search/GlobalSearchOverlay.tsx',
      'src/features/meals/MealLogEnrichment.tsx',
      'src/features/ai/workspace/AiComposerAttachments.tsx',
      'src/features/ai/timeline/AiMessageImageGrid.tsx',
      'src/components/recipes/RecipeStepImageLightbox.tsx',
      'src/components/ingredients/IngredientQuickDetailPopover.tsx',
      'src/features/ai/workspace/AiMobileChrome.tsx',
      'src/app/AppShell.tsx',
    ];

    for (const file of consumers) {
      const source = readFileSync(resolve(repoRoot, file), 'utf8');
      expect(source, `${file} should reuse OverlayCloseButton`).toContain('<OverlayCloseButton');
    }
  });
});
