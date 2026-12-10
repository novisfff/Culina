import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { PropsWithChildren } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { familyModelSettingsApi } from '../../api/familyModelSettingsApi';
import type { FamilyModelConfigDraft, FamilyModelPrices, FamilyModelSettings } from '../../api/types';
import { FamilyModelSettingsWorkspace } from './FamilyModelSettingsWorkspace';
import { createEmptyFamilyModelDraft } from './familyModelSettingsModel';

vi.mock('../../api/familyModelSettingsApi', () => ({
  familyModelSettingsApi: {
    getSettings: vi.fn(),
    getDraft: vi.fn(),
    getPrices: vi.fn(),
    getCurrentSearchReplacement: vi.fn(),
    getSearchReplacement: vi.fn(),
    saveDraft: vi.fn(),
    validateDraft: vi.fn(),
    createProviderProfile: vi.fn(),
    patchProviderProfile: vi.fn(),
    rotateProviderProfileKey: vi.fn(),
    checkProviderConnection: vi.fn(),
    discoverProviderModels: vi.fn(),
    testCapability: vi.fn(),
    previewSearchReplacement: vi.fn(),
    createSearchReplacement: vi.fn(),
    retrySearchReplacement: vi.fn(),
    cancelSearchReplacement: vi.fn(),
  },
}));

const settings: FamilyModelSettings = {
  version_number: 1,
  active_config_revision_id: null,
  active_price_version_id: null,
  active_search_profile_id: null,
  provider_profiles: [],
  updated_at: '2026-08-19T10:00:00Z',
};

const draft: FamilyModelConfigDraft = {
  base_config_revision_id: null,
  draft_version_number: 0,
  payload: {
    base_config_revision_id: null,
    search_profile_id: null,
    bindings: [],
    price_rates: [],
    price_draft: null,
    change_note: '',
  },
  validation_status: 'unknown',
  validation_errors: [],
  updated_at: null,
};

const prices: FamilyModelPrices = {
  active_config_revision_id: null,
  active_price_version_id: null,
  current_rates: [],
  history: [],
  draft: null,
};

function wrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: PropsWithChildren) => <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
}

describe('FamilyModelSettingsWorkspace', () => {
  beforeEach(() => {
    vi.mocked(familyModelSettingsApi.getSettings).mockReset();
    vi.mocked(familyModelSettingsApi.getDraft).mockReset();
    vi.mocked(familyModelSettingsApi.getPrices).mockReset();
    vi.mocked(familyModelSettingsApi.getCurrentSearchReplacement).mockReset();
    vi.mocked(familyModelSettingsApi.saveDraft).mockReset();
    vi.mocked(familyModelSettingsApi.createProviderProfile).mockReset();
    vi.mocked(familyModelSettingsApi.testCapability).mockReset();
    vi.mocked(familyModelSettingsApi.discoverProviderModels).mockReset();
    vi.mocked(familyModelSettingsApi.getSettings).mockResolvedValue(settings);
    vi.mocked(familyModelSettingsApi.getDraft).mockResolvedValue(draft);
    vi.mocked(familyModelSettingsApi.getPrices).mockResolvedValue(prices);
    vi.mocked(familyModelSettingsApi.getCurrentSearchReplacement).mockResolvedValue(null);
  });

  function setupConfiguredWorkspace() {
    const local = createEmptyFamilyModelDraft();
    const binding = local.bindings.find((item) => item.capability === 'llm' && item.variant_key === 'primary')!;
    binding.enabled = true;
    binding.provider_profile_id = 'profile-a';
    binding.requested_model = 'model-v1';
    const configured: FamilyModelConfigDraft = { ...draft, draft_version_number: 4, payload: local };
    vi.mocked(familyModelSettingsApi.getDraft).mockResolvedValue(configured);
    vi.mocked(familyModelSettingsApi.getSettings).mockResolvedValue({
      ...settings,
      provider_profiles: [{
        id: 'profile-a', display_name: '家庭主服务', adapter_kind: 'openai_compatible_http',
        auth_mode: 'api_key', api_base_url: 'https://provider.example/v1', websocket_base_url: null,
        options: {}, status: 'active', archived: false, version_number: 1, profile_version_number: 1,
        credential: { configured: true, version_number: 1, updated_at: null },
        created_at: '', updated_at: '',
      }],
    });
    vi.mocked(familyModelSettingsApi.discoverProviderModels).mockResolvedValue({
      status: 'reachable', detail: null, checked_at: '', latency_ms: 1,
      profile_version_number: 1, models: ['model-v1', 'model-v2'],
    });
    return configured;
  }

  it('preserves newer input during an autosave and saves it against the returned version', async () => {
    const configured = setupConfiguredWorkspace();
    let finishFirst!: (value: FamilyModelConfigDraft) => void;
    vi.mocked(familyModelSettingsApi.saveDraft)
      .mockImplementationOnce(() => new Promise((resolve) => { finishFirst = resolve; }))
      .mockImplementationOnce(async (payload) => ({ ...configured, draft_version_number: 6, payload }));
    const user = userEvent.setup();
    render(<FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport={false} onBack={() => undefined} />, { wrapper: wrapper() });
    await user.click(await screen.findByRole('button', { name: /功能设置/ }));
    const input = await screen.findByRole('combobox', { name: '模型名称' });
    fireEvent.change(input, { target: { value: 'model-v2' } });
    await waitFor(() => expect(familyModelSettingsApi.saveDraft).toHaveBeenCalledTimes(1));
    expect(input).toBeEnabled();
    expect(screen.getByRole('button', { name: /配置检查/ })).toBeEnabled();
    fireEvent.change(input, { target: { value: 'model-v3' } });
    await act(async () => finishFirst({ ...configured, draft_version_number: 5, payload: vi.mocked(familyModelSettingsApi.saveDraft).mock.calls[0][0] }));
    expect(input).toHaveValue('model-v3');
    await waitFor(() => expect(familyModelSettingsApi.saveDraft).toHaveBeenCalledTimes(2));
    expect(vi.mocked(familyModelSettingsApi.saveDraft).mock.calls[1][0]).toMatchObject({
      base_draft_version_number: 5, bindings: expect.arrayContaining([expect.objectContaining({ requested_model: 'model-v3' })]),
    });
  });

  it('retries a failed autosave without another edit', async () => {
    const configured = setupConfiguredWorkspace();
    vi.mocked(familyModelSettingsApi.saveDraft)
      .mockRejectedValueOnce(new Error('network unavailable'))
      .mockImplementationOnce(async (payload) => ({ ...configured, draft_version_number: 5, payload }));
    const user = userEvent.setup();
    render(<FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport={false} onBack={() => undefined} />, { wrapper: wrapper() });
    await user.click(await screen.findByRole('button', { name: /功能设置/ }));
    fireEvent.change(await screen.findByRole('combobox', { name: '模型名称' }), { target: { value: 'model-v2' } });
    await user.click(await screen.findByRole('button', { name: '重试保存' }));
    await waitFor(() => expect(familyModelSettingsApi.saveDraft).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole('button', { name: '重试保存' })).not.toBeInTheDocument();
  });

  it('keeps a capability test result when leaving and reopening the section', async () => {
    setupConfiguredWorkspace();
    vi.mocked(familyModelSettingsApi.testCapability).mockResolvedValue({ status: 'succeeded' } as Awaited<ReturnType<typeof familyModelSettingsApi.testCapability>>);
    const user = userEvent.setup();
    render(<FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport={false} onBack={() => undefined} />, { wrapper: wrapper() });
    await user.click(await screen.findByRole('button', { name: /功能设置/ }));
    await user.click(await screen.findByRole('button', { name: '测试功能' }));
    await screen.findByRole('button', { name: '测试成功' });
    await user.click(screen.getByRole('button', { name: /配置检查/ }));
    await user.click(screen.getByRole('button', { name: /功能设置/ }));
    expect(await screen.findByText('测试通过')).toBeVisible();
    expect(familyModelSettingsApi.testCapability).toHaveBeenCalledTimes(1);
  });

  it('closes an open model list with Escape without leaving the workspace', async () => {
    setupConfiguredWorkspace();
    const onBack = vi.fn();
    const user = userEvent.setup();
    render(<FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport={false} onBack={onBack} />, { wrapper: wrapper() });
    await user.click(await screen.findByRole('button', { name: /功能设置/ }));
    await user.click(await screen.findByRole('combobox', { name: '模型名称' }));
    expect(screen.getByRole('listbox')).toBeVisible();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
    expect(onBack).not.toHaveBeenCalled();
    expect(window.history.state?.culinaWorkspaceGuard).toBe('family-model-settings:family-a');
  });

  it('automatically saves capability changes without a publish action', async () => {
    const user = userEvent.setup();
    const profile = {
      id: 'profile-draft-test',
      display_name: '家庭主服务',
      adapter_kind: 'openai_compatible_http' as const,
      auth_mode: 'api_key' as const,
      api_base_url: 'https://provider.example/v1',
      websocket_base_url: null,
      options: {},
      status: 'active' as const,
      archived: false,
      version_number: 1,
      profile_version_number: 1,
      credential: { configured: true, version_number: 1, updated_at: '2026-08-19T10:00:00Z' },
      created_at: '2026-08-19T10:00:00Z',
      updated_at: '2026-08-19T10:00:00Z',
    };
    const configuredDraft: FamilyModelConfigDraft = {
      ...draft,
      draft_version_number: 4,
      payload: {
        ...draft.payload,
        bindings: [{
          capability: 'llm',
          variant_key: 'primary',
          enabled: true,
          provider_profile_id: profile.id,
          requested_model: 'draft-model-v1',
          billing_scheme_key: 'llm-split-v1',
          max_output_tokens: 1024,
          supports_vision: false,
          prompt_cache_enabled: false,
        }],
      },
    };
    const savedDraft: FamilyModelConfigDraft = {
      ...configuredDraft,
      draft_version_number: 5,
      payload: {
        ...configuredDraft.payload,
        bindings: configuredDraft.payload.bindings.map((binding) => ({
          ...binding,
          requested_model: 'draft-model-v2',
        })),
      },
    };
    vi.mocked(familyModelSettingsApi.getSettings).mockResolvedValueOnce({
      ...settings,
      provider_profiles: [profile],
    });
    vi.mocked(familyModelSettingsApi.getDraft).mockResolvedValueOnce(configuredDraft);
    vi.mocked(familyModelSettingsApi.discoverProviderModels).mockResolvedValue({
      status: 'reachable',
      detail: null,
      checked_at: '2026-08-19T10:00:00Z',
      latency_ms: 10,
      profile_version_number: 1,
      models: ['draft-model-v1', 'draft-model-v2'],
    });
    vi.mocked(familyModelSettingsApi.saveDraft).mockImplementation(async (payload) => {
      expect(payload.bindings[0]?.requested_model).toBe('draft-model-v2');
      return savedDraft;
    });

    render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport={false} onBack={() => undefined} />,
      { wrapper: wrapper() },
    );

    await user.click(await screen.findByRole('button', { name: /功能设置/ }));
    const modelField = await screen.findByRole('combobox', { name: '模型名称' });
    await user.clear(modelField);
    await user.type(modelField, 'draft-model-v2');

    await waitFor(() => expect(familyModelSettingsApi.saveDraft).toHaveBeenCalledTimes(1), { timeout: 2_000 });
    expect('publish' in familyModelSettingsApi).toBe(false);
    expect(screen.queryByRole('button', { name: '保存草稿' })).not.toBeInTheDocument();
    expect(screen.queryByText('前往配置检查')).not.toBeInTheDocument();
  });

  it('shows the first-time Owner workspace without exposing a credential', async () => {
    render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport={false} onBack={() => undefined} />,
      { wrapper: wrapper() },
    );

    await waitFor(() => expect(screen.getByText('还没有配置服务')).toBeVisible());
    expect(screen.getByRole('heading', { name: '家庭 AI 服务' })).toBeVisible();
    expect(screen.queryByText('API 密钥：')).not.toBeInTheDocument();
  });

  it('offers one state-derived next step and routes it to Provider setup', async () => {
    render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport={false} onBack={() => undefined} />,
      { wrapper: wrapper() },
    );

    const nextStep = await screen.findByRole('button', { name: '添加第一个 AI 服务' });
    expect(screen.getByText('1. 添加模型服务')).toBeVisible();
    expect(screen.queryByRole('button', { name: '配置能力' })).not.toBeInTheDocument();

    fireEvent.click(nextStep);
    expect(screen.getByRole('heading', { name: '模型服务' })).toBeVisible();
  });

  it('keeps the state-derived next step in the phone scroll flow', async () => {
    render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport onBack={() => undefined} />,
      { wrapper: wrapper() },
    );

    const nextStep = await screen.findByRole('button', { name: '添加第一个 AI 服务' });
    const footer = document.querySelector('.family-model-settings-mobile-footer');
    expect(footer).not.toBeNull();
    expect(footer?.parentElement).toHaveClass('family-model-settings-mobile-scroll');
    expect(within(footer as HTMLElement).queryByRole('button', { name: '配置检查' })).not.toBeInTheDocument();
    fireEvent.click(nextStep);
    expect(screen.getByRole('heading', { name: '模型服务' })).toBeVisible();
  });

  it('exposes configuration checking without a global confirmation step', async () => {
    render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport={false} onBack={() => undefined} />,
      { wrapper: wrapper() },
    );

    const sectionRail = await screen.findByRole('navigation', { name: '家庭 AI 服务设置分区' });
    expect(within(sectionRail).getByRole('button', { name: /配置检查/ })).toBeVisible();
    expect(screen.queryByRole('button', { name: /发布/ })).not.toBeInTheDocument();
  });

  it('describes an active clean configuration without claiming draft parity', async () => {
    vi.mocked(familyModelSettingsApi.getSettings).mockResolvedValueOnce({
      ...settings,
      active_config_revision_id: 'revision-1',
      active_price_version_id: 'price-1',
    });
    render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport={false} onBack={() => undefined} />,
      { wrapper: wrapper() },
    );

    expect(await screen.findByText('配置已生效')).toBeVisible();
    expect(screen.getByText('当前家庭正在使用这份配置，单价随每个模型维护，修改会自动保存并生效。')).toBeVisible();
  });

  it('fails safely without mounting Owner settings queries for a Member', () => {
    render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Member" isPhoneViewport={false} onBack={() => undefined} />,
      { wrapper: wrapper() },
    );

    expect(screen.getByText('仅家庭主理人可以管理 AI 服务')).toBeVisible();
    expect(familyModelSettingsApi.getSettings).not.toHaveBeenCalled();
    expect(familyModelSettingsApi.getDraft).not.toHaveBeenCalled();
    expect(familyModelSettingsApi.getPrices).not.toHaveBeenCalled();
  });

  it('uses an independent phone task page instead of the desktop section rail', async () => {
    const { container } = render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport onBack={() => undefined} />,
      { wrapper: wrapper() },
    );

    await screen.findByRole('button', { name: '模型服务' });
    expect(container.querySelector('.family-model-settings-desktop')).toBeNull();
    expect(screen.getByRole('button', { name: '模型服务' })).toBeVisible();
  });

  it('routes a browser-back event through the workspace back contract', async () => {
    const onBack = vi.fn();
    render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport={false} onBack={onBack} />,
      { wrapper: wrapper() },
    );

    await waitFor(() => expect(screen.getByText('还没有配置服务')).toBeVisible());
    expect(window.history.state?.culinaWorkspaceGuard).toBe('family-model-settings:family-a');
    await act(async () => {
      window.history.back();
    });

    await waitFor(() => expect(onBack).toHaveBeenCalledTimes(1));
    expect(window.history.state?.culinaWorkspaceGuard).not.toBe('family-model-settings:family-a');
  });

  it('routes Escape through the same back contract when no overlay is open', async () => {
    const onBack = vi.fn();
    render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport={false} onBack={onBack} />,
      { wrapper: wrapper() },
    );

    await waitFor(() => expect(screen.getByText('还没有配置服务')).toBeVisible());
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    });

    await waitFor(() => expect(onBack).toHaveBeenCalledTimes(1));
    expect(window.history.state?.culinaWorkspaceGuard).not.toBe('family-model-settings:family-a');
  });

  it('starts only one history exit while repeated Escape events await popstate', async () => {
    const historyBack = vi.spyOn(window.history, 'back').mockImplementation(() => undefined);
    render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport={false} onBack={() => undefined} />,
      { wrapper: wrapper() },
    );

    await waitFor(() => expect(screen.getByText('还没有配置服务')).toBeVisible());
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    });

    const historyBackCalls = historyBack.mock.calls.length;
    historyBack.mockRestore();
    expect(historyBackCalls).toBe(1);
  });

  it('shows a recoverable error when an Owner setting read fails before a safe workspace can render', async () => {
    vi.mocked(familyModelSettingsApi.getSettings).mockRejectedValueOnce(new Error('network unavailable'));
    render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport={false} onBack={() => undefined} />,
      { wrapper: wrapper() },
    );

    await waitFor(() => expect(screen.getByText('暂时无法加载家庭 AI 服务')).toBeVisible());
    expect(screen.getByRole('button', { name: '重新加载' })).toBeVisible();
  });

  it('never combines a previous family local draft with the next family settings response', async () => {
    const familyADraft: FamilyModelConfigDraft = {
      ...draft,
      payload: {
        ...draft.payload,
        bindings: [{
          capability: 'llm',
          variant_key: 'primary',
          enabled: true,
          provider_profile_id: 'family-a-profile',
          requested_model: 'family-a-private-model',
          billing_scheme_key: 'llm-split-v1',
          max_output_tokens: 1024,
          supports_vision: false,
          prompt_cache_enabled: false,
        }],
      },
    };
    let resolveSettingsB: ((value: FamilyModelSettings) => void) | undefined;
    const settingsB = new Promise<FamilyModelSettings>((resolve) => {
      resolveSettingsB = resolve;
    });
    const draftB = new Promise<FamilyModelConfigDraft>(() => undefined);
    vi.mocked(familyModelSettingsApi.getSettings)
      .mockReset()
      .mockResolvedValueOnce(settings)
      .mockReturnValueOnce(settingsB);
    vi.mocked(familyModelSettingsApi.getDraft)
      .mockReset()
      .mockResolvedValueOnce(familyADraft)
      .mockReturnValueOnce(draftB);
    vi.mocked(familyModelSettingsApi.getPrices)
      .mockReset()
      .mockResolvedValue(prices);

    const rendered = render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport={false} onBack={() => undefined} />,
      { wrapper: wrapper() },
    );
    await waitFor(() => expect(screen.getByText(/1 类已启用功能/)).toBeVisible());

    rendered.rerender(
      <FamilyModelSettingsWorkspace familyId="family-b" role="Owner" isPhoneViewport={false} onBack={() => undefined} />,
    );
    await act(async () => {
      resolveSettingsB?.({ ...settings, version_number: 2 });
      await settingsB;
    });

    await waitFor(() => expect(screen.getByText('正在加载家庭 AI 服务')).toBeVisible());
    expect(screen.queryByText(/1 类已启用功能/)).not.toBeInTheDocument();
  });

  it('ignores Escape inside focused text inputs and pops mobile task stack layer by layer', async () => {
    setupConfiguredWorkspace();
    const onBack = vi.fn();
    const user = userEvent.setup();
    const { unmount } = render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport={false} onBack={onBack} />,
      { wrapper: wrapper() },
    );

    await user.click(await screen.findByRole('button', { name: /功能设置/ }));
    const modelInput = await screen.findByRole('combobox', { name: '模型名称' });
    modelInput.focus();
    fireEvent.keyDown(modelInput, { key: 'Escape' });
    expect(onBack).not.toHaveBeenCalled();
    unmount();

    render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport onBack={onBack} />,
      { wrapper: wrapper() },
    );
    await user.click(await screen.findByRole('button', { name: '模型服务' }));
    expect(await screen.findByRole('button', { name: '返回服务概览' })).toBeVisible();

    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() => expect(screen.getByRole('button', { name: '返回家庭' })).toBeVisible());
    expect(onBack).not.toHaveBeenCalled();
  });

  it('queues an explicit user action behind an in-flight autosave instead of failing with a lock error', async () => {
    const configured = setupConfiguredWorkspace();
    let resolveAutosave!: (value: FamilyModelConfigDraft) => void;
    vi.mocked(familyModelSettingsApi.saveDraft).mockImplementationOnce(
      () => new Promise((resolve) => { resolveAutosave = resolve; }),
    );
    vi.mocked(familyModelSettingsApi.testCapability).mockResolvedValue({
      status: 'succeeded',
    } as Awaited<ReturnType<typeof familyModelSettingsApi.testCapability>>);

    const user = userEvent.setup();
    render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport={false} onBack={() => undefined} />,
      { wrapper: wrapper() },
    );

    await user.click(await screen.findByRole('button', { name: /功能设置/ }));
    const input = await screen.findByRole('combobox', { name: '模型名称' });
    fireEvent.change(input, { target: { value: 'model-v2' } });
    await waitFor(() => expect(familyModelSettingsApi.saveDraft).toHaveBeenCalledTimes(1));

    const testButton = screen.getByRole('button', { name: '测试功能' });
    await user.click(testButton);
    expect(screen.queryByText('操作正在进行，请稍候。')).not.toBeInTheDocument();

    await act(async () => {
      resolveAutosave({
        ...configured,
        draft_version_number: 5,
        payload: vi.mocked(familyModelSettingsApi.saveDraft).mock.calls[0][0],
      });
    });

    await waitFor(() => expect(familyModelSettingsApi.testCapability).toHaveBeenCalledTimes(1));
    expect(screen.queryByText('操作正在进行，请稍候。')).not.toBeInTheDocument();
  });

  it('pushes validation issue jump targets onto the mobile task stack so back returns to review first', async () => {
    const configured = setupConfiguredWorkspace();
    vi.mocked(familyModelSettingsApi.getDraft).mockResolvedValue({
      ...configured,
      validation_status: 'invalid',
      validation_errors: [{ code: 'family_model_credentials_missing', field: 'bindings.0' }],
    });

    const user = userEvent.setup();
    render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport onBack={() => undefined} />,
      { wrapper: wrapper() },
    );

    await user.click(await screen.findByRole('button', { name: '配置检查' }));
    expect(await screen.findByRole('heading', { name: '配置检查' })).toBeVisible();

    await user.click(screen.getByRole('button', { name: '前往修改' }));
    expect(await screen.findByRole('heading', { name: '模型服务' })).toBeVisible();

    await user.click(screen.getByRole('button', { name: '返回配置检查' }));
    expect(await screen.findByRole('heading', { name: '配置检查' })).toBeVisible();

    await user.click(screen.getByRole('button', { name: '返回服务概览' }));
    expect(await screen.findByRole('button', { name: '返回家庭' })).toBeVisible();
  });

  it('hydrates and probes llm:fast on a legacy server draft missing the fast binding in mobile view', async () => {
    const legacy = setupConfiguredWorkspace();
    legacy.payload.bindings = legacy.payload.bindings.filter(
      (binding) => !(binding.capability === 'llm' && binding.variant_key === 'fast'),
    );
    vi.mocked(familyModelSettingsApi.getDraft).mockResolvedValue(legacy);
    vi.mocked(familyModelSettingsApi.saveDraft).mockImplementation(async (payload) => ({
      ...legacy,
      draft_version_number: 5,
      payload: {
        ...payload,
        bindings: payload.bindings.map((binding) => (
          binding.capability === 'llm'
            ? { ...binding, runtime_protocol: binding.runtime_protocol ?? 'chat_completions' }
            : binding
        )),
      },
    }));
    vi.mocked(familyModelSettingsApi.testCapability).mockResolvedValue({
      capability: 'llm',
      variant_key: 'fast',
      status: 'succeeded',
      detail: '工具调用协议通过；未测试图片理解或最大回复长度。',
      checked_at: '2026-12-03T10:00:00Z',
    });

    const user = userEvent.setup();
    render(
      <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport onBack={() => undefined} />,
      { wrapper: wrapper() },
    );

    await user.click(await screen.findByRole('button', { name: '功能设置' }));
    const fastSlotRow = await screen.findByRole('button', { name: /快速对话/ });
    await user.click(fastSlotRow);

    await user.click(await screen.findByRole('checkbox', { name: '未启用' }));
    await user.click(screen.getByRole('button', { name: '模型服务' }));
    await user.click(screen.getByRole('option', { name: /家庭主服务/ }));
    const modelInput = screen.getByRole('combobox', { name: '模型名称' });
    fireEvent.change(modelInput, { target: { value: 'model-v2' } });

    await user.click(screen.getByRole('button', { name: '测试功能' }));
    await waitFor(() => expect(familyModelSettingsApi.testCapability).toHaveBeenCalledWith(
      'llm',
      expect.objectContaining({ variant_key: 'fast', confirm_billable: true }),
    ));
    expect(await screen.findByRole('button', { name: '测试成功' })).toBeEnabled();
    expect(screen.getByText('测试通过')).toBeVisible();
    expect(screen.queryByText('需重新测试')).not.toBeInTheDocument();

    // Level 3 -> Level 2 back navigation returns to the 6-slot list
    await user.click(screen.getByRole('button', { name: '返回功能设置' }));
    expect(await screen.findByRole('button', { name: /主用对话/ })).toBeVisible();
  });

  it.each([false, true])(
    'preserves existing capability provider bindings when adding a new provider profile (phone=%s)',
    async (isPhoneViewport) => {
      const local = createEmptyFamilyModelDraft();
      const llmPrimary = local.bindings.find((item) => item.capability === 'llm' && item.variant_key === 'primary')!;
      llmPrimary.enabled = true;
      llmPrimary.provider_profile_id = 'profile-a';
      llmPrimary.requested_model = 'gpt-5';
      const imageText = local.bindings.find((item) => item.capability === 'image_generation' && item.variant_key === 'text')!;
      imageText.enabled = true;
      imageText.provider_profile_id = 'profile-a';
      imageText.requested_model = 'gpt-image-2';
      const imageRef = local.bindings.find((item) => item.capability === 'image_generation' && item.variant_key === 'reference')!;
      imageRef.enabled = true;
      imageRef.provider_profile_id = 'profile-a';
      imageRef.requested_model = 'gpt-image-2';

      const existingProfile = {
        id: 'profile-a',
        display_name: '家庭主服务',
        adapter_kind: 'openai_compatible_http' as const,
        auth_mode: 'api_key' as const,
        api_base_url: 'https://provider.example/v1',
        websocket_base_url: null,
        options: {},
        status: 'active' as const,
        archived: false,
        version_number: 1,
        profile_version_number: 1,
        credential: { configured: true, version_number: 1, updated_at: null },
        created_at: '',
        updated_at: '',
      };
      const newProfile = {
        ...existingProfile,
        id: 'profile-deepseek',
        display_name: 'deepseek',
        api_base_url: 'https://api.deepseek.com/v1',
      };

      const configuredDraft: FamilyModelConfigDraft = { ...draft, draft_version_number: 4, payload: local };
      let currentProfiles = [existingProfile];
      vi.mocked(familyModelSettingsApi.getDraft).mockResolvedValue(configuredDraft);
      vi.mocked(familyModelSettingsApi.getSettings).mockImplementation(async () => ({
        ...settings,
        provider_profiles: currentProfiles,
      }));
      vi.mocked(familyModelSettingsApi.createProviderProfile).mockImplementation(async () => {
        currentProfiles = [existingProfile, newProfile];
        return newProfile;
      });
      vi.mocked(familyModelSettingsApi.discoverProviderModels).mockResolvedValue({
        status: 'not_supported',
        detail: null,
        checked_at: '',
        latency_ms: 1,
        profile_version_number: 1,
        models: [],
      });

      const user = userEvent.setup();
      render(
        <FamilyModelSettingsWorkspace familyId="family-a" role="Owner" isPhoneViewport={isPhoneViewport} onBack={() => undefined} />,
        { wrapper: wrapper() },
      );

      if (isPhoneViewport) {
        await user.click(await screen.findByRole('button', { name: '模型服务' }));
      } else {
        const nav = await screen.findByRole('navigation', { name: '家庭 AI 服务设置分区' });
        await user.click(within(nav).getByRole('button', { name: '模型服务' }));
      }
      await user.click(await screen.findByRole('button', { name: '新增服务' }));
      await user.type(screen.getByLabelText('服务名称'), 'deepseek');
      await user.type(screen.getByLabelText('API 地址'), 'https://api.deepseek.com/v1');
      await user.type(screen.getByLabelText('API 密钥'), 'deepseek-key');
      await user.click(screen.getByRole('button', { name: '保存服务' }));

      await waitFor(() => expect(familyModelSettingsApi.createProviderProfile).toHaveBeenCalledTimes(1));
      await waitFor(() => expect(screen.getByLabelText('显示名称')).toHaveValue('deepseek'));
      expect(familyModelSettingsApi.saveDraft).not.toHaveBeenCalled();

      if (isPhoneViewport) {
        await user.click(screen.getByRole('button', { name: '返回服务概览' }));
        await user.click(await screen.findByRole('button', { name: '功能设置' }));
      } else {
        await user.click(screen.getByRole('button', { name: /功能设置/ }));
      }

      await user.click(await screen.findByRole('button', { name: /文生图/ }));
      const textSlot = (await screen.findByRole('heading', { name: '文生图' })).closest('[data-slot-key="image_generation:text"]') as HTMLElement;
      expect(within(textSlot).getByRole('button', { name: '模型服务' })).toHaveTextContent('家庭主服务');
      expect(within(textSlot).getByRole('combobox', { name: '模型名称' })).toHaveValue('gpt-image-2');
      expect(within(textSlot).getByRole('button', { name: '模型服务' })).not.toHaveTextContent('deepseek');

      if (isPhoneViewport) {
        await user.click(screen.getByRole('button', { name: '返回功能设置' }));
      }
      await user.click(await screen.findByRole('button', { name: /参考图生图/ }));
      const refSlot = (await screen.findByRole('heading', { name: '参考图生图' })).closest('[data-slot-key="image_generation:reference"]') as HTMLElement;
      expect(within(refSlot).getByRole('button', { name: '模型服务' })).toHaveTextContent('家庭主服务');
      expect(within(refSlot).getByRole('combobox', { name: '模型名称' })).toHaveValue('gpt-image-2');
      expect(within(refSlot).getByRole('button', { name: '模型服务' })).not.toHaveTextContent('deepseek');
    },
  );
});
