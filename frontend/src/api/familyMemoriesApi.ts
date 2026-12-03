import { request } from './request';
import type {
  CreateFamilyMemoryPayload,
  DeleteFamilyMemoryResponse,
  FamilyMemory,
  FamilyMemoryCategory,
  FamilyMemoryListResponse,
  FamilyMemoryScope,
  UpdateFamilyMemoryPayload,
} from './types';

export const familyMemoriesApi = {
  getFamilyMemories: (options?: {
    include_expired?: boolean;
    scope?: FamilyMemoryScope;
    category?: FamilyMemoryCategory;
  }) => {
    const params = new URLSearchParams();
    if (options?.include_expired) params.set('include_expired', 'true');
    if (options?.scope) params.set('scope', options.scope);
    if (options?.category) params.set('category', options.category);
    const qs = params.toString();
    return request<FamilyMemoryListResponse>(`/api/family/memories${qs ? `?${qs}` : ''}`);
  },
  createFamilyMemory: (payload: CreateFamilyMemoryPayload) =>
    request<FamilyMemory>('/api/family/memories', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateFamilyMemory: (memoryId: string, payload: UpdateFamilyMemoryPayload) =>
    request<FamilyMemory>(`/api/family/memories/${memoryId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  deleteFamilyMemory: (memoryId: string, expectedRowVersion?: number) => {
    const qs = expectedRowVersion !== undefined ? `?expected_row_version=${expectedRowVersion}` : '';
    return request<DeleteFamilyMemoryResponse>(`/api/family/memories/${memoryId}${qs}`, {
      method: 'DELETE',
    });
  },
};
