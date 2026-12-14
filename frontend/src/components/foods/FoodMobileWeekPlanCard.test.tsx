// @vitest-environment jsdom

import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { FoodPlanItem, MealType } from '../../api/types/food';
import { FoodMobileWeekPlanCard, type MobileWeekPlanDay } from './FoodMobileWeekPlanCard';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

function buildPlanItem(overrides: Partial<FoodPlanItem> = {}): FoodPlanItem {
  return {
    id: 'plan-1',
    family_id: 'family-1',
    user_id: 'user-1',
    plan_date: '2026-12-03',
    meal_type: 'breakfast',
    food_id: 'food-1',
    food_name: '盒装牛奶',
    food_type: 'readyMade',
    recipe_id: null,
    recipe_title: '',
    note: '',
    status: 'planned',
    row_version: 1,
    created_at: '2026-12-03T01:00:00Z',
    updated_at: '2026-12-03T01:00:00Z',
    ...overrides,
  };
}

function buildWeekDays(itemsByDate: Partial<Record<string, FoodPlanItem[]>> = {}): MobileWeekPlanDay[] {
  return [
    '2026-11-30',
    '2026-12-01',
    '2026-12-02',
    '2026-12-03',
    '2026-12-04',
    '2026-12-05',
    '2026-12-06',
  ].map((date) => ({
    date,
    label: date,
    items: itemsByDate[date] ?? [],
  }));
}

function renderCard(options: {
  days?: MobileWeekPlanDay[];
  todayDate?: string;
  onOpenWeekPlan?: ReturnType<typeof vi.fn<(date: string) => void>>;
  onOpenPlanItem?: ReturnType<typeof vi.fn<(item: FoodPlanItem) => void>>;
  onCreatePlan?: ReturnType<typeof vi.fn<(defaults?: Partial<{ planDate: string; mealType: MealType }>) => void>>;
} = {}) {
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);

  const onOpenWeekPlan = options.onOpenWeekPlan ?? vi.fn<(date: string) => void>();
  const onOpenPlanItem = options.onOpenPlanItem ?? vi.fn<(item: FoodPlanItem) => void>();
  const onCreatePlan = options.onCreatePlan ?? vi.fn<(defaults?: Partial<{ planDate: string; mealType: MealType }>) => void>();

  act(() => {
    root?.render(
      <FoodMobileWeekPlanCard
        weekRange={{ start: '2026-11-30', end: '2026-12-06' }}
        days={options.days ?? buildWeekDays()}
        todayDate={options.todayDate ?? '2026-12-03'}
        onOpenWeekPlan={onOpenWeekPlan}
        onOpenPlanItem={onOpenPlanItem}
        onCreatePlan={onCreatePlan}
      />,
    );
  });

  return { view: container, onOpenWeekPlan, onOpenPlanItem, onCreatePlan };
}

describe('FoodMobileWeekPlanCard', () => {
  it('shows today meals inline in meal order and opens item details on click', () => {
    const dinner = buildPlanItem({
      id: 'plan-dinner',
      meal_type: 'dinner',
      food_name: '番茄炒蛋',
      recipe_id: 'recipe-1',
      status: 'completed',
      meal_log_id: 'log-1',
    });
    const breakfast = buildPlanItem({
      id: 'plan-breakfast',
      meal_type: 'breakfast',
      food_name: '盒装牛奶',
    });

    const { view, onOpenPlanItem } = renderCard({
      days: buildWeekDays({
        '2026-12-03': [dinner, breakfast],
      }),
    });

    const todayDayBtn = view.querySelector<HTMLButtonElement>('button[data-date="2026-12-03"]');
    expect(todayDayBtn?.getAttribute('aria-pressed')).toBe('true');

    const rows = Array.from(view.querySelectorAll<HTMLButtonElement>('.mobile-food-week-agenda-item'));
    expect(rows).toHaveLength(2);
    expect(rows[0].textContent).toContain('早餐');
    expect(rows[0].textContent).toContain('盒装牛奶');
    expect(rows[0].textContent).toContain('计划中');
    expect(rows[1].textContent).toContain('晚餐');
    expect(rows[1].textContent).toContain('番茄炒蛋');
    expect(rows[1].textContent).toContain('已记录');

    act(() => rows[0].click());
    expect(onOpenPlanItem).toHaveBeenCalledWith(breakfast);
  });

  it('switches inline agenda when tapping another date and opens empty quick meal slots', () => {
    const wedItem = buildPlanItem({
      id: 'plan-wed',
      plan_date: '2026-12-02',
      meal_type: 'lunch',
      food_name: '板栗烧鸡',
    });

    const { view, onCreatePlan, onOpenWeekPlan } = renderCard({
      days: buildWeekDays({
        '2026-12-02': [wedItem],
      }),
    });

    // Today (12/03) is empty and exposes direct quick-add meal slots
    const quickSlots = Array.from(view.querySelectorAll<HTMLButtonElement>('.mobile-food-week-quick-slot'));
    expect(quickSlots.map((btn) => btn.textContent?.trim())).toEqual(['早餐', '午餐', '晚餐']);
    act(() => quickSlots[2].click());
    expect(onCreatePlan).toHaveBeenCalledWith({ planDate: '2026-12-03', mealType: 'dinner' });

    // Tap Wednesday (12/02) to preview its meals inline
    const wedBtn = view.querySelector<HTMLButtonElement>('button[data-date="2026-12-02"]');
    act(() => wedBtn?.click());
    expect(wedBtn?.getAttribute('aria-pressed')).toBe('true');
    expect(view.querySelector('.mobile-food-week-agenda-list')?.textContent).toContain('板栗烧鸡');

    // Opening full week preserves selected date
    act(() => view.querySelector<HTMLButtonElement>('.mobile-food-week-open')?.click());
    expect(onOpenWeekPlan).toHaveBeenCalledWith('2026-12-02');

    // Clicking "回今天" returns selection back to today
    const backTodayBtn = view.querySelector<HTMLButtonElement>('.mobile-food-week-back-today');
    expect(backTodayBtn?.textContent).toBe('回今天');
    act(() => backTodayBtn?.click());
    expect(view.querySelector<HTMLButtonElement>('button[data-date="2026-12-03"]')?.getAttribute('aria-pressed')).toBe('true');

    // Past days older than yesterday do not show quick-schedule buttons that would clamp to today
    const pastMonBtn = view.querySelector<HTMLButtonElement>('button[data-date="2026-11-30"]');
    act(() => pastMonBtn?.click());
    expect(view.querySelectorAll('.mobile-food-week-quick-slot')).toHaveLength(0);
    expect(view.querySelector('.mobile-food-week-back-today')?.textContent).toBe('回今天');
  });

  it('caps inline rows at 3 and offers a direct link for overflow meals', () => {
    const items = [
      buildPlanItem({ id: 'p1', meal_type: 'breakfast', food_name: '盒装牛奶' }),
      buildPlanItem({ id: 'p2', meal_type: 'lunch', food_name: '番茄炒蛋' }),
      buildPlanItem({ id: 'p3', meal_type: 'dinner', food_name: '清炒西兰花' }),
      buildPlanItem({ id: 'p4', meal_type: 'snack', food_name: '苹果' }),
    ];

    const { view, onOpenWeekPlan } = renderCard({
      days: buildWeekDays({ '2026-12-03': items }),
    });

    expect(view.querySelectorAll('.mobile-food-week-agenda-item')).toHaveLength(3);
    const moreBtn = view.querySelector<HTMLButtonElement>('.mobile-food-week-agenda-more');
    expect(moreBtn?.textContent).toContain('还有 1 项安排');
    act(() => moreBtn?.click());
    expect(onOpenWeekPlan).toHaveBeenCalledWith('2026-12-03');
  });

  it('supports rolling weekend window crossing with 下周 badge and 7-day navigation controls', () => {
    const rollingDays: MobileWeekPlanDay[] = [
      '2026-12-12',
      '2026-12-13',
      '2026-12-14',
      '2026-12-15',
      '2026-12-16',
      '2026-12-17',
      '2026-12-18',
    ].map((date) => ({ date, label: date, items: [] }));
    const onPreviousWeek = vi.fn();
    const onCurrentWeek = vi.fn();
    const onNextWeek = vi.fn();

    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
    act(() => {
      root?.render(
        <FoodMobileWeekPlanCard
          weekRange={{ start: '2026-12-12', end: '2026-12-18' }}
          days={rollingDays}
          todayDate="2026-12-13"
          onPreviousWeek={onPreviousWeek}
          onCurrentWeek={onCurrentWeek}
          onNextWeek={onNextWeek}
          onOpenWeekPlan={vi.fn()}
        />,
      );
    });

    const satBtn = container.querySelector<HTMLButtonElement>('button[data-date="2026-12-12"]');
    const sunBtn = container.querySelector<HTMLButtonElement>('button[data-date="2026-12-13"]');
    const monBtn = container.querySelector<HTMLButtonElement>('button[data-date="2026-12-14"]');

    expect(satBtn?.classList.contains('is-past')).toBe(true);
    expect(satBtn?.querySelector('small')?.textContent).toBe('昨');
    expect(sunBtn?.querySelector('small')?.textContent).toBe('今');
    expect(monBtn?.classList.contains('is-week-boundary')).toBe(true);
    expect(monBtn?.querySelector('.mobile-food-week-boundary-tag')?.textContent).toBe('下周');

    // Today is active, so header jump-to-today chip stays hidden until selecting another day
    expect(container.querySelector('.mobile-food-week-today-jump')).toBeNull();
    act(() => monBtn?.click());
    expect(container.querySelector('.mobile-food-week-next-pill')?.textContent).toBe('下周');

    const todayJump = container.querySelector<HTMLButtonElement>('.mobile-food-week-today-jump');
    expect(todayJump?.textContent).toBe('今');
    act(() => todayJump?.click());
    expect(onCurrentWeek).toHaveBeenCalledTimes(1);

    act(() => container?.querySelector<HTMLButtonElement>('[aria-label="前 7 天"]')?.click());
    act(() => container?.querySelector<HTMLButtonElement>('[aria-label="后 7 天"]')?.click());
    expect(onPreviousWeek).toHaveBeenCalledTimes(1);
    expect(onNextWeek).toHaveBeenCalledTimes(1);
  });

  it('supports collapsible home mode with collapsed summary bar and day-tap auto-expand', () => {
    const monItem = buildPlanItem({
      id: 'plan-mon',
      plan_date: '2026-12-14',
      meal_type: 'dinner',
      food_name: '番茄牛腩',
    });
    const rollingDays: MobileWeekPlanDay[] = [
      '2026-12-12',
      '2026-12-13',
      '2026-12-14',
      '2026-12-15',
      '2026-12-16',
      '2026-12-17',
      '2026-12-18',
    ].map((date) => ({
      date,
      label: date,
      items: date === '2026-12-14' ? [monItem] : [],
    }));

    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
    act(() => {
      root?.render(
        <FoodMobileWeekPlanCard
          title="近期怎么吃"
          weekRange={{ start: '2026-12-12', end: '2026-12-18' }}
          days={rollingDays}
          todayDate="2026-12-13"
          collapsible
          defaultExpanded={false}
          showOpenWeekHeaderButton={false}
          showOpenFullFooterLink
          onOpenWeekPlan={vi.fn()}
        />,
      );
    });

    const agenda = container.querySelector<HTMLElement>('.mobile-food-week-agenda');
    expect(agenda?.hidden).toBe(true);
    expect(container.querySelector('.mobile-food-week-collapse-bar')?.getAttribute('aria-expanded')).toBe('false');

    // Tapping Monday selects and auto-expands
    act(() => container?.querySelector<HTMLButtonElement>('button[data-date="2026-12-14"]')?.click());
    expect(agenda?.hidden).toBe(false);
    expect(agenda?.textContent).toContain('番茄牛腩');

    // Re-tapping active expanded day collapses back
    act(() => container?.querySelector<HTMLButtonElement>('button[data-date="2026-12-14"]')?.click());
    expect(agenda?.hidden).toBe(true);

    // Expanding via collapse bar and collapsing via 收起 button
    act(() => container?.querySelector<HTMLButtonElement>('[aria-label="展开当天安排"]')?.click());
    expect(agenda?.hidden).toBe(false);
    act(() => container?.querySelector<HTMLButtonElement>('[aria-label="收起当天安排"]')?.click());
    expect(agenda?.hidden).toBe(true);
  });
});
