// @vitest-environment jsdom

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ComponentProps } from 'react';
import { describe, expect, it, vi } from 'vitest';
import type { Recipe } from '../../api/types';
import { RecipeCookView } from './RecipeCookView';
import type { RecipeCookSessionState } from './RecipeWorkspaceModel';
import type { RecipeCardViewModel } from './workspaceModel';

vi.mock('./CookingAssistantPanel', () => ({
  CookingAssistantPanel: (props: { dockMode?: string }) => (
    <div data-testid="mock-cooking-assistant" data-dock-mode={props.dockMode ?? 'floating'} />
  ),
}));

function makeRecipe(): Recipe {
  return {
    id: 'recipe-1',
    family_id: 'family-1',
    title: '番茄炒蛋',
    servings: 2,
    prep_minutes: 18,
    difficulty: 'easy',
    ingredient_items: [
      { id: 'ri-egg', ingredient_id: 'ing-egg', ingredient_name: '鸡蛋', quantity: 2, unit: '个', note: '' },
      { id: 'ri-tomato', ingredient_id: 'ing-tomato', ingredient_name: '番茄', quantity: 2, unit: '个', note: '' },
      { id: 'ri-pepper', ingredient_id: 'ingredient-pepper', ingredient_name: '青椒', quantity: 1, unit: '个', note: '' },
    ],
    steps: [
      {
        id: 'step-1',
        title: '炒鸡蛋',
        text: '鸡蛋打散下锅炒至七分熟盛出。',
        icon: 'pan',
        estimated_minutes: 3,
        tip: '油温六成热下锅更蓬松。',
        key_points: ['大火快炒'],
        step_ingredients: [{ ingredient_name: '鸡蛋', quantity: 2, unit: '个', note: '打散' }],
      },
      {
        id: 'step-2',
        title: '炒番茄出锅',
        text: '番茄炒出汁后倒回鸡蛋翻匀装盘。',
        icon: 'plate',
        estimated_minutes: 5,
        key_points: [],
        step_ingredients: [
          { ingredient_name: '番茄', quantity: 2, unit: '个', note: '切块' },
          { ingredient_name: '青椒', quantity: 1, unit: '个', note: '切丝' },
        ],
      },
    ],
    tips: '装盘前撒少许葱花增香。',
    images: [{ id: 'img-1', name: 'tomato-egg.jpg', url: '/uploads/tomato-egg.jpg', source: 'upload', alt: '番茄炒蛋', created_at: '2026-07-01T00:00:00.000Z' }],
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

function makeSession(overrides: Partial<RecipeCookSessionState> = {}): RecipeCookSessionState {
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
    ...overrides,
  };
}

function makeProps(overrides: Partial<ComponentProps<typeof RecipeCookView>> = {}): ComponentProps<typeof RecipeCookView> {
  const recipe = overrides.activeCookCard?.recipe ?? makeRecipe();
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
    currentStepSuggestedSeconds: 180,
    cookTimerDisplaySeconds: 0,
    cookTimerDurationSeconds: null,
    cookTimerProgress: 0,
    cookProgressPercent: 50,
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
    onUpdateServings: vi.fn(),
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

describe('RecipeCookView redesigned cooking workbench', () => {
  it('renders desktop compact status chips, shortage popover, reset confirm, servings stepper, quick-start timer, step ingredients, and docked assistant', async () => {
    const resetActiveCookSession = vi.fn();
    const openShoppingDialog = vi.fn();
    const onUpdateServings = vi.fn();
    const setTimerById = vi.fn();
    const startTimerById = vi.fn();
    const toggleCookIngredient = vi.fn();
    const props = makeProps({
      wasCookSessionRestored: true,
      cookPreview: {
        recipe_id: 'recipe-1',
        preview_items: [],
        shortages: [{
          recipe_ingredient_id: 'ri-pepper',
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
      onUpdateServings,
      setTimerById,
      startTimerById,
      toggleCookIngredient,
    });
    const view = render(<RecipeCookView {...props} />);
    const header = view.container.querySelector<HTMLElement>('.recipe-cook-header');
    const sidePanel = view.container.querySelector<HTMLElement>('.recipe-cook-side-panel');

    expect(header).not.toBeNull();
    expect(sidePanel).not.toBeNull();
    expect(header?.querySelector('.recipe-cook-header-status')).not.toBeNull();
    expect(view.container.querySelector('.recipe-cook-mobile-utility')).toBeNull();
    expect(view.container.querySelectorAll('.recipe-cook-step-actions')).toHaveLength(1);
    expect(view.getByTestId('mock-cooking-assistant')).toHaveAttribute('data-dock-mode', 'docked');

    // Shortage chip opens popover -> 去采购
    await userEvent.click(within(header!).getByRole('button', { name: /缺 1 项 · 去采购/ }));
    const popover = within(header!).getByRole('region', { name: '缺少食材清单' });
    expect(within(popover).getByText(/青椒/)).toBeInTheDocument();
    await userEvent.click(within(popover).getByRole('button', { name: '去采购' }));
    expect(openShoppingDialog).toHaveBeenCalledWith(props.activeCookCard);

    // Restored chip -> ConfirmDialog -> cancel / confirm reset
    await userEvent.click(within(header!).getByRole('button', { name: /已恢复 · 重新开始/ }));
    expect(resetActiveCookSession).not.toHaveBeenCalled();
    const confirmDialog = view.getByRole('dialog');
    expect(within(confirmDialog).getByText('重新开始这次烹饪？')).toBeInTheDocument();
    const cancelButtons = within(confirmDialog).getAllByRole('button', { name: '继续当前进度' });
    await userEvent.click(cancelButtons[cancelButtons.length - 1]!);
    expect(resetActiveCookSession).not.toHaveBeenCalled();

    await userEvent.click(within(header!).getByRole('button', { name: /已恢复 · 重新开始/ }));
    await userEvent.click(within(view.getByRole('dialog')).getByRole('button', { name: '重新开始' }));
    expect(resetActiveCookSession).toHaveBeenCalledTimes(1);

    // Step-level structured ingredients chip syncs check-off with checklist
    const stepChip = view.container.querySelector<HTMLButtonElement>('.recipe-cook-step-ing-chip');
    expect(stepChip?.textContent).toContain('鸡蛋');
    expect(stepChip?.textContent).toContain('打散');
    await userEvent.click(stepChip!);
    expect(toggleCookIngredient).toHaveBeenCalledWith('ri-egg');

    // Current-step ingredient is prioritized at the top of the right-hand checklist with "本步" pill
    const checklistRows = sidePanel!.querySelectorAll<HTMLButtonElement>('.recipe-cook-ing-row');
    expect(checklistRows[0]?.textContent).toContain('鸡蛋');
    expect(checklistRows[0]?.textContent).toContain('本步');

    // Servings stepper triggers live servings adjustment
    await userEvent.click(within(sidePanel!).getByRole('button', { name: '增加份量' }));
    expect(onUpdateServings).toHaveBeenCalledWith(3);

    // One-click step quick-start timer starts active timer with the step estimated_minutes
    await userEvent.click(view.getByRole('button', { name: /预计 3 分钟 · 开始计时/ }));
    expect(setTimerById).toHaveBeenCalledWith('timer-1', 180, '炒鸡蛋');

    // Clicking dish cover thumbnail opens Lightbox modal
    await userEvent.click(within(header!).getByRole('button', { name: '查看番茄炒蛋成品参考图' }));
    const lightbox = view.getByRole('dialog');
    expect(within(lightbox).getByText('番茄炒蛋 · 成品参考图')).toBeInTheDocument();
    expect(within(lightbox).getByText('装盘前撒少许葱花增香。')).toBeInTheDocument();
  });

  it('shows finished dish reference card on the final step and opens the Lightbox', async () => {
    const recipe = makeRecipe();
    const view = render(
      <RecipeCookView
        {...makeProps({
          activeCookCard: makeCard(recipe),
          cookSession: makeSession({ currentStepIndex: 1 }),
          cookSteps: recipe.steps,
          currentCookStep: recipe.steps[1]!,
        })}
      />,
    );

    const dishRefButton = view.getByRole('button', { name: /成品出锅参考/ });
    expect(dishRefButton).toBeInTheDocument();
    await userEvent.click(dishRefButton);
    expect(within(view.getByRole('dialog')).getByText('番茄炒蛋 · 成品参考图')).toBeInTheDocument();
  });

  it('renders mobile stove-stand header, 4-pill utility bar, and standard WorkspaceModal bottom sheets on phone viewports', async () => {
    const openShoppingDialog = vi.fn();
    const jumpToCookStep = vi.fn();
    const onUpdateServings = vi.fn();
    const props = makeProps({
      isPhoneViewport: true,
      wasCookSessionRestored: true,
      cookPreview: {
        recipe_id: 'recipe-1',
        preview_items: [],
        shortages: [{
          recipe_ingredient_id: 'ri-pepper',
          ingredient_id: 'ingredient-pepper',
          ingredient_name: '青椒',
          required_quantity: 1,
          available_quantity: 0,
          missing_quantity: 1,
          unit: '个',
        }],
      },
      openShoppingDialog,
      jumpToCookStep,
      onUpdateServings,
    });
    const view = render(<RecipeCookView {...props} />);

    expect(view.container.querySelector('main')).toBeNull();
    expect(view.container.querySelector('section.recipe-cook-page.is-phone')).not.toBeNull();
    expect(view.container.querySelector('.recipe-cook-header-status')).toBeNull();
    expect(view.container.querySelector('.recipe-cook-side-panel')).toBeNull();
    expect(view.getByRole('button', { name: '问小灶' })).toBeInTheDocument();
    expect(view.container.querySelectorAll('.recipe-cook-step-actions')).toHaveLength(1);

    const toolbar = view.getByRole('toolbar', { name: '做菜快捷工具' });
    const pills = within(toolbar).getAllByRole('button');
    expect(pills).toHaveLength(4);
    expect(pills[1]?.textContent).toContain('用料 0/3');
    expect(pills[2]?.textContent).toContain('步骤 1/2');
    expect(pills[3]?.textContent).toContain('缺1');

    // Open Ingredients sheet (standard WorkspaceModal with unified OverlayCloseButton + servings stepper)
    await userEvent.click(pills[1]!);
    let dialog = view.getByRole('dialog');
    expect(within(dialog).getByText('用料清单 (0/3)')).toBeInTheDocument();
    const closeBtn = within(dialog).getByRole('button', { name: '关闭弹窗' });
    expect(closeBtn).toHaveClass('ui-overlay-close-btn');
    expect(closeBtn.querySelector('.ui-overlay-close-cap svg')).not.toBeNull();
    await userEvent.click(within(dialog).getByRole('button', { name: '增加份量' }));
    expect(onUpdateServings).toHaveBeenCalledWith(3);
    await userEvent.click(closeBtn);

    // Open Steps sheet and jump to step 2
    await userEvent.click(pills[2]!);
    dialog = view.getByRole('dialog');
    await userEvent.click(within(dialog).getByRole('button', { name: /炒番茄出锅/ }));
    expect(jumpToCookStep).toHaveBeenCalledWith(1);

    // Open Shortages sheet -> 去采购
    await userEvent.click(pills[3]!);
    dialog = view.getByRole('dialog');
    expect(within(dialog).getByText('缺少 1 项食材')).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole('button', { name: '去采购' }));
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

  it('uses quickToggleStepTimer without clobbering parallel timers, excludes static free step items from checkable count, and steps fractional servings cleanly', async () => {
    const quickToggleStepTimer = vi.fn();
    const onUpdateServings = vi.fn();
    const recipe = makeRecipe();
    recipe.steps[0]!.step_ingredients = [
      { ingredient_name: '鸡蛋', quantity: 2, unit: '个', note: '打散' },
      { ingredient_name: '清水', quantity: 20, unit: 'ml', note: '防粘' },
    ];
    const view = render(
      <RecipeCookView
        {...makeProps({
          activeCookCard: makeCard(recipe),
          cookSteps: recipe.steps,
          currentCookStep: recipe.steps[0]!,
          cookSession: makeSession({ servings: '1.5', checkedIngredientIds: ['ri-egg'] }),
          quickToggleStepTimer,
          onUpdateServings,
          timers: [
            {
              id: 'timer-manual',
              name: '煮汤',
              seconds: 40,
              running: true,
              lastTickedAt: Date.now(),
              mode: 'countdown',
              durationSeconds: 600,
              source: 'manual',
              stepId: null,
            },
            {
              id: 'timer-step-1',
              name: '炒鸡蛋',
              seconds: 60,
              running: false,
              lastTickedAt: null,
              mode: 'countdown',
              durationSeconds: 180,
              source: 'step',
              stepId: 'step-1',
            },
          ],
          activeTimerId: 'timer-manual',
        })}
      />,
    );

    // Checkable denominator counts only linked recipe ingredients (1/1 已备好), and free item renders as static span
    expect(view.getByText('本步用到（1/1 已备好）')).toBeInTheDocument();
    const staticFreeChip = view.container.querySelector('.recipe-cook-step-ing-chip.is-static');
    expect(staticFreeChip?.tagName).toBe('SPAN');
    expect(staticFreeChip?.textContent).toContain('清水');

    // Quick-start timer sees step-1 paused mid-way even though timer-manual is active, and calls quickToggleStepTimer
    const resumeBtn = view.getByRole('button', { name: /继续计时 · 剩 02:00/ });
    await userEvent.click(resumeBtn);
    expect(quickToggleStepTimer).toHaveBeenCalledWith('step-1', 180, '炒鸡蛋');

    // Fractional servings 1.5 + 1 -> 2 (not skipping to 3)
    await userEvent.click(view.getByRole('button', { name: '增加份量' }));
    expect(onUpdateServings).toHaveBeenCalledWith(2);
  });

  it('resets stage scroll position back to top when switching steps', () => {
    const props = makeProps({
      isPhoneViewport: true,
      cookSession: makeSession({ currentStepIndex: 0 }),
    });
    const view = render(<RecipeCookView {...props} />);
    const scroller = view.container.querySelector('.recipe-cook-stage-scroll') as HTMLDivElement;
    expect(scroller).not.toBeNull();
    scroller.scrollTop = 180;
    expect(scroller.scrollTop).toBe(180);

    view.rerender(
      <RecipeCookView
        {...makeProps({
          isPhoneViewport: true,
          cookSession: makeSession({ currentStepIndex: 1 }),
        })}
      />,
    );

    expect(scroller.scrollTop).toBe(0);
  });

  it('auto-splits long legacy steps with substep checkboxes, inline timer pills, raw-text toggle, and step photo lightbox', async () => {
    const toggleCookSubstep = vi.fn();
    const startInlineStepTimer = vi.fn();
    const longStepText =
      '向带水的肉片中加入半茶勺盐和半茶勺食用小苏打，上手抓拌1分多钟，借助盐的渗透压让肉片把残余水分完全吃透，直至肉片起胶发黏、摸起来滑溜溜的。接着打入1个鸡蛋清，朝同一个方向不停搅拌1~2分钟，搅至蛋清被肉完全吸收、搅拌时有明显阻力（盆中出现少许白沫属正常现象，不用管）。最后加入1勺土豆淀粉（饭店常说的生粉），先上手抓匀备用。';
    const recipe = makeRecipe();
    recipe.steps[0] = {
      ...recipe.steps[0]!,
      text: longStepText,
      step_images: [
        {
          media_id: 'photo-step-1',
          caption: '抓至肉片起胶发黏状态',
          image: {
            id: 'photo-step-1',
            name: 'step1.webp',
            url: '/media/step1.webp',
            source: 'upload',
            alt: '肉片起胶',
            created_at: '2026-12-14T00:00:00Z',
          },
        },
      ],
    };

    const view = render(
      <RecipeCookView
        {...makeProps({
          activeCookCard: makeCard(recipe),
          cookSteps: recipe.steps,
          currentCookStep: recipe.steps[0]!,
          cookSession: makeSession({ currentStepIndex: 0, checkedSubstepKeys: { 'step-1': [0] } }),
          toggleCookSubstep,
          startInlineStepTimer,
        })}
      />,
    );

    // Auto-split bar & extracted note
    expect(view.getByText(/已自动拆成 3 小步/)).toBeInTheDocument();
    expect(view.getByText('盆中出现少许白沫属正常现象，不用管')).toBeInTheDocument();

    // First substep is checked from session, second substep can be toggled
    const secondCheck = view.getByRole('checkbox', { name: '标记第 2 小步完成' });
    await userEvent.click(secondCheck);
    expect(toggleCookSubstep).toHaveBeenCalledWith('step-1', 1);

    // Inline duration chip triggers timer with parsed seconds
    const timerChip = view.getByRole('button', { name: '开始 1~2分钟 倒计时' });
    await userEvent.click(timerChip);
    expect(startInlineStepTimer).toHaveBeenCalledWith(120, expect.stringContaining('1~2分钟'));

    // Toggle raw text view and back
    await userEvent.click(view.getByRole('button', { name: '查看原文' }));
    expect(view.getByRole('button', { name: '恢复分步阅读' })).toBeInTheDocument();

    // Step reference image opens accessible lightbox, keeps focus across timer ticks, and closes on Escape
    recipe.steps[0] = {
      ...recipe.steps[0]!,
      step_images: [
        ...recipe.steps[0]!.step_images!,
        {
          media_id: 'photo-step-2',
          caption: '第二张参考图',
          image: {
            id: 'photo-step-2',
            name: 'step2.webp',
            url: '/media/step2.webp',
            source: 'upload',
            alt: '蛋清吸收',
            created_at: '2026-12-14T00:00:00Z',
          },
        },
      ],
    };
    const nextProps = makeProps({
      activeCookCard: makeCard(recipe),
      cookSteps: recipe.steps,
      currentCookStep: recipe.steps[0]!,
      cookSession: makeSession({ currentStepIndex: 0, checkedSubstepKeys: { 'step-1': [0] } }),
      toggleCookSubstep,
      startInlineStepTimer,
    });
    view.rerender(<RecipeCookView {...nextProps} />);

    const photoButton = view.getByRole('button', { name: /放大查看参考图：抓至肉片起胶发黏状态/ });
    await userEvent.click(photoButton);
    const dialog = screen.getByRole('dialog', { name: /步骤参考图/ });
    expect(dialog).toBeInTheDocument();
    expect(dialog.closest('.workspace-overlay-root')).not.toBeNull();

    const nextPhotoButton = within(dialog).getByRole('button', { name: '下一张参考图' });
    await userEvent.click(nextPhotoButton);
    expect(within(dialog).getByText('2 / 2')).toBeInTheDocument();
    expect(document.activeElement).toBe(nextPhotoButton);

    // Simulate 1-second timer tick rerendering RecipeCookView: focus must stay on nextPhotoButton
    view.rerender(
      <RecipeCookView
        {...nextProps}
        timers={[{ ...nextProps.timers[0]!, seconds: 1, running: true }]}
      />,
    );
    expect(document.activeElement).toBe(nextPhotoButton);

    await userEvent.keyboard('{Escape}');
    expect(screen.queryByRole('dialog', { name: /步骤参考图/ })).not.toBeInTheDocument();
  });

  it('wires horizontal scroll-fade and active-step scrollIntoView onto the desktop/tablet step rail', () => {
    const scrollIntoView = vi.fn();
    const originalScrollIntoView = Element.prototype.scrollIntoView;
    Object.defineProperty(Element.prototype, 'scrollIntoView', {
      configurable: true,
      value: scrollIntoView,
    });
    try {
      const props = makeProps({ isPhoneViewport: false });
      const view = render(<RecipeCookView {...props} />);
      const rail = view.container.querySelector<HTMLElement>('.recipe-cook-step-rail');
      expect(rail).not.toBeNull();
      expect(rail).toHaveClass('ui-scroll-fade-strip');
      expect(rail).toHaveAttribute('data-fade-left', 'false');
      expect(rail).toHaveAttribute('data-fade-right', 'false');
      expect(scrollIntoView).toHaveBeenCalled();
    } finally {
      Object.defineProperty(Element.prototype, 'scrollIntoView', {
        configurable: true,
        value: originalScrollIntoView,
      });
    }
  });
});
