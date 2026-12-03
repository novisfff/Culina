import { describe, expect, it } from 'vitest';
import type { FamilyMemory } from '../../api/types';
import {
  buildCreateFamilyMemoryPayload,
  buildUpdateFamilyMemoryPayload,
  createEmptyFamilyMemoryForm,
  filterFamilyMemories,
  formatMemoryExpiryLabel,
  memoryToFormState,
  summarizeFamilyMemoryCounts,
  validateFamilyMemoryForm,
} from './familyMemoriesModel';

const SAMPLE_MEMORY: FamilyMemory = {
  id: 'family_memory-1',
  family_id: 'family-1',
  scope: 'family',
  subject_user_id: null,
  category: 'appliance',
  normalized_key: 'appliance:air_fryer',
  content: '家里没有烤箱只有空气炸锅',
  confidence: 1,
  source_type: 'explicit_user',
  source_conversation_id: 'conv-1',
  source_visibility: 'family',
  status: 'active',
  is_expired: false,
  expires_at: '2099-05-01T15:59:59+00:00',
  row_version: 3,
  created_at: '2026-12-03T10:00:00+00:00',
  updated_at: '2026-12-03T10:00:00+00:00',
  created_by: 'user-1',
  updated_by: 'user-1',
  can_edit: true,
  can_delete: true,
  can_convert_to_member: true,
};

describe('familyMemoriesModel', () => {
  it('validates content length and past expiry date', () => {
    expect(validateFamilyMemoryForm(createEmptyFamilyMemoryForm())).toContain('填写');
    expect(
      validateFamilyMemoryForm({
        scope: 'member',
        category: 'temporary_constraint',
        content: '这周吃清淡',
        expiresDate: '2020-01-01',
      }),
    ).toContain('早于今天');
    expect(
      validateFamilyMemoryForm({
        scope: 'family',
        category: 'appliance',
        content: '家里只有空气炸锅',
        expiresDate: '2099-12-31',
      }),
    ).toBeNull();
  });

  it('builds create and update payloads with clear_expires_at when clearing an existing date', () => {
    const createPayload = buildCreateFamilyMemoryPayload({
      scope: 'member',
      category: 'routine',
      content: '  工作日 30 分钟内开饭  ',
      expiresDate: '',
    });
    expect(createPayload).toEqual({
      scope: 'member',
      category: 'routine',
      content: '工作日 30 分钟内开饭',
    });

    const editForm = memoryToFormState(SAMPLE_MEMORY);
    expect(editForm.expiresDate).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    const updatePayload = buildUpdateFamilyMemoryPayload(SAMPLE_MEMORY, {
      ...editForm,
      expiresDate: '',
      content: '家里有空气炸锅和电饭煲',
    });
    expect(updatePayload).toEqual({
      scope: 'family',
      category: 'appliance',
      content: '家里有空气炸锅和电饭煲',
      expected_row_version: 3,
      clear_expires_at: true,
    });
  });

  it('filters and counts family vs member memories and formats expiry labels', () => {
    const privateMem: FamilyMemory = {
      ...SAMPLE_MEMORY,
      id: 'family_memory-2',
      scope: 'member',
      subject_user_id: 'user-1',
      expires_at: null,
    };
    expect(summarizeFamilyMemoryCounts([SAMPLE_MEMORY, privateMem])).toEqual({
      total: 2,
      familyCount: 1,
      memberCount: 1,
    });
    expect(filterFamilyMemories([SAMPLE_MEMORY, privateMem], 'family')).toHaveLength(1);
    expect(filterFamilyMemories([SAMPLE_MEMORY, privateMem], 'member')).toHaveLength(1);
    expect(formatMemoryExpiryLabel('2099-05-01', false)).toBe('有效至 2099-05-01');
    expect(formatMemoryExpiryLabel('2025-05-01', true)).toBe('已于 2025-05-01 过期');
  });
});
