import type { CookRecipeShortage, RecipeIngredient, RecipeStep } from '../../api/types/recipe';

export type ResolvedCookStepIngredient = {
  /** Stable key for React lists. */
  key: string;
  /** Matched RecipeIngredient.id for checklist synchronization (null when unlinked free item). */
  recipeIngredientId: string | null;
  /** Matched family Ingredient.id for thumbnail/category lookup. */
  ingredientId: string | null;
  ingredientName: string;
  quantity: number | null;
  unit: string;
  note: string;
  shortage: CookRecipeShortage | null;
  source: 'structured' | 'matched';
  /** True when the linked ingredient tracks presence only (not_track_quantity) and no explicit step quantity was provided. */
  isPresenceOnly: boolean;
};

const COOKING_OIL_EXACT_NAMES = new Set([
  '油',
  '食用油',
  '植物油',
  '花生油',
  '玉米油',
  '菜籽油',
  '葵花籽油',
  '大豆油',
  '橄榄油',
  '色拉油',
  '调和油',
  '猪油',
  '底油',
]);

const CULINARY_OIL_SYNONYMS = ['喷油', '倒油', '热油', '刷油', '底油', '少许油', '食用油', '植物油', '花生油', '玉米油', '菜籽油', '橄榄油'];

type FallbackMatcher = {
  term: string;
  excludePatterns?: readonly string[];
};

export function normalizeStepIngredientKey(name: string): string {
  return name.trim().replace(/[（(][^）)]*[）)]/g, '').replace(/\s+/g, '').toLowerCase();
}

function stripNegatedClauses(text: string): string {
  return text.replace(/(?:不要|不用|无需|不必|别|不|免|切忌|忌)(?:放|加|下|撒|用)[^，。；！？、\n]*/g, '');
}

function buildFallbackMatchers(ingredientName: string): FallbackMatcher[] {
  const cleaned = ingredientName.trim().replace(/[（(][^）)]*[）)]/g, '').trim();
  if (!cleaned) return [];
  const seen = new Set<string>();
  const matchers: FallbackMatcher[] = [];
  const add = (term: string, excludePatterns?: readonly string[]) => {
    const normalized = term.toLowerCase();
    if (!normalized || seen.has(normalized)) return;
    seen.add(normalized);
    matchers.push({ term: normalized, excludePatterns });
  };

  add(cleaned);

  if (COOKING_OIL_EXACT_NAMES.has(cleaned)) {
    CULINARY_OIL_SYNONYMS.forEach((syn) => add(syn));
  }

  if (cleaned.length >= 3) {
    if (cleaned.endsWith('肠')) add(cleaned.slice(0, -1));
    if (cleaned.endsWith('面饼')) {
      add(cleaned.slice(0, -2));
      add('面饼');
      add('冷面');
    }
    if (cleaned.endsWith('瓣') || cleaned.endsWith('头') || cleaned.endsWith('末')) {
      add(cleaned.slice(0, -1));
    }
  }

  if (cleaned === '大蒜' || cleaned === '蒜瓣' || cleaned === '蒜头') {
    add('蒜', ['蒜苗', '蒜苔', '蒜薹', '蒜黄']);
  }
  if (cleaned === '大葱' || cleaned === '小葱' || cleaned === '香葱') {
    add('葱', ['洋葱', '葱油']);
  }
  if (cleaned === '生姜' || cleaned === '老姜') {
    add('姜');
  }
  if (cleaned === '食盐' || cleaned === '细盐') {
    add('盐', ['椒盐', '海盐']);
  }
  if (cleaned === '白砂糖' || cleaned === '白糖') {
    add('糖', ['冰糖', '红糖', '糖醋', '糖色']);
  }

  return matchers;
}

function matchesTextRule(haystack: string, matcher: FallbackMatcher): boolean {
  if (!matcher.term) return false;
  if (!matcher.excludePatterns?.length) {
    return haystack.includes(matcher.term);
  }
  let sanitized = haystack;
  for (const excluded of matcher.excludePatterns) {
    sanitized = sanitized.split(excluded.toLowerCase()).join(' ');
  }
  return sanitized.includes(matcher.term);
}

function findMatchingRecipeIngredient(
  ingredientName: string,
  recipeIngredients: readonly RecipeIngredient[],
): { matched: RecipeIngredient | null; exact: boolean } {
  const target = normalizeStepIngredientKey(ingredientName);
  if (!target) return { matched: null, exact: false };
  const exact = recipeIngredients.find((item) => normalizeStepIngredientKey(item.ingredient_name) === target);
  if (exact) return { matched: exact, exact: true };
  // Only allow fuzzy substring linking when BOTH sides have >= 2 characters,
  // preventing single-character staples ("油"/"葱"/"盐"/"糖") from hijacking distinct ingredients ("香油"/"洋葱"/"椒盐"/"冰糖").
  if (target.length < 2) return { matched: null, exact: false };
  const fuzzy =
    recipeIngredients.find((item) => {
      const key = normalizeStepIngredientKey(item.ingredient_name);
      if (key.length < 2) return false;
      // Do not fuzzy-link distinct "葱" vs "洋葱" or cooking oil vs seasoning oils
      if ((key === '大葱' || key === '小葱' || key === '香葱') && target.includes('洋葱')) return false;
      if ((target === '大葱' || target === '小葱' || target === '香葱') && key.includes('洋葱')) return false;
      return key.includes(target) || target.includes(key);
    }) ?? null;
  return { matched: fuzzy, exact: false };
}

export function resolveCookStepIngredients(args: {
  step: RecipeStep | null;
  recipeIngredients: readonly RecipeIngredient[];
  servingsScale: number;
  shortages?: readonly CookRecipeShortage[];
  nonTrackedIngredientIds?: ReadonlySet<string>;
}): ResolvedCookStepIngredient[] {
  const { step, recipeIngredients, servingsScale, shortages = [], nonTrackedIngredientIds } = args;
  if (!step) return [];

  const scale = Number.isFinite(servingsScale) && servingsScale > 0 ? servingsScale : 1;
  const shortageByRecipeItemId = new Map<string, CookRecipeShortage>();
  const shortageByIngredientId = new Map<string, CookRecipeShortage>();
  const shortageByName = new Map<string, CookRecipeShortage>();
  for (const item of shortages) {
    if (item.recipe_ingredient_id) shortageByRecipeItemId.set(item.recipe_ingredient_id, item);
    if (item.ingredient_id) shortageByIngredientId.set(item.ingredient_id, item);
    const key = normalizeStepIngredientKey(item.ingredient_name);
    if (key) shortageByName.set(key, item);
  }

  const lookupShortage = (matched: RecipeIngredient | null, name: string) =>
    (matched?.id ? shortageByRecipeItemId.get(matched.id) : undefined)
    ?? (matched?.ingredient_id ? shortageByIngredientId.get(matched.ingredient_id) : undefined)
    ?? shortageByName.get(normalizeStepIngredientKey(name))
    ?? null;

  const isPresenceTracked = (matched: RecipeIngredient | null) =>
    Boolean(matched?.ingredient_id && nonTrackedIngredientIds?.has(matched.ingredient_id));

  // Priority 1: Structured step_ingredients persisted on RecipeStep
  const structured = (step.step_ingredients ?? []).filter((entry) => entry.ingredient_name?.trim());
  if (structured.length > 0) {
    return structured.map((entry, index) => {
      const cleanName = entry.ingredient_name.trim();
      const { matched, exact } = findMatchingRecipeIngredient(cleanName, recipeIngredients);
      const hasExplicitQty = typeof entry.quantity === 'number' && Number.isFinite(entry.quantity) && entry.quantity > 0;
      const presenceOnly = !hasExplicitQty && isPresenceTracked(matched);
      const baseQty = presenceOnly ? null : hasExplicitQty ? entry.quantity! : (matched?.quantity ?? null);
      const scaledQty = baseQty !== null ? baseQty * scale : null;
      const unit = presenceOnly ? '' : ((entry.unit ?? '').trim() || matched?.unit || '');
      return {
        key: `${step.id}-si-${index}-${matched?.id ?? cleanName}`,
        recipeIngredientId: matched?.id ?? null,
        ingredientId: matched?.ingredient_id ?? null,
        // Preserve author's written name unless matched on exact normalized key
        ingredientName: exact && matched ? matched.ingredient_name : cleanName,
        quantity: scaledQty,
        unit,
        note: (entry.note ?? '').trim(),
        shortage: lookupShortage(matched, cleanName),
        source: 'structured',
        isPresenceOnly: presenceOnly,
      };
    });
  }

  // Priority 2: Smart culinary text fallback for legacy recipes without structured step_ingredients
  const haystack = stripNegatedClauses(`${step.title ?? ''} ${step.text ?? ''}`).toLowerCase();
  if (!haystack.trim()) return [];

  const matchedItems: ResolvedCookStepIngredient[] = [];
  for (const item of recipeIngredients) {
    const matchers = buildFallbackMatchers(item.ingredient_name);
    if (matchers.some((matcher) => matchesTextRule(haystack, matcher))) {
      const presenceOnly = isPresenceTracked(item);
      matchedItems.push({
        key: `${step.id}-match-${item.id}`,
        recipeIngredientId: item.id,
        ingredientId: item.ingredient_id ?? null,
        ingredientName: item.ingredient_name,
        quantity: presenceOnly ? null : item.quantity * scale,
        unit: presenceOnly ? '' : item.unit,
        note: '',
        shortage: lookupShortage(item, item.ingredient_name),
        source: 'matched',
        isPresenceOnly: presenceOnly,
      });
    }
  }
  return matchedItems;
}
