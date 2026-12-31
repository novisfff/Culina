// @vitest-environment jsdom

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import type { FamilyDetail } from '../../api/types';
import { emptyImages } from '../../lib/ui';
import { FamilySettings, type FamilyOverlayMode, type FamilySettingsProps } from './FamilySettings';
import type { FamilyActivityQueryState } from './FamilyActivityViewerModel';
import { tokenizeFamilyFoodContext } from './useFamilySettingsState';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

beforeEach(() => {
  // jsdom's default window.scrollTo logs "Not implemented"; stub for mobile activity page mounts.
  Object.defineProperty(window, 'scrollTo', {
    configurable: true,
    writable: true,
    value: vi.fn(),
  });
});

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
  vi.restoreAllMocks();
});

const family: FamilyDetail = {
  id: 'family-1',
  name: '温暖一家',
  motto: '认真吃饭',
  location: '上海',
  food_preferences: [],
  food_avoidances: [],
  created_at: '2026-07-10T00:00:00Z',
  updated_at: '2026-07-10T00:00:00Z',
};

function emptyActivityQuery(overrides: Partial<FamilyActivityQueryState> = {}): FamilyActivityQueryState {
  return {
    data: [],
    isLoading: false,
    isError: false,
    isFetching: false,
    refetch: vi.fn(),
    ...overrides,
  };
}

function buildProps(overrides: Partial<FamilySettingsProps> = {}): FamilySettingsProps {
  return {
    family,
    members: [],
    currentUser: null,
    membership: null,
    isOwner: true,
    familyStatCards: [],
    currentUserRecentLogs: 0,
    activityQuery: emptyActivityQuery(),
    isPhoneViewport: false,
    overlayMode: 'family',
    familyForm: {
      name: family.name,
      motto: family.motto,
      location: family.location,
      foodPreferences: '',
      foodAvoidances: '',
      imagePrompt: '',
      images: emptyImages(),
    },
    inviteForm: { username: '', displayName: '', password: '', role: 'Member', email: '' },
    profileForm: { displayName: '', email: '', phone: '', avatarPrompt: '', avatarImages: emptyImages() },
    memberEditForm: { memberId: '', displayName: '', email: '', phone: '' },
    passwordForm: { currentPassword: '', newPassword: '', confirmPassword: '' },
    isCreatingMember: false,
    isUpdatingProfile: false,
    isUpdatingMember: false,
    isUpdatingPassword: false,
    isUpdatingFamily: false,
    profileImageControls: {
      isGenerating: false,
      isPromptOpen: false,
      onPromptOpen: vi.fn(),
      onPromptClose: vi.fn(),
      onUploadDirect: vi.fn(),
      onGenerateText: vi.fn(),
      onReset: vi.fn(),
    },
    familyImageControls: {
      isGenerating: false,
      isPromptOpen: false,
      onPromptOpen: vi.fn(),
      onPromptClose: vi.fn(),
      onUploadDirect: vi.fn(),
      onGenerateText: vi.fn(),
      onReset: vi.fn(),
    },
    resolveAssetUrl: (url) => url,
    onOverlayChange: vi.fn(),
    onNavigate: vi.fn(),
    onMemberEdit: vi.fn(),
    onInviteFormChange: vi.fn(),
    onProfileFormChange: vi.fn(),
    onMemberEditFormChange: vi.fn(),
    onPasswordFormChange: vi.fn(),
    onFamilyFormChange: vi.fn(),
    onInviteSubmit: vi.fn((event) => event.preventDefault()),
    onProfileSubmit: vi.fn((event) => event.preventDefault()),
    onMemberEditSubmit: vi.fn((event) => event.preventDefault()),
    onPasswordSubmit: vi.fn((event) => event.preventDefault()),
    onFamilySubmit: vi.fn((event) => event.preventDefault()),
    ...overrides,
  };
}

function renderSettings(props: Partial<FamilySettingsProps> = {}) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
  act(() => {
    root?.render(
      <QueryClientProvider client={client}>
        <FamilySettings {...buildProps(props)} />
      </QueryClientProvider>
    );
  });
  return container;
}

function rerenderSettings(props: Partial<FamilySettingsProps> = {}) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  act(() => {
    root?.render(
      <QueryClientProvider client={client}>
        <FamilySettings {...buildProps(props)} />
      </QueryClientProvider>
    );
  });
}

function buttonByText(view: ParentNode, label: string) {
  const button = Array.from(view.querySelectorAll('button')).find(
    (candidate) => candidate.textContent?.trim() === label,
  );
  if (!button) throw new Error(`button not found: ${label}`);
  return button as HTMLButtonElement;
}

describe('FamilySettings food context', () => {
  it('tokenizes comma and newline separated values with stable deduplication', () => {
    expect(tokenizeFamilyFoodContext('少油， 清淡\n少油、少盐')).toEqual(['少油', '清淡', '少盐']);
    expect(tokenizeFamilyFoodContext('  \n，')).toEqual([]);
  });

  it('shows the existing loading and empty states', () => {
    const view = renderSettings({ family: null, isLoading: true, overlayMode: null });
    expect(view.textContent).toContain('正在加载家庭信息');

    rerenderSettings({ family: null, isLoading: false, overlayMode: null });
    expect(view.textContent).toContain('还没有家庭信息');
  });

  it('keeps family food context owner-only and exposes a 403 error state', () => {
    const view = renderSettings({ isOwner: false, overlayMode: 'family' });
    expect(view.querySelector('.family-edit-modal')).toBeNull();

    rerenderSettings({ overlayMode: null, errorMessage: '403：只有主理人可以编辑家庭饮食偏好。' });
    expect(view.querySelector('[role="alert"]')?.textContent).toContain('只有主理人');
  });

  it('renders tokenized preference fields with accessible validation and loading state', () => {
    const view = renderSettings({
      familyFormError: '每类最多填写 20 项',
      isUpdatingFamily: true,
    });

    const preferences = view.querySelector<HTMLTextAreaElement>('textarea[name="foodPreferences"]');
    const avoidances = view.querySelector<HTMLTextAreaElement>('textarea[name="foodAvoidances"]');
    expect(preferences?.labels?.[0]?.textContent).toContain('饮食偏好');
    expect(avoidances?.labels?.[0]?.textContent).toContain('忌口与规避');
    expect(preferences?.getAttribute('aria-invalid')).toBe('true');
    expect(view.querySelector('[role="alert"]')?.textContent).toContain('每类最多填写 20 项');
    expect(Array.from(view.querySelectorAll('button')).find((button) => button.textContent?.includes('处理中'))?.disabled).toBe(true);
  });
});

describe('FamilySettings activity overlay control', () => {
  beforeEach(() => {
    vi.spyOn(api, 'getActivityLogs').mockResolvedValue([]);
  });

  it('opens activity overlay through controlled overlayMode on desktop', () => {
    const onOverlayChange = vi.fn();
    const view = renderSettings({
      overlayMode: null,
      isPhoneViewport: false,
      onOverlayChange,
    });

    act(() => buttonByText(view, '查看全部').click());
    expect(onOverlayChange).toHaveBeenCalledWith('activity');
    expect(view.querySelector('.family-activity-viewer-modal')).toBeNull();

    rerenderSettings({
      overlayMode: 'activity',
      isPhoneViewport: false,
      onOverlayChange,
    });
    expect(view.querySelectorAll('.family-activity-viewer-modal')).toHaveLength(1);
    expect(view.querySelector('.family-activity-mobile-page')).toBeNull();
  });

  it('renders one mobile activity page for the same overlay state', () => {
    const onOverlayChange = vi.fn();
    const view = renderSettings({
      overlayMode: 'activity',
      isPhoneViewport: true,
      onOverlayChange,
    });

    expect(view.querySelectorAll('.family-activity-mobile-page')).toHaveLength(1);
    expect(view.querySelector('.family-activity-viewer-modal')).toBeNull();
  });

  it('preserves overlayMode=activity when viewport switches desktop to phone', () => {
    const onOverlayChange = vi.fn();
    const view = renderSettings({
      overlayMode: 'activity' as FamilyOverlayMode,
      isPhoneViewport: false,
      onOverlayChange,
    });
    expect(view.querySelector('.family-activity-viewer-modal')).not.toBeNull();

    rerenderSettings({
      overlayMode: 'activity',
      isPhoneViewport: true,
      onOverlayChange,
    });

    expect(onOverlayChange).not.toHaveBeenCalled();
    expect(view.querySelector('.family-activity-mobile-page')).not.toBeNull();
    expect(view.querySelector('.family-activity-viewer-modal')).toBeNull();
  });

  it('closes activity presentation by clearing overlay only', () => {
    const onOverlayChange = vi.fn();
    const view = renderSettings({
      overlayMode: 'activity',
      isPhoneViewport: false,
      onOverlayChange,
    });

    act(() => {
      const close = view.querySelector<HTMLButtonElement>('button[aria-label="关闭家庭活动"]');
      close?.click();
    });
    expect(onOverlayChange).toHaveBeenCalledWith(null);

    rerenderSettings({
      overlayMode: 'activity',
      isPhoneViewport: true,
      onOverlayChange,
    });
    act(() => {
      const back = view.querySelector<HTMLButtonElement>('button[aria-label="返回家庭页"]');
      back?.click();
    });
    expect(onOverlayChange).toHaveBeenLastCalledWith(null);
  });

  it('shows stale refresh retry on phone overview when cached rows fail to refresh', () => {
    const refetch = vi.fn();
    const view = renderSettings({
      overlayMode: null,
      isPhoneViewport: true,
      activityPhase: 'ready',
      activityQuery: emptyActivityQuery({
        data: [{
          id: 'activity-1',
          family_id: 'family-1',
          actor_id: 'user-1',
          actor_name: '林然',
          action: 'update',
          entity_type: 'Family',
          entity_id: 'family-1',
          summary: '更新家庭信息',
          created_at: '2026-07-12T10:00:00.000Z',
        }],
        isError: true,
        refetch,
      }),
    });

    expect(view.querySelector('.mobile-family-page')).not.toBeNull();
    expect(view.textContent).toContain('更新家庭信息');
    const retry = buttonByText(view, '暂时无法更新，请重试');
    act(() => retry.click());
    expect(refetch).toHaveBeenCalledTimes(1);
  });

  it('navigates member history and shopping with semantic targets', () => {
    const onNavigate = vi.fn();
    const view = renderSettings({
      overlayMode: null,
      isPhoneViewport: true,
      isOwner: false,
      onNavigate,
      familyStatCards: [
        {
          label: '我的记录',
          value: 2,
          unit: '次',
          detail: '今日参与协作',
          icon: 'edit',
          tone: 'orange',
        },
        {
          label: '待采购',
          value: 1,
          unit: '项',
          detail: '等待家人确认',
          icon: 'mail',
          tone: 'orange',
        },
      ],
    });

    const historyStat = Array.from(view.querySelectorAll('button')).find((button) => button.textContent?.includes('我的记录'));
    expect(historyStat).toBeDefined();
    act(() => historyStat?.click());
    expect(onNavigate).toHaveBeenCalledWith({ workspace: 'eat', view: 'history' });
    expect(onNavigate).not.toHaveBeenCalledWith('logs');
  });

  it('opens model usage from the dedicated desktop and mobile family entries', () => {
    const onNavigate = vi.fn();
    const view = renderSettings({
      overlayMode: null,
      isPhoneViewport: false,
      onNavigate,
    });

    const desktopEntry = view.querySelector<HTMLButtonElement>('.family-model-usage-entry');
    expect(desktopEntry?.textContent).toContain('模型用量');
    expect(desktopEntry?.textContent).toContain('查看本周期费用与使用明细');
    expect(desktopEntry?.querySelectorAll('svg')).toHaveLength(2);
    act(() => desktopEntry?.click());
    expect(onNavigate).toHaveBeenLastCalledWith({ workspace: 'family', view: 'modelUsage' });

    rerenderSettings({
      overlayMode: null,
      isPhoneViewport: true,
      onNavigate,
    });
    const mobileEntry = view.querySelector<HTMLButtonElement>('.mobile-family-model-usage-entry');
    expect(mobileEntry?.textContent).toContain('模型用量');
    expect(mobileEntry?.textContent).toContain('查看本周期费用与使用明细');
    expect(mobileEntry?.querySelectorAll('svg')).toHaveLength(2);
    act(() => mobileEntry?.click());
    expect(onNavigate).toHaveBeenLastCalledWith({ workspace: 'family', view: 'modelUsage' });
  });

  it('hides the model usage entry when model usage recording is turned off', () => {
    const view = renderSettings({
      overlayMode: null,
      isPhoneViewport: false,
      isOwner: true,
      showModelUsageEntry: false,
    });

    expect(
      Array.from(view.querySelectorAll<HTMLButtonElement>('button')).find((button) => button.textContent?.includes('模型用量')),
    ).toBeUndefined();
    expect(view.querySelector('.family-ai-services-entry')).not.toBeNull();

    rerenderSettings({
      overlayMode: null,
      isPhoneViewport: true,
      isOwner: false,
      showModelUsageEntry: false,
    });
    expect(view.querySelector('.family-model-usage-entry-card')).toBeNull();
    expect(view.querySelector('.mobile-family-model-usage-panel')).toBeNull();
  });

  it('does not expose automatic-execution settings on desktop or mobile', () => {
    const onNavigate = vi.fn();
    const view = renderSettings({
      overlayMode: null,
      isPhoneViewport: false,
      onNavigate,
    });

    const desktopEntry = Array.from(view.querySelectorAll<HTMLButtonElement>('button')).find(
      (button) => button.textContent?.includes('AI 自动执行'),
    );
    expect(desktopEntry).toBeUndefined();

    rerenderSettings({
      overlayMode: null,
      isPhoneViewport: true,
      onNavigate,
    });
    const mobileEntry = Array.from(view.querySelectorAll<HTMLButtonElement>('button')).find(
      (button) => button.textContent?.includes('AI 自动执行'),
    );
    expect(mobileEntry).toBeUndefined();
    expect(onNavigate).not.toHaveBeenCalled();
  });

  it('shows AI 服务 beside 模型用量 only to the Owner', () => {
    const onNavigate = vi.fn();
    const view = renderSettings({
      overlayMode: null,
      isPhoneViewport: false,
      isOwner: true,
      onNavigate,
    });

    const desktopEntry = view.querySelector<HTMLButtonElement>('.family-ai-services-entry');
    expect(desktopEntry?.textContent).toContain('AI 服务');
    act(() => desktopEntry?.click());
    expect(onNavigate).toHaveBeenLastCalledWith({ workspace: 'family', view: 'aiServices' });

    rerenderSettings({
      overlayMode: null,
      isPhoneViewport: true,
      isOwner: true,
      onNavigate,
    });
    const mobileEntry = view.querySelector<HTMLButtonElement>('.mobile-family-ai-services-entry');
    expect(mobileEntry?.textContent).toContain('AI 服务');
    act(() => mobileEntry?.click());
    expect(onNavigate).toHaveBeenLastCalledWith({ workspace: 'family', view: 'aiServices' });

    rerenderSettings({
      overlayMode: null,
      isPhoneViewport: false,
      isOwner: false,
      onNavigate,
    });
    expect(view.querySelector('.family-ai-services-entry')).toBeNull();
    expect(view.querySelector('.mobile-family-ai-services-entry')).toBeNull();
  });

  it('renders and triggers mobile logout in phone family settings', () => {
    const onLogout = vi.fn();
    const view = renderSettings({
      overlayMode: null,
      isPhoneViewport: true,
      currentUser: {
        id: 'user-1',
        username: 'linran',
        display_name: '林然',
        email: 'linran@example.com',
        phone: null,
        avatar_seed: 'linran',
        avatar_image: null,
      },
      onLogout,
    });

    const logoutButton = buttonByText(view, '退出登录');
    act(() => logoutButton.click());
    expect(onLogout).toHaveBeenCalledTimes(1);
  });
});

describe('FamilySettings member lifecycle and dietary context', () => {
  it('renders disabled badge and dietary avoidances on desktop and mobile member cards', () => {
    const disabledMember = {
      id: 'user-2',
      username: 'member_disabled',
      display_name: '林小妹',
      email: 'sister@example.com',
      phone: null,
      avatar_seed: '林小妹',
      avatar_image: null,
      role: 'Member' as const,
      status: 'disabled',
      food_preferences: ['清淡'],
      food_avoidances: ['香菜', '花生'],
    };
    const view = renderSettings({
      overlayMode: null,
      isPhoneViewport: false,
      members: [disabledMember],
    });
    expect(view.textContent).toContain('已停用');
    expect(view.textContent).toContain('忌口：香菜、花生');

    rerenderSettings({
      overlayMode: null,
      isPhoneViewport: true,
      members: [disabledMember],
    });
    expect(view.querySelector('.mobile-family-member-title')?.textContent).toContain('已停用');
    expect(view.textContent).toContain('忌口：香菜、花生');
  });

  it('renders personal dietary fields in ProfileEditModal', () => {
    const view = renderSettings({
      overlayMode: 'profile',
      currentUser: {
        id: 'user-1',
        username: 'linran',
        display_name: '林然',
        avatar_seed: 'linran',
      },
      profileForm: {
        displayName: '林然',
        email: '',
        phone: '',
        foodPreferences: '喝汤',
        foodAvoidances: '海鲜',
        avatarPrompt: '',
        avatarImages: emptyImages(),
      },
      profileFormError: '每类最多填写 20 项',
    });

    const prefs = view.querySelector<HTMLTextAreaElement>('textarea[name="profileFoodPreferences"]');
    const avoids = view.querySelector<HTMLTextAreaElement>('textarea[name="profileFoodAvoidances"]');
    expect(prefs?.value).toBe('喝汤');
    expect(avoids?.value).toBe('海鲜');
    expect(view.querySelector('[role="alert"]')?.textContent).toContain('20 项');
  });

  it('renders Owner lifecycle actions, confirmation dialog, and temporary password box for other members only', async () => {
    const onDisableMember = vi.fn().mockResolvedValue(undefined);
    const onTransferOwnership = vi.fn().mockResolvedValue(undefined);
    const onRemoveMember = vi.fn().mockResolvedValue(undefined);
    const onResetMemberPassword = vi.fn().mockResolvedValue(undefined);
    const otherMember = {
      id: 'user-2',
      username: 'member_b',
      display_name: '张成员',
      avatar_seed: '张成员',
      role: 'Member' as const,
      status: 'active',
      food_preferences: ['少油'],
      food_avoidances: ['香菜'],
    };

    const view = renderSettings({
      overlayMode: 'member',
      isOwner: true,
      currentUser: {
        id: 'user-1',
        username: 'owner_a',
        display_name: '主理人',
        avatar_seed: '主理人',
      },
      editingMember: otherMember,
      memberEditForm: {
        memberId: otherMember.id,
        displayName: otherMember.display_name,
        email: '',
        phone: '',
        foodPreferences: '少油',
        foodAvoidances: '香菜',
      },
      resetPasswordResult: {
        member: { ...otherMember, must_change_password: true },
        temporary_password: 'Temp-9876-Abcd',
        must_change_password: true,
      },
      onDisableMember,
      onTransferOwnership,
      onRemoveMember,
      onResetMemberPassword,
    });

    expect(view.querySelector('.member-lifecycle-card')).not.toBeNull();
    expect(view.querySelector('.family-lifecycle-temp-password-code')?.textContent).toBe('Temp-9876-Abcd');
    // Lifecycle/danger action buttons must satisfy >= 44px touch targets (no button-compact)
    const dangerRemoveBtn = buttonByText(view, '移除成员');
    expect(dangerRemoveBtn.classList.contains('button-compact')).toBe(false);

    // Clicking 停用账号 opens ConfirmDialog and confirming calls onDisableMember
    act(() => buttonByText(view, '停用账号').click());
    expect(document.body.textContent).toContain('停用 张成员 的账号？');
    await act(async () => {
      buttonByText(document.body, '确认停用').click();
    });
    expect(onDisableMember).toHaveBeenCalledWith('user-2');

    // Failed custom password reset preserves custom password input
    const failingReset = vi.fn().mockResolvedValue(false);
    rerenderSettings({
      overlayMode: 'member',
      isOwner: true,
      currentUser: {
        id: 'user-1',
        username: 'owner_a',
        display_name: '主理人',
        avatar_seed: '主理人',
      },
      editingMember: otherMember,
      onResetMemberPassword: failingReset,
    });
    const tempPwInput = view.querySelector<HTMLInputElement>('input[name="resetMemberPassword"]')!;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
    await act(async () => {
      setter?.call(tempPwInput, 'MyCustomTemp99');
      tempPwInput.dispatchEvent(new Event('input', { bubbles: true }));
    });
    act(() => buttonByText(view, '重置密码').click());
    await act(async () => {
      buttonByText(document.body, '确认重置密码').click();
    });
    expect(failingReset).toHaveBeenCalledWith('user-2', 'MyCustomTemp99');
    expect(tempPwInput.value).toBe('MyCustomTemp99');

    // Editing self hides lifecycle controls
    rerenderSettings({
      overlayMode: 'member',
      isOwner: true,
      currentUser: {
        id: 'user-1',
        username: 'owner_a',
        display_name: '主理人',
        avatar_seed: '主理人',
      },
      editingMember: {
        id: 'user-1',
        username: 'owner_a',
        display_name: '主理人',
        avatar_seed: '主理人',
        role: 'Owner',
        status: 'active',
      },
      onDisableMember,
    });
    expect(view.querySelector('.member-lifecycle-card')).toBeNull();
  });
});

describe('FamilySettings PR-FE-08 regressions', () => {
  beforeEach(() => {
    vi.spyOn(api, 'getActivityLogs').mockResolvedValue([]);
  });

  it('mounts only the active viewport tree (single-tree rendering)', () => {
    const view = renderSettings({ overlayMode: null, isPhoneViewport: false });
    expect(view.querySelector('.family-desktop-view')).not.toBeNull();
    expect(view.querySelector('.mobile-family-page')).toBeNull();

    rerenderSettings({ overlayMode: null, isPhoneViewport: true });
    expect(view.querySelector('.mobile-family-page')).not.toBeNull();
    expect(view.querySelector('.family-desktop-view')).toBeNull();
  });

  it('provides a retry action on error and keeps non-owner info card non-interactive on mobile', () => {
    const onRetryFamily = vi.fn();
    const view = renderSettings({
      family: null,
      overlayMode: null,
      errorMessage: '网络超时，无法加载家庭数据',
      onRetryFamily,
    });

    act(() => buttonByText(view, '重新加载').click());
    expect(onRetryFamily).toHaveBeenCalledTimes(1);

    const onOverlayChange = vi.fn();
    const ownerMember = {
      id: 'owner-1',
      username: 'mama',
      display_name: '妈妈',
      avatar_seed: '妈妈',
      role: 'Owner' as const,
      status: 'active' as const,
    };
    rerenderSettings({
      family,
      members: [ownerMember],
      familyOwnerMember: ownerMember,
      isOwner: false,
      isPhoneViewport: true,
      overlayMode: null,
      errorMessage: null,
      onOverlayChange,
    });
    const infoCard = view.querySelector('article.mobile-family-info-card');
    expect(infoCard).not.toBeNull();
    expect(infoCard?.textContent).toContain('主理人管理家庭信息');
    expect(infoCard?.querySelector('button')).toBeNull();
    expect(onOverlayChange).not.toHaveBeenCalled();
  });

  it('shows inline validation alerts on invite and password modals plus forced logout notice', () => {
    const view = renderSettings({
      overlayMode: 'invite',
      inviteFormError: '请填写用户名、显示名称和初始密码。',
    });
    expect(view.querySelector('#family-invite-form-error[role="alert"]')?.textContent)
      .toContain('请填写用户名、显示名称和初始密码。');

    rerenderSettings({
      overlayMode: 'password',
      passwordFormError: '两次输入的新密码不一致。',
    });
    expect(view.textContent).toContain('修改密码成功后将退出当前登录，需要重新登录。');
    expect(view.querySelector('#family-password-form-error[role="alert"]')?.textContent)
      .toContain('两次输入的新密码不一致。');
  });

  it('uses toggle button group, DatePickerField, and non-nested section in FamilyActivityViewer', () => {
    const view = renderSettings({
      overlayMode: 'activity',
      isPhoneViewport: true,
    });
    const mobilePage = view.querySelector('.family-activity-mobile-page');
    expect(mobilePage?.tagName).toBe('SECTION');
    const buttons = Array.from(view.querySelectorAll('[role="group"][aria-label="日期范围"] button'));
    expect(buttons.length).toBeGreaterThanOrEqual(4);
    expect(buttons.some((button) => button.getAttribute('aria-pressed') === 'true')).toBe(true);
    expect(view.querySelector('[role="tablist"]')).toBeNull();

    const customButton = buttons.find((button) => button.textContent?.trim() === '自定义') as HTMLButtonElement;
    act(() => customButton.click());
    expect(view.querySelector('input[type="date"]')).toBeNull();
    expect(view.querySelector('button[aria-label^="开始日期"]')).not.toBeNull();
    expect(view.querySelector('button[aria-label^="结束日期"]')).not.toBeNull();
  });

  it('mounts family modals outside main.family-workspace and keeps cached content visible on refresh error', () => {
    const onRetryFamily = vi.fn();
    const view = renderSettings({
      family,
      isLoading: false,
      errorMessage: '后台同步超时',
      onRetryFamily,
      overlayMode: 'invite',
    });

    const main = view.querySelector('main.family-workspace');
    const overlay = view.querySelector('.family-settings-overlay-root');
    expect(main).not.toBeNull();
    expect(overlay).not.toBeNull();
    expect(main?.contains(overlay)).toBe(false);

    const refreshBanner = view.querySelector('.family-refresh-banner[role="alert"]');
    expect(refreshBanner?.textContent).toContain('后台同步超时');
    act(() => buttonByText(refreshBanner!, '重新加载').click());
    expect(onRetryFamily).toHaveBeenCalledTimes(1);

    rerenderSettings({
      family,
      isOwner: false,
      isPhoneViewport: false,
      overlayMode: null,
      errorMessage: null,
    });
    expect(view.querySelector('.family-owner-actions')).toBeNull();
    expect(view.querySelector('.family-account-actions')).toBeNull();
  });

  it('allows direct local replacement on existing profile avatar and blocks empty-prompt generation', () => {
    const onGenerateText = vi.fn();
    const onPromptOpen = vi.fn();
    const onUploadDirect = vi.fn();
    const existingAvatar = {
      id: 'media-avatar-1',
      name: 'avatar.jpg',
      url: '/uploads/avatar.jpg',
      source: 'upload' as const,
      alt: '头像',
      created_at: '2026-08-01T00:00:00Z',
    };

    const view = renderSettings({
      overlayMode: 'profile',
      profileForm: {
        displayName: '林妈妈',
        email: 'mama@example.com',
        phone: '',
        avatarPrompt: '',
        avatarImages: { generatedAsset: existingAvatar },
      },
      profileImageControls: {
        isGenerating: false,
        errorMessage: null,
        isPromptOpen: false,
        onPromptOpen,
        onPromptClose: vi.fn(),
        onUploadDirect,
        onGenerateText,
        onReset: vi.fn(),
      },
    });

    const replaceInput = view.querySelector<HTMLInputElement>('.image-composer-upload-action input[type="file"]');
    expect(replaceInput).not.toBeNull();
    expect(replaceInput?.getAttribute('capture')).toBeNull();

    act(() => buttonByText(view, '根据个人信息生成头像').click());
    expect(onPromptOpen).toHaveBeenCalledTimes(1);
    expect(onGenerateText).not.toHaveBeenCalled();

    rerenderSettings({
      overlayMode: 'profile',
      profileForm: {
        displayName: '林妈妈',
        email: 'mama@example.com',
        phone: '',
        avatarPrompt: '   ',
        avatarImages: { generatedAsset: existingAvatar },
      },
      profileImageControls: {
        isGenerating: false,
        errorMessage: null,
        isPromptOpen: true,
        onPromptOpen,
        onPromptClose: vi.fn(),
        onUploadDirect,
        onGenerateText,
        onReset: vi.fn(),
      },
    });

    act(() => buttonByText(view, '根据个人信息生成头像').click());
    expect(onGenerateText).not.toHaveBeenCalled();
  });

  it('renders family tastes, owner sparse prompts, and unified hub entries on desktop and mobile', () => {
    const onOverlayChange = vi.fn();
    const onNavigate = vi.fn();
    const richFamily: FamilyDetail = {
      ...family,
      location: '上海 · 静安',
      motto: '少油清淡，认真吃好每一顿晚饭。',
      food_preferences: ['清淡', '少油', '爱喝热汤'],
      food_avoidances: ['香菜', '生蒜'],
    };

    const view = renderSettings({
      family: richFamily,
      overlayMode: null,
      isOwner: true,
      isPhoneViewport: false,
      familyStatCards: [
        { label: '家庭成员', value: 2, unit: '人', detail: '一起管理厨房', icon: 'family', tone: 'green' },
        { label: '待采购', value: 4, unit: '项', detail: '等待家人确认', icon: 'cart', tone: 'orange' },
        { label: '本周协作', value: 5, unit: '次', detail: '做菜、采购和记录', icon: 'bar-chart', tone: 'yellow' },
      ],
      onOverlayChange,
      onNavigate,
    });

    expect(view.querySelector('.family-banner-card')?.textContent).toContain('清淡');
    expect(view.querySelector('.family-banner-card')?.textContent).toContain('香菜');

    const shoppingMetric = Array.from(view.querySelectorAll<HTMLButtonElement>('.family-metric-cell'))
      .find((btn) => btn.textContent?.includes('待采购'));
    expect(shoppingMetric).toBeDefined();
    act(() => shoppingMetric?.click());
    expect(onNavigate).toHaveBeenCalledWith({ workspace: 'ingredients' });

    const memoriesHub = Array.from(view.querySelectorAll<HTMLButtonElement>('.family-hub-row'))
      .find((btn) => btn.textContent?.includes('小灶记住的事'));
    const archivedHub = Array.from(view.querySelectorAll<HTMLButtonElement>('.family-hub-row'))
      .find((btn) => btn.textContent?.includes('已归档条目'));
    act(() => memoriesHub?.click());
    expect(onOverlayChange).toHaveBeenLastCalledWith('memories');
    act(() => archivedHub?.click());
    expect(onOverlayChange).toHaveBeenLastCalledWith('archived');

    // Sparse state for Owner exposes direct prompts to fill location and family tastes
    const sparseFamily: FamilyDetail = {
      ...family,
      location: '',
      motto: '',
      food_preferences: [],
      food_avoidances: [],
    };
    rerenderSettings({
      family: sparseFamily,
      overlayMode: null,
      isOwner: true,
      isPhoneViewport: false,
      onOverlayChange,
    });
    act(() => buttonByText(view, '补充家庭位置').click());
    expect(onOverlayChange).toHaveBeenLastCalledWith('family');
    act(() => buttonByText(view, '设置全家口味与忌口').click());
    expect(onOverlayChange).toHaveBeenLastCalledWith('family');

    // Sparse state on Mobile for non-Owner hides owner setup prompts
    rerenderSettings({
      family: sparseFamily,
      overlayMode: null,
      isOwner: false,
      isPhoneViewport: true,
      onOverlayChange,
    });
    expect(view.querySelector('.mobile-family-meta-chip.is-prompt')).toBeNull();
    expect(view.querySelector('.mobile-family-taste-chip.is-prompt')).toBeNull();
    const mobileArchive = Array.from(view.querySelectorAll<HTMLButtonElement>('.mobile-family-hub-entry'))
      .find((btn) => btn.textContent?.includes('已归档条目'));
    act(() => mobileArchive?.click());
    expect(onOverlayChange).toHaveBeenLastCalledWith('archived');
  });
});
