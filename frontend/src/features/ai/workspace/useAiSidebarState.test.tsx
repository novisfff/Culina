import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import { resolveInitialAiSidebarCollapsed, useAiSidebarState } from './useAiSidebarState';

describe('AI sidebar state', () => {
  beforeEach(() => {
    localStorage.clear();
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1440 });
  });

  it('persists desktop preference', () => {
    const { result } = renderHook(() => useAiSidebarState());
    act(() => result.current.toggleSidebar(true));
    expect(result.current.isSidebarCollapsed).toBe(true);
    expect(localStorage.getItem('ai_sidebar_collapsed')).toBe('true');
  });

  it('forces tablet sidebar closed without overwriting desktop preference', () => {
    localStorage.setItem('ai_sidebar_collapsed', 'false');
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1024 });
    expect(resolveInitialAiSidebarCollapsed()).toBe(true);
    const { result } = renderHook(() => useAiSidebarState());
    act(() => result.current.toggleSidebar(false));
    expect(localStorage.getItem('ai_sidebar_collapsed')).toBe('false');
  });

  it('auto-collapses across 1280px and 1023px viewport transitions without overwriting desktop preference', () => {
    localStorage.setItem('ai_sidebar_collapsed', 'false');
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1440 });
    const { result } = renderHook(() => useAiSidebarState());
    expect(result.current.isSidebarCollapsed).toBe(false);

    // Desktop (1440) -> compact desktop (1024): auto-collapses.
    act(() => {
      Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1024 });
      window.dispatchEvent(new Event('resize'));
    });
    expect(result.current.isSidebarCollapsed).toBe(true);
    expect(localStorage.getItem('ai_sidebar_collapsed')).toBe('false');

    // Expand inline at 1024, then rotate/resize to 768 (tablet overlay): must re-collapse cleanly.
    act(() => result.current.toggleSidebar(false));
    expect(result.current.isSidebarCollapsed).toBe(false);
    act(() => {
      Object.defineProperty(window, 'innerWidth', { configurable: true, value: 768 });
      window.dispatchEvent(new Event('resize'));
    });
    expect(result.current.isSidebarCollapsed).toBe(true);
    expect(localStorage.getItem('ai_sidebar_collapsed')).toBe('false');

    // Open overlay drawer at 768, then rotate/resize to 1024 (compact desktop): must re-collapse cleanly.
    act(() => result.current.toggleSidebar(false));
    expect(result.current.isSidebarCollapsed).toBe(false);
    act(() => {
      Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1024 });
      window.dispatchEvent(new Event('resize'));
    });
    expect(result.current.isSidebarCollapsed).toBe(true);
    expect(localStorage.getItem('ai_sidebar_collapsed')).toBe('false');

    // Return to wide desktop (1440): restores persisted desktop preference.
    act(() => {
      Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1440 });
      window.dispatchEvent(new Event('resize'));
    });
    expect(result.current.isSidebarCollapsed).toBe(false);
  });
});
