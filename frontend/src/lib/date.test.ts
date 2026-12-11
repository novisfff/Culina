import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  addCalendarDaysToDateKey,
  addDateKeyDays,
  businessDateKey,
  calendarDaysBetweenDateKeys,
  daysBetweenDateKeys,
  getWeekRange,
  hoursBetweenInstants,
  isWithinHours,
  parseDateKey,
  parseUtcIsoTimestamp,
  todayKey,
  toDateKey,
} from './date';

afterEach(() => {
  vi.useRealTimers();
});

describe('date helpers', () => {
  it('formats and parses local date keys without UTC shifting', () => {
    const parsed = parseDateKey('2026-06-08');

    expect(parsed.getFullYear()).toBe(2026);
    expect(parsed.getMonth()).toBe(5);
    expect(parsed.getDate()).toBe(8);
    expect(toDateKey(new Date(2026, 0, 5))).toBe('2026-01-05');
  });

  it('uses the current local calendar date for todayKey', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 5, 28, 23, 30, 0));

    expect(todayKey()).toBe('2026-06-28');
  });

  it('adds days across month and year boundaries', () => {
    expect(addDateKeyDays('2026-01-31', 1)).toBe('2026-02-01');
    expect(addDateKeyDays('2026-01-01', -1)).toBe('2025-12-31');
  });

  it('returns Monday to Sunday week ranges', () => {
    expect(getWeekRange('2026-06-24')).toEqual({ start: '2026-06-22', end: '2026-06-28' });
    expect(getWeekRange('2026-06-28')).toEqual({ start: '2026-06-22', end: '2026-06-28' });
  });

  it('counts whole calendar days between date keys', () => {
    expect(daysBetweenDateKeys('2026-07-01', '2026-06-28')).toBe(3);
    expect(daysBetweenDateKeys('2026-06-27', '2026-06-28')).toBe(-1);
  });

  it('counts calendar days with UTC arithmetic across DST transitions', () => {
    // US spring-forward 2026-03-08. Local midnight subtraction can yield 2 or 4.
    expect(calendarDaysBetweenDateKeys('2026-03-10', '2026-03-07')).toBe(3);
    expect(calendarDaysBetweenDateKeys('2026-03-07', '2026-03-10')).toBe(-3);
    expect(addCalendarDaysToDateKey('2026-03-07', 3)).toBe('2026-03-10');
    expect(addCalendarDaysToDateKey('2026-07-11', 30)).toBe('2026-08-10');
  });

  it('resolves Asia/Shanghai business date keys independent of device local zone', () => {
    // 2026-07-11 23:30 in New York is already 2026-07-12 in Shanghai.
    const instant = new Date('2026-07-12T03:30:00.000Z');
    expect(businessDateKey(instant, 'Asia/Shanghai')).toBe('2026-07-12');
    expect(businessDateKey(instant, 'America/New_York')).toBe('2026-07-11');
  });

  it('measures elapsed hours between ISO instants without todayKey', () => {
    expect(hoursBetweenInstants('2026-07-12T08:00:00.000Z', '2026-07-11T08:00:00.000Z')).toBe(24);
    expect(isWithinHours('2026-07-11T08:00:00.000Z', '2026-07-12T08:00:00.000Z', 24)).toBe(true);
    expect(isWithinHours('2026-07-11T08:00:00.000Z', '2026-07-12T08:00:00.001Z', 24)).toBe(false);
  });

  it('normalizes naive ISO datetimes as UTC in parseUtcIsoTimestamp', () => {
    const expected = Date.parse('2026-08-24T04:15:30Z');
    expect(parseUtcIsoTimestamp('2026-08-24T04:15:30')).toBe(expected);
    expect(parseUtcIsoTimestamp('2026-08-24 04:15:30')).toBe(expected);
    expect(parseUtcIsoTimestamp('2026-08-24T04:15:30Z')).toBe(expected);
    expect(parseUtcIsoTimestamp('2026-08-24T12:15:30+08:00')).toBe(expected);
    expect(parseUtcIsoTimestamp('')).toBeNull();
    expect(parseUtcIsoTimestamp(null)).toBeNull();
    expect(parseUtcIsoTimestamp('not-a-date')).toBeNull();
  });
});
