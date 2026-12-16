import { describe, expect, it } from 'vitest';
import type { ActivityLog, Member } from '../../api/types';
import {
  DEFAULT_FAMILY_ACTIVITY_FILTERS,
  buildFamilyActivityActorOptions,
  buildFamilyActivityQuery,
  countSecondaryFamilyActivityFilters,
  familyActivityActionLabel,
  familyActivityActionTone,
  familyActivityActorInitial,
  familyActivityDomain,
  familyActivityEmptyDescription,
  familyActivityEntityLabel,
  familyActivityIconName,
  formatFamilyActivitySummary,
  formatFamilyActivityTime,
  groupFamilyActivitiesByDate,
  hasFamilyActivityFilters,
  resolveFamilyActivityViewerPhase,
} from './FamilyActivityViewerModel';

function activity(overrides: Partial<ActivityLog>): ActivityLog {
  return {
    id: 'activity-1',
    family_id: 'family-1',
    actor_id: 'user-1',
    actor_name: '林然',
    action: 'update',
    entity_type: 'Family',
    entity_id: 'family-1',
    summary: '更新家庭信息',
    created_at: '2026-07-01T10:00:00Z',
    ...overrides,
  };
}

const members = [
  {
    id: 'user-1',
    username: 'lin',
    display_name: '林然',
    avatar_seed: 'lin',
    role: 'Owner',
    status: 'active',
  },
] as Member[];

describe('FamilyActivityViewerModel', () => {
  it('builds API query from preset and field filters', () => {
    expect(
      buildFamilyActivityQuery(
        {
          ...DEFAULT_FAMILY_ACTIVITY_FILTERS,
          datePreset: 'week',
          actorId: 'user-1',
          action: 'update',
          entityType: 'Family',
        },
        50,
        '2026-07-01'
      )
    ).toEqual({
      start_date: '2026-06-29',
      end_date: '2026-07-05',
      actor_id: 'user-1',
      action: 'update',
      entity_type: 'Family',
      limit: 50,
      offset: 0,
    });
  });

  it('uses custom dates when the custom preset is selected', () => {
    expect(
      buildFamilyActivityQuery(
        {
          ...DEFAULT_FAMILY_ACTIVITY_FILTERS,
          datePreset: 'custom',
          startDate: '2026-06-01',
          endDate: '2026-06-30',
        },
        100,
        '2026-07-01'
      )
    ).toMatchObject({
      start_date: '2026-06-01',
      end_date: '2026-06-30',
      limit: 100,
    });
  });

  it('derives actor options from members and activity fallback names', () => {
    const options = buildFamilyActivityActorOptions(
      [
        activity({ actor_id: 'user-1', actor_name: '旧名字' }),
        activity({ id: 'activity-2', actor_id: 'user-2', actor_name: 'AI 助手' }),
      ],
      members
    );

    expect(options).toContainEqual({ value: 'user-2', label: 'AI 助手' });
    expect(options).toContainEqual({ value: 'user-1', label: '林然' });
  });

  it('groups activities by local date with relative today/yesterday anchors', () => {
    const groups = groupFamilyActivitiesByDate(
      [
        activity({ id: 'activity-today', created_at: '2026-07-01T10:00:00Z' }),
        activity({ id: 'activity-yesterday', created_at: '2026-06-30T08:00:00Z' }),
        activity({ id: 'activity-earlier', created_at: '2026-06-28T08:00:00Z' }),
      ],
      '2026-07-01'
    );

    expect(groups.map((group) => group.key)).toEqual(['2026-07-01', '2026-06-30', '2026-06-28']);
    expect(groups[0]?.isToday).toBe(true);
    expect(groups[0]?.label).toMatch(/^今天 · /);
    expect(groups[1]?.isToday).toBe(false);
    expect(groups[1]?.label).toMatch(/^昨天 · /);
    expect(groups[2]?.label).not.toMatch(/今天|昨天/);
    expect(groups[0]?.items.map((item) => item.id)).toEqual(['activity-today']);
  });

  it('maps all backend entity types, semantic domains, icons, and action tones', () => {
    expect(familyActivityActionLabel('create')).toBe('新增');
    expect(familyActivityActionLabel('delete')).toBe('删除');
    expect(familyActivityActionLabel('archive')).toBe('归档');
    expect(familyActivityActionLabel('revert')).toBe('撤销');
    expect(familyActivityActionLabel('unknown_action')).toBe('unknown_action');

    expect(familyActivityEntityLabel('ShoppingListItem')).toBe('采购清单');
    expect(familyActivityEntityLabel('InventoryOperation')).toBe('库存盘点');
    expect(familyActivityEntityLabel('IngredientInventoryState')).toBe('库存状态');
    expect(familyActivityEntityLabel('RecipeCookLog')).toBe('做菜记录');
    expect(familyActivityEntityLabel('FoodScene')).toBe('饮食场景');
    expect(familyActivityEntityLabel('AIOperation')).toBe('小灶助手');
    expect(familyActivityEntityLabel('ai_operation')).toBe('小灶助手');
    expect(familyActivityEntityLabel('family_memory')).toBe('小灶记住的事');
    expect(familyActivityEntityLabel('FamilyModelConfiguration')).toBe('AI 配置');
    expect(familyActivityEntityLabel('family_model_provider_profile')).toBe('模型服务');

    expect(familyActivityDomain({ entity_type: 'InventoryOperation' })).toBe('inventory');
    expect(familyActivityDomain({ entity_type: 'FoodPlanItem' })).toBe('plan');
    expect(familyActivityDomain({ entity_type: 'ShoppingListItem' })).toBe('shopping');
    expect(familyActivityDomain({ entity_type: 'Recipe' })).toBe('recipe');
    expect(familyActivityDomain({ entity_type: 'family_memory' })).toBe('ai');
    expect(familyActivityDomain({ entity_type: 'Family' })).toBe('family');

    expect(familyActivityIconName({ entity_type: 'InventoryOperation', action: 'update' })).toBe('leaf');
    expect(familyActivityIconName({ entity_type: 'Recipe', action: 'update' })).toBe('pot');
    expect(familyActivityIconName({ entity_type: 'family_memory', action: 'create' })).toBe('sparkles');
    expect(familyActivityIconName({ entity_type: 'Membership', action: 'invite' })).toBe('user-plus');

    expect(familyActivityActionTone('create')).toBe('create');
    expect(familyActivityActionTone('revert')).toBe('delete');
    expect(familyActivityActionTone('archive')).toBe('archive');
    expect(familyActivityActionTone('invite')).toBe('invite');
    expect(familyActivityActionTone('update')).toBe('update');

    expect(hasFamilyActivityFilters(DEFAULT_FAMILY_ACTIVITY_FILTERS)).toBe(false);
    expect(hasFamilyActivityFilters({ ...DEFAULT_FAMILY_ACTIVITY_FILTERS, actorId: 'user-1' })).toBe(true);
    expect(countSecondaryFamilyActivityFilters({
      ...DEFAULT_FAMILY_ACTIVITY_FILTERS,
      datePreset: 'week',
      actorId: 'user-1',
      entityType: 'Recipe',
    })).toBe(2);
    expect(familyActivityEmptyDescription(true)).toContain('筛选条件');
  });

  it('extracts AI badge from AI-prefixed summaries and formats HH:mm timestamps', () => {
    expect(formatFamilyActivitySummary({ summary: 'AI 加入购物清单 蚝油', entity_type: 'ShoppingListItem' })).toEqual({
      text: '加入购物清单 蚝油',
      isAi: true,
    });
    expect(formatFamilyActivitySummary({ summary: '加入菜单计划 干煎鸡翅', entity_type: 'FoodPlanItem' })).toEqual({
      text: '加入菜单计划 干煎鸡翅',
      isAi: false,
    });
    expect(familyActivityActorInitial('小猪猪佞臣')).toBe('小');
    expect(familyActivityActorInitial('')).toBe('家');
    expect(formatFamilyActivityTime('2026-07-01T10:05:00Z')).toMatch(/^\d{2}:\d{2}$/);
  });

  it('resolves viewer phase without faking empty before cache exists', () => {
    expect(resolveFamilyActivityViewerPhase({
      queryData: undefined,
      seedData: undefined,
      logs: [],
      isQueryError: false,
      isPreviewError: false,
    })).toBe('loading');
    expect(resolveFamilyActivityViewerPhase({
      queryData: undefined,
      seedData: undefined,
      logs: [],
      isQueryError: true,
      isPreviewError: false,
    })).toBe('error');
    expect(resolveFamilyActivityViewerPhase({
      queryData: [],
      seedData: undefined,
      logs: [],
      isQueryError: false,
      isPreviewError: false,
    })).toBe('empty');
    expect(resolveFamilyActivityViewerPhase({
      queryData: [activity({})],
      seedData: undefined,
      logs: [activity({})],
      isQueryError: true,
      isPreviewError: false,
    })).toBe('ready');
  });
});
