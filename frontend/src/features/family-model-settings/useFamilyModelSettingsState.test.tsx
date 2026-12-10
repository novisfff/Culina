import { act, renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import {
  initialFamilyModelSettingsState,
  reduceFamilyModelSettingsState,
  useFamilyModelSettingsState,
} from './useFamilyModelSettingsState';

describe('useFamilyModelSettingsState', () => {
  it('blocks close and section changes while a sensitive mutation is pending', () => {
    const readyState = {
      ...initialFamilyModelSettingsState,
      overlay: { kind: 'rotate-key', profileId: 'profile-1' } as const,
    };
    const state = reduceFamilyModelSettingsState(readyState, { type: 'busy', action: 'rotate' });

    expect(reduceFamilyModelSettingsState(state, { type: 'close-overlay' })).toBe(state);
    expect(reduceFamilyModelSettingsState(state, { type: 'select-section', section: 'capabilities' })).toBe(state);
  });

  it('keeps sensitive editor state in React only rather than browser storage', () => {
    const storageSpy = vi.spyOn(Storage.prototype, 'setItem');
    const { result } = renderHook(() => useFamilyModelSettingsState());

    act(() => {
      result.current.actions.markDirty();
      result.current.actions.openOverlay({ kind: 'provider', profileId: null });
      result.current.actions.selectSection('capabilities', 'llm:fast');
    });

    expect(result.current.state.dirty).toBe(true);
    expect(result.current.state.selectedCapabilityKey).toBe('llm:fast');
    expect(storageSpy).not.toHaveBeenCalled();
    storageSpy.mockRestore();
  });

  it('supports 3-level mobile drill-down from overview to capability list to single slot and pops cleanly', () => {
    let state = initialFamilyModelSettingsState;
    state = reduceFamilyModelSettingsState(state, { type: 'push-mobile-task', section: 'capabilities' });
    expect(state.section).toBe('capabilities');
    expect(state.mobileCapabilityKey).toBeNull();
    expect(state.mobileTaskStack).toEqual([{ section: 'overview', capabilityKey: null }]);

    state = reduceFamilyModelSettingsState(state, {
      type: 'push-mobile-task',
      section: 'capabilities',
      capabilityKey: 'tts:default',
    });
    expect(state.section).toBe('capabilities');
    expect(state.mobileCapabilityKey).toBe('tts:default');
    expect(state.selectedCapabilityKey).toBe('tts:default');
    expect(state.mobileTaskStack).toHaveLength(2);

    state = reduceFamilyModelSettingsState(state, { type: 'pop-mobile-task' });
    expect(state.section).toBe('capabilities');
    expect(state.mobileCapabilityKey).toBeNull();

    state = reduceFamilyModelSettingsState(state, { type: 'pop-mobile-task' });
    expect(state.section).toBe('overview');
    expect(state.mobileTaskStack).toEqual([]);
  });
});
