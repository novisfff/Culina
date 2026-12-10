import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type {
  FamilyModelBindingDraft,
  FamilyModelCapability,
  FamilyModelCapabilityTestOverride,
  FamilyModelProviderConnectionCheckResult,
  FamilyModelProviderProfile,
} from '../../api/types/modelUsage';
import {
  capabilityTestFingerprint,
  useCapabilityTestState,
  type CapabilityTestState,
} from './CapabilityTestState';
import { CapabilitySlotEditor, type ModelDiscoveryState } from './CapabilitySlotEditor';
import {
  formatBindingPriceChip,
  safeFamilyModelSettingsError,
  type FamilyModelSettingsDraft,
} from './familyModelSettingsModel';
import {
  familyModelSlotShortTitle,
  profileSupportsCapability,
} from './familyModelSettingsOptions';

export type CapabilityBindingEditorProps = {
  draft: FamilyModelSettingsDraft;
  profiles: FamilyModelProviderProfile[];
  busy: boolean;
  testBusy?: boolean;
  onDraftChange: (draft: FamilyModelSettingsDraft) => void;
  onDiscoverModels: (profileId: string) => Promise<FamilyModelProviderConnectionCheckResult>;
  onTestCapability: (
    capability: FamilyModelCapability,
    variantKey: string,
    confirmBillable: boolean,
    override?: FamilyModelCapabilityTestOverride,
  ) => Promise<unknown>;
  scope?: 'general' | 'search';
  embedded?: boolean;
  blockedTests?: readonly FamilyModelCapability[];
  onlyCapabilities?: readonly FamilyModelCapability[];
  isPhone?: boolean;
  selectedCapabilityKey?: string;
  mobileCapabilityKey?: string | null;
  onSelectCapability?: (capabilityKey: string) => void;
};

const GENERAL_SLOT_GROUPS: ReadonlyArray<{
  id: string;
  label: string;
  slotKeys: readonly string[];
}> = [
  { id: 'conversation', label: '对话助手', slotKeys: ['llm:primary', 'llm:fast'] },
  { id: 'image', label: '图片生成', slotKeys: ['image_generation:text', 'image_generation:reference'] },
  { id: 'voice', label: '语音交互', slotKeys: ['stt:default', 'tts:default'] },
];

function bindingKey(binding: Pick<FamilyModelBindingDraft, 'capability' | 'variant_key'>): string {
  return `${binding.capability}:${binding.variant_key}`;
}

function isActiveEmbedding(draft: FamilyModelSettingsDraft, binding: FamilyModelBindingDraft): boolean {
  return binding.capability === 'embedding'
    && binding.variant_key === 'search'
    && Boolean(draft.active_embedding_binding);
}

function getCapabilityIcon(capability: FamilyModelCapability) {
  switch (capability) {
    case 'llm':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M12 3l1.8 4.6L18.5 9.5l-4.7 1.9L12 16l-1.8-4.6L5.5 9.5l4.7-1.9L12 3Z" />
        </svg>
      );
    case 'image_generation':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <rect x="3" y="3" width="18" height="18" rx="3" />
          <circle cx="8.5" cy="8.5" r="1.5" />
          <path d="m21 15-5-5L5 21" />
        </svg>
      );
    case 'stt':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z" />
          <path d="M19 10v2a7 7 0 0 1-14 0v-2M12 19v3M8 22h8" />
        </svg>
      );
    case 'tts':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5" />
          <path d="M15.54 8.46a5 5 0 0 1 0 7.07M19.07 4.93a10 10 0 0 1 0 14.14" />
        </svg>
      );
    case 'embedding':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <circle cx="11" cy="11" r="7" />
          <path d="m16.5 16.5 4.5 4.5" />
          <path d="M8 11h6" />
        </svg>
      );
    case 'rerank':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <line x1="4" y1="6" x2="20" y2="6" />
          <line x1="4" y1="12" x2="14" y2="12" />
          <line x1="4" y1="18" x2="8" y2="18" />
        </svg>
      );
  }
}

function slotStatusTone(
  binding: FamilyModelBindingDraft,
  profiles: FamilyModelProviderProfile[],
): 'ready' | 'warning' | 'muted' {
  if (!binding.enabled) return 'muted';
  const profile = profiles.find((item) => item.id === binding.provider_profile_id);
  if (profile && profileSupportsCapability(profile, binding.capability) && binding.requested_model.trim()) {
    return 'ready';
  }
  return 'warning';
}

export function CapabilityBindingEditor(props: CapabilityBindingEditorProps) {
  const isSearchScope = props.scope === 'search';
  const allowedCapabilities = useMemo(
    () => (props.onlyCapabilities ? new Set(props.onlyCapabilities) : null),
    [props.onlyCapabilities],
  );
  const visibleBindings = useMemo(() => {
    const scopeCapabilities = isSearchScope
      ? new Set<FamilyModelCapability>(['embedding', 'rerank'])
      : new Set<FamilyModelCapability>(['llm', 'image_generation', 'stt', 'tts']);
    return props.draft.bindings
      .map((binding, index) => ({ binding, index, key: bindingKey(binding) }))
      .filter(({ binding }) => (
        scopeCapabilities.has(binding.capability)
        && (!allowedCapabilities || allowedCapabilities.has(binding.capability))
      ));
  }, [allowedCapabilities, isSearchScope, props.draft.bindings]);

  const [capabilityTests, setCapabilityTests] = useCapabilityTestState();
  const [internalSelectedKey, setInternalSelectedKey] = useState(() => {
    const first = visibleBindings.find(({ binding }) => binding.enabled) ?? visibleBindings[0];
    return first ? first.key : 'llm:primary';
  });
  const [modelDiscovery, setModelDiscovery] = useState<Record<string, ModelDiscoveryState>>({});
  const modelDiscoveryInFlight = useRef(new Set<string>());
  const testSequence = useRef(0);
  const [invalidFields, setInvalidFields] = useState<Record<string, boolean>>({});

  const activeKey = props.isPhone && !isSearchScope
    ? (props.mobileCapabilityKey ?? null)
    : (props.selectedCapabilityKey && visibleBindings.some((item) => item.key === props.selectedCapabilityKey)
      ? props.selectedCapabilityKey
      : visibleBindings.some((item) => item.key === internalSelectedKey)
        ? internalSelectedKey
        : visibleBindings[0]?.key ?? 'llm:primary');

  const discoverModels = useCallback(async (profileId: string) => {
    if (modelDiscoveryInFlight.current.has(profileId)) return;
    modelDiscoveryInFlight.current.add(profileId);
    setModelDiscovery((current) => ({
      ...current,
      [profileId]: { status: 'loading', models: current[profileId]?.models ?? [] },
    }));
    try {
      const result = await props.onDiscoverModels(profileId);
      setModelDiscovery((current) => ({
        ...current,
        [profileId]: {
          status: result.status === 'not_supported' ? 'not_supported' : 'ready',
          models: result.models,
        },
      }));
    } catch {
      setModelDiscovery((current) => ({
        ...current,
        [profileId]: { status: 'error', models: current[profileId]?.models ?? [] },
      }));
    } finally {
      modelDiscoveryInFlight.current.delete(profileId);
    }
  }, [props.onDiscoverModels]);

  const activeSlotEntries = useMemo(() => {
    if (isSearchScope) return visibleBindings;
    if (!activeKey) return [];
    const matched = visibleBindings.find((item) => item.key === activeKey);
    return matched ? [matched] : [];
  }, [activeKey, isSearchScope, visibleBindings]);

  useEffect(() => {
    for (const { binding } of activeSlotEntries) {
      const profileId = binding.provider_profile_id;
      if (!profileId || modelDiscovery[profileId]) continue;
      const supported = props.profiles.some((profile) => (
        profile.id === profileId && profileSupportsCapability(profile, binding.capability)
      ));
      if (supported) {
        void discoverModels(profileId);
      }
    }
  }, [activeSlotEntries, discoverModels, modelDiscovery, props.profiles]);

  function selectSlot(key: string) {
    setInvalidFields({});
    setInternalSelectedKey(key);
    props.onSelectCapability?.(key);
  }

  function replaceBinding(index: number, next: FamilyModelBindingDraft) {
    const bindings = props.draft.bindings.map((binding, candidateIndex) => candidateIndex === index ? next : binding);
    props.onDraftChange({ ...props.draft, bindings });
  }

  function patchBinding(index: number, binding: FamilyModelBindingDraft, patch: Partial<FamilyModelBindingDraft>) {
    let nextPatch: Partial<FamilyModelBindingDraft> = patch;
    if (binding.capability === 'llm') {
      const llmPatch = patch as Partial<Extract<FamilyModelBindingDraft, { capability: 'llm' }>>;
      const identityChanged = (
        ('provider_profile_id' in llmPatch && llmPatch.provider_profile_id !== binding.provider_profile_id)
        || ('requested_model' in llmPatch && llmPatch.requested_model !== binding.requested_model)
        || ('runtime_protocol' in llmPatch && llmPatch.runtime_protocol !== binding.runtime_protocol)
        || ('supports_reasoning_effort' in llmPatch && llmPatch.supports_reasoning_effort !== binding.supports_reasoning_effort)
      );
      if (identityChanged && !('reasoning_profile' in llmPatch)) {
        nextPatch = { ...llmPatch, reasoning_profile: null };
      }
    }
    replaceBinding(index, { ...binding, ...nextPatch } as FamilyModelBindingDraft);
  }

  async function runCapabilityTest(binding: FamilyModelBindingDraft) {
    const key = bindingKey(binding);
    const fingerprint = capabilityTestFingerprint(binding, props.profiles.find((profile) => profile.id === binding.provider_profile_id));
    const requestId = ++testSequence.current;
    setCapabilityTests((current) => ({
      ...current,
      [key]: { fingerprint, requestId, status: 'running', message: '正在等待模型响应。' },
    }));
    try {
      const embeddingOverride: FamilyModelCapabilityTestOverride | undefined = (
        binding.capability === 'embedding'
        && !isActiveEmbedding(props.draft, binding)
        && binding.provider_profile_id
        && binding.requested_model.trim()
      )
        ? {
          provider_profile_id: binding.provider_profile_id,
          requested_model: binding.requested_model.trim(),
          dimensions: binding.dimensions,
          send_dimensions: binding.send_dimensions ?? true,
        }
        : undefined;
      const result = embeddingOverride
        ? await props.onTestCapability(binding.capability, binding.variant_key, true, embeddingOverride)
        : await props.onTestCapability(binding.capability, binding.variant_key, true);
      const resultStatus = result && typeof result === 'object' && 'status' in result
        ? result.status
        : 'failed';
      const resultDetail = result && typeof result === 'object' && 'detail' in result
        && typeof result.detail === 'string'
        ? result.detail
        : null;
      const checkedAt = result && typeof result === 'object' && 'checked_at' in result
        && typeof result.checked_at === 'string' && Number.isFinite(Date.parse(result.checked_at))
        ? result.checked_at : new Date().toISOString();
      const detectedEmbeddingDimensions = result && typeof result === 'object'
        && 'detected_embedding_dimensions' in result
        && typeof result.detected_embedding_dimensions === 'number'
        && Number.isInteger(result.detected_embedding_dimensions)
        && result.detected_embedding_dimensions > 0
        ? result.detected_embedding_dimensions
        : undefined;
      const audioPreview = result && typeof result === 'object' && 'audio_preview_data_url' in result
        && typeof result.audio_preview_data_url === 'string' && result.audio_preview_data_url.length <= 710000
        && /^data:audio\/(mpeg|wav|ogg|flac|mp4);base64,[A-Za-z0-9+/=]+$/.test(result.audio_preview_data_url)
        ? result.audio_preview_data_url : undefined;
      const nextState: CapabilityTestState = resultStatus === 'succeeded'
        ? { fingerprint, requestId, status: 'succeeded', message: resultDetail || '测试成功，点击可再次测试。' }
        : resultStatus === 'blocked'
          ? { fingerprint, requestId, status: 'blocked', message: resultDetail || '测试被用量限制阻止，未请求模型。请检查模型用量限制后重试。' }
          : { fingerprint, requestId, status: 'failed', message: resultDetail || '服务未通过功能测试，请检查模型服务、模型和价格配置后重试。' };
      setCapabilityTests((current) => current[key]?.requestId === requestId ? {
        ...current,
        [key]: { ...nextState, checkedAt, audioPreview, detectedEmbeddingDimensions },
      } : current);
    } catch (reason) {
      setCapabilityTests((current) => current[key]?.requestId === requestId ? {
        ...current,
        [key]: { fingerprint, requestId, status: 'request-error', message: safeFamilyModelSettingsError(reason) },
      } : current);
    }
  }

  function renderSlotEditorFor(entry: { binding: FamilyModelBindingDraft; index: number; key: string }) {
    const { binding, index, key } = entry;
    const profile = props.profiles.find((item) => item.id === binding.provider_profile_id);
    const fingerprint = capabilityTestFingerprint(binding, profile);
    const capabilityTest = capabilityTests[key]?.fingerprint === fingerprint ? capabilityTests[key] : undefined;
    const testOutdated = Boolean(capabilityTests[key] && !capabilityTest);
    return (
      <CapabilitySlotEditor
        key={key}
        draft={props.draft}
        binding={binding}
        bindingIndex={index}
        profiles={props.profiles}
        busy={props.busy}
        testBusy={props.testBusy}
        scope={props.scope}
        embeddingLocked={isActiveEmbedding(props.draft, binding)}
        testBlocked={props.blockedTests?.includes(binding.capability) ?? false}
        invalidField={Boolean(invalidFields[key])}
        capabilityTest={capabilityTest}
        testOutdated={testOutdated}
        discoveryState={binding.provider_profile_id ? modelDiscovery[binding.provider_profile_id] : undefined}
        onPatchBinding={patchBinding}
        onDraftChange={props.onDraftChange}
        onDiscoverModels={(profileId) => { void discoverModels(profileId); }}
        onRunTest={(target) => { void runCapabilityTest(target); }}
        onValidityChange={(valid) => setInvalidFields((current) => ({ ...current, [key]: !valid }))}
      />
    );
  }

  // Embedded search surface: render search slot(s) directly as sibling cards.
  if (isSearchScope || props.embedded) {
    return (
      <div className="family-model-settings-search-slot-stack">
        {visibleBindings.map((entry) => renderSlotEditorFor(entry))}
      </div>
    );
  }

  // Mobile Level 2: clean grouped 6-slot list when no specific slot is open.
  if (props.isPhone && !activeKey) {
    return (
      <section className="family-model-settings-mobile-slot-groups" aria-label="模型功能槽位列表">
        {GENERAL_SLOT_GROUPS.map((group) => {
          const entries = group.slotKeys
            .map((slotKey) => visibleBindings.find((item) => item.key === slotKey))
            .filter((item): item is (typeof visibleBindings)[number] => Boolean(item));
          if (entries.length === 0) return null;
          return (
            <div key={group.id} className="family-model-settings-mobile-slot-group">
              <h2 className="family-model-settings-mobile-slot-group-label">{group.label}</h2>
              <div className="family-model-settings-mobile-slot-card">
                {entries.map(({ binding, key }) => {
                  const tone = slotStatusTone(binding, props.profiles);
                  const shortTitle = familyModelSlotShortTitle(binding.capability, binding.variant_key);
                  const priceChip = formatBindingPriceChip(binding, props.draft.price_rates);
                  return (
                    <button
                      key={key}
                      type="button"
                      className="family-model-settings-mobile-slot-row"
                      disabled={props.busy}
                      onClick={() => selectSlot(key)}
                    >
                      <span className={`family-model-settings-slot-row-icon tone-${binding.capability}`} aria-hidden="true">
                        {getCapabilityIcon(binding.capability)}
                      </span>
                      <span className="family-model-settings-mobile-slot-copy">
                        <span className="family-model-settings-mobile-slot-title-row">
                          <strong>{shortTitle}</strong>
                          <span className={`family-model-settings-slot-dot is-${tone}`} aria-hidden="true" />
                        </span>
                        <small>{binding.requested_model.trim() || (binding.enabled ? '待填写模型名称' : '未启用')}</small>
                      </span>
                      <span className="family-model-settings-mobile-slot-end">
                        <span className="family-model-settings-slot-price-chip">{priceChip}</span>
                        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                          <path d="m9 18 6-6-6-6" />
                        </svg>
                      </span>
                    </button>
                  );
                })}
              </div>
            </div>
          );
        })}
      </section>
    );
  }

  // Mobile Level 3: single focused slot detail editor.
  if (props.isPhone && activeKey) {
    const current = visibleBindings.find((item) => item.key === activeKey) ?? visibleBindings[0];
    return (
      <section className="family-model-settings-mobile-slot-detail" aria-label={current ? familyModelSlotShortTitle(current.binding.capability, current.binding.variant_key) : '功能设置'}>
        {current ? renderSlotEditorFor(current) : null}
      </section>
    );
  }

  // Desktop: Master-Detail 2-column capability workbench.
  const activeEntry = visibleBindings.find((item) => item.key === activeKey) ?? visibleBindings[0];

  return (
    <section className="family-model-settings-capability-workbench" aria-labelledby="family-model-capability-editor-title">
      <div className="family-model-settings-workbench-head">
        <div>
          <h2 id="family-model-capability-editor-title">功能设置</h2>
          <p>按槽位配置对话、图片与语音模型，并在每个模型下方直接维护单价；搜索设置位于「智能搜索」。</p>
        </div>
      </div>

      <div className="family-model-settings-master-detail">
        <aside className="family-model-settings-slot-sidebar" aria-label="能力槽位切换">
          {GENERAL_SLOT_GROUPS.map((group) => {
            const entries = group.slotKeys
              .map((slotKey) => visibleBindings.find((item) => item.key === slotKey))
              .filter((item): item is (typeof visibleBindings)[number] => Boolean(item));
            if (entries.length === 0) return null;
            return (
              <div key={group.id} className="family-model-settings-slot-group">
                <div className="family-model-settings-slot-group-title">{group.label}</div>
                <div className="family-model-settings-slot-group-list">
                  {entries.map(({ binding, key }) => {
                    const selected = activeEntry?.key === key;
                    const tone = slotStatusTone(binding, props.profiles);
                    const shortTitle = familyModelSlotShortTitle(binding.capability, binding.variant_key);
                    const priceChip = formatBindingPriceChip(binding, props.draft.price_rates);
                    return (
                      <button
                        key={key}
                        type="button"
                        className={`family-model-settings-slot-item ${selected ? 'is-active' : ''}`}
                        aria-current={selected ? 'true' : undefined}
                        onClick={() => selectSlot(key)}
                      >
                        <div className="family-model-settings-slot-item-top">
                          <span className="family-model-settings-slot-item-name">
                            <span className="family-model-settings-slot-item-icon" aria-hidden="true">
                              {getCapabilityIcon(binding.capability)}
                            </span>
                            <strong>{shortTitle}</strong>
                          </span>
                          <span className={`family-model-settings-slot-dot is-${tone}`} aria-hidden="true" />
                        </div>
                        <div className="family-model-settings-slot-item-meta">
                          <span className="family-model-settings-slot-model">
                            {binding.requested_model.trim() || (binding.enabled ? '待填模型' : '未启用')}
                          </span>
                          <span className="family-model-settings-slot-price-chip">{priceChip}</span>
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </aside>

        <div className="family-model-settings-slot-detail">
          {activeEntry ? renderSlotEditorFor(activeEntry) : null}
        </div>
      </div>
    </section>
  );
}
