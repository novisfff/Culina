// @vitest-environment jsdom

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Food, FoodPlanItem } from '../../api/types';
import type {
  ExpiryInventoryActionGroup,
  LowStockInventoryActionGroup,
} from '../inventory/inventoryActionModel';
import { HomeMobileDashboard, type HomeMobileDashboardProps } from './HomeMobileDashboard';
import type { DashboardPlanDay, DashboardRecommendation, HomeHighlightsViewModel } from './homeDashboardModel';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

function batch(
  overrides: Partial<ExpiryInventoryActionGroup['batches'][number]> &
    Pick<ExpiryInventoryActionGroup['batches'][number], 'inventoryItemId' | 'daysLeft' | 'expiryDate'>,
): ExpiryInventoryActionGroup['batches'][number] {
  const inventoryItemId = overrides.inventoryItemId;
  const rowVersion = overrides.rowVersion ?? 1;
  return {
    inventoryItemId,
    rowVersion,
    remainingQuantity: overrides.remainingQuantity ?? 1,
    unit: overrides.unit ?? '个',
    storageLocation: overrides.storageLocation ?? '冷藏',
    purchaseDate: overrides.purchaseDate ?? '2026-07-01',
    expiryDate: overrides.expiryDate,
    daysLeft: overrides.daysLeft,
    expiryAlertSnoozedUntil: overrides.expiryAlertSnoozedUntil ?? null,
    expiryReviewedAt: overrides.expiryReviewedAt ?? null,
    expiryReviewedBy: overrides.expiryReviewedBy ?? null,
    target: overrides.target ?? {
      targetKind: 'inventory_item',
      inventoryItemId,
      expectedRowVersion: rowVersion,
    },
  };
}

const tomato: ExpiryInventoryActionGroup = {
  kind: 'expiry',
  id: 'expiry:ingredient-tomato',
  ingredientId: 'ingredient-tomato',
  ingredientName: '番茄',
  severity: 'expired',
  batches: [
    batch({ inventoryItemId: 'tomato-a', daysLeft: -2, expiryDate: '2026-07-09', remainingQuantity: 2, unit: '盒' }),
    batch({ inventoryItemId: 'tomato-b', daysLeft: 2, expiryDate: '2026-07-13', remainingQuantity: 1, unit: '盒' }),
  ],
  expiredBatchCount: 1,
  todayBatchCount: 0,
  soonBatchCount: 1,
  laterBatchCount: 0,
  totalBatchCount: 2,
  quantityLabels: ['3 盒'],
  storageLocations: ['冷藏'],
  earliestExpiryDate: '2026-07-09',
  earliestDaysLeft: -2,
  title: '番茄需要处理',
  detail: '1 批已过期，1 批 3 天内到期',
  primaryAction: 'manage_expiry',
  targetKind: 'inventory_item',
};

const milk: ExpiryInventoryActionGroup = {
  kind: 'expiry',
  id: 'expiry:ingredient-milk',
  ingredientId: 'ingredient-milk',
  ingredientName: '牛奶',
  severity: 'expires_today',
  batches: [batch({ inventoryItemId: 'milk-a', daysLeft: 0, expiryDate: '2026-07-11', remainingQuantity: 2, unit: '盒' })],
  expiredBatchCount: 0,
  todayBatchCount: 1,
  soonBatchCount: 0,
  laterBatchCount: 0,
  totalBatchCount: 1,
  quantityLabels: ['2 盒'],
  storageLocations: ['冷藏'],
  earliestExpiryDate: '2026-07-11',
  earliestDaysLeft: 0,
  title: '牛奶今天到期',
  detail: '2 盒 · 冷藏',
  primaryAction: 'manage_expiry',
  targetKind: 'inventory_item',
};

const eggs: LowStockInventoryActionGroup = {
  kind: 'low_stock',
  id: 'low_stock:ingredient-egg',
  ingredientId: 'ingredient-egg',
  ingredientName: '鸡蛋',
  availableQuantity: 2,
  unit: '个',
  threshold: 6,
  title: '鸡蛋库存不足',
  detail: '现有 2 个，补货线 6 个',
  primaryAction: 'add_shopping',
};

function makeFood(index: number): Food {
  return {
    id: `food-${index}`,
    family_id: 'family-1',
    name: `推荐菜 ${index}`,
    type: 'selfMade',
    category: '家常菜',
    flavor_tags: [],
    suitable_meal_types: ['dinner'],
    source_name: '',
    purchase_source: '',
    scene: '',
    images: [],
    notes: '',
    routine_note: '适合今天',
    stock_unit: '份',
    storage_location: '冷藏',
    favorite: false,
    row_version: 1,
    created_at: '2026-07-01T00:00:00.000Z',
    updated_at: '2026-07-01T00:00:00.000Z',
  };
}

function makeRecommendation(index: number): HomeMobileDashboardProps['mobileRecommendations'][number] {
  const food = makeFood(index);
  const recommendation: DashboardRecommendation = {
    recommendation: {
      food,
      score: 0.9 - index * 0.05,
      reasons: [`理由 ${index}`],
      primary_action: 'quick_add_meal',
    },
    coverUrl: undefined,
  };
  return recommendation;
}

function makePlanDay(index: number): HomeMobileDashboardProps['compactPlanDays'][number] {
  const date = `2026-07-${String(6 + index).padStart(2, '0')}`;
  const day: DashboardPlanDay = {
    date,
    weekday: ['一', '二', '三', '四', '五', '六', '日'][index] ?? '一',
    dayLabel: `${6 + index}日`,
    mealItems: [
      { mealType: 'breakfast', items: [] },
      { mealType: 'lunch', items: [] },
      { mealType: 'dinner', items: [] },
      { mealType: 'snack', items: [] },
    ],
    plannedMealCount: 0,
    totalCount: index,
    isToday: index === 0,
    isSelected: index === 0,
  };
  return day;
}

function makePlanItem(id: string, foodName: string, mealType: FoodPlanItem['meal_type']): FoodPlanItem {
  return {
    id,
    family_id: 'family-1',
    user_id: 'user-1',
    food_id: `food-${id}`,
    food_name: foodName,
    food_type: 'dish',
    recipe_id: null,
    recipe_title: '',
    plan_date: '2026-07-06',
    meal_type: mealType,
    note: '',
    status: 'planned',
    row_version: 1,
    created_at: '2026-07-01T00:00:00.000Z',
    updated_at: '2026-07-01T00:00:00.000Z',
  };
}

function makeHighlight(index: number): HomeMobileDashboardProps['homeHighlights']['items'][number] {
  const kinds = ['shopping', 'inventory', 'meal_plan', 'meal', 'family'] as const;
  return {
    id: `highlight-${index}`,
    kind: kinds[index % kinds.length],
    summary: `高亮摘要 ${index}`,
    actor_id: `actor-${index}`,
    actor_name: `成员 ${index}`,
    created_at: `2026-07-${String(6 + index).padStart(2, '0')}T10:00:00.000Z`,
  };
}

function emptyHighlights(overrides: Partial<HomeHighlightsViewModel> = {}): HomeHighlightsViewModel {
  return {
    items: [],
    phase: 'empty',
    hasRefreshError: false,
    isRefreshing: false,
    weekCountLabel: '本周协作 0 次',
    ...overrides,
  };
}

function buttonByText(view: ParentNode, label: string) {
  const button = Array.from(view.querySelectorAll('button')).find(
    (candidate) => candidate.textContent?.trim() === label,
  );
  if (!button) throw new Error(`button not found: ${label}`);
  return button as HTMLButtonElement;
}

function buildProps(overrides: Partial<HomeMobileDashboardProps> = {}): HomeMobileDashboardProps {
  return {
    sidebarFamilyName: '测试家庭',
    sidebarMotto: '好好吃饭',
    sidebarLocation: '上海',
    sidebarMemberLabel: '3 人',
    sidebarActivityLabel: '本周 2 次',
    inventoryAlerts: [],
    dashboardStats: [
      { label: '在库食材', value: '4', unit: '种', detail: '库存充足', icon: 'leaf', tone: 'green' },
      { label: '需要处理的食材', value: '3', unit: '种', detail: '过期、临期或需要补货', icon: 'bell', tone: 'coral' },
      { label: '待采购', value: '0', unit: '项', detail: '清单已完成', icon: 'cart', tone: 'yellow' },
      { label: '本周已安排餐食', value: '0', unit: '顿', detail: '按家庭节奏规划', icon: 'pot', tone: 'violet' },
    ],
    mobileRecommendations: [],
    recommendationCount: 0,
    foodRecommendations: null,
    requiredActions: [
      { kind: 'inventory', group: tomato },
      { kind: 'inventory', group: milk },
      { kind: 'inventory', group: eggs },
    ],
    hasMoreHomeActions: false,
    compactPlanDays: [],
    selectedDashboardPlanDay: undefined,
    selectedPlanSummary: '今天 · 7月6日 · 0 项餐食安排',
    homeHighlights: emptyHighlights(),
    isQuickAdding: false,
    isCreatingFoodPlanItem: false,
    resolveAssetUrl: (url) => url,
    onNavigate: vi.fn(),
    onOpenGlobalSearch: vi.fn(),
    onNextMobileRecommendation: vi.fn(),
    onSelectedPlanDateChange: vi.fn(),
    onFoodPlanPreviousWeek: vi.fn(),
    onFoodPlanCurrentWeek: vi.fn(),
    onFoodPlanNextWeek: vi.fn(),
    onQuickStartFood: vi.fn(),
    onHomePlanAddDialogOpen: vi.fn(),
    onHomePlanAddEmptyDialogOpen: vi.fn(),
    onHomePlanDetailOpen: vi.fn(),
    onOpenMealPlans: vi.fn(),
    onOpenActionGroup: vi.fn(),
    onOpenIngredientShopping: vi.fn(),
    onOpenIngredientCreate: vi.fn(),
    onOpenIngredientPriority: vi.fn(),
    onOpenShoppingIntake: vi.fn(),
    onOpenFamilyActivity: vi.fn(),
    onOpenFullWeek: vi.fn(),
    onRetryHighlights: vi.fn(),
    onOpenDetail: vi.fn(),
    ...overrides,
  };
}

function renderMobile(props: Partial<HomeMobileDashboardProps> = {}) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => {
    root?.render(<HomeMobileDashboard {...buildProps(props)} />);
  });
  return container;
}

describe('HomeMobileDashboard action center', () => {
  it('renders the same first three prepared groups under 今天需要处理什么', () => {
    const view = renderMobile();
    expect(view.textContent).toContain('今天需要处理什么');
    expect(view.textContent).not.toContain('今日待办');
    const rows = view.querySelectorAll('[data-testid="home-action-group"]');
    expect(rows).toHaveLength(3);
    expect(view.textContent).toContain('番茄需要处理');
    expect(view.textContent).toContain('牛奶今天到期');
    expect(view.textContent).toContain('鸡蛋库存不足');
  });

  it('renders one ingredient only once and excludes shopping/meals from the action list', () => {
    const view = renderMobile({
      requiredActions: [{ kind: 'inventory', group: tomato }],
    });
    const tomatoRows = Array.from(view.querySelectorAll('[data-testid="home-action-group"]')).filter((row) =>
      (row.textContent ?? '').includes('番茄'),
    );
    expect(tomatoRows).toHaveLength(1);
    expect(view.textContent).not.toContain('采购待办');
    expect(view.textContent).not.toContain('已完成餐食');
    expect(view.querySelector('.home-required-actions')?.classList.contains('is-single-action')).toBe(true);
    expect(view.textContent).toContain('处理完这一项后，今天暂时没有其他需要处理的事。');
  });

  it('shows the shared empty state when required actions are empty', () => {
    const view = renderMobile({
      requiredActions: [],
      hasMoreHomeActions: false,
    });
    expect(view.textContent).toContain('今天没有需要处理的事项');
    expect(view.textContent).toContain('目前没有需要处理的库存或采购内容。');
  });

  it('uses one strong primary action per row with 44px-class targets', () => {
    const onOpenActionGroup = vi.fn();
    const onOpenIngredientShopping = vi.fn();
    const view = renderMobile({
      requiredActions: [
        { kind: 'inventory', group: tomato },
        { kind: 'inventory', group: eggs },
      ],
      onOpenActionGroup,
      onOpenIngredientShopping,
    });
    const primaries = Array.from(view.querySelectorAll('[data-testid="home-action-primary"]')) as HTMLButtonElement[];
    expect(primaries).toHaveLength(2);
    act(() => {
      primaries[0]?.click();
      primaries[1]?.click();
    });
    expect(onOpenActionGroup).toHaveBeenCalledWith(tomato);
    expect(onOpenIngredientShopping).toHaveBeenCalledWith(eggs.ingredientId);
  });
});

describe('HomeMobileDashboard three-question mobile', () => {
  it('keeps the original mobile top structure and stats', () => {
    const view = renderMobile();
    expect(view.textContent).toContain('Culina');
    expect(view.querySelector('button[aria-label="全局搜索"]')).not.toBeNull();
    expect(view.querySelector('button[aria-label="查看提醒"]')).not.toBeNull();
    expect(view.querySelector<HTMLImageElement>('.mobile-dashboard-kitchen img')?.getAttribute('src')).toBe('/assets/kitchen_transparent.webp');
    expect(view.textContent).toContain('测试家庭');
    expect(view.querySelector('[aria-label="家庭信息"]')).not.toBeNull();
    expect(Array.from(view.querySelectorAll('button')).some((button) => button.textContent?.includes('新增食材'))).toBe(true);
    expect(Array.from(view.querySelectorAll('button')).some((button) => button.textContent?.includes('查看记录'))).toBe(true);
    expect(view.querySelectorAll('[data-testid="mobile-home-stat"]')).toHaveLength(4);
    expect(view.textContent).toContain('库存');
    expect(view.textContent).toContain('待处理');
    expect(view.textContent).toContain('本周安排');
    expect(view.textContent).not.toContain('需要处理的食材');
    expect(view.textContent).not.toContain('本周已安排餐食');
    expect(view.textContent).not.toContain('按家庭节奏规划');
  });

  it('opens the ingredient create flow from the 新增食材 action', () => {
    const onOpenIngredientCreate = vi.fn();
    const onNavigate = vi.fn();
    const view = renderMobile({ onOpenIngredientCreate, onNavigate });

    act(() => buttonByText(view, '新增食材').click());

    expect(onOpenIngredientCreate).toHaveBeenCalledTimes(1);
    expect(onNavigate).not.toHaveBeenCalled();
  });

  it('renders one full recommendation and advances by one', () => {
    const onNext = vi.fn();
    const view = renderMobile({
      mobileRecommendations: [makeRecommendation(1)],
      recommendationCount: 5,
      onNextMobileRecommendation: onNext,
    });
    expect(view.querySelectorAll('[data-testid="home-recommendation-card"]')).toHaveLength(1);
    expect(view.querySelector('[data-testid="mobile-recommendation-scroller"]')).toBeNull();
    const nextButton = buttonByText(view, '换一个');
    expect(nextButton.querySelector('svg')).not.toBeNull();
    act(() => nextButton.click());
    expect(onNext).toHaveBeenCalledTimes(1);
  });

  it('keeps the main recommendation and weekly menu on separate mobile surfaces', () => {
    const view = renderMobile({
      mobileRecommendations: [makeRecommendation(1)],
      compactPlanDays: Array.from({ length: 7 }, (_, index) => makePlanDay(index)),
    });
    const recommendations = view.querySelector('[data-home-section="recommendations"]');
    const weeklyMenu = view.querySelector('[data-testid="mobile-week-plan"]');

    expect(recommendations).not.toBeNull();
    expect(weeklyMenu).not.toBeNull();
    expect(recommendations?.contains(weeklyMenu)).toBe(false);
  });

  it('uses the same add-plan action for a non-recipe recommendation', () => {
    const onHomePlanAddDialogOpen = vi.fn();
    const onQuickStartFood = vi.fn();
    const view = renderMobile({
      mobileRecommendations: [makeRecommendation(0)],
      onHomePlanAddDialogOpen,
      onQuickStartFood,
    });

    act(() => buttonByText(view, '加入计划').click());

    expect(onHomePlanAddDialogOpen).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'food-0' }),
      'dinner',
    );
    expect(onQuickStartFood).not.toHaveBeenCalled();
  });

  it('disables 换一个 only when N <= 1', () => {
    const few = renderMobile({
      mobileRecommendations: [makeRecommendation(0)],
      recommendationCount: 1,
    });
    expect(buttonByText(few, '换一个').disabled).toBe(true);

    act(() => root?.unmount());
    container?.remove();

    const many = renderMobile({
      mobileRecommendations: [makeRecommendation(0)],
      recommendationCount: 2,
    });
    expect(buttonByText(many, '换一个').disabled).toBe(false);
  });

  it('stacks action and highlight questions and limits highlights to three', () => {
    const view = renderMobile({
      homeHighlights: {
        items: Array.from({ length: 5 }, (_, index) => makeHighlight(index)),
        phase: 'ready',
        hasRefreshError: false,
        isRefreshing: false,
        weekCountLabel: '本周协作 5 次',
      },
    });
    const questions = Array.from(view.querySelectorAll('[data-testid="mobile-home-question"]'));
    expect(questions.map((node) => node.getAttribute('data-question'))).toEqual(['1', '2', '3']);
    expect(view.querySelectorAll('[data-testid="home-highlight-row"]')).toHaveLength(3);
  });

  it('renders a compact seven-day strip with collapsed meal details by default', () => {
    const view = renderMobile({
      compactPlanDays: Array.from({ length: 7 }, (_, index) => makePlanDay(index)),
    });
    const dayStrip = view.querySelector('[data-testid="mobile-home-calendar-days"]');
    expect(dayStrip?.classList.contains('is-mobile-grid')).toBe(true);
    expect(dayStrip?.querySelectorAll('button[aria-label^="选择 "]')).toHaveLength(7);
    expect(Array.from(dayStrip?.querySelectorAll('.home-compact-mobile-day-number') ?? []).map((node) => node.textContent)).toEqual([
      '6',
      '7',
      '8',
      '9',
      '10',
      '11',
      '12',
    ]);
    expect(view.querySelector('.home-compact-week-controls')?.querySelectorAll('button')).toHaveLength(2);
    expect(Array.from(view.querySelectorAll('button')).some((button) => button.textContent?.trim() === '回到本周')).toBe(false);
    expect(view.querySelector('.home-compact-day-detail-head')).toBeNull();
    const detail = view.querySelector<HTMLElement>('.home-compact-day-detail');
    const toggle = view.querySelector<HTMLButtonElement>('button[aria-label="展开当天安排"]');
    expect(toggle?.getAttribute('aria-expanded')).toBe('false');
    expect(toggle?.textContent).toContain('今天 · 6日');
    expect(toggle?.textContent).toContain('当日还没有安排餐食');
    expect(view.textContent).toContain('当日还没有安排餐食');
    expect(view.textContent).not.toContain('待安排');
    expect(view.textContent).not.toContain('当天暂无安排');
    expect(detail?.hidden).toBe(true);
    act(() => toggle?.click());
    expect(toggle?.getAttribute('aria-expanded')).toBe('true');
    expect(toggle?.getAttribute('aria-label')).toBe('收起当天安排');
    expect(detail?.hidden).toBe(false);
    expect(view.querySelector('[data-testid="home-day-empty"]')).not.toBeNull();
    expect(view.querySelectorAll('[data-testid="home-day-empty"] button[aria-label$="安排餐食"]')).toHaveLength(4);
    expect(view.textContent).not.toContain('未安排');
    expect(buttonByText(view, '整周餐食计划')).toBeTruthy();
    expect(view.textContent).toContain('7月6日 - 7月12日');
  });

  it('expands an empty selected day even when another day has a plan', () => {
    const onAddMeal = vi.fn();
    const days = Array.from({ length: 7 }, (_, index) => makePlanDay(index));
    const otherDayItem = makePlanItem('other-day-plan', '清蒸鱼', 'dinner');
    days[1] = {
      ...days[1]!,
      mealItems: days[1]!.mealItems.map((meal) =>
        meal.mealType === 'dinner' ? { ...meal, items: [otherDayItem] } : meal,
      ),
      plannedMealCount: 1,
      totalCount: 1,
    };
    const view = renderMobile({
      compactPlanDays: days,
      selectedDashboardPlanDay: days[0],
      onHomePlanAddEmptyDialogOpen: onAddMeal,
    });
    const weeklyMenu = view.querySelector('[data-testid="mobile-week-plan"]');
    const toggle = weeklyMenu?.querySelector<HTMLButtonElement>('button[aria-label="展开当天安排"]');

    expect(toggle?.getAttribute('aria-expanded')).toBe('false');
    expect(toggle?.querySelector<HTMLImageElement>('.home-compact-day-toggle-art')?.getAttribute('src')).toBe(
      '/assets/home-week-day-empty.webp',
    );
    expect(weeklyMenu?.querySelectorAll('.home-compact-meal-slot')).toHaveLength(0);
    act(() => toggle?.click());

    const emptyState = weeklyMenu?.querySelector('[data-testid="home-day-empty"]');
    expect(emptyState).not.toBeNull();
    expect(emptyState?.textContent).toContain('当日还没有安排餐食');
    expect(emptyState?.querySelector<HTMLImageElement>('.home-compact-week-empty-art')?.getAttribute('src')).toBe(
      '/assets/home-week-plan-empty.webp',
    );
    expect(emptyState?.textContent).not.toContain('智能安排本周');
    expect(emptyState?.textContent).not.toContain('手动安排');
    expect(weeklyMenu?.textContent).not.toContain('暂无安排');
    const mealButtons = Array.from(
      emptyState?.querySelectorAll<HTMLButtonElement>('button[aria-label$="安排餐食"]') ?? [],
    );
    expect(mealButtons).toHaveLength(4);
    act(() => mealButtons.forEach((button) => button.click()));
    expect(onAddMeal.mock.calls).toEqual([
      [days[0]?.date, 'breakfast'],
      [days[0]?.date, 'lunch'],
      [days[0]?.date, 'dinner'],
      [days[0]?.date, 'snack'],
    ]);
  });

  it('shows the system media placeholder while meal thumbnails load or have no image', () => {
    const day = makePlanDay(0);
    const picturedItem = makePlanItem('pictured', '番茄炒蛋', 'dinner');
    const textOnlyItem = makePlanItem('text-only', '清蒸三文鱼', 'snack');
    day.mealItems = day.mealItems.map((meal) => {
      if (meal.mealType === 'dinner') return { ...meal, items: [picturedItem] };
      if (meal.mealType === 'snack') return { ...meal, items: [textOnlyItem] };
      return meal;
    });
    day.plannedMealCount = 2;
    day.totalCount = 2;

    const view = renderMobile({
      compactPlanDays: [day],
      selectedDashboardPlanDay: day,
      resolvePlanItemCoverUrl: (item) => (item.id === picturedItem.id ? '/media/番茄炒蛋.webp' : undefined),
    });

    const toggle = view.querySelector<HTMLButtonElement>('button[aria-label="展开当天安排"]');
    expect(toggle).not.toBeNull();
    act(() => toggle?.click());

    const images = view.querySelectorAll<HTMLImageElement>('.home-compact-meal-item-image');
    expect(images).toHaveLength(1);
    expect(images[0]?.getAttribute('src')).toBe('/media/番茄炒蛋.webp');
    expect(
      Array.from(view.querySelectorAll<HTMLImageElement>('.home-compact-meal-empty-art')).map((image) =>
        image.getAttribute('src'),
      ),
    ).toEqual(['/assets/home-meal-breakfast.webp', '/assets/home-meal-lunch.webp']);
    expect(view.textContent).not.toContain('暂无安排');
    expect(buttonByText(view, '番茄炒蛋').querySelector('img')).toBe(images[0]);
    expect(buttonByText(view, '清蒸三文鱼').querySelector('img')).toBeNull();
    expect(
      buttonByText(view, '番茄炒蛋')
        .querySelector('.home-compact-meal-item-media')
        ?.getAttribute('data-state'),
    ).toBe('loading');
    expect(
      buttonByText(view, '清蒸三文鱼')
        .querySelector('.home-compact-meal-item-media')
        ?.getAttribute('data-state'),
    ).toBe('empty');

    act(() => images[0]?.dispatchEvent(new Event('error')));
    expect(
      buttonByText(view, '番茄炒蛋')
        .querySelector('.home-compact-meal-item-media')
        ?.getAttribute('data-state'),
    ).toBe('error');
  });

  it('shows two planned foods before collapsing the remaining mobile meal items', () => {
    const day = makePlanDay(0);
    const items = [
      makePlanItem('food-a', '盒装牛奶', 'snack'),
      makePlanItem('food-b', '全麦面包', 'snack'),
      makePlanItem('food-c', '水煮蛋', 'snack'),
    ];
    day.mealItems = day.mealItems.map((meal) => meal.mealType === 'snack' ? { ...meal, items } : meal);
    day.plannedMealCount = 1;
    day.totalCount = items.length;

    const view = renderMobile({ compactPlanDays: [day], selectedDashboardPlanDay: day });
    act(() => view.querySelector<HTMLButtonElement>('button[aria-label="展开当天安排"]')?.click());

    expect(buttonByText(view, '盒装牛奶')).toBeTruthy();
    expect(buttonByText(view, '全麦面包')).toBeTruthy();
    expect(Array.from(view.querySelectorAll('button')).some((button) => button.textContent?.includes('水煮蛋'))).toBe(false);
    expect(buttonByText(view, '+1')).toBeTruthy();
    expect(buttonByText(view, '+1').closest('.home-compact-meal-slot')?.classList.contains('has-overflow')).toBe(true);
  });

  it('offers a return-to-current-week action only when browsing another week', () => {
    const view = renderMobile({
      compactPlanDays: Array.from({ length: 7 }, (_, index) => ({
        ...makePlanDay(index),
        isToday: false,
      })),
    });
    expect(buttonByText(view, '回到本周')).toBeTruthy();
  });

  it('keeps the weekly menu mobile layout vertically compact', () => {
    const mobileStyles = readFileSync(resolve(__dirname, '../../styles/home-responsive.css'), 'utf8');
    expect(mobileStyles).toMatch(/\.home-compact-days\.is-mobile-grid > button \{[^}]*min-height: 60px;/s);
    expect(mobileStyles).toMatch(
      /\.home-compact-calendar \{[^}]*padding: 8px 8px 4px;/s,
    );
    expect(mobileStyles).toMatch(
      /\.mobile-home-question\.mobile-dashboard-panel \{[^}]*padding-bottom: 8px;/s,
    );
    expect(mobileStyles).toMatch(/\.home-compact-meal-grid\.is-mobile-list \{[^}]*gap: 4px;/s);
    expect(mobileStyles).toMatch(
      /\.home-compact-meal-grid\.is-mobile-list \.home-compact-meal-slot \{[^}]*min-height: 72px;/s,
    );
  });

  it('gives mobile meal content the full row before fixed more and add actions', () => {
    const mobileStyles = readFileSync(resolve(__dirname, '../../styles/home-responsive.css'), 'utf8');

    expect(mobileStyles).toMatch(
      /\.home-compact-meal-grid\.is-mobile-list \.home-compact-meal-slot \{[^}]*grid-template-columns: minmax\(0, 1fr\);[^}]*min-height: 72px;/s,
    );
    expect(mobileStyles).toMatch(
      /\.home-compact-meal-grid\.is-mobile-list \.home-compact-meal-slot-head \{[^}]*display: flex;[^}]*justify-content: space-between;/s,
    );
    expect(mobileStyles).toMatch(
      /\.home-compact-meal-grid\.is-mobile-list \.home-compact-meal-items \{[^}]*width: 100%;[^}]*overflow: hidden;/s,
    );
    expect(mobileStyles).toMatch(
      /\.home-compact-meal-grid\.is-mobile-list \.home-compact-meal-slot:not\(\.has-items\) \{[^}]*grid-template-columns: minmax\(0, 1fr\) auto;[^}]*min-height: 52px;/s,
    );
  });

  it('keeps required actions vertically compact on mobile without shrinking touch targets', () => {
    const mobileStyles = readFileSync(resolve(__dirname, '../../styles/home-responsive.css'), 'utf8');

    expect(mobileStyles).toMatch(
      /\.home-required-actions \{[^}]*gap: var\(--space-1\);[^}]*padding-block: var\(--space-4\);[^}]*padding-bottom: var\(--space-1\);/s,
    );
    expect(mobileStyles).toMatch(
      /\.home-required-actions \.home-action-list \{[^}]*gap: 0;/s,
    );
    expect(mobileStyles).toMatch(
      /\.home-required-actions \.home-action-row \{[^}]*grid-template-columns: var\(--space-9\) minmax\(0, 1fr\) auto;[^}]*min-height: 56px;[^}]*padding: var\(--space-1\) 0;[^}]*border-bottom: 1px solid var\(--line-soft\);[^}]*background: transparent;/s,
    );
    expect(mobileStyles).toMatch(
      /\.home-required-actions \.home-action-row::before \{[^}]*display: none;/s,
    );
    expect(mobileStyles).toMatch(
      /\.home-required-actions \.home-action-row-copy \{[^}]*display: flex;[^}]*align-items: baseline;[^}]*overflow: hidden;/s,
    );
    expect(mobileStyles).toMatch(
      /\.home-required-actions \.home-action-row \.solid-button \{[^}]*min-height: var\(--control-height\);[^}]*height: var\(--control-height\);[^}]*border: 0;[^}]*background: transparent;/s,
    );
    expect(mobileStyles).toMatch(
      /\.home-required-actions \.home-question-more \{[^}]*position: relative;[^}]*width: auto;[^}]*min-height: var\(--control-height\);[^}]*height: var\(--control-height\);[^}]*justify-self: end;[^}]*margin: 0;/s,
    );
    expect(mobileStyles).toMatch(
      /\.home-required-actions \.home-question-more::before \{[^}]*position: absolute;[^}]*inset: calc\(var\(--space-1\) \* -1\) 0;/s,
    );
  });

  it('keeps recommendation badges on one line without overflowing the card', () => {
    const mobileStyles = readFileSync(resolve(__dirname, '../../styles/home-responsive.css'), 'utf8');

    expect(mobileStyles).toMatch(
      /\.mobile-dashboard-badge-row :is\(\.badge, \.ui-status-badge\) \{[^}]*min-width: 0;[^}]*overflow: hidden;[^}]*text-overflow: ellipsis;[^}]*white-space: nowrap;/s,
    );
  });

  it('keeps compact stat descriptions on one line', () => {
    const mobileStyles = readFileSync(resolve(__dirname, '../../styles/home-responsive.css'), 'utf8');

    expect(mobileStyles).toMatch(
      /\.mobile-dashboard-stat-card p \{[^}]*overflow: hidden;[^}]*text-overflow: ellipsis;[^}]*white-space: nowrap;/s,
    );
  });

  it('matches the established food and inventory palette without over-darkening light surfaces', () => {
    const dashboardStyles = readFileSync(resolve(__dirname, '../../styles/01-home-dashboard.css'), 'utf8');
    const mobileStyles = readFileSync(resolve(__dirname, '../../styles/home-responsive.css'), 'utf8');

    expect(dashboardStyles).toMatch(
      /\.home-question-one,\s*\.home-question-panel,\s*\.home-compact-calendar \{[^}]*--home-ink: #241714;[^}]*--home-muted: #776a61;[^}]*--home-faint: #a2948a;/s,
    );
    expect(dashboardStyles).toMatch(
      /\.home-question-panel \{[^}]*border: 1px solid rgba\(92, 67, 48, 0\.09\);[^}]*background: #fff;[^}]*box-shadow: 0 14px 32px rgba\(74, 54, 40, 0\.04\);/s,
    );
    expect(dashboardStyles).toMatch(/\.home-question-head h2 \{[^}]*color: var\(--home-ink\);/s);
    expect(dashboardStyles).toMatch(/\.home-action-row\.tone-expired \{[^}]*background: rgba\(253, 235, 232, 0\.5\);/s);
    expect(dashboardStyles).toMatch(/\.home-action-row\.tone-soon \{[^}]*background: rgba\(253, 244, 219, 0\.52\);/s);
    expect(dashboardStyles).toMatch(/\.home-action-row\.tone-later \{[^}]*background: rgba\(235, 245, 233, 0\.5\);/s);
    expect(dashboardStyles).toMatch(/\.home-compact-days > button\.is-selected \{[^}]*background: #fff2e9;/s);
    expect(mobileStyles).toMatch(
      /\.mobile-home-question\.mobile-dashboard-panel \{[^}]*border: 1px solid rgba\(92, 67, 48, 0\.09\);[^}]*background: #fff;[^}]*box-shadow: 0 14px 32px rgba\(74, 54, 40, 0\.04\);/s,
    );
    expect(mobileStyles).toMatch(
      /\.home-compact-day-toggle \{[^}]*border: 1px solid rgba\(92, 67, 48, 0\.09\);[^}]*color: var\(--home-ink\);[^}]*background: #fffdfa;/s,
    );
  });

  it('uses 本周协作暂未统计 for no-cache failure and Q2 shopping copy 项待采购', () => {
    const view = renderMobile({
      sidebarActivityLabel: '本周协作暂未统计',
      requiredActions: [{ kind: 'shopping', pendingCount: 5 }],
      homeHighlights: emptyHighlights({
        phase: 'error',
        weekCountLabel: '本周协作暂未统计',
      }),
    });
    expect(view.textContent).toContain('本周协作暂未统计');
    expect(view.textContent).toContain('5 项待采购');
    expect(view.textContent).not.toContain('5 项采购可入库');
  });

  it('keeps the mobile home header at the established reference scale', () => {
    const mobileStyles = readFileSync(resolve(__dirname, '../../styles/home-responsive.css'), 'utf8');
    const compatibilityStyles = readFileSync(resolve(__dirname, '../../styles/compatibility-responsive.css'), 'utf8');

    expect(mobileStyles).toMatch(
      /\.mobile-dashboard-logo \{[^}]*width: var\(--control-height-touch\);[^}]*height: var\(--control-height-touch\);[^}]*flex: 0 0 var\(--control-height-touch\);/s,
    );
    expect(mobileStyles).toMatch(
      /\.mobile-dashboard-logo \.shell-logo-image \{[^}]*width: 100%;[^}]*height: 100%;[^}]*border-radius: inherit;[^}]*object-fit: cover;/s,
    );
    expect(mobileStyles).toMatch(
      /\.mobile-dashboard-icon-actions button \{[^}]*width: var\(--tap-min\);[^}]*height: var\(--tap-min\);[^}]*min-width: var\(--tap-min\);/s,
    );
    expect(mobileStyles).toMatch(
      /\.mobile-dashboard-icon-actions svg,[\s\S]*?\.mobile-notification-center \.app-notification-icon svg \{[^}]*width: 26px;[^}]*height: 26px;[^}]*flex: 0 0 26px;/s,
    );
    expect(compatibilityStyles).toMatch(
      /\.mobile-dashboard-hero > \.mobile-dashboard-topbar \{[^}]*margin: 0;[^}]*padding-top: 14px;/s,
    );
    expect(compatibilityStyles).toMatch(
      /:is\(\.mobile-food-page,[\s\S]*?\)\s+:is\(\.mobile-food-brand,[\s\S]*?\) strong \{[^}]*font-size: var\(--text-md\);[^}]*line-height: 1\.2;[^}]*font-weight: 700;/s,
    );
    expect(compatibilityStyles).toMatch(
      /\.mobile-dashboard-page \.mobile-dashboard-logo \{[^}]*width: 46px;[^}]*height: 46px;[^}]*flex-basis: 46px;/s,
    );
  });
});
