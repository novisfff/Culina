import { useEffect, useRef, useState, type FormEvent } from 'react';
import { isApiError } from '../../api/request';
import type { FoodPlanItem } from '../../api/types/food';
import type {
  CookRecipePreviewRequest,
  CookRecipePreviewResponse,
  CookRecipeRequest,
  CookRecipeResponse,
  RevertRecipeCookLogResponse,
} from '../../api/types/recipe';
import type {
  RecordMealTarget,
} from '../../api/types/meal';
import type { CookLaunchContext } from '../../app/appNavigationModel';
import { deriveCandidatePresentation } from '../../features/meals/MealComposerModel';
import { useMealCandidateData } from '../../features/meals/useMealCandidateData';
import { resolveSafeStorage } from '../../lib/storage';
import {
  advanceCookTimers,
  buildCookPayload,
  buildCookPreviewPayload,
  buildDefaultCookSession,
  clampStepIndex,
  clearCookSession,
  getNextManualTimerName,
  getCookCompletionMessage,
  getStepSuggestedSeconds,
  handleCookResult,
  loadCookSession,
  newDraftId,
  removeCookTimer,
  resolveErrorMessage,
  saveCookSession,
  transitionCookTimerForStep,
  type RecipeCookAssistantMessage,
  type RecipeCookSessionState,
  type RecipeNotice,
} from './RecipeWorkspaceModel';
import {
  buildCookSessionV3Key,
  compareAndClearCookSession,
  loadOrMigrateCookSession,
  newCompletionRequestId,
  readCookSessionV3,
  saveCookSessionV3,
  toPersistedCookSessionV3,
  toRuntimeCookSession,
  type ActiveCookDescriptor,
  type RecipeCookSessionRuntime,
  type RecipeCookSessionScope,
  type RecipeCookSessionSourceRef,
} from './recipeCookSessionStorage';
import type { RecipeCardViewModel, RecipeWorkspaceView } from './workspaceModel';

export type RecipeCookReturnTarget = 'home' | 'foods' | 'recipes';
export type RecipeCookExitTarget = 'detail' | 'library' | 'source';

export type CookSessionResumePrompt = {
  pendingCard: RecipeCardViewModel;
  pendingPlanItemId: string | null;
  pendingReturnTarget: RecipeCookReturnTarget | null;
  pendingLaunch: CookLaunchContext | null;
};

function sourceRefForCook(
  planItemId: string | null,
  identity?: { date: string; mealType: CookLaunchContext['mealType'] } | null,
): RecipeCookSessionSourceRef {
  if (planItemId) return { kind: 'plan', foodPlanItemId: planItemId };
  return identity
    ? { kind: 'direct', date: identity.date, mealType: identity.mealType }
    : { kind: 'direct' };
}

function isValidPlanItemRowVersion(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1;
}

function planItemRowVersionFromLaunch(launch: CookLaunchContext | null | undefined, planItemId: string | null): number | null {
  if (!planItemId || !launch || launch.source.kind !== 'plan') return null;
  return isValidPlanItemRowVersion(launch.source.planItemRowVersion)
    ? launch.source.planItemRowVersion
    : null;
}

function resolveCompletionRequestId(
  session: RecipeCookSessionState | RecipeCookSessionRuntime,
  recipeId: string,
): string {
  if ('completionRequestId' in session && typeof session.completionRequestId === 'string' && session.completionRequestId) {
    return session.completionRequestId;
  }
  return `cook-legacy-${recipeId}`;
}

function resolvePlanItemRowVersion(
  session: RecipeCookSessionState | RecipeCookSessionRuntime,
): number | null {
  if ('planItemRowVersion' in session && isValidPlanItemRowVersion(session.planItemRowVersion)) {
    return session.planItemRowVersion;
  }
  return null;
}

const PERMANENT_REVERT_BLOCK_CODES = new Set([
  'recipe_cook_revert_expired',
  'recipe_cook_not_revertible',
  'recipe_cook_revert_forbidden',
  'recipe_cook_log_not_found',
  'recipe_cook_inventory_changed',
  'recipe_cook_target_changed',
]);

function extractCookApiErrorCode(reason: unknown): string | null {
  if (!isApiError(reason) || !reason.payload || typeof reason.payload !== 'object') {
    return null;
  }
  const payload = reason.payload as { detail?: unknown; code?: unknown };
  if (typeof payload.code === 'string' && payload.code.trim()) {
    return payload.code.trim();
  }
  if (payload.detail && typeof payload.detail === 'object') {
    const detail = payload.detail as { code?: unknown };
    if (typeof detail.code === 'string' && detail.code.trim()) {
      return detail.code.trim();
    }
  }
  return null;
}

export function useRecipeCookState(args: {
  cards: RecipeCardViewModel[];
  selectedCard: RecipeCardViewModel | null;
  view: RecipeWorkspaceView;
  setView: (view: RecipeWorkspaceView) => void;
  setSelectedRecipeId: (recipeId: string | null) => void;
  startRecipeId?: string | null;
  startFoodPlanItemId?: string | null;
  startRecipeReturnTarget?: RecipeCookReturnTarget | null;
  onStartRecipeHandled?: () => void;
  onCookReturnToSource?: (target: RecipeCookReturnTarget) => void;
  previewCookRecipe: (recipeId: string, payload: CookRecipePreviewRequest) => Promise<CookRecipePreviewResponse>;
  cookRecipe: (recipeId: string, payload: CookRecipeRequest) => Promise<CookRecipeResponse>;
  revertRecipeCookLog?: (cookLogId: string) => Promise<RevertRecipeCookLogResponse>;
  isCookingRecipe?: boolean;
  isRevertingCookLog?: boolean;
  showRecipeNotice: (notice: RecipeNotice) => void;
  /** Authenticated scope for v3 persistence. When absent, falls back to unscoped v2. */
  sessionScope?: RecipeCookSessionScope | null;
  launchContext?: CookLaunchContext | null;
  foodPlanItems?: FoodPlanItem[];
  /** Caller-verified unique Food id for the active recipe (required for legacy migration). */
  foodId?: string | null;
  ownershipVerified?: boolean;
  /** Navigate to the exact meal log created by this cook. */
  onViewMealLog?: (mealLogId: string) => void;
  /** Called after a successful complete cook when the user dismisses without viewing the meal. */
  onCookFinished?: () => void;
  /** Called after reverting a cook from the completion modal (should not open the deleted meal). */
  onCookReverted?: (recipeId: string) => void;
}) {
  const cookTimerMinuteWheelRef = useRef<HTMLDivElement | null>(null);
  const cookTimerSecondWheelRef = useRef<HTMLDivElement | null>(null);
  const previewCookRecipeRef = useRef(args.previewCookRecipe);
  const descriptorAtSessionStartRef = useRef<ActiveCookDescriptor | null>(null);
  const sessionKeyAtStartRef = useRef<string | null>(null);
  /** Blocks autosave immediately after a successful complete, before React state catches up. */
  const completionLockedRef = useRef(false);

  const [cookCard, setCookCard] = useState<RecipeCardViewModel | null>(null);
  const [cookPreview, setCookPreview] = useState<CookRecipePreviewResponse | null>(null);
  const [cookPreviewError, setCookPreviewError] = useState<string | null>(null);
  const [isCookPreviewLoading, setIsCookPreviewLoading] = useState(false);
  const [cookPreviewRequestVersion, setCookPreviewRequestVersion] = useState(0);
  const [cookSession, setCookSession] = useState<RecipeCookSessionState | RecipeCookSessionRuntime | null>(null);
  const [wasCookSessionRestored, setWasCookSessionRestored] = useState(false);
  const [isCookFinishOpen, setIsCookFinishOpen] = useState(false);
  const [isCookTimerCustomOpen, setIsCookTimerCustomOpen] = useState(false);
  const [cookTimerPicker, setCookTimerPicker] = useState({ minutes: 2, seconds: 0 });
  const [cookTimerJustStarted, setCookTimerJustStarted] = useState(false);
  const [cookReturnTarget, setCookReturnTarget] = useState<RecipeCookReturnTarget | null>(null);
  const [cookResumePrompt, setCookResumePrompt] = useState<CookSessionResumePrompt | null>(null);
  const [cookFinishStatusMessage, setCookFinishStatusMessage] = useState<string | null>(null);
  const [cookCompletionResult, setCookCompletionResult] = useState<{
    mealLogId: string;
    cookLogId: string;
    message: string;
    recipeTitle: string;
    revertibleUntil: string | null;
    canRevert: boolean;
  } | null>(null);
  const [cookRevertError, setCookRevertError] = useState<string | null>(null);
  const [isRevertingCookCompletion, setIsRevertingCookCompletion] = useState(false);
  const [cookTarget, setCookTarget] = useState<RecordMealTarget>({ kind: 'new' });
  const [cookSelectedCandidateId, setCookSelectedCandidateId] = useState<string | null>(null);
  const [cookCandidateMode, setCookCandidateMode] = useState<'none' | 'single' | 'multi'>('none');
  /** When date/meal type changes after a target was confirmed, force reconfirmation. */
  const [cookTargetNeedsReconfirm, setCookTargetNeedsReconfirm] = useState(false);

  const activeCookCard = cookCard ?? (args.view === 'cook' ? args.selectedCard : null);
  const cookSteps = activeCookCard?.recipe.steps.length
    ? activeCookCard.recipe.steps
    : activeCookCard
      ? [{ id: 'fallback-step', title: '', text: '这份菜谱还没有填写步骤，可以先按你的习惯完成烹饪。', icon: 'tip', summary: '', estimated_minutes: null, tip: '', key_points: [] }]
      : [];
  const currentCookStep = cookSteps[clampStepIndex(cookSession?.currentStepIndex ?? 0, Math.max(cookSteps.length, 1))] ?? null;
  const currentStepSuggestedSeconds = getStepSuggestedSeconds(currentCookStep);
  const activeTimer = cookSession?.timers.find((t) => t.id === cookSession.activeTimerId) ?? cookSession?.timers[0] ?? null;
  const cookTimerDisplaySeconds = activeTimer
    ? activeTimer.mode === 'countdown'
      ? Math.max((activeTimer.durationSeconds ?? 0) - activeTimer.seconds, 0)
      : activeTimer.seconds
    : 0;
  const cookTimerDurationSeconds = activeTimer?.durationSeconds ?? null;
  const cookTimerProgress = activeTimer && activeTimer.mode === 'countdown' && activeTimer.durationSeconds
    ? Math.min(Math.max(activeTimer.seconds / activeTimer.durationSeconds, 0), 1)
    : 0;
  const cookProgressPercent = cookSteps.length > 0 ? Math.round((((cookSession?.currentStepIndex ?? 0) + 1) / cookSteps.length) * 100) : 0;

  const cookCandidateQuery = useMealCandidateData({
    open: isCookFinishOpen && !cookCompletionResult,
    date: cookSession?.date ?? '',
    mealType: cookSession?.mealType ?? 'dinner',
  });
  const cookCandidates = cookCandidateQuery.candidates;
  const cookCandidatesFetched = cookCandidateQuery.query.isFetched;
  const cookCandidateIdsKey = cookCandidates
    .map((candidate) => `${candidate.meal_log_id}:${candidate.row_version}`)
    .join(',');

  const cookSubmitDisabled =
    args.isCookingRecipe
    || isCookPreviewLoading
    || Boolean(cookPreviewError)
    || !cookPreview
    || !cookSession
    || cookTargetNeedsReconfirm
    || (isCookFinishOpen && !cookCandidatesFetched);

  useEffect(() => {
    previewCookRecipeRef.current = args.previewCookRecipe;
  }, [args.previewCookRecipe]);

  // Authoritative candidates for finish-dialog target; date/meal type changes rederive defaults.
  useEffect(() => {
    if (!isCookFinishOpen || cookCompletionResult) {
      setCookTarget({ kind: 'new' });
      setCookSelectedCandidateId(null);
      setCookCandidateMode('none');
      setCookTargetNeedsReconfirm(false);
      return;
    }
    if (!cookSession || !cookCandidatesFetched) return;
    const presentation = deriveCandidatePresentation(cookCandidates, cookSession.mealType);
    setCookTarget(presentation.target);
    setCookSelectedCandidateId(presentation.selectedCandidateId);
    setCookCandidateMode(presentation.mode);
    setCookTargetNeedsReconfirm(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    isCookFinishOpen,
    cookCompletionResult,
    cookSession?.date,
    cookSession?.mealType,
    cookCandidateIdsKey,
    cookCandidatesFetched,
  ]);

  // Keep planItemRowVersion synchronized with live foodPlanItems after a cook revert restores the plan.
  const activeSessionPlanItemId = cookSession?.planItemId ?? null;
  const activeSessionPlanRowVersion = cookSession ? resolvePlanItemRowVersion(cookSession) : null;
  useEffect(() => {
    if (!activeSessionPlanItemId || !args.foodPlanItems?.length) return;
    const livePlan = args.foodPlanItems.find((item) => item.id === activeSessionPlanItemId);
    if (!livePlan) return;
    if (livePlan.status === 'planned' && livePlan.row_version !== activeSessionPlanRowVersion) {
      setCookSession((current) => {
        if (!current || current.planItemId !== activeSessionPlanItemId) return current;
        if ('planItemRowVersion' in current && current.planItemRowVersion === livePlan.row_version) {
          return current;
        }
        return {
          ...current,
          completionRequestId:
            'completionRequestId' in current ? current.completionRequestId : newCompletionRequestId(),
          source: 'plan',
          planItemRowVersion: livePlan.row_version,
        };
      });
    }
  }, [activeSessionPlanItemId, activeSessionPlanRowVersion, args.foodPlanItems]);

  useEffect(() => {
    if (!activeCookCard || !cookSession) {
      setCookPreview(null);
      setCookPreviewError(null);
      setIsCookPreviewLoading(false);
      return;
    }
    if (!Number.isFinite(Number(cookSession.servings)) || Number(cookSession.servings) <= 0) {
      setCookPreview(null);
      setCookPreviewError('份量必须大于 0。');
      setIsCookPreviewLoading(false);
      return;
    }

    let ignore = false;
    setIsCookPreviewLoading(true);
    setCookPreviewError(null);
    const payload = buildCookPreviewPayload({
      servings: cookSession.servings,
      allowPartialInventoryDeduction: true,
    });
    const timer = window.setTimeout(() => {
      previewCookRecipeRef.current(activeCookCard.recipe.id, payload)
        .then((response) => {
          if (ignore) return;
          setCookPreview(response);
          setCookPreviewError(null);
        })
        .catch((reason) => {
          if (ignore) return;
          setCookPreview(null);
          setCookPreviewError(resolveErrorMessage(reason, '扣减预览失败'));
        })
        .finally(() => {
          if (!ignore) {
            setIsCookPreviewLoading(false);
          }
        });
    }, 250);

    return () => {
      ignore = true;
      window.clearTimeout(timer);
    };
  }, [activeCookCard?.recipe.id, cookSession?.servings, cookPreviewRequestVersion]);

  useEffect(() => {
    if (args.view !== 'cook' || !activeCookCard || !cookSession) return;
    // After a successful complete, never rewrite the cleared session/descriptor.
    if (completionLockedRef.current || cookCompletionResult) return;
    const scope = args.sessionScope;
    if (scope) {
      const runtime = cookSession as RecipeCookSessionRuntime;
      const persisted = toPersistedCookSessionV3({
        ...runtime,
        completionRequestId:
          'completionRequestId' in runtime && typeof runtime.completionRequestId === 'string'
            ? runtime.completionRequestId
            : `cook-missing-${activeCookCard.recipe.id}`,
        source:
          'source' in runtime && (runtime.source === 'plan' || runtime.source === 'direct')
            ? runtime.source
            : runtime.planItemId
              ? 'plan'
              : 'direct',
        planItemRowVersion:
          'planItemRowVersion' in runtime && isValidPlanItemRowVersion(runtime.planItemRowVersion)
            ? runtime.planItemRowVersion
            : null,
      });
      const descriptor = saveCookSessionV3({
        scope,
        recipeId: activeCookCard.recipe.id,
        session: persisted,
      });
      if (descriptor) {
        descriptorAtSessionStartRef.current = descriptor;
        sessionKeyAtStartRef.current = buildCookSessionV3Key(
          scope,
          activeCookCard.recipe.id,
          sourceRefForCook(persisted.planItemId, persisted),
        );
      }
      return;
    }
    saveCookSession(activeCookCard.recipe.id, cookSession as RecipeCookSessionState);
  }, [args.view, activeCookCard, cookSession, args.sessionScope, cookCompletionResult]);

  useEffect(() => {
    if (args.view !== 'cook' || !cookSession) return;
    if (completionLockedRef.current || cookCompletionResult) return;
    const hasRunningTimer = cookSession.timers.some((t) => t.running);
    if (!hasRunningTimer) return;
    const timer = window.setInterval(() => {
      setCookSession((current) => {
        if (!current || completionLockedRef.current) return current;
        const { timers, newlyFinishedTimerId } = advanceCookTimers(current.timers);
        return { ...current, timers, activeTimerId: newlyFinishedTimerId ?? current.activeTimerId };
      });
    }, 1000);
    return () => window.clearInterval(timer);
  }, [args.view, cookSession?.timers.some((t) => t.running), cookCompletionResult]);

  useEffect(() => {
    if (!cookTimerJustStarted) return;
    const timer = window.setTimeout(() => setCookTimerJustStarted(false), 700);
    return () => window.clearTimeout(timer);
  }, [cookTimerJustStarted]);

  useEffect(() => {
    if (!isCookTimerCustomOpen) return;
    window.requestAnimationFrame(() => {
      cookTimerMinuteWheelRef.current?.scrollTo({ top: Math.max(cookTimerPicker.minutes * 38 - 52, 0), behavior: 'auto' });
      cookTimerSecondWheelRef.current?.scrollTo({ top: Math.max(cookTimerPicker.seconds * 38 - 52, 0), behavior: 'auto' });
    });
  }, [isCookTimerCustomOpen, cookTimerPicker.minutes, cookTimerPicker.seconds]);

  function beginCookSession(argsOpen: {
    card: RecipeCardViewModel;
    planItemId: string | null;
    returnTarget?: RecipeCookReturnTarget | null;
    launch?: CookLaunchContext | null;
    forceNew?: boolean;
    skipResumePrompt?: boolean;
  }) {
    const { card, planItemId, returnTarget, launch, forceNew, skipResumePrompt } = argsOpen;
    const scope = args.sessionScope;

    if (scope) {
      const source = sourceRefForCook(planItemId, launch);
      if (forceNew) {
        const sessionKey = buildCookSessionV3Key(scope, card.recipe.id, source);
        const current = readCookSessionV3(resolveSafeStorage(), sessionKey);
        if (current.kind === 'ready') {
          compareAndClearCookSession({
            scope,
            expectedDescriptor: {
              version: 1,
              recipeId: card.recipe.id,
              foodPlanItemId: planItemId,
              savedAt: current.bundle.savedAt,
            },
            expectedSessionKey: sessionKey,
          });
        }
      }

      const loaded = loadOrMigrateCookSession({
        scope,
        recipe: card.recipe,
        foodId: args.foodId ?? '',
        source,
        planItemRowVersion: planItemRowVersionFromLaunch(launch, planItemId),
        ownershipVerified: Boolean(args.ownershipVerified && args.foodId),
        launch:
          forceNew || !launch
            ? launch
              ? { date: launch.date, mealType: launch.mealType, servings: launch.servings }
              : undefined
            : { date: launch.date, mealType: launch.mealType, servings: launch.servings },
      });

      if (loaded.restored && !forceNew && !skipResumePrompt) {
        setCookResumePrompt({
          pendingCard: card,
          pendingPlanItemId: planItemId,
          pendingReturnTarget: returnTarget ?? null,
          pendingLaunch: launch ?? null,
        });
        return;
      }

      // Restored sessions keep date/meal/servings/timers/feedback/request ID.
      // New sessions may already be seeded via launch in loadOrMigrate.
      const runtime = toRuntimeCookSession(loaded.session);
      descriptorAtSessionStartRef.current = loaded.descriptor;
      sessionKeyAtStartRef.current = loaded.sessionKey;

      args.setSelectedRecipeId(card.recipe.id);
      setCookCard(card);
      setCookReturnTarget(returnTarget ?? null);
      completionLockedRef.current = false;
      setCookSession(runtime);
      setWasCookSessionRestored(loaded.restored);
      setIsCookFinishOpen(false);
      setCookFinishStatusMessage(null);
      setCookCompletionResult(null);
      setCookPreview(null);
      setCookPreviewError(null);
      setCookPreviewRequestVersion((current) => current + 1);
      setCookResumePrompt(null);
      args.setView('cook');
      window.requestAnimationFrame(() => {
        window.scrollTo({ top: 0, left: 0, behavior: 'auto' });
      });
      return;
    }

    const loaded = loadCookSession(card.recipe, planItemId);
    args.setSelectedRecipeId(card.recipe.id);
    setCookCard(card);
    setCookReturnTarget(returnTarget ?? null);
    setCookSession(loaded.session);
    setWasCookSessionRestored(loaded.restored);
    setIsCookFinishOpen(false);
    setCookPreview(null);
    setCookPreviewError(null);
    setCookPreviewRequestVersion((current) => current + 1);
    args.setView('cook');
    window.requestAnimationFrame(() => {
      window.scrollTo({ top: 0, left: 0, behavior: 'auto' });
    });
  }

  function openCook(card: RecipeCardViewModel, planItemId?: string, returnTarget?: RecipeCookReturnTarget | null) {
    beginCookSession({
      card,
      planItemId: planItemId ?? null,
      returnTarget: returnTarget ?? null,
      launch: args.launchContext ?? null,
    });
  }

  function continueSavedCook() {
    if (!cookResumePrompt || !args.sessionScope) return;
    beginCookSession({
      card: cookResumePrompt.pendingCard,
      planItemId: cookResumePrompt.pendingPlanItemId,
      returnTarget: cookResumePrompt.pendingReturnTarget,
      launch: cookResumePrompt.pendingLaunch,
      skipResumePrompt: true,
    });
  }

  function restartSavedCook() {
    if (!cookResumePrompt) return;
    beginCookSession({
      card: cookResumePrompt.pendingCard,
      planItemId: cookResumePrompt.pendingPlanItemId,
      returnTarget: cookResumePrompt.pendingReturnTarget,
      launch: cookResumePrompt.pendingLaunch,
      forceNew: true,
    });
  }

  function dismissCookResumePrompt() {
    setCookResumePrompt(null);
  }

  useEffect(() => {
    if (!args.startRecipeId) return;
    const targetCard = args.cards.find((card) => card.recipe.id === args.startRecipeId);
    if (!targetCard) return;
    beginCookSession({
      card: targetCard,
      planItemId: args.startFoodPlanItemId ?? null,
      returnTarget: args.startRecipeReturnTarget ?? null,
      launch: args.launchContext ?? null,
    });
    args.onStartRecipeHandled?.();
    // Intentionally only react to start ids; cards identity is resolved inside.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [args.cards, args.startFoodPlanItemId, args.startRecipeId, args.startRecipeReturnTarget]);

  function closeCookDialog() {
    setCookCard(null);
    setCookReturnTarget(null);
    setCookSession(null);
    setWasCookSessionRestored(false);
    setIsCookFinishOpen(false);
    setCookFinishStatusMessage(null);
    setCookCompletionResult(null);
    setCookPreview(null);
    setCookPreviewError(null);
    completionLockedRef.current = false;
    descriptorAtSessionStartRef.current = null;
    sessionKeyAtStartRef.current = null;
  }

  function pauseAllCookTimers(
    session: RecipeCookSessionState | RecipeCookSessionRuntime,
  ): RecipeCookSessionState | RecipeCookSessionRuntime {
    return {
      ...session,
      timers: session.timers.map((timer) => {
        const advanced = advanceCookTimers([timer]).timers[0] ?? timer;
        return { ...advanced, running: false, lastTickedAt: null };
      }),
    };
  }

  function updateCookSession(patch: Partial<RecipeCookSessionState | RecipeCookSessionRuntime>) {
    setCookSession((current) => {
      if (!current) return current;
      return { ...current, ...patch };
    });
    // Date/meal type changes invalidate the previously confirmed meal target.
    // Reconfirmation happens after candidates refetch for the new date/type.
    if (patch.date !== undefined || patch.mealType !== undefined) {
      setCookTargetNeedsReconfirm(true);
      setCookTarget({ kind: 'new' });
      setCookSelectedCandidateId(null);
      setCookCandidateMode('none');
    }
  }

  function setCookMealTarget(target: RecordMealTarget, selectedCandidateId: string | null = null) {
    setCookTarget(target);
    setCookSelectedCandidateId(selectedCandidateId);
    setCookTargetNeedsReconfirm(false);
  }

  function selectCookTimerDuration(seconds: number | null) {
    setCookSession((current) => {
      if (!current) return current;
      const nextTimers = current.timers.map((t) => {
        if (t.id !== current.activeTimerId) return t;
        return {
          ...t,
          mode: seconds ? ('countdown' as const) : ('countup' as const),
          durationSeconds: seconds,
          seconds: 0,
          running: false,
          lastTickedAt: null,
        };
      });
      return { ...current, timers: nextTimers };
    });
  }

  function openCustomCookTimer() {
    const duration = activeTimer?.durationSeconds ?? currentStepSuggestedSeconds ?? 120;
    setCookTimerPicker({
      minutes: Math.min(Math.floor(duration / 60), 59),
      seconds: duration % 60,
    });
    setIsCookTimerCustomOpen((current) => !current);
  }

  function confirmCustomCookTimer() {
    const duration = cookTimerPicker.minutes * 60 + cookTimerPicker.seconds;
    if (duration <= 0) return;
    setCookSession((current) => {
      if (!current) return current;
      const nextTimers = current.timers.map((t) => {
        if (t.id !== current.activeTimerId) return t;
        return {
          ...t,
          mode: 'countdown' as const,
          durationSeconds: duration,
          seconds: 0,
          running: true,
          lastTickedAt: Date.now(),
        };
      });
      return { ...current, timers: nextTimers };
    });
    setIsCookTimerCustomOpen(false);
    setCookTimerJustStarted(true);
  }

  function toggleCookTimer() {
    setCookSession((current) => {
      if (!current) return current;
      const nextTimers = current.timers.map((t) => {
        if (t.id !== current.activeTimerId) return t;
        if (t.running) {
          const advanced = advanceCookTimers([t]).timers[0] ?? t;
          return { ...advanced, running: false, lastTickedAt: null };
        } else {
          const duration = t.durationSeconds ?? (t.id === 'default-timer' ? currentStepSuggestedSeconds : null);
          const isCountdownFinished = Boolean(duration && t.mode === 'countdown' && t.seconds >= duration);
          return {
            ...t,
            mode: duration ? ('countdown' as const) : ('countup' as const),
            durationSeconds: duration,
            seconds: isCountdownFinished ? 0 : t.seconds,
            running: true,
            lastTickedAt: Date.now(),
          };
        }
      });
      return { ...current, timers: nextTimers };
    });
    setCookTimerJustStarted(true);
  }

  function resetCookTimer() {
    setCookSession((current) => {
      if (!current) return current;
      const nextTimers = current.timers.map((t) => {
        if (t.id !== current.activeTimerId) return t;
        return {
          ...t,
          seconds: 0,
          running: false,
          lastTickedAt: null,
        };
      });
      return { ...current, timers: nextTimers };
    });
  }

  function addCookTimerSeconds(seconds: number) {
    addTimerSecondsById(undefined, seconds);
  }

  function addTimer(mode: 'countup' | 'countdown', durationSeconds: number | null, name?: string) {
    setCookSession((current) => {
      if (!current) return current;
      const newId = `timer-${Date.now()}-${Math.random().toString(16).slice(2, 6)}`;
      const timerName = name || getNextManualTimerName(current.timers);
      const newTimer = {
        id: newId,
        name: timerName,
        seconds: 0,
        running: false,
        lastTickedAt: null,
        mode,
        durationSeconds,
        source: 'manual' as const,
        stepId: null,
      };
      return {
        ...current,
        timers: [...current.timers, newTimer],
        activeTimerId: newId,
      };
    });
  }

  function startTimerById(id?: string) {
    setCookSession((current) => {
      if (!current) return current;
      const targetId = id && current.timers.some((timer) => timer.id === id) ? id : current.activeTimerId;
      const nextTimers = current.timers.map((t) => {
        if (t.id !== targetId) return t;
        const duration = t.durationSeconds ?? (t.id === current.activeTimerId ? currentStepSuggestedSeconds : null);
        const isCountdownFinished = Boolean(duration && t.mode === 'countdown' && t.seconds >= duration);
        return {
          ...t,
          mode: duration ? ('countdown' as const) : ('countup' as const),
          durationSeconds: duration,
          seconds: isCountdownFinished ? 0 : t.seconds,
          running: true,
          lastTickedAt: Date.now(),
        };
      });
      return { ...current, timers: nextTimers, activeTimerId: targetId };
    });
    setCookTimerJustStarted(true);
  }

  function pauseTimerById(id?: string) {
    setCookSession((current) => {
      if (!current) return current;
      const targetId = id && current.timers.some((timer) => timer.id === id) ? id : current.activeTimerId;
      const nextTimers = current.timers.map((t) => {
        if (t.id !== targetId) return t;
        const advanced = advanceCookTimers([t]).timers[0] ?? t;
        return { ...advanced, running: false, lastTickedAt: null };
      });
      return { ...current, timers: nextTimers, activeTimerId: targetId };
    });
  }

  function resetTimerById(id?: string) {
    setCookSession((current) => {
      if (!current) return current;
      const targetId = id && current.timers.some((timer) => timer.id === id) ? id : current.activeTimerId;
      const nextTimers = current.timers.map((t) => (t.id === targetId ? { ...t, seconds: 0, running: false, lastTickedAt: null } : t));
      return { ...current, timers: nextTimers, activeTimerId: targetId };
    });
  }

  function addTimerSecondsById(id: string | undefined, seconds: number) {
    setCookSession((current) => {
      if (!current || seconds === 0) return current;
      const targetId = id && current.timers.some((timer) => timer.id === id) ? id : current.activeTimerId;
      const nextTimers = current.timers.map((t) => {
        if (t.id !== targetId || t.mode !== 'countdown') return t;
        const duration = t.durationSeconds ?? 0;
        return {
          ...t,
          durationSeconds: Math.max(duration + seconds, seconds),
        };
      });
      return { ...current, timers: nextTimers, activeTimerId: targetId };
    });
  }

  function setTimerById(id: string | undefined, seconds: number, name?: string) {
    setCookSession((current) => {
      if (!current || seconds <= 0) return current;
      const targetId = id && current.timers.some((timer) => timer.id === id) ? id : current.activeTimerId;
      const nextTimers = current.timers.map((t) => {
        if (t.id !== targetId) return t;
        return {
          ...t,
          name: name?.trim() || t.name,
          mode: 'countdown' as const,
          durationSeconds: seconds,
          seconds: 0,
          running: true,
          lastTickedAt: Date.now(),
        };
      });
      return { ...current, timers: nextTimers, activeTimerId: targetId };
    });
    setCookTimerJustStarted(true);
  }

  function quickToggleStepTimer(stepId: string, durationSeconds: number, stepTitle: string) {
    if (durationSeconds <= 0) return;
    const matchedBefore = cookSession?.timers.find(
      (timer) =>
        timer.stepId === stepId ||
        (timer.source === 'step' && timer.name === stepTitle && timer.durationSeconds === durationSeconds),
    );
    const willStart = !matchedBefore?.running;
    setCookSession((current) => {
      if (!current) return current;
      const existing = current.timers.find(
        (timer) =>
          timer.stepId === stepId ||
          (timer.source === 'step' && timer.name === stepTitle && timer.durationSeconds === durationSeconds),
      );
      if (existing) {
        if (existing.running) {
          const nextTimers = current.timers.map((timer) => {
            if (timer.id !== existing.id) return timer;
            const advanced = advanceCookTimers([timer]).timers[0] ?? timer;
            return { ...advanced, running: false, lastTickedAt: null };
          });
          return { ...current, timers: nextTimers, activeTimerId: existing.id };
        }
        const isDone = Boolean(
          existing.mode === 'countdown' &&
            existing.durationSeconds &&
            existing.seconds >= existing.durationSeconds,
        );
        const shouldReset = existing.mode !== 'countdown' || isDone;
        const nextTimers = current.timers.map((timer) =>
          timer.id === existing.id
            ? {
                ...timer,
                mode: 'countdown' as const,
                durationSeconds:
                  existing.mode === 'countdown' && existing.durationSeconds
                    ? existing.durationSeconds
                    : durationSeconds,
                seconds: shouldReset ? 0 : timer.seconds,
                source: 'step' as const,
                stepId,
                running: true,
                lastTickedAt: Date.now(),
              }
            : timer,
        );
        return { ...current, timers: nextTimers, activeTimerId: existing.id };
      }

      const active = current.timers.find((timer) => timer.id === current.activeTimerId);
      const canReuseActive = Boolean(
        active &&
          !active.running &&
          active.seconds === 0 &&
          (!active.stepId || active.stepId === stepId),
      );
      if (canReuseActive && active) {
        const nextTimers = current.timers.map((timer) =>
          timer.id === active.id
            ? {
                ...timer,
                name: stepTitle,
                mode: 'countdown' as const,
                durationSeconds,
                seconds: 0,
                source: 'step' as const,
                stepId,
                running: true,
                lastTickedAt: Date.now(),
              }
            : timer,
        );
        return { ...current, timers: nextTimers, activeTimerId: active.id };
      }

      const newId = `timer-step-${Date.now()}-${Math.random().toString(16).slice(2, 6)}`;
      const newTimer = {
        id: newId,
        name: stepTitle,
        seconds: 0,
        running: true,
        lastTickedAt: Date.now(),
        mode: 'countdown' as const,
        durationSeconds,
        source: 'step' as const,
        stepId,
      };
      return {
        ...current,
        timers: [...current.timers, newTimer],
        activeTimerId: newId,
      };
    });
    if (willStart) {
      setCookTimerJustStarted(true);
    }
  }

  function deleteTimer(id: string) {
    setCookSession((current) => {
      if (!current) return current;
      const next = removeCookTimer(current.timers, current.activeTimerId, id);
      return {
        ...current,
        timers: next.timers,
        activeTimerId: next.activeTimerId,
      };
    });
  }

  function setCookAssistantMessages(messages: RecipeCookAssistantMessage[]) {
    setCookSession((current) => {
      if (!current) return current;
      return { ...current, aiAssistantMessages: messages.slice(-40) };
    });
  }

  function selectTimer(id: string) {
    updateCookSession({ activeTimerId: id });
  }

  function toggleTimerById(id: string) {
    setCookSession((current) => {
      if (!current) return current;
      const nextTimers = current.timers.map((t) => {
        if (t.id !== id) return t;
        if (t.running) {
          const advanced = advanceCookTimers([t]).timers[0] ?? t;
          return { ...advanced, running: false, lastTickedAt: null };
        }
        const isDone = Boolean(
          t.mode === 'countdown' && t.durationSeconds && t.seconds >= t.durationSeconds,
        );
        return { ...t, seconds: isDone ? 0 : t.seconds, running: true, lastTickedAt: Date.now() };
      });
      return { ...current, timers: nextTimers };
    });
  }

  function transitionToStep(current: RecipeCookSessionState | RecipeCookSessionRuntime, nextStepIndex: number) {
    return transitionCookTimerForStep({
      timers: current.timers,
      activeTimerId: current.activeTimerId,
      currentStepIndex: current.currentStepIndex,
      nextStepIndex,
      nextStep: cookSteps[nextStepIndex],
      newTimerId: `timer-${Date.now()}-${Math.random().toString(16).slice(2, 6)}`,
    });
  }

  function jumpToCookStep(index: number) {
    const nextStepIndex = clampStepIndex(index, Math.max(cookSteps.length, 1));
    setCookSession((current) => {
      if (!current) return current;
      const { timers: nextTimers, activeTimerId: nextActiveId } = transitionToStep(current, nextStepIndex);
      return {
        ...current,
        currentStepIndex: nextStepIndex,
        timers: nextTimers,
        activeTimerId: nextActiveId,
      };
    });
  }

  function clearScopedSessionIfMatches() {
    const scope = args.sessionScope;
    const expectedDescriptor = descriptorAtSessionStartRef.current;
    const expectedSessionKey = sessionKeyAtStartRef.current;
    if (scope && expectedDescriptor && expectedSessionKey) {
      compareAndClearCookSession({
        scope,
        expectedDescriptor,
        expectedSessionKey,
      });
    }
  }

  function resetActiveCookSession() {
    if (!activeCookCard) return;
    const planItemId = cookSession?.planItemId ?? null;
    const scope = args.sessionScope;
    if (scope) {
      clearScopedSessionIfMatches();
      const source = sourceRefForCook(planItemId, cookSession ?? args.launchContext);
      const resetPlanItemRowVersion =
        planItemRowVersionFromLaunch(args.launchContext, planItemId)
        ?? (cookSession ? resolvePlanItemRowVersion(cookSession) : null);
      const loaded = loadOrMigrateCookSession({
        scope,
        recipe: activeCookCard.recipe,
        foodId: args.foodId ?? '',
        source,
        planItemRowVersion: resetPlanItemRowVersion,
        ownershipVerified: false,
        launch: args.launchContext
          ? {
              date: args.launchContext.date,
              mealType: args.launchContext.mealType,
              servings: args.launchContext.servings,
            }
          : undefined,
      });
      // Force a brand-new session after explicit reset: abandon current then create defaults.
      const runtime = toRuntimeCookSession(loaded.session);
      // Replace completion ID and progress by building fresh if restored old data snuck in.
      if (loaded.restored) {
        compareAndClearCookSession({
          scope,
          expectedDescriptor: loaded.descriptor,
          expectedSessionKey: loaded.sessionKey,
        });
        const fresh = loadOrMigrateCookSession({
          scope,
          recipe: activeCookCard.recipe,
          foodId: args.foodId ?? '',
          source,
          planItemRowVersion: resetPlanItemRowVersion,
          ownershipVerified: false,
          launch: args.launchContext
            ? {
                date: args.launchContext.date,
                mealType: args.launchContext.mealType,
                servings: args.launchContext.servings,
              }
            : undefined,
        });
        descriptorAtSessionStartRef.current = fresh.descriptor;
        sessionKeyAtStartRef.current = fresh.sessionKey;
        setCookSession(toRuntimeCookSession(fresh.session));
      } else {
        descriptorAtSessionStartRef.current = loaded.descriptor;
        sessionKeyAtStartRef.current = loaded.sessionKey;
        setCookSession(runtime);
      }
      setWasCookSessionRestored(false);
      setIsCookFinishOpen(false);
      setCookFinishStatusMessage(null);
      setCookCompletionResult(null);
      return;
    }

    const nextSession = buildDefaultCookSession(activeCookCard.recipe, planItemId);
    setCookSession(nextSession);
    setWasCookSessionRestored(false);
    setIsCookFinishOpen(false);
    setCookFinishStatusMessage(null);
    setCookCompletionResult(null);
    clearCookSession(activeCookCard.recipe.id, planItemId);
  }

  function exitCookMode(target: RecipeCookExitTarget = 'detail') {
    setIsCookFinishOpen(false);
    setCookSession((current) => {
      if (!current) return current;
      const nextTimers = current.timers.map((t) => {
        const advanced = advanceCookTimers([t]).timers[0] ?? t;
        return { ...advanced, running: false, lastTickedAt: null };
      });
      const nextSession = { ...current, timers: nextTimers };
      if (activeCookCard) {
        const scope = args.sessionScope;
        if (scope && 'completionRequestId' in nextSession) {
          const descriptor = saveCookSessionV3({
            scope,
            recipeId: activeCookCard.recipe.id,
            session: toPersistedCookSessionV3(nextSession as RecipeCookSessionRuntime),
          });
          if (descriptor) {
            descriptorAtSessionStartRef.current = descriptor;
            sessionKeyAtStartRef.current = buildCookSessionV3Key(
              scope,
              activeCookCard.recipe.id,
              sourceRefForCook(nextSession.planItemId, nextSession),
            );
          }
        } else {
          saveCookSession(activeCookCard.recipe.id, nextSession as RecipeCookSessionState);
        }
      }
      return nextSession;
    });
    setCookCard(null);
    if (target === 'source' && cookReturnTarget) {
      args.setView('library');
      args.onCookReturnToSource?.(cookReturnTarget);
      setCookReturnTarget(null);
      return;
    }
    setCookReturnTarget(null);
    args.setView(target === 'source' ? 'library' : target);
  }

  function toggleCookIngredient(itemId: string) {
    setCookSession((current) => {
      if (!current) return current;
      const checked = new Set(current.checkedIngredientIds);
      if (checked.has(itemId)) {
        checked.delete(itemId);
      } else {
        checked.add(itemId);
      }
      return { ...current, checkedIngredientIds: [...checked] };
    });
  }

  function toggleCookSubstep(stepKey: string, substepIndex: number) {
    if (!stepKey || !Number.isInteger(substepIndex) || substepIndex < 0) return;
    setCookSession((current) => {
      if (!current) return current;
      const prevMap = current.checkedSubstepKeys ?? {};
      const prevSet = new Set(prevMap[stepKey] ?? []);
      if (prevSet.has(substepIndex)) {
        prevSet.delete(substepIndex);
      } else {
        prevSet.add(substepIndex);
      }
      const nextIndices = [...prevSet].sort((a, b) => a - b);
      const nextMap = { ...prevMap };
      if (nextIndices.length > 0) {
        nextMap[stepKey] = nextIndices;
      } else {
        delete nextMap[stepKey];
      }
      return { ...current, checkedSubstepKeys: nextMap };
    });
  }

  function startInlineStepTimer(durationSeconds: number, label: string) {
    if (!Number.isFinite(durationSeconds) || durationSeconds <= 0) return;
    const cleanSeconds = Math.max(5, Math.round(durationSeconds));
    const timerName = label.trim() ? label.trim().slice(0, 28) : `${Math.round(cleanSeconds / 60)} 分钟计时`;
    setCookSession((current) => {
      if (!current) return current;
      const existing = current.timers.find(
        (timer) =>
          timer.mode === 'countdown' &&
          timer.durationSeconds === cleanSeconds &&
          timer.name === timerName,
      );
      if (existing) {
        if (existing.running) {
          return { ...current, activeTimerId: existing.id };
        }
        const isDone = existing.durationSeconds !== null && existing.seconds >= existing.durationSeconds;
        return {
          ...current,
          activeTimerId: existing.id,
          timers: current.timers.map((timer) =>
            timer.id === existing.id
              ? {
                  ...timer,
                  seconds: isDone ? 0 : timer.seconds,
                  running: true,
                  lastTickedAt: Date.now(),
                }
              : timer,
          ),
        };
      }
      const active = current.timers.find((timer) => timer.id === current.activeTimerId);
      const canReuseActive = Boolean(
        active &&
          !active.running &&
          active.seconds === 0 &&
          active.source === 'manual',
      );
      if (canReuseActive && active) {
        return {
          ...current,
          activeTimerId: active.id,
          timers: current.timers.map((timer) =>
            timer.id === active.id
              ? {
                  ...timer,
                  name: timerName,
                  mode: 'countdown' as const,
                  durationSeconds: cleanSeconds,
                  seconds: 0,
                  running: true,
                  lastTickedAt: Date.now(),
                }
              : timer,
          ),
        };
      }
      const createdId = newDraftId('timer');
      return {
        ...current,
        activeTimerId: createdId,
        timers: [
          ...current.timers,
          {
            id: createdId,
            name: timerName,
            seconds: 0,
            running: true,
            lastTickedAt: Date.now(),
            mode: 'countdown' as const,
            durationSeconds: cleanSeconds,
            source: 'manual' as const,
            stepId: null,
          },
        ],
      };
    });
    setCookTimerJustStarted(true);
  }

  function completeCurrentCookStepAndContinue() {
    if (!currentCookStep || !cookSession) return;
    const isLastStep = cookSession.currentStepIndex >= cookSteps.length - 1;
    setCookSession((current) => {
      if (!current) return current;
      const completed = new Set(current.completedStepIds);
      completed.add(currentCookStep.id);
      const nextStepIndex = isLastStep ? current.currentStepIndex : clampStepIndex(current.currentStepIndex + 1, Math.max(cookSteps.length, 1));
      const nextTimerState = isLastStep
        ? { timers: current.timers, activeTimerId: current.activeTimerId }
        : transitionToStep(current, nextStepIndex);
      return {
        ...current,
        completedStepIds: [...completed],
        currentStepIndex: nextStepIndex,
        timers: nextTimerState.timers,
        activeTimerId: nextTimerState.activeTimerId,
      };
    });
    if (isLastStep) {
      // Freeze timers while the finish wizard is open so autosave does not keep advancing.
      setCookSession((current) => (current ? pauseAllCookTimers(current) : current));
      setIsCookFinishOpen(true);
    }
  }

  function moveCookStep(delta: number) {
    setCookSession((current) => {
      if (!current) return current;
      const nextStepIndex = clampStepIndex(current.currentStepIndex + delta, Math.max(cookSteps.length, 1));
      const { timers: nextTimers, activeTimerId: nextActiveId } = transitionToStep(current, nextStepIndex);
      return {
        ...current,
        currentStepIndex: nextStepIndex,
        timers: nextTimers,
        activeTimerId: nextActiveId,
      };
    });
  }

  async function submitCookRecipe(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!activeCookCard || !cookSession) return;
    if (cookTargetNeedsReconfirm || (isCookFinishOpen && !cookCandidatesFetched)) {
      setCookFinishStatusMessage('请先确认要记入的餐次目标。');
      return;
    }
    setCookFinishStatusMessage(null);
    try {
      const completionRequestId = resolveCompletionRequestId(cookSession, activeCookCard.recipe.id);
      const livePlanForSubmit = cookSession.planItemId
        ? args.foodPlanItems?.find((item) => item.id === cookSession.planItemId)
        : undefined;
      const planItemRowVersion =
        livePlanForSubmit && livePlanForSubmit.status === 'planned'
          ? livePlanForSubmit.row_version
          : resolvePlanItemRowVersion(cookSession);
      const targetMealLogId =
        cookTarget.kind === 'existing' ? cookTarget.meal_log_id : null;
      const expectedMealLogRowVersion =
        cookTarget.kind === 'existing' ? cookTarget.expected_row_version : null;
      const response = await args.cookRecipe(
        activeCookCard.recipe.id,
        buildCookPayload({
          servings: cookSession.servings,
          date: cookSession.date,
          mealType: cookSession.mealType,
          planItemId: cookSession.planItemId,
          resultNote: cookSession.resultNote,
          adjustments: cookSession.adjustments,
          rating: cookSession.rating,
          completionRequestId,
          planItemRowVersion,
          allowPartialInventoryDeduction: true,
          targetMealLogId,
          expectedMealLogRowVersion,
        })
      );

      const result = handleCookResult(response, {
        clear: () => {
          // Cache invalidation is scheduled by the cook mutation; clear only after both IDs are present.
          if (args.sessionScope) {
            clearScopedSessionIfMatches();
          } else {
            clearCookSession(activeCookCard.recipe.id, cookSession.planItemId);
          }
        },
      });

      if (result === 'incomplete') {
        setCookFinishStatusMessage('完成记录不完整，请重试');
        args.showRecipeNotice({
          tone: 'danger',
          title: '完成记录不完整',
          message: '完成记录不完整，请重试',
        });
        return;
      }

      // Lock before any post-success state updates so a racing timer tick cannot rewrite storage.
      completionLockedRef.current = true;
      setCookSession((current) => (current ? pauseAllCookTimers(current) : current));

      const message = getCookCompletionMessage(response, {
        recipeTitle: activeCookCard.recipe.title,
        date: cookSession.date,
        mealType: cookSession.mealType,
      });
      setCookFinishStatusMessage('烹饪完成');
      setCookRevertError(null);
      setCookCompletionResult({
        mealLogId: response.meal_log_id as string,
        cookLogId: response.cook_log_id as string,
        message,
        recipeTitle: activeCookCard.recipe.title,
        revertibleUntil: response.revertible_until ?? null,
        canRevert: Boolean(response.can_revert),
      });
      args.setSelectedRecipeId(activeCookCard.recipe.id);
      args.showRecipeNotice({
        tone: 'success',
        title: '烹饪完成',
        message,
      });
    } catch (reason) {
      const errorCode = extractCookApiErrorCode(reason);
      if (isApiError(reason) && reason.status === 409 && errorCode === 'recipe_cook_reverted') {
        // The prior completion request was already committed and then reverted elsewhere;
        // rotate completionRequestId while keeping the user's form inputs so they can
        // re-submit cleanly. Refresh candidates and only gate on target reconfirmation
        // when selectable candidate meals actually exist (zero candidates keep 'new' enabled).
        const freshRequestId = newCompletionRequestId();
        const livePlan = cookSession.planItemId
          ? args.foodPlanItems?.find((item) => item.id === cookSession.planItemId && item.status === 'planned')
          : undefined;
        setCookSession((current) => {
          if (!current) return current;
          const nextPlanRowVersion = livePlan
            ? livePlan.row_version
            : current.planItemId
              ? null
              : null;
          if ('completionRequestId' in current) {
            return {
              ...current,
              completionRequestId: freshRequestId,
              planItemRowVersion: nextPlanRowVersion,
            };
          }
          return {
            ...current,
            completionRequestId: freshRequestId,
            source: current.planItemId ? 'plan' : 'direct',
            planItemRowVersion: nextPlanRowVersion,
          };
        });
        const refetched = await cookCandidateQuery.query.refetch();
        const latestCandidates = refetched.data ?? cookCandidates;
        const presentation = deriveCandidatePresentation(latestCandidates, cookSession.mealType);
        setCookTarget(presentation.target);
        setCookSelectedCandidateId(presentation.selectedCandidateId);
        setCookCandidateMode(presentation.mode);
        setCookTargetNeedsReconfirm(latestCandidates.length > 0);
        const message = resolveErrorMessage(
          reason,
          latestCandidates.length > 0
            ? '上次做菜记录已被撤销，已为你生成新提交编号，请核对目标餐次后重新确认完成。'
            : '上次做菜记录已被撤销，已为你生成新提交编号，可直接重新确认完成。',
        );
        setCookFinishStatusMessage(message);
        args.showRecipeNotice({ tone: 'danger', title: '上次做菜记录已撤销', message });
        return;
      }
      // Completion failure preserves session and descriptor for retry with the same completion_request_id.
      const message = resolveErrorMessage(reason, '完成烹饪失败');
      setCookFinishStatusMessage(message);
      args.showRecipeNotice({ tone: 'danger', title: '完成烹饪失败', message });
    }
  }

  function dismissCookCompletion(options?: { viewMeal?: boolean; reverted?: boolean }) {
    const result = cookCompletionResult;
    const revertedRecipeId = activeCookCard?.recipe.id ?? '';
    // Belt-and-suspenders: clear any session that a racing write may have restored.
    if (result) {
      clearScopedSessionIfMatches();
      if (!args.sessionScope && activeCookCard) {
        clearCookSession(activeCookCard.recipe.id, cookSession?.planItemId ?? null);
      }
    }
    setCookCompletionResult(null);
    setCookFinishStatusMessage(null);
    setCookRevertError(null);
    setIsCookFinishOpen(false);
    if (result && options?.reverted) {
      closeCookDialog();
      if (args.onCookReverted) {
        args.onCookReverted(revertedRecipeId);
      } else {
        args.setView('detail');
      }
      return;
    }
    if (result && options?.viewMeal) {
      args.onViewMealLog?.(result.mealLogId);
      closeCookDialog();
      return;
    }
    if (result) {
      args.onCookFinished?.();
    }
    closeCookDialog();
    args.setView('detail');
  }

  async function revertCookCompletion() {
    if (!cookCompletionResult || !args.revertRecipeCookLog || isRevertingCookCompletion) {
      return;
    }
    const targetCookLogId = cookCompletionResult.cookLogId;
    setIsRevertingCookCompletion(true);
    setCookRevertError(null);
    try {
      await args.revertRecipeCookLog(targetCookLogId);
      args.showRecipeNotice({
        tone: 'success',
        title: '已撤销本次做菜',
        message: '已还原库存扣减、餐食记录与关联计划。',
      });
      dismissCookCompletion({ reverted: true });
    } catch (reason) {
      const errorCode = extractCookApiErrorCode(reason);
      if (errorCode && PERMANENT_REVERT_BLOCK_CODES.has(errorCode)) {
        setCookCompletionResult((current) =>
          current && current.cookLogId === targetCookLogId
            ? { ...current, canRevert: false }
            : current,
        );
      }
      const message = resolveErrorMessage(reason, '撤销本次做菜失败，请刷新后重试');
      setCookRevertError(message);
      args.showRecipeNotice({ tone: 'danger', title: '撤销失败', message });
    } finally {
      setIsRevertingCookCompletion(false);
    }
  }

  return {
    cookTimerMinuteWheelRef,
    cookTimerSecondWheelRef,
    activeCookCard,
    cookReturnTarget,
    cookPreview,
    cookPreviewError,
    isCookPreviewLoading,
    cookSession,
    setCookSession,
    wasCookSessionRestored,
    isCookFinishOpen,
    setIsCookFinishOpen,
    isCookTimerCustomOpen,
    setIsCookTimerCustomOpen,
    cookTimerPicker,
    setCookTimerPicker,
    cookTimerJustStarted,
    cookSteps,
    currentCookStep,
    currentStepSuggestedSeconds,
    cookTimerDisplaySeconds,
    cookTimerDurationSeconds,
    cookTimerProgress,
    cookProgressPercent,
    cookSubmitDisabled,
    cookFinishStatusMessage,
    cookCompletionResult,
    cookRevertError,
    isRevertingCookCompletion: isRevertingCookCompletion || Boolean(args.isRevertingCookLog),
    revertCookCompletion,
    cookCandidates,
    cookCandidateMode,
    cookSelectedCandidateId,
    cookTarget,
    cookTargetNeedsReconfirm,
    setCookMealTarget,
    openCook,
    closeCookDialog,
    updateCookSession,
    selectCookTimerDuration,
    openCustomCookTimer,
    confirmCustomCookTimer,
    toggleCookTimer,
    resetCookTimer,
    addCookTimerSeconds,
    jumpToCookStep,
    resetActiveCookSession,
    exitCookMode,
    toggleCookIngredient,
    toggleCookSubstep,
    startInlineStepTimer,
    completeCurrentCookStepAndContinue,
    moveCookStep,
    submitCookRecipe,
    dismissCookCompletion,
    timers: cookSession?.timers ?? [],
    activeTimerId: cookSession?.activeTimerId ?? '',
    addTimer,
    startTimerById,
    pauseTimerById,
    resetTimerById,
    addTimerSecondsById,
    setTimerById,
    quickToggleStepTimer,
    setCookAssistantMessages,
    deleteTimer,
    selectTimer,
    toggleTimerById,
    cookResumePrompt,
    continueSavedCook,
    restartSavedCook,
    dismissCookResumePrompt,
    clearScopedSessionIfMatches,
  };
}
