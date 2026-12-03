import { describe, expect, it } from 'vitest';
import { createFoodPlanDateOptions, resolveFoodPlanDate } from './foodPlanDateOptions';

describe('food plan dialog date window', () => {
  it('starts yesterday and exposes exactly seven dates', () => {
    expect(createFoodPlanDateOptions('2026-07-17')).toEqual([
      '2026-07-16',
      '2026-07-17',
      '2026-07-18',
      '2026-07-19',
      '2026-07-20',
      '2026-07-21',
      '2026-07-22',
    ]);
  });

  it('switches to the target Monday-Sunday week when selectedDate falls outside the default window', () => {
    expect(createFoodPlanDateOptions('2026-11-30', '2026-12-06')).toEqual([
      '2026-11-30',
      '2026-12-01',
      '2026-12-02',
      '2026-12-03',
      '2026-12-04',
      '2026-12-05',
      '2026-12-06',
    ]);
    expect(createFoodPlanDateOptions('2026-12-03', '2026-12-10')).toEqual([
      '2026-12-07',
      '2026-12-08',
      '2026-12-09',
      '2026-12-10',
      '2026-12-11',
      '2026-12-12',
      '2026-12-13',
    ]);
  });

  it('keeps yesterday, today, and future explicit dates while clamping stale past dates to today', () => {
    expect(resolveFoodPlanDate('2026-07-16', '2026-07-17')).toBe('2026-07-16');
    expect(resolveFoodPlanDate('2026-07-18', '2026-07-17')).toBe('2026-07-18');
    expect(resolveFoodPlanDate('2026-07-23', '2026-07-17')).toBe('2026-07-23');
    expect(resolveFoodPlanDate('2026-07-27', '2026-07-17')).toBe('2026-07-27');
    expect(resolveFoodPlanDate('2026-07-13', '2026-07-17')).toBe('2026-07-17');
    expect(resolveFoodPlanDate(undefined, '2026-07-17')).toBe('2026-07-17');
  });
});
