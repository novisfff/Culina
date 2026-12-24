import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type Ref,
  type SetStateAction,
} from 'react';
import type { Ingredient, MediaAsset } from '../../api/types/food';
import type { CookRecipePreviewResponse, CookRecipeShortage, RecipeStep } from '../../api/types/recipe';
import { resolveAssetUrl } from '../../lib/assets';
import { useScreenWakeLock } from '../../hooks/useScreenWakeLock';
import { useVoicePlayback } from '../../hooks/useVoicePlayback';
import {
  CookingVoiceMobileHeaderButton,
  CookingVoiceMobileThumbBar,
  CookingVoiceStatusPill,
} from '../../features/cooking-voice/CookingVoiceStatusPill';
import {
  useCookingVoiceControl,
  type CookingVoiceAssistantBridge,
} from '../../features/cooking-voice/useCookingVoiceControl';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { DashboardIcon } from '../../app/shellIcons';
import { ActionButton, ConfirmDialog, WorkspaceModal, WorkspaceOverlayFrame, useHorizontalScrollFade } from '../ui-kit';
import { CookingAssistantPanel } from './CookingAssistantPanel';
import { RecipeStepActionIllustration, resolveCookStepActionMeta } from './RecipeStepActionIllustration';
import { RecipeStepImageGallery } from './RecipeStepImageGallery';
import { RecipeStepRichContent } from './RecipeStepRichContent';
import { RecipeUiIcon } from './RecipeWorkspaceCards';
import {
  formatCookQuantity,
  formatCookShortageSummary,
  formatCookTimer,
  getRecipeStepSummary,
  getRecipeStepTitle,
  type CookTimerState,
  type RecipeCookAssistantMessage,
  type RecipeCookSessionState,
} from './RecipeWorkspaceModel';
import { resolveCookStepIngredients } from './cookStepIngredients';
import { DIFFICULTY_LABELS, type RecipeCardViewModel } from './workspaceModel';
import type { RecipeCookExitTarget } from './useRecipeCookState';

type CookTimerPickerState = {
  minutes: number;
  seconds: number;
};

type MobileCookSheetKind = null | 'timer' | 'ingredients' | 'steps' | 'shortages';

const COMPACT_TIMER_PRESETS: Array<{ label: string; seconds: number | null | 'custom' }> = [
  { label: '正计时', seconds: null },
  { label: '1分', seconds: 60 },
  { label: '3分', seconds: 180 },
  { label: '5分', seconds: 300 },
  { label: '10分', seconds: 600 },
  { label: '自定义', seconds: 'custom' },
];

type RecipeCookViewProps = {
  isPhoneViewport?: boolean;
  activeCookCard: RecipeCardViewModel;
  ingredients?: Ingredient[];
  foodCover?: MediaAsset | null;
  cookSession: RecipeCookSessionState;
  cookSteps: RecipeStep[];
  currentCookStep: RecipeStep | null;
  currentStepSuggestedSeconds: number | null;
  cookTimerDisplaySeconds: number;
  cookTimerDurationSeconds: number | null;
  cookTimerProgress: number;
  cookProgressPercent: number;
  wasCookSessionRestored: boolean;
  cookPreview: CookRecipePreviewResponse | null;
  isCreatingShopping?: boolean;
  isCookTimerCustomOpen: boolean;
  cookTimerJustStarted: boolean;
  cookTimerPicker: CookTimerPickerState;
  cookTimerMinuteWheelRef?: Ref<HTMLDivElement>;
  cookTimerSecondWheelRef?: Ref<HTMLDivElement>;
  setCookTimerPicker: Dispatch<SetStateAction<CookTimerPickerState>>;
  setIsCookTimerCustomOpen: Dispatch<SetStateAction<boolean>>;
  exitCookMode: (target?: RecipeCookExitTarget) => void;
  cookBackLabel?: string;
  cookBackTarget?: RecipeCookExitTarget;
  cookExitTarget?: RecipeCookExitTarget;
  jumpToCookStep: (index: number) => void;
  moveCookStep: (delta: number) => void;
  completeCurrentCookStepAndContinue: () => void;
  resetActiveCookSession: () => void;
  openCookFinishDialog: () => void;
  openShoppingDialog: (card: RecipeCardViewModel) => void;
  onUpdateServings?: (nextServings: number) => void;
  confirmCustomCookTimer: () => void;
  openCustomCookTimer: () => void;
  selectCookTimerDuration: (seconds: number | null) => void;
  resetCookTimer: () => void;
  toggleCookTimer: () => void;
  addCookTimerSeconds: (seconds: number) => void;
  toggleCookIngredient: (itemId: string) => void;
  toggleCookSubstep?: (stepKey: string, substepIndex: number) => void;
  startInlineStepTimer?: (durationSeconds: number, label: string) => void;
  timers: CookTimerState[];
  activeTimerId: string;
  addTimer: (mode: 'countup' | 'countdown', durationSeconds: number | null, name?: string) => void;
  deleteTimer: (id: string) => void;
  selectTimer: (id: string) => void;
  toggleTimerById: (id: string) => void;
  startTimerById: (id?: string) => void;
  pauseTimerById: (id?: string) => void;
  resetTimerById: (id?: string) => void;
  addTimerSecondsById: (id: string | undefined, seconds: number) => void;
  setTimerById: (id: string | undefined, seconds: number, name?: string) => void;
  quickToggleStepTimer?: (stepId: string, durationSeconds: number, stepTitle: string) => void;
  setCookAssistantMessages: (messages: RecipeCookAssistantMessage[]) => void;
  ttsAvailable?: boolean;
  sttAvailable?: boolean;
};

export function RecipeCookView({
  isPhoneViewport = false,
  activeCookCard,
  ingredients = [],
  foodCover = null,
  cookSession,
  cookSteps,
  currentCookStep,
  currentStepSuggestedSeconds,
  cookTimerDisplaySeconds,
  cookTimerDurationSeconds,
  cookTimerProgress,
  cookProgressPercent,
  wasCookSessionRestored,
  cookPreview,
  isCreatingShopping,
  isCookTimerCustomOpen,
  cookTimerJustStarted,
  cookTimerPicker,
  setCookTimerPicker,
  setIsCookTimerCustomOpen,
  exitCookMode,
  cookBackLabel = '退出烹饪',
  cookBackTarget = 'detail',
  jumpToCookStep,
  moveCookStep,
  completeCurrentCookStepAndContinue,
  resetActiveCookSession,
  openCookFinishDialog,
  openShoppingDialog,
  onUpdateServings,
  confirmCustomCookTimer,
  openCustomCookTimer,
  selectCookTimerDuration,
  resetCookTimer,
  toggleCookTimer,
  addCookTimerSeconds,
  toggleCookIngredient,
  toggleCookSubstep,
  startInlineStepTimer,
  timers,
  activeTimerId,
  addTimer,
  deleteTimer,
  selectTimer,
  startTimerById,
  pauseTimerById,
  resetTimerById,
  addTimerSecondsById,
  setTimerById,
  quickToggleStepTimer,
  setCookAssistantMessages,
  ttsAvailable = true,
  sttAvailable = true,
}: RecipeCookViewProps) {
  const cookPageRef = useRef<HTMLElement | null>(null);
  const stageScrollRef = useRef<HTMLDivElement | null>(null);
  const stepRailRef = useRef<HTMLDivElement | null>(null);
  const shortageAnchorRef = useRef<HTMLDivElement | null>(null);
  const shortageTriggerRef = useRef<HTMLButtonElement | null>(null);
  const [activeSidebarTab, setActiveSidebarTab] = useState<'ingredients' | 'steps'>('ingredients');
  const [deletingTimerId, setDeletingTimerId] = useState<string | null>(null);
  const [mobileSheet, setMobileSheet] = useState<MobileCookSheetKind>(null);
  const [shortagePopoverOpen, setShortagePopoverOpen] = useState(false);
  const [dishLightboxOpen, setDishLightboxOpen] = useState(false);
  const [pendingExitTarget, setPendingExitTarget] = useState<RecipeCookExitTarget | null>(null);
  const [confirmingReset, setConfirmingReset] = useState(false);
  const [mobileAiOpenSignal, setMobileAiOpenSignal] = useState(0);
  const [isAssistantSending, setIsAssistantSending] = useState(false);
  const [isAssistantOpen, setIsAssistantOpen] = useState(false);
  const [rawTextModeByStepKey, setRawTextModeByStepKey] = useState<Record<string, boolean>>({});
  const [localCheckedSubsteps, setLocalCheckedSubsteps] = useState<Record<string, number[]>>({});

  const wakeLock = useScreenWakeLock(true);
  const sharedPlayback = useVoicePlayback({ available: ttsAvailable });
  const stepRailFade = useHorizontalScrollFade(
    stepRailRef,
    isPhoneViewport ? 'phone' : `${cookSteps.length}:${cookSession.currentStepIndex}`,
  );
  const assistantBridgeRef = useRef<CookingVoiceAssistantBridge | null>(null);
  const disableVoiceRef = useRef<() => void>(() => undefined);
  const xiaozaoAvatarSrc = resolveAssetUrl('/assets/ai-tab-chef-bot-active.webp') ?? '/assets/ai-tab-chef-bot-active.webp';

  const activeMobileTab: 'step' | 'ingredients' = mobileSheet === 'ingredients' || mobileSheet === 'steps' ? 'ingredients' : 'step';

  const baseServings = activeCookCard.recipe.servings > 0 ? activeCookCard.recipe.servings : 1;
  const currentServings = useMemo(() => {
    const parsed = Number(cookSession.servings);
    return Number.isFinite(parsed) && parsed > 0 ? parsed : baseServings;
  }, [baseServings, cookSession.servings]);
  const servingsScale = currentServings / baseServings;

  const dishCoverAsset = activeCookCard.recipe.images[0] ?? foodCover ?? activeCookCard.linkedFood?.images?.[0] ?? null;
  const dishCoverUrl = dishCoverAsset ? resolveAssetUrl(dishCoverAsset.url) : '';

  const ingredientById = useMemo(() => {
    const map = new Map<string, Ingredient>();
    for (const item of ingredients) {
      map.set(item.id, item);
    }
    return map;
  }, [ingredients]);

  const nonTrackedIngredientIds = useMemo(() => {
    const ids = new Set<string>();
    for (const item of ingredients) {
      if (item.quantity_tracking_mode === 'not_track_quantity') {
        ids.add(item.id);
      }
    }
    return ids;
  }, [ingredients]);

  const activeShortages = useMemo<CookRecipeShortage[]>(() => {
    if (cookPreview?.shortages) return cookPreview.shortages;
    return (activeCookCard.shortages ?? [])
      .map((item) => {
        if (item.shortageType === 'presence') {
          return {
            recipe_ingredient_id: item.recipeIngredientId ?? null,
            ingredient_id: item.ingredientId ?? null,
            ingredient_name: item.ingredientName,
            required_quantity: item.requiredQuantity,
            available_quantity: item.availableQuantity,
            missing_quantity: item.missingQuantity,
            unit: item.unit,
            shortage_type: item.shortageType,
          };
        }
        const requiredQuantity = Number((item.requiredQuantity * servingsScale).toFixed(4));
        const missingQuantity = Math.max(0, Number((requiredQuantity - item.availableQuantity).toFixed(4)));
        return {
          recipe_ingredient_id: item.recipeIngredientId ?? null,
          ingredient_id: item.ingredientId ?? null,
          ingredient_name: item.ingredientName,
          required_quantity: requiredQuantity,
          available_quantity: item.availableQuantity,
          missing_quantity: missingQuantity,
          unit: item.unit,
          shortage_type: item.shortageType,
        };
      })
      .filter((item) => item.shortage_type === 'presence' || item.missing_quantity > 0);
  }, [activeCookCard.shortages, cookPreview?.shortages, servingsScale]);

  const currentStepIngredients = useMemo(
    () =>
      resolveCookStepIngredients({
        step: currentCookStep,
        recipeIngredients: activeCookCard.recipe.ingredient_items,
        servingsScale,
        shortages: activeShortages,
        nonTrackedIngredientIds,
      }),
    [activeCookCard.recipe.ingredient_items, activeShortages, currentCookStep, nonTrackedIngredientIds, servingsScale],
  );

  const currentStepIngredientIds = useMemo(
    () => new Set(currentStepIngredients.map((entry) => entry.recipeIngredientId).filter((id): id is string => Boolean(id))),
    [currentStepIngredients],
  );

  const orderedChecklistIngredients = useMemo(() => {
    const items = activeCookCard.recipe.ingredient_items;
    if (currentStepIngredientIds.size === 0) return items;
    return [...items].sort((a, b) => {
      const aInStep = currentStepIngredientIds.has(a.id) ? 0 : 1;
      const bInStep = currentStepIngredientIds.has(b.id) ? 0 : 1;
      return aInStep - bInStep;
    });
  }, [activeCookCard.recipe.ingredient_items, currentStepIngredientIds]);

  const previewShortageByRecipeItemId = useMemo(() => {
    const map = new Map<string, (typeof activeShortages)[number]>();
    for (const shortage of activeShortages) {
      if (shortage.recipe_ingredient_id) {
        map.set(shortage.recipe_ingredient_id, shortage);
      }
    }
    return map;
  }, [activeShortages]);

  const previewShortageByIngredientId = useMemo(() => {
    const map = new Map<string, (typeof activeShortages)[number]>();
    for (const shortage of activeShortages) {
      if (shortage.ingredient_id) {
        map.set(shortage.ingredient_id, shortage);
      }
    }
    return map;
  }, [activeShortages]);

  useLayoutEffect(() => {
    const page = cookPageRef.current;
    if (!page) return undefined;

    let frameId: number | null = null;
    const timeoutIds: number[] = [];
    const visualViewport = window.visualViewport ?? null;

    const syncAssistantTopClearance = () => {
      if (frameId !== null) {
        window.cancelAnimationFrame(frameId);
      }
      frameId = window.requestAnimationFrame(() => {
        frameId = null;
        const header = page.querySelector<HTMLElement>('.recipe-cook-header');
        const mobileNav = page.querySelector<HTMLElement>('.recipe-cook-mobile-utility');
        const chromeBottom = Math.max(
          header?.getBoundingClientRect().bottom ?? 0,
          mobileNav?.getBoundingClientRect().bottom ?? 0,
        );
        const safeTop = Math.max(108, Math.ceil(chromeBottom + 8));
        page.style.setProperty('--recipe-cook-ai-safe-top', `${safeTop}px`);
      });
    };

    const syncAfterViewportTransition = () => {
      syncAssistantTopClearance();
      timeoutIds.push(window.setTimeout(syncAssistantTopClearance, 80));
      timeoutIds.push(window.setTimeout(syncAssistantTopClearance, 260));
    };

    syncAfterViewportTransition();
    window.addEventListener('resize', syncAssistantTopClearance);
    window.addEventListener('orientationchange', syncAfterViewportTransition);
    document.addEventListener('focusin', syncAfterViewportTransition, true);
    document.addEventListener('focusout', syncAfterViewportTransition, true);
    visualViewport?.addEventListener('resize', syncAssistantTopClearance);
    visualViewport?.addEventListener('scroll', syncAssistantTopClearance);

    const resizeObserver = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(syncAssistantTopClearance);
    resizeObserver?.observe(page);
    const header = page.querySelector<HTMLElement>('.recipe-cook-header');
    const mobileNav = page.querySelector<HTMLElement>('.recipe-cook-mobile-utility');
    if (header) resizeObserver?.observe(header);
    if (mobileNav) resizeObserver?.observe(mobileNav);

    return () => {
      if (frameId !== null) {
        window.cancelAnimationFrame(frameId);
      }
      timeoutIds.forEach((timeoutId) => window.clearTimeout(timeoutId));
      resizeObserver?.disconnect();
      window.removeEventListener('resize', syncAssistantTopClearance);
      window.removeEventListener('orientationchange', syncAfterViewportTransition);
      document.removeEventListener('focusin', syncAfterViewportTransition, true);
      document.removeEventListener('focusout', syncAfterViewportTransition, true);
      visualViewport?.removeEventListener('resize', syncAssistantTopClearance);
      visualViewport?.removeEventListener('scroll', syncAssistantTopClearance);
      page.style.removeProperty('--recipe-cook-ai-safe-top');
    };
  }, [isPhoneViewport]);

  // Close mobile utility sheet, reset step stage scroll, and keep active step pill visible on navigation
  useEffect(() => {
    setMobileSheet(null);
    if (stageScrollRef.current) {
      stageScrollRef.current.scrollTop = 0;
    }
    if (!isPhoneViewport && stepRailRef.current) {
      const activeNode = stepRailRef.current.querySelector<HTMLElement>('.recipe-cook-step-node.current');
      if (activeNode && typeof activeNode.scrollIntoView === 'function') {
        const reducedMotion =
          typeof window !== 'undefined' &&
          typeof window.matchMedia === 'function' &&
          window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        activeNode.scrollIntoView({
          behavior: reducedMotion ? 'auto' : 'smooth',
          inline: 'nearest',
          block: 'nearest',
        });
      }
    }
  }, [cookSession.currentStepIndex, isPhoneViewport]);

  // Close shortage popover on outside click / Escape
  useEffect(() => {
    if (!shortagePopoverOpen) return undefined;
    const handlePointerDown = (event: PointerEvent) => {
      if (!shortageAnchorRef.current?.contains(event.target as Node)) {
        setShortagePopoverOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setShortagePopoverOpen(false);
        shortageTriggerRef.current?.focus();
      }
    };
    document.addEventListener('pointerdown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [shortagePopoverOpen]);

  // Desktop arrow-key step navigation when not typing in an input or inside any modal/popover/control
  useEffect(() => {
    if (isPhoneViewport) return undefined;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
      if (
        dishLightboxOpen ||
        confirmingReset ||
        pendingExitTarget ||
        deletingTimerId ||
        shortagePopoverOpen ||
        isAssistantOpen
      ) {
        return;
      }
      if (document.querySelector('[aria-modal="true"]')) return;
      const target = event.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'TEXTAREA' ||
          target.tagName === 'SELECT' ||
          target.isContentEditable ||
          Boolean(target.closest('[role="tab"], [role="slider"], [role="spinbutton"]')))
      ) {
        return;
      }
      if (event.key === 'ArrowRight' && cookSession.currentStepIndex < cookSteps.length - 1) {
        moveCookStep(1);
      } else if (event.key === 'ArrowLeft' && cookSession.currentStepIndex > 0) {
        moveCookStep(-1);
      }
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [
    confirmingReset,
    cookSession.currentStepIndex,
    cookSteps.length,
    deletingTimerId,
    dishLightboxOpen,
    isAssistantOpen,
    isPhoneViewport,
    moveCookStep,
    pendingExitTarget,
    shortagePopoverOpen,
  ]);

  const activeTimer = timers.find((t) => t.id === activeTimerId) ?? timers[0] ?? null;
  const isFinished = Boolean(
    activeTimer &&
      activeTimer.mode === 'countdown' &&
      activeTimer.durationSeconds &&
      activeTimer.seconds >= activeTimer.durationSeconds,
  );
  const runningTimers = timers.filter((t) => t.running);

  const currentStepTitle = getRecipeStepTitle(currentCookStep ?? {}, cookSession.currentStepIndex);
  const currentStepMeta = resolveCookStepActionMeta(currentCookStep?.icon);
  const isCurrentStepDone = Boolean(currentCookStep && cookSession.completedStepIds.includes(currentCookStep.id));
  const isLastStep = cookSession.currentStepIndex >= cookSteps.length - 1;
  const nextStep = !isLastStep ? cookSteps[cookSession.currentStepIndex + 1] ?? null : null;

  const currentStepTargetSeconds =
    currentStepSuggestedSeconds && currentStepSuggestedSeconds > 0
      ? currentStepSuggestedSeconds
      : currentCookStep?.estimated_minutes && currentCookStep.estimated_minutes > 0
        ? Math.round(currentCookStep.estimated_minutes * 60)
        : null;

  const currentStepTimer = useMemo(() => {
    if (!currentCookStep || !currentStepTargetSeconds) return null;
    return (
      timers.find(
        (timer) =>
          timer.stepId === currentCookStep.id ||
          (timer.source === 'step' && timer.name === currentStepTitle && timer.durationSeconds === currentStepTargetSeconds),
      ) ?? null
    );
  }, [currentCookStep, currentStepTargetSeconds, currentStepTitle, timers]);

  const isCurrentStepTimerRunning = Boolean(currentStepTimer?.running);
  const currentStepTimerRemaining = useMemo(() => {
    if (!currentStepTimer) return currentStepTargetSeconds ?? 0;
    if (currentStepTimer.mode === 'countdown') {
      return Math.max((currentStepTimer.durationSeconds ?? 0) - currentStepTimer.seconds, 0);
    }
    return currentStepTimer.seconds;
  }, [currentStepTargetSeconds, currentStepTimer]);
  const isCurrentStepTimerPausedMidway = Boolean(
    currentStepTimer &&
      !currentStepTimer.running &&
      currentStepTimer.mode === 'countdown' &&
      currentStepTimer.seconds > 0 &&
      currentStepTimer.durationSeconds &&
      currentStepTimer.seconds < currentStepTimer.durationSeconds,
  );

  const currentStepKey = currentCookStep?.id || `step-${cookSession.currentStepIndex}`;
  const currentStepCheckedSubsteps = toggleCookSubstep
    ? (cookSession.checkedSubstepKeys?.[currentStepKey] ?? [])
    : (localCheckedSubsteps[currentStepKey] ?? []);
  const currentStepRawMode = Boolean(rawTextModeByStepKey[currentStepKey]);

  const handleToggleCookSubstep = useCallback(
    (substepIndex: number) => {
      if (toggleCookSubstep) {
        toggleCookSubstep(currentStepKey, substepIndex);
        return;
      }
      setLocalCheckedSubsteps((current) => {
        const nextSet = new Set(current[currentStepKey] ?? []);
        if (nextSet.has(substepIndex)) {
          nextSet.delete(substepIndex);
        } else {
          nextSet.add(substepIndex);
        }
        return { ...current, [currentStepKey]: [...nextSet].sort((a, b) => a - b) };
      });
    },
    [currentStepKey, toggleCookSubstep],
  );

  const handleStartInlineDurationTimer = useCallback(
    (seconds: number, label: string) => {
      const prefix = currentStepTitle.length > 10 ? `${currentStepTitle.slice(0, 10)}…` : currentStepTitle;
      const timerLabel = `${prefix} · ${label}`;
      if (startInlineStepTimer) {
        startInlineStepTimer(seconds, timerLabel);
        return;
      }
      addTimer('countdown', seconds, timerLabel);
    },
    [addTimer, currentStepTitle, startInlineStepTimer],
  );

  const handleQuickStartStepTimer = useCallback(() => {
    if (!currentStepTargetSeconds || !currentCookStep) return;
    if (quickToggleStepTimer) {
      quickToggleStepTimer(currentCookStep.id, currentStepTargetSeconds, currentStepTitle);
      return;
    }
    if (currentStepTimer?.running) {
      pauseTimerById(currentStepTimer.id);
      return;
    }
    if (currentStepTimer) {
      selectTimer(currentStepTimer.id);
      startTimerById(currentStepTimer.id);
      return;
    }
    setTimerById(activeTimer?.id, currentStepTargetSeconds, currentStepTitle);
  }, [
    activeTimer?.id,
    currentCookStep,
    currentStepTargetSeconds,
    currentStepTimer,
    currentStepTitle,
    pauseTimerById,
    quickToggleStepTimer,
    selectTimer,
    setTimerById,
    startTimerById,
  ]);

  const handleStepServings = useCallback(
    (delta: number) => {
      if (!onUpdateServings) return;
      const next =
        delta > 0
          ? Math.min(12, Math.floor(currentServings) + 1)
          : Math.max(1, Math.ceil(currentServings) - 1);
      if (next !== currentServings) {
        onUpdateServings(next);
      }
    },
    [currentServings, onUpdateServings],
  );

  function requestCookExit(target: RecipeCookExitTarget) {
    if (runningTimers.length > 0) {
      setPendingExitTarget(target);
      return;
    }
    disableVoiceRef.current();
    exitCookMode(target);
  }

  function getExitConfirmTitle(target: RecipeCookExitTarget) {
    if (target === 'detail') return '暂停计时并返回详情？';
    if (target === 'source') return `暂停计时并${cookBackLabel}？`;
    return '暂停计时并退出烹饪？';
  }

  function updatePickerMinutes(nextMinutes: number) {
    const clamped = Math.max(0, Math.min(59, Math.floor(Number.isFinite(nextMinutes) ? nextMinutes : 0)));
    setCookTimerPicker((current) => ({ ...current, minutes: clamped }));
  }

  function updatePickerSeconds(nextSeconds: number) {
    const clamped = Math.max(0, Math.min(59, Math.floor(Number.isFinite(nextSeconds) ? nextSeconds : 0)));
    setCookTimerPicker((current) => ({ ...current, seconds: clamped }));
  }

  const resolveIngredientThumb = (ingredientId: string | null | undefined, name: string) => {
    const linked = ingredientId ? ingredientById.get(ingredientId) : undefined;
    const src = linked?.image?.url ? resolveAssetUrl(linked.image.url) : '';
    const fallbackCategory = linked?.category || name;
    return { src, fallbackCategory };
  };

  const renderServingsStepper = () => {
    if (!onUpdateServings) return null;
    return (
      <div className="recipe-cook-servings-stepper" role="group" aria-label="调整烹饪份量">
        <button
          type="button"
          onClick={() => handleStepServings(-1)}
          disabled={currentServings <= 1}
          aria-label="减少份量"
        >
          <span className="recipe-cook-stepper-cap" aria-hidden="true">
            <RecipeUiIcon name="minus" />
          </span>
        </button>
        <span className="recipe-cook-servings-value">{formatCookQuantity(currentServings)} 人份</span>
        <button
          type="button"
          onClick={() => handleStepServings(1)}
          disabled={currentServings >= 12}
          aria-label="增加份量"
        >
          <span className="recipe-cook-stepper-cap" aria-hidden="true">
            <RecipeUiIcon name="plus" />
          </span>
        </button>
      </div>
    );
  };

  const renderIngredientChecklist = () => (
    <div className="recipe-cook-ingredient-checklist">
      {orderedChecklistIngredients.map((item) => {
        const checked = cookSession.checkedIngredientIds.includes(item.id);
        const inStep = currentStepIngredientIds.has(item.id);
        const liveShortage =
          previewShortageByRecipeItemId.get(item.id) ??
          (item.ingredient_id ? previewShortageByIngredientId.get(item.ingredient_id) : undefined) ??
          null;
        const cardAvailability = activeCookCard.ingredientAvailability.find((entry) => entry.item.id === item.id);
        const isPresenceOnly = Boolean(item.ingredient_id && nonTrackedIngredientIds.has(item.ingredient_id));
        const scaledQuantity = formatCookQuantity(item.quantity * servingsScale);
        const amountLabel = isPresenceOnly ? '适量' : `${scaledQuantity} ${item.unit}`;
        const thumb = resolveIngredientThumb(item.ingredient_id, item.ingredient_name);

        let statusClass = '';
        let statusText = amountLabel;
        if (cookPreview) {
          if (liveShortage) {
            statusClass = 'missing';
            statusText =
              liveShortage.shortage_type === 'presence'
                ? `${amountLabel} · 需补充`
                : `${amountLabel} · 缺 ${formatCookQuantity(liveShortage.missing_quantity)} ${liveShortage.unit}`;
          } else {
            statusClass = 'ready';
            statusText = `${amountLabel} · 已备齐`;
          }
        } else if (activeCookCard.availabilityKnown === false) {
          statusText = `${amountLabel} · 库存待确认`;
        } else if (cardAvailability?.ready) {
          statusClass = 'ready';
          statusText = `${amountLabel} · 已备齐`;
        } else if (cardAvailability) {
          const fallbackRequired = cardAvailability.requiredQuantity * servingsScale;
          const fallbackMissing = Math.max(0, Number((fallbackRequired - cardAvailability.availableQuantity).toFixed(4)));
          if (cardAvailability.shortageType === 'presence') {
            statusClass = 'missing';
            statusText = `${amountLabel} · 需补充`;
          } else if (fallbackMissing > 0) {
            statusClass = 'missing';
            statusText = `${amountLabel} · 缺 ${formatCookQuantity(fallbackMissing)} ${cardAvailability.unit}`;
          } else {
            statusClass = 'ready';
            statusText = `${amountLabel} · 已备齐`;
          }
        }

        return (
          <button
            key={item.id}
            className={`recipe-cook-ing-row${inStep ? ' is-in-step' : ''}${checked ? ' checked' : ''}`}
            type="button"
            aria-pressed={checked}
            onClick={() => toggleCookIngredient(item.id)}
          >
            <span className="checklist-box" aria-hidden="true">
              {checked ? <RecipeUiIcon name="check" /> : null}
            </span>
            <span className="recipe-cook-ing-thumb" aria-hidden="true">
              <MediaWithPlaceholder
                src={thumb.src}
                alt=""
                category={thumb.fallbackCategory}
                showLabel={false}
              />
            </span>
            <span className="recipe-cook-ing-name-wrap">
              <strong>{item.ingredient_name}</strong>
              {inStep ? <em className="recipe-cook-in-step-pill">本步</em> : null}
            </span>
            <small className={statusClass}>{statusText}</small>
          </button>
        );
      })}
    </div>
  );

  const renderStepOverviewList = (closeSheetAfterJump = false) => (
    <div className="recipe-cook-step-overview-list">
      {cookSteps.map((step, index) => {
        const isCurrent = index === cookSession.currentStepIndex;
        const isDone = cookSession.completedStepIds.includes(step.id);
        return (
          <button
            key={step.id}
            className={`${isCurrent ? 'current ' : ''}${isDone ? 'done' : ''}`.trim()}
            type="button"
            onClick={() => {
              jumpToCookStep(index);
              if (closeSheetAfterJump) setMobileSheet(null);
            }}
            aria-current={isCurrent ? 'step' : undefined}
          >
            <span className="step-overview-num">{isDone ? <RecipeUiIcon name="check" /> : index + 1}</span>
            <div className="step-overview-item-body">
              <strong>{getRecipeStepTitle(step, index)}</strong>
              <small>{getRecipeStepSummary(step)}</small>
            </div>
            {step.estimated_minutes ? <em className="step-overview-minutes">{step.estimated_minutes} 分钟</em> : null}
          </button>
        );
      })}
    </div>
  );

  const renderTimerPanel = () => (
    <section
      className={`recipe-cook-timer-card ${activeTimer?.mode || 'countup'}${activeTimer?.running ? ' running' : ''}${cookTimerJustStarted ? ' started' : ''}${isCookTimerCustomOpen ? ' custom-open' : ''}${isFinished ? ' finished' : ''}`}
      aria-label="烹饪计时器"
    >
      <div className="recipe-cook-timer-top">
        <div className="recipe-cook-timer-tabs" role="tablist" aria-label="并行计时器">
          {timers.map((timer) => {
            const isActive = timer.id === activeTimerId;
            const remaining =
              timer.mode === 'countdown'
                ? Math.max((timer.durationSeconds ?? 0) - timer.seconds, 0)
                : timer.seconds;
            const isTimerFinished = Boolean(
              timer.mode === 'countdown' && timer.durationSeconds && timer.seconds >= timer.durationSeconds,
            );
            return (
              <div
                key={timer.id}
                className={`recipe-cook-timer-tab-wrapper${isActive ? ' active' : ''}${timer.running ? ' running' : ''}${isTimerFinished ? ' finished' : ''}`}
              >
                <button
                  className="recipe-cook-timer-tab-btn"
                  type="button"
                  onClick={() => selectTimer(timer.id)}
                  role="tab"
                  aria-selected={isActive}
                >
                  {timer.running ? <span className="recipe-cook-pulse-dot" aria-hidden="true" /> : null}
                  <span className="timer-tab-name">{timer.name}</span>
                  <strong className="timer-tab-time">{formatCookTimer(remaining)}</strong>
                </button>
                {timers.length > 1 ? (
                  <button
                    className="timer-tab-delete-btn"
                    type="button"
                    onClick={(event) => {
                      event.stopPropagation();
                      if (timer.running) {
                        setDeletingTimerId(timer.id);
                      } else {
                        deleteTimer(timer.id);
                      }
                    }}
                    aria-label={`删除计时器 ${timer.name}`}
                  >
                    <DashboardIcon name="x" />
                  </button>
                ) : null}
              </div>
            );
          })}
        </div>
        <button
          className="recipe-cook-timer-add-tab"
          type="button"
          onClick={() => addTimer('countup', null)}
          aria-label="新增计时器"
          title="新增并行计时器"
        >
          <RecipeUiIcon name="plus" />
        </button>
      </div>

      {isCookTimerCustomOpen ? (
        <div className="recipe-cook-time-picker-shell">
          <div className="recipe-cook-time-picker" aria-label="自定义计时时长">
            <div className="recipe-cook-time-picker-column">
              <label htmlFor="recipe-cook-custom-minutes">分钟</label>
              <div className="recipe-cook-time-stepper">
                <button
                  type="button"
                  aria-label="减少 1 分钟"
                  disabled={cookTimerPicker.minutes <= 0}
                  onClick={() => updatePickerMinutes(cookTimerPicker.minutes - 1)}
                >
                  <RecipeUiIcon name="minus" />
                </button>
                <input
                  id="recipe-cook-custom-minutes"
                  type="number"
                  inputMode="numeric"
                  min={0}
                  max={59}
                  value={cookTimerPicker.minutes}
                  onChange={(event) => updatePickerMinutes(Number(event.target.value))}
                />
                <button
                  type="button"
                  aria-label="增加 1 分钟"
                  disabled={cookTimerPicker.minutes >= 59}
                  onClick={() => updatePickerMinutes(cookTimerPicker.minutes + 1)}
                >
                  <RecipeUiIcon name="plus" />
                </button>
              </div>
            </div>
            <div className="recipe-cook-time-picker-separator" aria-hidden="true">:</div>
            <div className="recipe-cook-time-picker-column">
              <label htmlFor="recipe-cook-custom-seconds">秒</label>
              <div className="recipe-cook-time-stepper">
                <button
                  type="button"
                  aria-label="减少 10 秒"
                  disabled={cookTimerPicker.seconds <= 0}
                  onClick={() => updatePickerSeconds(Math.max(0, cookTimerPicker.seconds - 10))}
                >
                  <RecipeUiIcon name="minus" />
                </button>
                <input
                  id="recipe-cook-custom-seconds"
                  type="number"
                  inputMode="numeric"
                  min={0}
                  max={59}
                  value={cookTimerPicker.seconds}
                  onChange={(event) => updatePickerSeconds(Number(event.target.value))}
                />
                <button
                  type="button"
                  aria-label="增加 10 秒"
                  disabled={cookTimerPicker.seconds >= 59}
                  onClick={() => updatePickerSeconds(Math.min(59, cookTimerPicker.seconds + 10))}
                >
                  <RecipeUiIcon name="plus" />
                </button>
              </div>
            </div>
          </div>
          <div className="recipe-cook-time-quick-picks" aria-label="常用自定义时长">
            {[
              { label: '1 分', minutes: 1, seconds: 0 },
              { label: '3 分', minutes: 3, seconds: 0 },
              { label: '8 分', minutes: 8, seconds: 0 },
              { label: '15 分', minutes: 15, seconds: 0 },
            ].map((option) => (
              <button
                key={option.label}
                type="button"
                className={
                  cookTimerPicker.minutes === option.minutes && cookTimerPicker.seconds === option.seconds
                    ? 'selected'
                    : ''
                }
                onClick={() => setCookTimerPicker({ minutes: option.minutes, seconds: option.seconds })}
              >
                {option.label}
              </button>
            ))}
          </div>
          <div className="recipe-cook-time-picker-preview">
            <span>已选择</span>
            <strong>{formatCookTimer(cookTimerPicker.minutes * 60 + cookTimerPicker.seconds)}</strong>
          </div>
          <div className="recipe-cook-timer-actions">
            <button type="button" onClick={() => setIsCookTimerCustomOpen(false)}>
              取消
            </button>
            <button
              className="primary"
              type="button"
              onClick={confirmCustomCookTimer}
              disabled={cookTimerPicker.minutes === 0 && cookTimerPicker.seconds === 0}
            >
              <RecipeUiIcon name="play" />
              确定并开始
            </button>
          </div>
        </div>
      ) : (
        <div className="recipe-cook-timer-body">
          <div className="recipe-cook-timer-main-row">
            <div className="recipe-cook-timer-readout" key={activeTimerId}>
              <span className="recipe-cook-timer-clock-digits">{formatCookTimer(cookTimerDisplaySeconds)}</span>
              <span className="recipe-cook-timer-clock-label">
                {activeTimer?.name ? `${activeTimer.name} · ` : ''}
                {isFinished ? '时间到！' : activeTimer?.mode === 'countdown' ? '倒计时剩余' : '已用时间'}
              </span>
              {activeTimer?.mode === 'countdown' ? (
                <div className="recipe-cook-timer-bar" aria-hidden="true">
                  <span style={{ width: `${Math.min(100, Math.max(0, Math.round(cookTimerProgress * 100)))}%` }} />
                </div>
              ) : null}
            </div>
            <div className={`recipe-cook-timer-inline-controls ${activeTimer?.mode === 'countdown' ? 'countdown' : 'countup'}`}>
              <button
                className={`recipe-cook-timer-btn play${activeTimer?.running ? ' running' : ''}`}
                type="button"
                onClick={toggleCookTimer}
              >
                <RecipeUiIcon name={activeTimer?.running ? 'pause' : 'play'} />
                <span>{activeTimer?.running ? '暂停' : isFinished ? '再来' : '开始'}</span>
              </button>
              {activeTimer?.mode === 'countdown' ? (
                <button
                  className="recipe-cook-timer-btn"
                  type="button"
                  onClick={() => addCookTimerSeconds(30)}
                  aria-label="加 30 秒"
                >
                  +30s
                </button>
              ) : null}
              <button
                className="recipe-cook-timer-btn icon-only"
                type="button"
                onClick={resetCookTimer}
                aria-label="重置计时器"
                title="重置"
              >
                <RecipeUiIcon name="reset" />
              </button>
            </div>
          </div>

          <div className="recipe-cook-timer-presets" aria-label="计时时长">
            {COMPACT_TIMER_PRESETS.map((preset) => {
              const selected =
                preset.seconds === 'custom'
                  ? activeTimer?.mode === 'countdown' &&
                    Boolean(cookTimerDurationSeconds) &&
                    !COMPACT_TIMER_PRESETS.some(
                      (item) => typeof item.seconds === 'number' && item.seconds === cookTimerDurationSeconds,
                    )
                  : preset.seconds === null
                    ? activeTimer?.mode === 'countup'
                    : activeTimer?.mode === 'countdown' && cookTimerDurationSeconds === preset.seconds;
              return (
                <button
                  key={preset.label}
                  className={selected ? 'selected' : ''}
                  type="button"
                  disabled={activeTimer?.running}
                  onClick={() =>
                    preset.seconds === 'custom' ? openCustomCookTimer() : selectCookTimerDuration(preset.seconds)
                  }
                >
                  {preset.seconds === 'custom' && selected
                    ? formatCookTimer(cookTimerDurationSeconds ?? 0)
                    : preset.label}
                </button>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );

  const checkableStepIngredients = currentStepIngredients.filter((entry) => Boolean(entry.recipeIngredientId));
  const stepCheckedCount = checkableStepIngredients.filter(
    (entry) => entry.recipeIngredientId && cookSession.checkedIngredientIds.includes(entry.recipeIngredientId),
  ).length;

  const renderActiveStepCard = () => (
    <article className={`recipe-cook-current-step${isCurrentStepDone ? ' done' : ''}`}>
      <div className="recipe-cook-step-banner">
        <div className="recipe-cook-step-banner-left">
          <div className={`recipe-cook-step-illus-badge ${currentStepMeta.toneClass}`} aria-hidden="true">
            <RecipeStepActionIllustration icon={currentCookStep?.icon} />
            <span className="recipe-cook-step-illus-num">
              {isCurrentStepDone ? <RecipeUiIcon name="check" /> : String(cookSession.currentStepIndex + 1).padStart(2, '0')}
            </span>
          </div>
          <div className="recipe-cook-step-banner-titles">
            <div className="recipe-cook-step-eyebrow">
              <span>{isCurrentStepDone ? '已完成' : `步骤 ${cookSession.currentStepIndex + 1} / ${cookSteps.length}`}</span>
              <span className={`recipe-cook-step-action-tag ${currentStepMeta.toneClass}`}>{currentStepMeta.label}</span>
            </div>
            <h3>{currentStepTitle}</h3>
          </div>
        </div>
        {currentStepTargetSeconds ? (
          <button
            type="button"
            className={`recipe-cook-step-quick-timer${isCurrentStepTimerRunning ? ' is-running' : ''}`}
            onClick={handleQuickStartStepTimer}
          >
            {isCurrentStepTimerRunning ? (
              <>
                <span className="recipe-cook-pulse-dot" aria-hidden="true" />
                <span>
                  {isPhoneViewport
                    ? formatCookTimer(currentStepTimerRemaining)
                    : `${formatCookTimer(currentStepTimerRemaining)} · 计时中`}
                </span>
              </>
            ) : isCurrentStepTimerPausedMidway ? (
              <>
                <RecipeUiIcon name="play" />
                <span>
                  {isPhoneViewport
                    ? `继续 ${formatCookTimer(currentStepTimerRemaining)}`
                    : `继续计时 · 剩 ${formatCookTimer(currentStepTimerRemaining)}`}
                </span>
              </>
            ) : (
              <>
                <RecipeUiIcon name="clock" />
                <span>
                  {isPhoneViewport
                    ? `${currentCookStep?.estimated_minutes} 分钟`
                    : `预计 ${currentCookStep?.estimated_minutes} 分钟 · 开始计时`}
                </span>
              </>
            )}
          </button>
        ) : null}
      </div>

      <div className="recipe-cook-step-body">
        <div className="recipe-cook-instruction-block">
          <RecipeStepRichContent
            text={currentCookStep?.text ?? ''}
            variant="cook"
            mode={currentStepRawMode ? 'raw' : 'auto'}
            checkedSubstepIndices={currentStepCheckedSubsteps}
            onToggleSubstep={handleToggleCookSubstep}
            onStartDurationTimer={handleStartInlineDurationTimer}
            onToggleMode={() =>
              setRawTextModeByStepKey((current) => ({
                ...current,
                [currentStepKey]: !current[currentStepKey],
              }))
            }
          />
          <RecipeStepImageGallery
            images={currentCookStep?.step_images}
            variant="cook"
            stepTitle={currentStepTitle}
          />
        </div>

        {currentStepIngredients.length > 0 ? (
          <div className="recipe-cook-step-ingredients-box">
            <div className="recipe-cook-step-ingredients-head">
              <span>
                {checkableStepIngredients.length > 0
                  ? `本步用到（${stepCheckedCount}/${checkableStepIngredients.length} 已备好）`
                  : `本步用到（${currentStepIngredients.length} 项）`}
              </span>
              {checkableStepIngredients.length > 0 ? (
                !isPhoneViewport ? <small>点击即可勾选，与右侧清单同步</small> : <small>点选已备好</small>
              ) : null}
            </div>
            <div className="recipe-cook-step-ing-chips">
              {currentStepIngredients.map((entry) => {
                const checked = Boolean(
                  entry.recipeIngredientId && cookSession.checkedIngredientIds.includes(entry.recipeIngredientId),
                );
                const thumb = resolveIngredientThumb(entry.ingredientId, entry.ingredientName);
                const quantityLabel = entry.isPresenceOnly
                  ? '适量'
                  : entry.quantity !== null
                    ? `${formatCookQuantity(entry.quantity)}${entry.unit ? ` ${entry.unit}` : ''}`
                    : '';
                const chipInner = (
                  <>
                    <span className={`recipe-cook-chip-thumb${checked ? ' is-checked' : ''}`} aria-hidden="true">
                      <MediaWithPlaceholder
                        src={thumb.src}
                        alt=""
                        category={thumb.fallbackCategory}
                        showLabel={false}
                      />
                    </span>
                    <span className="recipe-cook-chip-name">{entry.ingredientName}</span>
                    {quantityLabel ? <span className="recipe-cook-chip-qty">{quantityLabel}</span> : null}
                    {entry.note ? <span className="recipe-cook-chip-note">{entry.note}</span> : null}
                    {entry.shortage ? <span className="recipe-cook-chip-short">缺</span> : null}
                  </>
                );
                if (!entry.recipeIngredientId) {
                  return (
                    <span key={entry.key} className="recipe-cook-step-ing-chip is-static">
                      {chipInner}
                    </span>
                  );
                }
                return (
                  <button
                    key={entry.key}
                    type="button"
                    className={`recipe-cook-step-ing-chip${checked ? ' checked' : ''}`}
                    aria-pressed={checked}
                    onClick={() => toggleCookIngredient(entry.recipeIngredientId!)}
                  >
                    {chipInner}
                  </button>
                );
              })}
            </div>
          </div>
        ) : null}

        {currentCookStep?.tip || currentCookStep?.key_points?.length ? (
          <div className="recipe-cook-chef-note">
            {currentCookStep.tip ? (
              <div className="recipe-cook-chef-tip">
                <strong>
                  <RecipeUiIcon name="sparkle" />
                  <span>小贴士</span>
                </strong>
                <span>{currentCookStep.tip}</span>
              </div>
            ) : null}
            {currentCookStep.key_points?.length ? (
              <div className="recipe-cook-key-points-pills">
                {currentCookStep.key_points.map((point, index) => (
                  <span key={`${point}-${index}`} className="recipe-cook-key-point-pill">
                    • {point}
                  </span>
                ))}
              </div>
            ) : null}
          </div>
        ) : null}

        {isLastStep ? (
          <button
            type="button"
            className="recipe-cook-dish-ref-card"
            onClick={() => setDishLightboxOpen(true)}
          >
            <span className="recipe-cook-dish-ref-thumb" aria-hidden="true">
              <MediaWithPlaceholder
                src={dishCoverUrl}
                alt=""
                category="家常菜"
                showLabel={false}
              />
            </span>
            <span className="recipe-cook-dish-ref-copy">
              <strong>
                成品出锅参考
                <em className="recipe-cook-dish-ref-tag">复用主图</em>
              </strong>
              <span>{activeCookCard.recipe.tips || '装盘前可点开主图核对成色与摆盘，完成后记录本次做菜。'}</span>
            </span>
            {!isPhoneViewport ? <span className="recipe-cook-dish-ref-cta">查看大图 ↗</span> : null}
          </button>
        ) : null}
      </div>
    </article>
  );

  const renderNextUpStrip = () => {
    if (nextStep) {
      return (
        <button
          type="button"
          className="recipe-cook-next-up"
          onClick={() => jumpToCookStep(cookSession.currentStepIndex + 1)}
        >
          <span className="recipe-cook-next-up-left">
            <em className="recipe-cook-next-up-tag">下一步</em>
            <span className="recipe-cook-next-up-text">
              <strong>
                {cookSession.currentStepIndex + 2}. {getRecipeStepTitle(nextStep, cookSession.currentStepIndex + 1)}
              </strong>
              {!isPhoneViewport && getRecipeStepSummary(nextStep) ? ` ${getRecipeStepSummary(nextStep)}` : null}
            </span>
          </span>
          <span className="recipe-cook-next-up-meta">
            <span>{nextStep.estimated_minutes ? `约 ${nextStep.estimated_minutes} 分钟` : '查看'}</span>
            <RecipeUiIcon name="chevronRight" />
          </span>
        </button>
      );
    }
    return (
      <div className="recipe-cook-next-up is-final">
        <span className="recipe-cook-next-up-left">
          <em className="recipe-cook-next-up-tag is-final">最后一步</em>
          <span className="recipe-cook-next-up-text">
            <strong>即将出锅</strong>
            {!isPhoneViewport ? ' 完成后自动核对份量并扣减本次食材库存' : ' · 完成后核对份量并扣减库存'}
          </span>
        </span>
      </div>
    );
  };

  const assistantActions = {
    goNextStep: completeCurrentCookStepAndContinue,
    goPreviousStep: () => moveCookStep(-1),
    jumpToStep: jumpToCookStep,
    switchTab: (tab: 'step' | 'ingredients') => {
      if (isPhoneViewport) {
        if (tab === 'ingredients') {
          setMobileSheet('ingredients');
        } else {
          setMobileSheet(null);
        }
        return;
      }
      if (tab === 'ingredients') {
        setActiveSidebarTab('ingredients');
      }
    },
    startTimer: startTimerById,
    pauseTimer: pauseTimerById,
    resetTimer: resetTimerById,
    addTimerSeconds: addTimerSecondsById,
    setTimer: setTimerById,
    resetCookSession: resetActiveCookSession,
    deleteTimer,
    finishCooking: () => {
      disableVoiceRef.current();
      openCookFinishDialog();
    },
    openShoppingDialog: () => openShoppingDialog(activeCookCard),
  };

  const voiceControl = useCookingVoiceControl({
    sttAvailable,
    isPhoneViewport,
    currentStepIndex: cookSession.currentStepIndex,
    cookSteps,
    activeTimerMode: activeTimer?.mode,
    actions: assistantActions,
    playback: sharedPlayback,
    assistantBridgeRef,
    isAssistantSending,
  });
  disableVoiceRef.current = voiceControl.disable;

  const handlePrimaryStepAdvance = useCallback(() => {
    if (isLastStep) {
      disableVoiceRef.current();
    }
    completeCurrentCookStepAndContinue();
  }, [completeCurrentCookStepAndContinue, isLastStep]);

  const handleOpenAssistantFromVoice = useCallback(() => {
    if (assistantBridgeRef.current) {
      assistantBridgeRef.current.openPanel();
      return;
    }
    if (isPhoneViewport) {
      setMobileAiOpenSignal((count) => count + 1);
    }
  }, [isPhoneViewport]);

  return (
    <section
      ref={cookPageRef}
      className={`recipe-cook-page mobile-tab-${activeMobileTab}${isPhoneViewport ? ' is-phone' : ' is-desktop'}`}
      aria-label={`正在烹饪：${activeCookCard.recipe.title}`}
    >
      <header className="recipe-cook-header">
        <button
          className="workspace-back-link recipe-cook-exit-btn"
          type="button"
          aria-label={cookBackLabel}
          onClick={() => requestCookExit(cookBackTarget)}
        >
          <span className="recipe-cook-mobile-cap" aria-hidden="true">
            <RecipeUiIcon name="chevronLeft" />
          </span>
          <span className="recipe-cook-exit-label">{cookBackLabel}</span>
        </button>

        <div className="recipe-cook-header-identity">
          <button
            type="button"
            className="recipe-cook-dish-thumb"
            onClick={() => setDishLightboxOpen(true)}
            aria-label={`查看${activeCookCard.recipe.title}成品参考图`}
            title="点击查看成品参考图"
          >
            <MediaWithPlaceholder
              src={dishCoverUrl}
              alt={activeCookCard.recipe.title}
              category="家常菜"
              showLabel={false}
            />
            {!isPhoneViewport ? <span className="recipe-cook-dish-zoom" aria-hidden="true">↗</span> : null}
          </button>
          <div className="recipe-cook-header-title">
            <h2>{activeCookCard.recipe.title}</h2>
            <p>
              {isPhoneViewport
                ? `步骤 ${cookSession.currentStepIndex + 1}/${cookSteps.length} · ${formatCookQuantity(currentServings)} 人份`
                : `${activeCookCard.recipe.prep_minutes} 分钟 · ${formatCookQuantity(currentServings)} 人份 · ${DIFFICULTY_LABELS[activeCookCard.recipe.difficulty]}`}
            </p>
          </div>
        </div>

        {!isPhoneViewport ? (
          <>
            <div className="recipe-cook-header-status" aria-label="本次烹饪状态">
              {activeShortages.length > 0 ? (
                <div className="recipe-cook-shortage-anchor" ref={shortageAnchorRef}>
                  <button
                    ref={shortageTriggerRef}
                    type="button"
                    className="recipe-cook-status-chip warning"
                    aria-expanded={shortagePopoverOpen}
                    aria-controls="recipe-cook-shortage-popover"
                    onClick={() => setShortagePopoverOpen((open) => !open)}
                  >
                    <RecipeUiIcon name="warning" />
                    <span>缺 {activeShortages.length} 项 · 去采购</span>
                  </button>
                  {shortagePopoverOpen ? (
                    <div
                      id="recipe-cook-shortage-popover"
                      className="recipe-cook-shortage-popover"
                      role="region"
                      aria-label="缺少食材清单"
                    >
                      <div className="recipe-cook-shortage-popover-head">
                        <strong>缺少 {activeShortages.length} 项食材</strong>
                        <button
                          type="button"
                          className="recipe-cook-popover-x"
                          onClick={() => {
                            setShortagePopoverOpen(false);
                            shortageTriggerRef.current?.focus();
                          }}
                          aria-label="关闭缺料提示"
                        >
                          <DashboardIcon name="x" />
                        </button>
                      </div>
                      <div className="recipe-cook-shortage-tags">
                        {activeShortages.map((item) => (
                          <span key={item.recipe_ingredient_id || item.ingredient_id || item.ingredient_name} className="recipe-cook-shortage-tag">
                            {formatCookShortageSummary(item)}
                          </span>
                        ))}
                      </div>
                      <div className="recipe-cook-shortage-popover-actions">
                        <button
                          type="button"
                          className="recipe-cook-popover-btn"
                          onClick={() => {
                            setShortagePopoverOpen(false);
                            shortageTriggerRef.current?.focus();
                          }}
                        >
                          稍后再说
                        </button>
                        <button
                          type="button"
                          className="recipe-cook-popover-btn primary"
                          disabled={isCreatingShopping}
                          onClick={() => {
                            setShortagePopoverOpen(false);
                            openShoppingDialog(activeCookCard);
                          }}
                        >
                          去采购
                        </button>
                      </div>
                    </div>
                  ) : null}
                </div>
              ) : null}

              {wasCookSessionRestored ? (
                <button
                  type="button"
                  className="recipe-cook-status-chip restored"
                  onClick={() => setConfirmingReset(true)}
                >
                  <RecipeUiIcon name="reset" />
                  <span>已恢复 · 重新开始</span>
                </button>
              ) : null}

              {wakeLock.isSupported ? (
                <button
                  type="button"
                  className={`recipe-cook-status-chip wakelock${wakeLock.enabled ? ' active' : ''}`}
                  aria-pressed={wakeLock.enabled}
                  onClick={wakeLock.toggle}
                >
                  <RecipeUiIcon name={wakeLock.enabled ? 'sun' : 'moon'} />
                  <span>{wakeLock.enabled ? '屏幕常亮' : '自动息屏'}</span>
                </button>
              ) : null}

              <CookingVoiceStatusPill
                voice={voiceControl}
                variant="desktop"
                wakeLockDisabledHint={wakeLock.isSupported && !wakeLock.enabled}
              />
            </div>

            <div className="recipe-cook-header-progress">
              <span className="recipe-cook-header-progress-text">
                步骤 <strong>{cookSession.currentStepIndex + 1} / {cookSteps.length}</strong> ({cookProgressPercent}%)
              </span>
              <div className="recipe-cook-progress-track">
                <span style={{ width: `${cookProgressPercent}%` }} />
              </div>
            </div>
          </>
        ) : (
          <div className="recipe-cook-mobile-header-actions">
            {wakeLock.isSupported ? (
              <button
                type="button"
                className={`recipe-cook-mobile-icon-btn${wakeLock.enabled ? ' active' : ''}`}
                aria-pressed={wakeLock.enabled}
                aria-label={wakeLock.enabled ? '关闭屏幕常亮' : '开启屏幕常亮'}
                title={wakeLock.enabled ? '屏幕常亮中' : '自动息屏'}
                onClick={wakeLock.toggle}
              >
                <span className="recipe-cook-mobile-cap" aria-hidden="true">
                  <RecipeUiIcon name={wakeLock.enabled ? 'sun' : 'moon'} />
                </span>
              </button>
            ) : null}
            <CookingVoiceMobileHeaderButton voice={voiceControl} />
            <button
              type="button"
              className="recipe-cook-mobile-xiaozao-btn"
              onClick={() => setMobileAiOpenSignal((count) => count + 1)}
              aria-label="问小灶"
              aria-expanded={isAssistantOpen}
              title="问小灶"
            >
              <span className={`recipe-cook-mobile-xiaozao-ring is-voice-${voiceControl.state}`}>
                <span className="recipe-cook-ai-avatar-clip">
                  <img src={xiaozaoAvatarSrc} alt="" draggable={false} />
                </span>
                <span className={`recipe-cook-ai-avatar-dot is-voice-${voiceControl.state}${isAssistantSending ? ' is-busy' : ''}`} aria-hidden="true" />
              </span>
            </button>
          </div>
        )}

        {isPhoneViewport ? (
          <div className="recipe-cook-header-progress" aria-hidden="true">
            <div className="recipe-cook-progress-track">
              <span style={{ width: `${cookProgressPercent}%` }} />
            </div>
          </div>
        ) : null}
      </header>

      {isPhoneViewport ? (
        <div className="recipe-cook-mobile-utility" role="toolbar" aria-label="做菜快捷工具">
          <button
            type="button"
            className={`recipe-cook-util-pill${activeTimer?.running ? ' active-timer' : ''}`}
            onClick={() => setMobileSheet('timer')}
          >
            {activeTimer?.running ? <span className="recipe-cook-pulse-dot" aria-hidden="true" /> : <RecipeUiIcon name="clock" />}
            <span>{formatCookTimer(cookTimerDisplaySeconds)}</span>
          </button>
          <button
            type="button"
            className="recipe-cook-util-pill"
            onClick={() => setMobileSheet('ingredients')}
          >
            <DashboardIcon name="list" />
            <span>用料 {cookSession.checkedIngredientIds.length}/{activeCookCard.recipe.ingredient_items.length}</span>
          </button>
          <button
            type="button"
            className="recipe-cook-util-pill"
            onClick={() => setMobileSheet('steps')}
          >
            <RecipeUiIcon name="clipboard" />
            <span>步骤 {cookSession.currentStepIndex + 1}/{cookSteps.length}</span>
          </button>
          {activeShortages.length > 0 ? (
            <button
              type="button"
              className="recipe-cook-util-pill warn"
              onClick={() => setMobileSheet('shortages')}
            >
              缺{activeShortages.length}
            </button>
          ) : wasCookSessionRestored ? (
            <button
              type="button"
              className="recipe-cook-util-pill compact"
              onClick={() => setConfirmingReset(true)}
            >
              重置
            </button>
          ) : null}
        </div>
      ) : null}

      <div className="recipe-cook-layout">
        <section className="recipe-cook-step-stage">
          {!isPhoneViewport ? (
            <div
              ref={stepRailRef}
              className="recipe-cook-step-rail ui-scroll-fade-strip"
              aria-label="步骤进度"
              data-fade-left={String(stepRailFade.fadeLeft)}
              data-fade-right={String(stepRailFade.fadeRight)}
            >
              {cookSteps.map((step, index) => {
                const isCurrent = index === cookSession.currentStepIndex;
                const isDone = cookSession.completedStepIds.includes(step.id);
                return (
                  <div key={step.id} className="recipe-cook-step-rail-slot">
                    <button
                      className={`recipe-cook-step-node${isCurrent ? ' current' : ''}${isDone ? ' done' : ''}`}
                      type="button"
                      onClick={() => jumpToCookStep(index)}
                      aria-current={isCurrent ? 'step' : undefined}
                      title={`步骤 ${index + 1}：${getRecipeStepTitle(step, index)}`}
                    >
                      <span className="recipe-cook-step-node-num">{isDone ? <RecipeUiIcon name="check" /> : index + 1}</span>
                      <span className="recipe-cook-step-node-label">{getRecipeStepTitle(step, index)}</span>
                    </button>
                    {index < cookSteps.length - 1 ? (
                      <span className={`recipe-cook-step-rail-connector${isDone ? ' done' : ''}`} aria-hidden="true" />
                    ) : null}
                  </div>
                );
              })}
            </div>
          ) : null}

          <div className="recipe-cook-stage-scroll" ref={stageScrollRef}>
            {renderActiveStepCard()}
            {renderNextUpStrip()}
          </div>

          {isPhoneViewport ? (
            <CookingVoiceMobileThumbBar
              voice={voiceControl}
              onOpenAssistant={handleOpenAssistantFromVoice}
            />
          ) : null}

          <div className="recipe-cook-step-actions">
            <ActionButton
              tone="secondary"
              type="button"
              className="recipe-cook-prev-step-btn"
              onClick={() => moveCookStep(-1)}
              disabled={cookSession.currentStepIndex <= 0}
            >
              {!isPhoneViewport ? <RecipeUiIcon name="chevronLeft" /> : null}
              <span>上一步</span>
            </ActionButton>
            <ActionButton
              tone="primary"
              className={isLastStep ? 'is-finish' : ''}
              type="button"
              onClick={handlePrimaryStepAdvance}
            >
              {isLastStep ? (isPhoneViewport ? '完成烹饪' : '完成本步并结束烹饪') : '完成本步，进入下一步'}
            </ActionButton>
          </div>
        </section>

        {!isPhoneViewport ? (
          <aside className="recipe-cook-side-panel">
            {renderTimerPanel()}

            <section className="recipe-cook-tabs-card">
              <div className="recipe-cook-tabs-header">
                <div className="recipe-cook-tabs-seg" role="tablist" aria-label="用料与步骤切换">
                  <button
                    id="recipe-cook-tab-ingredients"
                    className={`recipe-cook-tab-btn${activeSidebarTab === 'ingredients' ? ' active' : ''}`}
                    type="button"
                    role="tab"
                    aria-selected={activeSidebarTab === 'ingredients'}
                    aria-controls="recipe-cook-tabpanel-sidebar"
                    onClick={() => setActiveSidebarTab('ingredients')}
                  >
                    用料清单 ({cookSession.checkedIngredientIds.length}/{activeCookCard.recipe.ingredient_items.length})
                  </button>
                  <button
                    id="recipe-cook-tab-steps"
                    className={`recipe-cook-tab-btn${activeSidebarTab === 'steps' ? ' active' : ''}`}
                    type="button"
                    role="tab"
                    aria-selected={activeSidebarTab === 'steps'}
                    aria-controls="recipe-cook-tabpanel-sidebar"
                    onClick={() => setActiveSidebarTab('steps')}
                  >
                    全部步骤 ({cookSteps.length})
                  </button>
                </div>
                {renderServingsStepper()}
              </div>

              <div
                id="recipe-cook-tabpanel-sidebar"
                className="recipe-cook-tab-content"
                role="tabpanel"
                aria-labelledby={activeSidebarTab === 'ingredients' ? 'recipe-cook-tab-ingredients' : 'recipe-cook-tab-steps'}
              >
                {activeSidebarTab === 'ingredients' ? renderIngredientChecklist() : renderStepOverviewList(false)}
              </div>

              <CookingAssistantPanel
                activeCookCard={activeCookCard}
                cookSession={cookSession}
                cookSteps={cookSteps}
                currentCookStep={currentCookStep}
                cookPreview={cookPreview}
                timers={timers}
                activeTimerId={activeTimerId}
                activeMobileTab={activeMobileTab}
                dockMode="docked"
                ttsAvailable={ttsAvailable}
                sharedPlayback={sharedPlayback}
                voiceControl={voiceControl}
                wakeLockDisabledHint={wakeLock.isSupported && !wakeLock.enabled}
                assistantBridgeRef={assistantBridgeRef}
                onMessagesChange={setCookAssistantMessages}
                onSendingChange={setIsAssistantSending}
                onOpenChange={setIsAssistantOpen}
                actions={assistantActions}
              />
            </section>
          </aside>
        ) : (
          <CookingAssistantPanel
            activeCookCard={activeCookCard}
            cookSession={cookSession}
            cookSteps={cookSteps}
            currentCookStep={currentCookStep}
            cookPreview={cookPreview}
            timers={timers}
            activeTimerId={activeTimerId}
            activeMobileTab={activeMobileTab}
            hideTrigger
            ttsAvailable={ttsAvailable}
            sharedPlayback={sharedPlayback}
            voiceControl={voiceControl}
            wakeLockDisabledHint={wakeLock.isSupported && !wakeLock.enabled}
            assistantBridgeRef={assistantBridgeRef}
            openSignal={mobileAiOpenSignal}
            onMessagesChange={setCookAssistantMessages}
            onSendingChange={setIsAssistantSending}
            onOpenChange={setIsAssistantOpen}
            actions={assistantActions}
          />
        )}
      </div>

      {/* Mobile Standard Culina Bottom Sheets (unified mobile 关闭 button via WorkspaceModal) */}
      {isPhoneViewport && mobileSheet ? (
        <WorkspaceOverlayFrame
          rootClassName="recipe-cook-sheet-root"
          onClose={() => setMobileSheet(null)}
        >
          <WorkspaceModal
            title={
              mobileSheet === 'timer'
                ? `烹饪计时器${activeTimer?.name ? ` · ${activeTimer.name}` : ''}`
                : mobileSheet === 'ingredients'
                  ? `用料清单 (${cookSession.checkedIngredientIds.length}/${activeCookCard.recipe.ingredient_items.length})`
                  : mobileSheet === 'steps'
                    ? `全部步骤 (${cookSteps.length})`
                    : `缺少 ${activeShortages.length} 项食材`
            }
            description={
              mobileSheet === 'ingredients'
                ? '按份量实时换算，本步用料已置顶'
                : mobileSheet === 'shortages'
                  ? '可直接加入采购清单，不影响先按现有库存做菜'
                  : undefined
            }
            className="recipe-cook-mobile-sheet-modal"
            onClose={() => setMobileSheet(null)}
          >
            {mobileSheet === 'timer' ? renderTimerPanel() : null}

            {mobileSheet === 'ingredients' ? (
              <div className="recipe-cook-sheet-ingredients">
                {onUpdateServings ? (
                  <div className="recipe-cook-sheet-servings-bar">
                    <span>实时份量换算</span>
                    {renderServingsStepper()}
                  </div>
                ) : null}
                {renderIngredientChecklist()}
              </div>
            ) : null}

            {mobileSheet === 'steps' ? (
              <div className="recipe-cook-sheet-steps">
                {wasCookSessionRestored ? (
                  <div className="recipe-cook-sheet-restored-bar">
                    <span>已自动恢复上次做菜进度</span>
                    <button
                      type="button"
                      onClick={() => {
                        setMobileSheet(null);
                        setConfirmingReset(true);
                      }}
                    >
                      重新开始
                    </button>
                  </div>
                ) : null}
                {renderStepOverviewList(true)}
              </div>
            ) : null}

            {mobileSheet === 'shortages' ? (
              <div className="recipe-cook-sheet-shortages">
                <div className="recipe-cook-shortage-tags">
                  {activeShortages.map((item) => (
                    <span key={item.recipe_ingredient_id || item.ingredient_id || item.ingredient_name} className="recipe-cook-shortage-tag">
                      {formatCookShortageSummary(item)}
                    </span>
                  ))}
                </div>
                <ActionButton
                  tone="primary"
                  type="button"
                  disabled={isCreatingShopping}
                  onClick={() => {
                    setMobileSheet(null);
                    openShoppingDialog(activeCookCard);
                  }}
                >
                  去采购
                </ActionButton>
              </div>
            ) : null}
          </WorkspaceModal>
        </WorkspaceOverlayFrame>
      ) : null}

      {/* Finished Dish Reference Lightbox (shared desktop modal / mobile sheet) */}
      {dishLightboxOpen ? (
        <WorkspaceOverlayFrame
          rootClassName="recipe-cook-dish-lightbox-root"
          onClose={() => setDishLightboxOpen(false)}
        >
          <WorkspaceModal
            title={`${activeCookCard.recipe.title} · 成品参考图`}
            description="复用菜谱主图，随时核对成色与装盘"
            className="recipe-cook-dish-lightbox"
            onClose={() => setDishLightboxOpen(false)}
          >
            <div className="recipe-cook-dish-lightbox-media">
              <MediaWithPlaceholder
                src={dishCoverUrl}
                alt={activeCookCard.recipe.title}
                category="家常菜"
                showLabel={false}
              />
            </div>
            {activeCookCard.recipe.tips ? (
              <p className="recipe-cook-dish-lightbox-tips">{activeCookCard.recipe.tips}</p>
            ) : null}
          </WorkspaceModal>
        </WorkspaceOverlayFrame>
      ) : null}

      <ConfirmDialog
        open={Boolean(pendingExitTarget)}
        title={pendingExitTarget ? getExitConfirmTitle(pendingExitTarget) : '退出烹饪'}
        description={`当前有 ${runningTimers.length} 个计时器正在运行。退出后会暂停计时，烹饪步骤和已用时间仍会保留。`}
        confirmLabel="暂停并退出"
        cancelLabel="继续烹饪"
        tone="primary"
        onCancel={() => setPendingExitTarget(null)}
        onConfirm={() => {
          const target = pendingExitTarget;
          setPendingExitTarget(null);
          if (target) {
            disableVoiceRef.current();
            exitCookMode(target);
          }
        }}
      />

      <ConfirmDialog
        open={confirmingReset}
        title="重新开始这次烹饪？"
        description="将清空当前步骤进度、已勾选食材和计时器，并从第 1 步重新开始。"
        confirmLabel="重新开始"
        cancelLabel="继续当前进度"
        tone="danger"
        onCancel={() => setConfirmingReset(false)}
        onClose={() => setConfirmingReset(false)}
        onConfirm={() => {
          setConfirmingReset(false);
          resetActiveCookSession();
        }}
      />

      <ConfirmDialog
        open={Boolean(deletingTimerId)}
        title="确认删除正在运行的计时器？"
        description="计时器正在运行，删除后将无法恢复已记录的时间。"
        confirmLabel="确认删除"
        cancelLabel="继续计时"
        tone="danger"
        onCancel={() => setDeletingTimerId(null)}
        onConfirm={() => {
          if (deletingTimerId) {
            const target = timers.find((timer) => timer.id === deletingTimerId);
            if (target) deleteTimer(target.id);
          }
          setDeletingTimerId(null);
        }}
      />
    </section>
  );
}
