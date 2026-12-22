import { describe, expect, it } from 'vitest';
import { computeFloatingMenuPosition } from './useFloatingMenuPosition';

describe('computeFloatingMenuPosition', () => {
  const baseViewport = {
    viewportWidth: 390,
    viewportHeight: 844,
    visualTop: 0,
    visualLeft: 0,
    visualWidth: 390,
    visualHeight: 844,
    maxHeight: 320,
    gap: 6,
    viewportInset: 12,
    align: 'start' as const,
    preferPlacement: 'bottom' as const,
  };

  it('opens below when there is sufficient room below the trigger', () => {
    const result = computeFloatingMenuPosition({
      ...baseViewport,
      anchorRect: { top: 200, bottom: 248, left: 20, right: 370, width: 350, height: 48 },
      menuScrollHeight: 200,
    });

    expect(result.anchorHidden).toBe(false);
    expect(result.placement).toBe('bottom');
    expect(result.style.position).toBe('fixed');
    expect(result.style.top).toBe(254);
    expect(result.style.left).toBe(20);
    expect(result.style.width).toBe(350);
    expect(result.style.maxHeight).toBeGreaterThanOrEqual(200);
  });

  it('flips upward when the trigger is near the bottom of a mobile viewport', () => {
    const result = computeFloatingMenuPosition({
      ...baseViewport,
      anchorRect: { top: 690, bottom: 738, left: 20, right: 370, width: 350, height: 48 },
      menuScrollHeight: 210,
    });

    expect(result.anchorHidden).toBe(false);
    expect(result.placement).toBe('top');
    expect(result.style.top).toBe('auto');
    expect(result.style.bottom).toBe(844 - (690 - 6));
    expect(Number(result.style.maxHeight)).toBeGreaterThanOrEqual(210);
  });

  it('flips upward and clamps height when mobile soft keyboard shrinks visualViewport', () => {
    const result = computeFloatingMenuPosition({
      ...baseViewport,
      visualHeight: 460,
      anchorRect: { top: 340, bottom: 388, left: 20, right: 370, width: 350, height: 48 },
      menuScrollHeight: 240,
    });

    expect(result.anchorHidden).toBe(false);
    expect(result.placement).toBe('top');
    expect(Number(result.style.maxHeight)).toBeLessThanOrEqual(322);
    expect(Number(result.style.maxHeight)).toBeGreaterThanOrEqual(120);
  });

  it('respects bottomInset for docked mobile bars without double-subtracting keyboard height', () => {
    const withDock = computeFloatingMenuPosition({
      ...baseViewport,
      bottomInset: 120,
      anchorRect: { top: 520, bottom: 568, left: 20, right: 370, width: 350, height: 48 },
      menuScrollHeight: 210,
    });
    expect(withDock.placement).toBe('top');
    expect(withDock.style.bottom).toBe(844 - (520 - 6));

    const withKeyboardAndDock = computeFloatingMenuPosition({
      ...baseViewport,
      visualHeight: 460,
      bottomInset: 120,
      anchorRect: { top: 200, bottom: 248, left: 20, right: 370, width: 350, height: 48 },
      menuScrollHeight: 160,
    });
    expect(withKeyboardAndDock.placement).toBe('bottom');
    expect(withKeyboardAndDock.style.top).toBe(254);
  });

  it('right-aligns narrow end-aligned triggers and clamps within viewport insets', () => {
    const result = computeFloatingMenuPosition({
      ...baseViewport,
      align: 'end',
      minWidth: 168,
      anchorRect: { top: 200, bottom: 244, left: 300, right: 376, width: 76, height: 44 },
      menuScrollHeight: 160,
    });

    expect(result.style.width).toBe(168);
    expect(result.style.left).toBe(376 - 168);
  });

  it('marks anchorHidden when trigger scrolls out of view while keeping zero-rect JSDOM safe', () => {
    const hidden = computeFloatingMenuPosition({
      ...baseViewport,
      anchorRect: { top: -80, bottom: -32, left: 20, right: 370, width: 350, height: 48 },
      menuScrollHeight: 200,
    });
    expect(hidden.anchorHidden).toBe(true);

    const jsdomFallback = computeFloatingMenuPosition({
      ...baseViewport,
      anchorRect: { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 },
      menuScrollHeight: 0,
    });
    expect(jsdomFallback.anchorHidden).toBe(false);
    expect(jsdomFallback.style.position).toBe('fixed');
  });

  it('keeps modal popovers below the trigger and above the footer instead of flipping over the modal header', () => {
    const result = computeFloatingMenuPosition({
      ...baseViewport,
      viewportWidth: 1440,
      viewportHeight: 900,
      visualWidth: 1440,
      visualHeight: 900,
      maxHeight: 260,
      topInset: 284,
      bottomInset: 279,
      anchorRect: { top: 348, bottom: 396, left: 400, right: 1040, width: 640, height: 48 },
      menuScrollHeight: 320,
    });

    expect(result.anchorHidden).toBe(false);
    expect(result.placement).toBe('bottom');
    expect(result.style.top).toBe(402);
    expect(Number(result.style.maxHeight)).toBeGreaterThanOrEqual(180);
    expect(Number(result.style.top) + Number(result.style.maxHeight)).toBeLessThanOrEqual(621);
  });
});
