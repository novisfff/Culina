import { useEffect, useState, type FormEvent } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import { isApiError } from '../../api/request';
import {
  invalidateAfterFamilyChanged,
  invalidateAfterMemberChanged,
  invalidateAfterProfileChanged,
} from '../../api/cacheInvalidation';
import type {
  FamilyDetail,
  Member,
  MembershipSummary,
  ResetMemberPasswordResponse,
  UserSummary,
} from '../../api/types/shell';
import { getMediaIds, getPendingImageJobId, type AiRenderPayload } from '../../lib/aiImages';
import { emptyImages } from '../../lib/ui';
import { useImageComposer } from '../../hooks/useImageComposer';
import type { NoticeState } from '../../hooks/useNotice';
import type {
  FamilyFormState,
  InviteFormState,
  MemberEditFormState,
  PasswordFormState,
  ProfileFormState,
} from './FamilySettingsModals';
import type { FamilyOverlayMode } from './FamilySettings';

function createInviteForm(): InviteFormState {
  return {
    username: '',
    displayName: '',
    password: '',
    role: 'Member',
    email: '',
  };
}

function createProfileForm(user?: UserSummary | null, membership?: MembershipSummary | null): ProfileFormState {
  return {
    displayName: user?.display_name ?? '',
    email: user?.email ?? '',
    phone: user?.phone ?? '',
    foodPreferences: (membership?.food_preferences ?? []).join('\n'),
    foodAvoidances: (membership?.food_avoidances ?? []).join('\n'),
    avatarPrompt: '',
    avatarImages: user?.avatar_image ? { generatedAsset: user.avatar_image } : emptyImages(),
  };
}

function createMemberEditForm(member?: Member | null): MemberEditFormState {
  return {
    memberId: member?.id ?? '',
    displayName: member?.display_name ?? '',
    email: member?.email ?? '',
    phone: member?.phone ?? '',
    foodPreferences: (member?.food_preferences ?? []).join('\n'),
    foodAvoidances: (member?.food_avoidances ?? []).join('\n'),
  };
}

function createPasswordForm(): PasswordFormState {
  return {
    currentPassword: '',
    newPassword: '',
    confirmPassword: '',
  };
}

function createFamilyForm(family?: FamilyDetail | null): FamilyFormState {
  return {
    name: family?.name ?? '',
    motto: family?.motto ?? '',
    location: family?.location ?? '',
    foodPreferences: (family?.food_preferences ?? []).join('\n'),
    foodAvoidances: (family?.food_avoidances ?? []).join('\n'),
    imagePrompt: '',
    images: family?.image ? { generatedAsset: family.image } : emptyImages(),
  };
}

export function tokenizeFamilyFoodContext(raw: string): string[] {
  const normalized: string[] = [];
  for (const part of raw.split(/[,，、\n]+/)) {
    const item = part.trim();
    if (item && !normalized.includes(item)) {
      normalized.push(item);
    }
  }
  return normalized;
}

function validateFamilyFoodContext(values: string[]): string | null {
  if (values.length > 20) return '每类最多填写 20 项';
  if (values.some((item) => item.length > 40)) return '单项不能超过 40 个字符';
  return null;
}

function isValidOptionalEmail(raw: string): boolean {
  const trimmed = raw.trim();
  if (!trimmed) return true;
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmed);
}

function validatePasswordStrength(password: string, fieldLabel: string): string | null {
  if (password.length < 8) {
    return `${fieldLabel}至少需要 8 位字符。`;
  }
  if (!/[A-Za-z]/.test(password) || !/\d/.test(password)) {
    return `${fieldLabel}需要同时包含字母和数字。`;
  }
  return null;
}

function sameNormalizedFoodContext(left: string[], right: string[]): boolean {
  if (left.length !== right.length) return false;
  return left.every((item, index) => item === right[index]);
}

function buildProfileImagePayload(form: ProfileFormState, role: string): AiRenderPayload {
  return {
    entity_type: 'user',
    title: form.displayName.trim() || '家庭成员',
    category: role,
    notes: [
      form.avatarPrompt.trim() ? `用户希望头像呈现：${form.avatarPrompt.trim()}` : '',
      form.email.trim() ? `邮箱：${form.email.trim()}` : '',
      form.phone.trim() ? `手机号：${form.phone.trim()}` : '',
    ].filter(Boolean).join('；'),
  };
}

function buildFamilyImagePayload(form: FamilyFormState): AiRenderPayload {
  return {
    entity_type: 'family',
    title: form.name.trim() || '家庭厨房',
    category: form.location.trim(),
    notes: [
      form.imagePrompt.trim() ? `家庭主理人希望家庭头像呈现：${form.imagePrompt.trim()}` : '',
      form.motto.trim() ? `家庭口号：${form.motto.trim()}` : '',
    ].filter(Boolean).join('；'),
  };
}

export function useFamilySettingsState(input: {
  user?: UserSummary | null;
  membership?: MembershipSummary | null;
  family?: FamilyDetail | null;
  membershipRole?: string;
  isOwner: boolean;
  showNotice: (notice: NoticeState) => void;
}) {
  const queryClient = useQueryClient();
  const [overlayMode, setOverlayMode] = useState<FamilyOverlayMode>(null);
  const [inviteForm, setInviteForm] = useState<InviteFormState>(createInviteForm);
  const [profileForm, setProfileForm] = useState<ProfileFormState>(() => createProfileForm(input.user, input.membership));
  const [memberEditForm, setMemberEditForm] = useState<MemberEditFormState>(() => createMemberEditForm());
  const [passwordForm, setPasswordForm] = useState<PasswordFormState>(createPasswordForm);
  const [familyForm, setFamilyForm] = useState<FamilyFormState>(() => createFamilyForm(input.family));
  const [familyFormError, setFamilyFormError] = useState<string | null>(null);
  const [inviteFormError, setInviteFormError] = useState<string | null>(null);
  const [passwordFormError, setPasswordFormError] = useState<string | null>(null);
  const [profileFormError, setProfileFormError] = useState<string | null>(null);
  const [memberEditFormError, setMemberEditFormError] = useState<string | null>(null);
  const [memberLifecycleError, setMemberLifecycleError] = useState<string | null>(null);
  const [resetPasswordResult, setResetPasswordResult] = useState<ResetMemberPasswordResponse | null>(null);
  const [profileDietaryBaseline, setProfileDietaryBaseline] = useState<{ preferences: string[]; avoidances: string[] }>(() => ({
    preferences: tokenizeFamilyFoodContext((input.membership?.food_preferences ?? []).join('\n')),
    avoidances: tokenizeFamilyFoodContext((input.membership?.food_avoidances ?? []).join('\n')),
  }));
  const [memberDietaryBaseline, setMemberDietaryBaseline] = useState<{ preferences: string[]; avoidances: string[] }>({
    preferences: [],
    avoidances: [],
  });
  const [isProfileAvatarPromptOpen, setIsProfileAvatarPromptOpen] = useState(false);
  const [isFamilyImagePromptOpen, setIsFamilyImagePromptOpen] = useState(false);
  const profileImagePayload = buildProfileImagePayload(profileForm, input.membershipRole ?? 'Member');
  const familyImagePayload = buildFamilyImagePayload(familyForm);

  const profileImageComposer = useImageComposer({
    value: profileForm.avatarImages,
    payload: profileImagePayload,
    onChange: (next) => setProfileForm((current) => ({ ...current, avatarImages: next })),
  });
  const familyImageComposer = useImageComposer({
    value: familyForm.images,
    payload: familyImagePayload,
    onChange: (next) => setFamilyForm((current) => ({ ...current, images: next })),
  });

  const createMemberMutation = useMutation({
    mutationFn: api.createMember,
    onSuccess: () => invalidateAfterMemberChanged(queryClient),
  });
  const updateProfileMutation = useMutation({
    mutationFn: api.updateMe,
    onSuccess: () => invalidateAfterProfileChanged(queryClient),
  });
  const updateMemberMutation = useMutation({
    mutationFn: ({ memberId, payload }: { memberId: string; payload: Parameters<typeof api.updateMember>[1] }) =>
      api.updateMember(memberId, payload),
    onSuccess: () => invalidateAfterProfileChanged(queryClient),
  });
  const disableMemberMutation = useMutation({
    mutationFn: (memberId: string) => api.disableMember(memberId),
    onSuccess: () => invalidateAfterMemberChanged(queryClient),
  });
  const enableMemberMutation = useMutation({
    mutationFn: (memberId: string) => api.enableMember(memberId),
    onSuccess: () => invalidateAfterMemberChanged(queryClient),
  });
  const removeMemberMutation = useMutation({
    mutationFn: (memberId: string) => api.removeMember(memberId),
    onSuccess: () => invalidateAfterMemberChanged(queryClient),
  });
  const transferOwnershipMutation = useMutation({
    mutationFn: (memberId: string) => api.transferOwnership(memberId),
    onSuccess: async () => {
      await Promise.all([
        invalidateAfterMemberChanged(queryClient),
        invalidateAfterFamilyChanged(queryClient),
      ]);
    },
  });
  const resetMemberPasswordMutation = useMutation({
    mutationFn: ({ memberId, newPassword }: { memberId: string; newPassword?: string }) =>
      api.resetMemberPassword(memberId, newPassword ? { new_password: newPassword } : {}),
    onSuccess: () => invalidateAfterMemberChanged(queryClient),
  });
  const updatePasswordMutation = useMutation({
    mutationFn: api.updatePassword,
  });
  const updateFamilyMutation = useMutation({
    mutationFn: api.updateFamily,
    onSuccess: () => invalidateAfterFamilyChanged(queryClient),
  });

  const membershipPreferencesKey = (input.membership?.food_preferences ?? []).join('\n');
  const membershipAvoidancesKey = (input.membership?.food_avoidances ?? []).join('\n');

  useEffect(() => {
    if (!input.user || overlayMode === 'profile') return;
    setProfileForm(createProfileForm(input.user, input.membership));
    setProfileDietaryBaseline({
      preferences: tokenizeFamilyFoodContext(membershipPreferencesKey),
      avoidances: tokenizeFamilyFoodContext(membershipAvoidancesKey),
    });
  }, [
    overlayMode,
    input.user?.id,
    input.user?.display_name,
    input.user?.email,
    input.user?.phone,
    input.user?.avatar_seed,
    input.user?.avatar_image?.id,
    membershipPreferencesKey,
    membershipAvoidancesKey,
  ]);

  useEffect(() => {
    if (!input.family || overlayMode === 'family') return;
    setFamilyForm(createFamilyForm(input.family));
  }, [
    overlayMode,
    input.family?.id,
    input.family?.name,
    input.family?.motto,
    input.family?.location,
    input.family?.food_preferences,
    input.family?.food_avoidances,
    input.family?.image?.id,
  ]);

  function resetInviteForm() {
    setInviteForm(createInviteForm());
  }

  function resetPasswordForm() {
    setPasswordForm(createPasswordForm());
  }

  function openMemberEdit(member: Member) {
    setMemberEditForm(createMemberEditForm(member));
    setMemberDietaryBaseline({
      preferences: tokenizeFamilyFoodContext((member.food_preferences ?? []).join('\n')),
      avoidances: tokenizeFamilyFoodContext((member.food_avoidances ?? []).join('\n')),
    });
    setMemberEditFormError(null);
    setMemberLifecycleError(null);
    setResetPasswordResult(null);
    setOverlayMode('member');
  }

  function setControlledOverlayMode(mode: FamilyOverlayMode) {
    if (mode === 'profile' && input.user) {
      setProfileForm(createProfileForm(input.user, input.membership));
      setProfileDietaryBaseline({
        preferences: tokenizeFamilyFoodContext((input.membership?.food_preferences ?? []).join('\n')),
        avoidances: tokenizeFamilyFoodContext((input.membership?.food_avoidances ?? []).join('\n')),
      });
    }
    if (mode === 'family' && input.family) {
      setFamilyForm(createFamilyForm(input.family));
    }
    if (mode === null) {
      setInviteFormError(null);
      setPasswordFormError(null);
      setFamilyFormError(null);
      setProfileFormError(null);
      setMemberEditFormError(null);
      setMemberLifecycleError(null);
      setResetPasswordResult(null);
      setIsProfileAvatarPromptOpen(false);
      setIsFamilyImagePromptOpen(false);
      resetPasswordForm();
    }
    setOverlayMode(mode);
  }

  function closeOverlay() {
    setControlledOverlayMode(null);
  }

  function formatApiError(reason: unknown, fallback: string): string {
    if (isApiError(reason) && reason.detail) return reason.detail;
    if (reason instanceof Error && reason.message) return reason.message;
    return fallback;
  }

  async function submitInvite(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!inviteForm.username.trim()) {
      setInviteFormError('请填写用户名。');
      return;
    }
    if (!inviteForm.displayName.trim()) {
      setInviteFormError('请填写显示名称。');
      return;
    }
    if (!inviteForm.password.trim()) {
      setInviteFormError('请填写初始密码。');
      return;
    }
    const passwordStrengthError = validatePasswordStrength(inviteForm.password, '初始密码');
    if (passwordStrengthError) {
      setInviteFormError(passwordStrengthError);
      return;
    }
    if (!isValidOptionalEmail(inviteForm.email)) {
      setInviteFormError('请填写有效的邮箱地址。');
      return;
    }
    setInviteFormError(null);
    try {
      await createMemberMutation.mutateAsync({
        username: inviteForm.username.trim(),
        display_name: inviteForm.displayName.trim(),
        password: inviteForm.password,
        role: inviteForm.role,
        email: inviteForm.email.trim() || undefined,
      });
      resetInviteForm();
      closeOverlay();
    } catch (reason) {
      const message = formatApiError(reason, '创建成员账号失败');
      setInviteFormError(message);
      input.showNotice({ tone: 'danger', title: '创建成员账号失败', message });
    }
  }

  async function submitProfile(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!profileForm.displayName.trim()) {
      setProfileFormError('请填写显示名称。');
      return;
    }
    if (!isValidOptionalEmail(profileForm.email)) {
      setProfileFormError('请填写有效的邮箱地址。');
      return;
    }
    const nextPreferences = tokenizeFamilyFoodContext(profileForm.foodPreferences ?? '');
    const nextAvoidances = tokenizeFamilyFoodContext(profileForm.foodAvoidances ?? '');
    const preferencesChanged = !sameNormalizedFoodContext(nextPreferences, profileDietaryBaseline.preferences);
    const avoidancesChanged = !sameNormalizedFoodContext(nextAvoidances, profileDietaryBaseline.avoidances);
    const validationError =
      (preferencesChanged ? validateFamilyFoodContext(nextPreferences) : null)
      ?? (avoidancesChanged ? validateFamilyFoodContext(nextAvoidances) : null);
    if (validationError) {
      setProfileFormError(validationError);
      return;
    }
    setProfileFormError(null);
    try {
      await updateProfileMutation.mutateAsync({
        display_name: profileForm.displayName.trim(),
        email: profileForm.email.trim() || null,
        phone: profileForm.phone.trim() || null,
        avatar_seed: profileForm.displayName.trim(),
        avatar_media_id: getMediaIds(profileForm.avatarImages)[0] ?? null,
        pending_image_job_id: getPendingImageJobId(profileForm.avatarImages),
        ...(preferencesChanged ? { food_preferences: nextPreferences } : {}),
        ...(avoidancesChanged ? { food_avoidances: nextAvoidances } : {}),
      });
      closeOverlay();
    } catch (reason) {
      const message = formatApiError(reason, '保存个人信息失败');
      setProfileFormError(message);
      input.showNotice({ tone: 'danger', title: '保存个人信息失败', message });
    }
  }

  async function submitMemberEdit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!input.isOwner || !memberEditForm.memberId) return;
    if (!memberEditForm.displayName.trim()) {
      setMemberEditFormError('请填写显示名称。');
      return;
    }
    if (!isValidOptionalEmail(memberEditForm.email)) {
      setMemberEditFormError('请填写有效的邮箱地址。');
      return;
    }
    const nextPreferences = tokenizeFamilyFoodContext(memberEditForm.foodPreferences ?? '');
    const nextAvoidances = tokenizeFamilyFoodContext(memberEditForm.foodAvoidances ?? '');
    const preferencesChanged = !sameNormalizedFoodContext(nextPreferences, memberDietaryBaseline.preferences);
    const avoidancesChanged = !sameNormalizedFoodContext(nextAvoidances, memberDietaryBaseline.avoidances);
    const validationError =
      (preferencesChanged ? validateFamilyFoodContext(nextPreferences) : null)
      ?? (avoidancesChanged ? validateFamilyFoodContext(nextAvoidances) : null);
    if (validationError) {
      setMemberEditFormError(validationError);
      return;
    }
    setMemberEditFormError(null);
    try {
      await updateMemberMutation.mutateAsync({
        memberId: memberEditForm.memberId,
        payload: {
          display_name: memberEditForm.displayName.trim(),
          email: memberEditForm.email.trim() || null,
          phone: memberEditForm.phone.trim() || null,
          ...(preferencesChanged ? { food_preferences: nextPreferences } : {}),
          ...(avoidancesChanged ? { food_avoidances: nextAvoidances } : {}),
        },
      });
      closeOverlay();
    } catch (reason) {
      const message = formatApiError(reason, '保存成员信息失败');
      setMemberEditFormError(message);
      input.showNotice({ tone: 'danger', title: '保存成员信息失败', message });
    }
  }

  async function disableMember(memberId: string) {
    if (!input.isOwner) return;
    setMemberLifecycleError(null);
    try {
      await disableMemberMutation.mutateAsync(memberId);
      input.showNotice({ tone: 'success', title: '成员账号已停用', message: '已立即吊销该成员的登录会话。' });
    } catch (reason) {
      const message = formatApiError(reason, '停用成员账号失败');
      setMemberLifecycleError(message);
      input.showNotice({ tone: 'danger', title: '停用成员账号失败', message });
    }
  }

  async function enableMember(memberId: string) {
    if (!input.isOwner) return;
    setMemberLifecycleError(null);
    try {
      await enableMemberMutation.mutateAsync(memberId);
      input.showNotice({ tone: 'success', title: '成员账号已启用', message: '该成员现在可以重新登录。' });
    } catch (reason) {
      const message = formatApiError(reason, '启用成员账号失败');
      setMemberLifecycleError(message);
      input.showNotice({ tone: 'danger', title: '启用成员账号失败', message });
    }
  }

  async function removeMember(memberId: string) {
    if (!input.isOwner) return;
    setMemberLifecycleError(null);
    try {
      await removeMemberMutation.mutateAsync(memberId);
      closeOverlay();
      input.showNotice({ tone: 'success', title: '已移除成员', message: '该成员已移出家庭并吊销会话。' });
    } catch (reason) {
      const message = formatApiError(reason, '移除成员失败');
      setMemberLifecycleError(message);
      input.showNotice({ tone: 'danger', title: '移除成员失败', message });
    }
  }

  async function transferOwnership(memberId: string) {
    if (!input.isOwner) return;
    setMemberLifecycleError(null);
    try {
      await transferOwnershipMutation.mutateAsync(memberId);
      closeOverlay();
      input.showNotice({ tone: 'success', title: '主理人已转交', message: '家庭主理人身份已成功转交。' });
    } catch (reason) {
      const message = formatApiError(reason, '转交主理人失败');
      setMemberLifecycleError(message);
      input.showNotice({ tone: 'danger', title: '转交主理人失败', message });
    }
  }

  async function resetMemberPassword(memberId: string, newPassword?: string): Promise<boolean> {
    if (!input.isOwner) return false;
    setMemberLifecycleError(null);
    try {
      const result = await resetMemberPasswordMutation.mutateAsync({ memberId, newPassword });
      setResetPasswordResult(result);
      input.showNotice({
        tone: 'success',
        title: '密码已重置',
        message: result.temporary_password
          ? '请复制下方一次性临时密码并告知成员。'
          : '已使用自定义临时密码完成重置，该成员现有会话已吊销。',
      });
      return true;
    } catch (reason) {
      const message = formatApiError(reason, '重置成员密码失败');
      setMemberLifecycleError(message);
      input.showNotice({ tone: 'danger', title: '重置成员密码失败', message });
      return false;
    }
  }

  async function submitPassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!passwordForm.currentPassword) {
      setPasswordFormError('请填写当前密码。');
      return;
    }
    if (!passwordForm.newPassword) {
      setPasswordFormError('请填写新密码。');
      return;
    }
    const passwordStrengthError = validatePasswordStrength(passwordForm.newPassword, '新密码');
    if (passwordStrengthError) {
      setPasswordFormError(passwordStrengthError);
      return;
    }
    if (passwordForm.newPassword === passwordForm.currentPassword) {
      setPasswordFormError('新密码不能与当前密码相同。');
      return;
    }
    if (passwordForm.newPassword !== passwordForm.confirmPassword) {
      setPasswordFormError('两次输入的新密码不一致。');
      input.showNotice({ tone: 'warning', title: '还不能修改密码', message: '两次输入的新密码不一致。' });
      return;
    }
    setPasswordFormError(null);
    try {
      await updatePasswordMutation.mutateAsync({
        current_password: passwordForm.currentPassword,
        new_password: passwordForm.newPassword,
      });
    } catch (reason) {
      const message = formatApiError(reason, '修改密码失败');
      setPasswordFormError(message);
      input.showNotice({ tone: 'danger', title: '修改密码失败', message });
    }
  }

  async function submitFamily(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!familyForm.name.trim()) {
      setFamilyFormError('请填写家庭名称。');
      return;
    }
    const foodPreferences = tokenizeFamilyFoodContext(familyForm.foodPreferences);
    const foodAvoidances = tokenizeFamilyFoodContext(familyForm.foodAvoidances);
    const validationError = validateFamilyFoodContext(foodPreferences) ?? validateFamilyFoodContext(foodAvoidances);
    if (validationError) {
      setFamilyFormError(validationError);
      return;
    }
    setFamilyFormError(null);
    try {
      await updateFamilyMutation.mutateAsync({
        name: familyForm.name.trim(),
        motto: familyForm.motto.trim(),
        location: familyForm.location.trim(),
        food_preferences: foodPreferences,
        food_avoidances: foodAvoidances,
        image_media_id: getMediaIds(familyForm.images)[0] ?? null,
        pending_image_job_id: getPendingImageJobId(familyForm.images),
      });
      closeOverlay();
    } catch (reason) {
      const message = isApiError(reason) && reason.status === 403
        ? '只有主理人可以编辑家庭饮食偏好。'
        : formatApiError(reason, '保存家庭信息失败');
      setFamilyFormError(message);
      input.showNotice({
        tone: 'danger',
        title: '保存家庭信息失败',
        message,
      });
    }
  }

  function updateInviteForm(form: InviteFormState) {
    setInviteFormError(null);
    setInviteForm(form);
  }

  function updatePasswordForm(form: PasswordFormState) {
    setPasswordFormError(null);
    setPasswordForm(form);
  }

  function updateFamilyForm(form: FamilyFormState) {
    setFamilyFormError(null);
    setFamilyForm(form);
  }

  function updateProfileForm(form: ProfileFormState) {
    setProfileFormError(null);
    setProfileForm(form);
  }

  function updateMemberEditForm(form: MemberEditFormState) {
    setMemberEditFormError(null);
    setMemberEditForm(form);
  }

  const isMutatingMemberLifecycle =
    disableMemberMutation.isPending
    || enableMemberMutation.isPending
    || removeMemberMutation.isPending
    || transferOwnershipMutation.isPending
    || resetMemberPasswordMutation.isPending;

  return {
    overlayMode,
    setOverlayMode: setControlledOverlayMode,
    inviteForm,
    setInviteForm: updateInviteForm,
    profileForm,
    setProfileForm: updateProfileForm,
    memberEditForm,
    setMemberEditForm: updateMemberEditForm,
    passwordForm,
    setPasswordForm: updatePasswordForm,
    familyForm,
    setFamilyForm: updateFamilyForm,
    inviteFormError,
    passwordFormError,
    familyFormError,
    profileFormError,
    memberEditFormError,
    memberLifecycleError,
    resetPasswordResult,
    isProfileAvatarPromptOpen,
    setIsProfileAvatarPromptOpen,
    isFamilyImagePromptOpen,
    setIsFamilyImagePromptOpen,
    resetInviteForm,
    resetPasswordForm,
    openMemberEdit,
    closeOverlay,
    submitInvite,
    submitProfile,
    submitMemberEdit,
    disableMember,
    enableMember,
    removeMember,
    transferOwnership,
    resetMemberPassword,
    submitPassword,
    submitFamily,
    isCreatingMember: createMemberMutation.isPending,
    isUpdatingProfile: updateProfileMutation.isPending,
    isUpdatingMember: updateMemberMutation.isPending,
    isMutatingMemberLifecycle,
    isUpdatingPassword: updatePasswordMutation.isPending,
    isUpdatingFamily: updateFamilyMutation.isPending,
    profileImageControls: {
      isGenerating: profileImageComposer.state.isGenerating,
      errorMessage: profileImageComposer.state.errorMessage,
      isPromptOpen: isProfileAvatarPromptOpen,
      onPromptOpen: () => setIsProfileAvatarPromptOpen(true),
      onPromptClose: () => setIsProfileAvatarPromptOpen(false),
      onUploadDirect: (files: FileList | null, alt: string) => void profileImageComposer.uploadDirect(files, alt),
      onGenerateText: () => profileImageComposer.generate('text'),
      onReset: () => {
        profileImageComposer.reset();
        setIsProfileAvatarPromptOpen(false);
      },
    },
    familyImageControls: {
      isGenerating: familyImageComposer.state.isGenerating,
      errorMessage: familyImageComposer.state.errorMessage,
      isPromptOpen: isFamilyImagePromptOpen,
      onPromptOpen: () => setIsFamilyImagePromptOpen(true),
      onPromptClose: () => setIsFamilyImagePromptOpen(false),
      onUploadDirect: (files: FileList | null, alt: string) => void familyImageComposer.uploadDirect(files, alt),
      onGenerateText: () => familyImageComposer.generate('text'),
      onReset: () => {
        familyImageComposer.reset();
        setIsFamilyImagePromptOpen(false);
      },
    },
  };
}
