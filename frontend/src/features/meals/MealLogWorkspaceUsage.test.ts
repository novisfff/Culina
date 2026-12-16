// @vitest-environment jsdom

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { createElement } from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type {
  Food,
  MealLog,
  MediaAsset,
  Member,
  UpdateMealCompositionPayload,
  UpdateMealLogPayload,
} from '../../api/types';
import { MealLogWorkspace } from './MealLogWorkspace';
import type { MealRecordResult } from './useMealRecordResultState';

const mealsDir = resolve(__dirname);

function readSource(fileName: string) {
  return readFileSync(resolve(mealsDir, fileName), 'utf8');
}

const DEBT_LANGUAGE = [
  '基础记录',
  '已丰富',
  '待补充',
  '未评分',
  '手动补录',
  '菜单计划',
  '补充这餐',
  '待补充数量',
  '记录任务',
] as const;

function media(id: string, overrides: Partial<MediaAsset> = {}): MediaAsset {
  return {
    id,
    name: id,
    url: `/media/${id}.jpg`,
    source: 'upload',
    alt: id,
    created_at: '2026-07-15T11:00:00.000Z',
    ...overrides,
  };
}

function mealLog(overrides: Partial<MealLog> = {}): MealLog {
  return {
    id: 'meal-1',
    family_id: 'family-1',
    date: '2026-07-15',
    meal_type: 'dinner',
    food_entries: [
      {
        id: 'entry-1',
        food_id: 'food-1',
        food_name: '番茄炒蛋',
        servings: 1,
        note: '',
        rating: null,
      },
    ],
    participant_user_ids: [],
    notes: '',
    mood: '',
    photos: [],
    row_version: 1,
    created_at: '2026-07-15T11:00:00.000Z',
    updated_at: '2026-07-15T11:00:00.000Z',
    ...overrides,
  };
}

function food(id: string, name: string, overrides: Partial<Food> = {}): Food {
  return {
    id,
    family_id: 'family-1',
    name,
    type: 'selfMade',
    category: '家常菜',
    flavor_tags: [],
    suitable_meal_types: ['dinner'],
    source_name: '',
    purchase_source: '',
    scene: '',
    images: [],
    notes: '',
    routine_note: '',
    stock_unit: '份',
    storage_location: '',
    favorite: false,
    recipe_id: null,
    row_version: 1,
    created_at: '2026-07-15T00:00:00Z',
    updated_at: '2026-07-15T00:00:00Z',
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

function renderHistory(args: {
  isPhoneViewport?: boolean;
  meals?: MealLog[];
  foods?: Food[];
  members?: Member[];
  isLoadingMeals?: boolean;
  mealLogsError?: boolean;
  onRetryMealLogs?: () => void;
  onRecordMeal?: () => void;
  updateMealLog?: (mealLogId: string, payload: UpdateMealLogPayload) => Promise<unknown>;
  updateMealComposition?: (
    mealLogId: string,
    payload: UpdateMealCompositionPayload,
  ) => Promise<MealLog>;
  recordResult?: MealRecordResult | null;
  focusMealLogId?: string | null;
} = {}) {
  const onRecordMeal = args.onRecordMeal ?? vi.fn();
  const updateMealLog = args.updateMealLog ?? vi.fn(async () => undefined);
  const view = render(
    createElement(MealLogWorkspace, {
      isPhoneViewport: args.isPhoneViewport ?? false,
      foodPlanItems: [],
      members: args.members ?? [member],
      recentMeals: args.meals ?? [mealLog()],
      foods: args.foods ?? [food('food-1', '番茄炒蛋', { images: [media('food-cover', { alt: '番茄炒蛋' })] })],
      isLoadingMeals: args.isLoadingMeals,
      mealLogsError: args.mealLogsError,
      onRetryMealLogs: args.onRetryMealLogs,
      isUpdatingMeal: false,
      updateMealLog,
      updateMealComposition: args.updateMealComposition,
      onBackHome: vi.fn(),
      onBackToEat: vi.fn(),
      onRecordMeal,
      recordResult: args.recordResult ?? null,
      focusMealLogId: args.focusMealLogId,
    }),
  );
  return { ...view, onRecordMeal, updateMealLog };
}

describe('MealLogWorkspace overlay reuse', () => {
  it('keeps the mobile record header compact with a touch-sized primary CTA', () => {
    const styles = readFileSync(resolve(__dirname, '../../styles/meal-responsive.css'), 'utf8');
    expect(styles).toMatch(
      /\.mobile-log-hero \{[^}]*display: flex;[^}]*align-items: center;[^}]*justify-content: space-between;/s,
    );
    expect(styles).toMatch(
      /\.mobile-log-primary-cta \{[^}]*min-height: var\(--control-height-touch\);[^}]*border-radius: var\(--radius-sm\);/s,
    );
    expect(styles).toContain('.mobile-log-top-actions .mobile-log-home-button');
  });

  it('uses shared overlay components for meal log modals', () => {
    const source = readSource('MealLogWorkspace.tsx');

    expect(source).toContain('MealEnrichmentModal');
    expect(source).toContain('MealHistorySurface');
    expect(source).toContain('WorkspaceOverlayFrame');
    expect(source).not.toContain('<div className="workspace-overlay-root"');
    expect(source).not.toContain('<div className="workspace-overlay-backdrop"');
  });

  it('keeps the composition editor in a compact medium modal', () => {
    const source = readSource('MealLogWorkspace.tsx');
    const mealLogStyles = readFileSync(resolve(__dirname, '../../styles/08-meal-log.css'), 'utf8');

    expect(source).toContain('className="meal-log-modal meal-log-composition-modal"');
    expect(mealLogStyles).toMatch(
      /\.meal-log-composition-modal\.workspace-modal\s*\{[^}]*width:\s*min\(var\(--modal-width-md\), calc\(100vw - 32px\)\);/s,
    );
  });

  it('keeps MealHistorySurface free of debt-task language', () => {
    const historySource = readSource('MealHistorySurface.tsx');
    const modelSource = readSource('MealLogWorkspaceModel.ts');
    const mobileSource = readSource('MealLogMobileView.tsx');
    const workspaceSource = readSource('MealLogWorkspace.tsx');
    const enrichmentModalSource = readSource('MealEnrichmentModal.tsx');
    const enrichmentSource = readSource('MealLogEnrichment.tsx');

    expect(historySource).toContain('export function MealHistorySurface');
    for (const phrase of DEBT_LANGUAGE) {
      expect(historySource).not.toContain(phrase);
      expect(modelSource).not.toContain(phrase);
      expect(mobileSource).not.toContain(phrase);
      expect(workspaceSource).not.toContain(phrase);
      expect(enrichmentModalSource).not.toContain(phrase);
      expect(enrichmentSource).not.toContain(phrase);
    }
  });

  it('does not keep the legacy meal enrichment inline footer', () => {
    const enrichmentSource = readFileSync(resolve(__dirname, './MealLogEnrichment.tsx'), 'utf8');
    const mealLogStyles = readFileSync(resolve(__dirname, '../../styles/08-meal-log.css'), 'utf8');

    for (const className of ['meal-enrichment-footer', 'meal-enrichment-footer button']) {
      expect(enrichmentSource).not.toContain(className);
      expect(mealLogStyles).not.toContain(className);
    }
  });

  it('lets shared modal footers own meal log action layout', () => {
    const mealLogStyles = readFileSync(resolve(__dirname, '../../styles/08-meal-log.css'), 'utf8');

    expect(mealLogStyles).toContain('.meal-log-preview-modal-actions button');
    expect(mealLogStyles).not.toContain('.meal-log-preview-modal-actions .ui-form-actions-row');
    expect(mealLogStyles).not.toContain('.meal-log-preview-modal-actions .ui-form-actions-spacer');
    expect(mealLogStyles).not.toContain('.meal-enrichment-actions .ui-form-actions-row');
    expect(mealLogStyles).not.toContain('.meal-enrichment-actions .ui-form-actions-spacer');
  });

  it('keeps meal photo lightbox transition styling in CSS', () => {
    const enrichmentSource = readFileSync(resolve(__dirname, './MealLogEnrichment.tsx'), 'utf8');
    const mealLogStyles = readFileSync(resolve(__dirname, '../../styles/08-meal-log.css'), 'utf8');

    expect(enrichmentSource).not.toContain('transition: isDragging');
    expect(mealLogStyles).toContain('.meal-photo-lightbox-viewport img');
    expect(mealLogStyles).toContain('transition: transform 0.2s cubic-bezier(0.16, 1, 0.3, 1)');
    expect(mealLogStyles).toContain('.meal-photo-lightbox-viewport.grabbing img');
    expect(mealLogStyles).toContain('transition: none');
  });

  it('keeps lightbox actions at the canonical touch target size', () => {
    const mealLogStyles = readFileSync(resolve(__dirname, '../../styles/08-meal-log.css'), 'utf8');

    expect(mealLogStyles).toMatch(
      /\.meal-photo-lightbox-toolbar button\s*\{[^}]*width:\s*var\(--tap-min\);[^}]*height:\s*var\(--tap-min\);/s,
    );
    for (const selector of ['meal-photo-lightbox-close', 'meal-photo-lightbox-download']) {
      expect(mealLogStyles).toMatch(
        new RegExp(`\\.${selector}\\s*\\{[^}]*min-height:\\s*var\\(--tap-min\\);`, 's'),
      );
    }
  });
});

describe('MealLogWorkspace photo-first timeline', () => {
  it('renders only meaningful meal facts and photo-first content', () => {
    const mealWithoutOptionalFields = mealLog({
      photos: [],
      notes: '',
      mood: '',
      participant_user_ids: [],
      food_entries: [
        {
          id: 'entry-1',
          food_id: 'food-1',
          food_name: '番茄炒蛋',
          servings: 1,
          note: '',
          rating: null,
        },
      ],
    });
    const foodWithCover = food('food-1', '番茄炒蛋', {
      images: [media('food-cover', { alt: '番茄炒蛋' })],
    });

    renderHistory({ meals: [mealWithoutOptionalFields], foods: [foodWithCover] });

    expect(screen.getAllByRole('heading', { name: '用餐记录' }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole('button', { name: '记一餐' }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole('img', { name: /番茄炒蛋/ }).length).toBeGreaterThan(0);

    for (const debt of DEBT_LANGUAGE) {
      expect(screen.queryByText(debt)).not.toBeInTheDocument();
    }
    expect(screen.queryByLabelText('记录丰富度筛选')).not.toBeInTheDocument();
  });

  it('prefers MealLog photo over Food cover and shows +N for extra photos', () => {
    const meal = mealLog({
      photos: [
        media('meal-photo-1', { alt: '番茄炒蛋' }),
        media('meal-photo-2', { alt: '第二张' }),
        media('meal-photo-3', { alt: '第三张' }),
      ],
      food_entries: [
        { id: 'e1', food_id: 'food-1', food_name: '番茄炒蛋', servings: 1, note: '', rating: 4.5 },
        { id: 'e2', food_id: 'food-2', food_name: '青菜', servings: 1, note: '', rating: null },
      ],
      participant_user_ids: ['user-1'],
      created_by: 'user-1',
    });
    renderHistory({
      meals: [meal],
      foods: [
        food('food-1', '番茄炒蛋', { images: [media('food-cover', { alt: '封面不该优先' })] }),
        food('food-2', '青菜'),
      ],
    });

    expect(screen.getAllByRole('img', { name: /番茄炒蛋/ }).length).toBeGreaterThan(0);
    expect(screen.getAllByText('+2').length).toBeGreaterThan(0);
    expect(screen.getAllByText(/4\.5/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/1 人|妈妈/).length).toBeGreaterThan(0);
  });

  it('renders a single active viewport tree with memory slot for desktop or mobile', () => {
    const desktopView = renderHistory({ isPhoneViewport: false });
    expect(document.querySelector('.meal-log-desktop-view')).not.toBeNull();
    expect(document.querySelector('.mobile-log-page')).toBeNull();
    expect(document.querySelectorAll('[data-memory-slot="true"]')).toHaveLength(1);
    desktopView.unmount();

    renderHistory({ isPhoneViewport: true });
    expect(document.querySelector('.meal-log-desktop-view')).toBeNull();
    expect(document.querySelector('.mobile-log-page')).not.toBeNull();
    expect(document.querySelectorAll('[data-memory-slot="true"]')).toHaveLength(1);
  });

  it('distinguishes load error, first-time empty, and filtered empty states', async () => {
    const user = userEvent.setup();
    const onRetryMealLogs = vi.fn();
    const errorView = renderHistory({
      meals: [],
      mealLogsError: true,
      onRetryMealLogs,
    });
    expect(screen.getByRole('alert')).toHaveTextContent('暂时无法加载用餐记录');
    await user.click(screen.getByRole('button', { name: '重新加载' }));
    expect(onRetryMealLogs).toHaveBeenCalledTimes(1);
    errorView.unmount();

    const emptyView = renderHistory({ meals: [] });
    expect(screen.getByText('还没有用餐记录')).toBeVisible();
    emptyView.unmount();

    renderHistory({ meals: [mealLog()] });
    const search = screen.getByRole('searchbox', { name: '搜索食物或备注' });
    await user.type(search, '不存在的菜');
    expect(screen.getByText('没有符合条件的记录')).toBeVisible();
    await user.click(screen.getByRole('button', { name: '清空筛选' }));
    expect(search).toHaveValue('');
    expect(screen.getByRole('button', { name: /番茄炒蛋/ })).toBeVisible();
  });

  it('opens 这餐详情 and offers optional 编辑这顿', async () => {
    const user = userEvent.setup();
    renderHistory({
      meals: [
        mealLog({
          photos: [media('meal-photo', { alt: '番茄炒蛋' })],
          notes: '味道不错',
        }),
      ],
    });

    const rows = screen.getAllByRole('button', { name: /番茄炒蛋/ });
    await user.click(rows[0]!);
    expect(await screen.findByRole('heading', { name: '这餐详情' })).toBeVisible();
    expect(screen.getByRole('button', { name: '编辑这顿' })).toBeVisible();
    expect(screen.queryByText('补充这餐')).not.toBeInTheDocument();
  });

  it('shows every food with its image and rating state in a compact meal detail', async () => {
    const user = userEvent.setup();
    const meal = mealLog({
      food_entries: [
        { id: 'e1', food_id: 'food-1', food_name: '盒装牛奶', servings: 1, note: '', rating: null },
        {
          id: 'e2',
          food_id: 'food-2',
          food_name: '番茄鸡蛋面',
          servings: 1,
          note: '',
          rating: null,
        },
      ],
      participant_user_ids: [],
      notes: '',
      photos: [],
    });
    renderHistory({
      meals: [meal],
      foods: [
        food('food-1', '盒装牛奶', { type: 'packaged', images: [media('milk-cover')] }),
        food('food-2', '番茄鸡蛋面', { images: [media('noodle-cover')] }),
      ],
      updateMealComposition: vi.fn(async () => meal),
    });

    const row = screen.getAllByRole('button', { name: /盒装牛奶、番茄鸡蛋面/ })[0]!;
    await user.click(row);

    const dialog = await screen.findByRole('dialog', { name: '这餐详情' });
    const detail = within(dialog);
    expect(detail.getByText('这顿吃了什么')).toBeVisible();
    expect(detail.getByRole('img', { name: '盒装牛奶' })).toBeVisible();
    expect(detail.getByRole('img', { name: '番茄鸡蛋面' })).toBeVisible();
    expect(detail.getAllByText('未评分')).toHaveLength(2);
    expect(detail.getByText('还没有补充记录细节')).toBeVisible();
    expect(detail.queryByText('还没有选择参与的家人')).not.toBeInTheDocument();
    expect(detail.queryByText('还没有餐食照片')).not.toBeInTheDocument();
    expect(detail.queryByRole('button', { name: /^关闭$/ })).not.toBeInTheDocument();
    expect(detail.getByRole('button', { name: '调整组合' })).toBeVisible();
    expect(detail.getByRole('button', { name: '编辑这顿' })).toBeVisible();
  });

  it('renders unified EatMealTaskBody detail without duplicate close button or raw bullet dashes', async () => {
    const { EatMealTaskBody } = await import('../eat/taskBodies/EatMealTaskBodies');
    const meal = mealLog({
      meal_type: 'lunch',
      food_entries: [
        { id: 'e1', food_id: 'food-1', food_name: '干煎鸡翅', servings: 1, note: '', rating: null },
      ],
      participant_user_ids: [],
      notes: '',
      photos: [],
    });
    render(
      createElement(EatMealTaskBody, {
        mealLog: meal,
        foodPlanItems: [],
        foods: [food('food-1', '干煎鸡翅')],
        members: [],
        updateMealLog: vi.fn(async () => meal),
        updateMealComposition: vi.fn(async () => meal),
        onClose: vi.fn(),
      }),
    );

    const dialog = screen.getByRole('dialog', { name: '这餐详情' });
    const detail = within(dialog);
    expect(detail.getByTestId('eat-meal-task-body')).toBeVisible();
    expect(detail.getByText('这顿吃了什么')).toBeVisible();
    expect(detail.getByText('未评分')).toBeVisible();
    expect(detail.getByText('还没有补充记录细节')).toBeVisible();
    expect(detail.queryByText('这条记录没有备注。')).not.toBeInTheDocument();
    expect(detail.queryByRole('button', { name: /^关闭$/ })).not.toBeInTheDocument();
    expect(detail.getByRole('button', { name: '调整组合' })).toBeVisible();
    expect(detail.getByRole('button', { name: '编辑这顿' })).toBeVisible();
  });

  it('shows empty state without source labels when search misses', async () => {
    const user = userEvent.setup();
    renderHistory({ meals: [mealLog()] });
    const search = screen.getAllByPlaceholderText(/搜索/)[0]!;
    await user.type(search, '不存在的菜');
    expect(screen.getAllByText(/没有符合条件的记录|没有找到/).length).toBeGreaterThan(0);
    for (const debt of ['手动补录', '菜单计划', '基础记录']) {
      expect(screen.queryByText(debt)).not.toBeInTheDocument();
    }
  });

  it('rates the result-linked meal, not a different selectedMeal', async () => {
    const selectedOlder = mealLog({
      id: 'meal-selected',
      food_entries: [
        {
          id: 'entry-selected',
          food_id: 'food-selected',
          food_name: '红烧肉',
          servings: 1,
          note: '',
          rating: null,
        },
      ],
      created_at: '2026-07-14T11:00:00.000Z',
      updated_at: '2026-07-14T11:00:00.000Z',
      date: '2026-07-14',
      row_version: 2,
    });
    // Seed an existing rating so save is enabled without pointer geometry.
    const resultMeal = mealLog({
      id: 'meal-result',
      food_entries: [
        {
          id: 'entry-result',
          food_id: 'food-result',
          food_name: '番茄炒蛋',
          servings: 1,
          note: '',
          rating: 4,
        },
      ],
      created_at: '2026-07-15T12:00:00.000Z',
      updated_at: '2026-07-15T12:00:00.000Z',
      row_version: 5,
    });
    const updateMealLog = vi.fn(async () => undefined);
    renderHistory({
      meals: [resultMeal, selectedOlder],
      foods: [
        food('food-result', '番茄炒蛋', { images: [media('cover-result')] }),
        food('food-selected', '红烧肉'),
      ],
      updateMealLog,
      focusMealLogId: selectedOlder.id,
      recordResult: {
        source: 'immediate',
        operationId: 'op-1',
        mealLogId: resultMeal.id,
        foods: [{ food_id: 'food-result', name: '番茄炒蛋', food_type: 'selfMade' }],
        previewMedia: null,
        revertibleUntil: '2026-07-15T12:15:00.000Z',
        canRevert: true,
        mealLog: resultMeal,
        rowVersion: 5,
        canRate: true,
      },
    });

    expect(screen.getAllByText('这顿怎么样？').length).toBeGreaterThan(0);
    // Inline rating rows must not be bound to the selected older meal's entries.
    const inlineSections = document.querySelectorAll('.meal-inline-rating');
    expect(inlineSections.length).toBeGreaterThan(0);
    for (const section of inlineSections) {
      expect(section.textContent).toContain('番茄炒蛋');
      expect(section.textContent).not.toContain('红烧肉');
    }

    // Trigger a rating change on the result-linked meal's slider before saving.
    const resultSlider = inlineSections[0]?.querySelector('[role="slider"]') as HTMLElement | null;
    expect(resultSlider).not.toBeNull();
    const pointerDown = new Event('pointerdown', { bubbles: true });
    Object.defineProperty(pointerDown, 'clientX', { value: 100 });
    Object.defineProperty(resultSlider!, 'getBoundingClientRect', {
      value: () => ({ left: 0, width: 100, top: 0, height: 20, right: 100, bottom: 20 }),
    });
    await act(async () => {
      resultSlider!.dispatchEvent(pointerDown);
    });

    const saveButton = Array.from(document.querySelectorAll('.meal-inline-rating button')).find(
      (button) => button.textContent?.includes('保存评分') && !(button as HTMLButtonElement).disabled,
    ) as HTMLButtonElement;
    expect(saveButton).not.toBeNull();
    await act(async () => {
      fireEvent.click(saveButton);
    });

    expect(updateMealLog).toHaveBeenCalledWith(
      resultMeal.id,
      expect.objectContaining({
        expected_row_version: 5,
        food_entry_ratings: [
          { id: 'entry-result', rating: 5 },
        ],
      }),
    );
    expect(updateMealLog).not.toHaveBeenCalledWith(selectedOlder.id, expect.anything());

    // Guard against regressing to selectedMeal-bound rating.
    const workspaceSource = readSource('MealLogWorkspace.tsx');
    expect(workspaceSource).not.toMatch(
      /showInlineRating[\s\S]{0,200}meal=\{viewModel\.selectedMeal\}/,
    );
  });

  it('falls back to Food cover when MealLog has no photos and foods are provided', () => {
    const mealWithoutPhotos = mealLog({
      photos: [],
      food_entries: [
        {
          id: 'entry-1',
          food_id: 'food-cover-1',
          food_name: '宫保鸡丁',
          servings: 1,
          note: '',
          rating: null,
        },
      ],
    });
    renderHistory({
      meals: [mealWithoutPhotos],
      foods: [
        food('food-cover-1', '宫保鸡丁', {
          images: [media('food-cover-only', { alt: '宫保鸡丁封面' })],
        }),
      ],
    });

    expect(screen.getAllByRole('img', { name: /宫保鸡丁/ }).length).toBeGreaterThan(0);
  });

  it('uses the same food mosaic in desktop and mobile meal timelines', () => {
    const mealWithoutPhotos = mealLog({
      photos: [],
      food_entries: [
        { id: 'entry-1', food_id: 'food-1', food_name: '番茄炒蛋', servings: 1, note: '', rating: null },
        { id: 'entry-2', food_id: 'food-2', food_name: '米饭', servings: 1, note: '', rating: null },
        { id: 'entry-3', food_id: 'food-3', food_name: '青菜', servings: 1, note: '', rating: null },
      ],
    });
    const foods = [
      food('food-1', '番茄炒蛋', { images: [media('cover-1')] }),
      food('food-2', '米饭'),
      food('food-3', '青菜', { images: [media('cover-3')] }),
    ];

    const desktopView = renderHistory({ isPhoneViewport: false, meals: [mealWithoutPhotos], foods });
    expect(document.querySelectorAll('[data-meal-cover-mode="mosaic"][data-meal-cover-count="3"]')).toHaveLength(1);
    desktopView.unmount();

    renderHistory({ isPhoneViewport: true, meals: [mealWithoutPhotos], foods });
    expect(document.querySelectorAll('[data-meal-cover-mode="mosaic"][data-meal-cover-count="3"]')).toHaveLength(1);
  });

  it('passes availableFoods into enrichment modal and mounts composition actions in modal footer', async () => {
    const user = userEvent.setup();
    renderHistory({
      meals: [mealLog()],
      foods: [food('food-1', '番茄炒蛋', { images: [media('food-cover', { alt: '番茄炒蛋成品' })] })],
      updateMealComposition: vi.fn(async () => mealLog()),
    });

    await user.click(screen.getByRole('button', { name: /番茄炒蛋/ }));
    await user.click(screen.getByRole('button', { name: '编辑这顿' }));
    expect(screen.getByRole('img', { name: '番茄炒蛋成品' })).toBeVisible();

    await user.click(screen.getByRole('button', { name: '稍后再说' }));
    await user.click(screen.getByRole('button', { name: /番茄炒蛋/ }));
    await user.click(screen.getByRole('button', { name: '调整组合' }));
    const footerSave = document.querySelector<HTMLButtonElement>('.workspace-overlay-footer button.ui-form-actions-primary');
    expect(footerSave).not.toBeNull();
    expect(footerSave?.getAttribute('form')).toBe('meal-composition-editor-overlay-form');
  });

  it('keeps rows unhighlighted until opened and lets sidebar meal breakdown toggle filters', async () => {
    const user = userEvent.setup();
    renderHistory({
      meals: [
        mealLog({
          id: 'meal-dinner',
          meal_type: 'dinner',
          notes: '少放盐更好吃',
          food_entries: [
            { id: 'e-d', food_id: 'food-1', food_name: '番茄炒蛋', servings: 1, note: '', rating: 4.5 },
          ],
        }),
        mealLog({
          id: 'meal-breakfast',
          meal_type: 'breakfast',
          food_entries: [
            { id: 'e-b', food_id: 'food-2', food_name: '盒装牛奶', servings: 1, note: '', rating: null },
          ],
        }),
      ],
      foods: [
        food('food-1', '番茄炒蛋'),
        food('food-2', '盒装牛奶'),
      ],
    });

    // No row should carry a misleading active border before opening detail modal.
    expect(document.querySelectorAll('.meal-log-record-row.active')).toHaveLength(0);
    expect(screen.getByText('少放盐更好吃')).toBeVisible();

    const aside = screen.getByLabelText('按餐次筛选');
    await user.click(within(aside).getByRole('button', { name: /早餐/ }));
    expect(screen.getByRole('button', { name: /盒装牛奶/ })).toBeVisible();
    expect(screen.queryByRole('button', { name: /番茄炒蛋/ })).not.toBeInTheDocument();

    // Clicking the active breakdown chip again clears the meal filter.
    await user.click(within(aside).getByRole('button', { name: /早餐/ }));
    expect(screen.getByRole('button', { name: /番茄炒蛋/ })).toBeVisible();
  });

  it('wires foods prop through App history mount for cover fallback', () => {
    const compositionSource = readFileSync(resolve(__dirname, '../../app/AppWorkspaceRouteComposition.tsx'), 'utf8');
    expect(compositionSource).toMatch(/<AppMealLogWorkspaceRoute[\s\S]*foods=\{queries\.foods\}/);
  });

  it('renders load-more meal history control on desktop and mobile with total count and retry', async () => {
    const user = userEvent.setup();
    const onLoadMoreMeals = vi.fn();
    const desktopView = render(
      createElement(MealLogWorkspace, {
        isPhoneViewport: false,
        foodPlanItems: [],
        members: [member],
        recentMeals: [mealLog()],
        totalMealCount: 120,
        hasMoreMeals: true,
        onLoadMoreMeals,
        foods: [food('food-1', '番茄炒蛋')],
        isUpdatingMeal: false,
        updateMealLog: vi.fn(async () => undefined),
        onBackHome: vi.fn(),
        onBackToEat: vi.fn(),
      }),
    );

    expect(screen.getByText('共 120 顿')).toBeVisible();
    await user.click(screen.getByRole('button', { name: '加载更多历史餐食' }));
    expect(onLoadMoreMeals).toHaveBeenCalledTimes(1);
    desktopView.unmount();

    const mobileRetry = vi.fn();
    render(
      createElement(MealLogWorkspace, {
        isPhoneViewport: true,
        foodPlanItems: [],
        members: [member],
        recentMeals: [mealLog()],
        totalMealCount: 120,
        hasMoreMeals: true,
        loadMoreMealsError: '加载失败，请重试',
        onLoadMoreMeals: mobileRetry,
        foods: [food('food-1', '番茄炒蛋')],
        isUpdatingMeal: false,
        updateMealLog: vi.fn(async () => undefined),
        onBackHome: vi.fn(),
        onBackToEat: vi.fn(),
      }),
    );

    expect(screen.getByRole('alert')).toHaveTextContent('加载失败，请重试');
    await user.click(screen.getByRole('button', { name: '重试加载更多' }));
    expect(mobileRetry).toHaveBeenCalledTimes(1);
  });

  it('pins an open page-2 meal modal across background page-1 refreshes and preserves load-more button focus state', async () => {
    const user = userEvent.setup();
    const page1Meal = mealLog({
      id: 'meal-1',
      date: '2026-07-15',
      food_entries: [
        { id: 'entry-1', food_id: 'food-1', food_name: '番茄炒蛋', servings: 1, note: '', rating: null },
      ],
      row_version: 2,
    });
    const page2Meal = mealLog({
      id: 'meal-55',
      date: '2026-05-01',
      food_entries: [
        { id: 'entry-55', food_id: 'food-55', food_name: '老火靓汤', servings: 1, note: '煲足三小时', rating: null },
      ],
      row_version: 7,
    });
    const onLoadMoreMeals = vi.fn();
    const updateMealComposition = vi.fn(async (_id: string, _payload: UpdateMealCompositionPayload) => ({
      ...page2Meal,
      notes: '已保存整餐新备注',
      food_entries: [
        { id: 'entry-55', food_id: 'food-55', food_name: '老火靓汤', servings: 1, note: '已保存新备注', rating: null },
      ],
      row_version: 8,
      updated_at: '2026-07-16T12:00:00.000Z',
    }));
    const commonProps = {
      isPhoneViewport: false,
      foodPlanItems: [],
      members: [member],
      foods: [food('food-1', '番茄炒蛋'), food('food-55', '老火靓汤')],
      isUpdatingMeal: false,
      updateMealLog: vi.fn(async () => undefined),
      updateMealComposition,
      onBackHome: vi.fn(),
      onBackToEat: vi.fn(),
      hasMoreMeals: true,
      isLoadingMoreMeals: false,
      onLoadMoreMeals,
    };

    const view = render(
      createElement(MealLogWorkspace, {
        ...commonProps,
        recentMeals: [page1Meal, page2Meal],
      }),
    );

    // Focus stays on the exact same load-more button DOM node across idle -> loading -> error transitions.
    const loadMoreBtn = screen.getByRole('button', { name: '加载更多历史餐食' });
    loadMoreBtn.focus();
    expect(document.activeElement).toBe(loadMoreBtn);

    view.rerender(
      createElement(MealLogWorkspace, {
        ...commonProps,
        isLoadingMoreMeals: true,
        recentMeals: [page1Meal, page2Meal],
      }),
    );
    expect(document.activeElement).toBe(loadMoreBtn);
    expect(loadMoreBtn).toHaveAttribute('aria-disabled', 'true');
    expect(loadMoreBtn).toHaveAttribute('aria-busy', 'true');
    await user.click(loadMoreBtn);
    expect(onLoadMoreMeals).not.toHaveBeenCalled();

    view.rerender(
      createElement(MealLogWorkspace, {
        ...commonProps,
        isLoadingMoreMeals: false,
        loadMoreMealsError: '网络波动',
        recentMeals: [page1Meal, page2Meal],
      }),
    );
    expect(document.activeElement).toBe(loadMoreBtn);
    expect(loadMoreBtn).toHaveTextContent('重试加载更多');
    expect(screen.getByRole('alert')).toHaveTextContent('网络波动');

    // Open older page-2 meal -> enter composition editor.
    await user.click(screen.getByRole('button', { name: /老火靓汤/ }));
    await user.click(screen.getByRole('button', { name: '调整组合' }));
    expect(screen.getByDisplayValue('煲足三小时')).toBeVisible();

    // Background page-1 refetch drops page-2 meals from recentMeals; modal must stay pinned to meal-55!
    view.rerender(
      createElement(MealLogWorkspace, {
        ...commonProps,
        recentMeals: [page1Meal],
      }),
    );
    expect(screen.getByDisplayValue('煲足三小时')).toBeVisible();
    const saveButton = document.querySelector<HTMLButtonElement>('.workspace-overlay-footer button.ui-form-actions-primary');
    expect(saveButton).not.toBeNull();
    await user.click(saveButton!);
    expect(updateMealComposition).toHaveBeenCalledWith(
      'meal-55',
      expect.objectContaining({ expected_row_version: 7 }),
    );
    expect(updateMealComposition).not.toHaveBeenCalledWith('meal-1', expect.anything());

    // Even if recentMeals still carries stale row_version=7 for meal-55, pinned row_version=8 must win.
    view.rerender(
      createElement(MealLogWorkspace, {
        ...commonProps,
        recentMeals: [page1Meal, page2Meal],
      }),
    );
    expect(screen.getByText('已保存整餐新备注')).toBeVisible();
    await user.click(screen.getByRole('button', { name: '调整组合' }));
    expect(screen.getByDisplayValue('已保存新备注')).toBeVisible();
    view.unmount();

    // Filtered empty state clarifies loaded scope when more history remains.
    render(
      createElement(MealLogWorkspace, {
        ...commonProps,
        recentMeals: [page1Meal],
        isLoadingMoreMeals: false,
      }),
    );
    const search = screen.getByRole('searchbox', { name: '搜索食物或备注' });
    await user.type(search, '不存在的菜');
    expect(screen.getByText('当前已加载的记录中没有符合条件的条目')).toBeVisible();
    expect(screen.getByRole('button', { name: '加载更多历史餐食' })).toBeVisible();
  });
});
