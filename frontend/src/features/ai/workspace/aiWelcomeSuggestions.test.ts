import { describe, expect, it } from 'vitest';
import {
  AI_WELCOME_SECONDARY_CHIPS,
  AI_WELCOME_SUGGESTIONS,
  getWelcomeTimeGreeting,
} from './AiWorkspaceOptions';

describe('AI welcome suggestions', () => {
  it('defines four symmetrical primary scenario cards and four secondary quick chips', () => {
    expect(AI_WELCOME_SUGGESTIONS).toHaveLength(4);
    expect(AI_WELCOME_SUGGESTIONS.map((item) => item.title)).toEqual([
      '今晚吃什么',
      '消耗临期食材',
      '记刚买的菜',
      '安排下周晚餐',
    ]);
    expect(AI_WELCOME_SUGGESTIONS.map((item) => item.action)).toEqual([
      'send',
      'send',
      'fill',
      'fill',
    ]);
    expect(AI_WELCOME_SUGGESTIONS.every((item) => Boolean(item.icon && item.tone))).toBe(true);
    expect(AI_WELCOME_SECONDARY_CHIPS).toHaveLength(4);
    expect(AI_WELCOME_SECONDARY_CHIPS.every((item) => item.action === 'fill')).toBe(true);

    const allPrompts = [
      ...AI_WELCOME_SUGGESTIONS.map((item) => item.prompt),
      ...AI_WELCOME_SECONDARY_CHIPS.map((item) => item.prompt),
    ];
    expect(new Set(allPrompts).size).toBe(allPrompts.length);
  });

  it('returns time-appropriate Chinese greetings across the day', () => {
    expect(getWelcomeTimeGreeting(new Date('2026-12-05T08:00:00'))).toContain('早上好');
    expect(getWelcomeTimeGreeting(new Date('2026-12-05T12:00:00'))).toContain('中午好');
    expect(getWelcomeTimeGreeting(new Date('2026-12-05T15:00:00'))).toContain('下午好');
    expect(getWelcomeTimeGreeting(new Date('2026-12-05T19:00:00'))).toContain('晚上好');
    expect(getWelcomeTimeGreeting(new Date('2026-12-05T01:00:00'))).toContain('夜深了');
  });
});
