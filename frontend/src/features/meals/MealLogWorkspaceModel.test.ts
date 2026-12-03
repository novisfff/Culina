import { afterEach, describe, expect, it, vi } from 'vitest';
import type { MealInsight, MealLog, Member } from '../../api/types';
import {
  buildMealInsightPresentation,
  buildMealLogWorkspaceViewModel,
  filterMealLogs,
  formatDateGroupLabel,
  getMealMediaCount,
  getMealParticipantCount,
  getMealRatingValue,
  getMealTone,
  getWeekRecordCount,
  groupMealsByDate,
  selectInitialMeal,
} from './MealLogWorkspaceModel';

function makeMealLog(id: string, overrides: Partial<MealLog> = {}): MealLog {
  return {
    id,
    family_id: 'family-1',
    date: '2026-06-02',
    meal_type: 'dinner',
    food_entries: [{ id: `${id}-entry`, food_id: 'food-1', food_name: '番茄炒蛋', servings: 1, note: '', rating: null }],
    participant_user_ids: [],
    notes: '',
    mood: '',
    photos: [],
    row_version: 1,
    created_at: '2026-06-02T10:30:00Z',
    updated_at: '2026-06-02T10:30:00Z',
    ...overrides,
  };
}

const member: Member = {
  id: 'user-1',
  username: 'mom',
  display_name: '妈妈',
  avatar_seed: 'seed',
  role: 'Owner',
  status: 'active',
};

afterEach(() => {
  vi.useRealTimers();
});

describe('MealLogWorkspaceModel', () => {
  it('filters meal logs by search and meal type without status debt', () => {
    const lunchWithNote = makeMealLog('meal-lunch', { notes: '很香', meal_type: 'lunch' });
    const dinner = makeMealLog('meal-dinner', {
      food_entries: [{ id: 'entry-2', food_id: 'food-2', food_name: '粥', servings: 1, note: '', rating: null }],
    });

    expect(
      filterMealLogs({
        meals: [lunchWithNote, dinner],
        searchQuery: '香',
        mealFilter: 'lunch',
      }),
    ).toEqual([lunchWithNote]);

    expect(
      filterMealLogs({
        meals: [lunchWithNote, dinner],
        searchQuery: '手动补录',
        mealFilter: 'all',
      }),
    ).toEqual([]);
  });

  it('maps meal types to explicit tone class names', () => {
    expect(getMealTone('breakfast')).toBe('meal-tone-breakfast');
    expect(getMealTone('lunch')).toBe('meal-tone-lunch');
    expect(getMealTone('dinner')).toBe('meal-tone-dinner');
    expect(getMealTone('snack')).toBe('meal-tone-snack');
  });

  it('groups meals by date while preserving order', () => {
    const groups = groupMealsByDate([
      makeMealLog('meal-1', { date: '2026-06-02' }),
      makeMealLog('meal-2', { date: '2026-06-02' }),
      makeMealLog('meal-3', { date: '2026-06-01' }),
    ]);

    expect(groups.map((group) => [group.date, group.meals.map((meal) => meal.id)])).toEqual([
      ['2026-06-02', ['meal-1', 'meal-2']],
      ['2026-06-01', ['meal-3']],
    ]);
  });

  it('counts meals inside the rolling 7-day window using local date keys', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-06-08T10:00:00+08:00'));

    expect(getWeekRecordCount([
      makeMealLog('meal-1', { date: '2026-06-08' }),
      makeMealLog('meal-2', { date: '2026-06-02' }),
      makeMealLog('meal-3', { date: '2026-06-01' }),
    ])).toBe(2);
  });

  it('builds a workspace view model with participant and present-value counts', () => {
    const meal = makeMealLog('meal-1', {
      participant_user_ids: ['user-1'],
      photos: [
        {
          id: 'photo-1',
          name: 'meal',
          url: '/media/meal.jpg',
          source: 'upload',
          alt: 'meal',
          created_at: '2026-06-02T10:30:00Z',
        },
      ],
      food_entries: [
        { id: 'entry-1', food_id: 'food-1', food_name: '番茄炒蛋', servings: 1, note: '', rating: 4.5 },
      ],
    });
    const model = buildMealLogWorkspaceViewModel({
      recentMeals: [meal],
      members: [member],
      selectedMealId: meal.id,
      searchQuery: '',
      mealFilter: 'all',
    });

    expect(model.selectedParticipantMembers.map((item) => item.display_name)).toEqual(['妈妈']);
    expect(model.selectedParticipantCount).toBe(1);
    expect(model.selectedMediaCount).toBe(1);
    expect(model.selectedRatingValue).toContain('4.5');
    expect(model).not.toHaveProperty('basicMeals');
    expect(model).not.toHaveProperty('enrichedCount');
    expect(model).not.toHaveProperty('selectedSource');
  });

  it('hides zero participant/media/rating counts', () => {
    const meal = makeMealLog('meal-minimal', {
      photos: [],
      notes: '',
      mood: '',
      participant_user_ids: [],
    });
    expect(getMealParticipantCount(meal)).toBeNull();
    expect(getMealMediaCount(meal)).toBeNull();
    expect(getMealRatingValue(meal)).toBeNull();
  });

  it('does not select an older record ahead of a newer valid record', () => {
    const older = makeMealLog('old', { date: '2026-07-11', created_at: '2026-07-11T10:00:00Z' });
    const newer = makeMealLog('new', { date: '2026-07-12', created_at: '2026-07-12T10:00:00Z' });
    expect(selectInitialMeal([older, newer])?.id).toBe('new');
  });

  it('formats today, yesterday, and spaced weekday labels in date groups', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-07-16T10:00:00+08:00'));

    expect(formatDateGroupLabel('2026-07-16')).toMatch(/^今天 · 7月16日 周/);
    expect(formatDateGroupLabel('2026-07-15')).toMatch(/^昨天 · 7月15日 周/);
    expect(formatDateGroupLabel('2026-07-14')).toMatch(/^7月14日 周/);
  });

  it('falls back to the newest meal when no selection is provided', () => {
    const older = makeMealLog('old', { date: '2026-07-11', created_at: '2026-07-11T10:00:00Z' });
    const newer = makeMealLog('new', {
      date: '2026-07-12',
      created_at: '2026-07-12T10:00:00Z',
      notes: '有备注',
    });
    const model = buildMealLogWorkspaceViewModel({
      recentMeals: [older, newer],
      members: [],
      selectedMealId: null,
      searchQuery: '',
      mealFilter: 'all',
    });
    expect(model.selectedMeal?.id).toBe('new');
  });
});

function makeInsight(overrides: Partial<MealInsight> & Pick<MealInsight, 'kind'>): MealInsight {
  return {
    kind: overrides.kind,
    food: {
      id: 'food-1',
      name: '番茄炒蛋',
      food_type: 'selfMade',
      cover: null,
      ...overrides.food,
    },
    evidence: {
      meal_count: 4,
      last_eaten_on: '2026-07-10',
      rating_count: 2,
      average_rating: 4.5,
      window_days: 30,
      ...overrides.evidence,
    },
  };
}

describe('buildMealInsightPresentation', () => {
  it('maps repurchase takeout to 值得再点 with rating evidence', () => {
    expect(
      buildMealInsightPresentation(
        makeInsight({
          kind: 'repurchase',
          food: { id: 'food-t', name: '黄焖鸡', food_type: 'takeout', cover: null },
          evidence: {
            meal_count: 3,
            last_eaten_on: '2026-07-01',
            rating_count: 2,
            average_rating: 4.5,
            window_days: 180,
          },
        }),
      ),
    ).toEqual({
      title: '还想再点',
      evidence: '2 次评分，平均 4.5 分',
    });
  });

  it('maps missed title and days-ago evidence from window_days', () => {
    const missed = makeInsight({
      kind: 'missed',
      evidence: {
        meal_count: 5,
        last_eaten_on: '2026-06-07',
        rating_count: 0,
        average_rating: null,
        window_days: 38,
      },
    });
    expect(buildMealInsightPresentation(missed).title).toBe('一个月没吃');
    expect(buildMealInsightPresentation(missed).evidence).toBe('上次是 38 天前');
  });

  it('maps frequent and repeated meal-count evidence from API facts only', () => {
    expect(
      buildMealInsightPresentation(
        makeInsight({
          kind: 'frequent_recent',
          evidence: {
            meal_count: 4,
            last_eaten_on: '2026-07-10',
            rating_count: 0,
            average_rating: null,
            window_days: 30,
          },
        }),
      ),
    ).toEqual({
      title: '家里最近常吃',
      evidence: '近 30 天吃了 4 顿',
    });
    expect(
      buildMealInsightPresentation(
        makeInsight({
          kind: 'repeated_choice',
          food: { id: 'f5', name: '咖啡', food_type: 'readyMade', cover: null },
          evidence: {
            meal_count: 2,
            last_eaten_on: '2026-07-12',
            rating_count: 0,
            average_rating: null,
            window_days: 30,
          },
        }),
      ),
    ).toEqual({
      title: '最近常选',
      evidence: '近 30 天吃了 2 顿',
    });
  });
});
