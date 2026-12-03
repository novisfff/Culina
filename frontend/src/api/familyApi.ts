import { request } from './request';
import type { FamilyDetail, Member, ResetMemberPasswordResponse } from './types';

export const familyApi = {
  getFamily: () => request<FamilyDetail>('/api/family'),
  updateFamily: (payload: {
    name: string;
    motto: string;
    location: string;
    food_preferences: string[];
    food_avoidances: string[];
    image_media_id?: string | null;
    pending_image_job_id?: string | null;
  }) =>
    request<FamilyDetail>('/api/family', {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  getMembers: (options?: { include_removed?: boolean }) => {
    const query = options?.include_removed ? '?include_removed=true' : '';
    return request<Member[]>(`/api/members${query}`);
  },
  createMember: (payload: {
    username: string;
    display_name: string;
    password: string;
    role: 'Owner' | 'Member';
    email?: string;
  }) =>
    request<Member>('/api/members', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateMember: (
    memberId: string,
    payload: {
      display_name: string;
      email?: string | null;
      phone?: string | null;
      avatar_media_id?: string | null;
      pending_image_job_id?: string | null;
      food_preferences?: string[];
      food_avoidances?: string[];
    }
  ) =>
    request<Member>(`/api/members/${memberId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  disableMember: (memberId: string) =>
    request<Member>(`/api/members/${memberId}/disable`, {
      method: 'POST',
    }),
  enableMember: (memberId: string) =>
    request<Member>(`/api/members/${memberId}/enable`, {
      method: 'POST',
    }),
  removeMember: (memberId: string) =>
    request<Member>(`/api/members/${memberId}/remove`, {
      method: 'POST',
    }),
  transferOwnership: (memberId: string) =>
    request<Member>(`/api/members/${memberId}/transfer-ownership`, {
      method: 'POST',
    }),
  resetMemberPassword: (memberId: string, payload?: { new_password?: string | null }) =>
    request<ResetMemberPasswordResponse>(`/api/members/${memberId}/reset-password`, {
      method: 'POST',
      body: JSON.stringify(payload ?? {}),
    }),
};
