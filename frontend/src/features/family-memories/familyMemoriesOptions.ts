import type { FamilyMemoryCategory, FamilyMemoryScope, FamilyMemorySourceType } from '../../api/types';
import type { OptionChip } from '../../components/ui-kit';

export const FAMILY_MEMORY_SCOPE_OPTIONS: readonly OptionChip<FamilyMemoryScope>[] = [
  {
    value: 'member',
    label: '仅我可见',
  },
  {
    value: 'family',
    label: '共享给全家',
  },
];

export const FAMILY_MEMORY_SCOPE_DESCRIPTIONS: Record<FamilyMemoryScope, string> = {
  member: '仅我可见：只在我自己的私密会话中生效，不会出现在公开家庭会话或家庭活动中。',
  family: '共享给全家：全家人在私密和公开家庭会话中均可参考，适合厨具条件与共用习惯。',
};

export const FAMILY_MEMORY_CATEGORY_OPTIONS: readonly OptionChip<FamilyMemoryCategory>[] = [
  { value: 'appliance', label: '厨具条件' },
  { value: 'routine', label: '做饭习惯' },
  { value: 'preference', label: '口味偏好' },
  { value: 'temporary_constraint', label: '临时约束' },
  { value: 'recipe_note', label: '菜谱备注' },
];

export const FAMILY_MEMORY_CATEGORY_LABELS: Record<FamilyMemoryCategory, string> = {
  appliance: '厨具条件',
  routine: '做饭习惯',
  preference: '口味偏好',
  temporary_constraint: '临时约束',
  recipe_note: '菜谱备注',
};

export const FAMILY_MEMORY_SCOPE_LABELS: Record<FamilyMemoryScope, string> = {
  family: '共享给全家',
  member: '仅我可见',
};

export const FAMILY_MEMORY_SOURCE_LABELS: Record<FamilyMemorySourceType, string> = {
  explicit_user: '对话确认记住',
  manual_ui: '手动添加',
  reflection: '系统归纳',
};

export type FamilyMemoryFilterScope = 'all' | FamilyMemoryScope;

export const FAMILY_MEMORY_FILTER_OPTIONS: readonly OptionChip<FamilyMemoryFilterScope>[] = [
  { value: 'all', label: '全部' },
  { value: 'family', label: '共享给全家' },
  { value: 'member', label: '仅我可见' },
];
