import type {
  FamilyModelConfigDraft,
  FamilyModelCapabilityTestOverride,
  FamilyModelDraftValidation,
  FamilyModelPrices,
  FamilyModelProviderConnectionCheckResult,
  FamilyModelSearchReplacement,
  FamilyModelSettings,
} from '../../api/types/modelUsage';
import type { FamilyModelSettingsDraft } from './familyModelSettingsModel';
import type { FamilyModelSettingsOverview } from './familyModelSettingsOverviewModel';
import type { useFamilyModelSettingsActions } from './useFamilyModelSettingsActions';
import type {
  FamilyModelSettingsBusyAction,
  FamilyModelSettingsState,
  FamilyModelSettingsSection,
} from './useFamilyModelSettingsState';

export type FamilyModelSettingsMutationActions = ReturnType<typeof useFamilyModelSettingsActions>['actions'];

export type FamilyModelSettingsSurfaceProps = {
  overview: FamilyModelSettingsOverview;
  settings: FamilyModelSettings;
  serverDraft: FamilyModelConfigDraft;
  draft: FamilyModelSettingsDraft;
  prices: FamilyModelPrices | null;
  validation: FamilyModelDraftValidation | null;
  searchReplacement: FamilyModelSearchReplacement | null;
  state: FamilyModelSettingsState;
  actions: FamilyModelSettingsMutationActions;
  busyAction: FamilyModelSettingsBusyAction | null;
  errorMessage: string | null;
  stale: boolean;
  saveFailed?: boolean;
  onRetrySave?: () => void;
  replacementProfileId: string | null;
  onBack: () => void;
  onSelectSection: (section: FamilyModelSettingsSection, capabilityKey?: string | null) => void;
  onSelectProfile: (profileId: string | null) => void;
  onSelectCapability: (capabilityKey: string) => void;
  onPushMobileTask: (section: FamilyModelSettingsSection, capabilityKey?: string | null) => void;
  onPopMobileTask: () => void;
  onDraftChange: (draft: FamilyModelSettingsDraft) => void;
  onConfirmInitialSearchIndex: (draft: FamilyModelSettingsDraft) => Promise<void>;
  onDiscoverModels: (profileId: string) => Promise<FamilyModelProviderConnectionCheckResult>;
  onTestCapability: (
    capability: Parameters<FamilyModelSettingsMutationActions['testCapability']>[0],
    variantKey: string,
    confirmBillable: boolean,
    override?: FamilyModelCapabilityTestOverride,
  ) => Promise<Awaited<ReturnType<FamilyModelSettingsMutationActions['testCapability']>>>;
  onValidate: () => Promise<void>;
  onReplacementProfileIdChange: (profileId: string | null) => void;
};
