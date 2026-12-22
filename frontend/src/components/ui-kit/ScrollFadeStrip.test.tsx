// @vitest-environment jsdom
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { OptionChipGroup } from './OptionChipGroup';
import { computeHorizontalScrollFade, ScrollFadeStrip } from './ScrollFadeStrip';

function mockHorizontalMetrics(
  el: HTMLElement,
  metrics: { scrollLeft: number; scrollWidth: number; clientWidth: number },
) {
  Object.defineProperty(el, 'scrollLeft', { configurable: true, writable: true, value: metrics.scrollLeft });
  Object.defineProperty(el, 'scrollWidth', { configurable: true, value: metrics.scrollWidth });
  Object.defineProperty(el, 'clientWidth', { configurable: true, value: metrics.clientWidth });
}

describe('ScrollFadeStrip foundation primitive', () => {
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

  it('computes all 4 fade edge states accurately with tolerance', () => {
    expect(computeHorizontalScrollFade({ scrollLeft: 0, scrollWidth: 320, clientWidth: 320 })).toEqual({
      fadeLeft: false,
      fadeRight: false,
    });
    expect(computeHorizontalScrollFade({ scrollLeft: 0, scrollWidth: 322, clientWidth: 320 })).toEqual({
      fadeLeft: false,
      fadeRight: false,
    });
    expect(computeHorizontalScrollFade({ scrollLeft: 0, scrollWidth: 500, clientWidth: 320 })).toEqual({
      fadeLeft: false,
      fadeRight: true,
    });
    expect(computeHorizontalScrollFade({ scrollLeft: 90, scrollWidth: 500, clientWidth: 320 })).toEqual({
      fadeLeft: true,
      fadeRight: true,
    });
    expect(computeHorizontalScrollFade({ scrollLeft: 180, scrollWidth: 500, clientWidth: 320 })).toEqual({
      fadeLeft: true,
      fadeRight: false,
    });
  });

  it('updates data-fade-left and data-fade-right dynamically on scroll', () => {
    const view = mount(
      <ScrollFadeStrip edgeBleed scrollerClassName="custom-track" role="group" aria-label="横向筛选">
        <button type="button">全部</button>
        <button type="button">蔬菜</button>
        <button type="button">肉蛋</button>
      </ScrollFadeStrip>,
    );

    const shell = view.querySelector<HTMLDivElement>('.ui-scroll-fade-shell');
    const track = view.querySelector<HTMLDivElement>('.ui-scroll-fade-strip.custom-track');
    expect(shell?.className).toContain('is-edge-bleed');
    expect(track?.getAttribute('role')).toBe('group');
    expect(track?.getAttribute('aria-label')).toBe('横向筛选');

    mockHorizontalMetrics(track!, { scrollLeft: 0, scrollWidth: 500, clientWidth: 300 });
    act(() => {
      track?.dispatchEvent(new Event('scroll'));
    });
    expect(track?.dataset.fadeLeft).toBe('false');
    expect(track?.dataset.fadeRight).toBe('true');

    track!.scrollLeft = 80;
    act(() => {
      track?.dispatchEvent(new Event('scroll'));
    });
    expect(track?.dataset.fadeLeft).toBe('true');
    expect(track?.dataset.fadeRight).toBe('true');

    track!.scrollLeft = 200;
    act(() => {
      track?.dispatchEvent(new Event('scroll'));
    });
    expect(track?.dataset.fadeLeft).toBe('true');
    expect(track?.dataset.fadeRight).toBe('false');
  });

  it('supports scrollable mode with edgeBleed directly on OptionChipGroup', () => {
    const onChange = vi.fn();
    const view = mount(
      <OptionChipGroup
        ariaLabel="餐别筛选"
        value="all"
        scrollable
        edgeBleed
        className="mobile-log-filter-row"
        options={[
          { value: 'all', label: '全部' },
          { value: 'breakfast', label: '早餐' },
          { value: 'lunch', label: '午餐' },
        ]}
        onChange={onChange}
      />,
    );

    const shell = view.querySelector<HTMLDivElement>('.ui-scroll-fade-shell.is-edge-bleed');
    const radiogroup = view.querySelector<HTMLDivElement>('[role="radiogroup"].ui-option-chip-group.ui-scroll-fade-strip.mobile-log-filter-row');
    expect(shell).not.toBeNull();
    expect(radiogroup).not.toBeNull();
    expect(radiogroup?.dataset.fadeLeft).toBe('false');
    expect(radiogroup?.dataset.fadeRight).toBe('false');

    const lunchBtn = Array.from(view.querySelectorAll<HTMLButtonElement>('[role="radio"]')).find(
      (btn) => btn.textContent === '午餐',
    );
    act(() => lunchBtn?.click());
    expect(onChange).toHaveBeenCalledWith('lunch');
  });

  it('keeps transparent mask-image fade styles in ui-kit and removes mobile hard-clipping on AI welcome chips', () => {
    const repoRoot = resolve(__dirname, '../../..');
    const uiKitCss = readFileSync(resolve(repoRoot, 'src/styles/00-ui-kit.css'), 'utf8');
    const aiCss = readFileSync(resolve(repoRoot, 'src/styles/09-ai-workspace.css'), 'utf8');
    const mealMobileCss = readFileSync(resolve(repoRoot, 'src/styles/meal-responsive.css'), 'utf8');

    expect(uiKitCss).toContain('.ui-scroll-fade-strip[data-fade-left="false"][data-fade-right="true"]');
    expect(uiKitCss).toContain('.ui-scroll-fade-strip[data-fade-left="true"][data-fade-right="true"]');
    expect(uiKitCss).toContain('.ui-scroll-fade-strip[data-fade-left="true"][data-fade-right="false"]');
    expect(uiKitCss).toContain('mask-image: linear-gradient(');

    // AI welcome chips wrap cleanly on mobile instead of hard-clipping in a nowrap row.
    const mobileAiSection = aiCss.slice(aiCss.indexOf('.ai-suggestion-grid-card-body > span'));
    expect(mobileAiSection).toMatch(/\.ai-welcome-chips\s*\{[^}]*flex-wrap:\s*wrap;[^}]*justify-content:\s*center;/s);

    // Mobile meal filter pills size cleanly to fit 5 items while inheriting scrollable fade fallback.
    expect(mealMobileCss).toMatch(/\.mobile-log-filter-row \.ui-option-chip\s*\{[^}]*flex:\s*1 0 auto;/s);
  });
});
