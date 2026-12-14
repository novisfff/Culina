// @vitest-environment jsdom

import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { FoodPlanItem } from '../../api/types';
import { FoodPlanWeekMobilePage } from './FoodPlanWeekMobilePage';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

const plannedBreakfast: FoodPlanItem = {
  id: 'plan-breakfast-1',
  family_id: 'family-1',
  user_id: 'user-1',
  food_id: 'food-milk',
  food_name: '低温全脂鲜牛奶',
  food_type: 'readyMade',
  recipe_id: null,
  recipe_title: '',
  plan_date: '2026-12-02',
  meal_type: 'breakfast',
  note: '配吐司',
  status: 'planned',
  row_version: 1,
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-01T00:00:00Z',
};

const days = [
  { date: '2026-11-30', label: '周一', items: [] },
  { date: '2026-12-01', label: '周二', items: [] },
  { date: '2026-12-02', label: '今天', items: [plannedBreakfast] },
  { date: '2026-12-03', label: '周四', items: [] },
  { date: '2026-12-04', label: '周五', items: [] },
  { date: '2026-12-05', label: '周六', items: [] },
  { date: '2026-12-06', label: '周日', items: [] },
];

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

function renderPage(overrides: Partial<Parameters<typeof FoodPlanWeekMobilePage>[0]> = {}) {
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
  const props: Parameters<typeof FoodPlanWeekMobilePage>[0] = {
    weekRange: { start: '2026-11-30', end: '2026-12-06' },
    days,
    selectedDate: '2026-12-02',
    todayDate: '2026-12-02',
    onSelectDate: vi.fn(),
    onPreviousWeek: vi.fn(),
    onCurrentWeek: vi.fn(),
    onNextWeek: vi.fn(),
    onCreatePlan: vi.fn(),
    onOpenItem: vi.fn(),
    onBack: vi.fn(),
    ...overrides,
  };
  act(() => {
    root?.render(<FoodPlanWeekMobilePage {...props} />);
  });
  return { view: container, props };
}

describe('FoodPlanWeekMobilePage', () => {
  it('groups planned meals into the 4 meal slots and prefills mealType when clicking an empty slot', () => {
    const onCreatePlan = vi.fn();
    const onOpenItem = vi.fn();
    const { view } = renderPage({ onCreatePlan, onOpenItem });

    expect(view.querySelectorAll('.food-plan-week-mobile-day')).toHaveLength(7);
    expect(view.querySelector('.food-plan-week-mobile-slot.tone-breakfast')?.textContent).toContain('低温全脂鲜牛奶');

    const arrangeLunch = view.querySelector<HTMLButtonElement>('[aria-label="安排午餐"]');
    act(() => arrangeLunch?.click());
    expect(onCreatePlan).toHaveBeenCalledWith({ planDate: '2026-12-02', mealType: 'lunch' });

    const plannedItem = view.querySelector<HTMLButtonElement>('.food-plan-week-mobile-item');
    act(() => plannedItem?.click());
    expect(onOpenItem).toHaveBeenCalledWith(plannedBreakfast);
  });

  it('uses date-accurate empty copy when viewing a non-today empty day and supports week navigation', () => {
    const onPreviousWeek = vi.fn();
    const onCurrentWeek = vi.fn();
    const onNextWeek = vi.fn();
    const { view } = renderPage({
      selectedDate: '2026-11-30',
      onPreviousWeek,
      onCurrentWeek,
      onNextWeek,
    });

    expect(view.textContent).toContain('2026年11月');
    expect(view.textContent).toContain('这一天还没有排餐');

    act(() => view.querySelector<HTMLButtonElement>('[aria-label="前 7 天"]')?.click());
    act(() => view.querySelector<HTMLButtonElement>('[aria-label="后 7 天"]')?.click());
    const currentWeekBtn = Array.from(view.querySelectorAll<HTMLButtonElement>('.food-plan-week-mobile-switcher button'))
      .find((btn) => btn.textContent?.trim() === '今天');
    act(() => currentWeekBtn?.click());

    expect(onPreviousWeek).toHaveBeenCalledTimes(1);
    expect(onNextWeek).toHaveBeenCalledTimes(1);
    expect(onCurrentWeek).toHaveBeenCalledTimes(1);
  });

  it('marks Monday crossing with 下周 and yesterday with 昨 in a rolling weekend window', () => {
    const rollingDays = [
      { date: '2026-12-12', label: '周六', items: [] },
      { date: '2026-12-13', label: '今天', items: [] },
      { date: '2026-12-14', label: '周一', items: [] },
      { date: '2026-12-15', label: '周二', items: [] },
      { date: '2026-12-16', label: '周三', items: [] },
      { date: '2026-12-17', label: '周四', items: [] },
      { date: '2026-12-18', label: '周五', items: [] },
    ];
    const { view } = renderPage({
      weekRange: { start: '2026-12-12', end: '2026-12-18' },
      days: rollingDays,
      selectedDate: '2026-12-13',
      todayDate: '2026-12-13',
    });

    const satBtn = view.querySelector<HTMLButtonElement>('button[data-date="2026-12-12"]');
    const sunBtn = view.querySelector<HTMLButtonElement>('button[data-date="2026-12-13"]');
    const monBtn = view.querySelector<HTMLButtonElement>('button[data-date="2026-12-14"]');

    expect(satBtn?.classList.contains('is-past')).toBe(true);
    expect(satBtn?.querySelector('.food-plan-week-mobile-day-weekday')?.textContent).toBe('昨');
    expect(sunBtn?.querySelector('.food-plan-week-mobile-day-weekday')?.textContent).toBe('今');
    expect(monBtn?.classList.contains('is-week-boundary')).toBe(true);
    expect(monBtn?.querySelector('.food-plan-week-mobile-boundary-tag')?.textContent).toBe('下周');
  });
});
