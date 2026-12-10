import { useCallback, useReducer } from 'react';

export type FamilyModelSettingsSection =
  | 'overview'
  | 'providers'
  | 'capabilities'
  | 'search'
  | 'review';

export type FamilyModelSettingsMobileTaskEntry = {
  section: FamilyModelSettingsSection;
  capabilityKey: string | null;
};

export type FamilyModelSettingsOverlay =
  | { kind: 'provider'; profileId: string | null }
  | { kind: 'rotate-key'; profileId: string }
  | { kind: 'search-replacement' }
  | null;

export type FamilyModelSettingsBusyAction =
  | 'save'
  | 'autosave'
  | 'validate'
  | 'rotate'
  | 'test'
  | 'rebuild'
  | 'delete';

export type FamilyModelSettingsState = {
  section: FamilyModelSettingsSection;
  selectedProfileId: string | null;
  selectedCapabilityKey: string;
  mobileCapabilityKey: string | null;
  overlay: FamilyModelSettingsOverlay;
  dirty: boolean;
  busyAction: FamilyModelSettingsBusyAction | null;
  mobileTaskStack: FamilyModelSettingsMobileTaskEntry[];
};

export const initialFamilyModelSettingsState: FamilyModelSettingsState = {
  section: 'overview',
  selectedProfileId: null,
  selectedCapabilityKey: 'llm:primary',
  mobileCapabilityKey: null,
  overlay: null,
  dirty: false,
  busyAction: null,
  mobileTaskStack: [],
};

export type FamilyModelSettingsStateAction =
  | { type: 'select-section'; section: FamilyModelSettingsSection; capabilityKey?: string | null }
  | { type: 'select-profile'; profileId: string | null }
  | { type: 'select-capability'; capabilityKey: string }
  | { type: 'open-overlay'; overlay: Exclude<FamilyModelSettingsOverlay, null> }
  | { type: 'close-overlay' }
  | { type: 'mark-dirty'; dirty?: boolean }
  | { type: 'busy'; action: FamilyModelSettingsBusyAction }
  | { type: 'settled' }
  | { type: 'push-mobile-task'; section: FamilyModelSettingsSection; capabilityKey?: string | null }
  | { type: 'pop-mobile-task' }
  | { type: 'reset'; section?: FamilyModelSettingsSection };

function isBlocked(state: FamilyModelSettingsState): boolean {
  return state.busyAction !== null && state.busyAction !== 'autosave';
}

export function reduceFamilyModelSettingsState(
  state: FamilyModelSettingsState,
  action: FamilyModelSettingsStateAction,
): FamilyModelSettingsState {
  switch (action.type) {
    case 'select-section': {
      if (isBlocked(state)) return state;
      const nextCapabilityKey = action.capabilityKey ?? state.selectedCapabilityKey;
      const nextMobileCapabilityKey = action.section === 'capabilities'
        ? (action.capabilityKey ?? null)
        : null;
      if (
        state.section === action.section
        && state.selectedCapabilityKey === nextCapabilityKey
        && state.mobileCapabilityKey === nextMobileCapabilityKey
        && state.overlay === null
      ) {
        return state;
      }
      return {
        ...state,
        section: action.section,
        selectedCapabilityKey: nextCapabilityKey,
        mobileCapabilityKey: nextMobileCapabilityKey,
        overlay: null,
      };
    }
    case 'select-profile':
      return isBlocked(state) || state.selectedProfileId === action.profileId
        ? state
        : { ...state, selectedProfileId: action.profileId };
    case 'select-capability':
      return isBlocked(state) || state.selectedCapabilityKey === action.capabilityKey
        ? state
        : { ...state, selectedCapabilityKey: action.capabilityKey };
    case 'open-overlay':
      return isBlocked(state) ? state : { ...state, overlay: action.overlay };
    case 'close-overlay':
      return isBlocked(state) || state.overlay === null ? state : { ...state, overlay: null };
    case 'mark-dirty':
      return { ...state, dirty: action.dirty ?? true };
    case 'busy':
      return state.busyAction !== null ? state : { ...state, busyAction: action.action };
    case 'settled':
      return state.busyAction === null ? state : { ...state, busyAction: null };
    case 'push-mobile-task': {
      if (isBlocked(state)) return state;
      const nextMobileCapabilityKey = action.section === 'capabilities'
        ? (action.capabilityKey ?? null)
        : null;
      return {
        ...state,
        section: action.section,
        selectedCapabilityKey: action.capabilityKey ?? state.selectedCapabilityKey,
        mobileCapabilityKey: nextMobileCapabilityKey,
        mobileTaskStack: [
          ...state.mobileTaskStack,
          { section: state.section, capabilityKey: state.mobileCapabilityKey },
        ],
      };
    }
    case 'pop-mobile-task': {
      if (isBlocked(state) || state.mobileTaskStack.length === 0) return state;
      const previous = state.mobileTaskStack.at(-1) as FamilyModelSettingsMobileTaskEntry;
      return {
        ...state,
        section: previous.section,
        mobileCapabilityKey: previous.capabilityKey,
        mobileTaskStack: state.mobileTaskStack.slice(0, -1),
      };
    }
    case 'reset':
      return {
        ...initialFamilyModelSettingsState,
        section: action.section ?? initialFamilyModelSettingsState.section,
      };
    default: {
      const exhaustive: never = action;
      return exhaustive;
    }
  }
}

export function useFamilyModelSettingsState() {
  const [state, dispatch] = useReducer(reduceFamilyModelSettingsState, initialFamilyModelSettingsState);

  return {
    state,
    actions: {
      selectSection: useCallback((section: FamilyModelSettingsSection, capabilityKey?: string | null) => {
        dispatch({ type: 'select-section', section, capabilityKey });
      }, []),
      selectProfile: useCallback((profileId: string | null) => {
        dispatch({ type: 'select-profile', profileId });
      }, []),
      selectCapability: useCallback((capabilityKey: string) => {
        dispatch({ type: 'select-capability', capabilityKey });
      }, []),
      openOverlay: useCallback((overlay: Exclude<FamilyModelSettingsOverlay, null>) => {
        dispatch({ type: 'open-overlay', overlay });
      }, []),
      closeOverlay: useCallback(() => {
        dispatch({ type: 'close-overlay' });
      }, []),
      markDirty: useCallback((dirty = true) => {
        dispatch({ type: 'mark-dirty', dirty });
      }, []),
      begin: useCallback((action: FamilyModelSettingsBusyAction) => {
        dispatch({ type: 'busy', action });
      }, []),
      settle: useCallback(() => {
        dispatch({ type: 'settled' });
      }, []),
      pushMobileTask: useCallback((section: FamilyModelSettingsSection, capabilityKey?: string | null) => {
        dispatch({ type: 'push-mobile-task', section, capabilityKey });
      }, []),
      popMobileTask: useCallback(() => {
        dispatch({ type: 'pop-mobile-task' });
      }, []),
      reset: useCallback((section?: FamilyModelSettingsSection) => {
        dispatch({ type: 'reset', section });
      }, []),
    },
  };
}
