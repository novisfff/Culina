import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Food, MediaAsset, Recipe } from '../api/types';
import { getFoodCover, getFoodCoverAsset, splitTags, todayKey } from './ui';

function makeAsset(id: string, url: string, source: MediaAsset['source'] = 'upload'): MediaAsset {
  return {
    id,
    name: `${id}.webp`,
    url,
    source,
    alt: id,
    created_at: '2026-12-17T00:00:00Z',
  };
}

afterEach(() => {
  vi.useRealTimers();
});

describe('ui todayKey', () => {
  it('formats the current local calendar day', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 0, 1, 1, 30, 0));

    expect(todayKey()).toBe('2026-01-01');
  });
});

describe('splitTags', () => {
  it('splits Chinese and Western tag separators', () => {
    expect(splitTags('家常菜、快手菜，晚餐/午餐; 清淡；下饭\n孩子也能吃')).toEqual([
      '家常菜',
      '快手菜',
      '晚餐',
      '午餐',
      '清淡',
      '下饭',
      '孩子也能吃',
    ]);
  });
});

describe('getFoodCoverAsset', () => {
  it('prefers the linked recipe cover over a stale food image', () => {
    const staleFoodAsset = makeAsset('stale-food-thumb', '/media/stale-thumb.webp', 'upload');
    const freshRecipeAiAsset = makeAsset('recipe-ai-cover', '/media/recipe-ai.webp', 'ai');
    const food = {
      id: 'food-1',
      recipe_id: 'recipe-1',
      images: [staleFoodAsset],
    } as Food;
    const recipes = [
      {
        id: 'recipe-1',
        images: [freshRecipeAiAsset],
      } as Recipe,
    ];

    expect(getFoodCoverAsset(food, recipes)).toEqual(freshRecipeAiAsset);
    expect(getFoodCover(food, recipes)).toBe('/media/recipe-ai.webp');
  });

  it('falls back to food.images[0] when the linked recipe has no cover', () => {
    const foodAsset = makeAsset('food-fallback', '/media/food-fallback.webp', 'upload');
    const food = {
      id: 'food-2',
      recipe_id: 'recipe-2',
      images: [foodAsset],
    } as Food;
    const recipes = [
      {
        id: 'recipe-2',
        images: [],
      } as unknown as Recipe,
    ];

    expect(getFoodCoverAsset(food, recipes)).toEqual(foodAsset);
    expect(getFoodCover(food, recipes)).toBe('/media/food-fallback.webp');
  });

  it('returns food.images[0] for non-linked foods', () => {
    const foodAsset = makeAsset('takeout-cover', '/media/takeout.webp', 'upload');
    const food = {
      id: 'food-3',
      recipe_id: null,
      images: [foodAsset],
    } as Food;

    expect(getFoodCoverAsset(food, [])).toEqual(foodAsset);
    expect(getFoodCover(food, [])).toBe('/media/takeout.webp');
  });
});
