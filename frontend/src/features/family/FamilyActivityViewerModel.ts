import type { ActivityLog, ActivityLogQuery, Member } from '../../api/types/shell';
import type { DashboardIconName } from '../../app/shellIcons';
import { addDateKeyDays, getWeekRange, todayKey, toDateKey } from '../../lib/date';

export type FamilyActivityDatePreset = 'all' | 'today' | 'week' | 'month' | 'custom';

export type FamilyActivityDomain = 'inventory' | 'plan' | 'shopping' | 'recipe' | 'ai' | 'family';

export type FamilyActivityActionTone = 'create' | 'update' | 'delete' | 'archive' | 'invite';

export type FamilyActivityFilters = {
  datePreset: FamilyActivityDatePreset;
  startDate: string;
  endDate: string;
  actorId: string;
  action: string;
  entityType: string;
};

export type FamilyActivityOption = {
  value: string;
  label: string;
};

export type FamilyActivityGroup = {
  key: string;
  label: string;
  isToday: boolean;
  items: ActivityLog[];
};

export type FamilyActivityQueryState = {
  data: ActivityLog[] | undefined;
  isLoading: boolean;
  isError: boolean;
  isFetching: boolean;
  refetch: () => void;
};

export type FamilyActivityViewerPhase = 'loading' | 'empty' | 'ready' | 'error';

export const FAMILY_ACTIVITY_PAGE_SIZE = 50;

export const DEFAULT_FAMILY_ACTIVITY_FILTERS: FamilyActivityFilters = {
  datePreset: 'all',
  startDate: '',
  endDate: '',
  actorId: '',
  action: '',
  entityType: '',
};

export const FAMILY_ACTIVITY_DATE_PRESETS: Array<{ value: FamilyActivityDatePreset; label: string }> = [
  { value: 'all', label: '全部' },
  { value: 'today', label: '今天' },
  { value: 'week', label: '本周' },
  { value: 'month', label: '近 30 天' },
  { value: 'custom', label: '自定义' },
];

export const FAMILY_ACTIVITY_ACTION_LABELS: Record<string, string> = {
  create: '新增',
  update: '更新',
  delete: '删除',
  archive: '归档',
  invite: '邀请',
  switch: '切换',
  revert: '撤销',
};

export const FAMILY_ACTIVITY_ENTITY_LABELS: Record<string, string> = {
  Family: '家庭',
  Membership: '成员',
  User: '成员',
  FamilySearchProfile: '搜索配置',
  Ingredient: '食材',
  InventoryItem: '库存',
  InventoryOperation: '库存盘点',
  IngredientInventoryState: '库存状态',
  ShoppingListItem: '采购清单',
  Recipe: '菜谱',
  RecipeCookLog: '做菜记录',
  FoodPlanItem: '餐食计划',
  MealLog: '餐食记录',
  Food: '食物',
  FoodScene: '饮食场景',
  family_memory: '小灶记住的事',
  AIOperation: '小灶助手',
  ai_operation: '小灶助手',
  FamilyModelConfiguration: 'AI 配置',
  FamilyModelPriceVersion: '模型价格',
  family_model_provider_profile: '模型服务',
};

const INVENTORY_ENTITIES = new Set([
  'Ingredient',
  'InventoryItem',
  'InventoryOperation',
  'IngredientInventoryState',
]);

const RECIPE_ENTITIES = new Set([
  'Recipe',
  'RecipeCookLog',
  'Food',
  'MealLog',
  'FoodScene',
]);

const AI_ENTITIES = new Set([
  'family_memory',
  'AIOperation',
  'ai_operation',
  'FamilyModelConfiguration',
  'FamilyModelPriceVersion',
  'family_model_provider_profile',
]);

const AI_SUMMARY_PREFIX = /^AI\s+/i;

export function familyActivityActionLabel(action: string) {
  return FAMILY_ACTIVITY_ACTION_LABELS[action] ?? action;
}

export function familyActivityEntityLabel(entityType: string) {
  return FAMILY_ACTIVITY_ENTITY_LABELS[entityType] ?? entityType;
}

export function familyActivityDomain(log: Pick<ActivityLog, 'entity_type'>): FamilyActivityDomain {
  if (log.entity_type === 'ShoppingListItem') return 'shopping';
  if (log.entity_type === 'FoodPlanItem') return 'plan';
  if (INVENTORY_ENTITIES.has(log.entity_type)) return 'inventory';
  if (RECIPE_ENTITIES.has(log.entity_type)) return 'recipe';
  if (AI_ENTITIES.has(log.entity_type)) return 'ai';
  return 'family';
}

export function familyActivityIconName(log: Pick<ActivityLog, 'entity_type' | 'action'>): DashboardIconName {
  const domain = familyActivityDomain(log);
  if (domain === 'shopping') return 'cart';
  if (domain === 'inventory') return 'leaf';
  if (domain === 'plan') return 'calendar';
  if (domain === 'recipe') return 'pot';
  if (domain === 'ai') return 'sparkles';
  if (log.action === 'invite') return 'user-plus';
  return 'family';
}

export function familyActivityActionTone(action: string): FamilyActivityActionTone {
  if (action === 'create') return 'create';
  if (action === 'delete' || action === 'revert') return 'delete';
  if (action === 'archive') return 'archive';
  if (action === 'invite') return 'invite';
  return 'update';
}

export function formatFamilyActivitySummary(log: Pick<ActivityLog, 'summary' | 'entity_type'>): {
  text: string;
  isAi: boolean;
} {
  const trimmed = log.summary.trim();
  const hasPrefix = AI_SUMMARY_PREFIX.test(trimmed);
  const stripped = hasPrefix ? trimmed.replace(AI_SUMMARY_PREFIX, '').trim() : trimmed;
  const isAiEntity = log.entity_type === 'AIOperation' || log.entity_type === 'ai_operation';
  return {
    text: stripped || trimmed,
    isAi: hasPrefix || isAiEntity,
  };
}

export function familyActivityActorInitial(actorName?: string | null): string {
  const trimmed = actorName?.trim() ?? '';
  return Array.from(trimmed)[0] ?? '家';
}

export function familyActivityActorTone(actorId: string): 1 | 2 | 3 {
  let hash = 0;
  for (let index = 0; index < actorId.length; index += 1) {
    hash = (hash * 31 + actorId.charCodeAt(index)) >>> 0;
  }
  return ((hash % 3) + 1) as 1 | 2 | 3;
}

export function formatFamilyActivityTime(createdAt: string): string {
  const date = new Date(createdAt);
  if (Number.isNaN(date.getTime())) return '';
  return new Intl.DateTimeFormat('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(date);
}

export function resolveFamilyActivityDateRange(
  filters: FamilyActivityFilters,
  currentDateKey = todayKey()
): Pick<FamilyActivityFilters, 'startDate' | 'endDate'> {
  if (filters.datePreset === 'today') {
    return { startDate: currentDateKey, endDate: currentDateKey };
  }
  if (filters.datePreset === 'week') {
    const range = getWeekRange(currentDateKey);
    return { startDate: range.start, endDate: range.end };
  }
  if (filters.datePreset === 'month') {
    return { startDate: addDateKeyDays(currentDateKey, -29), endDate: currentDateKey };
  }
  if (filters.datePreset === 'custom') {
    return { startDate: filters.startDate, endDate: filters.endDate };
  }
  return { startDate: '', endDate: '' };
}

export function buildFamilyActivityQuery(
  filters: FamilyActivityFilters,
  limit: number,
  currentDateKey = todayKey()
): ActivityLogQuery {
  const range = resolveFamilyActivityDateRange(filters, currentDateKey);
  return {
    start_date: range.startDate || undefined,
    end_date: range.endDate || undefined,
    actor_id: filters.actorId || undefined,
    action: filters.action || undefined,
    entity_type: filters.entityType || undefined,
    limit,
    offset: 0,
  };
}

export function buildFamilyActivityActorOptions(logs: ActivityLog[], members: Member[]): FamilyActivityOption[] {
  const actorNameById = new Map<string, string>();
  members.forEach((member) => actorNameById.set(member.id, member.display_name));
  logs.forEach((log) => {
    if (!actorNameById.has(log.actor_id) && log.actor_name) {
      actorNameById.set(log.actor_id, log.actor_name);
    }
  });
  return Array.from(actorNameById.entries())
    .map(([value, label]) => ({ value, label }))
    .sort((first, second) => first.label.localeCompare(second.label, 'zh-CN'));
}

export function buildFamilyActivityActionOptions(logs: ActivityLog[]): FamilyActivityOption[] {
  return Array.from(new Set(logs.map((log) => log.action).filter(Boolean)))
    .map((value) => ({ value, label: familyActivityActionLabel(value) }))
    .sort((first, second) => first.label.localeCompare(second.label, 'zh-CN'));
}

export function buildFamilyActivityEntityOptions(logs: ActivityLog[]): FamilyActivityOption[] {
  return Array.from(new Set(logs.map((log) => log.entity_type).filter(Boolean)))
    .map((value) => ({ value, label: familyActivityEntityLabel(value) }))
    .sort((first, second) => first.label.localeCompare(second.label, 'zh-CN'));
}

export function groupFamilyActivitiesByDate(
  logs: ActivityLog[],
  currentDateKey = todayKey()
): FamilyActivityGroup[] {
  const groups = new Map<string, ActivityLog[]>();
  const yesterdayKey = addDateKeyDays(currentDateKey, -1);

  logs.forEach((log) => {
    const key = toDateKey(new Date(log.created_at));
    groups.set(key, [...(groups.get(key) ?? []), log]);
  });

  return Array.from(groups.entries()).map(([key, items]) => {
    const formattedDate = new Intl.DateTimeFormat('zh-CN', {
      month: 'long',
      day: 'numeric',
      weekday: 'short',
    })
      .format(new Date(`${key}T00:00:00`))
      .replace(/日(?=周)/, '日 ');
    const isToday = key === currentDateKey;
    const label = isToday
      ? `今天 · ${formattedDate}`
      : key === yesterdayKey
        ? `昨天 · ${formattedDate}`
        : formattedDate;
    return {
      key,
      label,
      isToday,
      items,
    };
  });
}

export function familyActivityEmptyDescription(hasFilters: boolean) {
  if (hasFilters) {
    return '当前筛选条件下还没有匹配的活动记录，可以切换日期范围或清空筛选试试。';
  }
  return '记录餐食、采购、食材和家庭信息后，这里会展示协作动态。';
}

export function hasFamilyActivityFilters(filters: FamilyActivityFilters) {
  return (
    filters.datePreset !== 'all' ||
    Boolean(filters.actorId) ||
    Boolean(filters.action) ||
    Boolean(filters.entityType)
  );
}

export function countSecondaryFamilyActivityFilters(filters: FamilyActivityFilters) {
  return [filters.actorId, filters.entityType, filters.action].filter(Boolean).length;
}

export function resolveFamilyActivityViewerPhase(input: {
  queryData: ActivityLog[] | undefined;
  seedData: ActivityLog[] | undefined;
  logs: ActivityLog[];
  isQueryError: boolean;
  isPreviewError: boolean;
}): FamilyActivityViewerPhase {
  const hasCachedData = input.queryData !== undefined || input.seedData !== undefined;
  if (hasCachedData) {
    return input.logs.length === 0 ? 'empty' : 'ready';
  }
  if (input.isQueryError || input.isPreviewError) {
    return 'error';
  }
  return 'loading';
}
