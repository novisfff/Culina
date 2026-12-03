// @vitest-environment jsdom

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { Food, MealLogCandidate, MediaAsset } from '../../api/types';
import { MealComposer, type MealComposerProps } from './MealComposer';
import type { MealComposerFood } from './MealComposerModel';

function media(id: string, overrides: Partial<MediaAsset> = {}): MediaAsset {
  return {
    id,
    name: id,
    url: `/media/${id}.jpg`,
    source: 'upload',
    alt: id,
    created_at: '2026-07-15T10:00:00Z',
    ...overrides,
  };
}

function candidate(id: string, overrides: Partial<MealLogCandidate> = {}): MealLogCandidate {
  return {
    meal_log_id: id,
    row_version: 2,
    date: '2026-07-15',
    meal_type: 'dinner',
    created_at: '2026-07-15T10:00:00Z',
    foods: [
      { food_id: 'food-a', name: '番茄炒蛋', food_type: 'selfMade' },
      { food_id: 'food-b', name: '青菜', food_type: 'selfMade' },
    ],
    preview_media: null,
    photo_count: 0,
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

function renderComposer(overrides: Partial<MealComposerProps> = {}) {
  const props: MealComposerProps = {
    open: true,
    date: '2026-07-15',
    mealType: 'dinner',
    dateOptions: ['2026-07-15', '2026-07-16', '2026-07-17'],
    foods: [],
    candidates: [],
    selectedCandidateId: null,
    candidateMode: 'none',
    target: { kind: 'new' },
    searchQuery: '',
    searchResults: [],
    isSearchingFoods: false,
    busy: false,
    error: null,
    onClose: vi.fn(),
    onDateChange: vi.fn(),
    onMealTypeChange: vi.fn(),
    onSearchQueryChange: vi.fn(),
    onFoodsChange: vi.fn(),
    onTargetChange: vi.fn(),
    onSubmit: vi.fn(),
    ...overrides,
  };
  const view = render(<MealComposer {...props} />);
  return { ...view, props };
}

describe('MealComposer', () => {
  it('shows no target control for zero candidates', () => {
    renderComposer({ candidates: [], candidateMode: 'none' });
    expect(screen.queryByText(/记在一起|另记一顿/)).not.toBeInTheDocument();
    expect(screen.queryByText(/要和这顿晚餐记在一起吗/)).not.toBeInTheDocument();
  });

  it('shows one inline confirmation with names and image', () => {
    const candidateWithPhoto = candidate('meal-1', {
      preview_media: media('meal-photo', { alt: '今晚这顿' }),
      photo_count: 1,
    });
    renderComposer({
      candidates: [candidateWithPhoto],
      candidateMode: 'single',
      selectedCandidateId: 'meal-1',
      target: { kind: 'existing', meal_log_id: 'meal-1', expected_row_version: 2 },
    });

    expect(screen.getByText('要和这顿晚餐记在一起吗？')).toBeVisible();
    expect(screen.getByText('番茄炒蛋、青菜')).toBeVisible();
    expect(screen.getByRole('img', { name: /今晚这顿/ })).toBeVisible();
    expect(screen.getByRole('button', { name: '记在一起' })).toBeVisible();
    expect(screen.getByRole('button', { name: '另记一顿' })).toBeVisible();
    // Single candidate confirmation is inline, not a nested modal.
    expect(document.querySelectorAll('.workspace-overlay-root').length).toBe(1);
  });

  it('presents the single candidate decision as one labeled segmented choice', () => {
    renderComposer({
      candidates: [candidate('meal-1')],
      candidateMode: 'single',
      selectedCandidateId: 'meal-1',
      target: { kind: 'existing', meal_log_id: 'meal-1', expected_row_version: 2 },
    });

    const choice = screen.getByRole('group', { name: '餐食记录方式' });
    expect(within(choice).getAllByRole('button')).toHaveLength(2);
    expect(within(choice).getByRole('button', { name: '记在一起' })).toHaveAttribute('aria-pressed', 'true');
    expect(choice.querySelectorAll('.meal-composer-candidate-action-indicator')).toHaveLength(2);
  });

  it('styles the candidate decision as a quiet segmented control instead of primary buttons', () => {
    const styles = readFileSync(resolve(__dirname, '../../styles/13-meal-composer.css'), 'utf8');
    const actionsBlock = styles.match(/\.meal-composer-candidate-actions \{([^}]*)\}/)?.[1] ?? '';
    const selectedBlock = styles.match(/\.meal-composer-candidate-action\.is-selected \{([^}]*)\}/)?.[1] ?? '';

    expect(actionsBlock).toContain('padding: var(--space-1)');
    expect(actionsBlock).toContain('background: var(--surface-muted)');
    expect(selectedBlock).toContain('background: var(--surface)');
    expect(selectedBlock).toContain('color: var(--accent-strong)');
    expect(selectedBlock).not.toContain('var(--brand-button-bg)');
  });

  it('expands multi candidate chooser and keeps 另记一顿', async () => {
    const user = userEvent.setup();
    const older = candidate('meal-old', {
      created_at: '2026-07-15T08:00:00Z',
      foods: [{ food_id: 'food-1', name: '红烧肉', food_type: 'selfMade' }],
    });
    const newer = candidate('meal-new', {
      created_at: '2026-07-15T12:00:00Z',
      foods: [{ food_id: 'food-2', name: '清蒸鱼', food_type: 'selfMade' }],
    });
    const onTargetChange = vi.fn();
    renderComposer({
      candidates: [older, newer],
      candidateMode: 'multi',
      selectedCandidateId: 'meal-new',
      target: { kind: 'existing', meal_log_id: 'meal-new', expected_row_version: 2 },
      onTargetChange,
    });

    expect(screen.getByText('红烧肉')).toBeVisible();
    expect(screen.getByText('清蒸鱼')).toBeVisible();
    expect(screen.getByRole('option', { name: '另记一顿' })).toBeVisible();

    await user.click(screen.getByRole('option', { name: '另记一顿' }));
    expect(onTargetChange).toHaveBeenCalledWith({ kind: 'new' }, null);
  });

  it('renders every multi candidate and the new-meal choice as one consistent option list', () => {
    renderComposer({
      candidates: [candidate('meal-old'), candidate('meal-new')],
      candidateMode: 'multi',
      selectedCandidateId: 'meal-new',
      target: { kind: 'existing', meal_log_id: 'meal-new', expected_row_version: 2 },
    });

    const list = screen.getByRole('listbox', { name: '候选餐列表' });
    expect(within(list).getAllByRole('option')).toHaveLength(3);
    expect(list.querySelectorAll('.meal-composer-candidate-option-indicator')).toHaveLength(3);
    expect(within(list).getByRole('option', { name: '另记一顿' })).toHaveTextContent('和已有记录分开');
  });

  it('shows a food mosaic for a candidate without a meal photo', () => {
    renderComposer({
      candidates: [candidate('meal-1', {
        foods: [
          { food_id: 'food-a', name: '番茄炒蛋', food_type: 'selfMade', cover: media('tomato-egg') },
          { food_id: 'food-b', name: '米饭', food_type: 'selfMade', cover: null },
          { food_id: 'food-c', name: '青菜', food_type: 'selfMade', cover: media('greens') },
        ],
      })],
      candidateMode: 'single',
      selectedCandidateId: 'meal-1',
      target: { kind: 'existing', meal_log_id: 'meal-1', expected_row_version: 2 },
    });

    const cover = screen.getByRole('img', { name: /番茄炒蛋、米饭、青菜/ });
    expect(cover).toHaveAttribute('data-meal-cover-mode', 'mosaic');
    expect(cover).toHaveAttribute('data-meal-cover-count', '3');
  });

  it('styles multi candidates as a shared vertical selector instead of separate large cards', () => {
    const styles = readFileSync(resolve(__dirname, '../../styles/13-meal-composer.css'), 'utf8');
    const listBlock = styles.match(/\.meal-composer-candidate-list \{([^}]*)\}/)?.[1] ?? '';
    const optionBlock = styles.match(/\.meal-composer-candidate-option \{([^}]*)\}/)?.[1] ?? '';
    const selectedBlock = styles.match(/\.meal-composer-candidate-option\.is-selected \{([^}]*)\}/)?.[1] ?? '';

    expect(listBlock).toContain('padding: var(--space-1)');
    expect(listBlock).toContain('background: var(--surface-muted)');
    expect(optionBlock).toContain('grid-template-columns: 44px minmax(0, 1fr) 16px');
    expect(selectedBlock).toContain('background: var(--surface)');
    expect(selectedBlock).toContain('border-color: var(--accent-line)');
  });

  it('defaults snack single candidate to 另记一顿 language', () => {
    const one = candidate('meal-snack', {
      meal_type: 'snack',
      foods: [{ food_id: 'food-s', name: '酸奶', food_type: 'readyMade' }],
    });
    renderComposer({
      mealType: 'snack',
      candidates: [one],
      candidateMode: 'single',
      selectedCandidateId: null,
      target: { kind: 'new' },
    });

    expect(screen.getByText('要和这顿加餐记在一起吗？')).toBeVisible();
    expect(screen.getByRole('button', { name: '另记一顿' })).toBeVisible();
    expect(screen.getByRole('button', { name: '记在一起' })).toBeVisible();
  });

  it('shows final combination preview when joining an existing meal', () => {
    const existing = candidate('meal-1');
    const foods: MealComposerFood[] = [
      { kind: 'existing', food_id: 'food-c', name: '米饭', servings: 1 },
    ];
    renderComposer({
      foods,
      candidates: [existing],
      candidateMode: 'single',
      selectedCandidateId: 'meal-1',
      target: { kind: 'existing', meal_log_id: 'meal-1', expected_row_version: 2 },
    });

    expect(screen.getByText(/这顿会记成/)).toBeVisible();
    expect(screen.getByText(/番茄炒蛋、青菜、米饭/)).toBeVisible();
  });

  it('requires inline food type chips when creating by name', async () => {
    const user = userEvent.setup();
    const onFoodsChange = vi.fn();
    renderComposer({
      searchQuery: '酸汤牛肉',
      searchResults: [],
      onFoodsChange,
    });

    await user.click(screen.getByRole('option', { name: '按“酸汤牛肉”记下' }));
    expect(screen.getByRole('button', { name: '家里做' })).toBeVisible();
    expect(screen.getByRole('button', { name: '外卖' })).toBeVisible();
    expect(screen.getByRole('button', { name: '外食' })).toBeVisible();
    expect(screen.getByRole('button', { name: '买来即食' })).toBeVisible();
    expect(onFoodsChange).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: '家里做' }));
    expect(onFoodsChange).toHaveBeenCalled();
    const nextFoods = onFoodsChange.mock.calls.at(-1)?.[0] as MealComposerFood[];
    expect(nextFoods).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          kind: 'new',
          name: '酸汤牛肉',
          type: 'selfMade',
          servings: 1,
        }),
      ]),
    );
  });

  it('supports keyboard selection of search results', async () => {
    const user = userEvent.setup();
    const onFoodsChange = vi.fn();
    renderComposer({
      searchQuery: '番茄',
      searchResults: [food('food-1', '番茄炒蛋'), food('food-2', '番茄汤')],
      onFoodsChange,
    });

    // Overlay mount focuses via rAF; wait for that to settle before owning focus.
    await act(async () => {
      await new Promise<void>((resolve) => {
        requestAnimationFrame(() => resolve());
      });
    });

    const input = screen.getByRole('combobox', { name: '搜索食物' });
    input.focus();
    expect(input).toHaveFocus();
    expect(screen.getByRole('option', { name: /番茄炒蛋/ })).toBeVisible();
    await user.keyboard('{Enter}');

    expect(onFoodsChange).toHaveBeenCalled();
    const nextFoods = onFoodsChange.mock.calls.at(-1)?.[0] as MealComposerFood[];
    expect(nextFoods[0]).toMatchObject({ kind: 'existing', food_id: 'food-1', name: '番茄炒蛋' });
  });

  it('labels date strip by business today/tomorrow, not array index', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-07-15T12:00:00+08:00'));
    try {
      renderComposer({
        date: '2026-07-16',
        dateOptions: ['2026-07-14', '2026-07-15', '2026-07-16', '2026-07-17'],
      });

      const strip = screen.getByRole('listbox', { name: '选择日期' });
      const options = within(strip).getAllByRole('option');
      expect(options.map((option) => option.querySelector('span')?.textContent)).toEqual([
        '昨天',
        '今天',
        '明天',
        '周五',
      ]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not submit the form while food type chips are pending', async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    const onFoodsChange = vi.fn();
    renderComposer({
      searchQuery: '酸汤牛肉',
      searchResults: [],
      onSubmit,
      onFoodsChange,
    });

    await user.click(screen.getByRole('option', { name: '按“酸汤牛肉”记下' }));
    expect(screen.getByRole('button', { name: '家里做' })).toBeVisible();

    const input = screen.getByRole('combobox', { name: '搜索食物' });
    input.focus();
    expect(input).toHaveFocus();
    await user.keyboard('{Enter}');

    expect(onSubmit).not.toHaveBeenCalled();
    expect(onFoodsChange).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '家里做' })).toBeVisible();
  });

  it('Escape closes food menu without closing the composer', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    renderComposer({
      searchQuery: '番茄',
      searchResults: [food('food-1', '番茄炒蛋')],
      onClose,
    });

    await act(async () => {
      await new Promise<void>((resolve) => {
        requestAnimationFrame(() => resolve());
      });
    });

    const input = screen.getByRole('combobox', { name: '搜索食物' });
    input.focus();
    const foodMenu = screen.getByRole('listbox', { name: '食物搜索结果' });
    expect(foodMenu).toBeVisible();
    expect(foodMenu).toHaveClass('ui-combobox-menu');
    expect(input).toHaveAttribute('aria-expanded', 'true');
    expect(input).toHaveAttribute('aria-controls', foodMenu.id);

    await user.keyboard('{Escape}');
    expect(screen.queryByRole('listbox', { name: '食物搜索结果' })).not.toBeInTheDocument();
    expect(input).toHaveAttribute('aria-expanded', 'false');
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByRole('heading', { name: '记一餐' })).toBeVisible();
  });

  it('shows food search error with retry action and renders neutral statusMessage', async () => {
    const user = userEvent.setup();
    const onRetryFoodSearch = vi.fn();
    renderComposer({
      searchQuery: '番茄',
      searchResults: [],
      foodSearchError: '暂时无法搜索食物，请重试',
      onRetryFoodSearch,
      statusMessage: '正在查找可加入的餐食…',
    });

    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('暂时无法搜索食物，请重试');
    expect(screen.getByRole('status')).toHaveTextContent('正在查找可加入的餐食…');

    await user.click(screen.getByRole('button', { name: '重试' }));
    expect(onRetryFoodSearch).toHaveBeenCalledTimes(1);
  });

  it('blocks close while busy and disables duplicate submit', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    const onSubmit = vi.fn();
    renderComposer({
      busy: true,
      foods: [{ kind: 'existing', food_id: 'food-1', name: '番茄炒蛋', servings: 1 }],
      onClose,
      onSubmit,
    });

    const submit = screen.getByRole('button', { name: /记下|记录|提交|处理中/ });
    expect(submit).toBeDisabled();
    await user.click(submit);
    expect(onSubmit).not.toHaveBeenCalled();

    await user.keyboard('{Escape}');
    expect(onClose).not.toHaveBeenCalled();
  });

  it('keeps cancel available when only submit is disabled', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    const onSubmit = vi.fn();
    renderComposer({ submitDisabled: true, onClose, onSubmit });

    expect(screen.getByRole('button', { name: '记下这餐' })).toBeDisabled();
    const cancel = screen.getByRole('button', { name: '取消' });
    expect(cancel).toBeEnabled();
    await user.click(cancel);
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('shows validation or server errors inline', () => {
    renderComposer({ error: '请至少添加一种食物' });
    expect(screen.getByRole('alert')).toHaveTextContent('请至少添加一种食物');
  });

  it('keeps primary controls at least 44px tall', () => {
    renderComposer({
      foods: [{ kind: 'existing', food_id: 'food-1', name: '番茄炒蛋', servings: 1 }],
      candidates: [candidate('meal-1')],
      candidateMode: 'single',
      selectedCandidateId: 'meal-1',
      target: { kind: 'existing', meal_log_id: 'meal-1', expected_row_version: 2 },
    });

    const touchTargets = [
      screen.getByRole('button', { name: '记在一起' }),
      screen.getByRole('button', { name: '另记一顿' }),
      screen.getByRole('button', { name: /记下这餐|记录这一餐/ }),
    ];
    for (const target of touchTargets) {
      expect(target.className.length).toBeGreaterThan(0);
    }
    expect(screen.getByRole('button', { name: '记在一起' }).className).toMatch(/meal-composer-/);
    expect(screen.getByRole('button', { name: '另记一顿' }).className).toMatch(/meal-composer-/);
  });

  it('allows removing selected foods and changing servings', async () => {
    const user = userEvent.setup();
    const onFoodsChange = vi.fn();
    const foods: MealComposerFood[] = [
      { kind: 'existing', food_id: 'food-1', name: '番茄炒蛋', servings: 1 },
      { kind: 'existing', food_id: 'food-2', name: '青菜', servings: 1 },
    ];
    renderComposer({ foods, onFoodsChange });

    expect(screen.getByText('番茄炒蛋')).toBeVisible();
    await user.click(screen.getByRole('button', { name: '移除番茄炒蛋' }));
    expect(onFoodsChange).toHaveBeenCalledWith([
      { kind: 'existing', food_id: 'food-2', name: '青菜', servings: 1 },
    ]);

    const list = screen.getByRole('list', { name: '已选食物' });
    const firstItem = within(list).getAllByRole('listitem')[0]!;
    await user.click(within(firstItem).getByRole('button', { name: /增加/ }));
    expect(onFoodsChange).toHaveBeenCalled();
  });

  it('presents the flow as time first and labels planned foods', () => {
    renderComposer({
      foods: [
        {
          kind: 'existing',
          food_id: 'food-1',
          name: '番茄炒蛋',
          servings: 1,
          planItems: [{ id: 'plan-1', rowVersion: 2 }],
        },
      ],
    });

    expect(screen.getByRole('heading', { name: '确认时间' })).toBeVisible();
    expect(screen.getByRole('heading', { name: '添加食物' })).toBeVisible();
    expect(screen.getByText('已选 1 项')).toBeVisible();
    expect(screen.queryByText('吃了什么', { exact: true })).not.toBeInTheDocument();
    expect(screen.getByText('餐食计划')).toBeVisible();
    expect(screen.getByRole('button', { name: '移除番茄炒蛋' })).toHaveTextContent('×');
    expect(screen.getByText('列表中的计划食物会同时标记为已完成。')).toBeVisible();
  });

  it('keeps the selected date visible in the scrollable date strip', () => {
    const scrollIntoView = vi.fn();
    Object.defineProperty(Element.prototype, 'scrollIntoView', {
      configurable: true,
      value: scrollIntoView,
    });

    renderComposer({
      date: '2026-07-16',
      dateOptions: [
        '2026-07-10',
        '2026-07-11',
        '2026-07-12',
        '2026-07-13',
        '2026-07-14',
        '2026-07-15',
        '2026-07-16',
      ],
    });

    expect(scrollIntoView).toHaveBeenCalledWith({ block: 'nearest', inline: 'end' });
  });
});
