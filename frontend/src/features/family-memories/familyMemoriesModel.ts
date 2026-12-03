import type {
  CreateFamilyMemoryPayload,
  FamilyMemory,
  FamilyMemoryCategory,
  FamilyMemoryScope,
  UpdateFamilyMemoryPayload,
} from '../../api/types';
import { toDateKey, todayKey } from '../../lib/date';
import type { FamilyMemoryFilterScope } from './familyMemoriesOptions';

export interface FamilyMemoryFormState {
  scope: FamilyMemoryScope;
  category: FamilyMemoryCategory;
  content: string;
  expiresDate: string;
}

export function createEmptyFamilyMemoryForm(
  defaultScope: FamilyMemoryScope = 'member',
): FamilyMemoryFormState {
  return {
    scope: defaultScope,
    category: 'appliance',
    content: '',
    expiresDate: '',
  };
}

export function memoryToFormState(memory: FamilyMemory): FamilyMemoryFormState {
  return {
    scope: memory.scope,
    category: memory.category,
    content: memory.content,
    expiresDate: isoToDateInputKey(memory.expires_at),
  };
}

export function isoToDateInputKey(value: string | null | undefined): string {
  if (!value) return '';
  const trimmed = value.trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(trimmed)) return trimmed;
  const parsed = new Date(trimmed);
  if (Number.isNaN(parsed.getTime())) return '';
  return toDateKey(parsed);
}

export function formatMemoryExpiryLabel(value: string | null | undefined, isExpired: boolean): string | null {
  const dateKey = isoToDateInputKey(value);
  if (!dateKey) return null;
  return isExpired ? `已于 ${dateKey} 过期` : `有效至 ${dateKey}`;
}

export function validateFamilyMemoryForm(form: FamilyMemoryFormState): string | null {
  const trimmed = form.content.trim();
  if (!trimmed) {
    return '请填写希望小灶记住的内容。';
  }
  if (trimmed.length > 500) {
    return '记忆内容不能超过 500 个字。';
  }
  if (form.expiresDate) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(form.expiresDate)) {
      return '过期日期格式无效，请选择有效日期。';
    }
    if (form.expiresDate < todayKey()) {
      return '过期日期不能早于今天。';
    }
  }
  return null;
}

export function buildCreateFamilyMemoryPayload(form: FamilyMemoryFormState): CreateFamilyMemoryPayload {
  return {
    scope: form.scope,
    category: form.category,
    content: form.content.trim(),
    ...(form.expiresDate ? { expires_at: form.expiresDate } : {}),
  };
}

export function buildUpdateFamilyMemoryPayload(
  memory: FamilyMemory,
  form: FamilyMemoryFormState,
): UpdateFamilyMemoryPayload {
  const originalDate = isoToDateInputKey(memory.expires_at);
  const payload: UpdateFamilyMemoryPayload = {
    scope: form.scope,
    category: form.category,
    content: form.content.trim(),
    expected_row_version: memory.row_version,
  };
  if (form.expiresDate) {
    payload.expires_at = form.expiresDate;
  } else if (originalDate) {
    payload.clear_expires_at = true;
  }
  return payload;
}

export function filterFamilyMemories(
  items: readonly FamilyMemory[],
  filterScope: FamilyMemoryFilterScope,
): FamilyMemory[] {
  if (filterScope === 'all') return [...items];
  return items.filter((item) => item.scope === filterScope);
}

export function summarizeFamilyMemoryCounts(items: readonly FamilyMemory[]) {
  let familyCount = 0;
  let memberCount = 0;
  for (const item of items) {
    if (item.scope === 'family') familyCount += 1;
    else memberCount += 1;
  }
  return { total: items.length, familyCount, memberCount };
}
