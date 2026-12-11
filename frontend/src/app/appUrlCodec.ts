import type { MealType } from '../api/types/meal';
import {
  initialNavigationState,
  type AppNavigationState,
  type EatBaseView,
  type EatTask,
} from './appNavigationModel';

export type DecodedNavigationUrl = {
  isRoot: boolean;
  recognized: boolean;
  state: AppNavigationState;
  canonicalUrl: string;
};

const VALID_MEAL_TYPES: ReadonlySet<MealType> = new Set([
  'breakfast',
  'lunch',
  'dinner',
  'snack',
]);
const DATE_KEY_PATTERN = /^\d{4}-\d{2}-\d{2}$/;
const PERIOD_PATTERN = /^\d{4}-\d{2}$/;
const POSITIVE_INT_PATTERN = /^[1-9]\d*$/;

function safeDecodeSegment(segment: string): string | null {
  try {
    const decoded = decodeURIComponent(segment).trim();
    return decoded.length > 0 ? decoded : null;
  } catch {
    return null;
  }
}

function parseMealType(value: string | null): MealType | null {
  if (!value) return null;
  return VALID_MEAL_TYPES.has(value as MealType) ? (value as MealType) : null;
}

function parseDateKey(value: string | null): string | null {
  if (!value || !DATE_KEY_PATTERN.test(value)) return null;
  const [yearStr, monthStr, dayStr] = value.split('-');
  const year = Number(yearStr);
  const month = Number(monthStr);
  const day = Number(dayStr);
  const check = new Date(Date.UTC(year, month - 1, day));
  if (
    check.getUTCFullYear() !== year ||
    check.getUTCMonth() + 1 !== month ||
    check.getUTCDate() !== day
  ) {
    return null;
  }
  return value;
}

function parsePositiveNumber(value: string | null): number | null {
  if (!value) return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
}

function parsePositiveInt(value: string | null): number | null {
  if (!value || !POSITIVE_INT_PATTERN.test(value)) return null;
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) && parsed >= 1 ? parsed : null;
}

function parsePeriod(value: string | null): string | null {
  if (!value || !PERIOD_PATTERN.test(value)) return null;
  const month = Number(value.slice(5, 7));
  return month >= 1 && month <= 12 ? value : null;
}

function parseReturnTo(params: URLSearchParams, fallback: EatBaseView = 'discover'): EatBaseView {
  return params.get('from') === 'history' ? 'history' : fallback;
}

function withQuery(path: string, params: URLSearchParams): string {
  const query = params.toString();
  return query ? `${path}?${query}` : path;
}

function encodeEatTaskToUrl(task: EatTask): string {
  switch (task.kind) {
    case 'food-detail': {
      const params = new URLSearchParams();
      if (task.returnTo === 'history') params.set('from', 'history');
      return withQuery(`/eat/foods/${encodeURIComponent(task.foodId)}`, params);
    }
    case 'recipe-target':
    case 'recipe': {
      const suffix = task.mode === 'edit' ? '/edit' : '';
      const params = new URLSearchParams();
      if (task.returnTo === 'history') params.set('from', 'history');
      return withQuery(`/eat/recipes/${encodeURIComponent(task.recipeId)}${suffix}`, params);
    }
    case 'plan-detail':
      return `/eat/plans/${encodeURIComponent(task.foodPlanItemId)}`;
    case 'meal-detail':
      return `/eat/history/${encodeURIComponent(task.mealLogId)}`;
    case 'cook': {
      const params = new URLSearchParams();
      params.set('foodId', task.foodId);
      params.set('date', task.launchContext.date);
      params.set('mealType', task.launchContext.mealType);
      params.set('servings', String(task.launchContext.servings));
      if (task.launchContext.source.kind === 'plan') {
        params.set('planItemId', task.launchContext.source.foodPlanItemId);
        params.set('planItemRowVersion', String(task.launchContext.source.planItemRowVersion));
      }
      if (task.returnTo === 'history') params.set('from', 'history');
      return withQuery(`/eat/cook/${encodeURIComponent(task.recipeId)}`, params);
    }
    case 'meal-create': {
      const params = new URLSearchParams();
      if (task.foodId) params.set('foodId', task.foodId);
      if (task.date) params.set('date', task.date);
      if (task.mealType) params.set('mealType', task.mealType);
      if (task.source.kind === 'plan') {
        params.set('planItemId', task.source.foodPlanItemId);
        params.set('planItemRowVersion', String(task.source.planItemRowVersion));
      }
      if (task.returnTo === 'history') params.set('from', 'history');
      return withQuery('/eat/meals/new', params);
    }
    default: {
      const _exhaustive: never = task;
      return _exhaustive;
    }
  }
}

export function encodeNavigationToUrl(state: AppNavigationState): string {
  switch (state.primaryTab) {
    case 'home':
      return '/';
    case 'ingredients':
      return '/ingredients';
    case 'ai': {
      const conversationId = state.ai.conversationId?.trim();
      return conversationId ? `/ai/${encodeURIComponent(conversationId)}` : '/ai';
    }
    case 'family': {
      const period = parsePeriod(state.family.period);
      if (state.family.view === 'aiServices') return '/family/ai-services';
      if (state.family.view === 'modelUsage') {
        const params = new URLSearchParams();
        if (period) params.set('period', period);
        return withQuery('/family/model-usage', params);
      }
      if (state.family.view === 'modelUsageRequests') {
        const params = new URLSearchParams();
        if (period) params.set('period', period);
        return withQuery('/family/model-usage/requests', params);
      }
      return '/family';
    }
    case 'eat': {
      if (state.eat.task) {
        return encodeEatTaskToUrl(state.eat.task);
      }
      if (state.eat.baseView === 'history') {
        return '/eat/history';
      }
      if (state.eat.discoverSection === 'selfMade') {
        return '/eat?section=selfMade';
      }
      return '/eat';
    }
    default: {
      const _exhaustive: never = state.primaryTab;
      return _exhaustive;
    }
  }
}

function makeEatState(
  eat: Partial<AppNavigationState['eat']>,
): AppNavigationState {
  return {
    ...initialNavigationState,
    primaryTab: 'eat',
    eat: {
      ...initialNavigationState.eat,
      ...eat,
    },
  };
}

function makeResult(
  state: AppNavigationState,
  options: { isRoot?: boolean; recognized?: boolean } = {},
): DecodedNavigationUrl {
  return {
    isRoot: Boolean(options.isRoot),
    recognized: options.recognized ?? true,
    state,
    canonicalUrl: encodeNavigationToUrl(state),
  };
}

export function decodeUrlToNavigation(
  pathname: string,
  search = '',
): DecodedNavigationUrl {
  const normalizedPath = (pathname || '/').replace(/\/+$/, '') || '/';
  const params = new URLSearchParams(search.startsWith('?') ? search.slice(1) : search);

  if (normalizedPath === '/') {
    return makeResult(initialNavigationState, { isRoot: true, recognized: true });
  }

  const segments = normalizedPath.slice(1).split('/');
  const [first, second, third, fourth] = segments;

  if (segments.length === 1) {
    if (first === 'ingredients') {
      return makeResult({ ...initialNavigationState, primaryTab: 'ingredients' });
    }
    if (first === 'ai') {
      return makeResult({ ...initialNavigationState, primaryTab: 'ai' });
    }
    if (first === 'family') {
      return makeResult({
        ...initialNavigationState,
        primaryTab: 'family',
        family: { view: 'profile', period: null },
      });
    }
    if (first === 'eat') {
      const discoverSection = params.get('section') === 'selfMade' ? 'selfMade' : 'all';
      return makeResult(makeEatState({ baseView: 'discover', task: null, discoverSection }));
    }
    return makeResult(initialNavigationState, { recognized: false });
  }

  if (first === 'family') {
    const period = parsePeriod(params.get('period'));
    if (segments.length === 2 && second === 'ai-services') {
      return makeResult({
        ...initialNavigationState,
        primaryTab: 'family',
        family: { view: 'aiServices', period: null },
      });
    }
    if (segments.length === 2 && second === 'model-usage') {
      return makeResult({
        ...initialNavigationState,
        primaryTab: 'family',
        family: { view: 'modelUsage', period },
      });
    }
    if (segments.length === 3 && second === 'model-usage' && third === 'requests') {
      return makeResult({
        ...initialNavigationState,
        primaryTab: 'family',
        family: { view: 'modelUsageRequests', period },
      });
    }
    return makeResult(initialNavigationState, { recognized: false });
  }

  if (first === 'ai') {
    if (segments.length === 2 && second) {
      const conversationId = safeDecodeSegment(second);
      if (conversationId) {
        return makeResult({
          ...initialNavigationState,
          primaryTab: 'ai',
          ai: { view: 'conversation', conversationId },
        });
      }
      return makeResult({ ...initialNavigationState, primaryTab: 'ai' });
    }
    return makeResult(initialNavigationState, { recognized: false });
  }

  if (first !== 'eat') {
    return makeResult(initialNavigationState, { recognized: false });
  }

  if (second === 'history') {
    if (segments.length === 2) {
      return makeResult(makeEatState({ baseView: 'history', task: null }));
    }
    if (segments.length === 3 && third) {
      const mealLogId = safeDecodeSegment(third);
      if (mealLogId) {
        return makeResult(
          makeEatState({
            baseView: 'history',
            task: { kind: 'meal-detail', mealLogId, returnTo: 'history' },
          }),
        );
      }
      return makeResult(makeEatState({ baseView: 'history', task: null }));
    }
    return makeResult(initialNavigationState, { recognized: false });
  }

  if (second === 'foods' && segments.length === 3 && third) {
    const foodId = safeDecodeSegment(third);
    const returnTo = parseReturnTo(params, 'discover');
    if (!foodId) {
      return makeResult(makeEatState({ baseView: returnTo, task: null }));
    }
    return makeResult(
      makeEatState({
        baseView: returnTo,
        task: { kind: 'food-detail', foodId, returnTo },
      }),
    );
  }

  if (second === 'recipes' && (segments.length === 3 || (segments.length === 4 && fourth === 'edit')) && third) {
    const recipeId = safeDecodeSegment(third);
    const returnTo = parseReturnTo(params, 'discover');
    if (!recipeId) {
      return makeResult(makeEatState({ baseView: returnTo, task: null }));
    }
    const mode: 'view' | 'edit' = fourth === 'edit' ? 'edit' : 'view';
    return makeResult(
      makeEatState({
        baseView: returnTo,
        task: { kind: 'recipe-target', recipeId, mode, returnTo },
      }),
    );
  }

  if (second === 'plans' && segments.length === 3 && third) {
    const foodPlanItemId = safeDecodeSegment(third);
    if (!foodPlanItemId) {
      return makeResult(makeEatState({ baseView: 'discover', task: null }));
    }
    return makeResult(
      makeEatState({
        baseView: 'discover',
        task: { kind: 'plan-detail', foodPlanItemId, returnTo: 'discover' },
      }),
    );
  }

  if (second === 'cook' && segments.length === 3 && third) {
    const recipeId = safeDecodeSegment(third);
    const returnTo = parseReturnTo(params, 'discover');
    if (!recipeId) {
      return makeResult(makeEatState({ baseView: returnTo, task: null }));
    }
    const foodId = params.get('foodId')?.trim() || null;
    const date = parseDateKey(params.get('date'));
    const mealType = parseMealType(params.get('mealType'));
    const servings = parsePositiveNumber(params.get('servings'));
    const rawPlanItemId = params.get('planItemId')?.trim() || null;
    const planItemRowVersion = parsePositiveInt(params.get('planItemRowVersion'));
    const hasPartialPlanSource = Boolean(rawPlanItemId) !== Boolean(planItemRowVersion);

    if (!foodId || !date || !mealType || !servings || hasPartialPlanSource) {
      // Missing or malformed cook launch parameters degrade safely to the recipe view.
      return makeResult(
        makeEatState({
          baseView: returnTo,
          task: { kind: 'recipe-target', recipeId, mode: 'view', returnTo },
        }),
      );
    }

    const source =
      rawPlanItemId && planItemRowVersion
        ? ({
            kind: 'plan',
            foodPlanItemId: rawPlanItemId,
            planItemRowVersion,
          } as const)
        : ({ kind: 'direct' } as const);
    const cookReturnTo: EatBaseView = source.kind === 'plan' ? 'discover' : returnTo;

    return makeResult(
      makeEatState({
        baseView: cookReturnTo,
        task: {
          kind: 'cook',
          foodId,
          recipeId,
          launchContext: {
            date,
            mealType,
            servings,
            source,
          },
          returnTo: cookReturnTo,
        },
      }),
    );
  }

  if (second === 'meals' && third === 'new' && segments.length === 3) {
    const foodId = params.get('foodId')?.trim() || undefined;
    const date = parseDateKey(params.get('date')) ?? undefined;
    const mealType = parseMealType(params.get('mealType')) ?? undefined;
    const rawPlanItemId = params.get('planItemId')?.trim() || null;
    const planItemRowVersion = parsePositiveInt(params.get('planItemRowVersion'));
    const source =
      rawPlanItemId && planItemRowVersion
        ? ({
            kind: 'plan',
            foodPlanItemId: rawPlanItemId,
            planItemRowVersion,
          } as const)
        : ({ kind: 'direct' } as const);
    const returnTo: EatBaseView =
      source.kind === 'plan' ? 'discover' : parseReturnTo(params, 'discover');

    return makeResult(
      makeEatState({
        baseView: returnTo,
        task: {
          kind: 'meal-create',
          source,
          ...(foodId ? { foodId } : {}),
          ...(date ? { date } : {}),
          ...(mealType ? { mealType } : {}),
          returnTo,
        },
      }),
    );
  }

  return makeResult(initialNavigationState, { recognized: false });
}
