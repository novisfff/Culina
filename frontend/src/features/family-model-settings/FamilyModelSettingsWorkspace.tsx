import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { CapabilityTestProvider } from './CapabilityTestState';
import { PageLoadingState, StateBlock } from '../../components/ui-kit';
import type {
  FamilyModelBindingDraft,
  FamilyModelConfigDraft,
  FamilyModelCapabilityTestOverride,
  FamilyModelDraftValidation,
  UserRole,
} from '../../api/types/modelUsage';
import {
  createEmptyFamilyModelDraft,
  createFamilyModelSettingsDraft,
  normalizeFamilyModelPriceRates,
  rebindDraftProviderProfile,
  type FamilyModelSettingsDraft,
} from './familyModelSettingsModel';
import { deriveFamilyModelSettingsOverview } from './familyModelSettingsOverviewModel';
import type { FamilyModelProfileRebindOptions } from './familyModelSettingsViewTypes';
import { useFamilyModelSettingsActions } from './useFamilyModelSettingsActions';
import { useFamilyModelSettingsQueries } from './useFamilyModelSettingsQueries';
import { useFamilyModelSettingsState } from './useFamilyModelSettingsState';

const FamilyModelSettingsDesktopView = lazy(() => import('./FamilyModelSettingsDesktopView').then((module) => ({ default: module.FamilyModelSettingsDesktopView })));
const FamilyModelSettingsMobilePage = lazy(() => import('./FamilyModelSettingsMobilePage').then((module) => ({ default: module.FamilyModelSettingsMobilePage })));

export type FamilyModelSettingsWorkspaceProps = {
  familyId: string;
  role: UserRole;
  isPhoneViewport: boolean;
  onBack: () => void;
};

function localDraftFromServerDraft(source: FamilyModelConfigDraft | null): FamilyModelSettingsDraft {
  if (!source) return createEmptyFamilyModelDraft();
  if (source.payload.bindings.length > 0) {
    return createFamilyModelSettingsDraft(source.payload, source.draft_version_number);
  }

  // A newly bootstrapped family has a persisted empty server draft. The local
  // form still needs all controlled capability rows before its first save.
  const empty = createEmptyFamilyModelDraft();
  return {
    ...empty,
    base_config_revision_id: source.payload.base_config_revision_id,
    search_profile_id: source.payload.search_profile_id,
    price_rates: source.payload.price_rates.map((rate) => ({
      ...rate,
      reported_model_aliases: [...rate.reported_model_aliases],
    })),
    price_draft: source.payload.price_draft
      ? {
        ...source.payload.price_draft,
        rates: source.payload.price_draft.rates.map((rate) => ({
          ...rate,
          reported_model_aliases: [...rate.reported_model_aliases],
        })),
      }
      : null,
    change_note: source.payload.change_note,
    base_draft_version_number: source.draft_version_number,
  };
}

function isAtLeastAsRecent(
  candidate: FamilyModelConfigDraft,
  current: FamilyModelConfigDraft | null,
): boolean {
  return !current || candidate.draft_version_number >= current.draft_version_number;
}

/**
 * Connects family-scoped Owner queries and mutations to an independent
 * desktop/phone surface. It deliberately owns no editor JSX or API payload
 * construction; those responsibilities stay in view and model modules.
 */
function FamilyModelSettingsWorkspaceContent(props: FamilyModelSettingsWorkspaceProps) {
  const historyMarker = `family-model-settings:${props.familyId}`;
  const pendingHistoryExitRef = useRef(false);
  const [replacementProfileId, setReplacementProfileId] = useState<string | null>(null);
  const [dismissedReplacementProfileId, setDismissedReplacementProfileId] = useState<string | null>(null);
  const queries = useFamilyModelSettingsQueries({
    familyId: props.familyId,
    role: props.role,
    replacementProfileId,
  });
  const state = useFamilyModelSettingsState();
  const [serverDraft, setServerDraft] = useState<FamilyModelConfigDraft | null>(null);
  const [draft, setDraft] = useState<FamilyModelSettingsDraft>(() => createEmptyFamilyModelDraft());
  const [validation, setValidation] = useState<FamilyModelDraftValidation | null>(null);
  const draftRef = useRef(draft);
  const editVersionRef = useRef(0);
  const dirtyRef = useRef(false);
  const savingRef = useRef<Promise<FamilyModelConfigDraft> | null>(null);
  const [saveFailed, setSaveFailed] = useState(false);
  const failedAutoSaveDraftRef = useRef<FamilyModelSettingsDraft | null>(null);
  const refreshedSearchProfileRef = useRef<string | null>(null);

  useLayoutEffect(() => {
    const previousState = window.history.state;
    window.history.pushState(
      { ...(previousState && typeof previousState === 'object' ? previousState : {}), culinaWorkspaceGuard: historyMarker },
      '',
      window.location.href,
    );
    return () => {
      if (window.history.state?.culinaWorkspaceGuard === historyMarker) {
        window.history.replaceState(previousState, '', window.location.href);
      }
    };
  }, [historyMarker]);

  useEffect(() => {
    if (!queries.draft) return;
    setServerDraft((current) => isAtLeastAsRecent(queries.draft as FamilyModelConfigDraft, current)
      ? queries.draft
      : current);
  }, [queries.draft]);

  useEffect(() => {
    if (!serverDraft || state.state.dirty) return;
    draftRef.current = localDraftFromServerDraft(serverDraft);
    setDraft(draftRef.current);
  }, [serverDraft, state.state.dirty]);

  const mutationState = useFamilyModelSettingsActions({
    familyId: props.familyId,
    settings: queries.settings,
    draft: serverDraft,
    onBusy: state.actions.begin,
    onSettled: state.actions.settle,
  });
  const busyAction = mutationState.busyAction ?? state.state.busyAction;
  const busy = busyAction !== null;

  const setLocalDraft = useCallback((next: FamilyModelSettingsDraft) => {
    draftRef.current = {
      ...next,
      price_rates: normalizeFamilyModelPriceRates(next.bindings, next.price_rates),
    };
    editVersionRef.current += 1;
    dirtyRef.current = true;
    setDraft(draftRef.current);
    setValidation(null);
    state.actions.markDirty(true);
  }, [state.actions]);

  const persistDraftValue = useCallback(async (
    nextDraft: FamilyModelSettingsDraft,
    options: { confirmInitialSearchIndex?: boolean; background?: boolean } = {},
  ): Promise<FamilyModelConfigDraft> => {
    // The autosave effect and explicit actions share one in-flight receipt.
    if (savingRef.current) return savingRef.current;
    const editVersion = editVersionRef.current;
    const normalizedDraft = {
      ...nextDraft,
      price_rates: normalizeFamilyModelPriceRates(nextDraft.bindings, nextDraft.price_rates),
    };
    setSaveFailed(false);
    const request = mutationState.actions.saveDraft(normalizedDraft, options).then((saved) => {
      setServerDraft(saved);
      if (editVersionRef.current === editVersion) {
        draftRef.current = localDraftFromServerDraft(saved);
        dirtyRef.current = false;
        state.actions.markDirty(false);
      } else {
        // Keep edits made while the request was pending and rebase their next save.
        draftRef.current = {
          ...draftRef.current,
          base_draft_version_number: saved.draft_version_number,
          base_config_revision_id: saved.payload.base_config_revision_id,
        };
      }
      setDraft(draftRef.current);
      setValidation(null);
      failedAutoSaveDraftRef.current = null;
      return saved;
    }).catch((reason: unknown) => {
      setSaveFailed(true);
      throw reason;
    }).finally(() => {
      savingRef.current = null;
    });
    savingRef.current = request;
    return request;
  }, [mutationState.actions, state.actions]);

  const confirmInitialSearchIndex = useCallback(
    async (nextDraft: FamilyModelSettingsDraft) => {
      await persistDraftValue(nextDraft, { confirmInitialSearchIndex: true });
    },
    [persistDraftValue],
  );

  useEffect(() => {
    if (replacementProfileId || queries.currentReplacementQuery.data || !serverDraft?.payload.search_profile_id) return;
    setReplacementProfileId(serverDraft.payload.search_profile_id);
  }, [queries.currentReplacementQuery.data, replacementProfileId, serverDraft?.payload.search_profile_id]);

  useEffect(() => {
    const currentReplacement = queries.currentReplacementQuery.data;
    if (!currentReplacement || replacementProfileId === currentReplacement.profile_id) return;
    setReplacementProfileId(currentReplacement.profile_id);
  }, [queries.currentReplacementQuery.data, replacementProfileId]);

  const completedSearchProfileId = queries.searchReplacement?.status === 'active'
    ? queries.searchReplacement.profile_id
    : null;
  useEffect(() => {
    if (
      !completedSearchProfileId
      || queries.settings?.active_search_profile_id === completedSearchProfileId
      || refreshedSearchProfileRef.current === completedSearchProfileId
    ) return;
    refreshedSearchProfileRef.current = completedSearchProfileId;
    void Promise.all([
      queries.settingsQuery.refetch(),
      queries.draftQuery.refetch(),
      queries.pricesQuery.refetch(),
    ]).catch(() => {
      if (refreshedSearchProfileRef.current === completedSearchProfileId) {
        refreshedSearchProfileRef.current = null;
      }
    });
  }, [
    completedSearchProfileId,
    queries.draftQuery.refetch,
    queries.pricesQuery.refetch,
    queries.settings?.active_search_profile_id,
    queries.settingsQuery.refetch,
  ]);

  const persistDraft = useCallback(async () => {
    let saved = savingRef.current ? await savingRef.current : null;
    if (!saved || dirtyRef.current) saved = await persistDraftValue(draftRef.current);
    return saved;
  }, [persistDraftValue]);

  useEffect(() => {
    if (!state.state.dirty || busy || failedAutoSaveDraftRef.current === draft) return;
    const timer = window.setTimeout(() => {
      failedAutoSaveDraftRef.current = draft;
      void persistDraftValue(draft, { background: true }).catch(() => {
        // Keep the local value and wait for another edit or an explicit retry.
      });
    }, 650);
    return () => window.clearTimeout(timer);
  }, [busy, draft, persistDraftValue, state.state.dirty]);

  const rebindCreatedProfile = useCallback(async (
    fromProfileId: string,
    toProfileId: string,
    options?: FamilyModelProfileRebindOptions,
  ) => {
    let sourceDraft = draft;
    if (options?.refreshServerDraft) {
      const refreshed = await queries.draftQuery.refetch();
      if (refreshed.isError) throw refreshed.error;
      if (!refreshed.data) throw new Error('家庭模型草稿刷新后仍不可用。');
      setServerDraft((current) => isAtLeastAsRecent(refreshed.data, current) ? refreshed.data : current);
      sourceDraft = localDraftFromServerDraft(refreshed.data);
    }
    const nextDraft = rebindDraftProviderProfile(sourceDraft, fromProfileId, toProfileId);
    setDraft(nextDraft);
    await persistDraftValue(nextDraft);
  }, [draft, persistDraftValue, queries.draftQuery]);

  const validate = useCallback(async () => {
    const currentDraft = (state.state.dirty || savingRef.current) ? await persistDraft() : serverDraft;
    if (!currentDraft) return;
    const result = await mutationState.actions.validateDraft(currentDraft.draft_version_number);
    setValidation(result);
  }, [mutationState.actions, persistDraft, serverDraft, state.state.dirty]);

  const testCapability = useCallback(async (
    capability: Parameters<typeof mutationState.actions.testCapability>[0],
    variantKey: string,
    confirmBillable: boolean,
    override?: FamilyModelCapabilityTestOverride,
  ) => {
    const currentDraft = (state.state.dirty || savingRef.current) ? await persistDraft() : serverDraft;
    if (!currentDraft) throw new Error('家庭模型设置还没有加载完成，请稍后再试。');
    const result = await mutationState.actions.testCapability(
      capability,
      variantKey,
      confirmBillable,
      currentDraft.draft_version_number,
      override,
    );
    const nextVersion = typeof result.updated_draft_version_number === 'number'
      ? result.updated_draft_version_number
      : null;
    const detectedProfile = capability === 'llm' ? result.detected_reasoning_profile ?? null : null;
    if (nextVersion !== null) {
      const patchBindings = (bindings: FamilyModelBindingDraft[]): FamilyModelBindingDraft[] => (
        detectedProfile === null
          ? bindings
          : bindings.map((binding) => (
            binding.capability === 'llm' && binding.variant_key === variantKey
              ? { ...binding, reasoning_profile: detectedProfile }
              : binding
          ))
      );
      setServerDraft((current) => {
        if (!current) return current;
        return {
          ...current,
          draft_version_number: Math.max(current.draft_version_number, nextVersion),
          payload: {
            ...current.payload,
            bindings: patchBindings(current.payload.bindings),
          },
        };
      });
      const syncedLocalDraft: FamilyModelSettingsDraft = {
        ...draftRef.current,
        base_draft_version_number: Math.max(draftRef.current.base_draft_version_number, nextVersion),
        bindings: patchBindings(draftRef.current.bindings),
      };
      draftRef.current = syncedLocalDraft;
      setDraft(syncedLocalDraft);
    }
    return result;
  }, [mutationState.actions, persistDraft, serverDraft, state.state.dirty]);

  const exitWorkspace = useCallback(() => {
    if (pendingHistoryExitRef.current) return;
    if (window.history.state?.culinaWorkspaceGuard === historyMarker) {
      pendingHistoryExitRef.current = true;
      window.history.back();
      return;
    }
    props.onBack();
  }, [historyMarker, props.onBack]);

  const requestBack = useCallback(() => {
    if (busy && busyAction !== 'autosave') return;
    if (dirtyRef.current || savingRef.current) {
      void persistDraft().then(exitWorkspace).catch(() => {
        // Stay on the page so the visible error can guide recovery.
      });
      return;
    }
    exitWorkspace();
  }, [busy, busyAction, exitWorkspace, persistDraft]);

  useEffect(() => {
    const preserveWorkspaceHistory = () => {
      const currentState = window.history.state;
      window.history.pushState(
        { ...(currentState && typeof currentState === 'object' ? currentState : {}), culinaWorkspaceGuard: historyMarker },
        '',
        window.location.href,
      );
    };
    const handlePopState = () => {
      if (pendingHistoryExitRef.current) {
        pendingHistoryExitRef.current = false;
        props.onBack();
        return;
      }
      // If a child overlay popped back onto this workspace guard, stay in workspace.
      if (window.history.state?.culinaWorkspaceGuard === historyMarker) {
        return;
      }
      if (props.isPhoneViewport && state.state.mobileTaskStack.length > 0) {
        preserveWorkspaceHistory();
        state.actions.popMobileTask();
        return;
      }
      if (busy || state.state.dirty) preserveWorkspaceHistory();
      requestBack();
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      // Let the active dropdown or overlay consume Escape first.
      if (document.querySelector('[role="dialog"], [role="listbox"], [aria-haspopup][aria-expanded="true"]')) return;
      const target = event.target instanceof HTMLElement ? event.target : null;
      if (
        target
        && (
          target.tagName === 'INPUT'
          || target.tagName === 'TEXTAREA'
          || target.tagName === 'SELECT'
          || target.isContentEditable
        )
      ) {
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      if (props.isPhoneViewport && state.state.mobileTaskStack.length > 0) {
        state.actions.popMobileTask();
        return;
      }
      requestBack();
    };

    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      if (!dirtyRef.current && !savingRef.current) return;
      event.preventDefault();
      event.returnValue = '';
    };
    window.addEventListener('beforeunload', handleBeforeUnload);
    window.addEventListener('popstate', handlePopState);
    window.addEventListener('keydown', handleKeyDown, true);
    return () => {
      window.removeEventListener('beforeunload', handleBeforeUnload);
      window.removeEventListener('popstate', handlePopState);
      window.removeEventListener('keydown', handleKeyDown, true);
    };
  }, [busy, historyMarker, props.isPhoneViewport, props.onBack, requestBack, state.actions, state.state.dirty, state.state.mobileTaskStack.length]);

  if (!queries.isOwner) {
    return (
      <main className="family-model-settings-fallback" aria-labelledby="family-model-settings-fallback-title">
        <h1 id="family-model-settings-fallback-title">家庭 AI 服务</h1>
        <StateBlock
          status="empty"
          title="仅家庭主理人可以管理 AI 服务"
          description="如需调整服务、密钥、模型或价格，请联系家庭主理人。"
          actionLabel="返回家庭"
          onAction={requestBack}
        />
      </main>
    );
  }

  if (queries.error && (!queries.settings || !serverDraft)) {
    return (
      <main className="family-model-settings-fallback" aria-labelledby="family-model-settings-error-title">
        <h1 id="family-model-settings-error-title">家庭 AI 服务</h1>
        <StateBlock
          status="error"
          title="暂时无法加载家庭 AI 服务"
          description="请稍后重试，已保存的配置不会因此丢失。"
          actionLabel="重新加载"
          onAction={() => {
            void Promise.all([
              queries.settingsQuery.refetch(),
              queries.draftQuery.refetch(),
              queries.pricesQuery.refetch(),
            ]);
          }}
        />
      </main>
    );
  }

  if (queries.isInitialLoading || !queries.settings || !serverDraft) {
    return <PageLoadingState title="家庭 AI 服务" description="正在读取当前家庭设置。" className="family-model-settings-page-loading" />;
  }

  const surfaceProps = {
    overview: deriveFamilyModelSettingsOverview({ settings: queries.settings, draft, dirty: state.state.dirty }),
    settings: queries.settings,
    serverDraft,
    draft,
    prices: queries.prices,
    validation,
    searchReplacement: queries.searchReplacement?.profile_id === dismissedReplacementProfileId
      ? null
      : queries.searchReplacement,
    state: state.state,
    actions: mutationState.actions,
    busyAction,
    errorMessage: mutationState.errorMessage,
    stale: queries.stale,
    saveFailed,
    onRetrySave: () => { void persistDraft().catch(() => undefined); },
    replacementProfileId,
    onBack: requestBack,
    onSelectSection: state.actions.selectSection,
    onSelectProfile: state.actions.selectProfile,
    onRebindCreatedProfile: rebindCreatedProfile,
    onPushMobileTask: state.actions.pushMobileTask,
    onPopMobileTask: state.actions.popMobileTask,
    onDraftChange: setLocalDraft,
    onConfirmInitialSearchIndex: confirmInitialSearchIndex,
    onDiscoverModels: queries.discoverProviderModels,
    onTestCapability: testCapability,
    onValidate: validate,
    onReplacementProfileIdChange: (nextProfileId: string | null) => {
      if (nextProfileId) {
        setDismissedReplacementProfileId(null);
      } else if (replacementProfileId) {
        setDismissedReplacementProfileId(replacementProfileId);
      }
      setReplacementProfileId(nextProfileId);
    },
  };

  return (
    <Suspense fallback={<PageLoadingState title="家庭 AI 服务" description="正在加载设置界面。" eyebrow="正在准备" className="family-model-settings-page-loading" />}>
      {props.isPhoneViewport
        ? <FamilyModelSettingsMobilePage {...surfaceProps} />
        : <FamilyModelSettingsDesktopView {...surfaceProps} />}
    </Suspense>
  );
}

/**
 * A family change is a hard local-state boundary. Remounting the scoped
 * content prevents a previous family's draft, validation or retry secrets
 * from surviving long enough to combine with the next family's query data.
 */
export function FamilyModelSettingsWorkspace(props: FamilyModelSettingsWorkspaceProps) {
  return <CapabilityTestProvider key={props.familyId}><FamilyModelSettingsWorkspaceContent {...props} /></CapabilityTestProvider>;
}
