import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import type {
  FamilyModelConfigDraft,
  FamilyModelDraftValidation,
  FamilyModelEmbeddingBindingDraft,
  FamilyModelProviderProfile,
  FamilyModelSettings,
} from '../../api/types';
import { CapabilityBindingEditor } from './CapabilityBindingEditor';
import {
  createEmptyFamilyModelDraft,
  normalizeFamilyModelPriceRates,
  type FamilyModelSettingsDraft,
} from './familyModelSettingsModel';
import { ProviderProfileEditor } from './ProviderProfileEditor';
import { ConfigurationCheck } from './ConfigurationCheck';
import { InlineModelPricingCard } from './InlineModelPricingCard';
import { SearchProfilePanel } from './SearchProfilePanel';

const profile: FamilyModelProviderProfile = {
  id: 'profile-a',
  display_name: '家庭主服务',
  adapter_kind: 'openai_compatible_http',
  auth_mode: 'api_key',
  api_base_url: 'https://provider.example/v1',
  websocket_base_url: null,
  options: { workspace_id: 'kitchen', region: null, project_id: null },
  status: 'active',
  archived: false,
  version_number: 4,
  profile_version_number: 7,
  credential: { configured: true, version_number: 3, updated_at: '2026-08-19T10:00:00Z' },
  created_at: '2026-08-19T10:00:00Z',
  updated_at: '2026-08-19T10:00:00Z',
};

const settings: FamilyModelSettings = {
  version_number: 8,
  active_config_revision_id: null,
  active_price_version_id: null,
  active_search_profile_id: null,
  provider_profiles: [profile],
  updated_at: '2026-08-19T10:00:00Z',
};

function providerProps(overrides: Partial<React.ComponentProps<typeof ProviderProfileEditor>> = {}) {
  return {
    profiles: [profile],
    settingsVersionNumber: settings.version_number,
    selectedProfileId: profile.id,
    busy: false,
    onSelectProfile: vi.fn(),
    onCreate: vi.fn().mockResolvedValue(profile),
    onPatch: vi.fn().mockResolvedValue(profile),
    onRotate: vi.fn().mockResolvedValue({ configured: true }),
    onCheck: vi.fn().mockResolvedValue({
      status: 'reachable',
      detail: null,
      checked_at: '2026-08-19T10:00:00Z',
      latency_ms: 18,
      profile_version_number: 7,
      models: ['gpt-4.1-mini'],
    }),
    ...overrides,
  };
}

async function chooseDropdown(user: ReturnType<typeof userEvent.setup>, label: string, option: RegExp) {
  await user.click(screen.getByRole('button', { name: label }));
  await user.click(screen.getByRole('option', { name: option }));
}

describe('Family model settings editors', () => {
  it('PATCHes an existing Provider with display metadata only', async () => {
    const user = userEvent.setup();
    const props = providerProps();
    render(<ProviderProfileEditor {...props} />);

    await user.clear(screen.getByLabelText('显示名称'));
    await user.type(screen.getByLabelText('显示名称'), '家庭备用服务');
    await chooseDropdown(user, '状态', /^停用/);
    await user.click(screen.getByRole('button', { name: '保存服务' }));

    await waitFor(() => expect(props.onPatch).toHaveBeenCalledWith('profile-a', {
      display_name: '家庭备用服务',
      status: 'disabled',
      base_profile_version_number: 7,
    }));
    expect(JSON.stringify(vi.mocked(props.onPatch).mock.calls)).not.toContain('provider.example');
    expect(JSON.stringify(vi.mocked(props.onPatch).mock.calls)).not.toContain('API Key');
  });

  it('offers a desktop profile list that selects a service before editing it', async () => {
    const user = userEvent.setup();
    const onSelectProfile = vi.fn();
    const backupProfile = { ...profile, id: 'profile-b', display_name: '家庭备用服务', status: 'disabled' as const };
    render(<ProviderProfileEditor {...providerProps({ profiles: [profile, backupProfile], onSelectProfile })} />);

    const profileList = screen.getByRole('navigation', { name: '模型服务列表' });
    expect(within(profileList).getByRole('button', { name: /家庭主服务/ })).toHaveAttribute('aria-current', 'true');
    await user.click(within(profileList).getByRole('button', { name: /家庭备用服务/ }));

    expect(onSelectProfile).toHaveBeenCalledWith('profile-b');
  });

  it('shows a selected unsaved item in the profile list while creating a service', async () => {
    const user = userEvent.setup();
    render(<ProviderProfileEditor {...providerProps()} />);

    await user.click(screen.getByRole('button', { name: '新增服务' }));

    const profileList = screen.getByRole('navigation', { name: '模型服务列表' });
    const createItem = within(profileList).getByRole('button', { name: /新增服务/ });
    expect(createItem).toHaveAttribute('aria-current', 'true');
    expect(within(createItem).getByText('未保存')).toBeVisible();
    expect(within(profileList).getByRole('button', { name: /家庭主服务/ })).not.toHaveAttribute('aria-current');
    expect(screen.getByLabelText('服务名称')).toBeVisible();
  });

  it('opens the first existing Provider instead of an unrelated create form', () => {
    render(<ProviderProfileEditor {...providerProps({ selectedProfileId: null })} />);

    expect(screen.getByLabelText('显示名称')).toHaveValue('家庭主服务');
    expect(screen.queryByLabelText('服务名称')).not.toBeInTheDocument();
    expect(screen.queryByText('服务范围')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /家庭主服务/ })).toHaveAttribute('aria-current', 'true');
  });

  it('sends a new API Key only in the immediate create payload and clears the controlled input', async () => {
    const user = userEvent.setup();
    const onCreate = vi.fn().mockResolvedValue(profile);
    render(<ProviderProfileEditor {...providerProps({ profiles: [], selectedProfileId: null, onCreate })} />);

    await user.type(screen.getByLabelText('服务名称'), '新的服务');
    await user.type(screen.getByLabelText('API 地址'), 'https://new-provider.example/v1');
    await user.type(screen.getByLabelText('API 密钥'), 'new-api-key');
    await user.click(screen.getByRole('button', { name: '保存服务' }));

    await waitFor(() => expect(onCreate).toHaveBeenCalledTimes(1));
    expect(onCreate.mock.calls[0]?.[0]).toMatchObject({
      api_base_url: 'https://new-provider.example/v1',
      api_key: 'new-api-key',
    });
    expect(onCreate.mock.calls[0]?.[0].options).toEqual({});
    expect(screen.getByLabelText('API 密钥')).toHaveValue('');
  });

  it('根据连接方式只显示 HTTP 或 DashScope 配置项且不包含实时语音服务', async () => {
    const user = userEvent.setup();
    render(<ProviderProfileEditor {...providerProps({ profiles: [], selectedProfileId: null })} />);

    expect(screen.queryByRole('heading', { name: '作用域（可选）' })).not.toBeInTheDocument();
    expect(screen.queryByLabelText('工作区（可选）')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('区域（可选）')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('项目（可选）')).not.toBeInTheDocument();
    expect(screen.getByLabelText('API 地址')).toBeVisible();
    expect(screen.queryByLabelText('实时地址')).not.toBeInTheDocument();
    await user.type(screen.getByLabelText('API 地址'), 'https://http-provider.example/v1');
    await chooseDropdown(user, '验证方式', /^无需密钥/);

    await user.click(screen.getByRole('button', { name: '连接方式' }));
    expect(screen.queryByRole('option', { name: /^OpenAI Realtime/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole('option', { name: /^DashScope/ }));

    expect(screen.getByRole('group', { name: '百炼接入区域' })).toBeVisible();
    expect(screen.getByLabelText('API 地址')).toHaveAttribute('readonly');
    expect(screen.getByLabelText('API 地址')).toHaveValue('https://dashscope.aliyuncs.com/api/v1');
    expect(screen.queryByRole('button', { name: '验证方式' })).not.toBeInTheDocument();
    expect(screen.getByLabelText('API 密钥')).toBeVisible();
  });

  it('在 DashScope 创建表单中显示区域预设与 API 密钥且隐藏验证方式', async () => {
    const user = userEvent.setup();
    render(<ProviderProfileEditor {...providerProps({ profiles: [], selectedProfileId: null })} />);

    await chooseDropdown(user, '连接方式', /^DashScope/);

    expect(screen.queryByText('连接与验证')).not.toBeInTheDocument();
    expect(screen.queryByText('服务地址')).not.toBeInTheDocument();
    expect(screen.queryByText('验证方式')).not.toBeInTheDocument();
    const keyInput = screen.getByLabelText('API 密钥');
    const keySection = keyInput.closest('.family-model-settings-form-section');
    if (!keySection) throw new Error('Expected the DashScope API key section.');
    expect(keySection).toHaveClass('family-model-settings-provider-dashscope');
  });

  it('updates an API Key without asking for the account password', async () => {
    const user = userEvent.setup();
    const props = providerProps();
    render(<ProviderProfileEditor {...props} />);

    await user.click(screen.getByRole('button', { name: '修改密钥' }));

    expect(screen.queryByLabelText('当前密码')).not.toBeInTheDocument();
    await user.type(screen.getByLabelText('新的 API 密钥'), 'rotate-secret');
    await user.click(screen.getByRole('button', { name: '确认修改' }));

    expect(props.onRotate).toHaveBeenCalledWith(profile.id, {
      new_api_key: 'rotate-secret',
      base_settings_version_number: settings.version_number,
    });
    expect(screen.queryByLabelText('新的 API 密钥')).not.toBeInTheDocument();
  });

  it('checks a provider before deleting and confirms only when unbound', async () => {
    const user = userEvent.setup();
    const onCheckDelete = vi.fn().mockResolvedValue({ can_delete: true, blocking_references: [] });
    const onDelete = vi.fn().mockResolvedValue(undefined);
    render(<ProviderProfileEditor {...providerProps({ onCheckDelete, onDelete })} />);

    await user.click(screen.getByRole('button', { name: '删除服务' }));
    await waitFor(() => expect(onCheckDelete).toHaveBeenCalledWith(profile.id));
    expect(screen.getByRole('dialog')).toHaveTextContent('删除“家庭主服务”？');
    await user.click(screen.getByRole('button', { name: '确认删除' }));

    await waitFor(() => expect(onDelete).toHaveBeenCalledWith(profile.id, {
      base_profile_version_number: profile.profile_version_number,
      confirmation_name: profile.display_name,
    }));
  });

  it('opens the delete dialog immediately while the preflight check is pending', async () => {
    const user = userEvent.setup();
    let resolveCheck: ((value: { can_delete: boolean; blocking_references: [] }) => void) | undefined;
    const onCheckDelete = vi.fn(() => new Promise<{ can_delete: boolean; blocking_references: [] }>((resolve) => {
      resolveCheck = resolve;
    }));
    render(<ProviderProfileEditor {...providerProps({ onCheckDelete, onDelete: vi.fn() })} />);

    await user.click(screen.getByRole('button', { name: '删除服务' }));

    expect(screen.getByRole('dialog')).toHaveTextContent('正在检查“家庭主服务”');
    expect(screen.getByRole('status')).toHaveTextContent('正在检查关联功能与价格配置');
    expect(screen.getByRole('button', { name: '关闭弹窗' })).toBeDisabled();

    resolveCheck?.({ can_delete: true, blocking_references: [] });
    await waitFor(() => expect(screen.getByRole('dialog')).toHaveTextContent('删除“家庭主服务”？'));
  });

  it('shows every blocking binding instead of opening a destructive confirmation', async () => {
    const user = userEvent.setup();
    const onCheckDelete = vi.fn().mockResolvedValue({
      can_delete: false,
      blocking_references: [
        {
          type: 'search_profile',
          name: '智能搜索',
          description: '向量索引使用模型：text-embedding-3-small',
          resource_id: 'search-profile-a',
          can_unbind: true,
        },
      ],
    });
    const onDelete = vi.fn();
    render(<ProviderProfileEditor {...providerProps({ onCheckDelete, onDelete })} />);

    await user.click(screen.getByRole('button', { name: '删除服务' }));
    expect(await screen.findByRole('dialog')).toHaveTextContent('无法删除“家庭主服务”');
    expect(screen.getByRole('dialog')).toHaveTextContent('智能搜索');
    expect(screen.getByRole('dialog')).toHaveTextContent('向量索引使用模型：text-embedding-3-small');
    expect(screen.queryByRole('button', { name: '确认删除' })).not.toBeInTheDocument();
    expect(onDelete).not.toHaveBeenCalled();
  });

  it('keeps the delete dialog visible when the preflight check fails', async () => {
    const user = userEvent.setup();
    render(<ProviderProfileEditor {...providerProps({
      onCheckDelete: vi.fn().mockRejectedValue(new Error('network unavailable')),
      onDelete: vi.fn(),
    })} />);

    await user.click(screen.getByRole('button', { name: '删除服务' }));

    expect(await screen.findByRole('dialog')).toHaveTextContent('无法检查删除条件');
    expect(screen.getByRole('dialog')).toHaveTextContent('请重试删除检查。');
  });

  it('shows a delete-specific retry when the delete request fails', async () => {
    const user = userEvent.setup();
    const onDelete = vi.fn().mockRejectedValue(new Error('conflict'));
    render(<ProviderProfileEditor {...providerProps({
      onCheckDelete: vi.fn().mockResolvedValue({ can_delete: true, blocking_references: [] }),
      onDelete,
    })} />);

    await user.click(screen.getByRole('button', { name: '删除服务' }));
    await user.click(await screen.findByRole('button', { name: '确认删除' }));

    expect(await screen.findByRole('dialog')).toHaveTextContent('删除“家庭主服务”失败');
    expect(screen.getByRole('dialog')).toHaveTextContent('删除没有完成，服务仍然保留。请重试删除。');
    expect(screen.getByRole('button', { name: '重试删除' })).toBeVisible();
  });

  it('reports a reachable Provider and the number of discovered models', async () => {
    const user = userEvent.setup();
    render(<ProviderProfileEditor {...providerProps()} />);

    await user.click(screen.getByRole('button', { name: '检查连接' }));

    expect(await screen.findByRole('status')).toHaveTextContent('服务连接正常，已读取 1 个模型。');
  });

  it('explains when a Provider does not support a free connection check', async () => {
    const user = userEvent.setup();
    render(<ProviderProfileEditor {...providerProps({
      onCheck: vi.fn().mockResolvedValue({
        status: 'not_supported',
        detail: '此服务不支持自动检查连接，请在功能设置中手动填写模型。',
        checked_at: '2026-08-19T10:00:00Z',
        latency_ms: null,
        profile_version_number: 7,
        models: [],
      }),
    })} />);

    await user.click(screen.getByRole('button', { name: '检查连接' }));

    expect(await screen.findByRole('status')).toHaveTextContent(
      '此服务不支持自动检查连接，请在功能设置中手动填写模型。',
    );
  });

  it('selects the newly created profile without triggering any implicit rebind step', async () => {
    const user = userEvent.setup();
    const createdProfile: FamilyModelProviderProfile = {
      ...profile,
      id: 'profile-new',
      display_name: 'deepseek',
      api_base_url: 'https://deepseek.example/v1',
    };
    const onCreate = vi.fn().mockResolvedValue(createdProfile);
    const onSelectProfile = vi.fn();
    function Harness() {
      const [profiles, setProfiles] = useState<FamilyModelProviderProfile[]>([profile]);
      const [selectedProfileId, setSelectedProfileId] = useState<string | null>(profile.id);
      return (
        <ProviderProfileEditor
          {...providerProps({
            profiles,
            onCreate: async (input) => {
              const result = await onCreate(input);
              setProfiles((current) => [...current, result]);
              return result;
            },
            selectedProfileId,
            onSelectProfile: (nextId) => {
              onSelectProfile(nextId);
              setSelectedProfileId(nextId);
            },
          })}
        />
      );
    }
    render(<Harness />);

    await user.click(screen.getByRole('button', { name: '新增服务' }));
    await user.type(screen.getByLabelText('服务名称'), 'deepseek');
    await user.type(screen.getByLabelText('API 地址'), 'https://deepseek.example/v1');
    await user.type(screen.getByLabelText('API 密钥'), 'deepseek-key');
    await user.click(screen.getByRole('button', { name: '保存服务' }));

    await waitFor(() => expect(onCreate).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(onSelectProfile).toHaveBeenLastCalledWith('profile-new'));
    expect(screen.getByLabelText('显示名称')).toHaveValue('deepseek');
    expect(screen.queryByRole('button', { name: '重试关联' })).not.toBeInTheDocument();
  });

  it('locks the active Embedding identity in the normal capability editor', () => {
    const base = createEmptyFamilyModelDraft();
    const embedding = base.bindings.find(
      (binding): binding is FamilyModelEmbeddingBindingDraft =>
        binding.capability === 'embedding' && binding.variant_key === 'search',
    );
    if (!embedding) throw new Error('Expected empty draft to contain the search Embedding binding.');
    const activeEmbedding: FamilyModelEmbeddingBindingDraft = {
      ...embedding,
      enabled: true,
      provider_profile_id: profile.id,
      requested_model: 'text-embedding-3-small',
      dimensions: 1536,
    };
    const draft = {
      ...base,
      search_profile_id: 'search-profile-a',
      active_embedding_binding: activeEmbedding,
      bindings: base.bindings.map((binding) => (
        binding.capability === 'embedding' && binding.variant_key === 'search' ? activeEmbedding : binding
      )),
    };

    render(
      <CapabilityBindingEditor
        draft={draft}
        profiles={[profile]}
        busy={false}
        scope="search"
        embedded
        onDraftChange={vi.fn()}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={vi.fn().mockResolvedValue({ status: 'succeeded' })}
      />,
    );

    const heading = screen.getByRole('heading', { name: '向量检索' });
    const card = heading.closest('[data-slot-key="embedding:search"]') as HTMLElement | null;
    if (!card) throw new Error('Expected the Embedding editor card.');
    expect(within(card).getByText(/搜索设置已生效/)).toBeVisible();
    expect(within(card).getByRole('checkbox', { name: '已启用' })).toBeDisabled();
    expect(within(card).getByRole('button', { name: '模型服务' })).toBeDisabled();
    expect(within(card).getByLabelText('模型名称')).toBeDisabled();
    expect(within(card).getByLabelText('模型维度')).toBeDisabled();
    expect(within(card).getByRole('button', { name: '探测实测维度' })).toBeDisabled();
  });

  it('groups capabilities into a Master-Detail workbench and edits one slot at a time', async () => {
    const user = userEvent.setup();
    render(
      <CapabilityBindingEditor
        draft={createEmptyFamilyModelDraft()}
        profiles={[profile]}
        busy={false}
        onDraftChange={vi.fn()}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={vi.fn().mockResolvedValue({ status: 'succeeded' })}
      />,
    );

    expect(screen.getByText('对话助手')).toBeVisible();
    expect(screen.getByText('图片生成')).toBeVisible();
    expect(screen.getByText('语音交互')).toBeVisible();
    expect(screen.queryByRole('heading', { name: '向量检索' })).not.toBeInTheDocument();
    expect(screen.getAllByLabelText('模型名称')).toHaveLength(1);

    await user.click(screen.getByRole('button', { name: /语音播报/ }));
    expect(screen.getByRole('heading', { name: '语音播报' })).toBeVisible();
    expect(screen.getAllByLabelText('模型名称')).toHaveLength(1);
  });

  it('keeps the configured model visible in the Master slot list while switching slots', async () => {
    const user = userEvent.setup();
    const draft = createEmptyFamilyModelDraft();
    draft.bindings[0] = { ...draft.bindings[0], enabled: true, provider_profile_id: profile.id, requested_model: 'kitchen-chat' };
    render(<CapabilityBindingEditor draft={draft} profiles={[profile]} busy={false}
      onDraftChange={vi.fn()} onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
      onTestCapability={vi.fn()} />);
    const primarySlot = screen.getByRole('button', { name: /主用对话/ });
    expect(within(primarySlot).getByText('kitchen-chat')).toBeVisible();
    await user.click(screen.getByRole('button', { name: /文生图/ }));
    expect(within(primarySlot).getByText('kitchen-chat')).toBeVisible();
    await user.click(primarySlot);
    expect(screen.getByLabelText('模型名称')).toHaveValue('kitchen-chat');
  });

  it('invalidates the visible test result when the service key changes', async () => {
    const user = userEvent.setup();
    const draft = createEmptyFamilyModelDraft();
    draft.bindings[0] = { ...draft.bindings[0], enabled: true, provider_profile_id: profile.id, requested_model: 'kitchen-chat' };
    const props = { draft, profiles: [profile], busy: false, onDraftChange: vi.fn(),
      onDiscoverModels: vi.fn().mockResolvedValue({ status: 'not_supported', models: [] }),
      onTestCapability: vi.fn().mockResolvedValue({ status: 'succeeded', checked_at: '2026-10-08T10:00:00Z' }),
    };
    const { rerender } = render(<CapabilityBindingEditor {...props} />);
    await user.click(screen.getByRole('button', { name: '测试功能' }));
    expect(await screen.findByText('测试通过')).toBeVisible();
    expect(screen.getByText(/最近测试：/)).toBeVisible();
    rerender(<CapabilityBindingEditor {...props} profiles={[{ ...profile, credential: { ...profile.credential, version_number: 4 } }]} />);
    expect(screen.queryByText('测试通过')).not.toBeInTheDocument();
    expect(screen.getByText('需重新测试')).toBeVisible();
    expect(screen.getByRole('button', { name: '测试功能' })).toBeEnabled();
  });

  it('does not restore an obsolete success when the model changes during a test', async () => {
    const user = userEvent.setup();
    let resolveTest!: (result: { status: string }) => void;
    const onTestCapability = vi.fn(() => new Promise<{ status: string }>((resolve) => { resolveTest = resolve; }));
    function Harness() {
      const [draft, setDraft] = useState(() => {
        const value = createEmptyFamilyModelDraft();
        value.bindings[0] = { ...value.bindings[0], enabled: true, provider_profile_id: profile.id, requested_model: 'old-model' };
        return value;
      });
      return <CapabilityBindingEditor draft={draft} profiles={[profile]} busy={false} onDraftChange={setDraft}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })} onTestCapability={onTestCapability} />;
    }
    render(<Harness />);
    await user.click(screen.getByRole('button', { name: '测试功能' }));
    await user.clear(screen.getByLabelText('模型名称'));
    await user.type(screen.getByLabelText('模型名称'), 'new-model');
    await act(async () => { resolveTest({ status: 'succeeded' }); });
    expect(screen.queryByRole('button', { name: '测试成功' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '测试功能' })).toBeEnabled();
  });

  it('explains an unavailable service and prevents testing it', () => {
    const draft = createEmptyFamilyModelDraft();
    draft.bindings[0] = { ...draft.bindings[0], enabled: true, provider_profile_id: profile.id, requested_model: 'chat' };
    render(<CapabilityBindingEditor draft={draft} profiles={[{ ...profile, status: 'disabled' }]} busy={false}
      onDraftChange={vi.fn()} onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })} onTestCapability={vi.fn()} />);
    expect(screen.getByRole('button', { name: '测试功能' })).toBeDisabled();
    expect(screen.getByText('当前服务不可用，请重新选择模型服务。')).toBeVisible();
    expect(screen.queryByText('正在自动读取模型列表…')).not.toBeInTheDocument();
  });

  it('moves Embedding and rerank configuration into the search index surface', () => {
    const draft = createEmptyFamilyModelDraft();
    render(
      <SearchProfilePanel
        settings={settings}
        draft={draft}
        busyAction={null}
        searchReplacement={null}
        replacementProfileId={null}
        actions={{} as React.ComponentProps<typeof SearchProfilePanel>['actions']}
        onReplacementProfileIdChange={vi.fn()}
        onDraftChange={vi.fn()}
        onConfirmInitialSearchIndex={vi.fn().mockResolvedValue(undefined)}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={vi.fn().mockResolvedValue({ status: 'succeeded' })}
      />,
    );

    expect(screen.getByRole('heading', { name: '智能搜索' })).toBeVisible();
    expect(screen.getByRole('heading', { name: '向量检索' })).toBeVisible();
    expect(screen.getByRole('heading', { name: '结果精排' })).toBeVisible();
  });

  it('shows the unconfigured state when the API omits a null active search profile', () => {
    const draft = createEmptyFamilyModelDraft();
    const { active_search_profile_id: _omitted, ...settingsWithoutActiveSearchProfile } = settings;
    render(
      <SearchProfilePanel
        settings={settingsWithoutActiveSearchProfile}
        draft={draft}
        busyAction={null}
        searchReplacement={null}
        replacementProfileId={null}
        actions={{} as React.ComponentProps<typeof SearchProfilePanel>['actions']}
        onReplacementProfileIdChange={vi.fn()}
        onDraftChange={vi.fn()}
        onConfirmInitialSearchIndex={vi.fn().mockResolvedValue(undefined)}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={vi.fn().mockResolvedValue({ status: 'succeeded' })}
      />,
    );

    expect(screen.getByText('搜索尚未启用')).toBeVisible();
  });

  it('confirms the first vector identity before saving it', async () => {
    const user = userEvent.setup();
    const draft = createEmptyFamilyModelDraft();
    const onConfirmInitialSearchIndex = vi.fn().mockResolvedValue(undefined);
    render(
      <SearchProfilePanel
        settings={settings}
        draft={draft}
        busyAction={null}
        searchReplacement={null}
        replacementProfileId={null}
        actions={{} as React.ComponentProps<typeof SearchProfilePanel>['actions']}
        onReplacementProfileIdChange={vi.fn()}
        onDraftChange={vi.fn()}
        onConfirmInitialSearchIndex={onConfirmInitialSearchIndex}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={vi.fn().mockResolvedValue({ status: 'succeeded' })}
      />,
    );

    const embeddingSlot = screen.getByRole('heading', { name: '向量检索' }).closest('[data-slot-key="embedding:search"]') as HTMLElement | null;
    if (!embeddingSlot) throw new Error('Expected the Embedding editor card.');
    await user.click(within(embeddingSlot).getByRole('checkbox', { name: '未启用' }));
    await user.click(within(embeddingSlot).getByRole('button', { name: '模型服务' }));
    await user.click(screen.getByRole('option', { name: /家庭主服务/ }));
    await user.type(within(embeddingSlot).getByLabelText('模型名称'), 'text-embedding-3-small');
    await user.click(screen.getByRole('button', { name: '确认搜索模型' }));

    expect(screen.getByRole('dialog', { name: '确认开启智能搜索' })).toBeVisible();
    expect(screen.getByText(/今后更换搜索模型、模型服务或维度时，需要重新生成搜索数据/)).toBeVisible();
    expect(onConfirmInitialSearchIndex).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: '确认并开启搜索' }));
    await waitFor(() => expect(onConfirmInitialSearchIndex).toHaveBeenCalledTimes(1));
  });

  it('treats changing an active vector identity as a high-risk rebuild', async () => {
    const user = userEvent.setup();
    const base = createEmptyFamilyModelDraft();
    const embedding = base.bindings.find(
      (binding): binding is FamilyModelEmbeddingBindingDraft => binding.capability === 'embedding',
    );
    if (!embedding) throw new Error('Expected the Embedding binding.');
    const activeEmbedding = {
      ...embedding,
      enabled: true,
      provider_profile_id: profile.id,
      requested_model: 'text-embedding-3-small',
    };
    const activeDraft = {
      ...base,
      search_profile_id: 'search-profile-a',
      active_embedding_binding: activeEmbedding,
      // The editable draft can lag during a replacement; the read-only card
      // must continue to show the identity that runtime search actually uses.
      bindings: base.bindings.map((binding) => binding.capability === 'embedding'
        ? { ...activeEmbedding, requested_model: 'draft-only-model', dimensions: 3072 }
        : binding),
    };

    render(
      <SearchProfilePanel
        settings={{ ...settings, active_search_profile_id: 'search-profile-a' }}
        draft={activeDraft}
        busyAction={null}
        searchReplacement={null}
        replacementProfileId={null}
        actions={{} as React.ComponentProps<typeof SearchProfilePanel>['actions']}
        onReplacementProfileIdChange={vi.fn()}
        onDraftChange={vi.fn()}
        onConfirmInitialSearchIndex={vi.fn().mockResolvedValue(undefined)}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={vi.fn().mockResolvedValue({ status: 'succeeded' })}
      />,
    );

    expect(screen.getByRole('heading', { name: '当前生效模型' })).toBeVisible();
    expect(screen.getByText('text-embedding-3-small')).toBeVisible();
    expect(screen.getByText('1536')).toBeVisible();
    expect(screen.queryByText('draft-only-model')).not.toBeInTheDocument();
    expect(screen.queryByText('高影响操作')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '更换搜索模型' }));
    expect(screen.getByRole('dialog')).toBeVisible();
    expect(screen.getByRole('dialog')).toHaveTextContent('更换搜索模型');
    expect(screen.getByText('高影响操作')).toBeVisible();
    expect(screen.getByText(/选择新的服务、模型和维度/)).toBeVisible();
    expect(screen.getByLabelText('新的搜索模型')).toBeVisible();
    expect(screen.getByRole('button', { name: '查看更新范围' })).toBeDisabled();
  });

  it('shows an immediate launch status while the replacement request is pending', async () => {
    const user = userEvent.setup();
    const base = createEmptyFamilyModelDraft();
    const embedding = base.bindings.find(
      (binding): binding is FamilyModelEmbeddingBindingDraft => binding.capability === 'embedding',
    );
    if (!embedding) throw new Error('Expected the Embedding binding.');
    const activeEmbedding = {
      ...embedding,
      enabled: true,
      provider_profile_id: profile.id,
      requested_model: 'text-embedding-3-small',
    };
    const activeDraft = {
      ...base,
      search_profile_id: 'search-profile-a',
      active_embedding_binding: activeEmbedding,
      bindings: base.bindings.map((binding) => binding.capability === 'embedding' ? activeEmbedding : binding),
      price_rates: [{
        capability: 'embedding' as const,
        variant_key: 'search',
        meter: 'embedding_tokens' as const,
        unit_quantity: '1000',
        unit_price: '0.01',
        source_currency: 'CNY',
        fx_to_cny: '1',
        reported_model_aliases: [],
      }],
    };
    const replacement = {
      profile_id: 'search-profile-new',
      status: 'provisioning' as const,
      total_documents: 171,
      indexed_documents: 0,
      failed_documents: 0,
      budget_blocked_documents: 0,
      retryable: false,
      created_at: '2026-08-19T10:00:00Z',
      activated_at: null,
    };
    let resolveCreate: ((value: typeof replacement) => void) | undefined;
    const createSearchReplacement = vi.fn(() => new Promise<typeof replacement>((resolve) => {
      resolveCreate = resolve;
    }));
    const onReplacementProfileIdChange = vi.fn();
    const onTestCapability = vi.fn()
      .mockResolvedValueOnce({ status: 'failed', detail: '模型服务拒绝了请求（HTTP 422）。' })
      .mockResolvedValueOnce({ status: 'succeeded', detail: '模型响应正常。' });

    render(
      <SearchProfilePanel
        settings={{ ...settings, active_search_profile_id: 'search-profile-a' }}
        draft={activeDraft}
        busyAction={null}
        searchReplacement={null}
        replacementProfileId={null}
        actions={{
          previewSearchReplacement: vi.fn().mockResolvedValue({
            document_count: 171,
            minimum_estimated_tokens: 171,
            conservative_estimated_tokens: 342,
            minimum_estimated_cost_cny: '0.01',
            conservative_estimated_cost_cny: '0.02',
            confirmation_checksum: 'checksum',
          }),
          createSearchReplacement,
        } as unknown as React.ComponentProps<typeof SearchProfilePanel>['actions']}
        onReplacementProfileIdChange={onReplacementProfileIdChange}
        onDraftChange={vi.fn()}
        onConfirmInitialSearchIndex={vi.fn().mockResolvedValue(undefined)}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={onTestCapability}
      />,
    );

    await user.click(screen.getByRole('button', { name: '更换搜索模型' }));
    await chooseDropdown(user, '新的模型服务', /家庭主服务/);
    await user.type(screen.getByLabelText('新的搜索模型'), 'text-embedding-v4');
    expect(screen.queryByText('先测试模型连通性')).not.toBeInTheDocument();
    expect(screen.queryByText(/测试只发送一条固定短文本/)).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '测试模型' }));
    await waitFor(() => expect(onTestCapability).toHaveBeenCalledWith('embedding', 'search', true, {
      provider_profile_id: profile.id,
      requested_model: 'text-embedding-v4',
      dimensions: 1536,
      send_dimensions: true,
    }));
    expect(screen.getByRole('alert')).toHaveTextContent('模型服务拒绝了请求（HTTP 422）');
    await user.click(screen.getByRole('button', { name: '重新测试' }));
    expect(screen.getByRole('button', { name: '测试成功' })).toBeVisible();
    await user.click(screen.getByRole('button', { name: '查看更新范围' }));
    await screen.findByText('预计更新 171 项家庭内容的搜索数据');
    await user.type(screen.getByLabelText('当前密码'), 'password');
    await user.click(screen.getByLabelText(/我确认更换搜索模型/));
    await user.click(screen.getByRole('button', { name: '确认并开始更新' }));

    expect(screen.getByRole('status', { name: '搜索更新启动状态' })).toHaveTextContent('更新任务正在启动');
    expect(screen.getByRole('status', { name: '搜索更新启动状态' })).toHaveTextContent('当前搜索仍可继续使用');
    expect(screen.getByText('预计更新 171 项家庭内容的搜索数据')).toBeVisible();
    expect(screen.getByLabelText('当前密码')).toBeDisabled();
    expect(createSearchReplacement).toHaveBeenCalledTimes(1);

    resolveCreate?.(replacement);
    await waitFor(() => expect(onReplacementProfileIdChange).toHaveBeenCalledWith('search-profile-new'));
    expect(screen.getByRole('heading', { name: '智能搜索更新进度' })).toBeVisible();
    expect(screen.getByText('0 / 171')).toBeVisible();
  });

  it('shows a restored rebuild failure and lets the Owner retry it', async () => {
    const user = userEvent.setup();
    const draft = createEmptyFamilyModelDraft();
    draft.search_profile_id = 'search-profile-active';
    const retrySearchReplacement = vi.fn().mockResolvedValue(undefined);
    render(
      <SearchProfilePanel
        settings={{ ...settings, active_search_profile_id: 'search-profile-active' }}
        draft={draft}
        busyAction={null}
        searchReplacement={{
          profile_id: 'search-profile-failed',
          status: 'failed',
          total_documents: 276,
          indexed_documents: 0,
          failed_documents: 4,
          budget_blocked_documents: 0,
          retryable: true,
          created_at: '2026-08-19T10:00:00Z',
          activated_at: null,
          failure: {
            code: 'search_embedding_provider_rejected',
            detail: '嵌入服务拒绝了请求（HTTP 400），现有索引未被替换。',
            provider_http_status: 400,
            provider_error_code: 'invalid_dimensions',
            provider_error_message: 'dimensions unsupported',
            request_sent: true,
            execution_certainty: 'confirmed_not_executed',
          },
        }}
        replacementProfileId="search-profile-failed"
        actions={{
          retrySearchReplacement,
          cancelSearchReplacement: vi.fn().mockResolvedValue(undefined),
        } as unknown as React.ComponentProps<typeof SearchProfilePanel>['actions']}
        onReplacementProfileIdChange={vi.fn()}
        onDraftChange={vi.fn()}
        onConfirmInitialSearchIndex={vi.fn().mockResolvedValue(undefined)}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={vi.fn().mockResolvedValue({ status: 'succeeded' })}
      />,
    );

    expect(screen.getByRole('heading', { name: '智能搜索更新进度' })).toBeVisible();
    expect(screen.getByText('失败 4 项')).toBeVisible();
    expect(screen.getByRole('alert')).toHaveTextContent('嵌入服务拒绝了请求（HTTP 400）');
    expect(screen.getByRole('alert')).toHaveTextContent('Provider HTTP 400');
    expect(screen.getByRole('alert')).toHaveTextContent('错误码：invalid_dimensions');
    expect(screen.getByRole('alert')).toHaveTextContent('dimensions unsupported');

    await user.click(screen.getByRole('button', { name: '重试更新' }));
    expect(retrySearchReplacement).toHaveBeenCalledWith('search-profile-failed', {
      base_settings_version_number: settings.version_number,
    });
  });

  it('lets the Owner abandon a failed first search setup and return to editing', async () => {
    const user = userEvent.setup();
    const draft = createEmptyFamilyModelDraft();
    draft.search_profile_id = 'search-profile-initial-failed';
    const cancelSearchReplacement = vi.fn().mockResolvedValue(undefined);
    const onReplacementProfileIdChange = vi.fn();
    render(
      <SearchProfilePanel
        settings={{ ...settings, active_search_profile_id: null }}
        draft={draft}
        busyAction={null}
        searchReplacement={{
          profile_id: 'search-profile-initial-failed',
          status: 'failed',
          total_documents: 12,
          indexed_documents: 0,
          failed_documents: 1,
          budget_blocked_documents: 0,
          retryable: true,
          created_at: '2026-08-19T10:00:00Z',
          activated_at: null,
          failure: {
            code: 'search_embedding_provider_rejected',
            detail: '模型名称无效，首次搜索配置未启用。',
            provider_http_status: null,
            provider_error_code: null,
            provider_error_message: null,
            request_sent: true,
            execution_certainty: 'confirmed_not_executed',
          },
        }}
        replacementProfileId="search-profile-initial-failed"
        actions={{
          retrySearchReplacement: vi.fn().mockResolvedValue(undefined),
          cancelSearchReplacement,
        } as unknown as React.ComponentProps<typeof SearchProfilePanel>['actions']}
        onReplacementProfileIdChange={onReplacementProfileIdChange}
        onDraftChange={vi.fn()}
        onConfirmInitialSearchIndex={vi.fn().mockResolvedValue(undefined)}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={vi.fn().mockResolvedValue({ status: 'succeeded' })}
      />,
    );

    await user.click(screen.getByRole('button', { name: '放弃并重新配置' }));

    expect(cancelSearchReplacement).toHaveBeenCalledWith('search-profile-initial-failed', {
      base_settings_version_number: settings.version_number,
    });
    expect(onReplacementProfileIdChange).toHaveBeenCalledWith(null);
  });

  it('hides a cancelled replacement progress card while keeping the active index summary', () => {
    const draft = createEmptyFamilyModelDraft();
    draft.search_profile_id = 'profile-a';
    render(
      <SearchProfilePanel
        settings={{ ...settings, active_search_profile_id: 'profile-a' }}
        draft={draft}
        busyAction={null}
        searchReplacement={{
          profile_id: 'search-profile-cancelled',
          status: 'cancelled',
          total_documents: 42,
          indexed_documents: 24,
          failed_documents: 0,
          budget_blocked_documents: 0,
          retryable: false,
          created_at: '2026-08-19T10:00:00Z',
          activated_at: null,
        }}
        replacementProfileId="search-profile-cancelled"
        actions={{} as React.ComponentProps<typeof SearchProfilePanel>['actions']}
        onReplacementProfileIdChange={vi.fn()}
        onDraftChange={vi.fn()}
        onConfirmInitialSearchIndex={vi.fn().mockResolvedValue(undefined)}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={vi.fn().mockResolvedValue({ status: 'succeeded' })}
      />,
    );

    expect(screen.getByText('当前搜索已生效')).toBeVisible();
    expect(screen.queryByRole('heading', { name: '智能搜索更新进度' })).not.toBeInTheDocument();
  });

  it('shows capability test progress and completion feedback', async () => {
    const user = userEvent.setup();
    const draft = createEmptyFamilyModelDraft();
    draft.bindings[0] = {
      ...draft.bindings[0],
      enabled: true,
      provider_profile_id: profile.id,
      requested_model: 'capability-test-model',
    };
    let resolveTest: ((value: { status: 'succeeded' }) => void) | undefined;
    const onTestCapability = vi.fn(() => new Promise<{ status: 'succeeded' }>((resolve) => {
      resolveTest = resolve;
    }));

    render(
      <CapabilityBindingEditor
        draft={draft}
        profiles={[profile]}
        busy={false}
        onDraftChange={vi.fn()}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={onTestCapability}
      />,
    );

    await user.click(screen.getByRole('button', { name: '测试功能' }));

    expect(onTestCapability).toHaveBeenCalledWith('llm', 'primary', true);
    const runningButton = screen.getByRole('button', { name: '正在测试' });
    expect(runningButton).toBeDisabled();
    expect(runningButton.querySelector('.family-model-settings-test-spinner')).not.toBeNull();
    expect(screen.queryByRole('status', { name: '能力测试状态' })).not.toBeInTheDocument();

    await act(async () => { resolveTest?.({ status: 'succeeded' }); });
    expect(await screen.findByRole('button', { name: '测试成功' })).toBeEnabled();
  });

  it('offers one test button once the current capability fields are complete', () => {
    const draft = createEmptyFamilyModelDraft();
    draft.bindings[0] = {
      ...draft.bindings[0],
      enabled: true,
      provider_profile_id: profile.id,
      requested_model: 'draft-only-model',
    };

    render(
      <CapabilityBindingEditor
        draft={draft}
        profiles={[profile]}
        busy={false}
        onDraftChange={vi.fn()}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={vi.fn().mockResolvedValue({ status: 'succeeded' })}
      />,
    );

    expect(screen.queryByLabelText('我确认本次测试可能产生费用')).not.toBeInTheDocument();
    expect(screen.queryByRole('status', { name: '能力测试可用性' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '测试功能' })).toBeEnabled();
  });

  it('keeps draft testing unavailable until Provider and model are complete', () => {
    const draft = createEmptyFamilyModelDraft();
    draft.bindings[0] = { ...draft.bindings[0], enabled: true };

    render(
      <CapabilityBindingEditor
        draft={draft}
        profiles={[profile]}
        busy={false}
        onDraftChange={vi.fn()}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={vi.fn().mockResolvedValue({ status: 'succeeded' })}
      />,
    );

    expect(screen.queryByLabelText('我确认本次测试可能产生费用')).not.toBeInTheDocument();
    expect(screen.queryByRole('status', { name: '能力测试可用性' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '测试功能' })).toBeDisabled();
  });

  it('shows a safe error inside the capability card when the request fails', async () => {
    const user = userEvent.setup();
    const draft = createEmptyFamilyModelDraft();
    draft.bindings[0] = {
      ...draft.bindings[0],
      enabled: true,
      provider_profile_id: profile.id,
      requested_model: 'capability-test-model',
    };

    render(
      <CapabilityBindingEditor
        draft={draft}
        profiles={[profile]}
        busy={false}
        onDraftChange={vi.fn()}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={vi.fn().mockRejectedValue({
          payload: { detail: { code: 'family_model_endpoint_dns_resolution_failed' } },
        })}
      />,
    );

    await user.click(screen.getByRole('button', { name: '测试功能' }));

    const retryButton = await screen.findByRole('button', { name: '测试失败，重试' });
    expect(retryButton).toBeEnabled();
    expect(retryButton).toHaveAttribute(
      'title',
      '无法解析服务地址的域名。请检查域名拼写或 DNS 配置。',
    );
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('shows the provider failure reason returned by a completed capability test', async () => {
    const user = userEvent.setup();
    const draft = createEmptyFamilyModelDraft();
    draft.bindings[0] = {
      ...draft.bindings[0],
      enabled: true,
      provider_profile_id: profile.id,
      requested_model: 'capability-test-model',
    };

    render(
      <CapabilityBindingEditor
        draft={draft}
        profiles={[profile]}
        busy={false}
        onDraftChange={vi.fn()}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={vi.fn().mockResolvedValue({
          status: 'failed',
          detail: '模型服务拒绝了请求（HTTP 400）：invalid_model，模型不存在或不可用',
        })}
      />,
    );

    await user.click(screen.getByRole('button', { name: '测试功能' }));

    expect(await screen.findByText('模型服务拒绝了请求（HTTP 400）：invalid_model，模型不存在或不可用')).toBeVisible();
  });

  it('automatically discovers selectable models from the selected Provider', async () => {
    const user = userEvent.setup();
    const draft = createEmptyFamilyModelDraft();
    draft.bindings[0] = { ...draft.bindings[0], provider_profile_id: profile.id };
    const onDraftChange = vi.fn();
    const onDiscoverModels = vi.fn().mockResolvedValue({
      status: 'reachable',
      models: ['gpt-4.1', 'gpt-4.1-mini'],
    });

    render(
      <CapabilityBindingEditor
        draft={draft}
        profiles={[profile]}
        busy={false}
        onDraftChange={onDraftChange}
        onDiscoverModels={onDiscoverModels}
        onTestCapability={vi.fn().mockResolvedValue({ status: 'succeeded' })}
      />,
    );

    await waitFor(() => expect(onDiscoverModels).toHaveBeenCalledWith(profile.id));
    expect(await screen.findByText('已读取 2 个模型，也可手动输入。')).toBeVisible();

    const modelField = screen.getByRole('combobox', { name: '模型名称' });
    await user.click(modelField);
    await user.click(screen.getByRole('option', { name: 'gpt-4.1-mini' }));

    expect(onDraftChange).toHaveBeenCalledWith(expect.objectContaining({
      bindings: expect.arrayContaining([
        expect.objectContaining({
          capability: 'llm',
          variant_key: 'primary',
          requested_model: 'gpt-4.1-mini',
        }),
      ]),
    }));
  });

  it('selects a Provider through the shared dropdown component', async () => {
    const user = userEvent.setup();
    const onDraftChange = vi.fn();
    render(
      <CapabilityBindingEditor
        draft={createEmptyFamilyModelDraft()}
        profiles={[profile]}
        busy={false}
        onDraftChange={onDraftChange}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={vi.fn().mockResolvedValue({ status: 'succeeded' })}
      />,
    );

    await chooseDropdown(user, '模型服务', /家庭主服务/);

    expect(onDraftChange).toHaveBeenCalledWith(expect.objectContaining({
      bindings: expect.arrayContaining([
        expect.objectContaining({ capability: 'llm', provider_profile_id: profile.id }),
      ]),
    }));
  });

  it('explains purpose-driven image sizing without ineffective overrides', async () => {
    const user = userEvent.setup();
    const onDraftChange = vi.fn();
    render(
      <CapabilityBindingEditor
        draft={createEmptyFamilyModelDraft()}
        profiles={[profile]}
        busy={false}
        onDraftChange={onDraftChange}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={vi.fn().mockResolvedValue({ status: 'succeeded' })}
      />,
    );

    await user.click(screen.getByRole('button', { name: /文生图/ }));
    expect(screen.getByText(/图片尺寸跟随用途自动选择/)).toBeInTheDocument();
    expect(screen.queryByRole('radio', { name: /竖版/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '返回格式' })).not.toBeInTheDocument();
    expect(onDraftChange).not.toHaveBeenCalled();
  });

  it('keeps manual model input available when discovery returns no models', async () => {
    const user = userEvent.setup();
    const draft = createEmptyFamilyModelDraft();
    draft.bindings[0] = { ...draft.bindings[0], provider_profile_id: profile.id };
    const onDraftChange = vi.fn();

    render(
      <CapabilityBindingEditor
        draft={draft}
        profiles={[profile]}
        busy={false}
        onDraftChange={onDraftChange}
        onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
        onTestCapability={vi.fn().mockResolvedValue({ status: 'succeeded' })}
      />,
    );

    const modelField = screen.getByRole('combobox', { name: '模型名称' });
    await user.type(modelField, 'custom-chat-model');

    expect(onDraftChange).toHaveBeenLastCalledWith(expect.objectContaining({
      bindings: expect.arrayContaining([
        expect.objectContaining({ requested_model: 'custom-chat-model' }),
      ]),
    }));
    expect(await screen.findByText('此服务不支持自动读取模型列表，请手动输入模型名称。')).toBeVisible();
  });

  it('renders inline flat LLM pricing with blank cache fallback, live estimate, and shared USD FX sync', async () => {
    const user = userEvent.setup();
    function Harness() {
      const [draft, setDraft] = useState(() => {
        const base = createEmptyFamilyModelDraft();
        base.bindings[0] = { ...base.bindings[0], enabled: true, provider_profile_id: profile.id, requested_model: 'chat-model' };
        base.bindings[2] = { ...base.bindings[2], enabled: true, provider_profile_id: profile.id, requested_model: 'img-model' };
        base.price_rates = [
          { capability: 'llm', variant_key: 'primary', meter: 'uncached_input_tokens', unit_quantity: '1000000', unit_price: '0.44', source_currency: 'CNY', fx_to_cny: '1', reported_model_aliases: [] },
          { capability: 'llm', variant_key: 'primary', meter: 'cached_input_tokens', unit_quantity: '1000000', unit_price: null, source_currency: 'CNY', fx_to_cny: '1', reported_model_aliases: [] },
          { capability: 'llm', variant_key: 'primary', meter: 'output_tokens', unit_quantity: '1000000', unit_price: '2.64', source_currency: 'CNY', fx_to_cny: '1', reported_model_aliases: [] },
          { capability: 'image_generation', variant_key: 'text', meter: 'generated_images', unit_quantity: '1', unit_price: '0.04', source_currency: 'USD', fx_to_cny: '7.25', reported_model_aliases: [] },
        ];
        base.fx_rates = { USD: '7.25' };
        return base;
      });
      return (
        <>
          <InlineModelPricingCard draft={draft} binding={draft.bindings[0]} disabled={false} onDraftChange={setDraft} />
          <output data-testid="img-fx">{draft.price_rates.find((rate) => rate.capability === 'image_generation')?.fx_to_cny}</output>
          <output data-testid="cached-price">{String(draft.price_rates.find((rate) => rate.meter === 'cached_input_tokens')?.unit_price)}</output>
        </>
      );
    }
    render(<Harness />);

    expect(screen.getByLabelText('输入价格 单价')).toHaveValue('0.44');
    expect(screen.getByLabelText('缓存输入 单价')).toHaveValue('');
    expect(screen.getByLabelText('输出价格 单价')).toHaveValue('2.64');
    expect(screen.getByText(/参考单次（20K 输入 \/ 2K 输出）约/)).toBeVisible();
    expect(screen.queryByText('计价数量')).not.toBeInTheDocument();

    // Switch to USD and edit shared family FX rate — syncs to all USD models.
    await user.click(screen.getByRole('button', { name: '$ 美元' }));
    const fxInput = screen.getByLabelText('家庭共用汇率');
    expect(fxInput).toHaveValue('7.25');
    await user.clear(fxInput);
    await user.type(fxInput, '7.35');
    await user.tab();
    expect(screen.getByTestId('img-fx')).toHaveTextContent('7.35');

    // Explicit 0 in cached input stays '0' (free); clearing returns null (fallback).
    const cachedInput = screen.getByLabelText('缓存输入 单价');
    await user.type(cachedInput, '0');
    expect(screen.getByTestId('cached-price')).toHaveTextContent('0');
    await user.clear(cachedInput);
    expect(screen.getByTestId('cached-price')).toHaveTextContent('null');
  });

  it('switches rerank inline billing between per-million tokens and per-thousand requests', async () => {
    const user = userEvent.setup();
    function Harness() {
      const [draft, setDraft] = useState(() => {
        const base = createEmptyFamilyModelDraft();
        base.bindings = base.bindings.map((binding) => (
          binding.capability === 'rerank'
            ? { ...binding, enabled: true, provider_profile_id: profile.id, requested_model: 'gte-rerank-v2' }
            : binding
        ));
        base.price_rates = normalizeFamilyModelPriceRates(base.bindings, []);
        return base;
      });
      const rerankBinding = draft.bindings.find((binding) => binding.capability === 'rerank')!;
      return (
        <>
          <InlineModelPricingCard draft={draft} binding={rerankBinding} disabled={false} onDraftChange={setDraft} title="精排模型计价" />
          <output data-testid="rerank-scheme">{rerankBinding.billing_scheme_key}</output>
          <output data-testid="rerank-meter">{draft.price_rates.find((rate) => rate.capability === 'rerank')?.meter}</output>
        </>
      );
    }
    render(<Harness />);

    expect(screen.getByTestId('rerank-scheme')).toHaveTextContent('rerank-token-v1');
    expect(screen.getByTestId('rerank-meter')).toHaveTextContent('input_tokens');
    await user.click(screen.getByRole('button', { name: '按千次请求' }));
    expect(screen.getByTestId('rerank-scheme')).toHaveTextContent('rerank-request-v1');
    expect(screen.getByTestId('rerank-meter')).toHaveTextContent('rerank_requests');
  });

  it('shows automatic zero defaults and blank cache fallback on newly enabled LLM without quantity inputs', () => {
    function Harness() {
      const [draft, setDraft] = useState(() => {
        const empty = createEmptyFamilyModelDraft();
        empty.bindings[0] = { ...empty.bindings[0], enabled: true, provider_profile_id: profile.id, requested_model: 'chat-model' };
        empty.price_rates = normalizeFamilyModelPriceRates(empty.bindings, []);
        return empty;
      });
      return <InlineModelPricingCard draft={draft} binding={draft.bindings[0]} disabled={false} onDraftChange={setDraft} />;
    }
    render(<Harness />);

    expect(screen.getByLabelText('输入价格 单价')).toHaveValue('0');
    expect(screen.getByLabelText('缓存输入 单价')).toHaveValue('');
    expect(screen.getByLabelText('输出价格 单价')).toHaveValue('0');
    expect(screen.queryByText('计价数量')).not.toBeInTheDocument();
  });

  it('summarizes readiness first and shows price coverage beside each model', () => {
    const draft = createEmptyFamilyModelDraft();
    draft.bindings = draft.bindings.map((binding) => {
      if (binding.capability === 'llm' && binding.variant_key === 'primary') {
        return {
          ...binding,
          enabled: true,
          provider_profile_id: profile.id,
          requested_model: 'chat-model',
        };
      }
      if (binding.capability === 'image_generation' && binding.variant_key === 'text') {
        return {
          ...binding,
          enabled: true,
          provider_profile_id: profile.id,
          requested_model: 'image-model',
        };
      }
      return binding;
    });
    draft.price_rates = normalizeFamilyModelPriceRates(draft.bindings, []).map((rate) => (
      rate.capability === 'llm' ? { ...rate, unit_price: '1' } : rate
    ));
    const validation: FamilyModelDraftValidation = {
      valid: true,
      draft_version_number: 2,
      errors: [],
      config_checksum: 'config-checksum',
      price_checksum: 'price-checksum',
    };
    render(
      <ConfigurationCheck
        settings={settings}
        serverDraft={{
          base_config_revision_id: null,
          draft_version_number: 2,
          payload: draft,
          validation_status: 'valid',
          validation_errors: [],
          updated_at: '2026-08-19T10:00:00Z',
        }}
        draft={draft}
        validation={validation}
        busyAction={null}
        errorMessage={null}
        onValidate={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    expect(screen.getByRole('heading', { name: '模型服务' })).toBeVisible();
    expect(screen.getByRole('heading', { name: '功能与价格' })).toBeVisible();
    expect(screen.getByRole('heading', { name: '智能搜索' })).toBeVisible();

    expect(screen.getByRole('heading', { name: '配置检查' })).toBeVisible();
    expect(screen.getByText(/检查结果只用于提醒/)).toBeVisible();
    expect(screen.getByRole('heading', { name: '配置状态良好' })).toBeVisible();
    expect(screen.getByText('2 项功能已就绪')).toBeVisible();

    const llmRow = screen.getByRole('article', { name: '对话与图片理解 主用' });
    expect(within(llmRow).getByText('家庭主服务 · chat-model')).toBeVisible();
    expect(within(llmRow).getByText('价格已填写')).toBeVisible();
    expect(within(llmRow).getByText('3/3 项')).toBeVisible();

    const imageRow = screen.getByRole('article', { name: '图片生成 文字生成' });
    expect(within(imageRow).getByText('按 0 元计入费用')).toBeVisible();
    expect(within(imageRow).getByText('0/1 项')).toBeVisible();
    expect(screen.queryByText('价格设置可用')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('当前密码')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('我已核对能力、价格和搜索影响')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '发布配置' })).not.toBeInTheDocument();
  });

  it('places authoritative validation reminders in the top status summary', () => {
    const draft = createEmptyFamilyModelDraft();
    const validation: FamilyModelDraftValidation = {
      valid: false,
      draft_version_number: 3,
      errors: [
        { code: 'family_model_provider_required', field: 'bindings.0' },
        { code: 'family_model_requested_model_required', field: 'bindings.0' },
      ],
      config_checksum: null,
      price_checksum: null,
    };

    render(
      <ConfigurationCheck
        settings={settings}
        serverDraft={{
          base_config_revision_id: null,
          draft_version_number: 3,
          payload: draft,
          validation_status: 'invalid',
          validation_errors: validation.errors,
          updated_at: '2026-08-19T10:00:00Z',
        }}
        draft={draft}
        validation={validation}
        busyAction={null}
        errorMessage={null}
        onValidate={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    expect(screen.getByRole('heading', { name: '还有 2 项需要完善' })).toBeVisible();
    expect(screen.getByText('检查只做提醒，当前可用配置不会被覆盖。')).toBeVisible();
  });

  it('lists actionable validation issues for real backend codes and jumps straight to the target section', async () => {
    const user = userEvent.setup();
    const onSelectSection = vi.fn();
    const draft = createEmptyFamilyModelDraft();
    const validation: FamilyModelDraftValidation = {
      valid: false,
      draft_version_number: 3,
      errors: [
        { code: 'family_model_credentials_missing', field: 'bindings.0' },
        { code: 'family_model_provider_disabled', field: 'bindings.0' },
        { code: 'family_model_provider_protocol_unsupported', field: 'bindings.0' },
        { code: 'family_search_profile_not_found', field: 'search_profile_id' },
        { code: 'family_search_profile_locked', field: 'search_profile_id' },
      ],
      config_checksum: null,
      price_checksum: null,
    };

    render(
      <ConfigurationCheck
        settings={settings}
        serverDraft={{
          base_config_revision_id: null,
          draft_version_number: 3,
          payload: draft,
          validation_status: 'invalid',
          validation_errors: validation.errors,
          updated_at: '2026-08-19T10:00:00Z',
        }}
        draft={draft}
        validation={validation}
        busyAction={null}
        errorMessage={null}
        onValidate={vi.fn().mockResolvedValue(undefined)}
        onSelectSection={onSelectSection}
      />,
    );

    const list = screen.getByRole('list', { name: '需要完善的配置项' });
    expect(within(list).getByText(/尚未配置 API 密钥/)).toBeVisible();
    expect(within(list).getByText(/不存在或已停用/)).toBeVisible();
    expect(within(list).getByText(/不支持当前功能协议/)).toBeVisible();
    expect(within(list).getByText(/智能搜索尚未完成配置/)).toBeVisible();
    expect(within(list).getByText(/当前搜索配置已锁定/)).toBeVisible();
    const buttons = within(list).getAllByRole('button', { name: '前往修改' });
    await user.click(buttons[0]);
    expect(onSelectSection).toHaveBeenCalledWith('providers');
    await user.click(buttons[2]);
    expect(onSelectSection).toHaveBeenCalledWith('capabilities', 'llm:primary');
    await user.click(buttons[3]);
    expect(onSelectSection).toHaveBeenCalledWith('search');
  });

  it('keeps replacement target summary visible after submit, restores it on cancel failure, and offers price shortcut when rates are empty', async () => {
    const user = userEvent.setup();
    const onSelectSection = vi.fn();
    const emptyRatesDraft = createEmptyFamilyModelDraft();
    emptyRatesDraft.search_profile_id = 'search-profile-active';
    emptyRatesDraft.price_rates = [];

    const pricedDraft = createEmptyFamilyModelDraft();
    pricedDraft.search_profile_id = 'search-profile-active';
    pricedDraft.bindings = pricedDraft.bindings.map((binding) => (
      binding.capability === 'embedding'
        ? { ...binding, enabled: true, provider_profile_id: profile.id, requested_model: 'text-embedding-v3' }
        : binding
    ));
    pricedDraft.price_rates = normalizeFamilyModelPriceRates(pricedDraft.bindings, []);

    const previewSearchReplacement = vi.fn().mockResolvedValue({
      document_count: 40,
      conservative_estimated_cost_cny: '0.02',
      confirmation_checksum: 'chk-1',
    });
    const createSearchReplacement = vi.fn().mockResolvedValue({
      profile_id: 'search-profile-new',
      status: 'provisioning',
      total_documents: 40,
      indexed_documents: 10,
      failed_documents: 0,
      budget_blocked_documents: 0,
      retryable: false,
      created_at: '2026-08-19T10:00:00Z',
      activated_at: null,
    });
    const cancelSearchReplacement = vi.fn().mockRejectedValue(new Error('network error'));

    function Wrapper(props: { initialDraft: typeof emptyRatesDraft }) {
      const [replacementProfileId, setReplacementProfileId] = useState<string | null>(null);
      const [replacement, setReplacement] = useState<React.ComponentProps<typeof SearchProfilePanel>['searchReplacement']>(null);
      return (
        <SearchProfilePanel
          settings={{ ...settings, active_search_profile_id: 'search-profile-active' }}
          draft={props.initialDraft}
          busyAction={null}
          searchReplacement={replacement}
          replacementProfileId={replacementProfileId}
          actions={{
            previewSearchReplacement,
            createSearchReplacement: async (payload: unknown) => {
              const result = await createSearchReplacement(payload);
              setReplacement(result);
              return result;
            },
            retrySearchReplacement: vi.fn().mockResolvedValue(undefined),
            cancelSearchReplacement,
          } as unknown as React.ComponentProps<typeof SearchProfilePanel>['actions']}
          onReplacementProfileIdChange={setReplacementProfileId}
          onDraftChange={vi.fn()}
          onConfirmInitialSearchIndex={vi.fn().mockResolvedValue(undefined)}
          onSelectSection={onSelectSection}
          onDiscoverModels={vi.fn().mockResolvedValue({ status: 'reachable', models: ['text-embedding-v4'] })}
          onTestCapability={vi.fn().mockResolvedValue({ status: 'succeeded' })}
        />
      );
    }

    const { unmount } = render(<Wrapper initialDraft={emptyRatesDraft} />);
    await user.click(screen.getByRole('button', { name: '更换搜索模型' }));
    expect(screen.getByText(/请先在「向量模型计价」中为智能搜索配置单价/)).toBeVisible();
    await user.click(screen.getByRole('button', { name: '返回填写价格' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    unmount();

    render(<Wrapper initialDraft={pricedDraft} />);
    await user.click(screen.getByRole('button', { name: '更换搜索模型' }));
    await chooseDropdown(user, '新的模型服务', /家庭主服务/);
    const modelInput = screen.getByRole('combobox', { name: '新的搜索模型' });
    await user.clear(modelInput);
    await user.type(modelInput, 'text-embedding-v4');
    await user.click(screen.getByRole('button', { name: '测试模型' }));
    await screen.findByRole('button', { name: '测试成功' });
    await user.click(screen.getByRole('button', { name: '查看更新范围' }));
    await screen.findByText('预计更新 40 项家庭内容的搜索数据');
    await user.type(screen.getByLabelText('当前密码'), 'password');
    await user.click(screen.getByLabelText(/我确认更换搜索模型/));
    await user.click(screen.getByRole('button', { name: '确认并开始更新' }));

    expect(await screen.findByText('正在准备的新模型')).toBeVisible();
    expect(screen.getByText('text-embedding-v4')).toBeVisible();

    await user.click(screen.getByRole('button', { name: '取消更新' }));
    await waitFor(() => expect(cancelSearchReplacement).toHaveBeenCalledTimes(1));
    expect(screen.getByText('正在准备的新模型')).toBeVisible();
    expect(screen.getByText('text-embedding-v4')).toBeVisible();
  });
});

it('offers a bounded audio preview from the completed speech test', async () => {
  const user = userEvent.setup();
  const draft = createEmptyFamilyModelDraft();
  draft.bindings = draft.bindings.map((binding) => binding.capability === 'tts'
    ? { ...binding, enabled: true, provider_profile_id: profile.id, requested_model: 'speech-model' } : binding);
  const testCapability = vi.fn().mockResolvedValue({ status: 'succeeded', audio_preview_data_url: 'data:audio/mpeg;base64,SUQz' });
  render(<CapabilityBindingEditor draft={draft} profiles={[profile]} busy={false} onDraftChange={vi.fn()}
    onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })} onTestCapability={testCapability} />);
  await user.click(screen.getByRole('button', { name: '测试功能' }));
  expect(await screen.findByLabelText('测试音色试听')).toHaveAttribute('src', 'data:audio/mpeg;base64,SUQz');
  expect(testCapability).toHaveBeenCalledWith('tts', 'default', true);
});

it('exposes named keyboard-operable vision pill and advanced streaming/cache switches with descriptions', async () => {
  const user = userEvent.setup();
  function Editor() {
    const [draft, setDraft] = useState(createEmptyFamilyModelDraft());
    return <CapabilityBindingEditor draft={draft} profiles={[profile]} busy={false} onDraftChange={setDraft}
      onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })} onTestCapability={vi.fn()} />;
  }
  render(<Editor />);
  const vision = screen.getByRole('button', { name: '图片理解' });
  expect(vision).toHaveAttribute('aria-pressed', 'false');
  vision.focus();
  await user.keyboard(' ');
  expect(vision).toHaveAttribute('aria-pressed', 'true');
  await user.click(screen.getByText('高级设置', { exact: true }));
  const streaming = screen.getByRole('checkbox', { name: '支持增量文本输出' });
  expect(streaming).toBeChecked();
  const cache = screen.getByRole('checkbox', { name: '提示词缓存' });
  expect(cache).toBeChecked();
  expect(cache).toHaveAccessibleDescription('发送缓存标识，是否命中由服务决定。');
  cache.focus();
  await user.keyboard(' ');
  expect(cache).not.toBeChecked();
});

it('configures and probes llm:fast independently from llm:primary and shows fallback hints across editors', async () => {
  const user = userEvent.setup();
  const dashscopeProfile: FamilyModelProviderProfile = {
    ...profile,
    id: 'profile-dashscope',
    display_name: 'DashScope 轻量服务',
    adapter_kind: 'dashscope',
    api_base_url: 'https://dashscope.aliyuncs.com/api/v1',
  };
  const baseDraft = createEmptyFamilyModelDraft();
  baseDraft.bindings = baseDraft.bindings.map((binding) => {
    if (binding.capability === 'llm' && binding.variant_key === 'primary') {
      return {
        ...binding,
        enabled: true,
        provider_profile_id: profile.id,
        requested_model: 'gpt-5',
        runtime_protocol: 'responses',
      };
    }
    return binding;
  });

  const onTestCapability = vi.fn().mockResolvedValue({
    capability: 'llm',
    variant_key: 'fast',
    status: 'succeeded',
    detail: '工具调用协议通过；未测试图片理解或最大回复长度。',
    checked_at: '2026-12-03T10:00:00Z',
  });

  function FastEditorHarness() {
    const [draftState, setDraftState] = useState(baseDraft);
    return (
      <>
        <CapabilityBindingEditor
          draft={draftState}
          profiles={[profile, dashscopeProfile]}
          busy={false}
          onDraftChange={setDraftState}
          onDiscoverModels={vi.fn().mockResolvedValue({ status: 'ready', models: ['qwen-turbo'] })}
          onTestCapability={onTestCapability}
        />
        <ConfigurationCheck
          settings={{ ...settings, provider_profiles: [profile, dashscopeProfile] }}
          serverDraft={{
            base_config_revision_id: null,
            draft_version_number: 1,
            payload: draftState,
            validation_status: 'valid',
            validation_errors: [],
            updated_at: null,
          }}
          draft={draftState}
          validation={null}
          busyAction={null}
          errorMessage={null}
          onValidate={vi.fn().mockResolvedValue(undefined)}
        />
      </>
    );
  }

  render(<FastEditorHarness />);

  // Disabled llm:fast explains auto-fallback in ConfigurationCheck
  expect(screen.getByText('未启用（将自动回落主用模型）')).toBeVisible();

  // Select 「快速对话」 in Master-Detail sidebar
  await user.click(screen.getByRole('button', { name: /快速对话/ }));
  expect(screen.getByText(/未启用时，做菜页快捷问答与跨轮对话摘要会自动回落到主用模型/)).toBeVisible();

  // Enable llm:fast, select DashScope (different adapter/protocol from OpenAI Responses primary)
  const fastSlot = screen.getByRole('heading', { name: '快速对话' }).closest('[data-slot-key="llm:fast"]') as HTMLElement;
  await user.click(within(fastSlot).getByRole('checkbox', { name: '未启用' }));
  await chooseDropdown(user, '模型服务', /DashScope 轻量服务/);
  const modelCombo = within(fastSlot).getByRole('combobox', { name: '模型名称' });
  await user.clear(modelCombo);
  await user.type(modelCombo, 'qwen-turbo');

  // No protocol mismatch error despite primary using OpenAI Responses
  expect(within(fastSlot).queryByText(/请求协议需要与主用模型一致/)).not.toBeInTheDocument();
  expect(within(fastSlot).getByText(/快速模型可独立选择服务商与请求协议/)).toBeVisible();

  // Probe llm:fast directly
  await user.click(within(fastSlot).getByRole('button', { name: '测试功能' }));
  expect(onTestCapability).toHaveBeenCalledWith('llm', 'fast', true);
  expect(await within(fastSlot).findByText('工具调用协议通过；未测试图片理解或最大回复长度。')).toBeVisible();
  expect(within(fastSlot).getByRole('button', { name: '测试成功' })).toBeEnabled();
});

it('resolves server validation binding indices against serverDraft order rather than reordered local draft', async () => {
  const user = userEvent.setup();
  const localDraft = createEmptyFamilyModelDraft();
  // Simulate backend _identity_sort_key alphabetical order (embedding first, llm after image_generation)
  // on a legacy 9-binding server draft missing llm:fast.
  const serverOrderedBindings = [
    ...localDraft.bindings.filter((binding) => !(binding.capability === 'llm' && binding.variant_key === 'fast')),
  ].sort((left, right) => (
    left.capability.localeCompare(right.capability)
    || left.variant_key.localeCompare(right.variant_key)
  ));
  const embeddingIdx = serverOrderedBindings.findIndex((binding) => binding.capability === 'embedding');
  const llmPrimaryIdx = serverOrderedBindings.findIndex((binding) => binding.capability === 'llm' && binding.variant_key === 'primary');
  expect(embeddingIdx).toBe(0);
  expect(llmPrimaryIdx).toBeGreaterThan(0);

  const onSelectSection = vi.fn();
  render(
    <ConfigurationCheck
      settings={settings}
      serverDraft={{
        base_config_revision_id: null,
        draft_version_number: 3,
        payload: {
          ...localDraft,
          bindings: serverOrderedBindings,
        },
        validation_status: 'invalid',
        validation_errors: [
          { code: 'family_model_requested_model_required', field: `bindings.${embeddingIdx}` },
          { code: 'family_model_requested_model_required', field: `bindings.${llmPrimaryIdx}` },
        ],
        updated_at: null,
      }}
      draft={localDraft}
      validation={null}
      busyAction={null}
      errorMessage={null}
      onValidate={vi.fn().mockResolvedValue(undefined)}
      onSelectSection={onSelectSection}
    />,
  );

  const issues = screen.getAllByRole('listitem');
  expect(issues[0]).toHaveTextContent('智能搜索（搜索）：尚未填写模型名称。');
  expect(issues[1]).toHaveTextContent('对话与图片理解（主用）：尚未填写模型名称。');

  await user.click(within(issues[0]).getByRole('button', { name: '前往修改' }));
  expect(onSelectSection).toHaveBeenNthCalledWith(1, 'search');

  await user.click(within(issues[1]).getByRole('button', { name: '前往修改' }));
  expect(onSelectSection).toHaveBeenNthCalledWith(2, 'capabilities', 'llm:primary');
});

it('toggles supports_reasoning_effort, renders persisted reasoning profile summary, and clears it when model changes', async () => {
  const user = userEvent.setup();
  const baseDraft = createEmptyFamilyModelDraft();
  const initialDraft: FamilyModelSettingsDraft = {
    ...baseDraft,
    bindings: baseDraft.bindings.map((binding) => (
      binding.capability === 'llm' && binding.variant_key === 'primary'
        ? {
          ...binding,
          enabled: true,
          provider_profile_id: profile.id,
          requested_model: 'gpt-6-astra',
          supports_reasoning_effort: true,
          reasoning_profile: {
            target_fingerprint: 'a'.repeat(64),
            supported: true,
            protocol_flavor: 'reasoning_effort',
            fast_effort: 'none',
            standard_effort: 'medium',
            deep_effort: 'high',
            supports_summary: false,
            returns_reasoning_text: true,
            probed_at: '2026-12-04T02:00:00Z',
          },
        }
        : binding
    )),
  };

  function Harness() {
    const [draft, setDraft] = useState(initialDraft);
    return (
      <CapabilityBindingEditor
        draft={draft}
        profiles={[profile]}
        busy={false}
        onDraftChange={setDraft}
        onDiscoverModels={vi.fn().mockResolvedValue({
          status: 'reachable',
          detail: null,
          checked_at: '2026-12-04T02:00:00Z',
          latency_ms: 20,
          profile_version_number: 1,
          models: ['gpt-6-astra', 'gpt-6-mini'],
        })}
        onTestCapability={vi.fn().mockResolvedValue({
          capability: 'llm',
          variant_key: 'primary',
          status: 'succeeded',
          detail: '工具调用协议通过。 已识别思考档位：关闭思考 / medium / high（支持展示思考过程）。',
          checked_at: '2026-12-04T02:05:00Z',
        })}
      />
    );
  }

  render(<Harness />);
  const primarySlot = screen.getByRole('heading', { name: '主用对话' }).closest('[data-slot-key="llm:primary"]') as HTMLElement;
  expect(within(primarySlot).getByText(/已探测思考档位：关闭思考 \/ medium \/ high（支持展示思考过程）/)).toBeVisible();

  const toggle = within(primarySlot).getByRole('button', { name: '思考强度调节' });
  expect(toggle).toHaveAttribute('aria-pressed', 'true');

  // Changing the model clears stale persisted reasoning profile until re-tested.
  const modelCombo = within(primarySlot).getByRole('combobox', { name: '模型名称' });
  await user.clear(modelCombo);
  await user.type(modelCombo, 'gpt-6-mini');
  expect(within(primarySlot).getByText(/尚未探测思考档位；请点击右侧“测试功能”自动识别并保存/)).toBeVisible();
});

it('omits unset fast_effort instead of displaying phantom 默认 in persisted reasoning profile summary', () => {
  const baseDraft = createEmptyFamilyModelDraft();
  const draftWithNoFast: FamilyModelSettingsDraft = {
    ...baseDraft,
    bindings: baseDraft.bindings.map((binding) => (
      binding.capability === 'llm' && binding.variant_key === 'primary'
        ? {
          ...binding,
          enabled: true,
          provider_profile_id: profile.id,
          requested_model: 'qwen-reasoning-nofast',
          supports_reasoning_effort: true,
          reasoning_profile: {
            target_fingerprint: 'b'.repeat(64),
            supported: true,
            protocol_flavor: 'dashscope_hybrid',
            fast_effort: null,
            standard_effort: 'medium',
            deep_effort: 'high',
            supports_summary: false,
            returns_reasoning_text: true,
            probed_at: '2026-12-04T02:00:00Z',
          },
        }
        : binding
    )),
  };
  render(
    <CapabilityBindingEditor
      draft={draftWithNoFast}
      profiles={[profile]}
      busy={false}
      onDraftChange={vi.fn()}
      onDiscoverModels={vi.fn().mockResolvedValue({
        status: 'reachable',
        detail: null,
        checked_at: '2026-12-04T02:00:00Z',
        latency_ms: 10,
        profile_version_number: 1,
        models: ['qwen-reasoning-nofast'],
      })}
      onTestCapability={vi.fn()}
    />,
  );
  const primarySlot = screen.getByRole('heading', { name: '主用对话' }).closest('[data-slot-key="llm:primary"]') as HTMLElement;
  expect(within(primarySlot).getByText(/已探测思考档位：medium \/ high（支持展示思考过程）/)).toBeVisible();
  expect(within(primarySlot).queryByText(/默认 \/ medium/)).not.toBeInTheDocument();
});

it('formats enable_thinking_false as 关闭思考 in persisted reasoning profile summary', () => {
  const baseDraft = createEmptyFamilyModelDraft();
  const draft: FamilyModelSettingsDraft = {
    ...baseDraft,
    bindings: baseDraft.bindings.map((binding) => (
      binding.capability === 'llm' && binding.variant_key === 'primary'
        ? {
          ...binding,
          enabled: true,
          provider_profile_id: profile.id,
          requested_model: 'deepseek-v4.1-flash',
          supports_reasoning_effort: true,
          reasoning_profile: {
            target_fingerprint: 'c'.repeat(64),
            supported: true,
            protocol_flavor: 'reasoning_effort',
            fast_effort: 'enable_thinking_false',
            standard_effort: 'low',
            deep_effort: 'max',
            supports_summary: false,
            returns_reasoning_text: true,
            probed_at: '2026-12-11T08:00:00Z',
          },
        }
        : binding
    )),
  };

  render(
    <CapabilityBindingEditor
      draft={draft}
      profiles={[profile]}
      busy={false}
      onDraftChange={vi.fn()}
      onDiscoverModels={vi.fn().mockResolvedValue({
        status: 'reachable',
        detail: null,
        checked_at: '2026-12-11T08:00:00Z',
        latency_ms: 10,
        profile_version_number: 1,
        models: ['deepseek-v4.1-flash'],
      })}
      onTestCapability={vi.fn()}
    />,
  );
  const primarySlot = screen.getByRole('heading', { name: '主用对话' }).closest('[data-slot-key="llm:primary"]') as HTMLElement;
  expect(within(primarySlot).getByText(/已探测思考档位：关闭思考 \/ low \/ max（支持展示思考过程）/)).toBeVisible();
  expect(within(primarySlot).queryByText(/enable_thinking_false/)).not.toBeInTheDocument();
});

it('supports DashScope region presets and auto-derived WS URL in ProviderProfileEditor', async () => {
  const user = userEvent.setup();
  const onCreate = vi.fn().mockResolvedValue({ id: 'profile-ds-sg' });
  render(
    <ProviderProfileEditor
      profiles={[]}
      settingsVersionNumber={1}
      selectedProfileId={null}
      busy={false}
      onSelectProfile={vi.fn()}
      onCreate={onCreate}
      onPatch={vi.fn()}
      onRotate={vi.fn()}
      onCheck={vi.fn()}
    />,
  );

  await user.type(screen.getByLabelText('服务名称'), '百炼新加坡');
  await chooseDropdown(user, '连接方式', /DashScope/);
  expect(screen.getByLabelText('API 地址')).toHaveValue('https://dashscope.aliyuncs.com/api/v1');

  await user.click(screen.getByRole('button', { name: '国际新加坡' }));
  expect(screen.getByLabelText('API 地址')).toHaveValue('https://dashscope-intl.aliyuncs.com/api/v1');
  await user.type(screen.getByLabelText('API 密钥'), 'sk-sg-secret');
  await user.click(screen.getByRole('button', { name: '保存服务' }));

  expect(onCreate).toHaveBeenCalledWith(expect.objectContaining({
    display_name: '百炼新加坡',
    adapter_kind: 'dashscope',
    dashscope_region: 'intl-singapore',
    api_key: 'sk-sg-secret',
  }));
});

it('probes embedding dimensions and offers one-click adopt on dimension mismatch', async () => {
  const user = userEvent.setup();
  const draft = createEmptyFamilyModelDraft();
  const onTestCapability = vi.fn().mockResolvedValue({
    capability: 'embedding',
    variant_key: 'search',
    status: 'failed',
    detail: '服务返回 1024 维向量，与当前配置的 1536 维不一致；可一键采用实测维度 1024 维。',
    detected_embedding_dimensions: 1024,
    checked_at: '2026-12-10T10:00:00Z',
  });
  render(
    <SearchProfilePanel
      settings={settings}
      draft={draft}
      busyAction={null}
      searchReplacement={null}
      replacementProfileId={null}
      actions={{} as React.ComponentProps<typeof SearchProfilePanel>['actions']}
      onReplacementProfileIdChange={vi.fn()}
      onDraftChange={vi.fn()}
      onConfirmInitialSearchIndex={vi.fn().mockResolvedValue(undefined)}
      onDiscoverModels={vi.fn().mockResolvedValue({ status: 'not_supported', models: [] })}
      onTestCapability={onTestCapability}
    />,
  );

  const embeddingSlot = screen.getByRole('heading', { name: '向量检索' }).closest('[data-slot-key="embedding:search"]') as HTMLElement;
  await user.click(within(embeddingSlot).getByRole('checkbox', { name: '未启用' }));
  await user.click(within(embeddingSlot).getByRole('button', { name: '模型服务' }));
  await user.click(screen.getByRole('option', { name: /家庭主服务/ }));
  await user.type(within(embeddingSlot).getByLabelText('模型名称'), 'bge-m3');

  await user.click(within(embeddingSlot).getByRole('button', { name: '探测实测维度' }));
  await waitFor(() => expect(onTestCapability).toHaveBeenCalledWith(
    'embedding',
    'search',
    true,
    expect.objectContaining({
      provider_profile_id: profile.id,
      requested_model: 'bge-m3',
      dimensions: 1536,
      send_dimensions: true,
    }),
  ));

  const adoptButton = await within(embeddingSlot).findByRole('button', { name: '采用实测维度（1024 维）' });
  await user.click(adoptButton);
  expect(within(embeddingSlot).getByLabelText('模型维度')).toHaveValue('1024');
});

it('allows typing decimals like 0.44 and 2.64 and keeps invalid input error visible in PriceMoneyInput without snapping back', async () => {
  const user = userEvent.setup();
  function PricingHarness() {
    const [draft, setDraft] = useState<FamilyModelSettingsDraft>(() => {
      const base = createEmptyFamilyModelDraft();
      const bindings = base.bindings.map((binding) => (
        binding.capability === 'llm' && binding.variant_key === 'primary'
          ? { ...binding, enabled: true, provider_profile_id: profile.id, requested_model: 'gpt-5' }
          : binding
      ));
      return {
        ...base,
        bindings,
        price_rates: normalizeFamilyModelPriceRates(bindings, [], {}),
      };
    });
    const primary = draft.bindings.find((b) => b.capability === 'llm' && b.variant_key === 'primary')!;
    return (
      <InlineModelPricingCard
        draft={draft}
        binding={primary}
        disabled={false}
        onDraftChange={setDraft}
      />
    );
  }

  render(<PricingHarness />);
  const inputPriceField = screen.getByLabelText('输入价格 单价');
  const outputPriceField = screen.getByLabelText('输出价格 单价');

  // Clear initial "0" and type "0.44" character by character without "." being overwritten.
  await user.clear(inputPriceField);
  expect(inputPriceField).toHaveValue('');
  await user.type(inputPriceField, '0.44');
  expect(inputPriceField).toHaveValue('0.44');

  // Clear and type "2.64" in output price without collapsing to "264".
  await user.clear(outputPriceField);
  await user.type(outputPriceField, '2.64');
  expect(outputPriceField).toHaveValue('2.64');

  // Typing invalid text preserves the text and displays the validation alert instead of snapping back.
  await user.clear(inputPriceField);
  await user.type(inputPriceField, 'abc');
  expect(inputPriceField).toHaveValue('abc');
  expect(screen.getByRole('alert')).toBeInTheDocument();

  // Blurring an empty required price resets display to "0".
  await user.clear(inputPriceField);
  await user.tab();
  expect(inputPriceField).toHaveValue('0');
});
