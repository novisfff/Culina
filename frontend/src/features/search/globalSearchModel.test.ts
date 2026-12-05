import { beforeEach, describe, expect, it } from 'vitest';
import {
  buildGlobalSearchRecentStorageKey,
  clearRecentGlobalSearches,
  GLOBAL_SEARCH_RECENT_LIMIT,
  pushRecentGlobalSearch,
  readRecentGlobalSearches,
  splitHighlightedText,
} from './globalSearchModel';

describe('globalSearchModel', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  describe('recent search storage', () => {
    it('isolates recent search history per family and deduplicates case-insensitively', () => {
      pushRecentGlobalSearch('family-a', '番茄');
      pushRecentGlobalSearch('family-a', '鸡蛋');
      pushRecentGlobalSearch('family-a', '番茄');
      pushRecentGlobalSearch('family-b', '牛奶');

      expect(readRecentGlobalSearches('family-a')).toEqual(['番茄', '鸡蛋']);
      expect(readRecentGlobalSearches('family-b')).toEqual(['牛奶']);
      expect(buildGlobalSearchRecentStorageKey('family-a')).not.toBe(
        buildGlobalSearchRecentStorageKey('family-b'),
      );
    });

    it('caps stored recent searches and clears cleanly', () => {
      for (let i = 1; i <= GLOBAL_SEARCH_RECENT_LIMIT + 3; i += 1) {
        pushRecentGlobalSearch('family-1', `关键词${i}`);
      }
      const saved = readRecentGlobalSearches('family-1');
      expect(saved).toHaveLength(GLOBAL_SEARCH_RECENT_LIMIT);
      expect(saved[0]).toBe(`关键词${GLOBAL_SEARCH_RECENT_LIMIT + 3}`);

      expect(clearRecentGlobalSearches('family-1')).toEqual([]);
      expect(readRecentGlobalSearches('family-1')).toEqual([]);
    });

    it('ignores blank terms and corrupted storage payloads', () => {
      localStorage.setItem(buildGlobalSearchRecentStorageKey('family-bad'), '{not-json');
      expect(readRecentGlobalSearches('family-bad')).toEqual([]);
      expect(pushRecentGlobalSearch('family-bad', '   ')).toEqual([]);
    });
  });

  describe('splitHighlightedText', () => {
    it('splits matching substrings case-insensitively and safely escapes regex chars', () => {
      expect(splitHighlightedText('番茄炒蛋（快手）', '番茄')).toEqual([
        { text: '番茄', highlighted: true },
        { text: '炒蛋（快手）', highlighted: false },
      ]);

      expect(splitHighlightedText('A+B 套餐', 'a+b')).toEqual([
        { text: 'A+B', highlighted: true },
        { text: ' 套餐', highlighted: false },
      ]);

      expect(splitHighlightedText('番茄炒蛋', '   ')).toEqual([
        { text: '番茄炒蛋', highlighted: false },
      ]);
    });
  });
});
