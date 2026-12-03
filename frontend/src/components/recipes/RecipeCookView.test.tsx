// @vitest-environment jsdom

import { render, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ComponentProps } from 'react';
import { describe, expect, it, vi } from 'vitest';
import type { Recipe } from '../../api/types';
import { RecipeCookView } from './RecipeCookView';
import type { RecipeCookSessionState } from './RecipeWorkspaceModel';
import type { RecipeCardViewModel } from './workspaceModel';

vi.mock('./CookingAssistantPanel', () => ({
  CookingAssistantPanel: () => null,
}));

function makeRecipe(): Recipe {
  return {
    id: 'recipe-1',
    family_id: 'family-1',
    title: '番茄炒蛋',
    servings: 2,
    prep_minutes: 18,
    difficulty: 'easy',
    ingredient_items: [],
    steps: [{ id: 'step-1', title: '炒鸡蛋', text: '鸡蛋炒至七分熟。', key_points: [] }],
    tips: '',
    images: [],
    cook_logs: [],
    row_version: 1,
    created_at: '2026-07-01T00:00:00.000Z',
    updated_at: '2026-07-01T00:00:00.000Z',
  };
}

function makeCard(recipe = makeRecipe()): RecipeCardViewModel {
  return {
    recipe,
    availability: 'partial',
    availabilityLabel: '缺少食材',
    availabilityDetail: '',
    availabilityScore: 0.5,
    shortages: [],
    ingredientAvailability: [],
    ingredientPreview: [],
    hiddenIngredientCount: 0,
    linkedFood: null,
    mealUsageCount: 0,
    lastUsedAt: null,
    searchText: recipe.title,
    updatedAt: recipe.updated_at,
  };
}

function makeSession(): RecipeCookSessionState {
  return {
    currentStepIndex: 0,
    checkedIngredientIds: [],
    completedStepIds: [],
    timers: [],
    activeTimerId: 'timer-1',
    servings: '2',
    date: '2026-07-14',
    mealType: 'dinner',
    planItemId: null,
    adjustments: '',
    resultNote: '',
    rating: '',
    aiAssistantMessages: [],
  };
}

function makeProps(overrides: Partial<ComponentProps<typeof RecipeCookView>> = {}): ComponentProps<typeof RecipeCookView> {
  const recipe = makeRecipe();
  const timer = {
    id: 'timer-1',
    name: '正计时',
    seconds: 0,
    running: false,
    lastTickedAt: null,
    mode: 'countup' as const,
    durationSeconds: null,
    source: 'manual' as const,
    stepId: null,
  };
  return {
    activeCookCard: makeCard(recipe),
    cookSession: makeSession(),
    cookSteps: recipe.steps,
    currentCookStep: recipe.steps[0]!,
    currentStepSuggestedSeconds: null,
    cookTimerDisplaySeconds: 0,
    cookTimerDurationSeconds: null,
    cookTimerProgress: 0,
    cookProgressPercent: 33,
    wasCookSessionRestored: false,
    cookPreview: null,
    isCreatingShopping: false,
    isCookTimerCustomOpen: false,
    cookTimerJustStarted: false,
    cookTimerPicker: { minutes: 0, seconds: 0 },
    cookTimerMinuteWheelRef: { current: null },
    cookTimerSecondWheelRef: { current: null },
    setCookTimerPicker: vi.fn(),
    setIsCookTimerCustomOpen: vi.fn(),
    exitCookMode: vi.fn(),
    jumpToCookStep: vi.fn(),
    moveCookStep: vi.fn(),
    completeCurrentCookStepAndContinue: vi.fn(),
    resetActiveCookSession: vi.fn(),
    openCookFinishDialog: vi.fn(),
    openShoppingDialog: vi.fn(),
    confirmCustomCookTimer: vi.fn(),
    openCustomCookTimer: vi.fn(),
    selectCookTimerDuration: vi.fn(),
    resetCookTimer: vi.fn(),
    toggleCookTimer: vi.fn(),
    addCookTimerSeconds: vi.fn(),
    toggleCookIngredient: vi.fn(),
    timers: [timer],
    activeTimerId: timer.id,
    addTimer: vi.fn(),
    deleteTimer: vi.fn(),
    selectTimer: vi.fn(),
    toggleTimerById: vi.fn(),
    startTimerById: vi.fn(),
    pauseTimerById: vi.fn(),
    resetTimerById: vi.fn(),
    addTimerSecondsById: vi.fn(),
    setTimerById: vi.fn(),
    setCookAssistantMessages: vi.fn(),
    ...overrides,
  };
}

describe('RecipeCookView desktop status placement', () => {
  it('moves shortage and restored actions into the header while keeping mobile status in the side panel', async () => {
    const resetActiveCookSession = vi.fn();
    const openShoppingDialog = vi.fn();
    const props = makeProps({
      wasCookSessionRestored: true,
      cookPreview: {
        recipe_id: 'recipe-1',
        preview_items: [],
        shortages: [{
          ingredient_id: 'ingredient-pepper',
          ingredient_name: '青椒',
          required_quantity: 1,
          available_quantity: 0,
          missing_quantity: 1,
          unit: '个',
        }],
      },
      resetActiveCookSession,
      openShoppingDialog,
    });
    const view = render(<RecipeCookView {...props} />);
    const header = view.container.querySelector<HTMLElement>('.recipe-cook-header');
    const sidePanel = view.container.querySelector<HTMLElement>('.recipe-cook-side-panel');

    expect(header).not.toBeNull();
    expect(sidePanel).not.toBeNull();
    expect(header?.querySelector('.recipe-cook-header-status')).not.toBeNull();
    expect(within(header!).getByText('缺少 1 项食材')).toBeInTheDocument();
    expect(within(header!).getByText('已恢复进度')).toBeInTheDocument();
    expect(sidePanel?.querySelector('.recipe-cook-status-desktop')).toBeNull();
    expect(sidePanel?.querySelectorAll('.recipe-cook-status-mobile')).toHaveLength(0);
    expect(view.container.querySelector('.recipe-cook-mobile-nav')).toBeNull();
    expect(view.container.querySelectorAll('.recipe-cook-step-actions')).toHaveLength(1);

    await userEvent.click(within(header!).getByRole('button', { name: '去采购' }));
    expect(openShoppingDialog).toHaveBeenCalledWith(props.activeCookCard);

    await userEvent.click(within(header!).getByRole('button', { name: '重新开始' }));
    expect(resetActiveCookSession).not.toHaveBeenCalled();

    const confirmDialog = view.getByRole('dialog');
    expect(within(confirmDialog).getByText('重新开始这次烹饪？')).toBeInTheDocument();
    const cancelButtons = within(confirmDialog).getAllByRole('button', { name: '继续当前进度' });
    await userEvent.click(cancelButtons[cancelButtons.length - 1]!);
    expect(resetActiveCookSession).not.toHaveBeenCalled();

    await userEvent.click(within(header!).getByRole('button', { name: '重新开始' }));
    await userEvent.click(within(view.getByRole('dialog')).getByRole('button', { name: '重新开始' }));
    expect(resetActiveCookSession).toHaveBeenCalledTimes(1);
  });

  it('mounts only mobile status cards, 3 mobile tabs, and a single step-action bar on phone viewports', async () => {
    const recipe = {
      ...makeRecipe(),
      steps: [
        { id: 'step-1', title: '炒鸡蛋', text: '鸡蛋炒至七分熟。', key_points: ['大火快炒'] },
        { id: 'step-2', title: '炒番茄', text: '番茄炒出汁。', key_points: [] },
      ],
    };
    const exitCookMode = vi.fn();
    const openShoppingDialog = vi.fn();
    const resetActiveCookSession = vi.fn();
    const props = makeProps({
      isPhoneViewport: true,
      activeCookCard: makeCard(recipe),
      cookSteps: recipe.steps,
      currentCookStep: recipe.steps[0]!,
      exitCookMode,
      wasCookSessionRestored: true,
      cookPreview: {
        recipe_id: 'recipe-1',
        preview_items: [],
        shortages: [{
          ingredient_id: 'ingredient-pepper',
          ingredient_name: '青椒',
          required_quantity: 1,
          available_quantity: 0,
          missing_quantity: 1,
          unit: '个',
        }],
      },
      openShoppingDialog,
      resetActiveCookSession,
    });
    const view = render(<RecipeCookView {...props} />);

    expect(view.container.querySelector('main')).toBeNull();
    expect(view.container.querySelector('section.recipe-cook-page')).not.toBeNull();
    expect(view.container.querySelectorAll('.recipe-cook-header .recipe-cook-exit-btn')).toHaveLength(1);
    expect(view.getAllByRole('button', { name: /退出烹饪/ })).toHaveLength(1);
    expect(view.container.querySelector('.recipe-cook-header-status')).toBeNull();
    expect(view.container.querySelectorAll('.recipe-cook-status-mobile')).toHaveLength(2);
    expect(view.container.querySelectorAll('.recipe-cook-step-actions')).toHaveLength(1);

    const mobileTabs = view.container.querySelectorAll('.recipe-cook-mobile-tab');
    expect(mobileTabs).toHaveLength(3);
    expect(mobileTabs[2]?.textContent).toContain('全部步骤 (2)');

    await userEvent.click(mobileTabs[2]!);
    expect(view.container.querySelector('.recipe-cook-step-overview-list')).not.toBeNull();

    await userEvent.click(view.getByRole('button', { name: '去采购' }));
    expect(openShoppingDialog).toHaveBeenCalledWith(props.activeCookCard);
  });

  it('renders accessible numeric custom timer steppers and quick picks instead of a 120-button wheel', async () => {
    const setCookTimerPicker = vi.fn();
    const view = render(
      <RecipeCookView
        {...makeProps({
          isCookTimerCustomOpen: true,
          cookTimerPicker: { minutes: 3, seconds: 20 },
          setCookTimerPicker,
        })}
      />,
    );

    expect(view.container.querySelector('.recipe-cook-time-picker-wheel')).toBeNull();
    expect(view.getByLabelText('分钟')).toHaveValue(3);
    expect(view.getByLabelText('秒')).toHaveValue(20);
    expect(view.getByRole('button', { name: '增加 1 分钟' })).toBeInTheDocument();
    expect(view.getByRole('button', { name: '增加 10 秒' })).toBeInTheDocument();

    await userEvent.click(view.getByRole('button', { name: '8 分' }));
    expect(setCookTimerPicker).toHaveBeenCalledWith({ minutes: 8, seconds: 0 });
  });
});
